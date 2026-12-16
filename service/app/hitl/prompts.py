"""The prompt/answer shapes stored in an ``interrupt`` row (docs/plan.md T8.2, §4).

:mod:`app.db.interrupts` keeps two JSON blobs per wait — ``prompt_json`` (what was
asked) and ``response_json`` (what was answered) — and this module is the vocabulary
for the three kinds wired so far: ``type='permission'`` (T8.2), ``type='question'``
(T8.3) and ``type='plan_approval'`` (T8.4). The last one (``elicitation``, T11.x) adds its
models here rather than inventing dicts at their call sites, because the row is read by
*someone else* in every case — the dialog, the trace, a resumed run's adoption path —
and an undocumented dict is a contract that fails at the first rename.

The kinds differ in **who authors the question and what the answer unlocks**, and that is
why they are not one model: a permission prompt is written by the permission engine from
the run's configuration (so it carries ``mode``/``reason``/``grant_pattern`` and is
subject to §13-D6's audience rule), while a question prompt is a projection of what the
**model** asked for in its tool call, which the server bounds and completes
(:func:`question_prompt` adds the one field the caller never owns,
:attr:`QuestionItem.allow_other`). A plan prompt is the third shape and the only one whose
payload is *both*: the plan document is the model's words, while the
:attr:`PlanPrompt.modes` it may be switched to are computed from the snapshot by the channel
— which is why :class:`PlanAnswer` accepts a mode but never a plan, and why that list has to
live on the row rather than be re-derived when the answer lands. All of them are frozen and
``extra="forbid"`` for the same reason: the row outlives the code that wrote it.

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

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Annotated, Any, Final, Literal, cast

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


# ---------------------------------------------------------------------------
# type='plan_approval' — the mode switch a plan unlocks (docs/plan.md T8.4)
# ---------------------------------------------------------------------------

#: How much the channel's own sentence on a plan card may carry. Authored by
#: :mod:`app.hitl.plans` (never by the model, never by a rule), so unlike the plan text this
#: bound lives with the row rather than with the provider schema.
PLAN_PROMPT_REASON_MAX_CHARS: Final = 600

#: How many modes one card may offer. ``PermissionMode`` has four members and two are
#: excluded by rule (``plan`` — the mode being left — and ``bypass`` — §13-D6's operator
#: tier, unreachable from a dialog), so two is today's real maximum and this is the ceiling
#: that keeps a future enum member from turning an approval card into a mode picker.
PLAN_MODE_OFFER_MAX: Final = 4

#: The card's copy of the plan document. Bounded by the tool's own limit
#: (:data:`app.tools.builtin.plan.PLAN_TEXT_MAX_CHARS`), which is the number the model reads
#: in its schema — a second, larger bound here would be a promise the tool could never reach,
#: and a smaller one would raise in the repo layer instead of refusing the call.
from app.tools.builtin.plan import (
    PLAN_MODE_MAX_CHARS,
    PLAN_TEXT_MAX_CHARS,
)


class PlanPrompt(BaseModel):
    """What one ``exit_plan_mode`` call asked the user.

    Two documents in one row, which is why the model exists: the **plan** (what they are
    approving) and the **offer set** (what approving it will do). The second is as
    load-bearing as the first and must be read back from the row when the answer arrives —
    a mode the user was never shown cannot be the mode they chose, exactly as a
    ``grant_pattern`` nobody quoted cannot be remembered (:mod:`app.hitl.permission`), and
    for the same reason: accepting it from the request would turn one click into a widening.

    ``reason`` is the channel's sentence for *why this is being asked now*, written to the
    same audience rule as :attr:`PermissionPrompt.reason` (§13-D6: mechanism, never a
    configuration's identity — and a plan card has no rule behind it at all, so the field
    cannot even name the category).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    #: The tool that asked (``exit_plan_mode``) — the same string ``tool_call.tool_name``
    #: holds, so a card and a trace row describe one call.
    tool: str
    #: The mode being left. A *name*, not a file or a rule: the mode is the user's own
    #: creation-time choice, and the card explaining it leaks nothing.
    from_mode: Annotated[str, Field(min_length=1, max_length=PLAN_MODE_MAX_CHARS)]
    #: The modes an approval may put in its place, in the order a dialog should present them.
    #: :func:`app.hitl.plans.offered_modes` derives this from the snapshot and guarantees
    #: non-empty (an empty set means the tool answers a state reply instead of asking), plus
    #: ``modes[0]`` is the answer an omitted :attr:`PlanAnswer.mode` resolves to — the
    #: safest, not the first one a config file happened to list.
    modes: Annotated[list[str], Field(min_length=1, max_length=PLAN_MODE_OFFER_MAX)]
    #: The plan document, verbatim after the tool stripped its outer padding.
    plan: Annotated[str, Field(min_length=1, max_length=PLAN_TEXT_MAX_CHARS)]
    reason: Annotated[str, Field(max_length=PLAN_PROMPT_REASON_MAX_CHARS)] = ""


class PlanAnswer(BaseModel):
    """What a human answered a :class:`PlanPrompt` with (§7's ``response`` body).

    ``mode`` is the user's choice, and it is checked against the row's
    :attr:`PlanPrompt.modes` — never against this model. No ``pattern``, no ``scope``, no
    free text:

    * **no ``scope``**: a mode switch already has exactly one lifetime (this thread, this
      process), so there is no "once versus session" to ask. A resolve request that brings
      the field for this kind is refused by name, as a question's is.
    * **no free text**: same argument as :class:`PermissionAnswer` — an approval's
      model-readable sentence belongs to the server, and a text box on a confirm button is a
      prompt-injection channel with a UI on it. The plan *document* is already on screen; the
      answer is a choice, not a conversation (that is what ``ask_user`` is for).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    #: ``allow``/``deny`` reuse :data:`PermissionAnswer`'s spellings rather than inventing
    #: ``approve``/``reject``: the frontend's buttons and ``AuditAction`` both mean "a human
    #: answered a HITL request with a yes or a no", and two vocabularies for that would be a
    #: second dialog state machine to render.
    decision: Literal["allow", "deny"]
    mode: Annotated[str, Field(max_length=PLAN_MODE_MAX_CHARS)] | None = None

    @property
    def approved(self) -> bool:
        return self.decision == "allow"

    def as_response(self, *, enforced: str | None = None) -> dict[str, Any]:
        """The ``response_json`` form, carrying only the mode that **will be enforced**.

        ``enforced`` is passed in rather than read back off :attr:`mode` deliberately: the
        caller (:meth:`app.hitl.plans.PlanModes.answer`) is the place that resolves both
        "the user said allow and named no mode" (→ the safest offered mode) and "the offered
        mode is not one this build can name" (→ nothing), so the row stores the server's
        answer and not the shape of the request that arrived. Falling back to
        :attr:`self.mode` here would re-admit exactly the value the caller refused.

        A denial stores no mode at all: an unanswered "no" must never be readable as a switch,
        which is :meth:`PermissionAnswer.as_response` dropping ``scope`` for the same reason.
        """
        if self.decision == "deny":
            return {"decision": "deny"}
        resolved = enforced
        if not resolved:
            # The prompt was unreadable, so no mode could be named. Storing ``""`` would give
            # the next reader an empty-string mode to mistake for a choice — and
            # :func:`app.hitl.plans._resolved_mode` would then report a switch that never
            # happened. The absence IS the record: an approval with no mode to enforce.
            return {"decision": "allow"}
        return {"decision": "allow", "mode": resolved}


def plan_prompt(
    *,
    tool: str,
    from_mode: str,
    modes: Sequence[str],
    plan: str,
    reason: str,
) -> PlanPrompt:
    """The one place a plan card's row is written.

    Thin by design — every argument is computed by the caller, and this function's job is
    that a future field added to :class:`PlanPrompt` forces a change at the single call site
    instead of silently defaulting to something the user was never shown.
    """
    return PlanPrompt(
        tool=tool,
        from_mode=from_mode,
        modes=[mode for mode in modes if mode.strip()][:PLAN_MODE_OFFER_MAX],
        plan=plan,
        reason=reason,
    )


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


def permission_prompt(ask: PermissionAsk, *, remember: bool = True) -> PermissionPrompt:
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

    ``remember=False`` (T10.3) removes the offer **from the row** rather than from a
    dialog: no ``grant_pattern`` is recorded and ``scopes`` is ``[once]`` alone. It is
    used for a **subagent's** ask, because a session grant is keyed
    ``(user, thread, generation)`` (:class:`app.permissions.grants.SessionGrant`) — so a
    yes clicked on behalf of a delegated sub-task would widen the run that delegated it
    and every later run of that conversation. That is §9 T10.3's "子被批时悄悄改写父",
    and the defense is the same shape as every other authority rule here: make the
    over-reach unrepresentable where the fact is written, so the answer side's existing
    refusal (``PermissionApprovals.answer`` will not mint a grant for a prompt that
    recorded no pattern) is the backstop rather than the only gate.
    """
    scopes: list[PermissionScope] = [BASE_SCOPE]
    if remember and ask.suggested_grant == "session":
        scopes.append("session")
    return PermissionPrompt(
        tool=ask.tool,
        kind=ask.kind,
        target=display_target(ask.target),
        mode=ask.mode,
        reason=ask.reason,
        grant_pattern=ask.grant_pattern if remember else None,
        scopes=scopes,
    )


# ---------------------------------------------------------------------------
# type='elicitation' — an MCP server asks the user mid-call (docs/plan.md T11.4)
# ---------------------------------------------------------------------------

#: Bounds on what a REMOTE server may push into a local prompt document. The
#: prompt is authored by an untrusted party (§8.5), so every number here is a
#: cap on someone else's input, not a style choice: message length, field
#: count, option count, name length. Oversized input is truncated or dropped
#: at flattening time — the card stays renderable no matter what a server
#: advertises.
ELICIT_MESSAGE_MAX_CHARS: Final = 1024
ELICIT_FIELDS_MAX: Final = 16
ELICIT_OPTIONS_MAX: Final = 32
ELICIT_NAME_MAX_CHARS: Final = 64
#: The elicitation schema languages this build can render as inputs. An
#: unrenderable type is kept as an ``opaque`` field (its name/label shown,
#: accept refused) rather than silently dropped: dropping a REQUIRED field
#: would mint a form that can never validate, hiding why every submit fails.
ELICIT_FIELD_TYPES: Final = frozenset(
    {"string", "number", "integer", "boolean", "enum", "enum-multi"}
)


class ElicitationField(BaseModel):
    """One renderable input of a form-mode elicitation, flattened from the
    server's constrained JSON Schema (MCP limits elicitation schemas to
    primitive properties; we trust that only after checking it)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    label: str
    #: ``enum`` = one-of options (string enum), ``enum-multi`` = any-of
    #: options (MCP's typed array), ``opaque`` = a shape we refuse to edit.
    type: Literal[
        "string", "number", "integer", "boolean", "enum", "enum-multi", "opaque"
    ]
    required: bool = False
    options: list[str] = Field(default_factory=list)
    minimum: float | int | None = None
    maximum: float | int | None = None


class ElicitationPrompt(BaseModel):
    """The row document for ``type='elicitation'``: what the server asked.

    ``server`` is the roster NAME (display-safe); no url query strings, no
    argv, nothing that §7's redaction rule forbids echoing beyond the single
    validated ``url`` of URL-mode (scheme-checked at flattening, so a
    ``javascript:`` link never reaches a card).
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    server: str
    mode: Literal["form", "url"]
    message: str
    fields: list[ElicitationField] = Field(default_factory=list)
    url: str | None = None
    elicitation_id: str | None = None


class ElicitationAnswer(BaseModel):
    """The §7 response body for an elicitation row.

    ``action`` mirrors the MCP ``ElicitResult`` triad; ``content`` is only
    meaningful for ``accept`` on a form. Which keys/values are LEGAL is the
    stored prompt's business — :func:`checked_elicitation_answer` validates
    against the row, never against the request's self-description.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    action: Literal["accept", "decline", "cancel"]
    content: dict[str, str | int | float | bool | list[str] | None] | None = None

    def as_response(self) -> dict[str, Any]:
        if self.action != "accept" or self.content is None:
            return {"action": self.action}
        return {"action": self.action, "content": self.content}


class ElicitationAnswerError(ValueError):
    """An answer the stored prompt does not allow; the route turns it into 400."""


def _field_from_property(
    name: str, prop: Mapping[str, Any], required: bool
) -> ElicitationField:
    label_raw = prop.get("title")
    label = label_raw if isinstance(label_raw, str) and label_raw.strip() else name
    label = label[:ELICIT_NAME_MAX_CHARS]
    # MCP's two enum spellings: a plain string enum, or a TYPED enum whose
    # options live under ``items`` (single- or multi-select). The options are
    # read where the spec puts them; a sibling-key guess would drift.
    items = prop.get("items")
    enum = prop.get("enum")
    if not isinstance(enum, list) and isinstance(items, Mapping):
        enum = items.get("enum")
    if isinstance(enum, list) and enum and all(isinstance(e, str) for e in enum):
        opts = [e[: ELICIT_NAME_MAX_CHARS * 2] for e in enum[:ELICIT_OPTIONS_MAX]]
        if prop.get("type") == "array":
            return ElicitationField(
                name=name,
                label=label,
                type="enum-multi",
                required=required,
                options=opts,
            )
        return ElicitationField(
            name=name, label=label, type="enum", required=required, options=opts
        )
    ptype = prop.get("type")
    minimum = (
        prop.get("minimum") if isinstance(prop.get("minimum"), (int, float)) else None
    )
    maximum = (
        prop.get("maximum") if isinstance(prop.get("maximum"), (int, float)) else None
    )
    if ptype in ("string", "number", "integer", "boolean"):
        bound = minimum if ptype in ("number", "integer") else None
        ubound = maximum if ptype in ("number", "integer") else None
        return ElicitationField(
            name=name,
            label=label,
            type=cast(Literal["string", "number", "integer", "boolean"], ptype),
            required=required,
            minimum=bound,
            maximum=ubound,
        )
    return ElicitationField(name=name, label=label, type="opaque", required=required)


def elicit_prompt(server: str, params: Any) -> ElicitationPrompt | None:
    """Flatten an SDK elicitation request into a row document, or None.

    None means "this build will not present this request" (unknown mode,
    non-http(s) url, structurally unusable schema) — the caller answers the
    server with a clear ErrorData rather than rendering garbage or, worse,
    an empty card that accepts on the user's behalf.
    """
    message_raw = getattr(params, "message", None)
    message = (message_raw if isinstance(message_raw, str) else "")[
        :ELICIT_MESSAGE_MAX_CHARS
    ]
    if not message.strip():
        return None
    mode = getattr(params, "mode", None)
    if mode == "url":
        url = getattr(params, "url", "")
        if not isinstance(url, str) or not url.lower().startswith(
            ("https://", "http://")
        ):
            return None
        eid = getattr(params, "elicitation_id", None)
        return ElicitationPrompt(
            server=server,
            mode="url",
            message=message.strip(),
            url=url,
            elicitation_id=eid if isinstance(eid, str) else None,
        )
    if mode != "form":
        return None
    schema = getattr(params, "requested_schema", None)
    if not isinstance(schema, Mapping) or schema.get("type") not in (None, "object"):
        return None
    props = schema.get("properties")
    if not isinstance(props, Mapping):
        return None
    req_list = schema.get("required")
    req_set = (
        {r for r in req_list if isinstance(r, str)}
        if isinstance(req_list, list)
        else set()
    )
    fields: list[ElicitationField] = []
    for key, prop in list(props.items())[:ELICIT_FIELDS_MAX]:
        if not isinstance(key, str) or not key or len(key) > ELICIT_NAME_MAX_CHARS:
            continue
        if not isinstance(prop, Mapping):
            continue
        fields.append(_field_from_property(key, prop, key in req_set))
    return ElicitationPrompt(
        server=server, mode="form", message=message.strip(), fields=fields
    )


def checked_elicitation_answer(
    prompt: ElicitationPrompt, answer: ElicitationAnswer
) -> ElicitationAnswer:
    """The answer as the STORED prompt allows it, or raise.

    The server validates against its own schema too, but an answer this
    function refuses is a client bug or a hostile replay, not something to
    forward: required fields present, no undeclared keys, types and enum
    membership exact, bounds respected. ``bool`` is checked BEFORE int
    (``isinstance(True, int)`` is Python's oldest trap).
    """
    if answer.action != "accept":
        return answer
    if prompt.mode == "url":
        if answer.content is not None:
            raise ElicitationAnswerError("a URL-mode elicitation carries no content")
        return answer
    content = answer.content
    if content is None:
        raise ElicitationAnswerError("accepting a form requires content")
    declared = {f.name: f for f in prompt.fields}
    unknown = sorted(set(content) - set(declared))
    if unknown:
        raise ElicitationAnswerError(f"fields not declared by the prompt: {unknown}")
    missing = sorted(
        f.name for f in prompt.fields if f.required and f.name not in content
    )
    if missing:
        raise ElicitationAnswerError(f"required fields missing: {missing}")
    for name, field in declared.items():
        if name not in content or content[name] is None:
            if field.required:
                raise ElicitationAnswerError(f"required field {name!r} is null")
            continue
        value = content[name]
        if field.type == "opaque":
            raise ElicitationAnswerError(f"field {name!r} cannot be answered (opaque)")
        if field.type == "boolean":
            if not isinstance(value, bool):
                raise ElicitationAnswerError(f"field {name!r} wants a boolean")
        elif field.type in ("number", "integer"):
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ElicitationAnswerError(f"field {name!r} wants a number")
            if field.type == "integer" and float(value) != int(value):
                raise ElicitationAnswerError(f"field {name!r} wants an integer")
            if field.minimum is not None and value < field.minimum:
                raise ElicitationAnswerError(
                    f"field {name!r} below minimum {field.minimum}"
                )
            if field.maximum is not None and value > field.maximum:
                raise ElicitationAnswerError(
                    f"field {name!r} above maximum {field.maximum}"
                )
        elif field.type == "enum":
            if not isinstance(value, str) or value not in field.options:
                raise ElicitationAnswerError(
                    f"field {name!r} must be one of {field.options}"
                )
        elif field.type == "enum-multi":
            if not isinstance(value, list) or any(
                not isinstance(v, str) or v not in field.options for v in value
            ):
                raise ElicitationAnswerError(
                    f"field {name!r} must be a list of {field.options}"
                )
        else:  # string
            if not isinstance(value, str):
                raise ElicitationAnswerError(f"field {name!r} wants a string")
    return answer


__all__ = [
    "BASE_SCOPE",
    "ELICIT_FIELDS_MAX",
    "ELICIT_MESSAGE_MAX_CHARS",
    "PLAN_MODE_OFFER_MAX",
    "PLAN_PROMPT_REASON_MAX_CHARS",
    "PROMPT_TARGET_MAX_CHARS",
    "ElicitationAnswer",
    "ElicitationAnswerError",
    "ElicitationField",
    "ElicitationPrompt",
    "PermissionAnswer",
    "PermissionPrompt",
    "PermissionScope",
    "PlanAnswer",
    "PlanPrompt",
    "QuestionAnswer",
    "QuestionAnswerItem",
    "QuestionItem",
    "QuestionOption",
    "QuestionPrompt",
    "checked_elicitation_answer",
    "display_target",
    "elicit_prompt",
    "permission_prompt",
    "plan_prompt",
    "question_prompt",
]
