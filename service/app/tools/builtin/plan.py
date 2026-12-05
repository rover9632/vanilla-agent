"""The two tools that move a thread between permission modes (docs/plan.md T8.4).

``modes.py` made plan mode a floor that no allow rule can lift`, and §6/§7 made a thread's
mode unchangeable after creation. Together those two facts welded the mode shut: a run born
in ``plan`` could read forever and could never implement, which is why
:data:`app.permissions.modes._PLAN_OK_KINDS` already exempted ``meta`` with these names in
the comment. This file is that exemption becoming callable.

The pair is deliberately **asymmetric**, and the asymmetry is the security argument:

* ``enter_plan_mode`` can only make a thread *stricter*. Nothing is unlocked, no side effect
  becomes possible, and the operator's deny rules are untouched, so it needs no approval —
  it applies immediately and says so. (Its cost is a user-visible one, which is why
  ``GET /threads/{id}`` reports the enforced mode: a silent tightening the UI cannot see is
  a trap. See plan §9 T8.4 and ``app/api/threads.py``.)
* ``exit_plan_mode`` is the only loosening in the product that is not a per-call grant, so
  it waits for a person: a ``type='plan_approval'`` interrupt carrying the plan text and the
  modes the user may choose. Nothing here decides what those modes are — that is
  :mod:`app.hitl.plans`, because the tools layer may not read
  :mod:`app.permissions` (``test_tools_registry.py``'s AST guard lists it beside
  ``app.hitl`` and ``app.db``).

Why ``read_only=True`` on both, when one of them changes an authorization: ``read_only`` is
a claim about the **workspace**, and a mode switch touches no file. It is also what keeps a
permission ``ask`` from stacking on top of the plan approval — two dialogs for one decision
is the failure ``ask.py`` names for questions, and the same reasoning applies here with more
force, because the plan card already asks the user to change the thread's posture.
:func:`app.permissions.modes._attribute_default` answers ``read_only`` with allow in every
mode, so the pair works from inside ``plan`` (the exit) and from ``default`` (the enter).

Why ``exit_plan_mode`` is ``self_bounded`` and ``enter_plan_mode`` is not: only the exit
waits, and a wait is bounded by the interrupt row's own ``timeout_at`` (see
:attr:`app.tools.base.ToolSpec.self_bounded` for the two-racing-clocks argument). The enter
call returns in microseconds.

Untrusted-ness: the plan text is **model-authored** and travels to a human's screen inside a
dialog, which is the same direction ``ask_user``'s question travels — so every field is
bounded here (and re-bounded by :class:`app.hitl.prompts.PlanPrompt` on the row), and §13-D6
is satisfied by construction: there is no rule, file, or line in a plan card.
"""

from __future__ import annotations

from collections.abc import Mapping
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
    "ENTER_PLAN_DESCRIPTION",
    "EXIT_PLAN_DESCRIPTION",
    "PLAN_MODE_MAX_CHARS",
    "PLAN_REASON_MAX_CHARS",
    "PLAN_TEXT_MAX_CHARS",
    "PLAN_TOOL_SPECS",
    "EnterPlanArgs",
    "ExitPlanArgs",
    "PlanChannel",
    "PlanDecision",
    "plan_channel",
    "render_plan_decision",
]

# ---------------------------------------------------------------------------
# the bounds (one truth: the provider schema and the interrupt row read these)
# ---------------------------------------------------------------------------

#: How much plan text a call may carry.
#:
#: Two walls, and this is clear of both. :data:`app.db.interrupts.INTERRUPT_JSON_MAX_CHARS`
#: (64 KiB) *raises* rather than truncating, so a plan that grazed it would fail the call
#: after the model spent the tokens writing it — and the shipped ``tools.yaml`` leaves
#: ``max_args_bytes`` unset (``app/tools/registry.py`` falls back to ``None``), which means
#: this field bound is the only gate between a model's plan and that raise. The other wall is
#: the thread's own context budget: a plan is re-sent on every later turn (§8.5), so 16k
#: characters is already a long document the human has to read in a dialog.
#:
#: A plan longer than this belongs in a file the user can open, which is what ``todo_write``
#: (T8.6-adjacent) and the workspace tools are for; the card is for deciding, not for storing.
PLAN_TEXT_MAX_CHARS: Final = 16_000

#: ``enter_plan_mode``'s one-line justification. Required, because this switch writes no
#: interrupt row and is the only place the model's reason for going read-only survives:
#: ``tool_call.args_json`` holds it, and T13.7's trace reads that. Bounded because it is an
#: explanation, not a plan.
PLAN_REASON_MAX_CHARS: Final = 600

#: The width of a mode name on the wire. ``PermissionMode``'s longest member is
#: ``acceptEdits`` (11); this bounds the *seam string* the channel hands back, and the
#: tools layer cannot import the enum to type it properly (see the module docstring).
PLAN_MODE_MAX_CHARS: Final = 32


#: Both descriptions carry claims the model's behavior depends on, and
#: ``tests/unit/test_tools_plan_mode.py`` pins each one: that the exit is the user's
#: decision (not a retry-with-different-words problem), that the offered modes are what
#: *they* pick, and that a switch lasts for the conversation rather than the process's life.
ENTER_PLAN_DESCRIPTION: Final = (
    "Switch this conversation into plan mode: from now on, writes, commands and fetches are"
    " refused outright rather than asking the user, and only reads, searches and questions"
    " still work. Use it when a task needs a design the user should see before anything"
    " changes — the switch is yours to make, so say what you are narrowing and why. The only"
    " way back out is exit_plan_mode with a plan the user approves; a restart or config"
    " reload also returns the conversation to the mode it was created with, so after a"
    " restart assume you may need to enter again. Takes effect immediately."
)

EXIT_PLAN_DESCRIPTION: Final = (
    "Present the plan you wrote and ask the user to let you implement it. The plan argument"
    " is the whole plan as markdown, not a summary of it: this is the document they are"
    " approving and the one they will be shown. The user chooses what happens next from the"
    " modes this deployment offers — usually stay-strict (every side effect still asks for"
    " approval) or accept-edits (workspace file edits pre-approved; commands, network and"
    " anything destructive still asking) — so do not assume you are free to write until the"
    " answer names the mode you are in. If they decline, nothing changes: revise the plan"
    " from their feedback and ask again, and never start implementing on an unanswered or"
    " timed-out request."
)

# ---------------------------------------------------------------------------
# arguments: what the model may ask for
# ---------------------------------------------------------------------------


class EnterPlanArgs(BaseModel):
    """``enter_plan_mode``'s arguments — one required reason, no choices."""

    model_config = TOOL_ARGS_MODEL_CONFIG

    reason: Annotated[str, Field(min_length=1, max_length=PLAN_REASON_MAX_CHARS)] = (
        Field(
            description="why this task needs a reviewed plan before anything changes "
            "(one line; it is the audit record of an unasked switch)"
        )
    )

    @model_validator(mode="after")
    def _strip(self) -> EnterPlanArgs:
        """``min_length=1`` is checked against the un-stripped string, so a whitespace-only
        reason would otherwise reach the audit row and the trace as an empty field — and for
        the one tool of this pair that writes no interrupt row, that reason IS the record of
        why the thread went read-only. Closed the way :class:`AskQuestion` and
        :class:`ExitPlanArgs` close theirs.
        """
        reason = self.reason.strip()
        if not reason:
            raise ValueError("reason must not be blank")
        object.__setattr__(self, "reason", reason)
        return self


class ExitPlanArgs(BaseModel):
    """``exit_plan_mode``'s arguments — the plan itself.

    There is deliberately **no** ``mode`` argument: the model proposing which permission
    mode to be released into is the widening this whole slice exists to prevent, and the
    offer set is computed from the snapshot (:mod:`app.hitl.plans`). A model that wants
    ``acceptEdits`` gets it only if the user picks it.
    """

    model_config = TOOL_ARGS_MODEL_CONFIG

    plan: Annotated[str, Field(min_length=1, max_length=PLAN_TEXT_MAX_CHARS)] = Field(
        description="the full plan, as markdown: what changes, in what order, how it is"
        " verified, and what you deliberately did not touch"
    )

    @model_validator(mode="after")
    def _strip(self) -> ExitPlanArgs:
        """Outer padding off, interior bytes untouched: the plan is a markdown document and
        leading whitespace inside it is meaningful (an indented code block), while a model
        that pads the whole document with newlines produces a card with an empty header.

        A whitespace-only plan is refused **here** rather than left to the prompt model:
        ``min_length=1`` already passed on the un-stripped string, and a row that later fails
        :class:`app.hitl.prompts.PlanPrompt`'s own bound would raise inside the channel —
        after the tool row was claimed, with no clean way to tell the model what it did
        wrong (``ask.py::_strip`` is the same hole, closed the same way).
        """
        plan = self.plan.strip()
        if not plan:
            raise ValueError("plan must not be blank")
        object.__setattr__(self, "plan", plan)
        return self


# ---------------------------------------------------------------------------
# the seam: how a handler reaches the switch
# ---------------------------------------------------------------------------

#: Why a switch did not happen, when the channel is the one who knows. Rendered into
#: model-facing text by :func:`render_plan_decision` — a code for the trace, a sentence for
#: the model, the same split as :attr:`app.tools.base.ToolFailure`.
NoEffectCode = Literal[
    "already_planning",  # enter_plan_mode on a thread already in plan
    "not_planning",  # exit_plan_mode on a thread that is not in plan
    "plan_not_offered",  # allowed_modes has no 'plan'
    "no_mode_to_offer",  # nothing to leave plan *for* (only plan is allowed)
    "mode_unknown",  # the thread's current mode could not be established
    "mode_unenforceable",  # an approved mode this snapshot will not enforce
    "mode_unrecorded",  # an approval whose row names no mode (unreadable prompt)
]


@dataclass(frozen=True)
class PlanDecision:
    """One mode switch, ended, as the tool reads it.

    A seam value, not a wire model: :class:`app.hitl.prompts.PlanPrompt` / ``PlanAnswer``
    are what the row stores, and this is what the handler needs — including the two things
    only the channel knows, the mode actually in force and how long a person took.

    The fields are validated loosely on purpose. This object is also built from an
    **adopted interrupt row** after a restart, and a row that does not fit today's shape
    must degrade into ``noeffect`` (which renders a readable refusal) rather than raise:
    :meth:`app.tools.dispatcher.ToolDispatcher._await_approval` catches only
    :class:`asyncio.CancelledError` and :class:`ToolContractError`, so a bare ``ValueError``
    from here would escape with the tool row still ``running`` and the run row still
    ``awaiting_input``.
    """

    #: ``switched`` — enforced now (an entered mode, or an approved exit);
    #: ``declined`` — the user said no;
    #: ``expired`` — nobody answered inside the wait;
    #: ``noeffect`` — nothing could or should change (see :attr:`code`).
    status: Literal["switched", "declined", "expired", "noeffect"]
    #: The mode the thread was under when the call started.
    from_mode: str = ""
    #: The mode in force after it, set exactly when ``status == "switched"``.
    mode: str | None = None
    #: Set exactly when ``status == "noeffect"``.
    code: NoEffectCode | None = None
    #: Milliseconds a person spent deciding (T8.2/T8.3's refund, from the row's own stamps).
    #: ``0`` for ``enter_plan_mode``, which never waits.
    waited_ms: int = 0

    def __post_init__(self) -> None:
        if self.waited_ms < 0:
            # A negative wait is a clock story, not a decision: clamp rather than raise, so
            # a broken stamp cannot strand a parked call (see the docstring above).
            object.__setattr__(self, "waited_ms", 0)
        if self.mode is not None and not self.mode.strip():
            object.__setattr__(self, "mode", None)
        if self.status == "switched" and self.mode is None:
            # The one contradiction that would be a lie to the model ("you are in X" with no
            # X), so it is demoted rather than trusted.
            object.__setattr__(self, "status", "noeffect")
            object.__setattr__(self, "code", "no_mode_to_offer")


class PlanChannel(Protocol):
    """What the plan tools need in order to change a thread's mode (T8.4).

    Implemented by :class:`app.hitl.plans.PlanModes`, which owns both halves: the run side
    (read the snapshot's offer set, raise or adopt the wait, apply the effect) and the
    answer side (``POST /interrupts/{iid}/resolve``). Contract, identical to
    :class:`app.tools.dispatcher.ApprovalChannel` and
    :class:`app.tools.builtin.ask.QuestionChannel`: runs **inside the run's task**, raises
    :class:`asyncio.CancelledError` when the run is cancelled while parked, and never
    reports ``switched`` for a switch it did not make.
    """

    async def enter(
        self,
        *,
        ctx: ToolContext,
        args: EnterPlanArgs,
    ) -> PlanDecision: ...

    async def request(
        self,
        *,
        ctx: ToolContext,
        tool_call_id: int | None,
        args: ExitPlanArgs,
    ) -> PlanDecision: ...


def plan_channel(ctx: ToolContext) -> PlanChannel | None:
    """The channel this call may switch through, or ``None`` when this build has none.

    The ``ask.question_channel`` split, unchanged: a missing channel is a **deployment**
    fact (``app/main.py`` built an assembler without it) and becomes a readable failure the
    run can route around, while an object missing one of the two methods is our wiring bug
    and raises — a half-wired plan channel would let ``enter`` switch silently while
    ``exit`` could never be answered.
    """
    obj = ctx.plans
    if obj is None:
        return None
    missing = [name for name in ("enter", "request") if not hasattr(obj, name)]
    if missing:
        raise ToolContractError(
            f"ctx.plans is {type(obj).__name__}, which has no "
            f"{', '.join(missing)}() — the assembly passed something that is not a "
            "PlanChannel"
        )
    return obj  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# the answer, as the model reads it
# ---------------------------------------------------------------------------


#: Every string the model can get from these two tools. The three facts that must never be
#: ambiguous, in order of what going wrong would cost:
#:
#: * **which mode is in force** — a model that guesses ``acceptEdits`` and gets
#:   ``default`` will fire ten approval prompts it did not expect and read them as breakage;
#: * **whether it may implement now** — a model that guesses "yes" while the floor still
#:   applies writes nothing and argues with the gate;
#: * **that a switch is not permanent** — the override dies with the process, so a run that
#:   resumes after a restart must not assume plan mode is still holding (see
#:   ``docs/plan.md`` §9 T8.4's lifetime note).
#:
#: The approved text points at the ``permissions`` section instead of restating it: the
#: system prompt now describes the live mode (:meth:`app.agent.context.ContextBuilder.build`),
#: the tools layer may not import ``MODE_NOTES`` to quote it, and a second copy of the mode
#: promise here is one more thing that can disagree with the engine.
def render_plan_decision(action: str, decision: PlanDecision) -> str:
    """One call's outcome, in the two sentences the model needs.

    ``action`` is the tool's own name, passed by the handler: the seam value does not carry
    it, because the channel answers for both tools and a field here would be a second
    authority on who asked.
    """
    if decision.status == "switched":
        mode = decision.mode or "unknown"
        if action == "enter_plan_mode":
            return (
                f"this conversation is now in {mode} mode: writes, commands and fetches are"
                " refused until the user approves a plan. Reason recorded:"
                f" {decision.from_mode or 'previous'} -> {mode}. Plan your work, then call"
                " exit_plan_mode with the full plan to ask the user to let you implement"
                " it. The switch lasts for this conversation in this process — a restart"
                " or config reload returns it to the mode it was created with."
            )
        return (
            f"the user approved the plan and switched this conversation from"
            f" {decision.from_mode or 'plan'} to {mode} mode. The permissions section of"
            " your instructions now describes exactly what that allows — read it before"
            " assuming edits are free. Begin the implementation now, and follow the plan"
            " the user approved."
        )
    if decision.status == "declined":
        return (
            f"the user declined this plan, so the conversation stays in"
            f" {decision.from_mode or 'plan'} mode: writes, commands and fetches remain"
            " refused. Do not start implementing anyway and do not re-ask the same plan."
            " Revise it from whatever they said or ask what should change; if the plan"
            " cannot be made acceptable, say so and stop."
        )
    if decision.status == "expired":
        return (
            f"nobody answered the plan approval within the wait"
            f" ({decision.waited_ms / 1000.0:g}s), so the conversation stays in"
            f" {decision.from_mode or 'plan'} mode and nothing is approved. Do not re-ask"
            " the same plan immediately. Keep planning read-only, or end your turn with"
            " the plan in your reply so the user can approve it when they are back."
        )
    return _NO_EFFECT.get(decision.code or "", _noeffect_default(action, decision))


_NO_EFFECT: Final[dict[str, str]] = {
    "already_planning": (
        "this conversation is already in plan mode, so nothing changed: keep reading and"
        " planning, and call exit_plan_mode when the plan is ready for approval."
    ),
    "not_planning": (
        "this conversation is not in plan mode, so there is no plan to approve and nothing"
        " to switch: the mode your current instructions describe is already in force."
    ),
    "plan_not_offered": (
        "plan mode is not available in this deployment, so the conversation cannot be"
        " narrowed that way: work under the mode your instructions describe, and ask the"
        " user where the design should be reviewed instead."
    ),
    "no_mode_to_offer": (
        "this deployment offers no mode to leave plan for, so approving a plan could not"
        " change anything: the conversation stays in plan mode. Say so in your reply and"
        " hand the plan over as text instead of asking again."
    ),
    # The three states the *channel* can be in rather than the configuration: it could not
    # read the thread, the approved mode stopped being enforceable, or the approval recorded
    # no mode at all. Each says "nothing changed" and names which absence caused it, because
    # the model's next move (retry, report, or ask again with a fresh plan) differs by cause.
    "mode_unknown": (
        "this conversation's current permission mode could not be read, so no switch was"
        " attempted: work under the mode your instructions describe and say in your reply"
        " that the plan step could not be recorded."
    ),
    "mode_unenforceable": (
        "the approved mode is no longer one this deployment can enforce, so nothing changed"
        " and the conversation stays in plan mode. Do not re-ask for the same mode — report"
        " the plan in your reply and let the user decide what to change."
    ),
    "mode_unrecorded": (
        "the plan approval was recorded but names no permission mode, so nothing changed:"
        " the conversation is still in plan mode. Ask again with the current plan if the"
        " user should be able to approve it properly."
    ),
}


def _noeffect_default(action: str, decision: PlanDecision) -> str:
    """The fallback for a code this build does not name.

    A row from a newer build could carry one, and the wrong answer would be either an empty
    tool result (unanswerable) or a confident "switched" (false): this says what is known —
    nothing changed — and names the code so a trace can find the gap.
    """
    suffix = f" (code: {decision.code})" if decision.code else ""
    return (
        f"{action} made no change to this conversation's permission mode{suffix}: the mode"
        f" in force is still {decision.from_mode or 'the one your instructions describe'}."
    )


# ---------------------------------------------------------------------------
# the handlers
# ---------------------------------------------------------------------------


def _args_of(model: type[BaseModel], args: Mapping[str, Any]) -> Any:
    """The dispatcher's validated dict, back as a model (``ask._args_of``'s reasoning:
    re-validation is for typed access, and a disagreement between the two paths is our
    bug, so it raises rather than refuses)."""
    try:
        return model.model_validate(dict(args))
    except ValidationError as exc:
        raise ToolContractError(
            f"a plan tool reached its handler with arguments its own model rejects: "
            f"{exc.error_count()} error(s)"
        ) from exc


async def enter_plan_mode(ctx: ToolContext, args: Mapping[str, Any]) -> ToolResult:
    """Narrow the conversation to plan mode, no approval asked."""
    asked: EnterPlanArgs = _args_of(EnterPlanArgs, args)
    channel = plan_channel(ctx)
    if channel is None:
        return _unrouted("enter_plan_mode")
    decision = await channel.enter(ctx=ctx, args=asked)
    return _result("enter_plan_mode", decision)


async def exit_plan_mode(ctx: ToolContext, args: Mapping[str, Any]) -> ToolResult:
    """Ask the user to approve the plan, and take the mode they chose with it."""
    asked: ExitPlanArgs = _args_of(ExitPlanArgs, args)
    channel = plan_channel(ctx)
    if channel is None:
        return _unrouted("exit_plan_mode")
    decision = await channel.request(ctx=ctx, tool_call_id=ctx.tool_call_id, args=asked)
    return _result("exit_plan_mode", decision)


def _unrouted(name: str) -> ToolResult:
    """No channel wired: refuse in words that keep the run moving.

    Fail closed and say why (``ask_user``'s precedent): inventing an approval would let the
    model implement under a mode nobody granted, which is the one outcome worse than the
    tool being unavailable.
    """
    return ToolResult.error(
        f"{name} cannot be used in this build: no plan-approval channel is wired, so no"
        " permission mode can be changed or approved here. Work under the mode your"
        " instructions already describe, and tell the user what you would have planned"
        " for.",
        code="hitl_unavailable",
    )


def _result(name: str, decision: PlanDecision) -> ToolResult:
    """Render, and bill the wait.

    ``waited_ms`` rides in metadata because the dispatcher's only read of a handler's human
    span is ``ToolResult.metadata["waited_ms"]`` (:func:`app.tools.dispatcher._human_wait_ms`),
    which subtracts it from ``tool_call.duration_ms`` and refunds it to the run's wall clock —
    without it, an approval that took twenty minutes spends the run's entire default
    ``wall_clock_s`` budget on somebody's reading speed.
    """
    text = render_plan_decision(name, decision)
    meta: dict[str, Any] = {
        "waited_ms": decision.waited_ms,
        "plan_status": decision.status,
    }
    if decision.mode is not None:
        meta["permission_mode"] = decision.mode
    if decision.status == "expired":
        return ToolResult.error(
            text,
            # ``timeout`` reused, not invented: this is the same fact the question channel
            # reports, and a new ToolFailure code would churn the wire, api.ts and every
            # card badge for one cause the interrupt row already names precisely.
            code="timeout",
            **meta,
        )
    # The other three endings are all *answers*, so all three are ``ok``: the row completes
    # and the model reads which way it landed. ``declined`` is a person's no (an answer that
    # arrived), and ``noeffect`` is a state ("you were never in plan mode") — stamping
    # either ``failed`` would show a broken tool where nothing broke, and ``code="denied"``
    # would read a configuration posture as a permission refusal. Only a wait that ended
    # with nobody answering is a failure the run has to route around.
    return ToolResult.text(text, **meta)


#: The plan-mode pair. ``ask.py``'s note about where these would land said "here too" —
#: they are a separate module because a mode switch is a different effect from an answer:
#: it outlives the call that asked for it.
PLAN_TOOL_SPECS: Final[tuple[ToolSpec, ...]] = (
    ToolSpec.builtin(
        "enter_plan_mode",
        ENTER_PLAN_DESCRIPTION,
        EnterPlanArgs,
        ToolKind.META,
        handler=enter_plan_mode,
        # Workspace-inert, and that is also what keeps a permission ask off the top of it.
        read_only=True,
        destructive=False,
        # Serial: two mode switches in one batch would be two answers to "what mode am I
        # in", and the second renders a prompt the first already changed.
        concurrency_safe=False,
    ),
    ToolSpec.builtin(
        "exit_plan_mode",
        EXIT_PLAN_DESCRIPTION,
        ExitPlanArgs,
        ToolKind.META,
        handler=exit_plan_mode,
        read_only=True,
        destructive=False,
        concurrency_safe=False,
        # The wait's deadline is the interrupt row's ``timeout_at``, not tools.yaml's 60s.
        self_bounded=True,
    ),
)
