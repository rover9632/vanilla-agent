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

Scope of this file is deliberately one enum: the :class:`Event` *envelope*
(``v``/``seq``/``cursor``/``ts``/ids/``payload``/``visibility``) arrives with
T5.1, because its consumers are the SSE encoder and the ``event_log`` writer and
both need ``Last-Event-ID`` replay semantics decided in the same review. T4.4
produces events through an injected sink (:mod:`app.agent.loop`) that takes
``(EventType, payload)`` — the sink assigns ``seq``/``cursor``, so the loop never
invents ordering facts it does not own (invariant #2).
"""

from __future__ import annotations

from enum import StrEnum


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
