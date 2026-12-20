"""Integration tests for app.mcp.clients (docs/plan.md T11.2).

Verification per the plan column: the SDK's own server machinery as a stdio
fixture connects and lists tools; a SIGKILLed child reconnects (call-driven
since r3.106: the call that hits the dead session reports it, the backoff
rebuilds the child); a failing server degrades without blocking boot or
serving. On top of the listed cases (fakes for the timing-sensitive ones, the
real SDK for the three named acceptances): enter/exit pairing when the
handshake fails, plan re-refusal landing in findings instead of an exception,
reconcile keeping unchanged sessions alive while replacing changed ones (the
reload contract of invariant #6 at the connection layer), backoff reset after
success, **call-reported session death treated as disconnect**, **zero
protocol traffic while a session idles** (the r3.106 regression guard: this is
what the interval ping used to emit), and status/findings carrying no endpoint
or secret material (§7 redaction by construction).

Never ``os.waitpid`` here: the children belong to the running asyncio loop's
child watcher, and stealing their exit status would break the SDK's own
cleanup. Liveness is probed with ``kill(pid, 0)`` alone.
"""

from __future__ import annotations

import asyncio
import os
import signal
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Self

import pytest
from mcp import types
from pydantic import SecretStr

from app.config.schema import MCPConfig, MCPServerConfig, MCPTransport
from app.mcp.clients import MCPClients, MCPServerHealth

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "mcp" / "stdio_server.py"


class StubSnapshot:
    """The two attributes MCPClients reads off ``store.current``."""

    def __init__(self, mcp: MCPConfig) -> None:
        self.mcp = mcp

    def source_for(self, filename: str) -> str:
        return f"config/{filename}"


class StubStore:
    def __init__(self, mcp: MCPConfig) -> None:
        self.current = StubSnapshot(mcp)


def stdio_server(name: str, command: str, *args: str, **kw: Any) -> MCPServerConfig:
    return MCPServerConfig(
        name=name,
        transport=MCPTransport.STDIO,
        command=command,
        args=list(args),
        **kw,
    )


def roster(*servers: MCPServerConfig, timeout: float = 30.0) -> MCPConfig:
    return MCPConfig(servers=list(servers), connect_timeout_s=timeout)


def make_clients(store: StubStore, tmp_path: Path, **kw: Any) -> MCPClients:
    return MCPClients(
        store,
        repo_root=tmp_path,
        config_dir=tmp_path / "config",
        **kw,
    )


async def wait_until(pred: Any, timeout: float, why: str) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return
        await asyncio.sleep(0.05)
    pytest.fail(f"condition not met within {timeout}s: {why}")


# ---------------------------------------------------------------------------
# fake-transport contract tests (fast, deterministic)
# ---------------------------------------------------------------------------


class FakeClient:
    """Duck-types the SDK ``Client`` subset the owner loop touches.

    ``traffic`` counts every protocol verb this client answers (``list_tools``
    and ``call_tool``), so a test can assert that a parked session emits
    nothing: with the old interval ping the counter grew on its own, and it is
    the only way to pin "no background requests" as a contract rather than as
    the absence of a line of code.
    """

    def __init__(
        self,
        name: str,
        *,
        enter_error: BaseException | None = None,
        call_error: BaseException | None = None,
        tools: tuple[str, ...] = ("t1", "t2"),
    ) -> None:
        self.name = name
        self.enter_error = enter_error
        self.call_error = call_error
        self.tool_names = tools
        self.entered = 0
        self.exits = 0
        self.traffic = 0

    async def __aenter__(self) -> Self:
        self.entered += 1
        if self.enter_error is not None:
            raise self.enter_error
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None = None,
        exc_val: BaseException | None = None,
        exc_tb: object = None,
    ) -> None:
        self.exits += 1

    async def list_tools(self) -> Any:
        self.traffic += 1
        return SimpleNamespace(
            tools=[
                types.Tool(name=n, description="", input_schema={"type": "object"})
                for n in self.tool_names
            ]
        )

    async def call_tool(self, name: str, arguments: Any = None) -> Any:
        # tool-level failure is a RESULT (isError), never an exception; an
        # exception here is transport/session death, which is what r3.106's
        # fault path listens for.
        self.traffic += 1
        if self.call_error is not None:
            raise self.call_error
        return SimpleNamespace(content=[], isError=False)


class Factory:
    """Records every client built, per server name, in build order."""

    def __init__(self, builder: Any) -> None:
        self.builder = builder
        self.built: dict[str, list[FakeClient]] = {}

    def __call__(self, spec: Any) -> FakeClient:
        client = self.builder(spec)
        self.built.setdefault(spec.name, []).append(client)
        return client

    def latest(self, name: str) -> FakeClient:
        return self.built[name][-1]


async def test_connect_lists_parks_and_closes_gracefully(tmp_path: Path) -> None:
    store = StubStore(roster(stdio_server("a", "npx")))
    factory = Factory(lambda spec: FakeClient(spec.name))
    mcp = make_clients(store, tmp_path, client_factory=factory)
    await mcp.start()

    (status,) = mcp.status()
    assert status.health is MCPServerHealth.CONNECTED
    assert status.tool_count == 2
    assert [t.name for t in mcp.tools("a")] == ["t1", "t2"]
    client = factory.latest("a")
    assert client.entered == 1 and client.exits == 0
    assert mcp.client("a") is client
    assert mcp.findings() == ()

    await mcp.stop()
    assert client.exits == 1  # graceful unwind through finally, not cancel
    assert mcp.client("a") is None


async def test_failed_handshake_degrades_and_never_exits_unentered(
    tmp_path: Path,
) -> None:
    boom = OSError("exec of mcp-server-filesystem failed")
    store = StubStore(roster(stdio_server("a", "npx")))
    factory = Factory(lambda spec: FakeClient(spec.name, enter_error=boom))
    mcp = make_clients(
        store,
        tmp_path,
        client_factory=factory,
        backoff_base_s=0.05,
        backoff_cap_s=0.1,
    )
    t0 = time.monotonic()
    await mcp.start()  # settles with a failure; does NOT raise or hang
    assert time.monotonic() - t0 < 2.0

    (status,) = mcp.status()
    assert status.health is MCPServerHealth.DEGRADED
    assert "OSError" in (status.last_error or "")
    client = factory.latest("a")
    assert client.entered == 1 and client.exits == 0  # pairing rule
    assert mcp.client("a") is None

    # backoff retries keep running in the background...
    await wait_until(lambda: len(factory.built["a"]) >= 3, 2.0, "retries")
    # ...and degradation is reported against the ROSTER position (§12 door)
    (finding,) = mcp.findings()
    assert finding.level == "warning"
    assert finding.path == "servers[0]"
    assert finding.source == "config/mcp.yaml"
    assert "degraded" in finding.message
    await mcp.stop()


async def test_idle_session_emits_no_traffic(tmp_path: Path) -> None:
    """r3.106's regression guard: a parked connection is SILENT.

    The interval ping used to answer a protocol verb on every heartbeat, so a
    rostered remote server cost thousands of paid requests per idle day. The
    counter has to be read across a wait — "the code has no timer" is not a
    fact a test can see, but "nothing was called" is.
    """
    store = StubStore(roster(stdio_server("a", "npx")))
    factory = Factory(lambda spec: FakeClient(spec.name))
    mcp = make_clients(store, tmp_path, client_factory=factory)
    await mcp.start()
    first = factory.latest("a")
    assert first.traffic == 1  # the connect-time tools/list

    # parked wall time, not a claim about intervals: this fails if any periodic
    # probe is re-introduced at a sub-second cadence, and the counter — not the
    # absence of a timer — is what a test can actually observe
    await asyncio.sleep(0.5)
    (status,) = mcp.status()
    assert status.health is MCPServerHealth.CONNECTED
    assert first.traffic == 1  # nothing asked of the session while idle
    assert first.entered == 1 and first.exits == 0  # and it is still the same one
    await mcp.stop()


async def test_call_failure_drops_session_and_reconnects(tmp_path: Path) -> None:
    """Demand-driven liveness (r3.106): the failed call IS the probe.

    Three contracts pinned at once: the caller still sees its exception (no
    silent replay of a non-idempotent ``tools/call``), the entry goes
    DEGRADED with its catalog withdrawn (so a new generation cannot be
    offered tools that have no session behind them), and the owner task
    rebuilds the connection — at the BASE delay, because one dead session is
    not evidence of a refusing server.
    """
    store = StubStore(roster(stdio_server("a", "npx")))
    factory = Factory(lambda spec: FakeClient(spec.name))
    mcp = make_clients(store, tmp_path, client_factory=factory, backoff_base_s=0.02)
    await mcp.start()
    first = factory.latest("a")
    assert mcp.client("a") is first
    epoch_before = mcp.epoch
    first.call_error = ConnectionError("session is gone")

    with pytest.raises(ConnectionError):
        await mcp.call_tool("a", "t1", {})

    # reported, not swallowed, and the entry is visibly degraded right now
    (status,) = mcp.status()
    assert status.health is MCPServerHealth.DEGRADED
    assert "ConnectionError" in (status.last_error or "")
    assert mcp.client("a") is None
    assert mcp.tools("a") == ()
    assert mcp.epoch > epoch_before  # T11.3's cache key moved: new runs rebuild
    assert len(mcp.findings()) == 1  # the degraded window is a finding

    # and the reconnect lands on a fresh session, with the dropped one closed
    # cleanly on the way (asserted after the wait: the owner task unwinds on
    # its own scheduling, not inside the caller's)
    await wait_until(
        lambda: len(factory.built["a"]) >= 2 and mcp.client("a") is not first,
        3.0,
        "reconnect after fault",
    )
    assert first.exits == 1
    assert first.traffic == 2  # tools/list at connect, the one failing call
    (status,) = mcp.status()
    assert status.health is MCPServerHealth.CONNECTED
    assert status.tool_count == 2
    assert status.attempts == 0  # attempts counts failed HANDSHAKES, not faults
    assert status.last_error is None  # healed: nothing stale left to report
    await mcp.stop()


async def test_stale_client_failure_does_not_fault_the_live_session(
    tmp_path: Path,
) -> None:
    """The identity guard in ``_drop_session``: one call in flight on a
    replaced client must not tear down the session that replaced it."""
    store = StubStore(roster(stdio_server("a", "npx")))
    live = FakeClient("a")
    stale = FakeClient("a")
    mcp = make_clients(store, tmp_path, client_factory=lambda spec: live)
    await mcp.start()
    assert mcp.client("a") is live

    mcp._drop_session(mcp._entries["a"], stale, ConnectionError("old pipe"))

    assert mcp.client("a") is live  # untouched
    assert mcp.status()[0].health is MCPServerHealth.CONNECTED
    assert stale.exits == 0  # this method does not close; the owner loop owns it
    await mcp.stop()


async def test_status_and_findings_never_echo_endpoints_or_secrets(
    tmp_path: Path,
) -> None:
    leaky = ConnectionError("POST https://user:hunter2@mcp.example.com/mcp failed")
    store = StubStore(
        roster(
            MCPServerConfig(
                name="remote",
                transport=MCPTransport.STREAMABLE_HTTP,
                url="https://mcp.example.com/mcp",
                headers={"AUTHORIZATION": SecretStr("Bearer hunter2")},
                connect_timeout_s=1.0,
            )
        )
    )
    factory = Factory(lambda spec: FakeClient(spec.name, enter_error=leaky))
    mcp = make_clients(store, tmp_path, client_factory=factory, backoff_base_s=0.05)
    await mcp.start()
    (status,) = mcp.status()
    assert status.health is MCPServerHealth.DEGRADED
    for text in (repr(status), repr(mcp.findings()), status.last_error or ""):
        assert "hunter2" not in text
        assert "example.com" not in text
    assert "endpoint details omitted" in (status.last_error or "")
    await mcp.stop()


async def test_refused_plan_degrades_to_findings_not_a_crash(tmp_path: Path) -> None:
    # a roster that never passed the loader's containment (T12 plugin source)
    store = StubStore(roster(stdio_server("bad", "srv", "--root", "../etc")))
    mcp = make_clients(store, tmp_path, client_factory=lambda s: FakeClient(s.name))
    await mcp.start()  # must not raise
    assert mcp.status() == ()
    (finding,) = mcp.findings()
    assert finding.level == "warning"
    assert "MCP plan refused" in finding.message
    assert "hunter" not in finding.message  # problems quoted, not plan values
    # reconcile keeps the old (empty) state rather than tearing anything down
    await mcp.reconcile(SimpleNamespace(ok=True))
    assert mcp.status() == ()
    await mcp.stop()


async def test_reconcile_diffs_the_plan_and_keeps_unchanged_sessions(
    tmp_path: Path,
) -> None:
    a = stdio_server("a", "npx")
    b = stdio_server("b", "uvx", "pkg")
    c = stdio_server("c", "python")
    d = stdio_server("d", "sleep", enabled=False)
    store = StubStore(roster(a, b, c, d))
    factory = Factory(lambda spec: FakeClient(spec.name))
    mcp = make_clients(store, tmp_path, client_factory=factory, backoff_base_s=0.02)
    await mcp.start()
    a_client = factory.latest("a")
    b_client = factory.latest("b")
    assert set(factory.built) == {"a", "b", "c"}  # disabled never built

    # generation 2: a unchanged, b changed (args), c removed, e added, d enabled
    store.current = StubSnapshot(
        roster(
            stdio_server("a", "npx"),
            stdio_server("b", "uvx", "pkg", "--extra"),
            stdio_server("e", "node"),
            stdio_server("d", "sleep", enabled=True),
        )
    )
    await mcp.reconcile(SimpleNamespace(ok=True))

    assert factory.latest("a") is a_client  # unchanged: same live session
    assert a_client.exits == 0
    assert b_client.exits == 1 and len(factory.built["b"]) == 2  # changed: replaced
    assert factory.latest("c").exits == 1  # removed: stopped gracefully
    assert len(factory.built["e"]) == 1  # added: started
    assert len(factory.built["d"]) == 1  # newly enabled: started
    assert {s.name for s in mcp.status()} == {"a", "b", "d", "e"}
    await mcp.stop()


async def test_reconcile_ignores_rejected_and_prestart_reports(tmp_path: Path) -> None:
    store = StubStore(roster(stdio_server("a", "npx")))
    factory = Factory(lambda spec: FakeClient(spec.name))
    mcp = make_clients(store, tmp_path, client_factory=factory)
    await mcp.reconcile(SimpleNamespace(ok=True))  # before start(): no-op
    assert factory.built == {}
    await mcp.start()
    store.current = StubSnapshot(roster())
    await mcp.reconcile(SimpleNamespace(ok=False))  # rejected reload: keep serving
    assert {s.name for s in mcp.status()} == {"a"}
    await mcp.stop()
    assert mcp.status() == ()


# ---------------------------------------------------------------------------
# the three named acceptance cases, on the REAL SDK with a stdio child
# ---------------------------------------------------------------------------


def fixture_server(pid_file: Path, *, timeout: float = 15.0) -> MCPServerConfig:
    return stdio_server(
        "fixture",
        sys.executable,
        str(FIXTURE),
        env={"VANILLA_FIXTURE_PID_FILE": SecretStr(str(pid_file))},
        connect_timeout_s=timeout,
    )


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True  # exists (zombie or not): the SDK's teardown owns reaping


def read_pid(pid_file: Path) -> int | None:
    try:
        return int(pid_file.read_text())
    except (OSError, ValueError):
        return None


async def test_stdio_fixture_connects_lists_and_stops_cleanly(
    tmp_path: Path,
) -> None:
    pid_file = tmp_path / "child.pid"
    store = StubStore(roster(fixture_server(pid_file)))
    mcp = make_clients(store, tmp_path)
    await mcp.start()

    (status,) = mcp.status()
    assert status.health is MCPServerHealth.CONNECTED
    assert status.tool_count == 6
    assert {t.name for t in mcp.tools("fixture")} == {
        "echo",
        "wipe",
        "fail",
        "pick",
        "visit",
        "sample",
    }
    pid = read_pid(pid_file)
    assert pid is not None and alive(pid)

    await mcp.stop()
    await wait_until(lambda: not alive(pid), 5.0, "child reaped after stop")


async def test_stdio_child_killed_reconnects(tmp_path: Path) -> None:
    pid_file = tmp_path / "child.pid"
    store = StubStore(roster(fixture_server(pid_file)))
    mcp = make_clients(store, tmp_path, backoff_base_s=0.2)
    await mcp.start()
    assert mcp.status()[0].health is MCPServerHealth.CONNECTED
    pid1 = read_pid(pid_file)
    assert pid1 is not None

    # a live session answers first, so "the call below failed" means the kill
    # is what broke it and not the fixture
    live_call = await mcp.call_tool("fixture", "echo", {"text": "hi"})
    assert live_call is not None and not live_call.is_error

    os.kill(pid1, signal.SIGKILL)
    # r3.106: nothing probes an idle connection, so the kill is discovered BY
    # this call. A dead child fails the write leg at once; the bounded worst
    # case (a transport that neither answers nor errors) is the entry's own
    # connect_timeout_s, which is the SDK session read timeout.
    # which exception is the SDK's business (a dead child answers with
    # whatever the transport noticed first), so the claim is "it raised"
    raised: BaseException | None = None
    try:
        await mcp.call_tool("fixture", "echo", {"text": "hi"})
    except BaseException as exc:  # noqa: BLE001 — catching IS the assertion
        raised = exc
    assert raised is not None, "a call on the killed child must fail, not answer"
    assert mcp.status()[0].health is MCPServerHealth.DEGRADED
    assert mcp.client("fixture") is None

    # backoff elapses, a NEW child answers tools/list, and the next call works
    await wait_until(
        lambda: (
            (pid := read_pid(pid_file)) is not None
            and pid != pid1
            and mcp.status()[0].health is MCPServerHealth.CONNECTED
        ),
        20.0,
        "reconnect after SIGKILL",
    )
    pid2 = read_pid(pid_file)
    assert pid2 is not None
    (status,) = mcp.status()
    assert status.tool_count == 6
    # one failed connect attempt at most: the fault itself is not an attempt
    assert status.attempts <= 1
    healed = await mcp.call_tool("fixture", "echo", {"text": "hi"})
    assert healed is not None and not healed.is_error
    await mcp.stop()
    await wait_until(lambda: not alive(pid2), 5.0, "reconnected child reaped too")


async def test_hanging_child_times_out_without_blocking_start(
    tmp_path: Path,
) -> None:
    # `sleep -` speaks no MCP: the handshake can only time out. The healthy
    # sibling must still connect, and start() must return on the timeout
    # budget, not the child's lifetime.
    pid_file = tmp_path / "child.pid"
    store = StubStore(
        roster(
            stdio_server(
                "hang",
                sys.executable,
                "-c",
                "import time; time.sleep(300)",
                connect_timeout_s=1.0,
            ),
            fixture_server(pid_file),
        )
    )
    mcp = make_clients(store, tmp_path)
    t0 = time.monotonic()
    await mcp.start()
    elapsed = time.monotonic() - t0
    assert elapsed < 12.0, f"start blocked for {elapsed:.1f}s"

    by_name = {s.name: s for s in mcp.status()}
    assert by_name["hang"].health is MCPServerHealth.DEGRADED
    assert "timed out" in (by_name["hang"].last_error or "").lower()
    assert by_name["fixture"].health is MCPServerHealth.CONNECTED
    await mcp.stop()
