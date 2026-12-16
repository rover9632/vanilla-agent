"""What a ``question`` interrupt means, on both sides of the wait (docs/plan.md T8.3).

The sibling of :mod:`app.hitl.permission`, for the kind whose wait lives in a **tool
handler** instead of in front of a gate. Same two directions, same one module, and the
same reason for not folding it into :mod:`app.hitl.interrupts`: that file is the mechanism
(a row, a future, three ways to settle), while *"which labels were on offer, and what does
this answer unlock"* is question policy.

Three differences from the permission channel, each a fact rather than a style choice:

* **no grant.** An approval changes what a later call may do; an answer changes only what
  the model knows. ADR-012's "事实入库、效果不入库" has no *effect* to carry here, so
  :class:`app.permissions.grants.SessionGrantStore` is not a dependency of this class and
  ``scope`` is refused rather than ignored (§13-D6's three-tier rule has nothing to say
  about a question).
* **no audit row.** §8.9's requirement is that an *approval* carries an identity, and the
  interrupt row's ``resolver_user_id``/``resolved_at`` (stamped by the same CAS) is that
  record. ``AuditAction`` is a closed vocabulary whose ``approve``/``deny`` mean permission
  outcomes; logging "the human answered a question" as one of those two would make T13.7's
  audit drill read a preference as a permission grant, and inventing a third action for an
  event the row already records is not worth the wire change.
* **the question is the model's, the answer is the human's.** The prompt is a projection of
  validated tool arguments (:func:`app.hitl.prompts.question_prompt`), and the answer's
  labels are matched against the **stored prompt row** — never against what the resolve
  request claims was asked. That is the same discipline as never accepting a client-supplied
  ``grant_pattern`` (§8's self-approval row): the row written when the question opened is the
  authority when it closes.

The wait's *timing* is this module's share of T8.3's contract: :attr:`QuestionReplies.waited_ms`
comes from the row's own stamps (:func:`app.hitl.interrupts.waited_ms_of`), so a resumed run
adopts the full human span — including the part that elapsed while no process existed — and
the run's wall clock is billed only for what the agent spent (T8.2's rule, extended to a wait
that happens inside a handler).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from typing import Any, Final

from pydantic import ValidationError

from app.core.errors import InvalidRequestError, NotFoundError
from app.core.principal import Principal
from app.db.interrupts import INTERRUPT_PENDING, InterruptRepo
from app.db.runs import RunRepo
from app.hitl.interrupts import (
    Interrupt,
    InterruptService,
    Resolution,
    waited_ms_of,
)
from app.hitl.prompts import (
    QuestionAnswer,
    QuestionAnswerItem,
    QuestionPrompt,
    question_prompt,
)
from app.tools.base import ToolContext, ToolContractError
from app.tools.builtin.ask import AskUserArgs, QuestionReplies, QuestionReply

log = logging.getLogger("app.hitl.questions")

#: The interrupt type this module speaks (:data:`app.db.interrupts.INTERRUPT_TYPES`).
#: A guard in ``tests/unit/test_hitl_questions.py`` pins it against the repo's set.
QUESTION_INTERRUPT: Final = "question"

#: What a resolve request may not say about an answer's reach.
_NO_SCOPE: Final = {
    "reason": (
        "a question's answer is worth only the call that asked it; nothing is remembered"
    ),
    "use_instead": "omit scope",
}


class QuestionAnswerError(ValueError):
    """An answer that does not fit the question the row recorded.

    Not an :class:`app.core.errors.AppError`: like the tool contract errors, this is a
    fact inside a request that the caller translates (to a 400 with a field name), not a
    response of its own.
    """


def checked_answer(prompt: QuestionPrompt, answer: QuestionAnswer) -> QuestionAnswer:
    """The answer as the prompt allows it, or :class:`QuestionAnswerError`.

    Four rules, all read from the **row**, so a client cannot widen its own answer:

    * one entry per question, each index exactly once — a partial answer is a declined
      question (rendered ``(no answer)``), but a *missing* entry would be an index the
      tool has no reply for, which is the same shape as an answer nobody gave;
    * ``selected`` must be labels that question offered (deduplicated, order kept) —
      inventing a label is putting words in the human's mouth;
    * a single-select question gets at most one label;
    * ``other`` needs a prompt that offered the free-text exit
      (:attr:`app.hitl.prompts.QuestionItem.allow_other`).
    """
    questions = prompt.questions
    seen: set[int] = set()
    items: list[QuestionAnswerItem] = []
    for item in answer.answers:
        if item.index in seen:
            raise QuestionAnswerError(f"question {item.index} was answered twice")
        seen.add(item.index)
        if item.index >= len(questions):
            raise QuestionAnswerError(
                f"question {item.index} does not exist "
                f"(this prompt asked {len(questions)})"
            )
        question = questions[item.index]
        offered = [option.label for option in question.options]
        selected: list[str] = []
        for label in item.selected:
            if label not in offered:
                raise QuestionAnswerError(
                    f"{label!r} was not one of question {item.index}'s options "
                    f"({', '.join(offered)})"
                )
            if label not in selected:
                selected.append(label)
        if len(selected) > 1 and not question.multi_select:
            raise QuestionAnswerError(
                f"question {item.index} takes one answer, not "
                f"{len(selected)} (it is not multi-select)"
            )
        other = None if item.other is None else item.other.strip() or None
        if other is not None and not question.allow_other:
            raise QuestionAnswerError(
                f"question {item.index} offered no free-text answer"
            )
        items.append(
            QuestionAnswerItem(index=item.index, selected=selected, other=other)
        )
    missing = sorted(set(range(len(questions))) - seen)
    if missing:
        raise QuestionAnswerError(
            f"questions {missing} were left out of the answer "
            "(answer every question, or answer it empty to decline)"
        )
    return QuestionAnswer(answers=sorted(items, key=lambda item: item.index))


class QuestionAsks:
    """The question interrupt: the tool's wait and the human's answer.

    Fewer dependencies than :class:`app.hitl.permission.PermissionApprovals` because
    there is less to do — no grant store (nothing is remembered) and no audit repo (the
    row is the record). ``runs`` is read only to answer "is this run parked on an answer
    this process cannot deliver", which is the resume decision the endpoint reports.
    """

    def __init__(
        self,
        *,
        hitl: InterruptService,
        interrupts: InterruptRepo,
        runs: RunRepo,
        timeout_s: float | None = None,
    ) -> None:
        self._hitl = hitl
        self._interrupts = interrupts
        self._runs = runs
        #: Per-question wait bound, or ``None`` for the mechanism's default
        #: (:data:`app.hitl.interrupts.DEFAULT_INTERRUPT_TIMEOUT_S`) — the same half hour
        #: an approval gets, because the limit is human attention either way. Promoting it
        #: to a settings field is a later decision with a config-check cost (T8.1's note).
        self._timeout_s = timeout_s

    # —— the run side: ask, and wait ——

    async def ask(
        self,
        *,
        ctx: ToolContext,
        tool_call_id: int | None,
        args: AskUserArgs,
    ) -> QuestionReplies:
        """Ask the human, and return what they said as the tool's seam value.

        The three entries are the ones T8.2 established, and they exist so that a resumed
        run converges instead of asking twice:

        * **no wait on record** → open one with the projected prompt;
        * **a settled wait** → adopt it. This is the crash case that matters: the answer
          arrived while no process held the question, so the row — not a future — is the
          authority, and the run's own dispatcher is re-running the call that asked;
        * **a still-pending wait** → block on *that* row
          (:meth:`InterruptService.await_open`) rather than raising a second question for
          one call.

        :class:`asyncio.CancelledError` propagates out of the wait (invariant #3): a
        cancelled run's question is settled by the mechanism, and this layer must not turn
        that intent into a result.
        """
        prior = (
            None
            if tool_call_id is None
            else await self._interrupts.latest_for_tool_call(
                ctx.principal, tool_call_id
            )
        )
        if prior is not None and prior.status != INTERRUPT_PENDING:
            return _replies(Interrupt.from_record(prior))
        if prior is not None:
            return _replies(
                await self._hitl.await_open(
                    ctx.principal,
                    prior.id,
                    run_id=ctx.run_id,
                    thread_id=ctx.thread_id,
                )
            )
        row = await self._hitl.raise_interrupt(
            ctx.principal,
            run_id=ctx.run_id,
            thread_id=ctx.thread_id,
            type=QUESTION_INTERRUPT,
            # The one place a question prompt is written. ``model_dump()`` because the repo
            # stores the row's JSON, and the model is what guarantees it fits
            # ``INTERRUPT_JSON_MAX_CHARS`` before it gets here.
            prompt=question_prompt(args).model_dump(),
            tool_call_id=tool_call_id,
            timeout_s=self._timeout_s,
        )
        return _replies(row)

    # —— the answer side ——

    async def answer(
        self,
        principal: Principal,
        interrupt_id: str,
        *,
        response: Mapping[str, Any],
        scope: object | None = None,
    ) -> Resolution:
        """Validate one answer against the stored question, and land it.

        Row first, always: :meth:`app.db.interrupts.InterruptRepo.settle`'s CAS decides
        which request owns the answer of record, and a replay returns the first one without
        waking anybody twice. There is nothing after the row to sequence (no grant, no
        audit), so the remaining work is reporting — the same
        ``woke_waiter``/``needs_resume`` split the endpoint already speaks for approvals.

        Raises ``NotFoundError`` for a row the caller cannot name (§8.2), ``ConflictError``
        when the wait already ended another way, and ``InvalidRequestError`` for an answer
        this kind cannot honor: the wrong type, a ``scope`` a question has no use for, or
        labels the question never offered.
        """
        prior = await self._interrupts.get(principal, interrupt_id)
        if prior is None:
            raise NotFoundError("interrupt not found")
        if prior.type != QUESTION_INTERRUPT:
            raise InvalidRequestError(
                f"a {prior.type} interrupt is not answered by the question handler",
                details={
                    "interrupt_type": prior.type,
                    "lands_with": {
                        "permission": "app.hitl.permission.PermissionApprovals",
                        "plan_approval": "app.hitl.plans.PlanModes",
                        "elicitation": "app.mcp.elicitation.Elicitations",
                    }.get(prior.type, "a later milestone"),
                },
            )
        if scope is not None:
            raise InvalidRequestError(
                "scope describes an approval; a question's answer is not one",
                details={"field": "scope", **_NO_SCOPE},
            )
        answer = _validate_answer(response)
        prompt = _prompt_of(prior.prompt)
        if prompt is None:
            # The row's question is unreadable (hand-inserted, or a shape from a build that
            # no longer exists). Refusing to answer would strand a run for the whole
            # timeout over a bookkeeping problem, so the answer lands with shape-only
            # validation and the gap is logged: what is lost is the label check, not the
            # human's decision. :func:`_replies` still renders the answers the tool can
            # match to its own questions.
            log.warning(
                "interrupt %s carries an unreadable question prompt; its answer was "
                "recorded without the option-membership check",
                interrupt_id,
            )
        else:
            try:
                answer = checked_answer(prompt, answer)
            except QuestionAnswerError as exc:
                raise InvalidRequestError(
                    str(exc), details={"field": "response.answers"}
                ) from exc

        run = await self._runs.get(principal, prior.run_id)
        woke = self._hitl.has_waiter(prior.id)
        interrupt = await self._hitl.resolve(
            principal, interrupt_id, response=answer.as_response()
        )
        return Resolution(
            interrupt=interrupt,
            run_id=prior.run_id,
            thread_id=None if run is None else run.thread_id,
            scope=None,
            woke_waiter=woke,
            # Identical judgement to the permission channel's: the answer is durable, and
            # a run whose waiter died with an earlier process continues only if someone
            # rebuilds it. A refusal to answer (every question skipped) needs that resume
            # just as much as a full answer does — the tool has to run to say "(no answer)"
            # to the model.
            needs_resume=not woke
            and run is not None
            and run.status == "awaiting_input",
            grant_pattern=None,
        )


# ---------------------------------------------------------------------------
# row reads and translations
# ---------------------------------------------------------------------------


def _replies(row: Interrupt) -> QuestionReplies:
    """A settled wait, as the tool's answer.

    The mapping is total over the row's four terminal statuses, and the two that are not an
    answer are not quietly turned into one: an ``expired`` wait reports the window it held,
    and a ``cancelled`` one re-raises — an intent, never a result (invariant #3).
    """
    waited = waited_ms_of(row.created_at, row.resolved_at)
    if row.status == "resolved":
        try:
            answer = QuestionAnswer.model_validate(dict(row.response or {}))
        except ValidationError as exc:
            # A row that settled ``resolved`` with an unreadable response is a broken
            # record, not a missing answer: reading it as "the human said nothing" would
            # silently drop their reply, so it raises and the dispatcher stamps the call
            # ``failed`` naming the cause.
            raise ToolContractError(
                f"interrupt {row.id} resolved with an unreadable question response"
            ) from exc
        return QuestionReplies(
            status="answered",
            replies=tuple(
                QuestionReply(
                    index=item.index,
                    selected=tuple(item.selected),
                    other=item.other,
                )
                for item in answer.answers
            ),
            waited_ms=waited,
        )
    if row.status == "expired":
        return QuestionReplies(status="expired", waited_ms=waited)
    # ``cancelled``: the run stopped caring about its own question. On the adopted path
    # (a restart landing on a row the previous process cancelled) there is no answer to
    # relay, and the run is unwinding — propagate the cancellation instead of inventing a
    # tool result for it.
    raise asyncio.CancelledError(
        f"interrupt {row.id} was cancelled before the question was answered"
    )


def _prompt_of(prompt: Mapping[str, Any]) -> QuestionPrompt | None:
    """The stored question, or ``None`` when this build cannot read it."""
    try:
        return QuestionPrompt.model_validate(dict(prompt))
    except ValidationError:
        return None


def _validate_answer(response: Mapping[str, Any]) -> QuestionAnswer:
    """The request body as an answer shape, before it is checked against the question."""
    try:
        return QuestionAnswer.model_validate(dict(response))
    except ValidationError as exc:
        raise InvalidRequestError(
            "the response is not a question answer",
            details={
                "field": "response",
                "expected": {
                    "answers": [
                        {
                            "index": "0..3",
                            "selected": ["<an offered label>"],
                            "other": "<free text, optional>",
                        }
                    ]
                },
                "errors": len(exc.errors()),
            },
        ) from exc


__all__ = [
    "QUESTION_INTERRUPT",
    "QuestionAnswerError",
    "QuestionAsks",
    "checked_answer",
]
