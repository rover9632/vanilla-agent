"""Open registration: policy, guardrails, account creation (docs/plan.md T3.3).

§13-D3 decided that anyone may create an account: no invite code, no
first-account privilege, no bootstrap-admin path — the operator with a shell is
the only privileged principal, and everything the app can do for a new account
is what every account can do (ADR-004, ADR-015). What makes that survivable is
this module's ordering, and the order *is* the security property:

1. **Is registration even on?** (`settings.registration.open=false` → 403).
   Checked first because it costs nothing and it is the one switch an operator
   reaches for at 3am when the signups are abnormal.
2. **Per-IP attempt window** (`per_ip_rate` per hour) — consumed up front,
   before validation and before the scrypt run, so a flood costs neither 64 MiB
   per request nor an unbounded number of free probes. Malformed requests count
   too: a limit that only accepts well-formed ones can be dodged by being wrong.
3. **Is the input usable at all?** Email shape, then password strength — before
   any crypto or DB write, so a rejected request is cheap to serve.
4. **Per-IP daily account budget** (`per_ip_daily`) — checked here, consumed
   only after the row exists. The plan's "超限 429 且不落库" is exactly this
   split: a refused signup must not eat tomorrow's allowance.
5. **Create**, then spend the daily unit, then audit `user_registered`.

The password floor (:data:`MIN_PASSWORD_CHARS`) is the one piece of strength
policy in the system, and it lives here rather than in
:mod:`app.auth.passwords` on purpose: the crypto module decides what is
*unusable* (empty, over-long, unencodable — a hash-shape question), this module
decides what is *not worth storing* (a product decision about an account that
can rent a sandbox). It is not in `settings.yaml`: a deployment that loosens it
would loosen the one control scrypt's cost cannot compensate for, so changing
it is a code change with a reviewer.

Email handling is deliberately shallow: shape + length + no whitespace, no
`email-validator` dependency, no DNS/MX lookup, no deliverability claim.
Verifying that an address is real is §13.2-Q9's open question for public
deployment, and the answer to it is not a regex.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Final

from app.core.errors import (
    ConflictError,
    InvalidRequestError,
    PermissionDeniedError,
    RateLimitedError,
)
from app.core.principal import Principal
from app.core.ratelimit import RateLimiter
from app.db.audit import AuditAction, AuditRepo
from app.db.sqlite import SqliteDatabase
from app.db.users import User, UserRepo

from . import passwords

#: The floor below which a password is not stored. 12 characters: NIST SP
#: 800-63B's minimum is 8, and this is an open-registration service where one
#: guessed account buys a sandbox plus a share of one global provider key.
MIN_PASSWORD_CHARS: Final = 12

#: RFC 5321's limit for a path; longer is not an address anyone can receive at.
MAX_EMAIL_CHARS: Final = 254

#: §8.11's two registration windows, in seconds. Named so the route's policy
#: mapping and the limiter's buckets agree without re-reading the plan.
ATTEMPT_WINDOW_S: Final = 3600.0
DAILY_WINDOW_S: Final = 86400.0

#: Bucket names (a restart clears them — see app.core.ratelimit).
ATTEMPT_BUCKET: Final = "register_attempt"
DAILY_BUCKET: Final = "register_day"

#: An unauthenticated request with no peer address (a misconfigured proxy, a
#: local socket without credentials) shares one bucket rather than getting an
#: unlimited one: the failure direction is "stricter", never "open".
UNKNOWN_PEER: Final = "unknown-peer"


@dataclass(frozen=True)
class RegistrationPolicy:
    """The `settings.registration` + `settings.limits` slice this flow needs.

    Built by the HTTP layer from the live snapshot (``snapshot.settings``
    carries `registration` and `limits`), so a SIGHUP reload changes the next
    request's numbers without restarting — and so this module never imports the
    config layer: the dependency direction is app.api → app.auth → app.db, with
    config values handed across it as plain data.
    """

    open: bool
    per_ip_hourly: int
    per_ip_daily: int
    default_max_concurrent_runs: int
    default_daily_token_budget: int

    def to_dict(self) -> dict[str, object]:
        """Operator-visible form for the audit row and `config-check` output."""
        return {
            "open": self.open,
            "per_ip_hourly": self.per_ip_hourly,
            "per_ip_daily": self.per_ip_daily,
            "default_max_concurrent_runs": self.default_max_concurrent_runs,
            "default_daily_token_budget": self.default_daily_token_budget,
        }


@dataclass(frozen=True)
class RegistrationOutcome:
    """What a created account is, plus the fact the caller needs for its 201."""

    user: User
    principal: Principal
    #: Accounts this source IP has created in the current day, including this one.
    ip_accounts_today: int


def normalize_email(email: str) -> str:
    """Trim, shape-check, and return the address to store.

    Raises :class:`~app.core.errors.InvalidRequestError` (400) — a bad address
    is a client mistake, not a credential question, and saying so is not an
    enumeration risk at registration (nobody has to exist yet).

    Uniqueness, by contrast, is the schema's job: `users.email` is
    `UNIQUE COLLATE NOCASE`, so case-folded duplicates collide whether or not
    this function agrees with them.
    """
    cleaned = email.strip()
    if not cleaned:
        raise InvalidRequestError("email is required")
    if len(cleaned) > MAX_EMAIL_CHARS:
        raise InvalidRequestError(f"email must be at most {MAX_EMAIL_CHARS} characters")
    if any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in cleaned):
        raise InvalidRequestError("email must not contain whitespace")
    local, at, domain = cleaned.partition("@")
    if not at or "@" in domain or not local or not domain:
        raise InvalidRequestError("email must look like local@example.com")
    labels = domain.split(".")
    if len(labels) < 2 or not all(labels) or any(len(l) > 63 for l in labels):
        raise InvalidRequestError("email domain is not valid")
    if not labels[-1].isascii() or not labels[-1].isalpha() or len(labels[-1]) < 2:
        raise InvalidRequestError("email domain must end with a letter TLD")
    return cleaned


def check_password_strength(password: str) -> None:
    """The strength floor, and the crypto module's input bounds as a 400.

    Messages name the rule, never the value: a response body is logged, and an
    echoed password is a secret in the log pipeline (§8.6).
    """
    if not password:
        raise InvalidRequestError("password is required")
    if len(password) < MIN_PASSWORD_CHARS:
        raise InvalidRequestError(
            f"password must be at least {MIN_PASSWORD_CHARS} characters"
        )
    if len(password) > passwords.MAX_PASSWORD_CHARS:
        raise InvalidRequestError(
            f"password must be at most {passwords.MAX_PASSWORD_CHARS} characters"
        )
    try:
        password.encode("utf-8")
    except UnicodeEncodeError:
        raise InvalidRequestError("password must be encodable as UTF-8") from None


class RegistrationService:
    """Creates accounts under §8.11's guardrails.

    The route does the HTTP mapping; this class raises §7's `AppError`
    subclasses directly (403 closed / 400 bad input / 409 duplicate / 429 over
    limit) because each of those *is* the answer, not an intermediate signal —
    and because the same class is what a future CLI or test drives.
    """

    def __init__(
        self,
        db: SqliteDatabase,
        *,
        users: UserRepo | None = None,
        audit: AuditRepo | None = None,
        limiter: RateLimiter | None = None,
    ) -> None:
        self._users = users if users is not None else UserRepo(db)
        self._audit = audit if audit is not None else AuditRepo(db)
        self._limiter = limiter if limiter is not None else RateLimiter()

    async def register(
        self, email: str, password: str, *, policy: RegistrationPolicy, ip: str | None
    ) -> RegistrationOutcome:
        peer = UNKNOWN_PEER if ip is None or not ip.strip() else ip.strip()

        if not policy.open:
            raise PermissionDeniedError(
                "registration is closed on this deployment"
                " (settings.registration.open=false)"
            )
        # The attempt window is consumed *before* validation: a limit that only
        # counts well-formed requests can be probed for free by sending
        # malformed ones, and the whole point of §8.11(a) is that a source
        # address gets a bounded number of shots per hour.
        attempt = self._limiter.take(
            ATTEMPT_BUCKET,
            peer,
            capacity=policy.per_ip_hourly,
            window_s=ATTEMPT_WINDOW_S,
        )
        if not attempt.allowed:
            raise RateLimitedError(
                "too many registration attempts from this address",
                retry_after_s=attempt.retry_after_s,
            )
        address = normalize_email(email)
        check_password_strength(password)

        daily = self._limiter.check(
            DAILY_BUCKET,
            peer,
            capacity=policy.per_ip_daily,
            window_s=DAILY_WINDOW_S,
        )
        if not daily.allowed:
            # No KDF, no row, no daily unit consumed.
            raise RateLimitedError(
                "this address has created its daily account allowance",
                retry_after_s=daily.retry_after_s,
            )

        # Friendly duplicate first (a clear 409 instead of a raw constraint
        # name); the INSERT's IntegrityError below is the race-safe backstop,
        # because "checked then inserted" is not atomic against a concurrent
        # signup of the same address.
        if await self._users.email_exists(address):
            raise ConflictError("an account already exists for this email")

        record = passwords.hash_password(password)  # after the rate gates, not before
        try:
            user = await self._users.create(
                email=address,
                pw_hash=record.pw_hash,
                pw_alg=record.pw_alg,
                max_concurrent_runs=policy.default_max_concurrent_runs,
                daily_token_budget=policy.default_daily_token_budget,
                register_ip=peer if peer != UNKNOWN_PEER else None,
            )
        except sqlite3.IntegrityError as exc:
            raise ConflictError("an account already exists for this email") from exc

        spent = self._limiter.record(
            DAILY_BUCKET,
            peer,
            capacity=policy.per_ip_daily,
            window_s=DAILY_WINDOW_S,
        )
        ip_accounts_today = policy.per_ip_daily - spent.remaining
        await self._audit.record(
            AuditAction.USER_REGISTERED,
            principal=user.principal,
            target=user.id,
            # The quota columns are not a secret to their owner and are exactly
            # what an operator needs when comparing two registrations.
            detail={
                "daily_token_budget": user.daily_token_budget,
                "max_concurrent_runs": user.max_concurrent_runs,
                "ip_accounts_today": ip_accounts_today,
            },
            ip=peer if peer != UNKNOWN_PEER else None,
        )
        return RegistrationOutcome(
            user=user,
            principal=user.principal,
            ip_accounts_today=ip_accounts_today,
        )
