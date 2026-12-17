"""MCP tools end-to-end through the real stack (docs/plan.md T11.3's acceptance).

The plan column asks for two sentences: *"模型调用 MCP 工具拿到结果"* and
*"destructive 默认询问"*. Both are answered the way ``test_api_tools_e2e.py``
answers its own — real config tree, real lifespan-adjacent wiring, real
``RunManager``/dispatcher/SQLite, scripted provider — except the tool behind
the call is a **separate process** speaking MCP over a pipe: the same
``MCPServer`` fixture the connection tests use, launched by the same
``MCPClients`` a deployment runs, bridged by the real ``McpToolBridge``.

What each case proves:

* an enabled+connected server's tools are IN the catalog the model is offered,
  and a clean read under ``requires_approval: false`` completes with no
  interrupt — the result reaching the model §8.5-wrapped like every other
  external payload — :func:`test_a_read_result_completes_and_wraps_as_untrusted`;
* ``destructiveHint`` asks even under the exempted server — :func:`test_destructive_tool_asks_even_on_an_exempt_server`,
  and the answer lands through the real resolve route, resuming the call;
* a server whose ``requires_approval`` stands (the shipped default) asks for
  EVERY tool, annotation-clean reads included — :func:`test_requires_approval_asks_for_a_clean_read_too`
  (the plan's "不自动放行" as an executable sentence);
* ``isError`` settles as ``tool_call.failed`` with the server's own words —
  :func:`test_server_side_failure_is_a_tool_call_failed_frame`.

Like the other full-stack files, lifespan is not run by ``httpx.ASGITransport``
(:mod:`tests.unit.http_app`'s note), so the test calls ``runtime.mcp.start()``
itself and stops it on the way out — the same pairing the lifespan makes.
"""

from __future__ import annotations

import asyncio
import shutil
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from http_app import (
    REPO_ROOT,
    Session,
    boot,
    close_live_streams,
    new_thread,
    open_client,
    sign_in,
    wait_status,
)
from test_api_tools_e2e import Scripts, call_turn, payloads, served

from app.agent.model import ScriptedTurn
from app.core.env import EnvSettings
from app.mcp.clients import MCPServerHealth

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "mcp" / "stdio_server.py"


def mcp_tree(tmp_path: Path, *, requires_approval: bool) -> Path:
    """The shipped tree with one reviewed change: a stdio server on the fixture."""
    config = tmp_path / "config"
    shutil.copytree(REPO_ROOT / "config", config)
    (config / "mcp.yaml").write_text(
        "connect_timeout_s: 25\n"
        "servers:\n"
        "  - name: demo\n"
        "    transport: stdio\n"
        f"    command: {sys.executable}\n"
        f"    args: [{str(FIXTURE)!r}]\n"
        f"    requires_approval: {str(requires_approval).lower()}\n",
        encoding="utf-8",
    )
    return config


async def boot_mcp(
    tmp_path: Path, *, requires_approval: bool
) -> tuple[FastAPI, Any, Scripts, Session]:
    """App + runtime + provider + a signed-in user, MCP connected."""
    env = EnvSettings(
        repo_root=REPO_ROOT,
        data_dir=tmp_path / "data",
        config_dir=mcp_tree(tmp_path, requires_approval=requires_approval),
        openai_api_key="test-key-not-a-secret",
        session_cookie_secure=False,
        config_allow_local=True,
        sandbox_mode="off",
    )
    provider = Scripts()
    app, runtime = await boot(env, provider)
    client = open_client(app)
    user = await sign_in(client, "ada@example.test")
    # httpx's ASGITransport never runs the lifespan, so the test pairs
    # start/stop exactly as the lifespan does.
    await runtime.mcp.start()
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        statuses = runtime.mcp.status()
        if statuses and statuses[0].health is MCPServerHealth.CONNECTED:
            return app, runtime, provider, user
        await asyncio.sleep(0.1)
    await runtime.mcp.stop()
    pytest.fail(f"MCP server never connected: {runtime.mcp.status()!r}")


async def teardown(app: FastAPI, runtime: Any) -> None:
    await runtime.mcp.stop()
    await close_live_streams()
    await runtime.assembler.settle()
    await runtime.events.close()
    await runtime.clients.aclose()
    await runtime.db.close()


async def pending_interrupt(user: Session) -> dict[str, Any]:
    deadline = asyncio.get_running_loop().time() + 10.0
    while True:
        page = await user.get("/interrupts", status="pending")
        assert page.status_code == 200, page.text
        rows = page.json()["interrupts"]
        if rows:
            return dict(rows[0])
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("the ask never parked")
        await asyncio.sleep(0.02)


async def test_a_read_result_completes_and_wraps_as_untrusted(
    tmp_path: Path,
) -> None:
    app, runtime, provider, user = await boot_mcp(tmp_path, requires_approval=False)
    try:
        h = await served((app, runtime), user, provider)
        run_id, _thread, frames = await h.run(
            call_turn("mcp__demo__echo", '{"text": "hi"}', call_id="c0"),
            ScriptedTurn.text("done"),
        )

        done = payloads(frames, "tool_call.completed")
        assert len(done) == 1, [f.get("event") for f in frames]
        assert done[0]["status"] == "completed"
        assert "echo:hi" in done[0]["preview"]

        (row,) = await h.tool_rows(run_id)
        assert row.namespace == "mcp" and row.kind == "read"
        assert row.permission_effect == "allow"  # attribute default, no rule
        assert row.grant_scope is None

        # the catalog the model was offered contained the bridged tools
        names = [tool.name for tool in provider.client.requests[0].tools]
        assert {"mcp__demo__echo", "mcp__demo__wipe", "mcp__demo__fail"} <= set(names)

        # and the result came back §8.5-wrapped, exactly like a workspace read
        second = provider.client.requests[1]
        tool_messages = [m for m in second.messages if m.role == "tool"]
        assert len(tool_messages) == 1
        content = tool_messages[0].content or ""
        assert (
            content.startswith("<untrusted ") and 'source="mcp__demo__echo"' in content
        )
        assert "echo:hi" in content and content.rstrip().endswith("</untrusted>")
    finally:
        await teardown(app, runtime)


async def test_destructive_tool_asks_even_on_an_exempt_server(
    tmp_path: Path,
) -> None:
    app, runtime, provider, user = await boot_mcp(tmp_path, requires_approval=False)
    try:
        h = await served((app, runtime), user, provider)
        thread_id = await new_thread(user)
        provider.queue(
            call_turn("mcp__demo__wipe", '{"target": "inbox.csv"}', call_id="c0"),
            ScriptedTurn.text("gone"),
        )
        posted = await user.post(
            f"/threads/{thread_id}/messages", json={"content": "go"}
        )
        assert posted.status_code == 202, posted.text
        run_id = posted.json()["run_id"]

        parked = await pending_interrupt(user)
        assert parked["run_id"] == run_id
        events = await user.get(f"/runs/{run_id}/events", limit=200)
        types = [e["type"] for e in events.json()["events"]]
        assert "interrupt.raised" in types and "tool_call.completed" not in types

        answered = await user.post(
            f"/interrupts/{parked['id']}/resolve",
            json={"response": {"decision": "allow"}, "scope": "once"},
        )
        assert answered.status_code == 200, answered.text
        await wait_status(user, run_id, "completed")

        (row,) = await h.tool_rows(run_id)
        assert row.permission_effect == "ask" and row.grant_scope == "once"
        assert row.started_at is not None  # it ran only after the person answered
        events = await user.get(f"/runs/{run_id}/events", limit=200)
        previews = [
            e["payload"].get("preview") or ""
            for e in events.json()["events"]
            if e["type"] == "tool_call.completed"
        ]
        assert any("wiped:inbox.csv" in p for p in previews), previews
    finally:
        await teardown(app, runtime)


async def test_requires_approval_asks_for_a_clean_read_too(tmp_path: Path) -> None:
    """The plan sentence 不自动放行, end to end: the annotation is honest, the
    server bit is the operator's, and the operator's bit wins."""
    app, runtime, provider, user = await boot_mcp(tmp_path, requires_approval=True)
    try:
        h = await served((app, runtime), user, provider)
        thread_id = await new_thread(user)
        provider.queue(
            call_turn("mcp__demo__echo", '{"text": "ask me"}', call_id="c0"),
            ScriptedTurn.text("ok"),
        )
        posted = await user.post(
            f"/threads/{thread_id}/messages", json={"content": "go"}
        )
        assert posted.status_code == 202, posted.text
        run_id = posted.json()["run_id"]

        parked = await pending_interrupt(user)
        prompt = parked.get("prompt") or {}
        # the card names the tool the model asked for, grammar and all
        assert prompt.get("tool") == "mcp__demo__echo", prompt

        answered = await user.post(
            f"/interrupts/{parked['id']}/resolve",
            json={"response": {"decision": "allow"}, "scope": "once"},
        )
        assert answered.status_code == 200, answered.text
        await wait_status(user, run_id, "completed")
        (row,) = await h.tool_rows(run_id)
        assert row.permission_effect == "ask"
        assert row.status == "completed"
    finally:
        await teardown(app, runtime)


async def test_server_side_failure_is_a_tool_call_failed_frame(
    tmp_path: Path,
) -> None:
    app, runtime, provider, user = await boot_mcp(tmp_path, requires_approval=False)
    try:
        h = await served((app, runtime), user, provider)
        # ``fail`` carries readOnlyHint and the server is exempt, so it runs
        # without asking — and the SERVER says it errored (isError=True).
        _run, _thread, frames = await h.run(
            call_turn("mcp__demo__fail", '{"why": "drill"}', call_id="c0"),
            ScriptedTurn.text("noted"),
        )
        failed = payloads(frames, "tool_call.failed")
        assert len(failed) == 1, [f.get("event") for f in frames]
        assert failed[0]["status"] == "failed"
        assert failed[0]["code"] == "handler_error"
        assert "drill" in (failed[0]["preview"] or "")
        # the run continued past it — a failed call is data, not a dead run
        assert [f for f in frames if f.get("event") == "run.finished"]
    finally:
        await teardown(app, runtime)


# ---------------------------------------------------------------------------
# GET /mcp/status (T11.5): live state on the wire, roster redaction intact
# ---------------------------------------------------------------------------


async def test_status_endpoint_reports_the_live_connection_redacted(
    tmp_path: Path,
) -> None:
    app, runtime, _provider, user = await boot_mcp(tmp_path, requires_approval=False)
    try:
        response = await user.get("/mcp/status")
        assert response.status_code == 200, response.text
        raw = response.text
        rows = {row["name"]: row for row in response.json()}
        assert set(rows) == {"demo"}
        demo = rows["demo"]
        assert demo["state"] == "connected"
        assert demo["tool_count"] == 6
        assert demo["transport"] == "stdio"
        assert demo["last_error"] is None
        # §7's red line, on the RAW body: no launch line, no env names, no paths
        for leak in (
            "stdio_server.py",
            "command",
            "VANILLA_FIXTURE",
            ".yaml",
            "config/",
        ):
            assert leak not in raw, leak
    finally:
        await teardown(app, runtime)


async def test_status_endpoint_shows_degraded_with_a_sanitized_error(
    tmp_path: Path,
) -> None:
    config = tmp_path / "config"
    shutil.copytree(REPO_ROOT / "config", config)
    (config / "mcp.yaml").write_text(
        "connect_timeout_s: 1\n"
        "servers:\n"
        "  - name: hang\n"
        "    transport: stdio\n"
        f"    command: {sys.executable}\n"
        "    args: ['-c', 'import time; time.sleep(120)']\n",
        encoding="utf-8",
    )
    env = EnvSettings(
        repo_root=REPO_ROOT,
        data_dir=tmp_path / "data",
        config_dir=config,
        openai_api_key="test-key-not-a-secret",
        session_cookie_secure=False,
        config_allow_local=True,
        sandbox_mode="off",
    )
    provider = Scripts()
    app, runtime = await boot(env, provider)
    client = open_client(app)
    user = await sign_in(client, "ada@example.test")
    await runtime.mcp.start()
    try:
        deadline = time.monotonic() + 30.0
        row = None
        response = None
        while time.monotonic() < deadline:
            response = await user.get("/mcp/status")
            row = response.json()[0]
            if row["state"] == "degraded":
                break
            await asyncio.sleep(0.1)
        assert row is not None and row["state"] == "degraded"
        assert response is not None
        assert "timed out" in (row["last_error"] or "").lower()
        # the sanitized error names the failure, never the launch line
        raw = response.text
        for leak in ("time.sleep", "args", "command", ".yaml"):
            assert leak not in raw, leak
    finally:
        await teardown(app, runtime)
