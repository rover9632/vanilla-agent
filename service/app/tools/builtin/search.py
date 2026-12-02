"""Search the workspace from inside the sandbox (docs/plan.md T6.6).

Two tools, both read-only, both executed as **argv inside the container** rather
than as Python in the service process. That choice is the point of this file:

* the binaries (``fd``, ``rg``) are prebaked in the image (docs/sandbox.md §2), so
  nothing here can be coaxed into running code the agent wrote;
* :mod:`app.tools` may not spawn processes at all (the layering guard bans
  ``subprocess``/``socket``/``platform``), which is what keeps the container the only
  place agent-directed execution happens;
* and the workspace is the *same bytes* on both sides (ADR-006), so a search result
  lines up with what ``read_file`` returns one call later.

The consequence is that these tools need a sandbox to answer at all
(:func:`app.tools.builtin._exec.sandbox_of` refuses loudly when there is none) — no
silent host-side fallback, because a search whose result set depends on which engine
ran it is a question nobody can answer afterwards.

Paths in and out are workspace-relative, exactly like the file tools: the ``path``
argument is proven contained on the host before it is handed over, and ``./``-prefixed
output is normalized on the way back, so ``src/a.py`` is the same string in a glob
result, a grep hit and a ``read_file`` call.

Determinism, in two places, on purpose: ``rg --sort path`` (its default walk is
parallel) and a sort of ``fd``'s output here. The reason is not tidiness — a result
the model reads twice and gets in a different order is a result it cannot cite.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from typing import Annotated, Any, Final, Literal

from pydantic import BaseModel, Field

from app.tools.base import (
    TOOL_ARGS_MODEL_CONFIG,
    ToolContext,
    ToolKind,
    ToolResult,
    ToolSpec,
)
from app.tools.builtin import _exec
from app.tools.builtin._exec import (
    HARD_MAX_RESULTS,
    SandboxFault,
    bounded,
    first_line,
    fold_traceback,
    inner_timeout,
    inside_path,
    strip_dot_prefix,
)
from app.workspace.paths import InvalidPathError, PathEscapeError, WorkspacePathError

__all__ = ["SEARCH_TOOL_SPECS", "glob", "grep"]

#: Matches a tool returns when the model does not ask for a number. Small enough that
#: one result cannot eat a context window, large enough that "find the tests" does
#: not take three calls.
DEFAULT_MATCHES: Final = 200

#: Longest line kept from a match (``rg --max-columns``). A minified asset or a
#: base64 blob is one line of megabytes; rg truncates it and says so.
MAX_MATCH_LINE_BYTES: Final = 1000

#: Never searched, hidden or not: git's internals are not a user's code, and with
#: ``--hidden`` they would dominate every result set.
VCS_EXCLUDE_GLOB: Final = "!**/.git/**"

OutputMode = Literal["content", "files_with_matches", "count"]

ArgvFor = Callable[[Mapping[str, Any], str], list[str]]
ResultFor = Callable[[ToolContext, Mapping[str, Any], Any, str], ToolResult]


class GlobArgs(BaseModel):
    model_config = TOOL_ARGS_MODEL_CONFIG

    pattern: Annotated[str, Field(min_length=1, max_length=512)] = Field(
        description="glob pattern matched against file names, e.g. '*.py' or "
        "'tests/**/test_*.py'"
    )
    path: Annotated[str, Field(max_length=4096)] = Field(
        default=".", description="workspace-relative directory to search under"
    )
    limit: Annotated[int, Field(ge=1, le=HARD_MAX_RESULTS)] | None = Field(
        default=None, description=f"maximum paths to return (default {DEFAULT_MATCHES})"
    )
    include_hidden: bool = Field(
        default=False, description="also match dot-files and git-ignored paths"
    )


class GrepArgs(BaseModel):
    model_config = TOOL_ARGS_MODEL_CONFIG

    pattern: Annotated[str, Field(min_length=1, max_length=1024)] = Field(
        description="regular expression, or literal text with fixed_strings=true"
    )
    path: Annotated[str, Field(max_length=4096)] = Field(
        default=".", description="workspace-relative file or directory to search"
    )
    glob: Annotated[str, Field(min_length=1, max_length=512)] | None = Field(
        default=None, description="file-name filter, e.g. '*.py' or '!vendor/*'"
    )
    output_mode: OutputMode = Field(
        default="content",
        description="'content' prints path:line:text, 'files_with_matches' only the "
        "files, 'count' the per-file match counts",
    )
    ignore_case: bool = Field(default=False, description="case-insensitive matching")
    fixed_strings: bool = Field(
        default=False, description="treat pattern as literal text, not a regex"
    )
    context: Annotated[int, Field(ge=0, le=20)] = Field(
        default=0, description="lines of context around each content match"
    )
    include_hidden: bool = Field(
        default=False, description="also search dot-files and git-ignored paths"
    )
    limit: Annotated[int, Field(ge=1, le=HARD_MAX_RESULTS)] | None = Field(
        default=None, description=f"maximum lines to return (default {DEFAULT_MATCHES})"
    )


# ---------------------------------------------------------------------------
# handlers
# ---------------------------------------------------------------------------


async def glob(ctx: ToolContext, args: Mapping[str, Any]) -> ToolResult:
    return await _answer(ctx, args, _glob_argv, _glob_result)


async def grep(ctx: ToolContext, args: Mapping[str, Any]) -> ToolResult:
    return await _answer(ctx, args, _grep_argv, _grep_result)


async def _answer(
    ctx: ToolContext, args: Mapping[str, Any], argv_for: ArgvFor, shape_for: ResultFor
) -> ToolResult:
    """Resolve the search root, run one command, shape the answer.

    The exception set is deliberately the same shape the file tools use: a path that
    leaves the workspace and a sandbox that refused both become results, everything
    else propagates (a bug must reach the log, not the model).
    """
    try:
        rel = _search_root(ctx, args.get("path", "."))
        argv = argv_for(args, rel)
        result = await _exec.run(
            ctx, argv, timeout_s=inner_timeout(ctx.limits.timeout_s, None)
        )
    except SandboxFault as fault:
        return ToolResult.error(fault.message, code=fault.code)
    except WorkspacePathError as exc:
        return ToolResult.error(_path_refusal(exc))
    return shape_for(ctx, args, result, rel)


def _search_root(ctx: ToolContext, value: Any) -> str:
    """Prove the search root is inside the workspace and spell it container-side."""
    if not isinstance(value, str):
        raise SandboxFault(
            "the search path must be a workspace-relative string.",
            "args_invalid",
        )
    return inside_path(ctx.workspace, value)


def _path_refusal(exc: WorkspacePathError) -> str:
    """The path layer's refusal, in the search tools' voice.

    A search root that escaped would not merely return nothing — it would be the
    service process looking at another user's bytes with the agent's eyes, so the
    message says which paths are legal instead of describing the mechanism.
    """
    named = repr(exc.relative) if exc.relative else "that path"
    if isinstance(exc, InvalidPathError):
        return (
            f"{named} is not a usable search root ({exc}). Search paths are relative "
            "to the workspace root — e.g. ``src``, ``tests/unit``, or ``.`` for the "
            "whole workspace; ``/work/...`` is the container's spelling of the same "
            "tree."
        )
    if isinstance(exc, PathEscapeError):
        return (
            f"{named} resolves outside the workspace, so it was not searched. Name a "
            "directory inside it (``.`` is the whole workspace)."
        )
    return f"{named}: {exc}"


# ---------------------------------------------------------------------------
# glob
# ---------------------------------------------------------------------------


def _glob_probe(limit: int) -> int:
    """How many paths ``fd`` may return before this call sorts and caps them.

    ``fd`` stops at ``--max-results`` without saying which N of the tree it picked
    (the walk is parallel), so the probe is deliberately wider than what is shown:
    a sorted prefix of five times the request is a stable, meaningful answer, and the
    note says when even that was cut off.
    """
    return min(max(limit * 5, 1000), HARD_MAX_RESULTS)


def _glob_argv(args: Mapping[str, Any], rel: str) -> list[str]:
    limit = args.get("limit") or DEFAULT_MATCHES
    argv = [
        "fd",
        "--glob",
        "--type",
        "f",
        "--max-results",
        str(_glob_probe(limit)),
        "--exclude",
        ".git",
    ]
    if args.get("include_hidden"):
        argv.append("--hidden")
    # `--` ends fd's option parsing, so a pattern like `-name` is a pattern and not
    # a flag — argv is passed to the container verbatim, but the pattern is not ours
    # to trust either way.
    argv += ["--", str(args["pattern"])]
    if rel:
        argv.append(rel)
    return argv


def _glob_result(
    ctx: ToolContext, args: Mapping[str, Any], result: Any, rel: str
) -> ToolResult:
    if result.timed_out:
        return ToolResult.error(
            f"the search was killed after {ctx.limits.timeout_s:g}s (this build's "
            "limit for glob). Narrow the pattern or the path — a wide ``**/*`` walk "
            "of a large tree is the usual cause."
        )
    if result.exit_code not in (0, 1):
        # fd exits 1 for "nothing matched", which is an answer, not a failure.
        return ToolResult.error(_failure_text("glob", result))

    paths = sorted(strip_dot_prefix(line) for line in result.stdout.split("\n") if line)
    limit = args.get("limit") or DEFAULT_MATCHES
    shown = paths[:limit]
    if not shown:
        where = f" under {args['path']!r}" if rel else " in the workspace"
        return ToolResult.text(f"no files match {args['pattern']!r}{where}.", matches=0)

    notes: list[str] = []
    if len(paths) > len(shown):
        notes.append(
            f"{len(paths) - len(shown)} more matches not shown; raise limit or "
            "narrow the pattern"
        )
    elif len(paths) >= _glob_probe(limit):
        notes.append(
            f"the search stopped at {len(paths)} files; narrow the pattern for a "
            "complete list"
        )
    kept, cut = bounded("\n".join(shown), budget=ctx.limits.max_result_bytes)
    notes += cut
    if notes:
        kept = f"{kept}\n… [{' ; '.join(notes)}]"
    return ToolResult.text(kept, matches=len(shown), scanned=len(paths))


# ---------------------------------------------------------------------------
# grep
# ---------------------------------------------------------------------------


def _grep_argv(args: Mapping[str, Any], rel: str) -> list[str]:
    mode = args.get("output_mode") or "content"
    argv = [
        "rg",
        "--color",
        "never",
        "--sort",
        "path",
        "--glob",
        VCS_EXCLUDE_GLOB,
        "--max-columns",
        str(MAX_MATCH_LINE_BYTES),
        "--max-columns-preview",
    ]
    if mode == "content":
        argv += ["--no-heading", "--with-filename", "--line-number"]
        context = args.get("context") or 0
        if context:
            argv += ["--context", str(context)]
    elif mode == "files_with_matches":
        argv += ["--files-with-matches"]
    else:
        argv += ["--count", "--with-filename"]
    if args.get("ignore_case"):
        argv.append("--ignore-case")
    if args.get("fixed_strings"):
        argv.append("--fixed-strings")
    if args.get("include_hidden"):
        argv.append("--hidden")
    glob_filter = args.get("glob")
    if glob_filter:
        argv += ["--glob", str(glob_filter)]
    argv += ["--", str(args["pattern"])]
    if rel:
        argv.append(rel)
    return argv


def _grep_result(
    ctx: ToolContext, args: Mapping[str, Any], result: Any, rel: str
) -> ToolResult:
    pattern = args["pattern"]
    if result.timed_out:
        return ToolResult.error(
            f"the search was killed after {ctx.limits.timeout_s:g}s (this build's "
            f"limit for grep). Narrow the pattern{pattern!r} or the path — an "
            "unanchored pattern over a large tree is the usual cause."
        )
    if result.exit_code not in (0, 1):
        return ToolResult.error(_failure_text("grep", result))

    lines = [strip_dot_prefix(line) for line in result.stdout.split("\n") if line]
    if result.exit_code == 1 or not lines:
        where = f" in {args['path']!r}" if rel else " in the workspace"
        filtered = f" (file filter {args['glob']!r})" if args.get("glob") else ""
        return ToolResult.text(
            f"no matches for {pattern!r}{where}{filtered}.", matches=0
        )

    mode = args.get("output_mode") or "content"
    limit = args.get("limit") or DEFAULT_MATCHES
    body = _grouped(lines) if mode == "content" else "\n".join(lines)
    kept, notes = bounded(body, max_lines=limit, budget=ctx.limits.max_result_bytes)
    if notes:
        kept = f"{kept}\n… [{' ; '.join(notes)}]"
    if mode == "content":
        matches, files = _content_counts(lines)
    else:
        # One row per file in both narrowed modes.
        matches = files = len(lines)
    return ToolResult.text(kept, matches=matches, files=files)


#: ``rg --no-heading`` writes a match as ``path:line:text`` and a context line as
#: ``path-line-text``; a count row is ``path:count`` and a files row is a bare path.
#: Three shapes, so three patterns — and no heuristic that guesses from punctuation
#: inside the matched text.
_RG_MATCH: Final = re.compile(r"^(?P<file>.+?):(?P<line>\d+):")
_RG_CONTEXT: Final = re.compile(r"^(?P<file>.+?)-(?P<line>\d+)-")


def _row_file(line: str) -> str:
    """The file a *content*-mode line belongs to, or ``""`` for a separator."""
    for pattern in (_RG_MATCH, _RG_CONTEXT):
        found = pattern.match(line)
        if found is not None:
            return str(found.group("file"))
    return ""


def _grouped(lines: Sequence[str]) -> str:
    """A blank line between files, the way ``rg`` groups them for a human.

    With ``--no-heading`` every line stays self-contained (``path:line:text``), which
    is worth the repetition against a result the model can quote; the blank only marks
    where a new file starts. A ``--`` hunk separator already separates, so no blank is
    stacked on top of it.
    """
    out: list[str] = []
    previous = ""
    for line in lines:
        head = _row_file(line)
        if head and head != previous and previous and out and out[-1] != "--":
            out.append("")
        if head:
            previous = head
        out.append(line)
    return "\n".join(out)


def _content_counts(lines: Sequence[str]) -> tuple[int, int]:
    """``(match lines, files)`` for content mode.

    Counting only ``path:line:`` rows keeps context lines out of the match total —
    otherwise ``context=5`` would report more matches than the pattern has.
    """
    files: set[str] = set()
    matches = 0
    for line in lines:
        if _RG_MATCH.match(line):
            matches += 1
            head = _row_file(line)
            if head:
                files.add(head)
    return matches, len(files)


# ---------------------------------------------------------------------------
# shared failure text
# ---------------------------------------------------------------------------


def _failure_text(tool: str, result: Any) -> str:
    """A non-zero, non-"no match" exit: the tool's own words, bounded.

    ``rg``/``fd`` diagnostics are about the pattern or the path — exactly what the
    model must fix — so they are quoted: one line, a traceback folded to its last
    line if the program dumped one, and never a host path (the container only knows
    ``/work``).
    """
    detail = (result.stderr or result.stdout or "").strip()
    folded, _frames = fold_traceback(detail)
    return (
        f"{tool} failed (exit {result.exit_code}): "
        f"{first_line(folded, 400) or 'no detail'}"
    )


# ---------------------------------------------------------------------------
# specs
# ---------------------------------------------------------------------------


def _pattern_target(args: Mapping[str, Any]) -> str | None:
    """ADR-009's ``ToolName(<principal>)`` for searches: the pattern itself.

    That is what a rule can sensibly name — ``grep(secret*)`` is a policy, a file
    name would not be (the search path is the second argument and a rule that
    matched both would need a two-sided grammar M7 has not decided).
    """
    value = args.get("pattern")
    return value if isinstance(value, str) and value else None


SEARCH_TOOL_SPECS: Final[tuple[ToolSpec, ...]] = (
    ToolSpec.builtin(
        "glob",
        "Find workspace files by glob pattern, e.g. '*.py' or 'tests/**/test_*.py'. "
        "Results are workspace-relative paths sorted by path. Hidden and "
        "git-ignored files are skipped unless include_hidden. Runs inside the "
        f"sandbox, so it needs a live container; up to {DEFAULT_MATCHES} paths by "
        "default. To search file *contents*, use grep.",
        GlobArgs,
        ToolKind.READ,
        handler=glob,
        read_only=True,
        concurrency_safe=True,
        permission_target=_pattern_target,
    ),
    ToolSpec.builtin(
        "grep",
        "Search workspace file contents with a regular expression (literal text via "
        "fixed_strings). Output is path:line:text by default; files_with_matches "
        "returns only the files and count the per-file totals. Use glob to filter "
        "which files are searched, context for surrounding lines, ignore_case or "
        "include_hidden as needed. Hidden files, git-ignored paths and .git are "
        "skipped otherwise. Runs inside the sandbox.",
        GrepArgs,
        ToolKind.READ,
        handler=grep,
        read_only=True,
        concurrency_safe=True,
        permission_target=_pattern_target,
    ),
)
