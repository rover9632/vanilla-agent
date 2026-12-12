"""Unit/integration tests for app.agent.runner (docs/plan.md T4.5).

Verification column, item by item — everything runs on a real SQLite DB with a
:class:`app.agent.model.ScriptedModelClient`, so no case needs a network, a
FastAPI app or a monkeypatch:

* **启动 → cancel → 终态正确** —
  :func:`test_cancel_interrupts_a_run_blocked_in_the_model_stream` (the
  ``task.cancel()`` face, which the durable flag cannot reach) and
  :func:`test_cancel_without_interrupt_converges_at_the_next_turn_boundary`
  (the flag face, parked deterministically inside an emit), with
  :func:`test_cooperative_only_cancel_honours_a_bit_written_elsewhere` for the
  composed check; every one of them reads the row back.
* **模拟重启后悬挂 run 被标记** —
  :func:`test_reclaim_stamps_every_active_state_of_every_user` plants
  ``pending``/``running``/``awaiting_input`` rows for two users and reads back
  both the rows and the events, and
  :func:`test_reclaim_excludes_runs_this_process_is_supervising` proves a live
  task's row is not a dangling fact. ``app/main.py``'s lifespan call site is
  pinned in :mod:`tests.unit.test_main_app`.

The rest is what those two cannot: the crash taxonomy (who stamped, and the rule
that a recorded row is never reclassified or re-reported), the registry's
single-writer refusals, ``drain`` as the shutdown *mechanism*, the sweep for a
task that died before supervision, and the source-level guard that the one
cross-user maintenance write stays out of reach of any route.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from app.agent.context import ContextBuilder
from app.agent.events import EventType
from app.agent.loop import (
    INTERNAL_ERROR,
    LoopDeps,
    LoopResult,
    RunOutcome,
    RunTarget,
)
from app.agent.model import (
    ModelClient,
    ModelMessage,
    ModelTool,
    ScriptedModelClient,
    ScriptedTurn,
    Stop,
    StopReason,
    TextDelta,
)
from app.agent.runner import (
    NOTE_BOOT_RECLAIM,
    NOTE_SUPERVISOR_STAMP,
    PROCESS_RESTARTED,
    CancelOutcome,
    CancelToken,
    ReclaimReport,
    RunEventBus,
    RunHandle,
    RunManager,
    RunReport,
    RunSpec,
    TerminalBy,
    _as_outcome,
)
from app.agent.sse import EventHub
from app.config.schema import (
    HookConfig,
    MCPConfig,
    PermissionsConfig,
    PluginsConfig,
    Settings,
    ToolConfig,
)
from app.config.snapshot import ConfigSnapshot
from app.core.clock import FakeClock, use_clock
from app.core.errors import ConflictError, NotFoundError
from app.core.principal import Principal
from app.db.event_log import EventLogRepo
from app.db.interrupts import InterruptRepo
from app.db.messages import MessageRepo, PartInput
from app.db.migrate import migrate_database
from app.db.runs import RUN_ACTIVE, RUN_TERMINAL, RunRepo
from app.db.sqlite import SqliteDatabase, SqliteUsageError, open_connection
from app.db.threads import ThreadRepo
from app.db.usage import UsageRepo
from app.hitl.interrupts import InterruptService

U1 = Principal("u1")
U2 = Principal("u2")
TS = "2026-01-01T00:00:00+00:00"
#: Exception text that must never reach a payload (§8.6: a crash message can
#: quote the prompt, so the supervisor carries the class name only).
LEAKY = "PROMPT-CONTENT-MUST-NOT-LEAK"


# ---------------------------------------------------------------------------
# fixtures and harness
# ---------------------------------------------------------------------------


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[SqliteDatabase]:
    path = tmp_path / "vanilla.db"
    migrate_database(path)
    conn = open_connection(path)
    try:
        conn.execute("BEGIN")
        for uid in ("u1", "u2"):
            conn.execute(
                "INSERT INTO users(id, email, pw_hash, pw_alg, max_concurrent_runs,"
                " daily_token_budget, created_at) VALUES (?, ?, 'h', 's', 1, 1000, ?)",
                (uid, f"{uid}@example.test", TS),
            )
        conn.commit()
    finally:
        conn.close()
    database = SqliteDatabase.open(path)
    try:
        yield database
    finally:
        await database.close()


def make_snapshot(*, model: str = "m", max_turns: int = 5, version: int = 1):
    """A real ``ConfigSnapshot``, so a run is supervised with the object an
    endpoint would hand it — and ``_require_consistent`` has something to check."""
    settings = Settings.model_validate(
        {
            "provider": {
                "base_url": "https://llm.example.com/v1",
                "api_key": "sk-test-not-a-real-key",
                "model_name": model,
            },
            "limits": {"max_turns": max_turns},
        }
    )
    return ConfigSnapshot(
        version=version,
        loaded_at=datetime.fromisoformat(TS),
        sources=(),
        settings=settings,
        tools=ToolConfig(),
        permissions=PermissionsConfig(),
        hooks=HookConfig(),
        mcp=MCPConfig(),
        plugins=PluginsConfig(),
    )


class Recorder:
    """An :class:`app.agent.loop.EventSink` that keeps everything in memory.

    ``pause_on`` parks the *loop* inside one emit until :meth:`release`: the
    deterministic way to place a run at an await boundary between turns, which is
    the half of cancellation a stalled provider stream cannot reach.
    """

    def __init__(self, *, pause_on: EventType | None = None) -> None:
        self.events: list[tuple[EventType, dict[str, Any]]] = []
        self.pause_on = pause_on
        self.parked = asyncio.Event()
        self._gate = asyncio.Event()
        self._armed = True

    async def emit(
        self,
        event_type: EventType,
        payload: Mapping[str, Any],
        *,
        visibility: str = "ui",
    ) -> None:
        if event_type is self.pause_on and self._armed:
            self._armed = False
            self.parked.set()
            await self._gate.wait()
        self.events.append((event_type, dict(payload)))

    def release(self) -> None:
        self._gate.set()

    def types(self) -> list[EventType]:
        return [event_type for event_type, _ in self.events]


class Bus:
    """A recording :class:`app.agent.runner.RunEventBus` — and a failing one on
    demand, because publishing must never be able to reclassify a recorded run."""

    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[dict[str, Any]] = []
        self.fail = fail

    async def emit(
        self,
        *,
        principal: Principal,
        run_id: str,
        thread_id: str,
        event_type: EventType,
        payload: Mapping[str, Any],
        visibility: str = "ui",
    ) -> None:
        if self.fail:
            raise RuntimeError(f"bus exploded: {LEAKY}")
        self.calls.append(
            {
                "principal": principal,
                "run_id": run_id,
                "thread_id": thread_id,
                "event_type": event_type,
                "payload": dict(payload),
                "visibility": visibility,
            }
        )

    def types(self) -> list[EventType]:
        return [call["event_type"] for call in self.calls]

    def for_run(self, run_id: str) -> list[EventType]:
        return [call["event_type"] for call in self.calls if call["run_id"] == run_id]

    def payloads(self, event_type: EventType) -> list[dict[str, Any]]:
        return [c["payload"] for c in self.calls if c["event_type"] is event_type]


class BugModel:
    """A client that raises *our* kind of error — the shape the loop re-raises
    after stamping ``internal_error``, and the shape a wiring bug has."""

    def __init__(self, exc: BaseException) -> None:
        self.exc = exc
        self.requests = 0

    async def stream(self, req: Any) -> Any:
        self.requests += 1
        raise self.exc


class Delegating(RunRepo):
    """Wrap a real repo, override one method, keep everything else honest.

    ``__getattr__`` only fires for attributes the subclass did not set, so the
    inherited methods still find ``_db`` (via the wrapped repo) and a test that
    overrides ``get`` cannot accidentally break ``bump_turn``.
    """

    def __init__(self, inner: RunRepo) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


class Vanishing(Delegating):
    """Sees the row once, then loses it: the loop's ``NotFoundError`` case."""

    def __init__(self, inner: RunRepo) -> None:
        super().__init__(inner)
        self.gets = 0

    async def get(self, principal, run_id):  # type: ignore[override]
        self.gets += 1
        if self.gets > 1:
            return None
        return await self._inner.get(principal, run_id)

    async def set_status(self, principal, run_id, status, *, error_code=None):  # type: ignore[override]
        raise AssertionError("a row that cannot be read must not be stamped")


class Liar(Delegating):
    """Records something other than what it was told: the row, not the reporter,
    is the record."""

    async def set_status(self, principal, run_id, status, *, error_code=None):  # type: ignore[override]
        return await self._inner.set_status(
            principal, run_id, "failed", error_code=INTERNAL_ERROR
        )


class Unwritable(Delegating):
    """A database that has stopped accepting writes (the closed-DB shape a
    process hits while dying): reads still work, every status write fails."""

    async def set_status(self, principal, run_id, status, *, error_code=None):  # type: ignore[override]
        raise SqliteUsageError("write on a closed database")


class UnreadableAfterFirst(Delegating):
    """Blind after the pre-check read: the manager can no longer verify what the
    loop recorded, while the loop itself is unaffected."""

    def __init__(self, inner: RunRepo) -> None:
        super().__init__(inner)
        self.gets = 0

    async def get(self, principal, run_id):  # type: ignore[override]
        self.gets += 1
        if self.gets > 1:
            raise SqliteUsageError("read on a closed database")
        return await self._inner.get(principal, run_id)


class SilentStatus(Delegating):
    """A write that lands nowhere: the loop returns a terminal result while its
    row is still active — the state a reporter must refuse to take on faith."""

    async def set_status(self, principal, run_id, status, *, error_code=None):  # type: ignore[override]
        return await self._inner.get(principal, run_id)  # type: ignore[return-value]


class TerminalWriteFails(Delegating):
    """The ``pending → running`` edge lands but no terminal write does: the
    database dying mid-answer, which is the shape where a draining process has
    to be told which rows it could not retire."""

    async def set_status(self, principal, run_id, status, *, error_code=None):  # type: ignore[override]
        if status in RUN_TERMINAL:
            raise SqliteUsageError("write on a closed database")
        return await self._inner.set_status(
            principal, run_id, status, error_code=error_code
        )


class RaceWriter(Delegating):
    """A faithful concurrent writer: by the time our status write lands, another
    writer has already recorded the row, and the absorbing rule refuses ours."""

    async def set_status(self, principal, run_id, status, *, error_code=None):  # type: ignore[override]
        await self._inner.set_status(principal, run_id, "completed")
        raise ConflictError("run is already terminal (completed); refusing to move it")


class Harness:
    """A wired supervisor: real repos on a temp DB, scripted model, fake clock."""

    def __init__(
        self,
        database: SqliteDatabase,
        scripts: Sequence[Any] = (),
        *,
        snapshot: ConfigSnapshot | None = None,
        model: ModelClient | None = None,
        bus: RunEventBus | None = None,
        sink: Recorder | None = None,
        cancel: Any = None,
    ) -> None:
        self.db = database
        self.snap = snapshot or make_snapshot()
        self.clock = FakeClock()
        # `Any` on purpose: the two doubles here share a name for their
        # observation surface (`requests`) with different shapes, and a test that
        # reaches for it knows which one it wired.
        self.model: Any = model or ScriptedModelClient(scripts)
        self.context = ContextBuilder(
            self.snap,
            tools=[ModelTool("bash", "Run a command.", {"type": "object"})],
            clock=self.clock,
        )
        self.threads = ThreadRepo(database)
        self.runs = RunRepo(database)
        self.messages = MessageRepo(database)
        self.usage = UsageRepo(database)
        self.events = EventLogRepo(database)
        self.sink = sink or Recorder()
        recorder = bus if isinstance(bus, Bus) else Bus()
        #: The recording bus, for the assertions.
        self.bus = recorder
        #: What the manager is actually wired with — the recorder, or a durable
        #: :class:`app.agent.sse.EventHub` when a test wants the real row stream.
        self.wired: RunEventBus = bus if bus is not None else recorder
        self.manager = RunManager(self.runs, events=self.wired)
        self._cancel = cancel
        self.thread_id = ""
        self.run_id = ""

    async def make_run(
        self,
        *,
        principal: Principal = U1,
        status: str = "pending",
        model: str | None = None,
        parent_run_id: str | None = None,
    ) -> str:
        """Plant the rows T5.2's endpoint would have created: thread, run, and
        the user message the loop never writes."""
        row_model = model or self.context.params.model
        thread = await self.threads.create(
            principal, model=row_model, permission_mode="default"
        )
        run = await self.runs.create(
            principal,
            thread.id,
            model=row_model,
            max_turns=self.context.params.max_turns,
            config_version=self.snap.version,
            status=status,
            parent_run_id=parent_run_id,
        )
        await self.messages.append(
            principal,
            thread.id,
            role="user",
            parts=[PartInput(type="text", payload={"text": "do the thing"})],
            run_id=run.id,
        )
        self.thread_id, self.run_id = thread.id, run.id
        return run.id

    def identity(self, run_id: str | None = None) -> RunTarget:
        assert self.thread_id, "no run planted"
        return RunTarget(
            principal=U1, thread_id=self.thread_id, run_id=run_id or self.run_id
        )

    def deps(self, **overrides: Any) -> LoopDeps:
        kwargs: dict[str, Any] = {
            "runs": self.runs,
            "messages": self.messages,
            "usage": self.usage,
            "context": self.context,
            "model": self.model,
            "events": self.sink,
            "cancel": self._cancel,
            "clock": self.clock,
        }
        kwargs.update(overrides)
        return LoopDeps(**kwargs)

    def spec(self, *, run_id: str | None = None, **deps_kwargs: Any) -> RunSpec:
        return RunSpec(
            identity=self.identity(run_id),
            deps=self.deps(**deps_kwargs),
            history=[ModelMessage.user("do the thing")],
        )

    async def run_row(self, run_id: str | None = None) -> Any:
        return await self.runs.get(U1, run_id or self.run_id)

    async def roles(self) -> list[str]:
        return [row.role for row in await self.messages.list(U1, self.thread_id)]

    def adopt(self, runs: RunRepo) -> RunManager:
        """A manager over a fault-injecting repo, on the same bus, so reporting
        assertions still read."""
        self.manager = RunManager(runs, events=self.wired)
        return self.manager

    async def start(self, **deps_kwargs: Any) -> Any:
        """Plant a pending run and supervise it."""
        if not self.run_id:
            await self.make_run()
        return await self.manager.start(self.spec(**deps_kwargs))


async def wait_until(predicate: Any, *, why: str, timeout: float = 2.0) -> None:
    """Poll a condition rather than sleeping a fixed time: the stall-shaped cases
    need the run provably *inside* the stream, and a fixed sleep is a flake with
    a comment attached."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError(f"timed out waiting for {why}")
        await asyncio.sleep(0.002)


async def never_cancelled() -> bool:
    """A probe that keeps the composed cancel check from reading the database:
    the fault in :func:`test_record_read_failure_reports_unverified` has to land
    on the supervisor's own read, not on the loop's per-turn fallback."""
    return False


async def require_row(repo: RunRepo, principal: Principal, run_id: str) -> Any:
    """Read a row and refuse to assert on ``None``: a vanished run row is a test
    bug, and ``assert row.status`` on None would report it as an
    AttributeError."""
    row = await repo.get(principal, run_id)
    assert row is not None, f"run {run_id} vanished"
    return row


async def settle(*handles: Any) -> None:
    """Await runs to their terminal record before the ``db`` fixture closes.

    Not a courtesy: a task left suspended in the loop's *shielded* terminal write
    finishes after teardown and reports "write on a closed database", which is
    noise that looks like a real failure. The final sleep lets that orphan write
    land while the database is still open.
    """
    for handle in handles:
        try:
            await handle.wait(timeout=2.0)
        except (TimeoutError, RuntimeError):
            pass
    await asyncio.sleep(0.01)


def stalled(text: str = "half") -> ScriptedTurn:
    """A turn that yields a delta and then refuses to finish — the only stream
    shape that proves a supervisor can reach a run at all."""
    return ScriptedTurn(
        (TextDelta(text), Stop(StopReason.STOP)),
        hang_after=1,
    )


# ---------------------------------------------------------------------------
# 验收①：启动 → cancel → 终态正确
# ---------------------------------------------------------------------------


async def test_start_runs_to_completion_and_forgets_the_run(db: SqliteDatabase) -> None:
    h = Harness(db, ["All done."])
    await h.make_run()
    handle = await h.manager.start(h.spec())

    assert handle.live
    assert h.manager.live_ids == (handle.run_id,)
    assert h.manager.live_count() == 1
    assert h.manager.live_count("u1") == 1
    assert h.manager.live_count("u2") == 0

    report = await handle.wait()
    assert isinstance(report, RunReport)
    assert report.status is RunOutcome.COMPLETED
    assert report.ok and report.recorded
    assert report.terminal_by is TerminalBy.LOOP
    assert report.result is not None and report.result.turns == 1

    run = await h.run_row()
    assert (run.status, run.error_code, run.turn_count) == ("completed", None, 1)
    assert run.finished_at is not None
    assert await h.roles() == ["user", "assistant"]
    # The registry is not a ledger: a finished run belongs to the DB now.
    assert h.manager.live(handle.run_id) is None
    assert h.manager.live_ids == ()
    # Nothing for the supervisor to record, so nothing published.
    assert h.bus.calls == []


async def test_cancel_interrupts_a_run_blocked_in_the_model_stream(
    db: SqliteDatabase,
) -> None:
    """The face the durable flag cannot reach: one ``await`` inside a stream that
    never returns, so no turn boundary is ever polled. ``cancel()`` must interrupt
    the task and the row must still become a record."""
    h = Harness(db, [stalled()])
    await h.make_run()
    handle = await h.manager.start(h.spec())
    await wait_until(lambda: len(h.model.requests) == 1, why="the request sent")

    outcome = await h.manager.cancel(U1, handle.run_id)
    assert isinstance(outcome, CancelOutcome)
    assert (outcome.requested, outcome.interrupted) == (True, True)
    assert outcome.already_terminal is False

    report = await handle.wait()
    run = await h.run_row()
    assert (run.status, run.error_code) == ("cancelled", None)
    assert run.finished_at is not None
    # T4.4's contract pays off here: the loop catches the CancelledError, writes
    # the terminal state shielded and *returns*, so the supervisor sees an
    # ordinary result, writes nothing, and publishes nothing — one story.
    assert report.status is RunOutcome.CANCELLED
    assert report.terminal_by is TerminalBy.LOOP
    assert report.result is not None
    assert report.result.status is RunOutcome.CANCELLED
    assert h.bus.calls == []
    # Invariant #3's other half survives supervision: the interrupted turn was
    # never persisted as if it had finished, even though its delta reached
    # subscribers.
    assert await h.roles() == ["user"]
    assert EventType.TEXT_DELTA in h.sink.types()
    assert h.sink.types()[-2:] == [EventType.RUN_CANCELLED, EventType.ERROR]
    assert h.manager.live_ids == ()


async def test_cancel_without_interrupt_converges_at_the_next_turn_boundary(
    db: SqliteDatabase,
) -> None:
    """``interrupt=False`` is the cooperative mode: the flag is set, the task is
    untouched, and the run ends itself at the next checkpoint — keeping the turn
    it had already persisted."""
    h = Harness(
        db,
        [ScriptedTurn.tool_calls(("bash", {"command": "ls"})), stalled("never")],
        sink=Recorder(pause_on=EventType.MESSAGE_COMPLETED),
    )
    await h.make_run()
    handle = await h.manager.start(h.spec())
    await wait_until(
        lambda: h.sink.parked.is_set(), why="the loop parked at an await boundary"
    )

    outcome = await h.manager.cancel(U1, handle.run_id, interrupt=False)
    assert (outcome.requested, outcome.interrupted) == (True, False)
    assert handle.live, "a cooperative cancel must not touch the task"

    h.sink.release()
    report = await handle.wait()
    assert report.status is RunOutcome.CANCELLED
    assert report.terminal_by is TerminalBy.LOOP
    # Turn 1 finished and is kept; turn 2 never got a row (and never started).
    assert await h.roles() == ["user", "assistant", "tool"]
    assert len(h.model.requests) == 1


async def test_cooperative_only_cancel_honours_a_bit_written_elsewhere(
    db: SqliteDatabase,
) -> None:
    """The composed check must not *replace* the loop's DB read: a bit set by
    some other code path (an ops script, a T8 resume that flags before
    scheduling) has to be seen, or a run would keep spending after being
    cancelled."""
    h = Harness(
        db,
        [ScriptedTurn.tool_calls(("bash", {})), stalled("never")],
        sink=Recorder(pause_on=EventType.MESSAGE_COMPLETED),
    )
    await h.make_run()
    handle = await h.manager.start(h.spec())
    await wait_until(lambda: h.sink.parked.is_set(), why="the parked loop")

    flipped = await h.runs.request_cancel(U1, handle.run_id)  # no manager involved
    assert flipped is True
    h.sink.release()

    report = await handle.wait()
    assert report.status is RunOutcome.CANCELLED
    assert (await h.run_row()).status == "cancelled"


async def test_cancel_is_idempotent_and_names_the_terminal_case(
    db: SqliteDatabase,
) -> None:
    h = Harness(db, [stalled()])
    await h.make_run()
    handle = await h.manager.start(h.spec())
    await wait_until(lambda: len(h.model.requests) == 1, why="the stalled stream")

    first = await h.manager.cancel(U1, handle.run_id)
    await settle(handle)
    second = await h.manager.cancel(U1, handle.run_id)

    assert (first.requested, first.interrupted) == (True, True)
    assert second.no_op  # bit already set, no live task
    assert second.already_terminal is True
    assert (await h.run_row()).status == "cancelled"


async def test_double_cancel_cannot_leave_the_row_active(db: SqliteDatabase) -> None:
    """The shielded terminal write's purpose, seen from the supervisor: the
    second cancellation lands while the first one's write is in flight, and the
    row must still be a record once both are over."""
    h = Harness(db, [stalled()])
    await h.make_run()
    handle = await h.manager.start(h.spec())
    await wait_until(lambda: len(h.model.requests) == 1, why="the stalled stream")

    await h.manager.cancel(U1, handle.run_id)
    await h.manager.cancel(U1, handle.run_id)  # interrupts the write's own await
    await settle(handle)

    # Which of the two writes wins is a race (the loop's shielded write continues
    # as an orphan while the supervisor stamps), and both are `cancelled`: the
    # assertion is about the row, not about who got there first.
    assert (await h.run_row()).status == "cancelled"
    assert h.manager.live_ids == ()


async def test_cancel_a_row_that_is_not_live_here_still_records_the_bit(
    db: SqliteDatabase,
) -> None:
    """A ``pending`` row with no task in this process is not a cancel failure:
    the bit is the fact the API and the next boot read."""
    run_id = await Harness(db).make_run()
    stranger = Harness(db)  # a manager that never saw this run

    outcome = await stranger.manager.cancel(U1, run_id)
    assert (outcome.requested, outcome.interrupted) == (True, False)
    assert outcome.already_terminal is False
    assert stranger.manager.live_ids == ()


async def test_a_run_that_has_recorded_its_end_is_not_interruptible(
    db: SqliteDatabase,
) -> None:
    """The window between the terminal write and the task returning.

    ``_supervise`` records the row *before* its coroutine finishes, so for a few
    awaits the row says ``cancelled`` while ``task.done()`` is still False. A second
    cancel arriving there used to call ``task.cancel()`` and report
    ``interrupted=True`` — an interruption of a run that had already ended, which the
    API then repeated to the client as "we are cancelling it now". The handle knows
    better without a read: a report means the outcome is settled.
    """
    h = Harness(db, ["fine"])
    run_id = await h.make_run()
    handle = RunHandle(h.identity(run_id), CancelToken())

    async def pending_forever() -> RunReport:
        await asyncio.sleep(30)
        raise AssertionError("unreachable: this task is only cancelled")

    task = asyncio.create_task(pending_forever(), name="pretend-run-task")
    handle._attach(task)
    handle._set_report(
        RunReport(
            run_id=run_id,
            status=RunOutcome.CANCELLED,
            terminal_by=TerminalBy.CANCEL,
        )
    )
    try:
        assert handle.live, "the task is still running: `done()` cannot tell us"
        assert handle.request_cancel() is False
        assert handle.token.requested, "the flag is still fired — it is not the report"
        assert handle.request_cancel(interrupt=False) is False
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def test_cancel_foreign_run_is_not_found(db: SqliteDatabase) -> None:
    """Cancellation may not probe for rows it cannot name (§8.2)."""
    h = Harness(db, [stalled()])
    run_id = await h.make_run()
    with pytest.raises(NotFoundError):
        await h.manager.cancel(U2, run_id)


# ---------------------------------------------------------------------------
# registry: one live task per run row
# ---------------------------------------------------------------------------


async def test_start_refuses_a_run_it_already_supervises(db: SqliteDatabase) -> None:
    """Two tasks on one row would interleave two histories into one thread
    (invariant #1) — and the refusal must survive a race, which is why the
    registry slot is reserved before the first await."""
    h = Harness(db, [stalled(), stalled("second")])
    await h.make_run()
    handle = await h.manager.start(h.spec())

    with pytest.raises(ConflictError):
        await h.manager.start(h.spec())

    fresh = RunManager(h.runs, events=h.bus)
    outcomes = await asyncio.gather(
        fresh.start(h.spec()), fresh.start(h.spec()), return_exceptions=True
    )
    won = [outcome for outcome in outcomes if isinstance(outcome, RunHandle)]
    lost = [outcome for outcome in outcomes if isinstance(outcome, ConflictError)]
    assert len(won) == 1 and len(lost) == 1

    assert h.manager.live_ids == (handle.run_id,)
    assert fresh.live_ids == (won[0].run_id,)

    await h.manager.cancel(U1, handle.run_id)
    for extra in won:
        await fresh.cancel(U1, extra.run_id)
    await settle(handle, *won)
    # T4.4's return-don't-raise contract from the supervisor's side: an
    # interrupted run's task finishes normally, it does not end "cancelled".
    assert handle.task is not None and not handle.task.cancelled()
    assert (await h.run_row()).status == "cancelled"


async def test_start_refuses_missing_and_terminal_rows(db: SqliteDatabase) -> None:
    h = Harness(db, ["fine"])
    run_id = await h.make_run(status="completed")

    with pytest.raises(ConflictError):
        await h.manager.start(h.spec(run_id=run_id))
    # A terminal row stays exactly as recorded: refusing to supervise is not a
    # licence to re-stamp it.
    after = await h.run_row(run_id)
    assert (after.status, after.error_code) == ("completed", None)

    with pytest.raises(NotFoundError):
        await h.manager.start(h.spec(run_id="00000000-0000-7000-8000-000000000000"))
    assert h.manager.live_ids == ()


async def test_spec_requires_identity(db: SqliteDatabase) -> None:
    h = Harness(db, ["fine"])
    await h.make_run()
    with pytest.raises(ValueError, match="non-empty"):
        RunSpec(
            identity=RunTarget(principal=U1, thread_id="", run_id=""), deps=h.deps()
        )


# ---------------------------------------------------------------------------
# 崩溃落 RUN_FAILED
# ---------------------------------------------------------------------------


async def test_model_bug_is_recorded_by_the_loop_and_left_alone(
    db: SqliteDatabase,
) -> None:
    """The loop stamps ``internal_error`` and re-raises; the supervisor is the end
    of the line: it logs the traceback, reports, and writes or publishes nothing
    twice."""
    h = Harness(db, model=BugModel(RuntimeError(LEAKY)))
    await h.make_run()
    handle = await h.manager.start(h.spec())
    report = await handle.wait()

    run = await h.run_row()
    assert (run.status, run.error_code) == ("failed", INTERNAL_ERROR)
    assert report.status is RunOutcome.FAILED
    assert report.terminal_by is TerminalBy.RECORDED_ELSEWHERE
    assert report.exception_type == "RuntimeError"
    # The loop published the terminal events through the run's own sink; the
    # supervisor stayed silent, so there is exactly one failure story.
    assert h.bus.calls == []
    assert h.sink.types()[-2:] == [EventType.RUN_FAILED, EventType.ERROR]


async def test_supervisor_stamps_a_row_the_loop_never_recorded(
    db: SqliteDatabase,
) -> None:
    """``_require_consistent`` refuses *before* the loop records anything, so the
    row is still ``pending`` when the exception lands here. This is the case that
    would otherwise leave a run alive forever."""
    h = Harness(db, ["fine"], snapshot=make_snapshot(model="other"))
    await h.make_run(model="m")  # the row claims "m", the injected context is "other"
    handle = await h.manager.start(h.spec())
    report = await handle.wait()

    run = await h.run_row()
    assert (run.status, run.error_code) == ("failed", INTERNAL_ERROR)
    assert run.finished_at is not None
    assert report.status is RunOutcome.FAILED
    assert report.terminal_by is TerminalBy.CRASH
    assert report.exception_type == "ValueError"
    assert h.bus.types() == [EventType.RUN_FAILED, EventType.ERROR]
    payload = h.bus.payloads(EventType.RUN_FAILED)[0]
    assert payload["error_code"] == INTERNAL_ERROR
    assert payload["status"] == "failed"
    assert NOTE_SUPERVISOR_STAMP in payload["notes"]
    assert f"terminal_by:{TerminalBy.CRASH.value}" in payload["notes"]
    assert payload["details"] == {"error_type": "ValueError"}
    # §8.6: the class name is the whole story — no exception text, no upstream
    # body, and visibility stays the sink's default.
    assert LEAKY not in repr(h.bus.calls)
    assert all(call["visibility"] == "ui" for call in h.bus.calls)
    # The row's audit snapshot belongs to the loop; the supervisor never writes it.
    assert run.params == {}


async def test_supervisor_terminal_events_are_durable(tmp_path: Path) -> None:
    """The real ``event_log`` behind :class:`app.agent.sse.EventHub` (T5.1 took
    over the bus seam T4.5 defined): a client that replays must be able to see that
    the run ended (invariant #2), including the ``error`` signal §7 promises a client
    that watches only it."""
    path = tmp_path / "vanilla.db"
    migrate_database(path)
    conn = open_connection(path)
    try:
        conn.execute("BEGIN")
        conn.execute(
            "INSERT INTO users(id, email, pw_hash, pw_alg, max_concurrent_runs,"
            " daily_token_budget, created_at) VALUES ('u1','u1@example.test','h','s',"
            " 1,1000,?)",
            (TS,),
        )
        conn.commit()
    finally:
        conn.close()
    database = SqliteDatabase.open(path)
    try:
        bus = EventHub(EventLogRepo(database))
        h = Harness(database, ["fine"], snapshot=make_snapshot(model="other"), bus=bus)
        await h.make_run(model="m")
        handle = await h.manager.start(h.spec())
        report = await handle.wait()
        assert report.terminal_by is TerminalBy.CRASH

        stored = await h.events.replay(U1, h.thread_id)
        assert [event.event_type for event in stored] == [
            EventType.RUN_FAILED.value,
            EventType.ERROR.value,
        ]
        # seq stays gapless per run even though the loop wrote no terminal event:
        # ordering is the repository's fact, not the supervisor's.
        assert [event.seq for event in stored] == [1, 2]
        assert all(event.run_id == h.run_id for event in stored)
        assert stored[1].payload["code"] == INTERNAL_ERROR
        assert stored[1].payload["message"] == "The run failed unexpectedly."
    finally:
        await database.close()


async def test_a_vanished_row_is_reported_not_invented(db: SqliteDatabase) -> None:
    """No row, no record: the supervisor must not invent a status for a run it
    cannot see, nor publish an event about it."""
    h = Harness(db, ["fine"])
    await h.make_run()
    vanishing = Vanishing(h.runs)
    h.manager = RunManager(vanishing, events=h.bus)

    handle = await h.manager.start(h.spec(runs=vanishing))
    report = await handle.wait()

    assert report.status is None
    assert report.recorded is False
    assert report.ok is False
    assert report.exception_type == "NotFoundError"
    assert h.bus.calls == []
    assert h.manager.live_ids == ()


async def test_crash_is_logged_with_its_traceback(
    db: SqliteDatabase, caplog: pytest.LogCaptureFixture
) -> None:
    """§12: an ``internal_error`` row without a surviving traceback is a dead end.
    The exception is swallowed by design, so the log is the evidence."""
    h = Harness(db, model=BugModel(RuntimeError(LEAKY)))
    await h.make_run()
    handle = await h.manager.start(h.spec())
    await handle.wait()

    records = [
        record
        for record in caplog.records
        if "run supervision crashed" in record.getMessage()
    ]
    assert len(records) == 1
    assert records[0].exc_info is not None
    assert records[0].__dict__["error_type"] == "RuntimeError"


async def test_supervisor_never_reopens_or_reclassifies(db: SqliteDatabase) -> None:
    """The absorbing rule as seen from here: a terminal row is not rewritten by a
    late supervisor, whatever it believes happened."""
    h = Harness(db, ["fine"])
    run_id = await h.make_run(status="cancelled")
    with pytest.raises(ConflictError):
        await h.manager.start(h.spec(run_id=run_id))
    assert (await h.run_row(run_id)).status == "cancelled"


# ---------------------------------------------------------------------------
# 兜底自身的失败面：写不进、读不到、被抢先
# ---------------------------------------------------------------------------


async def test_terminal_write_failure_is_not_an_unhandled_task_error(
    db: SqliteDatabase, caplog: pytest.LogCaptureFixture
) -> None:
    """A database that refuses every write is the worst day for this layer, and
    the answer must still be: log it, report *no* status, and let the next boot's
    reclaim finish the job. The alternative — a status claimed without a row, or
    an exception escaping into asyncio noise — is worse than the gap.

    The first write the loop makes is the `pending → running` edge, so the model
    is never asked and the whole run is a sequence of failed writes."""
    broken = Unwritable(RunRepo(db))
    h = Harness(db, ["fine"])
    await h.make_run()
    h.adopt(broken)

    handle = await h.manager.start(h.spec(runs=broken, cancel=never_cancelled))
    report = await handle.wait()

    assert report.status is None
    assert report.recorded is False
    assert report.exception_type == "SqliteUsageError"
    messages = [record.getMessage() for record in caplog.records]
    assert any("terminal write failed" in message for message in messages)
    assert h.manager.live_ids == ()
    # The row is still active — which is the *announced* limitation, not a lie:
    # reclaim is what makes a dead write survivable.
    assert (await h.run_row()).status in RUN_ACTIVE


async def test_record_read_failure_reports_unverified(db: SqliteDatabase) -> None:
    """The supervisor's last move is reading the row it did not have to write. If
    *that* fails, it reports the loop's claim as unverified rather than inventing
    a record or replacing a good run with a broken reporter."""
    unreadable = UnreadableAfterFirst(RunRepo(db))
    h = Harness(db, ["fine"])
    await h.make_run()
    h.adopt(unreadable)

    # The pre-check read is the only one the manager makes before `_confirm`.
    handle = await h.manager.start(h.spec(cancel=never_cancelled))
    report = await handle.wait()

    assert report.status is None
    assert report.terminal_by is TerminalBy.LOOP
    assert report.result is not None
    assert report.result.status is RunOutcome.COMPLETED
    assert report.exception_type == "SqliteUsageError"
    # The loop wrote the truth through its own healthy repo; only the reporter
    # was blind.
    assert (await h.run_row()).status == "completed"
    assert h.bus.calls == []


async def test_a_concurrent_terminal_write_is_not_reclassified(
    db: SqliteDatabase,
) -> None:
    """The race the absorbing rule exists for, injected faithfully: the row was
    still active when the supervisor read it, and by the time its write landed
    somebody else had recorded the run and the repository refused ours. The
    supervisor adopts the row's answer instead of arguing with it."""
    raced = RaceWriter(RunRepo(db))
    h = Harness(db, ["fine"], snapshot=make_snapshot(model="other"))
    await h.make_run(model="m")  # refused by `_require_consistent`: nothing recorded
    h.adopt(raced)

    handle = await h.manager.start(h.spec())
    report = await handle.wait()

    assert report.status is RunOutcome.COMPLETED  # what the other writer recorded
    assert report.terminal_by is TerminalBy.RECORDED_ELSEWHERE
    assert report.exception_type == "ValueError"
    assert (await h.run_row()).status == "completed"
    assert h.bus.types() == []  # wrote nothing, so published nothing


async def test_no_bus_means_rows_only(db: SqliteDatabase) -> None:
    """The documented default: a manager without a bus still records the row.
    Here the loop recorded it, so there was nothing to publish anyway."""
    h = Harness(db, model=BugModel(RuntimeError("boom")))
    await h.make_run()

    handle = await RunManager(h.runs).start(h.spec())
    report = await handle.wait()

    assert (await h.run_row()).status == "failed"
    assert report.status is RunOutcome.FAILED
    assert h.bus.calls == []


async def test_no_bus_still_stamps_when_only_the_supervisor_can(
    db: SqliteDatabase,
) -> None:
    """…and here the supervisor was the only writer left, so publishing is
    skipped *and* the row is still retired."""
    h = Harness(db, ["fine"], snapshot=make_snapshot(model="other"))
    await h.make_run(model="m")  # the row/snapshot disagreement the loop refuses

    handle = await RunManager(h.runs).start(h.spec())
    report = await handle.wait()

    assert (await h.run_row()).status == "failed"
    assert report.terminal_by is TerminalBy.CRASH
    assert h.bus.calls == []


async def test_a_report_without_a_record_is_made_a_record(db: SqliteDatabase) -> None:
    """The invariant #4 guarantee in one case: a loop that *returns* a terminal
    result without a durable row (its write silently not landing) still leaves
    supervision with the row recorded, because a report is checked against the
    database rather than believed."""
    h = Harness(db, ["fine"])
    await h.make_run()

    handle = await h.manager.start(h.spec(runs=SilentStatus(RunRepo(db))))
    report = await handle.wait()

    assert report.terminal_by is TerminalBy.SWEEP
    assert report.status is RunOutcome.COMPLETED
    assert (await h.run_row()).status == "completed"
    # The event is the supervisor's, since nobody else could have said it.
    assert h.bus.types() == [EventType.RUN_FINISHED]
    assert h.bus.payloads(EventType.RUN_FINISHED)[0]["notes"] == [
        NOTE_SUPERVISOR_STAMP,
        f"terminal_by:{TerminalBy.SWEEP.value}",
    ]


async def test_drain_names_the_rows_it_could_not_retire(
    db: SqliteDatabase,
) -> None:
    """What a shutdown caller must hear when the database is dying: *which* run
    ids are still active. Reporting an empty ``unrecorded`` here would let
    T13.5's shutdown promise something this layer cannot keep.

    The run gets as far as the provider stream (its state edge wrote), so the
    failure is only discovered when the terminal write is attempted — by the loop
    and then, again, by the supervisor."""
    broken = TerminalWriteFails(RunRepo(db))
    h = Harness(db, [stalled()])
    await h.make_run()
    h.adopt(broken)
    handle = await h.manager.start(h.spec(runs=broken, cancel=never_cancelled))
    await wait_until(lambda: len(h.model.requests) == 1, why="the stalled stream")

    report = await h.manager.drain(grace_s=0.02)
    assert report.interrupted == (handle.run_id,)
    assert report.waited == () and report.still_live == ()
    assert report.unrecorded == (handle.run_id,)
    assert [item.status for item in report.reports] == [None]
    assert (await h.run_row()).status == "running"


# ---------------------------------------------------------------------------
# drain: the shutdown mechanism (the policy is T13.5's)
# ---------------------------------------------------------------------------


async def test_drain_waits_for_the_polite_and_interrupts_the_stuck(
    db: SqliteDatabase,
) -> None:
    """The two shutdown paths in one sweep: a run that can reach a boundary
    inside the grace records its *real* outcome; a run that cannot is
    interrupted and still ends recorded."""
    polite = Harness(
        db, ["finished answer"], sink=Recorder(pause_on=EventType.MESSAGE_STARTED)
    )
    stuck = Harness(db, [stalled()])
    await polite.make_run()
    first = await polite.manager.start(polite.spec())
    await wait_until(lambda: polite.sink.parked.is_set(), why="the parked emit")
    await stuck.make_run()
    second = await stuck.manager.start(stuck.spec())
    await wait_until(lambda: len(stuck.model.requests) == 1, why="the stalled stream")

    report = await stuck.manager.drain(grace_s=0.05)
    assert report.interrupted == (second.run_id,)
    assert report.waited == ()
    assert report.still_live == ()
    assert report.unrecorded == ()
    assert (await stuck.run_row(second.run_id)).status == "cancelled"

    # Released just before draining, so the polite run finishes *during* the
    # grace window rather than before it: `waited` would be empty either way if
    # draining only accounted for work it had to do.
    asyncio.get_running_loop().call_later(0.01, polite.sink.release)
    drained = await polite.manager.drain(grace_s=1.0)
    assert drained.waited == (first.run_id,)
    assert drained.interrupted == ()
    assert [item.status for item in drained.reports] == [RunOutcome.COMPLETED]
    assert (await polite.run_row()).status == "completed"


async def test_drain_accounts_only_for_runs_it_still_owns(db: SqliteDatabase) -> None:
    """A finished run is the database's business, not the supervisor's: the
    registry forgets it the moment its task ends, and draining afterwards is a
    no-op rather than a re-report."""
    h = Harness(db, ["fine"])
    await h.make_run()
    handle = await h.manager.start(h.spec())
    assert (await handle.wait()).status is RunOutcome.COMPLETED
    assert h.manager.live_ids == ()

    report = await h.manager.drain(grace_s=0.01)
    assert (report.waited, report.interrupted, report.reports) == ((), (), ())
    assert report.unrecorded == ()


async def test_drain_without_interrupt_reports_still_live(
    db: SqliteDatabase,
) -> None:
    """Refusing to interrupt must not mean refusing to return, and must not be
    reported as a lost write: the run is simply still supervised."""
    h = Harness(db, [stalled()])
    await h.make_run()
    handle = await h.manager.start(h.spec())
    await wait_until(lambda: len(h.model.requests) == 1, why="the stalled stream")

    report = await h.manager.drain(grace_s=0.02, interrupt=False)
    assert report.still_live == (handle.run_id,)
    assert report.waited == () and report.interrupted == ()
    assert report.unrecorded == () and report.reports == ()
    assert handle.live

    await h.manager.cancel(U1, handle.run_id)
    await settle(handle)
    assert (await h.run_row()).status == "cancelled"


async def test_drain_sweeps_a_task_that_died_before_supervision(
    db: SqliteDatabase,
) -> None:
    """The orphan case: a task cancelled in the same synchronous step that
    created it never executes a line of supervision, so the *done-callback* owes
    the row its terminal state. Cancel-before-first-step is only reachable by not
    awaiting between ``start()`` and the cancel — which is exactly what a
    disconnected request does when asyncio tears the handler down."""
    h = Harness(db, [stalled()])
    await h.make_run()
    handle = await h.manager.start(h.spec())
    task = handle.task
    assert task is not None
    task.cancel()  # no await in between: the coroutine never gets its first step

    report = await h.manager.drain(grace_s=0.02)
    assert report.waited == (handle.run_id,)
    assert report.unrecorded == ()
    assert handle.report is not None
    assert handle.report.status is RunOutcome.CANCELLED
    assert handle.report.terminal_by is TerminalBy.SWEEP
    assert (await h.run_row()).status == "cancelled"
    assert h.bus.types() == [EventType.RUN_CANCELLED, EventType.ERROR]


# ---------------------------------------------------------------------------
# 验收②：重启回收悬挂 run
# ---------------------------------------------------------------------------


async def test_reclaim_stamps_every_active_state_of_every_user(
    db: SqliteDatabase,
) -> None:
    """The restart rehearsal: rows a previous process left in all three active
    states, for two users, become recorded failures — with the events that make
    the end visible to anyone who was watching."""
    h = Harness(db)
    planted: list[tuple[Principal, str]] = []
    for principal, status in (
        (U1, "pending"),
        (U1, "running"),
        (U1, "awaiting_input"),
        (U2, "running"),
    ):
        planted.append(
            (principal, await h.make_run(principal=principal, status=status))
        )
    done = await h.make_run(principal=U1, status="completed")
    failed = await h.make_run(principal=U1, status="failed")

    fresh = RunManager(RunRepo(db), events=h.bus)
    report = await fresh.reclaim_dangling()

    assert isinstance(report, ReclaimReport)
    assert not report.empty and len(report) == len(planted)
    assert report.event_failures == 0
    assert report.error_code == PROCESS_RESTARTED
    assert {run.found_status for run in report.runs} == set(RUN_ACTIVE)
    assert {run.user_id for run in report.runs} == {"u1", "u2"}
    assert {run.run_id for run in report.runs} == {rid for _, rid in planted}

    runs = RunRepo(db)
    for principal, run_id in planted:
        row = await require_row(runs, principal, run_id)
        assert (row.status, row.error_code) == ("failed", PROCESS_RESTARTED)
        assert row.status not in RUN_ACTIVE and row.status in RUN_TERMINAL
        assert row.finished_at is not None
    # Recorded rows are untouched: a sweep is not a licence to rewrite history.
    assert (await require_row(runs, U1, done)).status == "completed"
    assert (await require_row(runs, U1, failed)).error_code is None

    # One `run.failed` + one `error` per reclaimed run, each appended as that
    # run's own user: the event repository checks run ownership per principal.
    assert h.bus.types().count(EventType.RUN_FAILED) == len(planted)
    assert h.bus.types().count(EventType.ERROR) == len(planted)
    assert {call["principal"].user_id for call in h.bus.calls} == {"u1", "u2"}
    assert {call["thread_id"] for call in h.bus.calls} == {
        run.thread_id for run in report.runs
    }
    payload = h.bus.payloads(EventType.RUN_FAILED)[0]
    assert payload["status"] == "failed"
    assert payload["error_code"] == PROCESS_RESTARTED
    assert NOTE_BOOT_RECLAIM in payload["notes"]
    assert "found_status" in payload["details"]
    assert LEAKY not in repr(h.bus.calls)

    # Idempotent: a second boot sweep finds nothing and publishes nothing.
    again = await fresh.reclaim_dangling()
    assert again.empty and len(again) == 0
    assert len(h.bus.calls) == 2 * len(planted)


async def test_reclaim_excludes_runs_this_process_is_supervising(
    db: SqliteDatabase,
) -> None:
    """A live task owns its row (invariant #1): a sweep that stamped it would
    race its writes. Reclaim is a boot call, and this is the guard that keeps it
    safe if anything ever calls it later."""
    h = Harness(db, [stalled()])
    await h.make_run()
    handle = await h.manager.start(h.spec())
    await wait_until(lambda: len(h.model.requests) == 1, why="the live run")
    other = await Harness(db).make_run(status="running")

    report = await h.manager.reclaim_dangling()
    assert [run.run_id for run in report.runs] == [other]
    assert handle.live
    assert (await h.run_row()).status == "running"  # not failed, not reclaimed

    await h.manager.cancel(U1, handle.run_id)
    await settle(handle)
    assert (await h.run_row()).status == "cancelled"


async def test_reclaim_survives_a_broken_event_bus(db: SqliteDatabase) -> None:
    """Reporting is not correctness: the rows are failures whether or not the
    stream can be told, and a bus that raises must not abort startup."""
    bus = Bus(fail=True)
    h = Harness(db, bus=bus)
    await h.make_run(status="running")
    manager = RunManager(RunRepo(db), events=bus)

    report = await manager.reclaim_dangling()
    assert len(report) == 1
    assert report.event_failures == 1
    assert (await h.run_row()).status == "failed"
    assert LEAKY not in repr(report)


async def test_reclaim_requires_a_reason(db: SqliteDatabase) -> None:
    """A ``failed`` row with no ``error_code`` is ungreppable — the sweep cannot
    be silent about why it stamped."""
    with pytest.raises(ValueError, match="error_code"):
        await RunRepo(db).reclaim_active(error_code="   ")


# --- T8.1 narrowing: kept waits, expired sweeps, restart rehearsal -----------


async def test_reclaim_keeps_awaiting_input_with_a_pending_interrupt(
    db: SqliteDatabase,
) -> None:
    """The restart rehearsal of invariant #4's promised state: the previous
    process died mid-wait, the row is ``awaiting_input``, the ask is still
    pending — so this boot keeps it, resolves it with no waiter in the process
    (the future registry died with the old one), and only *then* — once the
    wait is no longer pending — does the same row become an ordinary dangling
    case for the next sweep. Keeping is a state, not a transition: the second
    call re-reports the same kept row and reclaims nothing new."""
    h = Harness(db)
    plain_pending = await h.make_run(principal=U1, status="pending")
    plain_wait = await h.make_run(principal=U1, status="awaiting_input")
    kept = await h.make_run(principal=U2, status="awaiting_input")
    interrupts = InterruptRepo(db)
    rec = await interrupts.create(
        U2, kept, type="permission", prompt={"pattern": "bash(git *)"}, timeout_s=3600
    )

    fresh = RunManager(RunRepo(db), events=h.bus, interrupts=interrupts)
    report = await fresh.reclaim_dangling()

    assert {r.run_id for r in report.runs} == {plain_pending, plain_wait}
    assert [r.run_id for r in report.kept] == [kept]
    assert report.kept[0].found_status == "awaiting_input"
    assert report.expired_interrupts == ()
    assert not report.empty and len(report) == 2

    # The kept row is untouched — not stamped, not "helpfully" re-sequenced.
    row = await require_row(RunRepo(db), U2, kept)
    assert (row.status, row.error_code, row.finished_at) == (
        "awaiting_input",
        None,
        None,
    )
    # Terminal events went only for reclaimed runs; a kept wait has no death
    # to announce.
    assert h.bus.types().count(EventType.RUN_FAILED) == 2

    # 重启后可 resolve: the answer lands against the row alone.
    service = InterruptService(interrupts, RunRepo(db), events=h.bus)
    final = await service.resolve(U2, rec.id, response={"approved": True})
    assert final.status == "resolved" and final.response == {"approved": True}

    again = await fresh.reclaim_dangling()
    assert [r.run_id for r in again.runs] == [kept]
    assert again.kept == ()
    stamped = await require_row(RunRepo(db), U2, kept)
    assert (stamped.status, stamped.error_code) == ("failed", PROCESS_RESTARTED)


async def test_reclaim_reclaims_a_parked_child_and_cancels_its_wait(
    db: SqliteDatabase,
) -> None:
    """T10.3's half of invariant #4: a child's wait is not a kept wait.

    The row pair is the state a crash leaves behind when a subagent parks on an approval — the
    parent ``running`` (blocked inside its ``task`` call) and the child ``awaiting_input`` with a
    pending ask. Both are stamped, and the ask is *cancelled* rather than left pending: a
    ``pending`` row beside a terminal run is a card the badge counts, a dialog can answer, and no
    waiter will ever adopt, which is the permanently-awaiting state M4 named as worse than
    ``failed``. The parent's own re-dispatch (T8.2's rule for a ``self_bounded`` row) starts a
    fresh child; nothing revives this one.
    """
    h = Harness(db)
    parent = await h.make_run(principal=U1, status="running")
    child = await h.make_run(
        principal=U1, status="awaiting_input", parent_run_id=parent
    )
    interrupts = InterruptRepo(db)
    rec = await interrupts.create(
        U1, child, type="permission", prompt={"pattern": "bash(git *)"}, timeout_s=3600
    )

    fresh = RunManager(RunRepo(db), events=h.bus, interrupts=interrupts)
    report = await fresh.reclaim_dangling()

    assert {r.run_id for r in report.runs} == {parent, child}, [
        r.run_id for r in report.runs
    ]
    assert report.kept == (), (
        "a child's parked wait must not survive as a live question"
    )
    assert report.cancelled_interrupts == (rec.id,)
    row = await require_row(RunRepo(db), U1, child)
    assert (row.status, row.error_code) == ("failed", PROCESS_RESTARTED)
    wait = await interrupts.get(U1, rec.id)
    assert wait is not None and wait.status == "cancelled"
    assert wait.response is None and wait.resolver_user_id is None
    # Idempotent: a second boot finds no open wait to cancel and no active row to stamp.
    again = await fresh.reclaim_dangling()
    assert again.cancelled_interrupts == ()
    assert [r.run_id for r in again.runs] == []


async def test_reclaim_expires_overdue_interrupts_before_sweeping(
    db: SqliteDatabase,
) -> None:
    """The bound on the kept side: a wait whose deadline passed while the
    process was dead is expired first, and its run — now an
    ``awaiting_input`` without a pending ask — falls into the ordinary
    reclaim in the same breath. The expired interrupt itself gets no event:
    a process that just restarted has no live audience, and the run's
    ``run.failed`` already tells the story (reconnecting clients re-read
    ``GET /interrupts``)."""
    h = Harness(db)
    run_id = await h.make_run(principal=U1, status="awaiting_input")
    interrupts = InterruptRepo(db)
    with use_clock(FakeClock(start=datetime(2020, 1, 1, tzinfo=UTC))):
        rec = await interrupts.create(
            U1, run_id, type="question", prompt={}, timeout_s=60
        )

    fresh = RunManager(RunRepo(db), events=h.bus, interrupts=interrupts)
    report = await fresh.reclaim_dangling()

    assert report.expired_interrupts == (rec.id,)
    assert [r.run_id for r in report.runs] == [run_id]
    assert report.kept == ()
    row = await interrupts.get(U1, rec.id)
    assert row is not None and row.status == "expired" and row.response is None
    assert h.bus.types() == [EventType.RUN_FAILED, EventType.ERROR]


async def test_reclaim_without_the_sweeper_still_keeps_by_sql(
    db: SqliteDatabase,
) -> None:
    """The narrowing lives in the reclaim SQL, the sweeper in the optional
    repo: a manager built without one keeps a ``awaiting_input`` row that owns
    a pending interrupt — even an overdue one, since nothing expired it. That
    is why production wires the repo into the manager (the boot seam is pinned
    in :mod:`tests.unit.test_main_app`): a harness omission here would strand
    a dead wait as kept forever, exactly the M4 failure the narrowing revived."""
    h = Harness(db)
    run_id = await h.make_run(principal=U1, status="awaiting_input")
    interrupts = InterruptRepo(db)
    with use_clock(FakeClock(start=datetime(2020, 1, 1, tzinfo=UTC))):
        await interrupts.create(U1, run_id, type="question", prompt={}, timeout_s=60)

    fresh = RunManager(RunRepo(db), events=h.bus)
    report = await fresh.reclaim_dangling()
    assert report.empty
    assert [r.run_id for r in report.kept] == [run_id]
    assert report.expired_interrupts == ()
    row = await interrupts.get(U1, await _only_pending_id(interrupts, run_id))
    assert row is not None and row.status == "pending"  # sweeper-less: nothing aged


async def _only_pending_id(interrupts: InterruptRepo, run_id: str) -> str:
    rows = await interrupts.list(U1, status="pending")
    assert [r.run_id for r in rows] == [run_id]
    return rows[0].id


async def test_reclaim_active_is_a_compared_and_set_sweep(db: SqliteDatabase) -> None:
    """The repository half: the UPDATE re-checks the active set, so a row that
    reached a terminal state concurrently is neither rewritten nor returned."""
    h = Harness(db)
    live = await h.make_run(status="running")
    stale = await Harness(db).make_run(principal=U2, status="awaiting_input")

    runs = RunRepo(db)
    await runs.set_status(U1, live, "cancelled")
    reclaimed, kept = await runs.reclaim_active(error_code=PROCESS_RESTARTED)
    assert kept == []
    assert [row.id for row in reclaimed] == [stale]

    kept = await require_row(runs, U1, live)
    assert (kept.status, kept.error_code) == ("cancelled", None)
    row = await require_row(runs, U2, stale)
    assert (row.status, row.error_code) == ("failed", PROCESS_RESTARTED)


# ---------------------------------------------------------------------------
# seams and small guards
# ---------------------------------------------------------------------------


async def test_wait_does_not_cancel_the_run_it_is_waiting_on(
    db: SqliteDatabase,
) -> None:
    """§7's "断开 ≠ 取消" binds an in-process reader too: giving up on a run must
    not end it — the reason ``wait`` uses ``asyncio.wait`` and not ``gather``."""
    h = Harness(db, [stalled()])
    await h.make_run()
    handle = await h.manager.start(h.spec())
    await wait_until(lambda: len(h.model.requests) == 1, why="the stalled stream")

    with pytest.raises(TimeoutError):
        await handle.wait(timeout=0.02)
    assert handle.live
    assert (await h.run_row()).status == "running"
    assert len(h.model.requests) == 1

    await h.manager.cancel(U1, handle.run_id)
    assert (await handle.wait()).status is RunOutcome.CANCELLED


async def test_wait_before_scheduling_is_an_error_not_a_hang(
    db: SqliteDatabase,
) -> None:
    h = Harness(db, ["fine"])
    await h.make_run()
    unscheduled = RunHandle(h.identity(), CancelToken())
    with pytest.raises(RuntimeError, match="never scheduled"):
        await unscheduled.wait()
    # Flagging an unscheduled run is not an interruption, but it *is* requested.
    assert unscheduled.request_cancel() is False
    assert unscheduled.token.requested is True


async def test_refusing_to_invent_a_record_when_the_sweep_is_pending(
    db: SqliteDatabase,
) -> None:
    """A task that ended without supervision has no record *yet*, so ``wait``
    refuses to guess a status — and the sweep the done-callback scheduled is what
    produces the real one."""
    h = Harness(db, ["fine"])
    await h.make_run()
    handle = await h.manager.start(h.spec())
    task = handle.task
    assert task is not None
    task.cancel()  # same synchronous step: supervision never runs

    with pytest.raises(RuntimeError, match="without a terminal record"):
        await handle.wait()
    # Deliberately no assertion about the row *here*: the orphan sweep the done-callback
    # scheduled is already free to land its write during any await, so "still pending"
    # was never a fact of this design — only a scheduling accident that held while the
    # suite was small. What the test owns is the pair below: ``wait`` refused to guess,
    # and the sweep is what produced the real record.
    assert handle.report is None or handle.report.status is RunOutcome.CANCELLED

    report = await h.manager.drain(grace_s=0.02)
    assert report.unrecorded == ()
    assert handle.report is not None
    assert handle.report.status is RunOutcome.CANCELLED
    assert (await h.run_row()).status == "cancelled"


async def test_cancel_token_is_a_cancel_check(db: SqliteDatabase) -> None:
    """The token must satisfy the seam the loop declares (:class:`CancelCheck`),
    or the composition in ``start`` is decoration."""
    token = CancelToken()
    assert await token() is False
    token.fire()
    token.fire()
    assert await token() is True and token.requested is True


async def test_supplied_cancel_probe_is_composed_not_replaced(
    db: SqliteDatabase,
) -> None:
    """A caller-provided probe (T8's interrupt wait, a test script) stays in the
    chain: the token is an *extra* reason to stop, never the only one."""
    seen: list[int] = []

    async def probe() -> bool:
        seen.append(1)
        return False

    h = Harness(db, ["fine"], cancel=probe)
    await h.make_run()
    handle = await h.manager.start(h.spec())
    report = await handle.wait()

    assert report.status is RunOutcome.COMPLETED
    assert seen, "the caller's probe was dropped"


async def test_report_status_is_the_row_not_the_belief(db: SqliteDatabase) -> None:
    """``RunReport.status`` is what the row says, not what the reporter believed;
    the loop's own result is carried alongside for exactly that comparison."""
    h = Harness(db, ["fine"])
    await h.make_run()
    liar = Liar(h.runs)
    h.manager = RunManager(liar, events=h.bus)

    handle = await h.manager.start(h.spec(runs=liar))
    report = await handle.wait()

    result: LoopResult | None = report.result
    assert result is not None and result.status is RunOutcome.COMPLETED
    # The row won — it was written first, by the loop — and the supervisor saw
    # the disagreement without trying to fix it.
    assert report.status is RunOutcome.FAILED
    assert report.terminal_by is TerminalBy.LOOP
    assert (await h.run_row()).status == "failed"
    assert h.bus.calls == []


def test_readout_outside_the_terminal_vocabulary_is_not_a_crash() -> None:
    """The totality guard: reading the row is the supervisor's last move, and a
    raise there would replace a recorded run with a failed *supervisor*."""
    assert _as_outcome("completed") is RunOutcome.COMPLETED
    assert _as_outcome("running") is None
    assert _as_outcome("nonsense") is None


def test_reclaim_is_unreachable_from_the_http_surface() -> None:
    """§8.2's 防呆 is about reachability, so it is checked as such: the repo
    writes with no principal predicate — the run sweep and T8.1's interrupt
    sweeper — may be called by the supervisor and by boot, and by nothing a
    session can reach. A router that grew a "reclaim" endpoint would make
    every user's runs somebody else's to stamp, and one that grew an
    "expire-overdue" endpoint would let any account pre-answer waits it does
    not own (a timeout is a status, and status is authority).

    The skipped paths are the definers/callers of the sweeps themselves — and
    the skip is path-precise on purpose: a future ``app/api/interrupts.py``
    shares its *name* with the repo and the hitl module, and a filename-based
    exemption would hide exactly the router this guard fears. The scan is
    deliberately textual, not an import graph — the failure it defends against
    (a new route file that *happens* to name a sweep method) is a source-level
    act.

    It matches the **call shape** (``name(``) rather than the bare identifier, for the reason
    T10.3 found: the milestone that documents "a parked subagent is reclaimed with its
    subtree" has to *name the sweep* in prose in three other modules, and a guard that fails
    on documentation turns the next honest docstring into a puzzle. What it still catches is a
    call, which is the act that would matter.
    """
    root = Path(__file__).resolve().parents[2]
    skipped = {"db/runs.py", "db/interrupts.py", "agent/runner.py"}
    offenders: list[str] = []
    for path in sorted((root / "app").rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        if str(path.relative_to(root / "app")).replace("\\", "/") in skipped:
            continue
        text = path.read_text(encoding="utf-8")
        # ``cancel_pending_for_runs`` joined the list in T10.3: it is the third principal-less
        # write in this schema, and it settles a human's approval, so a caller outside the
        # boot sweep would be a way to withdraw somebody's pending question.
        for sweep in ("reclaim_active(", "expire_overdue(", "cancel_pending_for_runs("):
            if sweep in text:
                offenders.append(f"{path.relative_to(root)}: {sweep[:-1]}")
        if path.parent.name == "api" and "reclaim_dangling(" in text:
            offenders.append(f"{path.relative_to(root)}: reclaim_dangling")
    assert offenders == []


def test_vocabulary_is_the_repos() -> None:
    """No fourth terminal state and no active state in a terminal report: the
    supervisor speaks with :mod:`app.db.runs`' sets, which the migration guard
    pins against the DDL."""
    assert {member.value for member in RunOutcome} == set(RUN_TERMINAL)
    assert RUN_ACTIVE == {"pending", "running", "awaiting_input"}
    assert not set(RUN_ACTIVE) & set(RUN_TERMINAL)
