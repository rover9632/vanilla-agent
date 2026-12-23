"""T7.4: the in-process session-grant store, and the ask it can downgrade.

Three claims, tested separately because they fail separately:

1. **The store is mechanism** — ``(user, thread, pattern) → live under this
   config generation``, matched with the *rule* grammar so the two cannot drift.
2. **The engine applies it to ``ask`` and nothing else** — the security headline
   of M7's permission layer: an approval in a chat window can never outrank an
   operator's ``deny`` or plan mode's floor (§8's "权限自批" row).
3. **Nothing outside the process can write one** — no persistence (an AST guard
   on the module's imports) and no HTTP surface (the endpoint inventory is a
   pinned closed list; a new write route is a deliberate edit, not a surprise).

Builders mirror ``test_permissions_engine.py`` rather than importing it: the
repo's test modules own their own construction (seven ``ConfigSnapshot``
builders already live in ``tests/unit/``), and these cases need a real
:class:`~app.core.principal.Principal` because T7.4 is the first slice that
reads identity.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Mapping
from dataclasses import fields
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import BaseModel

from app.config.merge import Origin
from app.config.schema import (
    HookConfig,
    MCPConfig,
    PermissionEffect,
    PermissionMode,
    PermissionsConfig,
    PluginsConfig,
    Settings,
    ToolConfig,
)
from app.config.snapshot import ConfigSnapshot
from app.core.clock import DEFAULT_FAKE_START
from app.core.principal import Principal
from app.permissions.engine import PermissionEngine, project
from app.permissions.grants import (
    SessionGrant,
    SessionGrantStore,
    covers,
    grantable_pattern,
)
from app.permissions.rules import PatternSyntaxError
from app.permissions.types import PermissionResult
from app.tools.base import ToolKind, ToolSpec

APP_ROOT = Path(__file__).resolve().parents[2] / "app"
GRANTS_PATH = APP_ROOT / "permissions/grants.py"
API_DIR = APP_ROOT / "api"

USER_A = "11111111-1111-1111-1111-111111111111"
USER_B = "22222222-2222-2222-2222-222222222222"
GEN = 1


class _Args(BaseModel):
    path: str | None = None


def snapshot(
    *, rules: list[dict[str, Any]] | None = None, version: int = GEN
) -> ConfigSnapshot:
    perms = PermissionsConfig.model_validate(
        {"policy": {"disallow_bypass": False}, "rules": rules or []}
    )
    return ConfigSnapshot(
        version=version,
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
        tools=ToolConfig(),
        permissions=perms,
        hooks=HookConfig(),
        mcp=MCPConfig(),
        plugins=PluginsConfig(),
        rule_origins=tuple(
            Origin("config/permissions.yaml", i, line=10 + i)
            for i in range(len(perms.rules))
        ),
    )


def spec(name: str, kind: ToolKind, *, target: str | None = "path") -> ToolSpec:
    def _target(args: Mapping[str, Any]) -> str | None:
        value = args.get(target) if target else None
        return value if isinstance(value, str) else None

    return ToolSpec.builtin(
        name,
        f"the {name} fixture",
        _Args,
        kind,
        handler=None,
        destructive=kind is ToolKind.EXEC,
        permission_target=_target if target else None,
    )


def ctx(user: str = USER_A, thread: str = "thread-1") -> Any:
    """Identity-shaped, but with the real ``Principal``: T7.4's lookup reads
    ``principal.user_id`` the way :mod:`app.tools.builtin.shell` keys its
    per-thread ``cd`` (both are ``(user, thread)`` process state)."""
    return SimpleNamespace(principal=Principal(user), thread_id=thread, run_id="run-1")


BASH = spec("bash", ToolKind.EXEC)
WRITER = spec("write_file", ToolKind.WRITE)
READER = spec("read_file", ToolKind.READ)
NAMELESS = spec("todo_write", ToolKind.META, target=None)


def store(**kw: Any) -> SessionGrantStore:
    return SessionGrantStore(**kw)


# ---------------------------------------------------------------------------
# 1. the store: grammar-shaped matching, and the boundaries of the key
# ---------------------------------------------------------------------------


def test_exact_grant_covers_that_call_and_no_other() -> None:
    grants = store()
    grants.grant(
        user_id=USER_A, thread_id="thread-1", pattern="bash(git status)", generation=GEN
    )
    hit = grants.match(
        user_id=USER_A,
        thread_id="thread-1",
        tool_name="bash",
        target="git status",
        generation=GEN,
    )
    assert hit is not None and hit.pattern == "bash(git status)"
    # An exact principal is exact: the flag added, the word split, nothing.
    assert (
        grants.match(
            user_id=USER_A,
            thread_id="thread-1",
            tool_name="bash",
            target="git status -s",
            generation=GEN,
        )
        is None
    )


def test_prefix_grant_covers_the_family_the_pattern_spells() -> None:
    grants = store()
    grants.grant(
        user_id=USER_A, thread_id="thread-1", pattern="bash(git *)", generation=GEN
    )
    covered = grants.match(
        user_id=USER_A,
        thread_id="thread-1",
        tool_name="bash",
        target="git commit -m x",
        generation=GEN,
    )
    assert covered is not None
    # T7.1's star semantics, inherited rather than re-decided here: the space
    # is part of the prefix, so `gitstatus` and bare `git` are NOT covered.
    for target in ("gitstatus", "git"):
        assert (
            grants.match(
                user_id=USER_A,
                thread_id="thread-1",
                tool_name="bash",
                target=target,
                generation=GEN,
            )
            is None
        )


def test_coverage_is_per_grant_not_a_union_of_grants() -> None:
    """One call is covered by ONE pattern, the same way one allow rule must
    cover a chain by itself: the rules layer never unions two allow rules
    either (T7.1's all-candidates rule), so grants do not start doing it."""
    grants = store()
    chained = "git status; rm -rf /"
    grants.grant(
        user_id=USER_A, thread_id="thread-1", pattern="bash(git *)", generation=GEN
    )
    assert (
        grants.match(
            user_id=USER_A,
            thread_id="thread-1",
            tool_name="bash",
            target=chained,
            generation=GEN,
        )
        is None
    )
    # A second grant covers the other segment; together they still answer
    # nothing, and the exact chain spelling is dead on arrival (it matches no
    # candidate) — which is why `grantable_pattern` refuses to offer it.
    grants.grant(
        user_id=USER_A, thread_id="thread-1", pattern="bash(rm -rf *)", generation=GEN
    )
    grants.grant(
        user_id=USER_A, thread_id="thread-1", pattern=f"bash({chained})", generation=GEN
    )
    assert (
        grants.match(
            user_id=USER_A,
            thread_id="thread-1",
            tool_name="bash",
            target=chained,
            generation=GEN,
        )
        is None
    )
    # A bare-name grant does cover it: it matched on the tool, candidates and
    # all — the widest shape the grammar allows, and reachable only by the
    # operator's own ask rule or an explicit approval of that string.
    grants.grant(user_id=USER_A, thread_id="thread-1", pattern="bash", generation=GEN)
    hit = grants.match(
        user_id=USER_A,
        thread_id="thread-1",
        tool_name="bash",
        target=chained,
        generation=GEN,
    )
    assert hit is not None and hit.pattern == "bash"


def test_bare_name_grant_covers_every_call_including_a_target_less_one() -> None:
    grants = store()
    grants.grant(user_id=USER_A, thread_id="thread-1", pattern="bash", generation=GEN)
    for target in ("ls", None):
        assert (
            grants.match(
                user_id=USER_A,
                thread_id="thread-1",
                tool_name="bash",
                target=target,
                generation=GEN,
            )
            is not None
        )


def test_principal_grant_never_matches_a_target_less_call() -> None:
    grants = store()
    grants.grant(
        user_id=USER_A, thread_id="thread-1", pattern="write_file(a.py)", generation=GEN
    )
    assert (
        grants.match(
            user_id=USER_A,
            thread_id="thread-1",
            tool_name="write_file",
            target=None,
            generation=GEN,
        )
        is None
    )


def test_namespace_pattern_matches_mcp_tools() -> None:
    grants = store()
    grants.grant(
        user_id=USER_A, thread_id="thread-1", pattern="mcp__srv__*", generation=GEN
    )
    assert (
        grants.match(
            user_id=USER_A,
            thread_id="thread-1",
            tool_name="mcp__srv__echo",
            target=None,
            generation=GEN,
        )
        is not None
    )
    assert (
        grants.match(
            user_id=USER_A,
            thread_id="thread-1",
            tool_name="mcp__other__echo",
            target=None,
            generation=GEN,
        )
        is None
    )


def test_grants_do_not_cross_users_or_threads() -> None:
    grants = store()
    grants.grant(
        user_id=USER_A, thread_id="thread-1", pattern="bash(git *)", generation=GEN
    )
    for user, thread in ((USER_B, "thread-1"), (USER_A, "thread-2")):
        assert (
            grants.match(
                user_id=user,
                thread_id=thread,
                tool_name="bash",
                target="git status",
                generation=GEN,
            )
            is None
        )


def test_new_generation_invalidates_and_prunes_on_sight() -> None:
    """§13-D4: a ``SIGHUP`` ends every approval, with no hook to remember.

    The prune is what makes this a *bound* and not a tombstone: an entry that
    can never match again is dropped the first time anything looks at its
    thread, so a long-lived process does not accumulate dead grants.
    """
    grants = store()
    grants.grant(
        user_id=USER_A, thread_id="thread-1", pattern="bash(git *)", generation=GEN
    )
    assert len(grants) == 1
    assert (
        grants.match(
            user_id=USER_A,
            thread_id="thread-1",
            tool_name="bash",
            target="git status",
            generation=GEN + 1,
        )
        is None
    )
    assert len(grants) == 0 and grants.observed_threads() == 0


def test_regranting_a_pattern_updates_it_instead_of_stacking() -> None:
    grants = store()
    grants.grant(
        user_id=USER_A, thread_id="thread-1", pattern="bash(git *)", generation=1
    )
    grants.grant(
        user_id=USER_A, thread_id="thread-1", pattern="bash(git *)", generation=2
    )
    assert len(grants) == 1
    assert (
        grants.match(
            user_id=USER_A,
            thread_id="thread-1",
            tool_name="bash",
            target="git status",
            generation=2,
        )
        is not None
    )

    # Re-affirming also spares a pattern from eviction: an updated dict key
    # keeps its original position, so the store moves it to the end on purpose.
    tight = store(max_patterns_per_thread=2)
    for pattern in ("bash(a)", "bash(b)"):
        tight.grant(user_id=USER_A, thread_id="t", pattern=pattern, generation=GEN)
    tight.grant(user_id=USER_A, thread_id="t", pattern="bash(a)", generation=GEN)
    tight.grant(user_id=USER_A, thread_id="t", pattern="bash(c)", generation=GEN)
    assert len(tight) == 2
    for target, present in (("a", True), ("b", False), ("c", True)):
        found = tight.match(
            user_id=USER_A,
            thread_id="t",
            tool_name="bash",
            target=target,
            generation=GEN,
        )
        assert (found is not None) is present, target


def test_malformed_pattern_is_refused_at_the_write() -> None:
    """A grant that cannot match anything is worse than a refused approval:
    it reads as remembered and behaves as never-asked-again-by-nobody."""
    grants = store()
    with pytest.raises(PatternSyntaxError):
        grants.grant(
            user_id=USER_A,
            thread_id="thread-1",
            pattern="bash(git * push)",
            generation=GEN,
        )
    with pytest.raises(PatternSyntaxError):
        grants.grant(user_id=USER_A, thread_id="thread-1", pattern="*", generation=GEN)
    assert len(grants) == 0


@pytest.mark.parametrize("name", ["user_id", "thread_id"])
def test_empty_identity_segments_are_refused(name: str) -> None:
    # The key IS the security boundary; an empty segment would collide across
    # principals, so a blank identity is refused on both verbs.
    grants = store()
    bad = {"user_id": USER_A, "thread_id": "thread-1"}
    bad[name] = "  "
    with pytest.raises(ValueError, match=name):
        grants.grant(pattern="bash", generation=GEN, **bad)
    with pytest.raises(ValueError, match=name):
        grants.match(tool_name="bash", target=None, generation=GEN, **bad)


def test_threads_and_patterns_are_both_bounded() -> None:
    threads = store(max_threads=2)
    for i in range(3):
        threads.grant(
            user_id=USER_A, thread_id=f"t{i}", pattern="bash(git *)", generation=GEN
        )
    assert threads.observed_threads() == 2
    assert (
        threads.match(
            user_id=USER_A,
            thread_id="t0",
            tool_name="bash",
            target="git status",
            generation=GEN,
        )
        is None
    )

    patterns = store(max_patterns_per_thread=2)
    for pattern in ("bash(a)", "bash(b)", "bash(c)"):
        patterns.grant(user_id=USER_A, thread_id="t1", pattern=pattern, generation=GEN)
    assert len(patterns) == 2
    assert (
        patterns.match(
            user_id=USER_A,
            thread_id="t1",
            tool_name="bash",
            target="a",
            generation=GEN,
        )
        is None
    )
    for target in ("b", "c"):
        assert (
            patterns.match(
                user_id=USER_A,
                thread_id="t1",
                tool_name="bash",
                target=target,
                generation=GEN,
            )
            is not None
        )


def test_earliest_covering_grant_is_the_one_reported() -> None:
    # Several grants can cover one call; the answer is the same either way, so
    # what gets reported is the first the user gave (no invented specificity).
    grants = store()
    grants.grant(
        user_id=USER_A, thread_id="t1", pattern="bash(git status)", generation=GEN
    )
    grants.grant(user_id=USER_A, thread_id="t1", pattern="bash(git *)", generation=GEN)
    hit = grants.match(
        user_id=USER_A,
        thread_id="t1",
        tool_name="bash",
        target="git status",
        generation=GEN,
    )
    assert hit is not None and hit.pattern == "bash(git status)"


def test_miss_on_an_unknown_thread_stores_nothing() -> None:
    grants = store()
    assert (
        grants.match(
            user_id=USER_A,
            thread_id="ghost",
            tool_name="bash",
            target="ls",
            generation=GEN,
        )
        is None
    )
    assert grants.observed_threads() == 0 and len(grants) == 0


def test_store_bounds_are_validated_at_construction() -> None:
    with pytest.raises(ValueError, match="max_threads"):
        SessionGrantStore(max_threads=0)
    with pytest.raises(ValueError, match="max_patterns_per_thread"):
        SessionGrantStore(max_patterns_per_thread=0)


def test_forget_thread_and_clear() -> None:
    grants = store()
    grants.grant(user_id=USER_A, thread_id="t1", pattern="bash", generation=GEN)
    grants.grant(user_id=USER_A, thread_id="t2", pattern="bash", generation=GEN)
    assert grants.forget_thread(user_id=USER_A, thread_id="t1") is True
    assert grants.forget_thread(user_id=USER_A, thread_id="t1") is False
    assert len(grants) == 1
    assert grants.clear() == 1
    assert len(grants) == 0


def test_grant_record_is_the_key_and_nothing_else() -> None:
    # No timestamp field on purpose (§13-D4): the store has no TTL to read.
    grant = SessionGrant(user_id=USER_A, thread_id="t1", pattern="bash", generation=GEN)
    assert grant.generation == GEN
    assert {f.name for f in fields(grant)} == {
        "user_id",
        "thread_id",
        "pattern",
        "generation",
    }


# ---------------------------------------------------------------------------
# 2. the offerable scope: what a session approval can be spelled as
# ---------------------------------------------------------------------------


def test_grantable_pattern_spells_the_exact_call() -> None:
    assert grantable_pattern("bash", "git status") == "bash(git status)"
    assert grantable_pattern("write_file", "src/a.py") == "write_file(src/a.py)"
    # Parentheses inside the target are text, not structure (T7.1's no-escape
    # grammar): the principal runs from the first '(' to the last ')'. The
    # spelling must survive, so the grantable path is `git commit -m ...`
    # (a quoted paren is one bashlex command) not `echo $(date)` (a real
    # substitution decomposes into candidates — see below).
    assert (
        grantable_pattern("bash", "git commit -m 'fix (ui)'")
        == "bash(git commit -m 'fix (ui)')"
    )
    # A target with an executable substitution decomposes (the inner command
    # is its own candidate), so no exact pattern can cover it — the engine
    # offers once-only. Same class as a `;` chain, but reached through the
    # AST rather than the operator split.
    assert grantable_pattern("bash", "echo $(date)") is None


@pytest.mark.parametrize(
    ("tool", "target"),
    [
        # No principal to narrow by: a bare-name grant would bless the tool.
        ("todo_write", None),
        ("todo_write", ""),
        # A middle star is not expressible — glob's own pattern target.
        ("glob", "**/*.py"),
        # A lone star is the match-anything shape the grammar refuses.
        ("bash", "*"),
        # Longer than a pattern may be: a payload, not an approval.
        ("bash", "x" * 600),
    ],
)
def test_grantable_pattern_refuses_what_the_grammar_refuses(
    tool: str, target: str | None
) -> None:
    assert grantable_pattern(tool, target) is None


# ---------------------------------------------------------------------------
# 3. the engine: ask downgrades, deny does not
# ---------------------------------------------------------------------------


def engine_with(
    grants: SessionGrantStore | None,
    *,
    rules: list[dict[str, Any]] | None = None,
    mode: PermissionMode = PermissionMode.DEFAULT,
    version: int = GEN,
) -> PermissionEngine:
    return PermissionEngine(
        snapshot=snapshot(rules=rules, version=version), mode=mode, grants=grants
    )


def test_rule_ask_with_a_live_grant_becomes_allow() -> None:
    grants = store()
    grants.grant(
        user_id=USER_A, thread_id="thread-1", pattern="bash(git *)", generation=GEN
    )
    engine = engine_with(
        grants, rules=[{"effect": "ask", "pattern": "bash(git *)"}], version=GEN
    )
    result = engine.evaluate(ctx(), BASH, {"path": "git status"})
    assert result.decision is PermissionEffect.ALLOW
    assert result.granted is True
    assert result.grant_pattern == "bash(git *)"
    assert result.suggested_grant is None  # nothing left to offer
    # The asking rule survives the downgrade: `rule_source` says what asked,
    # `grant_scope` says who answered (§6 — two facts, two columns).
    assert result.rule is not None and result.rule.label == "config/permissions.yaml:10"
    assert result.reason == "session grant 'bash(git *)' answers this call's ask"
    assert (
        "permissions.yaml" not in result.reason
    )  # §13-D6: address stays in the column


def test_mode_default_ask_with_a_live_grant_becomes_allow() -> None:
    grants = store()
    grants.grant(
        user_id=USER_A, thread_id="thread-1", pattern="bash(ls)", generation=GEN
    )
    engine = engine_with(grants)  # no rules: the attribute table asks
    result = engine.evaluate(ctx(), BASH, {"path": "ls"})
    assert result.decision is PermissionEffect.ALLOW
    assert result.rule is None
    assert (
        result.reason
        == "session grant 'bash(ls)' covers this exec call in default mode"
    )


def test_project_reports_the_session_scope() -> None:
    grants = store()
    grants.grant(user_id=USER_A, thread_id="thread-1", pattern="bash", generation=GEN)
    engine = engine_with(grants)
    decision = project(engine.evaluate(ctx(), BASH, {"path": "rm -rf /"}))
    assert decision.effect == "allow"
    assert decision.grant_scope == "session"


def test_grant_sentence_names_the_wider_rule_only_when_it_differs() -> None:
    """A narrow grant answering a wide ask: the rule's own pattern is the extra
    fact worth saying. When they are equal (the usual case, since the engine
    offers the rule's pattern) the sentence says the string once."""
    grants = store()
    grants.grant(
        user_id=USER_A, thread_id="thread-1", pattern="bash(ls)", generation=GEN
    )
    engine = engine_with(grants, rules=[{"effect": "ask", "pattern": "bash"}])
    result = engine.evaluate(ctx(), BASH, {"path": "ls"})
    assert result.decision is PermissionEffect.ALLOW
    assert result.reason == (
        "session grant 'bash(ls)' answers this call's ask (the rule covers 'bash')"
    )

    same = store()
    same.grant(user_id=USER_A, thread_id="thread-1", pattern="bash", generation=GEN)
    plain = engine_with(same, rules=[{"effect": "ask", "pattern": "bash"}])
    assert plain.evaluate(ctx(), BASH, {"path": "ls"}).reason == (
        "session grant 'bash' answers this call's ask"
    )


def test_grant_never_outranks_a_deny_rule() -> None:
    grants = store()
    grants.grant(
        user_id=USER_A,
        thread_id="thread-1",
        pattern="bash(rm -rf *)",
        generation=GEN,
    )
    engine = engine_with(
        grants, rules=[{"effect": "deny", "pattern": "bash(rm -rf *)"}]
    )
    result = engine.evaluate(ctx(), BASH, {"path": "rm -rf /"})
    assert result.decision is PermissionEffect.DENY
    assert result.grant_pattern is None
    assert result.suggested_grant is None
    assert project(result).grant_scope is None


async def test_grant_never_outranks_the_plan_floor() -> None:
    grants = store()
    grants.grant(
        user_id=USER_A, thread_id="thread-1", pattern="write_file", generation=GEN
    )
    engine = engine_with(grants, mode=PermissionMode.PLAN)
    result = engine.evaluate(ctx(), WRITER, {"path": "src/a.py"})
    assert result.decision is PermissionEffect.DENY
    assert "plan mode refuses" in result.reason
    assert (
        await engine.decide(ctx(), WRITER, {"path": "src/a.py"})
    ).grant_scope is None


def test_ask_offers_session_only_when_a_narrow_scope_exists() -> None:
    grants = store()
    ruled = engine_with(
        grants, rules=[{"effect": "ask", "pattern": "bash(git *)"}]
    ).evaluate(ctx(), BASH, {"path": "git push"})
    assert ruled.decision is PermissionEffect.ASK
    # The rule's own scope is the offer: no wider than what the operator wrote.
    assert ruled.grant_pattern == "bash(git *)"
    assert ruled.suggested_grant == "session"

    defaulted = engine_with(grants).evaluate(ctx(), BASH, {"path": "curl x"})
    assert defaulted.grant_pattern == "bash(curl x)"
    assert defaulted.suggested_grant == "session"

    # A target-less tool has no narrow spelling: offering `session` there would
    # be offering "allow this whole tool for this thread", which is not what an
    # approval of one call means.
    nameless = engine_with(grants).evaluate(ctx(), NAMELESS, {})
    assert nameless.decision is PermissionEffect.ASK
    assert nameless.grant_pattern is None
    assert nameless.suggested_grant == "once"


def test_a_rule_pattern_that_cannot_cover_the_call_is_not_offered() -> None:
    """The ask rule fired on one candidate of a chain, so its own pattern does
    not answer the chain — offering it would earn a second prompt for the same
    command, which reads as the approval having been ignored."""
    grants = store()
    engine = engine_with(grants, rules=[{"effect": "ask", "pattern": "bash(git *)"}])
    result = engine.evaluate(ctx(), BASH, {"path": "git status; rm -rf /"})
    assert result.decision is PermissionEffect.ASK
    assert result.grant_pattern is None
    assert result.suggested_grant == "once"


def test_covers_answers_with_allow_semantics() -> None:
    assert covers("bash(git *)", tool_name="bash", target="git status") is True
    assert covers("bash(git *)", tool_name="bash", target="curl x") is False
    assert covers("bash", tool_name="bash", target=None) is True
    # A bare tool grant names one tool; it never reaches across to another.
    assert covers("bash", tool_name="write_file", target="a.py") is False


def test_grant_miss_leaves_the_ask_alone_but_keeps_the_offer() -> None:
    grants = store()
    grants.grant(
        user_id=USER_A, thread_id="other-thread", pattern="bash(curl *)", generation=GEN
    )
    result = engine_with(grants).evaluate(ctx(), BASH, {"path": "curl x"})
    assert result.decision is PermissionEffect.ASK
    assert result.grant_pattern == "bash(curl x)"
    assert result.suggested_grant == "session"


def test_grant_from_another_generation_does_not_answer() -> None:
    """The reload boundary, seen through a run: the generation travels with the
    snapshot, so a run of a newer config cannot be quieted by an older approval
    — and the entry is dropped rather than kept as a tombstone."""
    grants = store()
    grants.grant(
        user_id=USER_A, thread_id="thread-1", pattern="bash(curl x)", generation=7
    )
    assert (
        engine_with(grants, version=8)
        .evaluate(ctx(), BASH, {"path": "curl x"})
        .decision
        is PermissionEffect.ASK
    )
    assert len(grants) == 0  # pruned on sight
    # A fresh approval under the run's own generation does answer: what matters
    # is the comparison, not which number SIGHUP handed out.
    grants.grant(
        user_id=USER_A, thread_id="thread-1", pattern="bash(curl x)", generation=8
    )
    assert (
        engine_with(grants, version=8)
        .evaluate(ctx(), BASH, {"path": "curl x"})
        .decision
        is PermissionEffect.ALLOW
    )


def test_grant_lookup_is_thread_scoped_through_the_engine() -> None:
    grants = store()
    grants.grant(
        user_id=USER_A, thread_id="thread-1", pattern="bash(curl x)", generation=GEN
    )
    engine = engine_with(grants)
    assert engine.evaluate(
        ctx(thread="thread-1"), BASH, {"path": "curl x"}
    ).decision is (PermissionEffect.ALLOW)
    assert engine.evaluate(
        ctx(thread="thread-2"), BASH, {"path": "curl x"}
    ).decision is (PermissionEffect.ASK)
    assert engine.evaluate(ctx(user=USER_B), BASH, {"path": "curl x"}).decision is (
        PermissionEffect.ASK
    )


def test_an_allow_that_needed_no_grant_reports_no_grant() -> None:
    # The store holds `read_file`, but the rule layer allowed the call first:
    # `grant_pattern` is populated only for an ask-shaped outcome, so the audit
    # row cannot claim a grant answered something that was never asked.
    grants = store()
    grants.grant(
        user_id=USER_A, thread_id="thread-1", pattern="read_file", generation=GEN
    )
    engine = engine_with(grants, rules=[{"effect": "allow", "pattern": "read_file"}])
    result = engine.evaluate(ctx(), READER, {"path": "notes/a.txt"})
    assert result.decision is PermissionEffect.ALLOW
    assert result.grant_pattern is None
    assert result.granted is False
    assert project(result).grant_scope is None


# ---------------------------------------------------------------------------
# 4. the value object refuses impossible shapes (T8.2 renders this one)
# ---------------------------------------------------------------------------


def test_permission_result_rejects_impossible_grant_shapes() -> None:
    def build(**kw: Any) -> PermissionResult:
        base: dict[str, Any] = {
            "decision": PermissionEffect.DENY,
            "rule": None,
            "mode": PermissionMode.DEFAULT,
            "reason": "r",
        }
        base.update(kw)
        return PermissionResult(**base)

    with pytest.raises(ValueError, match="never outranks a deny"):
        build(grant_pattern="bash")
    with pytest.raises(ValueError, match="only an ask"):
        build(decision=PermissionEffect.ALLOW, suggested_grant="session")
    with pytest.raises(ValueError, match="without a grant_pattern"):
        build(
            decision=PermissionEffect.ASK,
            suggested_grant="session",
            grant_pattern=None,
        )
    # The legal ask shape: offered session WITH its pattern, or once without.
    build(
        decision=PermissionEffect.ASK, suggested_grant="session", grant_pattern="bash"
    )
    build(decision=PermissionEffect.ASK, suggested_grant="once")


# ---------------------------------------------------------------------------
# 5. structural guards: no persistence, no HTTP write path
# ---------------------------------------------------------------------------


def test_grants_module_cannot_reach_persistence_or_config() -> None:
    """T7.4's "不落库" is a dependency fact, not a behaviour to remember.

    ``grants.py`` imports the rule grammar and nothing else from ``app``: no
    ``app.db`` (so it cannot persist a grant), no ``app.config`` (so it cannot
    write a rule file), no ``app.tools``/``app.agent`` (so the store cannot
    decide policy). A guard rather than a comment because the temptation is
    structural: the moment grants are durable, they are an unreviewed second
    rule source (ADR-015).
    """
    tree = ast.parse(GRANTS_PATH.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    app_imports = {m for m in imported if m == "app" or m.startswith("app.")}
    assert app_imports == {"app.permissions.rules"}, app_imports
    IO = {"sqlite3", "pickle", "shelve", "os", "pathlib", "subprocess", "socket"}
    assert not {m for m in imported if m.split(".")[0] in IO}, imported


#: Every route in :mod:`app.api` that can change something, pinned (§7's table
#: is the same list). T8.2 adds ``POST /interrupts/{iid}/resolve`` here — and
#: that is the ONE sanctioned grant writer, which is exactly why this list is a
#: test: a second handle on the store (a "grant this pattern" endpoint, a rule
#: editor) is the self-approval hole §8's risk table names, and it should have to
#: be added to this set in a diff someone reads.
WRITE_ROUTES: set[str] = {
    "POST /auth/register",
    "POST /auth/login",
    "POST /auth/logout",
    "POST /auth/password",
    "POST /threads",
    "POST /threads/{thread_id}/messages",
    # T8.6: §7's steering input. It writes a `message` row and nothing else — no grant, no
    # mode, no rule — which is why joining the write surface here is not the hole this list
    # exists to watch: the name check below (no route called grant/permission/rule/approve)
    # still passes, and a route that could widen permissions would have to be a *second*
    # entry, not this one.
    "POST /threads/{thread_id}/steer",
    # T14.3: staged upload. Writes an `attachment` row + workspace bytes and nothing
    # else — no grant, no mode, no rule. The name carries none of the forbidden words
    # the check below watches, so joining the write surface is a runtime-fact write,
    # not a permissions-widening one.
    "POST /threads/{thread_id}/attachments",
    "POST /runs/{run_id}/cancel",
    "POST /interrupts/{interrupt_id}/resolve",
    # M17/T17.6: workspace reset. Writes runtime facts only — stops the
    # user's own container, sweeps the user's own bytes, touches no DB
    # row (attachments/ survives for the housekeeper's exclusive
    # lifecycle, ADR-016). No grant/mode/rule in reach, so the name check
    # below still passes.
    "POST /workspaces/current/reset",
}

#: The one route allowed to reach the grant store, and the shape of the difference
#: between this and T7.4's promise: the endpoint exists, it writes grants, and the
#: *pattern* it writes is the one the engine stored with the question
#: (:meth:`app.hitl.permission.PermissionApprovals.answer`). The name check is on the
#: path, not on a word list, because "resolve an interrupt" is the honest description of
#: what it does — a route called ``/grant`` or ``/approve`` would be the hole, not this.
GRANT_WRITING_ROUTES = {"POST /interrupts/{interrupt_id}/resolve"}

_ROUTE_RE = re.compile(r"@router\.(get|post|put|patch|delete)\(\s*[\"']([^\"']+)[\"']")
#: Two shapes, because two mistakes are being caught separately: constructing a store
#: inside the HTTP layer would mean a second, unreachable memory (ADR-014), and calling
#: ``.grant(`` anywhere outside the sanctioned module means a route can widen a
#: permission without an interrupt row to point at.
_GRANT_HANDLE_RE = re.compile(r"\.grant\(|SessionGrantStore\(")
_GRANT_WRITE_RE = re.compile(r"\.grant\(")


def test_no_http_route_writes_grants_or_rules() -> None:
    routes = {
        f"{verb.upper()} {path}"
        for source in sorted(API_DIR.glob("*.py"))
        for verb, path in _ROUTE_RE.findall(source.read_text(encoding="utf-8"))
    }
    assert routes, "the route regex found nothing — it is broken, not the API"
    writes = {r for r in routes if not r.startswith("GET ")}
    assert writes == WRITE_ROUTES, f"unexpected write surface: {sorted(writes)}"
    forbidden = ("grant", "permission", "rule", "policy", "approve")
    assert not [r for r in routes if any(word in r.lower() for word in forbidden)], (
        "an authorization-writing route exists; T7.4 forbids one"
    )


def test_only_the_resolve_route_reaches_the_grant_store() -> None:
    """Nothing under :mod:`app.api` writes a grant, and exactly one module outside it
    does. A route could still reach the store through a collaborator — which is why this
    scans the whole HTTP surface for the call itself, and then asserts that the single
    writer in ``app/`` is :mod:`app.hitl.permission` (the file whose docstring says it is
    the sanctioned one)."""
    for source in sorted(API_DIR.glob("*.py")):
        assert not _GRANT_HANDLE_RE.search(source.read_text(encoding="utf-8")), (
            f"{source.name} holds or writes the grant store itself"
        )
    writers = sorted(
        str(path.relative_to(APP_ROOT.parent))
        for path in APP_ROOT.rglob("*.py")
        if "__pycache__" not in path.parts
        and _GRANT_WRITE_RE.search(path.read_text(encoding="utf-8"))
    )
    assert writers == ["app/hitl/permission.py"], writers
