"""T6.4: the *pure* half of DockerSandbox — argv composition and guards.

The security-relevant flag list is only reviewable because it is a pure
function: this file pins every flag byte-for-byte (the docker suite then
observes what the flags *do*, but the contract of "we pass them" lives
here, hermetically).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from app.config.schema import NetworkMode, SandboxConfig
from app.sandbox.base import (
    Sandbox,
    SandboxDaemonError,
    SandboxError,
    SandboxLimits,
    SandboxState,
)
from app.sandbox.docker import (
    _DOCKER_TRANSPORT_RE,
    CONTAINER_TMPFS,
    CONTAINER_UID,
    ENV_ALLOWLIST,
    LABEL_MANAGED,
    LABEL_USER,
    DockerSandbox,
    _first_line,
    _parse_docker_json,
    _redact,
    _row_labels,
    _Tracked,
    compose_exec_argv,
    compose_run_argv,
    container_user,
    resolve_container_cwd,
    user_network_name,
)
from app.workspace.paths import WorkspacePaths


def limits(mode: NetworkMode = NetworkMode.NONE, **kw: object) -> SandboxLimits:
    return SandboxLimits.from_config(
        SandboxConfig.model_validate({"network_mode": mode.value, **kw})
    )


class TestNetworkNaming:
    def test_deterministic_and_charset_safe(self) -> None:
        a = user_network_name("f47ac10b-58cc-4372-a567-0e02b2c3d479")
        assert a == user_network_name("f47ac10b-58cc-4372-a567-0e02b2c3d479")
        assert a.startswith("va-net-")
        rest = a.removeprefix("va-net-")
        assert len(rest) == 12 and all(c in "0123456789abcdef" for c in rest)

    def test_different_users_different_networks(self) -> None:
        assert user_network_name("ada") != user_network_name("bob")

    def test_raw_user_id_does_not_leak_into_name(self) -> None:
        assert "ada" not in user_network_name("ada")


class TestCwdGuard:
    def test_none_means_image_default(self) -> None:
        assert resolve_container_cwd(None) is None

    def test_relative_is_under_work(self) -> None:
        assert resolve_container_cwd("sub/dir") == "/work/sub/dir"

    def test_absolute_inside_ok(self) -> None:
        assert resolve_container_cwd("/work/a/b") == "/work/a/b"

    def test_escapes_refused(self) -> None:
        for bad in ["/etc", "/", "/work/../etc", "..", "../x", "/workspace"]:
            with pytest.raises(SandboxError, match="must stay inside /work"):
                resolve_container_cwd(bad)

    def test_work_itself_allowed(self) -> None:
        assert resolve_container_cwd("/work") == "/work"


class TestComposeExecArgv:
    CID = "a" * 64

    def test_argv_passes_through_without_shell(self) -> None:
        argv = compose_exec_argv(self.CID, argv=["ls", "-la", "--", "/work"])
        assert argv[:2] == ["docker", "exec"]
        # Everything the caller wrote lands after the container ref,
        # verbatim and in order — no shell, no rewriting; the user's own
        # "--" is just an argv element there.
        assert argv[argv.index(self.CID) + 1 :] == ["ls", "-la", "--", "/work"]

    def test_empty_argv_refused(self) -> None:
        with pytest.raises(SandboxError, match="must not be empty"):
            compose_exec_argv(self.CID, argv=[])

    def test_container_ref_validated(self) -> None:
        with pytest.raises(SandboxError, match="invalid container ref"):
            compose_exec_argv("../evil", argv=["ls"])
        with pytest.raises(SandboxError, match="invalid container ref"):
            compose_exec_argv("a b", argv=["ls"])

    def test_timeout_wrapped_inside_container(self) -> None:
        argv = compose_exec_argv(self.CID, argv=["sleep", "30"], timeout_s=2.5)
        i = argv.index(self.CID)
        # `--` sits before DURATION (GNU timeout's option terminator);
        # the caller argv lands untouched after it.
        assert argv[i + 1 : i + 6] == [
            "timeout",
            "--signal=TERM",
            "--kill-after=2s",
            "--",
            "2.5s",
        ]
        assert argv[i + 6 :] == ["sleep", "30"]

    def test_no_timeout_means_no_wrapper(self) -> None:
        argv = compose_exec_argv(self.CID, argv=["sleep", "30"])
        assert "timeout" not in argv

    def test_bad_timeout_rejected(self) -> None:
        with pytest.raises(SandboxError, match="positive"):
            compose_exec_argv(self.CID, argv=["x"], timeout_s=0)

    def test_env_allowlist_filters(self) -> None:
        argv = compose_exec_argv(
            self.CID,
            argv=["printenv"],
            env={"LANG": "C", "OPENAI_API_KEY": "sk-secret", "TZ": "UTC/UTC"},
        )
        joined = " ".join(argv)
        assert "-e LANG=C" in joined
        assert "-e TZ=UTC/UTC" in joined
        assert "sk-secret" not in joined
        assert "OPENAI_API_KEY" not in joined
        # The allowlist itself must not contain credential-shaped names.
        assert not {k for k in ENV_ALLOWLIST if "KEY" in k.upper()}

    def test_cwd_flag(self) -> None:
        argv = compose_exec_argv(self.CID, argv=["pwd"], cwd="/work/sub")
        i = argv.index("-w")
        assert argv[i + 1] == "/work/sub"
        # `-w` must precede the container ref (it is a docker-exec option).
        assert i < argv.index(self.CID)

    def test_no_cwd_means_no_w_flag(self) -> None:
        argv = compose_exec_argv(self.CID, argv=["pwd"])
        assert "-w" not in argv


class TestComposeRunArgv:
    def test_security_flags_present(self) -> None:
        argv = compose_run_argv(
            limits(),
            user_id="ada",
            workspace_root="/repo/data/workspaces/ada",
            user_spec="1000:1000",
        )
        text = " ".join(argv)
        assert "--cap-drop ALL" in text
        assert "--security-opt no-new-privileges" in text
        assert f"--tmpfs {CONTAINER_TMPFS}" in text
        assert f"--user {CONTAINER_UID}" not in text  # mapped uid wins
        assert "--user 1000:1000" in text
        assert "--pull never" in text
        assert f"{LABEL_MANAGED}=1" in text
        assert f"{LABEL_USER}=ada" in text

    def test_limits_land_verbatim(self) -> None:
        lim = limits(memory="512mb", cpus=0.5, pids_limit=128)
        argv = compose_run_argv(
            lim, user_id="u", workspace_root="/x", user_spec="1000:1000"
        )
        i = argv.index("--memory")
        assert argv[i + 1] == str(512 * 1024 * 1024)
        i = argv.index("--cpus")
        assert argv[i + 1] == "0.5"
        i = argv.index("--pids-limit")
        assert argv[i + 1] == "128"

    def test_none_mode_never_names_a_network(self) -> None:
        argv = compose_run_argv(
            limits(NetworkMode.NONE),
            user_id="ada",
            workspace_root="/x",
            user_spec="1:1",
        )
        i = argv.index("--network")
        assert argv[i + 1] == "none"

    @pytest.mark.parametrize(
        "mode", [NetworkMode.INTERNAL, NetworkMode.PER_USER_BRIDGE]
    )
    def test_relaxed_modes_mount_the_per_user_network(self, mode: NetworkMode) -> None:
        argv = compose_run_argv(
            limits(mode), user_id="ada", workspace_root="/x", user_spec="1:1"
        )
        i = argv.index("--network")
        # The per-user network object, never the default bridge.
        assert argv[i + 1] == user_network_name("ada")
        assert argv[i + 1] != "bridge"

    def test_workspace_path_guard(self) -> None:
        with pytest.raises(SandboxError, match="absolute path"):
            compose_run_argv(
                limits(), user_id="a", workspace_root="rel/path", user_spec="1:1"
            )
        with pytest.raises(SandboxError, match="absolute path"):
            compose_run_argv(
                limits(), user_id="a", workspace_root="/a,comma", user_spec="1:1"
            )

    def test_keepalive_is_sleep_infinity(self) -> None:
        argv = compose_run_argv(
            limits(), user_id="a", workspace_root="/x", user_spec="1:1"
        )
        # Image, then the keepalive command: PID 1 must stay foregrounded
        # or the container exits instantly and every later exec fails.
        assert argv[-3:] == [limits().image, "sleep", "infinity"]


class TestContainerUser:
    def test_owner_maps_to_host_uid(self, tmp_path: Path) -> None:
        st = os.stat(tmp_path)
        spec = container_user(tmp_path)
        if st.st_uid == 0:
            # Root-owned directory: keep the image's non-root identity
            # (§8.4), a service running as root can read the files anyway.
            assert spec == CONTAINER_UID
        else:
            assert spec == f"{st.st_uid}:{st.st_gid}"


class TestJsonAndLabels:
    def test_ndjson(self) -> None:
        rows = _parse_docker_json('{"ID": "a"}\n{"ID": "b"}\n')
        assert [r["ID"] for r in rows] == ["a", "b"]

    def test_array(self) -> None:
        assert _parse_docker_json('[{"ID": "a"}]') == [{"ID": "a"}]

    def test_single_dict(self) -> None:
        assert _parse_docker_json('{"ID": "a"}') == [{"ID": "a"}]

    def test_empty(self) -> None:
        assert _parse_docker_json("") == []
        assert _parse_docker_json("  \n") == []

    def test_labels_both_shapes(self) -> None:
        assert _row_labels({"Labels": "a=1,b=2"}) == {"a": "1", "b": "2"}
        assert _row_labels({"Label(s)": {"a": "1"}}) == {"a": "1"}
        assert _row_labels({}) == {}

    def test_redact_stops_looking_like_a_secret(self) -> None:
        out = _redact("running with api_key=sk-abc123 LANG=x secret:deadbeef")
        assert "sk-abc123" not in out
        assert "deadbeef" not in out

    def test_transport_detector_reads_only_the_first_line(self) -> None:
        # docker reports exec-transport failures (vanished container,
        # not running) with rc 1 *or* 125 depending on version/failure —
        # the discriminator is the daemon's error line, matched only on
        # the first line of stderr so a command that merely *prints*
        # similar text later cannot masquerade as the seam failing.
        assert _DOCKER_TRANSPORT_RE.search(
            _first_line("Error response from daemon: No such container: abc")
        )
        assert _DOCKER_TRANSPORT_RE.search(_first_line("container is not running"))
        # A command's own traceback is NOT a transport failure, and a
        # docker phrase appearing on a *later* line does not count.
        assert (
            _DOCKER_TRANSPORT_RE.search(_first_line("Traceback (most recent)")) is None
        )
        assert (
            _DOCKER_TRANSPORT_RE.search(
                _first_line("fine output\nError response from daemon: nope")
            )
            is None
        )


class TestProtocolConformance:
    def test_docker_sandbox_structurally_conforms(self) -> None:
        # Method presence only (runtime_checkable); the docker suite owns
        # the behavioral half.
        from app.sandbox.docker import DockerSandbox

        assert isinstance(DockerSandbox(limits=limits()), Sandbox)

    def test_limits_consumed_verbatim(self) -> None:
        lim = limits()
        assert lim.network_mode is NetworkMode.NONE
        # Shipped default memory reaches --memory as bytes unchanged.
        assert lim.memory_bytes == 2 * 1024**3


@dataclass
class _StubDocker(DockerSandbox):
    """``DockerSandbox`` with the CLI boundary scripted (T17.1).

    Only ``_docker`` and ``_sweep_networks`` are overridden: the facts
    under test are *which docker calls the choreography makes* and how
    the in-process ledgers are settled — neither needs a daemon.
    """

    ps_answer: str = ""
    fail: bool = False
    asked: list[tuple[str, ...]] = field(default_factory=list)
    swept: list[bool] = field(default_factory=list)

    async def _docker(self, *args: str, allow_fail: bool = False) -> str:
        self.asked.append(args)
        if self.fail:
            raise SandboxDaemonError("stub: daemon unreachable")
        if args[0] == "ps":
            return self.ps_answer
        return ""

    async def _sweep_networks(self, *, boot: bool) -> list[str]:
        self.swept.append(boot)
        return []


class TestStateAndStop:
    """T17.1: ``state``/``stop`` — label-ledger reads, teardown choreography."""

    CID = "b" * 64
    UID = "f47ac10b-58cc-4372-a567-0e02b2c3d479"

    def ws(self, tmp_path: Path) -> WorkspacePaths:
        return WorkspacePaths(user_id=self.UID, root=tmp_path)

    async def test_state_absent_is_one_read_and_no_error(self, tmp_path: Path) -> None:
        sb = _StubDocker(limits=limits())
        state = await sb.state(self.ws(tmp_path))
        assert isinstance(state, SandboxState)
        assert state.state == "absent"
        assert state.container_ref is None
        # A read is a read: exactly the one discovery ps, nothing else.
        assert len(sb.asked) == 1
        assert sb.asked[0][0] == "ps"

    async def test_discovery_argv_never_pairs_quiet_with_format(
        self, tmp_path: Path
    ) -> None:
        # The M17 regression, pinned at the argv contract: docker *ignores*
        # --format when --quiet is also passed (stderr warning only), which
        # made every discovered container parse as state "" → "stopped" on
        # the status page while the container ran. A stub that returns the
        # pretty format can never catch this — the pairing itself is the bug,
        # so the pairing itself is what this asserts.
        sb = _StubDocker(limits=limits(), ps_answer=f"{self.CID} running\n")
        await sb.state(self.ws(tmp_path))
        argv = sb.asked[0]
        assert "--format" in argv
        assert "--quiet" not in argv and "-q" not in argv

    async def test_state_maps_docker_statuses(self, tmp_path: Path) -> None:
        running = _StubDocker(limits=limits(), ps_answer=f"{self.CID} running\n")
        state = await running.state(self.ws(tmp_path))
        assert state.state == "running"
        assert state.container_ref == self.CID[:12]

        exited = _StubDocker(limits=limits(), ps_answer=f"{self.CID} exited\n")
        state = await exited.state(self.ws(tmp_path))
        assert state.state == "stopped"
        assert state.container_ref == self.CID[:12]

        created = _StubDocker(limits=limits(), ps_answer=f"{self.CID} created\n")
        assert (await created.state(self.ws(tmp_path))).state == "stopped"

    async def test_state_daemon_failure_raises_through(self, tmp_path: Path) -> None:
        # The seam refuses with SandboxDaemonError; translating it into a
        # degraded *view* is the API layer's job (T17.3), not the seam's.
        sb = _StubDocker(limits=limits(), fail=True)
        with pytest.raises(SandboxDaemonError):
            await sb.state(self.ws(tmp_path))

    async def test_stop_absent_is_a_no_op(self, tmp_path: Path) -> None:
        sb = _StubDocker(limits=limits())
        await sb.stop(self.ws(tmp_path))
        assert [a[0] for a in sb.asked] == ["ps"]
        assert sb.swept == []

    async def test_stop_removes_and_settles_the_ledgers(self, tmp_path: Path) -> None:
        sb = _StubDocker(limits=limits(), ps_answer=f"{self.CID} running\n")
        seg = self.UID
        sb._live[seg] = self.CID
        sb._tracked[self.CID] = _Tracked(
            container_id=self.CID, user_seg=seg, last_use=0.0
        )
        await sb.stop(self.ws(tmp_path))
        verbs = [a[0] for a in sb.asked]
        assert verbs == ["ps", "stop", "rm"]
        assert sb.asked[1][:3] == ("stop", "--time", "5")
        assert sb.asked[2] == ("rm", self.CID)
        assert sb._live == {}
        assert sb._tracked == {}
        # network_mode=none: no network objects exist, so no sweep is paid for.
        assert sb.swept == []

    async def test_stop_sweeps_networks_when_the_mode_has_them(
        self, tmp_path: Path
    ) -> None:
        sb = _StubDocker(
            limits=limits(NetworkMode.INTERNAL),
            ps_answer=f"{self.CID} running\n",
        )
        await sb.stop(self.ws(tmp_path))
        assert sb.swept == [False]

    async def test_stop_of_tracked_but_unlisted_container_pops_books(
        self, tmp_path: Path
    ) -> None:
        # Docker says "no container" (killed out of band): the ledgers must
        # still shed their entry, or a stale _live id would make the next
        # ensure reuse a corpse.
        sb = _StubDocker(limits=limits(), ps_answer="")
        seg = self.UID
        sb._live[seg] = self.CID
        await sb.stop(self.ws(tmp_path))
        assert sb._live == {}
