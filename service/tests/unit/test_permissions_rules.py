"""T7.1 acceptance: the pattern grammar, the candidate matcher, precedence.

The three tables the milestone row names (通配 / 命名空间 / 无前缀全匹配 /
冲突效果) are :func:`test_parse_accepts`'s shapes, the mcp rows, the exact
rows, and :func:`test_precedence_is_effect_first` — but every row earns its
place by pinning a *decision* from the module docstring, not a character:
star placement, the allow-all/deny-any asymmetry, and the two tools whose
targets are composite.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from app.permissions.rules import (
    MAX_PATTERN_CHARS,
    ParsedPattern,
    PatternSyntaxError,
    candidate_principals,
    match_rules,
    parse_pattern,
    resolve_winner,
    rule_matches,
)

RULES_MODULE = Path(__file__).resolve().parents[2] / "app/permissions/rules.py"


# ---------------------------------------------------------------------------
# grammar: accepted shapes (and what they compile to)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "tool", "tool_wildcard", "principal", "principal_wildcard"),
    [
        # exact builtin name, no principal — "无前缀全匹配"
        ("read_file", "read_file", False, None, None),
        ("Bash", "Bash", False, None, None),
        ("a" * 64, "a" * 64, False, None, None),
        # exact mcp tool name (ADR-007's wire shape)
        ("mcp__fs-demo__read", "mcp__fs-demo__read", False, None, None),
        # namespace wildcards — the ONLY legal stars in the name part
        ("mcp__*", "mcp__", True, None, None),
        ("mcp__fs-demo__*", "mcp__fs-demo__", True, None, None),
        ("mcp__a__*", "mcp__a__", True, None, None),
        # principals: exact, prefix, suffix (首尾各一档)
        ("bash(git)", "bash", False, "git", None),
        ("bash(rm -rf *)", "bash", False, "rm -rf ", "prefix"),
        ("write_file(*.env)", "write_file", False, ".env", "suffix"),
        ("http_fetch(*.example.com)", "http_fetch", False, ".example.com", "suffix"),
        # the space is PART of the prefix: `git *` ≠ `git*` is a real difference
        ("bash(git *)", "bash", False, "git ", "prefix"),
        ("bash(git*)", "bash", False, "git", "prefix"),
        # parentheses inside the principal (first "(" to last ")")
        ("bash(echo $(date))", "bash", False, "echo $(date)", None),
        ("write_file(a(b.txt))", "write_file", False, "a(b.txt)", None),
        # unicode and odd-but-legal principal text
        ("write_file(文档*)", "write_file", False, "文档", "prefix"),
        ("bash(rm -rf 'x y' *)", "bash", False, "rm -rf 'x y' ", "prefix"),
        # wildcard name + principal compose
        ("mcp__fs-demo__*(path)", "mcp__fs-demo__", True, "path", None),
        # exactly at the length cap (64 + "(" + 446 + ")" == 512)
        (
            "b" * 64 + "(" + "x" * (MAX_PATTERN_CHARS - 66) + ")",
            "b" * 64,
            False,
            "x" * (MAX_PATTERN_CHARS - 66),
            None,
        ),
    ],
)
def test_parse_accepts(
    raw: str,
    tool: str,
    tool_wildcard: bool,
    principal: str | None,
    principal_wildcard: str | None,
) -> None:
    parsed = parse_pattern(raw)
    assert parsed.tool == tool
    assert parsed.tool_wildcard is tool_wildcard
    assert parsed.principal == principal
    assert parsed.principal_wildcard == principal_wildcard
    assert parsed.raw == raw


@pytest.mark.parametrize(
    "raw",
    [
        "",  # empty
        "   ",  # blank
        " bash(x)",  # leading whitespace
        "bash ",  # trailing whitespace
        "bash(x) ",  # trailing whitespace after the closer
        # name-part wildcards outside the mcp namespace (silent-widening guard)
        "*",
        "bash*",
        "read_file*",
        "*bash",
        "mcp__*x",
        "mcp__srv__tool*",  # star after a partial tool segment
        "mcp__*__tool",  # star where the server slug belongs
        "mcp__GHOST__*",  # server names are SlugStr: no uppercase
        "mcp__a_b__*",  # ...and no underscores (an ambiguous split)
        "mcp__-x__*",  # slug must start alphanumeric
        # principal stars must anchor at one end, and one star only
        "bash(git * push)",
        "bash(*.env*)",
        "bash(a*b)",
        "bash(**)",
        "bash(*)",  # lone star: match-anything is not a rule
        "bash( *)",  # star plus blank is still an empty literal
        "bash()",  # empty principal
        # unbalanced / misplaced parentheses
        "bash(git",  # opener with no closer
        "read_file)",  # a ')' with no '(' at all (the bare-name branch)
        "bash)git(",
        "(git)",  # empty tool name
        # invalid characters in the tool name
        "a/b",
        "bash (git *)",  # space between name and principal
        "ünïcode",
    ],
)
def test_parse_rejects(raw: str) -> None:
    with pytest.raises(PatternSyntaxError):
        parse_pattern(raw)


def test_parse_rejects_over_length_cap() -> None:
    with pytest.raises(PatternSyntaxError, match="longer than"):
        parse_pattern("x" * (MAX_PATTERN_CHARS + 1))


def test_first_to_last_paren_absorbs_interior_closers() -> None:
    """The documented consequence of "principal = first '(' to last ')'" with
    no escape character: anything between the FIRST and LAST parenthesis is
    principal text. ``bash(x))``'s principal is ``x)``, and ``bash(x)y)``'s
    is ``x)y`` — patterns whose principal ends in a real ")" plus the
    closer are indistinguishable from typos, and authors live with it (the
    alternative is an escaping language, which is worse to review).
    What IS rejected is a principal that never closes."""
    assert parse_pattern("bash(x))").principal == "x)"
    assert parse_pattern("bash(x)y)").principal == "x)y"
    with pytest.raises(PatternSyntaxError, match="must end the pattern"):
        parse_pattern("bash(git")


@pytest.mark.parametrize(
    "raw",
    ["bash(rm -rf *)", "read_file", "mcp__*", "mcp__fs-demo__*"],
)
def test_error_message_names_the_authored_pattern(raw: str) -> None:
    # The operator editing permissions.yaml is the reader; the message must
    # quote what they wrote (fixable without reading source — ADR-015).
    err = PatternSyntaxError(raw, "because")
    assert raw in str(err)
    assert err.pattern == raw


# ---------------------------------------------------------------------------
# matcher: tool and principal matching semantics
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("pattern", "name", "expected"),
    [
        ("read_file", "read_file", True),
        ("read_file", "read_file2", False),  # exact means EXACT
        ("read_file", "Read_file", False),  # case-sensitive
        ("mcp__fs-demo__*", "mcp__fs-demo__read", True),
        ("mcp__fs-demo__*", "mcp__fs-demo2__x", False),  # "__" is in the literal
        ("mcp__*", "mcp__anything__tool", True),
        ("mcp__*", "bash", False),  # the namespace is mcp, not everything
        ("bash(git *)", "bash", True),
    ],
)
def test_matches_tool(pattern: str, name: str, expected: bool) -> None:
    assert parse_pattern(pattern).matches_tool(name) is expected


@pytest.mark.parametrize(
    ("pattern", "value", "expected"),
    [
        ("bash(git *)", "git status", True),
        ("bash(git *)", "gitstatus", False),  # the space is part of the prefix
        ("bash(git *)", "git", False),
        ("bash(git*)", "gitstatus", True),
        ("bash(git *)", "Git log", False),  # case-sensitive
        ("write_file(*.env)", "prod.env", True),  # suffix anchor
        ("write_file(*.env)", ".env", True),  # endswith(".env") — bare dotfile
        ("write_file(*.env)", "envrc", False),
        ("write_file(secrets*)", "secretsaurus.txt", True),  # prefix over-matches
        ("write_file(secrets/*)", "secretsaurus.txt", False),  # spell the boundary
        ("bash(echo $(date))", "echo $(date)", True),  # parens round-trip
        ("read_file", "anything", False),  # bare-name rules have no principal
    ],
)
def test_matches_principal(pattern: str, value: str, expected: bool) -> None:
    assert parse_pattern(pattern).matches_principal(value) is expected


# ---------------------------------------------------------------------------
# candidate decomposition (bash chains, move sides, everything else verbatim)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tool", "target", "candidates"),
    [
        ("read_file", None, ()),
        ("read_file", "", ()),
        ("read_file", "notes/a.py", ("notes/a.py",)),
        # path targets are verbatim — no stripping (the exact string is what
        # the call acts on)
        ("write_file", "pad ", ("pad ",)),
        ("bash", "git commit -a", ("git commit -a",)),
        ("bash", "echo x; rm -rf /", ("echo x", "rm -rf /")),
        ("bash", "a && b || c | d\ne", ("a", "b", "c", "d", "e")),
        ("bash", "git push && ", ("git push",)),  # empty segments dropped
        ("bash", " ; ; ", ()),  # all-empty: bash target is already stripped,
        # but a hand-built " ; ; " must not yield phantom candidates
        # quote-AWARE via bashlex: a quoted separator is data, ONE command
        # (the naive split used to emit 'echo "a' + 'b"' — over-split was
        # fail-safe but noisy; see extract_commands)
        ("bash", 'echo "a; b"', ('echo "a; b"',)),
        # nested $() is its own candidate — deny/ask reach it even though the
        # outer head would match an allow prefix
        ("bash", "ls $(rm -rf /)", ("ls $(rm -rf /)", "rm -rf /")),
        # compound bodies are swept via vars(), not parts-only: a loop body's
        # command surfaces even though the head (`while true`) never would
        ("bash", "while true; do rm -rf /; done", ("true", "rm -rf /")),
        ("bash", "( cd /tmp && rm -rf / )", ("cd /tmp", "rm -rf /")),
        # comments are not candidates (they do not execute)
        ("bash", "ls # ; rm -rf /", ("ls",)),
        # pinned fail-open: bashlex does not parse inside ${...}, so the
        # nested substitution is invisible — this whole text is ONE candidate
        # (documented in extract_commands' docstring; the sandbox is the
        # backstop, and no whitelist rule should ever be the last line)
        ("bash", 'grep "p${x:-$(rm -rf /)}" .', ('grep "p${x:-$(rm -rf /)}" .',)),
        # bashlex-refused bash ($(( arithmetic) falls back to the naive split
        ("bash", "ls $((1 + 2))", ("ls $((1 + 2))",)),
        ("move_file", "src/a -> dst/b", ("src/a", "dst/b")),
        ("move_file", "plain", ("plain",)),  # the spec's fallback shape
        ("move_file", "a -> b -> c", ("a", "b", "c")),  # over-split is safe
    ],
)
def test_candidate_principals(
    tool: str, target: str | None, candidates: tuple[str, ...]
) -> None:
    assert candidate_principals(tool, target) == candidates


# ---------------------------------------------------------------------------
# rule-vs-call semantics: deny/ask ANY, allow ALL, bare-name always
# ---------------------------------------------------------------------------


def _parsed(*patterns: str) -> tuple[ParsedPattern, ...]:
    return tuple(parse_pattern(p) for p in patterns)


@pytest.mark.parametrize(
    ("pattern", "effect", "tool", "target", "fired"),
    [
        # bare-name: matches with candidates, and with none at all
        ("read_file", "allow", "read_file", "a.txt", True),
        ("bash", "allow", "bash", None, True),
        # principal rules never match a target-less call (no invented "")
        ("bash(git *)", "allow", "bash", None, False),
        ("bash(git *)", "deny", "bash", "", False),
        # deny fires when ANY segment of a chain matches — the hole this
        # design exists to close: the shipped deny rule catches chains
        ("bash(rm -rf *)", "deny", "bash", "echo hi; rm -rf /", True),
        # ...and when the command is nested in a substitution: bashlex hands
        # `rm -rf /` to the matcher as its own candidate, so the allow on
        # `ls *` never has to reach into the $()
        ("bash(rm -rf *)", "deny", "bash", "ls $(rm -rf /)", True),
        # allow requires ALL segments: a chained command is never blessed by
        # a prefix allow on its first segment
        ("bash(git *)", "allow", "bash", "git log && rm -rf /", False),
        ("bash(git *)", "allow", "bash", "git log && git status", True),
        # ask behaves like deny here (protective: any)
        ("bash(git *)", "ask", "bash", "git log && curl x", True),
        # move sides: either side trips a protective rule...
        ("move_file(secrets*)", "deny", "move_file", "secrets/key -> out.md", True),
        ("move_file(secrets*)", "deny", "move_file", "in.md -> secrets/key", True),
        # ...and both must be clear for a permissive one
        ("move_file(src/*)", "allow", "move_file", "src/a -> src/b", True),
        ("move_file(src/*)", "allow", "move_file", "src/a -> dst/b", False),
        # wrong tool never matches, however the principal lines up
        ("bash(git *)", "deny", "sh", "git status", False),
        ("write_file(secrets*)", "deny", "move_file", "secrets/k -> s/k", False),
        ("mcp__*", "deny", "mcp__a__b", None, True),  # bare-name + namespace
        ("mcp__a__*(x*)", "deny", "mcp__a__b", "x-1", True),  # principal via spec
    ],
)
def test_rule_fires(
    pattern: str, effect: str, tool: str, target: str | None, fired: bool
) -> None:
    (parsed,) = _parsed(pattern)
    candidates = candidate_principals(tool, target)
    assert rule_matches(parsed, tool, effect, candidates) is fired


@pytest.mark.parametrize("effect", ["deny", "ask"])
def test_principal_rule_with_empty_candidates_after_split(effect: str) -> None:
    # bash target " ; ; " splits to nothing: still no candidates to match
    parsed = parse_pattern("bash(rm *)")
    assert (
        rule_matches(parsed, "bash", effect, candidate_principals("bash", " ; ; "))
        is False
    )


# ---------------------------------------------------------------------------
# precedence: effect wins, specificity and order do not participate
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("effects", "winner"),
    [
        (["allow"], "allow"),
        (["ask"], "ask"),
        (["deny"], "deny"),
        (["allow", "ask"], "ask"),
        (["ask", "allow"], "ask"),  # input order irrelevant
        (["allow", "deny"], "deny"),  # the more specific allow loses (ADR-009)
        (["deny", "allow"], "deny"),
        (["ask", "deny"], "deny"),
        ([], None),
    ],
)
def test_resolve_winner(effects: list[str], winner: str | None) -> None:
    assert resolve_winner(effects) == winner


def test_precedence_is_effect_first() -> None:
    # The acceptance row's "冲突效果": `allow bash(rm -rf keep*)` (specific,
    # permissive) vs `deny bash(rm *)` (loose, protective), both on the
    # specific command. Both fire; the DENY answers. Specificity — the tie
    # every other rule language reaches for — plays no part (ADR-009).
    rules = _parsed("bash(rm -rf keep*)", "bash(rm *)")
    effects = ["allow", "deny"]
    hits = match_rules(rules, effects, "bash", "rm -rf keep")
    assert hits == (0, 1)
    assert resolve_winner(effects[i] for i in hits) == "deny"
    # Reversing authoring order changes nothing: order never breaks ties.
    reversed_rules = _parsed("bash(rm *)", "bash(rm -rf keep*)")
    hits = match_rules(reversed_rules, ["deny", "allow"], "bash", "rm -rf keep")
    assert resolve_winner(effects[i] for i in hits) == "deny"


def test_match_rules_preserves_authored_order() -> None:
    rules = _parsed("read_file", "write_file(*.env)", "bash(git *)")
    hits = match_rules(rules, ["allow", "deny", "ask"], "write_file", "prod.env")
    assert hits == (1,)  # the other two name different tools
    # two hits keep authoring order (the winner's REPORTING identity rides
    # this order — first authored rule of the winning effect):
    both = _parsed("write_file(*.env)", "write_file")
    assert match_rules(both, ["deny", "allow"], "write_file", "prod.env") == (0, 1)


def test_match_rules_rejects_misaligned_inputs() -> None:
    rules = _parsed("read_file")
    with pytest.raises(ValueError):
        match_rules(rules, [], "read_file", None)


# ---------------------------------------------------------------------------
# the leaf's leaf-ness, and the shared vocabularies it restates
# ---------------------------------------------------------------------------


def test_rules_module_imports_no_app_or_runtime_modules() -> None:
    """The one property that lets ``app.config.schema`` import this module to
    validate patterns at load time without a cycle: it is stdlib-only. An
    ``import app.*`` here would make schema↔permissions a real edge, not a
    leaf, and the "grammar is a pure function of the authored string" claim
    would need the whole config layer to even run a test."""
    tree = ast.parse(RULES_MODULE.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    offenders = {
        m for m in imported if m == "app" or m.startswith("app.") or m == "pydantic"
    }
    assert not offenders, f"rules.py reached outside the stdlib: {offenders}"


def test_restated_vocabularies_match_their_sources() -> None:
    """rules.py hardcodes what it cannot import (it is a leaf): the MCP name
    prefix, the tool-name charset, and the two composite-target tool names.
    Each restatement is pinned to its authority here, so the day any of them
    drifts, this test fails instead of the grammar quietly disagreeing with
    the wire."""
    from app.agent.model import MCP_TOOL_PREFIX, TOOL_NAME_PATTERN
    from app.tools.builtin import BUILTIN_TOOL_SPECS

    assert parse_pattern("mcp__*").tool == MCP_TOOL_PREFIX
    for name in ("bash", "mcp__fs-demo__read"):
        # valid per both grammars (pattern strings, not precompiled objects)
        assert re.match(TOOL_NAME_PATTERN, name)
        assert parse_pattern(name) is not None
    with pytest.raises(PatternSyntaxError):
        parse_pattern("a/b")  # TOOL_NAME_PATTERN would reject it too

    composite = {"bash", "move_file"}
    spec_names = {spec.name for spec in BUILTIN_TOOL_SPECS}
    assert composite <= spec_names, (
        "candidate_principals splits targets by these names; if a rename "
        "ever strands them, the split becomes dead code quietly"
    )


def test_permission_effect_values_are_the_precedence_strings() -> None:
    from app.config.schema import PermissionEffect

    assert [e.value for e in PermissionEffect] and all(
        e.value in {"deny", "ask", "allow"} for e in PermissionEffect
    )
    # resolve_winner speaks the enum's str form directly (StrEnum equality).
    assert resolve_winner([PermissionEffect.ALLOW, PermissionEffect.DENY]) == "deny"
