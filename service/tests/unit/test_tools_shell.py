"""Unit tests for ``app.tools.builtin.shell`` — the bash tool (T6.6).

``bash`` is the tool with the most surface area in the build, so the tests are
grouped by the promise being kept rather than by function:

* **argv, never a host shell** — the command reaches ``bash`` inside the container
  with an ``EXIT`` trap that reports where the shell ended up;
* **the boundary holds** — ``cwd`` is proven contained on the host before the
  container is asked to start there, and a shell that wanders outside is brought back;
* **state is a thread's, in memory** — the remembered directory is per
  ``(user, thread)``, LRU-bounded, and never durable;
* **two timeouts** — the container-side kill wins the race with the dispatcher's
  cancellation, and ``bash.hard_timeout_s`` is a ceiling the model cannot raise;
* **a network failure is an explanation** (§13-D8), per network mode, with the
  traceback folded away — the plan's acceptance case is literally
  ``python3 -c "urllib.request.urlopen(...)"`` producing guidance, not a stack dump.

The seam is :class:`app.sandbox.fake.FakeSandbox`, so every case can assert the exact
argv the container would have run.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from tool_helpers import make_snapshot, sandbox_context, tools_config

from app.config.schema import NetworkMode
from app.sandbox.base import ExecResult, SandboxError
from app.sandbox.fake import FakeSandbox, fake_limits
from app.tools.base import ToolKind
from app.tools.builtin import shell
from app.tools.builtin._exec import INNER_TIMEOUT_MARGIN_S
from app.tools.builtin.shell import SESSIONS, SHELL_TOOL_SPECS
from app.workspace.paths import WorkspacePaths

USER = "019b76da-a800-7769-a83c-2065d5230043"
OTHER = "019b0000-0000-7000-8000-000000000042"
SPEC = SHELL_TOOL_SPECS[0]


@pytest.fixture(autouse=True)
def _clean_sessions() -> Any:
    """The session table is process-global on purpose (a thread's ``cd`` must
    outlive one tool call), so it must not outlive one test."""
    SESSIONS.clear()
    yield
    SESSIONS.clear()


@pytest.fixture
def ws(tmp_path: Path) -> WorkspacePaths:
    data = tmp_path / "data"
    data.mkdir()
    workspace = WorkspacePaths.for_user(data, USER)
    (workspace.root / "sub").mkdir()
    return workspace


def context(
    ws: Any,
    sandbox: Any = None,
    *,
    thread_id: str = "t1",
    run_id: str = "r1",
    call_id: str = "c1",
    user_id: str | None = None,
    budget: int = 65536,
    timeout_s: float = 60.0,
    snapshot: Any = None,
) -> Any:
    return sandbox_context(
        ws,
        sandbox,
        thread_id=thread_id,
        run_id=run_id,
        call_id=call_id,
        user_id=user_id,
        budget=budget,
        timeout_s=timeout_s,
        snapshot=snapshot,
    )


def snapshot_for(
    *, network_mode: NetworkMode = NetworkMode.NONE, hard_timeout_s: float | None = None
) -> Any:
    tools: dict[str, Any] = {}
    if hard_timeout_s is not None:
        tools["bash"] = {"hard_timeout_s": hard_timeout_s}
    return make_snapshot(
        tools=tools_config({"tools": tools} if tools else {}),
        sandbox={"network_mode": network_mode.value},
    )


async def run(ctx: Any, **args: Any) -> Any:
    assert SPEC.args_model is not None and SPEC.handler is not None
    data = SPEC.args_model.model_validate(args).model_dump(mode="json")
    return await SPEC.handler(ctx, data)


def stub(ctx: Any, sandbox: FakeSandbox, command: str, response: Any) -> None:
    sandbox.stub(shell.compose_command(ctx, command)[0], response)


def ok(
    ctx: Any, sandbox: FakeSandbox, command: str, stdout: str, cwd: str = ""
) -> None:
    """A successful run whose shell ended in ``cwd`` (container spelling)."""
    marker = shell.cwd_marker(ctx)
    absolute = f"/work/{cwd}".rstrip("/") if cwd else "/work"
    body = stdout.rstrip("\n")
    # The trap's printf starts with a newline, so this is what the container's
    # stdout really looks like — a stub without it would test a trailer nobody emits.
    payload = f"{body}\n{marker}{absolute}\n" if body else f"{marker}{absolute}\n"
    stub(ctx, sandbox, command, ExecResult(0, payload, ""))


def last(sandbox: FakeSandbox) -> Any:
    return sandbox.calls[-1]


# ---------------------------------------------------------------------------
# A. what runs
# ---------------------------------------------------------------------------


async def test_command_runs_as_bash_inside_the_container(ws: WorkspacePaths) -> None:
    sandbox = FakeSandbox(limits=fake_limits())
    ctx = context(ws, sandbox)
    ok(ctx, sandbox, "echo hi", stdout="hi\n")
    result = await run(ctx, command="echo hi")
    argv = list(last(sandbox).argv)
    assert argv[:3] == ["bash", "--norc", "--noprofile"]
    assert argv[3] == "-c"
    assert result.ok and "hi" in result.content


async def test_script_wraps_the_command_in_an_exit_trap(ws: WorkspacePaths) -> None:
    """The trap is the whole cwd-persistence mechanism: it fires on a normal end
    *and* on an ``exit`` inside the command, which is how ``cd`` survives a process
    that was never alive in the first place."""
    sandbox = FakeSandbox(limits=fake_limits())
    ctx = context(ws, sandbox)
    ok(ctx, sandbox, "cd sub && ls", stdout="a.py\n")
    await run(ctx, command="cd sub && ls")
    script = list(last(sandbox).argv)[4]
    assert script.startswith("trap ")
    assert " EXIT\n" in script
    assert script.endswith("cd sub && ls\n")
    assert "pwd -P" in script


def test_marker_is_stable_per_call_and_unique_per_call(ws: WorkspacePaths) -> None:
    sandbox = FakeSandbox(limits=fake_limits())
    a = shell.cwd_marker(context(ws, sandbox, call_id="c1"))
    same = shell.cwd_marker(context(ws, sandbox, call_id="c1"))
    other = shell.cwd_marker(context(ws, sandbox, call_id="c2"))
    assert a == same and a != other
    assert a.startswith("__vanilla_cwd_")


async def test_env_is_purified_to_the_allowlist(ws: WorkspacePaths) -> None:
    """No service-process variable reaches the container: provider keys live in the
    snapshot, and ``PATH`` comes from the image (§8.6)."""
    sandbox = FakeSandbox(limits=fake_limits())
    ctx = context(ws, sandbox)
    ok(ctx, sandbox, "env", stdout="")
    await run(ctx, command="env")
    assert last(sandbox).env == {"TERM": "dumb"}


# ---------------------------------------------------------------------------
# B. the answer
# ---------------------------------------------------------------------------


async def test_stderr_gets_its_own_section(ws: WorkspacePaths) -> None:
    sandbox = FakeSandbox(limits=fake_limits())
    ctx = context(ws, sandbox)
    marker = shell.cwd_marker(ctx)
    stub(
        ctx,
        sandbox,
        "make",
        ExecResult(2, f"built\n{marker}/work\n", "make: *** Error 1\nsecond line\n"),
    )
    result = await run(ctx, command="make")
    assert not result.ok
    lines = result.content.split("\n")
    assert lines[0] == "built"
    assert lines[1] == "[stderr]"
    assert "make: *** Error 1" in result.content
    assert "[exit 2]" in result.content
    assert result.metadata["exit_code"] == 2


async def test_a_quiet_success_says_so(ws: WorkspacePaths) -> None:
    sandbox = FakeSandbox(limits=fake_limits())
    ctx = context(ws, sandbox)
    ok(ctx, sandbox, "touch a", stdout="")
    result = await run(ctx, command="touch a")
    assert result.ok and result.content == "(no output)"


async def test_signal_death_is_named(ws: WorkspacePaths) -> None:
    sandbox = FakeSandbox(limits=fake_limits())
    ctx = context(ws, sandbox)
    marker = shell.cwd_marker(ctx)
    stub(ctx, sandbox, "crash", ExecResult(139, f"{marker}/work\n", ""))
    result = await run(ctx, command="crash")
    assert "exit 139 (killed by signal 11)" in result.content


async def test_command_not_found_points_at_the_image_manifest(
    ws: WorkspacePaths,
) -> None:
    """The most common confused-agent failure under ``network_mode: none``: the tool
    that is not installed cannot be installed, so the answer says what *is*."""
    sandbox = FakeSandbox(limits=fake_limits())
    ctx = context(ws, sandbox)
    stub(ctx, sandbox, "npm i", ExecResult(127, "", "bash: npm: command not found\n"))
    result = await run(ctx, command="npm i")
    assert not result.ok
    assert "command not found" in result.content
    assert "docs/sandbox.md" in result.content


async def test_output_is_bounded_and_says_what_it_cut(ws: WorkspacePaths) -> None:
    sandbox = FakeSandbox(limits=fake_limits())
    ctx = context(ws, sandbox, budget=2000)
    marker = shell.cwd_marker(ctx)
    stub(
        ctx,
        sandbox,
        "seq 1 5000",
        ExecResult(
            0, "\n".join(str(i) for i in range(5000)) + f"\n{marker}/work\n", ""
        ),
    )
    result = await run(ctx, command="seq 1 5000")
    assert result.ok
    assert "bytes of output omitted" in result.content
    assert len(result.content.encode()) <= 2000


# ---------------------------------------------------------------------------
# C. the working directory
# ---------------------------------------------------------------------------


async def test_cwd_persists_within_a_thread(ws: WorkspacePaths) -> None:
    sandbox = FakeSandbox(limits=fake_limits())
    first = context(ws, sandbox, call_id="c1")
    second = context(ws, sandbox, call_id="c2", run_id="r2")
    ok(first, sandbox, "cd sub", stdout="", cwd="sub")
    first_result = await run(first, command="cd sub")
    assert first_result.ok and "cwd is now ``sub``" in first_result.content
    assert last(sandbox).cwd is None  # the first call started at the root
    ok(second, sandbox, "ls", stdout="a.py\n", cwd="sub")
    result = await run(second, command="ls")
    assert result.ok
    assert last(sandbox).cwd == "sub"  # ... and the next one did not


async def test_explicit_cwd_beats_the_remembered_one(ws: WorkspacePaths) -> None:
    sandbox = FakeSandbox(limits=fake_limits())
    ctx = context(ws, sandbox)
    ok(ctx, sandbox, "cd sub", stdout="", cwd="sub")
    await run(ctx, command="cd sub")
    ok(ctx, sandbox, "pwd", stdout="/work\n", cwd="")
    result = await run(ctx, command="pwd", cwd=".")
    assert last(sandbox).cwd is None
    assert result.ok


async def test_threads_do_not_share_a_working_directory(ws: WorkspacePaths) -> None:
    sandbox = FakeSandbox(limits=fake_limits())
    a = context(ws, sandbox, thread_id="ta", call_id="c1")
    b = context(ws, sandbox, thread_id="tb", call_id="c2")
    ok(a, sandbox, "cd sub", stdout="", cwd="sub")
    await run(a, command="cd sub")
    ok(b, sandbox, "pwd", stdout="/work\n", cwd="")
    await run(b, command="pwd")
    assert last(sandbox).cwd is None  # tb never moved


async def test_users_do_not_share_a_working_directory(ws: WorkspacePaths) -> None:
    """Keyed by principal, not by workspace object: a second user must not inherit
    the first user's directory even if both contexts were assembled for the same
    workspace by mistake."""
    sandbox = FakeSandbox(limits=fake_limits())
    mine = context(ws, sandbox, user_id=USER, call_id="c1")
    ok(mine, sandbox, "cd sub", stdout="", cwd="sub")
    await run(mine, command="cd sub")
    theirs = context(ws, sandbox, user_id=OTHER, call_id="c2")
    ok(theirs, sandbox, "pwd", stdout="/work\n", cwd="")
    await run(theirs, command="pwd")
    assert last(sandbox).cwd is None


def test_sessions_are_lru_bounded() -> None:
    """Open registration means a state dict keyed by (user, thread) is a memory leak
    with a login endpoint attached; eviction costs a redo, not correctness."""
    store = shell.ShellSessions(max_entries=3)
    for index in range(5):
        store.remember((f"u{index}", "t"), "src")
    assert len(store) == 3
    assert store.cwd(("u0", "t")) == ""  # evicted
    assert store.cwd(("u4", "t")) == "src"


def test_forget_and_clear_are_available() -> None:
    store = shell.ShellSessions()
    store.remember((USER, "t1"), "src")
    assert store.forget((USER, "t1")) is True
    assert store.forget((USER, "t1")) is False
    store.remember((USER, "t1"), "src")
    store.clear()
    assert store.cwd((USER, "t1")) == ""


async def test_a_shell_that_leaves_the_workspace_is_brought_back(
    ws: WorkspacePaths,
) -> None:
    """``cd /tmp`` is legal inside the container and meaningless to the file tools,
    so the state resets rather than storing a path the next exec would refuse."""
    sandbox = FakeSandbox(limits=fake_limits())
    ctx = context(ws, sandbox)
    marker = shell.cwd_marker(ctx)
    stub(ctx, sandbox, "cd /tmp", ExecResult(0, f"{marker}/tmp\n", ""))
    result = await run(ctx, command="cd /tmp")
    assert result.ok
    assert "outside the workspace" in result.content
    assert SESSIONS.cwd((USER, "t1")) == ""


async def test_no_trailer_keeps_the_remembered_directory(
    ws: WorkspacePaths,
) -> None:
    """A parse error means bash never ran a line, so the old cwd is the truth."""
    sandbox = FakeSandbox(limits=fake_limits())
    first = context(ws, sandbox, call_id="c1")
    ok(first, sandbox, "cd sub", stdout="", cwd="sub")
    await run(first, command="cd sub")
    second = context(ws, sandbox, call_id="c2")
    stub(second, sandbox, "if", ExecResult(2, "", "bash: -c: syntax error\n"))
    result = await run(second, command="if")
    assert not result.ok
    assert last(sandbox).cwd == "sub"


async def test_a_command_cannot_forge_the_trailer(ws: WorkspacePaths) -> None:
    """The marker is derived from the run and call ids, which never reach the model,
    so echoing a plausible one changes nothing — it stays in the output as the text
    it is."""
    sandbox = FakeSandbox(limits=fake_limits())
    ctx = context(ws, sandbox)
    forged = "__vanilla_cwd_000000000000__/etc"
    marker = shell.cwd_marker(ctx)
    stub(ctx, sandbox, "echo x", ExecResult(0, f"x\n{forged}\n{marker}/work/sub\n", ""))
    result = await run(ctx, command="echo x")
    assert forged in result.content
    assert SESSIONS.cwd((USER, "t1")) == "sub"


@pytest.mark.parametrize("bad", ["/etc", "../../etc", "nope"])
async def test_an_unusable_cwd_never_starts_a_command(
    ws: WorkspacePaths, bad: str
) -> None:
    sandbox = FakeSandbox(limits=fake_limits())
    ctx = context(ws, sandbox)
    result = await run(ctx, command="ls", cwd=bad)
    assert not result.ok
    assert sandbox.calls == []
    if bad == "nope":
        assert "no directory" in result.content
    else:
        assert "outside the workspace" in result.content or "not a usable working" in (
            result.content
        )


# ---------------------------------------------------------------------------
# D. timeouts
# ---------------------------------------------------------------------------


async def test_the_container_side_kill_wins_the_race(ws: WorkspacePaths) -> None:
    sandbox = FakeSandbox(limits=fake_limits())
    ctx = context(ws, sandbox, timeout_s=60.0)
    ok(ctx, sandbox, "sleep 1", stdout="")
    await run(ctx, command="sleep 1")
    assert last(sandbox).timeout_s == pytest.approx(60.0 - INNER_TIMEOUT_MARGIN_S)


async def test_the_hard_timeout_ceiling_applies(ws: WorkspacePaths) -> None:
    sandbox = FakeSandbox(limits=fake_limits())
    ctx = context(ws, sandbox, snapshot=snapshot_for(hard_timeout_s=10.0))
    ok(ctx, sandbox, "sleep 1", stdout="")
    await run(ctx, command="sleep 1", timeout=999)
    assert last(sandbox).timeout_s == pytest.approx(10.0 - INNER_TIMEOUT_MARGIN_S)


async def test_the_dispatcher_budget_can_be_the_smallest(ws: WorkspacePaths) -> None:
    sandbox = FakeSandbox(limits=fake_limits())
    ctx = context(
        ws, sandbox, timeout_s=3.0, snapshot=snapshot_for(hard_timeout_s=300.0)
    )
    ok(ctx, sandbox, "sleep 1", stdout="")
    await run(ctx, command="sleep 1", timeout=120)
    assert last(sandbox).timeout_s == pytest.approx(3.0 - INNER_TIMEOUT_MARGIN_S)


async def test_a_timed_out_command_is_described_by_its_budget(
    ws: WorkspacePaths,
) -> None:
    sandbox = FakeSandbox(limits=fake_limits())
    ctx = context(ws, sandbox, snapshot=snapshot_for(hard_timeout_s=20.0))
    marker = shell.cwd_marker(ctx)

    async def wedge(_call: Any) -> ExecResult:
        await asyncio.sleep(5)
        return ExecResult(0, marker, "")

    stub(ctx, sandbox, "long", wedge)
    result = await run(ctx, command="long", timeout=2)
    assert not result.ok
    assert "killed after" in result.content
    assert result.metadata["exit_code"] == 124


# ---------------------------------------------------------------------------
# E. network failures (T6.6's own acceptance gate)
# ---------------------------------------------------------------------------

_URLLIB = (
    "Traceback (most recent call last):\n"
    '  File "<string>", line 1, in <module>\n'
    '  File "/usr/local/lib/python3.13/urllib/request.py", line 1334, in do_open\n'
    "    raise URLError(err)\n"
    "urllib.error.URLError: <urlopen error [Errno -3] Temporary failure in name resolution>\n"
)


@pytest.mark.parametrize(
    ("mode", "needle"),
    [
        (NetworkMode.NONE, "expected behavior"),
        (NetworkMode.INTERNAL, "internal-only"),
        (NetworkMode.PER_USER_BRIDGE, "the failure is real"),
    ],
)
async def test_a_network_failure_is_translated_per_mode(
    ws: WorkspacePaths, mode: NetworkMode, needle: str
) -> None:
    """The plan's case: ``python3 -c "urllib.request.urlopen(...)"`` must answer with
    what to do, and must not answer with a stack trace."""
    sandbox = FakeSandbox(limits=fake_limits())
    ctx = context(ws, sandbox, snapshot=snapshot_for(network_mode=mode))
    command = (
        'python3 -c "import urllib.request; '
        "urllib.request.urlopen('https://example.com')\""
    )
    marker = shell.cwd_marker(ctx)
    stub(ctx, sandbox, command, ExecResult(1, f"{marker}/work\n", _URLLIB))
    result = await run(ctx, command=command)
    assert not result.ok
    assert needle in result.content
    assert "Traceback (most recent call last)" not in result.content
    assert "Temporary failure in name resolution" in result.content
    if mode is NetworkMode.NONE:
        assert "network_mode: none" in result.content
        assert "SIGHUP" in result.content


async def test_an_unreachable_network_is_named_as_such(ws: WorkspacePaths) -> None:
    sandbox = FakeSandbox(limits=fake_limits())
    ctx = context(ws, sandbox)
    marker = shell.cwd_marker(ctx)
    stub(
        ctx,
        sandbox,
        "connect",
        ExecResult(
            1, f"{marker}/work\n", "OSError: [Errno 101] Network is unreachable\n"
        ),
    )
    result = await run(ctx, command="connect")
    assert "no route to the network" in result.content


async def test_a_non_network_failure_keeps_its_traceback(ws: WorkspacePaths) -> None:
    """Folding is for the case where the stack trace is noise. A real bug in the
    agent's own script is evidence, and silently editing it would hide it."""
    sandbox = FakeSandbox(limits=fake_limits())
    ctx = context(ws, sandbox)
    marker = shell.cwd_marker(ctx)
    body = (
        'Traceback (most recent call last):\n  File "x.py", line 2\nZeroDivisionError\n'
    )
    stub(ctx, sandbox, "python3 x.py", ExecResult(1, f"{marker}/work\n", body))
    result = await run(ctx, command="python3 x.py")
    assert "Traceback (most recent call last)" in result.content
    assert "network" not in result.content


# ---------------------------------------------------------------------------
# F. refusals and the spec
# ---------------------------------------------------------------------------


async def test_without_a_sandbox_bash_refuses(ws: WorkspacePaths) -> None:
    ctx = context(ws, None)
    result = await run(ctx, command="echo hi")
    assert not result.ok and "no sandbox wired" in result.content


async def test_a_seam_refusal_is_not_reported_as_a_failed_command(
    ws: WorkspacePaths,
) -> None:
    class Gone(FakeSandbox):
        async def exec(self, ws: Any, **kw: Any) -> ExecResult:
            raise SandboxError("container was not ensured")

    ctx = context(ws, Gone(limits=fake_limits()))
    result = await run(ctx, command="echo hi")
    assert not result.ok and "the sandbox refused" in result.content


def test_spec_declares_the_shell_honestly() -> None:
    assert SPEC.kind is ToolKind.EXEC
    assert SPEC.destructive and not SPEC.read_only
    assert not SPEC.concurrency_safe  # one command at a time (T6.2's segments)
    assert SPEC.timeout_s is None
    assert SPEC.target_for({"command": " git status "}) == "git status"
    assert SPEC.target_for({}) is None
    schema = SPEC.input_schema
    assert schema["required"] == ["command"]
    assert "cwd" in schema["properties"] and "timeout" in schema["properties"]
    assert 0 < len(SPEC.description) < 2000
