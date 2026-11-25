"""End-to-end tests for the M3 auth surface (docs/plan.md T3.2).

`app.main` does not exist until T5.2, so each test assembles the piece under
review the way the lifespan will: error handlers, the session middleware, and
the `/auth/*` router under the API prefix.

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
from app.auth.deps import (
    AUTH_EXEMPT,
    SESSION_SCOPE_KEY,
    AuthedPrincipal,
    SessionAuthMiddleware,
    exempt_paths,
)
from app.auth.registration import RegistrationPolicy, RegistrationService
from app.auth.sessions import COOKIE_NAME, SessionService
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
    limiter: RateLimiter | None = None,
    secure_cookie: bool = False,
    with_middleware: bool = True,
) -> FastAPI:
    """The T5.2 assembly, rebuilt per test: handlers + gate + services.

    Defaults exist for the test's sake only — production `build_router` makes
    the registration service and policy getter required, so an assembly that
    forgets them does not build.
    """
    auth = auth if auth is not None else SessionService(db, ttl_s=TTL_S)
    registration = (
        registration
        if registration is not None
        else RegistrationService(
            db, limiter=limiter if limiter is not None else RateLimiter()
        )
    )
    effective = policy if policy is not None else POLICY
    app = FastAPI()
    install_error_handlers(app)
    router = build_router(
        auth,
        registration=registration,
        get_policy=lambda: effective,
        secure_cookie=secure_cookie,
    )

    probe = APIRouter()

    @probe.get("/probe")  # a stand-in for every T5.x route: dependency only
    async def probe_route(principal: AuthedPrincipal) -> dict[str, str]:
        return {"user_id": principal.user_id}

    app.include_router(router, prefix="/api/v1")
    app.include_router(probe, prefix="/api/v1")

    @app.get("/healthz")
    async def healthz() -> dict[str, bool]:
        return {"ok": True}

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
    # No needless churn: away from the thresholds, nothing is re-issued.
    plain = await client.get("/api/v1/auth/me")
    assert plain.headers.get_list("set-cookie") == []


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
        # 201 is the whole answer: no session is issued by registering.
        assert "session_expires_at" not in body
        assert r.headers.get_list("set-cookie") == []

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
