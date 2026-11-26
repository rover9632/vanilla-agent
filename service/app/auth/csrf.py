"""CSRF double-submit cookie + gate (docs/plan.md T3.4, §8.3).

The mechanism, stated once so the rest of the module is obvious: every non-safe
request must carry an ``X-CSRF-Token`` header whose value equals the
``vanilla_csrf`` cookie the server issued to this browser. The server keeps no
copy of the token — the two halves are checked *against each other*, which is
what "double submit" means. A cross-site attacker can make the victim's browser
**send** the cookie (it is a normal cookie) but cannot **read** it to mirror the
value into a request header, because the cross-origin DOM boundary and
`SameSite=Lax` (§8.1) both forbid that. Lax already drops the cookie on a
cross-site POST, so the token is the second, independent check, not the only one.

**Residual risk, written down rather than glossed** (the codebase's habit): a
pure double-submit token is bound to nothing server-side, so an attacker who can
*set* a cookie in this jar (a subdomain cookie-tossing primitive) or run script
in the origin (XSS — which can both read the cookie and forge the header) defeats
it. v1's threat model for CSRF is the network cross-site request, and §8.3 names
Lax + double-submit as the accepted control for that. The session cookie stays
`HttpOnly`; only the CSRF cookie is JS-readable, precisely so the front end can
echo it — reading *this* one is not the credential.

**Exempt: `POST /auth/login` and `POST /auth/register`** (§8.3). Without the
carve-out a brand-new browser deadlocks. The token is issued on login/me/register
success, so the very first login would have to present a token that has not been
minted yet → permanent 403. login CSRF is low-harm here (an attacker can only log
a victim into the *attacker's own* account, never the victim's), and Lax already
stops a cross-site POST from carrying the victim's existing session.

**Order (§8.3): session → CSRF → route.** The session gate must run first so an
unauthenticated non-safe request answers **401, not 403**: the plan's
``POST /auth/password`` with no session is a §7 rejection (the exemption
whitelist does not cover it), and that has to win over the missing-token check.
Starlette runs the most-recently-added middleware outermost, so the assembly
installs CSRF *before* session — see the wiring note in the test app builder and
the T5.2 lifespan handoff.
"""

from __future__ import annotations

import hmac
import secrets
from typing import Final

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.errors import PermissionDeniedError

from .sessions import COOKIE_SAME_SITE

#: The double-submit cookie. Distinct from `COOKIE_NAME` (the session bearer)
#: and, crucially, **not HttpOnly** — the front end must read this one to echo
#: it back in `X-CSRF-Token`. Keeping the two cookies separately named is what
#: stops a "make CSRF cookie HttpOnly for tidiness" edit from silently
#: deadlocking every authenticated POST.
CSRF_COOKIE_NAME: Final = "vanilla_csrf"

#: The request header that must match the cookie on every non-safe request.
#: Lower-cased because ASGI header names arrive lower-cased.
CSRF_HEADER_NAME: Final = "x-csrf-token"

#: Methods that need no CSRF token. `OPTIONS` is here because a CORS preflight
#: carries no cookie by spec (and §8.3's exemption story assumes that).
SAFE_METHODS: Final[frozenset[str]] = frozenset({"GET", "HEAD", "OPTIONS"})

#: §8.3's CSRF exemptions as (method, path) against the *full* path — the
#: non-safe subset of the session whitelist (`/healthz` is a GET, so it never
#: appears here; it is refused by CSRF on the safe-method rule instead).
CSRF_EXEMPT: Final[frozenset[tuple[str, str]]] = frozenset(
    {("POST", "/api/v1/auth/login"), ("POST", "/api/v1/auth/register")}
)


def csrf_exempt_paths(prefix: str) -> frozenset[tuple[str, str]]:
    """Rebuild the CSRF exemption for a different mount prefix.

    Mirrors :func:`app.auth.deps.exempt_paths` so the two whitelists move
    together when the prefix moves — both derive from the same §7 endpoints, the
    CSRF list just drops the GET entry (safe methods are exempt everywhere).
    """
    clean = prefix.rstrip("/")
    return frozenset(
        {
            ("POST", f"{clean}/auth/login"),
            ("POST", f"{clean}/auth/register"),
        }
    )


def new_csrf_token() -> str:
    """A fresh double-submit value (256 bits, URL-safe).

    Not a secret in the credential sense — it is unguessable so an attacker
    cannot *guess* the header, which is the other half of why it must not be
    readable cross-origin. Re-issued on every login/me/register success, so a
    long-lived tab that has called `/auth/me` always has one.
    """
    return secrets.token_urlsafe(32)


def csrf_cookie_header(
    value: str,
    *,
    secure: bool,
    expires_now: bool = False,
) -> str:
    """Assemble the CSRF cookie's attributes in exactly one place (the
    session cookie's analogue is `app.auth.sessions.session_cookie_header`).

    Deliberately **no HttpOnly** — see :data:`CSRF_COOKIE_NAME`. No `Max-Age` on
    a live token: a browser-session cookie is right for something whose only job
    is to survive the current tab and be re-issued on the next `/auth/me`.
    `expires_now` clears it on logout (Max-Age=0 + the epoch `Expires` marker).
    """
    parts = [f"{CSRF_COOKIE_NAME}={value}", "Path=/", f"SameSite={COOKIE_SAME_SITE}"]
    if expires_now:
        parts.append("Max-Age=0")
        parts.append("Expires=Thu, 01 Jan 1970 00:00:00 GMT")
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


def _read_cookie(scope: Scope, name: str) -> str | None:
    """First matching cookie pair, no URL-decoding (the token is `token_urlsafe`
    and must not be mangled by an unquote pass)."""
    for raw_key, raw_value in scope.get("headers", ()):
        if raw_key.lower() != b"cookie":
            continue
        for pair in raw_value.decode("latin-1").split(";"):
            key, _, value = pair.strip().partition("=")
            if key == name:
                return value
    return None


def _read_header(scope: Scope, name: str) -> str | None:
    """First matching header value, ASGI-lower-cased."""
    want = name.encode("latin-1")
    for raw_key, raw_value in scope.get("headers", ()):
        if raw_key.lower() == want:
            return raw_value.decode("latin-1")
    return None


class CsrfMiddleware:
    """Pure-ASGI double-submit gate, installed *inside* the session gate.

    Fails closed: a non-safe, non-exempt request passes only when a non-empty
    cookie and a non-empty header are byte-equal. An empty/empty pair is
    explicitly refused (`not cookie or not header`) — `compare_digest("", "")`
    is True, so without that guard an attacker could send a blank CSRF cookie and
    a blank header and slip past.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        exempt: frozenset[tuple[str, str]] | None = None,
        api_prefix: str = "/api/v1",
    ) -> None:
        self._app = app
        # Same single derivation rule as the session gate: the set is built from
        # the prefix the caller says they mounted. CSRF_EXEMPT is the /api/v1
        # spelling, kept as the documented constant.
        self._exempt = exempt if exempt is not None else csrf_exempt_paths(api_prefix)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        method = scope["method"]
        if method in SAFE_METHODS or (method, scope["path"]) in self._exempt:
            await self._app(scope, receive, send)
            return

        cookie = _read_cookie(scope, CSRF_COOKIE_NAME)
        header = _read_header(scope, CSRF_HEADER_NAME)
        if not cookie or not header or not hmac.compare_digest(cookie, header):
            await self._reject(scope, receive, send)
            return
        await self._app(scope, receive, send)

    async def _reject(self, scope: Scope, receive: Receive, send: Send) -> None:
        """One 403 envelope from the same `AppError` a handler would raise, so a
        CSRF refusal is byte-identical to a §7 refusal in shape (§8.3's order is
        why it is 403 here and never 401: an unauthenticated request already got
        401 from the session gate, which runs first)."""
        exc = PermissionDeniedError("csrf token missing or incorrect")
        response = JSONResponse(status_code=exc.http_status, content=exc.to_payload())
        await response(scope, receive, send)
