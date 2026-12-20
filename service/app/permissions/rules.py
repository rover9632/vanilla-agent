"""The permission-rule pattern grammar and matcher (ADR-009, docs/plan.md T7.1).

This module is the **leaf** of :mod:`app.permissions`: it imports nothing from
``app`` (a guard case in ``tests/unit/test_permissions_rules.py`` pins it), so
:mod:`app.config.schema` may import it to validate rule syntax at load time
without opening a dependency cycle. The enum-typed, snapshot-facing layer is
:mod:`app.permissions.types`; the engine (modes, grants, gate wiring) arrives
with T7.2-T7.3.

The grammar, in the form authors meet in ``config/permissions.yaml``::

    pattern   := name | name "(" principal ")"

    name      := [a-zA-Z0-9_-]{1,64}      # an exact tool name, or
                 "mcp__"                  # every MCP tool, or
                 "mcp__" <slug> "__*"     # one server's tool namespace

    principal := <text>                   # exact, or
                 <text> "*"               # prefix match, or
                 "*" <text>               # suffix match

    total length <= 512; comparisons are exact strings (case-sensitive, no
    Unicode folding); a ``*`` means plain ``str.startswith``/``str.endswith``.

Why each shape is what it is:

* **A star is legal in the name part ONLY in the ``mcp__`` spellings.**
  ``bash*`` would silently widen to every future tool whose name starts with
  ``bash`` — an authorization surface that grows on its own is the one
  mistake a config-language review cannot catch after the fact. MCP
  wildcards are the deliberate exception (ADR-007): a server's tool list is
  external truth discovered at connect time, so ``mcp__srv__*`` is how an
  operator says "that whole server" at all.
* **A principal star must anchor at one end.** ``git * push`` (middle star)
  and multi-star globs make an allow rule's reach hard to read, and reading
  one line and knowing exactly what it blesses is the whole point of
  config-as-code (ADR-015). Suffix stars (``*.env``, ``*.example.com``) earn
  their slot because denying by extension or domain is a *protective* shape:
  enumerating every filename that ends in ``.env`` is not.
* **A lone ``*`` is rejected** (as a name and as a principal): every rule
  must anchor on at least a tool name or a non-empty literal. A match-
  anything rule is what a bypass mode is for, and bypass is policy-gated
  (``permissions.yaml`` ``policy.disallow_bypass``) — it must not be
  reachable by typo.
* **The ``*`` in ``git *`` is part of the prefix** (the space is included):
  ``bash(git *)`` matches ``git status`` but not ``gitstatus`` or bare
  ``git``. Authors who mean "the command with or without arguments" write
  two rules; fuzzy word boundaries are a permission smell.
* **``secrets*`` over-matches ``secretsaurus``** — that is prefix semantics,
  not a bug. Directory-scoped rules should spell the boundary: ``secrets/*``.
* **Parentheses in a principal are text.** The principal runs from the
  FIRST ``(`` to the LAST ``)``, so ``bash(echo $(date))`` parses as
  principal ``echo $(date)``. A path like ``a(b.txt)`` is spelled
  ``write_file(a(b.txt))`` and matches; a pattern whose principal itself
  ends in ``)`` plus a closer is indistinguishable — an accepted, documented
  consequence of a grammar with no escape character (keep the language
  reviewable; regex/glob escaping is not).

Matching is evaluated against a call's **candidate principals** (see
:func:`candidate_principals`): a shell command contributes one candidate per
extracted simple command (:func:`extract_commands` — a bashlex AST walk with
a naive operator-split fallback), a move contributes both sides, anything
else one. The
asymmetry is deliberate and fail-safe (:func:`rule_matches`): *deny* and
*ask* fire when ANY candidate matches — so ``deny bash(rm -rf *)`` still
catches ``echo hi; rm -rf /`` — while *allow* holds only when ALL candidates
match — so ``allow bash(git *)`` never blesses ``git log && rm -rf /``.
Effects then combine by **effect precedence, not specificity** (ADR-009):
``deny > ask > allow`` regardless of which rule wrote it or where it came
from (:func:`resolve_winner`).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Final, Literal

import bashlex
from bashlex.ast import node

__all__ = [
    "EFFECTS_BY_PRECEDENCE",
    "MAX_PATTERN_CHARS",
    "MCP_TOOL_PREFIX",
    "ParsedPattern",
    "PatternSyntaxError",
    "candidate_principals",
    "match_rules",
    "parse_pattern",
    "resolve_winner",
    "rule_matches",
]

#: Patterns longer than this are not authoring, they are payloads. 512 is
#: generous against the longest legitimate shapes (a deep path prefix) while
#: keeping one grep-able bound on what a reviewed file may smuggle in.
MAX_PATTERN_CHARS: Final = 512

#: Strictest first (ADR-009). The values are ``PermissionEffect``'s wire
#: strings; this module is a leaf and speaks plain strings — the enum lives
#: in ``app.config.schema`` and ``app.permissions.types`` maps between them.
EFFECTS_BY_PRECEDENCE: Final[tuple[str, ...]] = ("deny", "ask", "allow")

#: ADR-007's namespace marker, restated here (not imported) because the leaf
#: may not reach into ``app.agent.model``. A guard case pins the equality.
MCP_TOOL_PREFIX: Final = "mcp__"

#: One builtin tool name segment (and the whole of an exact MCP tool name,
#: since ``mcp__<slug>__<tool>`` only uses these characters). Mirrors
#: ``app.agent.model.TOOL_NAME_PATTERN``; the equality is a test, not an
#: import, exactly so this file stays dependency-free.
_NAME_SEGMENT_RE: Final = re.compile(r"\A[a-zA-Z0-9_-]{1,64}\Z")

#: ``mcp__<server>__*`` with the star already removed: the server segment is
#: ``SlugStr`` from the config vocabulary (lowercase, digits, hyphens), so a
#: pattern can never wildcard a server that mcp.yaml could not declare.
_MCP_SERVER_WILDCARD_RE: Final = re.compile(
    r"\Amcp__[a-z0-9](?:[a-z0-9-]*[a-z0-9])?__\Z"
)

#: The tool names whose target string is composite. Hardcoded because they
#: are wire names from the builtin catalog (a guard case pins membership in
#: ``BUILTIN_TOOL_NAMES``) and because the ONLY reason to split is the
#: semantics of those two arguments, which no other tool inherits.
_SHELL_TOOL: Final = "bash"
_MOVE_TOOL: Final = "move_file"
_MOVE_SEPARATOR: Final = " -> "

#: Naive shell operator split (``;``, ``|``, ``&``, newlines, including the
#: doubled ``&&``/``||`` forms — a run of these characters splits once).
#: The FALLBACK when bashlex refuses a script (:func:`extract_commands`):
#: not quote-aware, so it over-splits ``echo "a; b"`` and never sees inside
#: ``$(...)``. Over-splitting is the safe direction for deny/ask (they fire
#: on ANY candidate) and for allow (more candidates must all match), but a
#: prefix allow CAN fire on one unparsed segment — see the extract_commands
#: docstring for the fail-open corner this leaves. The sandbox — not this
#: matcher — is the execution boundary for what slips through.
_SHELL_OPERATORS_RE: Final = re.compile(r"[;\n|&]+")

WildcardKind = Literal["prefix", "suffix"]


class PatternSyntaxError(ValueError):
    """A rule pattern that the grammar rejects.

    Carrying the authored text is what lets callers (schema validator,
    config-check) point an operator at the exact line without re-deriving
    it from position.
    """

    def __init__(self, pattern: object, detail: str) -> None:
        self.pattern = pattern if isinstance(pattern, str) else repr(pattern)
        super().__init__(f"invalid permission pattern {self.pattern!r}: {detail}")


@dataclass(frozen=True)
class ParsedPattern:
    """One compiled rule pattern: the author text plus its parsed shape.

    ``tool`` is the literal name or name-prefix (star removed);
    ``principal`` is ``None`` for a bare-name rule and otherwise the literal
    with its single star removed, matched per ``principal_wildcard``.
    """

    raw: str
    tool: str
    tool_wildcard: bool
    principal: str | None = None
    principal_wildcard: WildcardKind | None = None

    def matches_tool(self, name: str) -> bool:
        if self.tool_wildcard:
            return name.startswith(self.tool)
        return name == self.tool

    def matches_principal(self, value: str) -> bool:
        if self.principal is None:
            return False  # a bare-name rule has no principal to match
        if self.principal_wildcard == "prefix":
            return value.startswith(self.principal)
        if self.principal_wildcard == "suffix":
            return value.endswith(self.principal)
        return value == self.principal


def _parse_name(name: str, raw: str) -> tuple[str, bool]:
    """Validate the tool-name part; return (literal, wildcard)."""
    if not name:
        raise PatternSyntaxError(raw, "the tool-name part is empty")
    if "*" in name:
        # Star forms are ONLY the two MCP namespace shapes. `mcp__*` names
        # every MCP server's tools; `mcp__srv__*` names one server's.
        if not name.startswith(MCP_TOOL_PREFIX):
            raise PatternSyntaxError(
                raw,
                "a '*' in the tool name is legal only as 'mcp__*' or "
                "'mcp__<server>__*' — a wildcard on an ordinary name would "
                "silently widen over future tools",
            )
        literal = name[:-1]
        if literal == MCP_TOOL_PREFIX:
            return literal, True
        if _MCP_SERVER_WILDCARD_RE.match(literal):
            return literal, True
        raise PatternSyntaxError(
            raw,
            "expected 'mcp__*' or 'mcp__<server>__*' (the server segment is "
            "a lowercase slug, and the star must be the whole tool segment)",
        )
    if not _NAME_SEGMENT_RE.match(name):
        raise PatternSyntaxError(
            raw,
            "the tool name must be 1-64 characters of [a-zA-Z0-9_-] "
            "(a bare '*' matches everything and is not a rule)",
        )
    return name, False


def _parse_principal(text: str, raw: str) -> tuple[str, WildcardKind | None]:
    """Validate the parenthesised part; return (literal, wildcard kind)."""
    stars = text.count("*")
    if stars == 0:
        if not text.strip():
            raise PatternSyntaxError(
                raw, "the principal (text inside the parentheses) is empty"
            )
        return text, None
    if stars > 1:
        raise PatternSyntaxError(
            raw, "at most one '*' is allowed, anchored at the start or the end"
        )
    if text.startswith("*"):
        literal = text[1:]
        kind: WildcardKind = "suffix"
    elif text.endswith("*"):
        literal = text[:-1]
        kind = "prefix"
    else:
        raise PatternSyntaxError(
            raw, "a '*' must be the first or the last character of the principal"
        )
    if not literal.strip():
        raise PatternSyntaxError(
            raw,
            "a lone '*' matches everything and is not a rule — a bare-name "
            "pattern (no parentheses) already names the whole tool",
        )
    return literal, kind


def parse_pattern(raw: str) -> ParsedPattern:
    """Compile one authored pattern, or raise :class:`PatternSyntaxError`.

    Pure and total over valid input; every rejection says which production of
    the grammar was broken, because the operator editing the file is the
    reader (ADR-015: a rejected rule must be fixable without reading source).
    """
    if not raw:
        raise PatternSyntaxError(raw, "a pattern must not be empty")
    if len(raw) > MAX_PATTERN_CHARS:
        raise PatternSyntaxError(
            raw[:MAX_PATTERN_CHARS] + "…",
            f"longer than {MAX_PATTERN_CHARS} characters",
        )
    if raw != raw.strip():
        raise PatternSyntaxError(raw, "has leading or trailing whitespace")

    open_at = raw.find("(")
    if open_at == -1:
        if ")" in raw:
            raise PatternSyntaxError(
                raw,
                "contains ')' without an opening '(' — a principal needs "
                "the parenthesised form ToolName(principal)",
            )
        tool, tool_wildcard = _parse_name(raw, raw)
        return ParsedPattern(raw=raw, tool=tool, tool_wildcard=tool_wildcard)

    close_at = raw.rfind(")")
    if close_at != len(raw) - 1:
        raise PatternSyntaxError(
            raw,
            "the closing ')' must end the pattern (the principal runs "
            "from the first '(' to the last ')')",
        )
    # No unbalanced-parentheses branch here: the two checks above already make
    # open_at < close_at == len(raw)-1 the only surviving shape.
    tool, tool_wildcard = _parse_name(raw[:open_at], raw)
    principal, principal_wildcard = _parse_principal(raw[open_at + 1 : close_at], raw)
    return ParsedPattern(
        raw=raw,
        tool=tool,
        tool_wildcard=tool_wildcard,
        principal=principal,
        principal_wildcard=principal_wildcard,
    )


def candidate_principals(tool_name: str, target: str | None) -> tuple[str, ...]:
    """One call's permission target, as the candidates rules match against.

    ``target`` is what ``ToolSpec.target_for(args)`` produced (T6.1's seam):
    a path, a command, a host, a search pattern — or ``None`` when the tool
    exposes no principal. Composite targets are decomposed here so the
    matcher never has to know they exist twice:

    * ``bash`` — one candidate per simple command extracted from the script
      (:func:`extract_commands`), so a prefix rule sees each command of a
      chain — and each command nested in ``$(...)``, a subshell, or a loop
      body — not just its head.
    * ``move_file`` — the spec's target is ``"src -> dst"`` (fs.py's
      ``_move_target``); BOTH sides become candidates, because a rule that
      protects a location must catch moving out of it and moving into it
      alike. A path containing the literal ``" -> "`` over-splits — the safe
      direction (deny/ask match on any, allow needs all).
    * anything else — the target verbatim (no stripping: for path-shaped
      targets the exact string is what the call acts on).

    An empty tuple means "this call has no principal": bare-name rules can
    still match it, principal rules never will (:func:`rule_matches`).
    """
    if not target:
        return ()
    if tool_name == _SHELL_TOOL:
        return extract_commands(target)
    if tool_name == _MOVE_TOOL and _MOVE_SEPARATOR in target:
        sides = (side.strip() for side in target.split(_MOVE_SEPARATOR))
        return tuple(side for side in sides if side)
    return (target,)


def rule_matches(
    parsed: ParsedPattern,
    tool_name: str,
    effect: str,
    candidates: Sequence[str],
) -> bool:
    """Whether one compiled rule fires for one call.

    * A bare-name rule matches on the tool name alone — including a call
      with no candidates ("allow read_file" means every read_file call).
    * A principal rule NEVER matches a target-less call: inventing an empty
      principal to satisfy ``bash(git *)`` would be the engine guessing what
      a tool's arguments meant.
    * deny/ask: ANY candidate matching fires them (protective effects widen
      on uncertainty). allow: ALL candidates must match (permissive effects
      narrow on uncertainty). This is the one place effect semantics enter
      the matcher, and it is why the split cannot happen at precedence time
      instead: by then the question "did this rule fire" must already have
      been answered per rule.
    """
    if not parsed.matches_tool(tool_name):
        return False
    if parsed.principal is None:
        return True
    if not candidates:
        return False
    if effect == "allow":
        return all(parsed.matches_principal(candidate) for candidate in candidates)
    return any(parsed.matches_principal(candidate) for candidate in candidates)


def resolve_winner(effects: Iterable[str]) -> str | None:
    """The strictest effect among matched rules, or ``None`` for none.

    Effect wins over specificity, position, and source (ADR-009): a deny is
    a deny whether it is the only rule or the loosest one, and the reason
    the rule SET answers a call is exactly this function, not a merge.
    """
    present = set(effects)
    for effect in EFFECTS_BY_PRECEDENCE:
        if effect in present:
            return effect
    return None


def match_rules(
    patterns: Sequence[ParsedPattern],
    effects: Sequence[str],
    tool_name: str,
    target: str | None,
) -> tuple[int, ...]:
    """Indexes of every rule that fires, in authored order.

    Input order is preserved and meaningful: the caller reports ALL matches
    (audit shows what else wanted a word) while the *winner*'s identity —
    first authored rule of the winning effect — is resolved by
    :func:`resolve_winner` plus that order, never by specificity.
    """
    candidates = candidate_principals(tool_name, target)
    return tuple(
        index
        for index, (parsed, effect) in enumerate(zip(patterns, effects, strict=True))
        if rule_matches(parsed, tool_name, effect, candidates)
    )


def extract_commands(script: str) -> tuple[str, ...]:
    """One bash call's candidates: each simple command, source order.

    A ``bashlex.parse`` walk emits every ``command`` node's original source
    slice (``script[start:end]``, quotes preserved). Children live under
    several attribute names — ``parts``, ``list`` (compound bodies: subshell/
    ``while``/``if``/function), ``command`` (``$(...)``/``<(...)``), ``name``/
    ``body`` (function) — so the walk sweeps ``vars()``, not ``parts`` alone;
    a parts-only walk silently drops loop and subshell bodies, the exact
    commands a deny must catch. On that path the common dangerous shapes are
    covered: ``ls $(rm -rf /)`` yields both ``ls $(rm -rf /)`` AND ``rm -rf
    /``, so ``deny bash(rm -rf *)`` fires on the inner candidate.

    Two corners are ACCEPTED (the caller's whitelist is documentation, not a
    sandbox — ``docs/sandbox.md`` is the execution boundary):

    * A command node's slice INCLUDES its redirections, so ``cat x > f`` is
      the single candidate ``cat x > f``. ``bash(cat *)`` matches it and an
      allow blesses the write — prefix semantics cannot see "reads vs writes"
      through the same head word. Operators who must not bless writes allow
      the read command but keep the target path ask-gated separately.
    * bashlex does not parse inside ``${...}`` parameter expansions, so
      ``grep "p${x:-$(rm -rf /)}" .`` produces ONE candidate (the whole
      ``grep`` text, the inner ``rm`` invisible). ``deny bash(rm -rf *)``
      misses it — this is a genuine fail-open. It needs quoting gymnastics a
      model rarely writes and the sandbox caps if it does; not worth a
      hand-written shell parser here (that would have to BE a shell).

    ``bashlex.parse`` raises on valid-but-unsupported bash (``$(( ))``
    arithmetic, ``[[ ]]``) — that drops to the naive split, which over-splits
    quoted separators (extra candidates → deny/ask still fire on ANY, allow
    needs ALL, so it fails closed) but never sees inside ``$(...)``. A script
    with no command node at all (comment-only) → empty tuple → no principal
    rule matches → the default-mode floor (exec ⇒ ask) decides.
    """
    try:
        parsed = bashlex.parse(script)
    except Exception:  # noqa: BLE001 - a parser we do not own may reject valid bash
        segments = _SHELL_OPERATORS_RE.split(script)
        return tuple(seg for seg in (s.strip() for s in segments) if seg)

    results: list[tuple[int, int, str]] = []
    visited: set[int] = set()

    def walk(obj: object) -> None:
        if isinstance(obj, node):
            if id(obj) in visited:
                return
            visited.add(id(obj))

            if getattr(obj, "kind", None) == "command":
                pos = getattr(obj, "pos", None)
                if pos is not None:
                    start, end = pos
                    results.append((start, end, script[start:end]))

            for value in vars(obj).values():
                walk(value)

        elif isinstance(obj, (list, tuple)):
            for item in obj:
                walk(item)

    for root in parsed:
        walk(root)

    # Restore source order.
    results.sort(key=lambda item: item[0])
    return tuple(command for _, _, command in results)
