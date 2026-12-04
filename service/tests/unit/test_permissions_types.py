"""T7.1: the config-vocabulary layer over the grammar leaf.

These cases are the ones the pure-string tables cannot make: enum identity,
provenance (`Origin` → `PermissionRuleRef`), the winner's REPORTING identity,
and the purity claim that makes T7.3's user-isolation acceptance provable
rather than plausible.
"""

from __future__ import annotations

from dataclasses import fields

import pytest

from app.config.merge import Origin
from app.config.schema import PermissionEffect, PermissionRule
from app.permissions.types import (
    PermissionRuleRef,
    RuleEvaluation,
    RuleMatch,
    evaluate_rules,
)


def rule(effect: str, pattern: str, note: str | None = None) -> PermissionRule:
    # Call sites keep writing the wire spelling ("deny"); the Input alias
    # (Field(strict=False)) would also take it raw at runtime, but pyright
    # sees the enum type, so the helper converts at this one boundary.
    return PermissionRule(effect=PermissionEffect(effect), pattern=pattern, note=note)


def origin(source: str, index: int) -> Origin:
    return Origin(source=source, index=index)


def test_ref_labels_are_provenance_strings() -> None:
    ref = PermissionRuleRef(source="config/permissions.yaml", index=41)
    assert ref.label == "config/permissions.yaml#41"
    assert PermissionRuleRef.from_origin(origin("plugin:x", 2)).label == "plugin:x#2"


def test_ref_prefers_file_line_over_index_when_marked() -> None:
    # T7.3: a line mark turns the label into the file:line an operator opens;
    # the index is retained (a rule is still its document's Nth entry) but the
    # label shows the line. Absent line → index label, unchanged.
    marked = PermissionRuleRef("config/permissions.yaml", 0, line=22)
    assert marked.label == "config/permissions.yaml:22"
    assert marked.index == 0
    assert (
        PermissionRuleRef.from_origin(origin("config/permissions.yaml", 3)).label
        == "config/permissions.yaml#3"
    )
    assert (
        PermissionRuleRef.from_origin(
            Origin("config/permissions.yaml", 3, line=9)
        ).label
        == "config/permissions.yaml:9"
    )


def test_evaluate_rules_carries_line_through_to_the_winner_ref() -> None:
    ev = evaluate_rules(
        [rule("deny", "bash(rm -rf *)")],
        [Origin("config/permissions.yaml", 0, line=16)],
        "bash",
        "rm -rf /",
    )
    assert ev.winner_ref is not None
    assert ev.winner_ref.label == "config/permissions.yaml:16"
    assert ev.matches[0].ref.line == 16


def test_permission_result_shape_and_freeze() -> None:
    from app.config.schema import PermissionMode
    from app.permissions.types import PermissionResult

    res = PermissionResult(
        decision=PermissionEffect.ASK,
        rule=PermissionRuleRef("config/permissions.yaml", 1, line=19),
        mode=PermissionMode.DEFAULT,
        reason="a configuration rule requires approval (pattern 'bash')",
    )
    # The field SET is the claim here (the producers are exercised in
    # test_permissions_engine / test_permissions_grants): §4's sketch plus
    # T7.4's `grant_pattern`, minus `suggested_rule_yaml` — T7.5 was cancelled
    # rather than built, so a re-appearing field is a decision, not a typo
    # (docs/plan.md §13-D6).
    assert res.suggested_grant is None
    assert res.grant_pattern is None
    assert {f.name for f in fields(res)} == {
        "decision",
        "rule",
        "mode",
        "reason",
        "suggested_grant",
        "grant_pattern",
        # T8.2: the principal the decision was computed from, carried so the approval
        # card never re-derives it (§4's sketch does not name it — the deviation is
        # recorded in this module's docstring).
        "target",
    }
    assert res.decision is PermissionEffect.ASK
    with pytest.raises(AttributeError):  # frozen dataclass: FrozenInstanceError
        res.reason = "changed"  # type: ignore[misc]


def test_no_rules_match_leaves_the_call_to_modes() -> None:
    ev = evaluate_rules(
        [rule("allow", "read_file", note="only reads")],
        [origin("config/permissions.yaml", 0)],
        "bash",
        "ls",
    )
    assert ev.winner is None
    assert ev.matches == ()
    assert ev.winner_ref is None


def test_winner_prefers_deny_and_reports_all_matches() -> None:
    # A specific allow, a general deny, and an ask in between: the deny
    # WINS (effect, not specificity), but all three rides along in
    # `matches` for the reason text T7.3 will render.
    rules = [
        rule("allow", "bash(rm -rf keep*)", "the keep directory is fine"),
        rule("ask", "bash(rm *)"),
        rule("deny", "bash(rm -rf /*)", "recursive delete never runs"),
    ]
    origins = [origin("config/permissions.yaml", i) for i in range(len(rules))]
    ev = evaluate_rules(rules, origins, "bash", "rm -rf /etc")

    # "rm -rf /etc": allow rule needs prefix "rm -rf keep" — no.
    # ask "rm *" — yes; deny "rm -rf /*" prefix "rm -rf /" — yes.
    assert ev.winner is PermissionEffect.DENY
    assert [m.effect for m in ev.matches] == [
        PermissionEffect.ASK,
        PermissionEffect.DENY,
    ]
    assert ev.winner_ref is not None and ev.winner_ref.index == 2
    assert [m.note for m in ev.matches] == [None, "recursive delete never runs"]


def test_winner_ref_is_first_authored_of_the_winning_effect() -> None:
    rules = [
        rule("deny", "write_file(*.env)"),
        rule("deny", "write_file(secret*)", "belt"),
    ]
    origins = [
        origin("config/permissions.yaml", 0),
        origin("plugin:guard", 1),
    ]
    ev = evaluate_rules(rules, origins, "write_file", "prod.env")
    assert ev.winner is PermissionEffect.DENY
    assert ev.matches[0].ref.index == 0  # only the suffix rule fires here
    ev2 = evaluate_rules(rules, origins, "write_file", "secret.env")
    assert [m.ref.label for m in ev2.matches] == [
        "config/permissions.yaml#0",
        "plugin:guard#1",
    ]
    assert (
        ev.winner_ref
        == ev2.winner_ref
        == PermissionRuleRef("config/permissions.yaml", 0)
    )
    assert ev2.matches[0].pattern == "write_file(*.env)"


def test_bare_name_allow_covers_a_target_less_call() -> None:
    ev = evaluate_rules(
        [rule("allow", "read_file")],
        [origin("config/permissions.yaml", 0)],
        "read_file",
        None,
    )
    assert ev.winner is PermissionEffect.ALLOW
    assert ev.winner_ref is not None


def test_principal_rules_never_invent_targets() -> None:
    # read_file has a path target, but a call whose spec returned None is
    # NOT blessed (or tripped) by a principal rule — the engine sees the
    # absence as absence.
    ev = evaluate_rules(
        [rule("deny", "read_file(*.env)")],
        [origin("config/permissions.yaml", 0)],
        "read_file",
        None,
    )
    assert ev.winner is None
    assert ev.matches == ()


def test_misaligned_provenance_is_a_bug_not_a_policy() -> None:
    with pytest.raises(ValueError, match="1:1"):
        evaluate_rules([rule("allow", "read_file")], [], "read_file", None)


def test_evaluation_is_pure_and_user_blind() -> None:
    """Same inputs, same answer — there is NO user/thread/clock argument to
    give it. T7.3's "同一规则对所有用户一致" is bought here, by arity."""
    rules = [rule("ask", "bash(git *)")]
    origins = [origin("config/permissions.yaml", 0)]
    first = evaluate_rules(rules, origins, "bash", "git push")
    second = evaluate_rules(rules, origins, "bash", "git push")
    assert first == second
    assert isinstance(first, RuleEvaluation)
    assert isinstance(first.matches[0], RuleMatch)
    # and a different call answers differently:
    other = evaluate_rules(rules, origins, "bash", "rm -rf /")
    assert other.matches == ()


def test_chained_command_trips_the_shipped_deny_rule() -> None:
    """End-to-end over the REAL shipped rule shape:
    `deny bash(rm -rf *)` must fire on `echo hi; rm -rf /`."""
    ev = evaluate_rules(
        [rule("deny", "bash(rm -rf *)", "递归删除永不执行")],
        [origin("config/permissions.yaml", 0)],
        "bash",
        "echo hi; rm -rf /",
    )
    assert ev.winner is PermissionEffect.DENY
