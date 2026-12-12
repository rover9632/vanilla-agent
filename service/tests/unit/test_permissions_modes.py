"""T7.2: mode × tool-kind synthesis, the plan floor, and disallow_bypass.

Acceptance (docs/plan.md §9): "mode × tool-kind 决策矩阵；disallow_bypass 时
snapshot 里的 bypass 请求被拒". The matrix (A) is the whole cartesian product
of the four modes over the ten REAL builtin attribute shapes — so it is the
MODE_NOTES contract executed, and a spec re-attribution (T7.2 flipped
write/edit to destructive=False) shows up here as a changed cell rather than
a stale comment. B–E pin the layering rules the matrix cannot show: rule
precedence, the preset union, the policy refusal, and the module's own purity.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from app.config.merge import Origin
from app.config.schema import (
    PermissionEffect,
    PermissionMode,
    PermissionRule,
    PermissionsConfig,
    PermissionsPolicy,
)
from app.permissions.modes import (
    TOOL_KIND_VOCABULARY,
    ModeOutcome,
    ModePolicyError,
    decide,
    preset_source_label,
)
from app.permissions.types import PermissionRuleRef, RuleEvaluation

MODES_DIR = Path(__file__).resolve().parents[2] / "app/permissions/modes.py"

# The eleven real builtin shapes: (name, kind, read_only, destructive, sample target).
# Values MIRROR app/tools/builtin — test_matrix_against_real_specs below asserts the two
# sets agree in BOTH directions, so this stays readable AND honest (a shape list that only
# checks one way lets a new tool join the code without ever joining the matrix).
#
# ``target`` is None for a tool that exposes no permission principal at all: the rules can
# only name it by tool name, which is exactly the case §13-D6 says cannot be session-scoped.
SHAPES: tuple[tuple[str, str, bool, bool, str | None], ...] = (
    ("read_file", "read", True, False, "notes/a.py"),
    ("list_dir", "read", True, False, "."),
    ("glob", "read", True, False, "**/*.py"),
    ("grep", "read", True, False, "TODO"),
    ("write_file", "write", False, False, "notes/a.py"),  # edit
    ("edit_file", "write", False, False, "notes/a.py"),  # edit
    ("delete_file", "write", False, True, "notes/a.py"),  # destroyer
    ("move_file", "write", False, True, "a.py -> b.py"),  # destroyer
    ("bash", "exec", False, True, "git status"),
    ("http_fetch", "network", False, False, "docs.example.com"),
    # T8.3: asking a person moves nothing in the workspace, so it is read_only — which is
    # also what keeps ``ask_user`` from raising an approval on top of its own question.
    ("ask_user", "interactive", True, False, None),
    # T8.4: the mode-switch pair, appended so the positional indices below do not move.
    # ``meta`` is what makes them legal *from inside* plan mode (``_PLAN_OK_KINDS``'s stated
    # reason for existing), and ``read_only`` is what makes the plan approval the only card —
    # an ``ask`` on top of ``exit_plan_mode`` would be one decision interrupted twice.
    ("enter_plan_mode", "meta", True, False, None),
    ("exit_plan_mode", "meta", True, False, None),
    # T9.3: loading a skill moves nothing — the body is already in the snapshot the run
    # was born with, and companion reads are confined to that skill's own directory.
    # ``read_only`` is what makes it legal from inside plan mode too (planning with a
    # skill's procedure in view is the point of planning).
    ("skill_load", "read", True, False, "pdf-notes"),
    # T10.2: delegating is a side effect — it spends money, and the child may write with
    # whatever its definition allows — so it is NOT read_only. That single choice is what makes
    # ``task`` ask in default mode, and what keeps a plan-mode run from delegating its way out
    # of the floor (``_PLAN_OK_KINDS`` excludes ``agent``, with that reason written on it).
    ("task", "agent", False, False, "reader"),
)

ALLOW_POLICY = PermissionsPolicy(disallow_bypass=False)
NO_RULES: list[PermissionRule] = []
NO_ORIGINS: list[Origin] = []


def call(
    mode: PermissionMode,
    shape: tuple[str, str, bool, bool, str | None],
    *,
    rules: list[PermissionRule] | None = None,
    origins: list[Origin] | None = None,
    presets: dict[PermissionMode, list[PermissionRule]] | None = None,
    policy: PermissionsPolicy | None = None,
) -> ModeOutcome:
    name, kind, read_only, destructive, target = shape
    return decide(
        mode=mode,
        policy=policy or ALLOW_POLICY,
        rules=rules or NO_RULES,
        origins=origins or NO_ORIGINS,
        presets=presets or {},
        presets_source="config/permissions.yaml",
        tool_name=name,
        kind=kind,
        read_only=read_only,
        destructive=destructive,
        target=target,
    )


def rule(effect: str, pattern: str, note: str | None = None) -> PermissionRule:
    return PermissionRule(effect=PermissionEffect(effect), pattern=pattern, note=note)


# ---------------------------------------------------------------------------
# A. the full matrix, no rules — MODE_NOTES executed as cells
# ---------------------------------------------------------------------------

# Expected (effect, layer) per (mode, tool). Written per mode for readability;
# the assert is on the tuple, so a wrong LAYER (not just a wrong effect) fails.
_EXPECTED: dict[PermissionMode, dict[str, tuple[str, str]]] = {
    PermissionMode.DEFAULT: {
        "read_file": ("allow", "attribute-default"),
        "skill_load": ("allow", "attribute-default"),
        "list_dir": ("allow", "attribute-default"),
        "glob": ("allow", "attribute-default"),
        "grep": ("allow", "attribute-default"),
        "write_file": ("ask", "attribute-default"),
        "edit_file": ("ask", "attribute-default"),
        "delete_file": ("ask", "attribute-default"),
        "move_file": ("ask", "attribute-default"),
        "bash": ("ask", "attribute-default"),
        "http_fetch": ("ask", "attribute-default"),  # network asks even in default
        # read_only answers first, so the question is never itself gated (§13-D6: the
        # human is being asked, not the machine being permitted).
        "ask_user": ("allow", "attribute-default"),
        # …and the pair that can move a thread *into* this mode is itself ungated: a tool
        # that had to be approved to ask for approval is a deadlock.
        "enter_plan_mode": ("allow", "attribute-default"),
        "exit_plan_mode": ("allow", "attribute-default"),
        # T10.2: a delegation is a side effect (money spent, and a child that may write), so
        # the user is asked — one card per subagent, the same posture as any other ask.
        "task": ("ask", "attribute-default"),
    },
    PermissionMode.PLAN: {
        "read_file": ("allow", "attribute-default"),
        "skill_load": ("allow", "attribute-default"),
        "list_dir": ("allow", "attribute-default"),
        "glob": ("allow", "attribute-default"),
        "grep": ("allow", "attribute-default"),
        # every side-effect kind hits the floor — including a read-only-looking
        # bash (`ls`): the floor reads the KIND, not the command (MODE_NOTES
        # says "commands with side effects"; erring strict in a user-chosen
        # mode is the safe direction, pinned so nobody "fixes" it)
        "write_file": ("deny", "plan-floor"),
        "edit_file": ("deny", "plan-floor"),
        "delete_file": ("deny", "plan-floor"),
        "move_file": ("deny", "plan-floor"),
        "bash": ("deny", "plan-floor"),
        "http_fetch": ("deny", "plan-floor"),
        # A plan still asks the person: read_only short-circuits before the floor, and
        # ``interactive`` is in _PLAN_OK_KINDS anyway — planning out loud is the point.
        "ask_user": ("allow", "attribute-default"),
        # The deadlock ``_PLAN_OK_KINDS`` exists to prevent, stated as cells: the exit is
        # allowed from inside the mode it exits, because read_only short-circuits before the
        # floor (and ``meta`` would be exempt anyway). Without these two rows a thread born in
        # plan could never leave it.
        "enter_plan_mode": ("allow", "attribute-default"),
        "exit_plan_mode": ("allow", "attribute-default"),
        # NOT in ``_PLAN_OK_KINDS``: a plan does not delegate. The answer is ``deny`` from the
        # attribute table rather than from ``plan-floor`` — the floor is MODE_NOTES' list of
        # side-effect kinds (write/exec/network), and ``agent`` is a fourth thing, refused
        # because planning is the one activity a subagent cannot substitute for. The layer
        # difference is the point of pinning ``(effect, layer)`` instead of effect alone.
        "task": ("deny", "attribute-default"),
    },
    PermissionMode.ACCEPT_EDITS: {
        "read_file": ("allow", "attribute-default"),
        "skill_load": ("allow", "attribute-default"),
        "list_dir": ("allow", "attribute-default"),
        "glob": ("allow", "attribute-default"),
        "grep": ("allow", "attribute-default"),
        "write_file": ("allow", "attribute-default"),  # the edit pre-approval
        "edit_file": ("allow", "attribute-default"),  # the edit pre-approval
        "delete_file": ("ask", "attribute-default"),  # destroyer still asks
        "move_file": ("ask", "attribute-default"),  # destroyer still asks
        "bash": ("ask", "attribute-default"),
        "http_fetch": ("ask", "attribute-default"),
        # Pre-approving *edits* says nothing about delegating: a child runs whatever its
        # definition allows, so the call itself still asks (T10.2).
        "task": ("ask", "attribute-default"),
        "ask_user": ("allow", "attribute-default"),
        "enter_plan_mode": ("allow", "attribute-default"),
        "exit_plan_mode": ("allow", "attribute-default"),
    },
    PermissionMode.BYPASS: {
        "read_file": ("allow", "bypass"),
        "skill_load": ("allow", "bypass"),
        "list_dir": ("allow", "bypass"),
        "glob": ("allow", "bypass"),
        "grep": ("allow", "bypass"),
        "write_file": ("allow", "bypass"),
        "edit_file": ("allow", "bypass"),
        "delete_file": ("allow", "bypass"),
        "move_file": ("allow", "bypass"),
        "bash": ("allow", "bypass"),
        "http_fetch": ("allow", "bypass"),
        "ask_user": ("allow", "bypass"),
        "task": ("allow", "bypass"),
        "enter_plan_mode": ("allow", "bypass"),
        "exit_plan_mode": ("allow", "bypass"),
    },
}


@pytest.mark.parametrize("mode", list(PermissionMode))
@pytest.mark.parametrize("shape", SHAPES, ids=[s[0] for s in SHAPES])
def test_matrix_no_rules(mode: PermissionMode, shape: tuple) -> None:
    effect, layer = _EXPECTED[mode][shape[0]]
    out = call(mode, shape)
    assert (out.effect.value, out.layer) == (effect, layer)
    # no-rule outcomes carry no ref, and the rule layer is never claimed
    assert out.ref is None
    assert out.evaluation.winner is None


def test_matrix_against_real_specs() -> None:
    """SHAPES above must mirror the actual builtin declarations — otherwise
    the matrix tests a fiction. (Imported lazily: app.tools is a runtime
    sibling this pure module itself never touches.)"""
    from app.tools.builtin import BUILTIN_TOOL_SPECS

    real = {
        s.name: (s.kind.value, s.read_only, s.destructive) for s in BUILTIN_TOOL_SPECS
    }
    for name, kind, read_only, destructive, _target in SHAPES:
        assert real[name] == (kind, read_only, destructive), name
    # …and the other direction, which is the half that used to be missing: a new builtin
    # must state its shape here (and its answer in _EXPECTED above), because a tool that
    # joins the code without joining the matrix is a tool whose gate nobody tested.
    assert {name for name, *_rest in SHAPES} == set(real), (
        "SHAPES has drifted from BUILTIN_TOOL_SPECS"
    )


# ---------------------------------------------------------------------------
# B. rule interactions — precedence, the floor over allow, bypass provenance
# ---------------------------------------------------------------------------

WRITE = SHAPES[4]  # write_file: kind=write, read_only=False, destructive=False
BASH = SHAPES[8]  # bash: kind=exec


def _origin(index: int) -> Origin:
    return Origin(source="config/permissions.yaml", index=index)


def test_deny_rule_beats_allow_rule_in_default() -> None:
    out = call(
        PermissionMode.DEFAULT,
        WRITE,
        rules=[rule("allow", "write_file"), rule("deny", "write_file")],
        origins=[_origin(0), _origin(1)],
    )
    assert out.effect is PermissionEffect.DENY
    assert out.layer == "rule"
    # both matched; the DENY (index 1) is the winner and its ref reports
    assert out.ref is not None and out.ref.index == 1


def test_plan_read_tools_still_compose() -> None:
    # plan denies SIDE EFFECTS; reads still honor ask/allow rules normally.
    ask = call(
        PermissionMode.PLAN,
        SHAPES[0],  # read_file
        rules=[rule("ask", "read_file")],
        origins=[_origin(0)],
    )
    assert (ask.effect, ask.layer) == (PermissionEffect.ASK, "rule")
    allow = call(
        PermissionMode.PLAN,
        SHAPES[0],
        rules=[rule("allow", "read_file")],
        origins=[_origin(0)],
    )
    assert (allow.effect, allow.layer) == (PermissionEffect.ALLOW, "rule")


def test_plan_floor_overrides_an_allow_rule_but_keeps_evidence() -> None:
    # The point of "强制 deny": an allow write_file rule does NOT lift the
    # floor. The rule still shows in evaluation.matches (it fired; it just
    # lost to the floor), so T7.3's reason can name it.
    out = call(
        PermissionMode.PLAN,
        WRITE,
        rules=[rule("allow", "write_file")],
        origins=[_origin(0)],
    )
    assert (out.effect, out.layer, out.ref) == (
        PermissionEffect.DENY,
        "plan-floor",
        None,
    )
    assert [m.effect for m in out.evaluation.matches] == [PermissionEffect.ALLOW]


def test_deny_rule_outranks_plan_floor_in_reporting() -> None:
    # When a deny rule fires on a floored kind, it is reported at the RULE
    # layer (more specific provenance) not the floor — same effect, better ref.
    out = call(
        PermissionMode.PLAN,
        WRITE,
        rules=[rule("deny", "write_file", note="always off-limits")],
        origins=[_origin(0)],
    )
    assert (out.effect, out.layer) == (PermissionEffect.DENY, "rule")
    assert out.ref is not None and out.ref.index == 0


def test_accept_edits_ask_rule_beats_the_promise() -> None:
    # MODE_NOTES' "pre-approved" describes the NO-RULE default only; an
    # explicit ask rule is a fresher operator opinion and wins.
    out = call(
        PermissionMode.ACCEPT_EDITS,
        WRITE,
        rules=[rule("ask", "write_file")],
        origins=[_origin(0)],
    )
    assert (out.effect, out.layer) == (PermissionEffect.ASK, "rule")


def test_bypass_denies_even_hard() -> None:
    # bypass downgrades ASK, never DENY — the shipped deny rm -rf is an
    # operator *never*, not a user convenience.
    out = call(
        PermissionMode.BYPASS,
        BASH,
        rules=[rule("deny", "bash")],  # bare-name: matches any bash call
        origins=[_origin(0)],
    )
    assert (out.effect, out.layer) == (PermissionEffect.DENY, "rule")


def test_bypass_downgrades_ask_but_records_the_match() -> None:
    out = call(
        PermissionMode.BYPASS,
        BASH,
        rules=[rule("ask", "bash(git *)")],
        origins=[_origin(0)],
    )
    assert (out.effect, out.layer, out.ref) == (
        PermissionEffect.ALLOW,
        "bypass",
        None,
    )
    # the ask rule DID fire — provenance survives the downgrade
    assert [m.pattern for m in out.evaluation.matches] == ["bash(git *)"]


def test_bypass_allow_rule_keeps_provenance() -> None:
    # a reviewed allow rule is laundered into the mode: still layer=rule+ref,
    # because "why allowed" matters to the audit even when the mode allows all.
    out = call(
        PermissionMode.BYPASS,
        WRITE,
        rules=[rule("allow", "write_file")],
        origins=[_origin(3)],
    )
    assert (out.effect, out.layer) == (PermissionEffect.ALLOW, "rule")
    assert out.ref is not None and out.ref.index == 3


# ---------------------------------------------------------------------------
# C. mode_presets — the flat union with operator rules (operator first)
# ---------------------------------------------------------------------------


def test_preset_union_ties_report_operator_first() -> None:
    # both a deny operator rule and a deny preset match; the winner_ref is the
    # operator one because the union is [operator..., preset...] and it is
    # FIRST-authored of the winning effect.
    out = call(
        PermissionMode.PLAN,
        SHAPES[0],  # read_file, plan-safe
        rules=[rule("deny", "read_file")],
        origins=[_origin(0)],
        presets={PermissionMode.PLAN: [rule("deny", "read_file")]},
    )
    assert out.effect is PermissionEffect.DENY
    assert out.ref is not None
    # operator source has no ":mode_presets" suffix
    assert "mode_presets" not in out.ref.source


def test_preset_only_rule_reports_preset_label() -> None:
    # fixture-shaped: mode_presets.plan has `deny write_file` with NO operator
    # rule. A read tool is unaffected; a write tool hits the floor anyway, but
    # here we prove the PRESET rule itself resolves at the rule layer with a
    # mode_presets[...] source — on a kind the floor does NOT cover, so the
    # preset is the only thing that can deny it. meta reaches step 5.
    out = call(
        PermissionMode.PLAN,
        ("todo_write", "meta", False, False, ""),
        presets={PermissionMode.PLAN: [rule("deny", "todo_write")]},
    )
    assert (out.effect, out.layer) == (PermissionEffect.DENY, "rule")
    assert out.ref is not None
    assert out.ref.label == "config/permissions.yaml:mode_presets[plan]#0"


def test_preset_for_another_mode_does_not_leak() -> None:
    # presets are keyed by mode; a plan-mode call must not see acceptEdits'
    out = call(
        PermissionMode.PLAN,
        SHAPES[0],  # read_file
        presets={PermissionMode.ACCEPT_EDITS: [rule("deny", "read_file")]},
    )
    assert (out.effect, out.layer) == (PermissionEffect.ALLOW, "attribute-default")


def test_preset_source_label_is_the_stable_constant() -> None:
    assert (
        preset_source_label("config/permissions.yaml", PermissionMode.ACCEPT_EDITS)
        == "config/permissions.yaml:mode_presets[acceptEdits]"
    )


# ---------------------------------------------------------------------------
# D. disallow_bypass refusal
# ---------------------------------------------------------------------------


def test_bypass_refused_when_policy_disallows() -> None:
    with pytest.raises(ModePolicyError) as excinfo:
        call(
            PermissionMode.BYPASS,
            WRITE,
            policy=PermissionsPolicy(disallow_bypass=True),
        )
    assert "disallow_bypass" in str(excinfo.value)
    assert excinfo.value.mode is PermissionMode.BYPASS


def test_bypass_refusal_survives_snapshot_shaped_config() -> None:
    # The acceptance's "snapshot 里的 bypass 请求被拒": built the way a real
    # permissions.yaml parses (the shipped one has disallow_bypass: true).
    cfg = PermissionsConfig.model_validate(
        {"default_mode": "default", "policy": {"disallow_bypass": True}}
    )
    with pytest.raises(ModePolicyError):
        call(PermissionMode.BYPASS, BASH, policy=cfg.policy)
    # every OTHER mode is untouched by the policy — it only gates bypass
    assert call(PermissionMode.DEFAULT, BASH, policy=cfg.policy).effect is (
        PermissionEffect.ASK
    )


# ---------------------------------------------------------------------------
# E. guards — purity, primitive hygiene, the ref/layer invariant
# ---------------------------------------------------------------------------


def test_modes_module_does_not_import_the_tools_layer() -> None:
    """kind arrives as a primitive so the engine (T7.3) owns the ToolSpec→
    primitives adapter; modes.py importing app.tools would put the pure value
    layer on the runtime side of the edge."""
    tree = ast.parse(MODES_DIR.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    assert not {m for m in imported if m.startswith("app.tools")}, imported


def test_kind_vocabulary_matches_toolkind() -> None:
    # modes.py restates the kind set (it may not import ToolKind); a drift
    # would silently let an unknown kind reach the floor/table logic.
    from app.tools.base import ToolKind

    assert TOOL_KIND_VOCABULARY == {k.value for k in ToolKind}


@pytest.mark.parametrize("kind", ["wrih", "READ", "", "side-effect"])
def test_unknown_kind_raises(kind: str) -> None:
    with pytest.raises(ValueError, match="unknown tool kind"):
        decide(
            mode=PermissionMode.DEFAULT,
            policy=ALLOW_POLICY,
            rules=[],
            origins=[],
            presets={},
            presets_source="config/permissions.yaml",
            tool_name="x",
            kind=kind,
            read_only=False,
            destructive=False,
            target=None,
        )


def test_contradictory_primitives_raise() -> None:
    with pytest.raises(ValueError, match="read_only AND destructive"):
        decide(
            mode=PermissionMode.DEFAULT,
            policy=ALLOW_POLICY,
            rules=[],
            origins=[],
            presets={},
            presets_source="config/permissions.yaml",
            tool_name="x",
            kind="read",
            read_only=True,
            destructive=True,
            target=None,
        )


def test_plan_allows_meta_and_refuses_agent() -> None:
    # meta/interactive are workspace-inert (the exit_plan_mode deadlock this
    # exemption exists to prevent); agent is NOT delegated from a plan.
    meta = call(PermissionMode.PLAN, ("todo_write", "meta", False, False, ""))
    assert (meta.effect, meta.layer) == (PermissionEffect.ALLOW, "attribute-default")
    ask = call(PermissionMode.PLAN, ("ask_user", "interactive", False, False, ""))
    assert ask.effect is PermissionEffect.ALLOW
    subagent = call(PermissionMode.PLAN, ("task", "agent", False, False, ""))
    assert (subagent.effect, subagent.layer) == (
        PermissionEffect.DENY,
        "attribute-default",
    )


def test_outcome_invariant_ref_iff_rule_layer() -> None:
    # Both directions of the invariant: the audit trail must never point at a
    # rule the deciding layer does not have, and never claim a mode answered
    # while still carrying a ref.
    with pytest.raises(ValueError, match="disagree"):
        ModeOutcome(
            effect=PermissionEffect.ALLOW,
            layer="rule",
            ref=None,
            evaluation=RuleEvaluation(winner=None, matches=()),
        )
    with pytest.raises(ValueError, match="disagree"):
        ModeOutcome(
            effect=PermissionEffect.ALLOW,
            layer="bypass",
            ref=PermissionRuleRef("config/permissions.yaml", 0),
            evaluation=RuleEvaluation(winner=None, matches=()),
        )
