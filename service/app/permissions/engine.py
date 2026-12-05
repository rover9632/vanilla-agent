"""The permission engine: the dispatcher's gate, built per run (T7.3).

:class:`PermissionEngine` structurally implements
:class:`app.tools.dispatcher.ToolGate`. One instance answers one run: it
holds the run's frozen :class:`~app.config.snapshot.ConfigSnapshot` and the
run's resolved permission mode (invariant #6 — a reload between calls
changes neither the rules nor the mode the model was promised).

The rule source is the snapshot and nothing else: no DB table, no runtime
writable store, no per-user override (ADR-015). ``ctx`` was unread through T7.3 —
the decision was a pure function of (snapshot, mode, spec, args), which is what
made "the same rule answers the same call identically for every user" true by
construction. **T7.4 reads it, and only for the grant lookup**: identity enters
the answer through exactly one call site, the value it can change is one bit
(did this thread already approve this pattern), and it can never widen an
allow or lift a deny. Everything else in :meth:`evaluate` stays identity-free,
so the rules themselves are still user-blind; the tests pin both halves (a
deny answers every principal alike, and a grant never crosses a
user/thread/generation boundary).

Failure posture: everything raised here propagates to the dispatcher, which
records the call ``failed``/``gate_error`` — fail closed, never a silent
pass. That includes :class:`app.permissions.modes.ModePolicyError` (a mode
the policy forbids reached the engine: an emergency brake whose three
earlier gates failed, so a WRONG answer is worse than a loud refusal) and
exceptions from ``spec.target_for`` (a tool that cannot name its own target
must not be guessed at — T6.1's rule, inherited through this call).
:class:`app.permissions.grants.SessionGrantStore` cannot contribute a raise at
match time: patterns are compiled at the write, so a stored grant is a pattern
that already parsed.

Grants (T7.4) sit between :meth:`evaluate` and :func:`project`, never inside
``modes.decide`` — the mode layer is config-only and grants are process state.
They downgrade ``ask`` to ``allow`` and nothing else, and the asking rule's
provenance survives the downgrade (``rule`` still carries which line asked — into
the audit column, not into the sentence — and ``grant_scope`` records the
override: two facts, two columns, §6).

Two audiences, one sentence per layer (tests pin both; T8.2 renders them):
the dispatcher copies ``reason`` into the tool result content the MODEL reads
(its deny branch, and the ask branch since T8.2 — where the sentence a refusal
carries is the engine's, plus the answer of record), so this text is written for
whoever the call stopped — it says which mechanism answered ("plan floor",
"bypass mode", the attribute default, a configuration rule) and quotes the rule's
``pattern`` and ``note``, because "why was this stopped" deserves the rule's own
words. What it never carries is the configuration's **identity** (§13-D6, T7.6):
no ``config/permissions.yaml``, no ``file:line``, no ``source#index``. A reader of
a refusal has no use for a line number in a file they cannot edit, and every
registered user is a reader of their own refusals — while the pointer itself still
travels the other way, through :func:`project` into ``tool_call.rule_source``,
which no endpoint serves. Hiding behind "something denied it" is not allowed
either: the mechanism is named, just not its address.

Since T8.2 the same discipline reaches the **approval card**: :meth:`decide` projects
an ask into :class:`app.tools.dispatcher.PermissionAsk`, which the HITL channel renders
into :class:`app.hitl.prompts.PermissionPrompt` and writes into
``interrupt.prompt_json`` and the ``interrupt.raised`` event — i.e. into ``event_log``,
forever. ``PermissionRuleRef.label`` cannot reach it (the seam has no such field), and
neither can the configuration's file name.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Final, Literal

from app.config.schema import PermissionEffect, PermissionMode
from app.config.snapshot import ConfigSnapshot
from app.permissions import modes
from app.permissions.grants import (
    SessionGrant,
    SessionGrantStore,
    covers,
    grantable_pattern,
)
from app.permissions.types import (
    PermissionResult,
    PermissionRuleRef,
    RuleEvaluation,
    RuleMatch,
)
from app.tools.dispatcher import GateDecision, PermissionAsk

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


def project(
    result: PermissionResult, *, ask: PermissionAsk | None = None
) -> GateDecision:
    """Narrow a :class:`PermissionResult` to what the dispatcher persists.

    ``grant_scope`` is ``"session"`` for the one shape that means it: an ask a
    live grant answered (:attr:`PermissionResult.granted`). ``"once"`` is not
    projected because a one-shot approval is not a gate decision — the caller
    that grants it (T8.2's resolve) simply lets the call through, and a gate
    that reports ``once`` would be claiming knowledge of a decision it did not
    make. **T8.2 changed that sentence's second half, not its first**: an
    approved ``once`` now reaches the row through the dispatcher's own evidence
    write (:attr:`app.tools.dispatcher.Approval.scope`), never through here, so
    ``project`` still claims no knowledge of an answer it did not give.

    ``ask`` is the render-ready question, supplied by :meth:`PermissionEngine.
    decide` (the only caller that knows the tool's name and kind) and never
    derived from the projection — and :class:`app.tools.dispatcher.GateDecision`
    refuses the pairing ``effect="ask"`` with ``ask=None``, so a call that stopped
    somewhere without a question to show is a construction error rather than a
    dialog that renders an empty card.
    """
    return GateDecision(
        effect=_GATE_EFFECTS[result.decision],
        reason=result.reason,
        rule_source=result.rule.label if result.rule is not None else None,
        grant_scope="session" if result.granted else None,
        ask=ask,
    )


def _winning_match(result_layer: str, evaluation: RuleEvaluation) -> RuleMatch | None:
    """The match the reporting ref points at (rule layer only)."""
    if result_layer != "rule" or evaluation.winner is None:
        return None
    return next(m for m in evaluation.matches if m.effect is evaluation.winner)


def _grant_reason(
    *, grant: SessionGrant, match: RuleMatch | None, kind: str, mode: PermissionMode
) -> str:
    """The grant layer's own sentence (module docstring: one shape per layer).

    Both shapes name the remembered pattern first, because the question asked of
    a ``permission_effect='allow'`` row beside an ask-shaped rule is "who let
    this through" — the answer is the approval, and what it answered comes
    second. The rule's own location is again left out (§13-D6): the grant's
    pattern is the thing worth naming, and the asking rule's *pattern* is only
    quoted when it is wider than what was remembered (otherwise the sentence
    would say the same string twice).
    """
    if match is not None:
        scope = (
            f" (the rule covers {match.pattern!r})"
            if match.pattern != grant.pattern
            else ""
        )
        return f"session grant {grant.pattern!r} answers this call's ask{scope}"
    return (
        f"session grant {grant.pattern!r} covers this {kind} call in {mode.value} mode"
    )


def _reason(
    *,
    outcome: modes.ModeOutcome,
    match: RuleMatch | None,
    tool_name: str,
    kind: str,
    mode: PermissionMode,
    read_only: bool = False,
) -> str:
    """One honest sentence per answering layer (module docstring: grammar).

    A rule-layer sentence names the **rule** — its pattern and its ``note`` — and
    never its **location**: this text is written to be read by the person the
    call stopped (and by the model, which needs to know a refusal is policy
    rather than breakage), while ``file:line`` is a pointer for whoever edits the
    config. Splitting the audiences is §13-D6; the pointer itself still travels,
    via ``PermissionResult.rule`` → ``GateDecision.rule_source`` → the
    ``tool_call`` column no endpoint serves.
    """
    if outcome.layer == "rule" and match is not None:
        note = f"; note: {match.note}" if match.note else ""
        if match.effect is PermissionEffect.DENY:
            return (
                f"a configuration rule denies this call "
                f"(pattern {match.pattern!r}{note})"
            )
        if match.effect is PermissionEffect.ASK:
            return (
                f"a configuration rule requires approval "
                f"(pattern {match.pattern!r}{note})"
            )
        return f"allowed by a configuration rule (pattern {match.pattern!r})"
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
        if read_only:
            # Keyed on the attribute, not on ``kind == "read"``, because that pairing is
            # not universal: T8.3's ``ask_user`` is ``interactive`` *and* read_only (asking
            # nobody and nothing may approve), and the sentence below would have called it a
            # pre-approved file edit. The branch order here must be the same order
            # ``modes._attribute_default`` tests in, or this text describes a decision the
            # composition did not make.
            return f"read-only tool is allowed by default in {mode.value} mode"
        if mode is PermissionMode.PLAN:
            return f"{tool_name} (kind {kind}) is planning-safe in plan mode"
        return "workspace file edits are pre-approved in acceptEdits mode"
    if outcome.effect is PermissionEffect.DENY:
        return f"denied by {mode.value} defaults for kind {kind}"
    return f"{tool_name} (kind {kind}) requires approval in {mode.value} mode"


class PermissionEngine:
    """One run's permission gate (see module docstring for the contract).

    ``grants`` is the process-wide :class:`~app.permissions.grants.SessionGrantStore`
    (T7.4), injected rather than constructed here because its lifetime is the
    process's and this object's is the run's. ``None`` — the unit-test default
    and a legitimate deployment posture — means no call is ever remembered, so
    every ask offers ``once`` and nothing else.
    """

    def __init__(
        self,
        *,
        snapshot: ConfigSnapshot,
        mode: PermissionMode,
        grants: SessionGrantStore | None = None,
    ) -> None:
        self._snapshot = snapshot
        self._mode = mode
        self._grants = grants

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
        """The full decision for one call.

        ``ctx`` reaches this method's output through one expression — the grant
        lookup in :meth:`_grant_hit` — and never through ``modes.decide``, which
        still sees only (snapshot, mode, spec, args). That is the boundary T7.3's
        isolation acceptance rests on: the *rules* are user-blind, and identity
        can only ever select a previously-given approval of the same thread.
        """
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
        decision = outcome.effect
        reason = _reason(
            outcome=outcome,
            match=match,
            tool_name=spec.name,
            kind=spec.kind.value,
            mode=self._mode,
            read_only=spec.read_only,
        )
        suggested_grant: Literal["once", "session"] | None = None
        grant_pattern: str | None = None

        if decision is PermissionEffect.ASK:
            # The one identity-dependent step in this method, and it can only
            # ever turn an ask into an allow: a deny (rule or plan floor) never
            # reaches this branch, so no approval can override it (module
            # docstring; ``PermissionResult.__post_init__`` pins the same).
            hit = self._grant_hit(ctx, spec.name, target)
            if hit is not None:
                decision = PermissionEffect.ALLOW
                grant_pattern = hit.pattern
                reason = _grant_reason(
                    grant=hit, match=match, kind=spec.kind.value, mode=self._mode
                )
            else:
                scope = self._scope(spec.name, target, match)
                if scope is None:
                    suggested_grant = "once"
                else:
                    suggested_grant = "session"
                    grant_pattern = scope

        return PermissionResult(
            decision=decision,
            rule=rule,
            mode=self._mode,
            reason=reason,
            suggested_grant=suggested_grant,
            grant_pattern=grant_pattern,
            target=target,
        )

    def _grant_hit(
        self, ctx: ToolContext, tool_name: str, target: str | None
    ) -> SessionGrant | None:
        """A live grant of THIS user's THIS thread, under THIS snapshot.

        All four parts of the key are load-bearing: drop the thread and one
        approval blesses every conversation, drop the generation and a
        ``SIGHUP`` that tightened a rule would leave the loosened approval
        standing (invariant #6 says a run keeps its birth snapshot, so the
        generation it carries is the only honest comparison).
        """
        if self._grants is None:
            return None
        return self._grants.match(
            user_id=str(ctx.principal.user_id),
            thread_id=ctx.thread_id,
            tool_name=tool_name,
            target=target,
            generation=self._snapshot.version,
        )

    def _scope(
        self, tool_name: str, target: str | None, match: RuleMatch | None
    ) -> str | None:
        """The pattern a session approval of this ask would be remembered as.

        A rule that asked offers **its own pattern** — the scope the operator
        wrote and the scope the card quotes, so "approve and remember" means
        what the user read (a bare ``ask bash`` rule therefore offers the whole
        tool, which is that rule's own reach; T8.2's copy has to say so). It is
        offered only when it actually *covers* this call: an ask rule fires on
        any one candidate of a chained command, and a scope that cannot answer
        the next identical call would earn the user a second prompt for the
        same string. An ask with no rule behind it (a mode default) falls back
        to the exact call, and to ``None`` when no narrow spelling exists —
        which the engine reads as "offer ``once``", because the alternative
        would be blessing the whole tool.
        """
        if self._grants is None:
            return None
        if match is not None and covers(
            match.pattern, tool_name=tool_name, target=target
        ):
            return match.pattern
        return grantable_pattern(tool_name, target)

    async def decide(
        self,
        ctx: ToolContext,
        spec: ToolSpec,
        args: Mapping[str, object],
    ) -> GateDecision:
        """The :class:`~app.tools.dispatcher.ToolGate` method.

        Still pure computation behind an async shell — T8.2's wait is deliberately
        **not** here. The gate answers *"this call needs an approval"*, and the layer
        that owns the call's ``tool_call`` row is the one that parks it in ``pending``,
        closes it on a refusal, and bills the waiting somewhere
        (:meth:`app.tools.dispatcher.ToolDispatcher._await_approval`). Giving this class
        a database, an event bus and a run-status transition would buy nothing it has
        not already said: the question, in the words §13-D6 lets a user read, travels
        out through :attr:`GateDecision.ask`.

        The prompt is built here rather than in :meth:`evaluate` because the tool's name
        and kind are the caller's inputs, not snapshot data, and it is built from
        :attr:`PermissionResult.target` rather than a second ``spec.target_for(args)``
        call — the card must quote the string the rule actually matched, and re-deriving
        a permission principal is a second answer to one question.
        """
        result = self.evaluate(ctx, spec, args)
        ask = (
            PermissionAsk(
                tool=spec.name,
                kind=spec.kind.value,
                target=result.target,
                mode=self._mode.value,
                reason=result.reason,
                grant_pattern=result.grant_pattern,
                suggested_grant=result.suggested_grant,
            )
            if result.decision is PermissionEffect.ASK
            else None
        )
        return project(result, ask=ask)
