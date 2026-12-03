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
* :class:`PermissionResult` (decision + mode + reason + suggested_*) is
  NOT defined yet: ``mode`` needs the presets (T7.2), ``reason`` and the
  ``rule_source`` display need the engine/gate (T7.3), ``suggested_grant``
  and ``suggested_rule_yaml`` need M8/T7.5. Defining them now would create
  fields with no producer. :class:`RuleEvaluation` is the value those
  fields will be composed FROM.
* ``PermissionRuleRef`` carries ``source#index`` (what ``Origin`` — and
  therefore ``ConfigSnapshot.rule_origins`` — actually gives), not the
  sketch's ``file:line``. Mapping an index back to a YAML line number is a
  loader concern; whether T7.3 pays for it or settles on ``#index`` is an
  open call recorded for that TODO.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from app.config.merge import Origin
from app.config.schema import PermissionEffect, PermissionRule
from app.permissions.rules import (
    ParsedPattern,
    candidate_principals,
    parse_pattern,
    resolve_winner,
    rule_matches,
)

__all__ = [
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
    """

    source: str
    index: int

    @property
    def label(self) -> str:
        return f"{self.source}#{self.index}"

    @classmethod
    def from_origin(cls, origin: Origin) -> PermissionRuleRef:
        return cls(source=origin.source, index=origin.index)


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
