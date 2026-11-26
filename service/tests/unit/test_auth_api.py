"""End-to-end tests for the M3 auth surface (docs/plan.md T3.2).

Each test assembles just the piece under review the way the lifespan does —
error handlers, the session/CSRF middleware, and the `/auth/*` router under the
API prefix — rather than booting the whole app. T5.2's `app.main` is the full
assembly and has its own boot test; this file stays scoped to the auth slice so
a failure names the auth concern, not a global startup regression.

httpx's ASGITransport rather than starlette's TestClient, on purpose:
`SqliteDatabase` awaits futures created on the caller's event loop, and
TestClient runs each request in its own portal loop. One client, one loop, one
truth — and the async fixtures (`db`, `auth`) are already bound to it.

The plan's three gates for T3.2 are literal tests here: login → me → logout →
me 401; an expired cookie is refused; and an account disabled after it logged
in loses its live session immediately.
"""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi import APIRouter, FastAPI
from starlette.types import Message, Receive, Scope, Send

from app.api.auth import build_router
from app.auth import passwords
from app.auth.csrf import (
    CSRF_COOKIE_NAME,
    CSRF_EXEMPT,
    CsrfMiddleware,
    csrf_exempt_paths,
)
from app.auth.deps import (
    AUTH_EXEMPT,
    SESSION_SCOPE_KEY,
    AuthedPrincipal,
    SessionAuthMiddleware,
    exempt_paths,
)
from app.auth.registration import RegistrationPolicy, RegistrationService
from app.auth.sessions import COOKIE_NAME, LoginPolicy, SessionService
from app.core.clock import FakeClock, use_clock
from app.core.errors import install_error_handlers
from app.core.ratelimit import RateLimiter
from app.db.migrate import migrate_database
from app.db.sqlite import SqliteDatabase, open_connection
from app.db.users import UserRepo, set_status_sync

TTL_S = 30 * 86400
START = datetime(2026, 1, 1, tzinfo=UTC)
PW = "hunter2-correct-horse"
NEW_SIGNUP_PW = "a-long-enough-signup-passphrase"
#: A permissive-but-tight policy: small windows make the 429 gates testable in
#: a handful of requests instead of a hundred.
POLICY = RegistrationPolicy(
    open=True,
    per_ip_hourly=5,
    per_ip_daily=3,
    default_max_concurrent_runs=1,
    default_daily_token_budget=1000,
)
#: The shipped §8.1 default (5 consecutive per account) so the lockout gate is
#: testable in exactly five failures; window/floor are not what the test asserts.
LOGIN_POLICY = LoginPolicy(
    email_max_failed=5,
    email_window_s=900.0,
    ip_max_failed=10,
    ip_window_s=900.0,
)
NEW_PW = "a-brand-new-passphrase-π"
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
async def ada(db: SqliteDatabase) -> str:
    """An account created on the weak profile (so the upgrade path is live),
    returning its user id."""
    record = passwords.hash_password(PW, params=LEGACY)
    user = await UserRepo(db).create(
        email="ada@example.test",
        pw_hash=record.pw_hash,
        pw_alg=record.pw_alg,
        max_concurrent_runs=1,
        daily_token_budget=1000,
        register_ip="203.0.113.7",
    )
    return user.id


def make_app(
    db: SqliteDatabase,
    auth: SessionService | None = None,
    *,
    registration: RegistrationService | None = None,
    policy: RegistrationPolicy | None = None,
    login_policy_value: LoginPolicy | None = None,
    limiter: RateLimiter | None = None,
    secure_cookie: bool = False,
    with_middleware: bool = True,
    with_csrf: bool = False,
) -> FastAPI:
    """The T5.2 assembly, rebuilt per test: handlers + gate + services.

    Defaults exist for the test's sake only — production `build_router` makes
    the registration service and both policy getters required, so an assembly
    that forgets them does not build.

    **Middleware order (§8.3): session → CSRF → route.** Starlette runs the
    most-recently-added middleware outermost, so CSRF is added *before* session
    here: that puts session outermost (it executes first), which is what makes
    an unauthenticated non-safe POST answer 401 from the session gate rather than
    403 from CSRF. A shared `limiter` instance (default one per app) is handed to
    both services so the login and register buckets live side by side, namespaced
    by bucket name — exactly how T5.2 wires them.
    """
    limiter = limiter if limiter is not None else RateLimiter()
    auth = (
        auth if auth is not None else SessionService(db, ttl_s=TTL_S, limiter=limiter)
    )
    registration = (
        registration
        if registration is not None
        else RegistrationService(db, limiter=limiter)
    )
    effective = policy if policy is not None else POLICY
    effective_login = (
        login_policy_value if login_policy_value is not None else LOGIN_POLICY
    )
    app = FastAPI()
    install_error_handlers(app)
    router = build_router(
        auth,
        registration=registration,
        get_policy=lambda: effective,
        get_login_policy=lambda: effective_login,
        secure_cookie=secure_cookie,
    )

    probe = APIRouter()

    @probe.get("/probe")  # a stand-in for every T5.x route: dependency only
    async def probe_route(principal: AuthedPrincipal) -> dict[str, str]:
        return {"user_id": principal.user_id}

    # A stand-in for `POST /threads/{id}/messages` (T5.2) — non-safe, non-exempt,
    # so it is exactly the surface the CSRF gate governs.
    @probe.post("/probe/messages")
    async def probe_messages(principal: AuthedPrincipal) -> dict[str, str]:
        return {"user_id": principal.user_id, "accepted": "true"}

    app.include_router(router, prefix="/api/v1")
    app.include_router(probe, prefix="/api/v1")

    @app.get("/healthz")
    async def healthz() -> dict[str, bool]:
        return {"ok": True}

    if with_csrf:
        app.add_middleware(CsrfMiddleware)
    if with_middleware:
        app.add_middleware(
            SessionAuthMiddleware, auth=auth, secure_cookie=secure_cookie
        )
    return app


@pytest.fixture
async def client(db: SqliteDatabase, ada: str) -> AsyncIterator[httpx.AsyncClient]:
    auth = SessionService(db, ttl_s=TTL_S)
    app = make_app(db, auth)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver"
    ) as http:
        http.headers["user-agent"] = "pytest-agent"
        yield http


async def login(
    client: httpx.AsyncClient, password: str = PW, email: str = "ada@example.test"
) -> httpx.Response:
    return await client.post(
        "/api/v1/auth/login", json={"email": email, "password": password}
    )


def envelope(response: httpx.Response) -> dict:
    body = response.json()
    assert set(body) == {"error"}, body
    return body["error"]


# --- the plan's three gates ---------------------------------------------------


async def test_login_then_me_then_logout_then_401(
    client: httpx.AsyncClient, db: SqliteDatabase
) -> None:
    """T3.2 verification, verbatim."""
    r = await login(client)
    assert r.status_code == 200, r.text
    assert r.json()["user"]["email"] == "ada@example.test"
    assert COOKIE_NAME in r.headers.get_list("set-cookie")[0]

    me = await client.get("/api/v1/auth/me")
    assert me.status_code == 200, me.text
    assert me.json()["user"]["user_id"]

    out = await client.post("/api/v1/auth/logout")
    assert out.status_code == 200
    assert out.json() == {"status": "logged_out", "was_live": True}

    again = await client.get("/api/v1/auth/me")
    assert again.status_code == 401
    assert envelope(again)["code"] == "unauthenticated"


async def test_expired_cookie_is_refused(
    client: httpx.AsyncClient, clock: FakeClock
) -> None:
    assert (await login(client)).status_code == 200
    clock.advance(TTL_S + 1)  # never resolved in between, so nothing slid
    me = await client.get("/api/v1/auth/me")
    assert me.status_code == 401
    assert envelope(me)["code"] == "unauthenticated"


async def test_disabling_an_account_kills_its_live_session_immediately(
    client: httpx.AsyncClient, db: SqliteDatabase, ada: str
) -> None:
    """Not merely at login — the §7/§8.2 promise behind open registration."""
    assert (await login(client)).status_code == 200
    assert (await client.get("/api/v1/auth/me")).status_code == 200

    conn = open_connection(db.path)
    try:
        set_status_sync(conn, ada, "disabled")
        conn.commit()
    finally:
        conn.close()

    me = await client.get("/api/v1/auth/me")
    assert me.status_code == 401
    probe = await client.get("/api/v1/probe")
    assert probe.status_code == 401
    # ... and the cookie is still in the jar: revocation is server-side state.
    assert COOKIE_NAME in client.cookies


# --- the cookie itself --------------------------------------------------------


async def test_login_cookie_carries_the_section_8_attributes(
    client: httpx.AsyncClient,
) -> None:
    header = (await login(client)).headers["set-cookie"]
    assert header.startswith(f"{COOKIE_NAME}=")
    assert "HttpOnly" in header
    assert "SameSite=Lax" in header
    assert "Path=/" in header
    assert f"Max-Age={TTL_S}" in header
    assert "Secure" not in header  # this app was built with secure_cookie=False


async def test_secure_cookie_flag_is_honored(db: SqliteDatabase, ada: str) -> None:
    auth = SessionService(db, ttl_s=TTL_S)
    app = make_app(db, auth, secure_cookie=True)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        header = (
            await client.post(
                "/api/v1/auth/login",
                json={"email": "ada@example.test", "password": PW},
            )
        ).headers["set-cookie"]
    assert "Secure" in header


async def test_the_cookie_holds_the_token_not_its_digest(
    client: httpx.AsyncClient, db: SqliteDatabase
) -> None:
    """§8.1: a database dump must not be a list of usable credentials."""
    (await login(client)).raise_for_status()
    cookie = client.cookies[COOKIE_NAME]
    conn = open_connection(db.path)
    try:
        stored = conn.execute("SELECT token_hash FROM sessions").fetchone()[0]
    finally:
        conn.close()
    assert cookie != stored
    assert hashlib.sha256(cookie.encode("utf-8")).hexdigest() == stored


async def test_logout_clears_the_cookie(client: httpx.AsyncClient) -> None:
    await login(client)
    header = (await client.post("/api/v1/auth/logout")).headers["set-cookie"]
    assert f"{COOKIE_NAME}=;" in header
    assert "Max-Age=0" in header
    assert "Expires=Thu, 01 Jan 1970" in header


async def test_sliding_reissues_the_cookie_through_the_middleware(
    client: httpx.AsyncClient, clock: FakeClock
) -> None:
    """The middleware can only add the header by wrapping `send` — this is that
    path, and it is what keeps the browser copy from expiring early."""
    issued = (await login(client)).headers["set-cookie"]
    token = issued.split(";")[0].split("=", 1)[1]
    clock.advance(TTL_S // 2)
    me = await client.get("/api/v1/auth/me")
    assert me.status_code == 200
    refreshed = me.headers.get_list("set-cookie")
    assert any(
        f"{COOKIE_NAME}={token}" in h and f"Max-Age={TTL_S}" in h for h in refreshed
    )
    # No needless *session* churn: away from the thresholds, the session cookie
    # is not re-issued. (`/auth/me` does mint the CSRF token on every call —
    # T3.4's issuance point — so the assertion is scoped to the session cookie,
    # not "no Set-Cookie at all".)
    plain = await client.get("/api/v1/auth/me")
    session_cookies = [
        h
        for h in plain.headers.get_list("set-cookie")
        if h.startswith(f"{COOKIE_NAME}=")
    ]
    assert session_cookies == []


# --- login failures -----------------------------------------------------------


async def test_wrong_and_unknown_credentials_are_one_response(
    client: httpx.AsyncClient,
) -> None:
    responses = [
        await login(client, password="nope"),
        await login(client, email="nobody@example.test"),
    ]
    assert {r.status_code for r in responses} == {401}
    bodies = [envelope(r) for r in responses]
    assert {b["code"] for b in bodies} == {"unauthenticated"}
    assert {b["message"] for b in bodies} == {"invalid email or password"}
    assert all(not r.headers.get_list("set-cookie") for r in responses)


async def test_disabled_account_cannot_log_in(
    client: httpx.AsyncClient, db: SqliteDatabase, ada: str
) -> None:
    conn = open_connection(db.path)
    try:
        set_status_sync(conn, ada, "disabled")
        conn.commit()
    finally:
        conn.close()
    r = await login(client)
    assert r.status_code == 401
    assert envelope(r)["message"] == "invalid email or password"


async def test_login_upgrades_the_stored_parameters_end_to_end(
    client: httpx.AsyncClient, db: SqliteDatabase
) -> None:
    await login(client)
    conn = open_connection(db.path)
    try:
        alg = conn.execute("SELECT pw_alg FROM users").fetchone()[0]
        action = conn.execute(
            "SELECT detail_json FROM audit_log WHERE action = 'login'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert alg == passwords.DEFAULT_PARAMS.encode()
    assert '"params_upgraded":true' in action


async def test_audit_trail_records_the_http_flow(
    client: httpx.AsyncClient, db: SqliteDatabase
) -> None:
    """Written by the service, never by a handler — and visible in the rows."""
    await login(client)
    await client.get("/api/v1/auth/me")  # a read: no audit row
    await client.post("/api/v1/auth/logout")
    conn = open_connection(db.path)
    try:
        actions = [
            row["action"]
            for row in conn.execute("SELECT action FROM audit_log ORDER BY id")
        ]
    finally:
        conn.close()
    assert actions == ["login", "logout"]


# --- the gate: whitelist and fail-closed -------------------------------------


async def test_exempt_paths_are_reachable_without_a_cookie(
    client: httpx.AsyncClient,
) -> None:
    assert (await client.get("/healthz")).status_code == 200
    assert (await login(client)).status_code == 200


async def test_exemption_is_method_and_path_bounded(client: httpx.AsyncClient) -> None:
    """`POST /auth/login` is exempt; `GET` on the same path is not — §7's list
    is of endpoints, and a prefix rule would open every future /auth/ route."""
    got = await client.get("/api/v1/auth/login")
    assert got.status_code == 401
    assert envelope(got)["code"] == "unauthenticated"


async def test_unknown_paths_are_refused_before_routing(
    client: httpx.AsyncClient,
) -> None:
    """The gate runs in front of the router: an unauthenticated probe of a path
    that does not exist gets 401, not 404 — no surface for enumerating routes."""
    r = await client.get("/api/v1/threads/secret")
    assert r.status_code == 401


async def test_a_route_without_the_middleware_fails_closed(
    db: SqliteDatabase, ada: str
) -> None:
    """The belt: `AuthedPrincipal` refuses when no session was resolved, so a
    T5.2 assembly that forgets the middleware cannot open a route by accident."""
    auth = SessionService(db, ttl_s=TTL_S)
    app = make_app(db, auth, with_middleware=False)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        assert (await client.get("/api/v1/auth/me")).status_code == 401
        assert (await client.get("/api/v1/probe")).status_code == 401
        # login still works: it is on the exemption list the dependency never
        # consults (the route does not ask for a principal at all).
        r = await client.post(
            "/api/v1/auth/login", json={"email": "ada@example.test", "password": PW}
        )
        assert r.status_code == 200


def test_exemption_list_is_the_plan_and_survives_a_prefix_move() -> None:
    assert exempt_paths("/api/v1") == AUTH_EXEMPT
    assert exempt_paths("/api/v1/") == AUTH_EXEMPT
    assert exempt_paths("/x") == frozenset(
        {("POST", "/x/auth/login"), ("POST", "/x/auth/register"), ("GET", "/healthz")}
    )
    # /auth/register is declared ahead of T3.3: the whitelist is a contract.
    assert ("POST", "/api/v1/auth/register") in AUTH_EXEMPT
    assert ("GET", "/api/v1/auth/me") not in AUTH_EXEMPT
    assert ("POST", "/api/v1/auth/password") not in AUTH_EXEMPT


# --- /auth/me shape -----------------------------------------------------------


async def test_me_reports_identity_limits_and_expiry_only(
    client: httpx.AsyncClient,
) -> None:
    await login(client)
    body = (await client.get("/api/v1/auth/me")).json()
    assert set(body) == {"user", "session_expires_at"}
    assert set(body["user"]) == {
        "user_id",
        "email",
        "status",
        "created_at",
        "last_login_at",
        "max_concurrent_runs",
        "daily_token_budget",
    }
    assert body["session_expires_at"] == (START + timedelta(seconds=TTL_S)).isoformat()
    assert body["user"]["last_login_at"] == START.isoformat()
    assert body["user"]["status"] == "active"


async def test_no_credential_or_role_material_reaches_a_body(
    client: httpx.AsyncClient, db: SqliteDatabase
) -> None:
    """ADR-004 (there is no role to report) and §8.6 (nothing secret in
    transit), asserted against the values actually in the row."""
    r = await login(client)
    bodies = [r.text, (await client.get("/api/v1/auth/me")).text]
    conn = open_connection(db.path)
    try:
        user = conn.execute("SELECT pw_hash, pw_alg FROM users").fetchone()
        hashes = [
            row["token_hash"] for row in conn.execute("SELECT token_hash FROM sessions")
        ]
    finally:
        conn.close()
    for value in (user["pw_hash"], user["pw_alg"], *hashes):
        for text in bodies:
            assert value not in text
    for needle in ("pw_hash", "pw_alg", "token_hash", "role", "admin"):
        assert needle not in " ".join(bodies)


async def test_me_without_a_session_is_401_through_the_dependency(
    client: httpx.AsyncClient,
) -> None:
    """Reached the dependency, not the gate: an exempt-looking path with a
    principal requirement still refuses."""
    r = await client.get("/api/v1/auth/me")
    assert r.status_code == 401
    assert envelope(r)["code"] == "unauthenticated"


# --- /auth/password -----------------------------------------------------------


async def test_password_change_requires_a_session(client: httpx.AsyncClient) -> None:
    r = await client.post(
        "/api/v1/auth/password",
        json={"current_password": PW, "new_password": NEW_PW},
    )
    assert r.status_code == 401
    assert envelope(r)["code"] == "unauthenticated"


async def test_password_change_flow_end_to_end(
    client: httpx.AsyncClient, db: SqliteDatabase
) -> None:
    """Right current password → new one works, other devices are kicked out,
    this one survives (so the user is not logged out of the device that just
    proved itself)."""
    await login(client)  # session A
    other = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=make_app(db)),
        base_url="http://testserver",
    )
    async with other:
        await other.post(
            "/api/v1/auth/login", json={"email": "ada@example.test", "password": PW}
        )
        assert (await other.get("/api/v1/auth/me")).status_code == 200

        r = await client.post(
            "/api/v1/auth/password",
            json={"current_password": PW, "new_password": NEW_PW},
        )
        assert r.status_code == 200, r.text
        assert r.json() == {"sessions_revoked": 1}

        assert (await other.get("/api/v1/auth/me")).status_code == 401  # kicked
        assert (await client.get("/api/v1/auth/me")).status_code == 200  # kept

        # Session A now authenticates the NEW password only.
        relogin = await client.post(
            "/api/v1/auth/login",
            json={"email": "ada@example.test", "password": PW},
        )
        assert relogin.status_code == 401
        ok = await client.post(
            "/api/v1/auth/login",
            json={"email": "ada@example.test", "password": NEW_PW},
        )
        assert ok.status_code == 200


async def test_password_change_rejects_a_wrong_current_one(
    client: httpx.AsyncClient, db: SqliteDatabase
) -> None:
    await login(client)
    r = await client.post(
        "/api/v1/auth/password",
        json={"current_password": "not-it", "new_password": NEW_PW},
    )
    assert r.status_code == 401
    assert envelope(r)["message"] == "current password is incorrect"
    conn = open_connection(db.path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 1
    finally:
        conn.close()


async def test_password_change_maps_unusable_input_to_400(
    client: httpx.AsyncClient, db: SqliteDatabase
) -> None:
    """T3.1 chose not to speak HTTP; this is the seam where its domain errors
    become §7's envelope."""
    await login(client)
    # The lone-surrogate case (T3.1's third refusal) is exercised at service
    # level: httpx cannot even encode one into a JSON body, which is the same
    # utf-8 limitation, reached from the other side.
    for bad in ("", "x" * (passwords.MAX_PASSWORD_CHARS + 1)):
        r = await client.post(
            "/api/v1/auth/password",
            json={"current_password": PW, "new_password": bad},
        )
        assert r.status_code == 400, r.text
        assert envelope(r)["code"] == "invalid_request"
        # The message names the bound, never the value (§8: no secrets, and no
        # echoing a user's typed password into a response body).
        if bad:
            assert bad[:16] not in r.text
    conn = open_connection(db.path)
    try:
        assert "x" * 100 not in conn.execute("SELECT pw_hash FROM users").fetchone()[0]
    finally:
        conn.close()


async def test_corrupt_stored_credential_becomes_a_500_not_a_401(
    db: SqliteDatabase, ada: str
) -> None:
    """The user must not be told to retry a login that can never succeed, and
    the operator must see it: 500 + server_error code, with no hash material in
    the body."""
    conn = open_connection(db.path)
    try:
        conn.execute(
            "UPDATE users SET pw_hash = '00$11' WHERE id = ?", (ada,)
        )  # shape-valid, unreadable as a record
        conn.commit()
    finally:
        conn.close()
    auth = SessionService(db, ttl_s=TTL_S)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=make_app(db, auth)),
        base_url="http://testserver",
    ) as client:
        r = await client.post(
            "/api/v1/auth/login", json={"email": "ada@example.test", "password": PW}
        )
    assert r.status_code == 500
    assert envelope(r)["code"] == "server_error"
    assert "00$11" not in r.text


# --- plumbing details that break silently ------------------------------------


async def test_middleware_leaves_no_scope_key_behind(
    db: SqliteDatabase, ada: str
) -> None:
    """Driven as raw ASGI, because that is the promise being made: the scope key
    exists for the duration of one call only. A leaked key would let a later
    request in the same task inherit an identity."""
    auth = SessionService(db, ttl_s=TTL_S)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=make_app(db, auth)),
        base_url="http://testserver",
    ) as client:
        header = (await login(client)).headers["set-cookie"]
    token = header.split(";")[0].split("=", 1)[1]

    seen: dict[str, bool] = {}
    sent: list[dict[str, object]] = []

    async def receive() -> Message:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: Message) -> None:
        sent.append(dict(message))

    async def inner(scope: Scope, _receive: Receive, _send: Send) -> None:
        seen["during"] = SESSION_SCOPE_KEY in scope
        await _send({"type": "http.response.start", "status": 200, "headers": []})
        await _send({"type": "http.response.body", "body": b"ok"})

    middleware = SessionAuthMiddleware(inner, auth=auth, secure_cookie=False)
    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "method": "GET",
        "path": "/api/v1/auth/me",
        "headers": [(b"cookie", f"{COOKIE_NAME}={token}".encode())],
    }
    await middleware(scope, receive, send)

    assert seen["during"] is True
    assert SESSION_SCOPE_KEY not in scope
    assert sent[0]["status"] == 200


async def test_the_envelope_is_identical_from_gate_and_from_handler(
    db: SqliteDatabase, ada: str
) -> None:
    """§7's one envelope: a middleware refusal and a dependency-raised 401 carry
    the same keys and code, so no client branches on where it came from."""
    auth = SessionService(db, ttl_s=TTL_S)
    gated = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=make_app(db, auth)),
        base_url="http://testserver",
    )
    bare = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=make_app(db, auth, with_middleware=False)),
        base_url="http://testserver",
    )
    async with gated, bare:
        from_gate = envelope(await gated.get("/api/v1/auth/me"))
        from_handler = envelope(await bare.get("/api/v1/auth/me"))
    assert set(from_gate) == set(from_handler) == {"code", "message", "request_id"}
    assert from_gate["code"] == from_handler["code"] == "unauthenticated"


async def test_probe_route_reuses_the_resolved_principal(
    client: httpx.AsyncClient, ada: str
) -> None:
    await login(client)
    assert (await client.get("/api/v1/probe")).json() == {"user_id": ada}


async def test_non_http_and_preflight_scopes_pass_through(db: SqliteDatabase) -> None:
    """Starlette hands the middleware `lifespan` and `websocket` scopes too; a
    KeyError on `scope["method"]` would break app startup. `OPTIONS` carries no
    cookie by spec, so preflight is passed through for whatever answers it
    (T5.2/T13.6, if a cross-origin deployment is ever wanted)."""
    auth = SessionService(db, ttl_s=TTL_S)
    seen: list[dict[str, object]] = []

    async def inner(scope: Scope, receive: Receive, send: Send) -> None:
        seen.append(dict(scope))

    async def receive() -> Message:
        return {"type": "lifespan.startup"}

    async def send(message: Message) -> None:
        seen.append(dict(message))

    middleware = SessionAuthMiddleware(inner, auth=auth, secure_cookie=False)
    scopes: list[Scope] = [
        {"type": "lifespan", "asgi": {"version": "3.0"}},
        {"type": "websocket", "path": "/ws", "headers": []},
        {
            "type": "http",
            "method": "OPTIONS",
            "path": "/api/v1/auth/me",
            "headers": [],
        },
    ]
    for scope in scopes:
        await middleware(scope, receive, send)
    assert [s["type"] for s in seen] == ["lifespan", "websocket", "http"]


async def test_a_login_without_a_user_agent_stores_null(
    db: SqliteDatabase, ada: str
) -> None:
    """`user_agent` is optional telemetry, not a required field — an absent
    header must not become the string "None" in the row."""
    auth = SessionService(db, ttl_s=TTL_S)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=make_app(db, auth)),
        base_url="http://testserver",
    ) as client:
        del client.headers["user-agent"]  # httpx sends one by default
        r = await client.post(
            "/api/v1/auth/login", json={"email": "ada@example.test", "password": PW}
        )
        assert r.status_code == 200
        conn = open_connection(db.path)
        try:
            assert conn.execute("SELECT user_agent FROM sessions").fetchone()[0] is None
        finally:
            conn.close()

        # ... and a long one is truncated, not stored whole (free-form client
        # text sitting in a row next to the audit trail).
        long_client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=make_app(db, auth)),
            base_url="http://testserver",
            headers={"user-agent": "u" * 600},
        )
        async with long_client:
            assert (await login(long_client)).status_code == 200
        conn = open_connection(db.path)
        try:
            agents = [
                row[0]
                for row in conn.execute("SELECT user_agent FROM sessions ORDER BY id")
            ]
        finally:
            conn.close()
        assert agents[0] is None
        assert agents[1] == "u" * 256


async def test_me_without_an_account_behind_the_session_is_401(
    db: SqliteDatabase, ada: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unreachable through the FK (deleting a user cascades its sessions), so
    this pins the belt: a session whose owner is gone is unauthenticated, never
    a synthesized identity."""

    async def nobody(self: SessionService, principal):
        return None

    monkeypatch.setattr(SessionService, "current_user", nobody)
    auth = SessionService(db, ttl_s=TTL_S)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=make_app(db, auth)),
        base_url="http://testserver",
    ) as client:
        assert (
            await client.post(
                "/api/v1/auth/login",
                json={"email": "ada@example.test", "password": PW},
            )
        ).status_code == 200
        r = await client.get("/api/v1/auth/me")
    assert r.status_code == 401
    assert envelope(r)["code"] == "unauthenticated"


# --- T3.3: open registration over HTTP --------------------------------------


CLOSED_POLICY = replace(POLICY, open=False)
TIGHT_POLICY = replace(POLICY, per_ip_hourly=2, per_ip_daily=1)


def client_for(db: SqliteDatabase, policy: RegistrationPolicy) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=make_app(db, policy=policy)),
        base_url="http://testserver",
    )


async def test_register_then_login_then_me(db: SqliteDatabase) -> None:
    """The plan's first T3.3 gate end to end: signup creates an account that
    login authenticates immediately — no activation, no email round trip (§7
    lists none, and §13.2-Q9 keeps verification out of v1)."""
    async with client_for(db, POLICY) as client:
        r = await client.post(
            "/api/v1/auth/register",
            json={"email": "newcomer@example.test", "password": NEW_SIGNUP_PW},
        )
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["user"]["email"] == "newcomer@example.test"
        assert body["user"]["status"] == "active"
        # 201 is the whole answer: no *session* is issued by registering (the
        # CSRF token cookie is set — §8.3's issuance point — but the session
        # bearer is not, so the next call is login).
        assert "session_expires_at" not in body
        session_cookies = [
            h
            for h in r.headers.get_list("set-cookie")
            if h.startswith(f"{COOKIE_NAME}=")
        ]
        assert session_cookies == []

        login = await client.post(
            "/api/v1/auth/login",
            json={"email": "newcomer@example.test", "password": NEW_SIGNUP_PW},
        )
        assert login.status_code == 200, login.text
        assert (await client.get("/api/v1/auth/me")).status_code == 200


async def test_registration_is_reachable_with_no_cookie_at_all(
    db: SqliteDatabase,
) -> None:
    """§7's exemption, and the precondition for T3.4's CSRF carve-out: a brand
    new client with an empty jar must be able to sign up."""
    async with client_for(db, POLICY) as client:
        assert client.cookies == {}
        r = await client.post(
            "/api/v1/auth/register",
            json={"email": "fresh@example.test", "password": NEW_SIGNUP_PW},
        )
        assert r.status_code == 201
        # ... while every other endpoint still refuses the same client.
        assert (await client.get("/api/v1/auth/me")).status_code == 401


async def test_closed_registration_is_403_and_stores_nothing(
    db: SqliteDatabase,
) -> None:
    """`settings.registration.open=false` is the one switch an operator reaches
    for first, so it must answer before anything else does."""
    async with client_for(db, CLOSED_POLICY) as client:
        r = await client.post(
            "/api/v1/auth/register",
            json={"email": "blocked@example.test", "password": NEW_SIGNUP_PW},
        )
        assert r.status_code == 403
        assert envelope(r)["code"] == "permission_denied"
        assert "open=false" in envelope(r)["message"]
    conn = open_connection(db.path)
    try:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM users WHERE email LIKE 'blocked%'"
            ).fetchone()[0]
            == 0
        )
        assert conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == 0
    finally:
        conn.close()


async def test_per_ip_daily_allowance_returns_429_without_storing(
    db: SqliteDatabase,
) -> None:
    """§8.11(a)+(b) over the wire: the second signup from one address trips the
    daily cap, answers 429 with a Retry-After hint, and leaves no row."""
    async with client_for(db, TIGHT_POLICY) as client:
        first = await client.post(
            "/api/v1/auth/register",
            json={"email": "one@example.test", "password": NEW_SIGNUP_PW},
        )
        assert first.status_code == 201
        second = await client.post(
            "/api/v1/auth/register",
            json={"email": "two@example.test", "password": NEW_SIGNUP_PW},
        )
        assert second.status_code == 429
        assert envelope(second)["code"] == "rate_limited"
        assert int(second.headers["retry-after"]) > 0
    conn = open_connection(db.path)
    try:
        emails = [r[0] for r in conn.execute("SELECT email FROM users")]
    finally:
        conn.close()
    assert emails == ["one@example.test"]


async def test_per_ip_hourly_window_counts_malformed_attempts_too(
    db: SqliteDatabase,
) -> None:
    """A limit that only counted well-formed signups could be probed for free;
    capacity 2 here, and the second request is garbage."""
    policy = replace(POLICY, per_ip_hourly=2, per_ip_daily=10)
    async with client_for(db, policy) as client:
        assert (
            await client.post(
                "/api/v1/auth/register",
                json={"email": "a@example.test", "password": NEW_SIGNUP_PW},
            )
        ).status_code == 201
        assert (
            await client.post(
                "/api/v1/auth/register",
                json={"email": "not-an-email", "password": NEW_SIGNUP_PW},
            )
        ).status_code == 400
        third = await client.post(
            "/api/v1/auth/register",
            json={"email": "b@example.test", "password": NEW_SIGNUP_PW},
        )
        assert third.status_code == 429


async def test_duplicate_email_is_a_conflict_over_http(db: SqliteDatabase) -> None:
    async with client_for(db, replace(POLICY, per_ip_daily=10)) as client:
        body = {"email": "same@example.test", "password": NEW_SIGNUP_PW}
        assert (
            await client.post("/api/v1/auth/register", json=body)
        ).status_code == 201
        r = await client.post("/api/v1/auth/register", json=body)
        assert r.status_code == 409
        assert envelope(r)["code"] == "conflict"


@pytest.mark.parametrize(
    ("email", "password", "status"),
    [
        ("nope", NEW_SIGNUP_PW, 400),
        ("a@b", NEW_SIGNUP_PW, 400),
        ("x@example.test", "tooshort", 400),
        ("x@example.test", "", 400),
        ("x@example.test", "q" * 4000, 400),
    ],
    ids=["no-at", "bad-tld", "weak-password", "empty-password", "over-long"],
)
async def test_bad_bodies_answer_400_not_500(
    db: SqliteDatabase, email: str, password: str, status: int
) -> None:
    async with client_for(db, POLICY) as client:
        r = await client.post(
            "/api/v1/auth/register", json={"email": email, "password": password}
        )
        assert r.status_code == status
        assert envelope(r)["code"] == "invalid_request"
        if password:
            assert password[:10] not in r.text


async def test_registration_writes_the_audit_row_with_the_peer_address(
    db: SqliteDatabase,
) -> None:
    async with client_for(db, POLICY) as client:
        assert (
            await client.post(
                "/api/v1/auth/register",
                json={"email": "watched@example.test", "password": NEW_SIGNUP_PW},
            )
        ).status_code == 201
    conn = open_connection(db.path)
    try:
        trail = conn.execute(
            "SELECT action, user_id, target, ip, detail_json FROM audit_log"
        ).fetchall()
        stored_ip = conn.execute(
            "SELECT register_ip FROM users WHERE email = 'watched@example.test'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert [r["action"] for r in trail] == ["user_registered"]
    assert trail[0]["user_id"] == trail[0]["target"]  # the new account's own row
    assert stored_ip and trail[0]["ip"] == stored_ip
    assert '"ip_accounts_today":1' in trail[0]["detail_json"]


async def test_register_response_carries_no_credential_or_session_material(
    db: SqliteDatabase,
) -> None:
    async with client_for(db, POLICY) as client:
        r = await client.post(
            "/api/v1/auth/register",
            json={"email": "quiet@example.test", "password": NEW_SIGNUP_PW},
        )
    # `daily_token_budget` legitimately contains "token", so the needles name
    # the actual secret shapes: the columns, the algorithm tag, the cookie.
    for needle in ("pw_hash", "pw_alg", "scrypt$", "vanilla_session", "role", "admin"):
        assert needle not in r.text
    assert NEW_SIGNUP_PW not in r.text


def test_registration_policy_reads_the_shipped_settings_defaults() -> None:
    """The one seam between config vocabulary and the auth layer, pinned against
    a real `Settings()`: if a field is renamed (§5's `per_ip_rate`,
    `per_user_daily_tokens`), the signup path must fail here, not silently send
    an empty policy or a zero limit to production."""
    from pydantic import SecretStr

    from app.api.auth import registration_policy
    from app.config.schema import ProviderConfig, Settings

    # Only `provider` is mandatory (§5); every other section carries its own
    # conservative default, which is exactly what a signup seeds from.
    shipped = Settings(
        provider=ProviderConfig(
            base_url="https://api.example.test/v1",
            api_key=SecretStr("test-key"),
            model_name="test-model",
        )
    )
    policy = registration_policy(shipped)
    assert policy.open is shipped.registration.open
    assert policy.per_ip_hourly == shipped.registration.per_ip_rate
    assert policy.per_ip_daily == shipped.registration.per_ip_daily
    assert policy.default_max_concurrent_runs == shipped.limits.max_concurrent_runs
    assert policy.default_daily_token_budget == shipped.limits.per_user_daily_tokens
    # §8.11's posture: open by default, but the budget is the conservative one.
    assert policy.default_max_concurrent_runs == 1


def test_login_policy_reads_the_shipped_settings_defaults() -> None:
    """The other config→auth seam (T3.4). Pinned against a real `Settings()` so
    a rename of `settings.login`'s fields fails here rather than shipping a
    zero-capacity lockout or silently disabling the guard."""
    from pydantic import SecretStr

    from app.api.auth import login_policy
    from app.config.schema import ProviderConfig, Settings

    shipped = Settings(
        provider=ProviderConfig(
            base_url="https://api.example.test/v1",
            api_key=SecretStr("test-key"),
            model_name="test-model",
        )
    )
    policy = login_policy(shipped)
    assert policy.email_max_failed == shipped.login.email_max_failed
    assert policy.email_window_s == shipped.login.email_window_s
    assert policy.ip_max_failed == shipped.login.ip_max_failed
    assert policy.ip_window_s == shipped.login.ip_window_s
    # §8.1's posture: the account lockout fires at five consecutive misses.
    assert policy.email_max_failed == 5
    assert policy.to_dict()["email_max_failed"] == 5


# --- T3.4: CSRF double-submit + the login rate-limit buckets ------------------

#
# The plan's five T3.4 gates:
#   1. a brand-new, cookie-less client may `POST /auth/login` AND `POST
#      /auth/register` (CSRF must not deadlock the bootstrap);
#   2. after login, a non-safe request succeeds WITH the token and is 403
#      without it (the `POST /threads/{id}/messages` stand-in `/probe/messages`);
#   3. `POST /auth/password` without a session is 401, not 403 (§8.3's order:
#      session → CSRF → route, so the exemption whitelist, not CSRF, decides);
#   4. five consecutive failed logins lock the account (then a *correct*
#      password still gets 429 — the guard precedes the credential check);
#   5. registration over the per-IP daily cap is 429 with no row (already T3.3;
#      re-asserted here to prove the two bucket families stay independent).


def csrf_client(db: SqliteDatabase, **kwargs: object) -> httpx.AsyncClient:
    """A client against the full T3.4 assembly (CSRF gate + session gate)."""
    app = make_app(db, with_csrf=True, **kwargs)  # type: ignore[arg-type]
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
        headers={"user-agent": "pytest-agent"},
    )


def auth_client(
    db: SqliteDatabase, *, login_policy_value: LoginPolicy | None = None
) -> httpx.AsyncClient:
    """A client with the session gate but CSRF off, for the bucket tests; the
    login policy is the shipped-default `LOGIN_POLICY` unless overridden, and
    one fresh app means one fresh limiter (buckets do not leak across tests)."""
    app = make_app(db, login_policy_value=login_policy_value)
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
        headers={"user-agent": "pytest-agent"},
    )


async def _post_login(
    client: httpx.AsyncClient, password: str, email: str = "ada@example.test"
) -> httpx.Response:
    return await client.post(
        "/api/v1/auth/login", json={"email": email, "password": password}
    )


# --- gate 1: bootstrap is never CSRF-blocked ---------------------------------


async def test_brand_new_client_can_log_in_with_no_csrf_token(
    db: SqliteDatabase, ada: str
) -> None:
    """§8.3's carve-out, and the deadlock it prevents: the CSRF token is minted
    *on* login success, so login cannot be required to present one."""
    async with csrf_client(db) as client:
        assert client.cookies == {}
        r = await _post_login(client, PW)
        assert r.status_code == 200, r.text
        # ... and the very response that authenticated also minted the token.
        assert CSRF_COOKIE_NAME in client.cookies


async def test_brand_new_client_can_register_with_no_csrf_token(
    db: SqliteDatabase,
) -> None:
    async with csrf_client(db) as client:
        assert client.cookies == {}
        r = await client.post(
            "/api/v1/auth/register",
            json={"email": "bootstrap@example.test", "password": NEW_SIGNUP_PW},
        )
        assert r.status_code == 201, r.text
        assert CSRF_COOKIE_NAME in client.cookies


# --- cookie attributes + issuance --------------------------------------------


async def test_csrf_cookie_is_js_readable_and_lax(db: SqliteDatabase, ada: str) -> None:
    """The one attribute that matters and the one that must be absent:
    SameSite=Lax (the second CSRF control) present, **HttpOnly absent** — the
    front end reads this cookie to echo it, so making it HttpOnly would
    deadlock every authenticated POST."""
    async with csrf_client(db) as client:
        r = await _post_login(client, PW)
    csrf = [
        h
        for h in r.headers.get_list("set-cookie")
        if h.startswith(f"{CSRF_COOKIE_NAME}=")
    ]
    assert len(csrf) == 1
    assert "HttpOnly" not in csrf[0]
    assert "SameSite=Lax" in csrf[0]
    assert "Path=/" in csrf[0]


async def test_me_mints_the_csrf_token_for_an_existing_session(
    db: SqliteDatabase, ada: str
) -> None:
    """§8.3's first-paint issuance point: `GET /auth/me` hands out a fresh
    CSRF token on every call, so a session that predates T3.4 (or a tab that
    lost the cookie) picks one up on its next first paint rather than being
    stuck without one."""
    async with csrf_client(db) as client:
        await _post_login(client, PW)
        me = await client.get("/api/v1/auth/me")
        assert me.status_code == 200
        minted = [
            h
            for h in me.headers.get_list("set-cookie")
            if h.startswith(f"{CSRF_COOKIE_NAME}=")
        ]
        assert len(minted) == 1
        assert "HttpOnly" not in minted[0]


# --- gate 2: a non-safe request needs the token ------------------------------


async def test_authenticated_post_needs_the_matching_token(
    db: SqliteDatabase, ada: str
) -> None:
    """The `POST /threads/{id}/messages` surface (T5.2), stood in by
    `/probe/messages`: missing token → 403, present-and-matching → 200."""
    async with csrf_client(db) as client:
        await _post_login(client, PW)
        token = client.cookies[CSRF_COOKIE_NAME]

        missing = await client.post("/api/v1/probe/messages")
        assert missing.status_code == 403, missing.text
        assert envelope(missing)["code"] == "permission_denied"

        ok = await client.post(
            "/api/v1/probe/messages", headers={"X-CSRF-Token": token}
        )
        assert ok.status_code == 200, ok.text
        assert ok.json()["user_id"] == ada


async def test_mismatched_token_is_rejected(db: SqliteDatabase, ada: str) -> None:
    async with csrf_client(db) as client:
        await _post_login(client, PW)
        bad = await client.post(
            "/api/v1/probe/messages", headers={"X-CSRF-Token": "forged-forged-forged"}
        )
        assert bad.status_code == 403


async def test_get_is_never_csrf_gated(db: SqliteDatabase, ada: str) -> None:
    """Safe methods pass without a token — otherwise every first paint (a GET)
    would itself deadlock."""
    async with csrf_client(db) as client:
        await _post_login(client, PW)
        # No X-CSRF-Token header at all: a GET is exempt by method, not by token,
        # so first paint (which is a GET) cannot deadlock on a missing token.
        probe = await client.get("/api/v1/probe")
        assert probe.status_code == 200


async def test_logout_clears_the_csrf_cookie(db: SqliteDatabase, ada: str) -> None:
    async with csrf_client(db) as client:
        await _post_login(client, PW)
        token = client.cookies[CSRF_COOKIE_NAME]
        out = await client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": token})
        assert out.status_code == 200
        cleared = [
            h
            for h in out.headers.get_list("set-cookie")
            if h.startswith(f"{CSRF_COOKIE_NAME}=")
        ]
        assert cleared and f"{CSRF_COOKIE_NAME}=;" in cleared[0]
        assert "Max-Age=0" in cleared[0]


# --- gate 3: session gate wins over CSRF (ordering) --------------------------


async def test_password_change_without_session_is_401_not_403(
    db: SqliteDatabase,
) -> None:
    """§8.3's order is a security property, not cosmetics: `POST /auth/password`
    is NOT on the CSRF exemption list, so if CSRF ran first this would be a 403.
    It is a 401 because the session gate (outermost) refuses the anonymous
    caller before CSRF is consulted."""
    async with csrf_client(db) as client:
        r = await client.post(
            "/api/v1/auth/password",
            json={"current_password": PW, "new_password": NEW_PW},
        )
        assert r.status_code == 401
        assert envelope(r)["code"] == "unauthenticated"


# --- the CSRF middleware in isolation (the fail-closed edges) ----------------


async def _run_csrf(
    method: str,
    path: str,
    headers: list[tuple[bytes, bytes]],
) -> int:
    """Drive :class:`CsrfMiddleware` over raw ASGI and return the status its
    wrapper would have produced."""
    status: dict[str, int] = {}

    async def inner(_scope: Scope, _receive: Receive, send: Send) -> None:
        await send({"type": "http.response.start", "status": 204, "headers": []})

    async def receive() -> Message:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: Message) -> None:
        if message["type"] == "http.response.start":
            status["code"] = int(message["status"])

    middleware = CsrfMiddleware(inner)
    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "method": method,
        "path": path,
        "headers": headers,
    }
    await middleware(scope, receive, send)
    return status["code"]


async def test_blank_csrf_pair_does_not_slip_past_the_gate() -> None:
    """`compare_digest("", "")` is True, so an empty cookie plus an empty header
    would pass a naive check — the `not cookie or not header` guard exists for
    exactly this. A present-but-other cookie jar (no `vanilla_csrf` at all) is
    the same refusal by a different branch."""
    assert (
        await _run_csrf(
            "POST",
            "/api/v1/threads/1/messages",
            [(b"cookie", b"vanilla_csrf="), (b"x-csrf-token", b"")],
        )
        == 403
    )
    assert (
        await _run_csrf(
            "POST",
            "/api/v1/threads/1/messages",
            [(b"cookie", b"vanilla_session=xyz"), (b"x-csrf-token", b"abc")],
        )
        == 403
    )


async def test_non_http_and_exempt_and_matching_pass_through() -> None:
    """The three pass-through branches in one: a matching pair, an exempt
    endpoint, and a non-`http` scope (startup must not KeyError on `method`)."""
    assert (
        await _run_csrf(
            "POST",
            "/api/v1/probe",
            [(b"cookie", b"vanilla_csrf=abc"), (b"x-csrf-token", b"abc")],
        )
        == 204
    )
    assert (
        await _run_csrf(
            "POST", "/api/v1/auth/login", [(b"cookie", b""), (b"x-csrf-token", b"")]
        )
        == 204
    )
    passed: list[str] = []

    async def inner(scope: Scope, _r: Receive, _s: Send) -> None:
        passed.append(scope["type"])

    async def receive() -> Message:
        return {"type": "lifespan.startup"}

    async def send(message: Message) -> None:
        del message

    await CsrfMiddleware(inner)(
        {"type": "lifespan", "asgi": {"version": "3.0"}}, receive, send
    )
    assert passed == ["lifespan"]


def test_csrf_exemption_survives_a_prefix_move() -> None:
    assert csrf_exempt_paths("/api/v1") == CSRF_EXEMPT
    assert csrf_exempt_paths("/api/v1/") == CSRF_EXEMPT
    assert csrf_exempt_paths("/x") == frozenset(
        {("POST", "/x/auth/login"), ("POST", "/x/auth/register")}
    )
    # password/logout are governed by CSRF (authenticated, non-safe); only
    # login/register are exempt, and no GET appears (safe methods skip everywhere).
    assert ("POST", "/api/v1/auth/password") not in CSRF_EXEMPT
    assert all(method != "GET" for method, _ in CSRF_EXEMPT)


# --- gate 4: the login buckets (§8.1) ----------------------------------------


async def test_five_consecutive_failed_logins_lock_the_account(
    db: SqliteDatabase, ada: str
) -> None:
    """The plan's verbatim gate. Five wrong passwords are answered 401 (each
    pays the scrypt), the sixth is 429 *before* any work — and here the sixth
    password is CORRECT, to prove the guard precedes the credential check rather
    than just counting failures we happened to throw at a wrong one."""
    async with auth_client(db) as client:
        for _ in range(5):
            r = await _post_login(client, "nope-nope-nope-nope")
            assert r.status_code == 401, r.text
        locked = await _post_login(client, PW)
        assert locked.status_code == 429
        assert envelope(locked)["code"] == "rate_limited"
        assert "account" in envelope(locked)["message"]
        assert int(locked.headers["retry-after"]) > 0


async def test_success_clears_the_consecutive_failure_count(
    db: SqliteDatabase, ada: str
) -> None:
    """The bucket is *consecutive*, not *recent*: four misses, a success (which
    calls `forget`), then a fresh full budget. Without the reset the post-success
    misses would inherit the earlier four and lock by the second one; with it,
    five more are tolerated (cap 5) and only the sixth locks."""
    async with auth_client(db) as client:
        for _ in range(4):
            assert (await _post_login(client, "nope-nope-nope-nope")).status_code == 401
        assert (await _post_login(client, PW)).status_code == 200
        for _ in range(5):
            assert (await _post_login(client, "nope-nope-nope-nope")).status_code == 401
        # ... and the lockout resumes from the new zero, the sixth miss away.
        assert (await _post_login(client, "nope-nope-nope-nope")).status_code == 429


async def test_per_ip_window_is_keyed_independently_of_the_account(
    db: SqliteDatabase,
) -> None:
    """The anti-spray bucket: many *distinct* claimed addresses from one peer,
    so no account reaches its cap, yet the shared address window trips."""
    policy = LoginPolicy(
        email_max_failed=100, email_window_s=900.0, ip_max_failed=3, ip_window_s=900.0
    )
    async with auth_client(db, login_policy_value=policy) as client:
        for i in range(3):
            r = await _post_login(
                client, "nope-nope-nope-nope", email=f"spray{i}@e.test"
            )
            assert r.status_code == 401, r.text
        blocked = await _post_login(
            client, "nope-nope-nope-nope", email="sprayX@e.test"
        )
        assert blocked.status_code == 429
        assert "address" in envelope(blocked)["message"]


async def test_server_error_login_does_not_burn_the_lockout_budget(
    db: SqliteDatabase, ada: str
) -> None:
    """A 500 (corrupt stored credential) is our incident, not a guessed
    password: it must not consume a failure, so repeated attempts stay 500 and
    never escalate into a 429 that tells the user to stop trying a login that
    can never succeed anyway."""
    conn = open_connection(db.path)
    try:
        conn.execute("UPDATE users SET pw_hash = '00$11' WHERE id = ?", (ada,))
        conn.commit()
    finally:
        conn.close()
    async with auth_client(db) as client:
        for _ in range(6):
            assert (await _post_login(client, PW)).status_code == 500


# --- gate 5: register and login buckets do not share state --------------------


async def test_login_and_register_buckets_are_independent(
    db: SqliteDatabase, ada: str
) -> None:
    """One shared `RateLimiter` instance (T5.2 wires it that way), namespaced by
    bucket name: starving the register buckets does not touch login, which is
    the §8.11 "two separate buckets" requirement stated against the limit that
    the other family enforces."""
    policy = replace(POLICY, per_ip_hourly=2)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(
            app=make_app(db, policy=policy)  # one limiter shared by both services
        ),
        base_url="http://testserver",
        headers={"user-agent": "pytest-agent"},
    ) as client:
        assert (
            await client.post(
                "/api/v1/auth/register",
                json={"email": "reg1@example.test", "password": NEW_SIGNUP_PW},
            )
        ).status_code == 201
        assert (
            await client.post(
                "/api/v1/auth/register",
                json={"email": "not-an-email", "password": NEW_SIGNUP_PW},
            )
        ).status_code == 400  # the 2nd register_attempt consumed
        # 3rd signup trips the per-IP hourly register cap.
        starved = await client.post(
            "/api/v1/auth/register",
            json={"email": "reg2@example.test", "password": NEW_SIGNUP_PW},
        )
        assert starved.status_code == 429
        # ... yet login of the existing account is untouched: different buckets.
        assert (await _post_login(client, PW)).status_code == 200
