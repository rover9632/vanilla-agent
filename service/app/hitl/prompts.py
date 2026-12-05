"""The prompt/answer shapes stored in an ``interrupt`` row (docs/plan.md T8.2, §4).

:mod:`app.db.interrupts` keeps two JSON blobs per wait — ``prompt_json`` (what was
asked) and ``response_json`` (what was answered) — and this module is the vocabulary
for the two kinds wired so far: ``type='permission'`` (T8.2) and ``type='question'``
(T8.3). The other two (``plan_approval`` T8.4, ``elicitation`` T11.x) add their models
here rather than inventing dicts at their call sites, because the row is read by
*someone else* in every case — the dialog, the trace, a resumed run's adoption path —
and an undocumented dict is a contract that fails at the first rename.

The two kinds differ in **who authors the question**, and that difference is why their
models are not one model: a permission prompt is written by the permission engine from
the run's configuration (so it carries ``mode``/``reason``/``grant_pattern`` and is
subject to §13-D6's audience rule), while a question prompt is a projection of what the
**model** asked for in its tool call, which the server bounds and completes
(:func:`question_prompt` adds the one field the caller never owns,
:attr:`QuestionItem.allow_other`). Both are frozen and ``extra="forbid"`` for the same
reason: the row outlives the code that wrote it.

Why typed at all, when :class:`app.agent.events.InterruptRaisedPayload` keeps
``prompt: dict``: the event envelope serves four kinds with one model and cannot
discriminate without a wire break (T8.1's recorded deviation), but the *producer and
the resolver* can both be pinned to one shape, and that is where an approval can go
wrong. So the model is real here, and the payload stays open — the row and the stream
carry the same bytes, only described at different strengths.

The audience rule (§13-D6) is this file's reason to exist as a separate module:
``prompt_json`` rides to the user's dialog, into ``event_log`` (replayable forever),
and into the model's context via the refusal text. **Configuration identity must not
appear in any field here** — no ``rule_source``, no ``file:line``, no file name, no
YAML. What may appear is the mechanism sentence the engine wrote (``reason``), the
rule's ``note``, and the ``grant_pattern``: "what stopped you, and what would be
remembered". :class:`app.permissions.types.PermissionRuleRef`'s label is deliberately
unreachable from these fields, and ``tests/unit/test_hitl_permission.py`` guards it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:  # pragma: no cover - annotations only (PEP 563)
    from app.tools.builtin.ask import AskUserArgs
    from app.tools.dispatcher import PermissionAsk

#: What an approval may be worth, as the wire sees it. ``once`` answers this call and
#: nothing else; ``session`` additionally mints a
#: :class:`~app.permissions.grants.SessionGrant` for the pattern recorded in
#: :attr:`PermissionPrompt.grant_pattern` (§13-D4: this process, this generation).
#: There is no ``always``: a durable permission is an operator edit plus ``SIGHUP``,
#: never a dialog outcome (§13-D6).
PermissionScope = Literal["once", "session"]

#: The scope offered when the prompt expresses none — the one-shot answer, which is
#: always available because approving a single call needs no pattern grammar.
BASE_SCOPE: Final[PermissionScope] = "once"

#: How much of a permission target the card quotes.
#:
#: ``interrupt.prompt_json`` is bounded by
#: :data:`app.db.interrupts.INTERRUPT_JSON_MAX_CHARS` (64 KiB), and a tool's arguments
#: are bounded only by whatever ``tools.yaml`` set for ``max_args_bytes`` — which may be
#: ``None``, i.e. no gate at all (:class:`app.tools.base.ToolLimits`). So the prompt
#: carries a *summary* with an explicit marker, and the whole call is retrievable from
#: the ``tool_call.args_json`` row the same dispatcher wrote (T8.2 started persisting
#: it for exactly this reason). Truncation is display arithmetic on a string that has
#: already been decided about: :func:`app.permissions.grants.grantable_pattern` ran on
#: the untruncated target, so what a ``session`` approval would remember is never the
#: truncated spelling.
PROMPT_TARGET_MAX_CHARS: Final = 4000

#: The marker :func:`display_target` appends, saying how much the card did not show.
#: Wording matters here: a reader who sees a cut and no number cannot tell "long
#: command" from "command with something hidden at the end".
_TARGET_MARKER: Final = "… [{omitted} more characters; the whole call is in the trace]"


class PermissionPrompt(BaseModel):
    """What one ``ask`` decision asked the user.

    Built by :class:`app.permissions.engine.PermissionEngine` from the same
    evaluation that produced the decision, so the card cannot disagree with the rule
    that stopped the call, and re-deriving a target (a second
    ``spec.target_for(args)``) is not on any path here — the value the decision used
    is the value the user reads (:attr:`app.permissions.types.PermissionResult.target`).

    Frozen and ``extra="forbid"`` like every wire model: this object is written into a
    row and replayed from an event log, so a field that appears in a later diff is a
    schema change to a document that already exists on disk.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    #: The tool's own name (the ``tool_call.tool_name`` the user is looking at), not a
    #: namespace-qualified config identifier. MCP tools arrive as namespaced names
    #: because that *is* their tool name (ADR-007), not because of where they came from.
    tool: str
    #: ``tool_call.kind`` vocabulary (read/write/exec/network/…): what class of effect
    #: is being approved, which the rule grammar reasons about.
    kind: str
    #: The permission principal as the engine saw it — the command text, the path.
    #: ``None`` means the tool declares no permission target, which is why
    #: :attr:`scopes` then offers only ``once`` (:func:`app.permissions.grants.
    #: grantable_pattern`).
    target: str | None = None
    #: The mode this run was promised (§4: the thread's mode, frozen at run birth).
    #: Rendered because "this asks in ``default`` mode" explains a re-ask that a
    #: ``plan`` mode card would not produce; it is a *mode name*, not a file.
    mode: str
    #: The engine's own sentence for this layer (mechanism + rule ``note`` + pattern).
    #: The only place the explanation of a refusal is authored — T7.6's discipline.
    reason: str
    #: The pattern a ``session`` approval would be remembered as, or ``None`` when no
    #: such spelling exists. The card quotes it verbatim: "this session will remember
    #: ``bash(git *)``" (T8.5). Never client-supplied (§8's self-approval risk row).
    grant_pattern: str | None = None
    #: Which scopes are on offer, in the order a dialog should present them.
    #: ``["once"]`` when there is no expressible pattern — an offer that cannot be
    #: honored is worse than no offer, since clicking it would earn a second prompt.
    scopes: list[PermissionScope] = Field(default_factory=lambda: [BASE_SCOPE])


class PermissionAnswer(BaseModel):
    """What a human answered a :class:`PermissionPrompt` with.

    ``decision`` is the *only* field. Two absences are deliberate:

    * **no ``pattern``**: the scope's pattern comes from the prompt row, never from
      the request — a client-supplied pattern would turn one confirmation click into a
      widening (§8's risk table, :meth:`app.permissions.grants.SessionGrantStore.grant`'s
      docstring). :attr:`scope` selects *which* recorded pattern to remember, if any.
    * **no free-text ``reason``**: a denial's explanation reaches the *model* as the
      refusal text, and text a browser can type into a model's context through an
      approval dialog is a prompt-injection channel with a UI button on it. The
      model-readable sentence is authored by the engine plus the two facts in the row.

    ``scope`` is ``None`` for a denial and required-in-spirit for an approval;
    ``None`` on an approval means ``once`` (the §7 request shape leaves it out when the
    caller only wants this call answered). The pairing is checked in
    :meth:`app.hitl.permission.PermissionApprovals.answer`, not here, because the rule
    needs the stored prompt to say whether ``session`` was ever on offer.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    decision: Literal["allow", "deny"]
    scope: PermissionScope | None = None

    @property
    def approved(self) -> bool:
        return self.decision == "allow"

    def as_response(self) -> dict[str, Any]:
        """The ``response_json`` form.

        A denial's ``scope`` is dropped rather than stored as ``None`` so the row says
        exactly one thing: an approval carries what it was worth, and a refusal carries
        nothing that could be read as a remembered grant.
        """
        if self.decision == "deny":
            return {"decision": "deny"}
        return {"decision": "allow", "scope": self.scope or BASE_SCOPE}


# ---------------------------------------------------------------------------
# type='question' — the ask_user tool (docs/plan.md T8.3)
# ---------------------------------------------------------------------------

#: The bounds live with the tool's argument model (:mod:`app.tools.builtin.ask`), because
#: those numbers are what the **provider schema** shows the model — and a second copy of a
#: bound here is one truth waiting to disagree with the other. This import direction is
#: legal (``app.hitl`` reads ``app.tools``; the reverse is what
#: ``test_tools_registry.py``'s guard forbids) and is the same asymmetry T8.2 accepted when
#: :class:`PermissionAnswer` was read by :mod:`app.api.interrupts` instead of mirrored.
from app.tools.builtin.ask import (
    ANSWER_OTHER_MAX_CHARS,
    OPTION_COUNT_MAX,
    OPTION_COUNT_MIN,
    OPTION_DESCRIPTION_MAX_CHARS,
    OPTION_LABEL_MAX_CHARS,
    QUESTION_COUNT_MAX,
    QUESTION_COUNT_MIN,
    QUESTION_HEADER_MAX_CHARS,
    QUESTION_TEXT_MAX_CHARS,
)


class QuestionOption(BaseModel):
    """One choice the human may pick (T8.3's "选项").

    ``label`` is both what the answer quotes back and what the card's button says;
    ``description`` is the model's explanation of the choice. Neither is a stable
    identifier — a hidden id would be a second vocabulary nobody authored, and the card
    shows the label regardless.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    label: Annotated[str, Field(min_length=1, max_length=OPTION_LABEL_MAX_CHARS)]
    description: (
        Annotated[str, Field(max_length=OPTION_DESCRIPTION_MAX_CHARS)] | None
    ) = None


class QuestionItem(BaseModel):
    """One question of a :class:`QuestionPrompt`.

    The bounds are re-declared here (from the tool's constants) rather than trusted from
    the caller because this row is read by a resolver that cannot re-run the tool: an
    unbounded ``prompt_json`` is an unbounded dialog and an unbounded event payload, and
    :data:`app.db.interrupts.INTERRUPT_JSON_MAX_CHARS` is the outer wall that **raises**
    rather than truncating. The sum of the maxima here (4 × ~2 KB) stays far under it.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    question: Annotated[str, Field(min_length=1, max_length=QUESTION_TEXT_MAX_CHARS)]
    #: A chip-length category label (``"Scope"``), never a second sentence: a model that
    #: writes a paragraph there produces a card that cannot render it.
    header: Annotated[str, Field(max_length=QUESTION_HEADER_MAX_CHARS)] | None = None
    options: Annotated[
        list[QuestionOption],
        Field(min_length=OPTION_COUNT_MIN, max_length=OPTION_COUNT_MAX),
    ]
    #: More than one answer to this question is meaningful.
    multi_select: bool = False
    #: Whether the human may answer in their own words instead of picking.
    #:
    #: ``True`` for every question as of T8.3, and a **row field** rather than a rendering
    #: convention: the answer's validity depends on it (``app.hitl.questions`` refuses
    #: free text for a prompt that never offered it), so a resolver must be able to read
    #: the promise instead of assuming it. It is not an argument the model may set
    #: (:class:`app.tools.builtin.ask.AskQuestion` has no such field) — the escape hatch is
    #: ours to grant, and the row is where a grant lives.
    allow_other: bool = True


class QuestionPrompt(BaseModel):
    """What an ``ask_user`` call asked the human.

    One to four questions per call (T8.3's task text), because a dialog that could have
    been asked once must not be asked four times: each round trip costs the run a parked
    call and the person a context switch. The prompt is a projection of validated
    arguments (:func:`question_prompt`), so a row cannot disagree with what the model
    asked.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    questions: Annotated[
        list[QuestionItem],
        Field(min_length=QUESTION_COUNT_MIN, max_length=QUESTION_COUNT_MAX),
    ]


class QuestionAnswerItem(BaseModel):
    """The human's answer to one question.

    ``index`` addresses :attr:`QuestionPrompt.questions` positionally, and explicitly
    rather than by list order because the pair must survive a client that reorders or
    drops entries: ``app.hitl.questions.checked_answer`` requires each index exactly once,
    and "the answer to question 2" has to mean the same thing on both sides of the wait.

    Both answers may be empty — a person who picks nothing and writes nothing **declined
    that question**, which the tool renders as ``(no answer)`` rather than letting silence
    read as agreement (see :func:`app.tools.builtin.ask.render_answers`).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    index: Annotated[int, Field(ge=0, lt=QUESTION_COUNT_MAX)]
    #: Labels copied from that question's options. Membership is a rule about the *pair*,
    #: so it is checked against the stored prompt, not declared by the shape.
    selected: Annotated[
        list[Annotated[str, Field(max_length=OPTION_LABEL_MAX_CHARS)]],
        Field(max_length=OPTION_COUNT_MAX),
    ] = Field(default_factory=list)
    #: Free text — the "Other" answer.
    #:
    #: The deliberate exception to :class:`PermissionAnswer`'s no-free-text rule. That rule
    #: holds because an approval's model-readable sentence belongs to the engine (T7.6), so
    #: a text box on a confirm button would be an injection channel with a UI on it. Here
    #: the free text **is** the payload: the run's own owner answering their own agent,
    #: which is the same class of input as a chat message, and the tool result is wrapped
    #: by :func:`app.agent.context.wrap_untrusted` on its way to the model — control tags
    #: neutralized either way (§8.5). So: bounded, not forbidden.
    other: Annotated[str, Field(max_length=ANSWER_OTHER_MAX_CHARS)] | None = None


class QuestionAnswer(BaseModel):
    """What a human answered a :class:`QuestionPrompt` with (§7's ``response`` body).

    No ``scope`` field, and a request that brings one for this kind is refused by name
    (:meth:`app.hitl.questions.QuestionAsks.answer`): a question's answer is worth exactly
    the call that asked it, there is no pattern to remember, and ADR-012's
    "事实入库、效果不入库" has no *effect* left to carry.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    answers: Annotated[
        list[QuestionAnswerItem],
        Field(min_length=QUESTION_COUNT_MIN, max_length=QUESTION_COUNT_MAX),
    ]

    def as_response(self) -> dict[str, Any]:
        """The ``response_json`` form, with nothing-in-particular dropped.

        Mirrors :meth:`PermissionAnswer.as_response`'s discipline: an empty ``selected``
        and a ``None`` ``other`` are not two facts about a declined question, they are one
        absence, so the row stores just the index and every later reader (the tool's
        rendering, the trace, a replay) derives "no answer" the same way.
        """
        return {
            "answers": [
                {
                    key: value
                    for key, value in (
                        ("index", item.index),
                        ("selected", list(item.selected)),
                        ("other", item.other),
                    )
                    if value not in (None, [], "")
                }
                for item in self.answers
            ]
        }


def question_prompt(args: AskUserArgs) -> QuestionPrompt:
    """Validated ``ask_user`` arguments as the question a row records.

    The one args→prompt mapping. It is **total** (every :class:`~app.tools.builtin.ask.
    AskQuestion` field has a prompt counterpart) and adds exactly one fact the caller
    cannot supply: :attr:`QuestionItem.allow_other`. Living here rather than in the tool is
    what the layering guard forces, and the useful version of that discipline: the tool
    says what the model may ask, this module says what the row records, and a rename on
    either side breaks an import instead of silently rendering an empty card.
    """
    return QuestionPrompt(
        questions=[
            QuestionItem(
                question=q.question,
                header=q.header,
                options=[
                    QuestionOption(label=o.label, description=o.description)
                    for o in q.options
                ],
                multi_select=q.multi_select,
            )
            for q in args.questions
        ]
    )


def display_target(target: str | None) -> str | None:
    """The card's copy of a permission target, bounded by
    :data:`PROMPT_TARGET_MAX_CHARS` with the cut announced.

    ``None`` passes through: a tool with no permission target is a different fact from
    a tool whose target was too long to show, and rendering the second as the first
    would tell the user the call had no subject.
    """
    if target is None or len(target) <= PROMPT_TARGET_MAX_CHARS:
        return target
    omitted = len(target) - PROMPT_TARGET_MAX_CHARS
    return target[:PROMPT_TARGET_MAX_CHARS] + _TARGET_MARKER.format(omitted=omitted)


def permission_prompt(ask: PermissionAsk) -> PermissionPrompt:
    """One ``ask`` decision, as the question it asks.

    The single place the offer set is derived, because the two facts that decide it
    disagree by construction: :func:`app.permissions.grants.grantable_pattern` can hand
    back a pattern the engine then declined to offer (``suggested_grant == "once"``), and a
    ``session`` offer without a pattern is refused by
    :meth:`app.permissions.types.PermissionResult.__post_init__`. A card that inferred its
    buttons from ``grant_pattern`` alone would therefore offer a scope the engine had
    already rejected as unable to answer the next identical call — the user approves, and
    is asked again. So: ``session`` is on offer exactly when the engine said it is.

    Also the only place the target is bounded for display (:func:`display_target`) — the
    pattern grammar ran on the untruncated string, so what a ``session`` answer remembers
    is never the truncated spelling.
    """
    scopes: list[PermissionScope] = [BASE_SCOPE]
    if ask.suggested_grant == "session":
        scopes.append("session")
    return PermissionPrompt(
        tool=ask.tool,
        kind=ask.kind,
        target=display_target(ask.target),
        mode=ask.mode,
        reason=ask.reason,
        grant_pattern=ask.grant_pattern,
        scopes=scopes,
    )


__all__ = [
    "BASE_SCOPE",
    "PROMPT_TARGET_MAX_CHARS",
    "PermissionAnswer",
    "PermissionPrompt",
    "PermissionScope",
    "QuestionAnswer",
    "QuestionAnswerItem",
    "QuestionItem",
    "QuestionOption",
    "QuestionPrompt",
    "display_target",
    "permission_prompt",
    "question_prompt",
]
