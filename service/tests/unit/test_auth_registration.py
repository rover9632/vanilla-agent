"""Unit tests for app.auth.registration (docs/plan.md T3.3, §8.11).

Open registration is the widest hole in the system, so the tests are mostly
about *what is refused and in what order*: closed switch → per-IP attempt
window → shape → per-IP daily allowance → duplicate → only then a credential is
hashed and a row written. Every refusal path asserts "and nothing was stored",
which is the "超限 429 且不落库" half of the plan's gate.

The lone-surrogate password is 16 characters long on purpose: anything shorter
is refused by the strength floor first, and the encoder's refusal is a separate
path that must exist for the inputs that *are* long enough.
"""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from app.auth import passwords
from app.auth.registration import (
    MIN_PASSWORD_CHARS,
    RegistrationPolicy,
    RegistrationService,
    check_password_strength,
    normalize_email,
)
from app.auth.sessions import SessionService
from app.core.clock import FakeClock, use_clock
from app.core.errors import (
    ConflictError,
    InvalidRequestError,
    PermissionDeniedError,
    RateLimitedError,
)
from app.core.ratelimit import RateLimiter
from app.db.migrate import migrate_database
from app.db.sqlite import SqliteDatabase, open_connection
from app.db.users import UserRepo

OPEN = RegistrationPolicy(
    open=True,
    per_ip_hourly=3,
    per_ip_daily=2,
    default_max_concurrent_runs=1,
    default_daily_token_budget=200_000,
)
CLOSED = RegistrationPolicy(
    open=False,
    per_ip_hourly=3,
    per_ip_daily=2,
    default_max_concurrent_runs=1,
    default_daily_token_budget=200_000,
)
EMAIL = "ada@example.test"
PW = "a-passphrase-long-enough"
IP = "203.0.113.7"


@pytest.fixture(autouse=True)
def clock() -> Iterator[FakeClock]:
    fake = FakeClock(start=datetime(2026, 1, 1, tzinfo=UTC))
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
def limiter() -> RateLimiter:
    return RateLimiter()


@pytest.fixture
def service(db: SqliteDatabase, limiter: RateLimiter) -> RegistrationService:
    return RegistrationService(db, limiter=limiter)


def rows(db: SqliteDatabase, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    conn = open_connection(db.path)
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def user_count(db: SqliteDatabase) -> int:
    return rows(db, "SELECT COUNT(*) AS n FROM users")[0]["n"]


def audit_rows(db: SqliteDatabase, action: str) -> list[sqlite3.Row]:
    return rows(
        db,
        "SELECT user_id, target, detail_json, ip FROM audit_log WHERE action = ?",
        (action,),
    )


# --- the happy path -----------------------------------------------------------


async def test_registration_creates_an_account_with_the_configured_defaults(
    service: RegistrationService, db: SqliteDatabase
) -> None:
    outcome = await service.register(EMAIL, PW, policy=OPEN, ip=IP)
    assert user_count(db) == 1
    user = outcome.user
    assert user.email == EMAIL and user.status == "active"
    assert user.max_concurrent_runs == OPEN.default_max_concurrent_runs
    assert user.daily_token_budget == OPEN.default_daily_token_budget
    assert user.register_ip == IP
    assert outcome.ip_accounts_today == 1
    # Credentials went in hashed, with today's parameters recorded next to them.
    assert user.pw_alg == passwords.DEFAULT_PARAMS.encode()
    assert "$" in user.pw_hash and PW not in user.pw_hash


async def test_a_registered_account_can_log_in_immediately(
    service: RegistrationService, db: SqliteDatabase
) -> None:
    """The plan's first gate, at service level: registration stores exactly what
    login verifies, with no activation step in between."""
    await service.register(EMAIL, PW, policy=OPEN, ip=IP)
    sessions = SessionService(db, ttl_s=86400)
    issued = await sessions.login(EMAIL, PW)
    assert issued.user.email == EMAIL
    resolved = await sessions.resolve(issued.token)
    assert resolved is not None and resolved.principal == issued.principal


async def test_first_account_gets_no_special_treatment(
    service: RegistrationService, db: SqliteDatabase
) -> None:
    """§13-D3: no bootstrap-admin. Two registrations differ only by identity."""
    first = await service.register("a@example.test", PW, policy=OPEN, ip=IP)
    second = await service.register("b@example.test", PW, policy=OPEN, ip=IP)
    assert first.user.max_concurrent_runs == second.user.max_concurrent_runs
    assert first.user.daily_token_budget == second.user.daily_token_budget
    assert first.user.status == second.user.status == "active"
    assert "role" not in vars(first.user)


async def test_registration_is_audited_against_the_new_account(
    service: RegistrationService, db: SqliteDatabase
) -> None:
    outcome = await service.register(EMAIL, PW, policy=OPEN, ip=IP)
    trail = audit_rows(db, "user_registered")
    assert len(trail) == 1
    assert trail[0]["user_id"] == outcome.user.id
    assert trail[0]["target"] == outcome.user.id
    assert trail[0]["ip"] == IP
    detail = trail[0]["detail_json"]
    assert '"ip_accounts_today":1' in detail
    assert '"daily_token_budget":200000' in detail
    assert '"max_concurrent_runs":1' in detail


# --- refusals, in policy order ------------------------------------------------


async def test_closed_registration_is_a_403_that_writes_nothing(
    service: RegistrationService, db: SqliteDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The switch is checked first, so turning registration off stops the work
    before it costs anything (no KDF, no row, no audit noise)."""
    calls: list[Any] = []
    monkeypatch.setattr(passwords, "hash_password", lambda *a, **k: calls.append(1))
    with pytest.raises(PermissionDeniedError):
        await service.register(EMAIL, PW, policy=CLOSED, ip=IP)
    assert calls == []
    assert user_count(db) == 0


@pytest.mark.parametrize(
    "email",
    [
        "",
        "   ",
        "no-at-sign",
        "@example.test",
        "ada@",
        "ada@@example.test",
        "ada @example.test",
        "ada@exa mple.test",
        "ada@example",
        "ada@example.c",  # single-letter TLD
        "ada@.example.test",
        "ada@example..test",
        "x" * 260 + "@example.test",
    ],
)
async def test_unusable_email_shapes_are_refused_before_any_work(
    service: RegistrationService, db: SqliteDatabase, email: str
) -> None:
    with pytest.raises(InvalidRequestError):
        await service.register(email, PW, policy=OPEN, ip=IP)
    assert user_count(db) == 0


@pytest.mark.parametrize(
    "password",
    [
        "",
        "short",
        "x" * (MIN_PASSWORD_CHARS - 1),
        "x" * (passwords.MAX_PASSWORD_CHARS + 1),
        "\ud800" * 16,
    ],
    ids=["empty", "very-short", "one-under-floor", "over-cap", "lone-surrogate"],
)
async def test_unusable_passwords_are_refused_before_any_work(
    service: RegistrationService, db: SqliteDatabase, password: str
) -> None:
    with pytest.raises(InvalidRequestError):
        await service.register(EMAIL, password, policy=OPEN, ip=IP)
    assert user_count(db) == 0


def test_the_strength_floor_is_the_documented_one() -> None:
    """12 characters: NIST's floor is 8, and this is an open-registration box
    with a sandbox and a shared provider key. Pinned so a change is deliberate."""
    assert MIN_PASSWORD_CHARS == 12
    check_password_strength("x" * MIN_PASSWORD_CHARS)
    with pytest.raises(InvalidRequestError, match="at least 12"):
        check_password_strength("x" * (MIN_PASSWORD_CHARS - 1))


def test_refusal_messages_never_echo_the_password() -> None:
    """The message names the rule, never the value: bodies and logs must not
    carry what someone typed (§8.6)."""
    candidate = "sq1rmyst-acc0unt"
    with pytest.raises(InvalidRequestError) as excinfo:
        check_password_strength(candidate[: MIN_PASSWORD_CHARS - 1])
    assert "sq1rmyst" not in str(excinfo.value)
    assert str(MIN_PASSWORD_CHARS) in str(excinfo.value)


async def test_per_ip_attempt_window_returns_429_and_stores_nothing(
    service: RegistrationService, db: SqliteDatabase
) -> None:
    """The attempt bucket counts *attempts*, so a storm of invalid signups is
    itself what trips it — and none of them wrote a row."""
    policy = RegistrationPolicy(
        open=True,
        per_ip_hourly=2,
        per_ip_daily=10,
        default_max_concurrent_runs=1,
        default_daily_token_budget=1000,
    )
    await service.register("a@example.test", PW, policy=policy, ip=IP)  # 1st
    with pytest.raises(InvalidRequestError):  # 2nd: malformed, still an attempt
        await service.register("nope", PW, policy=policy, ip=IP)
    with pytest.raises(RateLimitedError) as excinfo:  # 3rd: window full
        await service.register("b@example.test", PW, policy=policy, ip=IP)
    assert excinfo.value.retry_after_s is not None and excinfo.value.retry_after_s > 0
    assert user_count(db) == 1
    # A malformed request could not have created anything anyway, and the
    # refused one costs no row either.
    assert rows(db, "SELECT COUNT(*) AS n FROM audit_log")[0]["n"] == 1


async def test_per_ip_daily_allowance_is_spent_only_on_success(
    clock: FakeClock,
    service: RegistrationService,
    db: SqliteDatabase,
    limiter: RateLimiter,
) -> None:
    """§8.11's second registration guard, and the plan's "不落库" requirement:
    refusals must not eat the daily allowance."""
    await service.register("a@example.test", PW, policy=OPEN, ip=IP)
    await service.register("b@example.test", PW, policy=OPEN, ip=IP)
    with pytest.raises(RateLimitedError, match="daily"):
        await service.register("c@example.test", PW, policy=OPEN, ip=IP)
    assert user_count(db) == 2

    # A refused attempt costs an hourly slot but not a daily one: once the
    # daily window rolls (the hourly one has long expired by then, so no reset
    # is needed), one account is still available.
    clock.advance(86401)
    outcome = await service.register("c@example.test", PW, policy=OPEN, ip=IP)
    assert user_count(db) == 3
    assert outcome.ip_accounts_today == 1


async def test_daily_allowance_is_per_source_address(
    service: RegistrationService, db: SqliteDatabase
) -> None:
    for i in range(OPEN.per_ip_daily):
        await service.register(f"a{i}@example.test", PW, policy=OPEN, ip="203.0.113.7")
    with pytest.raises(RateLimitedError):
        await service.register("other@example.test", PW, policy=OPEN, ip="203.0.113.7")
    # A different address still has its own allowance.
    await service.register("b@example.test", PW, policy=OPEN, ip="203.0.113.8")
    assert user_count(db) == OPEN.per_ip_daily + 1


async def test_a_missing_peer_address_shares_one_bucket(
    service: RegistrationService, db: SqliteDatabase
) -> None:
    """No client address means no per-IP key to hang limits on, so every such
    request shares one bucket — the failure direction is stricter, never open.
    The fabricated key must not land in `users.register_ip` either."""
    await service.register("a@example.test", PW, policy=OPEN, ip=None)
    await service.register("b@example.test", PW, policy=OPEN, ip="  ")
    with pytest.raises(RateLimitedError):
        await service.register("c@example.test", PW, policy=OPEN, ip=None)
    assert user_count(db) == 2
    assert {r["register_ip"] for r in rows(db, "SELECT register_ip FROM users")} == {
        None
    }
    assert {r["ip"] for r in audit_rows(db, "user_registered")} == {None}


async def test_duplicate_email_is_a_conflict(
    service: RegistrationService, db: SqliteDatabase
) -> None:
    await service.register(EMAIL, PW, policy=OPEN, ip=IP)
    with pytest.raises(ConflictError, match="already exists"):
        await service.register(EMAIL, PW, policy=OPEN, ip=IP)
    assert user_count(db) == 1
    # and case-insensitively, because the UNIQUE index says so
    with pytest.raises(ConflictError):
        await service.register("ADA@example.TEST", PW, policy=OPEN, ip=IP)
    assert user_count(db) == 1


async def test_the_unique_index_backstop_maps_to_the_same_conflict(
    service: RegistrationService, db: SqliteDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two signups of one address can pass the pre-check together; the INSERT's
    constraint is the authority, and it must not surface as a 500."""
    await service.register(EMAIL, PW, policy=OPEN, ip=IP)

    async def blind(self: UserRepo, email: str) -> bool:
        return False

    monkeypatch.setattr(UserRepo, "email_exists", blind)
    with pytest.raises(ConflictError, match="already exists"):
        await service.register(EMAIL, PW, policy=OPEN, ip=IP)
    assert user_count(db) == 1


async def test_normalization_trims_but_keeps_case(
    service: RegistrationService, db: SqliteDatabase
) -> None:
    """Case is preserved for display; uniqueness is the schema's NOCASE job."""
    outcome = await service.register("  Ada@Example.test ", PW, policy=OPEN, ip=IP)
    assert outcome.user.email == "Ada@Example.test"
    assert normalize_email("  a@b.example.test ") == "a@b.example.test"


async def test_policy_object_round_trips_for_an_operator(
    service: RegistrationService,
) -> None:
    assert OPEN.to_dict() == {
        "open": True,
        "per_ip_hourly": 3,
        "per_ip_daily": 2,
        "default_max_concurrent_runs": 1,
        "default_daily_token_budget": 200_000,
    }
