"""Unit tests for app.auth.sessions (docs/plan.md T3.2).

Service level, no HTTP: this is where the security decisions live — what a
failure looks like, when a row is renewed, what revocation means. The route and
middleware behavior on top of it is tests/unit/test_auth_api.py.

The clock is pinned for the whole module (autouse fixture): sliding expiry is
expressed as deltas against "now", so an unpinned clock would make these tests
depend on the date they run on.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.auth import passwords
from app.auth.passwords import PasswordDataError, PasswordInputError
from app.auth.sessions import (
    GENERIC_LOGIN_FAILURE,
    IssuedSession,
    ResolvedSession,
    SessionService,
    new_session_token,
    session_token_hash,
)
from app.core.clock import FakeClock, use_clock
from app.core.errors import AuthenticationError, NotFoundError
from app.core.principal import Principal
from app.db.audit import AuditAction
from app.db.migrate import migrate_database
from app.db.sessions import Session, SessionRepo
from app.db.sqlite import SqliteDatabase, open_connection
from app.db.users import User, UserRepo, set_status_sync

TTL_S = 30 * 86400
START = datetime(2026, 1, 1, tzinfo=UTC)
PW = "hunter2-correct-horse"
# The weak profile a "legacy" row was created with, so the upgrade path has
# something to upgrade from.
LEGACY = passwords.ScryptParams(n=1024, r=16, p=1, dklen=32)


@pytest.fixture(autouse=True)
def clock() -> Iterator[FakeClock]:
    fake = FakeClock(start=START)
    with use_clock(fake):
        yield fake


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
def auth(db: SqliteDatabase) -> SessionService:
    return SessionService(db, ttl_s=TTL_S)


def values(db: SqliteDatabase, sql: str, params: tuple = ()) -> list[tuple]:
    conn = open_connection(db.path)
    try:
        return [tuple(row) for row in conn.execute(sql, params)]
    finally:
        conn.close()


def set_status(db: SqliteDatabase, user_id: str, status: str) -> None:
    """The ops CLI's only move (§13-D3), performed on its own connection."""
    conn = open_connection(db.path)
    try:
        set_status_sync(conn, user_id, status)
        conn.commit()
    finally:
        conn.close()


def unwrap(user: User | None) -> User:
    """Narrow a row these tests expect to exist (its absence is its own case)."""
    assert user is not None
    return user


async def register(
    users: UserRepo,
    email: str = "ada@example.test",
    *,
    password: str = PW,
    params: passwords.ScryptParams = LEGACY,
) -> User:
    """Create an account the way T3.3's endpoint will: hashed, then stored."""
    record = passwords.hash_password(password, params=params)
    return await users.create(
        email=email,
        pw_hash=record.pw_hash,
        pw_alg=record.pw_alg,
        max_concurrent_runs=1,
        daily_token_budget=1000,
        register_ip="203.0.113.7",
    )


# --- tokens -------------------------------------------------------------------


def test_token_shape_and_digest_are_the_documented_pair() -> None:
    token = new_session_token()
    assert len(token) == 43 and token.isascii() and " " not in token
    assert token != new_session_token()
    assert session_token_hash(token) == session_token_hash(token)
    assert session_token_hash(token) != session_token_hash(token + "x")


def test_service_rejects_nonsense_clock_settings() -> None:
    with pytest.raises(ValueError, match="ttl_s"):
        SessionService(None, ttl_s=0)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="slide_at_remaining_s"):
        SessionService(None, ttl_s=100, slide_at_remaining_s=101)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="slide_at_remaining_s"):
        SessionService(None, ttl_s=100, slide_at_remaining_s=0)  # type: ignore[arg-type]


# --- login: success -----------------------------------------------------------


async def test_login_issues_a_session_and_stamps_the_row(
    db: SqliteDatabase, auth: SessionService, users: UserRepo
) -> None:
    user = await register(users)
    issued = await auth.login(user.email, PW, user_agent="pytest-ua", ip="203.0.113.8")
    assert isinstance(issued, IssuedSession)
    assert issued.user.id == user.id and issued.principal == Principal(user.id)
    assert issued.expires_at == (START + timedelta(seconds=TTL_S)).isoformat()

    stored = values(
        db, "SELECT token_hash, expires_at, user_agent, ip, last_seen_at FROM sessions"
    )[0]
    assert stored[0] == session_token_hash(issued.token)  # digest only, never the token
    assert issued.token not in str(stored)
    assert stored[2] == "pytest-ua" and stored[3] == "203.0.113.8"
    assert stored[4] == START.isoformat()
    assert values(db, "SELECT last_login_at FROM users")[0][0] == START.isoformat()


async def test_login_writes_the_audit_row(
    db: SqliteDatabase, auth: SessionService, users: UserRepo
) -> None:
    """A success belongs to the user's own trail (unlike a failure — see below)."""
    # Registered on today's profile, so this login has nothing to upgrade.
    user = await register(users, params=passwords.DEFAULT_PARAMS)
    issued = await auth.login(user.email, PW)
    trail = values(db, "SELECT user_id, action, target, detail_json FROM audit_log")
    assert len(trail) == 1
    owner, action, target, detail = trail[0]
    assert owner == user.id
    assert action == AuditAction.LOGIN.value
    assert target == user.id
    assert f'"session_id":"{issued.session_id}"' in detail
    assert '"params_upgraded":false' in detail


async def test_two_logins_make_two_independent_sessions(
    auth: SessionService, users: UserRepo
) -> None:
    """No single-session-per-user rule (§8.1 says nothing of the kind), and no
    rotation on use: the token that was issued is the token that resolves."""
    user = await register(users)
    first = await auth.login(user.email, PW)
    second = await auth.login(user.email, PW)
    assert first.token != second.token and first.session_id != second.session_id
    assert await auth.resolve(first.token) is not None
    assert await auth.resolve(second.token) is not None
    assert await auth.active_sessions(user.principal) == 2


# --- login: every failure looks the same -------------------------------------


async def test_unknown_account_wrong_password_and_malformed_email_share_one_answer(
    auth: SessionService, users: UserRepo
) -> None:
    user = await register(users)
    messages: list[str] = []
    for email, password in (
        ("nobody@example.test", PW),
        (user.email, "wrong-password"),
        (user.email, PW + "x"),
        ("  ", PW),  # malformed claim, not a lookup key
    ):
        with pytest.raises(AuthenticationError) as excinfo:
            await auth.login(email, password)
        messages.append(str(excinfo.value))
    assert set(messages) == {GENERIC_LOGIN_FAILURE}
    # No hint of which of the four it was — nothing that names the account.
    assert all(user.email not in m for m in messages)


async def test_disabled_account_is_refused_before_its_credential_is_tested(
    db: SqliteDatabase,
    auth: SessionService,
    users: UserRepo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Status first, then verification: a closed account's hash is never
    exercised (so even a corrupt row there cannot 500), while the KDF work is
    still burned so the branch is not timing-visible."""
    user = await register(users)
    set_status(db, user.id, "disabled")

    checked: list[str] = []
    burned: list[str] = []
    monkeypatch.setattr(
        passwords, "check_password", lambda *a, **k: checked.append("x")
    )
    monkeypatch.setattr(
        passwords, "verify_missing_user", lambda pw, **k: burned.append(pw)
    )
    with pytest.raises(AuthenticationError, match=GENERIC_LOGIN_FAILURE):
        await auth.login(user.email, PW)
    assert checked == []
    assert burned == [PW]


async def test_unknown_account_still_pays_the_kdf(
    auth: SessionService, users: UserRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(
        passwords, "verify_missing_user", lambda pw, **k: calls.append(pw) or False
    )
    with pytest.raises(AuthenticationError):
        await auth.login("nobody@example.test", "whatever")
    assert calls == ["whatever"]


async def test_failures_are_anonymous_audit_rows_carrying_the_reason(
    db: SqliteDatabase, auth: SessionService, users: UserRepo
) -> None:
    """`login_failed` exists for the operator, with user_id NULL: §8.2 says a
    principal's trail shows what *they* did, and an attacker's guessing is not
    the victim's history."""
    user = await register(users)
    with pytest.raises(AuthenticationError):
        await auth.login("nobody@example.test", "x")
    with pytest.raises(AuthenticationError):
        await auth.login(user.email, "wrong")
    set_status(db, user.id, "disabled")
    with pytest.raises(AuthenticationError):
        await auth.login(user.email, PW)

    trail = values(db, "SELECT user_id, action, detail_json FROM audit_log")
    assert [row[1] for row in trail] == [AuditAction.LOGIN_FAILED.value] * 3
    assert {row[0] for row in trail} == {None}
    assert [row[2] for row in trail] == [
        '{"reason":"unknown_account"}',
        '{"reason":"credentials"}',
        '{"reason":"account_not_active"}',
    ]
    assert values(db, "SELECT COUNT(*) FROM sessions")[0][0] == 0


async def test_corrupt_stored_credential_is_not_reported_as_a_bad_password(
    db: SqliteDatabase, auth: SessionService, users: UserRepo
) -> None:
    """A row we cannot read is an incident (the route turns it into a 500);
    flattening it to "wrong password" would waste the user's day."""
    await users.create(
        email="broken@example.test",
        pw_hash="00$11",  # passes the repo's shape check, fails the record's
        pw_alg="scrypt$N=1024,r=16,p=1,dklen=32",
        max_concurrent_runs=1,
        daily_token_budget=1,
    )
    with pytest.raises(PasswordDataError):
        await auth.login("broken@example.test", "anything")
    assert values(db, "SELECT COUNT(*) FROM sessions")[0][0] == 0


# --- login: the parameter upgrade path ---------------------------------------


async def test_login_upgrades_a_legacy_row_in_place(
    db: SqliteDatabase, auth: SessionService, users: UserRepo
) -> None:
    """T3.1's `needs_rehash` consumed: same password, today's parameters,
    written inside the login transaction."""
    user = await register(users)  # created under the weak profile
    before = values(db, "SELECT pw_hash, pw_alg FROM users")[0]
    assert before[1] == LEGACY.encode()

    issued = await auth.login(user.email, PW)
    after = values(db, "SELECT pw_hash, pw_alg FROM users")[0]
    assert after[1] == passwords.DEFAULT_PARAMS.encode()
    assert after[0] != before[0]  # fresh salt, new digest
    assert await auth.resolve(issued.token) is not None

    detail = values(db, "SELECT detail_json FROM audit_log WHERE action = 'login'")[0][
        0
    ]
    assert '"params_upgraded":true' in detail

    # Second login: already current, so nothing to upgrade — and the row is
    # untouched apart from the salt-free fact that no rewrite happened.
    await auth.login(user.email, PW)
    assert values(db, "SELECT pw_hash, pw_alg FROM users")[0] == after
    details = [
        row[0]
        for row in values(
            db, "SELECT detail_json FROM audit_log WHERE action = 'login' ORDER BY id"
        )
    ]
    assert '"params_upgraded":false' in details[1]


async def test_failed_login_never_rewrites_the_credential(
    db: SqliteDatabase, auth: SessionService, users: UserRepo
) -> None:
    user = await register(users)
    before = values(db, "SELECT pw_hash, pw_alg, last_login_at FROM users")[0]
    with pytest.raises(AuthenticationError):
        await auth.login(user.email, "nope")
    assert values(db, "SELECT pw_hash, pw_alg, last_login_at FROM users")[0] == before


# --- resolve / sliding --------------------------------------------------------


async def test_resolve_hands_back_a_principal_and_nothing_secret(
    auth: SessionService, users: UserRepo
) -> None:
    user = await register(users)
    issued = await auth.login(user.email, PW)
    resolved = await auth.resolve(issued.token)
    assert isinstance(resolved, ResolvedSession)
    assert resolved.principal == Principal(user.id)
    assert resolved.session_id == issued.session_id
    assert resolved.reissue is False
    assert resolved.expires_at == issued.expires_at
    assert issued.token not in repr(resolved)  # nothing carries the token back out


@pytest.mark.parametrize(
    "token",
    [None, "", "never-issued", "a" * 43],
    ids=["absent", "empty", "unknown", "wrong-length"],
)
async def test_unrecognised_cookies_resolve_to_nothing(
    auth: SessionService, users: UserRepo, token: str | None
) -> None:
    await register(users)
    assert await auth.resolve(token) is None


async def test_an_unused_session_dies_on_schedule(
    clock: FakeClock, auth: SessionService, users: UserRepo
) -> None:
    """Never resolved after issue, so nothing slid it: the window is exactly
    `ttl`, and the row goes dark on its own."""
    user = await register(users)
    issued = await auth.login(user.email, PW)
    clock.advance(TTL_S + 1)
    assert await auth.resolve(issued.token) is None


async def test_a_used_session_outlives_the_window_by_sliding(
    clock: FakeClock, auth: SessionService, users: UserRepo
) -> None:
    """The other half of §8.1's "滑动过期": one resolve at the half-window point
    moves the deadline a full window forward, so an active user is never cut
    off mid-session, while an abandoned one still expires on schedule."""
    user = await register(users)
    issued = await auth.login(user.email, PW)
    clock.advance(TTL_S // 2)
    slid = await auth.resolve(issued.token)
    assert slid is not None and slid.reissue is True
    assert (
        slid.expires_at == (START + timedelta(seconds=TTL_S // 2 + TTL_S)).isoformat()
    )

    clock.advance(TTL_S // 2)  # now at START + ttl: PAST the original deadline
    alive = await auth.resolve(issued.token)
    assert alive is not None  # the slide bought the second half of the window

    clock.advance(TTL_S + 1)  # straight past the new deadline, no resolve between
    assert await auth.resolve(issued.token) is None


async def test_disabling_after_login_kills_live_sessions_at_once(
    db: SqliteDatabase, auth: SessionService, users: UserRepo
) -> None:
    """The plan's third gate, service-side: the session was issued while the
    account was active and is refused the moment it is not."""
    user = await register(users)
    issued = await auth.login(user.email, PW)
    assert await auth.resolve(issued.token) is not None
    set_status(db, user.id, "disabled")
    assert await auth.resolve(issued.token) is None
    set_status(db, user.id, "active")
    assert await auth.resolve(issued.token) is not None  # re-enabling restores it


async def test_sliding_extends_only_near_half_the_window(
    db: SqliteDatabase, clock: FakeClock, auth: SessionService, users: UserRepo
) -> None:
    """Two thresholds, one writer thread: a session is renewed when half its
    window is left, and not before."""
    user = await register(users)
    issued = await auth.login(user.email, PW)

    def read() -> tuple:
        return values(db, "SELECT expires_at, last_seen_at FROM sessions")[0]

    clock.advance(60)  # well inside the window and inside the granularity floor
    before = read()
    mid = await auth.resolve(issued.token)
    assert mid is not None and mid.reissue is False
    assert mid.expires_at == issued.expires_at
    assert read() == before  # a read, not a write

    clock.advance(TTL_S // 2 - 60)  # now exactly at the half-window edge
    slid = await auth.resolve(issued.token)
    assert slid is not None and slid.reissue is True
    assert slid.expires_at == read()[0]
    assert slid.expires_at > issued.expires_at


async def test_last_seen_refresh_is_granular_not_per_request(
    db: SqliteDatabase, clock: FakeClock, auth: SessionService, users: UserRepo
) -> None:
    """Between the granularity floor and the slide threshold a request is a pure
    read — which matters because this runs in front of every endpoint."""
    user = await register(users)
    issued = await auth.login(user.email, PW)

    def read() -> tuple:
        return values(db, "SELECT expires_at, last_seen_at FROM sessions")[0]

    clock.advance(60)
    before = read()
    resolved = await auth.resolve(issued.token)
    assert resolved is not None and resolved.reissue is False
    assert read() == before

    clock.advance(3600)  # past the 1h floor, still above the half-window
    after = await auth.resolve(issued.token)
    assert after is not None and after.reissue is False
    seen = read()
    assert seen[0] == issued.expires_at  # window untouched
    assert seen[1] == (START + timedelta(seconds=3660)).isoformat()


async def test_session_vanishing_mid_resolve_is_refused(
    clock: FakeClock,
    auth: SessionService,
    users: UserRepo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A logout or password change landing between the read and the renewal is
    honored, not written back into existence."""
    user = await register(users)
    issued = await auth.login(user.email, PW)
    clock.advance(TTL_S // 2)  # force the renewal branch (the one that writes)

    async def dead_touch(self: SessionRepo, *args: object, **kwargs: object) -> bool:
        return False

    monkeypatch.setattr(SessionRepo, "touch", dead_touch)
    assert await auth.resolve(issued.token) is None


async def test_a_row_that_expired_mid_resolve_is_refused(
    clock: FakeClock,
    auth: SessionService,
    users: UserRepo,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defense in depth: the repo filters on its own `now`, so a row can only
    reach `resolve` already expired if the clock moved between the two reads
    (or a caller passed a stale timestamp). Either way it must not authenticate.
    """
    user = await register(users)
    issued = await auth.login(user.email, PW)
    dead = Session(
        id=issued.session_id,
        user_id=user.id,
        expires_at=(START - timedelta(seconds=1)).isoformat(),
        last_seen_at=START.isoformat(),
    )

    async def stale(self: SessionRepo, token_hash: str, **kwargs: object):
        return dead

    monkeypatch.setattr(SessionRepo, "resolve", stale)
    assert await auth.resolve(issued.token) is None


# --- logout -------------------------------------------------------------------


async def test_logout_revokes_and_is_idempotent(
    db: SqliteDatabase, auth: SessionService, users: UserRepo
) -> None:
    user = await register(users)
    other = await auth.login(user.email, PW)  # a second device
    target = await auth.login(user.email, PW)

    assert await auth.logout(target.principal, target.session_id, ip="203.0.113.8")
    assert await auth.resolve(target.token) is None
    assert await auth.resolve(other.token) is not None  # only this session died
    assert await auth.logout(target.principal, target.session_id) is False

    trail = values(db, "SELECT action, user_id, detail_json FROM audit_log ORDER BY id")
    logouts = [row for row in trail if row[0] == AuditAction.LOGOUT.value]
    assert [row[2] for row in logouts] == [
        f'{{"session_id":"{target.session_id}","was_live":true}}',
        f'{{"session_id":"{target.session_id}","was_live":false}}',
    ]
    assert {row[1] for row in logouts} == {user.id}


# --- password change ----------------------------------------------------------


async def test_change_password_kicks_other_sessions_and_keeps_this_one(
    db: SqliteDatabase, auth: SessionService, users: UserRepo
) -> None:
    user = await register(users)
    current = await auth.login(user.email, PW)
    stolen = await auth.login(user.email, PW)

    revoked = await auth.change_password(
        current.principal,
        current_password=PW,
        new_password="brand-new-passphrase",
        keep_session_id=current.session_id,
    )
    assert revoked == 1
    assert await auth.resolve(stolen.token) is None  # the attacker is out
    assert await auth.resolve(current.token) is not None

    assert await auth.login(user.email, "brand-new-passphrase") is not None
    with pytest.raises(AuthenticationError):
        await auth.login(user.email, PW)

    changed = values(
        db,
        "SELECT user_id, detail_json FROM audit_log WHERE action = 'password_changed'",
    )
    assert changed == [(user.id, '{"sessions_revoked":1}')]


async def test_change_password_requires_the_current_one(
    db: SqliteDatabase, auth: SessionService, users: UserRepo
) -> None:
    """A stolen cookie alone must not become a password takeover."""
    user = await register(users)
    session = await auth.login(user.email, PW)
    before = values(db, "SELECT pw_hash FROM users")[0]
    with pytest.raises(AuthenticationError, match="current password is incorrect"):
        await auth.change_password(
            session.principal,
            current_password="guess",
            new_password="mine-now",
            keep_session_id=session.session_id,
        )
    assert values(db, "SELECT pw_hash FROM users")[0] == before
    assert await auth.resolve(session.token) is not None  # session untouched
    assert (
        values(db, "SELECT COUNT(*) FROM audit_log WHERE action = 'password_changed'")[
            0
        ][0]
        == 0
    )


async def test_change_password_refuses_an_unusable_new_one(
    db: SqliteDatabase, auth: SessionService, users: UserRepo
) -> None:
    """The crypto module's input bounds surface here as PasswordInputError,
    which the route maps to a 400 — and nothing was written."""
    user = await register(users)
    session = await auth.login(user.email, PW)
    before = values(db, "SELECT pw_hash, pw_alg FROM users")[0]
    for bad in ("", "x" * (passwords.MAX_PASSWORD_CHARS + 1), "\ud800"):
        with pytest.raises(PasswordInputError):
            await auth.change_password(
                session.principal,
                current_password=PW,
                new_password=bad,
                keep_session_id=session.session_id,
            )
    assert values(db, "SELECT pw_hash, pw_alg FROM users")[0] == before


async def test_change_password_on_a_vanished_account(
    auth: SessionService, users: UserRepo
) -> None:
    with pytest.raises(NotFoundError):
        await auth.change_password(
            Principal("no-such-user"),
            current_password="x",
            new_password="y",
        )


async def test_current_user_follows_the_principal(
    auth: SessionService, users: UserRepo
) -> None:
    user = await register(users)
    assert unwrap(await auth.current_user(user.principal)).id == user.id
    assert await auth.current_user(Principal("no-such-user")) is None
