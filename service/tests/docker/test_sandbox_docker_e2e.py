"""T6.4 docker-marked acceptance for DockerSandbox.

Everything plan T6.4 lists as non-mockable: container reuse hits, restart
reconciliation adopts the *same* container (label-keyed), timeout
actually kills in-container work, cross-user files are invisible through
the bind mount, and the three network modes each get their hard
assertion — none: no network object at all; internal: egress dead and a
different user's container IP unreachable; per_user_bridge: the
container sits on its own named network, never the default bridge.

Plus the reconcile policy decided before work: ``ensure`` refuses growth
(capacity), the LRU lives only in ``reconcile`` — the cap-convergence
case hand-creates a third container to simulate a reload that lowered
the cap (the only way that state legitimately arises).

Cleanup is per-test by label: leaked containers would poison later
capacity counts, so teardown is part of correctness, not hygiene.
"""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from conftest import TEST_TAG, raw_docker

from app.config.schema import NetworkMode, SandboxConfig
from app.core.clock import FakeClock
from app.sandbox.base import (
    SandboxCapacityError,
    SandboxDaemonError,
    SandboxError,
    SandboxLimits,
)
from app.sandbox.docker import (
    LABEL_MANAGED,
    LABEL_USER,
    DockerSandbox,
    compose_run_argv,
    container_user,
    user_network_name,
)
from app.workspace.paths import WorkspacePaths

pytestmark = pytest.mark.docker


@pytest.fixture(autouse=True)
def _image(built_image: str) -> None:
    del built_image  # every case here needs the image to exist


def limits_for(mode: NetworkMode = NetworkMode.NONE, **cfg: object) -> SandboxLimits:
    return SandboxLimits.from_config(
        SandboxConfig.model_validate(
            {"network_mode": mode.value, "image_tag": TEST_TAG, **cfg}
        )
    )


def make_ws(tmp_path: Path, user_id: str) -> WorkspacePaths:
    root = tmp_path / "workspaces" / user_id[:8]
    root.mkdir(parents=True, exist_ok=True)
    return WorkspacePaths(user_id=user_id, root=root)


class Harness:
    """Tracks every uuid this test may have created resources for, and
    removes them by label afterwards (plus manually-created containers)."""

    def __init__(self, tmp_path: Path, sandbox: DockerSandbox) -> None:
        self.tmp_path = tmp_path
        self.sandbox = sandbox
        self.user_ids: list[str] = []
        self.manual_container_ids: list[str] = []

    def user(self) -> WorkspacePaths:
        uid = str(uuid.uuid4())
        self.user_ids.append(uid)
        return make_ws(self.tmp_path, uid)

    def remove_all(self) -> None:
        for uid in self.user_ids:
            listing = raw_docker(
                "ps",
                "--all",
                "--quiet",
                "--no-trunc",
                "--filter",
                f"label={LABEL_MANAGED}=1",
                "--filter",
                f"label={LABEL_USER}={uid}",
            )
            for cid in listing.stdout.split():
                raw_docker("rm", "-f", cid, timeout=90)
            raw_docker("network", "rm", user_network_name(uid), timeout=30)
        for cid in self.manual_container_ids:
            raw_docker("rm", "-f", cid, timeout=90)


@pytest.fixture()
def hx(tmp_path: Path) -> Iterator[Harness]:
    h = Harness(tmp_path, DockerSandbox(limits=limits_for()))
    yield h
    h.remove_all()


def connect_probe(host: str, port: int = 80) -> list[str]:
    """A 3s-timeout TCP connect as container argv — the reachability
    oracle for every network-mode assertion."""
    return [
        "python3",
        "-c",
        (
            f"import socket;s=socket.socket();s.settimeout(3);s.connect(('{host}',{port}))"
        ),
    ]


def full_id(short_ref: str) -> str:
    out = raw_docker(
        "ps", "--all", "--no-trunc", "--quiet", "--filter", f"id={short_ref}"
    )
    ids = out.stdout.split()
    assert ids, f"container {short_ref} not found"
    return ids[0]


class TestLifecycle:
    async def test_ensure_exec_release_and_reuse(self, hx: Harness) -> None:
        ws = hx.user()
        sb = hx.sandbox
        info = await sb.ensure(ws)
        assert info.created is True
        assert len(info.container_ref) == 12

        result = await sb.exec(ws, argv=["echo", "hello-t64"])
        assert result.ok, result.stderr
        assert result.stdout.strip() == "hello-t64"

        again = await sb.ensure(ws)
        assert again.created is False
        assert again.container_ref == info.container_ref

        await sb.release(ws)
        with pytest.raises(SandboxError, match="not ensured"):
            await sb.exec(ws, argv=["echo", "x"])

    async def test_state_and_stop_round_trip(self, hx: Harness) -> None:
        """T17.1's observable half against the real daemon: the label
        ledger answers before ensure, during it, and after a stop — and
        ``release`` is detach, not death."""
        ws = hx.user()
        sb = hx.sandbox

        assert (await sb.state(ws)).state == "absent"

        info = await sb.ensure(ws)
        state = await sb.state(ws)
        assert state.state == "running"
        assert state.container_ref == info.container_ref

        await sb.release(ws)
        assert (await sb.state(ws)).state == "running"

        await sb.stop(ws)
        assert (await sb.state(ws)).state == "absent"
        await sb.stop(ws)  # idempotent: absent stays a no-op

    async def test_env_allowlist_reaches_container(self, hx: Harness) -> None:
        ws = hx.user()
        sb = hx.sandbox
        await sb.ensure(ws)
        # LANG is allowlisted (visible); PATH spoofing and a caller secret
        # must not cross the seam at all.
        result = await sb.exec(
            ws,
            argv=[
                "sh",
                "-c",
                (
                    "echo PATH=$PATH; echo LANG=${LANG:-unset}; "
                    "echo KEY=${OPENAI_API_KEY:-unset}"
                ),
            ],
            env={
                "LANG": "C.UTF-8",
                "OPENAI_API_KEY": "sk-leak",
                "PATH": "/evil",
            },
        )
        assert result.ok, result.stderr
        assert "LANG=C.UTF-8" in result.stdout
        assert "KEY=unset" in result.stdout
        assert "/evil" not in result.stdout
        assert "sk-leak" not in result.stdout

    async def test_restart_reconciliation_adopts_same_container(
        self, hx: Harness
    ) -> None:
        ws = hx.user()
        first = await hx.sandbox.ensure(ws)
        # A brand-new sandbox object == a service restart: no in-memory
        # state, only labels. reconcile(boot=True) adopts; ensure reuses.
        fresh = DockerSandbox(limits=limits_for())
        report = await fresh.reconcile(boot=True)
        assert ws.user_id in report.adopted
        adopted = await fresh.ensure(ws)
        assert adopted.created is False
        assert adopted.container_ref == first.container_ref
        result = await fresh.exec(ws, argv=["echo", "still-there"])
        assert result.stdout.strip() == "still-there"
        await fresh.release(ws)

    async def test_exec_after_container_removed_is_daemon_error(
        self, hx: Harness
    ) -> None:
        ws = hx.user()
        sb = hx.sandbox
        info = await sb.ensure(ws)
        raw_docker("rm", "-f", full_id(info.container_ref), timeout=90)
        with pytest.raises(SandboxDaemonError, match="docker exec failed"):
            await sb.exec(ws, argv=["echo", "ghost"])


class TestTimeout:
    async def test_kills_in_container_not_just_the_client(self, hx: Harness) -> None:
        ws = hx.user()
        sb = hx.sandbox
        await sb.ensure(ws)
        started = time.monotonic()
        result = await sb.exec(ws, argv=["sleep", "60"], timeout_s=1)
        elapsed = time.monotonic() - started
        assert result.timed_out is True
        assert result.exit_code == 124
        # inner timeout(1): TERM at 1s, KILL by 3s. The outer watchdog
        # (+10s) exists only for a wedged transport — a bare client-kill
        # path would have burned it.
        assert elapsed < 8, f"timeout path took {elapsed:.1f}s"
        # The sleep must be gone from the container's process table: a
        # leak here accumulates until --pids-limit poisons later execs.
        scan = await sb.exec(
            ws,
            argv=[
                "python3",
                "-c",
                (
                    "import glob;"
                    "print(["
                    "p for p in glob.glob('/proc/[0-9]*/cmdline')"
                    " if b'sleep' in open(p,'rb').read()"
                    " and b'infinity' not in open(p,'rb').read()"
                    "])"
                ),
            ],
        )
        assert scan.ok, scan.stderr
        assert scan.stdout.strip() == "[]"


class TestIsolation:
    async def test_cross_user_files_invisible(self, hx: Harness) -> None:
        a, b = hx.user(), hx.user()
        sb = hx.sandbox
        await sb.ensure(a)
        await sb.ensure(b)
        write = await sb.exec(a, argv=["sh", "-c", "echo topsecret > /work/a-marker"])
        assert write.ok, write.stderr
        listing = await sb.exec(b, argv=["ls", "/work"])
        assert listing.ok
        assert "a-marker" not in listing.stdout
        # Visible on the host through the bind mount — ADR-006's "same
        # bytes", which only works because --user maps to the owner uid.
        assert (a.root / "a-marker").read_text() == "topsecret\n"
        host_owner = os.stat(a.root / "a-marker").st_uid
        assert host_owner == os.getuid()

    async def test_never_the_default_bridge(self, hx: Harness) -> None:
        ws = hx.user()
        info = await hx.sandbox.ensure(ws)
        cid = full_id(info.container_ref)
        mode = raw_docker("inspect", "-f", "{{.HostConfig.NetworkMode}}", cid)
        assert mode.stdout.strip() == "none"
        # Docker registers a "none" pseudo-entry (all endpoints empty); the
        # load-bearing claim is the absence of *any* bridge attachment.
        import json as _json

        nets = _json.loads(
            raw_docker(
                "inspect", "-f", "{{json .NetworkSettings.Networks}}", cid
            ).stdout
        )
        assert set(nets) <= {"none"}
        for entry in nets.values():
            assert not entry.get("IPAddress")
            assert not entry.get("Gateway")

    async def test_none_blocks_egress_and_dns(self, hx: Harness) -> None:
        ws = hx.user()
        sb = hx.sandbox
        await sb.ensure(ws)
        egress = await sb.exec(ws, argv=connect_probe("192.0.2.1"), timeout_s=10)
        assert not egress.ok
        assert "timed out" not in egress.stderr  # refused/unreachable, not a hang
        dns = await sb.exec(
            ws,
            argv=["python3", "-c", "import socket;socket.gethostbyname('example.com')"],
        )
        assert not dns.ok


class TestNetworkModes:
    async def test_internal_blocks_egress_and_cross_user_ip(self, hx: Harness) -> None:
        sb = DockerSandbox(limits=limits_for(NetworkMode.INTERNAL))
        x, y = hx.user(), hx.user()
        await sb.ensure(x)
        await sb.ensure(y)
        net_x = user_network_name(x.user_id)
        inspect = raw_docker("network", "inspect", "-f", "{{.Internal}}", net_x)
        assert inspect.stdout.strip() == "true"
        # x's container IP, then reach for it from y: separate internal
        # networks, cross-user isolation at the routing layer (T6.4's
        # acceptance assertion ① — this holds in every relaxed mode).
        cid_x = full_id((await sb.ensure(x)).container_ref)
        ip = raw_docker(
            "inspect",
            "-f",
            "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
            cid_x,
        ).stdout.strip()
        assert ip
        probe = await sb.exec(y, argv=connect_probe(ip, 9), timeout_s=10)
        assert not probe.ok, f"cross-user internal reach: {probe.stderr}"
        egress = await sb.exec(x, argv=connect_probe("192.0.2.1"), timeout_s=10)
        assert not egress.ok

    async def test_per_user_bridge_own_named_network(self, hx: Harness) -> None:
        sb = DockerSandbox(limits=limits_for(NetworkMode.PER_USER_BRIDGE))
        z = hx.user()
        info = await sb.ensure(z)
        net = user_network_name(z.user_id)
        mode = raw_docker(
            "inspect", "-f", "{{.HostConfig.NetworkMode}}", full_id(info.container_ref)
        )
        assert mode.stdout.strip() == net
        assert net != "bridge"
        internal = raw_docker("network", "inspect", "-f", "{{.Internal}}", net)
        assert internal.stdout.strip() == "false"


class TestReconcile:
    async def test_idle_ttl_reaps_released_containers(self, hx: Harness) -> None:
        clock = FakeClock()
        sb = DockerSandbox(limits=limits_for(idle_ttl_s=30), clock=clock)
        ws = hx.user()
        info = await sb.ensure(ws)
        await sb.release(ws)
        clock.advance(31)
        report = await sb.reconcile()
        assert ws.user_id in report.idle_stopped
        assert not raw_docker(
            "ps", "-q", "--no-trunc", "--filter", f"id={info.container_ref}"
        ).stdout.strip()

    async def test_live_containers_survive_ttl_sweep(self, hx: Harness) -> None:
        clock = FakeClock()
        sb = DockerSandbox(limits=limits_for(idle_ttl_s=30), clock=clock)
        ws = hx.user()
        await sb.ensure(ws)
        clock.advance(31)
        report = await sb.reconcile()
        assert report.idle_stopped == ()
        result = await sb.exec(ws, argv=["echo", "alive"])  # session still holds it
        assert result.stdout.strip() == "alive"
        await sb.release(ws)

    async def test_capacity_refuses_growth(self, hx: Harness) -> None:
        sb = DockerSandbox(limits=limits_for(max_live_containers=1))
        a, b = hx.user(), hx.user()
        await sb.ensure(a)
        with pytest.raises(SandboxCapacityError, match="capacity reached"):
            await sb.ensure(b)
        # Reuse of the one live slot is *not* growth:
        info = await sb.ensure(a)
        assert info.created is False

    async def test_cap_lowered_by_reload_converges_lru(self, hx: Harness) -> None:
        clock = FakeClock()
        sb = DockerSandbox(
            limits=limits_for(max_live_containers=2, idle_ttl_s=10000), clock=clock
        )
        a, b, c = hx.user(), hx.user(), hx.user()
        await sb.ensure(a)  # mono 0
        clock.advance(1)
        await sb.ensure(b)  # mono 1; stays live
        await sb.exec(b, argv=["true"])
        await sb.release(a)  # a idle since mono 1
        clock.advance(1)  # mono 2
        # The "third container the old generation created" that a cap
        # lowering leaves behind — made directly, bypassing the gate.
        made = raw_docker(
            *compose_run_argv(
                sb.limits,
                user_id=c.user_id,
                workspace_root=str(c.root),
                user_spec=container_user(c.root),
            )[1:],
            timeout=180,
        )
        assert made.returncode == 0, made.stderr
        hx.manual_container_ids.append(made.stdout.strip())
        clock.advance(1)  # mono 3; c adopted as idle-at-3
        report = await sb.reconcile()
        # Over by one: the least-recently-used idle one (a) goes; live b
        # and freshly-adopted c (last_use 3) stay.
        assert report.capacity_stopped == (a.user_id,)
        alive = await sb.exec(b, argv=["echo", "b"])
        assert alive.stdout.strip() == "b"

    async def test_boot_sweeps_orphan_networks(self, hx: Harness) -> None:
        # A network with no container (killed out-of-band) is an orphan.
        uid = str(uuid.uuid4())
        hx.user_ids.append(uid)
        name = user_network_name(uid)
        made = raw_docker(
            "network",
            "create",
            "--driver",
            "bridge",
            "--label",
            f"{LABEL_MANAGED}=1",
            name,
        )
        assert made.returncode == 0, made.stderr
        report = await DockerSandbox(limits=limits_for()).reconcile(boot=True)
        assert name in report.networks_removed


class TestProbe:
    async def test_probe_passes_on_the_built_image(self, hx: Harness) -> None:
        report = await hx.sandbox.probe()
        assert report.image == TEST_TAG
        assert report.cgroup_version.startswith("2")
        # none mode: no network capability was probed.
        assert report.network_capability is False

    async def test_probe_network_capability_for_internal(self, hx: Harness) -> None:
        del hx
        sb = DockerSandbox(limits=limits_for(NetworkMode.INTERNAL))
        report = await sb.probe()
        assert report.network_capability is True
        leftover = raw_docker("network", "ls", "-q", "--filter", "name=va-probe-")
        assert leftover.stdout.strip() == ""

    async def test_probe_missing_image_names_the_fix(self, hx: Harness) -> None:
        del hx
        missing = SandboxLimits.from_config(
            SandboxConfig.model_validate(
                {"image_tag": f"vanilla-agent/sandbox:nope-{uuid.uuid4().hex[:6]}"}
            )
        )
        with pytest.raises(SandboxDaemonError, match="make sandbox-build"):
            await DockerSandbox(limits=missing).probe()


class TestHousekeeping:
    async def test_start_stop_is_idempotent(self, hx: Harness) -> None:
        del hx
        sb = DockerSandbox(limits=limits_for(idle_ttl_s=100000))
        assert not sb.housekeeping_running
        sb.start_housekeeping()
        sb.start_housekeeping()  # no second task
        assert sb.housekeeping_running
        await sb.stop_housekeeping()
        await sb.stop_housekeeping()
        assert not sb.housekeeping_running
