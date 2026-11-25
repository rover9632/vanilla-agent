"""Unit tests for app.db.users and app.db.sessions (docs/plan.md T3.2).

These two are the first repos with a pre-auth read, so the tests cover both
the ordinary §8.2 shape (principal-first methods, no user_id argument) and
the boundary of the exception: what those pre-auth reads may return, and who
may not call the shell-side helpers.
"""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.auth.sessions import new_session_token, session_token_hash
from app.core.clock import FakeClock, use_clock
from app.core.errors import NotFoundError
from app.core.principal import Principal
from app.db.migrate import migrate_database
from app.db.sessions import (
    Session,
    SessionRepo,
    issue_sync,
    list_all_sync,
    prune_expired_sync,
    revoke_all_sync,
)
from app.db.sqlite import SqliteDatabase, open_connection
from app.db.users import (
    User,
    UserRepo,
    get_by_email_sync,
    get_sync,
    list_sync,
    set_quota_sync,
    set_status_sync,
)

TS = "2026-01-01T00:00:00+00:00"


@pytest.fixture(autouse=True)
def _frozen_clock() -> Iterator[None]:
    """Pin the ambient clock for every test in this module.

    Expiry is the whole subject here, and "2026-06-01" is either future or
    past depending on the wall clock — a suite that ages out of its own
    constants is a suite that fails on a Tuesday in November.
    """
    with use_clock(FakeClock(start=datetime(2026, 1, 1, tzinfo=UTC))):
        yield


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[SqliteDatabase]:
    path = tmp_path / "vanilla.db"
    migrate_database(path)
    d = SqliteDatabase.open(path)
    try:
        yield d
    finally:
        await d.close()


@pytest.fixture
def users(db: SqliteDatabase) -> UserRepo:
    return UserRepo(db)


@pytest.fixture
def sessions(db: SqliteDatabase) -> SessionRepo:
    return SessionRepo(db)


def raw_write(db: SqliteDatabase, fn):
    """One statement on a standalone connection, the way the ops CLIs run."""
    path = db.path
    conn = open_connection(path)
    try:
        return fn(conn)
    finally:
        conn.close()


def unwrap(user: User | None) -> User:
    """Narrow a row these tests expect to exist (its absence is its own case)."""
    assert user is not None
    return user


async def make_user(
    db: SqliteDatabase, users: UserRepo, email: str = "a@example.test", *, status=None
) -> User:
    user = await users.create(
        email=email,
        pw_hash="00" * 16 + "$" + "11" * 32,
        pw_alg="scrypt$N=1024,r=16,p=1,dklen=32",
        max_concurrent_runs=1,
        daily_token_budget=1000,
        register_ip="203.0.113.7",
    )
    if status is not None:
        raw_write(db, lambda c: set_status_sync(c, user.id, status))
    return user


# --- users: creation and validation ------------------------------------------


async def test_create_stores_the_row_verbatim(users: UserRepo) -> None:
    with use_clock(FakeClock(start=datetime(2026, 2, 3, tzinfo=UTC))):
        user = await users.create(
            email="  Ada@Example.test  ",
            pw_hash="aa" * 16 + "$" + "bb" * 32,
            pw_alg="scrypt$N=32768,r=16,p=1,dklen=32",
            max_concurrent_runs=2,
            daily_token_budget=5000,
            register_ip="203.0.113.9",
        )
    assert user.email == "Ada@Example.test"  # trimmed, case preserved
    assert user.status == "active"  # no caller can create a disabled account
    assert user.created_at == "2026-02-03T00:00:00+00:00"
    assert user.last_login_at is None
    assert user.max_concurrent_runs == 2
    assert user.daily_token_budget == 5000
    assert user.is_active


@pytest.mark.parametrize(
    "kwargs",
    [
        {"email": ""},
        {"email": "   "},
        {"email": "a b@example.test"},
        {"email": "a\t@example.test"},
        {"pw_hash": "not-a-record"},
        {"pw_hash": ""},
        {"pw_alg": "bcrypt$2b$12$xx"},
        {"pw_alg": ""},
        {"max_concurrent_runs": 0},
        {"daily_token_budget": -1},
    ],
)
async def test_create_rejects_unusable_rows(users: UserRepo, kwargs: dict) -> None:
    base = {
        "email": "ok@example.test",
        "pw_hash": "00" * 16 + "$" + "11" * 32,
        "pw_alg": "scrypt$N=1024,r=16,p=1,dklen=32",
        "max_concurrent_runs": 1,
        "daily_token_budget": 1,
    }
    base.update(kwargs)
    with pytest.raises(ValueError):
        await users.create(**base)


async def test_email_is_unique_case_insensitively(
    db: SqliteDatabase, users: UserRepo
) -> None:
    """The schema's `COLLATE NOCASE` is the uniqueness rule, not our string
    handling: "A@x" and "a@x" are one account."""
    await users.create(
        email="Ada@Example.test",
        pw_hash="00" * 16 + "$" + "11" * 32,
        pw_alg="scrypt$N=1024,r=16,p=1,dklen=32",
        max_concurrent_runs=1,
        daily_token_budget=1,
    )
    with pytest.raises(sqlite3.IntegrityError):
        await users.create(
            email="ada@example.TEST",
            pw_hash="00" * 16 + "$" + "11" * 32,
            pw_alg="scrypt$N=1024,r=16,p=1,dklen=32",
            max_concurrent_runs=1,
            daily_token_budget=1,
        )


# --- users: pre-auth reads vs principal reads ---------------------------------


async def test_email_lookup_is_case_insensitive_and_missing_is_none(
    db: SqliteDatabase, users: UserRepo
) -> None:
    user = await make_user(db, users, email="Ada@Example.test")
    assert unwrap(await users.get_by_email("ada@example.test")).id == user.id
    assert unwrap(await users.get_by_email("ADA@EXAMPLE.TEST")).id == user.id
    assert await users.get_by_email("nobody@example.test") is None
    assert await users.email_exists("ada@example.test") is True
    assert await users.email_exists("nobody@example.test") is False


async def test_malformed_email_claim_is_refused(
    db: SqliteDatabase, users: UserRepo
) -> None:
    """The pre-auth read must not become a way to store junk keys; login maps
    this ValueError onto its generic failure (see test_auth_sessions)."""
    await make_user(db, users)
    with pytest.raises(ValueError):
        await users.get_by_email("  ")
    with pytest.raises(ValueError):
        await users.get_by_email("a b@example.test")


async def test_get_is_principal_only(db: SqliteDatabase, users: UserRepo) -> None:
    """No user_id argument exists, so "another user's row" is not expressible;
    a vanished account reads as None, which §8.2 keeps indistinguishable."""
    user = await make_user(db, users)
    assert unwrap(await users.get(user.principal)).id == user.id
    assert await users.get(Principal("does-not-exist")) is None
    with pytest.raises(TypeError):
        await users.get(user.principal, user_id="someone-else")  # type: ignore[call-arg]


async def test_last_login_stamp_and_password_rewrite(
    db: SqliteDatabase, users: UserRepo
) -> None:
    user = await make_user(db, users)
    with use_clock(FakeClock(start=datetime(2026, 3, 1, tzinfo=UTC))):
        assert (
            await users.touch_last_login(user.principal) == "2026-03-01T00:00:00+00:00"
        )
    assert unwrap(await users.get(user.principal)).last_login_at == (
        "2026-03-01T00:00:00+00:00"
    )

    await users.set_password(
        user.principal,
        pw_hash="cc" * 16 + "$" + "dd" * 32,
        pw_alg="scrypt$N=2048,r=8,p=1,dklen=32",
    )
    stored = unwrap(await users.get(user.principal))
    assert stored.pw_hash.startswith("cc" * 16 + "$")
    assert stored.pw_alg == "scrypt$N=2048,r=8,p=1,dklen=32"

    # Both fragments are principal-first: an account that vanished mid-flight
    # raises NotFoundError, the same answer §8.2 gives for "not yours".
    with pytest.raises(NotFoundError):
        await users.touch_last_login(Principal("no-such-user"))
    with pytest.raises(NotFoundError):
        await users.set_password(
            Principal("no-such-user"),
            pw_hash="00" * 16 + "$" + "11" * 32,
            pw_alg="scrypt$N=1024,r=16,p=1,dklen=32",
        )


async def test_password_pair_is_validated_on_rewrite(
    db: SqliteDatabase, users: UserRepo
) -> None:
    user = await make_user(db, users)
    with pytest.raises(ValueError):
        await users.set_password(
            user.principal,
            pw_hash="plaintext",
            pw_alg="scrypt$N=1024,r=16,p=1,dklen=32",
        )
    with pytest.raises(ValueError):
        await users.set_password(
            user.principal, pw_hash="00" * 16 + "$" + "11" * 32, pw_alg="md5"
        )


# --- users: status is shell-only ----------------------------------------------


async def test_no_async_surface_can_change_status(
    db: SqliteDatabase, users: UserRepo
) -> None:
    """§13-D3: 配额与禁用 only change from a terminal. If this fails, someone
    added a service-side handle on `users.status`."""
    await make_user(db, users)
    offenders = [n for n in dir(users) if "status" in n.lower() or "quota" in n.lower()]
    assert offenders == []
    assert not hasattr(UserRepo, "set_status")
    assert not hasattr(UserRepo, "disable")


async def test_shell_helpers_change_status_and_quota(
    db: SqliteDatabase, users: UserRepo
) -> None:
    user = await make_user(db, users)
    raw_write(db, lambda c: set_status_sync(c, user.id, "disabled"))
    assert unwrap(await users.get_by_email(user.email)).status == "disabled"
    raw_write(db, lambda c: set_status_sync(c, user.id, "active"))
    assert unwrap(await users.get_by_email(user.email)).status == "active"
    with pytest.raises(ValueError):
        raw_write(db, lambda c: set_status_sync(c, user.id, "banned"))
    with pytest.raises(LookupError):
        raw_write(db, lambda c: set_status_sync(c, "no-such-user", "disabled"))

    raw_write(db, lambda c: set_quota_sync(c, user.id, daily_token_budget=42))
    assert unwrap(await users.get(user.principal)).daily_token_budget == 42
    with pytest.raises(ValueError):
        raw_write(db, lambda c: set_quota_sync(c, user.id))  # nothing to change
    with pytest.raises(ValueError):
        raw_write(db, lambda c: set_quota_sync(c, user.id, max_concurrent_runs=0))


def test_shell_helpers_are_not_reachable_from_auth_or_api() -> None:
    """The CLI-only claim, made executable: the service and its routes must
    never name the functions that move an account's status or quota."""
    root = Path(__file__).resolve().parents[2] / "app"
    for package in ("auth", "api"):
        for py in (root / package).rglob("*.py"):
            text = py.read_text(encoding="utf-8")
            for name in (
                "set_status_sync",
                "set_quota_sync",
                "list_sync",
                "list_all_sync",
            ):
                assert name not in text, f"{package}/{py.name} references {name}"


# --- sessions: issue / resolve ------------------------------------------------


async def test_issue_and_resolve_round_trip(
    db: SqliteDatabase, users: UserRepo, sessions: SessionRepo
) -> None:
    user = await make_user(db, users)
    token = new_session_token()
    sid = await sessions.issue(
        user.principal,
        token_hash=session_token_hash(token),
        expires_at="2026-06-01T00:00:00+00:00",
        user_agent="pytest",
        ip="203.0.113.7",
    )
    found = await sessions.resolve(session_token_hash(token))
    assert isinstance(found, Session)
    assert (found.id, found.user_id) == (sid, user.id)
    assert found.expires_at == "2026-06-01T00:00:00+00:00"
    assert found.last_seen_at == TS  # clock default start, written by the repo
    # the token itself is not carried back out of the repo
    assert "token_hash" not in found.__dict__
    assert found.principal.user_id == user.id


async def test_resolve_refuses_the_raw_token(
    db: SqliteDatabase, users: UserRepo, sessions: SessionRepo
) -> None:
    """Storing the token instead of its digest would turn a DB read into a
    session mint, so the shape is rejected rather than coerced."""
    user = await make_user(db, users)
    token = new_session_token()
    await sessions.issue(
        user.principal,
        token_hash=session_token_hash(token),
        expires_at="2026-06-01T00:00:00+00:00",
    )
    with pytest.raises(ValueError):
        await sessions.resolve(token)
    with pytest.raises(ValueError):
        await sessions.issue(
            user.principal, token_hash=token, expires_at="2026-06-01T00:00:00+00:00"
        )


async def test_resolve_honours_expiry(
    db: SqliteDatabase, users: UserRepo, sessions: SessionRepo
) -> None:
    """The predicate is in the query, so an expired row is invisible — not a
    row the service has to remember to ignore."""
    user = await make_user(db, users)
    token = new_session_token()
    with use_clock(FakeClock(start=datetime(2026, 1, 1, tzinfo=UTC))):
        await sessions.issue(
            user.principal,
            token_hash=session_token_hash(token),
            expires_at="2026-01-01T00:10:00+00:00",
        )
        assert await sessions.resolve(session_token_hash(token)) is not None
    with use_clock(FakeClock(start=datetime(2026, 1, 1, 0, 10, 1, tzinfo=UTC))):
        assert await sessions.resolve(session_token_hash(token)) is None
    with use_clock(FakeClock(start=datetime(2026, 1, 1, 0, 9, 59, tzinfo=UTC))):
        assert await sessions.resolve(session_token_hash(token)) is not None


async def test_disabled_account_stops_resolving(
    db: SqliteDatabase, users: UserRepo, sessions: SessionRepo
) -> None:
    """The plan's T3.2 gate, at the layer that can make it structural: the
    `status = 'active'` predicate is part of the resolution query."""
    user = await make_user(db, users)
    token = new_session_token()
    await sessions.issue(
        user.principal,
        token_hash=session_token_hash(token),
        expires_at="2026-06-01T00:00:00+00:00",
    )
    assert await sessions.resolve(session_token_hash(token)) is not None
    raw_write(db, lambda c: set_status_sync(c, user.id, "disabled"))
    assert await sessions.resolve(session_token_hash(token)) is None
    raw_write(db, lambda c: set_status_sync(c, user.id, "active"))
    assert await sessions.resolve(session_token_hash(token)) is not None


def rows(db: SqliteDatabase, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    return raw_write(db, lambda c: c.execute(sql, params).fetchall())


def count_sessions(db: SqliteDatabase, user_id: str) -> int:
    return rows(db, "SELECT COUNT(*) AS n FROM sessions WHERE user_id = ?", (user_id,))[
        0
    ]["n"]


async def test_issue_prunes_that_users_expired_rows(
    db: SqliteDatabase, users: UserRepo, sessions: SessionRepo
) -> None:
    """Login must not grow the table forever, and the sweep must stay scoped:
    pruning someone else's dead rows would be a cross-user side effect from a
    login event (and a global sweep belongs to retention, T13.5)."""
    user = await make_user(db, users)
    other = await make_user(db, users, email="b@example.test")
    for principal in (user.principal, other.principal):
        raw_write(
            db,
            lambda c, p=principal: issue_sync(
                c,
                p.user_id,
                token_hash=session_token_hash(new_session_token()),
                expires_at="2025-01-01T00:00:00+00:00",
            ),
        )
    await sessions.issue(
        user.principal,
        token_hash=session_token_hash(new_session_token()),
        expires_at="2026-06-01T00:00:00+00:00",
    )
    assert count_sessions(db, user.id) == 1
    # untouched: still expired, still theirs
    assert count_sessions(db, other.id) == 1


async def test_touch_is_owner_bound(
    db: SqliteDatabase, users: UserRepo, sessions: SessionRepo
) -> None:
    user = await make_user(db, users)
    stranger = await make_user(db, users, email="b@example.test")
    sid = await sessions.issue(
        user.principal,
        token_hash=session_token_hash(new_session_token()),
        expires_at="2026-06-01T00:00:00+00:00",
    )
    assert await sessions.touch(
        user.principal,
        sid,
        last_seen_at="2026-02-01T00:00:00+00:00",
        expires_at="2027-01-01T00:00:00+00:00",
    )
    row = rows(
        db, "SELECT expires_at, last_seen_at FROM sessions WHERE id = ?", (sid,)
    )[0]
    assert row["expires_at"] == "2027-01-01T00:00:00+00:00"
    assert row["last_seen_at"] == "2026-02-01T00:00:00+00:00"

    # A stranger cannot renew (or extend) someone else's session, and the
    # answer is indistinguishable from "no such session".
    assert not await sessions.touch(
        stranger.principal, sid, expires_at="2099-01-01T00:00:00+00:00"
    )
    assert rows(db, "SELECT expires_at FROM sessions WHERE id = ?", (sid,))[0][
        "expires_at"
    ] == ("2027-01-01T00:00:00+00:00")
    assert not await sessions.touch(
        user.principal, "no-such-session", last_seen_at="2026-02-01T00:00:00+00:00"
    )
    with pytest.raises(ValueError):
        await sessions.touch(user.principal, sid)  # nothing to write


async def test_revoke_is_idempotent_and_owner_bound(
    db: SqliteDatabase, users: UserRepo, sessions: SessionRepo
) -> None:
    user = await make_user(db, users)
    stranger = await make_user(db, users, email="b@example.test")
    token = new_session_token()
    sid = await sessions.issue(
        user.principal,
        token_hash=session_token_hash(token),
        expires_at="2026-06-01T00:00:00+00:00",
    )
    assert not await sessions.revoke(stranger.principal, sid)  # wrong owner: nothing
    assert await sessions.resolve(session_token_hash(token)) is not None
    assert await sessions.revoke(user.principal, sid)
    assert await sessions.resolve(session_token_hash(token)) is None
    assert not await sessions.revoke(user.principal, sid)  # double logout


async def test_revoke_all_keeps_the_current_session(
    db: SqliteDatabase, users: UserRepo, sessions: SessionRepo
) -> None:
    """Password change semantics: every other device dies, this one survives."""
    user = await make_user(db, users)
    current = await sessions.issue(
        user.principal,
        token_hash=session_token_hash("cur-token"),
        expires_at="2026-06-01T00:00:00+00:00",
    )
    doomed = [
        await sessions.issue(
            user.principal,
            token_hash=session_token_hash(f"doomed-{i}"),
            expires_at="2026-06-01T00:00:00+00:00",
        )
        for i in range(3)
    ]
    assert await sessions.revoke_all(user.principal, except_session_id=current) == 3
    assert await sessions.resolve(session_token_hash("cur-token")) is not None
    for sid in doomed:
        assert await sessions.revoke(user.principal, sid) is False
    assert await sessions.revoke_all(user.principal) == 1
    assert await sessions.list_active(user.principal) == []


async def test_list_active_is_own_only(
    db: SqliteDatabase, users: UserRepo, sessions: SessionRepo
) -> None:
    user = await make_user(db, users)
    other = await make_user(db, users, email="b@example.test")
    await sessions.issue(
        user.principal,
        token_hash=session_token_hash("u-token"),
        expires_at="2026-06-01T00:00:00+00:00",
    )
    await sessions.issue(
        other.principal,
        token_hash=session_token_hash("o-token"),
        expires_at="2026-06-01T00:00:00+00:00",
    )
    mine = await sessions.list_active(user.principal)
    assert [s.user_id for s in mine] == [user.id]
    assert await sessions.list_active(user.principal, limit=1) == mine
    with pytest.raises(ValueError):
        await sessions.list_active(user.principal, limit=0)


async def test_deleting_a_user_cascades_its_sessions(
    db: SqliteDatabase, users: UserRepo, sessions: SessionRepo
) -> None:
    """§6's cascade graph: erasing a user erases their sessions, so a deleted
    account cannot leave a resolvable token behind."""
    user = await make_user(db, users)
    token = new_session_token()
    await sessions.issue(
        user.principal,
        token_hash=session_token_hash(token),
        expires_at="2026-06-01T00:00:00+00:00",
    )
    raw_write(db, lambda c: c.execute("DELETE FROM users WHERE id = ?", (user.id,)))
    assert await sessions.resolve(session_token_hash(token)) is None


async def test_revoke_all_sync_requires_a_real_user(
    db: SqliteDatabase, users: UserRepo
) -> None:
    """The transaction fragment raises where the async method reports a count:
    a typo'd id inside a password-change transaction must abort it, not
    "succeed" by deleting nothing."""
    with pytest.raises(NotFoundError):
        raw_write(db, lambda c: revoke_all_sync(c, "no-such-user"))


# --- sessions: shell-side helpers ---------------------------------------------


async def test_shell_list_and_prune(
    db: SqliteDatabase, users: UserRepo, sessions: SessionRepo
) -> None:
    user = await make_user(db, users)
    for i in range(2):
        await sessions.issue(
            user.principal,
            token_hash=session_token_hash(f"live-{i}"),
            expires_at="2026-06-01T00:00:00+00:00",
        )
    raw_write(
        db,
        lambda c: issue_sync(
            c,
            user.id,
            token_hash=session_token_hash("dead"),
            expires_at="2025-01-01T00:00:00+00:00",
        ),
    )
    assert len(list_all_sync(raw_conn(db), user.id)) == 2
    assert len(rows(db, "SELECT id FROM sessions")) == 3
    assert prune_expired_sync(raw_conn(db)) == 1
    assert len(rows(db, "SELECT id FROM sessions")) == 2
    with pytest.raises(ValueError):
        prune_expired_sync(raw_conn(db), limit=0)


def test_shell_user_listing_is_ordered_and_filterable(tmp_path: Path) -> None:
    """`scripts/list_users.py` (T3.3) reads through this, not through HTTP."""
    db_path = tmp_path / "cli.db"
    migrate_database(db_path)
    conn = open_connection(db_path)
    try:
        for i in range(3):
            conn.execute(
                "INSERT INTO users(id, email, pw_hash, pw_alg, max_concurrent_runs,"
                " daily_token_budget, created_at) VALUES (?, ?, 'a$b', 'scrypt$N=1024,r=16,p=1,dklen=32', 1, 1, ?)",
                (f"u{i}", f"u{i}@example.test", f"2026-01-0{i + 1}T00:00:00+00:00"),
            )
        conn.commit()
        everyone = list_sync(conn)
        assert [u.email for u in everyone] == [
            "u2@example.test",
            "u1@example.test",
            "u0@example.test",
        ]
        assert len(list_sync(conn, limit=2)) == 2
        assert [u.email for u in list_sync(conn, email="U1@example.test")] == [
            "u1@example.test"
        ]
        assert list_sync(conn, email="nobody@example.test") == []
    finally:
        conn.close()


def raw_conn(db: SqliteDatabase) -> sqlite3.Connection:
    """A separate connection, standing in for an ops CLI's own."""
    return open_connection(db.path)


# --- the remaining defensive branches (each one is a CLI typo guard) ----------


def test_email_type_and_shell_limits_are_checked(db_path_setup: Path) -> None:
    conn = open_connection(db_path_setup)
    try:
        with pytest.raises(TypeError):
            list_sync(conn, email=7)  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="limit"):
            list_sync(conn, limit=0)
        with pytest.raises(ValueError, match="limit"):
            list_sync(conn, email="x@example.test", limit=-1)
        with pytest.raises(ValueError):
            set_quota_sync(conn, "u0", daily_token_budget=-5)
        with pytest.raises(LookupError):
            set_quota_sync(conn, "no-such-user", max_concurrent_runs=3)
    finally:
        conn.close()


async def test_revoke_all_sync_and_prune_noop(
    db: SqliteDatabase, users: UserRepo, sessions: SessionRepo
) -> None:
    user = await make_user(db, users)
    for i in range(2):
        await sessions.issue(
            user.principal,
            token_hash=session_token_hash(f"tok-{i}"),
            expires_at="2026-06-01T00:00:00+00:00",
        )
    assert raw_write(db, lambda c: revoke_all_sync(c, user.id)) == 2
    # Nothing expired yet under the frozen clock -> the sweep is a no-op, not a
    # zero-length `IN ()` statement.
    assert prune_expired_sync(raw_conn(db)) == 0


@pytest.fixture
def db_path_setup(tmp_path: Path) -> Path:
    path = tmp_path / "shell.db"
    migrate_database(path)
    conn = open_connection(path)
    try:
        conn.execute(
            "INSERT INTO users(id, email, pw_hash, pw_alg, max_concurrent_runs,"
            " daily_token_budget, created_at)"
            " VALUES ('u0','u0@example.test','a$b','scrypt$N=1024,r=16,p=1,dklen=32',1,1,?)",
            ("2026-01-01T00:00:00+00:00",),
        )
        conn.commit()
    finally:
        conn.close()
    return path


# --- shell-side identity lookup + status filter (used by the T3.3 CLIs) -------


async def test_shell_lookups_find_the_same_row_the_http_side_does(
    db: SqliteDatabase, users: UserRepo
) -> None:
    """`disable_user.py` accepts `--user-id` or `--email`, so both sync getters
    must agree with the async lookup on COLLATE NOCASE semantics."""
    user = await make_user(db, users, email="Ada@Example.test")
    conn = raw_conn(db)
    try:
        assert unwrap(get_sync(conn, user.id)).id == user.id
        assert unwrap(get_by_email_sync(conn, "ada@example.test")).id == user.id
        assert get_sync(conn, "no-such-user") is None
        assert get_by_email_sync(conn, "nobody@example.test") is None
        with pytest.raises(ValueError):
            get_by_email_sync(conn, "  ")
    finally:
        conn.close()


async def test_list_sync_status_filter_runs_before_the_limit(
    db: SqliteDatabase, users: UserRepo
) -> None:
    """ "who is disabled" must not degrade into "how many of the newest N happen
    to be disabled" — the filter belongs in the SQL, ahead of LIMIT."""
    for i in range(3):
        await make_user(db, users, email=f"u{i}@example.test")
    conn = raw_conn(db)
    try:
        target = unwrap(get_by_email_sync(conn, "u1@example.test"))
        set_status_sync(conn, target.id, "disabled")
        assert [u.email for u in list_sync(conn, status="disabled")] == [
            "u1@example.test"
        ]
        assert len(list_sync(conn, status="active", limit=2)) == 2
        assert list_sync(conn, email="u0@example.test", status="active")
        assert list_sync(conn, email="u1@example.test", status="active") == []
        with pytest.raises(ValueError, match="status"):
            list_sync(conn, status="banned")
    finally:
        conn.close()
