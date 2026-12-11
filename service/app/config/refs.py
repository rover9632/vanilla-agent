"""Reference integrity: a name written in one config file must exist in another (T9.4).

plan §8.5's sentence is the requirement — *"skill frontmatter 的 `allowed_tools`…
都必须通过 snapshot 校验，不允许声明式绕过权限引擎"* — and its two halves are this
module's two jobs: **membership** (a declaration may only name a tool this snapshot
actually enables, and a model it actually offers) and **the asymmetry that makes a
declarative bypass impossible** (a declaration never authorizes anything: the permission
engine is the only authorizer and never sees a skill at all — pinned by a guard in
``test_skills_index.py`` and by feeding widening declarations through a real engine in
``test_permissions_engine.py``).

Why the judgement lives here instead of inside
:meth:`app.config.snapshot.ConfigSnapshot.validate` itself: the same "is this a legal
tool reference" grammar is needed by two audiences. Skills need it on the BOOT path
(their whole existence is a snapshot fact since T9.2), while agents and permission
rules still need it at CHECK time (agents arrive in a snapshot with T10.1's
``AgentIndex``; a rule pattern is a guard, not a grant, so its target only has to be
*nameable*). One grammar, two callers, one set of finding wordings — the shape that
lets a check layer and a snapshot layer drift apart is exactly two local copies of
``if ref not in enabled``.

Three deliberate properties of the findings produced here:

- **``source`` is the file the operator edits.** Skill findings point at the
  ``SKILL.md`` display path (``SkillDoc.source``, §4's config-relative spelling), never
  at ``tools.yaml`` — the wrong answer is in the skill even though the knob lives in the
  roster document, and the message names that knob in words.
- **``path`` is the frontmatter key.** ``allowed_tools`` / ``model``, the same two
  spellings T9.2's audit surface already used, so ``dump``/``report`` consumers and any
  operator who has read a previous finding find the same address.
- **level tracks reversibility.** A reference that cannot exist is an ERROR (the
  snapshot is refused; reload keeps the old generation); a reference that *can* exist
  but that the deployment has decided to block is a WARNING. The second one is a
  disagreement between two reviewed files, and both of them may be right.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Final

from app.config.issue import ConfigIssue
from app.config.schema import (
    BUILTIN_TOOL_NAMES,
    MCPConfig,
    PermissionEffect,
    PermissionRule,
    ToolConfig,
)
from app.permissions.rules import ParsedPattern, PatternSyntaxError, parse_pattern

if TYPE_CHECKING:
    from app.config.snapshot import ConfigSnapshot

__all__ = [
    "check_tool_reference",
    "enabled_tool_names",
    "mcp_server_state",
    "skill_reference_issues",
]

#: The effect whose rule, if it constrains no principal, blocks a tool outright — so a
#: skill declaring that tool is describing a procedure this deployment cannot run.
#: Principal constraints (``bash(rm -rf *)``) are excluded by construction in
#: :func:`_blanket_deny_patterns`: they block some calls, not the tool, and a skill may
#: well be right about the rest.
_DENY_EFFECT: Final = PermissionEffect.DENY


def enabled_tool_names(tools: ToolConfig) -> set[str]:
    """The builtin names ``tools.yaml`` enables in this generation.

    Derived from :data:`app.config.schema.BUILTIN_TOOL_NAMES` rather than from the
    registry: "did the operator enable it" and "does this build have a handler" are
    different questions, and only the first one is a config error. The second is
    already reported by :meth:`app.tools.registry.ToolRegistry.build` (six shipped
    names answer it on purpose, waiting for M8–M10).
    """
    catalog = tools.tools
    return {name for name in BUILTIN_TOOL_NAMES if getattr(catalog, name).enabled}


def mcp_server_state(mcp: MCPConfig) -> dict[str, bool]:
    """Registered server name -> ``enabled`` (``config/mcp.yaml``)."""
    return {server.name: server.enabled for server in mcp.servers}


def check_tool_reference(
    ref: str,
    *,
    where: str,
    path: str,
    enabled: set[str],
    servers: Mapping[str, bool],
    must_be_enabled: bool,
    issues: list[ConfigIssue],
) -> None:
    """Judge one authored tool reference against this snapshot, appending findings.

    ``must_be_enabled`` is the difference between a *grant-shaped* reference (a skill's
    ``allowed_tools``: naming a tool the operator switched off is a claim the runtime
    will not honour) and a *guard-shaped* one (a permission rule pattern, an agent's
    ``exclude_tools``: those must name something that exists, and whether it is enabled
    is beside the point — a deny rule for a disabled tool is harmless, and a rule for a
    tool this build has not written yet is the T7 roster's normal state).

    Appends into a caller-owned list rather than returning one so the finding order
    follows the config text (a snapshot's skills are already slug-ordered, and a report
    row per mistake is the promise).
    """
    if "__" in ref:
        parts = ref.split("__")
        server = parts[1] if parts[0] == "mcp" and len(parts) >= 3 else None
        if server is None:
            issues.append(
                ConfigIssue.error(
                    where,
                    path,
                    f"malformed MCP tool reference {ref!r} "
                    "(expected mcp__<server>__<tool>)",
                )
            )
        elif server == "*":
            if not servers:
                issues.append(
                    ConfigIssue.error(
                        where,
                        path,
                        f"{ref!r} opens the MCP namespace but no server is "
                        "registered (config/mcp.yaml)",
                    )
                )
        elif server not in servers:
            issues.append(
                ConfigIssue.error(
                    where,
                    path,
                    f"{ref!r} references MCP server {server!r} that "
                    "config/mcp.yaml does not register",
                )
            )
        elif must_be_enabled and not servers[server]:
            issues.append(
                ConfigIssue.warning(
                    where,
                    path,
                    f"{ref!r} references MCP server {server!r} that is disabled "
                    "— the tool cannot exist at runtime",
                )
            )
        return
    if ref not in BUILTIN_TOOL_NAMES:
        issues.append(
            ConfigIssue.error(
                where,
                path,
                f"{ref!r} is neither a builtin tool nor mcp-namespaced — "
                "unknown tool reference (plugin-contributed tools land with "
                "T12.5 and will extend this namespace)",
            )
        )
    elif must_be_enabled and ref not in enabled:
        issues.append(
            ConfigIssue.error(
                where,
                path,
                f"{ref!r} references a tool that config/tools.yaml disables — "
                "skills may narrow the surface, never widen it (§3 CI example, "
                "T9.4)",
            )
        )


def _blanket_deny_patterns(rules: Sequence[PermissionRule]) -> list[ParsedPattern]:
    """Deny rules that block a tool outright, regardless of arguments.

    Reads the snapshot's *merged* rule list, so a plugin's deny counts exactly like the
    operator's (§4: rules are a union and deny always wins). Bad grammar cannot reach
    here — the schema validator refused the document at load (T7.1) — but a hand-built
    snapshot can, hence the same belt :func:`app.permissions.types.evaluate_rules`
    declines to wear: a pattern that does not parse is skipped rather than crashing
    validation, because this produces a warning about a declaration and must never
    become the reason a snapshot refuses to assemble.
    """
    parsed: list[ParsedPattern] = []
    for rule in rules:
        if rule.effect is not _DENY_EFFECT:
            continue
        try:
            pattern = parse_pattern(rule.pattern)
        except PatternSyntaxError:  # the load-time validator already owned this one
            continue
        if pattern.principal is None:
            parsed.append(pattern)
    return parsed


def skill_reference_issues(snapshot: ConfigSnapshot) -> list[ConfigIssue]:
    """Every cross-file finding one generation's skills can produce.

    Called from :meth:`app.config.snapshot.ConfigSnapshot.validate`, i.e. on the boot
    path and again on every reload candidate: this is the point where "the config tree
    is wrong" stops meaning only "a document is unparseable" and starts meaning "a
    resource describes a capability this deployment does not have". A plugin-authored
    skill is judged by the same rule as the operator's — the exit is
    ``plugins.yaml``/``enabled``, which is a reviewed file change (ADR-011), and
    skipping the offending skill instead would silently shrink the capability surface
    (§4's "absent must not be silently different from empty").

    An absent (or empty) ``allowed_tools`` is never a finding: the first spells
    "inherit whatever this generation enables", which is true by construction, and the
    second is a skill that asks for nothing — both are claims the run can honour.
    """
    issues: list[ConfigIssue] = []
    enabled = enabled_tool_names(snapshot.tools)
    servers = mcp_server_state(snapshot.mcp)
    denied = _blanket_deny_patterns(snapshot.permissions.rules)
    allowed_models = snapshot.settings.provider.effective_allowed_models

    for entry in snapshot.skills:
        skill = entry.doc.frontmatter
        source = entry.doc.source
        for ref in skill.allowed_tools or ():
            before = len(issues)
            check_tool_reference(
                ref,
                where=source,
                path="allowed_tools",
                enabled=enabled,
                servers=servers,
                must_be_enabled=True,
                issues=issues,
            )
            if len(issues) != before:
                # The name does not resolve in this generation — a second finding about
                # what the rules would do with it would be complaining twice about one
                # line the operator has to fix anyway.
                continue
            for pattern in denied:
                if pattern.matches_tool(ref):
                    issues.append(
                        ConfigIssue.warning(
                            source,
                            "allowed_tools",
                            f"{ref!r} is declared by this skill but denied outright by "
                            f"the rule {pattern.raw!r} — a skill's `allowed_tools` is a "
                            "statement in the prompt, never a grant (the permission "
                            "engine has the last word, §8.5), so this procedure cannot "
                            "be followed as written",
                        )
                    )
                    break
        if skill.model is not None and skill.model not in allowed_models:
            issues.append(
                ConfigIssue.error(
                    source,
                    "model",
                    f"skill model {skill.model!r} is not in provider.allowed_models",
                )
            )
    return issues
