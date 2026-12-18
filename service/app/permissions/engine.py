"""The permission engine: the dispatcher's gate, built per run (T7.3).

:class:`PermissionEngine` structurally implements
:class:`app.tools.dispatcher.ToolGate`. One instance answers one run: it
holds the run's frozen :class:`~app.config.snapshot.ConfigSnapshot` and the
run's resolved permission mode (invariant #6 — a reload between calls
changes neither the rules nor the mode the model was promised).

The rule source is the snapshot and nothing else: no DB table, no runtime
writable store, no per-user override (ADR-015). **T15.2 extends "nothing
else" with a DERIVED rule set, still snapshot-only**: the http_fetch roster
projects into the rule layer (:func:`app.config.schema.http_fetch_scope_rules`,
ADR-017) — allowlisted hosts gain an ALLOW rule (card-exempt), denied hosts a
DENY rule (refused in every mode, over an operator's own allow). The derived
rules are consumed here and nowhere else: the operator rule list that prompts
and CLIs render (§13-D6) never gains a synthesized line.
``ctx`` was unread through T7.3 —
the decision was a pure function of (snapshot, mode, spec, args), which is what
made "the same rule answers the same call identically for every user" true by
construction. **T7.4 reads it, and only for the grant lookup**: identity enters
the answer through exactly one call site, the value it can change is one bit
(did this thread already approve this pattern), and it can never widen an
allow or lift a deny. Everything else in :meth:`evaluate` stays identity-free,
so the rules themselves are still user-blind; the tests pin both halves (a
deny answers every principal alike, and a grant never crosses a
user/thread/generation boundary).

**T8.4 adds a second identity read, and it is a different kind of one.** A thread's
*mode* can now be switched at runtime — by a ``plan_approval`` interrupt the user answered
(:mod:`app.hitl.plans`) — so the mode this gate composes with comes from
:func:`app.permissions.thread_modes.resolve_thread_mode` instead of from ``self._mode``
alone. What stayed true: the **rules** are still snapshot-only (``modes.decide`` receives a
mode and nothing else, so T7.3's isolation acceptance survives — it moved one line up, to
"which mode is an input"), the override can never lift an operator ``deny`` (rule layer
outranks every mode, ``modes.py:208``), and it can never reach ``bypass`` (the clamp refuses
overrides naming it, §13-D6). What changed, and must be said plainly: identity can now move
the whole composition, not one bit — a thread approved into ``plan`` is refused writes it
would otherwise be *asked* about, and a thread approved out of ``plan`` is asked about writes
the floor used to refuse. That is the feature; it is also why the same resolved value must
reach the system prompt (:mod:`app.agent.context`), or the model reads one promise while
being enforced under another.

Failure posture: everything raised here propagates to the dispatcher, which
records the call ``failed``/``gate_error`` — fail closed, never a silent
pass. That includes :class:`app.permissions.modes.ModePolicyError` (a mode
the policy forbids reached the engine: an emergency brake whose three
earlier gates failed, so a WRONG answer is worse than a loud refusal) and
exceptions from ``spec.target_for`` (a tool that cannot name its own target
must not be guessed at — T6.1's rule, inherited through this call).
:class:`app.permissions.grants.SessionGrantStore` cannot contribute a raise at
match time: patterns are compiled at the write, so a stored grant is a pattern
that already parsed. :class:`~app.permissions.thread_modes.ThreadModeStore` cannot
either: an unenforceable override is clamped to the run's birth mode, not raised,
because one of its readers is the prompt builder on a live path.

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

from app.config.merge import Origin
from app.config.schema import (
    PermissionEffect,
    PermissionMode,
    PermissionRule,
    http_fetch_scope_rules,
)
from app.config.snapshot import ConfigSnapshot
from app.permissions import modes
from app.permissions.grants import (
    SessionGrant,
    SessionGrantStore,
    covers,
    grantable_pattern,
)
from app.permissions.thread_modes import (
    ThreadModeStore,
    resolve_thread_mode,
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

    ``thread_modes`` is the same argument for T8.4's mode override: one instance for the
    whole process (the resolve endpoint writes it, every live run reads it), and ``None``
    means the run cannot be switched at all — which is what a build without the plan
    channel is, so the birth mode answers and nothing here pretends otherwise.
    """

    def __init__(
        self,
        *,
        snapshot: ConfigSnapshot,
        mode: PermissionMode,
        grants: SessionGrantStore | None = None,
        thread_modes: ThreadModeStore | None = None,
    ) -> None:
        self._snapshot = snapshot
        self._mode = mode
        self._grants = grants
        self._thread_modes = thread_modes
        # ADR-017 (T15.2): the fetch gate's projection into the rule layer —
        # allowlisted hosts pass card-exempt, denied hosts refuse in every mode.
        # Derived from the snapshot (config→config), identity-free like every
        # other rule input; built once per run because the snapshot is frozen.
        # The rules are stamped with ``tools.yaml`` provenance the way
        # ``modes.preset_source_label`` stamps presets: an audit label, never a
        # published rule line (§13-D6's audience split stays intact — the
        # operator list is what prompts and CLIs render).
        self._fetch_rules: tuple[PermissionRule, ...]
        self._fetch_origins: tuple[Origin, ...]
        scope = http_fetch_scope_rules(snapshot.tools.tools.http_fetch)
        counters: dict[str, int] = {}
        rules: list[PermissionRule] = []
        origins: list[Origin] = []
        for rule, knob in scope:
            index = counters.get(knob, 0)
            counters[knob] = index + 1
            rules.append(rule)
            origins.append(
                Origin(source=f"config/tools.yaml:http_fetch.{knob}", index=index)
            )
        self._fetch_rules = tuple(rules)
        self._fetch_origins = tuple(origins)

    @property
    def mode(self) -> PermissionMode:
        """The mode this run was **born** with — the thread-row value, frozen with the
        snapshot (invariant #6).

        Not the mode decisions are composed under once a plan approval has switched the
        thread: that one is per-call and comes from :meth:`_effective_mode`, because a
        run outlives the wait and the switch belongs to the conversation, not to the run.
        The two are deliberately both reachable: a trace that cannot say "this run started
        in ``plan`` and was moved out of it at turn 4" cannot explain the calls it holds.
        """
        return self._mode

    def _effective_mode(self, ctx: ToolContext) -> PermissionMode:
        """What this thread is enforced under for this call.

        One call, one read, five users (:meth:`evaluate` passes the result to
        ``modes.decide``, to :func:`_reason``, into :class:`PermissionResult` and — through
        it — into :class:`PermissionAsk`). Asking per site would be five chances for the
        decision, the sentence, the card and the record to name different modes.

        No store wired means no identity read either — the same short-circuit
        :meth:`_grant_hit` uses, and it is what keeps T7.3's claim testable: an engine
        built without the process's mode store is a pure function of
        (snapshot, mode, spec, args), provable with a principal that has no ``user_id``.
        """
        if self._thread_modes is None:
            return self._mode
        return resolve_thread_mode(
            self._thread_modes,
            snapshot=self._snapshot,
            # ``str`` because Principal.user_id is a UUID and the store's key is the same
            # canonical text every other repo in app/db uses (grants.py's lookup does this).
            user_id=str(ctx.principal.user_id),
            thread_id=ctx.thread_id,
            fallback=self._mode,
        )

    def evaluate(
        self,
        ctx: ToolContext,
        spec: ToolSpec,
        args: Mapping[str, object],
    ) -> PermissionResult:
        """The full decision for one call.

        ``ctx`` reaches this method's output through two expressions: the grant
        lookup in :meth:`_grant_hit`, and the mode override in
        :meth:`_effective_mode` — and never through ``modes.decide``, which still
        sees only (snapshot, mode, spec, args). That is the boundary T7.3's
        isolation acceptance rests on: the *rules* are user-blind, and identity
        can select a previously-given approval or a previously-approved mode of
        the same thread, nothing more.
        """
        target = spec.target_for(args)
        # T8.4: resolved ONCE, then handed to every consumer below — the composition, the
        # sentence, the result record, and through it the approval card. Five readers of
        # one value is what keeps "the card says plan" and "the gate enforced acceptEdits"
        # from being two facts about one call.
        mode = self._effective_mode(ctx)
        outcome = modes.decide(
            mode=mode,
            policy=self._snapshot.permissions.policy,
            # Operator rules first (ties of equal effect report the operator's
            # line), then the fetch-gate projection (ADR-017): an `ask`/`deny`
            # rule the operator wrote still outranks a synthesized `allow` by
            # effect precedence, which is the "名单免卡，但规则更响" contract.
            rules=(*self._snapshot.permissions.rules, *self._fetch_rules),
            origins=(*self._snapshot.rule_origins, *self._fetch_origins),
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
            mode=mode,
            read_only=spec.read_only,
        )
        suggested_grant: Literal["once", "session"] | None = None
        grant_pattern: str | None = None

        if decision is PermissionEffect.ASK:
            # The identity-dependent step *inside* the mode composition, and it can
            # only ever turn an ask into an allow: a deny — authored rule or plan floor
            # under the mode the user left it in — never reaches this branch, so no
            # grant can override it (module docstring; ``PermissionResult.__post_init__``
            # pins the same). The mode itself was resolved above, before any of this.
            hit = self._grant_hit(ctx, spec.name, target)
            if hit is not None:
                decision = PermissionEffect.ALLOW
                grant_pattern = hit.pattern
                reason = _grant_reason(
                    grant=hit, match=match, kind=spec.kind.value, mode=mode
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
            # The mode this decision was composed UNDER, which since T8.4 is not always
            # the mode the run was promised at birth. ``tool_call`` evidence and the
            # approval card both read this field, so both tell the truth about the switch.
            mode=mode,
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
        and kind are the caller's inputs, not snapshot data, and every field is read off
        :class:`PermissionResult` rather than re-derived — the target because re-running
        ``spec.target_for`` would be a second answer to one question, and the **mode**
        (T8.4) because ``self._mode`` is the birth value: a thread whose plan approval
        moved it out of ``plan`` would otherwise be shown a card claiming ``mode: plan``
        for a call the floor had already stopped applying. One decision, one mode, one card.
        """
        result = self.evaluate(ctx, spec, args)
        ask = (
            PermissionAsk(
                tool=spec.name,
                kind=spec.kind.value,
                target=result.target,
                mode=result.mode.value,
                reason=result.reason,
                grant_pattern=result.grant_pattern,
                suggested_grant=result.suggested_grant,
            )
            if result.decision is PermissionEffect.ASK
            else None
        )
        return project(result, ask=ask)
