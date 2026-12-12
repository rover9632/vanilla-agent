"""Mode presets and default-decision synthesis (docs/plan.md T7.2, ADR-009).

When the rule layer stays silent (:class:`RuleEvaluation.winner` is ``None``),
the **mode** answers the call. This module is that answer, composed from four
inputs the snapshot already carries: the mode, ``policy.disallow_bypass``, the
operator rules + this mode's ``mode_presets`` overrides, and the tool's own
attribute triple (``kind``/``read_only``/``destructive``).

The behavior contract is ``app.agent.context.MODE_NOTES`` — text already
shipped to the model in the system prompt. The composition below makes every
sentence of it true:

* ``default`` — side effects pause for approval: read-only → allow, else ask.
* ``plan`` — read, search, and reason only: the three side-effect kinds
  (``write``/``exec``/``network``) are denied by a FLOOR that no allow rule
  can lift ("强制 deny"); reads compose normally.
* ``acceptEdits`` — workspace file edits pre-approved (``kind=write`` and not
  ``destructive``); commands, network, and anything destructive still ask.
* ``bypass`` — allow without asking, EXCEPT operator ``deny`` rules, which
  stay hard in every mode ("递归删除永不执行" is an operator *never*, not a
  user convenience); ``ask`` rules downgrade to allow.

Layering, in decision order (:func:`decide` implements exactly this):

1. policy refusal — ``bypass`` requested while ``disallow_bypass`` raises
   :class:`ModePolicyError`. Upstream gates (``ConfigSnapshot.validate``,
   ``allowed_modes`` membership in ``context._resolve_mode``) should make a
   valid snapshot unable to ask; this is the engine's own third gate, because
   "the policy says no" must be true wherever the question is asked.
2. rules — operator rules and ``mode_presets[mode]`` are ONE flat union
   (operator first, so ties of equal effect report the operator rule) resolved
   by T7.1's deny > ask > allow. A deny winner answers here, in every mode.
3. plan floor — plan mode + a side-effect kind denies unconditionally, over
   allow/ask rules alike. Keyed on KIND, not on ``read_only``: the floor is
   "写类工具强制 deny" (write files, run commands, fetch — MODE_NOTES' own
   list), and a read_only-keyed floor would also weld ``exit_plan_mode``
   (meta, not read-only) shut from inside the mode it exists to leave.
4. bypass downgrade — ask rules and silence both become allow here; an allow
   *rule* still reports as ``layer="rule"`` so the reviewed provenance
   survives the mode.
5. attribute default — the per-mode table above.

Two deliberate readings, pinned by tests so nobody "fixes" them later:

* Stricter than the prompt: plan denies ``bash(ls)`` too — the floor reads the
  kind, not the command (MODE_NOTES says "commands *with side effects*"; a
  matcher cannot know, and erring strict inside a mode the USER chose is the
  safe direction).
* Looser than the prompt: an operator ``ask write_file`` rule beats
  acceptEdits' pre-approval — the promise describes the no-rule default, and
  an explicit rule is a more recent operator opinion than a mode name.

Like :mod:`app.permissions.rules`, this module does not import ``app.tools``:
``kind`` arrives as a string from the T7.3 engine's spec adapter, and the
kind vocabulary is restated here with a guard test pinning it to
``ToolKind``'s values. Contradictory or unknown primitives RAISE rather than
improvise — a permission decision built on an incoherent tool description is
worse than no decision (same posture as :func:`app.permissions.types.evaluate_rules`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal

from app.config.merge import Origin
from app.config.schema import (
    PermissionEffect,
    PermissionMode,
    PermissionRule,
    PermissionsPolicy,
)
from app.permissions.types import (
    PermissionRuleRef,
    RuleEvaluation,
    evaluate_rules,
)

__all__ = [
    "TOOL_KIND_VOCABULARY",
    "DecisionLayer",
    "ModeOutcome",
    "ModePolicyError",
    "decide",
    "preset_source_label",
]

#: The ``ToolKind`` value set, restated (this module may not import
#: ``app.tools``; ``tests/unit/test_permissions_modes.py`` pins the equality,
#: the same guard pattern as rules.py's ``MCP_TOOL_PREFIX``).
TOOL_KIND_VOCABULARY: Final[frozenset[str]] = frozenset(
    {"read", "write", "exec", "network", "interactive", "agent", "meta"}
)

#: The kinds the plan floor denies unconditionally — MODE_NOTES' own list:
#: "Do not write files, run commands with side effects, or fetch."
_PLAN_FLOOR_KINDS: Final[frozenset[str]] = frozenset({"write", "exec", "network"})

#: Plan-mode kinds that never touch the workspace, so the planning run may
#: still use them (``todo_write``, ``ask_user``; ``enter/exit_plan_mode`` is
#: the deadlock this exemption exists for, and T8.4 is what made it real: both
#: plan tools are ``kind=meta``, so a run born in ``plan`` can ask to leave it,
#: and a run that left it can ask to come back). Re-checked as T8.4 landed — the
#: list did not need to grow, and both tools are additionally ``read_only``, which
#: the attribute table answers first.
#:
#: ``agent`` is NOT in it, and as of T10.2 that is an enforced answer rather than a
#: placeholder: ``task`` exists, so a plan-mode run really can try to delegate, and the answer is
#: deny. The reason is not "a subagent might write" — its surface is narrowed inside its
#: parent's, and a child born into a switched-``plan`` thread inherits that switch, because the
#: mode store is keyed by thread (see ``app/permissions/thread_modes.py``), so delegation cannot
#: be a side door around the floor. The reason is that **planning is the one activity a
#: delegation cannot substitute for**: a plan the agent did not reason through is not a plan the
#: user is approving. T10.3 still owns the two questions this list cannot answer — whether a
#: sub-run's *declared* mode should be overridden by its parent's switched mode
#: (``app.subagents.index.resolve_agent`` leaves that door open on purpose), and where a child's
#: own ``ask`` belongs once it can surface one (today it has no channel, so its side-effect call
#: is a terminal refusal rather than a wait nobody was shown).
_PLAN_OK_KINDS: Final[frozenset[str]] = frozenset({"meta", "interactive"})

#: Which of the composition steps answered. ``rule`` is the only layer that
#: carries a :class:`PermissionRuleRef`; the others are mode facts.
DecisionLayer = Literal["rule", "plan-floor", "bypass", "attribute-default"]


class ModePolicyError(ValueError):
    """A mode the snapshot's own policy forbids reached the engine.

    Carries the mode so callers (T7.3's gate, which fails closed on engine
    errors) can say WHICH policy line answered without re-deriving it.
    """

    def __init__(self, mode: PermissionMode) -> None:
        self.mode = mode
        super().__init__(
            f"permission mode {mode.value!r} is refused by "
            "permissions.yaml policy.disallow_bypass"
        )


def preset_source_label(base_source: str, mode: PermissionMode) -> str:
    """The provenance label for ``mode_presets[<mode>]`` rules.

    ``ConfigSnapshot.rule_origins`` aligns with ``permissions.rules`` only —
    preset rules are stamped here instead, with a source string that can
    never collide with an operator rule's ``"config/permissions.yaml"``
    (the ``:mode_presets[...]`` suffix keeps the two namespaces apart in
    audit labels). The format is a tested constant.
    """
    return f"{base_source}:mode_presets[{mode.value}]"


@dataclass(frozen=True)
class ModeOutcome:
    """One call's composed answer: effect + which layer produced it + why.

    ``evaluation`` rides along in full — the floor and the bypass downgrade
    must not evaporate rule provenance: T7.3's reason text says "plan mode
    refused this write" AND can name the allow rule that tried. The
    ``ref is not None iff layer == "rule"`` invariant is enforced because a
    ref without its layer (or a layer claiming a ref it lacks) would let the
    audit trail point at a rule that did not decide.
    """

    effect: PermissionEffect
    layer: DecisionLayer
    ref: PermissionRuleRef | None
    evaluation: RuleEvaluation

    def __post_init__(self) -> None:
        if (self.ref is not None) != (self.layer == "rule"):
            raise ValueError(
                f"layer {self.layer!r} and ref {self.ref!r} disagree: only the "
                "'rule' layer carries a rule reference"
            )


def decide(
    *,
    mode: PermissionMode,
    policy: PermissionsPolicy,
    rules: Sequence[PermissionRule],
    origins: Sequence[Origin],
    presets: Mapping[PermissionMode, Sequence[PermissionRule]],
    presets_source: str,
    tool_name: str,
    kind: str,
    read_only: bool,
    destructive: bool,
    target: str | None,
) -> ModeOutcome:
    """Compose the decision for one call (module docstring = the spec).

    ``rules``/``origins`` are the snapshot's aligned pair; ``presets`` is
    ``PermissionsConfig.mode_presets`` and ``presets_source`` the display
    path of the document that authored them (for preset refs). The tool
    facts (``kind``/``read_only``/``destructive``) come from the spec —
    primitives, not the spec itself, so this module stays tool-layer-free.
    """
    if kind not in TOOL_KIND_VOCABULARY:
        raise ValueError(f"unknown tool kind {kind!r} for tool {tool_name!r}")
    if read_only and destructive:
        raise ValueError(
            f"tool {tool_name!r} claims read_only AND destructive — "
            "ToolSpec forbids that pair; refusing to decide on it"
        )
    if mode is PermissionMode.BYPASS and policy.disallow_bypass:
        raise ModePolicyError(mode)

    preset_rules = presets.get(mode, ())
    preset_origins = [
        Origin(source=preset_source_label(presets_source, mode), index=index)
        for index in range(len(preset_rules))
    ]
    evaluation = evaluate_rules(
        [*rules, *preset_rules],
        [*origins, *preset_origins],
        tool_name,
        target,
    )

    # 2. a deny winner answers in EVERY mode — operator deny is the hard no.
    if evaluation.winner is PermissionEffect.DENY:
        return ModeOutcome(
            effect=PermissionEffect.DENY,
            layer="rule",
            ref=evaluation.winner_ref,
            evaluation=evaluation,
        )

    # 3. plan floor: side-effect kinds deny unconditionally, over allow/ask.
    if mode is PermissionMode.PLAN and kind in _PLAN_FLOOR_KINDS:
        return ModeOutcome(
            effect=PermissionEffect.DENY,
            layer="plan-floor",
            ref=None,
            evaluation=evaluation,
        )

    # 4. bypass: allow-without-asking, but a reviewed allow rule keeps its
    # provenance (layer="rule") instead of being laundered into the mode.
    if mode is PermissionMode.BYPASS:
        if evaluation.winner is PermissionEffect.ALLOW:
            return ModeOutcome(
                effect=PermissionEffect.ALLOW,
                layer="rule",
                ref=evaluation.winner_ref,
                evaluation=evaluation,
            )
        return ModeOutcome(
            effect=PermissionEffect.ALLOW,
            layer="bypass",
            ref=None,
            evaluation=evaluation,
        )

    # 5. a non-deny rule winner answers (ask/allow), including in plan mode
    # for the kinds the floor did not take.
    if evaluation.winner is not None:
        return ModeOutcome(
            effect=evaluation.winner,
            layer="rule",
            ref=evaluation.winner_ref,
            evaluation=evaluation,
        )

    # 6. attribute default — the mode's no-rule posture.
    return ModeOutcome(
        effect=_attribute_default(mode, kind, read_only, destructive),
        layer="attribute-default",
        ref=None,
        evaluation=evaluation,
    )


def _attribute_default(
    mode: PermissionMode,
    kind: str,
    read_only: bool,
    destructive: bool,
) -> PermissionEffect:
    if read_only:
        return PermissionEffect.ALLOW
    if mode is PermissionMode.ACCEPT_EDITS and kind == "write" and not destructive:
        # "Workspace file edits are pre-approved" — and after T7.2's
        # re-attribution, an edit IS `kind=write` without `destructive`;
        # delete/move stay out and keep asking.
        return PermissionEffect.ALLOW
    if mode is PermissionMode.PLAN:
        # Only non-floor kinds reach here (read is read_only; the floor took
        # write/exec/network): meta/interactive are workspace-inert, and agent is
        # not delegated from a plan (_PLAN_OK_KINDS's reason, enforced as of T10.2).
        return (
            PermissionEffect.ALLOW if kind in _PLAN_OK_KINDS else PermissionEffect.DENY
        )
    # default (and acceptEdits' residue: exec/network/destructive-write):
    # "Side effects ... may pause for the user's approval."
    return PermissionEffect.ASK
