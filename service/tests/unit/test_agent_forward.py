"""Tests for :mod:`app.agent.forward` — a delegation as seen from outside the child (T10.3).

Three rules, three groups of cases. The join predicates are pure, so they get the obvious
matrix (including the two shapes a sloppy reader would treat alike: a frame whose
``source_run_id`` is absent, and one whose ``run_id`` is somebody else's). The frames are
checked as *records* rather than as prose, because a frame is a row that outlives the build
that wrote it. The wait bound is checked against the rows it reads, because the point of
asking the interrupt table instead of measuring a timer is that the answer is the row's.

The integration halves (a widened ``?run_id=`` stream, a paused spawn bound) live beside the
things they exercise: :mod:`tests.unit.test_agent_sse` and
:mod:`tests.unit.test_agent_spawn`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, get_type_hints

import pytest

from app.agent.events import (
    Event,
    EventType,
    SubagentFinishedPayload,
    SubagentStartedPayload,
)
from app.agent.forward import (
    emit_subagent_finished,
    emit_subagent_started,
    human_wait_bound,
    joins_stream,
    owns_stream,
)
from app.core.clock import FakeClock, use_clock
from app.core.principal import Principal
from app.db.event_log import EventLogRepo
from app.db.interrupts import InterruptRepo
from app.db.migrate import migrate_database
from app.db.runs import RunRepo
from app.db.sqlite import SqliteDatabase, open_connection
from app.db.threads import ThreadRepo
from app.tools.builtin.task import TaskReport

U1 = Principal("u1")
U2 = Principal("u2")
TS = "2026-01-01T00:00:00+00:00"


def envelope(
    *,
    run_id: str = "run-1",
    source_run_id: str | None = None,
    seq: int = 1,
    event_type: EventType = EventType.TEXT_DELTA,
) -> Event:
    """One envelope, for the predicate cases (no database involved)."""
    return Event(
        seq=seq,
        cursor=seq,
        ts=datetime.fromisoformat(TS),
        thread_id="thread-1",
        run_id=run_id,
        source_run_id=source_run_id,
        type=event_type,
        payload={},
    )


class RecordingSink:
    """The :class:`app.agent.loop.EventSink` shape the emitters write through."""

    def __init__(self, *, fail: bool = False) -> None:
        self.frames: list[tuple[EventType, dict[str, Any], str]] = []
        self._fail = fail

    async def emit(
        self,
        event_type: EventType,
        payload: Mapping[str, Any],
        *,
        visibility: str = "ui",
    ) -> None:
        if self._fail:
            raise RuntimeError("the recorder is gone")
        self.frames.append((event_type, dict(payload), visibility))


# ---------------------------------------------------------------------------
# rule 1 — the join
# ---------------------------------------------------------------------------


def test_a_runs_own_frames_join_its_stream() -> None:
    event = envelope(run_id="run-1")
    assert joins_stream(event, "run-1") is True
    assert owns_stream(event, "run-1") is True


def test_a_delegated_runs_frames_join_the_stream_of_the_run_that_delegated_it() -> None:
    child_frame = envelope(run_id="child", source_run_id="run-1")
    assert joins_stream(child_frame, "run-1") is True
    # …but the frame is still the child's: which run *wrote* it decides the lifecycle rules,
    # and a child finishing inside a still-running ``task`` call must not end the parent's
    # stream (the reason the two predicates exist separately).
    assert owns_stream(child_frame, "run-1") is False
    assert owns_stream(child_frame, "child") is True


def test_an_unrelated_run_does_not_join() -> None:
    sibling = envelope(run_id="other")
    child = envelope(run_id="child", source_run_id="other")
    for run in ("run-1", "child"):
        assert joins_stream(sibling, run) is False
    assert joins_stream(child, "run-1") is False


def test_the_join_is_one_level_wide_by_design() -> None:
    """A grandchild joins its parent's stream, not the root's.

    Deliberate: ``source_run_id`` names the run that delegated *this* one, so the root's stream
    carries level-1 frames and a level-2 delegation is reachable through its parent — which is
    the tree T10.4's panel draws, and a per-frame ancestor walk would be a second author of
    ``run.parent_run_id``.
    """
    grandchild = envelope(run_id="grand", source_run_id="child")
    assert joins_stream(grandchild, "child") is True
    assert joins_stream(grandchild, "root") is False


def test_an_absent_source_is_absent_not_empty() -> None:
    """A blank ``source_run_id`` must not read as a join key.

    ``""`` would otherwise match a stream bound to `""` — a nonsense binding, but the shape a
    sloppy producer writes, and the fold in ``web/src/lib/reduce.ts`` reads it the same way.
    """
    assert joins_stream(envelope(source_run_id=""), "") is False
    assert joins_stream(envelope(source_run_id="other"), "") is False


# ---------------------------------------------------------------------------
# rule 2 — the frames the parent authors
# ---------------------------------------------------------------------------


async def test_the_started_frame_carries_the_join_key_a_card_needs() -> None:
    sink = RecordingSink()
    await emit_subagent_started(
        sink,
        run_id="child-1",
        agent="reader",
        call_id="call_9",
        depth=1,
        max_turns=10,
        deadline_s=30.5,
    )
    ((event_type, payload, visibility),) = sink.frames
    assert event_type is EventType.SUBAGENT_STARTED
    assert visibility == "ui"
    assert SubagentStartedPayload.model_validate(payload) == SubagentStartedPayload(
        run_id="child-1",
        agent="reader",
        call_id="call_9",
        depth=1,
        max_turns=10,
        deadline_s=30.5,
    )
    # The frame is the parent's own event: it names the child in its payload, and its
    # ``source_run_id`` is what the recorder writes (absent — see the spawn test).
    assert payload["run_id"] == "child-1"


async def test_the_started_frame_does_not_need_a_call_id() -> None:
    """``call_id`` is optional: a caller outside the dispatcher has no provider call id."""
    sink = RecordingSink()
    await emit_subagent_started(
        sink,
        run_id="child-1",
        agent="reader",
        call_id=None,
        depth=1,
        max_turns=4,
        deadline_s=1.0,
    )
    ((_, payload, _),) = sink.frames
    assert payload["call_id"] is None


async def test_the_finished_frame_closes_the_delegation_whichever_way_it_ended() -> (
    None
):
    sink = RecordingSink()
    await emit_subagent_finished(
        sink,
        run_id="child-1",
        agent="reader",
        status="timeout",
        code="spawn_timeout",
        turns=2,
        total_tokens=1200,
        waited_ms=45_000,
    )
    ((event_type, payload, _),) = sink.frames
    assert event_type is EventType.SUBAGENT_FINISHED
    assert SubagentFinishedPayload.model_validate(payload) == SubagentFinishedPayload(
        run_id="child-1",
        agent="reader",
        status="timeout",
        code="spawn_timeout",
        turns=2,
        total_tokens=1200,
        waited_ms=45_000,
    )


def test_the_frames_vocabulary_is_the_reports() -> None:
    """Four endings on the wire, and the report's two extra ones never reach it.

    ``refused``/``unavailable`` are answers about a delegation that made no run, so they have no
    started frame to close — and if the two vocabularies drift, the frontend's generated union
    goes with them (``DelegationStatus`` is derived from it).
    """
    allowed: set[str] = {"completed", "failed", "cancelled", "timeout"}
    report_status = set(get_type_hints(TaskReport)["status"].__args__)
    assert allowed <= report_status
    assert report_status - allowed == {"refused", "unavailable"}


async def test_a_frame_that_cannot_be_written_does_not_fail_the_call() -> None:
    """Best-effort is a contract, not a courtesy: the child is already running.

    Failing here would turn a broken recorder into a failed ``task`` call — reporting a broken
    stream as a broken delegation, which is the exact category error the loop's own "nothing
    after the terminal write changes the outcome" rule avoids.
    """
    sink = RecordingSink(fail=True)
    await emit_subagent_started(
        sink,
        run_id="c",
        agent="reader",
        call_id=None,
        depth=1,
        max_turns=2,
        deadline_s=1.0,
    )
    await emit_subagent_finished(
        sink,
        run_id="c",
        agent="reader",
        status="completed",
        code=None,
        turns=1,
        total_tokens=10,
        waited_ms=0,
    )
    assert sink.frames == []


# ---------------------------------------------------------------------------
# rule 3 — the wait bound reads the rows
# ---------------------------------------------------------------------------


@pytest.fixture
async def rows(tmp_path: Path) -> AsyncIterator[Any]:
    """One thread with a parked subagent, over a real database.

    The rows are planted the way the spawn path writes them (a child row and the interrupt its
    approval channel opened), because the rule under test *is* which rows it trusts.
    """
    path = tmp_path / "vanilla.db"
    migrate_database(path)
    conn = open_connection(path)
    try:
        conn.execute("BEGIN")
        conn.execute(
            "INSERT INTO users(id, email, pw_hash, pw_alg, max_concurrent_runs,"
            " daily_token_budget, created_at) VALUES ('u1','u1@example.test','h','s',1,1000,?)",
            (TS,),
        )
        conn.execute(
            "INSERT INTO thread(id, user_id, model, permission_mode, created_at, updated_at)"
            " VALUES ('t1','u1','m','default',?,?)",
            (TS, TS),
        )
        conn.execute(
            "INSERT INTO run(id, thread_id, user_id, status, model, max_turns,"
            " started_at, config_version) VALUES ('parent','t1','u1','running','m',5,?,1)",
            (TS,),
        )
        conn.commit()
    finally:
        conn.close()
    db = SqliteDatabase.open(path)
    runs = RunRepo(db)
    threads = ThreadRepo(db)
    interrupts = InterruptRepo(db)
    events = EventLogRepo(db)
    try:
        child = await runs.create(
            U1,
            "t1",
            model="m",
            max_turns=5,
            config_version=1,
            parent_run_id="parent",
            status="awaiting_input",
            agent_name="reader",
        )
        yield db, runs, threads, interrupts, events, child.id
    finally:
        await db.close()


async def test_a_parked_child_returns_its_own_deadline(rows: Any) -> None:
    _, runs, _, interrupts, _, child = rows
    with use_clock(FakeClock(start=datetime(2026, 1, 1, tzinfo=UTC))):
        rec = await interrupts.create(
            U1, child, type="permission", prompt={"tool": "bash"}, timeout_s=600
        )
    # One minute later: the row says nine minutes remain, and that is the answer — not a guess
    # about the interrupt's default, and not the child's own timeout.
    one_minute = FakeClock(start=datetime(2026, 1, 1, 0, 1, tzinfo=UTC))
    bound = await human_wait_bound(runs, interrupts, U1, child, one_minute)
    assert rec.timeout_at == "2026-01-01T00:10:00+00:00"
    assert bound == pytest.approx(540.0)


async def test_nothing_is_parked_means_no_extension(rows: Any) -> None:
    _, runs, _, interrupts, _, child = rows
    clock = FakeClock(start=datetime(2026, 1, 1, tzinfo=UTC))
    # No wait at all.
    assert await human_wait_bound(runs, interrupts, U1, child, clock) is None
    # A wait exists but has passed its deadline: the row's own arithmetic answers, so a bound
    # cannot outlive the question it counts.
    with use_clock(clock):
        await interrupts.create(
            U1, child, type="permission", prompt={"tool": "bash"}, timeout_s=1
        )
    later = FakeClock(start=datetime(2026, 1, 1, 0, 5, tzinfo=UTC))
    assert await human_wait_bound(runs, interrupts, U1, child, later) is None


async def test_a_run_that_is_not_parked_is_not_extended(rows: Any) -> None:
    _, runs, _, interrupts, _, child = rows
    clock = FakeClock(start=datetime(2026, 1, 1, tzinfo=UTC))
    with use_clock(clock):
        await interrupts.create(
            U1, child, type="permission", prompt={"tool": "bash"}, timeout_s=600
        )
    await runs.set_status(U1, child, "running")
    # A wait that was answered but the row moved on: the parent resumes its own deadline
    # immediately rather than holding on to a bound for a question that is over.
    assert await human_wait_bound(runs, interrupts, U1, child, clock) is None


async def test_no_interrupt_table_means_no_extension(rows: Any) -> None:
    _, runs, _, _, _, child = rows
    clock = FakeClock(start=datetime(2026, 1, 1, tzinfo=UTC))
    assert await human_wait_bound(runs, None, U1, child, clock) is None


async def test_a_foreign_or_missing_run_reads_as_no_extension(rows: Any) -> None:
    _, runs, _, interrupts, _, child = rows
    clock = FakeClock(start=datetime(2026, 1, 1, tzinfo=UTC))
    # §8.2: absent and foreign are the same answer, and neither may widen a wait.
    assert await human_wait_bound(runs, interrupts, U2, child, clock) is None
    assert await human_wait_bound(runs, interrupts, U1, "nope", clock) is None


async def test_the_earliest_pending_wait_governs(rows: Any) -> None:
    _, runs, _, interrupts, _, child = rows
    with use_clock(FakeClock(start=datetime(2026, 1, 1, tzinfo=UTC))):
        first = await interrupts.create(
            U1, child, type="permission", prompt={"tool": "bash"}, timeout_s=60
        )
        second = await interrupts.create(
            U1, child, type="question", prompt={"q": "which?"}, timeout_s=600
        )
        row = await interrupts.oldest_pending_for_run(U1, child)
        assert row is not None and row.id == first.id
        # And the later one is not readable as this run's bound: the shorter answer of two
        # truths is the one that cannot strand a delegation.
        bound = await human_wait_bound(
            runs,
            interrupts,
            U1,
            child,
            FakeClock(start=datetime(2026, 1, 1, tzinfo=UTC)),
        )
    assert second.timeout_at == "2026-01-01T00:10:00+00:00"
    assert bound == pytest.approx(60.0)


async def test_an_unreadable_deadline_never_buys_an_unbounded_wait(rows: Any) -> None:
    """Rows outlive code, so a corrupt stamp answers "nothing left" rather than raising.

    A wait whose deadline cannot be parsed is a row this build cannot govern; extending a
    parent's bound over it would be trusting data nobody validated, and refusing to extend is
    the direction that costs at most one delegation.
    """
    db, runs, _, interrupts, _, child = rows
    with use_clock(FakeClock(start=datetime(2026, 1, 1, tzinfo=UTC))):
        rec = await interrupts.create(
            U1, child, type="permission", prompt={"tool": "bash"}, timeout_s=600
        )
    clock = FakeClock(start=datetime(2026, 1, 1, tzinfo=UTC))
    assert await human_wait_bound(runs, interrupts, U1, child, clock) == pytest.approx(
        600.0
    )
    for bad in ("not a timestamp", ""):
        await db.write(
            lambda conn, bad=bad: conn.execute(
                "UPDATE interrupt SET timeout_at = ? WHERE id = ?", (bad, rec.id)
            )
        )
        assert await human_wait_bound(runs, interrupts, U1, child, clock) is None
