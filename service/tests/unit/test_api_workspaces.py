"""M17/T17.3: ``GET /workspaces/current`` over the real stack.

Booted the way ``http_app`` boots everything (real middleware, real
principal resolution), with the seam *injected* — the standard hermetic
env keeps ``sandbox_mode=off`` precisely so no test reaches for a daemon,
so the running/absent cases come through ``build_runtime(sandbox=…)``
and the degraded case through a double whose ``state`` raises.

What the §7 line promises and these cases pin:

* off mode is an honest ``disabled`` view, not an error;
* the seam's answer maps through verbatim (absent → running + ref);
* a substrate failure is a degraded *view* (200 ``unknown``) — docker's
  own words stay in the service log (§7's sanitization rule);
* every read is a pure read: no workspace directory appears;
* config facts ride the live snapshot and are present with the right
  types — values belong to ops, so none are pinned here (§10's rule).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI
from http_app import (
    API,
    ProviderFactory,
    Session,
    close_live_streams,
    hermetic_environ,
    open_client,
    sign_in,
)

from app.main import create_app
from app.sandbox.base import SandboxDaemonError
from app.sandbox.fake import FakeSandbox, fake_limits
from app.workspace.paths import WorkspacePaths


async def _user_id(user: Session) -> str:
    me = await user.get("/auth/me")
    assert me.status_code == 200, me.text
    user_id: str = me.json()["user"]["user_id"]
    return user_id


@asynccontextmanager
async def booted_with(
    env: Any, provider: ProviderFactory, sandbox: object | None = None
) -> AsyncIterator[FastAPI]:
    """Same teardown order as the shared ``booted`` fixture (streams first)."""
    app = await create_app(
        env=env,
        environ=hermetic_environ(),
        client_factory=provider,
        sandbox=sandbox,
    )
    try:
        yield app
    finally:
        await close_live_streams()
        runtime = app.state.runtime
        await runtime.assembler.settle()
        await runtime.events.close()
        await runtime.clients.aclose()
        await runtime.db.close()


class TestOffMode:
    async def test_disabled_view_and_zero_write_effects(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        async with booted_with(env, provider) as app:
            user = await sign_in(open_client(app), "off@example.test")
            response = await user.get("/workspaces/current")
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["sandbox"] == "disabled"
            assert body["container_ref"] is None
            assert body["root_exists"] is False
            # A status read provisions nothing: not even the parent dir.
            assert not (env.data_dir / "workspaces").exists()
            # Config facts: types only, values belong to the shipped tree.
            assert isinstance(body["image"], str) and body["image"]
            assert body["network_mode"] in {"none", "internal", "per_user_bridge"}
            assert body["idle_ttl_s"] > 0
            assert body["max_live_containers"] >= 1
            await user.client.aclose()

    async def test_anonymous_is_401(self, env: Any, provider: ProviderFactory) -> None:
        async with booted_with(env, provider) as app:
            client = open_client(app)
            response = await client.get(f"{API}/workspaces/current")
            assert response.status_code == 401
            await client.aclose()


class TestSeamStates:
    async def test_absent_then_running_with_the_ref(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        fake = FakeSandbox(limits=fake_limits())
        async with booted_with(env, provider, sandbox=fake) as app:
            user = await sign_in(open_client(app), "live@example.test")
            first = (await user.get("/workspaces/current")).json()
            assert first["sandbox"] == "absent"
            assert first["container_ref"] is None

            user_id = await _user_id(user)
            ws = WorkspacePaths.for_user(env.data_dir, user_id)
            await fake.ensure(ws)

            second = (await user.get("/workspaces/current")).json()
            assert second["sandbox"] == "running"
            assert second["container_ref"] == f"fake-{user_id}"
            # The ensure above created the root; the *read* only reports it.
            assert second["root_exists"] is True
            await user.client.aclose()

    async def test_release_is_not_death_for_the_view(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        fake = FakeSandbox(limits=fake_limits())
        async with booted_with(env, provider, sandbox=fake) as app:
            user = await sign_in(open_client(app), "rel@example.test")
            user_id = await _user_id(user)
            ws = WorkspacePaths.for_user(env.data_dir, user_id)
            await fake.ensure(ws)
            await fake.release(ws)
            body = (await user.get("/workspaces/current")).json()
            assert body["sandbox"] == "running"
            await user.client.aclose()

    async def test_substrate_failure_degrades_to_unknown(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        class _Broken:
            async def state(self, ws: WorkspacePaths) -> Any:
                raise SandboxDaemonError("docker said: /secret/host/path is down")

            async def ensure(self, ws: WorkspacePaths) -> Any:
                raise NotImplementedError

            async def exec(self, *a: Any, **k: Any) -> Any:
                raise NotImplementedError

            async def release(self, ws: WorkspacePaths) -> None:
                raise NotImplementedError

            async def stop(self, ws: WorkspacePaths) -> None:
                raise NotImplementedError

        async with booted_with(env, provider, sandbox=_Broken()) as app:
            user = await sign_in(open_client(app), "down@example.test")
            response = await user.get("/workspaces/current")
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["sandbox"] == "unknown"
            assert body["container_ref"] is None
            # §7's sanitization line: docker's words never ride the response.
            assert "secret" not in response.text
