"""The one tool whose execution is a question (docs/plan.md T8.3; §1.1's HITL row).

``ask_user`` is the third HITL kind on T8.1's mechanism and the first one whose wait
lives **inside a handler** rather than in front of one. That single difference generates
everything else in this file:

* a permission ``ask`` parks the call's row in ``pending`` *before*
  :meth:`app.tools.dispatcher.ToolDispatcher._invoke` runs, so the dispatcher's own
  approval wait is outside the tool's execution budget. Here the row is already
  ``running`` — asking *is* the work — so the tool declares ``self_bounded`` and the
  interrupt row's ``timeout_at`` becomes the one deadline (the flag's docstring in
  :mod:`app.tools.base` carries the two-racing-clocks argument in full);
* the answer reaches the **model**, not a gate, so this module owns the shape of that
  relay-back (``render_answers``) — the model's memory of a conversation is the tool's
  contract, not the HITL layer's;
* the run-side object it needs is the same :class:`app.hitl.interrupts.InterruptService`
  the permission channel uses, reached through a protocol because the import guard in
  ``test_tools_registry.py`` forbids ``app.tools -> app.hitl``. The seam trio below
  (:data:`QuestionChannel`, :class:`QuestionReplies`, :func:`question_channel`) is a
  deliberate repeat of T8.2's ``ApprovalChannel``/``Approval`` pair, including the reason:
  :data:`app.tools.builtin.BUILTIN_TOOL_SPECS` is a module constant, so a handler cannot
  close over per-process state any more than it can import it.

Why ``read_only=True``: a tool that asks for permission to ask a question is two dialogs
for one decision, and the second one approves nothing. ``modes._attribute_default``
answers ``read_only`` with allow in every mode (``app/permissions/modes.py:268``), so the
call reaches its own wait in ``default``, ``plan`` and ``acceptEdits`` alike — which is
what ``_PLAN_OK_KINDS`` already assumed about ``interactive`` (``modes.py:105``) and what
``config/README.md`` documents for the plan mode.

Untrusted-ness runs the other way here. Every other tool result is a stranger's text
being quarantined for the model (§8.5's invariant #5); an ``ask_user`` answer is the
**run owner's own words**, and the injection surface worth naming is the reverse one: the
*question* is model-authored and travels to a human's screen. That is why the prompt
bounds every field (:data:`QUESTION_TEXT_MAX_CHARS` and friends, quoted by
:class:`app.hitl.prompts.QuestionItem`), why the answer's option labels are matched
against the stored prompt rather than trusted from the client, and why T8.5's card renders
this text as data with a visible question/answer frame rather than as instructions. §13-D6
is satisfied by construction: there is no rule, file, or line anywhere in a question.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Any, Final, Literal, Protocol

from pydantic import BaseModel, Field, ValidationError, model_validator

from app.tools.base import (
    TOOL_ARGS_MODEL_CONFIG,
    ToolContext,
    ToolContractError,
    ToolKind,
    ToolResult,
    ToolSpec,
)

__all__ = [
    "ANSWER_OTHER_MAX_CHARS",
    "ASK_TOOL_SPECS",
    "ASK_USER_DESCRIPTION",
    "OPTION_COUNT_MAX",
    "OPTION_COUNT_MIN",
    "OPTION_DESCRIPTION_MAX_CHARS",
    "OPTION_LABEL_MAX_CHARS",
    "QUESTION_COUNT_MAX",
    "QUESTION_COUNT_MIN",
    "QUESTION_HEADER_MAX_CHARS",
    "QUESTION_TEXT_MAX_CHARS",
    "AskOption",
    "AskQuestion",
    "AskUserArgs",
    "QuestionChannel",
    "QuestionReplies",
    "QuestionReply",
    "render_answers",
]

# ---------------------------------------------------------------------------
# the bounds (one truth: the provider schema and the interrupt row read these)
# ---------------------------------------------------------------------------

#: Questions per call. More than four is a form, not a question, and a form is what the
#: human will not answer; one at a time would be the other failure (each round trip parks
#: the run and costs a context switch).
QUESTION_COUNT_MIN: Final = 1
QUESTION_COUNT_MAX: Final = 4

#: Choices per question. One option is a yes/no question wearing a costume; more than four
#: is a menu, and a menu is what the model should have narrowed itself.
OPTION_COUNT_MIN: Final = 2
OPTION_COUNT_MAX: Final = 4

#: A full sentence, not a paragraph: the card shows this text and the run carries it in
#: every later request (§8.5's "the result text is re-sent, so brevity is a runtime cost").
QUESTION_TEXT_MAX_CHARS: Final = 1000

#: The chip label (``"Scope"``, ``"Risk"``). Hard-bounded because a model that writes a
#: heading where a label belongs produces a card that cannot render it.
QUESTION_HEADER_MAX_CHARS: Final = 16

#: An option's answer text — quoted back verbatim into the model's history, so it is also
#: a per-turn cost.
OPTION_LABEL_MAX_CHARS: Final = 60

#: An option's explanation for the human.
OPTION_DESCRIPTION_MAX_CHARS: Final = 200

#: How much free text the "Other" answer may carry, per question. Bounded rather than
#: forbidden: the human answering their own agent is the same class of input as a chat
#: message, and §8.5's tag wrapping is what neutralizes control sequences.
ANSWER_OTHER_MAX_CHARS: Final = 500

#: The tool's own blurb. Two claims in it are load-bearing and tested in
#: ``tests/unit/test_tools_ask_user.py``: that a skipped question is reported as such, and
#: that the human always has a free-text exit — a model that believes either is false will
#: phrase its questions differently.
ASK_USER_DESCRIPTION: Final = (
    "Ask the person running this agent up to four questions at once, and wait for the "
    "answers. Use it when a decision materially changes the work and nothing in the "
    "conversation or the workspace settles it — not to confirm what you already know, and "
    "not to ask permission to proceed. Batch every open question into one call: each "
    "round trip pauses the run. Give 2-4 concrete options per question with a one-line "
    "description each, ordered as you would recommend them, and set multi_select only "
    "when several options are compatible. The person can always answer in their own words "
    "instead of picking, and a question they skip comes back as no answer — never as "
    "agreement. If nobody answers before the wait ends, the call fails and you should "
    "proceed with your best-judged assumption, stated."
)


# ---------------------------------------------------------------------------
# arguments: what the model may ask
# ---------------------------------------------------------------------------


class AskOption(BaseModel):
    """One choice (bounds: :data:`OPTION_LABEL_MAX_CHARS`,
    :data:`OPTION_DESCRIPTION_MAX_CHARS`)."""

    model_config = TOOL_ARGS_MODEL_CONFIG

    label: Annotated[str, Field(min_length=1, max_length=OPTION_LABEL_MAX_CHARS)] = (
        Field(description="the answer text, short and self-describing")
    )
    description: (
        Annotated[str, Field(max_length=OPTION_DESCRIPTION_MAX_CHARS)] | None
    ) = Field(
        default=None,
        description="one line on what choosing this implies",
    )

    @model_validator(mode="after")
    def _strip(self) -> AskOption:
        label = self.label.strip()
        if not label:
            raise ValueError("option label must not be blank")
        # ``object.__setattr__`` because the config freezes the instance; the two
        # normalizations are the whole point of running the validator at all.
        object.__setattr__(self, "label", label)
        if self.description is not None:
            description = self.description.strip()
            object.__setattr__(self, "description", description or None)
        return self


class AskQuestion(BaseModel):
    """One question of an ``ask_user`` call."""

    model_config = TOOL_ARGS_MODEL_CONFIG

    question: Annotated[
        str, Field(min_length=1, max_length=QUESTION_TEXT_MAX_CHARS)
    ] = Field(description="what you need decided, in one sentence")
    header: Annotated[str, Field(max_length=QUESTION_HEADER_MAX_CHARS)] | None = Field(
        default=None, description="a short category chip, e.g. 'Scope' or 'Risk'"
    )
    options: Annotated[
        list[AskOption], Field(min_length=OPTION_COUNT_MIN, max_length=OPTION_COUNT_MAX)
    ] = Field(
        description="the choices, best-supported first; the person may always answer "
        "in their own words instead"
    )
    multi_select: bool = Field(
        default=False, description="set true only when several options can be chosen"
    )

    @model_validator(mode="after")
    def _normalise(self) -> AskQuestion:
        question = self.question.strip()
        if not question:
            raise ValueError("question must not be blank")
        object.__setattr__(self, "question", question)
        if self.header is not None:
            header = self.header.strip()
            object.__setattr__(self, "header", header or None)
        labels = [option.label for option in self.options]
        if len(set(labels)) != len(labels):
            # Duplicate labels make the answer ambiguous: the human picked one, the relay
            # cannot say which, and the resolver's membership check would happily accept
            # either spelling of the same word.
            raise ValueError(
                f"option labels must be unique within a question (got {labels})"
            )
        return self


class AskUserArgs(BaseModel):
    """``ask_user``'s arguments — the whole argument truth per §4 (a builtin's wire
    schema is derived from this model, so these field descriptions are what the model
    reads)."""

    model_config = TOOL_ARGS_MODEL_CONFIG

    questions: Annotated[
        list[AskQuestion],
        Field(min_length=QUESTION_COUNT_MIN, max_length=QUESTION_COUNT_MAX),
    ] = Field(description="the questions to ask in one round trip (1-4)")


# ---------------------------------------------------------------------------
# the seam: how a handler reaches the wait
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class QuestionReply:
    """One question's answer, as the tool reads it.

    A seam value, not a wire model: :class:`app.hitl.prompts.QuestionAnswerItem` is what
    the row stores (it carries the validation rules and the TS generation), and this is
    what :func:`render_answers` needs. The two exist separately for the same reason
    ``PermissionAsk`` and ``PermissionPrompt`` do — the tools layer may not name a HITL
    model — and the conversion happens once, in :mod:`app.hitl.questions`.
    """

    #: Position in :attr:`AskUserArgs.questions`.
    index: int
    #: Chosen option labels, in the order given.
    selected: tuple[str, ...] = ()
    #: The human's own words, if they used the free-text exit.
    other: str | None = None

    @property
    def empty(self) -> bool:
        """True when this question was skipped — which is a declined question, not an
        agreement, and must not be rendered as one."""
        return not self.selected and not self.other


@dataclass(frozen=True)
class QuestionReplies:
    """One wait, ended, and what it cost the run.

    Mirrors :class:`app.tools.dispatcher.Approval` in what it reports and why: the
    dispatcher needs :attr:`waited_ms` to refund the human's attention to the run's wall
    clock (``ToolOutcome.waited_ms``), and it can only get it from here because the wait
    happened below it, in the handler.
    """

    #: ``answered`` — a human said something (possibly nothing per question);
    #: ``expired`` — the wait's own deadline fired with no answer. A cancelled wait never
    #: arrives here as a value: the channel re-raises :class:`asyncio.CancelledError`
    #: (invariant #3, and :mod:`app.hitl.interrupts`' cancellation rule).
    status: Literal["answered", "expired"]
    replies: tuple[QuestionReply, ...] = ()
    waited_ms: int = 0

    def __post_init__(self) -> None:
        if self.waited_ms < 0:
            raise ValueError("waited_ms must not be negative")
        if self.status == "answered" and not self.replies:
            raise ValueError(
                "an answered QuestionReplies carries one reply per question — "
                "the empty case is a decline, which is still an answer of record"
            )
        if self.status == "expired" and self.replies:
            raise ValueError("an expired wait has no answers to carry")


class QuestionChannel(Protocol):
    """The one capability ``ask_user`` needs to ask a question (T8.3).

    Implemented by :class:`app.hitl.questions.QuestionAsks`, which owns the whole wait:
    raise (or adopt across a restart) the ``type='question'`` interrupt, wait, and turn
    the row into :class:`QuestionReplies`. Contract, identical to
    :class:`app.tools.dispatcher.ApprovalChannel`: runs **inside the run's task**, raises
    :class:`asyncio.CancelledError` when the run is cancelled while parked, and never
    returns ``answered`` for a wait nobody resolved.

    ``args`` is the validated :class:`AskUserArgs` rather than a dict, because the
    arguments are the question: handing the channel a raw mapping would put the prompt's
    well-formedness on faith, and the row is read long after this call is forgotten.
    """

    async def ask(
        self,
        *,
        ctx: ToolContext,
        tool_call_id: int | None,
        args: AskUserArgs,
    ) -> QuestionReplies: ...


def question_channel(ctx: ToolContext) -> QuestionChannel | None:
    """The channel this call may ask through, or ``None`` when this build has none.

    The two answers are deliberately different shapes (:mod:`app.tools.builtin._exec`'s
    ``sandbox_of`` precedent, for the same pair of facts):

    * ``None`` is a **deployment** fact — the assembler built a dispatcher without the
      HITL channel, exactly as it may build one without a sandbox — so it is reported to
      the model as a failure the run can route around, not raised.
    * an object with no ``ask`` is our wiring bug: :class:`ToolContractError`, which the
      dispatcher stamps on the row and re-raises, because a bug that becomes a tool result
      is a bug nobody hears about.
    """
    obj = ctx.questions
    if obj is None:
        return None
    if not hasattr(obj, "ask"):
        raise ToolContractError(
            f"ctx.questions is {type(obj).__name__}, which has no ask() — the assembly "
            "passed something that is not a QuestionChannel"
        )
    return obj  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# the answer, as the model reads it
# ---------------------------------------------------------------------------

#: A multi-select answer's separator. ``"; "`` and not ``", "`` because option labels are
#: free text from a model that will happily write "yes, please" and make "a, yes, please"
#: unreadable.
_CHOICE_SEP: Final = "; "
#: Indentation of an answer line under its question: shape is the only thing telling the
#: model which line is which, and this block is re-sent on every later turn.
_ANSWER_INDENT: Final = "    "
#: What a skipped question reads as. Naming the absence is the whole point: a dropped
#: question would leave the model to infer agreement from silence.
_NO_ANSWER: Final = "(no answer)"

#: The model-facing sentence for a wait that ended with no answer. Two instructions, not
#: one: retrying the same call is the wrong move (the human is still not there), and
#: proceeding silently is the other wrong move.
_EXPIRED_TEXT: Final = (
    "the user did not answer within the wait ({seconds:g}s), so no answer was recorded. "
    "Do not re-ask the same questions — proceed with the assumption you consider most "
    "likely and state it in your reply."
)


def _one_line(text: str) -> str:
    """Free text as one line, with newlines escaped rather than dropped.

    The block's shape is its meaning: a raw newline from the human's answer would let the
    following lines masquerade as another question's entry (and the whole thing is re-sent
    to the model every turn). The two-character ``\\n`` keeps the content — this is the
    user's own answer, so truncating or discarding it would be the worse lie — while
    :func:`app.agent.context.wrap_untrusted` handles the control-tag case upstream.
    """
    return text.replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\n")


def render_answers(args: AskUserArgs, replies: Sequence[QuestionReply]) -> str:
    """The answer relay: one block per question, in the order they were asked.

    Three rules decide the format, and each is a wrong-answer risk if dropped:

    * **the question is quoted** — a bare ``[2]: date-fns`` would be re-sent for the rest
      of the thread and lose its referent as soon as the model asked something else;
    * **``chose`` vs ``wrote``** — an option the model offered and a sentence the human
      typed carry different authority, and the model needs to know which one it may
      paraphrase back;
    * **a skip is said out loud** (:data:`_NO_ANSWER`) — silence rendered as nothing reads
      as consent.
    """
    by_index: dict[int, QuestionReply] = {}
    for reply in replies:
        by_index[reply.index] = reply
    lines = ["the user answered:"]
    for index, question in enumerate(args.questions):
        lines.append(f"[{index + 1}] {question.question}")
        reply = by_index.get(index)
        if reply is None or reply.empty:
            lines.append(f"{_ANSWER_INDENT}{_NO_ANSWER}")
            continue
        if reply.selected:
            lines.append(f"{_ANSWER_INDENT}chose: {_CHOICE_SEP.join(reply.selected)}")
        if reply.other:
            lines.append(f"{_ANSWER_INDENT}wrote: {_one_line(reply.other)}")
    return "\n".join(lines)


def _args_of(args: Mapping[str, Any]) -> AskUserArgs:
    """The dispatcher's validated dict, back as a model.

    Re-validation is not paranoia about the registry (it validated with this very class,
    §4's single-truth rule) — it is how the handler gets typed access to the questions it
    must render. A failure here therefore means the two paths disagree, which is our bug:
    :class:`ToolContractError`, never a refusal the model has to guess about.
    """
    try:
        return AskUserArgs.model_validate(dict(args))
    except ValidationError as exc:
        raise ToolContractError(
            f"ask_user reached its handler with arguments its own model rejects: "
            f"{exc.error_count()} error(s)"
        ) from exc


# ---------------------------------------------------------------------------
# the handler
# ---------------------------------------------------------------------------


async def ask_user(ctx: ToolContext, args: Mapping[str, Any]) -> ToolResult:
    """Ask, wait, and hand the answers back as this call's result."""
    asked = _args_of(args)
    channel = question_channel(ctx)
    if channel is None:
        # Fail closed and say why: a tool that "succeeded" by inventing an answer would
        # be the worst possible outcome — the model would act on a decision nobody made.
        return ToolResult.error(
            "ask_user cannot be used in this build: no human-in-the-loop channel is "
            "wired, so the question could not be asked or answered. Decide from the "
            "conversation instead, and state the assumption you used.",
            code="hitl_unavailable",
        )
    replies = await channel.ask(ctx=ctx, tool_call_id=ctx.tool_call_id, args=asked)
    # ``waited_ms`` is the interrupt row's own span (created_at -> resolved_at), so it is
    # right across a restart too; the dispatcher subtracts it from the call's
    # ``duration_ms`` and refunds it to the run's wall clock (ToolOutcome.waited_ms).
    waited = {"waited_ms": replies.waited_ms, "questions": len(asked.questions)}
    if replies.status == "expired":
        return ToolResult.error(
            _EXPIRED_TEXT.format(seconds=replies.waited_ms / 1000.0),
            code="timeout",
            **waited,
        )
    return ToolResult.text(
        render_answers(asked, replies.replies),
        **waited,
    )


#: The interactive tools of this build: one entry, and deliberately so. T8.4's
#: ``enter_plan_mode``/``exit_plan_mode`` landed in ``plan.py`` rather than here even though
#: ``exit_plan_mode`` shares the "the tool's execution is a wait" shape and the
#: ``self_bounded`` flag: an answer to a question goes into the model's history, while a plan
#: approval changes which rules the *next* calls are judged by. Same mechanism, different
#: effect, different module.
ASK_TOOL_SPECS: Final[tuple[ToolSpec, ...]] = (
    ToolSpec.builtin(
        "ask_user",
        ASK_USER_DESCRIPTION,
        AskUserArgs,
        ToolKind.INTERACTIVE,
        handler=ask_user,
        # Not "read" — asking is not a file read; and read_only, so that a dialog about a
        # dialog never happens (see the module docstring).
        read_only=True,
        destructive=False,
        # Serial by construction: a batch cannot hold two live waits for one run's badge,
        # and a second question asked while the first is open is a dialog fighting itself.
        concurrency_safe=False,
        self_bounded=True,
    ),
)
