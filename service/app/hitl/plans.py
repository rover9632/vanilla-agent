"""What a ``plan_approval`` interrupt means, on both sides of the wait (docs/plan.md T8.4).

The third channel on T8.1's mechanism, and the first whose answer changes **what later calls
may do** rather than what this one call says. :mod:`app.hitl.permission` unblocks one call;
:mod:`app.hitl.questions` delivers an answer to the model; this module moves the thread's
permission mode, which is a fact about every call that follows it. That difference is the
whole content of the file:

* **the effect is applied by the answer, not by the run.** :meth:`PlanModes.answer` writes
  :class:`~app.permissions.thread_modes.ThreadModeStore` after the row's CAS wins, so an
  approval counts even when its run is already dead (cancelled, or never resumed). The
  dispatcher cannot own this — it does not know whether the mode it is enforcing is the one
  the run was promised — and the handler must not, because the tools layer may not import
  :mod:`app.permissions` (``test_tools_registry.py``'s guard lists it beside ``app.hitl``).
* **the mode is chosen by the user from a list the row wrote.** :func:`offered_modes` derives
  it from the snapshot, :func:`app.hitl.prompts.plan_prompt` stores it, and :meth:`answer`
  accepts only a value from that stored list. The three-step shape is the one
  ``PermissionApprovals`` uses for ``grant_pattern`` and ``QuestionAsks`` uses for option
  labels, for the one reason that matters: a resolve request that could name its own mode
  turns "approve this plan" into "grant me bypass".
* **``bypass`` is never on the list**, whatever the configuration allows. §13-D6: reaching
  bypass is an operator editing ``config/permissions.yaml``, and a dialog that could get
  there would make the most permissive tier one click deep.

The asymmetry of the two tools is the same rule seen from the other side: entering plan mode
needs nobody (:meth:`PlanModes.enter`, a narrowing, no interrupt row, an audit line because
the effect is invisible to the database), leaving it needs a person.

Lifetime, stated once because it surprises people: a switch lives in this process, under the
config generation that minted it. A restart or ``SIGHUP`` returns the thread to the mode its
``thread`` row names — *stricter* for the exit direction (safe), looser for the enter
direction but still inside what the user chose at creation. The tool results say so, and the
row plus ``audit_log`` are where a later reader finds what was actually approved.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from typing import Any, Final

from pydantic import ValidationError

from app.config.schema import PermissionMode
from app.config.snapshot import ConfigSnapshot
from app.core.errors import InvalidRequestError, NotFoundError
from app.core.principal import Principal
from app.db.audit import AuditAction, AuditRepo
from app.db.interrupts import INTERRUPT_PENDING, InterruptRepo
from app.db.runs import RunRepo
from app.db.threads import ThreadRepo
from app.hitl.interrupts import Interrupt, InterruptService, Resolution, waited_ms_of
from app.hitl.prompts import PlanAnswer, PlanPrompt, plan_prompt
from app.permissions.thread_modes import (
    ThreadModeStore,
    enforceable,
    enforceable_mode,
)
from app.tools.base import ToolContext, ToolContractError
from app.tools.builtin.plan import (
    EnterPlanArgs,
    ExitPlanArgs,
    NoEffectCode,
    PlanDecision,
)

log = logging.getLogger("app.hitl.plans")

#: The interrupt type this module speaks (:data:`app.db.interrupts.INTERRUPT_TYPES`).
#: A guard in ``tests/unit/test_hitl_plans.py`` pins it against the repo's set.
PLAN_INTERRUPT: Final = "plan_approval"

#: The modes an approved plan may leave ``plan`` for, in the order a card should present them
#: and with the safest first — because an answer that names no mode resolves to ``modes[0]``,
#: and "the user said yes without choosing" must never be read as the most permissive option
#: on offer.
#:
#: Two absences, both rules rather than oversights: ``plan`` (the mode being left) and
#: ``bypass`` (§13-D6's operator tier, unreachable from any dialog). ``acceptEdits`` is
#: offered because it is what makes "I approved this plan" mean the agent can implement
#: without being asked eleven times — and it is not the default for exactly that reason.
_EXIT_OFFER_ORDER: Final[tuple[PermissionMode, ...]] = (
    PermissionMode.DEFAULT,
    PermissionMode.ACCEPT_EDITS,
)

#: What a resolve request may not say about a mode switch's reach.
_NO_SCOPE: Final = {
    "reason": (
        "a permission-mode switch has exactly one lifetime — this conversation, in this "
        "process — so there is no once/session choice to make"
    ),
    "use_instead": "omit scope",
}

#: Which module or milestone answers each other kind, for the type guard's 400. Mirrors
#: :mod:`app.hitl.questions`; a row of another type reaching :meth:`PlanModes.answer` means
#: a caller skipped :class:`app.hitl.answers.InterruptAnswers`' dispatch.
_LANDS_WITH: Final[dict[str, str]] = {
    "permission": "app.hitl.permission.PermissionApprovals",
    "question": "app.hitl.questions.QuestionAsks",
    "elicitation": "T11.x",
}


def offered_modes(snapshot: ConfigSnapshot) -> tuple[PermissionMode, ...]:
    """Which modes this configuration will let an approved plan move the thread to.

    Filtered by two authorities that must not be conflated: ``allowed_modes`` (the operator's
    vocabulary) and :func:`app.permissions.thread_modes.enforceable` (the runtime-override
    rule, which is what keeps ``bypass`` out even in a deployment that lists it). Empty is a
    real answer — a ``[plan]``-only configuration — and the caller reports it as a state
    instead of raising a wait nobody can honor: an offer set that cannot be shown is the same
    mistake :func:`app.hitl.prompts.permission_prompt` refuses to make with ``session``.
    """
    return tuple(
        mode
        for mode in _EXIT_OFFER_ORDER
        if mode in snapshot.settings.permissions.allowed_modes
        and enforceable(snapshot, mode)
    )


class PlanModes:
    """The plan interrupt: the tools' switch, the human's choice, and the effect of both.

    ``thread_modes`` is the process's override store and this class is its only writer in the
    tree — ``tests/unit/test_permissions_thread_modes.py`` pins that by scanning call sites,
    the same guard shape :class:`~app.permissions.grants.SessionGrantStore` carries.
    ``threads`` is read-only and exists for the one question the store cannot answer: what
    mode this thread is under when nobody has switched it (its row). ``current_version`` is
    the live generation, used on the resume path exactly as
    :meth:`app.hitl.permission.PermissionApprovals._remember` uses it.
    """

    def __init__(
        self,
        *,
        hitl: InterruptService,
        interrupts: InterruptRepo,
        runs: RunRepo,
        threads: ThreadRepo,
        thread_modes: ThreadModeStore,
        audits: AuditRepo | None = None,
        current_version: Callable[[], int] | None = None,
        timeout_s: float | None = None,
    ) -> None:
        self._hitl = hitl
        self._interrupts = interrupts
        self._runs = runs
        self._threads = threads
        self._thread_modes = thread_modes
        self._audits = audits
        self._current_version = current_version
        #: Same half-hour as an approval or a question: the bound is human attention
        #: (:data:`app.hitl.interrupts.DEFAULT_INTERRUPT_TIMEOUT_S`).
        self._timeout_s = timeout_s
        #: ``(interrupt_id, generation)`` pairs this process has applied an approval for. Not
        #: a cache of the mode (the store answers that) — a guard so that re-adopting one
        #: settled row across several resumes cannot append one audit row each time.
        self._applied: set[tuple[str, int]] = set()

    # —— the run side: switch, or ask to switch ——

    async def enter(self, *, ctx: ToolContext, args: EnterPlanArgs) -> PlanDecision:
        """Move the thread into ``plan`` without asking, because the change is a narrowing.

        No interrupt row is written: there is nothing for a person to decide — no call is
        unblocked and no capability is added. The record is therefore two rows this method
        writes beside each other: the ``tool_call`` row (whose ``args_json`` holds the
        model's reason) and one ``audit_log`` entry, because the effect itself is process
        memory and otherwise leaves no trace at all. That is the same argument that makes
        :attr:`AuditAction.SESSION_GRANT` exist.
        """
        current = await self._current_mode(ctx)
        if current is None:
            return _noeffect("mode_unknown")
        if current is PermissionMode.PLAN:
            return _noeffect("already_planning", from_mode=current.value)
        # One enforceability question, asked by the writer. Pre-checking here as well would
        # create a branch nothing can reach (same mode, same snapshot, same rule), and an
        # unreachable guard on a permission path is worse than a duplicated sentence — it reads
        # as protection that is actually absent. ``plan_not_offered`` is the honest label for
        # this refusal: ``plan`` outside ``allowed_modes`` means the operator took the mode away
        # (or this thread predates it), and the tool cannot narrow a conversation into a mode
        # the snapshot will not enforce.
        if not self._apply(ctx, PermissionMode.PLAN, reason="enter_plan_mode"):
            return _noeffect("plan_not_offered", from_mode=current.value)
        await self._audit_switch(
            ctx.principal,
            from_mode=current.value,
            mode=PermissionMode.PLAN.value,
            source="enter_plan_mode",
            reason=args.reason,
        )
        return PlanDecision(
            status="switched", from_mode=current.value, mode=PermissionMode.PLAN.value
        )

    async def request(
        self,
        *,
        ctx: ToolContext,
        tool_call_id: int | None,
        args: ExitPlanArgs,
    ) -> PlanDecision:
        """Ask the user to approve the plan, and take the mode they chose with it.

        The three entries are the ones T8.2/T8.3 established (no wait on record → raise one;
        a settled wait → adopt it; still pending → block on that row), and the plan kind adds
        the hardest: **adoption re-applies the effect.** An answer that landed while this
        process was alive was written by :meth:`answer`; an answer that landed in a process
        that has since died left only the row, so the resuming run rebuilds the effect from
        the row's own bytes — the stored prompt's offer set intersected with the stored
        response's choice, never from anything fresher.
        """
        current = await self._current_mode(ctx)
        if current is None:
            return _noeffect("mode_unknown")
        if current is not PermissionMode.PLAN:
            # A thread that is not planning has no plan to approve. Raising a card that says
            # "leave plan mode" about a conversation in ``default`` would be a dialog about a
            # state that does not exist — so this is a state answer, before any wait.
            return _noeffect("not_planning", from_mode=current.value)
        offered = offered_modes(ctx.snapshot)
        if not offered:
            # Nothing to leave plan *for*. Asking here would raise a wait no answer could
            # honor, which is the offer-set rule in :func:`offered_modes` made visible.
            return _noeffect("no_mode_to_offer", from_mode=current.value)

        prior = (
            None
            if tool_call_id is None
            else await self._interrupts.latest_for_tool_call(
                ctx.principal, tool_call_id
            )
        )
        if prior is not None and prior.status != INTERRUPT_PENDING:
            return await self._adopt(ctx, Interrupt.from_record(prior))
        if prior is not None:
            return self._answer_of(
                await self._hitl.await_open(
                    ctx.principal,
                    prior.id,
                    run_id=ctx.run_id,
                    thread_id=ctx.thread_id,
                ),
                from_mode=current.value,
            )
        row = await self._hitl.raise_interrupt(
            ctx.principal,
            run_id=ctx.run_id,
            thread_id=ctx.thread_id,
            type=PLAN_INTERRUPT,
            prompt=plan_prompt(
                tool="exit_plan_mode",
                from_mode=current.value,
                modes=[mode.value for mode in offered],
                plan=args.plan,
                reason=_raised_reason(current, offered),
            ).model_dump(),
            # Written, not left NULL: the adoption read above keys on it, so a resumed run
            # finds the answer of record instead of raising a second approval. (This
            # corrects T8.1's note in ``app/db/interrupts.py``, which guessed the plan kind
            # would be the one without a call — it is the one that most needs it.)
            tool_call_id=tool_call_id,
            timeout_s=self._timeout_s,
        )
        return self._answer_of(row, from_mode=current.value)

    # —— the answer side ——

    async def answer(
        self,
        principal: Principal,
        interrupt_id: str,
        *,
        response: Mapping[str, Any],
        scope: object | None = None,
        ip: str | None = None,
    ) -> Resolution:
        """Validate one choice against the offer the row recorded, land it, apply it.

        Order is the security order, identical to the permission channel: **row first** (the
        CAS decides which request owns the answer of record), then **effect** (the store),
        then **report** (audit). A mode written before the CAS won would let a losing
        request — or a replay — switch a thread to something that is not the answer of record.

        Every non-approval ending mints nothing: a denial, an expiry, a cancellation and an
        unreadable prompt all leave the thread in the mode it was already in, which is the
        only direction this method is allowed to be uncertain in.

        Raises ``NotFoundError`` for a row the caller cannot name, ``ConflictError`` when the
        wait ended another way, and ``InvalidRequestError`` for an answer this kind cannot
        honor: the wrong type, a ``scope`` a mode switch has no use for, or a mode the card
        never offered.
        """
        prior = await self._interrupts.get(principal, interrupt_id)
        if prior is None:
            raise NotFoundError("interrupt not found")
        if prior.type != PLAN_INTERRUPT:
            raise InvalidRequestError(
                f"a {prior.type} interrupt is not answered by the plan handler",
                details={
                    "interrupt_type": prior.type,
                    "lands_with": _LANDS_WITH.get(prior.type, "a later milestone"),
                },
            )
        if scope is not None:
            raise InvalidRequestError(
                "scope describes an approval's reach; a mode switch has one lifetime",
                details={"field": "scope", **_NO_SCOPE},
            )
        answer = _validate_answer(response)
        prompt = _prompt_of(prior.prompt)
        mode: str | None = None
        if answer.approved:
            if prompt is None:
                # The offer set is unreadable, so nothing can be named as approved. The
                # answer still lands (a person said yes, and that is a fact) with no mode
                # recorded: guessing one would be this module inventing the very thing it
                # refuses to accept from a client. Degradation is therefore toward strict.
                log.warning(
                    "interrupt %s carries an unreadable plan prompt; its approval was "
                    "recorded without switching any mode",
                    interrupt_id,
                )
            else:
                offered = list(prompt.modes)
                if answer.mode is None:
                    # "Approved, no choice made" resolves to the safest offered mode, which
                    # :func:`app.hitl.prompts.plan_prompt` guarantees is ``modes[0]``.
                    mode = offered[0]
                elif answer.mode not in offered:
                    raise InvalidRequestError(
                        f"{answer.mode!r} was not one of this plan's offered modes "
                        f"({', '.join(offered)})",
                        details={"field": "response.mode", "offered": offered},
                    )
                else:
                    mode = answer.mode
        chosen: PermissionMode | None = None
        if mode is not None:
            # The offer set was computed from enum members, so this conversion is a formality
            # for a row this process wrote — and the reason it is still a ``try`` is a row it
            # did not (hand-inserted, or a prompt from a build whose vocabulary moved). A
            # string that is not a mode cannot be enforced, so it is dropped and logged: the
            # approval is recorded, nothing switches, and the thread stays as strict as its
            # row says.
            try:
                chosen = PermissionMode(mode)
            except ValueError:
                log.warning(
                    "interrupt %s was approved into unknown mode %r; the answer is "
                    "recorded but no mode was switched",
                    interrupt_id,
                    mode,
                )
                mode = None

        run = await self._runs.get(principal, prior.run_id)
        woke = self._hitl.has_waiter(prior.id)
        recorded = prior.status == INTERRUPT_PENDING
        interrupt = await self._hitl.resolve(
            principal, interrupt_id, response=answer.as_response(enforced=mode)
        )
        thread_id = None if run is None else run.thread_id
        if recorded and chosen is not None and run is not None:
            # A run row is the only proof of which thread this belongs to; without it the
            # switch would need a thread id invented from the request, which is the widening
            # this whole module exists to prevent (``_remember``'s reasoning, one notch
            # stronger here because a mode outlives the call that asked for it).
            self._thread_modes.set_mode(
                user_id=str(principal.user_id),
                thread_id=run.thread_id,
                mode=chosen,
                generation=(
                    run.config_version
                    if woke or self._current_version is None
                    else self._current_version()
                ),
            )
        await self._audit(
            principal,
            interrupt=interrupt,
            run_id=prior.run_id,
            answer=answer,
            mode=mode,
            prompt=prompt,
            recorded=recorded,
            ip=ip,
        )
        return Resolution(
            interrupt=interrupt,
            run_id=prior.run_id,
            thread_id=thread_id,
            scope=None,
            woke_waiter=woke,
            # A refusal needs the resume just as much as an approval does: the parked call has
            # to run so the model hears "declined, keep planning" instead of sitting on an
            # answered question forever.
            needs_resume=(
                not woke and run is not None and run.status == "awaiting_input"
            ),
            grant_pattern=None,
        )

    # —— the mode, read and written ——

    async def _current_mode(self, ctx: ToolContext) -> PermissionMode | None:
        """What this thread is enforced under, or ``None`` when that cannot be established.

        Two sources in the precedence every other reader uses: the override store, then the
        thread's row. The row is read only when no override exists, so a switched thread never
        has two live answers. ``None`` (row gone, or a mode this build's enum lost) is returned
        rather than guessed at: a tool result claiming "you are now in plan mode" about a
        thread it cannot locate would write a lie into the model's history, and there is no
        safe default — the row and the snapshot default can disagree.
        """
        override = enforceable_mode(
            self._thread_modes,
            snapshot=ctx.snapshot,
            user_id=str(ctx.principal.user_id),
            thread_id=ctx.thread_id,
        )
        if override is not None:
            return override
        thread = await self._threads.get(ctx.principal, ctx.thread_id)
        if thread is None:
            return None
        try:
            return PermissionMode(thread.permission_mode)
        except ValueError:
            return None

    def _apply(
        self,
        ctx: ToolContext,
        mode: PermissionMode,
        *,
        reason: str,
    ) -> bool:
        """Write the override for **this run's** generation, after re-checking the snapshot.

        The run's own snapshot version, always, on the run side: a live waiter is inside the
        generation it was born with (invariant #6), so a number read from the live store would
        key the entry where this run cannot find it. The answer side has the subtler rule
        (:meth:`answer`), because it may be serving a run that no longer exists.

        ``enforceable`` is re-checked here even though the caller computed an offer set: the
        window between raise and apply can contain a ``SIGHUP`` (the resume path), and a mode
        the current snapshot dropped must not be resurrected by a run that predates it.

        Writing is an overwrite of one key, so it is idempotent — repeated calls converge on
        the same enforcement instead of accumulating, and the caller that must not repeat is
        :meth:`_adopt`'s audit line, not this write.
        """
        if not enforceable(ctx.snapshot, mode):
            log.warning(
                "a plan mode switch to %s is not enforceable under this snapshot: %s",
                mode.value,
                reason,
            )
            return False
        self._thread_modes.set_mode(
            user_id=str(ctx.principal.user_id),
            thread_id=ctx.thread_id,
            mode=mode,
            generation=ctx.snapshot.version,
        )
        return True

    # —— row reads and translations ——

    async def _adopt(self, ctx: ToolContext, row: Interrupt) -> PlanDecision:
        """A wait that ended while this process was not watching: rebuild mode and message.

        The mode comes from the row pair, is re-validated against the snapshot this resuming
        run holds, and is written under *this* generation — then audited, because the answer
        path that recorded the decision ran in a process that is gone and so left no trace of
        the effect. Without this, "answered twenty minutes ago, process died, user came back"
        would hand the model a result claiming ``acceptEdits`` while the engine still enforced
        the plan floor: a lie in the one direction that costs the user a confusing denial.
        """
        from_mode = _prompt_from_mode(row.prompt)
        decision = self._answer_of(row, from_mode=from_mode)
        if decision.status != "switched" or not decision.mode:
            return decision
        try:
            chosen = PermissionMode(decision.mode)
        except ValueError:
            return _noeffect("mode_unrecorded", from_mode=from_mode)
        if not self._apply(ctx, chosen, reason="plan approval adopted after a restart"):
            return _noeffect("mode_unenforceable", from_mode=from_mode)
        # The effect is written every time — :meth:`_apply` overwrites one key, so it is
        # idempotent — while the audit line is written once per ``(interrupt, generation)``.
        # The two are separate because a repeated resume must not grow the trail for one
        # decision, and an eviction of the store (or a second resume in the same process) must
        # not leave this one reporting ``switched`` about a mode it did not write.
        key = (row.id, ctx.snapshot.version)
        if key not in self._applied:
            self._applied.add(key)
            await self._audit_switch(
                ctx.principal,
                from_mode=from_mode,
                mode=chosen.value,
                source="plan_approval",
                reason="adopted after a restart",
                interrupt_id=row.id,
            )
        return decision

    def _answer_of(self, row: Interrupt, *, from_mode: str) -> PlanDecision:
        """A settled wait, as the tool's answer.

        Total over the row's four terminal statuses, and never a bare raise: the caller is a
        tool handler, and :meth:`app.tools.dispatcher.ToolDispatcher._await_approval` catches
        only :class:`asyncio.CancelledError` and :class:`ToolContractError` — anything else
        would escape with the tool row still ``running`` and the run row still
        ``awaiting_input``, the one stranded state invariant #4 forbids. A corrupt answer is
        therefore a contract error (which the dispatcher does handle: row stamped, then
        re-raised for the supervisor), while an approval that names no mode degrades to a
        state reply.
        """
        waited = waited_ms_of(row.created_at, row.resolved_at)
        if row.status == "resolved":
            try:
                answer = PlanAnswer.model_validate(dict(row.response or {}))
            except ValidationError as exc:
                raise ToolContractError(
                    f"interrupt {row.id} resolved with an unreadable plan response"
                ) from exc
            if not answer.approved:
                return PlanDecision(
                    status="declined", from_mode=from_mode, waited_ms=waited
                )
            mode = _resolved_mode(row)
            if mode is None:
                # Approved, but the record names no mode to switch to — the prompt was
                # unreadable when the answer landed, or the row predates this shape. Reporting
                # "switched" would invent an effect the row does not carry.
                return _noeffect(
                    "mode_unrecorded", from_mode=from_mode, waited_ms=waited
                )
            return PlanDecision(
                status="switched", from_mode=from_mode, mode=mode, waited_ms=waited
            )
        if row.status == "expired":
            return PlanDecision(status="expired", from_mode=from_mode, waited_ms=waited)
        # ``cancelled``: the run stopped caring about its own approval request. On the adopted
        # path there is nothing to relay and the run is unwinding — propagate the cancellation
        # rather than manufacture a result for it (invariant #3).
        raise asyncio.CancelledError(
            f"interrupt {row.id} was cancelled before the plan was approved"
        )

    # —— audit ——

    async def _audit(
        self,
        principal: Principal,
        *,
        interrupt: Interrupt,
        run_id: str,
        answer: PlanAnswer,
        mode: str | None,
        prompt: PlanPrompt | None,
        recorded: bool,
        ip: str | None,
    ) -> None:
        """Append the decision's evidence, and never let the writing fail the decision.

        The row is already settled when this runs — that write *is* the approval — so an audit
        failure is a log line, not a 500 telling someone their click was lost when it plainly
        was not (:meth:`app.hitl.permission.PermissionApprovals._audit`, same rule).
        """
        if self._audits is None or not recorded:
            return
        detail: dict[str, Any] = {
            "interrupt_id": interrupt.id,
            "run_id": run_id,
            "decision": answer.decision,
            "kind": PLAN_INTERRUPT,
        }
        if mode is not None:
            detail["mode"] = mode
        if prompt is not None:
            detail["from_mode"] = prompt.from_mode
            detail["offered"] = list(prompt.modes)
            # A count, never the document: the plan is model-authored text and ``audit_log``
            # is an operator surface — §8.6's redaction rule says name the size, not the
            # bytes. (The full plan stays where it belongs: the interrupt row.)
            detail["plan_chars"] = len(prompt.plan)
        try:
            await self._audits.record(
                AuditAction.APPROVE if answer.approved else AuditAction.DENY,
                principal=principal,
                target=interrupt.id,
                detail=detail,
                ip=ip,
            )
            if answer.approved and mode is not None:
                await self._audits.record(
                    AuditAction.THREAD_MODE,
                    principal=principal,
                    target=_mode_target(
                        None if prompt is None else prompt.from_mode, mode
                    ),
                    detail={
                        "interrupt_id": interrupt.id,
                        "run_id": run_id,
                        "mode": mode,
                        "source": "plan_approval",
                    },
                    ip=ip,
                )
        except Exception as exc:
            log.error(
                "a plan approval could not be audited: %s",
                exc.__class__.__name__,
                exc_info=exc,
                extra={"interrupt_id": interrupt.id, "run_id": run_id},
            )

    async def _audit_switch(
        self,
        principal: Principal,
        *,
        from_mode: str,
        mode: str,
        source: str,
        reason: str,
        interrupt_id: str | None = None,
    ) -> None:
        """One ``audit_log`` line per applied switch, wherever it came from.

        Two of the three paths (:meth:`PlanModes.enter`, and :meth:`_adopt` after a restart)
        have no other durable record of the effect: the mode itself is process memory, and
        ``enter`` writes no interrupt row at all. That is precisely the case
        :attr:`AuditAction.SESSION_GRANT` was added for, and it is answered the same way.

        Best-effort and never fatal: the switch is already written, so a failed audit line is
        a reporting hole an operator can see in the log, not a reason to unwind a decision the
        user made.
        """
        if self._audits is None:
            return
        detail: dict[str, Any] = {
            "mode": mode,
            "source": source,
            "from_mode": from_mode,
        }
        if reason:
            detail["reason"] = reason[:_AUDIT_REASON_MAX_CHARS]
        if interrupt_id is not None:
            detail["interrupt_id"] = interrupt_id
        try:
            await self._audits.record(
                AuditAction.THREAD_MODE,
                principal=principal,
                target=_mode_target(from_mode, mode),
                detail=detail,
            )
        except Exception as exc:
            log.error(
                "a thread mode switch could not be audited: %s",
                exc.__class__.__name__,
                exc_info=exc,
            )


# ---------------------------------------------------------------------------
# row reads, translations, and the small text this module authors
# ---------------------------------------------------------------------------

#: How much of a reason string reaches ``audit_log``. The field is operator-facing and
#: model-authored in the ``enter`` case, so it is bounded rather than trusted — and truncated
#: visibly enough that "the reason was longer" is guessable from the row's own length.
_AUDIT_REASON_MAX_CHARS: Final = 200


def _mode_target(from_mode: str | None, mode: str) -> str:
    """The audit row's address for one switch: ``plan->acceptEdits``.

    A target an operator can grep, built from mode names only (no file, no rule, no
    configuration identity — §13-D6 again, and ``audit_log`` is read by whoever has shell).
    """
    return f"{from_mode or '?'}->{mode}"


def _noeffect(
    code: NoEffectCode, *, from_mode: str = "", waited_ms: int = 0
) -> PlanDecision:
    return PlanDecision(
        status="noeffect", code=code, from_mode=from_mode, waited_ms=waited_ms
    )


def _prompt_of(prompt: Mapping[str, Any]) -> PlanPrompt | None:
    """The stored offer set, or ``None`` when this build cannot read it."""
    try:
        return PlanPrompt.model_validate(dict(prompt))
    except ValidationError:
        return None


def _prompt_from_mode(prompt: Mapping[str, Any]) -> str:
    """The mode the row says was being left, or the constant it can only have been.

    The only mode an ``exit_plan_mode`` wait is raised under is ``plan`` (checked again at the
    top of :meth:`PlanModes.request`), so falling back to that restates the type rather than
    guessing at data.
    """
    value = prompt.get("from_mode")
    if isinstance(value, str) and value.strip():
        return value
    return PermissionMode.PLAN.value


def _resolved_mode(row: Interrupt) -> str | None:
    """The mode the answer of record settled on, if it named one."""
    value = (row.response or {}).get("mode")
    return value if isinstance(value, str) and value.strip() else None


def _validate_answer(response: Mapping[str, Any]) -> PlanAnswer:
    """The request body as a plan answer shape."""
    try:
        return PlanAnswer.model_validate(dict(response))
    except ValidationError as exc:
        raise InvalidRequestError(
            "the response is not a plan approval answer",
            details={
                "field": "response",
                "expected": {"decision": "allow|deny", "mode": "<an offered mode>"},
                "errors": len(exc.errors()),
            },
        ) from exc


def _raised_reason(current: PermissionMode, offered: tuple[PermissionMode, ...]) -> str:
    """The card's one sentence: the mechanism and the choices, never a configuration's
    identity (§13-D6). There is no rule behind a plan approval, so this text cannot even name
    the category — it says what changes and who decides it."""
    return (
        f"this plan would move the conversation out of {current.value} mode; the user "
        f"chooses what replaces it ({', '.join(mode.value for mode in offered)})"
    )
