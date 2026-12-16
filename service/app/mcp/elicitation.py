"""MCP elicitation as an interrupt row (docs/plan.md T11.4).

An MCP server may ask the user a question mid-tool-call. The answer has to
travel: server → SDK session → **this module** → interrupt row → frontend
card → ``POST /interrupts/{id}/resolve`` → back down the same chain into an
``ElicitResult``. ``sampling`` (the mirror channel, a server asking US to run
an LLM call) is deliberately not implemented: the SDK's default callback
answers any such request with a clear ``ErrorData`` and the capability is
never advertised — "not supported" stays a sentence the server can read.

The architecture constraint this file exists for
-------------------------------------------------
The SDK delivers an elicitation to the ``elicitation_callback`` from the
session's own dispatcher task — *not* the task that called ``call_tool``
(verified against a real stdio transport: a contextvar set around the call
reads ``None`` inside the callback). Meanwhile the interrupt machinery has a
hard rule (:meth:`app.hitl.interrupts.InterruptService.raise_interrupt`'s
caller contract, invariant #1): the wait is raised **inside the run's task**,
because it moves that run's row to ``awaiting_input`` and publishes on that
run's event sequence.

So the two halves are joined by a rendezvous instead of a contextvar:

* :meth:`Elicitations.drive` runs in the RUN task (called by the bridge
  handler): it holds the per-server slot, launches the actual
  ``call_tool``, and interleaves "call finished" with "elicitation
  arrived". Each arrival is parked through the real HITL path — row,
  status flip, event, wait — in its own task, exactly where the contract
  says it must happen.
* :meth:`Elicitations.callback` runs in the SESSION task (registered on the
  SDK Client by :mod:`app.mcp.clients`): it drops the request into the
  server's slot and awaits a private future the run task settles with the
  human's answer. If there is no active call for that server — which for a
  classic server should be impossible, since elicitation only rides an open
  request — the callback says so with an ``ErrorData`` rather than inventing
  an owner.

The slot is unambiguous because of the per-server call lock (plan T11.4's
accepted trade-off): one MCP tool call per server connection at a time, so
"the call that owns this server right now" is a well-defined single run.
Calls to *other* servers, and every builtin tool, stay parallel.

Restart semantics, stated plainly: the callback future is process memory.
A process death mid-elicitation kills the session (the server's back-channel
closes with it) and the boot sweep expires the row; the run resumes, the
bridge re-dispatches the call, and the server asks again. Nothing here
promises an elicitation survives a restart — same posture as a permission
ask whose server-side call already died.

Human-wait budget: the dispatcher's per-call ``timeout_s`` wraps the whole
handler INCLUDING the elicitation park. That is deliberate: the tool call is
the unit being budgeted, and a wedged server plus an absent human should not
become an unbounded park (T8's ``self_bounded`` exemption belongs to waits
that own their durable deadline; this one rides the call's).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any, Final

from mcp import types as mcp_types

from app.core.errors import InvalidRequestError, NotFoundError
from app.core.principal import Principal
from app.db.interrupts import InterruptRepo
from app.db.runs import RunRepo
from app.hitl.interrupts import InterruptService, Resolution
from app.hitl.prompts import (
    ElicitationAnswer,
    ElicitationAnswerError,
    ElicitationPrompt,
    checked_elicitation_answer,
    elicit_prompt,
)

__all__ = [
    "ELICITATION_INTERRUPT",
    "Elicitations",
    "MCPCallContext",
]

log: Final = logging.getLogger(__name__)

ELICITATION_INTERRUPT: Final = "elicitation"

#: An error code the SDK maps to a JSON-RPC failure for server-initiated
#: requests: -32600 (invalid request) reads as "we are not set up to serve
#: this" on the server side.
_NO_CONTEXT_ERROR = mcp_types.ErrorData(
    code=mcp_types.INVALID_REQUEST,
    message=(
        "this client cannot present the request: no active tool call owns "
        "this server connection right now"
    ),
)


@dataclass(frozen=True)
class MCPCallContext:
    """The run identity one MCP call belongs to (from its ``ToolContext``)."""

    principal: Principal
    thread_id: str
    run_id: str


@dataclass
class _Slot:
    """One server's in-flight call, as the callback side sees it."""

    queue: asyncio.Queue[tuple[mcp_types.ElicitRequestParams, asyncio.Future[Any]]]
    outstanding: set[asyncio.Future[Any]] = field(default_factory=set)


class Elicitations:
    """The rendezvous described in the module docstring.

    One instance per process (one :class:`MCPClients`), built in
    :func:`app.main.build_runtime` beside the other HITL collaborators.
    """

    def __init__(
        self,
        hitl: InterruptService,
        interrupts: InterruptRepo,
        runs: RunRepo,
    ) -> None:
        self._hitl = hitl
        self._interrupts = interrupts
        self._runs = runs
        self._slots: dict[str, _Slot] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    # ------------------------------------------------------------------
    # session-task side
    # ------------------------------------------------------------------

    def callback_for(
        self, server: str
    ) -> Callable[..., Awaitable[mcp_types.ElicitResult | mcp_types.ErrorData]]:
        """The ``elicitation_callback`` for one server's SDK Client."""

        async def _callback(
            _context: Any, params: mcp_types.ElicitRequestParams
        ) -> mcp_types.ElicitResult | mcp_types.ErrorData:
            slot = self._slots.get(server)
            if slot is None:
                log.warning(
                    "elicitation from %r arrived with no active call; refused", server
                )
                return _NO_CONTEXT_ERROR
            fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
            slot.outstanding.add(fut)
            await slot.queue.put((params, fut))
            try:
                return await fut
            finally:
                slot.outstanding.discard(fut)

        return _callback

    # ------------------------------------------------------------------
    # run-task side
    # ------------------------------------------------------------------

    async def drive(
        self,
        server: str,
        run: MCPCallContext,
        invoke: Callable[[], Awaitable[Any]],
    ) -> Any:
        """Run one MCP call with elicitation parking, inside the run's task.

        Returns whatever ``invoke()`` returns. Raises whatever it raises —
        including :class:`asyncio.CancelledError`, which the ``finally`` turns
        into a clean settle of every parked callback (they must not outlive
        the call, or the session's dispatcher task would wait forever).
        """
        lock = self._locks.setdefault(server, asyncio.Lock())
        async with lock:
            slot = _Slot(queue=asyncio.Queue())
            self._slots[server] = slot
            task = asyncio.ensure_future(invoke())
            try:
                while True:
                    getter = asyncio.create_task(slot.queue.get())
                    done, _ = await asyncio.wait(
                        {task, getter}, return_when=asyncio.FIRST_COMPLETED
                    )
                    if getter in done:
                        params, fut = getter.result()
                        await self._park(server, run, params, fut)
                        continue
                    # the call finished first; drop the idle getter
                    getter.cancel()
                    with suppress(asyncio.CancelledError):
                        await getter
                    return task.result()
            finally:
                self._slots.pop(server, None)
                if not task.done():
                    task.cancel()
                    with suppress(asyncio.CancelledError, Exception):
                        await task
                # settle anything the callback is still awaiting
                for fut in list(slot.outstanding):
                    if not fut.done():
                        fut.set_result(mcp_types.ElicitResult(action="cancel"))

    async def _park(
        self,
        server: str,
        run: MCPCallContext,
        params: mcp_types.ElicitRequestParams,
        fut: asyncio.Future[Any],
    ) -> None:
        """Raise the interrupt and park on it — in the RUN task (contract)."""
        prompt = elicit_prompt(server, params)
        if prompt is None:
            fut.set_result(
                mcp_types.ErrorData(
                    code=mcp_types.INVALID_REQUEST,
                    message=(
                        "the elicitation request is not presentable by this "
                        "client (unusable schema, unsupported mode, or non-http url)"
                    ),
                )
            )
            return
        final = await self._hitl.raise_interrupt(
            run.principal,
            run_id=run.run_id,
            thread_id=run.thread_id,
            type=ELICITATION_INTERRUPT,
            prompt=prompt.model_dump(mode="json"),
            tool_call_id=None,
        )
        fut.set_result(_result_for(final))

    # ------------------------------------------------------------------
    # resolve-route side
    # ------------------------------------------------------------------

    async def answer(
        self,
        principal: Principal,
        interrupt_id: str,
        *,
        response: dict[str, Any],
        scope: object | None = None,
    ) -> Resolution:
        """Validate one answer against the stored prompt, and land it.

        Mirrors :meth:`app.hitl.questions.QuestionAsks.answer`: row first
        (the repo's CAS is the arbiter), validation against the STORED
        prompt — never against the request's self-description — then the
        service's resolve, which owns row→waiter→event ordering.
        """
        prior = await self._interrupts.get(principal, interrupt_id)
        if prior is None:
            raise NotFoundError("interrupt not found")
        if scope is not None:
            # "how long should this answer hold" is a permission concept; an
            # elicitation answers ONE server request and remembers nothing
            # (the questions channel refuses the same field, §7).
            raise InvalidRequestError(
                "scope describes an approval; an elicitation answer is not one",
                details={"field": "scope", "interrupt_type": ELICITATION_INTERRUPT},
            )
        if prior.type != ELICITATION_INTERRUPT:
            raise InvalidRequestError(
                "this answer is for an elicitation row",
                details={"interrupt_type": prior.type},
            )
        try:
            answer = ElicitationAnswer.model_validate(response)
        except Exception as exc:  # pydantic ValidationError included
            raise InvalidRequestError(
                f"not a valid elicitation answer: {exc}",
                details={"interrupt_type": ELICITATION_INTERRUPT},
            ) from exc
        try:
            prompt = ElicitationPrompt.model_validate(prior.prompt)
        except Exception as exc:  # pydantic ValidationError: a hand-inserted or
            # stale-shape row — refuse cleanly instead of crashing the resolve route
            raise InvalidRequestError(
                "the stored elicitation prompt is not readable",
                details={"interrupt_type": ELICITATION_INTERRUPT},
            ) from exc
        try:
            answer = checked_elicitation_answer(prompt, answer)
        except ElicitationAnswerError as exc:
            raise InvalidRequestError(str(exc), details={"field": "response"}) from exc
        run = await self._runs.get(principal, prior.run_id)
        woke = self._hitl.has_waiter(prior.id)
        interrupt = await self._hitl.resolve(
            principal, interrupt_id, response=answer.as_response()
        )
        return Resolution(
            interrupt=interrupt,
            run_id=prior.run_id,
            thread_id=None if run is None else run.thread_id,
            # An elicitation is a one-shot question: nothing to remember
            # (its ``action`` is this request's answer, not a standing grant).
            scope=None,
            woke_waiter=woke,
            needs_resume=not woke
            and run is not None
            and run.status == "awaiting_input",
            grant_pattern=None,
        )


def _result_for(
    final: Any,
) -> mcp_types.ElicitResult | mcp_types.ErrorData:
    """A settled interrupt row → what the server gets back.

    ``expired`` and ``cancelled`` both become ``action='cancel'`: from the
    server's side there is one sentence for "the human did not answer", and
    the difference lives in the row where auditors read it.
    """
    if getattr(final, "status", None) == "resolved" and isinstance(
        final.response, dict
    ):
        action = final.response.get("action")
        content = final.response.get("content")
        if action in ("accept", "decline", "cancel"):
            return mcp_types.ElicitResult(action=action, content=content)
    return mcp_types.ElicitResult(action="cancel")
