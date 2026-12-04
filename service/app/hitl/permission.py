"""What a permission ``ask`` means, on both sides of the wait (docs/plan.md T8.2).

Two directions, one module, because they are the same policy read twice:

* **the run side** — :meth:`PermissionApprovals.await_approval`, the
  :class:`app.tools.dispatcher.ApprovalChannel` the dispatcher parks an ``ask`` on:
  raise (or re-arm) the interrupt, wait, translate the row into an
  :class:`~app.tools.dispatcher.Approval`;
* **the answer side** — :meth:`PermissionApprovals.answer`, the one sanctioned writer
  of a :class:`~app.permissions.grants.SessionGrant`: validate what the human said,
  land it on the row, and only then remember or record anything.

Why the pair lives here rather than in :mod:`app.permissions.engine`: the engine answers
*"does this call need approval?"* as a pure function of the run's snapshot (invariant #6,
and the isolation acceptance that follows from it). Who answered, when, and what the
answer unlocks are **facts about the world**, not about the config — and an engine that
could read a clock or a database could no longer be tested against a principal it does
not know.

Why it also does not live in :mod:`app.hitl.interrupts`: that module is the mechanism —
a row, a future, three ways to settle — and it serves ``ask_user`` and plan approval
(T8.3/T8.4) exactly as it serves this. The sentence *"a session grant may only ever be
minted for the pattern the engine recorded with the question"* is permission policy, and
policy that leaks into the mechanism is how the next HITL kind inherits an approval flow
it never asked for.

The security rules this module exists to enforce (§8.9, §13-D4, §13-D6, ADR-009):

* **The pattern is server-side, always.** A resolve request that could name its own
  pattern turns one confirmation click on ``bash(git status)`` into a grant for ``bash``
  — the self-approval hole. :meth:`answer` reads the pattern out of the interrupt's
  stored prompt (:attr:`app.hitl.prompts.PermissionPrompt.grant_pattern`); the only
  client input is *which scope* was chosen.
* **The generation is the run's, or the resuming process's.** A live waiter runs under
  the snapshot it was born with, so the grant is minted under ``run.config_version``
  (§13-D4); a *resumed* run has no birth snapshot left in this process, so it is minted
  under the generation the run is about to use. One number for both cases would leak an
  approval across a reload.
* **A refusal mints nothing**, and neither does an expired or cancelled wait: the absence
  of an answer is not an answer (``InterruptRepo.settle`` already refuses to stamp a
  ``resolver_user_id`` on a non-approval).
* **Nothing here writes a rule.** There is no ``always`` tier and no config patch
  (§13-D6). The durable record of a decision is the interrupt row plus ``audit_log``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Literal

from pydantic import ValidationError

from app.core.errors import InvalidRequestError, NotFoundError
from app.core.principal import Principal
from app.db.audit import AuditAction, AuditRepo
from app.db.interrupts import INTERRUPT_PENDING, InterruptRecord, InterruptRepo
from app.db.runs import Run, RunRepo
from app.hitl.interrupts import Interrupt, InterruptService
from app.hitl.prompts import (
    BASE_SCOPE,
    PermissionAnswer,
    PermissionPrompt,
    PermissionScope,
    permission_prompt,
)
from app.permissions.grants import SessionGrantStore
from app.tools.base import ToolContext, ToolContractError, ToolSpec
from app.tools.dispatcher import Approval, GateDecision

log = logging.getLogger("app.hitl.permission")

#: The interrupt type this module speaks (:data:`app.db.interrupts.INTERRUPT_TYPES`).
#: Written into the row and read back by :meth:`PermissionApprovals.answer`'s type gate;
#: a guard in ``tests/unit/test_hitl_permission.py`` pins it against the repo's set.
PERMISSION_INTERRUPT: Final = "permission"

#: The one answer shape :meth:`PermissionApprovals.answer` accepts for
#: ``response['decision']`` — the approval half of §7's ``{response, scope?}`` body.
Decision = Literal["allow", "deny"]


@dataclass(frozen=True)
class Resolution:
    """What one resolve request did.

    ``needs_resume`` is the restart case told honestly: the answer is durable and no
    task in this process is parked on it, so the run only continues if someone rebuilds
    it (:meth:`app.agent.assembly.RunAssembler.resume`). It is a *report*, not a promise
    — the caller (T8.2's route) decides whether to ask for that, and a resume that a
    concurrency guard refuses is reported rather than hidden.
    """

    interrupt: Interrupt
    run_id: str
    #: The run's thread, or ``None`` when the run row could not be read (deleted between
    #: the ask and the answer). The answer still lands — §6: the row is a record — but
    #: then there is no thread to scope a grant to, and this is where that shows up.
    thread_id: str | None
    #: What the answer was worth: ``once``/``session`` for an approval, ``None`` for a
    #: refusal. Not the ``tool_call.grant_scope`` vocabulary, which also carries a
    #: ``none`` value for a call that was never approved at all.
    scope: PermissionScope | None
    #: Whether a future in this process was woken — the live path. ``False`` plus a
    #: durable answer is the restart path (:attr:`needs_resume`).
    woke_waiter: bool
    needs_resume: bool
    #: The pattern a ``session`` answer was remembered under. Never client-supplied.
    grant_pattern: str | None = None


class PermissionApprovals:
    """The permission interrupt: the run's wait and the user's answer.

    Dependencies are the stores this policy touches; only the interrupt pair and the run
    repo are required. Without a grant store a ``session`` answer is refused by name
    rather than silently downgraded to ``once`` — the user asked for something this build
    cannot deliver, and quietly giving less is how an approval stops meaning what it said.
    Without an audit repo the answer still lands: the row is the record, and a missing
    audit line is a reporting hole a log entry closes.
    """

    def __init__(
        self,
        *,
        hitl: InterruptService,
        interrupts: InterruptRepo,
        runs: RunRepo,
        grants: SessionGrantStore | None = None,
        audits: AuditRepo | None = None,
        current_version: Callable[[], int] | None = None,
        timeout_s: float | None = None,
    ) -> None:
        self._hitl = hitl
        self._interrupts = interrupts
        self._runs = runs
        self._grants = grants
        self._audits = audits
        #: Zero-argument callable for the live config generation, used only on the
        #: resume path (§13-D4). ``None`` falls back to the run's own version, which is
        #: right for a harness that has exactly one generation.
        self._current_version = current_version
        #: Per-approval wait bound, or ``None`` for the mechanism's default
        #: (:data:`app.hitl.interrupts.DEFAULT_INTERRUPT_TIMEOUT_S`).
        self._timeout_s = timeout_s

    # —— the run side: park an ask ——

    async def await_approval(
        self,
        *,
        ctx: ToolContext,
        spec: ToolSpec,
        decision: GateDecision,
        tool_call_id: int | None,
    ) -> Approval:
        """Ask, wait, and turn the row into an answer for the dispatcher.

        The three entries are chosen by what the ``tool_call`` row already has recorded,
        which is what makes a resumed run converge instead of re-asking:

        * **no wait on record** → open one (:meth:`InterruptService.raise_interrupt`).
          The ordinary live path, and also what a *fresh* ask inside a resumed run takes.
        * **a settled wait on record** → adopt it without writing anything. This is T8.2's
          crash recovery: the answer arrived while no process held the question, so the
          row — not a resurrected future — is the authority.
        * **a pending wait on record** → block on that row
          (:meth:`InterruptService.await_open`) rather than raising a second question for
          one call. Two rows would be two badges and two answers, and the CAS that decides
          "who answered first" would have nothing to arbitrate between.

        Nothing here consults the grant store: a session grant covering this call was
        already applied by the engine, which is exactly why this method is not being
        asked at all. Reaching it means the question is genuinely open.
        """
        prior = (
            None
            if tool_call_id is None
            else await self._interrupts.latest_for_tool_call(
                ctx.principal, tool_call_id
            )
        )
        if prior is not None and prior.status != INTERRUPT_PENDING:
            # Adopted: the wait ended while the task that asked it was dead. No time is
            # re-billed here beyond the row's own span (see :func:`_waited_ms`), which is
            # the honest number — it is what the run really waited, across the crash.
            return self._approval(Interrupt.from_record(prior))
        if prior is not None:
            return self._approval(
                await self._hitl.await_open(
                    ctx.principal,
                    prior.id,
                    run_id=ctx.run_id,
                    thread_id=ctx.thread_id,
                )
            )
        if decision.ask is None:
            # GateDecision's own invariant forbids this pairing; raising rather than
            # asking with an empty card keeps a wiring bug loud instead of turning it into
            # a dialog that approves nothing-in-particular.
            raise ToolContractError(
                f"an ask for {spec.name} carried no prompt: the gate produced a "
                "question with nothing to show"
            )
        return self._approval(
            await self._hitl.raise_interrupt(
                ctx.principal,
                run_id=ctx.run_id,
                thread_id=ctx.thread_id,
                type=PERMISSION_INTERRUPT,
                prompt=permission_prompt(decision.ask).model_dump(),
                tool_call_id=tool_call_id,
                timeout_s=self._timeout_s,
            )
        )

    def _approval(self, row: Interrupt) -> Approval:
        """Translate a settled wait into the dispatcher's answer."""
        waited = _waited_ms(row.created_at, row.resolved_at)
        if row.status == "resolved":
            answer = _answer_of(row)
            if not answer.approved:
                return Approval(
                    approved=False,
                    reason=_declined_text(_prompt_of(row.prompt)),
                    waited_ms=waited,
                )
            return Approval(
                approved=True,
                scope=answer.scope or BASE_SCOPE,
                # Nothing to say to the model about a call that ran: the reason field is
                # only read on the refusal paths.
                reason="",
                waited_ms=waited,
            )
        if row.status == "expired":
            return Approval(
                approved=False,
                reason=(
                    "the approval request timed out with no answer, so the call was not"
                    " run"
                ),
                waited_ms=waited,
            )
        # cancelled: the run stopped caring (its own cancel path settled the row). The
        # dispatcher's caller is already unwinding; this branch exists so that no path can
        # read a cancellation as an approval.
        return Approval(
            approved=False,
            reason="the approval request was cancelled, so the call was not run",
            waited_ms=waited,
        )

    # —— the answer side: land a user's decision ——

    async def answer(
        self,
        principal: Principal,
        interrupt_id: str,
        *,
        response: Mapping[str, Any],
        scope: PermissionScope | None = None,
        ip: str | None = None,
    ) -> Resolution:
        """Validate, settle, and remember one approval answer.

        Order is the point, and it is the same order the mechanism was built around: the
        **row first** (the CAS decides which request owns the answer of record), then the
        **effect** (a grant in memory), then the **report** (audit rows). A grant minted
        before losing the CAS would bless a thread from an answer that never became the
        record — the one failure mode here that would be a security bug rather than a
        reporting one.

        A *replay* of an answered wait is not a second approval: nothing is minted, no
        audit row is appended (the first request owns that fact), and the caller still
        hears whether a resume is pending — which is what makes "answered, then the
        process died before continuing" recoverable by clicking again.

        Raises :class:`~app.core.errors.NotFoundError` for a row the caller cannot name
        (ownership is the run JOIN, §8.2),
        :class:`~app.core.errors.ConflictError` when the wait ended some other way, and
        :class:`~app.core.errors.InvalidRequestError` for an answer this build cannot
        honor — a non-permission type, a malformed response, ``session`` scope with no
        expressible pattern, or ``session`` scope in a build with no grant store.
        """
        prior = await self._interrupts.get(principal, interrupt_id)
        if prior is None:
            raise NotFoundError("interrupt not found")
        if prior.type != PERMISSION_INTERRUPT:
            raise InvalidRequestError(
                f"a {prior.type} interrupt is not resolvable through this endpoint yet",
                details={
                    "interrupt_type": prior.type,
                    "lands_with": {
                        "question": "T8.3",
                        "plan_approval": "T8.4",
                        "elicitation": "T11.x",
                    }.get(prior.type, "a later milestone"),
                },
            )
        answer = _validate_answer(response, scope=scope)
        prompt = _prompt_of(prior.prompt)
        if answer.decision == "deny":
            # A refusal is not remembered, whatever the caller asked for. Dropping the
            # scope before the write means ``response_json`` can never be read as an
            # approval that lost its grant.
            answer = PermissionAnswer(decision="deny")
            prompt_grant = None
        else:
            # Normalized once, here, so every reader of this answer — the row, the
            # response body, the grant store, the audit row — says the same thing. §7
            # leaves ``scope`` off for a plain approval, and "off" is not a fourth
            # outcome; it is ``once``.
            answer = PermissionAnswer(
                decision="allow", scope=answer.scope or BASE_SCOPE
            )
            # A ``session`` grant is minted for the pattern the prompt recorded **and**
            # only when that prompt offered the scope: the two are in step by construction
            # (:func:`app.hitl.prompts.permission_prompt` derives ``scopes`` from the
            # engine's ``suggested_grant``), and requiring both is what stops a row written
            # by another build — one that names a pattern but showed the user only
            # ``once`` — from being answered into a remembered permission nobody was told
            # about. A pattern without an offer is the widening; so is an offer without a
            # pattern, and the refusal below names both.
            offered = prompt is not None and "session" in prompt.scopes
            prompt_grant = (
                prompt.grant_pattern if (prompt is not None and offered) else None
            )
            if answer.scope == "session" and prompt_grant is None:
                raise InvalidRequestError(
                    "this approval has no expressible session scope",
                    details={
                        "reason": (
                            "the engine recorded no pattern for this call, so "
                            "remembering it would mean inventing one"
                        ),
                        "use_instead": "scope='once'",
                    },
                )
            if answer.scope == "session" and self._grants is None:
                raise InvalidRequestError(
                    "this build cannot remember session approvals",
                    details={"use_instead": "scope='once'"},
                )

        # One read of the run, for the thread the grant belongs to and the status the
        # resume decision is judged by. ``None`` is reachable only by a concurrent delete
        # (an interrupt's ownership *is* its run row, §8.2), and :meth:`_remember` is the
        # single place that has to refuse it.
        run = await self._runs.get(principal, prior.run_id)
        woke = self._hitl.has_waiter(prior.id)
        recorded = prior.status == INTERRUPT_PENDING
        interrupt = await self._hitl.resolve(
            principal, prior.id, response=answer.as_response()
        )
        if recorded and answer.scope == "session" and prompt_grant is not None:
            self._remember(principal, run=run, pattern=prompt_grant, woke_waiter=woke)
        await self._audit(
            principal,
            interrupt=interrupt,
            run_id=prior.run_id,
            answer=answer,
            grant_pattern=prompt_grant,
            prompt=prompt,
            recorded=recorded,
            ip=ip,
        )
        return Resolution(
            interrupt=interrupt,
            run_id=prior.run_id,
            thread_id=None if run is None else run.thread_id,
            scope=answer.scope if answer.decision == "allow" else None,
            woke_waiter=woke,
            # A refusal needs the resume just as much as an approval does: the resumed
            # run re-dispatches the call, adopts this answer, and hands the model the
            # refusal instead of leaving the thread parked on a question that is over.
            needs_resume=(
                not woke and run is not None and run.status == "awaiting_input"
            ),
            grant_pattern=prompt_grant,
        )

    def _remember(
        self,
        principal: Principal,
        *,
        run: Run | None,
        pattern: str,
        woke_waiter: bool,
    ) -> None:
        """Mint the session grant for the pattern the **prompt** named (§13-D4)."""
        assert self._grants is not None  # answer() refuses a session scope without it
        if run is None:
            # No run row means no thread to scope the grant to, and a grant keyed on a
            # thread nobody owns is the widening this module exists to prevent. Ownership
            # of an interrupt *is* its run, so reaching here means the row went away
            # between the two reads — a race, answered as absent (§8.2).
            raise NotFoundError("run not found")
        generation = (
            run.config_version
            if woke_waiter or self._current_version is None
            else self._current_version()
        )
        self._grants.grant(
            user_id=principal.user_id,
            thread_id=run.thread_id,
            pattern=pattern,
            generation=generation,
        )

    async def _audit(
        self,
        principal: Principal,
        *,
        interrupt: Interrupt,
        run_id: str,
        answer: PermissionAnswer,
        grant_pattern: str | None,
        prompt: PermissionPrompt | None,
        recorded: bool,
        ip: str | None,
    ) -> None:
        """Append the approval's evidence, and never let it fail the answer.

        The row is already settled by the time this runs — that write *is* the approval
        (§6: 事实入库). So an audit failure is a log line, not a 500 that tells the user
        their click was lost when it plainly was not.
        """
        if self._audits is None or not recorded:
            return
        action = AuditAction.APPROVE if answer.approved else AuditAction.DENY
        tool = None if prompt is None else prompt.tool
        detail: dict[str, Any] = {
            "interrupt_id": interrupt.id,
            "run_id": run_id,
            "decision": answer.decision,
        }
        if tool is not None:
            detail["tool"] = tool
        if answer.approved:
            detail["scope"] = answer.scope
        try:
            await self._audits.record(
                action,
                principal=principal,
                target=grant_pattern or tool or run_id,
                detail=detail,
                ip=ip,
            )
            if answer.approved and grant_pattern is not None:
                # §8.9's separate trace for the in-memory effect: the grant itself is not
                # in the database, so without this row nothing records that it exists.
                await self._audits.record(
                    AuditAction.SESSION_GRANT,
                    principal=principal,
                    target=grant_pattern,
                    detail={"interrupt_id": interrupt.id, "tool": tool},
                    ip=ip,
                )
        except Exception as exc:
            log.error(
                "an approval could not be audited: %s",
                exc.__class__.__name__,
                exc_info=exc,
                extra={"interrupt_id": interrupt.id, "run_id": run_id},
            )

    # —— reads the router needs ——

    async def list(self, principal: Principal, **fields: Any) -> list[Interrupt]:
        """The caller's waits, newest first (§7's badge read)."""
        rows: list[InterruptRecord] = await self._interrupts.list(principal, **fields)
        return [Interrupt.from_record(row) for row in rows]


# ---------------------------------------------------------------------------
# sentences and row reads
# ---------------------------------------------------------------------------


def _declined_text(prompt: PermissionPrompt | None) -> str:
    """The model-readable refusal for a human's *no*.

    Three parts, in this order: **who** stopped it (the user — a declined call must not
    read as a tool failure the model can retry around), the rule's own **explanation**
    (the engine's sentence, with the ``note`` and the pattern), and **what happened to
    the scope offer** (nothing was remembered). What never appears is the configuration's
    identity (§13-D6): no file name, no line, and no "ask an operator to change the rule".
    """
    reason = (
        prompt.reason
        if prompt is not None and prompt.reason
        else "a permission rule required user approval"
    )
    remembered = (
        "; nothing was remembered for this session"
        if prompt is not None and prompt.grant_pattern is not None
        else ""
    )
    return f"the user declined to approve this call — {reason}{remembered}"


def _validate_answer(
    response: Mapping[str, Any], *, scope: PermissionScope | None
) -> PermissionAnswer:
    """The request body as one coherent answer.

    ``scope`` is §7's separate field and ``response["scope"]`` is the row's own spelling;
    both are accepted, and a request that says two different things is refused rather than
    resolved by whichever field this function happens to read first. A denial cannot carry
    a scope at all — refusing is cheaper than silently ignoring the contradiction.
    """
    try:
        answer = PermissionAnswer.model_validate(dict(response))
    except ValidationError as exc:
        raise InvalidRequestError(
            "the response is not a permission approval answer",
            details={
                "field": "response",
                "expected": {"decision": "allow|deny", "scope": "once|session"},
                "errors": len(exc.errors()),
            },
        ) from exc
    if scope is None:
        return answer
    if answer.decision == "deny":
        raise InvalidRequestError(
            "scope describes an approval; a denial cannot carry one",
            details={"field": "scope"},
        )
    if answer.scope is not None and answer.scope != scope:
        raise InvalidRequestError(
            "response.scope and scope disagree",
            details={
                "field": "scope",
                "response_scope": answer.scope,
                "scope": scope,
            },
        )
    return PermissionAnswer(decision=answer.decision, scope=scope)


def _prompt_of(prompt: Mapping[str, Any]) -> PermissionPrompt | None:
    """The stored prompt, as its model.

    ``None`` for a row whose prompt this build cannot read — a hand-inserted row, or a
    shape a future milestone changed. Refusing to answer such a wait would be wrong (the
    human's decision is real), so the row still settles and only the *scope offer*
    degrades: a session answer on an unreadable prompt cannot name a pattern, and
    :meth:`PermissionApprovals.answer` refuses that by name instead of guessing one.
    """
    try:
        return PermissionPrompt.model_validate(dict(prompt))
    except ValidationError:
        return None


def _answer_of(row: Interrupt) -> PermissionAnswer:
    """The stored answer of a resolved row.

    A row that settled ``resolved`` with an unreadable response is a broken record, not a
    missing approval, so it is refused loudly: reading a corrupt row as a denial would
    silently drop somebody's yes, and the dispatcher turns the raise into a ``failed`` row
    naming the cause (fail closed, never a silent pass).
    """
    try:
        return PermissionAnswer.model_validate(dict(row.response or {}))
    except ValidationError as exc:
        raise ToolContractError(
            f"interrupt {row.id} resolved with an unreadable permission response"
        ) from exc


def _waited_ms(created_at: datetime, resolved_at: datetime | None) -> int:
    """How long a wait actually held a run, from the row's own stamps.

    Read from the record rather than from a monotonic clock because the row is the one
    thing that survives a restart: a resumed run adopting an answer gets the *whole*
    human span credited back to its wall-clock budget, including the part that elapsed
    while no process existed. A negative span (a clock moving backwards) yields ``0`` —
    time this layer cannot account for must never be *added* to a run's budget.
    """
    if resolved_at is None:
        return 0
    return max(0, int((resolved_at - created_at).total_seconds() * 1000))


__all__ = ["PERMISSION_INTERRUPT", "PermissionApprovals", "Resolution"]
