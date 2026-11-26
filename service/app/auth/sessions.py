"""Cookie-session service: issue → resolve → slide → revoke (T3.2, §8.1).

This is the auth *service*, not a route module: it owns the credential flow,
mints and hashes tokens, decides when a row is renewed, and writes the audit
rows. The HTTP layer (:mod:`app.api.auth`) only translates a request into a
call here and a result into a cookie plus a response model — that split is
what keeps T2.6's boundary ("no handler may name an audit action", audit is
imported by services) true in code.

Token model (§8.1, ADR-004):

    raw token   ``secrets.token_urlsafe(32)`` — the only thing the browser keeps
    stored      ``sha256(raw)`` in ``sessions.token_hash``: a DB dump is not a
                credential list, and lookup is an exact match on the digest
    revocation  ``DELETE`` — there is no revoked flag that someone could forget

So a token is an unstructured bearer secret, and "is this request
authenticated?" is one question with one answer site:
:meth:`SessionService.resolve`, whose underlying query JOINs ``users`` on
``status = 'active'``. Disabling an account therefore kills its live sessions
at *resolution* time, not merely at login — which is the plan's T3.2 gate, and
it holds because no caller can reach a session row except through it.

Sliding expiry. ``ttl`` arrives from ``SESSION_TTL_DAYS`` (default 30, §8.1);
the cookie's ``Max-Age`` is written from the same number, so the browser copy
and the server row agree within one request. A request writes only when:

  * less than half the window remains → extend ``expires_at`` and re-issue the
    cookie (an actively used session never expires mid-use; an abandoned one
    dies on schedule), or
  * ``last_seen_at`` is older than the granularity floor → refresh it, so ops
    get a usable "last seen" without a write per request.

Everything else is a read. In front of every HTTP request, that keeps the
single writer thread at roughly two touches per session per window — which is
the reason the rule exists.

Deliberate non-features: no token rotation on use (sliding *expiry* is what
§8.1 asks for, and rotation would break concurrent tabs for no stated gain —
rotation on privilege change does happen: a password change revokes every other
session); no CSRF token (that is the double-submit cookie in
:mod:`app.auth.csrf`, never a session concern); no device naming (the row
already carries user_agent/ip, the UI is T5.4). Login *is* rate limited
(T3.4): :meth:`SessionService.login` consults two failed-login buckets (§8.1)
before it does any KDF, so the failed-login audit writes below are bounded by
construction.
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final, NoReturn

from app.core import clock as clock_mod
from app.core.errors import AuthenticationError, NotFoundError, RateLimitedError
from app.core.principal import Principal
from app.core.ratelimit import RateLimiter
from app.db.audit import AuditAction, AuditRepo
from app.db.sessions import SessionRepo, issue_sync, revoke_all_sync
from app.db.sqlite import SqliteDatabase
from app.db.users import User, UserRepo, apply_password_sync, stamp_login_sync

from . import passwords
from .registration import UNKNOWN_PEER

#: §8.1/§7: the cookie name is part of the contract with the front end (T5.4).
COOKIE_NAME: Final = "vanilla_session"
#: SameSite=Lax, not Strict: the login redirect and a top-level link back into
#: the app must still carry the session (§8.3 relies on Lax for the CSRF story).
COOKIE_SAME_SITE: Final = "Lax"
#: Every login failure answers with this one string. Unknown account, wrong
#: password and disabled account are deliberately indistinguishable on an
#: open-registration surface (§8.11).
GENERIC_LOGIN_FAILURE: Final = "invalid email or password"

#: §8.1's two login buckets. Named apart from `registration`'s buckets (§8.11)
#: so a password-guess storm and a signup flood cannot starve each other. The
#: buckets count *failures*: a success clears the account bucket and never
#: touches the address one (see :meth:`SessionService.login`).
LOGIN_EMAIL_BUCKET: Final = "login_email"
LOGIN_IP_BUCKET: Final = "login_ip"


@dataclass(frozen=True)
class LoginPolicy:
    """The `settings.login` slice this flow needs (T3.4, §8.1).

    Carried across the app.api → app.auth boundary as plain data, exactly like
    :class:`app.auth.registration.RegistrationPolicy`, so this module never
    imports the config layer. `None` capacity windows are not a thing: the
    limits are required numbers, and a deployment with no login throttle is a
    deployment that passes `policy=None` to :meth:`SessionService.login` (a
    service-level escape hatch for tests that drive the crypto/session flow and
    do not want lockout interference) — never a config that reads as zero.
    """

    email_max_failed: int
    email_window_s: float
    ip_max_failed: int
    ip_window_s: float

    def to_dict(self) -> dict[str, object]:
        """Operator-visible form for `config dump` and the audit trail."""
        return {
            "email_max_failed": self.email_max_failed,
            "email_window_s": self.email_window_s,
            "ip_max_failed": self.ip_max_failed,
            "ip_window_s": self.ip_window_s,
        }


def _login_email_key(email: str) -> str:
    """The account bucket key: trim + case-fold, so casing/whitespace variants
    of the same claimed address cannot dodge the lockout. `users.email` is
    `UNIQUE COLLATE NOCASE`, so this matches how the lookup folds it too."""
    folded = email.strip().lower()
    return folded or UNKNOWN_PEER


def _login_peer_key(ip: str | None) -> str:
    """The address bucket key. No peer address (a misconfigured proxy) shares
    one bucket rather than getting an unlimited one — the failure direction is
    'stricter', never 'open' (§8.11's rule, reused for login)."""
    return UNKNOWN_PEER if ip is None or not ip.strip() else ip.strip()


def new_session_token() -> str:
    """The raw bearer token (256 bits, URL-safe base64)."""
    return secrets.token_urlsafe(32)


def session_token_hash(token: str) -> str:
    """What the ``sessions`` table stores. Runs on every request, so it is
    deliberately cheap — a KDF belongs to passwords, not to lookup."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat()


def _parse(text: str) -> datetime:
    """Read back a timestamp written by :func:`app.db._common.now_iso`.

    Comparison anywhere else in the codebase is lexical (ISO-8601 with
    fixed-width fields sorts correctly as text); here we need the
    *difference*, so we parse. A foreign format raises ValueError, which
    surfaces as a 500 rather than silently treating a session as eternal.
    """
    return datetime.fromisoformat(text).astimezone(UTC)


def session_cookie_header(
    value: str,
    *,
    secure: bool,
    max_age_s: int | None = None,
    expires_now: bool = False,
) -> str:
    """Assemble the §8.1 attribute set in exactly one place.

    The login route (setting it) and the auth middleware (re-issuing it on a
    slide, where only a raw header append is available) both call this, so the
    two writers of the cookie cannot drift. ``expires_now`` clears it: Max-Age=0
    plus the epoch ``Expires`` marker that older clients still look for.
    """
    parts = [f"{COOKIE_NAME}={value}", "Path=/", "HttpOnly"]
    if expires_now:
        parts.append("Max-Age=0")
        parts.append("Expires=Thu, 01 Jan 1970 00:00:00 GMT")
    elif max_age_s is not None:
        parts.append(f"Max-Age={max_age_s}")
    parts.append(f"SameSite={COOKIE_SAME_SITE}")
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


@dataclass(frozen=True)
class IssuedSession:
    """What a successful login hands the HTTP layer."""

    token: str
    session_id: str
    user: User
    expires_at: str

    @property
    def principal(self) -> Principal:
        return self.user.principal


@dataclass(frozen=True)
class ResolvedSession:
    """A session that survived resolution."""

    principal: Principal
    session_id: str
    expires_at: str
    #: The row was extended on this request, so the caller MUST re-issue
    #: Set-Cookie — otherwise the browser copy expires while the server row is
    #: still live, and the user is logged out early.
    reissue: bool


class SessionService:
    """Everything the `/auth/*` routes need, minus the HTTP vocabulary.

    Failure contract: this module speaks HTTP's vocabulary only where it owns
    the decision — :class:`~app.core.errors.AuthenticationError` (401) for a
    bad credential, and :class:`~app.core.errors.NotFoundError` for an account
    that vanished mid-request. The two password-domain failures pass through
    untranslated for the route to map once
    (:func:`app.api.auth.auth_domain_errors`): a corrupt stored credential
    raises
    :class:`~app.auth.passwords.PasswordDataError` → 500, because an operator
    incident flattened into "wrong password" wastes the user's day; a
    structurally unusable new password raises
    :class:`~app.auth.passwords.PasswordInputError` → 400.
    """

    def __init__(
        self,
        db: SqliteDatabase,
        *,
        ttl_s: int,
        users: UserRepo | None = None,
        sessions: SessionRepo | None = None,
        audit: AuditRepo | None = None,
        slide_at_remaining_s: int | None = None,
        last_seen_granularity_s: int | None = None,
        limiter: RateLimiter | None = None,
    ) -> None:
        if ttl_s < 1:
            raise ValueError(f"ttl_s must be >= 1 (got {ttl_s})")
        self._db = db
        self._users = users if users is not None else UserRepo(db)
        self._sessions = sessions if sessions is not None else SessionRepo(db)
        self._audit = audit if audit is not None else AuditRepo(db)
        # Shared instance with the caller's RegistrationService at assembly
        # (T5.2): the buckets are namespaced, so one limiter holds register_*
        # and login_* without collision, and reload can `reset(bucket)` both.
        self._limiter = limiter if limiter is not None else RateLimiter()
        self._ttl_s = ttl_s
        self._slide_at = (
            ttl_s // 2 if slide_at_remaining_s is None else slide_at_remaining_s
        )
        if not 1 <= self._slide_at <= ttl_s:
            raise ValueError("slide_at_remaining_s must be within 1..ttl_s")
        self._granularity = (
            min(3600, max(1, ttl_s // 4))
            if last_seen_granularity_s is None
            else last_seen_granularity_s
        )

    @property
    def ttl_s(self) -> int:
        """The configured lifetime, for the cookie's ``Max-Age``."""
        return self._ttl_s

    # --- login / logout ---------------------------------------------------------

    async def login(
        self,
        email: str,
        password: str,
        *,
        user_agent: str | None = None,
        ip: str | None = None,
        policy: LoginPolicy | None = None,
    ) -> IssuedSession:
        """Authenticate and mint a session, or raise the generic 401 (429 when
        the §8.1 failure buckets say "stop").

        Three properties worth their cost:

        * Unknown account, wrong password and disabled account are
          indistinguishable in the response, and the first two do the *same
          work* — :func:`app.auth.passwords.verify_missing_user` keeps an
          enumeration probe from being timing-visible.
        * A disabled account never reaches its own credential row: the status
          check precedes verification (so no password is even tested against a
          closed account, corrupt or not), and the KDF is burned anyway.
        * The parameter-upgrade write rides in the same transaction as
          ``last_login_at`` and the session insert — a login either fully lands
          or fully does not.

        The failure buckets (§8.1) gate *before* any of that, and are spent only
        on a credential failure:
          - consulted up front with :meth:`RateLimiter.check`, so a locked account
            or a spraying address costs neither a scrypt nor a DB read — the
            guard's whole purpose is to bound the 64 MiB the KDF would otherwise
            pay per guess, and the failed-login ``audit_log`` row's rate;
          - spent on each of the three credential-failure paths, so "5 consecutive
            failures lock" counts *rejected passwords*, not requests that errored
            for other reasons;
          - **not** spent on a 500 (``PasswordDataError``): our incident must not
            burn the account's lockout budget and then tell the user to keep
            retrying a login that can never succeed;
          - cleared on success for the account bucket (:meth:`RateLimiter.forget`)
            so the count is consecutive; the address bucket is left to decay,
            because one login from a busy NAT must not launder a spray.

        `policy=None` disables all bucket logic — the service-level tests that
        drive the crypto/session flow use it, so they never trip a lockout.

        The audit row is written *after* the success transaction: an audit failure
        must not un-authenticate someone who just proved their password, and
        ``AuditRepo`` logs such a failure loudly on its own path.
        """
        email_key = _login_email_key(email)
        peer = _login_peer_key(ip)
        if policy is not None:
            self._guard_login(email_key, peer, policy)

        try:
            user = await self._users.get_by_email(email)
        except ValueError:
            # A malformed claim (empty, embedded whitespace) is not a lookup
            # key. Answer exactly as an unknown account would: the caller knows
            # what they sent, so this shorter path reveals nothing to anyone
            # else, and the KDF is still burned in the branch below.
            user = None
        if user is None:
            passwords.verify_missing_user(password)
            await self._login_failure(
                email_key, peer, ip=ip, policy=policy, reason="unknown_account"
            )
        if not user.is_active:
            passwords.verify_missing_user(password)
            await self._login_failure(
                email_key, peer, ip=ip, policy=policy, reason="account_not_active"
            )

        record = passwords.PasswordRecord(pw_hash=user.pw_hash, pw_alg=user.pw_alg)
        check = passwords.check_password(password, record)  # PasswordDataError possible
        if not check.ok:
            await self._login_failure(
                email_key, peer, ip=ip, policy=policy, reason="credentials"
            )

        # Success: the account's consecutive-failure count resets. The address
        # bucket is deliberately untouched (see the docstring).
        if policy is not None:
            self._limiter.forget(LOGIN_EMAIL_BUCKET, email_key)

        principal = user.principal
        token = new_session_token()
        now = clock_mod.now()
        expires_at = _iso(now + timedelta(seconds=self._ttl_s))
        upgraded = check.needs_rehash
        new_record = passwords.hash_password(password) if upgraded else None
        session_id = await self._db.write(
            lambda conn: _apply_login_write(
                conn,
                user_id=principal.user_id,
                token=token,
                now=_iso(now),
                expires_at=expires_at,
                user_agent=user_agent,
                ip=ip,
                new_record=new_record,
            )
        )
        await self._audit.record(
            AuditAction.LOGIN,
            principal=principal,
            target=user.id,
            detail={"session_id": session_id, "params_upgraded": upgraded},
            ip=ip,
        )
        return IssuedSession(
            token=token, session_id=session_id, user=user, expires_at=expires_at
        )

    async def logout(
        self, principal: Principal, session_id: str, *, ip: str | None = None
    ) -> bool:
        """Revoke this session. Idempotent: False when the row is already gone
        (double logout, or a password change kicked it in between)."""
        revoked = await self._sessions.revoke(principal, session_id)
        await self._audit.record(
            AuditAction.LOGOUT,
            principal=principal,
            target=principal.user_id,
            detail={"session_id": session_id, "was_live": revoked},
            ip=ip,
        )
        return revoked

    # --- resolution (the auth gate in front of every request) -------------------

    async def resolve(self, token: str | None) -> ResolvedSession | None:
        """Turn a cookie value into an actor, or None.

        None is the answer for: no cookie, a digest with no live row, an
        expired row, and a **disabled or deleted account** — the last one
        because the repo's JOIN requires ``status = 'active'`` (see module
        docstring). The raw token is never compared, logged, or passed on: the
        digest is computed here and handed down, and nothing downstream can
        recover the token from what is returned.
        """
        if not token:
            return None
        session = await self._sessions.resolve(session_token_hash(token))
        if session is None:
            return None
        principal = session.principal
        now = clock_mod.now()
        expires_at = _parse(session.expires_at)
        remaining_s = (expires_at - now).total_seconds()
        if remaining_s <= 0:  # expired between the read and the clock read
            return None
        reissue = remaining_s <= self._slide_at
        seen = _parse(session.last_seen_at)
        stale_seen = (now - seen).total_seconds() >= self._granularity
        if not (reissue or stale_seen):
            return ResolvedSession(
                principal=principal,
                session_id=session.id,
                expires_at=session.expires_at,
                reissue=False,
            )
        new_expires = _iso(now + timedelta(seconds=self._ttl_s)) if reissue else None
        touched = await self._sessions.touch(
            principal,
            session.id,
            last_seen_at=_iso(now),
            expires_at=new_expires,
        )
        if not touched:
            # The row vanished between resolve and touch (logout or a password
            # change in flight). Honor it: this request is not authenticated.
            return None
        return ResolvedSession(
            principal=principal,
            session_id=session.id,
            expires_at=new_expires if new_expires is not None else session.expires_at,
            reissue=reissue,
        )

    # --- credential change ------------------------------------------------------

    async def change_password(
        self,
        principal: Principal,
        *,
        current_password: str,
        new_password: str,
        keep_session_id: str | None = None,
        ip: str | None = None,
    ) -> int:
        """Verify the current password, store the new one, kick every other
        session. Returns how many were revoked.

        Proving the *current* password is required even though the caller
        already holds a session: a stolen cookie must not become a password
        takeover (and the answer distinguishes "current password wrong" — the
        caller is authenticated, so telling them is not an enumeration leak,
        it is the only way they can fix it).

        Revoking the other sessions is the point, not a courtesy: if the
        attacker had a session, changing the password must end it. The current
        session survives (when ``keep_session_id`` is given) so the user is not
        logged out of the device that just authenticated.

        Raises :class:`~app.auth.passwords.PasswordInputError` for a new
        password this module refuses to store, and
        :class:`~app.core.errors.NotFoundError` if the account vanished.
        """
        user = await self._users.get(principal)
        if user is None:
            raise NotFoundError("user not found")
        record = passwords.PasswordRecord(pw_hash=user.pw_hash, pw_alg=user.pw_alg)
        if not passwords.verify_password(current_password, record):
            raise AuthenticationError("current password is incorrect")
        new_record = passwords.hash_password(new_password)  # raises PasswordInputError
        revoked = await self._db.write(
            lambda conn: _apply_password_write(
                conn,
                user_id=principal.user_id,
                record=new_record,
                keep_session_id=keep_session_id,
            )
        )
        await self._audit.record(
            AuditAction.PASSWORD_CHANGED,
            principal=principal,
            target=principal.user_id,
            # session ids are not secrets to their owner, but the count is all
            # the trail needs; keep detail small (§8.6 redaction applies anyway)
            detail={"sessions_revoked": revoked},
            ip=ip,
        )
        return revoked

    async def active_sessions(self, principal: Principal, *, limit: int = 50) -> int:
        """Count of this account's live sessions (the "other devices" number
        an account page shows; the rows themselves are T5.4's problem)."""
        return len(await self._sessions.list_active(principal, limit=limit))

    async def current_user(self, principal: Principal) -> User | None:
        """The caller's own row, for `GET /auth/me`.

        None means the account disappeared while its session was still live
        (a delete that raced the read) — the route turns that into a 401 rather
        than inventing an identity. There is no way to ask for *someone else's*
        row here: the only argument is a principal.
        """
        return await self._users.get(principal)

    # --- internals --------------------------------------------------------------

    async def _record_failure(self, *, ip: str | None, reason: str) -> None:
        """One anonymous ``login_failed`` row.

        Anonymous even when the account is known: failed-attempt history is
        operator evidence, and §8.2's rule is that a principal's audit view
        shows what *they* did — an attacker's guessing is not their trail.
        The per-IP login bucket (T3.4) is what bounds this write's rate.
        """
        await self._audit.record(
            AuditAction.LOGIN_FAILED,
            principal=None,
            detail={"reason": reason},
            ip=ip,
        )

    def _guard_login(self, email_key: str, peer: str, policy: LoginPolicy) -> None:
        """Refuse before any KDF/DB read when a failure bucket is exhausted.

        `check` (no side effect) is right here: a locked-out caller should not
        extend their own lockout by knocking, and the message distinguishes
        *which* guard fired (an operator reading the 429 can tell "this account
        is being guessed at" from "this address is spraying") without naming
        whether the account exists — both buckets key on claimed data, and the
        account bucket is spent only on a credential failure, so the very first
        guess against a real account behaves like any other.
        """
        email = self._limiter.check(
            LOGIN_EMAIL_BUCKET,
            email_key,
            capacity=policy.email_max_failed,
            window_s=policy.email_window_s,
        )
        if not email.allowed:
            raise RateLimitedError(
                "too many failed logins for this account",
                retry_after_s=email.retry_after_s,
            )
        ip = self._limiter.check(
            LOGIN_IP_BUCKET,
            peer,
            capacity=policy.ip_max_failed,
            window_s=policy.ip_window_s,
        )
        if not ip.allowed:
            raise RateLimitedError(
                "too many failed logins from this address",
                retry_after_s=ip.retry_after_s,
            )

    async def _login_failure(
        self,
        email_key: str,
        peer: str,
        *,
        ip: str | None,
        policy: LoginPolicy | None,
        reason: str,
    ) -> NoReturn:
        """Spend both failure buckets (when a policy is active), record the
        anonymous audit row, then raise the generic 401. One path so a new
        credential-failure branch cannot forget to count — the buckets and the
        audit trail stay in lockstep by construction.

        `take` consumes and respects capacity: the guard already refused anyone
        past it, so here `used < capacity` always holds and the hit is recorded.
        """
        if policy is not None:
            self._limiter.take(
                LOGIN_EMAIL_BUCKET,
                email_key,
                capacity=policy.email_max_failed,
                window_s=policy.email_window_s,
            )
            self._limiter.take(
                LOGIN_IP_BUCKET,
                peer,
                capacity=policy.ip_max_failed,
                window_s=policy.ip_window_s,
            )
        await self._record_failure(ip=ip, reason=reason)
        raise AuthenticationError(GENERIC_LOGIN_FAILURE)


def _apply_login_write(
    conn: sqlite3.Connection,
    *,
    user_id: str,
    token: str,
    now: str,
    expires_at: str,
    user_agent: str | None,
    ip: str | None,
    new_record: passwords.PasswordRecord | None,
) -> str:
    """Login's three writes as one transaction (fragments from the repos).

    One `now` for the whole transaction: two timestamps a microsecond apart
    would be harmless in production but make "issued and last-seen are the same
    instant" untestable under FakeClock.

    Order is stamps-then-session on purpose: if the session insert fails, the
    ``last_login_at``/password writes roll back with it, so a failed login can
    never leave "last login" newer than the last issued session.
    """
    stamp_login_sync(conn, user_id, now)
    if new_record is not None:
        apply_password_sync(
            conn,
            user_id,
            pw_hash=new_record.pw_hash,
            pw_alg=new_record.pw_alg,
        )
    return issue_sync(
        conn,
        user_id,
        token_hash=session_token_hash(token),
        expires_at=expires_at,
        last_seen_at=now,
        user_agent=user_agent,
        ip=ip,
    )


def _apply_password_write(
    conn: sqlite3.Connection,
    *,
    user_id: str,
    record: passwords.PasswordRecord,
    keep_session_id: str | None,
) -> int:
    """Password rewrite + the other sessions' deletion, atomically.

    Atomicity matters here specifically: a crash between the two would leave a
    "password changed" account whose attacker kept a live session.
    """
    apply_password_sync(conn, user_id, pw_hash=record.pw_hash, pw_alg=record.pw_alg)
    return revoke_all_sync(conn, user_id, except_session_id=keep_session_id)
