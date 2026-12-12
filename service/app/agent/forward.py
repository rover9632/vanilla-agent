"""What a delegation looks like from outside the child (docs/plan.md T10.3).

:mod:`app.agent.spawn` answers *how a child run comes into being*: its definition, its
narrowed surface, its budgets. This module answers the three questions that only exist
once the child is running somewhere nobody can see it from the transcript:

1. **Which stream are the child's frames on?** ``event_log`` rows are written by the run
   that produced them — the child's recorder owns the child's ``seq`` series, and no other
   task may append to it (invariant #1's single writer). So forwarding cannot be a *copy*:
   a second row per child event would be two records of one fact, and a row written into
   the parent's series under the parent's id would be a second author of that series. It is
   a **read-side widening**: every frame a child writes carries
   :attr:`app.agent.events.Event.source_run_id` = the run that delegated it, which is the
   fact §3's invariant #1 actually promises ("子事件带 ``source_run_id`` 汇入父流"), and a
   stream bound to the parent keeps frames that either *are* the parent's or *join* the
   parent's. One field, one predicate, no tree walk — and it stays true at depth 2, where
   each level joins the stream of whoever asked for it.

2. **What does the parent say about the delegation?** Two frames, ``subagent.started`` and
   ``subagent.finished``, written by the **parent's** recorder (that is what the parent's
   task is: the thing that called ``task``), paired exactly once per child that got to run.
   A refusal never earns one, and a child that started always closes with one — including
   the paths where the parent stopped listening (timeout, cancellation), because "I gave up
   on this" is a fact the trace must carry rather than an absence a reader infers.

3. **How long does the parent hold?** The child's bound is ``min(timeout_s, parent's
   remaining budget)``, and none of that is a human's reading speed. When the child parks on
   an approval, the parent's deadline is paused against *that row's* deadline
   (:func:`human_wait_bound`), and the seconds spent there come back as
   :attr:`TaskReport.waited_ms` → :attr:`app.tools.base.ToolOutcome.waited_ms`, which is the
   channel the loop already refunds human attention through (§4's
   ``wall_clock``-minus-``waited_s``). One precedent, three layers, no new clock.

What is deliberately **not** here:

* **The child's cancel chain** (lives in :mod:`app.agent.spawn`, because it is a dependency
  of the child's :class:`app.agent.loop.LoopDeps`, i.e. part of how that run is built).
* **Whether a child may be resumed after a restart** — it may not, and the two places that
  enforce it are :meth:`app.db.runs.RunRepo.reclaim_active` (a child's wait is never a kept
  wait) and :meth:`app.agent.assembly.RunAssembler.resume` (refuses non-root rows). This
  module's pause rule is bounded by that: a parked child is a *live* wait, not a durable
  resume promise.
* **The thread's permission mode** — a child shares it through the same
  :class:`app.permissions.thread_modes.ThreadModeStore` its parent reads, and cannot change
  it (its plan channel is unwired and the store has one writer). That rule is recorded in
  :mod:`app.agent.spawn` and pinned in ``tests/unit/test_agent_spawn.py``.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Literal

from app.agent.events import (
    Event,
    EventType,
    SubagentFinishedPayload,
    SubagentStartedPayload,
)
from app.core.logging import get_logger
from app.core.principal import Principal

if TYPE_CHECKING:  # pragma: no cover - annotations and seams only (PEP 563)
    from app.agent.loop import EventSink
    from app.core.clock import Clock
    from app.db.interrupts import InterruptRepo
    from app.db.runs import RunRepo

_logger = get_logger("vanilla.agent.forward")

__all__ = [
    "DelegationStatus",
    "SubagentFinishedPayload",
    "SubagentStartedPayload",
    "emit_subagent_finished",
    "emit_subagent_started",
    "human_wait_bound",
    "joins_stream",
    "owns_stream",
]

# ---------------------------------------------------------------------------
# The read-side join (rule 1)
# ---------------------------------------------------------------------------


def joins_stream(event: Event, run_id: str) -> bool:
    """May a stream bound to ``run_id`` carry this frame?

    Two yeses: the run's own frames, and a delegated run's frames that name it as their
    delegating run. The second half is the whole of T10.3's forwarding — the rows are
    already durable and already on this thread, so what was missing was a reader allowed to
    see them, which is why this is a predicate rather than a writer.

    ``source_run_id`` is a single id, not a chain: a grandchild joins its own parent's
    stream, and the root sees it through that parent's card. Widening to a subtree would
    mean either a per-frame ancestor walk on the read path or a field holding the root — and
    the root is derivable from ``run.parent_run_id``, so a copy of it on every row would be
    a second author of a fact the run table already owns.

    An empty string on either side is read as *absent*, never as a match: ``""`` is what a
    producer that forgot to fill the field writes, and a stream bound to it would then collect
    every such frame in the database. The frontend's fold makes the same call for the same
    reason (``asSourceRun`` in :file:`lib/reduce.ts`) — one rule, two readers, no drift.
    """
    if event.run_id == run_id:
        return True
    source = event.source_run_id
    return bool(source) and bool(run_id) and source == run_id


def owns_stream(event: Event, run_id: str) -> bool:
    """Did this run write this frame itself?

    The half of the join a stream's *lifecycle* needs. A child's ``run.finished`` must not
    end the parent's stream, and must not be remembered as "the parent went terminal" — the
    frames that decide those things are the ones the bound run authored, which is a different
    question from "is this frame allowed on this stream" and gets its own predicate exactly
    so the two cannot be conflated by whoever edits this file next.
    """
    return event.run_id == run_id


# ---------------------------------------------------------------------------
# The two frames the parent authors (rule 2)
# ---------------------------------------------------------------------------


async def emit_subagent_started(
    sink: EventSink,
    *,
    run_id: str,
    agent: str,
    call_id: str | None,
    depth: int,
    max_turns: int,
    deadline_s: float,
) -> None:
    """Announce a delegation on the parent's series, before the child can speak.

    Best-effort by contract, unlike the child's own writes: a recorder that cannot append is
    already a broken record, and dropping *this* frame must not turn a running child into a
    failed tool call. The ``tool_call`` row and the child's frames remain, so the cost of a
    swallowed failure is one card without a boundary, which is what the log line is for.
    """
    payload = SubagentStartedPayload(
        run_id=run_id,
        agent=agent,
        call_id=call_id,
        depth=depth,
        max_turns=max_turns,
        deadline_s=round(deadline_s, 3),
    )
    await _emit(sink, EventType.SUBAGENT_STARTED, payload)


#: The frame's vocabulary, which is :class:`app.tools.builtin.task.TaskReport`'s restricted to
#: the four endings a child that *started* can reach. A refused delegation never gets here
#: (no run, no boundary to close), which is why ``refused``/``unavailable`` are not options.
DelegationStatus = Literal["completed", "failed", "cancelled", "timeout"]


async def emit_subagent_finished(
    sink: EventSink,
    *,
    run_id: str,
    agent: str,
    status: DelegationStatus,
    code: str | None,
    turns: int,
    total_tokens: int,
    waited_ms: int,
) -> None:
    """Close a delegation on the parent's series, whichever way it closed."""
    payload = SubagentFinishedPayload(
        run_id=run_id,
        agent=agent,
        status=status,
        code=code,
        turns=turns,
        total_tokens=total_tokens,
        waited_ms=waited_ms,
    )
    await _emit(sink, EventType.SUBAGENT_FINISHED, payload)


async def _emit(
    sink: EventSink,
    event_type: EventType,
    payload: SubagentStartedPayload | SubagentFinishedPayload,
) -> None:
    try:
        await sink.emit(event_type, asdict_payload(payload))
    except Exception as exc:
        _logger.warning(
            "a delegation frame could not be recorded",
            exc_info=exc,
            extra={
                "event_type": str(event_type.value),
                "error_type": type(exc).__name__,
            },
        )


def asdict_payload(
    payload: SubagentStartedPayload | SubagentFinishedPayload,
) -> dict[str, object]:
    """The model as the sink's mapping.

    ``model_dump`` rather than ``dict(vars(...))``: the payload's own validation is then the
    only place a bad value is caught, and it happens *before* anything is written.
    """
    return payload.model_dump()


# ---------------------------------------------------------------------------
# The human pause (rule 3)
# ---------------------------------------------------------------------------


async def human_wait_bound(
    runs: RunRepo,
    interrupts: InterruptRepo | None,
    principal: Principal,
    run_id: str,
    clock: Clock,
) -> float | None:
    """Seconds this run may still be waiting on a person, or ``None``.

    ``None`` means "nothing is parked here" — the run is working, or it is over, or this build
    has no interrupt table to ask — and the caller treats it as "no extension". A number means
    the run's row is ``awaiting_input`` **and** a pending wait exists whose deadline has not
    passed; that deadline, not this module's opinion, is the bound. The interrupt row is
    authoritative for two reasons it was built for: its timeout survives a reload unchanged,
    and :meth:`app.db.interrupts.InterruptRepo.expire_overdue` is what guarantees a pending row
    past its deadline stops being one, so a countdown computed here can never outlive the
    question it counts. ``interrupts is None`` is a deployment fact, not a bug to infer around:
    an extension we cannot bound is worse than a timeout we can report.

    Deliberately *not* a total deadline: the caller re-asks after each wait. A child parked on
    a 30-minute approval is not granted 30 minutes of extension in one arithmetic step, it is
    granted whatever the row still has each time the parent wakes — which is what keeps a
    second, third and fourth approval inside one child run each bounded by their own rows
    instead of by the first one's budget.
    """
    if interrupts is None:
        return None
    run = await runs.get(principal, run_id)
    if run is None or run.status != "awaiting_input":
        return None
    row = await interrupts.oldest_pending_for_run(principal, run_id)
    if row is None:
        # ``awaiting_input`` with no pending wait is the state the boot sweep already decided
        # is not resumable; while it is still live this is a task between settling its row and
        # returning to its work, i.e. a moment, not a wait. Do not extend for a moment.
        return None
    return _seconds_until(row.timeout_at, clock)


def _seconds_until(stamp: str | None, clock: Clock) -> float | None:
    """How long until an ISO timestamp, or ``None`` for one already past/unreadable.

    Measured against the injected clock rather than the wall: the row's deadline was written
    from :func:`app.core.clock.now`, so the two ends of this subtraction come from the same
    clock, and a test with a :class:`app.core.clock.FakeClock` sees the same answer the
    service would. An unreadable deadline reads as "nothing left", which is the conservative
    direction — the alternative would buy an unbounded wait for a row this process cannot
    understand (:func:`app.agent.spawn._seconds_since` makes the same choice).
    """
    if not stamp:
        return None
    try:
        deadline = datetime.fromisoformat(stamp)
    except ValueError:
        _logger.warning(
            "an interrupt's deadline could not be read; treating it as past"
        )
        return None
    remaining = (deadline - clock.now()).total_seconds()
    return remaining if remaining > 0 else None
