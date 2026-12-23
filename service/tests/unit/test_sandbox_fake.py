"""T6.3: FakeSandbox behaves like the seam contract says it must.

These cases are the executable definition of what T6.4's DockerSandbox
must reproduce (the docker-marked suite re-checks the observable subset):
idempotent ensure, exec-before-ensure refusal, recorded argv/cwd/env/
timeout, killed-and-reported timeouts, the capacity gate, and the loud
no-stub default.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app.config.schema import NetworkMode
from app.sandbox.base import ExecResult, SandboxError, SandboxInfo, SandboxState
from app.sandbox.fake import FakeSandbox, fake_limits
from app.workspace.paths import WorkspacePaths


def ws(user: str, tmp_path: Path) -> WorkspacePaths:
    root = tmp_path / "workspaces" / user
    root.mkdir(parents=True, exist_ok=True)
    return WorkspacePaths(user_id=user, root=root)


@pytest.fixture()
def sandbox() -> FakeSandbox:
    return FakeSandbox(limits=fake_limits())


class TestLifecycle:
    async def test_ensure_is_idempotent_and_reports_reuse(
        self, sandbox: FakeSandbox, tmp_path: Path
    ) -> None:
        first = await sandbox.ensure(ws("ada", tmp_path))
        second = await sandbox.ensure(ws("ada", tmp_path))
        assert isinstance(first, SandboxInfo)
        assert first.created is True
        assert second.created is False
        assert first.container_ref == second.container_ref
        assert sandbox.ensure_count["ada"] == 2

    async def test_info_carries_the_consumed_limits(
        self, sandbox: FakeSandbox, tmp_path: Path
    ) -> None:
        info = await sandbox.ensure(ws("ada", tmp_path))
        assert info.image == sandbox.limits.image
        assert info.network_mode is NetworkMode.NONE
        assert info.workspace_user == "ada"

    async def test_exec_before_ensure_is_refused(
        self, sandbox: FakeSandbox, tmp_path: Path
    ) -> None:
        # exec is not a lazy ensure: the caller must have passed the
        # capacity gate deliberately (the same rule T6.4 enforces).
        with pytest.raises(SandboxError, match="not ensured"):
            await sandbox.exec(ws("ada", tmp_path), argv=["echo", "hi"])

    async def test_release_then_exec_refused_again(
        self, sandbox: FakeSandbox, tmp_path: Path
    ) -> None:
        workspace = ws("ada", tmp_path)
        await sandbox.ensure(workspace)
        await sandbox.release(workspace)
        assert sandbox.live_users() == ()
        assert sandbox.released_users() == ("ada",)
        with pytest.raises(SandboxError, match="not ensured"):
            await sandbox.exec(workspace, argv=["echo", "hi"])

    async def test_capacity_gate_blocks_growth_not_reuse(self, tmp_path: Path) -> None:
        sandbox = FakeSandbox(limits=fake_limits(max_live_containers=2))
        await sandbox.ensure(ws("ada", tmp_path))
        await sandbox.ensure(ws("bob", tmp_path))
        # Existing workspace still fine at capacity...
        info = await sandbox.ensure(ws("ada", tmp_path))
        assert info.created is False
        # ...a third live workspace is the §8.10b 429 path.
        with pytest.raises(SandboxError, match="capacity reached"):
            await sandbox.ensure(ws("cara", tmp_path))
        await sandbox.release(ws("bob", tmp_path))
        cara = await sandbox.ensure(ws("cara", tmp_path))
        assert cara.created is True


class TestStateAndStop:
    """T17.1: the ``state``/``stop`` half of the seam contract.

    The load-bearing distinction these cases pin is ``release`` vs
    ``stop``: one is a session leaving (container lives on — ADR-005),
    the other is the container dying. A status surface that conflates
    them tells the user their sandbox vanished when it only detached.
    """

    async def test_state_absent_before_any_ensure(
        self, sandbox: FakeSandbox, tmp_path: Path
    ) -> None:
        state = await sandbox.state(ws("ada", tmp_path))
        assert isinstance(state, SandboxState)
        assert state.state == "absent"
        assert state.container_ref is None

    async def test_state_running_after_ensure_carries_the_ref(
        self, sandbox: FakeSandbox, tmp_path: Path
    ) -> None:
        workspace = ws("ada", tmp_path)
        info = await sandbox.ensure(workspace)
        state = await sandbox.state(workspace)
        assert state.state == "running"
        assert state.container_ref == info.container_ref

    async def test_release_is_detach_not_death(
        self, sandbox: FakeSandbox, tmp_path: Path
    ) -> None:
        workspace = ws("ada", tmp_path)
        await sandbox.ensure(workspace)
        await sandbox.release(workspace)
        assert sandbox.live_users() == ()
        assert (await sandbox.state(workspace)).state == "running"

    async def test_state_is_read_only(
        self, sandbox: FakeSandbox, tmp_path: Path
    ) -> None:
        workspace = ws("ada", tmp_path)
        await sandbox.state(workspace)
        assert sandbox.ensure_count.get("ada") is None
        assert (await sandbox.state(workspace)).state == "absent"

    async def test_stop_removes_and_is_idempotent(
        self, sandbox: FakeSandbox, tmp_path: Path
    ) -> None:
        workspace = ws("ada", tmp_path)
        await sandbox.ensure(workspace)
        await sandbox.stop(workspace)
        assert (await sandbox.state(workspace)).state == "absent"
        assert sandbox.live_users() == ()
        assert sandbox.stopped_users() == ("ada",)
        # A second stop sees no container: no-op, not a second removal.
        await sandbox.stop(workspace)
        assert sandbox.stopped_users() == ("ada",)

    async def test_stop_of_absent_user_records_nothing(
        self, sandbox: FakeSandbox, tmp_path: Path
    ) -> None:
        await sandbox.stop(ws("ada", tmp_path))
        assert sandbox.stopped_users() == ()

    async def test_exec_after_stop_is_refused(
        self, sandbox: FakeSandbox, tmp_path: Path
    ) -> None:
        workspace = ws("ada", tmp_path)
        await sandbox.ensure(workspace)
        await sandbox.stop(workspace)
        with pytest.raises(SandboxError, match="not ensured"):
            await sandbox.exec(workspace, argv=["echo", "hi"])

    async def test_stop_then_ensure_recreates(
        self, sandbox: FakeSandbox, tmp_path: Path
    ) -> None:
        workspace = ws("ada", tmp_path)
        await sandbox.ensure(workspace)
        await sandbox.stop(workspace)
        again = await sandbox.ensure(workspace)
        assert again.created is True
        assert (await sandbox.state(workspace)).state == "running"


class TestExecRecording:
    async def test_builtin_echo_needs_no_stub(
        self, sandbox: FakeSandbox, tmp_path: Path
    ) -> None:
        workspace = ws("ada", tmp_path)
        await sandbox.ensure(workspace)
        result = await sandbox.exec(workspace, argv=["echo", "hello", "world"])
        assert result.exit_code == 0
        assert result.stdout == "hello world\n"
        assert result.ok

    async def test_true_and_false_builtins(
        self, sandbox: FakeSandbox, tmp_path: Path
    ) -> None:
        workspace = ws("ada", tmp_path)
        await sandbox.ensure(workspace)
        assert (await sandbox.exec(workspace, argv=["true"])).exit_code == 0
        assert (await sandbox.exec(workspace, argv=["false"])).exit_code == 1

    async def test_calls_record_argv_cwd_env_timeout_verbatim(
        self, sandbox: FakeSandbox, tmp_path: Path
    ) -> None:
        workspace = ws("ada", tmp_path)
        await sandbox.ensure(workspace)
        await sandbox.exec(
            workspace,
            argv=["git", "status", "--porcelain"],
            cwd="/work/sub",
            env={"LANG": "C.UTF-8"},
            timeout_s=12.5,
        )
        await sandbox.exec(workspace, argv=["true"])
        (first, second) = sandbox.calls
        assert first.argv == ("git", "status", "--porcelain")
        assert first.cwd == "/work/sub"
        assert dict(first.env) == {"LANG": "C.UTF-8"}
        assert first.timeout_s == 12.5
        assert first.user == "ada"
        # Omitted knobs record as unset, not as invented defaults.
        assert second.cwd is None and second.env == {} and second.timeout_s is None

    async def test_empty_argv_is_refused(
        self, sandbox: FakeSandbox, tmp_path: Path
    ) -> None:
        workspace = ws("ada", tmp_path)
        await sandbox.ensure(workspace)
        with pytest.raises(SandboxError, match="argv must not be empty"):
            await sandbox.exec(workspace, argv=[])
        with pytest.raises(SandboxError, match="argv must not be empty"):
            await sandbox.exec(workspace, argv=["  "])


class TestStubbing:
    async def test_stubbed_result_returned_verbatim(
        self, sandbox: FakeSandbox, tmp_path: Path
    ) -> None:
        workspace = ws("ada", tmp_path)
        await sandbox.ensure(workspace)
        sandbox.stub(
            ["rg", "TODO"],
            ExecResult(exit_code=0, stdout="file.py:1: TODO\n", stderr=""),
        )
        result = await sandbox.exec(workspace, argv=["rg", "TODO"])
        assert result.stdout == "file.py:1: TODO\n"

    async def test_last_stub_wins(self, sandbox: FakeSandbox, tmp_path: Path) -> None:
        workspace = ws("ada", tmp_path)
        await sandbox.ensure(workspace)
        sandbox.stub(["true"], ExecResult(exit_code=7, stdout="", stderr="first"))
        sandbox.stub(["true"], ExecResult(exit_code=9, stdout="", stderr="second"))
        result = await sandbox.exec(workspace, argv=["true"])
        assert (result.exit_code, result.stderr) == (9, "second")

    async def test_unstubbed_command_is_loud_not_silent(
        self, sandbox: FakeSandbox, tmp_path: Path
    ) -> None:
        workspace = ws("ada", tmp_path)
        await sandbox.ensure(workspace)
        result = await sandbox.exec(workspace, argv=["mystery", "--tool"])
        assert result.exit_code == 127
        assert "no stub" in result.stderr and "mystery" in result.stderr

    async def test_stub_requires_a_program_name(self, sandbox: FakeSandbox) -> None:
        with pytest.raises(SandboxError, match="program name"):
            sandbox.stub([], ExecResult(exit_code=0, stdout="", stderr=""))
        with pytest.raises(SandboxError, match="program name"):
            sandbox.stub(["  "], ExecResult(exit_code=0, stdout="", stderr=""))

    async def test_callable_stub_sees_the_recorded_call(
        self, sandbox: FakeSandbox, tmp_path: Path
    ) -> None:
        workspace = ws("ada", tmp_path)
        await sandbox.ensure(workspace)
        seen: list[str] = []

        async def responder(call) -> ExecResult:
            seen.append(" ".join(call.argv))
            return ExecResult(exit_code=0, stdout=call.cwd or "-", stderr="")

        sandbox.stub(["pwd"], responder)
        result = await sandbox.exec(workspace, argv=["pwd"], cwd="/work/deep")
        assert seen == ["pwd"]
        assert result.stdout == "/work/deep"


class TestTimeouts:
    async def test_callable_stub_over_timeout_reports_killed(
        self, sandbox: FakeSandbox, tmp_path: Path
    ) -> None:
        workspace = ws("ada", tmp_path)
        await sandbox.ensure(workspace)
        cancelled = asyncio.Event()

        async def sleeper(_call) -> ExecResult:
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled.set()
                raise
            return ExecResult(exit_code=0, stdout="", stderr="")

        sandbox.stub(["sleep", "30"], sleeper)
        result = await sandbox.exec(workspace, argv=["sleep", "30"], timeout_s=0.05)
        assert result.timed_out is True
        assert result.exit_code == 124
        # The stub was actually cancelled, not abandoned: same observation
        # surface DockerSandbox must provide by killing the process group.
        assert cancelled.is_set()

    async def test_callable_stub_under_timeout_completes(
        self, sandbox: FakeSandbox, tmp_path: Path
    ) -> None:
        workspace = ws("ada", tmp_path)
        await sandbox.ensure(workspace)

        async def quick(_call) -> ExecResult:
            await asyncio.sleep(0)
            return ExecResult(exit_code=0, stdout="done", stderr="")

        sandbox.stub(["quick"], quick)
        result = await sandbox.exec(workspace, argv=["quick"], timeout_s=5)
        assert result.stdout == "done"
        assert result.timed_out is False

    async def test_static_stub_ignores_timeout(
        self, sandbox: FakeSandbox, tmp_path: Path
    ) -> None:
        # A canned ExecResult is instantaneous by definition; timeout_s is
        # only *enforced* where time can pass (the callable path).
        workspace = ws("ada", tmp_path)
        await sandbox.ensure(workspace)
        sandbox.stub(["cat"], ExecResult(exit_code=0, stdout="x", stderr=""))
        result = await sandbox.exec(workspace, argv=["cat"], timeout_s=0.001)
        assert result.stdout == "x"


class TestConstruction:
    def test_limits_are_required(self) -> None:
        with pytest.raises(SandboxError, match="SandboxLimits"):
            FakeSandbox(limits=object())  # type: ignore[arg-type]

    async def test_per_workspace_isolation(self, tmp_path: Path) -> None:
        # Two users never share the live map or the recorded calls.
        # (Native async: pytest-asyncio's auto mode runs it — no nested
        # asyncio.run, which under an already-running loop is at best
        # redundant and at worst another eventpoll fd.)
        sandbox = FakeSandbox(limits=fake_limits())
        a, b = ws("ada", tmp_path), ws("bob", tmp_path)
        await sandbox.ensure(a)
        await sandbox.ensure(b)
        assert sandbox.live_users() == ("ada", "bob")
        await sandbox.exec(a, argv=["echo", "a"])
        assert [c.user for c in sandbox.calls] == ["ada"]
