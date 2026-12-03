"""Snapshot-facing value types for the permission engine (docs/plan.md T7.1).

Layers on top of the grammar leaf :mod:`app.permissions.rules` and speaks the
config vocabulary (:class:`app.config.schema.PermissionRule`,
:class:`app.config.merge.Origin`). Like the leaf, everything here is a pure
function of already-loaded data: no clock, no I/O, no user or thread —
"the same rules answer the same call identically for every user" (T7.3's
isolation acceptance) is *buyable* precisely because this layer cannot see
who is asking.

Deviations from the §4 contract sketch, deliberate and recorded here:

* ``Decision = Literal["allow","ask","deny"]`` is realized as
  :class:`app.config.schema.PermissionEffect` — one vocabulary, not two
  with the same value set (the T6.1 precedent: sketch vs landing).
* :class:`PermissionResult` landed in T7.3 as a **frozen dataclass**, not the
  sketch's ``BaseModel``: nothing serializes it (it crosses the engine→gate
  seam in-process, and the DB persists only the three evidence columns), and
  every value type in this package is a dataclass — a lone pydantic model
  would be the second idiom for no benefit.
* ``PermissionResult.suggested_grant`` was declared in T7.3 with no producer
  and stayed ``None`` until T7.4's session-grant store filled it (together with
  a fourth field the §4 sketch did not name, ``grant_pattern``);
  ``suggested_rule_yaml`` is still ``None``-until-T7.5. Declaring the pair early
  was deliberate — the §4 sketch and the T7.3 row name the field set, and T8.2's
  approval prompt reads one shape end to end: a documented ``None`` (with the
  producing TODO) beats a field that appears in a later diff and silently breaks
  callers.
* ``PermissionRuleRef`` carries ``file:line`` when the loader marked the
  operator permissions document (T7.3), falling back to ``source#index`` for
  line-less provenance (plugin rules, ``mode_presets`` entries). The sketch's
  flat ``file:line`` was optimistic about provenance that has no line; the
  fallback keeps every origin addressable, so the §6 audit column is always
  populated for a rule-matched decision.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from app.config.merge import Origin
from app.config.schema import PermissionEffect, PermissionMode, PermissionRule
from app.permissions.rules import (
    ParsedPattern,
    candidate_principals,
    parse_pattern,
    resolve_winner,
    rule_matches,
)

__all__ = [
    "PermissionResult",
    "PermissionRuleRef",
    "RuleEvaluation",
    "RuleMatch",
    "evaluate_rules",
]


@dataclass(frozen=True)
class PermissionRuleRef:
    """Which authored rule answered: the source document + position in it.

    Evidence only, never a handle — there is no writable rule store to point
    into (ADR-015), which is why this mirrors :class:`app.config.merge.Origin`
    instead of referencing a database row (the §6 ``tool_call.rule_source``
    column is this ``label``).

    ``line`` (T7.3) carries the 1-based source line when the loader marked it,
    so ``label`` reads ``config/permissions.yaml:22`` — the line an operator
    edits. It is ``None`` for provenance that has no authored line (plugin
    contributions, ``mode_presets`` entries, hand-built origins); those label
    as ``source#index``. §4's sketch wrote ``file:line`` as if always known —
    the truth is "file:line when the loader could mark it, file#index
    otherwise", and the fallback keeps every line-less origin still addressable.
    """

    source: str
    index: int
    line: int | None = None

    @property
    def label(self) -> str:
        if self.line is not None:
            return f"{self.source}:{self.line}"
        return f"{self.source}#{self.index}"

    @classmethod
    def from_origin(cls, origin: Origin) -> PermissionRuleRef:
        return cls(source=origin.source, index=origin.index, line=origin.line)


@dataclass(frozen=True)
class RuleMatch:
    """One rule that fired for one call, with what it took to say so.

    ``pattern`` and ``note`` ride along because the engine's reason text
    (T7.3) and the suggested-rule snippet (T7.5) both quote the authored
    rule; re-deriving them from a bare index would couple the audit trail
    to the snapshot that produced it.
    """

    ref: PermissionRuleRef
    effect: PermissionEffect
    pattern: str
    note: str | None


@dataclass(frozen=True)
class RuleEvaluation:
    """The rule layer's answer for one call, before modes and grants.

    ``winner is None`` with empty ``matches`` means the rules said nothing:
    the mode presets (T7.2) own that call, which is exactly the shape
    ``PermissionResult`` will grow out of. When ``winner`` is set,
    :attr:`winner_ref` names the reporting rule — the FIRST authored rule
    with the winning effect (authoring order is the only order the config
    language has; specificity deliberately plays no part, ADR-009).
    """

    winner: PermissionEffect | None
    matches: tuple[RuleMatch, ...]

    @property
    def winner_ref(self) -> PermissionRuleRef | None:
        if self.winner is None:
            return None
        return next(match.ref for match in self.matches if match.effect is self.winner)


def evaluate_rules(
    rules: Sequence[PermissionRule],
    origins: Sequence[Origin],
    tool_name: str,
    target: str | None,
) -> RuleEvaluation:
    """Evaluate one snapshot's rule list against one call.

    ``rules`` and ``origins`` are the aligned pair from
    :attr:`app.config.snapshot.ConfigSnapshot` (its ``__post_init__`` makes
    misalignment unconstructible; the check here covers the standalone call
    path until T7.3 hands it a snapshot instead).

    Patterns are re-parsed per call rather than cached on the snapshot: the
    snapshot is frozen and rule lists are dozens-long, so a cache would be
    a mutable side-channel on an immutable value object (invariant #6) for
    no measurable win. T7.3 may memoize per snapshot generation if a
    profile ever says to.

    :func:`app.permissions.rules.parse_pattern` cannot raise here for
    snapshot-loaded rules — the schema validator rejected bad grammar at
    load (T7.1) — so a raise escaping this function means a caller built
    rules without going through the schema, which is a bug to surface, not
    a condition to swallow.
    """
    if len(rules) != len(origins):
        raise ValueError(
            f"{len(rules)} rules but {len(origins)} origins — provenance must "
            "be 1:1 with the evaluated list"
        )
    candidates = candidate_principals(tool_name, target)
    matches: list[RuleMatch] = []
    for rule, origin in zip(rules, origins, strict=True):
        parsed: ParsedPattern = parse_pattern(rule.pattern)
        if not rule_matches(parsed, tool_name, rule.effect, candidates):
            continue
        matches.append(
            RuleMatch(
                ref=PermissionRuleRef.from_origin(origin),
                effect=rule.effect,
                pattern=rule.pattern,
                note=rule.note,
            )
        )
    winner = resolve_winner(match.effect for match in matches)
    return RuleEvaluation(
        winner=PermissionEffect(winner) if winner is not None else None,
        matches=tuple(matches),
    )


@dataclass(frozen=True)
class PermissionResult:
    """One call's full answer: the effect, why, and what to offer next.

    The engine (:mod:`app.permissions.engine`) composes this from a
    :class:`RuleEvaluation` and a mode :class:`~app.permissions.modes.ModeOutcome`
    — it is the richer sibling of the narrow ``GateDecision`` the dispatcher
    persists, kept whole so T8.2's approval prompt can read ``reason``/
    ``rule`` without re-deriving them.

    * ``rule`` is the winning rule's provenance (``None`` when a mode floor or
      the attribute table answered), which is what ``GateDecision.rule_source``
      projects to its ``label``. A session grant does NOT replace it: the rule
      that asked is still the evidence for why this call was interesting, and
      the grant is recorded beside it (``grant_pattern``/``grant_scope``).
    * ``suggested_grant`` is the scope to offer the user (``once``/``session``)
      when the decision is an ask, and it is non-``None`` **only** for an ask —
      a call that was allowed or denied has nothing to offer. Producer: T7.4.
      ``session`` requires an expressible narrow scope (see
      :attr:`grant_pattern`); otherwise the only honest offer is ``once``.
    * ``grant_pattern`` (T7.4) is the pattern a session grant is spelled with:
      the grant that already answered this call, or the one on offer. It is a
      string, not the :class:`~app.permissions.grants.SessionGrant` record —
      ``types`` sits one layer below ``grants`` (both read only ``rules``, and
      only the engine sees both), so this module must not import it; nothing
      downstream needs the record either.
      §4's field list does not name it; the deviation is recorded in this
      module's docstring because T8.2's approval card must show *exactly* what
      would be remembered, and a card that re-derived the scope itself would be
      a second scope language.
    * ``suggested_rule_yaml`` is the reviewed-snippet text the plan's config
      workflow offers instead of an ``always`` grant — **always ``None``
      until T7.5** generates it.

    ``suggested_rule_yaml`` is declared before its producer because §4 names it
    and T8.2 renders one shape end to end; the producing TODO is on the field.
    """

    decision: PermissionEffect
    rule: PermissionRuleRef | None
    mode: PermissionMode
    reason: str
    suggested_grant: Literal["once", "session"] | None = None
    grant_pattern: str | None = None
    suggested_rule_yaml: str | None = None  # T7.5

    def __post_init__(self) -> None:
        """The grant fields must describe one coherent story (T7.4).

        Each check forbids a shape that would make an approval card lie: an
        offer on a call that was never asked about, or a remembered scope
        attached to a denial (a grant downgrades ``ask`` and nothing else, so
        ``deny`` + ``grant_pattern`` means someone let a grant win over a
        deny — :attr:`~app.permissions.modes.ModeOutcome`'s ``ref``/``layer``
        pairing is the same style of guard).
        """
        if (
            self.suggested_grant is not None
            and self.decision is not PermissionEffect.ASK
        ):
            raise ValueError(
                f"suggested_grant {self.suggested_grant!r} on a "
                f"{self.decision.value} decision: only an ask has a scope to offer"
            )
        if self.grant_pattern is not None and self.decision not in (
            PermissionEffect.ASK,
            PermissionEffect.ALLOW,
        ):
            raise ValueError(
                f"grant_pattern {self.grant_pattern!r} on a "
                f"{self.decision.value} decision: a grant never outranks a deny"
            )
        if self.suggested_grant == "session" and self.grant_pattern is None:
            raise ValueError(
                "a session offer without a grant_pattern would let the caller "
                "invent the scope the user never saw"
            )

    @property
    def granted(self) -> bool:
        """This call was an ask that a live session grant answered."""
        return (
            self.grant_pattern is not None and self.decision is PermissionEffect.ALLOW
        )
