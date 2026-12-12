"""Unit tests for ``app.tools.builtin._exec`` — the shared in-container face (T6.6).

The three sandbox tools read the same seam, and this module is where that seam is
decided: reaching a sandbox that may not be imported, proving a path is inside the
workspace before a container sees it, turning a seam refusal into a sentence, bounding
output, and — the part plan T6.6 names as its own acceptance gate — explaining a
network failure differently per ``network_mode``.

Pure functions get pure cases; the few that touch the seam use
:class:`app.sandbox.fake.FakeSandbox`, whose whole purpose (T6.3) is to record argv,
cwd, env and timeout so a test can assert on them.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from tool_helpers import make_snapshot, sandbox_context, tools_config

from app.config.schema import NetworkMode
from app.sandbox.base import ExecResult, SandboxError
from app.sandbox.fake import FakeSandbox, fake_limits
from app.tools.base import ToolContractError
from app.tools.builtin import _exec
from app.tools.builtin._exec import (
    INNER_TIMEOUT_MARGIN_S,
    MIN_INNER_TIMEOUT_S,
    SandboxFault,
    bounded,
    classify_network,
    fold_traceback,
    inner_timeout,
    inside_path,
    network_note,
    sandbox_of,
    shell_exit_note,
    strip_dot_prefix,
)
from app.workspace.paths import InvalidPathError, PathEscapeError, WorkspacePaths

USER = "019b76da-a800-7769-a83c-2065d5230043"


@pytest.fixture
def ws(tmp_path: Path) -> WorkspacePaths:
    data = tmp_path / "data"
    data.mkdir()
    return WorkspacePaths.for_user(data, USER)


def fake(**kw: Any) -> FakeSandbox:
    return FakeSandbox(limits=fake_limits(**kw))


# ---------------------------------------------------------------------------
# reaching the sandbox
# ---------------------------------------------------------------------------


def test_missing_sandbox_is_a_refusal_not_a_crash(ws: WorkspacePaths) -> None:
    ctx = sandbox_context(ws, None)
    with pytest.raises(SandboxFault) as exc:
        sandbox_of(ctx)
    assert "no sandbox wired" in str(exc.value)
    assert str(ws.root) not in str(exc.value)


def test_wrong_object_is_a_contract_error(ws: WorkspacePaths) -> None:
    """Something that is not a sandbox is a wiring bug: the dispatcher must see a
    raised contract, not a plausible tool result."""
    ctx = sandbox_context(ws, object())
    with pytest.raises(ToolContractError):
        sandbox_of(ctx)


async def test_run_ensures_before_exec_and_passes_the_knobs(ws: WorkspacePaths) -> None:
    sandbox = fake()
    sandbox.stub(["true"], ExecResult(0, "", ""))
    ctx = sandbox_context(ws, sandbox)
    result = await _exec.run(
        ctx, ["true"], cwd="sub", env={"TERM": "dumb"}, timeout_s=5.0
    )
    assert result.exit_code == 0
    assert sandbox.ensure_count[USER] == 1
    call = sandbox.calls[-1]
    assert (call.argv, call.cwd, call.env, call.timeout_s) == (
        ("true",),
        "sub",
        {"TERM": "dumb"},
        5.0,
    )


async def test_run_ensures_on_every_call(ws: WorkspacePaths) -> None:
    """Reuse is cheap (an in-memory table hit in DockerSandbox) and ``ensure`` is
    where the capacity gate lives, so a call that skipped it would dodge a guardrail
    the seam promises."""
    sandbox = fake()
    sandbox.stub(["true"], ExecResult(0, "", ""))
    ctx = sandbox_context(ws, sandbox)
    await _exec.run(ctx, ["true"])
    await _exec.run(ctx, ["true"])
    assert sandbox.ensure_count[USER] == 2
    assert sandbox.live_users() == (USER,)


async def test_capacity_refusal_is_readable(ws: WorkspacePaths) -> None:
    class Full(FakeSandbox):
        async def ensure(self, ws: WorkspacePaths) -> Any:
            from app.sandbox.base import SandboxCapacityError

            raise SandboxCapacityError("at capacity")

    ctx = sandbox_context(ws, Full(limits=fake_limits(max_live_containers=0)))
    with pytest.raises(SandboxFault) as exc:
        await _exec.run(ctx, ["true"])
    assert "at capacity" in str(exc.value)
    assert "max_live_containers" in str(exc.value)


async def test_daemon_refusal_names_infrastructure_not_the_command(
    ws: WorkspacePaths,
) -> None:
    class Broken(FakeSandbox):
        async def ensure(self, ws: WorkspacePaths) -> Any:
            from app.sandbox.base import SandboxDaemonError

            raise SandboxDaemonError(
                "docker run failed for workspace (exit 125): Error response from daemon"
            )

    ctx = sandbox_context(ws, Broken(limits=fake_limits()))
    with pytest.raises(SandboxFault) as exc:
        await _exec.run(ctx, ["true"])
    assert "infrastructure failure" in str(exc.value)
    assert "Nothing was executed" in str(exc.value)


async def test_generic_seam_error_keeps_one_line(ws: WorkspacePaths) -> None:
    class Refusing(FakeSandbox):
        async def exec(self, ws: WorkspacePaths, **kw: Any) -> ExecResult:
            raise SandboxError(
                "exec cwd must stay inside /work: /etc\nsecond line nobody needs"
            )

    sandbox = Refusing(limits=fake_limits())
    ctx = sandbox_context(ws, sandbox)
    with pytest.raises(SandboxFault) as exc:
        await _exec.run(ctx, ["true"], cwd="/etc")
    text = str(exc.value)
    assert "second line" not in text
    assert "exec cwd must stay inside" in text


async def test_missing_docker_binary_is_reported_as_such(ws: WorkspacePaths) -> None:
    import errno as _errno

    class NoCli(FakeSandbox):
        async def ensure(self, ws: WorkspacePaths) -> Any:
            raise OSError(_errno.ENOENT, "docker not found")

    ctx = sandbox_context(ws, NoCli(limits=fake_limits()))
    with pytest.raises(SandboxFault) as exc:
        await _exec.run(ctx, ["true"])
    assert "docker CLI" in str(exc.value)


def test_seam_refusal_truncates_a_long_message() -> None:
    class Long(Exception):
        pass

    text = _exec._seam_refusal(Long("x" * 900))
    assert len(text) < 300


# ---------------------------------------------------------------------------
# paths
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        (None, ""),
        ("", ""),
        (".", ""),
        ("./", ""),
        ("src", "src"),
        ("src/", "src"),
        ("./src", "src"),
        ("src/./deep", "src/deep"),
        ("src/deep/../other", "src/other"),
    ],
)
def test_inside_path_normalizes_without_losing_containment(
    ws: WorkspacePaths, given: str | None, expected: str
) -> None:
    """Every accepted spelling collapses to the one the container needs, and a
    ``..`` that stays inside survives as its target — the same policy T3.5 chose, so
    ``bash``/``glob`` cannot disagree with ``read_file`` about what a path means."""
    (ws.root / "src").mkdir()
    assert inside_path(ws, given) == expected


def test_inside_path_refuses_the_two_ways_out(ws: WorkspacePaths) -> None:
    with pytest.raises(InvalidPathError):
        inside_path(ws, "/etc/passwd")
    with pytest.raises(PathEscapeError):
        inside_path(ws, "../../etc/passwd")


def test_inside_path_allows_the_root_but_not_beyond(ws: WorkspacePaths) -> None:
    assert inside_path(ws, "src/..") == ""


# ---------------------------------------------------------------------------
# output normalization
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "expected"),
    [("./a.py", "a.py"), ("src/a.py:1:x", "src/a.py:1:x"), ("a.py", "a.py")],
)
def test_strip_dot_prefix_only_touches_the_prefix(line: str, expected: str) -> None:
    assert strip_dot_prefix(line) == expected


# ---------------------------------------------------------------------------
# bounding
# ---------------------------------------------------------------------------


def test_bounded_cuts_lines_then_bytes() -> None:
    text = "\n".join(f"line {i}" for i in range(50)) + "\n"
    kept, notes = bounded(text, max_lines=10, budget=65536)
    assert kept.split("\n")[-1] == "line 9"
    assert notes == ["40 more lines not shown"]
    assert not kept.endswith("\n")


def test_bounded_keeps_the_note_room_by_losing_bytes() -> None:
    """The reserve is what keeps the explanation attached to the cut: without it the
    dispatcher would truncate the note itself and the model would see a clean-looking
    tail that is actually missing 3 MB."""
    text = "x" * 4000
    kept, notes = bounded(text, budget=2000)
    assert len(kept.encode()) <= 2000 - _exec.NOTE_RESERVE_BYTES
    assert any("bytes of output omitted" in note for note in notes)


def test_bounded_on_empty_input() -> None:
    assert bounded("", budget=1000) == ("", [])
    assert bounded("\n\n", budget=1000) == ("", [])


def test_bounded_below_four_reserves_spends_the_whole_cap() -> None:
    """A tiny budget must still return content: reserving a quarter of 300 bytes
    from it would leave nothing but a note."""
    kept, notes = bounded("a" * 400, budget=300)
    assert len(kept) == 300
    assert notes and "omitted" in notes[0]


# ---------------------------------------------------------------------------
# exit codes and timeouts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "timed_out", "expected"),
    [
        (0, False, ""),
        (1, False, "exit 1"),
        (124, False, "exit 124"),
        (139, False, "exit 139 (killed by signal 11)"),
        (124, True, "killed after 7s by the sandbox timeout"),
        (1, True, "killed after 7s by the sandbox timeout"),
    ],
)
def test_exit_notes(code: int, timed_out: bool, expected: str) -> None:
    assert shell_exit_note(code, timed_out, 7.0) == expected


def test_exit_note_without_a_known_timeout_says_only_that() -> None:
    assert shell_exit_note(1, True, None) == "killed by the sandbox timeout"


def test_command_not_found_points_at_the_image_manifest() -> None:
    note = shell_exit_note(127, False, None)
    assert "prebakes" in note and "docs/sandbox.md" in note


def test_inner_timeout_stays_inside_the_outer_budget() -> None:
    """The container-side kill must win the race with the dispatcher's cancellation:
    cancelling the docker client leaves the in-container process running (it would
    accumulate up to ``--pids-limit`` and poison later calls)."""
    assert inner_timeout(60.0, 300.0) == pytest.approx(60.0 - INNER_TIMEOUT_MARGIN_S)
    assert inner_timeout(600.0, 120.0) == pytest.approx(120.0 - INNER_TIMEOUT_MARGIN_S)
    assert inner_timeout(0.4, None) == MIN_INNER_TIMEOUT_S


# ---------------------------------------------------------------------------
# network failures: one symptom, three meanings (§13-D8)
# ---------------------------------------------------------------------------

_SAMPLES = {
    "dns": "urllib.error.URLError: <urlopen error [Errno -3] Temporary failure in name resolution>",
    "unreachable": "OSError: [Errno 101] Network is unreachable",
    "host": "connect: No route to host",
    "connect_timeout": "OSError: [Errno 110] Connection timed out",
}


@pytest.mark.parametrize(("kind", "text"), sorted(_SAMPLES.items()))
def test_classify_network_names_the_kind(kind: str, text: str) -> None:
    failure = classify_network(text)
    assert failure is not None and failure.kind == kind
    assert failure.evidence in text


@pytest.mark.parametrize(
    "text",
    [
        "",
        "nothing wrong here",
        "Traceback (most recent call last):\nZeroDivisionError",
        "no such file",
    ],
)
def test_classify_network_stays_quiet_when_it_should(text: str) -> None:
    assert classify_network(text) is None


def test_dns_wording_wins_over_a_generic_timeout() -> None:
    """Both fingerprints present means DNS was the failure; the generic line is what
    the program said afterwards, not the cause."""
    failure = classify_network(
        "Could not resolve host: example.com\nConnection timed out"
    )
    assert failure is not None and failure.kind == "dns"


def test_note_for_none_says_this_is_the_configuration() -> None:
    note = network_note(
        NetworkMode.NONE, _exec.NetworkFailure(kind="dns", evidence="x")
    )
    assert "expected behavior" in note
    assert "network_mode: none" in note
    assert "SIGHUP" in note
    assert "config/settings.yaml" in note
    assert "cannot be done from inside a tool call" in note


def test_note_for_internal_names_the_boundary() -> None:
    note = network_note(
        NetworkMode.INTERNAL, _exec.NetworkFailure(kind="unreachable", evidence="")
    )
    assert "internal-only" in note and "per_user_bridge" in note
    assert "expected behavior" not in note


def test_note_for_bridge_says_the_failure_is_real() -> None:
    note = network_note(
        NetworkMode.PER_USER_BRIDGE,
        _exec.NetworkFailure(kind="host", evidence="connect: No route to host"),
    )
    assert "the failure is real" in note
    assert "getent hosts" in note
    assert "No route to host" in note


# ---------------------------------------------------------------------------
# traceback folding
# ---------------------------------------------------------------------------


def test_fold_traceback_keeps_the_head_and_the_last_line() -> None:
    text = (
        "before\n"
        "Traceback (most recent call last):\n"
        '  File "<string>", line 1, in <module>\n'
        '  File "/usr/lib/python3/urllib.py", line 1\n'
        "urllib.error.URLError: <urlopen error [Errno -3] Temporary failure>\n"
    )
    folded, frames = fold_traceback(text)
    assert folded.startswith("before")
    assert 'File "' not in folded
    assert "Traceback (most recent call last)" not in folded
    assert "Temporary failure" in folded
    assert frames == 2


def test_fold_traceback_is_a_no_op_without_one() -> None:
    text = "curl: (6) Could not resolve host: example.com\n"
    assert fold_traceback(text) == (text, 0)


def test_fold_handles_a_chained_traceblock_end_to_end() -> None:
    """The shape ``urllib`` actually produces — two blocks joined by python's own
    separator. Folding only the tail left the head's frames in the transcript, which
    is exactly what the first docker run of this path caught."""
    text = (
        "Traceback (most recent call last):\n"
        '  File "/usr/local/lib/python3.13/urllib/request.py", line 1331, in do_open\n'
        "    h.request(...)<\n"
        "socket.gaierror: [Errno -3] Temporary failure in name resolution\n"
        "\n"
        "During handling of the above exception, another exception occurred:\n"
        "\n"
        "Traceback (most recent call last):\n"
        '  File "<string>", line 1, in <module>\n'
        "urllib.error.URLError: <urlopen error [Errno -3] ...>\n"
    )
    folded, frames = fold_traceback(text)
    assert "Traceback (most recent call last)" not in folded
    assert 'File "' not in folded
    assert folded.count("traceback folded") == 2
    assert "socket.gaierror" in folded and "urllib.error.URLError" in folded
    assert frames == 3  # every indented line dropped, across both blocks


# ---------------------------------------------------------------------------
# the whole package's roster (checked here because this module is the union)
# ---------------------------------------------------------------------------


def test_roster_has_no_duplicate_names_and_matches_the_catalog() -> None:
    from app.config.schema import BUILTIN_TOOL_NAMES
    from app.tools.builtin import (
        ASK_TOOL_SPECS,
        BUILTIN_TOOL_SPECS,
        FS_TOOL_SPECS,
        NET_TOOL_SPECS,
        PLAN_TOOL_SPECS,
        SEARCH_TOOL_SPECS,
        SHELL_TOOL_SPECS,
        SKILL_TOOL_SPECS,
        TASK_TOOL_SPECS,
    )

    names = [spec.name for spec in BUILTIN_TOOL_SPECS]
    # Fifteen, after T10.2's ``task`` (T9.3 added ``skill_load``). The count is the assertion
    # that matters, not the number: a new builtin has to be *stated* here, which is the same "a
    # tool that joins the code must join the matrix" discipline ``test_permissions_modes``
    # enforces from the other side (and the reason ``_EXPECTED`` gains cells for both names in
    # the same change).
    assert len(names) == len(set(names)) == 15
    assert set(names) <= BUILTIN_TOOL_NAMES
    assert BUILTIN_TOOL_SPECS == (
        *FS_TOOL_SPECS,
        *SEARCH_TOOL_SPECS,
        *SHELL_TOOL_SPECS,
        *NET_TOOL_SPECS,
        *ASK_TOOL_SPECS,
        *PLAN_TOOL_SPECS,
        *SKILL_TOOL_SPECS,
        *TASK_TOOL_SPECS,
    )


def test_only_the_waiting_tools_declare_themselves_self_bounded() -> None:
    """``self_bounded`` removes the dispatcher's execution timeout from a call (T8.3), so
    the set of tools carrying it is a security-relevant list, not a tuning knob: each one
    must carry its own deadline (an interrupt row's ``timeout_at``, or — since T10.2 — a
    subagent's budget clamped by its parent's remaining wall clock) or the run has an
    unbounded handler.

    Pinned by name rather than by inference because the honest question is *"who else decided
    this"* — a future tool that grows the flag to dodge a slow-call budget would otherwise
    arrive quietly, as a spec field nobody reviewed.
    """
    from app.tools.builtin import BUILTIN_TOOL_SPECS

    bounded = {spec.name for spec in BUILTIN_TOOL_SPECS if spec.self_bounded}
    assert bounded == {"ask_user", "exit_plan_mode", "task"}, bounded
    # ``enter_plan_mode`` is deliberately NOT in the set: it waits for nobody (T8.4 makes the
    # narrowing direction free), so it has no interrupt row to be bounded by and the
    # dispatcher's ordinary execution timeout still applies to it. Adding the flag there would
    # give a microsecond handler an unbounded run.
    for spec in BUILTIN_TOOL_SPECS:
        if spec.self_bounded:
            assert not spec.destructive, spec.name
            # The two HITL waits must never be concurrency-safe: two live questions for one
            # run would be one badge for two dialogs. ``task`` is the deliberate exception —
            # its deadline comes from a *row it created* rather than from a person, and
            # fanning out delegations is the feature (``app/agent/spawn.py``'s child cap is
            # what bounds it, not the scheduler).
            if spec.name != "task":
                assert not spec.concurrency_safe, spec.name


def test_capabilities_lists_exactly_the_implemented_builtins() -> None:
    """T6.8 deleted ``/capabilities``' tool table, so the row set is now derived from
    the specs: every builtin with a handler appears, and a name declared in
    ``tools.yaml`` but not implemented anywhere (``todo_write``, with M8's later items —
    ``task`` joined the implemented half with T10.2) does not. The old table showed all sixteen and promised six that could never
    run; ``ask_user`` left that list in T8.3."""
    from app.api.capabilities import implemented_tools
    from app.tools.builtin import BUILTIN_TOOL_SPECS

    rows = implemented_tools()
    assert set(rows) == {s.name for s in BUILTIN_TOOL_SPECS if s.handler is not None}
    assert rows["bash"].read_only is False  # ADR-009: exec asks first
    assert rows["glob"].read_only is True


async def test_registry_with_the_shipped_config_offers_the_read_and_exec_tools() -> (
    None
):
    """Every implemented tool is in the catalog, so what a run may call is decided by
    ``tools.yaml`` alone: the four write tools stay off (T1.5), everything else is
    on — including ``bash`` and the host-side ``http_fetch``, which is exactly why
    M7's approval path is load-bearing rather than decorative, and T8.3's ``ask_user``,
    which is on because the HITL channel that answers it is wired by ``app.main``."""
    from app.tools.builtin import BUILTIN_TOOL_SPECS
    from app.tools.registry import ToolRegistry

    snapshot = make_snapshot(
        tools=tools_config(
            {
                "tools": {
                    name: {"enabled": False}
                    for name in ("write_file", "edit_file", "delete_file", "move_file")
                }
            }
        )
    )
    registry = ToolRegistry.build(snapshot, list(BUILTIN_TOOL_SPECS))
    assert registry.names == (
        "ask_user",
        "bash",
        "enter_plan_mode",
        "exit_plan_mode",
        "glob",
        "grep",
        "http_fetch",
        "list_dir",
        "read_file",
        "skill_load",
        "task",
    )
    assert registry.unimplemented == ()
    # ``task`` joins the list with T10.2 — enabled in the shipped config and implemented, so it
    # appears here rather than in the "enabled but nobody implements it" branch below.
    # Zero findings, because since T6.8 the not-yet-implemented names default to
    # *disabled* in the schema (``app.config.schema._unimplemented_entry``): the shipped
    # config asks for these tools, gets them, and there is nothing to warn about — including
    # no ``ask_user``/``exit_plan_mode`` timeout warning, since nothing sets a ``timeout_s``
    # the tools would ignore (``ToolRegistry._limits`` reports that mismatch deliberately).
    # The
    # aggregate "enabled but nobody implements it" finding is still reachable — an
    # operator can switch one on early — and the next case drives it deliberately.
    assert registry.issues == ()


def test_enabling_an_unimplemented_tool_is_reported_not_dropped() -> None:
    """The registry's other half of the same rule (T6.1's finding, T6.8's config-check).

    An ``enabled: true`` for a name with no handler must produce a finding rather than a
    tool that quietly never appears: the operator's mental model is "I turned this on",
    and the only wrong answer is silence. It also must not name any of the tools that
    *are* implemented, which is what makes the finding actionable instead of noise.
    """
    snapshot = make_snapshot(
        tools=tools_config(
            {
                "tools": {
                    **{
                        name: {"enabled": False}
                        for name in (
                            "write_file",
                            "edit_file",
                            "delete_file",
                            "move_file",
                        )
                    },
                    # The one name still without a handler (M8's later item); `task` left this
                    # set with T10.2, which is the same rule exercised from the other side.
                    "todo_write": {"enabled": True},
                }
            }
        )
    )
    from app.tools.builtin import BUILTIN_TOOL_SPECS
    from app.tools.registry import ToolRegistry

    registry = ToolRegistry.build(snapshot, list(BUILTIN_TOOL_SPECS))
    assert len(registry.issues) == 1, registry.issues
    message = registry.issues[0].message
    assert "no implementation registered" in message
    assert "todo_write" in message
    for name in (spec.name for spec in BUILTIN_TOOL_SPECS):
        assert name not in message, name


def test_a_truncated_traceback_still_folds() -> None:
    """A block cut off by the output cap (frames, then nothing) is the case where
    there is no exception line to keep: the fold must say so rather than print the
    frames it was supposed to remove."""
    folded, frames = fold_traceback(
        'Traceback (most recent call last):\n  File "x.py", line 1\n\n'
    )
    assert folded == "…[traceback folded]"
    assert frames == 1
