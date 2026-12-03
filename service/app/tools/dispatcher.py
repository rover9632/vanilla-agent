"""Executing what the registry allows (docs/plan.md T6.2; §4).

:class:`ToolDispatcher` implements :class:`app.tools.base.ToolRunner` — the seam
:class:`app.agent.loop.LoopDeps` accepts as ``tools``, and T6.8 is what wires the
two together (the loop keeps its own re-export of the seam types).
It owns everything between "the model asked for a call" and "the history has an
answer for it": argument validation (delegated to the registry), the permission
seam (M7 fills it), concurrency, the per-tool timeout, result truncation and
artifact spill, and the ``tool_call`` audit row.

What it deliberately does *not* own
-----------------------------------
* **Events.** The loop emits every ``tool_call.*`` frame (:mod:`app.agent.loop`
  emits ``started``/``args_delta`` as it parses the assistant turn and
  ``completed``/``failed`` when the batch is answered). Two writers for one event
  family would need an ordering argument to defend, and there is none worth having.
* **History.** The loop writes the ``role='tool'`` message part (single-writer
  rule, §3 invariant #1). The dispatcher's rows are the *audit* of the call; the
  message part is the model's memory of it. They agree because both come from the
  same ``ToolOutcome``.
* **Whether a tool may run.** That was decided when the registry built this
  generation (T6.1). The dispatcher reads the registry's four answers and obeys.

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
    ToolContext,
    ToolContractError,
    ToolFailure,
    ToolOutcome,
    ToolResult,
    ToolSpec,
    truncate_text,
)
from app.tools.registry import ToolRegistry
from app.workspace.paths import WorkspacePaths

__all__ = [
    "ERROR_MESSAGE_MAX_CHARS",
    "ArtifactWriter",
    "GateDecision",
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
class GateDecision:
    """M7's answer for one call, in the shape T6.2 can already persist.

    All three effects exist since T7.3 (:class:`app.permissions.engine.
    PermissionEngine`). ``ask`` is currently terminally refused — the row
    finishes ``denied`` with ``permission_effect='ask'`` and the model is
    told approval is not wired yet — because the interrupt channel that
    would park it in ``pending`` arrives with T8.2. The row vocabulary does
    not change for that upgrade: ``started_at`` was already written by
    :meth:`ToolCallRepo.mark_running` (never ``start``), so a parked
    ``pending`` row keeps meaning "asked, unanswered" instead of a new state,
    and the ask/deny *distinction* lives in ``permission_effect`` — which is
    why no fourth status or failure code was invented here (§6 audit: one
    fact, one column).
    """

    effect: Literal["allow", "deny", "ask"]
    reason: str = ""
    #: ``config/permissions.yaml:12``-shaped evidence (§6: evidence only, never
    #: a foreign key back to a writable rule row — ADR-015).
    rule_source: str | None = None
    grant_scope: Literal["once", "session", "none"] | None = None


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


def _clamp_text(value: str, limit: int) -> str:
    return value if len(value) <= limit else value[:limit] + "…"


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
            return ToolOutcome(
                call=call,
                content=_failure_text(call.name, found.reason or "unknown tool"),
                ok=False,
                status="failed",
                code=_args_failure_code(args_outcome.code),
            )

        binding = found.binding
        spec = binding.spec
        refused = await self._start_row(call, spec)
        if refused is not None:
            # Two different reasons, both meaning "there is no row for us to
            # finish": a replayed call id (the UNIQUE) and a run this principal can
            # no longer see (deleted mid-flight, or a wiring mistake). Naming them
            # separately is the point — the second is our bug, and a generic
            # "already dispatched" would hide it for a week.
            refusal, refusal_code = refused
            return ToolOutcome(
                call=call,
                content=refusal,
                ok=False,
                status="failed",
                code=refusal_code,
            )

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
        if decision is not None and decision.effect == "ask":
            # T7.3 interim semantics, replaced wholesale by T8.2: there is no
            # channel to ask over yet, so the ask is *terminally refused* —
            # the honest fail-closed reading of "requires approval" with no
            # approver reachable. The row still finishes (never parked
            # ``pending``): a dispatched call without an interrupt owner
            # would strand until the next boot's reclaim, and a model waiting
            # on an answer nobody can give is worse than one it can route
            # around. ``permission_effect`` records the truth — ``ask`` — so
            # the audit answers "what was refused for approval" without
            # parsing text, and ``started_at`` stays NULL exactly as for a
            # deny: nothing ran.
            await self._finish(
                call,
                status="denied",
                error_message=_clamp_text(
                    decision.reason or "approval required",
                    ERROR_MESSAGE_MAX_CHARS,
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
                    + "); approval is not wired yet (M8), so the call was "
                    "refused",
                ),
                ok=False,
                status="denied",
                # reused, not renamed: the model's next move ("ask the user,
                # change approach") is the same for deny and unresolvable ask;
                # the distinction is evidence (`permission_effect`), and
                # inventing a 21st ToolFailure code would churn the wire,
                # the TS types, and the card badges for one sentence.
                code="denied",
            )

        return await self._invoke(call, ctx, spec, args_outcome.args, decision)

    async def _invoke(
        self,
        call: ModelToolCall,
        ctx: ToolContext,
        spec: ToolSpec,
        args: Mapping[str, Any],
        decision: GateDecision | None,
    ) -> ToolOutcome:
        assert spec.handler is not None  # registry: handler=None is never offered

        # ``mark_running`` is a compare-and-set on ``pending``. Losing it means
        # someone else closed the row between registration and execution — M8's
        # cancel path will do exactly this — and running a handler whose call is
        # already recorded as finished would produce an effect nobody can account
        # for. So the row's state, not a flag of ours, decides whether to proceed.
        if not await self._tool_calls.mark_running(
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
            async with asyncio.timeout(ctx.limits.timeout_s):
                result = await spec.handler(ctx, args)
        except TimeoutError:
            return await self._fail(
                call,
                "timeout",
                f"timed out after {ctx.limits.timeout_s:g}s "
                f"(this build's limit for {spec.name})",
                duration_ms=self._duration(started),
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

        return await self._settle(call, ctx, result, self._duration(started), decision)

    async def _settle(
        self,
        call: ModelToolCall,
        ctx: ToolContext,
        result: ToolResult,
        duration_ms: int,
        decision: GateDecision | None,
    ) -> ToolOutcome:
        """Truncate/spill, write the terminal row, hand the loop its outcome.

        The order is the one the invariants demand: the artifact exists *before*
        its id is reported (``message_part.artifact_id`` is a foreign key, and the
        loop writes that part straight after), and the row is finished before the
        outcome returns (a client that reads ``GET /runs/{id}/events`` right after
        the turn must see the call).
        """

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
    ) -> ToolOutcome:
        """Refuse a call and close its row with the same reason.

        ``code`` is a required argument rather than a default precisely so that
        adding a failure path here forces the question "what is this one called" —
        a call the UI cannot classify is the failure mode T6.8 exists to remove.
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
        )

    async def _start_row(
        self, call: ModelToolCall, spec: ToolSpec
    ) -> tuple[str, ToolFailure] | None:
        """Register the call. Returns ``None`` on success, else the refusal's
        ``(model-facing text, code)`` pair — the text for the history, the code for
        the row the trace reads.

        ``args_json`` is left at its ``'{}'`` default here: the model's verbatim
        JSON text is already preserved in the assistant part (T4.4), and this column
        is the audit of *what the handler was given* — storing a dict the validator
        refused, or one a lax coercion invented, would make the row disagree with the
        call. M7/M8 can pass the canonical validated dict once the approval path
        makes the distinction matter.
        """
        try:
            await self._tool_calls.start(
                self._principal,
                self._run_id,
                call_id=call.id,
                tool_name=spec.name,
                namespace=spec.namespace.value,
                kind=spec.kind.value,
                args=None,
            )
        except sqlite3.IntegrityError:
            return (
                _failure_text(
                    call.name,
                    f"call id {call.id!r} was already dispatched in this run",
                ),
                "replayed_call",
            )
        except NotFoundError:
            return (
                _failure_text(
                    call.name,
                    "its run is no longer visible, so the call was not executed",
                ),
                "run_invisible",
            )
        return None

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
