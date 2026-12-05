"""The HITL surface (§7's ``/interrupts`` pair, docs/plan.md T8.2).

``GET  /interrupts?status=pending``  — the waiting queue a badge counts.
``POST /interrupts/{iid}/resolve``   — the one write that answers an approval, and the
**only entry point to** :class:`app.permissions.grants.SessionGrantStore`.

Three positions worth reading before using them:

* **Resolving is an identity act, not a token.** The answer is stamped with
  ``resolver_user_id`` from the session principal, and ownership is the run JOIN
  (:meth:`app.db.interrupts.InterruptRepo.settle`), so a foreign interrupt reads as absent
  rather than forbidden (§8.2). There is no anonymous path to an approval anywhere in this
  file — which is why §8.9's "审批必须带身份" is structural rather than a rule someone might
  forget to enforce later.
* **The scope's pattern is never taken from the request.** A caller may say ``once`` or
  ``session``; what ``session`` would remember comes from the interrupt row's own
  ``grant_pattern``, which the engine wrote when it asked. That asymmetry is the whole
  defense against one confirmation click widening ``bash(git status)`` into ``bash``
  (§8's risk table), and :meth:`app.hitl.permission.PermissionApprovals.answer` is the
  only code path that implements it — nothing here re-derives a pattern.
* **The response says how the run continues, not whether it did.** ``delivered``
  distinguishes the three real outcomes: a task in this process was woken, the run was
  rebuilt after a restart, or the answer merely became durable. Those are different facts
  for a UI ("your approval is running" vs "recorded; the run continues when it can") and
  the endpoint has no way to make them agree, so it reports which one happened instead of
  pretending.

The body shape is §7's: ``{response, scope?}``. ``response`` stays an open dict because
one endpoint serves four interrupt kinds, and the *kind's* handler validates it — so the
route holds no switch at all: :class:`app.hitl.answers.InterruptAnswers` reads the row's
``type`` and routes the answer, refusing an unimplemented kind with the milestone that gives
it a shape rather than accepting and ignoring it. Three kinds are routed as of T8.4
(permission, question, plan approval); the fourth — MCP's ``elicitation`` — is answered by the
remote server's client, so its 400 is permanent rather than pending, and ``scope`` means
something only to the first: a question's answer remembers nothing, and a plan approval's
*is* its lifetime (this thread, this process).

``GET /interrupts/{iid}`` deliberately does **not** exist: §7 lists the pair above, and a
single-row read would be a second way for the frontend to learn about a wait an SSE
frame already carried. The badge counts rows, not events (T8.1's boot sweep expires
silently, on purpose).
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field

from app.agent.assembly import RunAssembler
from app.api.auth import (
    _client_ip,  # the one place "what is the peer address" is decided (§8.11's rate
    #              limits refuse to trust X-Forwarded-For; an approval's audit trail
    #              must agree with that answer, not invent a second one)
)
from app.auth.deps import AuthedPrincipal
from app.hitl.answers import InterruptAnswers
from app.hitl.interrupts import Interrupt, Resolution
from app.hitl.prompts import PermissionScope

DEFAULT_PAGE = 50
MAX_PAGE = 200

#: How the answer reached a run. ``recorded`` covers both "the run needed nothing"
#: (it was already terminal, or a refusal the waiter is handling) and "this process
#: could not continue it" — whose detail is :attr:`ResolveResponse.resume_reason`.
Delivered = Literal["waiter", "resumed", "recorded"]


class ResolveBody(BaseModel):
    """§7's shape: the answer, and how long it should hold.

    ``response`` is the kind's own payload (validated by the kind's handler —
    :meth:`app.hitl.permission.PermissionApprovals.answer` or
    :meth:`app.hitl.questions.QuestionAsks.answer` — not here); ``scope`` is the §7 field
    kept separate because it describes the *durability of an approval*, which every kind
    answers differently: a ``question`` interrupt's answer remembers nothing, so bringing
    the field for one is a 400 naming the field rather than a silently dropped key.
    """

    response: dict[str, Any] = Field(default_factory=dict)
    scope: PermissionScope | None = None


class InterruptPage(BaseModel):
    interrupts: list[Interrupt]
    #: ``True`` when the page is full and the repo may have had more. A count would be a
    #: promise about a queue that changes as it is answered; this is the honest half, and
    #: it is enough for "there may be more approvals" in a badge.
    truncated: bool


class ResolveResponse(BaseModel):
    interrupt: Interrupt
    delivered: Delivered
    #: What a resume attempt found when it did not start a run: a run status, ``live``,
    #: ``model_changed``, ``tools_unwired``, ``thread_archived``, ``start_refused``.
    #: ``None`` whenever ``delivered`` is not ``recorded``-after-a-needed-resume.
    resume_reason: str | None = None
    #: Parked calls the continued run re-dispatched (0 unless a resume happened).
    resumed_calls: int = 0


def _page(rows: list[Interrupt], limit: int) -> InterruptPage:
    return InterruptPage(interrupts=rows, truncated=len(rows) == limit)


def build_router(answers: InterruptAnswers, assembler: RunAssembler) -> APIRouter:
    """The two routes, mounted under ``/api/v1`` by :func:`app.main._build_asgi`.

    Both start from the caller's principal and never from an id in the query string
    (§8.2's testable form), and POST is CSRF-gated by the middleware like every other
    non-safe route — an approval clicked from a cross-site page is refused at the door,
    not here.
    """
    router = APIRouter()

    @router.get("/interrupts", response_model=InterruptPage)
    async def list_interrupts(
        principal: AuthedPrincipal,
        status: Literal["pending", "resolved", "expired", "cancelled"] | None = Query(
            default=None
        ),
        limit: int = Query(default=DEFAULT_PAGE, ge=1, le=MAX_PAGE),
    ) -> InterruptPage:
        """The caller's waits, newest first; ``?status=pending`` is the badge filter."""
        rows = await answers.list(principal, status=status, limit=limit)
        return _page(rows, limit)

    @router.post("/interrupts/{interrupt_id}/resolve", response_model=ResolveResponse)
    async def resolve_interrupt(
        principal: AuthedPrincipal,
        interrupt_id: str,
        body: ResolveBody,
        request: Request,
    ) -> ResolveResponse:
        """Answer one wait, and continue the run it was blocking.

        No try/except around the answer on purpose: every failure it can raise is already
        an :class:`app.core.errors.AppError` with its own status (404 for a row that is not
        the caller's, 409 for a wait that ended another way, 400 for an answer this build
        cannot honor), and re-wrapping them here would be a second place to keep in sync.

        The resume is attempted **after** the answer landed, never instead of it — an
        approval whose only effect was to start a task would be lost when the task could
        not start. ``RunAssembler.resume`` owns that decision and its four checks.
        """
        result: Resolution = await answers.answer(
            principal,
            interrupt_id,
            response=body.response,
            scope=body.scope,
            ip=_client_ip(request),
        )
        if result.woke_waiter or not result.needs_resume:
            return ResolveResponse(
                interrupt=result.interrupt,
                delivered="waiter" if result.woke_waiter else "recorded",
            )
        resumed = await assembler.resume(principal, result.run_id)
        if resumed.started:
            return ResolveResponse(
                interrupt=result.interrupt,
                delivered="resumed",
                resumed_calls=resumed.resumed_calls,
            )
        return ResolveResponse(
            interrupt=result.interrupt,
            delivered="recorded",
            resume_reason=resumed.reason,
        )

    return router


__all__ = [
    "DEFAULT_PAGE",
    "MAX_PAGE",
    "Delivered",
    "InterruptPage",
    "ResolveBody",
    "ResolveResponse",
    "build_router",
]
