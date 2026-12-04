"""Unit tests for ``app.tools.dispatcher`` (docs/plan.md T6.2).

The plan's verification column names three things — *"并行 safe 总耗时≈max; unsafe
串行; 超时→TOOL_CALL_FAILED"* — and they are groups A and B. The rest covers what the
dispatcher owns and nothing else does: the ``tool_call`` row lifecycle (§6), the
artifact spill behind ``message_part.artifact_id``, the M7 gate seam, and the two
exception classes that must *not* become results (cancellation, contract bugs).

Rows are written against a real migrated SQLite (T2.1's factory), because the
claims under test are about status transitions and foreign keys — a fake repo
would assert the shape of our own lies.
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from tool_helpers import ReadFileArgs, builtin_spec, make_snapshot, tools_config

from app.agent.loop import ToolOutcome as LoopToolOutcome
from app.agent.model import ModelToolCall
from app.core.clock import FakeClock
from app.core.principal import Principal
from app.db.artifacts import ArtifactRecord, ArtifactStore
from app.db.migrate import migrate_database
from app.db.sqlite import SqliteDatabase
from app.db.tool_calls import ToolCallRecord, ToolCallRepo
from app.tools.base import (
    ToolContext,
    ToolContractError,
    ToolKind,
    ToolOutcome,
    ToolResult,
    ToolSpec,
)
from app.tools.dispatcher import (
    ERROR_MESSAGE_MAX_CHARS,
    Approval,
    GateDecision,
    PermissionAsk,
    ToolDispatcher,
    truncate_text,
)
from app.tools.registry import ToolRegistry
from app.workspace.paths import WorkspacePaths

U1 = Principal("u1")
RUN_ID = "r1"
THREAD_ID = "t1"


@dataclass
class Timeline:
    """Records handler enter/exit order so scheduling claims are checkable."""

    active: int = 0
    peak: int = 0
    events: list[str] = field(default_factory=list)

    def enter(self, name: str) -> None:
        self.active += 1
        self.peak = max(self.peak, self.active)
        self.events.append(f"start:{name}")

    def exit(self, name: str) -> None:
        self.active -= 1
        self.events.append(f"end:{name}")


class Harness:
    def __init__(self, db: SqliteDatabase, data_dir: Path) -> None:
        self.db = db
        self.data_dir = data_dir
        self.tool_calls = ToolCallRepo(db)
        self.artifacts = ArtifactStore(db, data_dir)
        self.clock = FakeClock()
        self.timeline = Timeline()
        self.snapshot = make_snapshot(tools=tools_config({}))

    def registry(self, *specs: ToolSpec) -> ToolRegistry:
        return ToolRegistry.build(self.snapshot, list(specs))

    def dispatcher(
        self,
        *specs: ToolSpec,
        gate: Any = None,
        artifacts: Any = ...,
        tool_calls: Any = ...,
        approvals: Any = None,
        resumed_calls: dict[str, int] | None = None,
        sandbox: object | None = None,
    ) -> ToolDispatcher:
        """``artifacts``/``tool_calls`` accept test doubles (the seam types are
        protocols); the sentinel default means "the real ones".

        ``approvals`` is T8.2's channel seam and ``resumed_calls`` the resume map — both
        default to nothing, which is the production posture of a build with no HITL
        wiring (an ``ask`` then keeps its terminal refusal).
        """
        return ToolDispatcher(
            principal=U1,
            thread_id=THREAD_ID,
            run_id=RUN_ID,
            registry=self.registry(*specs),
            tool_calls=self.tool_calls if tool_calls is ... else tool_calls,
            artifacts=self.artifacts if artifacts is ... else artifacts,
            workspace=WorkspacePaths(user_id="u1", root=self.db.path.parent),
            snapshot=self.snapshot,
            sandbox=sandbox,
            gate=gate,
            approvals=approvals,
            resumed_calls=resumed_calls,
            clock=self.clock,
        )

    async def rows(self) -> list[ToolCallRecord]:
        return await self.tool_calls.list_by_run(U1, RUN_ID)


def call(call_id: str, name: str, arguments: str = "{}") -> ModelToolCall:
    return ModelToolCall(id=call_id, name=name, arguments=arguments)


async def _never(_ctx: ToolContext, _args: Any) -> ToolResult:
    """A handler that must not run — every case that asserts a refusal."""
    raise AssertionError("the handler must not have been reached")


def handler(
    fn: Any,
    *,
    name: str = "read_file",
    kind: ToolKind = ToolKind.READ,
    concurrency_safe: bool = True,
    args_model: Any = ReadFileArgs,
    **flags: Any,
) -> ToolSpec:
    return builtin_spec(
        name,
        description=f"{name} under test",
        kind=kind,
        args_model=args_model,
        handler=fn,
        concurrency_safe=concurrency_safe,
        **flags,
    )


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[Harness]:
    path = tmp_path / "vanilla.db"
    migrate_database(path)

    def seed(conn: sqlite3.Connection) -> None:
        ts = "2026-01-01T00:00:00+00:00"
        conn.execute(
            "INSERT INTO users(id, email, pw_hash, pw_alg, max_concurrent_runs,"
            " daily_token_budget, created_at) VALUES ('u1','u1@x.test','h','s',1,9,"
            " ?)",
            (ts,),
        )
        conn.execute(
            "INSERT INTO workspace(id, user_id, root_path, created_at)"
            " VALUES ('w1','u1','workspaces/u1',?)",
            (ts,),
        )
        conn.execute(
            "INSERT INTO thread(id, user_id, workspace_id, model, permission_mode,"
            " created_at, updated_at) VALUES (?, 'u1','w1','m','default',?,?)",
            (THREAD_ID, ts, ts),
        )
        conn.execute(
            "INSERT INTO run(id, thread_id, user_id, status, model, max_turns,"
            " config_version, started_at) VALUES (?, 't1','u1','running','m',3,1,?)",
            (RUN_ID, ts),
        )

    conn = sqlite3.connect(path)
    try:
        seed(conn)
        conn.commit()
    finally:
        conn.close()
    db = SqliteDatabase.open(path)
    try:
        yield Harness(db, tmp_path)
    finally:
        await db.close()


# ---------------------------------------------------------------------------
# A. scheduling
# ---------------------------------------------------------------------------


async def test_safe_calls_run_concurrently_and_cost_about_max(h: Harness) -> None:
    """The plan's first acceptance line. ``peak`` is the structural claim (they
    really were in flight together); the wall-clock bound is the practical one
    (a batch of three 60ms reads must not serialize into 180ms)."""

    async def slow(_ctx: ToolContext, _args: Any) -> ToolResult:
        h.timeline.enter("slow")
        await asyncio.sleep(0.06)
        h.timeline.exit("slow")
        return ToolResult.text("ok")

    dispatcher = h.dispatcher(handler(slow, name="read_file"))
    loop = asyncio.get_running_loop()
    started = loop.time()
    outcomes = await dispatcher.run_calls(
        [call("c1", "read_file", '{"path":"a"}')] * 1
        + [
            call("c2", "read_file", '{"path":"b"}'),
            call("c3", "read_file", '{"path":"c"}'),
        ]
    )
    elapsed = loop.time() - started
    assert [o.ok for o in outcomes] == [True, True, True]
    assert h.timeline.peak == 3, h.timeline.events
    assert elapsed < 0.06 * 3 * 0.75, f"serialized: {elapsed:.3f}s"


async def test_unsafe_calls_are_serialized(h: Harness) -> None:
    """The second acceptance line, and the reason ``concurrency_safe`` exists: two
    writers overlapping is a torn file, not a speedup."""

    async def slow(_ctx: ToolContext, _args: Any) -> ToolResult:
        h.timeline.enter("w")
        await asyncio.sleep(0.02)
        h.timeline.exit("w")
        return ToolResult.text("ok")

    dispatcher = h.dispatcher(
        handler(slow, name="write_file", kind=ToolKind.WRITE, concurrency_safe=False),
        handler(slow, name="edit_file", kind=ToolKind.WRITE, concurrency_safe=False),
    )
    await dispatcher.run_calls(
        [
            call("c1", "write_file", '{"path":"a"}'),
            call("c2", "edit_file", '{"path":"b"}'),
        ]
    )
    assert h.timeline.peak == 1, h.timeline.events
    assert h.timeline.events == ["start:w", "end:w", "start:w", "end:w"]


async def test_a_serial_call_separates_the_safe_runs_around_it(h: Harness) -> None:
    """Model order matters: a read placed *after* a write must not run before or
    during it. Segmenting on the flag (rather than hoisting all safe calls to the
    front) is what preserves that."""

    async def reader(_ctx: ToolContext, _args: Any) -> ToolResult:
        h.timeline.enter("read")
        await asyncio.sleep(0.02)
        h.timeline.exit("read")
        return ToolResult.text("r")

    async def writer(_ctx: ToolContext, _args: Any) -> ToolResult:
        h.timeline.enter("write")
        await asyncio.sleep(0.02)
        h.timeline.exit("write")
        return ToolResult.text("w")

    dispatcher = h.dispatcher(
        handler(reader, name="read_file"),
        handler(writer, name="bash", kind=ToolKind.EXEC, concurrency_safe=False),
        handler(reader, name="grep", args_model=ReadFileArgs),
    )
    await dispatcher.run_calls(
        [
            call("c1", "read_file", '{"path":"a"}'),
            call("c2", "read_file", '{"path":"b"}'),
            call("c3", "bash", '{"path":"c"}'),
            call("c4", "grep", '{"path":"d"}'),
        ]
    )
    order = h.timeline.events
    assert order.index("end:read") < order.index("start:write")
    assert order.index("end:write") < order.index(
        "start:read", order.index("start:write")
    )
    assert h.timeline.peak == 2  # the two leading reads overlapped


async def test_outcomes_come_back_in_model_order(h: Harness) -> None:
    """The loop re-sorts by call index anyway, but a runner that returned in
    completion order would make every trace read differently from the model's
    turn — and the ``zip(strict=True)`` pairing above relies on positional order."""

    async def maker(name: str, delay: float) -> Any:
        async def fn(_ctx: ToolContext, _args: Any) -> ToolResult:
            await asyncio.sleep(delay)
            return ToolResult.text(name)

        return fn

    dispatcher = h.dispatcher(
        handler(await maker("slow", 0.05), name="read_file"),
        handler(await maker("fast", 0.0), name="grep"),
    )
    outcomes = await dispatcher.run_calls(
        [call("c1", "read_file", '{"path":"a"}'), call("c2", "grep", '{"path":"b"}')]
    )
    assert [o.call.id for o in outcomes] == ["c1", "c2"]
    assert [o.content for o in outcomes] == ["slow", "fast"]


async def test_duplicate_call_ids_are_answered_once(h: Harness) -> None:
    """``tool_call`` has UNIQUE(run_id, call_id), and the loop drops a repeat
    outcome — so one row and one answer is the only consistent reading."""
    calls_seen: list[str] = []

    async def fn(_ctx: ToolContext, _args: Any) -> ToolResult:
        calls_seen.append("x")
        return ToolResult.text("ok")

    dispatcher = h.dispatcher(handler(fn))
    outcomes = await dispatcher.run_calls(
        [
            call("dup", "read_file", '{"path":"a"}'),
            call("dup", "read_file", '{"path":"a"}'),
        ]
    )
    assert len(outcomes) == 1
    assert len(calls_seen) == 1
    assert len(await h.rows()) == 1


# ---------------------------------------------------------------------------
# B. per-tool timeout
# ---------------------------------------------------------------------------


async def test_timeout_fails_that_call_and_leaves_its_siblings(h: Harness) -> None:
    """The third acceptance line. Note *which* call fails: one hung tool must not
    strand the batch it was grouped with (that would turn a slow grep into a failed
    run)."""

    async def hang(_ctx: ToolContext, _args: Any) -> ToolResult:
        await asyncio.sleep(5)
        return ToolResult.text("never")

    async def quick(_ctx: ToolContext, _args: Any) -> ToolResult:
        return ToolResult.text("done")

    snapshot = make_snapshot(
        tools=tools_config({"tools": {"read_file": {"timeout_s": 0.05}}})
    )
    h.snapshot = snapshot
    dispatcher = h.dispatcher(
        handler(hang, name="read_file", timeout_s=None),
        handler(quick, name="grep"),
    )
    outcomes = await dispatcher.run_calls(
        [call("c1", "read_file", '{"path":"a"}'), call("c2", "grep", '{"path":"b"}')]
    )
    hung, fine = outcomes
    assert not hung.ok and "timed out after 0.05s" in hung.content
    assert fine.ok and fine.content == "done"
    rows = {r.call_id: r for r in await h.rows()}
    assert rows["c1"].status == "failed"
    assert "timed out" in (rows["c1"].error_message or "")
    assert rows["c2"].status == "completed"


async def test_timeout_actually_cancels_the_handler(h: Harness) -> None:
    """A timeout that only *ignored* the handler would leave it running for the
    rest of the process — the sandbox leak T6.4's timeout-kill has to match on the
    host side. So the handler must observe CancelledError."""
    saw_cancel = False

    async def hang(_ctx: ToolContext, _args: Any) -> ToolResult:
        nonlocal saw_cancel
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            saw_cancel = True
            raise
        return ToolResult.text("never")

    dispatcher = h.dispatcher(handler(hang, timeout_s=0.03))
    outcomes = await dispatcher.run_calls([call("c1", "read_file", '{"path":"a"}')])
    assert not outcomes[0].ok
    assert saw_cancel


async def test_the_effective_limit_comes_from_the_registry(h: Harness) -> None:
    """Not a dispatcher constant: the number is ``min(entry, defaults, ceiling,
    hard cap)`` from T6.1, and the spec's own ceiling must be able to win against a
    generous config file."""
    h.snapshot = make_snapshot(
        tools=tools_config({"tools": {"read_file": {"timeout_s": 600.0}}})
    )

    async def hang(_ctx: ToolContext, _args: Any) -> ToolResult:
        await asyncio.sleep(5)
        return ToolResult.text("never")

    dispatcher = h.dispatcher(handler(hang, timeout_s=0.04))
    outcomes = await dispatcher.run_calls([call("c1", "read_file", '{"path":"a"}')])
    assert "0.04s" in outcomes[0].content

    # And the other direction: a generous ceiling does not lift a tightened
    # config value. Reading the timeout off the spec instead of the registry's
    # resolved limits would pass the case above and fail this one.
    h.snapshot = make_snapshot(
        tools=tools_config({"tools": {"read_file": {"timeout_s": 0.04}}})
    )
    tight = h.dispatcher(handler(hang, timeout_s=600.0))
    (outcome,) = await tight.run_calls([call("c2", "read_file", '{"path":"a"}')])
    assert "timed out after 0.04s" in outcome.content


# ---------------------------------------------------------------------------
# C. result budget: truncate + spill
# ---------------------------------------------------------------------------


async def test_long_output_spills_to_an_artifact(h: Harness) -> None:
    """The model gets a head plus an honest marker; the audit row and the message
    part get the id; the artifact holds the whole thing. Each of those three is a
    different reader (model, trace UI, T13's re-read), and all three must agree."""

    async def big(_ctx: ToolContext, _args: Any) -> ToolResult:
        return ToolResult.text("abcdefgh" * 800)  # 6400 bytes

    h.snapshot = make_snapshot(
        tools=tools_config({"defaults": {"max_result_bytes": 200}})
    )
    dispatcher = h.dispatcher(handler(big))
    (outcome,) = await dispatcher.run_calls([call("c1", "read_file", '{"path":"a"}')])
    assert outcome.ok and outcome.artifact_id
    assert len(outcome.content.encode()) <= 400
    assert "bytes omitted of 6400" in outcome.content
    assert f"artifact {outcome.artifact_id}" in outcome.content
    assert "read it with the file tools" in outcome.content

    stored_id = outcome.artifact_id
    assert stored_id is not None
    record = await h.artifacts.get(U1, stored_id)
    assert record is not None
    assert record.kind == "tool_output" and record.size == 6400
    assert await h.artifacts.read_bytes(record) == ("abcdefgh" * 800).encode()
    (row,) = await h.rows()
    assert row.artifact_id == outcome.artifact_id


async def test_output_is_not_cut_mid_character(h: Harness) -> None:
    """Byte slicing plus ``errors="ignore"``: a naive cut would inject U+FFFD into
    the model's history and then into every later request for the thread."""
    text = "é" * 400  # 2 bytes each

    async def accented(_ctx: ToolContext, _args: Any) -> ToolResult:
        return ToolResult.text(text)

    h.snapshot = make_snapshot(
        tools=tools_config({"defaults": {"max_result_bytes": 101}})
    )
    dispatcher = h.dispatcher(handler(accented))
    (outcome,) = await dispatcher.run_calls([call("c1", "read_file", '{"path":"a"}')])
    head = outcome.content.split("\n…", 1)[0]
    assert "�" not in head
    assert head == "é" * 50  # 100 bytes, not 101-then-replacement


async def test_without_a_store_the_marker_says_so(h: Harness) -> None:
    """The alternative — a marker promising an artifact nobody stored — sends the
    model off to read a file that does not exist."""

    async def big(_ctx: ToolContext, _args: Any) -> ToolResult:
        return ToolResult.text("x" * 5000)

    h.snapshot = make_snapshot(
        tools=tools_config({"defaults": {"max_result_bytes": 100}})
    )
    dispatcher = h.dispatcher(handler(big), artifacts=None)
    (outcome,) = await dispatcher.run_calls([call("c1", "read_file", '{"path":"a"}')])
    assert outcome.artifact_id is None
    assert "could not be stored" in outcome.content
    assert "artifact" not in outcome.content.split("omitted")[1]


async def test_a_handler_supplied_artifact_is_not_duplicated(h: Harness) -> None:
    """When the tool already stored its own output (T6.6's file reads, T6.7's
    fetches), the dispatcher points at *that* artifact instead of spilling a
    second copy of the same bytes."""
    stored: list[ArtifactRecord] = []

    async def with_artifact(ctx: ToolContext, _args: Any) -> ToolResult:
        # Different bytes from the returned text on purpose: the artifact store is
        # content-addressed, so re-spilling identical bytes would return the same
        # id and hide the duplication this case exists to catch.
        record = await h.artifacts.put(
            ctx.principal, b"\x00binary-payload", kind="tool_output", run_id=RUN_ID
        )
        stored.append(record)
        return ToolResult(ok=True, content="y" * 4000, artifact_id=record.id)

    h.snapshot = make_snapshot(
        tools=tools_config({"defaults": {"max_result_bytes": 100}})
    )
    dispatcher = h.dispatcher(handler(with_artifact))
    (outcome,) = await dispatcher.run_calls([call("c1", "read_file", '{"path":"a"}')])
    own_id = outcome.artifact_id
    assert own_id is not None
    assert own_id == stored[0].id
    assert len(stored) == 1
    (row,) = await h.rows()
    assert row.artifact_id == own_id
    fetched = await h.artifacts.get(U1, own_id)
    assert (
        fetched is not None
        and await h.artifacts.read_bytes(fetched) == b"\x00binary-payload"
    )


async def test_oversized_output_still_keeps_a_prefix(h: Harness) -> None:
    """The store has its own cap. Losing the whole output because it did not fit is
    worse than keeping a prefix that the marker says is partial."""

    async def huge(_ctx: ToolContext, _args: Any) -> ToolResult:
        return ToolResult.text("z" * 20000)

    capped = ArtifactStore(h.db, h.data_dir, max_bytes=1000)
    h.snapshot = make_snapshot(
        tools=tools_config({"defaults": {"max_result_bytes": 100}})
    )
    dispatcher = h.dispatcher(handler(huge), artifacts=capped)
    (outcome,) = await dispatcher.run_calls([call("c1", "read_file", '{"path":"a"}')])
    assert outcome.artifact_id
    record = await capped.get(U1, outcome.artifact_id)
    assert record is not None and record.size <= 1000


def test_truncate_text_boundary_rules() -> None:
    """Direct unit cover for the helper the spill path leans on."""
    assert truncate_text("abc", 10) == ("abc", 0)
    assert truncate_text("abc", 2) == ("ab", 1)
    kept, omitted = truncate_text("é" * 5, 3)  # 10 bytes, odd cut
    assert kept == "é" and omitted == 8


# ---------------------------------------------------------------------------
# D. the audit row
# ---------------------------------------------------------------------------


async def test_row_records_the_full_lifecycle(h: Harness) -> None:
    """pending -> running -> completed, with the facts each column exists for:
    namespace/kind (audit + M7 pattern matching), args_json, timing, and the tool's own
    name.

    ``args_json`` is the **validated dict** since T8.2 (it was ``'{}'`` through M7, when
    nothing read it): the approval card and the trace must be able to show what a call
    was given, and the model's verbatim JSON text stays where it always was — the
    assistant part (T4.4). Defaults the model never sent appear here, because this is the
    audit of what the *handler* received."""

    async def ok(_ctx: ToolContext, _args: Any) -> ToolResult:
        return ToolResult.text("fine")

    dispatcher = h.dispatcher(handler(ok))
    await dispatcher.run_calls([call("c1", "read_file", '{"path":"a"}')])
    (row,) = await h.rows()
    assert (row.status, row.namespace, row.kind) == ("completed", "builtin", "read")
    assert row.started_at and row.finished_at and row.duration_ms is not None
    assert row.args["path"] == "a"
    assert row.permission_effect is None  # no gate wired, see group E


async def test_refused_args_store_nothing(h: Harness) -> None:
    """The other half of the column's meaning: a dict the validator refused is not what
    the handler was given, so ``args_json`` stays at its ``'{}'`` default rather than
    recording an invention."""

    async def ok(_ctx: ToolContext, _args: Any) -> ToolResult:
        return ToolResult.text("fine")

    dispatcher = h.dispatcher(handler(ok))
    await dispatcher.run_calls([call("c1", "read_file", '{"nope":1}')])
    (row,) = await h.rows()
    assert row.status == "failed" and row.args == {}


async def test_duration_comes_from_the_injected_clock(h: Harness) -> None:
    """§10: time is injected so a test need not sleep. 1500 ms of fake monotonic
    must land as 1500, not as wall time (which would make this suite flaky and
    prove nothing about the clock seam)."""

    async def advance(_ctx: ToolContext, _args: Any) -> ToolResult:
        h.clock.advance(1.5)
        return ToolResult.text("ok")

    dispatcher = h.dispatcher(handler(advance))
    await dispatcher.run_calls([call("c1", "read_file", '{"path":"a"}')])
    (row,) = await h.rows()
    assert row.duration_ms == 1500


async def test_exit_code_and_failure_status_from_metadata(h: Harness) -> None:
    """A command that ran and returned non-zero is ``failed`` with its exit code
    (T6.6's bash contract): the tool worked, the program inside it did not."""

    async def nonzero(_ctx: ToolContext, _args: Any) -> ToolResult:
        return ToolResult.error("boom", exit_code=3)

    dispatcher = h.dispatcher(handler(nonzero, name="bash", kind=ToolKind.EXEC))
    (outcome,) = await dispatcher.run_calls([call("c1", "bash", '{"path":"a"}')])
    assert not outcome.ok and "boom" in outcome.content
    (row,) = await h.rows()
    assert row.status == "failed" and row.exit_code == 3
    assert row.error_message and "boom" in row.error_message


async def test_handler_exception_becomes_a_failed_row(h: Harness) -> None:
    """An OSError from a real filesystem or a remote server's error is a *result*:
    the model can read it and change course. Only our own contract violations are
    exceptions (see the next case)."""

    async def boom(_ctx: ToolContext, _args: Any) -> ToolResult:
        raise OSError("disk gone")

    dispatcher = h.dispatcher(handler(boom))
    (outcome,) = await dispatcher.run_calls([call("c1", "read_file", '{"path":"a"}')])
    assert not outcome.ok and "OSError" in outcome.content
    (row,) = await h.rows()
    assert row.status == "failed" and "disk gone" in (row.error_message or "")


async def test_contract_violation_propagates_after_closing_the_row(h: Harness) -> None:
    """A handler that returns garbage (or raises a contract error) is our bug: it
    must reach the supervisor with its traceback (T4.4's rule), and the row must be
    terminal first — a stranded ``running`` row would be the last trace of a run we
    are about to fail."""

    async def garbage(_ctx: ToolContext, _args: Any) -> Any:
        return "not a ToolResult"  # type: ignore[return-value]

    dispatcher = h.dispatcher(handler(garbage))
    with pytest.raises(ToolContractError, match="not a ToolResult"):
        await dispatcher.run_calls([call("c1", "read_file", '{"path":"a"}')])
    (row,) = await h.rows()
    assert row.status == "failed"
    assert "internal error" in (row.error_message or "")


async def test_error_message_is_bounded(h: Harness) -> None:
    """``tool_call.error_message`` is one row of a trace list; a handler that
    raised with a 200 KB payload must not make every trace read expensive."""

    async def verbose(_ctx: ToolContext, _args: Any) -> ToolResult:
        raise RuntimeError("e" * 5000)

    dispatcher = h.dispatcher(handler(verbose))
    await dispatcher.run_calls([call("c1", "read_file", '{"path":"a"}')])
    (row,) = await h.rows()
    assert len(row.error_message or "") <= ERROR_MESSAGE_MAX_CHARS + 1


async def test_cancellation_closes_the_row_as_cancelled(h: Harness) -> None:
    """Invariant #3's audit half: a cancelled call is neither ``completed`` nor
    ``failed`` (T6.2 added that status to the CHECK precisely for this), and the
    exception keeps propagating so the loop can record the run as cancelled."""
    gate = asyncio.Event()

    async def hang(_ctx: ToolContext, _args: Any) -> ToolResult:
        await gate.wait()
        return ToolResult.text("never")

    # A ceiling well above the test's own patience: the only thing that may end
    # this call is the cancel, so a ``cancelled`` row cannot be a timeout in disguise.
    h.snapshot = make_snapshot(tools=tools_config({"defaults": {"timeout_s": 60.0}}))
    dispatcher = h.dispatcher(handler(hang, timeout_s=60.0))
    task = asyncio.create_task(
        dispatcher.run_calls([call("c1", "read_file", '{"path":"a"}')])
    )
    await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    (row,) = await h.rows()
    assert row.status == "cancelled"
    assert "cancelled" in (row.error_message or "")
    gate.set()


async def test_mark_running_race_prevents_execution(h: Harness) -> None:
    """The row's state, not a dispatcher-local flag, gates execution: M8's cancel
    path will close rows out from under us, and running a handler whose call is
    already terminal would create an effect nobody recorded."""
    invoked = False

    class ClosingGate:
        async def decide(
            self, ctx: ToolContext, spec: ToolSpec, args: Any
        ) -> GateDecision:
            # Simulate the race: the row is finished before we get to run.
            await h.tool_calls.finish(
                U1, RUN_ID, ctx.call_id, status="cancelled", error_message="cancelled"
            )
            return GateDecision(effect="allow")

    async def fn(_ctx: ToolContext, _args: Any) -> ToolResult:
        nonlocal invoked
        invoked = True
        return ToolResult.text("ok")

    dispatcher = h.dispatcher(handler(fn), gate=ClosingGate())
    (outcome,) = await dispatcher.run_calls([call("c1", "read_file", '{"path":"a"}')])
    assert not invoked and not outcome.ok
    (row,) = await h.rows()
    assert row.status == "cancelled"  # the gate's write stands, not overwritten


# ---------------------------------------------------------------------------
# E. the M7 gate seam
# ---------------------------------------------------------------------------


async def test_no_gate_leaves_permission_effect_null(h: Harness) -> None:
    """ "nothing checked this" and "something checked this and allowed it" are
    different facts. Recording NULL for the former is what keeps M7's rollout
    auditable row by row."""

    async def ok(_ctx: ToolContext, _args: Any) -> ToolResult:
        return ToolResult.text("fine")

    dispatcher = h.dispatcher(handler(ok))
    await dispatcher.run_calls([call("c1", "read_file", '{"path":"a"}')])
    assert (await h.rows())[0].permission_effect is None


async def test_gate_allow_is_recorded_as_evidence(h: Harness) -> None:
    class Allow:
        async def decide(
            self, _ctx: ToolContext, _spec: ToolSpec, _args: Any
        ) -> GateDecision:
            return GateDecision(
                effect="allow",
                rule_source="config/permissions.yaml:7",
                grant_scope="once",
            )

    async def ok(_ctx: ToolContext, _args: Any) -> ToolResult:
        return ToolResult.text("fine")

    dispatcher = h.dispatcher(handler(ok), gate=Allow())
    await dispatcher.run_calls([call("c1", "read_file", '{"path":"a"}')])
    (row,) = await h.rows()
    assert row.permission_effect == "allow"
    assert row.rule_source == "config/permissions.yaml:7"
    assert row.grant_scope == "once"


async def test_gate_deny_never_marks_running(h: Harness) -> None:
    """Denied calls end as ``denied`` with the rule that said so, and the handler
    is never invoked — the reason ``started_at`` is written by ``mark_running``
    rather than by ``start``: a call that never ran has no start time."""
    invoked = False

    class Deny:
        async def decide(
            self, _ctx: ToolContext, _spec: ToolSpec, _args: Any
        ) -> GateDecision:
            return GateDecision(
                effect="deny",
                reason="bash needs a human",
                rule_source="config/permissions.yaml:12",
            )

    async def fn(_ctx: ToolContext, _args: Any) -> ToolResult:
        nonlocal invoked
        invoked = True
        return ToolResult.text("nope")

    dispatcher = h.dispatcher(
        handler(fn, name="bash", kind=ToolKind.EXEC, concurrency_safe=False),
        gate=Deny(),
    )
    (outcome,) = await dispatcher.run_calls([call("c1", "bash", '{"path":"a"}')])
    assert not invoked and not outcome.ok
    assert "bash needs a human" in outcome.content
    (row,) = await h.rows()
    assert row.status == "denied" and row.permission_effect == "deny"
    assert row.started_at is None and row.rule_source == "config/permissions.yaml:12"


def ask_decision(**fields: Any) -> GateDecision:
    """An ``ask`` decision with its question attached, as T8.2 requires.

    One helper because :class:`app.tools.dispatcher.GateDecision` now refuses the
    pairing "asked, nothing to show" — the empty approval card is a dialog that approves
    nothing-in-particular, so every scripted ask gate in this file says what it asked.
    """
    ask_fields: dict[str, Any] = {
        "tool": "bash",
        "kind": "exec",
        "target": "git status",
        "mode": "default",
        "reason": "bash (kind exec) requires approval in default mode",
        "grant_pattern": "bash(git *)",
        "suggested_grant": "session",
    }
    ask_fields.update(fields.pop("ask", {}))
    fields.setdefault("reason", ask_fields["reason"])
    return GateDecision(effect="ask", ask=PermissionAsk(**ask_fields), **fields)


async def test_gate_ask_without_a_channel_is_terminally_refused(h: Harness) -> None:
    """M7's interim semantics, kept for the build that has no HITL wiring: an
    ``ask`` with nobody to ask ends ``denied`` — fail closed, with the row
    recording what actually happened (``permission_effect='ask'``), so 'refused
    for approval' and 'refused by rule' stay two answerable questions. Handler
    never runs; no started_at; the model-facing text names approval, never a
    sandbox or a bug.
    """
    invoked = False

    class Ask:
        async def decide(
            self, _ctx: ToolContext, _spec: ToolSpec, _args: Any
        ) -> GateDecision:
            return ask_decision(rule_source="config/permissions.yaml:19")

    async def fn(_ctx: ToolContext, _args: Any) -> ToolResult:
        nonlocal invoked
        invoked = True
        return ToolResult.text("nope")

    dispatcher = h.dispatcher(
        handler(fn, name="bash", kind=ToolKind.EXEC, concurrency_safe=False),
        gate=Ask(),
    )
    (outcome,) = await dispatcher.run_calls([call("c1", "bash", '{"path":"a"}')])
    assert not invoked and not outcome.ok
    assert outcome.status == "denied" and outcome.code == "denied"
    assert "needs user approval" in outcome.content
    assert "requires approval in default mode" in outcome.content  # reason rides in
    assert "not wired" in outcome.content  # the gap named, not hidden
    assert outcome.waited_ms == 0  # nothing was ever waited on
    (row,) = await h.rows()
    assert row.status == "denied" and row.permission_effect == "ask"
    assert row.started_at is None
    assert row.rule_source == "config/permissions.yaml:19"
    assert "approval" in (row.error_message or "").lower()


async def test_gate_ask_parks_on_the_channel_and_runs_when_approved(
    h: Harness,
) -> None:
    """T8.2's replacement: with a channel wired, an ``ask`` waits instead of ending, the
    row goes terminal only after the handler ran, ``grant_scope`` records what the answer
    was worth, and the wait is billed back to the caller as ``waited_ms`` (never to
    ``duration_ms``, which measures execution).

    The approval's *meaning* is the channel's business and is tested in
    ``test_hitl_permission.py``; what this case owns is the dispatcher's half — that the
    row, the evidence columns and the outcome agree with a wait that happened.
    """
    seen: list[int | None] = []

    class Approved:
        def __init__(self, waited_ms: int) -> None:
            self._waited_ms = waited_ms

        async def await_approval(self, **kwargs: Any) -> Approval:
            # The row id is the key an answer is adopted by after a restart, so the
            # dispatcher must actually pass it rather than leave it to be guessed.
            seen.append(kwargs["tool_call_id"])
            return Approval(approved=True, scope="session", waited_ms=self._waited_ms)

    async def fn(_ctx: ToolContext, _args: Any) -> ToolResult:
        return ToolResult.text("ran")

    class Ask:
        async def decide(
            self, _ctx: ToolContext, _spec: ToolSpec, _args: Any
        ) -> GateDecision:
            return ask_decision(rule_source="config/permissions.yaml:19")

    dispatcher = h.dispatcher(
        handler(fn, name="bash", kind=ToolKind.EXEC, concurrency_safe=False),
        gate=Ask(),
        approvals=Approved(waited_ms=4_200),
    )
    (outcome,) = await dispatcher.run_calls([call("c1", "bash", '{"path":"a"}')])
    assert outcome.ok and outcome.content == "ran"
    assert outcome.waited_ms == 4_200
    assert seen == [1], seen
    (row,) = await h.rows()
    assert row.status == "completed"
    # Two columns, two facts: the rule asked, and a session answer let it through.
    assert row.permission_effect == "ask" and row.grant_scope == "session"
    assert row.rule_source == "config/permissions.yaml:19"
    assert row.started_at is not None


async def test_channel_refusal_closes_the_row_as_denied(h: Harness) -> None:
    """A ``no`` from the channel is the refusal branch, not a failure: the call ends
    ``denied`` with the answer's own sentence for the model, no handler ran, and the
    wait's duration is still reported (the run's clock owes it back either way)."""
    invoked = False

    class Declined:
        async def await_approval(self, **_kwargs: Any) -> Approval:
            return Approval(
                approved=False,
                reason="the user declined to approve this call — pattern 'bash(git *)'",
                waited_ms=900,
            )

    async def fn(_ctx: ToolContext, _args: Any) -> ToolResult:
        nonlocal invoked
        invoked = True
        return ToolResult.text("nope")

    class Ask:
        async def decide(
            self, _ctx: ToolContext, _spec: ToolSpec, _args: Any
        ) -> GateDecision:
            return ask_decision()

    dispatcher = h.dispatcher(
        handler(fn, name="bash", kind=ToolKind.EXEC, concurrency_safe=False),
        gate=Ask(),
        approvals=Declined(),
    )
    (outcome,) = await dispatcher.run_calls([call("c1", "bash", '{"path":"a"}')])
    assert not invoked and not outcome.ok
    assert outcome.status == "denied" and outcome.code == "denied"
    assert outcome.waited_ms == 900
    assert "declined" in outcome.content
    (row,) = await h.rows()
    assert row.status == "denied" and row.permission_effect == "ask"
    assert row.grant_scope is None and row.started_at is None


async def test_channel_cancellation_closes_the_row_and_propagates(
    h: Harness,
) -> None:
    """Invariant #3 at the new seam: a cancel that lands while the question is open must
    not be converted into a tool result, and the call's row has to stop claiming it is
    waiting for an answer that was cancelled with the run."""

    class Cancelled:
        async def await_approval(self, **_kwargs: Any) -> Approval:
            raise asyncio.CancelledError

    class Ask:
        async def decide(
            self, _ctx: ToolContext, _spec: ToolSpec, _args: Any
        ) -> GateDecision:
            return ask_decision()

    dispatcher = h.dispatcher(
        handler(_never, name="bash", kind=ToolKind.EXEC, concurrency_safe=False),
        gate=Ask(),
        approvals=Cancelled(),
    )
    with pytest.raises(asyncio.CancelledError):
        await dispatcher.run_calls([call("c1", "bash", '{"path":"a"}')])
    (row,) = await h.rows()
    assert row.status == "cancelled" and row.permission_effect == "ask"


async def test_channel_failure_fails_closed(h: Harness) -> None:
    """A broken channel is the same posture as a broken gate: the row says ``failed``
    with a code that names plumbing, and the call does not run."""

    class Broken:
        async def await_approval(self, **_kwargs: Any) -> Approval:
            raise RuntimeError("no bus")

    class Ask:
        async def decide(
            self, _ctx: ToolContext, _spec: ToolSpec, _args: Any
        ) -> GateDecision:
            return ask_decision()

    dispatcher = h.dispatcher(
        handler(_never, name="bash", kind=ToolKind.EXEC, concurrency_safe=False),
        gate=Ask(),
        approvals=Broken(),
    )
    (outcome,) = await dispatcher.run_calls([call("c1", "bash", '{"path":"a"}')])
    assert not outcome.ok
    assert outcome.status == "failed" and outcome.code == "gate_error"
    (row,) = await h.rows()
    assert row.status == "failed" and row.permission_effect == "ask"
    assert "approval wait failed" in (row.error_message or "")


async def test_resumed_call_reuses_its_pending_row(h: Harness) -> None:
    """T8.2's restart path at this layer: a call whose row a previous process already
    registered is dispatched without a second insert (``UNIQUE(run_id, call_id)`` would
    refuse one), and the row is the one that closes."""
    await h.tool_calls.start(
        U1, RUN_ID, call_id="c1", tool_name="bash", namespace="builtin", kind="exec"
    )

    async def fn(_ctx: ToolContext, _args: Any) -> ToolResult:
        return ToolResult.text("ran after restart")

    rows = await h.rows()
    dispatcher = h.dispatcher(
        handler(fn, name="bash", kind=ToolKind.EXEC, concurrency_safe=False),
        resumed_calls={"c1": rows[0].id},
    )
    (outcome,) = await dispatcher.run_calls([call("c1", "bash", '{"path":"a"}')])
    assert outcome.ok and outcome.content == "ran after restart"
    (row,) = await h.rows()
    assert row.id == rows[0].id and row.status == "completed"


async def test_replayed_call_id_is_still_refused(h: Harness) -> None:
    """The resumed map must not become a blanket exemption: an id that is *not* listed
    and already has a row is still the double-dispatch T6.2 refuses."""
    await h.tool_calls.start(
        U1,
        RUN_ID,
        call_id="c1",
        tool_name="read_file",
        namespace="builtin",
        kind="read",
    )
    dispatcher = h.dispatcher(handler(_never, name="read_file"))
    (outcome,) = await dispatcher.run_calls([call("c1", "read_file", '{"path":"a"}')])
    assert not outcome.ok and outcome.code == "replayed_call"


async def test_gate_sees_validated_args_and_the_call_context(h: Harness) -> None:
    """M7 matches on *validated* arguments (``permission_target`` reads them), and
    it needs to know which run/user it is deciding for — a gate that saw raw JSON
    would have to re-implement the registry's parsing to be correct."""
    seen: dict[str, Any] = {}

    class Watch:
        async def decide(
            self, ctx: ToolContext, spec: ToolSpec, args: Any
        ) -> GateDecision:
            seen["ctx"] = ctx
            seen["spec"] = spec
            seen["args"] = args
            return GateDecision(effect="allow")

    async def ok(_ctx: ToolContext, _args: Any) -> ToolResult:
        return ToolResult.text("fine")

    sandbox = object()
    dispatcher = h.dispatcher(
        handler(ok, permission_target=lambda a: a["path"]),
        gate=Watch(),
        sandbox=sandbox,
    )
    await dispatcher.run_calls(
        [call("c1", "read_file", '{"path":"src/a.py","limit":"5"}')]
    )
    ctx: ToolContext = seen["ctx"]
    assert seen["args"] == {"path": "src/a.py", "offset": 0, "limit": 5}
    assert seen["spec"].name == "read_file"
    assert (ctx.principal.user_id, ctx.thread_id, ctx.run_id, ctx.call_id) == (
        "u1",
        THREAD_ID,
        RUN_ID,
        "c1",
    )
    assert ctx.snapshot is h.snapshot and ctx.sandbox is sandbox
    assert ctx.limits.timeout_s > 0


# ---------------------------------------------------------------------------
# F. refusals that never touch a handler
# ---------------------------------------------------------------------------


async def test_unknown_and_disabled_tools_write_no_row(h: Harness) -> None:
    """Deliberate: ``namespace``/``kind`` are NOT NULL CHECK columns and the
    registry knows neither for a name that resolved to nothing. Inventing
    ``'builtin'`` would put a lie in the audit key to buy a row nobody can read.
    The refusal still reaches the model, which is where the actionable fact lives."""
    executed: list[str] = []

    async def fn(_ctx: ToolContext, _args: Any) -> ToolResult:
        executed.append("ran")
        return ToolResult.text("ok")

    h.snapshot = make_snapshot(
        tools=tools_config({"tools": {"grep": {"enabled": False}}})
    )
    dispatcher = h.dispatcher(handler(fn), handler(fn, name="grep"))
    outcomes = await dispatcher.run_calls(
        [
            call("c1", "no_such_tool"),
            call("c2", "grep", '{"path":"a"}'),
            call("c3", "read_file", '{"path":"a"}'),
        ]
    )
    assert [o.ok for o in outcomes] == [False, False, True]
    assert "no tool named 'no_such_tool'" in outcomes[0].content
    assert "tools.grep.enabled is false" in outcomes[1].content
    assert executed == ["ran"]
    assert [r.call_id for r in await h.rows()] == ["c3"]


async def test_invalid_args_fail_the_row_without_running(h: Harness) -> None:
    """The row exists (the tool resolved, so its namespace/kind are known facts)
    and records the refusal with the field named. ``args_json`` stays ``{}``: the
    model's verbatim text is preserved in the assistant part, and this column means
    "what the handler was given"."""
    invoked = False

    async def fn(_ctx: ToolContext, _args: Any) -> ToolResult:
        nonlocal invoked
        invoked = True
        return ToolResult.text("ok")

    dispatcher = h.dispatcher(handler(fn))
    (outcome,) = await dispatcher.run_calls([call("c1", "read_file", '{"limitt": 3}')])
    assert not invoked and not outcome.ok
    assert "limitt" in outcome.content
    (row,) = await h.rows()
    assert row.status == "failed" and row.args == {}
    assert row.started_at is None


async def test_unimplemented_tool_is_refused_without_a_row(h: Harness) -> None:
    """The half-landed case (spec, no handler) is registry-excluded, so the
    dispatcher never sees a binding — and its message must not suggest the operator
    disabled it."""

    async def unused(_ctx: ToolContext, _args: Any) -> ToolResult:  # pragma: no cover
        return ToolResult.text("x")

    h.snapshot = make_snapshot(
        tools=tools_config({"tools": {"read_file": {"enabled": True}}})
    )
    declared = builtin_spec(
        "read_file", description="declared, not implemented", handler=None
    )
    registry = ToolRegistry.build(h.snapshot, [declared])
    assert registry.unimplemented == ("read_file",)
    dispatcher = ToolDispatcher(
        principal=U1,
        thread_id=THREAD_ID,
        run_id=RUN_ID,
        registry=registry,
        tool_calls=h.tool_calls,
        artifacts=h.artifacts,
        workspace=WorkspacePaths(user_id="u1", root=Path(".")),
        snapshot=h.snapshot,
        clock=h.clock,
    )
    (outcome,) = await dispatcher.run_calls([call("c1", "read_file", '{"path":"a"}')])
    assert not outcome.ok and "not implemented in this build" in outcome.content
    assert await h.rows() == []


async def test_a_foreign_run_refuses_with_an_honest_reason(h: Harness) -> None:
    """``tool_call.start`` enforces the §8.2 predicate through the run's user_id.
    A dispatcher wired to a run it cannot see must say so rather than report a
    duplicate id — the second would send a reader hunting for a call that never
    existed."""

    async def fn(_ctx: ToolContext, _args: Any) -> ToolResult:
        return ToolResult.text("ok")

    other = ToolDispatcher(
        principal=Principal("u2"),
        thread_id="t2",
        run_id="r-other",
        registry=h.registry(handler(fn)),
        tool_calls=h.tool_calls,
        artifacts=h.artifacts,
        workspace=WorkspacePaths(user_id="u2", root=Path(".")),
        snapshot=h.snapshot,
        clock=h.clock,
    )
    (outcome,) = await other.run_calls([call("c9", "read_file", '{"path":"a"}')])
    assert not outcome.ok and "no longer visible" in outcome.content


# ---------------------------------------------------------------------------
# G. the seam itself
# ---------------------------------------------------------------------------


async def test_dispatcher_satisfies_the_loop_seam(h: Harness) -> None:
    """Two guards in one: the outcome type the dispatcher returns is the *same
    class object* the loop re-exports (so ``isinstance`` checks and pyright agree
    across the boundary), and a dispatcher is assignable to ``LoopDeps.tools``."""
    from app.agent.loop import ToolRunner  # layering: this test may

    async def ok(_ctx: ToolContext, _args: Any) -> ToolResult:
        return ToolResult.text("fine")

    dispatcher = h.dispatcher(handler(ok))
    assert isinstance(dispatcher, ToolRunner)
    assert LoopToolOutcome is ToolOutcome
    (outcome,) = await dispatcher.run_calls([call("c1", "read_file", '{"path":"a"}')])
    assert isinstance(outcome, ToolOutcome)


async def test_empty_batch_costs_nothing(h: Harness) -> None:
    """A loop can hand an empty list (a turn whose calls were all dropped as
    stray); the dispatcher must not touch the DB or emit a row for it."""

    async def unused(_ctx: ToolContext, _args: Any) -> ToolResult:  # pragma: no cover
        return ToolResult.text("x")

    dispatcher = h.dispatcher(handler(unused))
    assert await dispatcher.run_calls([]) == []
    assert await h.rows() == []


# ---------------------------------------------------------------------------
# H. failures in the dispatcher's own plumbing
# ---------------------------------------------------------------------------


class FlakyRepo:
    """Wraps the real ``ToolCallRepo`` and breaks on demand, for one call id.

    The dispatcher's job when *its own* collaborators fail is not covered by the
    happy path: a stranded ``pending`` row is invisible in every other test, and
    would read as "this tool is still running" to a trace viewer.
    """

    def __init__(self, inner: ToolCallRepo, *, fail_on: set[str]) -> None:
        self.inner = inner
        self.fail_on = fail_on

    async def start(self, principal: Any, run_id: Any, **kw: Any) -> int:
        if kw.get("call_id") in self.fail_on:
            raise RuntimeError("sqlite is unhappy")
        return await self.inner.start(principal, run_id, **kw)

    async def mark_running(self, principal: Any, run_id: Any, call_id: str) -> bool:
        return await self.inner.mark_running(principal, run_id, call_id)

    async def finish(
        self, principal: Any, run_id: Any, call_id: str, **kw: Any
    ) -> bool:
        return await self.inner.finish(principal, run_id, call_id, **kw)

    async def list_by_run(self, principal: Any, run_id: Any) -> list[ToolCallRecord]:
        return await self.inner.list_by_run(principal, run_id)


async def test_handler_contract_error_stamps_the_row_then_propagates(
    h: Harness,
) -> None:
    """A handler that raises *our* error is a bug in the tool, not a tool result:
    the row is closed first (nothing else will), then it propagates so the
    supervisor's traceback survives (T4.4's rule)."""

    async def buggy(_ctx: ToolContext, _args: Any) -> ToolResult:
        raise ToolContractError("handler built a broken result")

    dispatcher = h.dispatcher(handler(buggy))
    with pytest.raises(ToolContractError, match="broken result"):
        await dispatcher.run_calls([call("c1", "read_file", '{"path":"a"}')])
    (row,) = await h.rows()
    assert row.status == "failed"
    assert "internal error" in (row.error_message or "")


async def test_broken_gate_fails_closed_and_closes_its_row(h: Harness) -> None:
    """An M7 engine that raises must not (a) let the call run, (b) strand the row in
    ``pending``, or (c) take the run down. All three would be silent: only a trace
    reader would notice a tool that stopped being gated."""

    class Broken:
        async def decide(
            self, _ctx: ToolContext, _spec: ToolSpec, _args: Any
        ) -> GateDecision:
            raise RuntimeError("rule table exploded")

    invoked = False

    async def fn(_ctx: ToolContext, _args: Any) -> ToolResult:
        nonlocal invoked
        invoked = True
        return ToolResult.text("nope")

    dispatcher = h.dispatcher(handler(fn), gate=Broken())
    (outcome,) = await dispatcher.run_calls([call("c1", "read_file", '{"path":"a"}')])
    assert not invoked and not outcome.ok
    assert "permission check failed" in outcome.content
    (row,) = await h.rows()
    assert row.status == "failed"
    assert "permission gate failed" in (row.error_message or "")


async def test_dispatcher_fault_is_reported_not_silent(h: Harness) -> None:
    """A serial call whose *plumbing* broke (the repo refused to write) still owes
    the model an answer: the loop synthesizes a refusal for a missing outcome, but
    a named reason is better than "unknown tool" and keeps the batch honest."""

    async def ok(_ctx: ToolContext, _args: Any) -> ToolResult:
        return ToolResult.text("fine")

    dispatcher = h.dispatcher(
        handler(ok), tool_calls=FlakyRepo(h.tool_calls, fail_on={"c1"})
    )
    (outcome,) = await dispatcher.run_calls([call("c1", "read_file", '{"path":"a"}')])
    assert not outcome.ok and "dispatcher failed" in outcome.content


async def test_parallel_segment_keeps_siblings_when_one_fails(h: Harness) -> None:
    """Three safe calls run concurrently; if one hits a plumbing fault, the other
    two must still answer. Letting one broken sibling strand a parallel batch would
    turn a single flaky write into three unanswered calls — and an unanswered call
    makes every later request for this thread invalid."""

    async def ok(_ctx: ToolContext, _args: Any) -> ToolResult:
        return ToolResult.text("fine")

    dispatcher = h.dispatcher(
        handler(ok), tool_calls=FlakyRepo(h.tool_calls, fail_on={"c2"})
    )
    outcomes = await dispatcher.run_calls(
        [
            call("c1", "read_file", '{"path":"a"}'),
            call("c2", "read_file", '{"path":"b"}'),
            call("c3", "read_file", '{"path":"c"}'),
        ]
    )
    assert [o.ok for o in outcomes] == [True, False, True]
    assert "dispatcher failed" in outcomes[1].content
    assert [r.call_id for r in await h.rows()] == ["c1", "c3"]


async def test_parallel_segment_propagates_a_contract_error_after_siblings(
    h: Harness,
) -> None:
    """Our own bug must not turn a parallel batch into stranded rows: every sibling
    closes its row, and only then does the error escape to the supervisor."""

    async def buggy(_ctx: ToolContext, _args: Any) -> ToolResult:
        raise ToolContractError("handler bug")

    async def ok(_ctx: ToolContext, _args: Any) -> ToolResult:
        await asyncio.sleep(0.02)
        return ToolResult.text("fine")

    dispatcher = h.dispatcher(
        handler(buggy, name="read_file"), handler(ok, name="grep")
    )
    with pytest.raises(ToolContractError):
        await dispatcher.run_calls(
            [
                call("c1", "read_file", '{"path":"a"}'),
                call("c2", "grep", '{"path":"b"}'),
            ]
        )
    rows = {r.call_id: r.status for r in await h.rows()}
    assert rows == {"c1": "failed", "c2": "completed"}


async def test_parallel_segment_propagates_cancellation(h: Harness) -> None:
    """``gather(return_exceptions=True)`` would otherwise swallow it, and the run
    would keep executing tools after being cancelled (invariant #3)."""
    gate = asyncio.Event()

    async def hang(_ctx: ToolContext, _args: Any) -> ToolResult:
        await gate.wait()
        return ToolResult.text("never")

    dispatcher = h.dispatcher(
        handler(hang, name="read_file"), handler(hang, name="grep")
    )
    task = asyncio.create_task(
        dispatcher.run_calls(
            [
                call("c1", "read_file", '{"path":"a"}'),
                call("c2", "grep", '{"path":"b"}'),
            ]
        )
    )
    await asyncio.sleep(0.03)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    gate.set()
    assert {r.call_id: r.status for r in await h.rows()} == {
        "c1": "cancelled",
        "c2": "cancelled",
    }


async def test_replayed_call_id_is_refused_without_a_second_row(h: Harness) -> None:
    """Across batches this time: the model (or a buggy gateway) reuses an id the
    run already answered. The UNIQUE index is the arbiter, and the refusal names the
    id so a reader can find the first call."""

    async def ok(_ctx: ToolContext, _args: Any) -> ToolResult:
        return ToolResult.text("fine")

    dispatcher = h.dispatcher(handler(ok))
    first = await dispatcher.run_calls([call("c1", "read_file", '{"path":"a"}')])
    again = await dispatcher.run_calls([call("c1", "read_file", '{"path":"a"}')])
    assert first[0].ok and not again[0].ok
    assert "already dispatched" in again[0].content
    assert len(await h.rows()) == 1


async def test_spill_failure_never_fails_the_call(h: Harness) -> None:
    """The artifact store is a side-channel for evidence, not a precondition of the
    answer: a full disk must not turn a successful grep into a failed one."""

    class Broken:
        async def put(self, *args: Any, **kwargs: Any) -> ArtifactRecord:
            raise RuntimeError("disk full")

    async def big(_ctx: ToolContext, _args: Any) -> ToolResult:
        return ToolResult.text("q" * 5000)

    h.snapshot = make_snapshot(
        tools=tools_config({"defaults": {"max_result_bytes": 100}})
    )
    dispatcher = h.dispatcher(handler(big), artifacts=Broken())
    (outcome,) = await dispatcher.run_calls([call("c1", "read_file", '{"path":"a"}')])
    assert outcome.ok and outcome.artifact_id is None
    assert "could not be stored" in outcome.content


async def test_spill_retry_failure_also_degrades_quietly(h: Harness) -> None:
    """The over-cap retry can fail too (the second write is still a write). Same
    contract: the marker says the full output is unavailable, the call succeeds."""
    from app.db.artifacts import ArtifactTooLargeError

    class ThenBroken:
        def __init__(self) -> None:
            self.attempts = 0

        async def put(self, *args: Any, **kwargs: Any) -> ArtifactRecord:
            self.attempts += 1
            if self.attempts == 1:
                raise ArtifactTooLargeError(20000, 1000)
            raise RuntimeError("still broken")

    async def huge(_ctx: ToolContext, _args: Any) -> ToolResult:
        return ToolResult.text("w" * 20000)

    h.snapshot = make_snapshot(
        tools=tools_config({"defaults": {"max_result_bytes": 100}})
    )
    broken = ThenBroken()
    dispatcher = h.dispatcher(handler(huge), artifacts=broken)
    (outcome,) = await dispatcher.run_calls([call("c1", "read_file", '{"path":"a"}')])
    assert broken.attempts == 2
    assert outcome.ok and outcome.artifact_id is None
    assert "could not be stored" in outcome.content


async def test_a_child_cancellation_is_not_converted_into_a_result(
    h: Harness,
) -> None:
    """``gather(return_exceptions=True)`` collects exceptions — including
    ``CancelledError``. Letting one become a failed tool result would be the
    dispatcher swallowing cancellation (invariant #3), and the run would keep going
    after something asked it to stop."""

    async def self_cancelling(_ctx: ToolContext, _args: Any) -> ToolResult:
        raise asyncio.CancelledError()

    dispatcher = h.dispatcher(
        handler(self_cancelling, name="read_file"),
        handler(self_cancelling, name="grep"),
    )
    with pytest.raises(asyncio.CancelledError):
        await dispatcher.run_calls(
            [
                call("c1", "read_file", '{"path":"a"}'),
                call("c2", "grep", '{"path":"b"}'),
            ]
        )


async def test_an_empty_call_id_is_refused_by_the_repo(h: Harness) -> None:
    """``tool_call.call_id`` is half of the UNIQUE key the dispatcher relies on to
    address a row; an empty id would make ``finish`` update whatever row the WHERE
    clause happened to match."""
    with pytest.raises(ValueError, match="non-empty"):
        await h.tool_calls.start(
            U1, RUN_ID, call_id="", tool_name="read_file", namespace="builtin"
        )


async def test_resumed_call_whose_tool_vanished_closes_its_row(
    h: Harness,
) -> None:
    """A ``pending`` row from before the restart, whose tool is no longer in the catalog
    (a config change while the process was down): the refusal still has to close the row,
    because a resumed call that returns a refusal *and* leaves a ``pending`` row behind is
    the dangling state T4.5's sweep exists to clean up."""
    await h.tool_calls.start(
        U1, RUN_ID, call_id="c1", tool_name="gone", namespace="builtin", kind="exec"
    )
    (row,) = await h.rows()
    dispatcher = h.dispatcher(resumed_calls={"c1": row.id})
    (outcome,) = await dispatcher.run_calls([call("c1", "gone", "{}")])
    assert not outcome.ok and outcome.code in {
        "unknown_tool",
        "tool_disabled",
        "not_wired",
    }
    (closed,) = await h.rows()
    assert closed.id == row.id and closed.status == "failed"


def test_args_failure_code_falls_back_when_the_registry_was_optimistic() -> None:
    """``_args_failure_code`` has a default branch for a code the lookup path never
    produces; reaching it must still name a failure, because a row with ``code=NULL`` and
    ``status=failed`` is the card that cannot render why."""
    from app.tools.dispatcher import _args_failure_code

    assert _args_failure_code("ok") == "args_invalid"
    assert _args_failure_code("args_not_json") == "args_not_json"
