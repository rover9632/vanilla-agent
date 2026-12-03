"""The permission engine: the dispatcher's gate, built per run (T7.3).

:class:`PermissionEngine` structurally implements
:class:`app.tools.dispatcher.ToolGate`. One instance answers one run: it
holds the run's frozen :class:`~app.config.snapshot.ConfigSnapshot` and the
run's resolved permission mode (invariant #6 — a reload between calls
changes neither the rules nor the mode the model was promised).

The rule source is the snapshot and nothing else: no DB table, no runtime
writable store, no per-user override (ADR-015). ``ctx`` is accepted — the
protocol demands it — but **never read**: the decision is a pure function of
(snapshot, mode, spec, args), which is what makes "the same rule answers the
same call identically for every user" (T7.3's isolation acceptance) true by
construction rather than by test. The tests still exercise it with distinct
principals, because a construction argument deserves a witnessed counter-
argument.

Failure posture: everything raised here propagates to the dispatcher, which
records the call ``failed``/``gate_error`` — fail closed, never a silent
pass. That includes :class:`app.permissions.modes.ModePolicyError` (a mode
the policy forbids reached the engine: an emergency brake whose three
earlier gates failed, so a WRONG answer is worse than a loud refusal) and
exceptions from ``spec.target_for`` (a tool that cannot name its own target
must not be guessed at — T6.1's rule, inherited through this call).

The seam left for T7.4: a session-grant hit downgrades ``ask`` to ``allow``;
that lookup belongs between :meth:`PermissionEngine.evaluate` and
:func:`project` (the grant scope then fills ``GateDecision.grant_scope`` and
``PermissionResult.suggested_grant``), not inside ``modes.decide`` — the mode
layer is config-only, and grants are process state.

Reason grammar (one shape per answering layer; tests pin it, T8.2 renders
it): the rule layer quotes the authored pattern and note because an
operator-approved card should show WHICH line fired; the mode layers say
which mechanism answered ("plan floor", "bypass mode", the attribute
default) — never hiding behind "a rule denied it" when no rule did.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Final, Literal

from app.config.schema import PermissionEffect, PermissionMode
from app.config.snapshot import ConfigSnapshot
from app.permissions import modes
from app.permissions.types import (
    PermissionResult,
    PermissionRuleRef,
    RuleEvaluation,
    RuleMatch,
)
from app.tools.dispatcher import GateDecision

if TYPE_CHECKING:
    from app.tools.base import ToolContext, ToolSpec

__all__ = ["PermissionEngine", "project"]

#: The one place the two effect vocabularies meet: ``GateDecision.effect``
#: is the dispatcher's persisted shape (§6), ``PermissionEffect`` is the
#: config's. Same three strings, asserted equal by a guard test rather than
#: merged into one import (the seam owner fixes its own wire type).
_GATE_EFFECTS: Final[dict[PermissionEffect, Literal["allow", "ask", "deny"]]] = {
    PermissionEffect.ALLOW: "allow",
    PermissionEffect.ASK: "ask",
    PermissionEffect.DENY: "deny",
}


def project(result: PermissionResult) -> GateDecision:
    """Narrow a :class:`PermissionResult` to what the dispatcher persists.

    ``grant_scope`` stays ``None`` until T7.4's grant store can answer
    ``"session"``; the richer fields (mode, rule ref, suggested_*) remain on
    the result for T8.2's interrupt prompt — this projection is the seam,
    not a lossy round-trip.
    """
    return GateDecision(
        effect=_GATE_EFFECTS[result.decision],
        reason=result.reason,
        rule_source=result.rule.label if result.rule is not None else None,
        grant_scope=None,
    )


def _winning_match(result_layer: str, evaluation: RuleEvaluation) -> RuleMatch | None:
    """The match the reporting ref points at (rule layer only)."""
    if result_layer != "rule" or evaluation.winner is None:
        return None
    return next(m for m in evaluation.matches if m.effect is evaluation.winner)


def _reason(
    *,
    outcome: modes.ModeOutcome,
    match: RuleMatch | None,
    tool_name: str,
    kind: str,
    mode: PermissionMode,
) -> str:
    """One honest sentence per answering layer (module docstring: grammar)."""
    if outcome.layer == "rule" and match is not None:
        label = match.ref.label
        if match.effect is PermissionEffect.DENY:
            note = f"; note: {match.note}" if match.note else ""
            return f"rule {label} denies this call (pattern {match.pattern!r}{note})"
        if match.effect is PermissionEffect.ASK:
            note = f"; note: {match.note}" if match.note else ""
            return f"rule {label} requires approval (pattern {match.pattern!r}{note})"
        return f"allowed by rule {label}"
    if outcome.layer == "plan-floor":
        return (
            f"plan mode refuses {kind} tools; the plan floor outranks allow "
            "rules — switch the thread's mode (or exit plan) to proceed"
        )
    if outcome.layer == "bypass":
        return "allowed by bypass mode"
    # attribute-default layer — order mirrors modes._attribute_default's own
    # tests: read_only answers in EVERY mode first (a plan-mode read is a
    # read, not a "planning-safe kind"), then the two mode-specific passes.
    if outcome.effect is PermissionEffect.ALLOW:
        if kind == "read":
            return f"read-only tool is allowed by default in {mode.value} mode"
        if mode is PermissionMode.PLAN:
            return f"{tool_name} (kind {kind}) is planning-safe in plan mode"
        return "workspace file edits are pre-approved in acceptEdits mode"
    if outcome.effect is PermissionEffect.DENY:
        return f"denied by {mode.value} defaults for kind {kind}"
    return f"{tool_name} (kind {kind}) requires approval in {mode.value} mode"


class PermissionEngine:
    """One run's permission gate (see module docstring for the contract)."""

    def __init__(self, *, snapshot: ConfigSnapshot, mode: PermissionMode) -> None:
        self._snapshot = snapshot
        self._mode = mode

    @property
    def mode(self) -> PermissionMode:
        """The run's mode — T8.2's interrupt prompt renders it beside the
        decision, and the assembly keeps one source for both objects."""
        return self._mode

    def evaluate(
        self,
        ctx: ToolContext,
        spec: ToolSpec,
        args: Mapping[str, object],
    ) -> PermissionResult:
        """The full decision for one call. ``ctx`` is protocol furniture —
        deliberately unread (isolation by construction, module docstring)."""
        del ctx  # every input below comes from (snapshot, mode, spec, args)
        target = spec.target_for(args)
        outcome = modes.decide(
            mode=self._mode,
            policy=self._snapshot.permissions.policy,
            rules=self._snapshot.permissions.rules,
            origins=self._snapshot.rule_origins,
            presets=self._snapshot.permissions.mode_presets,
            presets_source=self._snapshot.source_for("permissions.yaml"),
            tool_name=spec.name,
            kind=spec.kind.value,
            read_only=spec.read_only,
            destructive=spec.destructive,
            target=target,
        )
        match = _winning_match(outcome.layer, outcome.evaluation)
        rule: PermissionRuleRef | None = outcome.ref
        return PermissionResult(
            decision=outcome.effect,
            rule=rule,
            mode=self._mode,
            reason=_reason(
                outcome=outcome,
                match=match,
                tool_name=spec.name,
                kind=spec.kind.value,
                mode=self._mode,
            ),
            suggested_grant=None,  # T7.4
            suggested_rule_yaml=None,  # T7.5
        )

    async def decide(
        self,
        ctx: ToolContext,
        spec: ToolSpec,
        args: Mapping[str, object],
    ) -> GateDecision:
        """The :class:`~app.tools.dispatcher.ToolGate` method.

        Sync work behind an async shell: the whole decision is pure
        computation over the snapshot, so the ``await`` exists only because
        T8.2's real gate will park on a Future here (the interrupt wait).
        Keeping the split now means M8 changes the body, not the seam.
        """
        return project(self.evaluate(ctx, spec, args))
