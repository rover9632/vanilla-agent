"""Unit tests for ``app.tools.builtin.search`` — glob/grep inside the sandbox (T6.6).

The claims worth pinning are the ones a fake could otherwise let drift:

* **the argv** — which binary, which flags, and the ``--`` that makes a
  model-supplied pattern a pattern rather than an option (argv reaches the container
  verbatim, so this is the injection surface);
* **the search root** — proven contained on the host, then spelled the way the
  container sees it, with output paths normalized back to the workspace-relative form
  every other tool uses;
* **bounded, sorted output** — so the same tree answers the same way twice;
* and the refusals: no sandbox, a path outside, a broken pattern, a wedged walk.

:class:`app.sandbox.fake.FakeSandbox` records each call, so the assertions are about
what would actually run in the container rather than about an internal shape.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from tool_helpers import sandbox_context

from app.sandbox.base import ExecResult, SandboxError
from app.sandbox.fake import FakeSandbox, fake_limits
from app.tools.base import ToolKind, ToolSpec
from app.tools.builtin import search
from app.tools.builtin._exec import HARD_MAX_RESULTS
from app.tools.builtin.search import (
    DEFAULT_MATCHES,
    MAX_MATCH_LINE_BYTES,
    SEARCH_TOOL_SPECS,
    VCS_EXCLUDE_GLOB,
)
from app.workspace.paths import WorkspacePaths

USER = "019b76da-a800-7769-a83c-2065d5230043"
SPECS: dict[str, ToolSpec] = {spec.name: spec for spec in SEARCH_TOOL_SPECS}

RG_BASE = [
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
CONTENT = ["--no-heading", "--with-filename", "--line-number"]


@pytest.fixture
def ws(tmp_path: Path) -> WorkspacePaths:
    data = tmp_path / "data"
    data.mkdir()
    root = WorkspacePaths.for_user(data, USER)
    (root.root / "src").mkdir()
    return root


@pytest.fixture
def sandbox() -> FakeSandbox:
    return FakeSandbox(limits=fake_limits())


def text_of(result: Any) -> str:
    assert isinstance(result.content, str), result.content
    return result.content


def ctx(ws: WorkspacePaths, sandbox: Any, **kw: Any) -> Any:
    return sandbox_context(ws, sandbox, **kw)


async def run(
    name: str, ws: WorkspacePaths, sandbox: Any, *, budget: int = 65536, **args: Any
):
    spec = SPECS[name]
    assert spec.handler is not None and spec.args_model is not None
    data = spec.args_model.model_validate(args).model_dump(mode="json")
    return await spec.handler(ctx(ws, sandbox, budget=budget), data)


def stub(sandbox: FakeSandbox, argv: list[str], result: ExecResult) -> None:
    sandbox.stub(argv, result)


def last_argv(sandbox: FakeSandbox) -> list[str]:
    return list(sandbox.calls[-1].argv)


# ---------------------------------------------------------------------------
# argv: what actually runs
# ---------------------------------------------------------------------------


async def test_glob_argv_is_fd_with_glob_type_and_cap(
    ws: WorkspacePaths, sandbox
) -> None:
    stub(sandbox, _glob(["*.py"]), ExecResult(0, "", ""))
    await run("glob", ws, sandbox, pattern="*.py")
    argv = last_argv(sandbox)
    assert argv[:2] == ["fd", "--glob"]
    assert argv[2:6] == ["--type", "f", "--max-results", str(1000)]
    assert "--exclude" in argv and argv[argv.index("--exclude") + 1] == ".git"
    assert "--" in argv and argv[argv.index("--") + 1] == "*.py"
    assert "--hidden" not in argv


async def test_glob_passes_the_search_directory_as_a_positional(
    ws: WorkspacePaths, sandbox
) -> None:
    argv0 = _glob(["*.py"], path="src")
    stub(sandbox, argv0, ExecResult(0, "", ""))
    await run("glob", ws, sandbox, pattern="*.py", path="src")
    assert last_argv(sandbox)[-1] == "src"


async def test_glob_hidden_flag(ws: WorkspacePaths, sandbox) -> None:
    argv0 = _glob(["*.env"], include_hidden=True)
    stub(sandbox, argv0, ExecResult(0, "", ""))
    await run("glob", ws, sandbox, pattern="*.env", include_hidden=True)
    assert "--hidden" in last_argv(sandbox)


async def test_glob_asks_for_headroom_before_sorting(
    ws: WorkspacePaths, sandbox
) -> None:
    """``fd`` picks its N out of a parallel walk; asking for five times the request
    and sorting here is what makes the returned prefix mean something."""
    argv0 = _glob(["*.py"], limit=40)
    stub(sandbox, argv0, ExecResult(0, "", ""))
    await run("glob", ws, sandbox, pattern="*.py", limit=40)
    assert last_argv(sandbox)[5] == "1000"  # the floor, not 40 * 5

    argv1 = _glob(["*.py"], limit=5000)
    stub(sandbox, argv1, ExecResult(0, "", ""))
    await run("glob", ws, sandbox, pattern="*.py", limit=5000)
    assert last_argv(sandbox)[5] == str(HARD_MAX_RESULTS)  # and a ceiling too


async def test_a_pattern_that_looks_like_a_flag_stays_a_pattern(
    ws: WorkspacePaths, sandbox
) -> None:
    """The ``--`` is the whole story here: without it ``--exec`` in a pattern field
    would make the container run something the model chose."""
    argv0 = _glob(["--exec=rm *"], path=".")
    stub(sandbox, argv0, ExecResult(0, "", ""))
    result = await run("glob", ws, sandbox, pattern="--exec=rm *")
    argv = last_argv(sandbox)
    assert argv[argv.index("--") + 1] == "--exec=rm *"
    assert "--exec" not in argv
    assert result.ok


async def test_grep_argv_is_rg_sorted_and_colourless(
    ws: WorkspacePaths, sandbox
) -> None:
    argv0 = RG_BASE + CONTENT + ["--", "TODO"]
    stub(sandbox, argv0, ExecResult(0, "", ""))
    await run("grep", ws, sandbox, pattern="TODO")
    assert last_argv(sandbox) == argv0


@pytest.mark.parametrize(
    ("args", "extra"),
    [
        ({"output_mode": "files_with_matches"}, ["--files-with-matches"]),
        ({"output_mode": "count"}, ["--count", "--with-filename"]),
        ({"ignore_case": True}, ["--ignore-case"]),
        ({"fixed_strings": True}, ["--fixed-strings"]),
        ({"include_hidden": True}, ["--hidden"]),
        ({"context": 3}, ["--context", "3"]),
        ({"glob": "*.py"}, ["--glob", "*.py"]),
    ],
)
async def test_grep_flags_are_opt_in(
    ws: WorkspacePaths, sandbox, args: dict[str, Any], extra: list[str]
) -> None:
    mode = args.get("output_mode", "content")
    head = CONTENT if mode == "content" else []
    argv0 = RG_BASE + head + extra + ["--", "x"]
    stub(sandbox, argv0, ExecResult(0, "a.py:1:x\n", ""))
    result = await run("grep", ws, sandbox, pattern="x", **args)
    assert result.ok, result.content
    assert last_argv(sandbox) == argv0


async def test_grep_pattern_after_the_separator(ws: WorkspacePaths, sandbox) -> None:
    argv0 = RG_BASE + CONTENT + ["--", "-r"]
    stub(sandbox, argv0, ExecResult(0, "", ""))
    await run("grep", ws, sandbox, pattern="-r")
    assert last_argv(sandbox)[-1] == "-r"


def _glob(patterns: list[str], path: str = ".", **kw: Any) -> list[str]:
    """The argv the tool composes — kept here so a test failure says "the argv
    changed", not "the test was wrong"."""
    limit = kw.get("limit")
    argv = [
        "fd",
        "--glob",
        "--type",
        "f",
        "--max-results",
        str(min(max((limit or DEFAULT_MATCHES) * 5, 1000), HARD_MAX_RESULTS)),
        "--exclude",
        ".git",
    ]
    if kw.get("include_hidden"):
        argv.append("--hidden")
    argv += ["--", patterns[0]]
    if path and path != ".":
        argv.append(path)
    return argv


# ---------------------------------------------------------------------------
# results
# ---------------------------------------------------------------------------


async def test_glob_output_is_sorted_and_relative(ws: WorkspacePaths, sandbox) -> None:
    argv0 = _glob(["*.py"])
    stub(sandbox, argv0, ExecResult(0, "./z.py\nsrc/a.py\n./m.py\n", ""))
    result = await run("glob", ws, sandbox, pattern="*.py")
    assert text_of(result).split("\n") == ["m.py", "src/a.py", "z.py"]
    assert result.metadata["matches"] == 3


async def test_glob_reports_what_it_left_out(ws: WorkspacePaths, sandbox) -> None:
    argv0 = _glob(["*.py"], limit=2)
    stub(
        sandbox,
        argv0,
        ExecResult(0, "\n".join(f"f{i}.py" for i in range(9)) + "\n", ""),
    )
    result = await run("glob", ws, sandbox, pattern="*.py", limit=2)
    assert len(text_of(result).split("\n")) == 3  # two paths + the note
    assert "7 more matches not shown" in result.content


async def test_glob_says_the_probe_itself_was_cut(
    ws: WorkspacePaths, sandbox, monkeypatch
) -> None:
    monkeypatch.setattr(search, "_glob_probe", lambda limit: 3)
    argv0 = _glob(["*.py"])
    argv0[5] = "3"
    stub(sandbox, argv0, ExecResult(0, "a.py\nb.py\nc.py\n", ""))
    result = await run("glob", ws, sandbox, pattern="*.py")
    assert "the search stopped at 3 files" in result.content


async def test_glob_with_no_match_is_an_answer_not_a_failure(
    ws: WorkspacePaths, sandbox
) -> None:
    stub(sandbox, _glob(["*.rs"]), ExecResult(1, "", ""))
    result = await run("glob", ws, sandbox, pattern="*.rs")
    assert result.ok
    assert result.content == "no files match '*.rs' in the workspace."
    assert result.metadata["matches"] == 0


async def test_glob_failure_quotes_fd_s_first_line(ws: WorkspacePaths, sandbox) -> None:
    stub(sandbox, _glob(["*["]), ExecResult(2, "", "regex parse error:\n  unclosed\n"))
    result = await run("glob", ws, sandbox, pattern="*[")
    assert not result.ok
    assert "glob failed (exit 2)" in result.content
    assert "regex parse error" in result.content


async def test_grep_content_groups_by_file(ws: WorkspacePaths, sandbox) -> None:
    argv0 = RG_BASE + CONTENT + ["--", "TODO"]
    stub(
        sandbox,
        argv0,
        ExecResult(0, "./a.py:1:TODO one\n./a.py:7:TODO two\n./src/b.py:3:TODO\n", ""),
    )
    result = await run("grep", ws, sandbox, pattern="TODO")
    assert result.content == ("a.py:1:TODO one\na.py:7:TODO two\n\nsrc/b.py:3:TODO")
    assert result.metadata == {"matches": 3, "files": 2}


async def test_grep_files_mode_lists_files_only(ws: WorkspacePaths, sandbox) -> None:
    argv0 = RG_BASE + ["--files-with-matches"] + ["--", "import"]
    stub(sandbox, argv0, ExecResult(0, "./a.py\nsrc/b.py\n", ""))
    result = await run(
        "grep", ws, sandbox, pattern="import", output_mode="files_with_matches"
    )
    assert result.content == "a.py\nsrc/b.py"


async def test_grep_context_lines_do_not_start_a_group(
    ws: WorkspacePaths, sandbox
) -> None:
    """A context line has no ``path:line:`` prefix, so treating its first token as a
    file name would invent blank lines between every hunk."""
    argv0 = RG_BASE + CONTENT + ["--context", "1"] + ["--", "needle"]
    stub(
        sandbox,
        argv0,
        ExecResult(0, "./a.py-1-before-\na.py:2:needle\na.py-3-after-\n", ""),
    )
    result = await run("grep", ws, sandbox, pattern="needle", context=1)
    assert text_of(result) == "a.py-1-before-\na.py:2:needle\na.py-3-after-"


async def test_grep_no_match_is_an_answer(ws: WorkspacePaths, sandbox) -> None:
    argv0 = RG_BASE + CONTENT + ["--", "nothing"]
    stub(sandbox, argv0, ExecResult(1, "", ""))
    result = await run("grep", ws, sandbox, pattern="nothing")
    assert result.ok and result.content == "no matches for 'nothing' in the workspace."


async def test_grep_names_the_filter_that_hidden_the_match(
    ws: WorkspacePaths, sandbox
) -> None:
    argv0 = RG_BASE + CONTENT + ["--glob", "*.rs"] + ["--", "x"]
    stub(sandbox, argv0, ExecResult(1, "", ""))
    result = await run("grep", ws, sandbox, pattern="x", glob="*.rs")
    assert "(file filter '*.rs')" in result.content


async def test_grep_respects_the_line_limit(ws: WorkspacePaths, sandbox) -> None:
    argv0 = RG_BASE + CONTENT + ["--", "x"]
    body = "\n".join(f"f.py:{i}:x" for i in range(30))
    stub(sandbox, argv0, ExecResult(0, body + "\n", ""))
    result = await run("grep", ws, sandbox, pattern="x", limit=5)
    assert len(text_of(result).split("\n")) == 6
    assert "25 more lines not shown" in result.content


async def test_grep_error_exit_is_a_failure(ws: WorkspacePaths, sandbox) -> None:
    argv0 = RG_BASE + CONTENT + ["--", "("]
    stub(sandbox, argv0, ExecResult(2, "", "regex parse error: unclosed group"))
    result = await run("grep", ws, sandbox, pattern="(")
    assert not result.ok and "grep failed (exit 2)" in result.content


async def test_a_wedged_search_is_reported_as_a_timeout(
    ws: WorkspacePaths, sandbox
) -> None:
    """The seam owns the kill and reports ``timed_out``; the tool's job is to turn it
    into the one instruction that helps — narrow the pattern or the path."""

    async def slow(_call: Any) -> ExecResult:
        await asyncio.sleep(5.0)  # longer than the seam is allowed to wait
        return ExecResult(0, "", "")

    spec = SPECS["grep"]
    assert spec.args_model is not None and spec.handler is not None
    sandbox.stub(RG_BASE + CONTENT + ["--", ".*"], slow)
    context = ctx(ws, sandbox, timeout_s=1.0)
    data = spec.args_model.model_validate({"pattern": ".*"}).model_dump(mode="json")
    answer = await spec.handler(context, data)
    assert not answer.ok
    assert "killed after" in answer.content and "Narrow the pattern" in answer.content
    assert sandbox.calls[-1].timeout_s == pytest.approx(0.5)  # 1.0 minus the margin


# ---------------------------------------------------------------------------
# the sandbox and the path boundary
# ---------------------------------------------------------------------------


async def test_without_a_sandbox_the_tools_refuse_the_same_way(
    ws: WorkspacePaths,
) -> None:
    cases: list[tuple[str, dict[str, Any]]] = [
        ("glob", {"pattern": "*.py"}),
        ("grep", {"pattern": "x"}),
    ]
    for name, args in cases:
        result = await run(name, ws, None, **args)
        assert not result.ok, name
        assert "no sandbox wired" in result.content, name


async def test_seam_refusal_reaches_the_model(ws: WorkspacePaths) -> None:
    class Broken(FakeSandbox):
        async def exec(self, ws: WorkspacePaths, **kw: Any) -> ExecResult:
            raise SandboxError("container vanished")

    sandbox = Broken(limits=fake_limits())
    result = await run("glob", ws, sandbox, pattern="*.py")
    assert not result.ok and "container vanished" in result.content


@pytest.mark.parametrize("bad", ["../../etc", "/etc", "../other"])
async def test_a_search_root_outside_the_workspace_is_refused(
    ws: WorkspacePaths, sandbox, bad: str
) -> None:
    for name in ("glob", "grep"):
        result = await run(name, ws, sandbox, pattern="x", path=bad)
        assert not result.ok, f"{name} {bad}"
        assert (
            "outside the workspace" in result.content
            or "not a usable search root" in (result.content)
        ), f"{name} {bad}"
    assert sandbox.calls == []  # nothing was ever executed


async def test_search_root_of_a_deep_path_is_normalized(
    ws: WorkspacePaths, sandbox
) -> None:
    (ws.root / "src" / "pkg").mkdir()
    argv0 = _glob(["*.py"], path="src/pkg")
    stub(sandbox, argv0, ExecResult(0, "a.py\n", ""))
    result = await run("glob", ws, sandbox, pattern="*.py", path="./src/./pkg/../pkg")
    assert result.ok and result.content == "a.py"


async def test_ensure_runs_before_exec_for_both_tools(
    ws: WorkspacePaths, sandbox
) -> None:
    stub(sandbox, _glob(["*.py"]), ExecResult(0, "", ""))
    stub(sandbox, RG_BASE + CONTENT + ["--", "x"], ExecResult(1, "", ""))
    await run("glob", ws, sandbox, pattern="*.py")
    await run("grep", ws, sandbox, pattern="x")
    assert sandbox.ensure_count == {USER: 2}
    assert sandbox.live_users() == (USER,)


# ---------------------------------------------------------------------------
# specs
# ---------------------------------------------------------------------------


def test_search_specs_are_read_only_and_concurrent() -> None:
    for spec in SEARCH_TOOL_SPECS:
        assert spec.kind is ToolKind.READ
        assert spec.read_only and not spec.destructive
        assert spec.concurrency_safe
        assert spec.timeout_s is None and spec.max_result_bytes is None
        assert spec.handler is not None and spec.implemented
        assert 0 < len(spec.description) < 2000
        schema = spec.input_schema
        assert schema["properties"]["pattern"]["type"] == "string"
        assert "pattern" in schema["required"]


def test_permission_target_is_the_pattern() -> None:
    for spec in SEARCH_TOOL_SPECS:
        assert spec.target_for({"pattern": "src/**/*.py"}) == "src/**/*.py"
        assert spec.target_for({}) is None


async def test_search_roots_are_the_same_paths_the_file_tools_use(
    ws: WorkspacePaths, sandbox
) -> None:
    """The one claim ADR-006 makes that a model can actually test: a path found by
    glob is readable by read_file without translation."""
    (ws.root / "src" / "a.py").write_text("TODO fix\n")
    stub(sandbox, _glob(["*.py"], path="src"), ExecResult(0, "src/a.py\n", ""))
    found = await run("glob", ws, sandbox, pattern="*.py", path="src")
    assert found.content == "src/a.py"
    from app.tools.builtin import FS_TOOL_SPECS

    fs_spec = next(spec for spec in FS_TOOL_SPECS if spec.name == "read_file")
    assert fs_spec.handler is not None and fs_spec.args_model is not None
    answer = await fs_spec.handler(
        ctx(ws, sandbox),
        fs_spec.args_model.model_validate({"path": found.content}).model_dump(
            mode="json"
        ),
    )
    assert answer.ok and "TODO fix" in answer.content


# ---------------------------------------------------------------------------
# the edges of the shared face
# ---------------------------------------------------------------------------


async def test_a_non_string_search_root_is_refused_not_crashed(
    ws: WorkspacePaths,
) -> None:
    """A replayed ``tool_call.args_json`` reaches a handler as a mapping, so the
    args model is not the only gate; the refusal must not depend on it."""
    spec = SPECS["glob"]
    assert spec.handler is not None
    result = await spec.handler(
        ctx(ws, fake_sandbox()), {"pattern": "*.py", "path": None}
    )
    assert not result.ok
    assert "workspace-relative string" in result.content


def fake_sandbox() -> FakeSandbox:
    return FakeSandbox(limits=fake_limits())


def test_a_generic_path_error_keeps_its_own_message() -> None:
    """The fallthrough exists for an error class this module has not seen; a refusal
    that said only "that path:" would be the bug."""
    from app.workspace.paths import WorkspacePathError

    class _Other(WorkspacePathError):
        pass

    text = search._path_refusal(_Other("a new rule", relative="a/b"))
    assert text == "'a/b': a new rule"


async def test_glob_timeout_is_explained(ws: WorkspacePaths, sandbox) -> None:
    async def wedge(_call: Any) -> ExecResult:
        await asyncio.sleep(5.0)
        return ExecResult(0, "", "")

    spec = SPECS["glob"]
    assert spec.args_model is not None and spec.handler is not None
    sandbox.stub(_glob(["*"]), wedge)
    context = ctx(ws, sandbox, timeout_s=1.0)
    data = spec.args_model.model_validate({"pattern": "*"}).model_dump(mode="json")
    result = await spec.handler(context, data)
    assert not result.ok
    assert "killed after" in result.content and "Narrow the pattern" in result.content


async def test_grep_passes_a_subdirectory_as_a_positional(
    ws: WorkspacePaths, sandbox
) -> None:
    """The search root travels as an argv positional, not as ``-w``: rg would treat a
    working-directory change as a reason to print paths relative to it."""
    argv0 = RG_BASE + CONTENT + ["--", "TODO", "src"]
    stub(sandbox, argv0, ExecResult(0, "a.py:1:TODO\n", ""))
    result = await run("grep", ws, sandbox, pattern="TODO", path="src")
    assert result.ok
    assert last_argv(sandbox)[-1] == "src"
    assert text_of(result) == "a.py:1:TODO"


async def test_context_separators_do_not_look_like_files(
    ws: WorkspacePaths, sandbox
) -> None:
    """``rg --context`` prints a bare ``--`` between hunks. Reading it as a file name
    would put a blank line in the middle of every hunk."""
    argv0 = RG_BASE + CONTENT + ["--context", "1"] + ["--", "needle"]
    body = "a.py:1:before\na.py:2:needle\na.py:3:after\n--\nb.py:9:before\nb.py:10:needle\n"
    stub(sandbox, argv0, ExecResult(0, body, ""))
    result = await run("grep", ws, sandbox, pattern="needle", context=1)
    assert text_of(result) == body.rstrip("\n")
    assert result.metadata["files"] == 2


def test_the_three_rg_line_shapes_are_told_apart() -> None:
    """``path:line:text``, ``path-line-text``, ``path:count`` and a bare ``--``.

    Guessing from punctuation would break on the ordinary case of a matched line
    whose *text* contains a colon — which is most source code.
    """
    assert search._row_file("a.py:12:x = 1") == "a.py"
    assert search._row_file("a.py-13-note: with a colon") == "a.py"
    assert search._row_file("a.py:12:x: dict literal") == "a.py"
    assert search._row_file("-weird.py:1:x") == "-weird.py"
    assert search._row_file("--") == ""
    assert search._row_file("done") == ""


async def test_colon_bearing_text_does_not_inflate_the_counts(
    ws: WorkspacePaths, sandbox
) -> None:
    argv0 = RG_BASE + CONTENT + ["--context", "1"] + ["--", "note"]
    stub(
        sandbox,
        argv0,
        ExecResult(0, "a.py:1:note: a dict\na.py-2-cont: also a colon\n", ""),
    )
    result = await run("grep", ws, sandbox, pattern="note", context=1)
    assert result.metadata == {"matches": 1, "files": 1}
    assert text_of(result) == "a.py:1:note: a dict\na.py-2-cont: also a colon"
