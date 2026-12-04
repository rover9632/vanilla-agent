"""Service boot assembly (docs/plan.md T5.2 slice).

These tests prove the *entrypoint*, not the routes (each route is tested in
its own module): that `app.main:app` is import-cheap, that `create_app` wires
the config store, the DB, the T3 middleware chain, and the existing routers,
and that a real request flows end-to-end through the assembled stack —
register/login/me, then a guard refusal, then `/capabilities`.

The env is injected as a fully-built :class:`EnvSettings` pointed at a temp
data dir and the **shipped** `config/` (so the test boots the same snapshot the
deployment serves), with `config_allow_local=True` demoting §8.7 trust
violations the way a developer's checkout needs. The lifespan *is* driven
explicitly where it matters — the SIGHUP install is not asserted (thread
dependence), but the T4.5 boot reconciliation is, because that call site is the
only thing that makes "no run is left active by a crash" an implemented
statement rather than a unit-testable function nobody calls.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest

from app.agent.runner import PROCESS_RESTARTED
from app.core.env import REPO_ROOT, EnvSettings
from app.core.principal import Principal
from app.db.event_log import EventLogRepo
from app.db.interrupts import InterruptRepo
from app.db.runs import RunRepo
from app.db.threads import ThreadRepo
from app.db.users import UserRepo
from app.main import LazyApp, build_runtime, create_app
from app.main import app as module_app

PW = "a-long-enough-signup-passphrase"


@pytest.fixture
def env(tmp_path: Path) -> EnvSettings:
    return EnvSettings(
        repo_root=REPO_ROOT,
        data_dir=tmp_path / "data",
        config_dir=REPO_ROOT / "config",
        openai_api_key="test-key-not-a-secret",
        session_cookie_secure=False,  # http transport, no Secure attribute
        config_allow_local=True,  # §8.7: dev checkout owns config/ → demote trust
        # Boot must not probe docker for these cases either: the app is under test, not
        # the container runtime (see the same flag in `http_app.py`).
        sandbox_mode="off",
    )


@pytest.fixture
async def client(env: EnvSettings) -> AsyncIterator[httpx.AsyncClient]:
    # The config `${env:OPENAI_API_KEY}` source is injected, not read from env.
    app = await create_app(env=env, environ={"OPENAI_API_KEY": "test-key-not-a-secret"})
    runtime = app.state.runtime
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as http:
            yield http
    finally:
        await runtime.db.close()


# --- import is cheap; construction is deferred --------------------------------


def test_app_object_is_a_lazy_proxy_and_unbuilt_on_import() -> None:
    """`uvicorn app.main:app` imports without touching env/DB (Makefile dev
    guard). The real app is built on the first scope, not at import."""
    assert isinstance(module_app, LazyApp)
    assert module_app.built is False


async def test_lazy_app_builds_once_and_forwards_every_scope() -> None:
    """The proxy contract, isolated from DB/signal effects: build lazily, build
    once, forward *every* scope (including `lifespan`) to the inner app."""
    builds: list[int] = []
    forwarded: list[str] = []

    async def inner_app(scope, _receive, send):  # type: ignore[no-untyped-def]
        forwarded.append(scope["type"])
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def factory():
        builds.append(1)
        return inner_app  # type: ignore[return-value]

    proxy = LazyApp(factory)  # type: ignore[arg-type]
    assert proxy.built is False

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    sent: list[dict[str, object]] = []

    async def send(message):  # type: ignore[no-untyped-def]
        sent.append(message)

    await proxy(
        {"type": "http", "method": "GET", "path": "/", "headers": []}, receive, send
    )
    await proxy({"type": "lifespan", "asgi": {"version": "3.0"}}, receive, send)
    assert builds == [1]  # exactly one build across two scopes
    assert proxy.built is True
    assert forwarded == ["http", "lifespan"]
    assert sent[0]["status"] == 204


async def test_lazy_app_concurrent_scopes_during_build_are_single_flight() -> None:
    """Regression for the `--reload` crash "cannot reuse already awaited
    coroutine": the listener is open before the worker finishes building, so a
    browser's parallel first requests (e.g. `/` + favicon) hit `__call__` while
    the build is still in flight. Each must await the SAME completed app, not the
    same half-run build coroutine a second time — factory() runs exactly once and
    no scope raises."""
    builds: list[int] = []

    async def factory():
        builds.append(1)
        await asyncio.sleep(0.05)  # hold the build open across the gather below

        async def inner(_scope, _receive, send):  # type: ignore[no-untyped-def]
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok"})

        return inner  # type: ignore[return-value]

    proxy = LazyApp(factory)  # type: ignore[arg-type]

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(_message):  # type: ignore[no-untyped-def]
        return None

    results = await asyncio.gather(
        *(
            proxy(
                {"type": "http", "method": "GET", "path": "/", "headers": []},
                receive,
                send,
            )
            for _ in range(6)
        ),
        return_exceptions=True,
    )
    assert builds == [1]
    assert not [r for r in results if isinstance(r, BaseException)], results


async def test_real_app_lifespan_boots_and_shuts_down(env: EnvSettings) -> None:
    """Drive the real app's lifespan: startup serves, shutdown closes the DB
    (the teardown path uvicorn runs). `install()` may or may not take SIGHUP
    depending on the loop's thread — the guard means either way serving works."""
    app = await create_app(env=env, environ={"OPENAI_API_KEY": "test-key-not-a-secret"})
    runtime = app.state.runtime
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as c,
    ):
        assert (await c.get("/healthz")).status_code == 200
    assert runtime.db.closed is True  # shutdown ran the close


async def test_boot_reclaims_runs_a_previous_process_left_active(
    env: EnvSettings,
) -> None:
    """T4.5's acceptance at its real call site. A unit test of
    :meth:`app.agent.runner.RunManager.reclaim_dangling` proves the sweep works;
    this proves it *runs*, because a correct reconciler nobody calls at boot
    leaves every crashed run reading as live forever.

    The row is planted after `create_app` (DB open, nothing served yet) and the
    lifespan is entered around the read: the request that could have observed
    the lie had to wait for the sweep.
    """
    app = await create_app(env=env, environ={"OPENAI_API_KEY": "test-key-not-a-secret"})
    runtime = app.state.runtime
    user = await UserRepo(runtime.db).create(
        email="dangling@example.test",
        pw_hash="00" * 16 + "$" + "11" * 32,
        pw_alg="scrypt$N=1024,r=16,p=1,dklen=32",
        max_concurrent_runs=1,
        daily_token_budget=1000,
    )
    principal = Principal(user.id)
    thread = await ThreadRepo(runtime.db).create(
        principal, model="m", permission_mode="default"
    )
    run = await RunRepo(runtime.db).create(
        principal,
        thread.id,
        model="m",
        max_turns=5,
        config_version=1,
        status="running",
    )
    assert runtime.runner.live_ids == ()  # nothing is supervised yet

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as c,
    ):
        assert (await c.get("/healthz")).status_code == 200
        reclaimed = await RunRepo(runtime.db).get(principal, run.id)
        assert reclaimed is not None
        assert (reclaimed.status, reclaimed.error_code) == ("failed", PROCESS_RESTARTED)
        assert reclaimed.finished_at is not None
        # The bus wired at boot is the durable one, so the death is on the truth
        # stream, not only in the row: a client replaying the thread sees it end.
        events = await EventLogRepo(runtime.db).replay(principal, thread.id)

    assert [event.event_type for event in events] == ["run.failed", "error"]
    assert events[0].payload["error_code"] == PROCESS_RESTARTED
    assert events[0].payload["details"]["found_status"] == "running"
    assert runtime.db.closed is True


async def test_boot_expires_overdue_waits_via_the_wired_sweeper(
    env: EnvSettings,
) -> None:
    """T8.1's boot seam at its real call site: the lifespan constructs the
    manager *with* the interrupt repo, so an overdue wait from a dead process
    does not keep its run alive forever — the sweeper expires it and the same
    sweep stamps the run. Planting the interrupt **overdue** (timeout moved
    into the past, not merely pending) is the discriminating choice: the SQL
    narrowing alone would keep this row even with an unwired manager; only
    the wired sweeper ages it. ``Runtime.hitl`` is asserted present at the
    same opportunity — one process, one waiter registry, fixed at boot."""
    app = await create_app(env=env, environ={"OPENAI_API_KEY": "test-key-not-a-secret"})
    runtime = app.state.runtime
    assert runtime.hitl is not None and runtime.interrupts is not None
    user = await UserRepo(runtime.db).create(
        email="waiter@example.test",
        pw_hash="00" * 16 + "$" + "11" * 32,
        pw_alg="scrypt$N=1024,r=16,p=1,dklen=32",
        max_concurrent_runs=1,
        daily_token_budget=1000,
    )
    principal = Principal(user.id)
    thread = await ThreadRepo(runtime.db).create(
        principal, model="m", permission_mode="default"
    )
    run = await RunRepo(runtime.db).create(
        principal,
        thread.id,
        model="m",
        max_turns=5,
        config_version=1,
        status="awaiting_input",
    )
    interrupts = InterruptRepo(runtime.db)
    rec = await interrupts.create(
        principal, run.id, type="permission", prompt={}, timeout_s=60
    )
    await runtime.db.write(
        lambda conn: conn.execute(
            "UPDATE interrupt SET timeout_at = '2020-01-01T00:00:00+00:00'"
            " WHERE id = ?",
            (rec.id,),
        )
    )

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver"
        ) as c,
    ):
        assert (await c.get("/healthz")).status_code == 200
        row = await RunRepo(runtime.db).get(principal, run.id)
        assert row is not None
        assert (row.status, row.error_code) == ("failed", PROCESS_RESTARTED)
        aged = await interrupts.get(principal, rec.id)
        assert aged is not None and aged.status == "expired"

    assert runtime.db.closed is True


# --- healthz needs no session, no config, no DB-read dependency ---------------


async def test_healthz_is_exempt_and_200(client: httpx.AsyncClient) -> None:
    r = await client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


# --- the auth surface is wired through the real middleware chain --------------


async def test_register_login_me_roundtrip(client: httpx.AsyncClient) -> None:
    reg = await client.post(
        "/api/v1/auth/register", json={"email": "ada@example.test", "password": PW}
    )
    assert reg.status_code == 201, reg.text

    login = await client.post(
        "/api/v1/auth/login", json={"email": "ada@example.test", "password": PW}
    )
    assert login.status_code == 200, login.text
    # session cookie present + HttpOnly; the CSRF cookie is the separate,
    # JS-readable one (§8.3).
    set_cookies = login.headers.get_list("set-cookie")
    session = [h for h in set_cookies if h.startswith("vanilla_session=")]
    csrf = [h for h in set_cookies if h.startswith("vanilla_csrf=")]
    assert len(session) == 1 and "HttpOnly" in session[0]
    assert len(csrf) == 1 and "HttpOnly" not in csrf[0]

    me = await client.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["user"]["email"] == "ada@example.test"


async def test_protected_route_is_401_without_session(
    client: httpx.AsyncClient,
) -> None:
    """The session gate is really in front of the routers (§7 whitelist), not
    just the route handler: an unauthenticated GET `/auth/me` is 401."""
    r = await client.get("/api/v1/auth/me")
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "unauthenticated"


async def test_capabilities_requires_session_and_is_desensitized(
    client: httpx.AsyncClient,
) -> None:
    anon = await client.get("/api/v1/capabilities")
    assert anon.status_code == 401
    # log in, then the user-facing capability view works and leaks no config
    # internals (§7 / T1.8 redaction).
    await client.post(
        "/api/v1/auth/register", json={"email": "cap@example.test", "password": PW}
    )
    await client.post(
        "/api/v1/auth/login", json={"email": "cap@example.test", "password": PW}
    )
    r = await client.get("/api/v1/capabilities")
    assert r.status_code == 200, r.text
    for needle in (".yaml", "api_key", "OPENAI", "settings.yaml"):
        assert needle not in r.text


async def test_unknown_path_is_401_not_404(client: httpx.AsyncClient) -> None:
    """The gate runs before routing — no route-enumeration surface (§7)."""
    assert (await client.get("/api/v1/nope")).status_code == 401


# --- a fully-booted runtime is reusable for service-level tests ---------------


async def test_build_runtime_wires_a_shared_limiter(env: EnvSettings) -> None:
    runtime = await build_runtime(
        env=env, environ={"OPENAI_API_KEY": "test-key-not-a-secret"}
    )
    try:
        # one limiter instance feeds both families (namespaced buckets, §8.11)
        assert runtime.sessions._limiter is runtime.registration._limiter
        assert runtime.store.current.version >= 1
        # the DB file was migrated + opened at the injected path
        assert os.path.exists(runtime.db.path)
    finally:
        await runtime.db.close()
