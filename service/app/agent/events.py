"""The event vocabulary (docs/plan.md §4's ``app/agent/events.py`` enum half).

ADR-002 makes ``event_log`` the single truth stream, and every consumer —
SSE, the frontend reducer, the trace inspector, HITL waiting, subagent
forwarding — names its signals with these values. That makes this the one
agent-layer file whose *strings* are part of the public wire format, so two
rules are binding:

* **The value is the contract, not the member name.** ``event:`` in SSE carries
  :attr:`EventType`'s value, and the web reducer matches on it; renaming a
  member is free, changing a value breaks every client built before the change.
  Values are therefore dot-lowercase and frozen at publication.
* **Members are declared ``NAME = "value"``** (§4's note 2). ``StrEnum`` accepts
  a bare ``A, B, C`` body in source but treats it as an alias-style definition
  that yields no usable ``.value`` mapping for schema generation — T5.3's
  ``make gen-ts`` would emit an empty union and the "drift fails the build"
  guarantee would quietly die here instead of where it is enforced. A guard test
  pins that every member's value is a dotted lowercase name and that the set of
  values equals §4's published list.

The :class:`Event` envelope arrives here too (§4's home for it) rather than in
:mod:`app.agent.sse`, because it has two producers with one contract: the
``event_log`` writer and the SSE encoder, and both must agree that ``cursor`` is
``event_log.id`` and ``seq`` is run-local (invariant #2). This module stays
import-free of ``app.db`` all the same — the conversions between a stored row and
an envelope live in :mod:`app.agent.sse`, which is the only place that owns both
sides. T4.4's loop produces events through an injected sink
(:mod:`app.agent.loop`) that takes ``(EventType, payload)``: the sink assigns
``seq``/``cursor``, so the loop never invents ordering facts it does not own.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.tools.base import ToolCallStatus, ToolFailure


class EventType(StrEnum):
    """Every signal that can appear on ``event_log.type`` / an SSE ``event:``.

    Grouped by producer, which is also the lifecycle order a client sees:
    run boundaries, then assistant-message content, then tool calls, then the
    HITL/permission pair, then hooks and subagents, then out-of-band facts
    (usage, context compaction, errors, heartbeats).
    """

    # —— run 边界（T4.4 的 loop 产出；终态三选一，之后不再有事件）——
    RUN_STARTED = "run.started"
    RUN_STATUS = "run.status"
    RUN_FINISHED = "run.finished"
    RUN_FAILED = "run.failed"
    RUN_CANCELLED = "run.cancelled"

    # —— assistant 轮的内容（增量即 SSE 载荷，本层不缓冲 ——
    MESSAGE_STARTED = "message.started"
    TEXT_DELTA = "text.delta"
    THINKING_DELTA = "thinking.delta"
    MESSAGE_COMPLETED = "message.completed"
    # T8.6：运行中引导被注入到下一轮请求的时刻（§7 的 /steer 写行，本帧说「模型已读到」）
    MESSAGE_STEERED = "message.steered"

    # —— 工具调用（T6.8 起载荷类型化；completed/failed 共用一个模型）——
    TOOL_CALL_STARTED = "tool_call.started"
    TOOL_ARGS_DELTA = "tool_call.args_delta"
    TOOL_CALL_COMPLETED = "tool_call.completed"
    TOOL_CALL_FAILED = "tool_call.failed"

    # —— HITL（§8：中断的事实入库，中断的效果不入库）——
    PERMISSION_REQUESTED = "permission.requested"
    PERMISSION_RESOLVED = "permission.resolved"
    INTERRUPT_RAISED = "interrupt.raised"
    INTERRUPT_RESOLVED = "interrupt.resolved"

    # —— hooks（T12.3）——
    HOOK_STARTED = "hook.started"
    HOOK_FINISHED = "hook.finished"
    HOOK_BLOCKED = "hook.blocked"

    # —— subagents（T10.3：子事件带 source_run_id 汇入父流）——
    SUBAGENT_STARTED = "subagent.started"
    SUBAGENT_FINISHED = "subagent.finished"

    # —— 上下文与账务 ——
    CONTEXT_COMPACTED = "context.compacted"
    USAGE = "usage"

    # —— 带外 ——
    ERROR = "error"
    HEARTBEAT = "heartbeat"


class Event(BaseModel):
    """The one envelope every externally visible run fact travels in (§4).

    Wire contract, field by field — a client parses these names, so they are as
    frozen as :attr:`EventType`'s values:

    * ``cursor`` — ``event_log.id``, globally monotonic, and *the only* thing a
      client needs to remember to resume (SSE ``id:``, §7's ``Last-Event-ID``);
    * ``seq`` — run-local, monotonic per run, and what makes a reducer able to
      deduplicate without knowing anything about other runs on the thread
      (§12's SSE risk row: dedup on ``(run_id, seq)``);
    * ``v`` — the envelope version, a literal today and the field a future
      incompatible change must bump instead of breaking every old client;
    * ``source_run_id`` — the **delegating** run, on a frame a subagent wrote
      (T10.3): every event of a child run carries the id of the run that asked for
      it, which is what makes "子事件带 ``source_run_id`` 汇入父流" (§3 invariant #1)
      one SQL-free predicate on the read side instead of a tree walk. ``None`` means
      "this frame is its own run's, addressed to whoever follows that run". It is
      *not* the child's id — the child's identity is already :attr:`run_id`, and a
      second field repeating it would be a second author of one fact. The two frames
      a parent authors *about* a delegation (``subagent.*``) therefore carry
      ``source_run_id=None``: they are the parent's own events, and the child's id is
      in their payload, where the sentence belongs.

    **No ``visibility`` field, deliberately.** ``event_log.visibility`` decides
    which *stream* an event may appear on; a frame that reached a client has
    already passed that gate, so carrying the answer would invite the client to
    re-gate a fact it was never supposed to see (§8.2's direction of trust). The
    key set is otherwise always complete — ``source_run_id: null`` rather than an
    absent key — because a stable shape is worth more to a reducer than a few
    bytes, and T5.3's generated types describe one object, not two.

    Pydantic rather than a dataclass because this is the object T5.3 turns into
    TypeScript: the JSON Schema *is* the deliverable.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    v: Literal[1] = 1
    seq: int = Field(ge=1)
    cursor: int = Field(ge=1)
    ts: datetime
    thread_id: str
    run_id: str
    source_run_id: str | None = None
    type: EventType
    payload: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Tool-call payloads (T6.8)
# ---------------------------------------------------------------------------

#: How much of a tool's answer rides on the event, in characters.
#:
#: The full text is already durable — once as the ``tool_result`` part and, when it
#: overflowed the result budget, once as a ``tool_output`` artifact — so this is a
#: deliberate *third* copy, priced in event_log bytes. It buys the one thing the
#: other two cannot: a card that shows what the call returned while the run is
#: still going, instead of a spinner that only fills in when the terminal frame
#: triggers a history refetch. A multi-turn run would otherwise show every tool as
#: "done, 12k chars" and never say what any of them said.
#:
#: Sized to a screenful of a terminal UI, not to the result budget (64 KiB default,
#: :class:`app.tools.registry.ToolLimits`): past a few dozen lines the reader wants
#: the whole thing, which is what the history row and the artifact are for.
TOOL_RESULT_PREVIEW_CHARS: Final = 2000


class ToolCallStartedPayload(BaseModel):
    """A call the model has begun emitting.

    ``index`` is the assistant turn's own ordering (0-based) and the only field
    guaranteed on the first frame: a gateway may open a slot with an argument
    fragment and send the id and name afterwards, which
    :class:`app.agent.model.TurnFolder` tolerates until the turn is folded (it then
    requires both, per slot). So a card is created on ``index`` and its identity
    fills in as it arrives — and a reducer that keyed cards on ``call_id`` would
    either drop those frames or invent a card per fragment.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    index: int = Field(ge=0)
    call_id: str | None = None
    name: str | None = None


class ToolArgsDeltaPayload(BaseModel):
    """One fragment of the arguments JSON, appended to its card's buffer.

    Still text, never an object (§4's "工具参数全程是 JSON 文本"): a partial JSON
    document is not a value, and a reducer that tried to parse each fragment would
    fail on every call with more than one chunk.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    index: int = Field(ge=0)
    delta: str


class ToolCallOutcomePayload(BaseModel):
    """How one call ended — the same model for ``tool_call.completed`` and
    ``tool_call.failed``, because they are one fact with two spellings.

    Published event values cannot be renamed (:class:`EventType`'s contract), and
    ``tool_call.denied`` does not exist in the frozen vocabulary, so a denial and a
    cancellation travel as ``failed`` with a ``status`` that says otherwise. That is
    exactly why ``status`` and ``code`` are here: without them a card could not tell
    "the tool broke" from "a rule stopped it", and the reader would have to parse
    ``content`` to find out — text that is written for the model and reworded when
    someone improves it.

    ``chars`` is the *full* result length and ``preview`` the bounded head of it, so
    a client can say "showing 2,000 of 41,902 characters" instead of implying the
    call returned a sentence.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    call_id: str
    name: str
    status: ToolCallStatus
    chars: int = Field(ge=0)
    #: ``None`` exactly when ``status == "completed"`` (the loop's own guard: a
    #: failure with no code is a gap in :data:`app.tools.base.ToolFailure`).
    code: ToolFailure | None = None
    preview: str | None = None
    #: Set when the full output was spilled to an artifact (T6.2), i.e. when the
    #: trace has a second file to fetch. Not a URL: §7's redaction and §8.2's
    #: ownership both resolve an id against the caller's principal.
    artifact_id: str | None = None


# ---------------------------------------------------------------------------
# Interrupt payloads (T8.1)
# ---------------------------------------------------------------------------


class MessageSteeredPayload(BaseModel):
    """§7's `/steer` note entering the model's next request (T8.6).

    One frame per **turn boundary**, not per row: several notes can be waiting when the
    boundary arrives, and a client that has to render "your two notes were read together"
    should not have to guess that from two frames that look unrelated. It is also the
    honest granularity — the loop's act is one injection of a queue.

    The fact this carries is *narrow and checkable*: these rows are now in what the model
    is about to be sent, at this turn. It is not "the model followed the instruction", and
    it is not the row's existence either — the row exists from the moment `POST /steer`
    returns, and this frame says the run reached the boundary that reads it. A note whose
    run ends before its boundary simply never produces this frame, which is the truth
    rather than a lost update: the row stays in the thread's history and the next run
    sees it there.

    ``turn`` is the loop's own 1-based turn index (the same number `message.started`
    reports), so a client can place the note beside the answer it shaped.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    turn: int = Field(ge=1)
    message_ids: list[str] = Field(min_length=1)
    chars: int = Field(ge=0)


class InterruptRaisedPayload(BaseModel):
    """A wait that just opened: here is what is being asked.

    ``prompt`` is the render-ready body the approval dialog needs *from the
    stream* — a client that only watched the SSE feed must be able to show the
    question without a follow-up ``GET /interrupts``. The producer (T8.2's
    permission gate, T8.3's `ask_user`, T8.4's plan approval) owns its shape
    per ``type``; the envelope keeps it an open dict because one pair of event
    types serves four kinds, and a four-way discriminated union is a change
    the frontend can absorb later, not a wire break.

    What may **not** be in here is configuration identity (§13-D6): no
    ``rule_source``, no file name, no YAML. ``prompt`` rides to the user *and*
    is replayable from ``event_log`` forever, so the gate's T7.6 sentence
    discipline is what this payload inherits — the field that carries the
    explanation channel (`note`, `grant_pattern`) is this one.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    interrupt_id: str
    #: The §4 vocabulary, restated here (this module may not import
    #: ``app.db``); a guard case pins it equal to
    #: :data:`app.db.interrupts.INTERRUPT_TYPES`.
    type: Literal["permission", "question", "plan_approval", "elicitation"]
    prompt: dict[str, Any] = Field(default_factory=dict)


class InterruptResolvedPayload(BaseModel):
    """A wait that closed, whichever way it closed.

    **One event for all three endings, by ``status``.** The vocabulary has no
    ``interrupt.expired`` / ``interrupt.cancelled`` and values are frozen
    (§4's contract rule: a published value outlives every rationale for
    adding one), so expiry and cancellation travel on ``interrupt.resolved``
    as what they are — the wait being resolved *not by an answer*. A reducer
    that treated ``status != "resolved"`` as a dialog answer would be reading
    a lie out of a truthful row, which is why ``status`` is required here
    rather than inferable from ``response is None``.

    ``response`` mirrors the row: present exactly when a human answered
    (``"resolved"``). It is the *recorded* answer, so a replay of this event
    and a ``GET /interrupts`` read cannot disagree.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    interrupt_id: str
    status: Literal["resolved", "expired", "cancelled"]
    response: dict[str, Any] | None = None


# ---------------------------------------------------------------------------
# Subagent payloads (T10.3)
# ---------------------------------------------------------------------------


class SubagentStartedPayload(BaseModel):
    """A delegation that just began: one run working inside another's tool call.

    Authored by the **parent's** recorder, not the child's (:mod:`app.agent.forward`),
    for the reason invariant #1 gives: the parent's task is the one that called
    ``task``, so it is the only writer that may append to the parent's ``seq`` series.
    That is also why these two frames exist at all — the child's own frames already
    arrive on the same stream (they carry ``source_run_id``), but a reader folding the
    parent's transcript needs the *boundary* of the delegation to hang them under, and
    needs it before the child's first delta, because a card that appears only once the
    sub-agent has said three sentences reads as a glitch.

    ``depth`` is the child's level (its children are one deeper) and comes from the
    walked chain in :mod:`app.agent.spawn`, not from ``params_json`` — the same reason
    the budget walk distrusts that column: the child's own terminal write overwrites it.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    #: The delegated run — the id every one of the child's frames carries, which is how
    #: a reducer joins them to this card.
    run_id: str
    #: The ``config/agents/<name>.md`` name this generation resolved. A label, not an
    #: address: the file's identity is ``agent_sha256`` in ``params_json``.
    agent: str
    #: The provider's tool-call id of the ``task`` call that caused this delegation — the
    #: key a card is folded on (:class:`ToolCallStartedPayload.call_id`), which is what lets
    #: a reader hang the child under the right call rather than under "somewhere in this run".
    call_id: str | None = None
    depth: int = Field(ge=0)
    #: The definition's resolved turn grant: whether a child that stopped at 10 turns
    #: ran out or finished is a question this number answers.
    max_turns: int = Field(ge=1)
    #: Seconds this call waits for the child — ``min(timeout_s, parent's remaining)``.
    #: Human approval time is not billed against it (see
    #: :attr:`SubagentFinishedPayload.waited_ms`), so this bounds the child's *work*.
    deadline_s: float | None = None


class SubagentFinishedPayload(BaseModel):
    """A delegation that ended, whichever way it ended.

    Exactly one of these per :class:`SubagentStartedPayload`, and the pairing is the
    point: an open delegation under a terminal run is a trace that stopped believing
    something, which is what a reader should be able to count rather than infer. The
    spawner therefore emits it on every path that returns after the child started —
    completed, failed, cancelled, timed out — and never for a refusal that made no run
    (``unknown_agent``, over budget): "the model asked and was told no" is already the
    ``tool_call`` row's story, and a frame with no card under it would be a second
    author of that sentence.

    ``status`` is the *delegation's* outcome as the parent read it —
    :class:`app.tools.builtin.task.TaskReport`'s vocabulary, not the child's
    ``run.finished``/``run.failed`` spelling: a child that finished its turns but whose
    answer arrived after the parent gave up reads ``timeout`` here and ``completed`` on
    its own row, and both statements are true.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str
    agent: str
    status: Literal["completed", "failed", "cancelled", "timeout"]
    #: The reason inside that status: the child's ``run.error_code``, or the spawn-side
    #: code (``spawn_timeout``) when the parent's bound was the one that ended it.
    code: str | None = None
    turns: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    #: Seconds a **human** spent holding one of this child's approvals (T10.3). Refunded
    #: to the parent's wall clock through :attr:`app.tools.base.ToolOutcome.waited_ms`,
    #: for the reason :class:`app.tools.dispatcher.Approval` gives: ``wall_clock_s``
    #: bounds what the agent takes, and an approval nobody has read yet must not be the
    #: reason a run reports ``wall_clock_exceeded``.
    waited_ms: int = Field(default=0, ge=0)
