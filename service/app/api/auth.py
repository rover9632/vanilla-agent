"""`/auth/*` routes: login, logout, me, password (T3.2, §7).

Thin by construction — request in, service call, response plus a cookie out.
Everything with a security decision in it lives in
:mod:`app.auth.sessions` (and the evidence rows are written there, never here:
T2.6's boundary is that a handler cannot name an audited action, so this module
never references that layer — a guard test in tests/unit/test_db_audit.py
enforces it by name, which is also why the boundary is stated in prose).

Path/method pairs here must stay in step with the middleware's exemption list
in :mod:`app.auth.deps`: only `login` (and `register`, which T3.3 adds) is
reachable without a session. `me`, `logout` and `password` all require one —
§7 is explicit that a password change is authenticated or nothing, so there is
no email address in any body on this router.

Registration is **not** here (T3.3): it needs the `settings.registration`
gate, the per-IP daily quota, and the default quota columns from
`settings.yaml`, and none of that belongs on the session router.

Response models are the front end's contract (T5.3 generates TS from them).
`AuthUser` is built field by field from a `users` row, never via
`from_attributes`, so a future column — `pw_hash` is one — cannot leak into a
response by being added to the model.
"""

from __future__ import annotations

from collections.abc import Callable, Generator
from contextlib import contextmanager
from typing import Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel

from app.auth.csrf import csrf_cookie_header, new_csrf_token
from app.auth.deps import AuthedSession
from app.auth.passwords import PasswordDataError, PasswordInputError
from app.auth.registration import RegistrationPolicy, RegistrationService
from app.auth.sessions import LoginPolicy, SessionService, session_cookie_header
from app.config.schema import Settings
from app.core.errors import (
    AuthenticationError,
    InvalidRequestError,
    ServerError,
)
from app.db.users import User

#: `user_agent` is free-form client text; the column is unbounded TEXT and the
#: audit trail stores ip alongside, so cap what we persist per row.
MAX_USER_AGENT_CHARS = 256


@contextmanager
def auth_domain_errors() -> Generator[None]:
    """Map :mod:`app.auth.passwords`' domain failures onto §7's envelope.

    The crypto module intentionally raises non-``AppError`` types (its failure
    vocabulary is not HTTP's); this is the single seam where they become
    codes. A corrupt stored credential is a **500**: it is our incident, and
    flattening it to "wrong password" would tell the user to retry a login that
    can never succeed. Messages carry no credential material.
    """
    try:
        yield
    except PasswordDataError as exc:
        raise ServerError("stored credential is unreadable") from exc
    except PasswordInputError as exc:
        raise InvalidRequestError(str(exc)) from exc


# --- bodies / views -----------------------------------------------------------


class RegisterBody(BaseModel):
    """`POST /auth/register` (§7, open registration).

    Deliberately *with* a strength floor and *without* a session: registering
    creates an account, it does not authenticate one — §8.11's guardrails are
    about who may create an account, and the front end's next call is login.
    """

    email: str
    password: str


class LoginBody(BaseModel):
    """No length or format constraints here on purpose: a malformed or
    over-long credential must be a generic 401, not a 422 that grades the
    attacker's input. The bounds that matter are enforced in
    :mod:`app.auth.passwords` (which does no KDF work for them), and request
    size is capped at the transport layer (T5.2)."""

    email: str
    password: str


class PasswordChangeBody(BaseModel):
    """`current_password` is required even though the caller presents a valid
    session cookie: a stolen cookie must not become a password takeover."""

    current_password: str
    new_password: str


class AuthUser(BaseModel):
    """Identity + this account's own budget numbers.

    Deliberately absent, and that absence is the design: no `role` (ADR-004 —
    there is no application role to report), no credential columns, and no
    capability list — what the deployment lets you invoke is
    `GET /capabilities` (T1.8), which is the same for every user by construction
    (ADR-015). §7's "当前用户 + 能力位" resolves to *who I am, what my limits
    are, and when my session ends*.
    """

    user_id: str
    email: str
    status: Literal["active", "disabled"]
    created_at: str
    last_login_at: str | None
    max_concurrent_runs: int
    daily_token_budget: int


class RegisterResponse(BaseModel):
    """Identity only. No `ip_accounts_today` and no quota-cap echo: the 429 body
    already tells a caller when they are over the limit, and telling them how
    much room is left turns the guardrail into a probe."""

    user: AuthUser


class LoginResponse(BaseModel):
    user: AuthUser
    session_expires_at: str


class MeResponse(LoginResponse):
    """`GET /auth/me` — the same shape as a login response, because the front
    end's boot path is "me, or go to the login page"."""


class LogoutResponse(BaseModel):
    status: Literal["logged_out"] = "logged_out"
    # False when the row was already gone (double logout, or a password change
    # kicked it). Reported rather than hidden: the client cleared its cookie
    # either way, and this is a fact about the server, not a secret.
    was_live: bool


class PasswordChangeResponse(BaseModel):
    sessions_revoked: int


# --- assembly ------------------------------------------------------------------


def _client_ip(request: Request) -> str | None:
    """Peer address as the ASGI server reports it.

    No `X-Forwarded-For` trust here: behind a reverse proxy the *deployment*
    decides how to unwrap it (T13.6), and an app that believes a client-supplied
    header makes its own registration/login rate limits (§8.11) trivially
    bypassable.
    """
    return None if request.client is None else request.client.host


def _user_agent(request: Request) -> str | None:
    raw = request.headers.get("user-agent")
    if raw is None:
        return None
    return raw[:MAX_USER_AGENT_CHARS]


def _user_view(user: User) -> AuthUser:
    """Field by field, never `from_attributes`: a column added to `users` must
    not reach a response body by accident (§8.6's "don't serialize the row")."""
    return AuthUser(
        user_id=user.id,
        email=user.email,
        status=user.status,  # type: ignore[arg-type]  # schema CHECK == the Literal
        created_at=user.created_at,
        last_login_at=user.last_login_at,
        max_concurrent_runs=user.max_concurrent_runs,
        daily_token_budget=user.daily_token_budget,
    )


def _view(user: User, expires_at: str) -> MeResponse:
    return MeResponse(user=_user_view(user), session_expires_at=expires_at)


def registration_policy(settings: Settings) -> RegistrationPolicy:
    """The one mapping from config vocabulary to the auth layer's.

    Lives here (not in :mod:`app.auth.registration`) so the dependency direction
    stays app.api -> app.auth -> app.db: the HTTP layer is the only place that
    knows a config snapshot exists, and it hands policy across as plain data.
    """
    registration = settings.registration
    limits = settings.limits
    return RegistrationPolicy(
        open=registration.open,
        per_ip_hourly=registration.per_ip_rate,
        per_ip_daily=registration.per_ip_daily,
        default_max_concurrent_runs=limits.max_concurrent_runs,
        default_daily_token_budget=limits.per_user_daily_tokens,
    )


def login_policy(settings: Settings) -> LoginPolicy:
    """The one mapping from `settings.login` to the auth layer's bucket policy.

    Same dependency-direction reasoning as :func:`registration_policy`: the
    config value crosses into :mod:`app.auth.sessions` as plain data, so that
    module never imports the config layer. Built per request so a SIGHUP reload
    changes the next login's window without a restart.
    """
    login = settings.login
    return LoginPolicy(
        email_max_failed=login.email_max_failed,
        email_window_s=login.email_window_s,
        ip_max_failed=login.ip_max_failed,
        ip_window_s=login.ip_window_s,
    )


def build_router(
    auth: SessionService,
    *,
    registration: RegistrationService,
    get_policy: Callable[[], RegistrationPolicy],
    get_login_policy: Callable[[], LoginPolicy],
    secure_cookie: bool = True,
) -> APIRouter:
    """`/auth/*`: register, login, me, logout, password. Mount under the API
    prefix, and put :class:`app.auth.deps.SessionAuthMiddleware` in front of it —
    the exemption list there is what keeps login and register reachable without a
    session (§7). Both services are required arguments so a deployment cannot
    ship registration quietly disabled by forgetting a dependency.

    `get_policy` / `get_login_policy` are *callables*, not snapshots: the limits
    are read per request, so a SIGHUP reload changes the next signup or login
    without a restart (same reasoning as `app.api.capabilities`). T5.2 passes
    `lambda: registration_policy(store.current.settings)` and
    `lambda: login_policy(store.current.settings)`; tests pass literals.

    **CSRF (§8.3, T3.4)**: the three points that mint a session or boot a client
    — `login`, `register`, `me` — also issue the double-submit `vanilla_csrf`
    cookie, and `logout` clears it. The `CsrfMiddleware` (not here) is what
    *demands* the matching header on every later non-safe request; these
    handlers only hand the value across. Issuing it at `me` as well means a
    session predating T3.4 still gets a token on its next first-paint call.
    """
    router = APIRouter()

    @router.post("/auth/register", response_model=RegisterResponse, status_code=201)
    async def register(
        body: RegisterBody, request: Request, response: Response
    ) -> RegisterResponse:
        policy = get_policy()
        with auth_domain_errors():
            outcome = await registration.register(
                body.email, body.password, policy=policy, ip=_client_ip(request)
            )
        # Register does not log the client in (201 only — no session cookie),
        # but it does hand out the CSRF token: §8.3 names login/register/me as
        # the issuance points so the next call, whatever it is, has a token.
        response.headers.append(
            "Set-Cookie",
            csrf_cookie_header(new_csrf_token(), secure=secure_cookie),
        )
        return RegisterResponse(user=_user_view(outcome.user))

    @router.post("/auth/login", response_model=LoginResponse)
    async def login(
        body: LoginBody, request: Request, response: Response
    ) -> LoginResponse:
        with auth_domain_errors():
            issued = await auth.login(
                body.email,
                body.password,
                user_agent=_user_agent(request),
                ip=_client_ip(request),
                policy=get_login_policy(),
            )
        # The session cookie is the only bearer of the token: it appears in no
        # body, no other header, and no redirect target. The CSRF cookie is a
        # separate, JS-readable double-submit value (§8.3).
        response.headers.append(
            "Set-Cookie",
            session_cookie_header(
                issued.token, secure=secure_cookie, max_age_s=auth.ttl_s
            ),
        )
        response.headers.append(
            "Set-Cookie",
            csrf_cookie_header(new_csrf_token(), secure=secure_cookie),
        )
        return LoginResponse(
            user=_user_view(issued.user), session_expires_at=issued.expires_at
        )

    @router.get("/auth/me", response_model=MeResponse)
    async def me(
        response: Response,
        session: AuthedSession,
    ) -> MeResponse:
        user = await auth.current_user(session.principal)
        if user is None:
            # The session resolved a moment ago and the account is gone (deleted
            # out from under it, or a status change that raced the read). Treat
            # it as unauthenticated rather than inventing an identity.
            raise AuthenticationError("authentication required")
        # A safe method, yet an issuance point (§8.3): the front end calls /me on
        # first paint, so this is where an already-logged-in client picks up its
        # CSRF token before any later non-safe call.
        response.headers.append(
            "Set-Cookie",
            csrf_cookie_header(new_csrf_token(), secure=secure_cookie),
        )
        return _view(user, session.expires_at)

    @router.post("/auth/logout", response_model=LogoutResponse)
    async def logout(
        request: Request,
        response: Response,
        session: AuthedSession,
    ) -> LogoutResponse:
        was_live = await auth.logout(
            session.principal, session.session_id, ip=_client_ip(request)
        )
        response.headers.append(
            "Set-Cookie",
            session_cookie_header("", secure=secure_cookie, expires_now=True),
        )
        response.headers.append(
            "Set-Cookie",
            csrf_cookie_header("", secure=secure_cookie, expires_now=True),
        )
        return LogoutResponse(was_live=was_live)

    @router.post("/auth/password", response_model=PasswordChangeResponse)
    async def change_password(
        body: PasswordChangeBody,
        request: Request,
        session: AuthedSession,
    ) -> PasswordChangeResponse:
        with auth_domain_errors():
            revoked = await auth.change_password(
                session.principal,
                current_password=body.current_password,
                new_password=body.new_password,
                keep_session_id=session.session_id,
                ip=_client_ip(request),
            )
        return PasswordChangeResponse(sessions_revoked=revoked)

    return router
