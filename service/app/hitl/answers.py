"""One ``/resolve`` endpoint, four interrupt kinds (docs/plan.md T8.3, §7).

§7 gives HITL a single answer route — ``POST /interrupts/{iid}/resolve`` — because ADR-012
made the four kinds one mechanism. That leaves one question this file exists to answer in
exactly one place: **which handler gets the answer.** Leaving it to the route would spread
an ``if/elif`` over M8's milestones, and a kind that nobody routed is a kind whose rows sit
pending until they expire. Since T11.4 all four are routed — the last
(``elicitation``) lands in :mod:`app.mcp.elicitation`, whose ``answer`` this router calls
like any other kind's.

The rule it enforces is the boring but load-bearing one: the **row** decides the handler,
never the request. A client that sent a permission-shaped answer to a question row gets a
400 naming the kind it hit, not a best-effort guess at what it meant — reading the payload
first would put the caller's shape ahead of the server's record, which is how an endpoint
ends up honoring a document nobody wrote.

The extra read here (the route needs ``type`` before dispatch, and each kind's handler
re-reads the row under its own ownership JOIN) is deliberate: the type is immutable, the
settle is a CAS, and saving one indexed SELECT is not worth moving the switch into the
route. T8.2's ``PermissionApprovals.answer`` keeps its own type guard for the same reason —
the guard is what makes a mis-dispatch loud instead of minting a grant from a row that
names no pattern.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from app.core.errors import InvalidRequestError, NotFoundError
from app.core.principal import Principal
from app.db.interrupts import InterruptRepo
from app.hitl.interrupts import Interrupt, Resolution
from app.hitl.permission import PermissionApprovals
from app.hitl.plans import PlanModes
from app.hitl.prompts import PermissionScope
from app.hitl.questions import QuestionAsks

if TYPE_CHECKING:  # pragma: no cover - annotations only (PEP 563)
    from app.mcp.elicitation import Elicitations

#: Which milestone owns each kind this build cannot answer. Reported in the 400 because
#: "not yet" and "not ever" are different instructions to a caller — and the difference is
#: exactly what a frontend decides its button does about. Empty as of T11.4: the fourth
#: kind (``elicitation``) now has its handler (:mod:`app.mcp.elicitation`). The map stays
#: so the next kind added gets the same treatment.
_UNIMPLEMENTED: dict[str, str] = {}


class InterruptAnswers:
    """The answer side of every interrupt kind, behind one call."""

    def __init__(
        self,
        *,
        interrupts: InterruptRepo,
        permission: PermissionApprovals,
        questions: QuestionAsks | None = None,
        plans: PlanModes | None = None,
        elicitations: Elicitations | None = None,
    ) -> None:
        self._interrupts = interrupts
        self._permission = permission
        #: ``None`` when the build wired approvals but not the question channel (a harness
        #: that assembles a router slice). A ``question`` row then refuses by name rather
        #: than being silently answered by the wrong handler.
        self._questions = questions
        #: The plan kind's handler (T8.4), optional for the same reason: a harness that
        #: assembles this router without the plan channel gets a named refusal instead of a
        #: switch applied by whoever happens to be wired.
        self._plans = plans
        #: T11.4: the elicitation kind's handler. Lives in :mod:`app.mcp.elicitation`
        #: because the wait it parks belongs to the MCP call's run — this router only
        #: needs its ``answer``. Optional like the others: a harness without the MCP
        #: channel gets a named refusal, not a silent pending row.
        self._elicitations = elicitations

    async def answer(
        self,
        principal: Principal,
        interrupt_id: str,
        *,
        response: dict[str, Any],
        scope: PermissionScope | None = None,
        ip: str | None = None,
    ) -> Resolution:
        """Route one answer to the handler that owns its kind.

        ``scope`` arrives already narrowed by §7's request model, and each kind decides what
        to do with it: an approval may be worth a session, a question refuses the field by
        name. ``ip`` reaches the permission handler only: an approval is the audited act (§8.9),
        while an answer's record is its row. Every failure is already an
        :class:`app.core.errors.AppError` with a status (404 for a row that is not the
        caller's, 409 for a wait that ended another way, 400 for an answer this kind cannot
        honor), so nothing here re-wraps them.
        """
        prior = await self._interrupts.get(principal, interrupt_id)
        if prior is None:
            raise NotFoundError("interrupt not found")
        if prior.type == "permission":
            return await self._permission.answer(
                principal, interrupt_id, response=response, scope=scope, ip=ip
            )
        if prior.type == "plan_approval":
            if self._plans is None:
                raise InvalidRequestError(
                    "this build cannot answer a plan approval interrupt",
                    details={
                        "interrupt_type": prior.type,
                        "reason": "no PlanModes channel was wired",
                    },
                )
            return await self._plans.answer(
                principal, interrupt_id, response=response, scope=scope, ip=ip
            )
        if prior.type == "elicitation":
            if self._elicitations is None:
                raise InvalidRequestError(
                    "this build cannot answer an elicitation interrupt",
                    details={
                        "interrupt_type": prior.type,
                        "reason": "no Elicitations channel was wired",
                    },
                )
            return await self._elicitations.answer(
                principal, interrupt_id, response=response, scope=scope
            )
        if prior.type == "question":
            if self._questions is None:
                raise InvalidRequestError(
                    "this build cannot answer a question interrupt",
                    details={
                        "interrupt_type": prior.type,
                        "reason": "no QuestionAsks channel was wired",
                    },
                )
            return await self._questions.answer(
                principal, interrupt_id, response=response, scope=scope
            )
        raise InvalidRequestError(
            f"a {prior.type} interrupt cannot be answered by this build yet",
            details={
                "interrupt_type": prior.type,
                "lands_with": _UNIMPLEMENTED.get(prior.type, "a later milestone"),
            },
        )

    async def list(self, principal: Principal, **fields: Any) -> list[Interrupt]:
        """The caller's waits, newest first (§7's badge read), whatever their kind.

        Deliberately kind-blind: the badge counts waits, and T8.5's dialog picks its
        renderer from each row's ``type`` — which is why every kind's prompt is a typed
        model in :mod:`app.hitl.prompts` rather than a dict each caller guesses at.
        """
        return [
            Interrupt.from_record(row)
            for row in await self._interrupts.list(principal, **fields)
        ]


__all__ = ["InterruptAnswers"]
