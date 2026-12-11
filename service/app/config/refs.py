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
tool reference" grammar is needed by two audiences. Since T10.1 **both resource kinds**
need it on the BOOT path (their whole existence is a snapshot fact — skills since T9.2,
agents since T10.1), while permission rules still need it at CHECK time (a rule pattern
is a guard, not a grant, so its target only has to be *nameable*). One grammar, two
callers, one set of finding wordings — the shape that lets a check layer and a snapshot
layer drift apart is exactly two local copies of ``if ref not in enabled``. The two
resource loops share even more than the reference check:
:func:`_tool_declaration_issues` is the whole membership-plus-deny-rules pass, so a new
resource kind that declares a tool list joins it rather than paraphrasing it.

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
    PermissionMode,
    PermissionRule,
    ToolConfig,
)
from app.permissions.rules import ParsedPattern, PatternSyntaxError, parse_pattern

if TYPE_CHECKING:
    from app.config.snapshot import ConfigSnapshot

__all__ = [
    "agent_reference_issues",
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
    subject: str,
    issues: list[ConfigIssue],
) -> None:
    """Judge one authored tool reference against this snapshot, appending findings.

    ``must_be_enabled`` is the difference between a *claim-shaped* reference (a skill's
    ``allowed_tools``, an agent's ``tools``: naming a tool the operator switched off is
    a description of a capability this generation does not have) and a *guard-shaped*
    one (a permission rule pattern, an agent's ``exclude_tools``: those must name
    something that exists, and whether it is enabled is beside the point — a deny rule
    or an exclusion for a disabled tool is harmless, and a rule for a tool this build
    has not written yet is the T7 roster's normal state).

    ``subject`` names the authoring thing in the one message that speaks to an
    operator rather than to a grammar ("a *skill* may narrow the surface, never widen
    it" is wrong advice under an ``agents/*.md`` finding). Required rather than
    defaulted, because a mislabelled diagnosis is exactly the drift this module exists
    to prevent, and the guard-shaped callers can pass anything — they never reach it.

    Appends into a caller-owned list rather than returning one so the finding order
    follows the config text (a snapshot's skills and agents are both index-ordered,
    and a report row per mistake is the promise).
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
                f"a {subject} may narrow the surface, never widen it (§3 CI example, "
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


def _tool_declaration_issues(
    refs: Sequence[str],
    *,
    where: str,
    path: str,
    subject: str,
    noun: str,
    enabled: set[str],
    servers: Mapping[str, bool],
    denied: Sequence[ParsedPattern],
    must_be_enabled: bool,
    issues: list[ConfigIssue],
) -> None:
    """Judge one frontmatter tool list: membership first, then the rules' last word.

    Shared by the two resource kinds because the *shape* of the diagnosis is the same
    even though their fields differ: ``{subject}`` is an article-bearing noun phrase
    ("a skill", "an agent") and ``{noun}`` the thing that cannot be carried out
    ("procedure", "definition"). Both reach the operator as the field name they will
    go edit (``path``), which is also why the message quotes it.

    Two findings about one reference would be two complaints about one line, so a
    reference that failed to resolve is not re-judged against the deny rules.
    """
    for ref in refs:
        before = len(issues)
        check_tool_reference(
            ref,
            where=where,
            path=path,
            enabled=enabled,
            servers=servers,
            must_be_enabled=must_be_enabled,
            subject=subject,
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
                        where,
                        path,
                        f"{ref!r} is declared by {subject} but denied outright by "
                        f"the rule {pattern.raw!r} — {subject}'s `{path}` is a "
                        "statement in the prompt, never a grant (the permission "
                        "engine has the last word, §8.5), so this "
                        f"{noun} cannot be followed as written",
                    )
                )
                break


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
        _tool_declaration_issues(
            skill.allowed_tools or (),
            where=entry.doc.source,
            path="allowed_tools",
            subject="a skill",
            noun="procedure",
            enabled=enabled,
            servers=servers,
            denied=denied,
            must_be_enabled=True,
            issues=issues,
        )
        if skill.model is not None and skill.model not in allowed_models:
            issues.append(
                ConfigIssue.error(
                    entry.doc.source,
                    "model",
                    f"skill model {skill.model!r} is not in provider.allowed_models",
                )
            )
    return issues


def agent_reference_issues(snapshot: ConfigSnapshot) -> list[ConfigIssue]:
    """Every cross-file finding one generation's subagent definitions can produce.

    T10.1's half of the same door as :func:`skill_reference_issues` — reached from
    :meth:`app.config.snapshot.ConfigSnapshot.validate`, so a bad definition refuses
    the boot and a failed reload keeps the previous generation, and
    :mod:`app.config.check` reports the identical findings through the assembly
    refusal rather than re-deriving them.

    Four judgements, and the asymmetry between the first two is the point:

    * ``tools`` is claim-shaped (``must_be_enabled=True``): "this agent uses bash"
      under a roster that disables bash describes a subagent that can never do the
      thing it was written for.
    * ``exclude_tools`` is guard-shaped (``must_be_enabled=False``): excluding a
      disabled tool already holds, so only the NAME has to resolve.
    * ``model`` ∈ ``provider.allowed_models``, worded as the skill rule is so one
      operator sees one grammar for "this resource names a model we do not offer".
    * ``permission_mode`` ∈ ``settings.permissions.allowed_modes``, **or** — when the
      mode is ``bypass`` and ``policy.disallow_bypass`` is set — a finding that names
      the policy instead. The second one is not redundant with the first:
      ``ConfigSnapshot.validate`` already refuses ``bypass`` *in the vocabulary list*
      under that policy, so a hand-built or re-ordered snapshot can be holding a list
      that its own policy forbids, and an agent pointing at it needs to be told the
      reason it cannot use it ("an operator's ``bypass`` is not a hole in a
      no-bypass deployment" — a subagent's mode is chosen by whoever wrote the file,
      not by the user who started the thread).
    * ``max_turns`` / ``timeout_s`` ≤ ``settings.limits``: a sub run *is* a run, and
      nothing in the pipeline clamps a child past the budget the operator set — so an
      over-budget definition is a limit nobody applied rather than a limit nobody set.

    An absent field is never a finding here: every one of them means "inherit this
    generation's value", which :func:`app.subagents.index.resolve_agent` spells out and
    which is true by construction.
    """
    issues: list[ConfigIssue] = []
    enabled = enabled_tool_names(snapshot.tools)
    servers = mcp_server_state(snapshot.mcp)
    denied = _blanket_deny_patterns(snapshot.permissions.rules)
    allowed_models = snapshot.settings.provider.effective_allowed_models
    allowed_modes = [mode.value for mode in snapshot.settings.permissions.allowed_modes]
    disallow_bypass = snapshot.permissions.policy.disallow_bypass
    limits = snapshot.settings.limits

    for entry in snapshot.agents:
        agent = entry.doc.frontmatter
        source = entry.doc.source
        _tool_declaration_issues(
            agent.tools or (),
            where=source,
            path="tools",
            subject="an agent",
            noun="definition",
            enabled=enabled,
            servers=servers,
            denied=denied,
            must_be_enabled=True,
            issues=issues,
        )
        _tool_declaration_issues(
            agent.exclude_tools or (),
            where=source,
            path="exclude_tools",
            subject="an agent",
            noun="definition",
            enabled=enabled,
            servers=servers,
            denied=denied,
            must_be_enabled=False,
            issues=issues,
        )
        if agent.model is not None and agent.model not in allowed_models:
            issues.append(
                ConfigIssue.error(
                    source,
                    "model",
                    f"agent model {agent.model!r} is not in provider.allowed_models",
                )
            )
        if agent.permission_mode is not None:
            mode = agent.permission_mode.value
            if disallow_bypass and agent.permission_mode is PermissionMode.BYPASS:
                issues.append(
                    ConfigIssue.error(
                        source,
                        "permission_mode",
                        f"agent permission_mode {mode!r} is refused by "
                        "permissions.yaml policy.disallow_bypass — that policy is an "
                        "operator's hard constraint (§5, ADR-009), and a subagent's "
                        "mode is chosen by whoever committed the file, not by the user "
                        "who started the thread",
                    )
                )
            elif mode not in allowed_modes:
                note = (
                    ", which permissions.yaml policy.disallow_bypass forbids"
                    if mode == PermissionMode.BYPASS.value
                    else ""
                )
                issues.append(
                    ConfigIssue.error(
                        source,
                        "permission_mode",
                        f"agent permission_mode {mode!r} is not in settings."
                        f"permissions.allowed_modes [{', '.join(repr(m) for m in allowed_modes) or '(empty)'}]{note}",
                    )
                )
        if agent.max_turns is not None and agent.max_turns > limits.max_turns:
            issues.append(
                ConfigIssue.error(
                    source,
                    "max_turns",
                    f"agent max_turns {agent.max_turns} exceeds settings.limits."
                    f"max_turns ({limits.max_turns}) — a sub run is a run, so the "
                    "deployment's per-run turn budget caps it; raise the limit in "
                    "settings.yaml if this agent genuinely needs more turns",
                )
            )
        if agent.timeout_s is not None and agent.timeout_s > limits.wall_clock_s:
            issues.append(
                ConfigIssue.error(
                    source,
                    "timeout_s",
                    f"agent timeout_s {agent.timeout_s} exceeds settings.limits."
                    f"wall_clock_s ({limits.wall_clock_s}) — same reason as max_turns: "
                    "the limits block is the budget one run may spend, and a child is "
                    "no exception to it",
                )
            )
    return issues
