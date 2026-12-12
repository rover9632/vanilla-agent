"""Executing what the registry allows (docs/plan.md T6.2; §4).

:class:`ToolDispatcher` implements :class:`app.tools.base.ToolRunner` — the seam
:class:`app.agent.loop.LoopDeps` accepts as ``tools``, and T6.8 is what wires the
two together (the loop keeps its own re-export of the seam types).
It owns everything between "the model asked for a call" and "the history has an
answer for it": argument validation (delegated to the registry), the permission
seam (M7 fills it), the HITL wait an ``ask`` parks on (M8, see below), the
per-tool timeout, result truncation and artifact spill, and the ``tool_call``
audit row.

The approval wait
-----------------
Since T8.2 an ``ask`` decision is not an answer, it is a *pause*, and this layer is
where the pause happens — not inside the gate. The gate is a pure function of the run's
snapshot (invariant #6 and T7.3's isolation acceptance), while waiting needs the call's
row: park it in ``pending`` before :meth:`ToolCallRepo.mark_running`, restore it to
``running`` on an approval, close it as ``denied`` on a refusal or an expiry, and hand
the human's elapsed attention back to the loop as :attr:`ToolOutcome.waited_ms` so the
run's wall clock is not billed for somebody else's thinking time.

The interactive wait (T8.3)
---------------------------
``ask_user`` is the other kind of pause, and it is *not* handled here: a tool whose
execution is a question runs inside :meth:`ToolDispatcher._invoke`, so its wait belongs to
the handler and the channel on ``ctx.questions``. Two concessions follow from that, both of
them this file's business:

* a ``self_bounded`` spec is invoked **without** ``asyncio.timeout`` — see
  :attr:`app.tools.base.ToolSpec.self_bounded` for the racing-clocks argument it avoids;
* the human span a handler reports (``ToolResult.metadata["waited_ms"]``) is subtracted from
  ``tool_call.duration_ms`` and refunded through :attr:`ToolOutcome.waited_ms`, because a
  resumed run can adopt an answer that waited half an hour while executing for milliseconds.

The row-lifecycle difference is visible in the trace: an approval parks a row in
``pending`` (nothing began), a question parks it in ``running`` (waiting *is* the work).
No fourth status was invented for that, and ``mark_running``'s CAS keeps its meaning via
the narrower :meth:`app.db.tool_calls.ToolCallRepo.reassert_running`.

The mode switch (T8.4) is a third wait and, like the question, it lives in the handler:
``exit_plan_mode`` parks on a ``plan_approval`` interrupt through ``ctx.plans``, and
``enter_plan_mode`` does not wait at all (switching a thread *stricter* needs nobody).
Nothing in this file changes for either, which is the point of having built the seam the
way T8.2/T8.3 did — with one exception worth naming, because it is where plan differs from
permission: **the approval's effect is applied by the answer, not by the run**. A permission
``ask`` unblocks the call that is parked here, so the dispatcher is the natural place to
notice. A mode switch changes what *later, different* calls may do, so its author is
:mod:`app.hitl.plans` on the resolve path (and the same module on adoption, after a
restart), and this layer only measures the pause and refunds it like any other human wait.

What it deliberately does *not* own
-----------------------------------
* **Events.** The loop emits every ``tool_call.*`` frame (:mod:`app.agent.loop`
  emits ``started``/``args_delta`` as it parses the assistant turn and
  ``completed``/``failed`` when the batch is answered). Two writers for one event
  family would need an ordering argument to defend, and there is none worth having.
  The approval's own two frames (``interrupt.raised``/``interrupt.resolved``) belong to
  :mod:`app.hitl.interrupts` for the same reason: they describe the wait, not the call.
* **History.** The loop writes the ``role='tool'`` message part (single-writer
  rule, §3 invariant #1). The dispatcher's rows are the *audit* of the call; the
  message part is the model's memory of it. They agree because both come from the
  same ``ToolOutcome``.
* **Whether a tool may run.** That was decided when the registry built this
  generation (T6.1). The dispatcher reads the registry's four answers and obeys.
* **What an approval means.** The engine words the question
  (:class:`PermissionAsk`), the HITL channel decides what a card shows and which answer
  unlocks what (:class:`app.hitl.permission.PermissionApprovals`); this file only
  measures the pause and records its outcome.

Scheduling
----------
``concurrency_safe`` is the *only* scheduling input: calls are walked in model
order and each maximal run of safe calls becomes one concurrently-executed
segment, while an unsafe call forms a segment of one. Segments are awaited in
order, so a write never overlaps a read that the model placed before or after it
— which is the property that actually matters, and it needs no second authority
in ``kind``/``destructive`` (those describe the call to humans and the permission
engine, not the scheduler). Two flags deciding concurrency would eventually
disagree, and the disagreement would look like a torn file.

Failures are outcomes, exceptions are bugs
------------------------------------------
A nonexistent tool, a disabled tool, malformed arguments, a timeout, a handler
that returned ``ok=False``, a handler that raised an ordinary error — all become
``ToolOutcome(ok=False)`` with model-facing text, because a tool-use loop recovers
by reading. :class:`app.tools.base.ToolContractError` is the exception: that means
a handler produced a value our own contract forbids, so the row is stamped first
(§4's "行是记录") and the error is re-raised for the supervisor's traceback
(invariant from T4.4: our bug must survive to the log, not become a tool result).
Cancellation is never converted: ``CancelledError`` propagates (invariant #3), and
each in-flight row is closed as ``cancelled`` on the way out.
"""

from __future__ import annotations

import asyncio
import dataclasses
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal, Protocol

from app.agent.model import ModelToolCall
from app.config.snapshot import ConfigSnapshot
from app.core.clock import Clock, get_clock
from app.core.errors import NotFoundError
from app.core.principal import Principal
from app.db._common import EntityId
from app.db.artifacts import ArtifactRecord, ArtifactTooLargeError
from app.db.tool_calls import ToolCallRepo
from app.tools.base import (
    ArgsCode,
    ArgsOutcome,
    ToolContext,
    ToolContractError,
    ToolFailure,
    ToolOutcome,
    ToolResult,
    ToolSpec,
    truncate_text,
)
from app.tools.builtin.ask import QuestionChannel
from app.tools.builtin.plan import PlanChannel
from app.tools.builtin.task import TaskChannel
from app.tools.registry import ToolRegistry
from app.workspace.paths import WorkspacePaths

__all__ = [
    "ERROR_MESSAGE_MAX_CHARS",
    "Approval",
    "ApprovalChannel",
    "ArtifactWriter",
    "GateDecision",
    "PermissionAsk",
    "PlanChannel",
    "QuestionChannel",
    "TaskChannel",
    "ToolDispatcher",
    "ToolGate",
    "truncate_text",
]

#: ``tool_call.error_message`` is a trace field read one row at a time, so it is
#: bounded — a handler that raised with a 200 KB payload would otherwise be
#: re-stored per row (the model-facing text is bounded separately, by the result
#: cap itself).
ERROR_MESSAGE_MAX_CHARS: Final = 1000

#: The truncation marker's promise to the model. ``app.agent.context`` renders the
#: same idea for a part whose content is absent (§4), and the file-tool hint is
#: what makes the artifact reachable instead of merely mentioned.
_SPILL_MARKER: Final = (
    "\n…[{omitted} bytes omitted of {total}; full output stored as artifact "
    "{artifact_id}; read it with the file tools]"
)
_SPILL_MARKER_UNSTORED: Final = (
    "\n…[{omitted} bytes omitted of {total}; the full output could not be stored]"
)


@dataclass(frozen=True)
class PermissionAsk:
    """The gate's question, in the shape the dispatcher can hand on.

    A seam type, not the wire record: what the approval dialog shows is
    :class:`app.hitl.prompts.PermissionPrompt`, and the conversion lives there
    (:func:`app.hitl.prompts.permission_prompt`). The split is forced by a rule worth
    stating rather than routing around — :mod:`app.tools` may not import the runtime it
    serves (a guard case in ``tests/unit/test_tools_registry.py`` scans every module in
    the package, ``TYPE_CHECKING`` blocks included), so the dispatcher's vocabulary cannot
    name a HITL model even for an annotation. What the two types share is only field
    names, and each is described once: this object says what the *decision* contained, the
    prompt says what a *user is shown*.

    No configuration identity is anywhere in here (§13-D6): the fields are the mechanism
    sentence (``reason``, carrying the rule's ``note`` and pattern), the call's own
    subject (``target``), and the scope the engine would remember (``grant_pattern``).
    """

    #: The tool being asked about — ``tool_call.tool_name``, the same string the card
    #: already shows for a call that ran.
    tool: str
    #: ``tool_call.kind`` vocabulary: what class of effect is on the table.
    kind: str
    #: The permission principal the engine decided with (:attr:`app.permissions.types.
    #: PermissionResult.target`). ``None`` means the tool declares no target, which is
    #: why a ``session`` scope is then not on offer.
    target: str | None = None
    #: The run's mode, by name. Explains a re-ask the card cannot otherwise account for.
    mode: str = ""
    #: The engine's sentence for the layer that answered (§13-D6's discipline).
    reason: str = ""
    #: The pattern a ``session`` approval would be remembered as, or ``None``.
    grant_pattern: str | None = None
    #: Which scope the engine considers expressible (T7.4): ``session`` requires a
    #: pattern, and an offer that cannot be honored would earn a second prompt.
    suggested_grant: Literal["once", "session"] | None = None


@dataclass(frozen=True)
class GateDecision:
    """M7's answer for one call, in the shape T6.2 can already persist.

    All three effects exist since T7.3 (:class:`app.permissions.engine.
    PermissionEngine`). Since T8.2 an ``ask`` is no longer terminally refused:
    it is handed to :class:`ApprovalChannel`, which parks the call's
    ``pending`` row on an interrupt while a human answers, and this object's
    ``ask`` payload is what that wait shows them. The row vocabulary did not
    change for the upgrade — ``permission_effect`` still records *ask* (which
    is the question the rule asked) while ``grant_scope`` records what the
    answer was worth, and no fourth status or failure code was invented (§6
    audit: one fact, one column).

    ``ask`` is present exactly when ``effect == "ask"``: an allow that a session
    grant answered has nothing to show anybody, and a dialog that rendered a
    prompt for a call that never asked would be a second, quieter approval flow
    around the engine. The check is in :meth:`__post_init__` rather than in prose.
    """

    effect: Literal["allow", "deny", "ask"]
    reason: str = ""
    #: ``config/permissions.yaml:12``-shaped evidence (§6: evidence only, never
    #: a foreign key back to a writable rule row — ADR-015). This is the one field
    #: on this object that is *not* user-visible: §13-D6 keeps the configuration's
    #: identity in the ``tool_call`` column and out of every prompt, event and
    #: model-facing sentence.
    rule_source: str | None = None
    grant_scope: Literal["once", "session", "none"] | None = None
    #: The question this decision asks, present exactly when ``effect == "ask"`` (the
    #: check is in :meth:`__post_init__`). The dispatcher never reads a field of it — it
    #: hands the whole object to its :class:`ApprovalChannel`, which decides what a human
    #: is shown. Keeping it opaque is what lets :mod:`app.tools` stay import-clean.
    ask: PermissionAsk | None = None

    def __post_init__(self) -> None:
        if (self.effect == "ask") != (self.ask is not None):
            raise ValueError(
                f"GateDecision carries an ask prompt for a {self.effect!r} "
                "decision: only a question has a question to show"
            )


@dataclass(frozen=True)
class _Registration:
    """One call's ``tool_call`` row: its id, or the outcome that replaces it.

    Private and one-use because it crosses exactly one method pair in this file. The
    invariant the rest of :meth:`ToolDispatcher._execute` relies on: ``row_id`` and
    ``outcome`` are set on opposite branches — a call with no row is a call that already
    has its answer, and a call with a row will get one written before it returns.
    """

    row_id: int | None
    outcome: ToolOutcome | None = None


class ArtifactWriter(Protocol):
    """The one capability of :class:`app.db.artifacts.ArtifactStore` the spill path
    needs.

    Stated as a protocol for the same reason ``ModelClient`` and ``ToolRunner`` are:
    the dispatcher's job is "put these bytes somewhere durable and give me an id",
    and a test that has to build a real store (migrations, a data dir) to prove that
    a *failed* spill degrades quietly is testing the database, not the dispatcher.
    """

    async def put(
        self,
        principal: Principal,
        data: bytes,
        *,
        kind: str,
        run_id: EntityId | None = None,
        media_type: str | None = None,
        filename: str | None = None,
    ) -> ArtifactRecord: ...


class ToolGate(Protocol):
    """The narrow permission seam (docs/plan.md T6.2's ``TODO(M7)``).

    Called after arguments validate and before the handler runs, once per call.
    :class:`app.permissions.engine.PermissionEngine` (T7.3) is the implementation
    the assembly injects; ``None`` remains a legal construction (unit harnesses,
    and any build that chooses to run ungated) meaning this dispatcher executes
    everything the registry offered, with the row recording ``permission_effect``
    NULL so a later reader can tell "no engine" from "an engine said allow" —
    those are different facts, and conflating them would make the audit trail
    lie about a thing it did not check.
    """

    async def decide(
        self, ctx: ToolContext, spec: ToolSpec, args: Mapping[str, Any]
    ) -> GateDecision: ...


@dataclass(frozen=True)
class Approval:
    """One human answer, as the dispatcher needs it (T8.2).

    Four facts and no mechanism: *whether* the call may run, *what the answer is
    worth* (so ``tool_call.grant_scope`` records the truth the row already tells —
    ``once`` is not a gate decision, it is this call only), *why* it may not (the
    model-readable sentence, authored where the audience rule lives), and *how long
    a person took*.

    ``waited_ms`` is not decoration. ``run.wall_clock_s`` defaults to 1800 and so does
    the interrupt's own timeout, so billing human attention to the run's clock would
    make a slow approval kill the run it was asked about — the same reasoning T6.2
    applied to ``tool_call.duration_ms``, which measures execution and never the wait
    before it.
    """

    approved: bool
    scope: Literal["once", "session"] | None = None
    reason: str = ""
    waited_ms: int = 0


class ApprovalChannel(Protocol):
    """The one capability :class:`ToolDispatcher` needs to park an ``ask`` (T8.2).

    Stated as a protocol for the same reason :class:`ToolGate` and
    :class:`ArtifactWriter` are: the dispatcher's job is "this call needs an answer
    before it runs — get one, and tell me how long it took", and a test that had to
    build a database, an event bus and a grant store to ask that question would be
    testing M8, not scheduling one call.

    The implementation is :class:`app.hitl.permission.PermissionApprovals`. Two of
    these arguments exist only to be *recorded*: ``thread_id``/``run_id`` live on
    ``ctx`` (ownership is the repo's run JOIN, §8.2), and ``tool_call_id`` is the row
    this wait hangs off — the key that lets a resumed run adopt an answer that arrived
    while its waiter was dead.

    Contract: runs **inside the run's task**, raises :class:`asyncio.CancelledError` if
    the run is cancelled while parked (the wait is an intent, never a result —
    invariant #3), and never returns ``approved=True`` for a call the gate denied.

    ``remember`` says whether the answer may be **remembered** (T10.3). ``True`` is the
    run the user is talking to: the card may offer the ``session`` scope the engine
    suggested. ``False`` is a **subagent's** ask — same human, same thread, but a yes
    given for a delegated sub-task must not widen the run that delegated it, so the
    question is written with no ``grant_pattern`` and ``once`` is the only offer. It is a
    channel argument rather than a second channel implementation because everything else
    about the wait must be identical (one owner of the row-first/grant-second order, of
    the audience rules, of the refusal text), while this one difference must be
    unrepresentable on the child's rows.
    """

    async def await_approval(
        self,
        *,
        ctx: ToolContext,
        spec: ToolSpec,
        decision: GateDecision,
        tool_call_id: int | None,
        remember: bool = True,
    ) -> Approval: ...


def _clamp_text(value: str, limit: int) -> str:
    return value if len(value) <= limit else value[:limit] + "…"


def _human_wait_ms(metadata: Mapping[str, Any]) -> int:
    """The wait a handler reports in ``metadata["waited_ms"]``, or 0.

    The convention (T8.3) is that an interactive tool — whose execution *is* a human wait —
    reports the interrupt row's own span (``created_at`` to ``resolved_at``), because that
    number survives a restart and a monotonic clock does not. So it is deliberately **not**
    bounded by the span this call measured: a resumed run adopting an answer spent
    milliseconds executing a wait that held the run for half an hour, and clamping to the
    measurement would be the one case the refund exists for. The trust boundary is the same
    as T8.2's — :class:`Approval.waited_ms` also arrives from the channel unclamped — and
    only non-integers and negatives are dropped, so a mis-reporting handler can cost itself a
    refund but never invent budget the run did not have.
    """
    raw = metadata.get("waited_ms")
    if not isinstance(raw, int) or isinstance(raw, bool) or raw < 0:
        return 0
    return raw


def _failure_text(name: str, reason: str) -> str:
    """One model-facing sentence per refused call.

    Text the model can act on, not a stack trace: naming the tool and the reason
    is what makes the next turn do something different (and every tool result is
    re-sent for the rest of the thread, so brevity is a runtime cost, not a style
    preference).
    """
    return f"tool {name} was not run: {reason}"


def _args_failure_code(code: ArgsCode) -> ToolFailure:
    """Project an :data:`app.tools.base.ArgsCode` onto the failure taxonomy.

    Total by construction rather than by trust: ``"ok"`` cannot reach a refusal,
    but reading it as one would put ``code=None`` on a failed call, and the point
    of the field is that a card never has to render a failure it cannot name. The
    two vocabularies share their three lookup names (``ToolFailure`` nests
    ``LookupFailure``), so this is a narrowing check, not a translation table.
    """
    if code != "ok":
        return code
    return "args_invalid"


def _evidence(decision: GateDecision | None) -> dict[str, Any]:
    """The permission columns for a call that ran.

    ``permission_effect`` stays NULL when there was no gate at all, and is
    ``'allow'`` when one said yes. Those are different facts — a trace that cannot
    tell "nothing checked this" from "something checked this and let it through"
    would make M7's rollout invisible in exactly the rows it exists to audit.
    """
    if decision is None:
        return {}
    return {
        "permission_effect": decision.effect,
        "rule_source": decision.rule_source,
        "grant_scope": decision.grant_scope,
    }


class ToolDispatcher:
    """Runs one run's tool calls (implements :class:`app.tools.base.ToolRunner`).

    Constructed per run by the assembly (T6.8) and holding that run's snapshot —
    invariant #6 again: a reload mid-run changes neither the registry nor what the
    handlers read from ``ctx.snapshot``.
    """

    def __init__(
        self,
        *,
        principal: Principal,
        thread_id: str,
        run_id: str,
        registry: ToolRegistry,
        tool_calls: ToolCallRepo,
        artifacts: ArtifactWriter | None = None,
        workspace: WorkspacePaths,
        snapshot: ConfigSnapshot,
        sandbox: object | None = None,
        gate: ToolGate | None = None,
        approvals: ApprovalChannel | None = None,
        questions: QuestionChannel | None = None,
        plans: PlanChannel | None = None,
        subagents: TaskChannel | None = None,
        resumed_calls: Mapping[str, int] | None = None,
        remembered_approvals: bool = True,
        clock: Clock | None = None,
    ) -> None:
        self._principal = principal
        self._thread_id = thread_id
        self._run_id = run_id
        self._registry = registry
        self._tool_calls = tool_calls
        self._artifacts = artifacts
        self._workspace = workspace
        self._snapshot = snapshot
        self._sandbox = sandbox
        self._gate = gate
        #: The HITL wait an ``ask`` parks on (T8.2). ``None`` keeps M7's interim
        #: semantics — a terminal, readable refusal — which is what a build without
        #: the interrupt wiring must do: fail closed, never silently run an unasked
        #: call and never strand a row in ``pending`` with nobody able to answer it.
        self._approvals = approvals
        #: The HITL wait an *interactive tool* parks on (T8.3's ``ask_user``), handed to
        #: the handler through ``ctx`` rather than used here: unlike an approval, the wait
        #: is the call's own work, so this layer only supplies the object and reads back
        #: the time it cost. ``None`` means such a tool answers ``hitl_unavailable``
        #: (``app.tools.builtin.ask.question_channel``), which is the same fail-closed
        #: reading as ``approvals=None`` one stage earlier.
        self._questions = questions
        #: T8.4's mode-switch channel, handed to the plan tools through ``ctx`` exactly as
        #: ``questions`` is — the protocol, not the implementation, because :mod:`app.tools`
        #: may not import :mod:`app.hitl`. ``None`` keeps the tools' ``hitl_unavailable``
        #: refusal, which is the same fail-closed reading as ``questions=None`` one line up:
        #: no channel means nothing can switch or approve a mode, and the tools say so
        #: instead of reporting a switch they did not make.
        self._plans = plans
        #: T10.2's delegation channel, handed to ``task`` through ``ctx`` exactly as
        #: ``questions`` and ``plans`` are — protocol, not implementation, because
        #: :mod:`app.tools` may not import the assembly layer. ``None`` means this dispatcher
        #: was built outside the assembly (a harness), and ``task`` answers with a readable
        #: refusal rather than inventing a child run nobody supervises: an unsupervised run
        #: row is the one failure :mod:`app.agent.runner` cannot walk back.
        self._subagents = subagents
        #: Whether this run's approvals may be **remembered** (T10.3). ``False`` is a
        #: subagent's dispatcher, built by :meth:`app.agent.assembly.RunAssembler.run_tools`
        #: with ``subagent=True``: the child's ask still reaches the same human on the same
        #: thread — that surfacing is the point of the milestone — but its answer is worth
        #: this call only, because a session grant is keyed ``(user, thread, generation)``
        #: and a yes clicked for a delegation would otherwise widen the run that asked.
        #: ``approvals is None`` already refuses the whole wait; this governs the wait that
        #: is allowed to happen, and it is a *value* rather than a swapped channel so the
        #: row-first/grant-second order of :class:`app.hitl.permission.PermissionApprovals`
        #: stays single-authored.
        self._remembered_approvals = remembered_approvals
        #: ``call_id`` -> the ``tool_call`` row already registered for it, for the
        #: calls a **resumed** run re-dispatches (T8.2's cross-restart path). Their
        #: rows exist and are ``pending``; :meth:`_start_row` therefore adopts them
        #: instead of inserting, because ``UNIQUE(run_id, call_id)`` would refuse the
        #: insert and a replayed call id is a different fact from a resumed one.
        self._resumed_calls = dict(resumed_calls or {})
        self._clock = clock or get_clock()

    # --- ToolRunner -------------------------------------------------------

    async def run_calls(self, calls: Sequence[ModelToolCall]) -> Sequence[ToolOutcome]:
        """Answer every call, in model order, one outcome per call.

        Duplicate call ids inside one batch are answered once: ``tool_call`` has
        UNIQUE(run_id, call_id), so a second row is impossible, and the loop drops a
        repeat outcome anyway. The loop still synthesizes a refusal for the call it
        saw twice, so the history stays paired with the assistant turn.

        Cancellation and contract violations propagate out of the segment they
        happened in, so a batch that dies mid-flight returns nothing at all — which
        is right: the loop's cancel path never asks for these outcomes, and T4.5's
        supervisor turns the crash into a terminal run row. Rows for the calls that
        *were* running are closed by :meth:`_execute` on the way out.
        """
        seen: set[str] = set()
        unique: list[ModelToolCall] = []
        for call in calls:
            if call.id in seen:
                continue
            seen.add(call.id)
            unique.append(call)

        outcomes: dict[str, ToolOutcome] = {}
        for segment in self._segments(unique):
            for call, outcome in zip(
                segment, await self._run_segment(segment), strict=True
            ):
                outcomes[call.id] = outcome
        return [outcomes[call.id] for call in unique]

    def _segments(self, calls: Sequence[ModelToolCall]) -> list[list[ModelToolCall]]:
        """Maximal runs of concurrently-safe calls, in model order.

        Safety is resolved once per call rather than re-asked per neighbour: the
        segments *are* the schedule, so they must be built from the same answers the
        executions will use.
        """
        segments: list[list[ModelToolCall]] = []
        open_safe = False
        for call in calls:
            safe = self._is_concurrency_safe(call)
            if safe and segments and open_safe:
                segments[-1].append(call)
            else:
                segments.append([call])
            open_safe = safe
        return segments

    def _is_concurrency_safe(self, call: ModelToolCall) -> bool:
        """Only a bound tool can be safe: a disabled/unknown/unimplemented name is
        serial by construction, because it never runs at all."""
        found = self._registry.lookup(call.name)
        return found.binding is not None and found.binding.spec.concurrency_safe

    async def _run_segment(self, segment: Sequence[ModelToolCall]) -> list[ToolOutcome]:
        if len(segment) == 1:
            try:
                return [await self._execute(segment[0])]
            except (asyncio.CancelledError, ToolContractError):
                # The two things a segment must never absorb: a cancel (invariant
                # #3) and our own contract violation (T4.4's rule that a bug
                # survives to the supervisor instead of becoming a tool result).
                raise
            except Exception as exc:  # noqa: BLE001 - see the module docstring
                return [self._fault(segment[0], exc)]

        results = await asyncio.gather(
            *(self._execute(call) for call in segment), return_exceptions=True
        )
        # ``return_exceptions=True`` collects *everything*, including a child's
        # CancelledError — so both non-negotiables are re-raised by hand, cancel
        # first: if this task is being torn down, a contract error found later in
        # the list must not become the reason we report.
        for result in results:
            if isinstance(result, asyncio.CancelledError):
                raise result
        for result in results:
            if isinstance(result, ToolContractError):
                raise result
        # Anything else is an unexpected fault in one call's plumbing: that call
        # gets a refusal, its siblings keep their answers (a batch where one write
        # failed to be recorded must not strand the other calls unanswered).
        return [
            self._fault(call, result) if isinstance(result, BaseException) else result
            for call, result in zip(segment, results, strict=True)
        ]

    @staticmethod
    def _fault(call: ModelToolCall, exc: BaseException) -> ToolOutcome:
        """The refusal text for a dispatcher-side fault (not a tool's own failure).

        One helper because the phrasing must be identical in both segment shapes:
        a reader of the transcript should not be able to tell a serialized call
        from a parallel one by the wording of its error.
        """
        return ToolOutcome(
            call=call,
            content=_failure_text(call.name, f"the dispatcher failed: {exc}"),
            ok=False,
            status="failed",
            # Our plumbing, not the tool's answer — the one code in this set that
            # means "read the log", and the reason the row is *not* written here:
            # a fault at this level may have happened before ``start`` succeeded,
            # and a row that claims a call ran when it did not is worse than none.
            code="dispatcher_error",
        )

    # --- one call ---------------------------------------------------------

    async def _execute(self, call: ModelToolCall) -> ToolOutcome:
        """One call, start to outcome. Never raises for an expected failure."""

        # Validated before the name is resolved, not after: ``validate_args`` already
        # distinguishes "no such tool" / "disabled" / "declared but unimplemented"
        # (T6.1's four-way lookup), so asking it first hands the not-ready branch the
        # registry's own code instead of a second mapping of the same three facts.
        # The call is pure and cheap, and nothing is written before this point.
        args_outcome = self._registry.validate_args(call.name, call.arguments)
        found = self._registry.lookup(call.name)
        if found.binding is None:
            # No row, on purpose: ``namespace``/``kind`` are NOT NULL CHECK
            # columns, and for a name that resolved to nothing the registry knows
            # neither — inventing one would corrupt the audit key for the sake of
            # a row nobody can interpret. The refusal still reaches the model (and
            # so the event stream), which is where the actionable fact lives.
            #
            # One exception, T8.2's: a *resumed* call already has a row (it was
            # registered by the run that parked it), and a row nobody will finish is
            # the dangling state the boot sweep exists to retire. So the row is closed
            # here — the tool vanished from the catalog between the ask and the answer
            # (a config change while the process was down), which is a fact the trace
            # should hold rather than a call that never existed.
            if call.id in self._resumed_calls:
                await self._finish(
                    call,
                    status="failed",
                    error_message=_clamp_text(
                        found.reason or "the tool is no longer available",
                        ERROR_MESSAGE_MAX_CHARS,
                    ),
                )
            return ToolOutcome(
                call=call,
                content=_failure_text(call.name, found.reason or "unknown tool"),
                ok=False,
                status="failed",
                code=_args_failure_code(args_outcome.code),
            )

        binding = found.binding
        spec = binding.spec
        registered = await self._start_row(call, spec, args_outcome)
        if registered.outcome is not None:
            return registered.outcome

        if not args_outcome.ok:
            await self._finish(
                call,
                status="failed",
                error_message=_clamp_text(
                    args_outcome.message, ERROR_MESSAGE_MAX_CHARS
                ),
            )
            return ToolOutcome(
                call=call,
                content=args_outcome.message,
                ok=False,
                status="failed",
                code=_args_failure_code(args_outcome.code),
            )

        ctx = ToolContext(
            principal=self._principal,
            thread_id=self._thread_id,
            run_id=self._run_id,
            call_id=call.id,
            workspace=self._workspace,
            limits=binding.limits,
            snapshot=self._snapshot,
            clock=self._clock,
            sandbox=self._sandbox,
            # T8.3: the row id is passed to the handler for the same reason T8.2 passes it
            # to ``await_approval`` — an interrupt must name the call it hangs off, or a
            # resumed run has nothing to read its answer back from.
            questions=self._questions,
            plans=self._plans,
            subagents=self._subagents,
            tool_call_id=registered.row_id,
        )

        try:
            decision = await self._decide(ctx, spec, args_outcome.args)
        except Exception as exc:  # noqa: BLE001 - a broken gate fails closed
            # Fail closed, and say so. The alternative — letting this escape —
            # would strand the call's row in ``pending`` (nothing else finishes it)
            # and turn an M7 bug into a tool that quietly stops being gated. A
            # refusal the model can read plus a ``failed`` row naming the cause is
            # the only version that is both safe and diagnosable.
            await self._finish(
                call,
                status="failed",
                error_message=_clamp_text(
                    f"permission gate failed: {type(exc).__name__}: {exc}",
                    ERROR_MESSAGE_MAX_CHARS,
                ),
            )
            return ToolOutcome(
                call=call,
                content=_failure_text(
                    call.name,
                    f"the permission check failed ({type(exc).__name__})",
                ),
                ok=False,
                status="failed",
                code="gate_error",
            )
        if decision is not None and decision.effect == "deny":
            await self._finish(
                call,
                status="denied",
                error_message=_clamp_text(
                    decision.reason or "denied by configuration",
                    ERROR_MESSAGE_MAX_CHARS,
                ),
                permission_effect="deny",
                rule_source=decision.rule_source,
                grant_scope=decision.grant_scope,
            )
            return ToolOutcome(
                call=call,
                content=_failure_text(
                    call.name, decision.reason or "a permission rule denies it"
                ),
                ok=False,
                # ``denied``, not ``failed``: the call was refused by a rule, which
                # is a different answer for a user reading the card ("the agent
                # tried and something stopped it" vs "it broke") and a different
                # question for T13.7's audit drill.
                status="denied",
                code="denied",
            )
        waited_ms = 0
        if decision is not None and decision.effect == "ask":
            if self._approvals is None:
                # M7's interim semantics, kept for the build that has no interrupt
                # wiring: the ask is *terminally refused* — the honest fail-closed
                # reading of "requires approval" with no approver reachable. The row
                # still finishes (never parked ``pending``): a dispatched call without
                # an interrupt owner would strand until the next boot's reclaim, and a
                # model waiting on an answer nobody can give is worse than one it can
                # route around.
                return await self._refuse_unrouted_ask(call, decision)
            answered = await self._await_approval(
                call, ctx, spec, decision, registered.row_id
            )
            if isinstance(answered, ToolOutcome):
                # The wait itself broke; the row and the refusal are already written.
                return answered
            if not answered.approved:
                return await self._refuse_approval(call, decision, answered)
            approval = answered
            # Approved: the gate's answer stays ``ask`` in the evidence column (that is
            # what the rule asked, and §9's column semantics are unchanged), and only
            # ``grant_scope`` gets the new value — which is the whole point of two
            # columns: "who asked" and "what the answer was worth" are different facts.
            decision = dataclasses.replace(decision, grant_scope=approval.scope)
            waited_ms = approval.waited_ms

        return await self._invoke(
            call, ctx, spec, args_outcome.args, decision, waited_ms=waited_ms
        )

    # --- the HITL wait (T8.2) ----------------------------------------------

    async def _await_approval(
        self,
        call: ModelToolCall,
        ctx: ToolContext,
        spec: ToolSpec,
        decision: GateDecision,
        tool_call_id: int | None,
    ) -> Approval | ToolOutcome:
        """Park this call on its answer, and never leave the row dangling.

        The wait is entered here rather than inside the gate because this is the layer
        that owns the call's row: the gate's ``ask`` is a policy answer, and "stopped,
        in ``pending``, with a durable question beside it" is a lifecycle fact. The
        three exits that are not an approval all close the row first — a cancellation
        (``cancelled``, then re-raised: an intent, never a result — invariant #3), a
        broken channel (``failed``/``gate_error``, the same fail-closed reading the gate
        itself gets above), and the refusal the caller builds from a ``deny``/expiry.

        ``tool_call_id`` is the row's own id, which is what an answered-after-a-restart
        wait is found by again (:meth:`app.db.interrupts.InterruptRepo.
        latest_for_tool_call`). ``None`` — reachable only if the registration lied —
        still asks, and simply records no link.

        The return is a union, and the two halves are the two things this call can end
        up being: an :class:`Approval` for the caller to act on (approved, or refused
        with a reason to hand back), or the call's terminal :class:`ToolOutcome`
        already written because the *wait itself* broke — a refusal whose row says
        ``failed``/``gate_error`` must not be re-labelled ``denied`` by the branch that
        renders an answer.
        """
        assert self._approvals is not None  # caller checked; keep the union honest
        started = self._clock.monotonic()
        try:
            return await self._approvals.await_approval(
                ctx=ctx,
                spec=spec,
                decision=decision,
                tool_call_id=tool_call_id,
                remember=self._remembered_approvals,
            )
        except (asyncio.CancelledError, ToolContractError):
            # The two things a dispatcher must never absorb, and the one place in this
            # file where a cancel arrives from *outside* the handler: the user pressed
            # cancel while their question was still on screen. The interrupt row is
            # already settled ``cancelled`` by the waiter's own path; this row has to
            # say the same thing about the same moment, or the trace shows a call that
            # is still waiting for a question that stopped existing.
            await self._finish(
                call,
                status="cancelled",
                error_message="cancelled while awaiting approval",
                duration_ms=None,
                permission_effect="ask",
                rule_source=decision.rule_source,
            )
            raise
        except Exception as exc:  # noqa: BLE001 - a broken channel fails closed
            reason = (
                f"the approval could not be recorded ({type(exc).__name__}), so the "
                "call was refused"
            )
            await self._finish(
                call,
                status="failed",
                error_message=_clamp_text(
                    f"approval wait failed: {type(exc).__name__}: {exc}",
                    ERROR_MESSAGE_MAX_CHARS,
                ),
                permission_effect="ask",
                rule_source=decision.rule_source,
            )
            return ToolOutcome(
                call=call,
                content=_failure_text(call.name, reason),
                ok=False,
                status="failed",
                code="gate_error",
                waited_ms=self._duration(started),
            )

    async def _refuse_approval(
        self, call: ModelToolCall, decision: GateDecision, approval: Approval
    ) -> ToolOutcome:
        """Close a call whose answer was no, or whose wait ended without one.

        ``permission_effect`` stays ``ask`` — the rule asked, and a refusal is the
        answer to that question, not a different rule. ``started_at`` stays NULL:
        nothing ran.
        """
        reason = approval.reason or "the user did not approve this call"
        await self._finish(
            call,
            status="denied",
            error_message=_clamp_text(reason, ERROR_MESSAGE_MAX_CHARS),
            permission_effect="ask",
            rule_source=decision.rule_source,
            grant_scope=None,
        )
        return ToolOutcome(
            call=call,
            content=_failure_text(call.name, reason),
            ok=False,
            status="denied",
            # reused, not renamed: the model's next move ("ask the user, change
            # approach") is the same for a deny and for a refusal, and inventing a
            # 21st ToolFailure code would churn the wire, the TS types and the card
            # badges for one sentence. What differs is evidence, and that is already in
            # two columns.
            code="denied",
            waited_ms=approval.waited_ms,
        )

    async def _refuse_unrouted_ask(
        self, call: ModelToolCall, decision: GateDecision
    ) -> ToolOutcome:
        """M7's interim terminal refusal, for a dispatcher with no channel wired."""
        await self._finish(
            call,
            status="denied",
            error_message=_clamp_text(
                decision.reason or "approval required", ERROR_MESSAGE_MAX_CHARS
            ),
            permission_effect="ask",
            rule_source=decision.rule_source,
            grant_scope=decision.grant_scope,
        )
        return ToolOutcome(
            call=call,
            content=_failure_text(
                call.name,
                "it needs user approval ("
                + (decision.reason or "the configuration requires it")
                + "); approval is not wired in this build, so the call was refused",
            ),
            ok=False,
            status="denied",
            code="denied",
        )

    async def _invoke(
        self,
        call: ModelToolCall,
        ctx: ToolContext,
        spec: ToolSpec,
        args: Mapping[str, Any],
        decision: GateDecision | None,
        *,
        waited_ms: int = 0,
    ) -> ToolOutcome:
        assert spec.handler is not None  # registry: handler=None is never offered

        # ``mark_running`` is a compare-and-set on ``pending``. Losing it means
        # someone else closed the row between registration and execution — M8's
        # cancel path will do exactly this — and running a handler whose call is
        # already recorded as finished would produce an effect nobody can account
        # for. So the row's state, not a flag of ours, decides whether to proceed.
        #
        # One case legitimately loses that CAS (T8.3): a **resumed** call's row is already
        # ``running``, because the process died inside a self-bounded tool's human wait —
        # ``pending`` was consumed by the run that parked it. :meth:`reassert_running`
        # answers the question the CAS was always asking ("is this row still mine?") without
        # rewriting ``started_at``, so the adopted row keeps the moment the call first began.
        # A terminal row still loses, and the refusal below is unchanged.
        claimed = await self._tool_calls.mark_running(
            self._principal, self._run_id, call.id
        )
        # ``and`` short-circuits on purpose: the re-assert is a question about a row this
        # call did *not* just start, so issuing it unconditionally would ask the database
        # something the answer already settles (and a collapsed condition reads as a race).
        if not claimed and not await self._tool_calls.reassert_running(
            self._principal, self._run_id, call.id
        ):
            return ToolOutcome(
                call=call,
                content=_failure_text(
                    call.name, "its call row was no longer pending, so it was not run"
                ),
                ok=False,
                # The row is already terminal because something else closed it — in
                # this build only a cancel does that — so the outcome reports the
                # same fact the row holds rather than inventing a failure the audit
                # trail contradicts.
                status="cancelled",
                code="not_pending",
            )

        started = self._clock.monotonic()
        try:
            if spec.self_bounded:
                # No per-call execution timeout: the handler's wait is bounded by the
                # durable ``interrupt.timeout_at``, and a second clock racing it is the
                # state that strands a run in ``awaiting_input`` (ToolSpec.self_bounded).
                result = await spec.handler(ctx, args)
            else:
                async with asyncio.timeout(ctx.limits.timeout_s):
                    result = await spec.handler(ctx, args)
        except TimeoutError:
            # Two different causes, and quoting the wrong number would be a lie: for a
            # self-bounded spec this cannot be *our* timeout (nothing wrapped the handler),
            # so the handler raised it — and ``limits.timeout_s`` was never consulted.
            return await self._fail(
                call,
                "timeout",
                f"timed out after {ctx.limits.timeout_s:g}s "
                f"(this build's limit for {spec.name})"
                if not spec.self_bounded
                else f"{spec.name} reported that its own deadline elapsed",
                duration_ms=self._duration(started),
                waited_ms=waited_ms,
            )
        except asyncio.CancelledError:
            # Invariant #3: cancellation propagates and is never a result. The row
            # is closed first because "the run was cancelled while this was
            # executing" is the whole story a later reader has.
            await self._finish(
                call,
                status="cancelled",
                error_message="cancelled while executing",
                duration_ms=self._duration(started),
            )
            raise
        except ToolContractError as exc:
            # Row first, then propagate: a stranded ``running`` row would be the
            # last trace of a run we are about to fail.
            await self._finish(
                call,
                status="failed",
                error_message=f"internal error: {exc}",
                duration_ms=self._duration(started),
            )
            raise
        except Exception as exc:  # noqa: BLE001 - a handler error is a result
            return await self._fail(
                call,
                "handler_error",
                f"{type(exc).__name__}: {exc}",
                duration_ms=self._duration(started),
                waited_ms=waited_ms,
            )

        if not isinstance(result, ToolResult):
            message = (
                f"handler for {spec.name} returned {type(result).__name__}, "
                "not a ToolResult"
            )
            # Prefixed like the other contract path: a reader of
            # ``tool_call.error_message`` must be able to tell "the tool reported a
            # failure" from "our own plumbing broke", because only the second is a
            # bug worth a traceback.
            await self._finish(
                call,
                status="failed",
                error_message=f"internal error: {message}",
                duration_ms=self._duration(started),
            )
            raise ToolContractError(message)

        return await self._settle(
            call, ctx, result, self._duration(started), decision, waited_ms=waited_ms
        )

    async def _settle(
        self,
        call: ModelToolCall,
        ctx: ToolContext,
        result: ToolResult,
        duration_ms: int,
        decision: GateDecision | None,
        *,
        waited_ms: int = 0,
    ) -> ToolOutcome:
        """Truncate/spill, write the terminal row, hand the loop its outcome.

        The order is the one the invariants demand: the artifact exists *before*
        its id is reported (``message_part.artifact_id`` is a foreign key, and the
        loop writes that part straight after), and the row is finished before the
        outcome returns (a client that reads ``GET /runs/{id}/events`` right after
        the turn must see the call).
        """

        # T8.3: an interactive tool bills its own human wait (``ask_user`` reports the
        # interrupt row's span), which has to come out of the time this layer measured —
        # otherwise "the call took 25 minutes" describes somebody's reading speed, and the
        # run loses that much of its wall-clock budget (ToolOutcome.waited_ms's contract).
        human_ms = _human_wait_ms(result.metadata)
        if human_ms:
            # ``max`` because the two numbers come from different clocks: a resumed run
            # adopts a half-hour wait it executed in milliseconds, so the wait can exceed
            # what this call measured. ``tool_call.duration_ms`` is CHECK'd non-negative —
            # the floor is the honest answer, not a constraint to work around.
            duration_ms = max(0, duration_ms - human_ms)
            waited_ms += human_ms

        text = result.as_text()
        artifact_id = result.artifact_id
        kept, omitted = truncate_text(text, ctx.limits.max_result_bytes)
        if omitted:
            # The handler may already have stored the payload itself (a file, its
            # own artifact); spill only when there is nothing to point at.
            stored = artifact_id or await self._spill(text)
            artifact_id = stored
            kept += _marker(text, omitted, stored)

        exit_code = result.metadata.get("exit_code")
        await self._finish(
            call,
            status="completed" if result.ok else "failed",
            duration_ms=duration_ms,
            exit_code=exit_code if isinstance(exit_code, int) else None,
            artifact_id=artifact_id,
            **_evidence(decision),
            error_message=(
                None if result.ok else _clamp_text(kept, ERROR_MESSAGE_MAX_CHARS)
            ),
        )
        return ToolOutcome(
            call=call,
            content=kept,
            ok=result.ok,
            artifact_id=artifact_id,
            waited_ms=waited_ms,
            status="completed" if result.ok else "failed",
            # The handler's own reason wins when it declared one: `handler_error`
            # means "the tool ran and said no", which is a different badge from
            # "the tool could not run because this deployment has no sandbox" —
            # and only the second is worth an operator's attention.
            code=None if result.ok else (result.code or "handler_error"),
        )

    async def _spill(self, text: str) -> str | None:
        """Store the whole output as a ``tool_output`` artifact.

        ``None`` when it cannot be stored — no store wired, or the payload is over
        even the store's own cap after cutting to it, or the write failed. That is
        reported in the model's marker rather than swallowed: an omitted chunk whose
        full text exists nowhere is a different (and much worse) situation than one
        the trace UI can fetch.
        """
        if self._artifacts is None:
            return None
        try:
            record = await self._artifacts.put(
                self._principal,
                text.encode(),
                kind="tool_output",
                run_id=self._run_id,
                media_type="text/plain",
            )
            return record.id
        except ArtifactTooLargeError as exc:
            # Retry inside the store's budget: keeping most of a huge output beats
            # keeping none of it, and the marker already says the model-facing text
            # was truncated.
            try:
                record = await self._artifacts.put(
                    self._principal,
                    _utf8_prefix(text, exc.max_bytes),
                    kind="tool_output",
                    run_id=self._run_id,
                    media_type="text/plain",
                )
            except Exception:  # noqa: BLE001 - storage is not this call's problem
                return None
            return record.id
        except Exception:  # noqa: BLE001 - a failed spill must not fail the call
            return None

    # --- rows -------------------------------------------------------------

    def _duration(self, started: float) -> int:
        return max(0, int((self._clock.monotonic() - started) * 1000))

    async def _fail(
        self,
        call: ModelToolCall,
        code: ToolFailure,
        reason: str,
        *,
        duration_ms: int,
        waited_ms: int = 0,
    ) -> ToolOutcome:
        """Refuse a call and close its row with the same reason.

        ``code`` is a required argument rather than a default precisely so that
        adding a failure path here forces the question "what is this one called" —
        a call the UI cannot classify is the failure mode T6.8 exists to remove.

        ``waited_ms`` rides through because a call that was approved and *then*
        failed still spent the human's time answering it, and the run's wall clock owes
        that span back either way (T8.2; see :attr:`Approval.waited_ms`).
        """
        await self._finish(
            call,
            status="failed",
            error_message=_clamp_text(reason, ERROR_MESSAGE_MAX_CHARS),
            duration_ms=duration_ms,
        )
        return ToolOutcome(
            call=call,
            content=_failure_text(call.name, reason),
            ok=False,
            status="failed",
            code=code,
            waited_ms=waited_ms,
        )

    async def _start_row(
        self,
        call: ModelToolCall,
        spec: ToolSpec,
        args_outcome: ArgsOutcome,
    ) -> _Registration:
        """Register the call: its ``tool_call`` row id, or the refusal that replaces it.

        Two exits, and the row id is not a convenience — it is the key an approval is
        recorded against (:attr:`app.db.interrupts.InterruptRecord.tool_call_id`), so
        the wait has to be able to name the call it is asking about even after the task
        that started it is gone (T8.2's adoption read).

        A **resumed** call (``call.id`` in :attr:`_resumed_calls`) writes nothing: the
        row is already there, ``pending``, registered by the run that parked it, and
        re-dispatching it adopts that row. The distinction from a replayed call id is
        the whole point of the map — an id nobody re-dispatched that arrives twice in
        one run is still the bug T6.2 refuses with ``replayed_call``, because two
        handlers answering one audit row is exactly the effect nobody can account for.

        ``args_json`` is now the validated dict (T6.2 left it ``'{}'`` and said M7/M8
        would make the distinction matter; the approval card, and a trace that must
        show what was actually approved, are that moment). The model's verbatim JSON
        text stays where it always was — the assistant part (T4.4) — and nothing is
        stored for a call the validator refused, because a row claiming the handler was
        given a dict that failed to parse would make the audit disagree with the call.
        """
        resumed = self._resumed_calls.get(call.id)
        if resumed is not None:
            return _Registration(row_id=resumed)
        try:
            row_id = await self._tool_calls.start(
                self._principal,
                self._run_id,
                call_id=call.id,
                tool_name=spec.name,
                namespace=spec.namespace.value,
                kind=spec.kind.value,
                args=args_outcome.args if args_outcome.ok else None,
            )
        except sqlite3.IntegrityError:
            return _Registration(
                row_id=None,
                outcome=ToolOutcome(
                    call=call,
                    content=_failure_text(
                        call.name,
                        f"call id {call.id!r} was already dispatched in this run",
                    ),
                    ok=False,
                    status="failed",
                    code="replayed_call",
                ),
            )
        except NotFoundError:
            return _Registration(
                row_id=None,
                outcome=ToolOutcome(
                    call=call,
                    content=_failure_text(
                        call.name,
                        "its run is no longer visible, so the call was not executed",
                    ),
                    ok=False,
                    status="failed",
                    code="run_invisible",
                ),
            )
        return _Registration(row_id=row_id)

    async def _finish(self, call: ModelToolCall, **fields: Any) -> None:
        """Terminal write, best-effort by construction.

        ``finish`` returns False when the row is unknown or already terminal (a
        duplicate call id, or a cancel that raced the handler). That is a
        bookkeeping mismatch worth a log line, never a reason to fail a call that
        has already been answered: the outcome reaching the model matters more than
        the audit row agreeing about it.
        """
        await self._tool_calls.finish(self._principal, self._run_id, call.id, **fields)

    async def _decide(
        self, ctx: ToolContext, spec: ToolSpec, args: Mapping[str, Any]
    ) -> GateDecision | None:
        if self._gate is None:
            return None
        return await self._gate.decide(ctx, spec, args)


def _utf8_prefix(data: str, max_bytes: int) -> bytes:
    """The longest prefix of ``data`` that fits in ``max_bytes`` and is decodable.

    Cutting UTF-8 at an arbitrary byte offset can leave a partial character, which
    a later reader would decode as U+FFFD — the artifact is the thing people cite,
    so it gets the same care as the model-facing slice. Only called with a payload
    that is already over the cap (see :meth:`ToolDispatcher._spill`).
    """
    raw = data.encode()
    return raw[:max_bytes].decode("utf-8", errors="ignore").encode()


def _marker(text: str, omitted: int, artifact_id: str | None) -> str:
    """The line that tells the model its result was cut.

    Two spellings because they are two facts: with an id, the whole output exists
    and is reachable; without one, it does not — and a marker promising an artifact
    nobody stored would send the model off to read a file that is not there.
    """
    total = len(text.encode())
    if artifact_id is None:
        return _SPILL_MARKER_UNSTORED.format(omitted=omitted, total=total)
    return _SPILL_MARKER.format(omitted=omitted, total=total, artifact_id=artifact_id)
