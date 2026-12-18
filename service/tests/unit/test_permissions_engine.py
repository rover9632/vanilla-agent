"""T7.3: the engine — three paths end to end, provenance labels, isolation.

The composition itself (rules × modes) is proven by ``test_permissions_rules``
/ ``_types`` / ``_modes``; THIS file proves the seam: ``PermissionEngine``
turns a snapshot + a mode + a call into a ``PermissionResult`` and then a
``GateDecision`` the dispatcher can persist — the reason grammar an operator
reads, the ``file:line`` label T7.3's loader marks produce, the raises that
must propagate into the dispatcher's fail-closed branch, and the isolation
claim (no identity in, so none can leak).

Since T9.4 it also owns the other half of that isolation claim: a skill's
``allowed_tools`` declaration is not an input to authorization, so widening one
changes no decision.
"""

from __future__ import annotations

import ast
import dataclasses
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import BaseModel

from app.config.merge import Origin
from app.config.schema import (
    HookConfig,
    MCPConfig,
    PermissionMode,
    PermissionsConfig,
    PluginsConfig,
    Settings,
    SkillFrontmatter,
    ToolConfig,
)
from app.config.snapshot import ConfigSnapshot
from app.core.clock import DEFAULT_FAKE_START
from app.core.principal import Principal
from app.permissions.engine import PermissionEngine, project
from app.permissions.modes import ModePolicyError
from app.permissions.types import PermissionResult
from app.skills.frontmatter import SkillDoc
from app.skills.index import OPERATOR_ORIGIN, SkillEntry, SkillIndex
from app.tools.base import ToolKind, ToolSpec
from app.tools.dispatcher import GateDecision, PermissionAsk

ENGINE_PATH = Path(__file__).resolve().parents[2] / "app/permissions/engine.py"


class _Args(BaseModel):
    path: str | None = None


def skill_index(allowed_tools: list[str] | None) -> Any:
    """A one-skill index whose frontmatter declares ``allowed_tools`` (T9.4).

    Built by hand rather than by scanning a tree because the facts a skill carries are
    exactly the ones this test needs to vary; the paths exist only to satisfy
    :class:`~app.skills.frontmatter.SkillDoc`'s shape, and the engine's inability to
    reach them is the claim under test.
    """
    frontmatter = SkillFrontmatter(
        name="worker", description="a fixture skill", allowed_tools=allowed_tools
    )
    doc = SkillDoc(
        slug="worker",
        source="config/skills/worker/SKILL.md",
        directory=Path("config/skills/worker"),
        root=Path("config/skills"),
        frontmatter=frontmatter,
        body="step one\n",
        content_sha256="0" * 64,
    )
    return SkillIndex(entries=(SkillEntry(doc=doc, origin=OPERATOR_ORIGIN),))


def snapshot(
    *,
    rules: list[dict[str, Any]] | None = None,
    lines: list[int | None] | None = None,
    presets: dict[str, list[dict[str, Any]]] | None = None,
    disallow_bypass: bool = False,
    tools: ToolConfig | None = None,
) -> ConfigSnapshot:
    """A real ``ConfigSnapshot`` (validated models, aligned origins) with the
    rule provenance carrying T7.3 line marks — the way the loader produces
    them, hand-aligned so each case names its own lines."""
    payload: dict[str, Any] = {
        "policy": {"disallow_bypass": disallow_bypass},
        "rules": rules or [],
    }
    if presets:
        payload["mode_presets"] = presets
    perms = PermissionsConfig.model_validate(payload)
    origins = [
        Origin("config/permissions.yaml", i, lines[i] if lines else None)
        for i in range(len(perms.rules))
    ]
    return ConfigSnapshot(
        version=1,
        loaded_at=DEFAULT_FAKE_START,
        sources=(),
        settings=Settings.model_validate(
            {
                "provider": {
                    "base_url": "https://llm.example.com/v1",
                    "api_key": "sk-test-not-a-real-key",
                    "model_name": "m",
                }
            }
        ),
        tools=tools or ToolConfig(),
        permissions=perms,
        hooks=HookConfig(),
        mcp=MCPConfig(),
        plugins=PluginsConfig(),
        rule_origins=tuple(origins),
    )


def spec(
    name: str,
    kind: ToolKind,
    *,
    read_only: bool = False,
    destructive: bool = False,
    target: Any = "path",
) -> ToolSpec:
    def _target(args: Mapping[str, Any]) -> str | None:
        if callable(target):
            result: Any = target(args)
            return result if result is None or isinstance(result, str) else None
        value = args.get(target)
        return value if isinstance(value, str) else None

    return ToolSpec.builtin(
        name,
        f"the {name} fixture",
        _Args,
        kind,
        handler=None,
        read_only=read_only,
        destructive=destructive,
        permission_target=_target,
    )


def ctx(user: str = "user-1", thread: str = "thread-1") -> Any:
    """Any identity-shaped object.

    These cases inject no grant store, so the engine reads none of it (the
    isolation mechanism) — a namespace suffices and proves the point, where a
    real :class:`~app.tools.base.ToolContext` would only hide which fields
    matter. The store path needs ``principal.user_id``, so those cases use a
    real :class:`~app.core.principal.Principal` (``test_permissions_grants``).
    """
    return SimpleNamespace(principal=user, thread_id=thread, run_id="run-1")


READER = spec("read_file", ToolKind.READ, read_only=True)
BASH = spec("bash", ToolKind.EXEC, destructive=True, target="path")
WRITER = spec("write_file", ToolKind.WRITE, destructive=False)

# ---------------------------------------------------------------------------
# the three paths through one engine
# ---------------------------------------------------------------------------


async def test_allow_by_rule_reports_the_rule_but_not_its_address() -> None:
    engine = PermissionEngine(
        snapshot=snapshot(
            rules=[{"effect": "allow", "pattern": "read_file"}], lines=[22]
        ),
        mode=PermissionMode.DEFAULT,
    )
    result = engine.evaluate(ctx(), READER, {"path": "notes/a.txt"})
    assert result.decision.value == "allow"
    assert result.rule is not None and result.rule.label == "config/permissions.yaml:22"
    assert result.reason == "allowed by a configuration rule (pattern 'read_file')"
    decision = await engine.decide(ctx(), READER, {"path": "notes/a.txt"})
    assert decision == GateDecision(
        effect="allow",
        reason=result.reason,
        rule_source="config/permissions.yaml:22",
        grant_scope=None,
    )


async def test_allow_by_attribute_needs_no_rule() -> None:
    engine = PermissionEngine(snapshot=snapshot(), mode=PermissionMode.DEFAULT)
    result = engine.evaluate(ctx(), READER, {"path": "a"})
    assert (result.decision.value, result.rule) == ("allow", None)
    assert result.reason == ("read-only tool is allowed by default in default mode")


async def test_allow_by_attribute_names_the_attribute_not_the_kind() -> None:
    """``read_only`` and ``kind='read'`` are not the same fact, and the sentence has to say
    which one answered (T8.3's ``ask_user`` is the case that separates them).

    The engine's reason text is the only explanation of an allow that anyone will ever see
    in a trace, so a read-only *interactive* tool must not be described as a pre-approved
    file edit — which is what this sentence did before ``_reason`` was told about the
    attribute. The effect was already right; the sentence was a latent lie.
    """
    asker = spec(
        "ask_user", ToolKind.INTERACTIVE, read_only=True, target=lambda _a: None
    )
    for mode in (PermissionMode.DEFAULT, PermissionMode.PLAN):
        result = PermissionEngine(snapshot=snapshot(), mode=mode).evaluate(
            ctx(), asker, {}
        )
        assert result.decision.value == "allow", mode
        assert result.reason == (
            f"read-only tool is allowed by default in {mode.value} mode"
        )


async def test_ask_by_attribute_names_tool_kind_and_mode() -> None:
    engine = PermissionEngine(snapshot=snapshot(), mode=PermissionMode.DEFAULT)
    result = engine.evaluate(ctx(), BASH, {"path": "ls"})
    assert result.decision.value == "ask" and result.rule is None
    assert result.reason == ("bash (kind exec) requires approval in default mode")
    assert (await engine.decide(ctx(), BASH, {"path": "ls"})).effect == "ask"


async def test_deny_by_rule_quotes_pattern_and_note() -> None:
    engine = PermissionEngine(
        snapshot=snapshot(
            rules=[
                {
                    "effect": "deny",
                    "pattern": "bash(rm -rf *)",
                    "note": "递归删除永不执行",
                }
            ],
            lines=[16],
        ),
        mode=PermissionMode.DEFAULT,
    )
    result = engine.evaluate(ctx(), BASH, {"path": "rm -rf /"})
    assert result.decision.value == "deny"
    assert result.rule is not None and result.rule.label == "config/permissions.yaml:16"
    assert "pattern 'bash(rm -rf *)'" in result.reason
    assert "note: 递归删除永不执行" in result.reason


@pytest.mark.parametrize(
    ("rules", "mode", "tool", "args", "expected"),
    [
        (
            [{"effect": "deny", "pattern": "bash(rm -rf *)", "note": "永不执行"}],
            PermissionMode.DEFAULT,
            "bash",
            {"path": "rm -rf /"},
            "note: 永不执行",
        ),
        (
            [{"effect": "ask", "pattern": "bash(git *)"}],
            PermissionMode.DEFAULT,
            "bash",
            {"path": "git status"},
            "pattern 'bash(git *)'",
        ),
        (
            [{"effect": "allow", "pattern": "read_file"}],
            PermissionMode.DEFAULT,
            "read_file",
            {"path": "a"},
            "pattern 'read_file'",
        ),
        ([], PermissionMode.PLAN, "write_file", {"path": "a"}, "plan mode refuses"),
        ([], PermissionMode.PLAN, "todo_write", {}, "planning-safe in plan mode"),
        ([], PermissionMode.DEFAULT, "bash", {"path": "ls"}, "requires approval"),
        ([], PermissionMode.BYPASS, "bash", {"path": "ls"}, "bypass mode"),
        ([], PermissionMode.ACCEPT_EDITS, "write_file", {"path": "a"}, "pre-approved"),
    ],
)
def test_no_reason_shape_leaks_the_configuration_identity(
    rules: list[dict[str, Any]],
    mode: PermissionMode,
    tool: str,
    args: dict[str, Any],
    expected: str,
) -> None:
    """Every layer's sentence, checked against the §13-D6 boundary.

    The reason text is model-readable (the dispatcher copies it into the tool
    result), so it may name a mechanism, a pattern and a note, and may never name
    the file or a position in it — while the same call's ``rule.label`` still
    carries ``file:line`` for the audit column. The positive half (``expected``)
    is here because a fix that only deletes words would pass a negative test.
    """
    specs = {
        "bash": BASH,
        "read_file": READER,
        "write_file": WRITER,
        "todo_write": spec("todo_write", ToolKind.META, target=lambda _a: None),
    }
    engine = PermissionEngine(
        snapshot=snapshot(rules=rules, lines=[22] if rules else None),
        mode=mode,
    )
    result = engine.evaluate(ctx(), specs[tool], args)
    reason = result.reason
    assert expected in reason, reason
    for leak in ("config/", "permissions.yaml", ":22", "#0"):
        assert leak not in reason, f"{leak!r} in {reason!r}"
    if result.rule is not None:
        assert "permissions.yaml" in result.rule.label  # the column keeps it


async def test_ask_by_rule_quotes_pattern_and_note_never_the_line() -> None:
    engine = PermissionEngine(
        snapshot=snapshot(
            rules=[{"effect": "ask", "pattern": "bash(git *)"}], lines=[19]
        ),
        mode=PermissionMode.DEFAULT,
    )
    result = engine.evaluate(ctx(), BASH, {"path": "git status"})
    assert result.decision.value == "ask"
    # the pointer still exists for the audit column (T7.3), and the
    # sentence still explains the rule (T7.6) — those are now different
    # audiences, and this pair is the whole §13-D6 split in one test.
    assert result.rule is not None and result.rule.label == "config/permissions.yaml:19"
    assert result.reason == (
        "a configuration rule requires approval (pattern 'bash(git *)')"
    )
    assert "permissions.yaml" not in result.reason


# ---------------------------------------------------------------------------
# mode layers reached through the engine
# ---------------------------------------------------------------------------


async def test_plan_floor_refuses_write_despite_an_allow_rule() -> None:
    engine = PermissionEngine(
        snapshot=snapshot(
            rules=[{"effect": "allow", "pattern": "write_file"}], lines=[30]
        ),
        mode=PermissionMode.PLAN,
    )
    result = engine.evaluate(ctx(), WRITER, {"path": "a"})
    assert result.decision.value == "deny"
    # the floor answers, so NO rule is credited — the label must not imply one
    assert result.rule is None
    assert "plan floor outranks allow rules" in result.reason


async def test_bypass_downgrades_silence_and_keeps_rule_provenance() -> None:
    snap = snapshot(rules=[{"effect": "allow", "pattern": "read_file"}], lines=[22])
    engine = PermissionEngine(snapshot=snap, mode=PermissionMode.BYPASS)
    # silence (different tool) → bypass answered, no ref
    silent = engine.evaluate(ctx(), BASH, {"path": "whatever"})
    assert (silent.decision.value, silent.rule) == ("allow", None)
    assert silent.reason == "allowed by bypass mode"
    # a real allow rule still reports itself under bypass
    ruled = engine.evaluate(ctx(), READER, {"path": "a"})
    assert ruled.rule is not None and ruled.rule.label == "config/permissions.yaml:22"
    assert ruled.reason == "allowed by a configuration rule (pattern 'read_file')"


async def test_bypass_denies_hard() -> None:
    engine = PermissionEngine(
        snapshot=snapshot(rules=[{"effect": "deny", "pattern": "bash"}], lines=[9]),
        mode=PermissionMode.BYPASS,
    )
    result = engine.evaluate(ctx(), BASH, {"path": "anything"})
    assert result.decision.value == "deny"
    assert result.rule is not None and result.rule.label == "config/permissions.yaml:9"


async def test_reason_grammar_covers_every_attribute_default_branch() -> None:
    # The three sentences the attribute table can produce beyond the plain
    # read-only one — each is what an operator sees on an approval-less card,
    # so all three must exist and differ.
    plan_meta = PermissionEngine(
        snapshot=snapshot(), mode=PermissionMode.PLAN
    ).evaluate(ctx(), spec("todo_write", ToolKind.META, target=lambda _a: None), {})
    assert plan_meta.decision.value == "allow"
    assert "planning-safe in plan mode" in plan_meta.reason

    edits = PermissionEngine(
        snapshot=snapshot(), mode=PermissionMode.ACCEPT_EDITS
    ).evaluate(ctx(), WRITER, {"path": "a"})
    assert edits.decision.value == "allow"
    assert edits.reason == ("workspace file edits are pre-approved in acceptEdits mode")

    delegated = PermissionEngine(
        snapshot=snapshot(), mode=PermissionMode.PLAN
    ).evaluate(ctx(), spec("task", ToolKind.AGENT, target=lambda _a: None), {})
    assert delegated.decision.value == "deny"
    assert delegated.reason == "denied by plan defaults for kind agent"


def test_engine_exposes_the_run_mode() -> None:
    # T8.2's interrupt prompt renders mode beside the decision; the assembly
    # promised exactly one source for both objects.
    engine = PermissionEngine(snapshot=snapshot(), mode=PermissionMode.PLAN)
    assert engine.mode is PermissionMode.PLAN


# ---------------------------------------------------------------------------
# T8.4: the mode a call is composed under can be the thread's switched one
# ---------------------------------------------------------------------------


def pctx(user: str = "user-1", thread: str = "thread-1") -> Any:
    """Identity-shaped, with a real :class:`~app.core.principal.Principal`: reading the
    mode override needs ``principal.user_id``, which the plain-string ``ctx`` above
    deliberately does not carry (no store wired there ⇒ that field is never touched)."""
    return SimpleNamespace(principal=Principal(user), thread_id=thread, run_id="run-1")


def modes_store(mode: PermissionMode | None, *, generation: int = 1) -> Any:
    from app.permissions.thread_modes import ThreadModeStore

    store = ThreadModeStore()
    if mode is not None:
        store.set_mode(
            user_id="user-1", thread_id="thread-1", mode=mode, generation=generation
        )
    return store


async def test_an_override_into_plan_moves_ask_to_the_floor() -> None:
    """A ``default`` run on a thread the model switched into plan: writes are refused, not
    asked about — the same composition as a thread born in plan, reached a different way."""
    engine = PermissionEngine(
        snapshot=snapshot(),
        mode=PermissionMode.DEFAULT,
        thread_modes=modes_store(PermissionMode.PLAN),
    )
    result = engine.evaluate(pctx(), WRITER, {"path": "notes/a.txt"})
    assert (result.decision.value, result.mode) == ("deny", PermissionMode.PLAN)
    assert "plan mode refuses" in result.reason
    # …and the run's own promised mode is still readable: two facts, and a trace needs both.
    assert engine.mode is PermissionMode.DEFAULT


async def test_an_override_out_of_plan_lifts_the_floor_and_says_so_everywhere() -> None:
    """The acceptance case: plan → approved → the write tool is no longer floor-refused.

    The four readers of the mode (composition, sentence, result record, approval card) must
    all name the *effective* mode, or the card the user reads describes a rule that already
    stopped applying to them.
    """
    engine = PermissionEngine(
        snapshot=snapshot(),
        mode=PermissionMode.PLAN,
        thread_modes=modes_store(PermissionMode.DEFAULT),
    )
    result = engine.evaluate(pctx(), BASH, {"path": "ls"})
    assert (result.decision.value, result.mode) == ("ask", PermissionMode.DEFAULT)
    assert "requires approval in default mode" in result.reason
    decision = await engine.decide(pctx(), BASH, {"path": "ls"})
    assert decision.ask is not None
    assert decision.ask.mode == "default", decision.ask
    assert decision.ask == PermissionAsk(
        tool="bash",
        kind="exec",
        target="ls",
        mode="default",
        reason=result.reason,
        grant_pattern=None,
        suggested_grant="once",
    )


async def test_a_card_never_claims_the_birth_mode() -> None:
    """The regression this exists to prevent: ``PermissionAsk.mode`` was built from
    ``self._mode`` rather than from the decision, so every card after a switch said
    ``plan`` for a thread being enforced as something else.

    Asserted as the *negative* too (a plan-born thread overridden to acceptEdits) because
    the two directions fail differently: one would show a mode whose floor no longer
    applies, the other a mode whose pre-approval the user never got.
    """
    for override in (PermissionMode.DEFAULT, PermissionMode.ACCEPT_EDITS):
        engine = PermissionEngine(
            snapshot=snapshot(),
            mode=PermissionMode.PLAN,
            thread_modes=modes_store(override),
        )
        ask = (await engine.decide(pctx(), BASH, {"path": "ls"})).ask
        assert ask is not None and ask.mode == override.value, override
        assert "plan mode refuses" not in ask.reason


async def test_an_override_never_lifts_an_operator_deny() -> None:
    """The boundary T7.4 drew for grants, redrawn for modes: an approval changes which
    *mode* composes, and a ``deny`` rule answers inside every mode. An operator's "never"
    is not a tier a chat click can step over (§13-D6)."""
    for mode in PermissionMode:
        engine = PermissionEngine(
            snapshot=snapshot(rules=[{"effect": "deny", "pattern": "bash"}]),
            mode=PermissionMode.PLAN,
            thread_modes=modes_store(mode),
        )
        result = engine.evaluate(pctx(), BASH, {"path": "ls"})
        assert result.decision.value == "deny", mode
        assert result.rule is not None, mode


async def test_a_bypass_override_is_clamped_instead_of_enforced() -> None:
    """An entry naming bypass cannot come from this product (§13-D6 refuses it at the
    read), and the fallback must not raise either: the engine's own policy gate would turn
    a hand-written row into ``gate_error`` on every call, which is a loud way to say the
    quiet thing — clamp, then answer under the promised mode."""
    engine = PermissionEngine(
        snapshot=snapshot(disallow_bypass=False),
        mode=PermissionMode.DEFAULT,
        thread_modes=modes_store(PermissionMode.BYPASS),
    )
    result = engine.evaluate(pctx(), BASH, {"path": "ls"})
    assert (result.decision.value, result.mode) == ("ask", PermissionMode.DEFAULT)


async def test_an_override_from_another_generation_does_not_apply() -> None:
    """§13-D4 again: a reload moved the config, so the approval that predates it cannot
    be enforcing this run — the thread falls back to the mode its row names."""
    engine = PermissionEngine(
        snapshot=snapshot(),  # version 1
        mode=PermissionMode.PLAN,
        thread_modes=modes_store(PermissionMode.DEFAULT, generation=2),
    )
    result = engine.evaluate(pctx(), WRITER, {"path": "a"})
    assert (result.decision.value, result.mode) == ("deny", PermissionMode.PLAN)


async def test_no_store_wired_means_the_birth_mode_answers() -> None:
    """The default every existing case runs under, pinned as behavior rather than as an
    accident of the constructor's default."""
    engine = PermissionEngine(snapshot=snapshot(), mode=PermissionMode.PLAN)
    result = engine.evaluate(ctx(), WRITER, {"path": "a"})
    assert (result.decision.value, result.mode) == ("deny", PermissionMode.PLAN)


# ---------------------------------------------------------------------------
# the raises must propagate (dispatcher turns them into gate_error)
# ---------------------------------------------------------------------------


async def test_bypass_under_policy_raises_out_of_the_engine() -> None:
    engine = PermissionEngine(
        snapshot=snapshot(disallow_bypass=True), mode=PermissionMode.BYPASS
    )
    with pytest.raises(ModePolicyError):
        engine.evaluate(ctx(), READER, {"path": "a"})
    with pytest.raises(ModePolicyError):
        await engine.decide(ctx(), READER, {"path": "a"})


async def test_target_exception_propagates_not_invents() -> None:
    boom = spec("bash", ToolKind.EXEC, destructive=True, target=_raise)
    engine = PermissionEngine(snapshot=snapshot(), mode=PermissionMode.DEFAULT)
    with pytest.raises(RuntimeError, match="target exploded"):
        engine.evaluate(ctx(), boom, {"path": "x"})


def _raise(_args: Mapping[str, Any]) -> str:
    raise RuntimeError("target exploded")


# ---------------------------------------------------------------------------
# contract fields + isolation
# ---------------------------------------------------------------------------


async def test_ask_offers_once_when_no_store_is_injected() -> None:
    """T7.4 landed the producers; this engine has none of them.

    Without a store a session scope can never be honored, so an ask offers the
    one-shot scope and no pattern — ``grant_pattern`` staying ``None`` is what
    lets T8.2 render "approve this call" instead of "approve and remember".
    There is no longer a ``suggested_rule_yaml`` to assert on: T7.5 was cancelled
    rather than built (docs/plan.md §13-D6).
    """
    engine = PermissionEngine(
        snapshot=snapshot(rules=[{"effect": "ask", "pattern": "bash"}], lines=[5]),
        mode=PermissionMode.DEFAULT,
    )
    result = engine.evaluate(ctx(), BASH, {"path": "x"})
    assert result.decision.value == "ask"
    assert result.suggested_grant == "once"
    assert result.grant_pattern is None
    assert result.mode is PermissionMode.DEFAULT
    assert (await engine.decide(ctx(), BASH, {"path": "x"})).grant_scope is None


async def test_identity_cannot_leak_into_the_decision() -> None:
    """Two callers, two threads, one engine: byte-identical results.

    T7.4 made ``ctx`` readable, but only by the grant lookup — and this engine
    has no store, so the rule/mode layers are still a pure function of
    (snapshot, mode, spec, args) and the deny below answers both principals
    alike. The other half of the claim (a *live* grant never crosses a
    user/thread boundary) needs a store, so it lives in
    ``test_permissions_grants.py``.
    """
    engine = PermissionEngine(
        snapshot=snapshot(
            rules=[{"effect": "deny", "pattern": "bash(rm -rf *)"}], lines=[16]
        ),
        mode=PermissionMode.DEFAULT,
    )
    a = engine.evaluate(ctx("u1", "t1"), BASH, {"path": "rm -rf /"})
    b = engine.evaluate(ctx("u2", "t2"), BASH, {"path": "rm -rf /"})
    assert a == b  # frozen dataclass equality across every field
    assert isinstance(a, PermissionResult)
    assert (await engine.decide(ctx("u1", "t1"), BASH, {"path": "rm -rf /"})) == (
        await engine.decide(ctx("u2", "t2"), BASH, {"path": "rm -rf /"})
    )


async def test_preset_rules_answer_with_their_composed_label() -> None:
    # mode_presets have no line marks (documented degradation): the label is
    # still unique and points at the preset list, not at an operator line.
    engine = PermissionEngine(
        snapshot=snapshot(presets={"default": [{"effect": "deny", "pattern": "bash"}]}),
        mode=PermissionMode.DEFAULT,
    )
    result = engine.evaluate(ctx(), BASH, {"path": "ls"})
    assert result.decision.value == "deny"
    assert result.rule is not None
    assert result.rule.label == ("config/permissions.yaml:mode_presets[default]#0")


def test_project_covers_the_whole_effect_vocabulary() -> None:
    # GateDecision's Literal and PermissionEffect must agree; project is the
    # only bridge, so one unmapped effect would KeyError at the seam instead
    # of compiling — this makes the mismatch a unit failure.
    from app.config.schema import PermissionEffect

    for effect, wire in [
        (PermissionEffect.ALLOW, "allow"),
        (PermissionEffect.ASK, "ask"),
        (PermissionEffect.DENY, "deny"),
    ]:
        ask = (
            PermissionAsk(
                tool="bash", kind="exec", target="ls", mode="default", reason="r"
            )
            if effect is PermissionEffect.ASK
            else None
        )
        gate = project(
            PermissionResult(
                decision=effect,
                rule=None,
                mode=PermissionMode.DEFAULT,
                reason="r",
            ),
            ask=ask,
        )
        assert gate.effect == wire
        # T8.2's pairing, asserted from the seam rather than trusted: a projection that
        # could carry an ask with no question would be an approval dialog with nothing in
        # it, and GateDecision.__post_init__ is the only thing standing between.
        assert gate.ask is ask
    with pytest.raises(ValueError):
        project(
            PermissionResult(
                decision=PermissionEffect.ASK,
                rule=None,
                mode=PermissionMode.DEFAULT,
                reason="r",
            )
        )


# ---------------------------------------------------------------------------
# guard: the engine's own edges
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# T9.4: a skill declaration is not an input to authorization
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "declaration",
    [
        None,  # inherit
        [],  # "asks for nothing"
        ["read_file"],  # narrower than the run
        ["bash", "write_file", "delete_file"],  # WIDER than the run — the attack shape
        ["task"],  # enabled: false in the default catalog
        ["no_such_tool"],  # nonsense the boot path now refuses (§8.5)
    ],
)
async def test_a_skill_declaration_moves_no_permission_decision(
    declaration: list[str] | None,
) -> None:
    """The behavioural half of "不允许声明式绕过权限引擎" (§8.5, T9.4).

    ``allowed_tools`` is a sentence in the prompt (``skill_load`` renders it as "it asks
    for these tools", and the wording is deliberate); the engine is the only authorizer.
    Feeding it a skill that claims write access must change nothing at all — not the
    effect, not the reason, not which rule answered — because a declaration that could
    widen a permission would be a config file granting permission, which is the one thing
    §8.5 forbids. The static twin of this case lives in ``test_skills_index.py`` (no
    import, no ``.skills`` read, no ``allowed_tools`` string anywhere in
    :mod:`app.permissions`); this one survives someone wiring the field through a dict.
    """
    plain = snapshot(rules=[{"effect": "ask", "pattern": "bash"}], lines=[3])
    declared = dataclasses.replace(plain, skills=skill_index(declaration))

    for mode in (PermissionMode.DEFAULT, PermissionMode.PLAN):
        quiet = PermissionEngine(snapshot=plain, mode=mode)
        loud = PermissionEngine(snapshot=declared, mode=mode)
        for tool, args in (
            (READER, {"path": "a.txt"}),
            (BASH, {"path": "rm -rf /"}),
            (WRITER, {"path": "out.txt"}),
        ):
            first = quiet.evaluate(ctx(), tool, args)
            second = loud.evaluate(ctx(), tool, args)
            assert first == second, (mode.value, tool.name, declaration)


def test_engine_does_not_reach_into_the_loop_or_api_layers() -> None:
    """engine.py implements a seam defined by app.tools — importing upward
    (app.agent/app.api/app.db) would let the gate start summoning the world it
    is supposed to answer with data only. ``app.skills`` is in that list for the
    reason T9.4 states: the authorizer must not be able to read a declaration."""
    tree = ast.parse(ENGINE_PATH.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    offenders = {
        m
        for m in imported
        if m.startswith(("app.agent", "app.api", "app.db", "app.sandbox", "app.skills"))
    }
    assert not offenders, f"engine reached upward: {offenders}"


# ---------------------------------------------------------------------------
# T15.2: the fetch gate projected into the rule layer (ADR-017)
# ---------------------------------------------------------------------------


FETCH = spec("http_fetch", ToolKind.NETWORK, target="host")


def fetch_tools(**entry: Any) -> ToolConfig:
    return ToolConfig.model_validate(
        {"tools": {"http_fetch": {"enabled": True, **entry}}}
    )


def fetch_call(host: str = "docs.example.com") -> dict[str, Any]:
    return {"host": host}


async def test_allowlisted_host_passes_card_exempt_with_its_own_provenance() -> None:
    engine = PermissionEngine(
        snapshot=snapshot(tools=fetch_tools(allowed_domains=["docs.example.com"])),
        mode=PermissionMode.DEFAULT,
    )
    result = engine.evaluate(ctx(), FETCH, fetch_call())
    assert result.decision.value == "allow"
    # Rule-layer provenance, tools.yaml-namespaced: the audit label says which
    # knob answered, and no prompt or CLI ever lists this as an operator rule.
    assert result.rule is not None
    assert result.rule.label == "config/tools.yaml:http_fetch.allowed_domains#0"


async def test_wildcard_entry_exempts_apex_and_subdomains_alike() -> None:
    """The projection's two-shape rule (schema docstring): the list's `*.`
    includes the apex, the rule grammar's suffix star does not — so both are
    synthesized, and "card-exempt" matches "fetchable" host for host."""
    engine = PermissionEngine(
        snapshot=snapshot(tools=fetch_tools(allowed_domains=["*.docs.example.com"])),
        mode=PermissionMode.DEFAULT,
    )
    for host in ("docs.example.com", "cdn.docs.example.com"):
        result = engine.evaluate(ctx(), FETCH, fetch_call(host))
        assert result.decision.value == "allow", host
    # A lookalike suffix is neither fetchable nor exempt — one gate, one set.
    assert (
        engine.evaluate(
            ctx(), FETCH, fetch_call("evil-docs.example.com")
        ).decision.value
        == "ask"
    )


async def test_unlisted_host_asks_then_a_session_grant_exempts_it() -> None:
    """The full ask-mode chain the plan's e2e line names, closed at the seam
    that makes the decision: first call asks and offers to remember the host;
    after the user's session approval is minted, the SAME engine lets the next
    call through on the grant (provenance `granted`, not a rule) — this is what
    "批一次同 host 免问" means, and it is unmodified by the projection."""
    from app.permissions.grants import SessionGrantStore

    grants = SessionGrantStore()
    engine = PermissionEngine(
        snapshot=snapshot(tools=fetch_tools(allowed_domains=["docs.example.com"])),
        mode=PermissionMode.DEFAULT,
        grants=grants,
    )
    first = engine.evaluate(pctx(), FETCH, fetch_call("other.example.org"))
    assert first.decision.value == "ask"
    assert first.suggested_grant == "session"
    assert first.grant_pattern == "http_fetch(other.example.org)"

    grants.grant(
        user_id="user-1",
        thread_id="thread-1",
        pattern=first.grant_pattern,
        generation=1,  # the test snapshot is version 1 (invariant #6's key)
    )
    second = engine.evaluate(pctx(), FETCH, fetch_call("other.example.org"))
    assert second.decision.value == "allow"
    assert second.granted is True
    assert second.rule is None  # the grant, not a synthesized rule, answered
    assert "session grant" in second.reason
    # A DIFFERENT unlisted host still asks — the grant is per-host, not per-tool.
    assert (
        engine.evaluate(pctx(), FETCH, fetch_call("yetanother.org")).decision.value
        == "ask"
    )


async def test_denied_host_refuses_over_an_operators_allow_rule() -> None:
    """denied_domains is the hard list: effect precedence (deny > allow) makes
    even the operator's own allow line for that host lose — which is the plan's
    "优先级最高" stated as a composition fact, not a special case."""
    engine = PermissionEngine(
        snapshot=snapshot(
            rules=[{"effect": "allow", "pattern": "http_fetch(blocked.example)"}],
            tools=fetch_tools(denied_domains=["blocked.example"]),
        ),
        mode=PermissionMode.DEFAULT,
    )
    result = engine.evaluate(ctx(), FETCH, fetch_call("blocked.example"))
    assert result.decision.value == "deny"
    assert result.rule is not None
    assert result.rule.label == "config/tools.yaml:http_fetch.denied_domains#0"


async def test_denied_host_refuses_in_bypass_mode_too() -> None:
    """The bypass downgrade lives below the rule layer; an operator deny —
    authored or synthesized — stays hard in every mode (modes.py's own claim,
    here pinned for the derived rules as well)."""
    engine = PermissionEngine(
        snapshot=snapshot(tools=fetch_tools(denied_domains=["blocked.example"])),
        mode=PermissionMode.BYPASS,
    )
    result = engine.evaluate(ctx(), FETCH, fetch_call("blocked.example"))
    assert result.decision.value == "deny"


async def test_operator_ask_rule_outranks_the_synthesized_exemption() -> None:
    """名单免卡，但规则更响: an ask the operator wrote beats the projection's
    allow (effect precedence), and the reporting ref is the operator's line."""
    engine = PermissionEngine(
        snapshot=snapshot(
            rules=[{"effect": "ask", "pattern": "http_fetch(docs.example.com)"}],
            lines=[41],
            tools=fetch_tools(allowed_domains=["docs.example.com"]),
        ),
        mode=PermissionMode.DEFAULT,
    )
    result = engine.evaluate(ctx(), FETCH, fetch_call())
    assert result.decision.value == "ask"
    assert result.rule is not None and result.rule.label == "config/permissions.yaml:41"


async def test_plan_floor_still_refuses_an_exempted_host() -> None:
    """The plan floor outranks allow rules alike — card-exemption never buys a
    fetch inside planning."""
    engine = PermissionEngine(
        snapshot=snapshot(tools=fetch_tools(allowed_domains=["docs.example.com"])),
        mode=PermissionMode.PLAN,
    )
    result = engine.evaluate(ctx(), FETCH, fetch_call())
    assert result.decision.value == "deny"


async def test_deny_posture_leaves_the_engine_decisions_untouched() -> None:
    """``unlisted: deny`` adds nothing at this layer: exempt hosts still pass
    card-free, everything else still asks — the refusal is the handler's, and
    the old posture's card-then-refuse shape survives byte for byte (ADR-017)."""
    engine = PermissionEngine(
        snapshot=snapshot(
            tools=fetch_tools(allowed_domains=["docs.example.com"], unlisted="deny")
        ),
        mode=PermissionMode.DEFAULT,
    )
    assert engine.evaluate(ctx(), FETCH, fetch_call()).decision.value == "allow"
    assert (
        engine.evaluate(ctx(), FETCH, fetch_call("x.example.org")).decision.value
        == "ask"
    )


async def test_projection_does_not_pollute_the_published_rule_list() -> None:
    """§13-D6's audience split: the snapshot's operator rules (what prompts and
    CLIs render) never gain a synthesized line; only the engine sees them."""
    snap = snapshot(
        rules=[{"effect": "deny", "pattern": "http_fetch"}],
        tools=fetch_tools(allowed_domains=["docs.example.com"]),
    )
    assert len(snap.permissions.rules) == 1
    assert len(snap.rule_origins) == 1
    # And the operator's blanket deny beats the exemption (deny > allow).
    engine = PermissionEngine(snapshot=snap, mode=PermissionMode.DEFAULT)
    assert engine.evaluate(ctx(), FETCH, fetch_call()).decision.value == "deny"


async def test_fetch_projection_is_inert_for_other_tools() -> None:
    """The synthesized patterns are all ``http_fetch(...)``; a bash call under
    the same snapshot must compose exactly as if the knob had never been set."""
    tools = fetch_tools(allowed_domains=["docs.example.com"])
    plain = PermissionEngine(snapshot=snapshot(), mode=PermissionMode.DEFAULT)
    gated = PermissionEngine(
        snapshot=snapshot(tools=tools), mode=PermissionMode.DEFAULT
    )
    a = plain.evaluate(ctx(), BASH, {"path": "ls"})
    b = gated.evaluate(ctx(), BASH, {"path": "ls"})
    assert a.decision is b.decision and a.reason == b.reason
