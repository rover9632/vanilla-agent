"""The agent turn loop (docs/plan.md T4.4, §3's "loop: ContextBuilder →
ModelClient → 解析流 → tool_calls?").

One call to :func:`run_turns` drives **one run** to a terminal state: it asks
the model for assistant turns until the answer needs nothing back, and it is
the only writer of the run's rows — messages, message parts, usage ledger, run
counters, event stream, and the terminal status (invariant #1: *single writer*;
the HTTP layer and the sandbox never write into a live run's history).

Shape: a plain function over an injected :class:`LoopDeps`, no classes holding
state. That is not aesthetic — the loop is the one component that must be
runnable in a unit test with no network, no FastAPI and no Docker, and the only
way to get that is for every collaborator to arrive as an argument:
:class:`app.agent.model.ScriptedModelClient` for the provider, an in-memory
:class:`EventSink`, a :class:`ContextBuilder` bound to a hand-built snapshot.
Anything the loop reached for itself (a store, a client, ``time.time()``) would
have to be monkeypatched instead, and a monkeypatched clock is how "the test
passed" stops meaning anything.

The failure taxonomy
--------------------
A turn can end in more ways than "answer or error", and each maps to a
terminal state and a ``run.error_code`` (§6's TEXT column; this set is the seed
registry T13.5 completes):

=========================  ==========================  ===================
what happened              status                    error_code
=========================  ==========================  ===================
answer, nothing pending    ``completed``             —
provider call failed       ``failed``                ``provider_error``
stream broke its contract  ``failed``                ``model_stream_error``
model answered nothing     ``failed``                ``empty_response``
hit ``max_tokens`` mid-way ``failed``                ``response_truncated``
provider refused content   ``failed``                ``content_filtered``
turn budget exhausted      ``failed``                ``max_turns_exceeded``
wall clock exhausted       ``failed``                ``wall_clock_exceeded``
config refused the request ``failed``                (ContextError's code)
user cancelled             ``cancelled``             —
our own bug                ``failed``, then re-raise ``internal_error``
=========================  ==========================  ===================

Two of those rows deserve the reason:

* **Truncation is not success.** ``stop=length`` means the assistant text is
  incomplete; persisting it is right (the bytes exist and the user should see
  them) while calling the run ``completed`` would be a lie about its outcome —
  the run did not get to finish its thought. Same for ``content_filter``.
* **An empty turn fails rather than being retried.** :class:`app.agent.model.ModelTurn`'s
  ``is_empty`` is a gateway that closed early or a model that answered with
  nothing; the transport-level retry already happened inside T4.2's SDK, so
  re-sending an identical request costs money to probably get the same nothing.
  A readable ``empty_response`` beats a silent re-ask.

Cancellation has two faces and both are handled
-----------------------------------------------
`POST /runs/{id}/cancel` (T5.2) sets ``run.cancel_requested`` and *does not
touch the task* — §7's contract is that the flag is polled at await boundaries
(invariant #3), so :meth:`LoopDeps.cancel` is consulted at every turn boundary
and after tool execution. The other face is asyncio: T4.5's supervisor calls
``task.cancel()``, and :class:`asyncio.CancelledError` surfaces inside the model
stream or an event write. There the loop **records the terminal state and
returns normally instead of re-raising**, because a run whose row is still
``running`` after an explicit cancel is worse than an unusual call pattern: the
cancel was a deliberate act with a known outcome, and re-raising invites the
supervisor's crash handler to classify it as ``failed``. The one invariant that
must not be traded away is kept: a cancelled turn is *never* recorded as a
completed ``ModelTurn`` (T4.1's stream contract says cancellation is not a
``Stop``, and no partial assistant message is written here).

Terminal writes during cancellation go through :func:`asyncio.shield`: a second
``cancel()`` then interrupts *this* await while the write itself completes as an
orphan task on the single-writer executor (T2.1 serializes it, so its ordering
against the first cancellation's writes is preserved). What must not happen is a
row left ``running`` because somebody cancelled twice.

What is deliberately not here
-----------------------------
* **No permission/HITL waiting.** ``awaiting_input`` is a state T8 reaches;
  the loop's turn boundary is already the right checkpoint for it (a
  :class:`LoopDeps` seam for an interrupt-aware tool runner arrives with T8.2
  without reshaping this file).
* **No tool dispatch.** M4 is "循环 without tools": :class:`LoopDeps.tools` is
  an injected seam and, unwired, each call gets an honest refusal result so the
  history stays *paired* (an unanswered call is a provider 400, §4). T6.8
  replaces the refusal, not the loop.
* **No token-budget gating.** §8.10's ``daily_token_budget`` /
  ``global_hourly_tokens`` checks are T13.4's; the loop records usage per turn
  from what the provider reported and leaves the arithmetic of enforcement to
  the layer that owns the ledger.
* **No context-window gating.** :attr:`BuiltContext.estimated_input_tokens` is
  available and growing; the compaction threshold is T13.2's decision.
* **No retry of a failed turn.** One turn = one request, and the SDK already
  owns transport retries (T4.2); a loop-level retry would double-spend while
  making it unclear which attempt produced the persisted text.
* **No steering *storage*.** §7's ``/threads/{id}/steer`` notes are `message` rows, and
  :mod:`app.agent.steering` owns reading them; the loop only asks its
  :class:`SteerSource` at each turn boundary (T8.6) and appends what it gets. That seam is
  the third checkpoint beside the cancel poll and the wall clock, and it is deliberately the
  loop's *last* act before ``build``: a note is a user message, and a user message must not
  be placed between an assistant turn and the tool rows that answer it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Final, Protocol

from app.agent.context import (
    BuiltContext,
    ContextBuilder,
    ContextError,
    render_result,
    wrap_untrusted,
)
from app.agent.events import (
    TOOL_RESULT_PREVIEW_CHARS,
    EventType,
    MessageSteeredPayload,
    ToolArgsDeltaPayload,
    ToolCallOutcomePayload,
    ToolCallStartedPayload,
)
from app.agent.model import (
    ModelClient,
    ModelMessage,
    ModelRole,
    ModelStreamError,
    ModelToolCall,
    ModelTurn,
    ReasoningDelta,
    StopReason,
    TextDelta,
    ToolCallDelta,
    TurnFolder,
    UsageDelta,
    check_tool_call_integrity,
)
from app.core import clock as clock_mod
from app.core.clock import Clock
from app.core.errors import AppError, NotFoundError, ProviderError
from app.core.logging import get_logger
from app.core.principal import Principal
from app.db.messages import MessageRepo, PartInput
from app.db.runs import Run, RunRepo
from app.db.usage import UsageRepo
from app.tools.base import ToolOutcome, ToolRunner

_logger = get_logger("vanilla.agent.loop")

# ---------------------------------------------------------------------------
# Run error codes (§6 `run.error_code`; T13.5 completes the registry)
# ---------------------------------------------------------------------------

PROVIDER_ERROR: Final = "provider_error"
MODEL_STREAM_ERROR: Final = "model_stream_error"
EMPTY_RESPONSE: Final = "empty_response"
RESPONSE_TRUNCATED: Final = "response_truncated"
CONTENT_FILTERED: Final = "content_filtered"
MAX_TURNS_EXCEEDED: Final = "max_turns_exceeded"
WALL_CLOCK_EXCEEDED: Final = "wall_clock_exceeded"
INTERNAL_ERROR: Final = "internal_error"

#: What the loop answers a tool call with when a run was assembled without a
#: dispatcher. Since T6.8 production runs have one (``app.agent.assembly``), so this
#: branch is a sub-build or a test double — and it stays reachable rather than
#: becoming an assertion, because the failure mode it guards is a model that asked
#: for work and got silence: an unanswered call makes every later request for this
#: thread invalid for the provider (§4), so honesty here is a correctness property,
#: not a courtesy.
TOOLS_UNWIRED_MESSAGE: Final = (
    "Tool execution is not wired in this build: this run has no tool dispatcher, "
    "so the call did not run and produced no result. Do not retry it; answer from "
    "what you already have, or say what you would have done."
)

#: What the loop answers a call with when the runner forgot it.
NO_TOOL_RESULT_MESSAGE: Final = "The tool returned nothing at all for this call."

#: The synthetic result text for a call left open by an earlier cancelled or
#: failed run (see :func:`repair_history`).
CALL_UNANSWERED_MESSAGE: Final = (
    "No result was recorded for this call: the previous run was cancelled or "
    "failed before the tool finished. Treat it as not done."
)


class RunOutcome(StrEnum):
    """Terminal states only. Active states (``pending``/``running``/
    ``awaiting_input``) are not outcomes — they are where the loop *is*, and
    ``app.db.runs`` owns the spelling. Kept as a closed enum because a typo in
    a terminal state is otherwise a silent ``failed`` row with a nonsense code.
    """

    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


# ---------------------------------------------------------------------------
# Injected seams
# ---------------------------------------------------------------------------


class EventSink(Protocol):
    """One event, in order, as the loop produced it.

    The sink owns everything the loop must not know: ``seq``/``cursor``
    assignment (invariant #2 is an ``event_log`` fact), redaction (§8.6 — the
    DB layer's contract is "redaction happens before append"), the SSE fan-out,
    and delta batching. Payloads here are therefore *unredacted* and must not be
    persisted by an implementation that skips that step.

    Awaiting the emit is what makes ordering observable: an implementation that
    queues and returns would let a later event overtake an earlier one under
    load, so :meth:`run_turns` awaits each emit.
    """

    async def emit(
        self,
        event_type: EventType,
        payload: Mapping[str, Any],
        *,
        visibility: str = "ui",
    ) -> None: ...


class _NoEvents:
    """The default sink: a run whose events nobody is watching (CLI drivers,
    unit tests of the DB effect). Rows still land, so the run is durable and
    readable afterwards."""

    async def emit(
        self,
        event_type: EventType,
        payload: Mapping[str, Any],
        *,
        visibility: str = "ui",
    ) -> None:
        return None


#: The loop's own events with an ``internal`` visibility: they are diagnostics
#: about the assembly, not content for a chat transcript.
INTERNAL_EVENTS: Final = frozenset({EventType.RUN_STATUS})


# ``ToolOutcome``/``ToolRunner`` are imported below and re-exported here (they
# remain in ``__all__``): the tool layer owns the contract — the dispatcher that
# fills this seam lives in :mod:`app.tools.dispatcher` (T6.2) — while the loop
# keeps being the place that *answers* calls, synthesizes refusals for missing
# ones, and wraps content (§8.5). Defining the seam here would have made the
# consumer the authority for a shape two other layers implement.


class CancelCheck(Protocol):
    """§7's cancel flag, polled at await boundaries (invariant #3).

    A callable rather than a repository because the authority differs per host:
    the default reads ``run.cancel_requested`` (a cancel requested through the
    API by another connection), while T4.5's supervisor can supply an in-process
    flag that costs no read per turn, and a test can supply a script.
    """

    async def __call__(self) -> bool: ...


@dataclass(frozen=True)
class RunTarget:
    """Whose run this is and where its rows live.

    Identity exists only here, never inside a turn: the model seam stays
    identity-free (§4), and every repository call takes the principal
    explicitly (§8.2's "must pass principal" shape).
    """

    principal: Principal
    thread_id: str
    run_id: str


@dataclass(frozen=True)
class SteerMessage:
    """One mid-run note, as the loop needs it: which row it was, and what to send.

    ``content`` is not "the row's payload text" but **what the history renderer makes of
    that row** — :mod:`app.agent.steering` builds it through
    :func:`app.agent.context.render_history`, so the note a live run injects and the same
    note a later run replays from its rows are the same bytes. ``message_id`` exists for the
    `message.steered` frame: a client that queued two notes needs to know which of them the
    run has read.
    """

    message_id: str
    content: str


class SteerSource(Protocol):
    """§7's `/steer` queue, as the loop asks for it (T8.6).

    A callable seam rather than a repository for the same reason :class:`CancelCheck` is:
    the authority differs per host. Production passes
    :class:`app.agent.steering.SteerQueue` (user rows above a watermark); a test that wants
    "a note arrives between turn 1 and turn 2" hands over a script, without a thread, a run
    row, or a database.

    ``take`` **consumes**: whatever it returns will not be returned again. The loop cannot
    express "unread" by itself — it holds its context in memory and never re-reads history —
    so the queue owns the cursor, and a loop that read without consuming would inject the
    same note at every remaining boundary.

    The return type is a ``tuple`` rather than a ``Sequence`` because an ``async def``
    protocol member compares the whole coroutine type, and a coroutine is invariant in what it
    awaits — a seam declared as ``Sequence`` would reject the production queue's ``tuple``.
    Immutability is also the honest contract: the batch belongs to the boundary that received
    it, and a queue whose caller could sort or truncate it in place is a queue with two owners.
    """

    async def take(self) -> tuple[SteerMessage, ...]: ...


@dataclass(frozen=True)
class LoopDeps:
    """Everything the loop is allowed to touch.

    ``context`` carries the run's snapshot (and therefore model, scalars,
    ``max_turns``, ``wall_clock_s``, ``config_version`) — one object so a run
    cannot mix two generations (§3 invariant #6). ``cancel`` defaults to the DB
    flag; ``clock`` defaults to the process clock and is what makes a
    wall-clock test not sleep.

    ``steers`` defaults to ``None`` — **"this run takes no notes"** — which is a real
    posture, not a missing one: a run built without it is the M4-M7 behavior, and a build
    that meant to have it will say so in the trace rather than quietly ignoring a user who
    was told their note was stored.
    """

    runs: RunRepo
    messages: MessageRepo
    usage: UsageRepo
    context: ContextBuilder
    model: ModelClient
    events: EventSink = field(default_factory=_NoEvents)
    tools: ToolRunner | None = None
    cancel: CancelCheck | None = None
    clock: Clock | None = None
    steers: SteerSource | None = None

    async def take_steers(self) -> tuple[SteerMessage, ...]:
        """The turn-boundary steering checkpoint (T8.6).

        Returns nothing rather than raising when unwired: the note is a *nice-to-have at
        this boundary* compared with the turn the user is waiting for, and a queue that
        cannot be asked must not be able to end a run. A failure inside a wired queue (a
        database that refuses the read) is not swallowed here — it propagates to the loop's
        own classification, which records the run terminal instead of pretending the read
        was empty.
        """
        if self.steers is None:
            return ()
        batch = await self.steers.take()
        return tuple(batch)

    async def is_cancelled(self, identity: RunTarget) -> bool:
        """The cancel checkpoint (invariant #3's polling half).

        The default reads the flag through the repo, so the principal predicate
        still applies: a foreign or missing run reads as "not cancelled" rather
        than as a reason to stop — the loop has no business reacting to a row it
        cannot see.
        """
        if self.cancel is not None:
            return await self.cancel()
        run = await self.runs.get(identity.principal, identity.run_id)
        return bool(run and run.cancel_requested)

    @property
    def time(self) -> Clock:
        return self.clock or clock_mod.get_clock()


@dataclass(frozen=True)
class SteeredAdoption:
    """Notes a **resumed** run's rebuilt history already carries (T8.6).

    The awkward half of "notes are rows": a note written while no task held this run is
    adopted by ``render_history`` rather than by the queue — the watermark deliberately sits
    above it so it is not injected twice. Which means the queue, and therefore the loop's
    injection site, never sees it… and a client that renders "queued — read at the next turn"
    for a row the model has already been sent is saying something false.

    So the resuming caller, which is the only party that knows both the rows and the fact
    that it just rendered them, names them here. The loop then reports the adoption (the same
    `message.steered` frame, the same `steered_in_session` note) **without appending
    anything** — the content is already in `context`, and this is a statement about it, not a
    delivery of it.
    """

    message_ids: tuple[str, ...]
    chars: int


@dataclass(frozen=True)
class ResumePoint:
    """The calls a **resumed** run must answer before it asks the model anything.

    T8.2's crash recovery, stated as the one fact the loop cannot derive: an assistant
    turn whose tool call is still unanswered is *normally* a hole to patch (see
    :func:`repair_history`), and *occasionally* a question that was answered while nobody
    was watching. Only the caller knows which — :meth:`app.agent.assembly.RunAssembler.
    resume` reads the ``tool_call`` rows and their settled interrupts, then says "these
    ones are live, dispatch them".

    ``adopted_steers`` (T8.6) is the same kind of fact about notes: rows the rebuild rendered
    and the queue will therefore never report.

    Presence rather than emptiness is the signal: a resumed run with nothing pending still
    runs under a different config generation than the one its row names, and that changes
    the consistency check (see :func:`_require_consistent`).
    """

    calls: tuple[ModelToolCall, ...] = ()
    adopted_steers: SteeredAdoption | None = None


# ---------------------------------------------------------------------------
# Result
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LoopResult:
    """What one :func:`run_turns` call decided. Returned, not raised, for every
    designed outcome — the caller (T5.2's endpoint, T4.5's supervisor) reports
    it, and a failure of the model is not an exception in the HTTP layer."""

    status: RunOutcome
    error_code: str | None = None
    turns: int = 0
    message_ids: tuple[str, ...] = ()
    final_text: str = ""
    total_tokens: int = 0
    #: Loop-level diagnostics (never prompt content, §8.6): history repairs,
    #: catalog degradations carried from ContextBuilder.
    notes: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return self.status is RunOutcome.COMPLETED


# ---------------------------------------------------------------------------
# History repair
# ---------------------------------------------------------------------------


#: The one note :func:`_inject_steers` adds, stable rather than per-boundary: a run that
#: took notes at five boundaries has one line in `run.params_json`, because the question an
#: operator asks is "was this run steered", and the frames answer "when".
STEERED_NOTE: Final = "steered_in_session"


def regroup_tool_answers(
    messages: Sequence[ModelMessage],
) -> tuple[tuple[ModelMessage, ...], int]:
    """Put every turn's ``tool`` answers immediately behind the turn that opened them.

    Returns ``(messages, moved)`` where ``moved`` counts rows whose position changed, and
    leaves the input untouched when nothing is out of place (the ordinary case: the loop
    writes an assistant row and its tool rows back to back).

    Why this is a **per-turn block** rule rather than a global "pull all tool rows up":
    a ``tool`` row only answers one call id, and the opener that owns it is the nearest
    preceding assistant turn that named it. Moving an answer across a *later* assistant turn
    would invent a pairing that never existed; deferring a steering note past the answers of
    the turn it interrupted is exactly the order the live context had. So the scan is
    limited to the block between an assistant-with-calls and the next assistant message,
    which is the only window a steering row can be in.

    Tool rows for ids this opener never called stay put: :func:`check_tool_call_integrity`
    reports those as stray, and this function's job is placement, not repair.
    """
    out: list[ModelMessage] = []
    moved = 0
    index = 0
    total = len(messages)
    while index < total:
        message = messages[index]
        out.append(message)
        calls = {call.id for call in message.tool_calls}
        if message.role is not ModelRole.ASSISTANT or not calls:
            index += 1
            continue
        # Collect this turn's block: everything up to the next assistant message. Positions
        # are tracked by index rather than by value because two rows can be equal and still
        # be different turns' answers.
        cursor = index + 1
        block: list[ModelMessage] = []
        while cursor < total and messages[cursor].role is not ModelRole.ASSISTANT:
            block.append(messages[cursor])
            cursor += 1
        if not block:
            index = cursor
            continue
        answer_at = [
            at
            for at, item in enumerate(block)
            if item.role is ModelRole.TOOL and item.tool_call_id in calls
        ]
        if not answer_at:
            out.extend(block)
            index = cursor
            continue
        rest_at = [at for at in range(len(block)) if at not in answer_at]
        # Rows that had to cross an answer to get where they went: the steering note in
        # `[answer, note, answer]` moved, the one in `[note, answer]` also moved, and one
        # already trailing every answer did not.
        last_answer = max(answer_at)
        moved += sum(1 for at in rest_at if at < last_answer)
        out.extend(block[at] for at in answer_at)
        out.extend(block[at] for at in rest_at)
        index = cursor
    return tuple(out), moved


def repair_history(
    messages: Sequence[ModelMessage],
    *,
    pre_answered: Collection[str] = (),
) -> tuple[tuple[ModelMessage, ...], tuple[str, ...]]:
    """Make a stored history sendable, and report what was changed.

    *pre_answered* names call ids that are **about to be answered for real** — T8.2's
    resume path, where the assistant turn that opened them is still the last thing in the
    conversation and the approval that was parked on them has just arrived. Leaving them
    out of the synthesis is not an optimization: a synthesized answer plus the real one is
    two ``tool`` messages for one call id, which is the exact provider-invalid shape this
    function exists to remove. Ids that are not in the history at all are simply absent
    from both sets, so a caller may pass the whole resume list unfiltered.

    A resumed thread can carry two provider-invalid shapes, both produced by
    runs that ended unexpectedly (§4's "历史完整性可查不拒构造" is precisely why
    the loop, not the DTO, fixes them):

    * **unanswered calls** — the assistant asked for something and died before a
      result landed. Each gets a synthetic result **immediately after the
      assistant message that opened it**, not at the end of the history: Chat
      Completions requires a ``tool`` message to follow the turn that called it,
      and a steering message (§7 ``/threads/{id}/steer``) written after a
      cancelled run puts something in between. Appending at the tail would
      "repair" the history into a shape strict gateways reject with a 400 —
      i.e. make the thread permanently unresumable, which is the opposite of
      what this function is for.
    * **stray results** — a result addressing an unknown or already-answered
      call. Those are removed: keeping them is a guaranteed 400, and they
      describe nothing the model asked for.

    A third shape arrived with T8.6 and it is the reason this function is not just about
    *missing* rows: **a steering note is a `user` row written while a turn is in flight**,
    so by `message.seq` it can land between the assistant row that opened a call and the tool
    row that answers it. Rendering that order hands a strict gateway
    ``[assistant(tool_calls), user, tool]`` — a 400, on a thread that is otherwise fine, and
    permanently: every later run would replay the same interleaving. So pass 0 moves each
    turn's tool answers up to their opener and lets the note fall after them, which is the
    order the live loop would have built (§4's "在世轮次与重放历史逐字节相同" applies to a
    steered history too). Without this, `/steer` would work exactly until the process
    restarted.

    Returns ``(messages, notes)``; notes are counts and codes only, never
    content (§8.6).
    """
    messages, reordered = regroup_tool_answers(messages)
    _unanswered, stray = check_tool_call_integrity(messages)
    stray_set = set(stray)
    waiting = set(pre_answered)
    notes: list[str] = []
    if reordered:
        # A count, not a content excerpt (§8.6), and a distinct code from the two repairs
        # below: "rows were in the wrong order" and "rows were missing" are different facts
        # about how the previous process ended.
        notes.append(f"regrouped_tool_answers:{reordered}")

    # Pass 1: drop stray results, and record which call ids *are* answered by a
    # surviving tool message. The ids this run is about to answer itself join that set
    # here rather than in pass 2, because "answered" is one question and a resume must
    # not have to restate it in two places to be believed.
    kept: list[ModelMessage] = []
    answered: set[str] = set(waiting)
    dropped = 0
    for message in messages:
        if message.role.value == "tool":
            call_id = message.tool_call_id or ""
            if call_id in stray_set:
                dropped += 1
                continue
            answered.add(call_id)
        kept.append(message)
    if dropped:
        notes.append(f"repaired_stray_results:{dropped}")

    # Pass 2: answer every still-open call in place, right behind the assistant
    # turn that opened it.
    repaired: list[ModelMessage] = []
    synthesized = 0
    for message in kept:
        repaired.append(message)
        if message.role.value != "assistant" or not message.tool_calls:
            continue
        for call in message.tool_calls:
            if call.id in answered:
                continue
            answered.add(call.id)  # one answer per id, even if the id repeats
            synthesized += 1
            repaired.append(
                ModelMessage.tool_result(
                    call.id,
                    wrap_untrusted("run", CALL_UNANSWERED_MESSAGE, status="error"),
                )
            )
    if synthesized:
        notes.append(f"repaired_unanswered_calls:{synthesized}")
    # The ids this run will answer itself are recorded rather than quietly skipped:
    # "this run continued an approval that arrived while no task held it" is the one
    # fact that makes the following turn's tool rows understandable (T8.2).
    resumed = sum(
        1 for message in kept for call in message.tool_calls if call.id in waiting
    )
    if resumed:
        notes.append(f"resumed_pending_calls:{resumed}")
    return tuple(repaired), tuple(notes)


# ---------------------------------------------------------------------------
# The loop
# ---------------------------------------------------------------------------


async def run_turns(
    deps: LoopDeps,
    *,
    identity: RunTarget,
    history: Sequence[ModelMessage] = (),
    resume: ResumePoint | None = None,
) -> LoopResult:
    """Drive one run to a terminal state. See the module docstring for the
    taxonomy; :class:`LoopDeps` for what must be injected.

    *history* is what the model has already been shown — normally the thread's
    rows rendered through :func:`app.agent.context.render_history`, user message
    included (T5.2 writes that row: it owns ``client_msg_id`` idempotency). The
    loop appends to it, never re-reads it from the DB mid-run: one turn's output
    is known without a query, and re-reading would let a concurrent writer into
    this run's context (invariant #1).

    *resume* names the parked calls a **resumed** run answers first (T8.2). It is the
    only parameter that may relax the row/consistency check below, and it cannot relax
    the model half of it — see :func:`_require_consistent`.

    Raises only for ``LoopDeps`` misuse: :class:`app.core.errors.NotFoundError`
    when the named run is absent, and ``ValueError`` when the run row and the injected
    :class:`ContextBuilder` disagree (that is a wiring bug in the caller, and
    every branch below it would be recorded against the wrong capabilities).
    """
    params = deps.context.params
    run = await deps.runs.get(identity.principal, identity.run_id)
    if run is None:
        raise NotFoundError("run not found")
    _require_consistent(
        run, params.model, params.config_version, resumed=resume is not None
    )

    resumed_calls = () if resume is None else resume.calls
    # Notes the rebuild rendered into `history` instead of the queue delivering them; consumed
    # at the first boundary (see :class:`SteeredAdoption`).
    adoption = None if resume is None else resume.adopted_steers
    if resume is not None and run.config_version != params.config_version:
        # Recorded before anything else is appended, so the note is in the params
        # snapshot of every exit path — including a run that fails on its first turn.
        notes = (f"resumed_on_config_version:{params.config_version}",)
    else:
        notes = ()
    repaired, repair_notes = repair_history(
        history, pre_answered=[call.id for call in resumed_calls]
    )
    notes = _merge_notes(notes, repair_notes)
    context: list[ModelMessage] = list(repaired)
    clock = deps.time
    started = clock.monotonic()
    # The budget comes from the *row*, not from the snapshot: §6's `max_turns`
    # column records what this run was granted when it was created, which is
    # invariant #6's promise in the one direction where a reload could
    # otherwise retroactively change a live run. A disagreement is a note, not a
    # refusal — the row is the grant, the snapshot is only the default.
    max_turns = run.max_turns
    if max_turns != params.max_turns:
        notes = (*notes, f"turn_budget_from_row:{max_turns}")
    turn_count = run.turn_count
    total_tokens = 0
    message_ids: list[str] = []
    final_text = ""
    # Seconds this run spent waiting for a **human** (T8.2), subtracted from the
    # wall-clock budget at each turn boundary: ``wall_clock_s`` bounds what the agent
    # takes, and its default (1800) is the same order as the approval window, so an
    # unanswered-for-ten-minutes permission question would otherwise be the reason a run
    # reports ``wall_clock_exceeded`` — the same principle T6.2 applied to
    # ``tool_call.duration_ms``, one level up.
    waited_s = 0.0

    last_built: BuiltContext | None = None
    message_open = False

    async def finish(
        status: RunOutcome,
        error_code: str | None = None,
        *,
        details: Mapping[str, Any] | None = None,
    ) -> LoopResult:
        """The terminal write for this run.

        A closure over the loop's own bookkeeping on purpose: eleven exits all
        report the same five facts, and passing them as nine positional
        arguments is a transposition hazard that no type checker can see
        (``turns`` and ``total_tokens`` are both ``int``).
        """
        base = (
            last_built.params_summary()
            if last_built is not None
            else deps.context.params.summary()
        )
        return await _finish(
            deps,
            identity,
            status,
            error_code,
            turn_count,
            message_ids,
            final_text,
            total_tokens,
            notes,
            details=details,
            message_open=message_open,
            params={
                **base,
                "status": status.value,
                "error_code": error_code,
                "turns": turn_count,
                "turn_budget": max_turns,
                "total_tokens": total_tokens,
                "message_ids": list(message_ids),
                "notes": list(notes),
            },
        )

    try:
        # Inside the try: a sink that fails on the very first emit must still
        # leave the run terminal, and a row stuck on `pending` because the
        # announcer exploded is exactly the state T4.5 cannot distinguish from
        # a crashed process.
        await _announce_running(
            deps, identity, notes=notes, history_len=len(context), turn_budget=max_turns
        )
        if resumed_calls:
            # Answered first, asked second. The cancel check comes *before* the dispatch
            # because a run the user cancelled while their question sat unanswered must not
            # execute the thing they just declined to wait for; and the dispatch comes
            # before any model call because the history is invalid until every call the
            # assistant opened has an answer behind it (§4's pairing rule).
            if await deps.is_cancelled(identity):
                return await finish(RunOutcome.CANCELLED)
            outcomes, outcome_notes = await _dispatch_calls(
                deps, identity, calls=resumed_calls
            )
            notes = _merge_notes(notes, outcome_notes)
            context = _splice_tool_results(context, outcomes)
            waited_s += sum(outcome.waited_ms for outcome in outcomes) / 1000.0
        # The budget starts where the row already is, not at 1: T8 resumes an
        # interrupted run on the *same* row, so a run that already spent 4 of
        # 30 turns must not be given 30 more (§8.10's per-run gate).
        for turn_index in range(turn_count + 1, max_turns + 1):
            if await deps.is_cancelled(identity):
                return await finish(RunOutcome.CANCELLED)
            elapsed = clock.monotonic() - started - waited_s
            if elapsed >= params.wall_clock_s:
                return await finish(
                    RunOutcome.FAILED,
                    WALL_CLOCK_EXCEEDED,
                    details={"elapsed_s": round(elapsed, 3)},
                )

            # The steering checkpoint (T8.6), and its position is the whole contract: after
            # the cancel and budget checks (a run that is over must not spend a read on notes
            # nobody will act on), and *here* rather than anywhere else because this is the
            # one point where the previous turn's tool results are already in `context`. A note
            # is a user message, and a user message wedged between an assistant turn and the
            # tool answers it opened is the provider-invalid shape §4 exists to prevent.
            #
            # A resumed run reaches this line with its parked calls already dispatched, and
            # that is still safe: those answers are older than any note, and
            # :func:`_splice_tool_results` puts them behind the assistant turn that opened
            # them, so appending a note at the tail cannot land between the two.
            if adoption is not None:
                # Reported *before* the queue is asked, so the frame's `turn` is the request the
                # rebuild actually carries them in. One frame, then the local is cleared: a
                # resumed run that resumes again inside one task cannot re-announce.
                notes = _merge_notes(
                    notes,
                    await _report_steers(
                        deps, turn_index=turn_index, adoption=adoption
                    ),
                )
                adoption = None
            notes = _merge_notes(
                notes, await _inject_steers(deps, context, turn_index=turn_index)
            )

            built = deps.context.build(context)
            last_built = built
            notes = _merge_notes(notes, built.notes)
            message_open = True
            turn = await _one_turn(deps, built, turn_index=turn_index)
            if turn.usage is not None:
                total_tokens += await _record_usage(deps, identity, turn.usage)

            if turn.is_empty:
                # Nothing was said: no assistant row is created (an empty
                # assistant message is unsendable and would poison the next
                # turn), and the failure names the stop reason for the log.
                return await finish(
                    RunOutcome.FAILED,
                    EMPTY_RESPONSE,
                    details={"stop": turn.stop.value, "turn": turn_index},
                )

            message_id = await _persist_assistant(deps, identity, turn=turn)
            message_ids.append(message_id)
            final_text = turn.text
            context.append(turn.to_assistant_message())
            run = await deps.runs.bump_turn(identity.principal, identity.run_id)
            turn_count = run.turn_count
            await _emit(
                deps,
                EventType.MESSAGE_COMPLETED,
                {
                    "message_id": message_id,
                    "turn": turn_index,
                    "stop": turn.stop.value,
                    "chars": len(turn.text),
                    "reasoning_chars": len(turn.reasoning),
                    "tool_calls": len(turn.tool_calls),
                },
            )
            message_open = False

            # Truncation and refusal are judged *before* the tool-call branch:
            # `stop=length` with calls present means the output budget ran out
            # mid-arguments, so those arguments are incomplete JSON. Answering
            # them would spend more turns on a call that was never finished, and
            # reporting `completed` would hide that the answer was cut off.
            if turn.stop is StopReason.LENGTH:
                return await finish(
                    RunOutcome.FAILED,
                    RESPONSE_TRUNCATED,
                    details={
                        "max_tokens": params.max_tokens,
                        "truncated_tool_calls": len(turn.tool_calls),
                    },
                )
            if turn.stop is StopReason.CONTENT_FILTER:
                return await finish(RunOutcome.FAILED, CONTENT_FILTERED)

            if turn.tool_calls:
                outcomes, outcome_notes = await _dispatch_calls(
                    deps, identity, calls=turn.tool_calls
                )
                notes = _merge_notes(notes, outcome_notes)
                # Model order, and the tail: this turn's assistant message is already
                # the last thing in the context, so "after the turn that opened them"
                # and "at the end" are the same position here (T8.2's resume path is the
                # one case where they differ — see :func:`_splice_tool_results`).
                context.extend(_tool_message(outcome) for outcome in outcomes)
                waited_s += sum(o.waited_ms for o in outcomes) / 1000.0
                continue

            return await finish(RunOutcome.COMPLETED)
    except asyncio.CancelledError:
        # Shielded: a second cancel() interrupts *this* await, while the
        # terminal write still lands as an orphan task on the single-writer
        # executor. A run the user cancelled must not stay `running` because
        # cancellation arrived twice.
        return await asyncio.shield(finish(RunOutcome.CANCELLED))
    except ProviderError as exc:
        status = exc.details.get("provider_status")
        if status is not None:
            notes = _merge_notes(notes, (f"provider_status:{status}",))
        return await finish(
            RunOutcome.FAILED, PROVIDER_ERROR, details=_safe_error_details(exc)
        )
    except ModelStreamError as exc:
        # Contract violation, not an upstream outage: keep them apart in the
        # registry, because one is someone else's problem and the other is ours.
        return await finish(
            RunOutcome.FAILED, MODEL_STREAM_ERROR, details={"reason": _first_word(exc)}
        )
    except ContextError as exc:
        # T4.3's refusals land here: a reload that shrank allowed_models or
        # dropped the thread's permission mode is a *designed* outcome with a
        # stable code, not our bug. Passing its own code through keeps
        # run.error_code equal to the reason an operator would grep for.
        return await finish(RunOutcome.FAILED, exc.code, details=dict(exc.details))
    except AppError as exc:
        # The other designed API-level failures (a repo refusing the write,
        # e.g. the thread got archived mid-run).
        return await finish(
            RunOutcome.FAILED, exc.code, details={"reason": _first_word(exc)}
        )
    except Exception as exc:
        # Our bug. Record the terminal state so the row cannot hang, then
        # re-raise so the traceback survives to the supervisor and the log —
        # T4.5's crash path re-stamping `failed` is idempotent (see RunRepo).
        await _finish_safe(
            finish,
            RunOutcome.FAILED,
            INTERNAL_ERROR,
            details={"error_type": type(exc).__name__},
        )
        raise

    # Every turn spent and still going: the model kept asking for more work than
    # the run was allowed to do (§8.10's per-run gate, not a provider failure).
    return await finish(
        RunOutcome.FAILED,
        MAX_TURNS_EXCEEDED,
        details={"max_turns": max_turns},
    )


async def _report_steers(
    deps: LoopDeps, *, turn_index: int, adoption: SteeredAdoption
) -> tuple[str, ...]:
    """Say "these rows are in the model's request" for notes the rebuild already carried.

    No append, one frame, one note: the content reached `context` through
    `render_history`, so this is a report about it rather than a delivery of it. Emitted at
    the first boundary of the resumed run because that is the request the notes are in.
    """
    if not adoption.message_ids:
        return ()
    await _emit(
        deps,
        EventType.MESSAGE_STEERED,
        MessageSteeredPayload(
            turn=turn_index,
            message_ids=list(adoption.message_ids),
            chars=adoption.chars,
        ).model_dump(),
    )
    return (STEERED_NOTE,)


async def _inject_steers(
    deps: LoopDeps, context: list[ModelMessage], *, turn_index: int
) -> tuple[str, ...]:
    """Append this boundary's steering notes to *context*, and report the notes.

    Three things are true because of this function, and each is a different failure if it
    were done elsewhere:

    * **The row is not written here.** A steering note is already a `message` row — the
      endpoint wrote it, and §4 makes rows the truth. The loop adopting a note is therefore
      not an event that creates a record; the record exists even if this run dies before its
      next boundary, which is why a note survives being addressed to a run that no longer
      has a task.
    * **The order is user-last.** `context.append` at the tail is correct precisely because
      the caller runs this at a turn boundary, where the previous turn's tool results are
      already in. Any other call site would produce the interleaving that
      :func:`repair_history` exists to remove.
    * **The frame is per boundary.** `message.steered` says *these rows are in what the model
      is about to receive*. A client that queued two notes and sees one frame learns they
      were read together, which is what actually happened.
    """
    batch = await deps.take_steers()
    if not batch:
        return ()
    chars = 0
    for note in batch:
        message = ModelMessage.user(note.content)
        context.append(message)
        chars += len(message.content or "")
    await _emit(
        deps,
        EventType.MESSAGE_STEERED,
        MessageSteeredPayload(
            turn=turn_index,
            message_ids=[note.message_id for note in batch],
            chars=chars,
        ).model_dump(),
    )
    return (STEERED_NOTE,)


async def _announce_running(
    deps: LoopDeps,
    identity: RunTarget,
    *,
    notes: Sequence[str],
    history_len: int,
    turn_budget: int,
) -> None:
    """Move the row pending -> running and say so.

    ``run.started`` precedes the state edge: a client treats it as "this run
    exists, here are its parameters", so ``run.status`` is decoration on top of
    it rather than a prerequisite for reading it.
    """
    params = deps.context.params
    await deps.runs.set_status(identity.principal, identity.run_id, "running")
    await _emit(
        deps,
        EventType.RUN_STARTED,
        {
            "model": params.model,
            "turn_budget": turn_budget,
            "wall_clock_s": params.wall_clock_s,
            "config_version": params.config_version,
            # The mode the run was **born** under, which since T8.4 is not necessarily the
            # mode it ends under: a plan approval mid-run moves the thread, and this frame is
            # written before any tool has run. The other two records say their own moments —
            # ``run.params_json`` carries ``permission_mode_live`` (the mode of the last
            # assembled request) plus the ``mode_switch_in_session`` note — and on a resumed
            # run this frame appears **twice**, the second time reporting the mode the
            # resuming generation resolved from the store (see
            # :meth:`app.agent.assembly.RunAssembler.resume`). Three timestamps, one fact
            # each, no key meaning two tenses.
            "permission_mode": params.permission_mode.value,
            "tools": len(deps.context.tools),
            "history": history_len,
            "repair": list(notes),
        },
    )
    await _emit(deps, EventType.RUN_STATUS, {"status": "running"})


async def _one_turn(
    deps: LoopDeps, built: BuiltContext, *, turn_index: int
) -> ModelTurn:
    """One request, one assistant turn: forward the deltas while folding them.

    Feeding the folder *before* emitting is the order that matters: a violating
    event raises :class:`ModelStreamError` and must not have already reached the
    subscriber that is about to be told the stream broke.
    """
    await _emit(
        deps,
        EventType.MESSAGE_STARTED,
        {"turn": turn_index, "model": built.request.model},
    )
    folder = TurnFolder()
    stream = await deps.model.stream(built.request)
    #: index -> (call_id, name) already announced, so a slot whose identity arrives
    # late gets a second ``started`` frame instead of staying anonymous.
    announced: dict[int, tuple[str, str]] = {}
    async for event in stream:
        folder.feed(event)
        await _forward(deps, event, announced=announced)
    return folder.finish()


async def _forward(
    deps: LoopDeps, event: Any, *, announced: dict[int, tuple[str, str]]
) -> None:
    """Translate one seam event into its wire event (§4's mapping).

    ``UsageDelta`` is not forwarded inline: the ledger row and the ``usage``
    event are produced once per turn from the folded value, so a gateway that
    reports usage twice cannot make the transcript show two bills.
    """
    if isinstance(event, TextDelta):
        await _emit(deps, EventType.TEXT_DELTA, {"text": event.text})
    elif isinstance(event, ReasoningDelta):
        await _emit(deps, EventType.THINKING_DELTA, {"text": event.text})
    elif isinstance(event, ToolCallDelta):
        # ``announced`` records the identity a client was last told about, not merely
        # "a frame for this index went out": a gateway may open a slot with an
        # argument fragment and send the id and name afterwards, so the card is
        # created on ``index`` and its identity fills in when it arrives. Re-emitting
        # ``started`` is idempotent for a reducer that folds by ``index`` — which is
        # the published contract, and the reason the second frame is cheaper than a
        # card stuck showing "tool" for the rest of the run.
        known = announced.get(event.index, ("", ""))
        merged = (
            event.call_id or known[0],
            event.name or known[1],
        )
        if event.index not in announced or merged != known:
            announced[event.index] = merged
            await _emit(
                deps,
                EventType.TOOL_CALL_STARTED,
                ToolCallStartedPayload(
                    index=event.index,
                    call_id=merged[0] or None,
                    name=merged[1] or None,
                ).model_dump(),
            )
        if event.arguments_delta:
            await _emit(
                deps,
                EventType.TOOL_ARGS_DELTA,
                ToolArgsDeltaPayload(
                    index=event.index, delta=event.arguments_delta
                ).model_dump(),
            )


async def _dispatch_calls(
    deps: LoopDeps,
    identity: RunTarget,
    *,
    calls: Sequence[ModelToolCall],
) -> tuple[list[ToolOutcome], tuple[str, ...]]:
    """Answer every call the assistant made, in model order.

    Returns the outcomes and the notes — the *history* is the caller's business, because
    the two places that answer calls put the answers in different positions: a live turn
    appends (its assistant message is already last), while a resumed run splices (the
    turn that opened the calls is not, T8.2). Getting one row into both places is the
    provider-invalid shape :func:`check_tool_call_integrity` exists to catch, so the
    decision is made once, by the caller, instead of twice by convention.

    Unwired (M4) or missing from the runner's answer both get a refusal result
    rather than silence: an unanswered call makes the *next* request invalid for
    this thread, so a partially-answered history would turn one bad turn into an
    unrecoverable conversation.
    """
    notes: list[str] = []
    outcomes: Sequence[ToolOutcome]
    if deps.tools is None:
        notes.append("tools_unwired")
        outcomes = [
            ToolOutcome(
                call=call,
                content=TOOLS_UNWIRED_MESSAGE,
                ok=False,
                status="failed",
                code="not_wired",
            )
            for call in calls
        ]
    else:
        raw = await deps.tools.run_calls(calls)
        issued = {call.id for call in calls}
        seen: set[str] = set()
        kept: list[ToolOutcome] = []
        unexpected = 0
        for outcome in raw:
            # Both cases are runner bugs with the same consequence: a tool
            # message answering a call the model never made (or answering one
            # twice) is *stray* history, and every later request for this thread
            # would be rejected by the provider. Dropping is the only safe
            # reading, and the note says how many went missing.
            if outcome.call.id not in issued or outcome.call.id in seen:
                unexpected += 1
                continue
            seen.add(outcome.call.id)
            kept.append(outcome)
        if unexpected:
            notes.append(f"tool_runner_unexpected_results:{unexpected}")
        missing = [call for call in calls if call.id not in seen]
        if missing:
            notes.append(f"tool_runner_missing_results:{len(missing)}")
            kept.extend(
                ToolOutcome(
                    call=call,
                    content=NO_TOOL_RESULT_MESSAGE,
                    ok=False,
                    status="failed",
                    code="missing_result",
                )
                for call in missing
            )
        outcomes = kept

    by_id = {call.id: index for index, call in enumerate(calls)}
    ordered = sorted(outcomes, key=lambda o: by_id[o.call.id])
    for outcome in ordered:
        await _persist_tool_result(deps, identity, outcome)
        await _emit(
            deps,
            EventType.TOOL_CALL_COMPLETED if outcome.ok else EventType.TOOL_CALL_FAILED,
            ToolCallOutcomePayload(
                call_id=outcome.call.id,
                name=outcome.call.name,
                status=outcome.status,
                chars=len(outcome.content),
                code=outcome.code,
                preview=_preview(outcome.content),
                artifact_id=outcome.artifact_id,
            ).model_dump(),
        )
    return list(ordered), tuple(notes)


def _splice_tool_results(
    context: list[ModelMessage],
    outcomes: Sequence[ToolOutcome],
) -> list[ModelMessage]:
    """Put each answered call **behind the assistant message that opened it**.

    The same placement rule :func:`repair_history` documents for the rows it synthesizes
    (plan §4: a ``tool`` message must follow the turn that called it, and §7's ``/steer``
    can land a user row in between): appending at the tail would take a history the
    provider accepts and hand it back one a strict gateway answers 400 to — which, for a
    resumed run, would make the thread permanently unresumable, the opposite of the point.

    A call whose opening assistant turn is the last message lands in the same place the
    live path would have put it, so the two paths agree byte for byte.
    """
    opener_at: dict[str, int] = {}
    for at, message in enumerate(context):
        for call in message.tool_calls:
            # First opener wins: an id that appears twice in one conversation is already
            # the malformed shape T6.2 refuses at dispatch, and placing its answer behind
            # the first turn is the only reading that keeps any request sendable.
            opener_at.setdefault(call.id, at)
    inserts: dict[int, list[ModelMessage]] = {}
    tail: list[ModelMessage] = []
    for outcome in outcomes:
        at = opener_at.get(outcome.call.id)
        message = _tool_message(outcome)
        if at is None:
            # No assistant turn in this history opened it. Dropping it would be quieter;
            # keeping it at the tail makes the next :func:`check_tool_call_integrity`
            # report a *stray result* — a visible fact — instead of an answer that simply
            # never existed. Reachable only if the caller's resume list and the rows
            # disagree, which is a wiring bug worth seeing.
            tail.append(message)
            continue
        inserts.setdefault(at, []).append(message)
    out: list[ModelMessage] = []
    for at, message in enumerate(context):
        out.append(message)
        out.extend(inserts.get(at, ()))
    out.extend(tail)
    return out


def _preview(content: str) -> str | None:
    """The bounded head of a result, for the live card.

    ``None`` rather than ``""`` when there is nothing to show: an empty string is a
    result the tool returned, and a card cannot render "no preview" and "returned
    nothing" from the same value. Truncation is by characters, not bytes — the byte
    arithmetic already happened in the dispatcher's budget, and this slice is going
    to a screen.
    """
    if not content:
        return None
    return content[:TOOL_RESULT_PREVIEW_CHARS]


def _tool_message(outcome: ToolOutcome) -> ModelMessage:
    """The history entry for one outcome — wrapped here, and only here, so a
    live turn and a re-rendered history are byte-identical (§8.5)."""
    return ModelMessage.tool_result(
        outcome.call.id,
        render_result(
            outcome.call.name,
            outcome.content,
            status=None if outcome.ok else "error",
        ),
    )


async def _persist_assistant(
    deps: LoopDeps, identity: RunTarget, *, turn: ModelTurn
) -> str:
    """Write the assistant ``message`` row and its parts.

    Parts carry what the UI renders and nothing else: ``thinking`` is stored
    (it is display state the user may re-read) but never re-sent, which is why
    the renderer in ``app.agent.context`` skips it (§4). Tool arguments are
    stored as the model's own JSON text so a replay is byte-for-byte (§4).
    """
    parts: list[PartInput] = []
    if turn.reasoning:
        parts.append(PartInput(type="thinking", payload={"text": turn.reasoning}))
    if turn.text:
        parts.append(PartInput(type="text", payload={"text": turn.text}))
    for call in turn.tool_calls:
        parts.append(
            PartInput(
                type="tool_call",
                payload={
                    "id": call.id,
                    "name": call.name,
                    "arguments": call.arguments,
                },
            )
        )
    message, created = await deps.messages.append(
        identity.principal,
        identity.thread_id,
        role="assistant",
        parts=parts,
        run_id=identity.run_id,
    )
    assert created, "a new assistant message must be created, not deduplicated"
    return message.id


async def _persist_tool_result(
    deps: LoopDeps, identity: RunTarget, outcome: ToolOutcome
) -> None:
    """One ``role='tool'`` row per outcome, addressed to its call.

    Payload keys are exactly what ``app.agent.context`` reads back (T4.3 pinned
    that contract); ``ok`` is stored as data so a re-render reproduces the same
    ``status="error"`` marking instead of guessing it again. ``artifact_id``
    (T6.2's spill) is a *column*, not a payload key: it is the join the trace
    renderer uses, and the payload stays the model-facing text.
    """
    await deps.messages.append(
        identity.principal,
        identity.thread_id,
        role="tool",
        parts=[
            PartInput(
                type="tool_result",
                payload={
                    "call_id": outcome.call.id,
                    "name": outcome.call.name,
                    "content": outcome.content,
                    "ok": outcome.ok,
                },
                artifact_id=outcome.artifact_id,
            )
        ],
        run_id=identity.run_id,
    )


async def _record_usage(deps: LoopDeps, identity: RunTarget, usage: UsageDelta) -> int:
    """Ledger row + the run's denormalized counters (§6). Returns the turn's
    total so the loop can carry a running figure into its result and events.

    ``cost_usd`` stays 0.0: pricing is §13.2-Q8's open question, and a computed
    cost without an agreed price table would be a number people trust.
    """
    await deps.usage.record(
        identity.principal,
        run_id=identity.run_id,
        thread_id=identity.thread_id,
        model=deps.context.params.model,
        in_tok=usage.input_tokens,
        out_tok=usage.output_tokens,
        cache_read_tok=usage.cache_read_tokens,
        cache_write_tok=usage.cache_write_tokens,
    )
    await deps.runs.add_usage(
        identity.principal,
        identity.run_id,
        in_tok=usage.input_tokens,
        out_tok=usage.output_tokens,
        cache_read_tok=usage.cache_read_tokens,
    )
    await _emit(
        deps,
        EventType.USAGE,
        {
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "cache_read_tokens": usage.cache_read_tokens,
            "cache_write_tokens": usage.cache_write_tokens,
            "total_tokens": usage.total_tokens,
        },
    )
    return usage.total_tokens


async def _finish(
    deps: LoopDeps,
    identity: RunTarget,
    status: RunOutcome,
    error_code: str | None,
    turns: int,
    message_ids: Sequence[str],
    final_text: str,
    total_tokens: int,
    notes: Sequence[str],
    *,
    details: Mapping[str, Any] | None = None,
    message_open: bool = False,
    params: Mapping[str, Any] | None = None,
) -> LoopResult:
    """Terminal write, then everything that merely *reports* it.

    Ordering is the point, in both directions:

    * the row is written **first**, so a subscriber that reacts to
      ``run.finished`` by re-reading ``GET /runs/{id}`` (the frontend does) sees
      a consistent state rather than a stream that says one thing and an API
      that says another;
    * every step **after** the row write is best-effort. Once the run is
      terminal it is a recorded fact, and nothing downstream may reclassify it:
      a sink that raises on the terminal event used to fall into this function's
      caller's ``except Exception`` and stamp ``failed/internal_error`` over a
      run that had just completed and whose answer was already persisted —
      two contradictory terminal events on one stream, and a lie in the row.

    A message that was opened (``message.started`` sent) but never completed is
    closed here with ``status: "aborted"``: otherwise a client that tracks an
    open bubble has no signal that the text it streamed was never persisted, and
    the bubble hangs open forever. ``message_id`` is absent because no row exists.
    """
    await deps.runs.set_status(
        identity.principal, identity.run_id, status.value, error_code=error_code
    )
    if params is not None:
        await _best_effort(
            deps.runs.set_params(identity.principal, identity.run_id, params),
            "params write",
        )
    payload: dict[str, Any] = {
        "status": status.value,
        "turns": turns,
        "messages": len(message_ids),
        "total_tokens": total_tokens,
        "chars": len(final_text),
        "notes": list(notes),
    }
    if error_code is not None:
        payload["error_code"] = error_code
        if details:
            payload["details"] = dict(details)

    if message_open:
        await _emit_best_effort(
            deps,
            EventType.MESSAGE_COMPLETED,
            {
                "status": "aborted",
                "turn": turns + 1,
                "reason": error_code or status.value,
            },
        )
    event = {
        RunOutcome.COMPLETED: EventType.RUN_FINISHED,
        RunOutcome.FAILED: EventType.RUN_FAILED,
        RunOutcome.CANCELLED: EventType.RUN_CANCELLED,
    }[status]
    await _emit_best_effort(deps, event, payload)
    if status is not RunOutcome.COMPLETED:
        # §7's ERROR signal: a client that only watches `error` still learns why
        # the run stopped without knowing the failed/cancelled vocabulary.
        await _emit_best_effort(
            deps,
            EventType.ERROR,
            {
                "code": error_code or "cancelled",
                "message": _error_message(status, error_code),
                "turns": turns,
            },
        )
    return LoopResult(
        status=status,
        error_code=error_code,
        turns=turns,
        message_ids=tuple(message_ids),
        final_text=final_text,
        total_tokens=total_tokens,
        notes=tuple(notes),
    )


async def _best_effort(awaitable: Any, what: str) -> None:
    """Await something that must not be able to change an already-recorded
    outcome. Failures are logged, never raised: the alternative is a diagnostics
    write (or an event delivery) turning a completed run into a failed one."""
    try:
        await awaitable
    except Exception as exc:  # noqa: BLE001 - by design, see docstring
        _logger.warning(
            "%s failed after the terminal write; run state is unchanged",
            what,
            extra={"error_type": type(exc).__name__},
        )


async def _emit_best_effort(
    deps: LoopDeps, event_type: EventType, payload: Mapping[str, Any]
) -> None:
    await _best_effort(_emit(deps, event_type, payload), f"emit {event_type.value}")


async def _finish_safe(
    finish: Any,
    status: RunOutcome,
    error_code: str | None,
    *,
    details: Mapping[str, Any] | None = None,
) -> None:
    """Best-effort terminal write from an exception path.

    A failure *here* must not replace the original exception — the caller is
    about to re-raise a bug, and losing it to "could not mark the run failed"
    is the worse outcome. The row then hangs active, which is exactly what
    T4.5's restart reconciliation exists for (invariant #4).
    """
    try:
        await finish(status, error_code, details=details)
    except Exception:  # noqa: BLE001 - deliberate: nothing to salvage here
        return


def _merge_notes(existing: tuple[str, ...], added: Sequence[str]) -> tuple[str, ...]:
    """Append without repeating. ``ContextBuilder.notes`` describes the catalog
    for this *run*, so every turn re-reports the same disabled tool; keeping one
    copy is what makes ``run.params_json``'s notes readable, and the order of
    first occurrence is preserved because it is the order things went wrong."""
    seen = dict.fromkeys(existing)
    for note in added:
        seen.setdefault(note, None)
    return tuple(seen)


async def _emit(
    deps: LoopDeps, event_type: EventType, payload: Mapping[str, Any]
) -> None:
    await deps.events.emit(
        event_type,
        payload,
        visibility="internal" if event_type in INTERNAL_EVENTS else "ui",
    )


def _require_consistent(
    run: Run, model: str, config_version: int, *, resumed: bool = False
) -> None:
    """Refuse to run a row whose recorded capabilities disagree with the
    injected snapshot.

    §3 invariant #6 says no "配置不一致 at runtime" branch should exist, and the
    only way to keep that promise is to make the one place two authorities could
    disagree fail loudly at the boundary instead of spending tokens under a
    model the row does not claim.

    ``resumed`` relaxes **one half** of that, and the split is the whole point.
    :attr:`run.config_version` names a config *generation*, and generations are
    process-scoped (:meth:`app.config.snapshot.ConfigStore.bootstrap` starts every
    process at 1) — so a run continued after a restart cannot be handed its birth
    snapshot back, by construction rather than by oversight. The row's value is
    therefore kept as the evidence of what the run *started* on (it is never rewritten:
    a run row is a record), the resumed segment runs on the snapshot the caller built,
    and the difference is recorded as a note in ``run.params_json``
    (:func:`app.agent.assembly.RunAssembler.resume` owns that decision and its
    precondition — a thread is only resumed when the current generation is the one this
    process would give any new run, so the note is the only lie available, and it is a
    note about a number, not about what the model may do).
    What ``resumed`` does **not** relax is the model: a row that records a different
    model than the request will be built for is a capability claim the transcript
    already contradicts, and no restart makes that a generation-numbering artifact.
    """
    if run.model != model:
        raise ValueError(
            f"run {run.id} records model {run.model!r} but the injected"
            f" ContextBuilder resolves {model!r}: the caller built the context"
            " from a different snapshot than the one this run was created with"
        )
    if run.config_version != config_version:
        if not resumed:
            raise ValueError(
                f"run {run.id} records config_version {run.config_version} but the"
                f" injected snapshot is version {config_version}: a run must hold"
                " the snapshot it was born with"
            )
        # The one legal disagreement in this file, and it is written down rather than
        # hidden: the resumed segment's own generation goes into params_json below.
        return


def _safe_error_details(exc: ProviderError) -> dict[str, Any]:
    """Provider failures carry numbers and a class name, never upstream text
    (§8.5: an upstream body can echo our prompt)."""
    details: dict[str, Any] = {}
    status = exc.details.get("provider_status")
    error_type = exc.details.get("error_type")
    if status is not None:
        details["provider_status"] = status
    if error_type is not None:
        details["error_type"] = error_type
    return details


def _first_word(exc: BaseException) -> str:
    """The first word of an exception message — a category hint with no
    payload. Exception text can quote prompt content; the leading word cannot,
    and it is enough to tell "event after Stop" from "ended without a Stop"."""
    text = str(exc).strip()
    return text.split(" ", 1)[0][:40] if text else type(exc).__name__


def _error_message(status: RunOutcome, error_code: str | None) -> str:
    """A user-safe sentence for the ``error`` event: fixed text keyed by the
    code, never an upstream body or an exception message (§8.6)."""
    return {
        PROVIDER_ERROR: "The model provider failed to answer.",
        MODEL_STREAM_ERROR: "The model stream ended unexpectedly.",
        EMPTY_RESPONSE: "The model returned an empty answer.",
        RESPONSE_TRUNCATED: "The answer was cut off by the output limit.",
        CONTENT_FILTERED: "The provider filtered the answer.",
        MAX_TURNS_EXCEEDED: "The run reached its turn limit.",
        WALL_CLOCK_EXCEEDED: "The run reached its time limit.",
        INTERNAL_ERROR: "The run failed unexpectedly.",
    }.get(
        error_code or "",
        "The run was cancelled."
        if status is RunOutcome.CANCELLED
        else "The run failed.",
    )


__all__ = [
    "PROVIDER_ERROR",
    "CancelCheck",
    "EventSink",
    "LoopDeps",
    "LoopResult",
    "ResumePoint",
    "RunOutcome",
    "RunTarget",
    "ToolOutcome",
    "ToolRunner",
    "repair_history",
    "run_turns",
]
