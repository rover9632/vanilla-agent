"""Tests for app.agent.sse (docs/plan.md T5.1).

Everything runs on a real SQLite database with the real loop and the real
supervisor: no FastAPI, no network, no monkeypatching of the ordering being
tested. Organised by the acceptance column, then the invariants underneath it:

* **断线→重连→无缺失（对比** ``event_log``**)** —
  :func:`test_a_disconnect_mid_answer_replays_every_row_exactly_once` parks the loop
  inside a turn, drops the reader, reconnects from the last delivered cursor, and
  compares the union against the log;
  :func:`test_the_live_path_and_the_replay_path_agree_event_for_event` is the same
  claim from the other side (live ⊆ durable, and here: equal).
* **supervisor-only 终态在重放与 live 两路上都能闭合气泡** —
  :func:`test_a_reclaimed_run_closes_its_bubble_on_both_paths` (the boot sweep, the
  case T4.5 could not see into) and
  :func:`test_a_terminal_event_with_an_unclosed_bubble_folds_to_aborted_on_both_paths`
  (a crash stamped after ``message.started``). The *closing* is the reducer's rule
  (§4's handoff), so ``fold_bubbles`` below is its executable statement — the spec
  T5.4's :file:`lib/reduce.ts` implements, applied here to both delivery paths.
* **不阻塞 run** — :func:`test_a_reader_that_never_reads_cannot_stop_a_run`, plus the
  structural reason (:class:`Subscription` holds no queue).

The rest is what those three do not reach: the write-side ordering that makes them
true (deltas batch, boundaries flush, a hub-routed terminal lands *after* the run's
own buffered deltas), §8.6's redaction as the single point that covers row and wire
together, ``Last-Event-ID``/visibility/thread scoping, the frame encoding, the
heartbeat being a comment rather than a fact, and the two protocol seams T4.5 left.
"""

from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import AsyncIterator, Iterable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from app.agent.context import ContextBuilder
from app.agent.events import Event, EventType
from app.agent.loop import EventSink, LoopDeps
from app.agent.model import ModelMessage, ModelTool, ScriptedModelClient, ScriptedTurn
from app.agent.runner import RunEventBus, RunManager, RunSpec, RunTarget
from app.agent.sse import (
    ALL_VISIBILITY,
    DELTA_EVENTS,
    PING_FRAME,
    SSE_HEADERS,
    STREAM_END_EVENTS,
    TERMINAL_EVENTS,
    UI_VISIBILITY,
    EventHub,
    RunRecorder,
    Subscription,
    encode_comment,
    encode_event,
    encode_retry,
    redact_payload,
    to_event,
)
from app.config.schema import (
    HookConfig,
    MCPConfig,
    PermissionsConfig,
    PluginsConfig,
    Settings,
    ToolConfig,
)
from app.config.snapshot import ConfigSnapshot
from app.core.clock import FakeClock
from app.core.principal import Principal
from app.db.event_log import BatchPolicy, EventInput, EventLogRepo, EventRef
from app.db.messages import MessageRepo, PartInput
from app.db.migrate import migrate_database
from app.db.runs import RunRepo
from app.db.sqlite import SqliteDatabase, SqliteUsageError, open_connection
from app.db.threads import ThreadRepo
from app.db.usage import UsageRepo

U1 = Principal("u1")
U2 = Principal("u2")
TS = "2026-01-01T00:00:00+00:00"
#: A secret-shaped string that must not survive to the row *or* the wire (§8.6).
SECRET = "sk-abcdefghijklmnopqrstuvwxyz012345"
LEAKY = "BEARER-TOKEN-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"

#: Deltas become durable every 2 events and never by age: batch behaviour stays a
#: test's choice instead of a race against a wall clock (:meth:`Harness.__init__`).
SNAPPY = BatchPolicy(max_events=2, max_age_s=1000.0)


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


def make_snapshot(*, model: str = "m", max_turns: int = 5, version: int = 1) -> Any:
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


class Harness:
    """A hub, real repos, and the supervisor wired to the hub (T5.1's seam).

    ``RunManager(events=hub)`` is how :mod:`app.main` wires it now, so every test
    here exercises the same publish path production uses — including the ordering
    rule that a supervisor terminal event routes through the run's recorder.
    """

    def __init__(
        self,
        database: SqliteDatabase,
        scripts: Sequence[Any] = (),
        *,
        policy: BatchPolicy = SNAPPY,
        wire_runs: bool = True,
    ) -> None:
        self.db = database
        self.clock = FakeClock()
        self.snap = make_snapshot()
        self.context = ContextBuilder(
            self.snap,
            tools=[ModelTool("bash", "Run a command.", {"type": "object"})],
            clock=self.clock,
        )
        self.model = ScriptedModelClient(scripts)
        self.events = EventLogRepo(database)
        self.runs = RunRepo(database)
        self.threads = ThreadRepo(database)
        self.messages = MessageRepo(database)
        self.usage = UsageRepo(database)
        self.hub = EventHub(
            self.events,
            runs=self.runs if wire_runs else None,
            policy=policy,
            clock=self.clock,
        )
        self.manager = RunManager(self.runs, events=self.hub)
        self.thread_id = ""
        self.run_id = ""

    async def make_run(
        self, *, principal: Principal = U1, model: str | None = None
    ) -> str:
        """Plant the rows T5.2's endpoint would have created. ``model`` overrides
        what the run row claims, which is how a caller wires a lie."""
        model = model or self.context.params.model
        thread = await self.threads.create(
            principal, model=model, permission_mode="default"
        )
        run = await self.runs.create(
            principal,
            thread.id,
            model=model,
            max_turns=self.context.params.max_turns,
            config_version=self.snap.version,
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

    def recorder(
        self, run_id: str | None = None, *, principal: Principal = U1
    ) -> RunRecorder:
        assert self.thread_id, "no run planted"
        return self.hub.recorder(
            principal, thread_id=self.thread_id, run_id=run_id or self.run_id
        )

    # `EventSink` on these signatures is the conformance check: pyright proves both
    # RunRecorder and Gate satisfy the protocol here, exactly as T5.2's route will
    # hand it to `LoopDeps.events`.
    def spec(
        self, run_id: str | None = None, *, events: EventSink | None = None
    ) -> RunSpec:
        assert self.thread_id, "no run planted"
        return RunSpec(
            identity=RunTarget(
                principal=U1, thread_id=self.thread_id, run_id=run_id or self.run_id
            ),
            deps=LoopDeps(
                runs=self.runs,
                messages=self.messages,
                usage=self.usage,
                context=self.context,
                model=self.model,
                # `pyright` is the guard that RunRecorder satisfies EventSink: this
                # is the assignment T5.2's route will make, typed.
                events=events if events is not None else self.recorder(run_id),
                clock=self.clock,
            ),
            history=[ModelMessage.user("do the thing")],
        )

    async def start(self, *, events: EventSink | None = None) -> Any:
        if not self.run_id:
            await self.make_run()
        return await self.manager.start(self.spec(events=events))

    async def stored(
        self, *, principal: Principal = U1, visibility: str | None = UI_VISIBILITY
    ) -> list[Any]:
        return await self.events.replay(
            principal, self.thread_id, visibility=visibility
        )

    async def log_types(
        self, *, run_id: str | None = None, visibility: str | None = UI_VISIBILITY
    ) -> list[str]:
        return [
            row.event_type
            for row in await self.stored(visibility=visibility)
            if run_id is None or row.run_id == run_id
        ]


class Gate:
    """Wraps a recorder and parks the *loop* inside one emit until released.

    The deterministic way to stand in the middle of a run: the park happens after
    everything up to that event has been ordered by the recorder, and before the
    event itself is written, so a test can disconnect a reader and compare cursors
    without racing a provider.
    """

    def __init__(self, inner: Any, *, on: EventType) -> None:
        self.inner = inner
        self.on = on
        self.entered = asyncio.Event()
        self._gate = asyncio.Event()
        self._armed = True
        self.seen: list[EventType] = []

    async def emit(
        self,
        event_type: EventType,
        payload: Any,
        *,
        visibility: str = UI_VISIBILITY,
    ) -> None:
        self.seen.append(event_type)
        if event_type is self.on and self._armed:
            self._armed = False
            self.entered.set()
            await self._gate.wait()
        await self.inner.emit(event_type, payload, visibility=visibility)

    def release(self) -> None:
        self._gate.set()


class Reader:
    """A live consumer of one stream, as a task. ``disconnect()`` is a dropped
    connection: the task is cancelled, which is what asyncio does to a generator
    when a client goes away, and the subscription must not survive it."""

    def __init__(
        self,
        hub: EventHub,
        principal: Principal,
        thread_id: str,
        *,
        frames: bool = False,
        **kwargs: Any,
    ) -> None:
        self.items: list[Any] = []
        self.frames: bool = frames
        self.error: BaseException | None = None
        self.finished = asyncio.Event()
        self._hub = hub
        self._kwargs = kwargs
        self._task = asyncio.create_task(
            self._consume(hub, principal, thread_id), name="sse-reader"
        )

    async def _consume(
        self, hub: EventHub, principal: Principal, thread_id: str
    ) -> None:
        source: AsyncIterator[Any] = (
            hub.stream(principal, thread_id, **self._kwargs)
            if self.frames
            else hub.events(principal, thread_id, **self._kwargs)
        )
        try:
            async for item in source:
                self.items.append(item)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - reported, not swallowed
            self.error = exc
        finally:
            self.finished.set()

    @property
    def events(self) -> list[Event]:
        return [item for item in self.items if isinstance(item, Event)]

    @property
    def last_cursor(self) -> int:
        return self.events[-1].cursor if self.events else 0

    async def until(self, count: int, *, timeout: float = 3.0) -> list[Any]:
        """Wait until *count* items have arrived (events and pings both count).

        A stream that ended on its own stops the wait early — the caller's own
        assertion decides whether what arrived was enough, which keeps "the hub
        closed the stream" from being reported as a timeout.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while len(self.items) < count and not self.finished.is_set():
            if loop.time() > deadline:
                raise AssertionError(
                    f"only {len(self.items)} of {count} item(s) arrived: {self.dump()}"
                )
            await asyncio.sleep(0.002)
        return self.items

    async def disconnect(self) -> int:
        """Drop the connection and report the last cursor the client saw.

        Two teardown shapes, and the test must not depend on which one it hit: if the
        task is parked *inside* the generator, the cancellation runs the generator's
        ``finally`` (and the subscription's release) inline; if it is parked in the
        test's own poll, the abandoned async generator is closed by asyncio's
        finaliser hook instead — scheduled, not inline. Hence the yield below.
        """
        cursor = self.last_cursor
        self._task.cancel()
        with suppress(asyncio.CancelledError):
            await self._task
        for _ in range(20):
            if self._hub.stats()["subscribers"] == 0:
                break
            await asyncio.sleep(0.002)
        return cursor

    async def finish(self, *, timeout: float = 3.0) -> list[Event]:
        """Await the stream's own end (the hub decided it, not the test)."""
        await asyncio.wait_for(self.finished.wait(), timeout=timeout)
        if self.error is not None:  # pragma: no cover - surfaces a real bug
            raise AssertionError(f"stream raised: {self.error!r}")
        return self.events

    def dump(self) -> str:  # pragma: no cover - assertion output only
        return " ".join(
            item.type.value if isinstance(item, Event) else str(item)
            for item in self.items
        )


async def subscribed(hub: EventHub, count: int, *, timeout: float = 3.0) -> None:
    """Wait until *count* readers have registered.

    A :class:`Reader` subscribes when its task first runs, not when it is
    constructed, so a test that means to exercise the **live** path has to make
    sure the registration exists before it writes the events — otherwise the read
    finds them already durable and the test passes while proving only the replay
    path. That is a silent weakening, which is why it is a named wait rather than
    a sleep.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while hub.stats()["subscribers"] < count:
        if loop.time() > deadline:
            raise AssertionError(f"{hub.stats()['subscribers']} of {count} registered")
        await asyncio.sleep(0.002)


# ---------------------------------------------------------------------------
# The reducer's rule, stated once so both paths can be held to it
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Bubble:
    """What one assistant turn looks like after folding its events."""

    text: str
    status: str  # "done" | "aborted"


def fold_bubbles(events: Iterable[Event]) -> list[Bubble]:
    """§4's rule, as the reducer applies it: **a terminal run event with no
    matching ``message.completed`` means the open bubble was aborted.**

    This function is deliberately a *test* artifact — the server does not close
    bubbles, because "was the answer complete?" is a reading of the stream, not a
    fact in it (the loop closes what it can see, and the supervisor must not guess
    what it cannot: see :mod:`app.agent.runner`). T5.4's
    :file:`web/lib/reduce.ts` is the production copy, and what is verified here is
    the precondition that makes the rule sound: the live path and the replay path
    fold to the same bubbles, including for a terminal state only the supervisor
    recorded.
    """
    bubbles: list[Bubble] = []
    open_text: str | None = None
    for event in events:
        if event.type is EventType.MESSAGE_STARTED:
            assert open_text is None, "two bubbles open at once (invariant #1 broken)"
            open_text = ""
        elif event.type is EventType.TEXT_DELTA and open_text is not None:
            open_text += str(event.payload.get("text", ""))
        elif event.type is EventType.MESSAGE_COMPLETED:
            status = "aborted" if event.payload.get("status") == "aborted" else "done"
            bubbles.append(Bubble(text=open_text or "", status=status))
            open_text = None
        elif event.type in TERMINAL_EVENTS and open_text is not None:
            # The rule: the terminal event arrived and no completion did.
            bubbles.append(Bubble(text=open_text, status="aborted"))
            open_text = None
    assert open_text is None, "a bubble is still open after the run ended"
    return bubbles


# ---------------------------------------------------------------------------
# 断线 → 重连 → 无缺失
# ---------------------------------------------------------------------------


async def test_a_disconnect_mid_answer_replays_every_row_exactly_once(
    db: SqliteDatabase,
) -> None:
    h = Harness(db, [ScriptedTurn.text("alpha", " beta", " gamma")])
    await h.make_run()
    rec = h.recorder()
    gate = Gate(rec, on=EventType.MESSAGE_COMPLETED)

    live = Reader(h.hub, U1, h.thread_id, run_id=h.run_id, heartbeat_s=0.05)
    await subscribed(h.hub, 1)
    handle = await h.start(events=gate)
    await gate.entered.wait()
    await live.until(2)

    # 断开: the client goes away mid-answer, and keeps its last cursor.
    cursor = await live.disconnect()
    assert cursor > 0
    assert h.hub.stats()["subscribers"] == 0  # the registration died with the reader

    gate.release()
    report = await handle.wait()
    assert report.ok

    # 重连 from Last-Event-ID: everything after the cursor, in cursor order.
    again = Reader(
        h.hub, U1, h.thread_id, run_id=h.run_id, after_cursor=cursor, heartbeat_s=0.05
    )
    replayed = await again.finish()

    delivered = live.events + replayed
    assert [e.cursor for e in delivered] == sorted(e.cursor for e in delivered)
    assert len({e.cursor for e in delivered}) == len(delivered), "a duplicated frame"
    # 无缺失: the union is exactly the log's ui rows for this run — no more, no less.
    stored = [row for row in await h.stored() if row.run_id == h.run_id]
    assert [e.cursor for e in delivered] == [row.cursor for row in stored]
    assert [e.type.value for e in delivered] == [row.event_type for row in stored]


async def test_the_live_path_and_the_replay_path_agree_event_for_event(
    db: SqliteDatabase,
) -> None:
    """One delivery loop, two moments — the property the reconnect test leans on."""
    h = Harness(db, ["hello there"])
    await h.make_run()
    live = Reader(h.hub, U1, h.thread_id, run_id=h.run_id, heartbeat_s=0.05)
    await subscribed(h.hub, 1)
    handle = await h.start()
    await handle.wait()
    events = await live.finish()

    stored = [
        # the same conversion the stream's own replay half applies
        to_event(row)
        for row in await h.stored()
        if row.run_id == h.run_id
    ]
    assert [e.cursor for e in events] == [e.cursor for e in stored]
    assert [(e.type, e.seq, e.payload) for e in events] == [
        (e.type, e.seq, e.payload) for e in stored
    ]


async def test_two_readers_on_one_thread_get_the_same_stream(
    db: SqliteDatabase,
) -> None:
    h = Harness(db, ["shared fan-out"])
    await h.make_run()
    a = Reader(h.hub, U1, h.thread_id, run_id=h.run_id, heartbeat_s=0.05)
    b = Reader(h.hub, U1, h.thread_id, run_id=h.run_id, heartbeat_s=0.05)
    await subscribed(h.hub, 2)
    handle = await h.start()
    await handle.wait()
    assert [e.cursor for e in await a.finish()] == [e.cursor for e in await b.finish()]
    assert a.events and a.events == b.events


async def test_a_reader_that_never_reads_cannot_stop_a_run(db: SqliteDatabase) -> None:
    """T5.1's 慢客户端 requirement, in its strongest form: nothing is buffered per
    reader, so there is no depth to reach and no write that can wait on one."""
    h = Harness(db, [ScriptedTurn.text(*("tok" * 30 + str(i) for i in range(40)))])
    await h.make_run()
    idle = h.hub.subscribe(h.thread_id)  # registered and then abandoned, unread
    assert idle.signalled is False

    handle = await h.start()
    report = await handle.wait()  # would hang if a writer could block on a reader
    assert report.ok

    # The lagging reader loses nothing: it reads from the log at its own pace.
    late = Reader(h.hub, U1, h.thread_id, run_id=h.run_id, heartbeat_s=0.05)
    events = await late.finish()
    stored = [row for row in await h.stored() if row.run_id == h.run_id]
    assert [e.cursor for e in events] == [row.cursor for row in stored]


async def test_disconnecting_a_reader_does_not_cancel_the_run(
    db: SqliteDatabase,
) -> None:
    """§7's 断开 ≠ 取消, at the layer that owns the connection: cancelling the
    generator tears down its subscription and touches nothing else."""
    h = Harness(db, ["keep going"])
    await h.make_run()
    live = Reader(h.hub, U1, h.thread_id, run_id=h.run_id, heartbeat_s=0.05)
    await subscribed(h.hub, 1)
    handle = await h.start()
    await live.until(1)
    await live.disconnect()
    report = await handle.wait()
    assert report.ok
    run = await h.runs.get(U1, h.run_id)
    assert run is not None and run.status == "completed"
    assert h.hub.stats()["subscribers"] == 0


# ---------------------------------------------------------------------------
# supervisor-only 终态：两条路都闭合气泡
# ---------------------------------------------------------------------------


async def test_a_reclaimed_run_closes_its_bubble_on_both_paths(
    db: SqliteDatabase,
) -> None:
    """The boot sweep's terminal event reaches a live subscriber *and* the replay,
    and the bubble the previous process left open folds to ``aborted`` either way.

    Written the way it dies: the row is ``running`` and its log ends at
    ``message.started`` with some text, which is all a SIGKILL leaves behind.
    """
    h = Harness(db)
    await h.make_run()
    await h.runs.set_status(U1, h.run_id, "running")
    rec = h.recorder()
    await rec.append(EventType.MESSAGE_STARTED, {"turn": 0, "model": "m"})
    await rec.append(EventType.TEXT_DELTA, {"text": "half an answer"})
    # A new process would have no recorder at all: close this one so the sweep's
    # publish takes the hub's direct-append path, the shape a boot reclaim has.
    await rec.aclose()
    assert h.hub.recorder_for(h.run_id) is None

    live = Reader(h.hub, U1, h.thread_id, run_id=h.run_id, heartbeat_s=0.05)
    await subscribed(h.hub, 1)
    report = await h.manager.reclaim_dangling()
    assert len(report) == 1 and report.event_failures == 0

    events = await live.finish()
    assert [e.type.value for e in events][-2:] == ["run.failed", "error"]
    stored = [to_event(row) for row in await h.stored() if row.run_id == h.run_id]
    assert (
        fold_bubbles(events)
        == fold_bubbles(stored)
        == [Bubble(text="half an answer", status="aborted")]
    )
    assert h.hub.stats()["recorded_runs"] == 0


async def test_a_terminal_event_with_an_unclosed_bubble_folds_to_aborted_on_both_paths(
    db: SqliteDatabase,
) -> None:
    """The crash shape: buffered deltas, then a terminal event the *supervisor*
    publishes. Ordering is this layer's job, and the fold's answer must not depend
    on which path delivered it."""
    h = Harness(db, policy=BatchPolicy(max_events=1000, max_age_s=1000.0))
    await h.make_run()
    rec = h.recorder()
    live = Reader(h.hub, U1, h.thread_id, run_id=h.run_id, heartbeat_s=0.05)
    await subscribed(h.hub, 1)

    await rec.append(EventType.MESSAGE_STARTED, {"turn": 0, "model": "m"})
    await rec.append(EventType.TEXT_DELTA, {"text": "stuck mid"})
    assert rec.pending == 1  # buffered: not durable, so not on the wire either
    assert live.items == []

    await h.hub.emit(
        principal=U1,
        run_id=h.run_id,
        thread_id=h.thread_id,
        event_type=EventType.RUN_FAILED,
        payload={"status": "failed", "turns": 0, "source": "supervisor"},
    )
    await h.hub.emit(
        principal=U1,
        run_id=h.run_id,
        thread_id=h.thread_id,
        event_type=EventType.ERROR,
        payload={"code": "internal_error", "message": "The run failed unexpectedly."},
    )

    events = await live.finish()
    assert [e.type.value for e in events] == [
        "message.started",
        "text.delta",
        "run.failed",
        "error",
    ], "the buffered delta stranded, or ordered after the terminal event"
    stored = [to_event(row) for row in await h.stored() if row.run_id == h.run_id]
    assert (
        fold_bubbles(events)
        == fold_bubbles(stored)
        == [Bubble(text="stuck mid", status="aborted")]
    )


async def test_a_supervisor_written_terminal_event_reaches_a_live_subscriber(
    db: SqliteDatabase,
) -> None:
    """RunManager on the hub: the loop raises a wiring bug before recording, and the
    client watching the thread sees the state the supervisor stamped."""
    h = Harness(db)
    h.snap = make_snapshot(model="other")
    h.context = ContextBuilder(
        h.snap,
        tools=[ModelTool("bash", "Run a command.", {"type": "object"})],
        clock=h.clock,
    )
    await h.make_run(model="m")  # the row claims "m", the snapshot resolves "other"
    live = Reader(h.hub, U1, h.thread_id, run_id=h.run_id, heartbeat_s=0.05)
    await subscribed(h.hub, 1)

    handle = await h.start()
    report = await handle.wait()
    assert report.status is not None and report.status.value == "failed"

    events = await live.finish()
    assert [e.type.value for e in events] == ["run.failed", "error"]
    assert events[0].payload["source"] == "supervisor"
    # T5.4's rule is trivially satisfied here: no message was ever opened.
    assert fold_bubbles(events) == []
    assert h.hub.stats() == {
        "threads": 0,
        "subscribers": 0,
        "recorded_runs": 0,
        "published_events": 2,
    }


# ---------------------------------------------------------------------------
# write side: batching, ordering, release
# ---------------------------------------------------------------------------


async def test_deltas_batch_and_boundaries_flush(db: SqliteDatabase) -> None:
    h = Harness(db, policy=BatchPolicy(max_events=100, max_age_s=1000.0))
    await h.make_run()
    rec = h.recorder()

    await rec.append(EventType.TEXT_DELTA, {"text": "a"})
    await rec.append(EventType.TEXT_DELTA, {"text": "b"})
    assert rec.pending == 2
    assert await h.log_types(run_id=h.run_id) == []

    await rec.append(EventType.MESSAGE_COMPLETED, {"message_id": "m1", "turn": 0})
    assert rec.pending == 0 and rec.written == 3
    assert await h.log_types(run_id=h.run_id) == [
        "text.delta",
        "text.delta",
        "message.completed",
    ]


async def test_the_batch_count_trigger_publishes_what_it_wrote(
    db: SqliteDatabase,
) -> None:
    """A count-triggered flush inside ``EventBatcher.append`` must still reach the
    wire: one durable row, one delivered frame, in order, no gaps."""
    h = Harness(db, policy=BatchPolicy(max_events=3, max_age_s=1000.0))
    await h.make_run()
    rec = h.recorder()
    live = Reader(h.hub, U1, h.thread_id, run_id=h.run_id, heartbeat_s=0.05)
    await subscribed(h.hub, 1)
    for i in range(10):
        await rec.append(EventType.TEXT_DELTA, {"text": str(i)})
    await rec.flush()
    await live.until(10)
    await live.disconnect()
    events = live.events
    assert [e.payload["text"] for e in events][:10] == [str(i) for i in range(10)]
    assert len({e.cursor for e in events}) == len(events)
    assert [e.seq for e in events] == list(range(1, len(events) + 1))


async def test_aclose_flushes_buffered_deltas_and_releases_the_run(
    db: SqliteDatabase,
) -> None:
    """T5.2's abandoned-run path: a recorder that stops existing must not be the
    reason a client's answer has a hole in it."""
    h = Harness(db, policy=BatchPolicy(max_events=100, max_age_s=1000.0))
    await h.make_run()
    rec = h.recorder()
    await rec.append(EventType.TEXT_DELTA, {"text": "orphan"})
    assert rec.pending == 1 and h.hub.stats()["recorded_runs"] == 1

    await rec.aclose()
    assert rec.pending == 0 and rec.released
    assert h.hub.stats()["recorded_runs"] == 0
    assert await h.log_types(run_id=h.run_id) == ["text.delta"]


async def test_one_recorder_per_run_and_a_mismatch_is_a_bug(db: SqliteDatabase) -> None:
    h = Harness(db)
    await h.make_run()
    assert h.hub.recorder(U1, thread_id=h.thread_id, run_id=h.run_id) is h.recorder()
    with pytest.raises(ValueError, match="another owner"):
        h.hub.recorder(U2, thread_id=h.thread_id, run_id=h.run_id)


async def test_a_run_row_reaches_the_log_whether_or_not_anyone_is_watching(
    db: SqliteDatabase,
) -> None:
    h = Harness(db, ["nobody is listening"])
    await h.make_run()
    handle = await h.start()
    await handle.wait()
    # No `usage` row: the script reports no UsageDelta, and the loop emits what
    # the provider gave it rather than inventing a ledger entry.
    assert await h.log_types(run_id=h.run_id) == [
        "run.started",
        "message.started",
        "text.delta",
        "message.completed",
        "run.finished",
    ]


# ---------------------------------------------------------------------------
# §8.6 redaction: one point that covers the row and the wire together
# ---------------------------------------------------------------------------


def test_redact_payload_walks_nested_containers() -> None:
    redacted = redact_payload(
        {
            "top": f"key {SECRET}",
            "nested": {"items": [f"Authorization: Bearer {LEAKY}", 7, None]},
            "raw": b"bytes are decoded, not base64'd",
            "when": datetime.fromisoformat(TS),
        }
    )
    assert SECRET not in str(redacted) and LEAKY not in str(redacted)
    assert redacted["nested"]["items"][1] == 7  # type: ignore[index]
    assert redacted["nested"]["items"][2] is None  # type: ignore[index]
    assert redacted["raw"] == "bytes are decoded, not base64'd"
    # A value JSON cannot represent is coerced rather than raising: the shape of
    # the payload is the caller's business, its secrecy is this function's.
    assert redacted["when"] == "2026-01-01 00:00:00+00:00"  # type: ignore[comparison-overlap]


async def test_a_secret_in_a_payload_never_reaches_the_row_or_the_wire(
    db: SqliteDatabase,
) -> None:
    h = Harness(db)
    await h.make_run()
    live = Reader(h.hub, U1, h.thread_id, run_id=h.run_id, heartbeat_s=0.05)
    await subscribed(h.hub, 1)
    rec = h.recorder()
    await rec.append(EventType.TEXT_DELTA, {"text": f"the key is {SECRET}"})
    await rec.flush()
    await live.until(1)
    events = live.events

    wire = "".join(encode_event(e) for e in events)
    assert SECRET not in wire and "[redacted:" in wire
    stored = await h.stored()
    assert SECRET not in json.dumps([row.payload for row in stored])


async def test_the_hub_bus_face_writes_rows_the_recorder_would_have_written(
    db: SqliteDatabase,
) -> None:
    """The two write faces produce one shape. The supervisor's payloads are already
    operator-safe, but "already safe" is a claim about today's producers, so the hub
    redacts on its own path too — and stamps ``ts`` from the same injected clock, since
    a row whose live frame and replayed frame disagree is the failure this module is
    built to make impossible. That is why the outside-addressed path goes through a
    one-event :class:`RunRecorder` rather than a second copy of the assembly."""
    h = Harness(db)
    await h.make_run()
    await h.hub.emit(
        principal=U1,
        run_id=h.run_id,
        thread_id=h.thread_id,
        event_type=EventType.ERROR,
        payload={"code": "internal_error", "message": f"upstream said {SECRET}"},
    )
    inside = await h.hub.append(
        principal=U1,
        run_id=h.run_id,
        thread_id=h.thread_id,
        event_type=EventType.USAGE,
        payload={"in_tok": 1, "note": f"bearer {LEAKY}"},
    )
    stored = await h.stored()
    assert len(stored) == 2 and inside is not None
    assert SECRET not in stored[0].payload["message"]  # type: ignore[index]
    assert LEAKY not in json.dumps(stored[1].payload)
    assert [row.seq for row in stored] == [1, 2]  # one seq series, whoever wrote it
    assert {row.ts for row in stored} == {h.clock.now().isoformat()}


# ---------------------------------------------------------------------------
# the read side: cursors, scope, visibility, end conditions
# ---------------------------------------------------------------------------


async def test_last_event_id_starts_after_the_cursor(db: SqliteDatabase) -> None:
    h = Harness(db, ["first answer"])
    await h.make_run()
    handle = await h.start()
    await handle.wait()
    stored = [row for row in await h.stored() if row.run_id == h.run_id]
    pivot = stored[2].cursor

    reader = Reader(
        h.hub, U1, h.thread_id, run_id=h.run_id, after_cursor=pivot, heartbeat_s=0.05
    )
    events = await reader.finish()
    assert [e.cursor for e in events] == [row.cursor for row in stored[3:]]


async def test_a_thread_only_stream_never_leaves_the_thread_or_the_owner(
    db: SqliteDatabase,
) -> None:
    h = Harness(db, ["mine"])
    await h.make_run()
    other_thread = await h.threads.create(U1, model="m", permission_mode="default")
    other_run = await h.runs.create(
        U1,
        other_thread.id,
        model="m",
        max_turns=3,
        config_version=h.snap.version,
    )
    await h.hub.emit(
        principal=U1,
        run_id=other_run.id,
        thread_id=other_thread.id,
        event_type=EventType.RUN_STARTED,
        payload={"model": "m"},
    )
    handle = await h.start()
    await handle.wait()

    mine = Reader(h.hub, U1, h.thread_id, heartbeat_s=0.05, end_at_terminal=False)
    await subscribed(h.hub, 1)
    await h.events.append(  # a row on the *other* thread, same owner
        U1,
        EventInput(
            run_id=other_run.id,
            thread_id=other_thread.id,
            event_type=EventType.USAGE.value,
            payload={"in_tok": 1},
            ts=TS,
        ),
    )
    h.hub.notify(other_thread.id, durable=1)
    await asyncio.sleep(0.05)
    await mine.disconnect()
    assert {e.thread_id for e in mine.events} == {h.thread_id}
    assert all(e.run_id != other_run.id for e in mine.events)

    # §8.2: another user's stream is empty, not an error and not an oracle.
    stranger = Reader(h.hub, U2, h.thread_id, heartbeat_s=0.05, end_at_terminal=False)
    await subscribed(h.hub, 1)
    await asyncio.sleep(0.05)
    await stranger.disconnect()
    assert stranger.items == [] and stranger.error is None


async def test_internal_events_are_a_different_stream(db: SqliteDatabase) -> None:
    """``run.status`` is the loop's internal visibility (§4's ``INTERNAL_EVENTS``):
    absent from the ui stream, present when the caller asks for everything."""
    h = Harness(db, ["visible"])
    await h.make_run()
    handle = await h.start()
    await handle.wait()

    ui = Reader(h.hub, U1, h.thread_id, run_id=h.run_id, heartbeat_s=0.05)
    assert "run.status" not in [e.type.value for e in await ui.finish()]

    everything = Reader(
        h.hub,
        U1,
        h.thread_id,
        run_id=h.run_id,
        visibility=ALL_VISIBILITY,
        heartbeat_s=0.05,
    )
    assert "run.status" in [e.type.value for e in await everything.finish()]


async def test_a_run_bound_stream_ends_after_its_last_frame(
    db: SqliteDatabase,
) -> None:
    """`run.finished` ends it; for a failure the §7 `error` signal comes *after* the
    terminal event, so ending at the terminal frame would cut the reason off."""
    h = Harness(db, ["done"])
    await h.make_run()
    handle = await h.start()
    await handle.wait()
    reader = Reader(h.hub, U1, h.thread_id, run_id=h.run_id, heartbeat_s=0.05)
    events = await reader.finish()  # returns on its own: no timeout, no cancel
    assert events[-1].type is EventType.RUN_FINISHED
    assert STREAM_END_EVENTS == frozenset({EventType.RUN_FINISHED})

    failed = Harness(db)
    await failed.make_run()
    await failed.hub.emit(
        principal=U1,
        run_id=failed.run_id,
        thread_id=failed.thread_id,
        event_type=EventType.RUN_CANCELLED,
        payload={"status": "cancelled", "turns": 0},
    )
    await failed.hub.emit(
        principal=U1,
        run_id=failed.run_id,
        thread_id=failed.thread_id,
        event_type=EventType.ERROR,
        payload={"code": "cancelled", "message": "The run was cancelled."},
    )
    late = Reader(failed.hub, U1, failed.thread_id, run_id=failed.run_id)
    types = [e.type.value for e in await late.finish()]
    assert types == ["run.cancelled", "error"]


async def test_a_stream_for_a_run_that_is_already_over_ends(db: SqliteDatabase) -> None:
    """The refreshed-page case: nothing will ever be written again for that run, so
    waiting would hold the connection until the browser gave up."""
    h = Harness(db, ["answered"])
    await h.make_run()
    handle = await h.start()
    await handle.wait()
    run = await h.runs.get(U1, h.run_id)
    assert run is not None and run.status == "completed"

    reader = Reader(
        h.hub, U1, h.thread_id, run_id=h.run_id, after_cursor=10**9, heartbeat_s=0.05
    )
    assert await reader.finish() == []  # ends by itself rather than timing out


async def test_an_unreadable_row_is_skipped_and_reported(
    db: SqliteDatabase, caplog: pytest.LogCaptureFixture
) -> None:
    """Forward compatibility without a crash: rows outlive the code that reads them."""
    h = Harness(db)
    await h.make_run()
    await h.events.append(
        U1,
        EventInput(
            run_id=h.run_id,
            thread_id=h.thread_id,
            event_type="some.future.event",
            payload={"x": 1},
            ts=TS,
        ),
    )
    await h.events.append(
        U1,
        EventInput(
            run_id=h.run_id,
            thread_id=h.thread_id,
            event_type=EventType.USAGE.value,
            payload={"in_tok": 3},
            ts=TS,
        ),
    )
    reader = Reader(h.hub, U1, h.thread_id, run_id=h.run_id, heartbeat_s=0.05)
    await reader.until(1)
    await reader.disconnect()
    assert [e.type for e in reader.events] == [EventType.USAGE]
    assert "skipped" in caplog.text


async def test_closing_the_hub_ends_live_streams(db: SqliteDatabase) -> None:
    h = Harness(db)
    await h.make_run()
    reader = Reader(
        h.hub, U1, h.thread_id, heartbeat_s=0.05, end_at_terminal=False
    )  # thread-wide: would otherwise wait forever
    await asyncio.sleep(0.02)
    assert reader.items == []
    await h.hub.close()
    await reader.finish()
    assert reader.items == [] and h.hub.closed
    assert h.hub.stats()["subscribers"] == 0
    # A late reader gets an already-expired subscription (its stream ends instead
    # of hanging on a hub that will never notify again), and a notify on a closed
    # hub wakes nobody.
    late = h.hub.subscribe(h.thread_id)
    assert not late.open and late.signalled
    assert h.hub.notify(h.thread_id, durable=1) == 0
    late.close()  # idempotent, and it must not resurrect the registry
    assert h.hub.stats()["threads"] == 0


async def test_two_runs_on_one_thread_restart_seq_and_share_one_cursor_line(
    db: SqliteDatabase,
) -> None:
    """§12's SSE risk row, held from the server side.

    ``cursor`` is the thread's single line (monotonic across runs, so one
    ``Last-Event-ID`` resumes correctly); ``seq`` restarts per run (so it orders a
    run's own history). A client that deduplicated on ``seq`` alone would drop the
    second run's first frame as a repeat — hence §7's ``(run_id, seq)`` key, and
    this test is why the pair is unique while ``seq`` alone is not.
    """
    h = Harness(db, ["first answer"])
    await h.make_run()
    first = h.run_id
    await (await h.start()).wait()

    h.model = ScriptedModelClient(["second answer"])
    second = await h.runs.create(
        U1,
        h.thread_id,
        model=h.context.params.model,
        max_turns=3,
        config_version=h.snap.version,
    )
    reader = Reader(h.hub, U1, h.thread_id, heartbeat_s=0.05, end_at_terminal=False)
    await subscribed(h.hub, 1)
    handle = await h.manager.start(
        RunSpec(
            identity=RunTarget(U1, h.thread_id, second.id),
            deps=LoopDeps(
                runs=h.runs,
                messages=h.messages,
                usage=h.usage,
                context=h.context,
                model=h.model,
                events=h.hub.recorder(U1, thread_id=h.thread_id, run_id=second.id),
                clock=h.clock,
            ),
            history=[ModelMessage.user("again")],
        )
    )
    await handle.wait()
    # A thread-wide stream has no end to wait for (`run_id=None`): the reader is
    # disconnected on purpose, which is also what a browser tab closing does.
    await asyncio.sleep(0.05)
    await reader.disconnect()
    events = reader.events

    assert [e.cursor for e in events] == sorted(e.cursor for e in events)
    assert len({e.cursor for e in events}) == len(events)
    assert len({(e.run_id, e.seq) for e in events}) == len(events)
    by_run: dict[str, list[int]] = {}
    for event in events:
        by_run.setdefault(event.run_id, []).append(event.seq)
    assert sorted(by_run) == sorted([first, second.id])
    # The ui view skips internal rows (`run.status`), so per-run seqs are ordered
    # and start at 1 but are not gapless here — gaplessness is the log's fact:
    for seqs in by_run.values():
        assert seqs == sorted(set(seqs)) and seqs[0] == 1

    whole = Reader(
        h.hub,
        U1,
        h.thread_id,
        visibility=ALL_VISIBILITY,
        heartbeat_s=0.05,
        end_at_terminal=False,
    )
    await asyncio.sleep(0.05)
    await whole.disconnect()
    every_run: dict[str, list[int]] = {}
    for event in whole.events:
        every_run.setdefault(event.run_id, []).append(event.seq)
    assert all(seqs == list(range(1, len(seqs) + 1)) for seqs in every_run.values()), (
        "seq must be gapless per run (invariant #2)"
    )

    # A reader bound to the *second* run walks the thread's whole log and filters
    # the first run's rows out — it does not stop at them, and it does not deliver
    # them: §7's `?run_id=` is a view, not a seek.
    bound = Reader(h.hub, U1, h.thread_id, run_id=second.id, heartbeat_s=0.05)
    late_events = await bound.finish()
    assert late_events and {e.run_id for e in late_events} == {second.id}
    assert late_events[-1].type is EventType.RUN_FINISHED


# —— three sequences a reviewer can find by reading, and only a test can prove ——


async def test_a_boundary_event_that_trips_the_count_trigger_still_wakes_readers(
    db: SqliteDatabase,
) -> None:
    """``EventBatcher.append`` can flush the whole buffer inside itself, and the
    boundary branch used to keep only the *second* return value: the rows went to the
    log, the wake-up did not, and a live client waited for its heartbeat to notice an
    answer that was already durable — the exact stall "boundaries flush" forbids.
    ``heartbeat_s`` is deliberately huge here so a passing test cannot be a re-poll."""
    h = Harness(db, policy=BatchPolicy(max_events=3, max_age_s=1000.0))
    await h.make_run()
    live = Reader(h.hub, U1, h.thread_id, run_id=h.run_id, heartbeat_s=60)
    await subscribed(h.hub, 1)
    rec = h.recorder()
    await rec.append(EventType.TEXT_DELTA, {"text": "a"})
    await rec.append(EventType.TEXT_DELTA, {"text": "b"})
    await rec.append(EventType.MESSAGE_COMPLETED, {"message_id": "m1", "turn": 0})

    await live.until(3)  # without the wake-up this times out
    assert [e.type.value for e in live.events] == [
        "text.delta",
        "text.delta",
        "message.completed",
    ]
    assert rec.written == 3 and h.hub.stats()["published_events"] == 3


async def test_close_flushes_what_a_recorder_still_holds(db: SqliteDatabase) -> None:
    """Shutdown is the last moment the DB is guaranteed reachable. A paragraph left in
    a recorder's buffer when the hub is closed is a paragraph no reconnect will ever
    replay — and today's lifespan does not drain runs first (that policy is T13.5)."""
    h = Harness(db, policy=BatchPolicy(max_events=100, max_age_s=1000.0))
    await h.make_run()
    rec = h.recorder()
    await rec.append(EventType.TEXT_DELTA, {"text": "last paragraph"})
    assert rec.pending == 1

    await h.hub.close()
    assert rec.pending == 0 and rec.written == 1
    assert await h.log_types(run_id=h.run_id) == ["text.delta"]


async def test_a_stream_opened_inside_the_terminal_window_still_gets_its_frames(
    db: SqliteDatabase,
) -> None:
    """The row goes terminal *before* the terminal frames exist — both writers do that
    on purpose (:func:`app.agent.loop.run_turns` promises a client that re-reads
    ``GET /runs/{id}`` after the frame finds a consistent row). So a row alone is not
    evidence that a run is over: the recorder registry is what says whether a writer is
    still in flight, and without it a connection opened in that window would close
    having delivered no ``run.*`` and no ``error`` at all.
    """
    h = Harness(db)
    await h.make_run()
    h.recorder()  # registers this run's writer: the frames have not been written yet
    await h.runs.set_status(U1, h.run_id, "cancelled")

    live = Reader(h.hub, U1, h.thread_id, run_id=h.run_id, heartbeat_s=0.02)
    await subscribed(h.hub, 1)
    await asyncio.sleep(0.1)  # several caught-up rounds, each of which could end it
    assert live.items == [], "the stream ended on the row alone"
    assert not live.finished.is_set(), "the reader was released with no terminal frame"

    for event_type, payload in (
        (EventType.RUN_CANCELLED, {"status": "cancelled", "turns": 0}),
        (EventType.ERROR, {"code": "cancelled", "message": "The run was cancelled."}),
    ):
        await h.hub.emit(
            principal=U1,
            run_id=h.run_id,
            thread_id=h.thread_id,
            event_type=event_type,
            payload=payload,
        )
    events = await live.finish()
    assert [e.type.value for e in events] == ["run.cancelled", "error"]
    assert fold_bubbles(events) == []  # nothing was ever opened, so nothing hangs


# ---------------------------------------------------------------------------
# encoding, heartbeat, and the seams T4.5 left
# ---------------------------------------------------------------------------


async def test_a_run_streams_frames_a_client_can_parse_without_the_python_model(
    db: SqliteDatabase,
) -> None:
    h = Harness(db, ["framed"])
    await h.make_run()
    handle = await h.start()
    await handle.wait()
    reader = Reader(
        h.hub, U1, h.thread_id, run_id=h.run_id, frames=True, heartbeat_s=0.05
    )
    await reader.finished.wait()
    frames: list[str] = reader.items
    assert frames[0] == "retry: 3000\n\n"
    assert frames[-1].endswith("\n\n")
    for frame in frames[1:]:
        lines = frame.rstrip("\n").split("\n")
        assert lines[0].startswith("id: ") and lines[0][4:].isdigit()
        assert lines[1].startswith("event: ")
        assert all(line.startswith("data: ") for line in lines[2:])
    body = json.loads(frames[1].split("data: ", 1)[1].strip())
    assert set(body) == {
        "v",
        "seq",
        "cursor",
        "ts",
        "thread_id",
        "run_id",
        "source_run_id",
        "type",
        "payload",
    }
    assert body["source_run_id"] is None and body["v"] == 1
    # `no-transform` is what stops an intermediary from gzip-compressing the stream:
    # browsers always offer Accept-Encoding, compression buffers, and a buffered SSE
    # body delivers the whole run at once. Losing it is a silent frontend regression,
    # so the exact header set is pinned here rather than left to review.
    assert SSE_HEADERS == {
        "Cache-Control": "no-cache, no-transform",
        "X-Accel-Buffering": "no",
    }


def test_the_encoder_frames_are_their_own_boundaries() -> None:
    event = Event(
        seq=1,
        cursor=42,
        ts=datetime.fromisoformat(TS),
        thread_id="t" * 8,
        run_id="r" * 8,
        type=EventType.TEXT_DELTA,
        payload={"text": "line one\nline two"},
    )
    frame = encode_event(event)
    assert frame.startswith("id: 42\nevent: text.delta\ndata: ")
    assert frame.endswith("\n\n")
    # A raw newline in a payload must not be able to forge a frame boundary.
    assert frame.count("\n\n") == 1
    assert [line for line in frame.split("\n") if line][2].startswith("data: {")

    assert encode_comment("still  here\nnewline") == ": still here newline\n\n"
    assert encode_comment("") == PING_FRAME
    assert encode_retry(0) == "retry: 0\n\n"
    with pytest.raises(ValueError, match="retry delay"):
        encode_retry(-1)


async def test_the_heartbeat_is_a_comment_with_no_cursor(db: SqliteDatabase) -> None:
    """§7's ``15s : ping``: a keep-alive is not a fact, so it gets no id and no row."""
    h = Harness(db)
    await h.make_run()
    reader = Reader(h.hub, U1, h.thread_id, frames=True, heartbeat_s=0.02)
    await reader.until(2)
    await reader.disconnect()
    assert reader.items[0] == "retry: 3000\n\n"
    assert PING_FRAME in reader.items
    assert all("id:" not in f for f in reader.items if f == PING_FRAME)
    stored = await h.stored()
    assert stored == []  # nothing about a ping was ever durable


async def test_close_survives_a_database_that_stopped_taking_writes(
    db: SqliteDatabase, caplog: pytest.LogCaptureFixture
) -> None:
    """Shutdown against a dying DB: the flush is best-effort, so the hub ends the
    streams and logs the loss instead of hanging the process that is trying to exit."""
    h = Harness(db, policy=BatchPolicy(max_events=100, max_age_s=1000.0))
    await h.make_run()
    rec = h.recorder()
    await rec.append(EventType.TEXT_DELTA, {"text": "lost with the process"})
    assert rec.pending == 1

    async def boom(*args: Any, **kwargs: Any) -> tuple[EventRef, ...]:
        raise SqliteUsageError("write on a closed database")

    h.events.append_batched = boom  # type: ignore[method-assign]
    await h.hub.close()
    # The buffer was already swapped out by the batcher, so the row is gone either way:
    # what the test pins is that teardown completed and said so.
    assert rec.pending == 0 and h.hub.closed
    assert h.hub.stats()["recorded_runs"] == 0
    assert "could not be flushed" in caplog.text


async def test_misuse_is_refused_at_the_door(db: SqliteDatabase) -> None:
    """Constructor and stream guards, because each of them turns a wiring bug into a
    hang or an unbounded read if it is left to fail later."""
    h = Harness(db)
    await h.make_run()
    with pytest.raises(ValueError, match="run id and a thread id"):
        RunRecorder(h.hub, U1, thread_id="", run_id=h.run_id)
    with pytest.raises(ValueError, match="heartbeat_s"):
        async for _ in h.hub.events(U1, h.thread_id, heartbeat_s=0):
            pass
    with pytest.raises(ValueError, match="limit"):
        async for _ in h.hub.events(U1, h.thread_id, limit=0):
            pass
    # And before the frame layer puts anything on the wire: a route holding a
    # misconfigured interval must fail as a programming error, not as a 200 response
    # carrying one ``retry:`` frame and then going quiet (which a client reads as a
    # disconnect worth retrying, forever).
    frames = h.hub.stream(U1, h.thread_id, heartbeat_s=0)
    with pytest.raises(ValueError, match="heartbeat_s"):
        await frames.__anext__()


async def test_a_page_smaller_than_the_log_still_delivers_everything(
    db: SqliteDatabase,
) -> None:
    """``limit`` bounds a read, never delivery: a full page means "read again", which
    is also the path that keeps a long answer from being silently truncated."""
    h = Harness(db, [ScriptedTurn.text("a", "b", "c", "d", "e", "f")])
    await h.make_run()
    handle = await h.start()
    await handle.wait()
    stored = [row for row in await h.stored() if row.run_id == h.run_id]
    assert len(stored) > 3

    reader = Reader(h.hub, U1, h.thread_id, run_id=h.run_id, limit=1, heartbeat_s=0.05)
    events = await reader.finish()
    assert [e.cursor for e in events] == [row.cursor for row in stored]


def test_the_hub_and_the_recorder_are_the_two_seams_t4_5_left() -> None:
    """Structural conformance, spelled the way the callers use it.

    ``RunEventBus`` is what :class:`app.agent.runner.RunManager` publishes through
    (T4.5's handoff ①: replace the durable-only bus, touch nothing else);
    :class:`app.agent.loop.EventSink` is what the loop awaits per event. Parameter
    names *and* defaults are part of both protocols — the loop calls ``emit`` with
    keyword arguments, so a rename would break at the call site rather than here.
    """

    def params(fn: Any) -> dict[str, Any]:
        signature = inspect.signature(fn)
        return {
            name: (parameter.default, parameter.kind)
            for name, parameter in signature.parameters.items()
            if name != "self"
        }

    assert params(EventHub.emit) == params(RunEventBus.emit)
    assert params(RunRecorder.emit) == params(EventSink.emit)
    bus: RunEventBus = EventHub.__new__(EventHub)  # pyright's job at import time
    sink: EventSink = RunRecorder.__new__(RunRecorder)
    assert bus is not None and sink is not None


def test_defaults_are_the_plan_numbers() -> None:
    assert DELTA_EVENTS == {
        EventType.TEXT_DELTA,
        EventType.THINKING_DELTA,
        EventType.TOOL_ARGS_DELTA,
    }
    assert TERMINAL_EVENTS == {
        EventType.RUN_FINISHED,
        EventType.RUN_FAILED,
        EventType.RUN_CANCELLED,
    }
    assert UI_VISIBILITY == "ui"


async def test_the_subscription_api_cannot_block_a_writer(db: SqliteDatabase) -> None:
    """A guard on the mechanism the no-drop design rests on: signalling is
    synchronous, bounded work, and a closed subscription ignores it."""
    h = Harness(db)
    await h.make_run()
    sub = h.hub.subscribe(h.thread_id)
    assert isinstance(sub, Subscription) and sub.open
    for _ in range(10_000):
        h.hub.notify(h.thread_id)  # no await, no depth, no loss
    assert sub.signalled
    sub.close()
    assert not sub.open and h.hub.stats()["threads"] == 0
    h.hub.notify(h.thread_id)  # must not resurrect or raise
    assert h.hub.stats()["subscribers"] == 0


# ---------------------------------------------------------------------------
# T10.3 — a delegated run on its parent's stream
# ---------------------------------------------------------------------------


async def _child(h: Harness, parent_id: str, *, of: str | None = None) -> str:
    """One subagent row, as :mod:`app.agent.spawn` creates it (thread shared, parent named)."""
    run = await h.runs.create(
        U1,
        h.thread_id,
        model=h.context.params.model,
        max_turns=3,
        config_version=h.snap.version,
        parent_run_id=parent_id if of is None else of,
        agent_name="reader",
    )
    return run.id


def _delegated(h: Harness, child_id: str, parent_id: str) -> RunRecorder:
    """The child's recorder, stamped with the join key the spawn path sets (T10.3)."""
    return h.hub.recorder(
        U1, thread_id=h.thread_id, run_id=child_id, source_run_id=parent_id
    )


async def test_a_bound_stream_carries_the_run_it_delegated(
    db: SqliteDatabase,
) -> None:
    """§3 invariant #1's read side: 子事件带 ``source_run_id`` 汇入父流.

    The rows were always there under the child's own ``run_id`` — what T10.3 changed is that a
    stream bound to the parent is allowed to show them. Ordered by the global cursor, one copy
    each, and each still the child's own ``seq`` series: the fold dedupes on
    ``(run_id, seq)``, so a parent's seq 3 and a child's seq 3 are two facts, not a duplicate.
    """
    h = Harness(db)
    parent = await h.make_run()
    child = await _child(h, parent)
    pre, crec = h.recorder(parent), _delegated(h, child, parent)

    await pre.append(EventType.RUN_STARTED, {"model": "m"})
    await crec.append(EventType.RUN_STARTED, {"model": "m"})
    await crec.append(EventType.TEXT_DELTA, {"text": "child words"})
    await pre.append(EventType.TEXT_DELTA, {"text": "parent words"})
    # Both recorders flush, in append order: a delta is buffered until its own recorder
    # flushes it (T5.1's batch rule), so a test that flushed only the parent would be asserting
    # on a stream that never saw the child's row at all, and flushing them the other way round
    # would move a later frame ahead of an earlier one.
    await crec.flush()
    await pre.flush()

    reader = Reader(
        h.hub, U1, h.thread_id, run_id=parent, end_at_terminal=False, heartbeat_s=2.0
    )
    await reader.until(4)
    await reader.disconnect()
    frames = reader.events
    assert [(f.run_id, f.type.value) for f in frames] == [
        (parent, "run.started"),
        (child, "run.started"),
        (child, "text.delta"),
        (parent, "text.delta"),
    ]
    # The join key: the parent's own frames carry none, the child's name the parent.
    assert [f.source_run_id for f in frames] == [None, parent, parent, None]
    # Cursor order is the stream order, and seq stayed run-local (invariant #2).
    assert [f.cursor for f in frames] == sorted(f.cursor for f in frames)
    assert [f.seq for f in frames] == [1, 1, 2, 2]


async def test_a_childs_terminal_frame_does_not_end_its_parents_stream(
    db: SqliteDatabase,
) -> None:
    """The lifecycle half, and the reason two predicates exist instead of one.

    A child finishing inside a still-running ``task`` call is a delegation ending, not an answer
    ending: closing the parent's stream there would cut off the sentence the parent writes after
    reading the child's report — the frame a client is actually waiting for.
    """
    h = Harness(db)
    parent = await h.make_run()
    child = await _child(h, parent)
    pre, crec = h.recorder(parent), _delegated(h, child, parent)
    await pre.append(EventType.RUN_STARTED, {"model": "m"})
    await crec.append(EventType.RUN_FINISHED, {"status": "completed", "turns": 1})
    await pre.append(EventType.TEXT_DELTA, {"text": "after the delegation"})
    await crec.flush()
    await pre.flush()

    reader = Reader(
        h.hub, U1, h.thread_id, run_id=parent, end_at_terminal=False, heartbeat_s=2.0
    )
    await reader.until(3)
    await reader.disconnect()
    assert [f.type.value for f in reader.events] == [
        "run.started",
        "run.finished",
        "text.delta",
    ]


async def test_the_parents_terminal_frame_still_ends_the_widened_stream(
    db: SqliteDatabase,
) -> None:
    """The stream ends on the *bound* run's own last frame, child frames or not."""
    h = Harness(db)
    parent = await h.make_run()
    child = await _child(h, parent)
    pre, crec = h.recorder(parent), _delegated(h, child, parent)
    await crec.append(EventType.TEXT_DELTA, {"text": "still writing elsewhere"})
    await crec.flush()
    await pre.append(EventType.RUN_STARTED, {"model": "m"})
    await pre.append(EventType.RUN_FINISHED, {"status": "completed", "turns": 1})
    reader = Reader(h.hub, U1, h.thread_id, run_id=parent, heartbeat_s=2.0)
    frames = await reader.finish()
    assert [f.type.value for f in frames] == [
        "text.delta",
        "run.started",
        "run.finished",
    ]
    assert frames[-1].run_id == parent


async def test_a_stream_bound_to_the_child_sees_its_own_subtree(
    db: SqliteDatabase,
) -> None:
    """Bound to the child: its frames and its *own* delegates, never its parent's.

    Widening follows the delegation edge downward, so a panel following a subagent gets that
    subagent's work and not the conversation that asked for it.
    """
    h = Harness(db)
    parent = await h.make_run()
    child = await _child(h, parent)
    grand = await _child(h, parent, of=child)
    pre, crec, grec = (
        h.recorder(parent),
        _delegated(h, child, parent),
        _delegated(h, grand, child),
    )
    await pre.append(EventType.TEXT_DELTA, {"text": "parent"})
    await crec.append(EventType.TEXT_DELTA, {"text": "child"})
    await grec.append(EventType.TEXT_DELTA, {"text": "grandchild"})
    # The parent's frame is flushed too: its absence from the child-bound stream has to be a
    # decision the predicate made, not a row that never became durable.
    await pre.flush()
    await crec.flush()
    await grec.flush()
    reader = Reader(
        h.hub, U1, h.thread_id, run_id=child, end_at_terminal=False, heartbeat_s=2.0
    )
    await reader.until(2)
    await reader.disconnect()
    assert [f.run_id for f in reader.events] == [child, grand]


async def test_a_sibling_run_never_leaks_into_a_bound_stream(
    db: SqliteDatabase,
) -> None:
    """The predicate widens by one field, not by proximity.

    A second root run on the same thread, and a child of that other run, are both on this
    thread's log — and both must stay out of a stream bound to the first run. Getting this
    wrong would show one conversation's subagent inside another's.
    """
    h = Harness(db)
    parent = await h.make_run()
    other_run = await h.runs.create(
        U1,
        h.thread_id,
        model=h.context.params.model,
        max_turns=3,
        config_version=h.snap.version,
    )
    other = other_run.id
    other_child = await _child(h, parent, of=other)
    pre = h.recorder(parent)
    await pre.append(EventType.RUN_STARTED, {"model": "m"})
    await h.recorder(other).append(EventType.TEXT_DELTA, {"text": "elsewhere"})
    stranger = _delegated(h, other_child, other)
    await stranger.append(EventType.TEXT_DELTA, {"text": "elsewhere's child"})
    await stranger.flush()
    await h.recorder(other).flush()
    await pre.flush()
    reader = Reader(
        h.hub, U1, h.thread_id, run_id=parent, end_at_terminal=False, heartbeat_s=2.0
    )
    await reader.until(1)
    await reader.disconnect()
    assert [f.run_id for f in reader.events] == [parent]


async def test_a_thread_wide_stream_is_unchanged_by_the_join(
    db: SqliteDatabase,
) -> None:
    """No binding, no filter: the thread's stream already carried every run's rows, and the
    child's frames keep their join key rather than being rewritten into the parent's."""
    h = Harness(db)
    parent = await h.make_run()
    child = await _child(h, parent)
    pre, crec = h.recorder(parent), _delegated(h, child, parent)
    await pre.append(EventType.TEXT_DELTA, {"text": "parent"})
    await crec.append(EventType.TEXT_DELTA, {"text": "child"})
    # Flushed in append order: the cursor is what the stream orders by, and both are buffered
    # deltas (T5.1's batch rule), so flushing the child first would move it ahead of a frame
    # that was written earlier.
    await pre.flush()
    await crec.flush()
    reader = Reader(h.hub, U1, h.thread_id, heartbeat_s=2.0)
    await reader.until(2)
    await reader.disconnect()
    assert [(f.run_id, f.source_run_id) for f in reader.events] == [
        (parent, None),
        (child, parent),
    ]
