"""Run supervision (docs/plan.md T4.5, §3's ``agent runtime (RunManager → RunTask)``).

:func:`app.agent.loop.run_turns` is a *procedure*: handed its dependencies it
drives one run to a terminal state and returns. A procedure owns nothing, so
somebody else has to own the asyncio task that runs one — that owner is this
module. Four responsibilities, each included because its absence has a specific,
named failure:

1. **task ownership** (:meth:`RunManager.start`) — a run row gets exactly one
   live task in this process. Invariant #1 (single writer) is not something the
   loop can enforce about itself: two tasks driving one row would interleave two
   histories into one thread. The registry is keyed by run id and refuses a
   collision, and the slot is reserved *synchronously* — before the first await —
   so two concurrent starts cannot both pass the validity read.
2. **cancellation** (:meth:`RunManager.cancel`) — §7's contract is the durable
   ``cancel_requested`` bit, and the loop polls it at turn boundaries. A bit
   cannot reach a task blocked *inside* a provider stream (that stream is one
   await; a run that never returns to a boundary never polls), so ``cancel()``
   writes the bit, flips an in-process token, and interrupts the task. Both faces
   converge on ``cancelled``: the loop catches :class:`asyncio.CancelledError`,
   records the terminal state shielded, and returns normally (that module's
   "取消的两张脸"); what escapes to here is recorded the same way.
3. **crash containment** (:meth:`RunManager._supervise`) — the loop re-raises
   only for *our own bug*, and only after stamping ``failed/internal_error``. The
   supervisor is the end of that line: it reads the row and, if the loop's write
   never happened (an exception raised *instead* of a record — a vanished run row,
   a run/snapshot disagreement refused at the boundary — or a terminal write that
   failed), records the state and reports it. It never *reclassifies* a row that
   already reached a terminal state: :class:`app.db.runs.RunRepo`'s absorbing rule
   exists precisely so this handler cannot wash a completed run into a failed one.
4. **boot reconciliation** (:meth:`RunManager.reclaim_dangling`) — a SIGKILLed
   process leaves rows ``running`` that will never move again, and every later
   reader (``GET /runs/{id}``, the frontend, T13.4's concurrency gate) would trust
   them. At startup, before serving, every reclaimable active row becomes a
   recorded failure with :data:`PROCESS_RESTARTED`. T4.5 stamped **all three
   active states** (M4 could not tell a resumable wait from an abandoned one);
   with M8's ``interrupt`` table wired here the rule is narrowed as that
   milestone planned: overdue pending interrupts are expired first, then an
   ``awaiting_input`` row **with a pending interrupt is kept** (invariant #4's
   promised state — durable row, durable ask, resolvable after restart) and
   everything else is stamped as before. T10.3 narrows the keep once more: it
   applies to **root runs only**, so a parked subagent is reclaimed with its
   subtree and its open wait is cancelled
   (:attr:`ReclaimReport.cancelled_interrupts`). A child's run is a step inside a
   parent turn that no longer exists — its context is derived from a spawner that
   died, and nothing here can rebuild one — so keeping its question would be the
   permanently-awaiting state M4 called worse than ``failed``, wearing an approval
   button. The parent's own re-dispatch (T8.2's rule for a ``self_bounded`` row)
   starts a fresh child instead.

Two rules decide shapes wherever they apply:

* **The row is the record; the exception is the evidence.** A crash is logged
  with its traceback (§12 — without a surviving traceback an ``internal_error``
  row is a dead end) and then *not re-raised*: after the supervisor there is no
  consumer. T5.2's endpoint returns ``202`` and deliberately does not await the
  run (§7: a client disconnect must not abort the run), so a propagated exception
  would arrive as asyncio's "Task exception was never retrieved" noise, or force
  every joiner to handle a failure that is already recorded.
  :class:`asyncio.CancelledError` is the one that keeps propagating — it is
  asyncio's own signal, and :meth:`RunManager.drain` tells interrupted runs apart
  by it.
* **Nothing after the terminal write may change the outcome** — the loop's rule,
  inherited here. The supervisor's own diagnostics (the ``run.failed`` /
  ``run.cancelled`` event, the orphan sweep) are best-effort: a broken event bus
  cannot turn a recorded run into an unrecorded one, it only logs.

What is deliberately **not** here

* **No budget or quota gating.** ``max_concurrent_runs``, the daily token budget
  and the account-level breaker (T13.4) decide *before* a run row exists; this
  layer only supplies the counting they need (:meth:`RunManager.live_count`).
* **No hard deadline.** The loop measures ``wall_clock_s`` at turn boundaries and
  the provider client bounds each request (T4.2's ``timeout_s``/``max_retries``);
  a supervisor that cancelled on a timer would record a timeout as ``cancelled``,
  which is the user's verb for something they did not do. A stream that trickles
  forever is the known gap and belongs to T13.5's stability pass.
* **No interrupt resumption.** The wait mechanism is :mod:`app.hitl.interrupts`
  (T8.1); driving a kept ``awaiting_input`` row *onward* after a restart —
  rebuild the run task, deliver the recorded answer — is T8.2's. This layer
  only decides which rows survive the boot sweep to get that chance.
* **No SSE fan-out** (:mod:`app.agent.sse`'s ``EventHub`` publishes what this
  layer stamps) **and no HTTP assembly** (T5.2). The per-run
  :class:`RunSpec` — the realization of the ``RunContext`` the config layer
  anticipated, holding one snapshot's ``ContextBuilder`` — is built by the caller
  that created the run row and handed it over.
* **No bubble closing.** When the supervisor records a state the loop never
  reported, an assistant message may have been left ``message.started`` with no
  completion. The supervisor cannot know (it has no view of the loop's turn state)
  and must not guess by reading the event tail — ordering facts belong to the
  layer that produced the sequence (:mod:`app.agent.sse`), not to whoever is
  reporting a death. The rule is therefore stated where it is consumed: **a
  terminal run event with no matching ``message.completed`` means the open bubble
  was aborted**, applied by the reducer (T5.4's :file:`lib/reduce.ts`). What T5.1
  guarantees instead of implementing is the precondition that makes the rule sound:
  on both the live and the replay path that terminal event arrives, in log order,
  exactly once.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Any, Final, Protocol

from app.agent.events import EventType
from app.agent.loop import (
    INTERNAL_ERROR,
    LoopDeps,
    LoopResult,
    ResumePoint,
    RunOutcome,
    RunTarget,
    run_turns,
)
from app.agent.model import ModelMessage
from app.core.errors import ConflictError, NotFoundError
from app.core.logging import get_logger
from app.core.principal import Principal
from app.db.interrupts import InterruptRepo
from app.db.runs import RUN_ACTIVE, RUN_TERMINAL, Run, RunRepo

_logger = get_logger("vanilla.agent.runner")

# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------

#: ``run.error_code`` for a row the previous process left active (§6's TEXT
#: column; a seed for the registry T13.5 completes). It names the *observable*
#: cause — nothing in a row can tell a kill from a crash from a clean stop that
#: died mid-write — so it must not be read as "the run failed at the model".
PROCESS_RESTARTED: Final = "process_restarted"

#: The supervisor's note vocabulary, carried in event payloads only. The row's
#: ``params_json`` is the loop's audit snapshot and this layer does not write it.
NOTE_SUPERVISOR_STAMP: Final = "terminal_written_by_supervisor"
NOTE_BOOT_RECLAIM: Final = "reclaimed_at_boot"

#: How long :meth:`RunManager.drain` lets live runs reach a boundary before
#: interrupting them. A mechanism default, not a policy: T13.5's shutdown pass
#: decides what a deployment promises and whether this becomes a setting.
DEFAULT_DRAIN_GRACE_S: Final = 5.0

#: How long :meth:`RunManager.cancel` waits for an interrupted task to record its own
#: terminal row before answering. Same order as the drain grace and for the same
#: reason: a turn boundary is normally immediate, and the only thing that takes longer
#: is work this process is deliberately letting finish (a tool call, an in-flight
#: stream). Bounded because an HTTP request must not become a hang because the run it
#: cancelled is slow — the cancel already succeeded, and the row will be written
#: whether or not anybody is still reading (§13.2-Q11's read-after-cancel race).
DEFAULT_CANCEL_SETTLE_S: Final = 5.0

#: User-safe sentences for the ``error`` events the supervisor produces. The loop
#: owns the text for every code it can produce; these are the two codes only the
#: supervisor can be the one that stamps (§8.6: fixed text, never an exception
#: message or upstream body).
SUPERVISOR_MESSAGES: Final[Mapping[str, str]] = {
    INTERNAL_ERROR: "The run failed unexpectedly.",
    PROCESS_RESTARTED: "The service restarted while this run was in progress.",
}

#: Terminal status → its event, mirroring the loop's own mapping so a client
#: cannot tell a supervisor-recorded end from a loop-recorded one by shape alone.
_TERMINAL_EVENT: Final[Mapping[RunOutcome, EventType]] = {
    RunOutcome.COMPLETED: EventType.RUN_FINISHED,
    RunOutcome.FAILED: EventType.RUN_FAILED,
    RunOutcome.CANCELLED: EventType.RUN_CANCELLED,
}


class TerminalBy(StrEnum):
    """Who recorded the terminal state — the audit vocabulary that makes the
    crash path greppable without parsing log lines.

    ``LOOP`` is the normal case, the middle three each mean a writer upstream did
    not finish its job, ``ASSEMBLY`` means a run row was created and never got a
    task at all (:meth:`app.agent.assembly.RunAssembler.submit` retires it there,
    because "the supervisor refused to start it" is a fact the request already
    knows and must not wait for the next boot to state), and
    ``RECORDED_ELSEWHERE`` is the reassuring one: this layer was asked to record a
    state and found the row already terminal, so it wrote nothing. It is *not*
    ``LOOP``, because the writer may have been an earlier process's sweep — which is
    a fact an operator reading a crash log needs.
    """

    LOOP = "loop"
    CANCEL = "supervisor_cancel"
    CRASH = "supervisor_crash"
    SWEEP = "supervisor_sweep"
    ASSEMBLY = "assembly_refused"
    RECORDED_ELSEWHERE = "recorded_elsewhere"


# ---------------------------------------------------------------------------
# What the caller hands over, and what supervision yields
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RunSpec:
    """One prepared run: identity, the injected loop dependencies, its history.

    The caller owns the assembly because it owns the choices — which snapshot
    generation, which model client, which event sink — and the supervisor owns
    the lifecycle. ``deps`` therefore already carries the
    :class:`app.agent.context.ContextBuilder` built from one
    :class:`app.config.snapshot.ConfigSnapshot`, which is what makes "a run holds
    the snapshot it was born with" (§3 invariant #6) true without this layer ever
    reading config.

    ``deps.cancel`` is honoured, never replaced: :meth:`RunManager.start`
    composes the in-process token with whatever probe the caller supplied.

    ``resume`` is T8.2's continuation marker — the calls a restarted run must answer
    before it asks the model anything. ``None`` (every run this process started from a
    message) leaves the loop's history repair in charge of any hole, exactly as before;
    carrying it here rather than in ``deps`` is deliberate, because it describes *this
    turn sequence*, not a capability the loop reaches through.
    """

    identity: RunTarget
    deps: LoopDeps
    history: Sequence[ModelMessage] = ()
    resume: ResumePoint | None = None

    def __post_init__(self) -> None:
        if not self.identity.run_id.strip() or not self.identity.thread_id.strip():
            raise ValueError("RunSpec needs a non-empty run id and thread id")


@dataclass(frozen=True)
class RunReport:
    """The terminal record of one supervised run, as this layer saw it.

    ``status`` is the status *of record*, read back from the row rather than
    asserted: when the loop wrote it, that is what comes back; when the supervisor
    did, it is what was stamped. ``None`` means no row could be reached (it did
    not exist, or was deleted under us) — reported rather than papered over with
    a synthetic ``failed``.
    """

    run_id: str
    status: RunOutcome | None
    terminal_by: TerminalBy
    error_code: str | None = None
    #: The loop's own result, when it got that far (turns, message ids, tokens).
    result: LoopResult | None = None
    #: Exception *class name* only, never its message (§8.6: an SDK error string
    #: can echo request content, and this object is what callers log and tests read).
    exception_type: str | None = None

    @property
    def ok(self) -> bool:
        return self.status is RunOutcome.COMPLETED

    @property
    def recorded(self) -> bool:
        """True when a terminal row exists (or existed) for this run."""
        return self.status is not None


@dataclass(frozen=True)
class CancelOutcome:
    """What a cancel request achieved.

    ``requested`` is the durable bit, not the interruption: a run that is not
    live in this process still gets its bit set, because the bit is the fact
    ``GET /runs/{id}`` and the next boot read. ``already_terminal`` distinguishes
    "nothing left to cancel" from "already asked, still winding down" — the
    endpoint answers 200 either way, and this is why.
    """

    run_id: str
    requested: bool
    #: A live task here was interrupted.
    interrupted: bool
    already_terminal: bool

    @property
    def no_op(self) -> bool:
        return not self.requested and not self.interrupted


@dataclass(frozen=True)
class ReclaimedRun:
    """One row the boot sweep found active — and then either stamped or kept.

    The record of the *finding*; which list it appears in says what happened.
    In :attr:`ReclaimReport.runs` it became a recorded failure, in
    :attr:`ReclaimReport.kept` it survived as invariant #4's resumable wait
    (T8.1's narrowing), and ``found_status`` distinguishes the two readings of
    an ``awaiting_input`` row no older surface could tell apart.
    """

    run_id: str
    thread_id: str
    user_id: str
    #: The active state it was found in — how far it got before the process died.
    found_status: str
    turn_count: int
    config_version: int


@dataclass(frozen=True)
class ReclaimReport:
    """The result of :meth:`RunManager.reclaim_dangling`."""

    runs: tuple[ReclaimedRun, ...] = ()
    error_code: str = PROCESS_RESTARTED
    #: Terminal events that failed to append. The rows are already failures by
    #: then; a missing event is a reporting gap an operator should see, not a
    #: reason to abort startup.
    event_failures: int = 0
    #: ``awaiting_input`` rows kept for their pending interrupts (T8.1's
    #: narrowing of T4.5's blanket sweep). These are *live waits* to the next
    #: resolve, not dangling facts — a log line naming each is what keeps the
    #: keep from reading as a missed reclaim.
    kept: tuple[ReclaimedRun, ...] = ()
    #: Interrupt ids this boot expired (pending rows past their deadline).
    #: Expired before the sweep, so their runs fell back into the ordinary
    #: dangling-``awaiting_input`` case in the same breath.
    expired_interrupts: tuple[str, ...] = ()
    #: Interrupt ids this boot **cancelled** (T10.3): a pending wait belonging to a run the
    #: sweep stamped terminal, which after that change can only be a subagent's — a root run
    #: with a pending ask is kept, not reclaimed. Reported rather than swallowed because it is
    #: the one place an approval disappears without a human answering it, and an operator
    #: reading ``GET /interrupts`` after a restart should find a reason in the log.
    cancelled_interrupts: tuple[str, ...] = ()

    def __len__(self) -> int:
        return len(self.runs)

    @property
    def empty(self) -> bool:
        """Nothing was reclaimed — the sweep's own answer, unchanged by the
        narrowing: kept rows and expired waits are reported alongside, not
        counted as work this boot had to undo."""
        return not self.runs


@dataclass(frozen=True)
class DrainReport:
    """The shutdown *mechanism*'s accounting (T13.5 owns the policy)."""

    waited: tuple[str, ...] = ()
    interrupted: tuple[str, ...] = ()
    #: Runs left live because draining refused to interrupt them
    #: (``interrupt=False``) — still supervised, still owed a terminal state by
    #: whoever ends up stopping them.
    still_live: tuple[str, ...] = ()
    #: Runs with no terminal record once draining finished. Empty in a healthy
    #: process; non-empty means the terminal write itself failed, and the next
    #: boot's :meth:`RunManager.reclaim_dangling` is what makes that survivable.
    unrecorded: tuple[str, ...] = ()
    reports: tuple[RunReport, ...] = ()


# ---------------------------------------------------------------------------
# The in-process cancel flag
# ---------------------------------------------------------------------------


class CancelToken:
    """One run's in-process cancellation flag, shaped to be a
    :class:`app.agent.loop.CancelCheck`.

    Cheaper than the durable bit at every turn boundary (no read at all) and
    observable the instant ``cancel()`` is called, while ``run.cancel_requested``
    stays the authority for anyone outside this process — which is why
    :meth:`RunManager.start` composes the two rather than choosing.
    """

    __slots__ = ("_fired",)

    def __init__(self) -> None:
        self._fired = False

    @property
    def requested(self) -> bool:
        return self._fired

    def fire(self) -> None:
        """Idempotent: a second cancel request changes nothing."""
        self._fired = True

    async def __call__(self) -> bool:
        return self._fired


# ---------------------------------------------------------------------------
# Terminal events, on the run's own coordinates
# ---------------------------------------------------------------------------


class RunEventBus(Protocol):
    """The seam the supervisor uses to publish a terminal event it produced.

    Run-addressable on purpose: the loop's :class:`app.agent.loop.EventSink` needs
    no identifiers because it *is* the run, while the supervisor stands outside
    every run and must name the one it reports. An implementation owns
    ``seq``/``cursor`` assignment and redaction exactly as that sink does
    (invariant #2). :meth:`app.agent.sse.EventHub.emit` is that implementation —
    durable in ``event_log`` and pushed to whoever is watching the thread, which is
    why this is a protocol rather than a repository parameter: the supervisor's
    publish point did not have to change when the fan-out arrived.
    """

    async def emit(
        self,
        *,
        principal: Principal,
        run_id: str,
        thread_id: str,
        event_type: EventType,
        payload: Mapping[str, Any],
        visibility: str = "ui",
    ) -> None: ...


# ---------------------------------------------------------------------------
# One live run
# ---------------------------------------------------------------------------


class RunHandle:
    """A run this process supervises: its identity, its flag, its task.

    Returned by :meth:`RunManager.start` and deliberately thin — the handle is
    how a caller (a test, T5.2's cancel path, T8's resolver) reaches *this* run
    without going through a registry that may already have forgotten it.

    Not every per-run action belongs here, and T8.6's steering is the case that says so: a
    note is a `message` row the run reads at its own boundary, so the endpoint needs no handle
    and no live task — which is exactly why a note survives being queued while the run has no
    task in this process (a parked row resumed after a restart). An in-process queue reached
    through the handle would have silently dropped that case, and the drop would have been
    invisible: the write succeeds either way.
    """

    def __init__(self, identity: RunTarget, token: CancelToken) -> None:
        self.identity = identity
        self.run_id = identity.run_id
        self._token = token
        self._task: asyncio.Task[RunReport] | None = None
        self._report: RunReport | None = None

    @property
    def token(self) -> CancelToken:
        return self._token

    @property
    def task(self) -> asyncio.Task[RunReport] | None:
        """``None`` until the manager schedules the supervision coroutine."""
        return self._task

    @property
    def report(self) -> RunReport | None:
        """The terminal record; set before the task finishes, ``None`` while live."""
        return self._report

    @property
    def live(self) -> bool:
        return self._task is not None and not self._task.done()

    # —— manager-side wiring (internal by contract, not by underscore policing) ——

    def _attach(self, task: asyncio.Task[RunReport]) -> None:
        self._task = task

    def _set_report(self, report: RunReport) -> None:
        self._report = report

    def request_cancel(self, *, interrupt: bool = True) -> bool:
        """Fire the flag and, by default, interrupt the task.

        Returns whether a live task was *interrupted* — not whether the flag was
        delivered. The two differ for a cooperative cancel (``interrupt=False``),
        and :class:`CancelOutcome` must not claim an interruption the caller
        refused: the flag's effect is visible in the run's own terminal state,
        and ``requested`` covers the durable half.

        A handle that already carries a report is not interruptible either. The
        supervisor records the terminal state *before* its task returns, so there is a
        window where the row says "cancelled" and ``task.done()`` is still False — a
        second cancel arriving in it would call ``task.cancel()`` on a task that has
        already finished its work and report an interruption that changed nothing.
        Reading the report is how this layer knows the run is over without re-reading
        the row on the hot path.
        """
        self._token.fire()
        if self._task is None or self._task.done() or self._report is not None:
            return False
        if not interrupt:
            return False
        self._task.cancel()
        return True

    async def wait(self, *, timeout: float | None = None) -> RunReport:
        """Await this run's terminal record **without being able to cancel it**.

        ``asyncio.wait`` rather than ``gather``/``wait_for`` on purpose: those
        cancel the awaited task when the *waiter* is cancelled or times out, and a
        run must not die because a reader gave up (§7's "断开 ≠ 取消" binds an
        in-process waiter exactly as it binds a browser).
        """
        task = self._task
        if task is None:
            raise RuntimeError("run was never scheduled")
        done, _ = await asyncio.wait({task}, timeout=timeout)
        if not done:
            raise TimeoutError(f"run {self.run_id} still live after its wait timeout")
        report = self._report
        if report is None:
            # The task ended without supervision ever recording anything: it was
            # cancelled before it started, and the manager's done-callback sweep is
            # the only thing that can still give this run a record. Surface the
            # fact rather than invent a status here.
            raise RuntimeError(
                f"run {self.run_id} ended without a terminal record (sweep pending)"
            )
        return report


def _as_outcome(status: str) -> RunOutcome | None:
    """A terminal status as an enum member, or ``None`` for anything else.

    The DDL's CHECK makes a value outside the vocabulary impossible, and an
    active status is handled by the caller, so this is a totality guard rather
    than a branch expected to run: reading the row is the supervisor's last
    move, and raising here would replace a recorded run with a failed
    *supervisor*.
    """
    try:
        return RunOutcome(status)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# The supervisor
# ---------------------------------------------------------------------------


class RunManager:
    """In-process owner of run tasks (§3, ADR-014: one node, so a dict is the
    whole scheduler).

    Writes nothing itself except a run row's terminal status when the loop could
    not: the loop stays the single writer of a live run's history, and this class
    is what makes that promise survive a cancel, a crash and a restart.
    """

    def __init__(
        self,
        runs: RunRepo,
        *,
        events: RunEventBus | None = None,
        interrupts: InterruptRepo | None = None,
    ) -> None:
        """``events`` defaults to *no* terminal-event publishing — the row is the
        record, and a harness that only asserts rows should not need a bus.
        Production passes :class:`app.agent.sse.EventHub`, which is also the
        fan-out: the same call reaches a client watching the thread.

        ``interrupts`` is the T8.1 half of boot reconciliation: with it,
        :meth:`reclaim_dangling` expires overdue waits before sweeping, and the
        ``awaiting_input`` rows that still own a pending interrupt are kept.
        Without it, the sweep still keeps what the *repository* can see (the
        narrowing lives in the reclaim SQL, not here) — the parameter is only
        the sweeper it does not run, for harnesses that assert rows alone.
        """
        self._runs = runs
        self._events = events
        self._interrupts = interrupts
        self._live: dict[str, RunHandle] = {}
        #: Fire-and-forget diagnostics (orphan sweeps). Tracked so :meth:`drain`
        #: awaits them rather than letting the process exit mid-terminal-write.
        self._finalizers: set[asyncio.Task[None]] = set()

    # —— registry ——

    @property
    def live_ids(self) -> tuple[str, ...]:
        return tuple(self._live)

    def live(self, run_id: str) -> RunHandle | None:
        """The handle for a run supervised here, else ``None`` (finished, never
        started, or left dangling by a previous process)."""
        return self._live.get(run_id)

    def live_count(self, user_id: str | None = None) -> int:
        """Live runs, optionally for one user — the count T13.4's
        ``max_concurrent_runs`` gate needs and cannot get from the DB, because a
        ``running`` row is not proof of a live task (invariant #4 is exactly that
        gap)."""
        if user_id is None:
            return len(self._live)
        return sum(
            1
            for handle in self._live.values()
            if handle.identity.principal.user_id == user_id
        )

    # —— start / cancel ——

    async def start(self, spec: RunSpec) -> RunHandle:
        """Schedule one prepared run and return its handle.

        Fails fast, before any task exists, for the two wiring bugs that would
        otherwise be recorded against the wrong row: no run row (``NotFoundError``)
        and a row already terminal (``ConflictError``) — a run row is a record,
        and supervising one that has been written off would reopen it.
        """
        identity = spec.identity
        run_id = identity.run_id
        # Everything up to the reservation is synchronous, so the collision check
        # and the insertion cannot interleave with another start's.
        if run_id in self._live:
            raise ConflictError(f"run {run_id} is already supervised by this process")
        handle = RunHandle(identity, CancelToken())
        self._live[run_id] = handle
        try:
            run = await self._runs.get(identity.principal, run_id)
            if run is None:
                raise NotFoundError(f"run {run_id} does not exist")
            if run.status in RUN_TERMINAL:
                raise ConflictError(f"run {run_id} is already terminal ({run.status})")
            task = asyncio.create_task(
                self._supervise(handle, spec), name=f"run:{run_id}"
            )
            handle._attach(task)
            task.add_done_callback(self._make_done_callback(handle, spec))
        except BaseException:
            self._live.pop(run_id, None)
            raise
        return handle

    async def cancel(
        self, principal: Principal, run_id: str, *, interrupt: bool = True
    ) -> CancelOutcome:
        """The sanctioned way to cancel a run, whoever is asking.

        Order is the point: the durable bit is written first, so the fact exists
        even if the interruption cannot happen, and even for a row this process is
        not supervising (a ``pending`` row whose task died with an earlier
        process). Then a live task here gets the flag and, unless
        ``interrupt=False``, the interrupt. ``interrupt=False`` is the
        cooperative-only mode for a caller that would rather abandon an in-flight
        turn than cut it (M6's tool execution will have a real opinion about that;
        M4 has none).

        ``NotFoundError`` propagates for a foreign or missing run: cancellation
        is not allowed to probe for rows it cannot name (§8.2's predicate, not
        ours to loosen here).
        """
        flipped = await self._runs.request_cancel(principal, run_id)
        handle = self._live.get(run_id)
        interrupted = (
            handle.request_cancel(interrupt=interrupt) if handle is not None else False
        )
        if interrupted and handle is not None:
            # Give the interrupted task its own bounded chance to write the terminal row
            # before this call returns (docs/plan.md §13.2-Q11, face 2). Without it,
            # ``POST /runs/{id}/cancel`` answers ``status: "running"`` about a run it just
            # cancelled — because ``request_cancel`` interrupts the task and *returns*,
            # while the loop's ``except CancelledError`` writes the row some event-loop
            # ticks later, and any read that lands in between sees the old row. The
            # endpoint's own contract is that ``status`` describes the run, so the
            # response should not disagree with the act.
            #
            # Bounded and silent on purpose: the wait is a courtesy to the reader, not a
            # new guarantee. A run inside a long tool call may not reach a boundary before
            # the deadline, and the cancel is no less durable when that happens — the
            # flag is already written, and ``interrupted=True`` still says what this call
            # did. :meth:`RunHandle.wait` uses ``asyncio.wait`` rather than ``wait_for`` on
            # the task, so a client hanging up on this request cannot kill the run.
            with suppress(TimeoutError, RuntimeError):
                await handle.wait(timeout=DEFAULT_CANCEL_SETTLE_S)
        already_terminal = False
        if not flipped and not interrupted:
            # Both "already asked" and "already ended" answer False here, and the
            # difference is only in the row — read it once, on this rare branch.
            run = await self._runs.get(principal, run_id)
            already_terminal = run is not None and run.status in RUN_TERMINAL
        return CancelOutcome(
            run_id=run_id,
            requested=flipped,
            interrupted=interrupted,
            already_terminal=already_terminal,
        )

    # —— shutdown 机制 ——

    async def drain(
        self, *, grace_s: float = DEFAULT_DRAIN_GRACE_S, interrupt: bool = True
    ) -> DrainReport:
        """Let live runs reach a boundary, then stop them, and report.

        The mechanism T13.5's graceful-shutdown policy will call — not a policy of
        its own. It waits ``grace_s`` for the cooperative path (a run between
        turns, or finishing an answer, records its *real* outcome), interrupts the
        rest, and awaits the sweep tasks an unsupervised end spawns so no terminal
        write is left in flight when the process exits.
        """
        pairs: list[tuple[RunHandle, asyncio.Task[RunReport]]] = []
        for handle in list(self._live.values()):
            task = handle.task
            if task is not None:
                pairs.append((handle, task))
        waited: list[str] = []
        interrupted: list[str] = []
        still_live: list[str] = []
        stopping: list[asyncio.Task[RunReport]] = []
        settled: list[RunHandle] = []
        if pairs:
            _, pending = await asyncio.wait(
                [task for _, task in pairs], timeout=grace_s
            )
            unfinished = set(pending)
            for handle, task in pairs:
                if task not in unfinished:
                    waited.append(handle.run_id)
                    settled.append(handle)
                elif interrupt:
                    interrupted.append(handle.run_id)
                    settled.append(handle)
                    stopping.append(task)
                    handle.request_cancel()
                else:
                    # Refusing to interrupt means refusing to wait: report them as
                    # still supervised instead of hanging shutdown on a stream.
                    still_live.append(handle.run_id)
            if stopping:
                # An interrupted run still owes its terminal write (shielded, so a
                # second cancel cannot abandon it); waiting here is what makes
                # "this process exited without an active row" true.
                await asyncio.wait(stopping)
        await self._settle_finalizers()
        # Only the runs draining actually brought to an end are accounted for: a
        # run left live (`interrupt=False`) has no record yet, and calling that
        # "unrecorded" would report a hang as a lost write.
        reports: list[RunReport] = []
        unrecorded: list[str] = []
        for handle in settled:
            report = handle.report
            if report is None or report.status is None:
                unrecorded.append(handle.run_id)
            if report is not None:
                reports.append(report)
        return DrainReport(
            waited=tuple(waited),
            interrupted=tuple(interrupted),
            still_live=tuple(still_live),
            unrecorded=tuple(unrecorded),
            reports=tuple(reports),
        )

    async def retire(
        self,
        identity: RunTarget,
        *,
        status: RunOutcome = RunOutcome.FAILED,
        error_code: str,
    ) -> RunReport:
        """Record a terminal state for a run that will never have a task here.

        The one caller is :meth:`app.agent.assembly.RunAssembler.submit`: a run row
        is written before supervision can be refused (the user message has to carry
        the ``run_id`` §7's idempotent replay answers with), so a refusal leaves a
        row nobody supervises — and a ``pending`` row is the false live state
        invariant #4 forbids. Waiting for the next boot's
        :meth:`reclaim_dangling` would be the wrong remedy for a fact this process
        already knows.

        This is :meth:`_record` and nothing more, deliberately: the absorbing rule
        (a row that already reached a terminal state is not rewritten and not
        re-reported), the shielded write, and the terminal event only when this call
        is the one that wrote it. The report carries the row's own values, so a
        caller can tell "recorded" from "someone else had already recorded it".
        ``params_json`` is untouched — that is the loop's audit snapshot, not this
        layer's; the audit lives in ``error_code`` and the event's
        ``terminal_by`` note.
        """
        if identity.run_id in self._live:
            raise ConflictError(
                f"run {identity.run_id} is supervised here; it retires itself"
            )
        return await self._record(
            identity, status, TerminalBy.ASSEMBLY, error_code=error_code
        )

    # —— boot 对账 ——

    async def reclaim_dangling(
        self, *, error_code: str = PROCESS_RESTARTED
    ) -> ReclaimReport:
        """Turn every active row the previous process left behind into a recorded
        failure, then say so on the event stream.

        Call it **before serving** (the lifespan does), and before any
        :meth:`start`: runs supervised *here* are excluded by id, because a live
        task owns its row (invariant #1) and a sweep must not stamp a run while it
        is working. Calling it twice is safe: the second call reclaims nothing
        (it will re-report kept rows — keeping is a state, not a transition).

        Why an `awaiting_input` row may now be spared (T8.1's narrowing of
        T4.5's blanket rule). §3 invariant #4 promises an interrupted run
        survives a restart — and since M8 the promise has a *witness*: a
        pending ``interrupt`` row is the durable half of the wait, so
        ``awaiting_input`` + pending ask is precisely the resumable state, and
        stamping it ``failed`` would be the service destroying its own
        invariant. What stays unspared is everything the witness cannot
        vouch for: the other two active states, and an ``awaiting_input``
        whose asks are answered, expired, or never existed. The bound on the
        kept side is ``expire_overdue``, run **first**: a wait whose deadline
        passed while the process was dead expires now, and its run falls back
        into the ordinary dangling case in this same sweep — a kept row is a
        live question, never an expired one held open forever (the
        permanently-awaiting failure M4 named as worse than ``failed``).

        Expired-at-boot interrupts are **logged, not evented**: their runs'
        terminal events (if they become terminal here) carry the story, a
        process that just restarted has no live subscribers, and reconnecting
        clients re-read ``GET /interrupts`` anyway (T8.5's badge is a fetch,
        not a memory). Per-run events for reclaimed rows are appended with
        that run's **own** user id as the principal, because the event
        repository checks the ownership of the run it writes for and at boot
        the only witness to a foreign run's death is its row. That is
        process-level reporting, not a user-reachable read: the 防呆 lives in
        the routers, and no router reaches this method or the sweeper (guarded
        by a test in :mod:`tests.unit.test_agent_runner`).
        """
        expired: tuple[str, ...] = ()
        if self._interrupts is not None:
            overdue = await self._interrupts.expire_overdue()
            expired = tuple(row.id for row in overdue)
            if overdue:
                _logger.warning(
                    "expired %d overdue interrupt(s) at boot",
                    len(overdue),
                    extra={
                        "interrupt_ids": list(expired),
                        "error_code": error_code,
                    },
                )
        rows, kept_rows = await self._runs.reclaim_active(
            error_code=error_code, exclude=tuple(self._live)
        )

        def noted(run: Run) -> ReclaimedRun:
            return ReclaimedRun(
                run_id=run.id,
                thread_id=run.thread_id,
                user_id=run.user_id,
                found_status=run.status,
                turn_count=run.turn_count,
                config_version=run.config_version,
            )

        reclaimed: list[ReclaimedRun] = []
        failures = 0
        for run in rows:
            owner = Principal(run.user_id)
            identity = RunTarget(
                principal=owner, thread_id=run.thread_id, run_id=run.id
            )
            reclaimed.append(noted(run))
            published = await self._publish_terminal(
                identity=identity,
                status=RunOutcome.FAILED,
                error_code=error_code,
                notes=(NOTE_BOOT_RECLAIM, f"found_status:{run.status}"),
                details={"found_status": run.status, "turns_at_death": run.turn_count},
            )
            if not published:
                failures += 1
        # T10.3: a reclaimed run must not leave a live question behind. The sweep no longer
        # *keeps* a subagent's wait (:meth:`app.db.runs.RunRepo.reclaim_active` asks for
        # ``parent_run_id IS NULL``, because a child has no conversation to return to and no
        # rebuild path), so a stamped child can be the first time this process notices the row
        # it parked on. Leaving that row ``pending`` would be the permanently-awaiting state
        # M4 named — a card the badge counts, a dialog can answer, and no waiter that could
        # ever adopt it. For a root run this is a no-op by construction: a pending ask is
        # precisely what kept it out of ``rows``.
        cancelled: tuple[str, ...] = ()
        if self._interrupts is not None and rows:
            cancelled = tuple(
                await self._interrupts.cancel_pending_for_runs(
                    [run.id for run in rows if run.parent_run_id is not None]
                )
            )
            if cancelled:
                _logger.warning(
                    "cancelled %d interrupt(s) whose run was reclaimed at boot",
                    len(cancelled),
                    extra={
                        "interrupt_ids": list(cancelled),
                        "error_code": error_code,
                    },
                )
        kept = tuple(noted(run) for run in kept_rows)
        if reclaimed:
            _logger.warning(
                "reclaimed %d dangling run(s) at boot",
                len(reclaimed),
                extra={"error_code": error_code, "run_count": len(reclaimed)},
            )
        if kept:
            # The keep must be as greppable as the stamp: an operator staring
            # at one surviving `awaiting_input` row needs the boot log to have
            # already said it is a wait, not a missed reclaim.
            _logger.warning(
                "kept %d awaiting_input run(s) at boot for pending interrupts",
                len(kept),
                extra={
                    "run_ids": [row.run_id for row in kept],
                    "expired_interrupts": list(expired),
                },
            )
        return ReclaimReport(
            runs=tuple(reclaimed),
            error_code=error_code,
            event_failures=failures,
            kept=kept,
            expired_interrupts=expired,
            cancelled_interrupts=cancelled,
        )

    # —— supervision ——

    async def _supervise(self, handle: RunHandle, spec: RunSpec) -> RunReport:
        """Run one procedure under the supervisor's own error handling.

        Every path sets ``handle.report`` before finishing, so :meth:`wait` and
        :meth:`drain` can answer "what did this run become" without racing the
        registry.
        """
        deps = self._deps_with_cancel(handle, spec.deps)
        try:
            result = await run_turns(
                deps,
                identity=spec.identity,
                history=spec.history,
                resume=spec.resume,
            )
        except asyncio.CancelledError:
            report = await self._record(
                spec.identity, RunOutcome.CANCELLED, TerminalBy.CANCEL
            )
            handle._set_report(report)
            raise
        except Exception as exc:  # noqa: BLE001 - end of the line, see docstring
            report = await self._handle_crash(spec.identity, exc)
            handle._set_report(report)
            return report
        report = await self._confirm(spec.identity, result)
        handle._set_report(report)
        return report

    async def _handle_crash(self, identity: RunTarget, exc: Exception) -> RunReport:
        """Log the evidence, then make sure the row is a record.

        The two exceptions the loop raises *instead* of recording — a vanished run
        row and a run/snapshot disagreement refused at its boundary — arrive here
        with the row still active, which is the case this handler exists for.
        ``ProviderError``, ``ModelStreamError``, ``ContextError`` and every other
        designed failure were the loop's to classify and are already recorded;
        finding a terminal row here is normal and changes nothing.
        """
        _logger.error(
            "run supervision crashed: %s",
            type(exc).__name__,
            exc_info=exc,
            extra={"run_id": identity.run_id, "error_type": type(exc).__name__},
        )
        # A `NotFoundError` from the loop means the row itself is gone: `_stamp`
        # reads nothing, writes nothing, and the report says so with
        # ``status=None`` — the log line above is then the whole record.
        return await self._record(
            identity,
            RunOutcome.FAILED,
            TerminalBy.CRASH,
            error_code=INTERNAL_ERROR,
            exception_type=type(exc).__name__,
        )

    def _make_done_callback(
        self, handle: RunHandle, spec: RunSpec
    ) -> Callable[[asyncio.Task[RunReport]], None]:
        """Drop the registry entry, and sweep a task that ended unsupervised."""

        def _done(task: asyncio.Task[RunReport]) -> None:
            self._live.pop(handle.run_id, None)
            if task.cancelled():
                # Cancellation *before* the coroutine ran: the row still has no
                # owner and nothing else will ever give it a terminal state.
                if handle.report is None:
                    self._sweep_orphan(handle, spec)
                return
            exception = task.exception()
            if exception is not None:  # pragma: no cover - supervision swallows
                _logger.error(
                    "run supervision escaped its own handler",
                    exc_info=exception,
                    extra={"run_id": handle.run_id},
                )

        return _done

    def _sweep_orphan(self, handle: RunHandle, spec: RunSpec) -> None:
        """Record a terminal state for a task that died before supervision.

        Cannot be awaited from a done-callback, so it runs as a tracked background
        task (see :attr:`_finalizers`) that :meth:`drain` waits for.
        """
        task = asyncio.create_task(
            self._sweep_orphan_async(handle, spec), name=f"run-sweep:{handle.run_id}"
        )
        self._finalizers.add(task)
        task.add_done_callback(self._finalizers.discard)

    async def _sweep_orphan_async(self, handle: RunHandle, spec: RunSpec) -> None:
        report = await self._record(
            spec.identity, RunOutcome.CANCELLED, TerminalBy.SWEEP
        )
        handle._set_report(report)

    def _deps_with_cancel(self, handle: RunHandle, deps: LoopDeps) -> LoopDeps:
        """Compose the in-process token with the caller's cancel probe.

        Cheap authority first, then the durable one: a token fires the instant
        ``cancel()`` is called and costs no read, while an injected probe — or the
        loop's own default read of ``run.cancel_requested``, which is *restored*
        here rather than dropped — keeps honouring a bit written by anyone else
        (an ops script, a T8 resume that flags before scheduling). Replacing the
        default with the token alone would make a cancel that bypassed this
        manager invisible to a run until the process restarted, which is the kind
        of silent difference this layer should not be able to create.
        """
        outer = deps.cancel
        principal, run_id = handle.identity.principal, handle.run_id

        async def check() -> bool:
            if handle.token.requested:
                return True
            if outer is not None:
                return await outer()
            run = await self._runs.get(principal, run_id)
            return bool(run and run.cancel_requested)

        return replace(deps, cancel=check)

    # —— 终态写与事件 ——

    async def _confirm(self, identity: RunTarget, result: LoopResult) -> RunReport:
        """The loop reported a terminal state; check the row agrees.

        Usually a read with nothing to do, and not decoration: a loop that returns
        without a durable row (its own best-effort terminal write having failed)
        would otherwise leave a ``running`` row next to a happy caller — the exact
        false state invariant #4 forbids.
        """
        try:
            run = await self._runs.get(identity.principal, identity.run_id)
        except Exception as exc:  # deliberately blind: the write side is settled
            # Nothing can be read and nothing can be written: report the loop's
            # own claim as *unverified* rather than crashing the supervisor. The
            # row, if it is still active, becomes the next boot's reclaim case.
            _logger.error(
                "run record could not be read after supervision ended",
                exc_info=exc,
                extra={"run_id": identity.run_id, "error_type": type(exc).__name__},
            )
            return RunReport(
                run_id=identity.run_id,
                status=None,
                terminal_by=TerminalBy.LOOP,
                error_code=result.error_code,
                result=result,
                exception_type=type(exc).__name__,
            )
        if run is not None and run.status in RUN_ACTIVE:
            return await self._record(
                identity,
                result.status,
                TerminalBy.SWEEP,
                error_code=result.error_code,
                result=result,
            )
        return RunReport(
            run_id=identity.run_id,
            status=None if run is None else _as_outcome(run.status),
            terminal_by=TerminalBy.LOOP,
            error_code=run.error_code if run is not None else result.error_code,
            result=result,
        )

    async def _record(
        self,
        identity: RunTarget,
        status: RunOutcome,
        by: TerminalBy,
        *,
        error_code: str | None = None,
        result: LoopResult | None = None,
        exception_type: str | None = None,
    ) -> RunReport:
        """Write the terminal state if, and only if, the row is still active.

        Shielded for the loop's own reason: a second cancellation must not
        interrupt *this* await, and a row left active because someone cancelled
        twice is the failure this layer exists to prevent. Read-then-write is not
        a lock — the repository's absorbing rule is the arbiter, so a concurrent
        terminal write either matches what we were about to write (idempotent) or
        wins and raises :class:`ConflictError`, which is the outcome we wanted.
        If the write itself raises, nothing is claimed: the report carries no
        status, the failure is logged with its traceback, and the row becomes the
        next boot's reclaim case rather than an unhandled task exception.
        """
        try:
            run, wrote = await asyncio.shield(self._stamp(identity, status, error_code))
        except Exception as exc:  # deliberately blind: see the docstring's last line
            # The terminal write itself failed (a closed or broken database, not a
            # disagreement about the state). Reporting a status we did not write
            # would be worse than reporting none: the row stays whatever it is, and
            # the next boot's :meth:`reclaim_dangling` is what makes that
            # survivable. Swallowing here also keeps the *original* exception's
            # report from being replaced by an unhandled one in the task.
            _logger.error(
                "terminal write failed for a run being supervised here",
                exc_info=exc,
                extra={"run_id": identity.run_id, "error_type": type(exc).__name__},
            )
            return RunReport(
                run_id=identity.run_id,
                status=None,
                terminal_by=by,
                error_code=error_code,
                result=result,
                # The caller's evidence wins: the crash's class name is the
                # diagnostic, and the write failure's is in the log line above.
                exception_type=exception_type or type(exc).__name__,
            )
        # A row that was already terminal is *not* re-reported: the loop (or an
        # earlier process's sweep) owns that record and its events, and a second
        # `run.failed` on the same stream would be a contradiction, not a
        # confirmation. `terminal_by` and `error_code` therefore describe the row
        # of record, and `by` survives only in the note/diagnostics.
        if wrote:
            await self._publish_terminal(
                identity=identity,
                status=status,
                error_code=error_code,
                notes=(NOTE_SUPERVISOR_STAMP, f"terminal_by:{by.value}"),
                details={"error_type": exception_type} if exception_type else None,
            )
        return RunReport(
            run_id=identity.run_id,
            status=None if run is None else _as_outcome(run.status),
            terminal_by=by if wrote else TerminalBy.RECORDED_ELSEWHERE,
            error_code=run.error_code if run is not None else None,
            result=result,
            exception_type=exception_type,
        )

    async def _stamp(
        self, identity: RunTarget, status: RunOutcome, error_code: str | None
    ) -> tuple[Run | None, bool]:
        """Read, then write-on-need. Returns the row as it now stands (``None``
        when there is no row to stand) and whether this call is the one that
        recorded it."""
        run = await self._runs.get(identity.principal, identity.run_id)
        if run is None:
            return None, False
        if run.status in RUN_TERMINAL:
            return run, False
        try:
            after = await self._runs.set_status(
                identity.principal,
                identity.run_id,
                status.value,
                error_code=error_code,
            )
        except ConflictError:
            # Raced with the loop's own terminal write: the state we came to
            # guarantee holds, but someone else wrote it.
            loser = await self._runs.get(identity.principal, identity.run_id)
            return (loser if loser is not None else run), False
        except NotFoundError:  # pragma: no cover - get() answers None, not raises
            return None, False
        return after, True

    async def _publish_terminal(
        self,
        *,
        identity: RunTarget,
        status: RunOutcome,
        error_code: str | None,
        notes: Sequence[str],
        details: Mapping[str, Any] | None = None,
    ) -> bool:
        """Append the terminal event(s) for a state the supervisor stamped.

        Best-effort by the loop's rule — the row is already a record, and a broken
        bus must not make a caller believe otherwise. Returns whether anything was
        published (``False`` when no bus is wired or every append failed).
        """
        if self._events is None:
            return False
        turns = 0
        run = await self._runs.get(identity.principal, identity.run_id)
        if run is not None:
            turns = run.turn_count
        payload: dict[str, Any] = {
            "status": status.value,
            "turns": turns,
            "source": "supervisor",
            "notes": list(notes),
        }
        if error_code is not None:
            payload["error_code"] = error_code
        if details:
            payload["details"] = dict(details)
        events: list[tuple[EventType, dict[str, Any]]] = [
            (_TERMINAL_EVENT[status], payload)
        ]
        if status is not RunOutcome.COMPLETED:
            # §7's ERROR signal, so a client watching only `error` learns why
            # without knowing the failed/cancelled vocabulary (the loop's shape).
            events.append(
                (
                    EventType.ERROR,
                    {
                        "code": error_code or "cancelled",
                        "message": SUPERVISOR_MESSAGES.get(
                            error_code or "",
                            "The run was cancelled."
                            if status is RunOutcome.CANCELLED
                            else "The run failed.",
                        ),
                        "turns": turns,
                        "source": "supervisor",
                    },
                )
            )
        published = False
        for event_type, body in events:
            try:
                await self._events.emit(
                    principal=identity.principal,
                    run_id=identity.run_id,
                    thread_id=identity.thread_id,
                    event_type=event_type,
                    payload=body,
                )
                published = True
            # Deliberately blind: a reporting failure must not reclassify a run
            # that is already recorded (the loop's `_best_effort` rule, §8.6).
            except Exception as exc:
                _logger.warning(
                    "terminal event %s could not be published",
                    event_type.value,
                    exc_info=exc,
                    extra={"run_id": identity.run_id, "event_type": event_type.value},
                )
        return published

    async def _settle_finalizers(self) -> None:
        """Await the tracked diagnostics tasks (see :attr:`_finalizers`)."""
        while self._finalizers:
            pending = list(self._finalizers)
            await asyncio.gather(*pending, return_exceptions=True)
            self._finalizers.difference_update(pending)


__all__ = [
    "DEFAULT_DRAIN_GRACE_S",
    "NOTE_BOOT_RECLAIM",
    "NOTE_SUPERVISOR_STAMP",
    "PROCESS_RESTARTED",
    "CancelOutcome",
    "CancelToken",
    "DrainReport",
    "ReclaimReport",
    "ReclaimedRun",
    "RunEventBus",
    "RunHandle",
    "RunManager",
    "RunReport",
    "RunSpec",
    "TerminalBy",
]
