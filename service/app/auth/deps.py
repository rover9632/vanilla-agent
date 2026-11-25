"""Session enforcement: the middleware gate and the handler dependencies (T3.2).

Two halves, one invariant — *no route has to remember to authenticate*.

**The gate** (:class:`SessionAuthMiddleware`) resolves the cookie in front of
every HTTP request except an explicit ``(method, path)`` whitelist, which is
§7's list verbatim: `POST /auth/login`, `POST /auth/register`,
`GET /healthz`. Not a path prefix, because a prefix rule turns every future
route under `/auth/` into an unauthenticated one. Everything else — including
`GET /auth/me`, `POST /auth/logout` and `POST /auth/password` (§7: changing a
password requires an authenticated principal, never an email in the body) —
gets a 401 envelope before its handler runs.

The failure direction is worth stating precisely, because it is what makes the
design safe to extend: if the whitelist ever stops matching (a mount prefix
change, a renamed path), the request is **refused**, not waved through. A
mistake here can break login; it cannot open data.

**The dependencies** (:func:`require_principal`, :func:`require_session`) hand
the already-resolved actor to handlers. They read our own scope key rather
than ``request.state`` so the contract does not depend on Starlette's
per-request state-copying semantics, and they raise 401 when the key is absent
— so a router mounted *without* the middleware fails closed too. That
redundancy is deliberate: the middleware is the gate, the dependency is the
proof a handler actually asked for an actor.

Not here (named so it does not get "forgotten"): CSRF (T3.4, which inserts
itself *after* this middleware per §8.3's order session → CSRF → route), and
CORS preflight. `OPTIONS` is skipped rather than answered here because a
preflight carries no cookie by spec and v1 serves the front end same-origin
(T5.4/T13.6); if a cross-origin deployment is ever wanted, the preflight
exemption and the `Access-Control-*` answers belong together in one reviewed
change, not split across milestones.
"""

from __future__ import annotations

from typing import Annotated, Final

from fastapi import Depends
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.errors import AuthenticationError
from app.core.principal import Principal

from .sessions import (
    COOKIE_NAME,
    ResolvedSession,
    SessionService,
    session_cookie_header,
)

#: Where the middleware parks the resolved session inside the ASGI scope. Our
#: own key on purpose (see module docstring).
SESSION_SCOPE_KEY: Final = "vanilla_session"

#: §7's exemption list, as (method, path) pairs against the *full* request path.
#: `/auth/register` is declared before the route exists (T3.3) because the
#: whitelist is a contract, not a consequence: the path is already fixed by §7.
AUTH_EXEMPT: Final[frozenset[tuple[str, str]]] = frozenset(
    {
        ("POST", "/api/v1/auth/login"),
        ("POST", "/api/v1/auth/register"),
        ("GET", "/healthz"),
    }
)


def exempt_paths(prefix: str) -> frozenset[tuple[str, str]]:
    """Rebuild the whitelist for a different mount prefix (tests, and T5.2's
    assembly if `/api/v1` ever moves). The healthz path is not prefixed — it
    is the one endpoint a load balancer probes without knowing the API version.
    """
    clean = prefix.rstrip("/")
    return frozenset(
        {
            ("POST", f"{clean}/auth/login"),
            ("POST", f"{clean}/auth/register"),
            ("GET", "/healthz"),
        }
    )


def _read_cookie(scope: Scope, name: str) -> str | None:
    """First match of a cookie pair, no URL-decoding (the token is
    `token_urlsafe` and must not be mangled by an unquote pass)."""
    for raw_key, raw_value in scope.get("headers", ()):
        if raw_key.lower() != b"cookie":
            continue
        for pair in raw_value.decode("latin-1").split(";"):
            key, _, value = pair.strip().partition("=")
            if key == name:
                return value
    return None


class SessionAuthMiddleware:
    """Pure-ASGI so it stays cheap and does not need a body buffer.

    `api_prefix` exists because the exemption set must be in the same path
    space as the routes; pass the prefix you mount the API under, or `""` when
    the middleware lives inside a mounted sub-application.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        auth: SessionService,
        secure_cookie: bool = True,
        exempt: frozenset[tuple[str, str]] | None = None,
        api_prefix: str = "/api/v1",
    ) -> None:
        self._app = app
        self._auth = auth
        self._secure = secure_cookie
        # One code path for both the default and an explicit prefix: the set is
        # derived from the prefix the caller says they mounted. AUTH_EXEMPT is
        # the /api/v1 spelling of it, kept as the documented constant.
        self._exempt = exempt if exempt is not None else exempt_paths(api_prefix)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] == "OPTIONS":
            await self._app(scope, receive, send)
            return
        if (scope["method"], scope["path"]) in self._exempt:
            await self._app(scope, receive, send)
            return

        token = _read_cookie(scope, COOKIE_NAME)
        if token is None:
            # No cookie at all: refuse without touching the read pool. This is
            # the common case for any unauthenticated crawler hitting a guarded
            # path, and it keeps `token` narrowed to str for the re-issue below.
            await self._reject(scope, receive, send)
            return
        resolved = await self._auth.resolve(token)
        if resolved is None:
            await self._reject(scope, receive, send)
            return

        # Removed in `finally` so the key cannot leak into a retried or
        # redirected call that happens to reuse this scope dict.
        scope[SESSION_SCOPE_KEY] = resolved
        try:
            if resolved.reissue:
                header = session_cookie_header(
                    token, secure=self._secure, max_age_s=self._auth.ttl_s
                ).encode("latin-1")

                async def send_with_cookie(message: Message) -> None:
                    if message["type"] == "http.response.start":
                        message = {
                            **message,
                            "headers": [*message["headers"], (b"set-cookie", header)],
                        }
                    await send(message)

                await self._app(scope, receive, send_with_cookie)
            else:
                await self._app(scope, receive, send)
        finally:
            scope.pop(SESSION_SCOPE_KEY, None)

    async def _reject(self, scope: Scope, receive: Receive, send: Send) -> None:
        """One 401 envelope, built from the same `AppError` the handlers would
        have raised so a rejected request is byte-identical to one refused in a
        handler (§7's contract, one shape)."""
        exc = AuthenticationError("authentication required")
        response = JSONResponse(status_code=exc.http_status, content=exc.to_payload())
        await response(scope, receive, send)


def session_of(request: Request) -> ResolvedSession | None:
    """The resolved session for this request, or None (exempt path, or no gate)."""
    return request.scope.get(SESSION_SCOPE_KEY)


def require_principal(request: Request) -> Principal:
    """The actor. FastAPI dependency: `Depends(require_principal)`.

    Fails closed with 401 if the gate did not run — which is also how this
    reads from a CLI/test that calls a handler without middleware, so the
    dependency never silently returns a guessed identity.
    """
    resolved = session_of(request)
    if resolved is None:
        raise AuthenticationError("authentication required")
    return resolved.principal


def require_session(request: Request) -> ResolvedSession:
    """The actor *and* their session row — what logout needs (it revokes this
    one session, not "all of the user's cookies")."""
    resolved = session_of(request)
    if resolved is None:
        raise AuthenticationError("authentication required")
    return resolved


#: FastAPI's recommended dependency form, exported so a route takes a plain
#: parameter (and the ``Depends`` call stays out of argument defaults, which the
#: lint gate flags). ``AuthedPrincipal`` is what T5.x's thread/run routes want;
#: ``AuthedSession`` is for handlers that also need the session id (logout,
#: password change). Both fail closed if this middleware did not run.
AuthedPrincipal = Annotated[Principal, Depends(require_principal)]
AuthedSession = Annotated[ResolvedSession, Depends(require_session)]
