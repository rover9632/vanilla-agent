"""The workspace file tools (docs/plan.md T6.5; ADR-006).

Six tools, all host-side. ADR-006 makes a user's workspace directory the *same
bytes* the container mounts at ``/work``, so reading or writing here is correct
without a ``docker exec`` round-trip and without a container at all — which is what
keeps these six testable against a temp directory while ``bash``/``glob`` (T6.6)
still owe their behaviour to the sandbox.

Path safety is **not** implemented in this module. Every path reaching ``os`` or
``open`` here comes from :class:`app.workspace.paths.WorkspacePaths`
(``resolve``/``lexical``/``atomic_write_bytes``), the single place that proves a
user-named path stays inside the workspace (§8.4); nothing in this file builds a
path out of a model-supplied string. What it does own is the *semantics* a model
reads: a line-numbered window it can page through, a ``str_replace`` that refuses
an ambiguous match instead of guessing, a diff it can check its own work against,
and refusals that name the next action rather than a Python exception.

The rules worth knowing before calling any of them
--------------------------------------------------
* **Workspace-relative paths.** ``notes/a.py``, never ``/work/notes/a.py`` — the
  container's mount point is not a path this layer resolves, and an absolute one
  would name someone else's file (§8.4). The refusal says so, because the ``/work``
  spelling a model saw in ``bash`` output is its first guess.
* **Text, UTF-8, bounded.** A NUL byte near the start means binary and gets a
  refusal pointing at ``bash``; a file that is not valid UTF-8 gets the byte offset
  where it stops being text. Nothing is silently re-encoded — a tool that swapped a
  bad byte for U+FFFD on the way through would corrupt a file it was only asked to
  look at.
* **A symlink is an entry, not a door.** Reads follow links that stay inside and
  refuse one that leaves (:meth:`WorkspacePaths.resolve`). Writes refuse a target
  that *is* a link (:meth:`WorkspacePaths.atomic_write_bytes`): they replace
  content, they do not re-point names. Remove and move act on the entry
  (:meth:`WorkspacePaths.lexical`), so cleaning up a stray ``ln -s /etc x`` is
  possible without this process ever touching ``/etc``.
* **No half-written files.** Writes land in a temp file in the target's own
  directory and are renamed into place, so a cancelled run or a crash cannot leave
  a truncated file where a complete one was.

Every operation runs in a worker thread (``asyncio.to_thread``, the same shape
:mod:`app.db.artifacts` uses): these are small blocking syscalls, and the event
loop's only job during them is the rest of the process. Cancellation is still
honored at the boundary (invariant #3) — a file op that has begun finishes in the
thread, and the next await site raises, which is the same contract every other
effect in this service has. The dispatcher keeps a write from overlapping the reads
around it (T6.2), and only the two read-only tools claim ``concurrency_safe``.
"""

from __future__ import annotations

import asyncio
import difflib
import errno
import os
import stat
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Final

from pydantic import BaseModel, Field

from app.tools.base import (
    TOOL_ARGS_MODEL_CONFIG,
    ToolContext,
    ToolKind,
    ToolLimits,
    ToolResult,
    ToolSpec,
    truncate_text,
)
from app.workspace.paths import (
    WORKSPACE_DIR_MODE,
    InvalidPathError,
    PathEscapeError,
    UnsafeWriteError,
    WorkspacePathError,
    WorkspacePaths,
)

__all__ = [
    "FS_TOOL_SPECS",
    "delete_file",
    "edit_file",
    "list_dir",
    "move_file",
    "read_file",
    "write_file",
]

#: The largest file any of these tools holds in memory. ``read_file`` stops
#: scanning at it, ``edit_file``/``write_file`` refuse beyond it, and the number is
#: a ceiling rather than a tuned one: past a few megabytes the right tool is
#: ``grep``/``bash`` (T6.6), which streams instead of materializing.
MAX_TEXT_BYTES: Final = 4 * 1024 * 1024

#: Bytes inspected to decide "text or binary". A NUL cannot appear in valid UTF-8
#: text, so a small prefix answers the question without reading a large file.
BINARY_SNIFF_BYTES: Final = 8192

#: Lines ``read_file`` returns when ``limit`` is omitted.
READ_DEFAULT_LINES: Final = 2000

#: Where a "not unique" refusal lists the matches it found. More is noise; fewer
#: would make the model re-read the file to find the second one.
MATCH_LOCATIONS_LISTED: Final = 8

#: Entries ``list_dir`` returns for one directory.
LIST_MAX_ENTRIES: Final = 500

#: Bytes held back from the result budget for the note that explains a cut.
#: Spending the whole budget on lines and then appending a note would exceed the
#: cap the dispatcher applies anyway (T6.2) and lose the note to its own
#: truncation — the explanation is the part that changes the next turn.
NOTE_RESERVE_BYTES: Final = 256

#: Context lines in a diff (``difflib``'s own default, and enough to place a hunk).
DIFF_CONTEXT_LINES: Final = 3

_BOM_BYTES: Final = b"\xef\xbb\xbf"
_BOM_CHAR: Final = "\ufeff"

#: The workspace-relative spelling the error messages hold up as the right answer.
_PATH_EXAMPLE: Final = "notes/a.py"


class _Fault(Exception):
    """A refusal this module can already phrase for the model.

    Never an :class:`app.core.errors.AppError` (a tool failure is a fact inside a
    run, not an HTTP response — the same reasoning as ``ToolContractError``) and
    never escapes a handler: :func:`_answer` turns it into ``ToolResult.error``.
    Raised rather than returned because every helper would otherwise thread the
    same ``ToolResult`` back up through four layers of "and then read the file".
    """

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class _Text:
    """A decoded workspace file plus the two facts needed to write it back."""

    content: str
    #: True when the file opened with a UTF-8 BOM: stripped for matching, re-added
    #: on write, because dropping it would change bytes the tool never mentioned
    #: touching.
    bom: bool
    crlf: bool
    #: Whether the read stopped at :data:`MAX_TEXT_BYTES` with more file behind it.
    capped: bool


# ---------------------------------------------------------------------------
# argument shapes (the single truth for both the model and the host, T6.1)
# ---------------------------------------------------------------------------

#: A workspace-relative path. The length bound is ``PATH_MAX`` on the one platform
#: this service runs on (§8.4); emptiness is refused here so the model gets
#: "missing argument" instead of a path-grammar essay.
PathArg = Annotated[str, Field(min_length=1, max_length=4096)]


class ReadFileArgs(BaseModel):
    model_config = TOOL_ARGS_MODEL_CONFIG

    path: PathArg = Field(description="workspace-relative file to read")
    offset: Annotated[int, Field(ge=0)] = Field(
        default=0,
        description="number of leading lines to skip (0 starts at the first line)",
    )
    limit: Annotated[int, Field(ge=1)] | None = Field(
        default=None,
        description=f"maximum lines to return (default {READ_DEFAULT_LINES})",
    )


class ListDirArgs(BaseModel):
    model_config = TOOL_ARGS_MODEL_CONFIG

    path: PathArg = Field(
        default=".", description="workspace-relative directory (default: the root)"
    )
    limit: Annotated[int, Field(ge=1)] | None = Field(
        default=None,
        description=f"maximum entries to return (default {LIST_MAX_ENTRIES})",
    )


class WriteFileArgs(BaseModel):
    model_config = TOOL_ARGS_MODEL_CONFIG

    path: PathArg = Field(description="workspace-relative file to create or replace")
    content: str = Field(
        default="", description="whole new contents ('' makes an empty file)"
    )


class EditFileArgs(BaseModel):
    model_config = TOOL_ARGS_MODEL_CONFIG

    path: PathArg = Field(description="workspace-relative file to edit")
    old_string: Annotated[str, Field(min_length=1)] = Field(
        description="exact text to replace, taken verbatim from read_file"
    )
    new_string: str = Field(description="replacement text ('' deletes the match)")
    replace_all: bool = Field(
        default=False, description="replace every occurrence instead of requiring one"
    )


class DeleteFileArgs(BaseModel):
    model_config = TOOL_ARGS_MODEL_CONFIG

    path: PathArg = Field(description="workspace-relative file to remove")


class MoveFileArgs(BaseModel):
    model_config = TOOL_ARGS_MODEL_CONFIG

    path: PathArg = Field(description="workspace-relative file to move")
    destination: PathArg = Field(
        description="workspace-relative target path (missing parent directories "
        "are created)",
    )
    overwrite: bool = Field(
        default=False, description="replace an existing file at the destination"
    )


# ---------------------------------------------------------------------------
# handlers
# ---------------------------------------------------------------------------


async def read_file(ctx: ToolContext, args: Mapping[str, Any]) -> ToolResult:
    return await _answer(_read_op, ctx, args)


async def list_dir(ctx: ToolContext, args: Mapping[str, Any]) -> ToolResult:
    return await _answer(_list_op, ctx, args)


async def write_file(ctx: ToolContext, args: Mapping[str, Any]) -> ToolResult:
    return await _answer(_write_op, ctx, args)


async def edit_file(ctx: ToolContext, args: Mapping[str, Any]) -> ToolResult:
    return await _answer(_edit_op, ctx, args)


async def delete_file(ctx: ToolContext, args: Mapping[str, Any]) -> ToolResult:
    return await _answer(_delete_op, ctx, args)


async def move_file(ctx: ToolContext, args: Mapping[str, Any]) -> ToolResult:
    return await _answer(_move_op, ctx, args)


async def _answer(
    op: Callable[[WorkspacePaths, ToolLimits, Mapping[str, Any]], ToolResult],
    ctx: ToolContext,
    args: Mapping[str, Any],
) -> ToolResult:
    """Run *op* off the event loop and translate every refusal into result text.

    One signature for every operation — ``(ws, limits, args)`` — so the error
    translation below is written once. Ops that need no budget name the parameter
    ``_limits``: the shape is the contract, not their appetite for it.

    Three exception families and nothing else, each with one job:
    :class:`_Fault` is already model-facing; :class:`WorkspacePathError` is the path
    layer's containment refusal, which needs the offending relative spelling put
    back; :class:`OSError` is a filesystem fact whose ``str()`` would print
    **the host's absolute path** — deployment layout that must not reach a
    transcript (§8.6), so only ``strerror`` and the caller's own path are quoted.

    Anything else is a bug and propagates, as it does for every other tool: a
    traceback that becomes a tool result is a bug nobody will be told about.
    """
    try:
        return await asyncio.to_thread(op, ctx.workspace, ctx.limits, args)
    except WorkspacePathError as exc:
        return ToolResult.error(_path_message(exc))
    except _Fault as fault:
        return ToolResult.error(fault.message)
    except OSError as exc:
        return ToolResult.error(_oserror_message(exc, args.get("path")))


# ---------------------------------------------------------------------------
# read_file
# ---------------------------------------------------------------------------


def _read_op(
    ws: WorkspacePaths, limits: ToolLimits, args: Mapping[str, Any]
) -> ToolResult:
    rel: str = args["path"]
    offset: int = args["offset"]
    limit: int = args["limit"] or READ_DEFAULT_LINES

    target = ws.resolve(rel)
    _require_readable(ws, rel, target)
    data, capped = _read_head(target)
    _require_text(data, rel)
    text = _decode(data, rel, capped=capped)

    lines = _display_lines(text.content)
    if not lines:
        return ToolResult.text(
            f"{_quote(rel)} is an empty file (0 bytes).", path=rel, lines=0
        )
    if offset >= len(lines):
        raise _Fault(
            f"{_quote(rel)} has {len(lines)} readable lines, so offset {offset} is "
            "past its end"
            + (" (the scan stops at the size limit)" if capped else "")
            + ". Use offset=0, or list_dir to check the file."
        )

    # A reserve is only a reserve if something is left: below four reserves the
    # note budget would starve the lines, so the cap is used whole and the
    # dispatcher's own spill (T6.2) is what explains the cut.
    budget = limits.max_result_bytes
    if budget > 4 * NOTE_RESERVE_BYTES:
        budget -= NOTE_RESERVE_BYTES
    window = lines[offset : offset + limit]
    gutter = max(1, len(str(offset + len(window))))
    out: list[str] = []
    used = 0
    cut_line = False
    for number, line in enumerate(window, start=offset + 1):
        rendered = f"{number:>{gutter}}\t{line}"
        cost = len(rendered.encode()) + 1  # the newline the model reads it with
        if used + cost > budget:
            if budget - used > 0:
                out.append(truncate_text(rendered, budget - used)[0])
                cut_line = True
            break
        out.append(rendered)
        used += cost
    # ``shown`` counts complete lines; a cut line is not one, and the continue
    # point is the line *after* it — a line cannot be paged within, so saying
    # "same offset" would offer a loop that returns the same prefix forever.
    through = offset + len(out) - (1 if cut_line else 0)

    notes: list[str] = []
    if cut_line:
        notes.append(
            f"line {through + 1} cut at the {limits.max_result_bytes:,}-byte result "
            f"budget (bash reads the rest of it); continue with "
            f"offset={through + 1}"
        )
    elif capped:
        # Past the scan cap a total would be a number the model acts on and we
        # cannot know, so the file's size is what gets reported.
        notes.append(
            f"lines {offset + 1}-{through} of a file larger than "
            f"{MAX_TEXT_BYTES:,} bytes; continue with offset={through}"
        )
    elif through < len(lines):
        notes.append(
            f"lines {offset + 1}-{through} of {len(lines)}; "
            f"continue with offset={through}"
        )
    else:
        notes.append(f"end of file ({len(lines)} lines)")
    if text.bom:
        notes.append("the file's UTF-8 byte-order mark is not shown")
    if text.crlf:
        notes.append(
            "the file uses CRLF line endings — include the \\r\\n in old_string"
        )

    body = "".join(f"{line}\n" for line in out)
    if notes:
        body += f"… [{' ; '.join(notes)}]"
    return ToolResult.text(body.rstrip("\n"), path=rel, lines=len(lines))


def _display_lines(content: str) -> list[str]:
    """Split decoded content for display: LF-based, a trailing CR dropped.

    The CR goes only for the gutter layout — an edit's ``old_string`` must still
    match the file byte-for-byte, which is why :class:`_Text` keeps the
    untranslated text and the CRLF note points at the difference.
    """
    if not content:
        return []
    lines = content.split("\n")
    if lines and lines[-1] == "":
        lines.pop()  # a final newline terminates a line, it is not an empty one
    return [line.removesuffix("\r") for line in lines]


# ---------------------------------------------------------------------------
# list_dir
# ---------------------------------------------------------------------------


def _list_op(
    ws: WorkspacePaths, _limits: ToolLimits, args: Mapping[str, Any]
) -> ToolResult:
    rel: str = args["path"]
    limit: int = args["limit"] or LIST_MAX_ENTRIES

    target = ws.resolve(rel, include_root=True)
    if not target.exists():
        if _is_link_entry(ws, rel):
            raise _Fault(
                f"{_quote(rel)} is a symlink whose target does not exist — "
                "delete_file removes the link."
            )
        raise _Fault(
            f"there is no directory at {_quote(rel)}. The workspace root is ``.``; "
            "list_dir on it shows what is there."
        )
    if not target.is_dir():
        raise _Fault(
            f"{_quote(rel)} is a file, not a directory — read it with read_file."
        )

    with os.scandir(target) as scan:
        entries = sorted(scan, key=lambda e: (_entry_kind(e), e.name))
    total = len(entries)

    where = "the workspace root" if rel.strip("/") == "." else _quote(rel)
    lines = [f"{where} — {_count(total, 'entry', 'entries')}"]
    lines += [_entry_label(entry) for entry in entries[:limit]]
    if total > limit:
        lines.append(
            f"… [{total - limit} more entries; raise limit or narrow the path]"
        )
    return ToolResult.text("\n".join(lines), path=rel, entries=total)


def _entry_kind(entry: os.DirEntry[str]) -> int:
    """Sort order: directories, links, files, anything else.

    ``follow_symlinks=False`` is the whole point — a link to a directory is a link
    to show, not a directory to walk into on the way past.
    """
    if entry.is_dir(follow_symlinks=False):
        return 0
    if entry.is_symlink():
        return 1
    if entry.is_file(follow_symlinks=False):
        return 2
    return 3


def _entry_label(entry: os.DirEntry[str]) -> str:
    kind = _entry_kind(entry)
    if kind == 0:
        return f"{entry.name}/"
    if kind == 1:
        return f"{entry.name}@ (symlink)"
    try:
        size = entry.stat(follow_symlinks=False).st_size
    except OSError:
        return f"{entry.name}  (size unreadable)"
    if kind == 3:
        return f"{entry.name}  (not a file)"
    return f"{entry.name}  {_size(size)}"


# ---------------------------------------------------------------------------
# write_file / edit_file
# ---------------------------------------------------------------------------


def _write_op(
    ws: WorkspacePaths, limits: ToolLimits, args: Mapping[str, Any]
) -> ToolResult:
    rel: str = args["path"]
    content: str = args["content"]
    data = content.encode()
    if len(data) > MAX_TEXT_BYTES:
        raise _Fault(
            f"content is {_size(len(data))}, over the {MAX_TEXT_BYTES:,}-byte "
            "limit for one write_file call; build it in pieces with bash, or write "
            "a smaller file and edit it"
        )
    nul = data.find(b"\x00")
    if nul >= 0:
        raise _Fault(
            f"content has a NUL byte at offset {nul:,}, which would make "
            f"{_quote(rel)} a binary file. These tools write text; produce binary "
            "content with bash (printf, dd, a Python script)."
        )

    before = _load_existing(ws, rel)
    if before is not None and not before.bom and before.content == content:
        return ToolResult.text(
            f"{_quote(rel)} already holds exactly these {_size(len(data))}; "
            "nothing was written.",
            path=rel,
            unchanged=True,
        )

    ws.atomic_write_bytes(rel, data)
    if before is None:
        lines = len(_display_lines(content))
        summary = (
            f"created {_quote(rel)} ({_size(len(data))}"
            + (f", {_count(lines, 'line', 'lines')}" if lines else "")
            + ")."
        )
        return ToolResult.text(summary, path=rel, bytes=len(data))
    summary = (
        f"replaced {_quote(rel)} ({_size(len(before.content.encode()))} → "
        f"{_size(len(data))})"
        # A whole-file write replaces the bytes, so a BOM the old file had is gone
        # with it — said out loud rather than left for a later diff to contradict.
        + (" (its UTF-8 byte-order mark was dropped)" if before.bom else "")
        + "."
    )
    diff = _diff(before.content, content, rel, limits)
    return ToolResult.text(
        "\n".join(part for part in (summary, diff) if part), path=rel, bytes=len(data)
    )


def _edit_op(
    ws: WorkspacePaths, limits: ToolLimits, args: Mapping[str, Any]
) -> ToolResult:
    rel: str = args["path"]
    old: str = args["old_string"]
    new: str = args["new_string"]
    replace_all: bool = args["replace_all"]

    if old == new:
        raise _Fault(
            "old_string and new_string are identical, so edit_file would rewrite "
            "the file with no change."
        )

    target = ws.resolve(rel)
    _require_readable(ws, rel, target)
    data, capped = _read_head(target)
    _require_text(data, rel)
    if capped:
        raise _Fault(
            f"{_quote(rel)} is larger than the {MAX_TEXT_BYTES:,} bytes edit_file "
            "holds, so it was not modified — use bash (sed) or write_file a new "
            "file"
        )
    text = _decode(data, rel, capped=False)

    positions = _match_positions(text.content, old)
    if not positions:
        raise _Fault(_not_found_message(rel, text, old))
    if len(positions) > 1 and not replace_all:
        raise _Fault(_not_unique_message(rel, text, positions))

    updated = (
        text.content.replace(old, new)
        if replace_all
        else _replace_first(text.content, positions[0], old, new)
    )
    payload = (_BOM_CHAR + updated if text.bom else updated).encode()
    if len(payload) > MAX_TEXT_BYTES:
        raise _Fault(
            f"the edit would make the file {_size(len(payload))}, over the "
            f"{MAX_TEXT_BYTES:,}-byte limit; it was not modified"
        )

    ws.atomic_write_bytes(rel, payload)
    replaced = len(positions) if replace_all else 1
    where = ", ".join(
        str(_line_of(text.content, position))
        for position in positions[:MATCH_LOCATIONS_LISTED]
    )
    summary = (
        f"edited {_quote(rel)}: {replaced} replacement"
        f"{'' if replaced == 1 else 's'} (line{'' if replaced == 1 else 's'} {where})."
    )
    return ToolResult.text(
        "\n".join(
            part
            for part in (summary, _diff(text.content, updated, rel, limits))
            if part
        ),
        path=rel,
        replacements=replaced,
    )


def _load_existing(ws: WorkspacePaths, rel: str) -> _Text | None:
    """The current content, or ``None`` for "nothing worth diffing against".

    Deliberately forgiving: a missing file, a binary one, or one past the scan cap
    makes the *write* interesting, not the summary. The refusals that matter — the
    target is a directory, or a link that leaves the workspace — still come from
    :meth:`WorkspacePaths.atomic_write_bytes`, where the bytes are decided, so no
    judgement here can let a bad write through and no soft failure can block a good
    one.
    """
    try:
        target = ws.resolve(rel)
        data, capped = _read_head(target)
        _require_text(data, rel)
    except (WorkspacePathError, _Fault, OSError):
        return None
    return None if capped else _decode(data, rel, capped=False)


# ---------------------------------------------------------------------------
# delete_file / move_file
# ---------------------------------------------------------------------------


def _delete_op(
    ws: WorkspacePaths, _limits: ToolLimits, args: Mapping[str, Any]
) -> ToolResult:
    rel: str = args["path"]
    entry = ws.lexical(rel)
    info = _lstat(entry, rel, "nothing to delete")
    if stat.S_ISDIR(info.st_mode):
        raise _Fault(
            f"{_quote(rel)} is a directory. delete_file removes files only — a "
            "recursive delete belongs to bash, and the shipped permissions deny "
            "``rm -rf`` for a reason"
        )
    os.unlink(entry)
    if stat.S_ISLNK(info.st_mode):
        return ToolResult.text(
            f"deleted the symlink {_quote(rel)}; whatever it pointed at is untouched.",
            path=rel,
        )
    return ToolResult.text(f"deleted {_quote(rel)} ({_size(info.st_size)}).", path=rel)


def _move_op(
    ws: WorkspacePaths, _limits: ToolLimits, args: Mapping[str, Any]
) -> ToolResult:
    rel: str = args["path"]
    dest: str = args["destination"]
    overwrite: bool = args["overwrite"]

    source = ws.lexical(rel)
    target = ws.lexical(dest)
    if os.path.normpath(str(source)) == os.path.normpath(str(target)):
        raise _Fault(f"source and destination are the same path ({_quote(rel)}).")

    info = _lstat(source, rel, "nothing to move")
    if stat.S_ISDIR(info.st_mode):
        raise _Fault(
            f"{_quote(rel)} is a directory. move_file moves files only — what "
            "should happen to the links inside a moved tree is a decision for "
            "bash, not a default here"
        )

    try:
        dest_info = os.lstat(target)
    except FileNotFoundError:
        dest_info = None
    except OSError as exc:
        raise _Fault(_oserror_message(exc, dest)) from None
    if dest_info is not None:
        if stat.S_ISDIR(dest_info.st_mode):
            raise _Fault(
                f"destination {_quote(dest)} is a directory. Name the full target "
                "path: there is no move-into-a-directory here, because the name "
                "you would be told about is not the one you asked for."
            )
        if not overwrite:
            raise _Fault(
                f"destination {_quote(dest)} already exists "
                f"({_size(dest_info.st_size)}). Pass overwrite=true to replace it, "
                "or pick another name."
            )

    parent = os.path.dirname(str(target))
    if not os.path.isdir(parent):
        os.makedirs(parent, mode=WORKSPACE_DIR_MODE, exist_ok=True)
    os.replace(source, target)
    return ToolResult.text(
        f"moved {_quote(rel)} → {_quote(dest)} ({_size(info.st_size)}).", path=dest
    )


def _is_link_entry(ws: WorkspacePaths, rel: str) -> bool:
    """Is the name the caller typed itself a symlink? On the **entry**, so a dead
    or outside-pointing link is recognized as the thing that exists here."""
    try:
        return os.path.islink(ws.lexical(rel))
    except WorkspacePathError:
        return False


def _lstat(entry: Path, rel: str, missing: str) -> os.stat_result:
    try:
        return os.lstat(entry)
    except FileNotFoundError as exc:
        raise _Fault(
            f"there is {missing} at {_quote(rel)} — the workspace has no entry with "
            "that name (list_dir shows what is there)."
        ) from exc
    except OSError as exc:
        raise _Fault(_oserror_message(exc, rel)) from exc


# ---------------------------------------------------------------------------
# the reads three operations share
# ---------------------------------------------------------------------------


def _require_readable(ws: WorkspacePaths, rel: str, target: Path) -> os.stat_result:
    """Existence + "a regular file", for the paths that read or edit one.

    ``stat`` rather than ``exists``/``is_dir`` because the check has three answers
    worth distinguishing (missing, a dangling link, a directory) and a fourth that
    would otherwise hang: a fifo or a device file in a workspace a container also
    writes is readable forever, and the only cure is not opening it.

    "Dangling" is judged on the **entry** (:meth:`WorkspacePaths.lexical`), never on
    the resolved target — for a dead link that is the missing file itself, and
    asking it would answer "there is nothing here" when what is here is a link.
    """
    try:
        info = os.stat(target)
    except FileNotFoundError as exc:
        if _is_link_entry(ws, rel):
            raise _Fault(
                f"{_quote(rel)} is a symlink whose target does not exist. "
                "delete_file removes the link."
            ) from exc
        raise _Fault(
            f"{_quote(rel)} does not exist in the workspace. list_dir shows what is "
            "there."
        ) from exc
    except OSError as exc:
        raise _Fault(_oserror_message(exc, rel)) from exc
    if stat.S_ISDIR(info.st_mode):
        raise _Fault(
            f"{_quote(rel)} is a directory — list it with list_dir, or read a file "
            "inside it."
        )
    if not stat.S_ISREG(info.st_mode):
        raise _Fault(
            f"{_quote(rel)} is not a regular file (a socket, fifo or device) — "
            "these tools read files; bash can handle the rest."
        )
    return info


def _read_head(target: Path) -> tuple[bytes, bool]:
    """Up to :data:`MAX_TEXT_BYTES` of *target*, and whether more follows."""
    with target.open("rb") as handle:
        head = handle.read(MAX_TEXT_BYTES + 1)
    if len(head) > MAX_TEXT_BYTES:
        return head[:MAX_TEXT_BYTES], True
    return head, False


def _require_text(data: bytes, rel: str) -> None:
    """The binary refusal (§8.5: the model must not be fed bytes it cannot read)."""
    nul = data[:BINARY_SNIFF_BYTES].find(b"\x00")
    if nul >= 0:
        raise _Fault(
            f"{_quote(rel)} is not a text file (NUL byte at offset {nul:,} of the "
            f"first {min(len(data), BINARY_SNIFF_BYTES):,} bytes). These tools read "
            "and write text; inspect a binary file with bash (file/od/head)."
        )


def _decode(data: bytes, rel: str, *, capped: bool) -> _Text:
    """Strict UTF-8 with the BOM kept aside, never a silent substitution.

    The one tolerated failure is a character cut in half by the scan cap: that is
    our read boundary, not the file's, so the trailing partial sequence is dropped
    and reported through :attr:`_Text.capped` rather than by refusing a file that
    is fine.
    """
    bom = data.startswith(_BOM_BYTES)
    body = data[len(_BOM_BYTES) :] if bom else data
    try:
        content = body.decode("utf-8")
    except UnicodeDecodeError as exc:
        if not (capped and exc.start >= len(body) - 4):
            raise _Fault(
                f"{_quote(rel)} is not valid UTF-8 at byte {exc.start:,} "
                f"({exc.reason}). These tools read and write UTF-8 text; convert or "
                "inspect it with bash (iconv/file)."
            ) from None
        content = body.decode("utf-8", errors="ignore")
    return _Text(content=content, bom=bom, crlf="\r\n" in content, capped=capped)


def _match_positions(text: str, needle: str) -> list[int]:
    """Non-overlapping matches, left to right — the positions ``str.replace`` uses.

    Overlap-aware counting would report a number the replacement then contradicts
    ("3 matches", two edits), and the model would spend a turn deciding which
    sentence to believe.
    """
    positions: list[int] = []
    start = text.find(needle)
    while start != -1:
        positions.append(start)
        start = text.find(needle, start + len(needle))
    return positions


def _replace_first(text: str, position: int, old: str, new: str) -> str:
    return text[:position] + new + text[position + len(old) :]


def _line_of(text: str, position: int) -> int:
    return text.count("\n", 0, position) + 1


def _not_found_message(rel: str, text: _Text, old: str) -> str:
    """Why nothing matched, with the one hint that is usually the answer."""
    hint = ""
    if text.crlf and "\n" in old and old in text.content.replace("\r\n", "\n"):
        hint = (
            " The file uses CRLF line endings — include the ``\\r\\n``, or copy the "
            "text again from read_file."
        )
    elif not text.content:
        hint = " The file is empty."
    return (
        f"old_string was not found in {_quote(rel)} — the file was not modified."
        + hint
        + " Read the file and match its text exactly, indentation and whitespace "
        "included, without the line-number gutter."
    )


def _not_unique_message(rel: str, text: _Text, positions: list[int]) -> str:
    listed = ", ".join(
        str(_line_of(text.content, position))
        for position in positions[:MATCH_LOCATIONS_LISTED]
    )
    more = (
        f" (and {len(positions) - MATCH_LOCATIONS_LISTED} more)"
        if len(positions) > MATCH_LOCATIONS_LISTED
        else ""
    )
    return (
        f"old_string appears {len(positions)} times in {_quote(rel)} (lines "
        f"{listed}{more}), so it is not a unique match — nothing was modified. "
        "Include more surrounding text to make it unique, or pass replace_all=true "
        "when every occurrence should change."
    )


def _diff(old: str, new: str, rel: str, limits: ToolLimits) -> str:
    """A unified diff of the change, headed by the counts it contains.

    An unchanged file yields the header with ``+0 −0`` rather than an empty string,
    because the caller's sentence already says what happened and a blank line after
    it reads like a broken tool.

    Bounded by the result budget on purpose: the diff is the model's proof of its
    own edit, and letting the dispatcher spill it (T6.2) would replace the part
    that matters with a marker. A change too large to show says so with counts that
    are still true.

    ``difflib`` does not emit git's ``\\ No newline at end of file`` marker, so an
    edit that adds or drops a final newline looks like a changed last line — worth
    knowing before reading this as a patch.
    """
    lines = list(
        difflib.unified_diff(
            old.splitlines(keepends=True),
            new.splitlines(keepends=True),
            fromfile=rel,
            tofile=rel,
            n=DIFF_CONTEXT_LINES,
        )
    )
    added = sum(
        1 for line in lines if line.startswith("+") and not line.startswith("+++")
    )
    removed = sum(
        1 for line in lines if line.startswith("-") and not line.startswith("---")
    )
    header = f"diff of {_quote(rel)}: +{added} −{removed} lines"
    kept, omitted = truncate_text(
        "".join(lines), max(0, limits.max_result_bytes - NOTE_RESERVE_BYTES)
    )
    if omitted:
        kept = kept.rstrip("\n") + f"\n… [{omitted:,} diff bytes omitted]"
    return f"{header}\n{kept}" if kept else header


# ---------------------------------------------------------------------------
# refusals the path layer and the kernel hand back
# ---------------------------------------------------------------------------


def _size(count: int) -> str:
    """``"7 bytes"`` / ``"1 byte"``, with the thousands separator a log line has."""
    return _count(count, "byte", "bytes")


def _count(count: int, singular: str, plural: str) -> str:
    """One number, the right noun. Costs nothing and reads like a person wrote it."""
    return f"{count:,} {singular if count == 1 else plural}"


def _quote(rel: Any) -> str:
    """Quote a path the caller named.

    Echoing the *input* is fine — it came from the model's own tool call, and §8.6
    is about values we produced. What never appears here is a resolved host path:
    that is deployment layout, and a transcript is not where it belongs.
    """
    value = rel if isinstance(rel, str) else str(rel)
    return repr(value)


def _path_message(exc: WorkspacePathError) -> str:
    """Containment refusals, phrased so the next turn can act on them."""
    named = _quote(exc.relative) if exc.relative else "that path"
    if isinstance(exc, PathEscapeError):
        return (
            f"{named} resolves outside the workspace, so nothing was read or "
            "changed. A ``..`` that leaves the workspace root, or a symlink that "
            f"points outside it, is not a way to reach another user's files — name "
            f"a path inside the workspace (e.g. {_PATH_EXAMPLE}, never "
            "``/work/...`` or ``/etc/...``)."
        )
    if isinstance(exc, UnsafeWriteError):
        return (
            f"{named} is a symlink, and these tools replace a file's contents "
            "rather than re-point a name. delete_file removes the link itself, or "
            "write the file it points at under its own workspace-relative path."
        )
    if isinstance(exc, InvalidPathError):
        return (
            f"{named} is not a usable workspace path ({exc}). Paths are relative to "
            f"the workspace root — e.g. {_PATH_EXAMPLE}, not ``/work/...`` and not "
            "``/tmp/...``; the workspace is what bash sees as ``/work``."
        )
    return f"{named}: {exc}"


#: The handful of ``errno`` values a workspace operation actually hits, phrased
#: without a host path. Anything else keeps ``strerror``, which the kernel already
#: wrote without a filename in it.
_ERRNO_HINTS: Final[dict[int, str]] = {
    errno.EACCES: "the service account cannot read or write it",
    errno.EPERM: "the operation is not permitted on it",
    errno.EISDIR: "it is a directory, not a file",
    errno.ENOTDIR: "one of its parent components is a file, not a directory",
    errno.ENOSPC: "the filesystem holding the workspace is out of space",
    errno.EROFS: "the workspace is on a read-only filesystem",
    errno.ENAMETOOLONG: "it is longer than the filesystem allows",
    errno.EXDEV: "it is on another filesystem, so it cannot be renamed in place",
}


def _oserror_message(exc: OSError, rel: Any) -> str:
    named = _quote(rel) if isinstance(rel, str) else "that path"
    hint = _ERRNO_HINTS.get(getattr(exc, "errno", None) or 0)
    detail = exc.strerror or type(exc).__name__
    if hint is not None:
        return f"{named}: {hint} ({detail})."
    return f"{named}: {detail}."


# ---------------------------------------------------------------------------
# the specs
# ---------------------------------------------------------------------------


def _path_target(args: Mapping[str, Any]) -> str | None:
    """The workspace-relative path a call names (ADR-009's ``ToolName(<target>)``).

    Matching on the path rather than on the tool name alone is what lets
    ``config/permissions.yaml`` say "``edit_file`` everywhere except ``secrets*``"
    without an engine that knows how file tools work inside.
    """
    value = args.get("path")
    return value if isinstance(value, str) and value else None


def _move_target(args: Mapping[str, Any]) -> str | None:
    """``"from -> to"``, because a move has two sides worth denying.

    A rule that names only the source could be dodged by moving *into* a protected
    directory, and one that names only the destination by moving *out of* it. T7.1's
    matcher splits this string back into **both** candidates
    (``app.permissions.rules.candidate_principals``): deny/ask fire when either
    side matches, allow needs both. A path containing the literal ``" -> "``
    over-splits — the fail-safe direction.
    """
    src = args.get("path")
    dst = args.get("destination")
    if isinstance(src, str) and isinstance(dst, str) and src and dst:
        return f"{src} -> {dst}"
    return _path_target(args)


FS_TOOL_SPECS: Final[tuple[ToolSpec, ...]] = (
    ToolSpec.builtin(
        "read_file",
        "Read a workspace text file as line-numbered text. path is relative to the "
        "workspace root — never ``/work/...`` and never absolute. offset is the "
        "number of leading lines to skip and limit the number to return (default "
        f"{READ_DEFAULT_LINES}, fewer if the result budget is reached first). "
        "Binary and non-UTF-8 files are refused rather than garbled; use bash for "
        "those. The line numbers are for orientation and are not part of the file: "
        "edit_file needs the text without them.",
        ReadFileArgs,
        ToolKind.READ,
        handler=read_file,
        read_only=True,
        concurrency_safe=True,
        permission_target=_path_target,
    ),
    ToolSpec.builtin(
        "list_dir",
        "List one workspace directory, non-recursively (``.`` is the workspace "
        "root). Directories come first with a trailing /, a symlink is marked @, "
        f"and files show their size; up to {LIST_MAX_ENTRIES} entries are listed. "
        "For patterns across directories use glob.",
        ListDirArgs,
        ToolKind.READ,
        handler=list_dir,
        read_only=True,
        concurrency_safe=True,
        permission_target=_path_target,
    ),
    ToolSpec.builtin(
        "write_file",
        "Create or replace a whole workspace file with content (UTF-8; an empty "
        "string makes an empty file). Missing parent directories are created. The "
        "write is atomic — the file ends up wholly old or wholly new, never half — "
        "and replacing an existing file answers with a diff. To change part of a "
        "file prefer edit_file.",
        WriteFileArgs,
        ToolKind.WRITE,
        handler=write_file,
        # destructive=False is the T7.2 boundary: `destructive` means
        # data-destroying (delete/move/bash), while "changes content" is what
        # kind=write already says. acceptEdits pre-approves exactly this pair
        # (kind=write ∧ ¬destructive) — MODE_NOTES' "file edits pre-approved;
        # anything destructive still require approval".
        destructive=False,
        permission_target=_path_target,
    ),
    ToolSpec.builtin(
        "edit_file",
        "Replace old_string with new_string in a workspace file. old_string must "
        "match exactly — indentation and line endings included — and must be "
        "unique unless replace_all is true; a file that does not contain it, or "
        "contains it more than once, is left untouched and answered with where it "
        "occurs. Read the file first and copy its text without the line-number "
        "gutter. The answer carries a unified diff of the change.",
        EditFileArgs,
        ToolKind.WRITE,
        handler=edit_file,
        destructive=False,  # an edit, not a destroyer — see write_file's note
        permission_target=_path_target,
    ),
    ToolSpec.builtin(
        "delete_file",
        "Remove one workspace file, or a symlink itself (what it points at is left "
        "alone). Directories are refused — a recursive delete is not what this tool "
        "is for. Anything resolving outside the workspace is refused.",
        DeleteFileArgs,
        ToolKind.WRITE,
        handler=delete_file,
        destructive=True,
        permission_target=_path_target,
    ),
    ToolSpec.builtin(
        "move_file",
        "Rename or move a workspace file to destination (also workspace-relative; "
        "missing parent directories are created). Refuses when the destination "
        "exists unless overwrite is true, and refuses directories. Nothing is "
        "copied, so the file's contents and modification time are unchanged.",
        MoveFileArgs,
        ToolKind.WRITE,
        handler=move_file,
        destructive=True,
        permission_target=_move_target,
    ),
)
