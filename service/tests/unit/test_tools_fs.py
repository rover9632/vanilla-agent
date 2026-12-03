"""Unit tests for ``app.tools.builtin.fs`` (docs/plan.md T6.5).

The plan names four gates — *"diff 正确、str_replace 不唯一拒绝、越界拒绝、二进制/编码
检测"* — and they are groups D, D, G and A/B below. The rest is what the file tools owe
the milestones around them: results the model can act on (a cut that names the offset to
continue from, a refusal that names the tool to use instead), no host path in any string
that reaches a transcript (§8.6), specs that survive the real registry and the real
dispatcher, and the containment rule of ADR-006/§8.4 asserted per tool rather than
trusted per tool.

Everything here drives the real filesystem (``tmp_path``), because the property under
review is how the kernel resolves links and where a rename lands — a mock would test the
wrong thing, exactly as in :mod:`test_workspace_paths`.
"""

from __future__ import annotations

import ast
import asyncio
import errno
import os
import sqlite3
import stat
import time
from collections.abc import AsyncIterator, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from tool_helpers import make_snapshot, tools_config

from app.agent.model import ModelToolCall
from app.api.capabilities import CAPABILITY_BLURB_MAX_CHARS
from app.config.schema import BUILTIN_TOOL_NAMES
from app.core.clock import FakeClock
from app.core.principal import Principal
from app.db.migrate import migrate_database
from app.db.sqlite import SqliteDatabase
from app.db.tool_calls import ToolCallRepo
from app.tools.base import ToolContext, ToolKind, ToolLimits, ToolResult, ToolSpec
from app.tools.builtin import BUILTIN_TOOL_SPECS
from app.tools.builtin import fs as fs_module
from app.tools.builtin.fs import FS_TOOL_SPECS, _quote, _size
from app.tools.dispatcher import GateDecision, ToolDispatcher
from app.tools.registry import TOOL_DESCRIPTION_MAX_CHARS, ToolRegistry
from app.workspace.paths import WorkspacePaths

USER = "019b76da-a800-7769-a83c-2065d5230043"
SPECS: dict[str, ToolSpec] = {spec.name: spec for spec in FS_TOOL_SPECS}

#: The four tools ``config/tools.yaml`` keeps switched off (T1.5's decision, still
#: the shipped posture after T6.5 — see docs/progress.md).
WRITE_TOOLS = ("write_file", "edit_file", "delete_file", "move_file")

READERS = ("read_file", "list_dir")


# ---------------------------------------------------------------------------
# harness
# ---------------------------------------------------------------------------


@pytest.fixture
def ws(tmp_path: Path) -> WorkspacePaths:
    data = tmp_path / "data"
    data.mkdir()
    return WorkspacePaths.for_user(data, USER)


def context(ws: WorkspacePaths, *, budget: int = 65536) -> ToolContext:
    return ToolContext(
        principal=Principal(USER),
        thread_id="t1",
        run_id="r1",
        call_id="c1",
        workspace=ws,
        limits=ToolLimits(timeout_s=5.0, max_result_bytes=budget),
        snapshot=make_snapshot(tools=tools_config({})),
        clock=FakeClock(),
    )


#: A value for each field a model requires but a containment test does not care
#: about, so one call shape serves all six tools in the parametrized gates.
_FILL = {
    "content": "filled\n",
    "new_string": "filled",
    "old_string": "target",
    "destination": "target.txt",
}


def payload(name: str, **args: Any) -> dict[str, Any]:
    """The dict the registry would hand a handler: this spec's own model, defaults
    filled, dumped in JSON mode. So a test never supplies a key the model would have
    dropped, and never omits one it would have invented."""
    spec = SPECS[name]
    assert spec.args_model is not None
    fields = spec.args_model.model_fields
    given = {key: value for key, value in args.items() if key in fields}
    for key, field in fields.items():
        if key not in given and field.is_required():
            given[key] = _FILL.get(key, "x")
    return spec.args_model.model_validate(given).model_dump(mode="json")


async def call(
    name: str, ws: WorkspacePaths, *, budget: int = 65536, **args: Any
) -> ToolResult:
    spec = SPECS[name]
    assert spec.handler is not None
    return await spec.handler(context(ws, budget=budget), payload(name, **args))


def lines_of(result: ToolResult) -> list[str]:
    return text_of(result).split("\n")


def text_of(result: ToolResult) -> str:
    """Every result here is text — the assert is the claim, and it keeps the string
    work below honest to a type checker (``ToolResult.content`` may also be parts)."""
    assert isinstance(result.content, str), result.content
    return result.content


# ---------------------------------------------------------------------------
# A. read_file — the binary/encoding gate and the paging contract
# ---------------------------------------------------------------------------


async def test_read_returns_line_numbers_and_says_it_reached_the_end(
    ws: WorkspacePaths,
) -> None:
    (ws.root / "a.py").write_text("first\nsecond\nthird\n")
    result = await call("read_file", ws, path="a.py")
    assert result.ok
    assert lines_of(result)[:3] == ["1\tfirst", "2\tsecond", "3\tthird"]
    assert lines_of(result)[3] == "… [end of file (3 lines)]"
    assert result.metadata["lines"] == 3


async def test_read_without_a_trailing_newline_still_counts_its_last_line(
    ws: WorkspacePaths,
) -> None:
    (ws.root / "a.txt").write_text("x\ny")
    assert lines_of(await call("read_file", ws, path="a.txt"))[:2] == ["1\tx", "2\ty"]


async def test_read_offset_keeps_absolute_numbering(ws: WorkspacePaths) -> None:
    """``offset`` counts lines to skip, so the gutter never renumbers: a model that
    asked for ``offset=2`` after seeing line 2 is on line 3, and the numbers it
    quotes back to a user stay true."""
    (ws.root / "a.txt").write_text("".join(f"l{i}\n" for i in range(1, 11)))
    result = await call("read_file", ws, path="a.txt", offset=2, limit=3)
    assert lines_of(result)[:3] == ["3\tl3", "4\tl4", "5\tl5"]
    assert "continue with offset=5" in result.content


async def test_read_limit_pages_with_the_next_offset(ws: WorkspacePaths) -> None:
    (ws.root / "a.txt").write_text("one\ntwo\nthree\nfour\n")
    result = await call("read_file", ws, path="a.txt", limit=2)
    assert lines_of(result)[:2] == ["1\tone", "2\ttwo"]
    assert "lines 1-2 of 4; continue with offset=2" in result.content


async def test_read_respects_the_result_budget_and_the_offset_it_advises_moves_on(
    ws: WorkspacePaths,
) -> None:
    (ws.root / "a.txt").write_text(
        "".join(f"line {i} is forty chars long!!\n" for i in range(40))
    )
    result = await call("read_file", ws, path="a.txt", budget=300)
    assert "cut at the 300-byte result budget" in result.content
    nxt = int(text_of(result).rsplit("offset=", 1)[1].rstrip("]"))
    again = await call("read_file", ws, path="a.txt", offset=nxt, budget=300)
    # The advice is not a loop: following it starts a new line, so two calls can
    # never return the same prefix forever (a line cannot be paged within).
    assert again.ok
    assert text_of(again).startswith(f"{nxt + 1}\t")


async def test_read_of_an_empty_file_says_so(ws: WorkspacePaths) -> None:
    (ws.root / "e.txt").write_text("")
    result = await call("read_file", ws, path="e.txt")
    assert result.ok and "empty file" in result.content


async def test_read_past_the_end_is_refused_with_the_line_count(
    ws: WorkspacePaths,
) -> None:
    (ws.root / "a.txt").write_text("one\ntwo\n")
    result = await call("read_file", ws, path="a.txt", offset=9)
    assert not result.ok
    assert "2 readable lines" in result.content and "offset 9 is past its end" in (
        result.content
    )


async def test_read_of_a_missing_file_points_at_list_dir(ws: WorkspacePaths) -> None:
    result = await call("read_file", ws, path="nope.txt")
    assert not result.ok
    assert "does not exist" in result.content and "list_dir" in result.content


async def test_read_of_a_directory_is_refused(ws: WorkspacePaths) -> None:
    (ws.root / "sub").mkdir()
    result = await call("read_file", ws, path="sub")
    assert not result.ok
    assert "is a directory" in result.content and "list_dir" in result.content


async def test_read_of_a_binary_file_is_refused_not_garbled(ws: WorkspacePaths) -> None:
    """Acceptance gate 4 (binary): a NUL in the sniff window becomes a pointer to
    bash, never bytes that would break the provider's JSON body."""
    (ws.root / "blob.bin").write_bytes(b"\x00\x01\x02binary")
    result = await call("read_file", ws, path="blob.bin")
    assert not result.ok
    assert "not a text file" in result.content
    assert "NUL byte at offset 0" in result.content and "bash" in result.content


async def test_read_detects_binary_after_a_leading_text_block(
    ws: WorkspacePaths,
) -> None:
    (ws.root / "m.bin").write_bytes(b"header\n" + b"\x00" * 100)
    result = await call("read_file", ws, path="m.bin")
    assert not result.ok and "NUL byte at offset 7" in result.content


async def test_read_of_non_utf8_reports_the_byte_offset(ws: WorkspacePaths) -> None:
    """Acceptance gate 4 (encoding): the offset is the actionable half — it is what
    ``iconv`` needs, and why the tool refused to guess an encoding."""
    (ws.root / "latin.txt").write_bytes("héllo".encode("latin-1"))
    result = await call("read_file", ws, path="latin.txt")
    assert not result.ok
    assert "not valid UTF-8 at byte 1" in result.content and "iconv" in result.content


async def test_read_keeps_utf8_exact(ws: WorkspacePaths) -> None:
    (ws.root / "u.txt").write_text("café — 日本語\n", encoding="utf-8")
    assert "café — 日本語" in (await call("read_file", ws, path="u.txt")).content


async def test_read_notes_a_byte_order_mark_without_showing_it(
    ws: WorkspacePaths,
) -> None:
    (ws.root / "bom.txt").write_bytes("﻿hi\n".encode())
    result = await call("read_file", ws, path="bom.txt")
    assert "1\thi" in result.content
    assert "﻿" not in result.content
    assert "byte-order mark is not shown" in result.content


async def test_read_notes_crlf_and_strips_the_cr_from_display(
    ws: WorkspacePaths,
) -> None:
    (ws.root / "win.txt").write_bytes(b"one\r\ntwo\r\n")
    result = await call("read_file", ws, path="win.txt")
    assert lines_of(result)[:2] == ["1\tone", "2\ttwo"]
    assert "CRLF line endings" in result.content


async def test_read_stops_scanning_at_the_size_cap(
    ws: WorkspacePaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cap is a bound, not an error: the note says the file is bigger than what
    was read rather than claiming a line count nobody counted."""
    monkeypatch.setattr(fs_module, "MAX_TEXT_BYTES", 40)
    (ws.root / "big.txt").write_text("a" * 400 + "\n")
    result = await call("read_file", ws, path="big.txt")
    assert result.ok
    assert "larger than 40 bytes" in result.content
    assert "continue with offset=" in result.content


async def test_read_tolerates_a_multibyte_char_cut_by_the_cap(
    ws: WorkspacePaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The scan boundary is ours, not the file's, so a partial character at the cut
    is dropped instead of reported as a broken encoding."""
    monkeypatch.setattr(fs_module, "MAX_TEXT_BYTES", 11)
    # 10 ASCII bytes then a two-byte é: an 11-byte cap lands in the middle of it.
    (ws.root / "tail.txt").write_bytes(b"0123456789" + "é".encode() + b"y")
    result = await call("read_file", ws, path="tail.txt")
    assert result.ok and "0123456789" in result.content


async def test_read_reports_a_real_encoding_error_in_a_capped_file(
    ws: WorkspacePaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fs_module, "MAX_TEXT_BYTES", 60)
    (ws.root / "mixed.bin").write_bytes(b"a" * 10 + b"\xff\xfe" + b"b" * 100)
    result = await call("read_file", ws, path="mixed.bin")
    assert not result.ok and "not valid UTF-8 at byte 10" in result.content


async def test_read_of_a_dangling_symlink_is_explained(ws: WorkspacePaths) -> None:
    (ws.root / "gone.txt").symlink_to(ws.root / "nowhere.txt")
    result = await call("read_file", ws, path="gone.txt")
    assert not result.ok and "target does not exist" in result.content


async def test_read_of_a_non_regular_file_is_refused_before_it_can_hang(
    ws: WorkspacePaths,
) -> None:
    """A fifo in a workspace a container also writes would block the worker thread
    until the tool timeout, so the file type is checked before it is opened."""
    os.mkfifo(ws.root / "pipe")
    result = await call("read_file", ws, path="pipe")
    assert not result.ok and "not a regular file" in result.content


async def test_read_follows_a_symlink_that_stays_inside(ws: WorkspacePaths) -> None:
    (ws.root / "real.txt").write_text("inside\n")
    (ws.root / "link.txt").symlink_to(ws.root / "real.txt")
    result = await call("read_file", ws, path="link.txt")
    assert result.ok and "1\tinside" in result.content


# ---------------------------------------------------------------------------
# B. list_dir
# ---------------------------------------------------------------------------


async def test_list_of_the_workspace_root_is_the_default_and_sorted(
    ws: WorkspacePaths,
) -> None:
    (ws.root / "b.txt").write_text("hi")
    (ws.root / "A").mkdir()
    (ws.root / "a.txt").write_text("x")
    body = lines_of(await call("list_dir", ws))
    assert body[0] == "the workspace root — 3 entries"
    # directories first, then files by name: the order a human scans for, and a
    # deterministic one so the same tree renders the same prompt bytes.
    assert body[1:] == ["A/", "a.txt  1 byte", "b.txt  2 bytes"]


async def test_list_marks_symlinks_and_keeps_hidden_entries(ws: WorkspacePaths) -> None:
    (ws.root / ".hidden").write_text("x")
    (ws.root / "real.txt").write_text("y")
    (ws.root / "link").symlink_to(ws.root / "real.txt")
    body = lines_of(await call("list_dir", ws, path="."))
    assert "link@ (symlink)" in body
    assert any(line.startswith(".hidden") for line in body)


async def test_list_of_a_nested_directory_names_the_path(ws: WorkspacePaths) -> None:
    (ws.root / "notes" / "deep").mkdir(parents=True)
    (ws.root / "notes" / "x.md").write_text("hello")
    body = lines_of(await call("list_dir", ws, path="notes"))
    assert body[0] == "'notes' — 2 entries"
    assert body[1:] == ["deep/", "x.md  5 bytes"]


async def test_list_caps_entries_and_says_what_is_missing(ws: WorkspacePaths) -> None:
    for index in range(7):
        (ws.root / f"f{index}.txt").write_text("x")
    body = lines_of(await call("list_dir", ws, limit=3))
    assert len(body) == 5  # header + three rows + the note
    assert "4 more entries" in body[-1] and "raise limit" in body[-1]


async def test_list_of_a_missing_directory_points_at_the_root(
    ws: WorkspacePaths,
) -> None:
    result = await call("list_dir", ws, path="nope")
    assert not result.ok
    assert "no directory at" in result.content and "``.``" in result.content


async def test_list_of_a_file_is_refused(ws: WorkspacePaths) -> None:
    (ws.root / "a.txt").write_text("x")
    result = await call("list_dir", ws, path="a.txt")
    assert not result.ok and "is a file, not a directory" in result.content


async def test_list_of_a_dangling_symlink_is_explained(ws: WorkspacePaths) -> None:
    (ws.root / "gone").symlink_to(ws.root / "nowhere")
    result = await call("list_dir", ws, path="gone")
    assert not result.ok and "delete_file removes the link" in result.content


async def test_list_labels_a_special_file_without_a_size(ws: WorkspacePaths) -> None:
    os.mkfifo(ws.root / "pipe")
    result = await call("list_dir", ws, path=".")
    assert result.ok and "pipe  (not a file)" in result.content


def test_list_entry_label_survives_an_unreadable_stat() -> None:
    """An entry we can name but cannot stat still gets a row: the listing is the
    model's map of the workspace, and one unreadable entry is not a reason to lose
    the other fifty."""

    class _Entry:
        name = "weird"

        def is_dir(self, *, follow_symlinks: bool) -> bool:
            return False

        def is_file(self, *, follow_symlinks: bool) -> bool:
            return True

        def is_symlink(self) -> bool:
            return False

        def stat(self, *, follow_symlinks: bool) -> os.stat_result:
            raise OSError(errno.EACCES, "denied")

    from typing import cast

    assert fs_module._entry_label(cast(Any, _Entry())) == "weird  (size unreadable)"


# ---------------------------------------------------------------------------
# C. write_file
# ---------------------------------------------------------------------------


async def test_write_creates_the_file_parents_and_owner_only_mode(
    ws: WorkspacePaths,
) -> None:
    result = await call("write_file", ws, path="notes/a.txt", content="hello\nworld\n")
    assert result.ok
    created = ws.root / "notes" / "a.txt"
    assert created.read_text() == "hello\nworld\n"
    assert stat.S_IMODE(os.stat(created).st_mode) == 0o600
    assert lines_of(result)[0] == "created 'notes/a.txt' (12 bytes, 2 lines)."


async def test_write_over_an_existing_file_answers_with_a_diff(
    ws: WorkspacePaths,
) -> None:
    (ws.root / "a.txt").write_text("one\ntwo\nthree\n")
    result = await call("write_file", ws, path="a.txt", content="one\nTWO\nthree\n")
    assert lines_of(result)[0] == "replaced 'a.txt' (14 bytes → 14 bytes)."
    joined = "\n".join(lines_of(result)[1:])
    assert "+1 −1 lines" in joined and "-two" in joined and "+TWO" in joined


async def test_write_of_identical_content_writes_nothing(ws: WorkspacePaths) -> None:
    target = ws.root / "a.txt"
    target.write_text("same\n")
    before = target.stat().st_mtime_ns
    result = await call("write_file", ws, path="a.txt", content="same\n")
    assert result.ok and "nothing was written" in result.content
    assert target.stat().st_mtime_ns == before


async def test_write_reports_dropping_an_existing_byte_order_mark(
    ws: WorkspacePaths,
) -> None:
    """A whole-file write replaces bytes, so the BOM goes with them — said out loud,
    because the diff alone would claim nothing changed."""
    (ws.root / "bom.txt").write_bytes("﻿same\n".encode())
    result = await call("write_file", ws, path="bom.txt", content="same\n")
    assert "byte-order mark was dropped" in result.content
    assert (ws.root / "bom.txt").read_bytes() == b"same\n"


async def test_write_refuses_content_with_a_nul_byte(ws: WorkspacePaths) -> None:
    result = await call("write_file", ws, path="a.bin", content="a\x00b")
    assert not result.ok and "NUL byte" in result.content
    assert not (ws.root / "a.bin").exists()


async def test_write_refuses_content_over_the_size_cap(
    ws: WorkspacePaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fs_module, "MAX_TEXT_BYTES", 16)
    result = await call("write_file", ws, path="a.txt", content="x" * 40)
    assert not result.ok and "over the 16-byte" in result.content
    assert not (ws.root / "a.txt").exists()


async def test_write_makes_an_empty_file(ws: WorkspacePaths) -> None:
    result = await call("write_file", ws, path="e.txt", content="")
    assert result.ok and "0 bytes" in result.content
    assert (ws.root / "e.txt").read_bytes() == b""


async def test_write_leaves_no_temporary_file(ws: WorkspacePaths) -> None:
    await call("write_file", ws, path="a.txt", content="one")
    await call("write_file", ws, path="a.txt", content="two")
    assert sorted(p.name for p in ws.root.iterdir()) == ["a.txt"]


async def test_write_onto_a_directory_is_refused(ws: WorkspacePaths) -> None:
    (ws.root / "sub").mkdir()
    result = await call("write_file", ws, path="sub", content="x")
    assert not result.ok and "directory" in result.content
    assert (ws.root / "sub").is_dir()


async def test_write_reports_an_unreadable_previous_file_without_failing(
    ws: WorkspacePaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The summary is a courtesy, the write is the job: a previous version we cannot
    read must not turn into a refused call."""
    real_open = Path.open

    def boom(self: Path, *args: Any, **kw: Any) -> Any:
        if self.name == "a.txt":
            raise OSError(errno.EACCES, "denied")
        return real_open(self, *args, **kw)

    monkeypatch.setattr(Path, "open", boom)
    result = await call("write_file", ws, path="a.txt", content="new content\n")
    monkeypatch.undo()
    assert result.ok and "created 'a.txt'" in result.content
    assert (ws.root / "a.txt").read_text() == "new content\n"


# ---------------------------------------------------------------------------
# D. edit_file — the plan's diff and uniqueness gates
# ---------------------------------------------------------------------------


async def test_edit_applies_an_exact_replacement_and_shows_the_diff(
    ws: WorkspacePaths,
) -> None:
    """Acceptance gate 1: the diff is exact text, not a summary of intent — it is
    what the trace UI renders and what the model checks its own work against."""
    (ws.root / "a.py").write_text("def f():\n    return 1\n")
    result = await call(
        "edit_file", ws, path="a.py", old_string="return 1", new_string="return 2"
    )
    assert result.ok
    assert (ws.root / "a.py").read_text() == "def f():\n    return 2\n"
    assert lines_of(result)[0] == "edited 'a.py': 1 replacement (line 2)."
    assert text_of(result).split("\n", 1)[1] == (
        "diff of 'a.py': +1 −1 lines\n"
        "--- a.py\n"
        "+++ a.py\n"
        "@@ -1,2 +1,2 @@\n"
        " def f():\n"
        "-    return 1\n"
        "+    return 2\n"
    )


async def test_edit_refuses_an_ambiguous_match_and_leaves_the_file(
    ws: WorkspacePaths,
) -> None:
    """Acceptance gate 2: refusal, the count, and where — the three things that let
    the next turn fix it without another read."""
    original = "x = 1\ny = 1\nz = 2\n"
    (ws.root / "a.py").write_text(original)
    result = await call(
        "edit_file", ws, path="a.py", old_string="= 1", new_string="= 9"
    )
    assert not result.ok
    assert "appears 2 times" in result.content and "lines 1, 2" in result.content
    assert "nothing was modified" in result.content and "replace_all" in result.content
    assert (ws.root / "a.py").read_text() == original


async def test_edit_lists_only_the_first_matches(ws: WorkspacePaths) -> None:
    listed = fs_module.MATCH_LOCATIONS_LISTED
    (ws.root / "many.txt").write_text("hit\n" * (listed + 3))
    result = await call(
        "edit_file", ws, path="many.txt", old_string="hit", new_string="got"
    )
    assert not result.ok
    assert f"appears {listed + 3} times" in result.content
    assert "(and 3 more)" in result.content


async def test_edit_replace_all_counts_every_replacement(ws: WorkspacePaths) -> None:
    (ws.root / "a.txt").write_text("ab\nab\nab\n")
    result = await call(
        "edit_file",
        ws,
        path="a.txt",
        old_string="ab",
        new_string="cd",
        replace_all=True,
    )
    assert result.ok and (ws.root / "a.txt").read_text() == "cd\ncd\ncd\n"
    assert "3 replacements" in result.content
    assert result.metadata["replacements"] == 3


async def test_edit_counts_matches_the_way_replace_will(ws: WorkspacePaths) -> None:
    """``aaa`` holds ``aa`` once by ``str.replace``'s rule. A count that said twice
    would be contradicted by the diff printed next to it."""
    (ws.root / "a.txt").write_text("aaa\n")
    result = await call("edit_file", ws, path="a.txt", old_string="aa", new_string="x")
    assert result.ok and (ws.root / "a.txt").read_text() == "xa\n"
    assert "1 replacement" in result.content


async def test_edit_when_text_is_absent_says_so_and_changes_nothing(
    ws: WorkspacePaths,
) -> None:
    (ws.root / "a.txt").write_text("alpha\n")
    result = await call(
        "edit_file", ws, path="a.txt", old_string="omega", new_string="x"
    )
    assert not result.ok and "not found" in result.content
    assert (ws.root / "a.txt").read_text() == "alpha\n"


async def test_edit_hint_names_crlf_as_the_reason(ws: WorkspacePaths) -> None:
    """The most common real cause of a failed match, and the only one worth a
    sentence: the model copied LF text out of a CRLF file."""
    (ws.root / "win.txt").write_bytes(b"one\r\ntwo\r\n")
    result = await call(
        "edit_file", ws, path="win.txt", old_string="one\ntwo", new_string="x"
    )
    assert not result.ok and "The file uses CRLF line endings" in result.content


async def test_edit_of_an_empty_file_says_the_file_is_empty(ws: WorkspacePaths) -> None:
    (ws.root / "e.txt").write_text("")
    result = await call("edit_file", ws, path="e.txt", old_string="x", new_string="y")
    assert not result.ok and "The file is empty." in result.content


async def test_edit_refuses_a_no_op(ws: WorkspacePaths) -> None:
    (ws.root / "a.txt").write_text("x\n")
    result = await call("edit_file", ws, path="a.txt", old_string="x", new_string="x")
    assert not result.ok and "identical" in result.content
    assert (ws.root / "a.txt").read_text() == "x\n"


async def test_edit_can_delete_the_matched_text(ws: WorkspacePaths) -> None:
    (ws.root / "a.txt").write_text("keep\ndrop\n")
    result = await call(
        "edit_file", ws, path="a.txt", old_string="drop\n", new_string=""
    )
    assert result.ok and (ws.root / "a.txt").read_text() == "keep\n"


async def test_edit_preserves_byte_order_mark_and_line_endings(
    ws: WorkspacePaths,
) -> None:
    """Matching ignores the BOM; writing must not. Normalizing either would change
    bytes the model never mentioned touching."""
    (ws.root / "bom.txt").write_bytes("﻿one\r\ntwo\r\n".encode())
    result = await call(
        "edit_file", ws, path="bom.txt", old_string="two", new_string="three"
    )
    assert result.ok
    assert (ws.root / "bom.txt").read_bytes() == "﻿one\r\nthree\r\n".encode()


async def test_edit_refuses_a_file_beyond_the_in_memory_cap(
    ws: WorkspacePaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fs_module, "MAX_TEXT_BYTES", 32)
    (ws.root / "big.txt").write_text("needle\n" + "x" * 200)
    result = await call(
        "edit_file", ws, path="big.txt", old_string="needle", new_string="y"
    )
    assert not result.ok and "larger than the 32 bytes" in result.content
    assert (ws.root / "big.txt").read_text().startswith("needle")


async def test_edit_refuses_when_the_result_would_exceed_the_cap(
    ws: WorkspacePaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fs_module, "MAX_TEXT_BYTES", 40)
    (ws.root / "a.txt").write_text("start " + "x" * 30)
    result = await call(
        "edit_file", ws, path="a.txt", old_string="start", new_string="y" * 40
    )
    assert not result.ok and "over the 40-byte limit" in result.content
    assert (ws.root / "a.txt").read_text() == "start " + "x" * 30


async def test_edit_diff_is_clipped_rather_than_spilled(ws: WorkspacePaths) -> None:
    """The diff is the model's proof of its own edit; letting the dispatcher spill it
    (T6.2) would replace the evidence with a marker."""
    (ws.root / "a.txt").write_text("\n".join(f"line {i}" for i in range(200)) + "\n")
    result = await call(
        "edit_file",
        ws,
        budget=600,
        path="a.txt",
        old_string="line ",
        new_string="REPLACED ",
        replace_all=True,
    )
    assert result.ok and "diff bytes omitted" in result.content


async def test_edit_refuses_binary_missing_and_directory_targets(
    ws: WorkspacePaths,
) -> None:
    (ws.root / "b.bin").write_bytes(b"\x00x")
    (ws.root / "d").mkdir()
    for path, needle in (("b.bin", "x"), ("nope.txt", "x"), ("d", "x")):
        result = await call(
            "edit_file", ws, path=path, old_string=needle, new_string="y"
        )
        assert not result.ok, path
        assert result.content, path


# ---------------------------------------------------------------------------
# E. delete_file
# ---------------------------------------------------------------------------


async def test_delete_removes_a_file(ws: WorkspacePaths) -> None:
    (ws.root / "a.txt").write_text("bytes")
    result = await call("delete_file", ws, path="a.txt")
    assert result.ok and "deleted 'a.txt' (5 bytes)" in result.content
    assert not (ws.root / "a.txt").exists()


async def test_delete_of_a_missing_file_is_refused(ws: WorkspacePaths) -> None:
    result = await call("delete_file", ws, path="nope.txt")
    assert not result.ok and "nothing to delete" in result.content


async def test_delete_refuses_a_directory(ws: WorkspacePaths) -> None:
    """Asserted on the tool's own sentence, not on "it is a directory": the kernel
    refuses a directory with ``EISDIR`` too, so the generic errno text would pass
    this test with the explicit check deleted — and what is being pinned is that
    the answer names the boundary (files only) and the way out (bash + the deny
    rule), which is the part the next turn acts on."""
    (ws.root / "sub").mkdir()
    result = await call("delete_file", ws, path="sub")
    assert not result.ok
    assert "removes files only" in result.content
    assert "bash" in result.content
    assert (ws.root / "sub").is_dir()


async def test_delete_removes_an_inside_pointing_symlink_only(
    ws: WorkspacePaths,
) -> None:
    (ws.root / "real.txt").write_text("keep")
    (ws.root / "link.txt").symlink_to(ws.root / "real.txt")
    result = await call("delete_file", ws, path="link.txt")
    assert result.ok and "symlink" in result.content
    assert not (ws.root / "link.txt").exists()
    assert (ws.root / "real.txt").read_text() == "keep"


async def test_delete_removes_an_escaping_symlink_without_touching_the_target(
    ws: WorkspacePaths, tmp_path: Path
) -> None:
    """Entry containment in action: the link is workspace state, its target is not.
    Refusing this (as a target-containment check would) would strand the agent with
    a bad link it cannot clean up."""
    victim = tmp_path / "victim.txt"
    victim.write_text("host bytes")
    (ws.root / "evil.txt").symlink_to(victim)
    result = await call("delete_file", ws, path="evil.txt")
    assert result.ok
    assert victim.read_text() == "host bytes"
    assert not os.path.lexists(ws.root / "evil.txt")


async def test_delete_reports_a_stat_failure_without_a_host_path(
    ws: WorkspacePaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    (ws.root / "a.txt").write_text("x")
    real_lstat = os.lstat

    def boom(path: Any, *_a: Any, **_kw: Any) -> os.stat_result:
        if str(path).endswith("a.txt"):
            raise OSError(errno.EACCES, "denied")
        return real_lstat(path)

    monkeypatch.setattr(os, "lstat", boom)
    result = await call("delete_file", ws, path="a.txt")
    assert not result.ok and "cannot read or write it" in result.content
    assert str(ws.root) not in result.content


# ---------------------------------------------------------------------------
# F. move_file
# ---------------------------------------------------------------------------


async def test_move_renames_in_place(ws: WorkspacePaths) -> None:
    (ws.root / "a.txt").write_text("content")
    result = await call("move_file", ws, path="a.txt", destination="b.txt")
    assert result.ok and "moved 'a.txt' → 'b.txt' (7 bytes)" in result.content
    assert (ws.root / "b.txt").read_text() == "content"
    assert not (ws.root / "a.txt").exists()


async def test_move_creates_missing_parent_directories(ws: WorkspacePaths) -> None:
    (ws.root / "a.txt").write_text("x")
    result = await call("move_file", ws, path="a.txt", destination="archive/2026/a.txt")
    assert result.ok
    assert (ws.root / "archive" / "2026" / "a.txt").read_text() == "x"


async def test_move_refuses_to_clobber_and_leaves_both_files(
    ws: WorkspacePaths,
) -> None:
    (ws.root / "a.txt").write_text("source")
    (ws.root / "b.txt").write_text("target")
    result = await call("move_file", ws, path="a.txt", destination="b.txt")
    assert not result.ok
    assert "already exists" in result.content and "overwrite=true" in result.content
    assert (ws.root / "a.txt").read_text() == "source"
    assert (ws.root / "b.txt").read_text() == "target"


async def test_move_with_overwrite_replaces_the_destination(ws: WorkspacePaths) -> None:
    (ws.root / "a.txt").write_text("source")
    (ws.root / "b.txt").write_text("old")
    result = await call(
        "move_file", ws, path="a.txt", destination="b.txt", overwrite=True
    )
    assert result.ok
    assert (ws.root / "b.txt").read_text() == "source"
    assert not (ws.root / "a.txt").exists()


async def test_move_onto_a_directory_is_refused(ws: WorkspacePaths) -> None:
    (ws.root / "a.txt").write_text("x")
    (ws.root / "sub").mkdir()
    result = await call(
        "move_file", ws, path="a.txt", destination="sub", overwrite=True
    )
    assert not result.ok and "is a directory" in result.content
    assert (ws.root / "a.txt").exists()


async def test_move_refuses_a_directory_source(ws: WorkspacePaths) -> None:
    (ws.root / "sub").mkdir()
    result = await call("move_file", ws, path="sub", destination="sub2")
    assert not result.ok
    assert "moves files only" in result.content and "links inside" in result.content
    assert (ws.root / "sub").is_dir() and not (ws.root / "sub2").exists()


async def test_move_of_a_missing_or_identical_target_is_refused(
    ws: WorkspacePaths,
) -> None:
    missing = await call("move_file", ws, path="nope.txt", destination="b.txt")
    assert not missing.ok and "nothing to move" in missing.content

    (ws.root / "a.txt").write_text("x")
    same = await call("move_file", ws, path="a.txt", destination="sub/../a.txt")
    assert not same.ok and "same path" in same.content
    assert (ws.root / "a.txt").exists()


async def test_move_renames_a_symlink_entry(ws: WorkspacePaths) -> None:
    (ws.root / "real.txt").write_text("keep")
    (ws.root / "link.txt").symlink_to(ws.root / "real.txt")
    result = await call("move_file", ws, path="link.txt", destination="link2.txt")
    assert result.ok and (ws.root / "link2.txt").is_symlink()
    assert (ws.root / "real.txt").read_text() == "keep"


async def test_move_away_through_an_escaping_link_is_refused(
    ws: WorkspacePaths, tmp_path: Path
) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "a.txt").write_text("not yours")
    (ws.root / "out").symlink_to(elsewhere, target_is_directory=True)
    result = await call("move_file", ws, path="out/a.txt", destination="b.txt")
    assert not result.ok and "resolves outside the workspace" in result.content
    assert (elsewhere / "a.txt").read_text() == "not yours"


# ---------------------------------------------------------------------------
# G. containment on every tool, and message hygiene (§8.4/§8.6)
# ---------------------------------------------------------------------------

_OUTSIDE = ["../../etc/passwd", "../../../etc/passwd", "../other-user/a.txt"]
_ABSOLUTE = ["/etc/passwd", "/work/a.txt", "/tmp/x"]


@pytest.mark.parametrize("name", sorted(SPECS))
@pytest.mark.parametrize("bad", _OUTSIDE + _ABSOLUTE)
async def test_every_tool_refuses_a_path_that_leaves_the_workspace(
    ws: WorkspacePaths, tmp_path: Path, name: str, bad: str
) -> None:
    """Acceptance gate 3 (越界拒绝) — asserted per tool instead of trusted per tool.

    These are the spellings a model actually produces: a ``..`` walk, a host
    absolute path, and the ``/work/`` form it saw from ``bash`` output.
    """
    result = await call(name, ws, path=bad, destination=bad, old_string="x")
    assert not result.ok, f"{name} accepted {bad}"
    assert str(tmp_path) not in result.content


@pytest.mark.parametrize("name", sorted(SPECS))
async def test_an_empty_path_is_refused_by_the_arguments(
    ws: WorkspacePaths, name: str
) -> None:
    """``min_length`` makes an empty path a shape error, not a filesystem one — the
    registry's ``args_invalid`` answer, before any handler runs."""
    spec = SPECS[name]
    assert spec.args_model is not None
    with pytest.raises(ValidationError):
        spec.args_model.model_validate({"path": ""})


@pytest.mark.parametrize("name", READERS + WRITE_TOOLS[:2])
async def test_a_link_out_is_refused_by_the_tools_that_read_or_replace_bytes(
    ws: WorkspacePaths, tmp_path: Path, name: str
) -> None:
    outside = tmp_path / "victim.txt"
    outside.write_text("host bytes")
    (ws.root / "link.txt").symlink_to(outside)
    result = await call(name, ws, path="link.txt", old_string="host", content="x")
    assert not result.ok, name
    assert outside.read_text() == "host bytes"
    assert (ws.root / "link.txt").is_symlink()


async def test_delete_and_move_act_on_the_link_not_the_target(
    ws: WorkspacePaths, tmp_path: Path
) -> None:
    """The other half of the same policy, stated once so the split is a decision on
    the record rather than an inconsistency: entry operations may take a link."""
    victim = tmp_path / "victim.txt"
    victim.write_text("host bytes")
    (ws.root / "a.txt").write_text("mine")
    (ws.root / "evil.txt").symlink_to(victim)
    assert (await call("delete_file", ws, path="evil.txt")).ok
    (ws.root / "b.txt").symlink_to(victim)
    assert (await call("move_file", ws, path="b.txt", destination="c.txt")).ok
    assert victim.read_text() == "host bytes"
    assert (ws.root / "c.txt").is_symlink()


@pytest.mark.parametrize("name", sorted(SPECS))
async def test_no_message_leaks_the_host_layout(
    ws: WorkspacePaths, tmp_path: Path, name: str
) -> None:
    """§8.6: a transcript is user-visible data and ``data/workspaces/<user>`` is
    deployment layout. Every answer here names only the path the model wrote."""
    for target in (name, "../escape.txt", "/etc/hosts", "sub/dir"):
        result = await call(name, ws, path=target, destination="/etc/x", old_string="q")
        assert str(ws.root) not in result.content
        assert str(tmp_path) not in result.content
        assert "/workspaces/" not in result.content


# ---------------------------------------------------------------------------
# H. specs: what the registry and the model get to see
# ---------------------------------------------------------------------------


def test_specs_are_declared_for_the_six_catalogued_tools() -> None:
    assert sorted(SPECS) == sorted(
        {"read_file", "list_dir", "write_file", "edit_file", "delete_file", "move_file"}
    )
    assert set(SPECS) <= BUILTIN_TOOL_NAMES
    # The roster is assembled from the per-module tuples, so the file tools are a
    # prefix of it rather than the whole of it (T6.6 added search/shell).
    assert BUILTIN_TOOL_SPECS[: len(FS_TOOL_SPECS)] == FS_TOOL_SPECS


def test_read_only_tools_are_the_concurrent_ones() -> None:
    # The T7.2 boundary: edits (write_file/edit_file) are kind=write with
    # destructive=False — the pair acceptEdits pre-approves; deletes/moves
    # stay destructive=True and keep asking. Readers are concurrent.
    edits = {"write_file", "edit_file"}
    destroyers = {"delete_file", "move_file"}
    for name, spec in SPECS.items():
        if name in READERS:
            assert (spec.kind, spec.read_only, spec.destructive) == (
                ToolKind.READ,
                True,
                False,
            ), name
            assert spec.concurrency_safe, name
        else:
            assert spec.kind is ToolKind.WRITE, name
            assert not spec.read_only, name
            assert spec.destructive is (name in destroyers), name
            if name not in edits | destroyers:
                raise AssertionError(f"unclassified writer {name!r}")
            assert not spec.concurrency_safe, name


def test_specs_declare_no_ceilings_the_config_defaults_would_warn_about() -> None:
    """``tools.yaml``'s defaults (60 s / 64 KiB) are the effective limits: a spec
    ceiling below them would emit a clamp warning on every boot (§4's ToolLimits
    resolution), which would train an operator to ignore warnings."""
    for spec in FS_TOOL_SPECS:
        assert spec.timeout_s is None and spec.max_result_bytes is None, spec.name


def test_permission_targets_name_the_paths() -> None:
    """ADR-009's ``ToolName(<target>)`` grammar needs a path, and a move has two
    sides worth a rule."""
    for spec in FS_TOOL_SPECS:
        if spec.name == "move_file":
            assert spec.target_for({"path": "a", "destination": "b"}) == "a -> b"
        else:
            assert spec.target_for({"path": "notes/a.py"}) == "notes/a.py", spec.name
        assert spec.target_for({}) is None


def test_derived_schemas_are_object_shaped_and_name_their_required_fields() -> None:
    for spec in FS_TOOL_SPECS:
        schema = spec.input_schema
        assert schema["type"] == "object", spec.name
        assert schema["additionalProperties"] is False, spec.name
        assert "$ref" not in str(schema) and "title" not in str(schema)
        assert "path" in schema["properties"], spec.name
    assert SPECS["edit_file"].input_schema["required"] == [
        "path",
        "old_string",
        "new_string",
    ]
    assert SPECS["move_file"].input_schema["required"] == ["path", "destination"]
    # everything else has a default, so a bare ``{}`` is a legal list_dir/read_file
    assert SPECS["read_file"].input_schema["required"] == ["path"]
    assert SPECS["list_dir"].input_schema.get("required", []) == []


def test_descriptions_fit_the_registry_budget() -> None:
    for spec in FS_TOOL_SPECS:
        assert 0 < len(spec.description) <= TOOL_DESCRIPTION_MAX_CHARS, spec.name


def test_registry_offers_only_the_enabled_tools_with_the_shipped_config() -> None:
    """The shipped ``tools.yaml`` keeps the four write tools off (T1.5), and now that
    they are implemented that bit is the only thing keeping them out of the catalog —
    so it must be reported as *disabled*, never as unimplemented."""
    snapshot = make_snapshot(
        tools=tools_config(
            {"tools": {name: {"enabled": False} for name in WRITE_TOOLS}}
        )
    )
    registry = ToolRegistry.build(snapshot, list(FS_TOOL_SPECS))
    assert registry.names == ("list_dir", "read_file")
    for name in WRITE_TOOLS:
        found = registry.lookup(name)
        assert found.status == "disabled", name
        assert "tools.yaml" in found.reason, name
    assert registry.unimplemented == ()
    assert not [issue for issue in registry.issues if "fs" in str(issue).lower()]


def test_registry_with_writes_enabled_offers_all_six() -> None:
    registry = ToolRegistry.build(
        make_snapshot(
            tools=tools_config(
                {"tools": {name: {"enabled": True} for name in WRITE_TOOLS}}
            )
        ),
        list(FS_TOOL_SPECS),
    )
    assert registry.names == tuple(sorted(SPECS))
    assert [tool.name for tool in registry.catalog()] == sorted(SPECS)
    assert registry.validate_args("read_file", '{"path": "a.txt"}').ok
    refused = registry.validate_args("edit_file", '{"path": "a.txt"}')
    assert not refused.ok and refused.code == "args_invalid"


def test_capabilities_rows_are_the_specs_themselves() -> None:
    """T6.8 deleted ``/capabilities``' tool table, so the view is derived: a row's
    approval column *is* the spec's ``read_only`` flag and its blurb is a non-empty
    sentence of the description the model is given. One authority, two readers."""
    from app.api.capabilities import _blurb, implemented_tools

    specs = implemented_tools()
    for spec in FS_TOOL_SPECS:
        assert specs[spec.name] is spec, spec.name
        blurb = _blurb(spec.description)
        assert blurb.strip(), spec.name
        # Bounded: the row goes in a sidebar, the description is a paragraph written
        # for a model.
        assert len(blurb) <= CAPABILITY_BLURB_MAX_CHARS, spec.name
        # Not invented prose: the blurb is a prefix of the description, so editing the
        # spec edits the sidebar too and the two cannot drift apart.
        assert spec.description.strip().startswith(blurb.rstrip("…")), spec.name
        # The posture ADR-009 promises is the flag the engine will read.
        assert (spec.name in ("read_file", "list_dir")) is spec.read_only


# ---------------------------------------------------------------------------
# I. through the dispatcher (the seam T6.8 wires)
# ---------------------------------------------------------------------------


class Dispatch:
    """A real registry + dispatcher over a real migrated database.

    These cases are about the row lifecycle as much as about the bytes, and a fake
    repo would only prove our own arithmetic — the same choice
    :mod:`test_tools_dispatcher` made for the same reason.
    """

    def __init__(self, db: SqliteDatabase, ws: WorkspacePaths) -> None:
        self.db = db
        self.ws = ws
        self.calls = ToolCallRepo(db)
        self.snapshot = make_snapshot(
            tools=tools_config(
                {"tools": {name: {"enabled": True} for name in WRITE_TOOLS}}
            )
        )
        self.registry = ToolRegistry.build(self.snapshot, list(FS_TOOL_SPECS))

    def dispatcher(self, gate: Any = None, *, artifacts: Any = None) -> ToolDispatcher:
        return ToolDispatcher(
            principal=Principal(USER),
            thread_id="t1",
            run_id="r1",
            registry=self.registry,
            tool_calls=self.calls,
            artifacts=artifacts,
            workspace=self.ws,
            snapshot=self.snapshot,
            gate=gate,
            clock=FakeClock(),
        )


@pytest.fixture
async def dispatch(ws: WorkspacePaths, tmp_path: Path) -> AsyncIterator[Dispatch]:
    path = tmp_path / "vanilla.db"
    migrate_database(path)
    ts = "2026-01-01T00:00:00+00:00"
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "INSERT INTO users(id, email, pw_hash, pw_alg, max_concurrent_runs,"
            " daily_token_budget, created_at) VALUES (?,?,?,?,?,?,?)",
            (USER, "u@x.test", "h", "s", 1, 9, ts),
        )
        conn.execute(
            "INSERT INTO workspace(id, user_id, root_path, created_at)"
            " VALUES ('w1', ?, 'workspaces/u1', ?)",
            (USER, ts),
        )
        conn.execute(
            "INSERT INTO thread(id, user_id, workspace_id, model, permission_mode,"
            " created_at, updated_at) VALUES ('t1', ?, 'w1', 'm', 'default', ?, ?)",
            (USER, ts, ts),
        )
        conn.execute(
            "INSERT INTO run(id, thread_id, user_id, status, model, max_turns,"
            " config_version, started_at) VALUES ('r1', 't1', ?, 'running', 'm', 3,"
            " 1, ?)",
            (USER, ts),
        )
        conn.commit()
    finally:
        conn.close()
    db = SqliteDatabase.open(path)
    try:
        yield Dispatch(db, ws)
    finally:
        await db.close()


def one(call_id: str, name: str, arguments: str) -> ModelToolCall:
    return ModelToolCall(id=call_id, name=name, arguments=arguments)


async def test_dispatcher_runs_a_real_read_and_records_the_row(
    dispatch: Dispatch,
) -> None:
    (dispatch.ws.root / "a.txt").write_text("one\ntwo\n")
    outcomes = await dispatch.dispatcher().run_calls(
        [one("c1", "read_file", '{"path": "a.txt"}')]
    )
    assert outcomes[0].ok and "1\tone" in outcomes[0].content
    rows = await dispatch.calls.list_by_run(Principal(USER), "r1")
    assert [(r.tool_name, r.status, r.kind, r.namespace) for r in rows] == [
        ("read_file", "completed", "read", "builtin")
    ]


async def test_dispatcher_edit_writes_the_row_and_the_file(dispatch: Dispatch) -> None:
    (dispatch.ws.root / "a.txt").write_text("x y\n")
    outcomes = await dispatch.dispatcher().run_calls(
        [
            one(
                "c1",
                "edit_file",
                '{"path":"a.txt","old_string":"y","new_string":"z"}',
            )
        ]
    )
    assert outcomes[0].ok
    assert (dispatch.ws.root / "a.txt").read_text() == "x z\n"
    rows = await dispatch.calls.list_by_run(Principal(USER), "r1")
    assert rows[0].status == "completed" and rows[0].started_at is not None


async def test_a_denied_write_touches_nothing(dispatch: Dispatch) -> None:
    """The M7 seam, exercised against a tool that really would write: ``deny`` must
    mean no bytes changed and no ``started_at`` (T6.2's lifecycle)."""
    (dispatch.ws.root / "a.txt").write_text("keep\n")

    class Deny:
        async def decide(self, *_a: Any) -> GateDecision:
            return GateDecision(effect="deny", reason="a rule says no")

    outcomes = await dispatch.dispatcher(gate=Deny()).run_calls(
        [one("c1", "write_file", '{"path":"a.txt","content":"gone\\n"}')]
    )
    assert not outcomes[0].ok and "a rule says no" in outcomes[0].content
    assert (dispatch.ws.root / "a.txt").read_text() == "keep\n"
    rows = await dispatch.calls.list_by_run(Principal(USER), "r1")
    assert rows[0].status == "denied" and rows[0].started_at is None


async def test_a_long_file_spills_to_an_artifact_instead_of_flooding_the_turn(
    dispatch: Dispatch, tmp_path: Path
) -> None:
    """``read_file`` budgets itself against the same cap the dispatcher applies
    (T6.2), so a normal read never spills — and the note, not an artifact marker, is
    what tells the model to page."""
    from app.db.artifacts import ArtifactStore

    store = ArtifactStore(dispatch.db, tmp_path)
    (dispatch.ws.root / "long.txt").write_text("".join(f"{i}\n" for i in range(30_000)))
    outcomes = await dispatch.dispatcher(artifacts=store).run_calls(
        [one("c1", "read_file", '{"path":"long.txt"}')]
    )
    assert outcomes[0].ok
    assert "continue with offset=" in outcomes[0].content
    assert outcomes[0].artifact_id is None


async def test_two_reads_in_one_batch_overlap(
    dispatch: Dispatch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The specs' ``concurrency_safe`` bits are the dispatcher's only scheduling
    input (T6.2), so they are asserted through it: two reads really are in flight
    together, which is what the thread-offloading is for. Writes are serial by
    those same flags, and that half is proven in ``test_tools_dispatcher``."""
    real_head = fs_module._read_head
    slow_specs = [
        replace(spec, handler=_slow_read, _schema=None)
        if spec.name in READERS
        else spec
        for spec in FS_TOOL_SPECS
    ]

    def slow_head(target: Path) -> tuple[bytes, bool]:
        time.sleep(0.05)
        return real_head(target)

    monkeypatch.setattr(fs_module, "_read_head", slow_head)
    registry = ToolRegistry.build(dispatch.snapshot, slow_specs)
    (dispatch.ws.root / "a.txt").write_text("x\n")
    (dispatch.ws.root / "b.txt").write_text("y\n")
    dispatcher = ToolDispatcher(
        principal=Principal(USER),
        thread_id="t1",
        run_id="r1",
        registry=registry,
        tool_calls=dispatch.calls,
        artifacts=None,
        workspace=dispatch.ws,
        snapshot=dispatch.snapshot,
        clock=FakeClock(),
    )
    started = asyncio.get_running_loop().time()
    outcomes = await dispatcher.run_calls(
        [
            one("c1", "read_file", '{"path":"a.txt"}'),
            one("c2", "read_file", '{"path":"b.txt"}'),
        ]
    )
    elapsed = asyncio.get_running_loop().time() - started
    assert all(outcome.ok for outcome in outcomes)
    assert elapsed < 0.09, elapsed  # serialized would cost ~0.10


async def _slow_read(ctx: ToolContext, args: Mapping[str, Any]) -> ToolResult:
    return await fs_module.read_file(ctx, args)


# ---------------------------------------------------------------------------
# J. guards
# ---------------------------------------------------------------------------

#: The filesystem entry points this module is allowed to use. Anything else —
#: ``os.system``, ``shutil``, the builtin ``open``, ``os.path.join`` — would be a
#: second path-building story, and path building is :mod:`app.workspace.paths`' job.
_ALLOWED_FS_ATTRS = frozenset(
    {"lstat", "stat", "scandir", "unlink", "replace", "makedirs", "urandom"}
)


def test_paths_come_from_the_workspace_layer_and_nowhere_else() -> None:
    """The invariant ADR-006/§8.4 rests on, checked instead of trusted.

    Two claims, both mechanical: no model-supplied string is ever passed straight to
    the kernel (the first argument of every effect is a plain name), and the only
    ``os`` entry points used are the ones that take an already-resolved path. A
    refactor that grew ``open(args["path"])`` would fail here — which is precisely
    the edit worth stopping, because that line reads another user's file.
    """
    tree = ast.parse(Path(fs_module.__file__).read_text(encoding="utf-8"))
    violations: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Attribute):
            owner, attr = func.value, func.attr
        else:
            owner, attr = None, getattr(func, "id", "")
        if attr == "join" and _is_module(owner, "os"):
            violations.append("os.path.join builds a path here")
        if attr == "open" and owner is None:
            violations.append("builtin open() bypasses the resolvers")
        if _is_module(owner, "os") and attr and attr not in _ALLOWED_FS_ATTRS:
            violations.append(f"os.{attr}")
        if _is_module(owner, "shutil") or _is_module(owner, "subprocess"):
            violations.append(f"{getattr(owner, 'id', '?')}.{attr}")
        first = node.args[0] if node.args else None
        effects = {"open", "lstat", "stat", "unlink", "replace", "makedirs", "scandir"}
        if attr in effects and (
            isinstance(first, ast.Subscript) or _mentions_args(first)
        ):
            violations.append(f"{attr}() on a model-supplied value")
    assert not violations, violations


def _is_module(node: Any, name: str) -> bool:
    return isinstance(node, ast.Name) and node.id == name


def _mentions_args(node: Any) -> bool:
    return node is not None and any(
        isinstance(sub, ast.Name) and sub.id == "args" for sub in ast.walk(node)
    )


def test_size_and_quote_helpers() -> None:
    assert _size(1) == "1 byte" and _size(2048) == "2,048 bytes"
    assert _quote("a.txt") == "'a.txt'" and _quote(Path("x")) == "'x'"


# ---------------------------------------------------------------------------
# K. a whole session, asserted as a tree
# ---------------------------------------------------------------------------


async def test_a_session_of_file_work_leaves_the_workspace_coherent(
    ws: WorkspacePaths,
) -> None:
    """The six tools in the order a run would use them. A model that doubts its own
    edits checks with these, so the after-state is the thing worth asserting."""
    assert not (await call("list_dir", ws, path="src")).ok
    await call("write_file", ws, path="src/app.py", content="print('hi')\n")
    await call("write_file", ws, path="src/util.py", content="A = 1\nB = 1\n")
    assert "src/" in (await call("list_dir", ws)).content
    read = await call("read_file", ws, path="src/util.py")
    assert "1\tA = 1" in read.content and "2\tB = 1" in read.content
    assert not (
        await call(
            "edit_file", ws, path="src/util.py", old_string="= 1", new_string="= 2"
        )
    ).ok
    await call(
        "edit_file",
        ws,
        path="src/util.py",
        old_string="= 1",
        new_string="= 2",
        replace_all=True,
    )
    await call("move_file", ws, path="src/app.py", destination="app.py")
    await call("delete_file", ws, path="src/util.py")
    assert sorted(str(p.relative_to(ws.root)) for p in ws.root.rglob("*")) == [
        "app.py",
        "src",  # left behind: these tools never remove directories
    ]
    assert (ws.root / "app.py").read_text() == "print('hi')\n"


# ---------------------------------------------------------------------------
# L. the refusal translations, and the paths that reach them
# ---------------------------------------------------------------------------


async def test_write_onto_an_inside_pointing_symlink_is_refused(
    ws: WorkspacePaths,
) -> None:
    """The ``UnsafeWriteError`` half of the write policy, through the tool: the link
    stays inside, so containment passes and the *link* is what gets refused (T3.5's
    "O_NOFOLLOW 写入", phrased for the model instead of as ``ELOOP``)."""
    (ws.root / "real.txt").write_text("keep")
    (ws.root / "link.txt").symlink_to(ws.root / "real.txt")
    result = await call("write_file", ws, path="link.txt", content="x\n")
    assert not result.ok
    assert "is a symlink" in result.content and "delete_file removes the link" in (
        result.content
    )
    assert (ws.root / "real.txt").read_text() == "keep"


async def test_move_reports_a_destination_it_cannot_stat(
    ws: WorkspacePaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    (ws.root / "a.txt").write_text("x")
    (ws.root / "b.txt").write_text("y")
    real_lstat = os.lstat

    def boom(path: Any, *_a: Any, **_kw: Any) -> os.stat_result:
        if str(path).endswith("b.txt"):
            raise OSError(errno.EACCES, "denied")
        return real_lstat(path)

    monkeypatch.setattr(os, "lstat", boom)
    result = await call("move_file", ws, path="a.txt", destination="b.txt")
    assert not result.ok and "cannot read or write it" in result.content
    assert (ws.root / "a.txt").exists()


async def test_read_reports_a_stat_failure_that_is_not_a_missing_file(
    ws: WorkspacePaths, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A permission failure on ``stat`` is a different sentence from "there is
    nothing here", and neither one may quote the host path."""
    real_stat = os.stat

    def boom(path: Any, *_a: Any, **_kw: Any) -> os.stat_result:
        if str(path).endswith("a.txt"):
            raise OSError(errno.EACCES, "denied")
        return real_stat(path)

    monkeypatch.setattr(os, "stat", boom)
    (ws.root / "a.txt").write_text("x")
    result = await call("read_file", ws, path="a.txt")
    monkeypatch.undo()
    assert not result.ok and "cannot read or write it" in result.content
    assert str(ws.root) not in result.content


def test_dangling_link_detection_ignores_a_path_that_escapes(
    ws: WorkspacePaths,
) -> None:
    """:func:`_is_link_entry` answers "no" rather than raising: it runs on the
    error path of a read, and a second failure there would replace the containment
    refusal — the one message that matters — with a path-grammar error."""
    assert fs_module._is_link_entry(ws, "../elsewhere/x.txt") is False


def test_generic_path_error_keeps_its_own_message() -> None:
    """The fallthrough branch exists for a future error class in
    :mod:`app.workspace.paths`; a refusal that said only "that path:" would be the
    bug, so the message is asserted to carry the class's own text."""
    from app.workspace.paths import WorkspacePathError

    class _Other(WorkspacePathError):
        pass

    text = fs_module._path_message(_Other("a rule the tools layer added", relative="x"))
    assert text == "'x': a rule the tools layer added"
    assert fs_module._path_message(_Other("no name attached")) == (
        "that path: no name attached"
    )


def test_unmapped_errno_keeps_the_kernel_sentence() -> None:
    """The fallback for an ``errno`` this module has no advice about: ``strerror``
    is the honest answer, and ``str(exc)`` would add the host path."""
    unmapped = fs_module._oserror_message(OSError(errno.EBUSY, "device busy"), "a")
    assert unmapped == "'a': device busy."
    mapped = fs_module._oserror_message(
        OSError(errno.ENAMETOOLONG, "File name too long"), "a.txt"
    )
    assert mapped == (
        "'a.txt': it is longer than the filesystem allows (File name too long)."
    )
    assert fs_module._oserror_message(OSError(errno.ENOENT, "nope"), 7) == (
        "that path: nope."
    )


def test_read_head_returns_the_cap_flag() -> None:
    """The two-value contract ``_read_head`` owes every caller: bytes and whether
    more follows. A silent truncation would turn "end of file" into a lie."""
    big = Path(fs_module.__file__)
    data, capped = fs_module._read_head(big)
    assert capped is (len(data) == fs_module.MAX_TEXT_BYTES)
    assert not capped or len(data) == fs_module.MAX_TEXT_BYTES
