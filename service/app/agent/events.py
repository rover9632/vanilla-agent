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
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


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

    # —— 工具调用（T6.8 起才有 COMPLETED/FAILED 的真实来源）——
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
    * ``source_run_id`` — set only when a subagent's event is forwarded into its
      parent's stream (T10.3); ``None`` means "this run itself".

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
