"""``DockerSandbox``: the production implementation of the seam (T6.4).

One long-lived container per workspace (ADR-005), driven through the
``docker`` **CLI** via ``asyncio`` subprocesses — no docker-py (a reviewed
decision, not a preference: the CLI's argv is the audit surface, and the
daemon API would add a dependency whose versioning we do not control).
Reconciliation keys on container **labels**, never names: a restart must
adopt what its predecessor left behind, and names collide across
processes in ways labels do not.

The argv is composed by the pure functions below (``compose_run_argv`` /
``compose_exec_argv`` / ``resolve_container_cwd`` / ``user_network_name``),
each unit-tested without a daemon; this class only executes and
bookkeeps. That split is the reason the security-critical flags
(``--cap-drop ALL``, ``no-new-privileges``, limits, ``--network``) can be
asserted byte-for-byte in hermetic tests *and* observed end-to-end in the
docker suite — the flag list cannot drift from what the unit cases pin.

Scope decisions: wired by T6.8 into ``app/main.py`` — ``Runtime.sandbox`` plus a
boot probe and a housekeeping start — under an env-decided posture (``SANDBOX_MODE``:
``auto`` degrades loudly when the probe fails, ``required`` aborts boot, ``off`` never
shells out to docker) precisely because a service that died on a docker-less dev box
(and a full HTTP test suite that starts the real app) would pay for an engine no tool
called. See ``docs/sandbox.md`` §5. Capacity policy follows §8.10b:
``ensure`` refuses growth (SandboxCapacityError → the 429 path), the LRU
lives only in :meth:`DockerSandbox.reconcile`.

Failure posture: every docker-side failure raises
:class:`~app.sandbox.base.SandboxDaemonError` naming the docker stderr —
a wedged daemon must never be reported to the model as "your command
exited N".
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from posixpath import normpath as _posix_normpath
from uuid import uuid4

from app.config.schema import NetworkMode
from app.core.clock import Clock, get_clock
from app.sandbox.base import (
    TIMEOUT_EXIT_CODE,
    ExecResult,
    SandboxCapacityError,
    SandboxDaemonError,
    SandboxError,
    SandboxInfo,
    SandboxLimits,
    SandboxState,
)
from app.workspace.paths import WorkspacePaths, user_id_segment

log = logging.getLogger("app.sandbox.docker")

# --- labeling & naming (the restart-reconciliation contract) ------------------

#: All resources this module creates carry the managed label; reconcile and
#: the probe cleanup sweep *only* on it. Nothing unlabeled is ever touched.
LABEL_MANAGED = "agent.vanilla.sandbox"
LABEL_USER = "agent.vanilla.user"
LABEL_VALUE = "1"

NETWORK_PREFIX = "va-net-"
CONTAINER_WORKDIR = "/work"
CONTAINER_TMPFS = "/tmp:size=512m"
#: Matches the image's ``agent`` user (sandbox/image/Dockerfile); passed
#: explicitly per §8.4 rather than trusting the image's USER directive.
CONTAINER_UID = "10001"
#: PID 1 of the kept-alive container. ``sleep infinity`` (coreutils) exits
#: on SIGTERM, so `docker stop` is prompt.
KEEPALIVE_ARGV = ("sleep", "infinity")

#: Env vars ``exec`` may forward. Everything else is host noise or worse
#: (provider keys live in the snapshot, never in a container env). The
#: container's own image ENV (PATH, HOME, PIP_*) is the baseline this
#: allowlist merges over — callers cannot override PATH this way.
ENV_ALLOWLIST = frozenset({"LANG", "LC_ALL", "TZ", "TERM"})

#: Seconds beyond the inner ``timeout(1)`` before the outer watchdog kills
#: the docker-exec client. The inner kill is TERM then KILL-after-2s, so a
#: well-behaved command returns well inside this margin.
EXEC_KILL_GRACE_S = 10.0

_ID_RE = re.compile(r"^[0-9a-f]{12,64}$")

#: Docker's own exec-transport failures (the seam refused, the command
#: never ran). Matched against the FIRST stderr line only; see exec().
_DOCKER_TRANSPORT_RE = re.compile(
    r"Error response from daemon|OCI runtime exec failed|is not running|No such container"
)


def _first_line(text: str) -> str:
    return text.split("\n", 1)[0].strip() if text else ""


def user_network_name(user_id: str) -> str:
    """``va-net-<sha256(user_id)[:12]>`` — deterministic across processes
    (restart reconciliation must find the same network) and charset-safe
    for docker network names. Hashed, not the raw segment, so the label
    surface does not leak ids into ``docker network ls`` output."""
    digest = hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:12]
    return f"{NETWORK_PREFIX}{digest}"


def resolve_container_cwd(cwd: str | None) -> str | None:
    """Map a caller-supplied cwd to a container path under ``/work``.

    ``None`` means "the image default" (``/work``). Relative paths are
    taken against ``/work``; absolute ones must stay inside it after
    normalization — a tool asking for ``/etc`` is a bug or an escape
    attempt, and both deserve the same refusal.
    """
    if cwd is None:
        return None
    candidate = cwd if cwd.startswith("/") else f"{CONTAINER_WORKDIR}/{cwd}"
    normalized = _posix_normpath(candidate)
    if normalized != CONTAINER_WORKDIR and not normalized.startswith(
        f"{CONTAINER_WORKDIR}/"
    ):
        raise SandboxError(f"exec cwd must stay inside {CONTAINER_WORKDIR}: {cwd!r}")
    return normalized


def _env_args(env: Mapping[str, str] | None) -> list[str]:
    """`-e K=V` pairs for the allowlisted keys only (others are dropped,
    not rejected: tools may pass a broad mapping and the sandbox's job is
    to filter, per ADR-005's env purification)."""
    args: list[str] = []
    for key, value in sorted((env or {}).items()):
        if key in ENV_ALLOWLIST:
            args += ["-e", f"{key}={value}"]
    return args


def compose_exec_argv(
    container_ref: str,
    *,
    argv: Sequence[str],
    cwd: str | None = None,
    env: Mapping[str, str] | None = None,
    timeout_s: float | None = None,
    docker_bin: str = "docker",
) -> list[str]:
    """`docker exec` argv with the timeout **wrapped inside the container**
    (``timeout(1)``, baked with coreutils).

    Killing the docker-exec *client* does not kill the in-container process
    — the leak would accumulate up to ``--pids-limit`` and poison every
    later exec. So the inner timeout is the primary kill mechanism (TERM,
    KILL after 2s); the client-side watchdog (``EXEC_KILL_GRACE_S`` in
    :meth:`DockerSandbox.exec`) is the backstop for a wedged transport.
    The ``--`` separator ends docker's own option parsing; argv passes to
    the container verbatim, never through a shell.
    """
    if not argv:
        raise SandboxError("exec argv must not be empty")
    if not _ID_RE.match(container_ref):
        raise SandboxError(f"invalid container ref: {container_ref!r}")
    inner: list[str] = list(argv)
    if timeout_s is not None:
        if timeout_s <= 0:
            raise SandboxError(f"timeout_s must be positive: {timeout_s!r}")
        # `--` terminates timeout's *option* parsing (before DURATION);
        # GNU timeout does not accept it after the duration.
        inner = [
            "timeout",
            "--signal=TERM",
            "--kill-after=2s",
            "--",
            f"{timeout_s:g}s",
            *inner,
        ]
    return [
        docker_bin,
        "exec",
        *(["-w", cwd] if cwd else []),
        *_env_args(env),
        container_ref,
        *inner,
    ]


def compose_run_argv(
    limits: SandboxLimits,
    *,
    user_id: str,
    workspace_root: str,
    user_spec: str,
    docker_bin: str = "docker",
) -> list[str]:
    """`docker run -d` argv for one workspace container (§8.4's flag list,
    byte-for-byte; the docker suite observes what these flags enforce).

    ``user_spec`` is the ``--user`` value decided by :func:`container_user`
    — normally the *workspace owner*, so files the agent creates are
    readable/writable by the host-side fs tools without a chown dance
    (ADR-006's "same bytes" only means something if both sides can open
    them). Never ``0`` (root) unless the owner itself is root, in which
    case the image's non-root ``10001`` is kept (§8.4's non-root posture).
    """
    network = (
        "none"
        if limits.network_mode is NetworkMode.NONE
        else user_network_name(user_id)
    )
    # `--mount` parses as CSV: a comma in the host path would silently
    # split the option. An absolute path is what WorkspacePaths guarantees;
    # both are asserted here rather than trusted (this argv *is* the mount
    # policy, §8.4: only this user's directory is ever bind-mounted).
    if not workspace_root.startswith("/") or "," in workspace_root:
        raise SandboxError(
            f"workspace root must be an absolute path without commas: {workspace_root!r}"
        )
    return [
        docker_bin,
        "run",
        "--detach",
        "--label",
        f"{LABEL_MANAGED}={LABEL_VALUE}",
        "--label",
        f"{LABEL_USER}={user_id_segment(user_id)}",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--memory",
        str(limits.memory_bytes),
        "--cpus",
        f"{limits.cpus:g}",
        "--pids-limit",
        str(limits.pids_limit),
        "--tmpfs",
        CONTAINER_TMPFS,
        "--user",
        user_spec,
        "--network",
        network,
        "--mount",
        f"type=bind,src={workspace_root},dst={CONTAINER_WORKDIR}",
        "--pull",
        "never",
        limits.image,
        *KEEPALIVE_ARGV,
    ]


def container_user(workspace_root: Path) -> str:
    """The ``--user`` value for one workspace: its host owner, or the
    image's built-in non-root uid when the owner is root (see
    :func:`compose_run_argv`)."""
    owner = os.stat(workspace_root)
    if owner.st_uid == 0:
        return CONTAINER_UID
    return f"{owner.st_uid}:{owner.st_gid}"


def _parse_docker_json(text: str) -> list[dict]:
    """Accept both NDJSON (``docker ps --format json``) and a JSON array
    (``docker inspect``): docker's own stdout shape changed across majors,
    and both are in the wild."""
    body = text.strip()
    if not body:
        return []
    try:
        loaded = json.loads(body)
    except json.JSONDecodeError:
        rows = []
        for line in body.splitlines():
            line = line.strip()
            if line:
                rows.append(json.loads(line))
        return rows
    if isinstance(loaded, dict):
        return [loaded]
    return list(loaded)


# --- reconciliation bookkeeping ------------------------------------------------


@dataclass
class _Tracked:
    """One container this process knows about (live or merely observed)."""

    container_id: str
    user_seg: str
    #: Updated on every ensure/exec; drives idle TTL and the LRU order.
    last_use: float
    #: True while a session in *this process* holds it (exec is refused
    #: otherwise); False for adopted/idle containers.
    live: bool = False


@dataclass(frozen=True)
class ReconcileReport:
    """What one :meth:`DockerSandbox.reconcile` pass did (names, not ids,
    so tests and logs can point at users)."""

    adopted: tuple[str, ...] = ()
    idle_stopped: tuple[str, ...] = ()
    capacity_stopped: tuple[str, ...] = ()
    networks_removed: tuple[str, ...] = ()


@dataclass(frozen=True)
class ProbeReport:
    server_version: str
    cgroup_version: str
    image: str
    #: False when the configured mode is ``none`` (no network object is
    #: ever created, so the capability is not probed — see probe()).
    network_capability: bool


# --- the implementation ----------------------------------------------------------


@dataclass
class DockerSandbox:
    """The ``Sandbox`` protocol over the docker CLI (see the module
    docstring for the contract; ``FakeSandbox`` is its reference twin)."""

    limits: SandboxLimits
    clock: Clock = field(default_factory=get_clock)
    docker_bin: str = "docker"

    _tracked: dict[str, _Tracked] = field(default_factory=dict, init=False)
    #: user_seg -> container_id for sessions currently held by this process.
    _live: dict[str, str] = field(default_factory=dict, init=False)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False)
    _housekeeping: asyncio.Task[None] | None = field(default=None, init=False)
    _probed: bool = field(default=False, init=False)

    # -- docker plumbing ---------------------------------------------------------

    async def _run(
        self, argv: Sequence[str], *, timeout: float | None = None
    ) -> tuple[int, str, str]:
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError as exc:
            raise SandboxDaemonError(
                f"docker CLI {self.docker_bin!r} not found (ADR-005 needs Docker Engine)"
            ) from exc
        try:
            if timeout is None:
                out, err = await proc.communicate()
            else:
                out, err = await asyncio.wait_for(proc.communicate(), timeout)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
            raise
        return (
            proc.returncode if proc.returncode is not None else -1,
            out.decode("utf-8", "replace"),
            err.decode("utf-8", "replace"),
        )

    async def _docker(self, *args: str, allow_fail: bool = False) -> str:
        rc, out, err = await self._run([self.docker_bin, *args])
        if rc != 0 and not allow_fail:
            raise SandboxDaemonError(
                f"docker {' '.join(args[:2])} failed (exit {rc}): {_redact(err)[-300:]}"
            )
        return out

    # -- probe (fail fast, ADR-005) ----------------------------------------------

    async def probe(self) -> ProbeReport:
        """Assert the substrate the *configured mode* actually needs, once.

        Daemon reachable, cgroup v2 (the ``--memory/--cpus/--pids-limit``
        enforcement depends on it), the image present locally, and — unless
        the mode is ``none`` — a throwaway user-defined bridge with
        ``--internal``. Deviation from ADR-005's blanket wording, decided
        here and recorded in docs: probing network capability on a
        ``none``-mode deployment would refuse boot for a capability the
        process will never use, and hardened daemons may well deny it.

        The image check is deliberately strict (``--pull never`` at run
        time makes a missing image a hard failure anyway): the message
        names the fix (`make sandbox-build`) instead of a pull-denied
        surprise mid-request.
        """
        if shutil.which(self.docker_bin) is None:
            raise SandboxDaemonError(
                f"docker CLI {self.docker_bin!r} not on PATH (ADR-005)"
            )
        server = (
            await self._docker("version", "--format", "{{.Server.Version}}")
        ).strip()
        cgroup = (await self._docker("info", "--format", "{{.CgroupVersion}}")).strip()
        if not cgroup.startswith("2"):
            raise SandboxDaemonError(
                f"cgroup v2 required for sandbox memory/cpu/pids limits (found {cgroup!r})"
            )
        rc, _, _ = await self._run(
            [self.docker_bin, "image", "inspect", self.limits.image]
        )
        if rc != 0:
            raise SandboxDaemonError(
                f"sandbox image {self.limits.image!r} not present locally; "
                "build it first (make sandbox-build, docs/sandbox.md)"
            )
        capable = False
        if self.limits.network_mode is not NetworkMode.NONE:
            probe_net = f"va-probe-{uuid4().hex[:8]}"
            try:
                await self._docker(
                    "network", "create", "--driver", "bridge", "--internal", probe_net
                )
                capable = True
            finally:
                await self._docker("network", "rm", probe_net, allow_fail=True)
        self._probed = True
        return ProbeReport(
            server_version=server,
            cgroup_version=cgroup,
            image=self.limits.image,
            network_capability=capable,
        )

    # -- the Sandbox seam -----------------------------------------------------

    async def ensure(self, ws: WorkspacePaths) -> SandboxInfo:
        seg = user_id_segment(ws.user_id)
        async with self._lock:
            live_id = self._live.get(seg)
            if live_id is not None:
                tracked = self._tracked.get(live_id)
                if tracked is not None:
                    tracked.last_use = self.clock.monotonic()
                    return self._info(ws, tracked, created=False)

            existing = await self._discover(seg)
            if existing is not None:
                container_id, status = existing
                if status != "running":
                    await self._docker("start", container_id)
                tracked = self._tracked.get(container_id) or _Tracked(
                    container_id=container_id,
                    user_seg=seg,
                    last_use=self.clock.monotonic(),
                )
                tracked.live = True
                tracked.last_use = self.clock.monotonic()
                self._tracked[container_id] = tracked
                self._live[seg] = container_id
                return self._info(ws, tracked, created=False)

            await self._gate_capacity()
            if self.limits.network_mode is not NetworkMode.NONE:
                await self._ensure_network(ws.user_id, seg)
            rc, out, err = await self._run(
                compose_run_argv(
                    self.limits,
                    user_id=ws.user_id,
                    workspace_root=str(ws.root),
                    user_spec=container_user(ws.root),
                )
            )
            if rc != 0:
                # The network this create-attempt made (the create path ran
                # only because no container for this user exists, so nothing
                # else can be attached to it) goes back with the failure.
                await self._docker(
                    "network",
                    "rm",
                    user_network_name(ws.user_id),
                    allow_fail=True,
                )
                raise SandboxDaemonError(
                    f"docker run failed for workspace {seg!r} (exit {rc}): {_redact(err)[-300:]}"
                )
            container_id = out.strip()
            self._tracked[container_id] = _Tracked(
                container_id=container_id,
                user_seg=seg,
                last_use=self.clock.monotonic(),
                live=True,
            )
            self._live[seg] = container_id
            log.info("sandbox container created user=%s id=%.12s", seg, container_id)
            return self._info(ws, self._tracked[container_id], created=True)

    async def exec(
        self,
        ws: WorkspacePaths,
        *,
        argv: Sequence[str],
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        timeout_s: float | None = None,
    ) -> ExecResult:
        seg = user_id_segment(ws.user_id)
        container_id = self._live.get(seg)
        if container_id is None:
            raise SandboxError(f"sandbox container for user {seg!r} was not ensured")
        resolved_cwd = resolve_container_cwd(cwd)
        command = compose_exec_argv(
            container_id,
            argv=argv,
            cwd=resolved_cwd,
            env=env,
            timeout_s=timeout_s,
            docker_bin=self.docker_bin,
        )
        outer = timeout_s + EXEC_KILL_GRACE_S if timeout_s is not None else None
        try:
            rc, out, err = await self._run(command, timeout=outer)
        except TimeoutError:
            # The in-container timeout(1) failed to return the client
            # (wedged daemon/transport): the backstop kill. Partial output
            # is unrecoverable at this layer — report empty, honestly.
            log.warning(
                "sandbox exec watchdog kill user=%s id=%.12s", seg, container_id
            )
            return ExecResult(
                exit_code=TIMEOUT_EXIT_CODE,
                stdout="",
                stderr=f"sandbox: exec client killed after {timeout_s}s",
                timed_out=True,
            )
        if rc == 125 or (rc != 0 and _DOCKER_TRANSPORT_RE.search(_first_line(err))):
            # The seam itself refused (container vanished / not running /
            # usage error), not the command failing. Docker reports these
            # with rc 1 *or* 125 depending on the version and failure, so
            # the discriminator is the daemon's own error line — checked
            # on the first stderr line only, because a *command's* stderr
            # shares the pipe and must not be able to masquerade as a
            # transport failure.
            raise SandboxDaemonError(
                f"docker exec failed for {seg!r} (exit {rc}): {_redact(err)[-300:]}"
            )
        tracked = self._tracked.get(container_id)
        if tracked is not None:
            tracked.last_use = self.clock.monotonic()
        # 124 means "timeout(1) fired" only when we wrapped the command —
        # an unwrapped command exiting 124 on its own stays an ordinary
        # result. (Wrapped + self-exit-124 is indistinguishable; documented
        # in docs/sandbox.md, and the tool layer treats both as failures.)
        timed_out = timeout_s is not None and rc == TIMEOUT_EXIT_CODE
        return ExecResult(
            exit_code=rc,
            stdout=out,
            stderr=err,
            timed_out=timed_out,
        )

    async def release(self, ws: WorkspacePaths) -> None:
        """Detach *this process* from the container; it keeps running so
        the next ensure reuses it and the idle-TTL sweep decides its death
        (ADR-005's long-lived model). Refusing exec after release matches
        ``FakeSandbox``: the session, not the container, is the unit."""
        seg = user_id_segment(ws.user_id)
        async with self._lock:
            container_id = self._live.pop(seg, None)
            if container_id is not None:
                tracked = self._tracked.get(container_id)
                if tracked is not None:
                    tracked.live = False
                    tracked.last_use = self.clock.monotonic()

    async def state(self, ws: WorkspacePaths) -> SandboxState:
        """Read the label ledger (``_discover``) — creates nothing, reaps
        nothing. The answer is substrate truth, not process memory: a
        container adopted at boot or left by another service reads exactly
        as live here as it does to ``ensure``.

        A managed container that exists but is not running (exited, or
        created-but-never-started by manual tampering) reports
        ``stopped``; ``ensure`` will start it, the reconcile pass will
        pop its books and the next sweep may remove it.
        """
        seg = user_id_segment(ws.user_id)
        existing = await self._discover(seg)
        if existing is None:
            return SandboxState(state="absent")
        container_id, status = existing
        return SandboxState(
            state="running" if status == "running" else "stopped",
            container_ref=container_id[:12],
        )

    async def stop(self, ws: WorkspacePaths) -> None:
        """Stop+remove this user's managed container (the reset verb,
        T17.6) and settle the books the reconcile pass would otherwise
        sweep — the mirror of that path's ``_stop_remove`` block, under
        the lock so a concurrent ``ensure`` cannot adopt what is being
        torn down. An absent container is a no-op.

        The per-user network goes with its container (T6.4's create/
        destroy pairing): under ``none`` there is no network object to
        remove, so the sweep is skipped rather than paying two docker
        calls to confirm emptiness.
        """
        seg = user_id_segment(ws.user_id)
        async with self._lock:
            existing = await self._discover(seg)
            if existing is None:
                self._live.pop(seg, None)
                return
            container_id, _ = existing
            await self._stop_remove(container_id)
            self._tracked.pop(container_id, None)
            self._live.pop(seg, None)
            if self.limits.network_mode is not NetworkMode.NONE:
                await self._sweep_networks(boot=False)

    # -- reconciliation / housekeeping --------------------------------------------

    async def reconcile(self, *, boot: bool = False) -> ReconcileReport:
        """Adopt-orphan/reap-idle/converge-capacity, in one pass.

        **boot**: adopt every managed container (label-matched, the restart
        path of ADR-005) and reap managed *networks* no container uses —
        containers killed out-of-band leave them behind.

        **every pass**: containers idle past ``limits.idle_ttl_s`` (no
        session, no exec) are stopped+removed; then, if the fleet still
        exceeds ``max_live_containers`` (typically a reload lowered it),
        the least-recently-used are stopped until it fits. Live (session-
        held) containers are swept only by the capacity convergence —
        never by TTL, because their session's next exec must find them.
        """
        rows = await self._managed_ps()
        adopted: list[str] = []
        running: list[tuple[_Tracked, bool]] = []  # (tracked, is_live_here)
        for row in rows:
            container_id = row.get("Id") or row.get("ID") or ""
            if not container_id:
                continue
            labels = _row_labels(row)
            seg = labels.get(LABEL_USER, "")
            status = (row.get("State") or row.get("Status") or "").lower()
            tracked = self._tracked.get(container_id)
            if tracked is None:
                tracked = _Tracked(
                    container_id=container_id,
                    user_seg=seg,
                    # A boot pass has no better last-use than docker's own;
                    # every pass stamps now so a re-adopt is not reaped the
                    # same instant it was discovered.
                    last_use=self.clock.monotonic(),
                    live=seg in self._live and self._live[seg] == container_id,
                )
                self._tracked[container_id] = tracked
                if boot:
                    adopted.append(seg)
            if status != "running":
                self._tracked.pop(container_id, None)
                self._live.pop(tracked.user_seg, None)
                continue
            running.append((tracked, tracked.live))

        now = self.clock.monotonic()
        idle_stopped: list[str] = []
        for tracked, is_live in running:
            if is_live:
                continue
            if now - tracked.last_use >= self.limits.idle_ttl_s:
                await self._stop_remove(tracked.container_id)
                self._tracked.pop(tracked.container_id, None)
                idle_stopped.append(tracked.user_seg)

        capacity_stopped: list[str] = []
        over = len(running) - self.limits.max_live_containers
        # LRU convergence after the idle sweep (cap lowered by reload):
        # least-recently-used first; live containers only if the overflow
        # cannot be resolved from idle ones (the operator's config change
        # outranks their session; ensure's gate protects against the
        # ordinary path).
        if over > 0:
            ordered = sorted(running, key=lambda pair: (pair[1], pair[0].last_use))
            for tracked, _live in ordered[:over]:
                await self._stop_remove(tracked.container_id)
                self._tracked.pop(tracked.container_id, None)
                self._live.pop(tracked.user_seg, None)
                capacity_stopped.append(tracked.user_seg)

        networks_removed = await self._sweep_networks(boot=boot)
        report = ReconcileReport(
            adopted=tuple(adopted),
            idle_stopped=tuple(idle_stopped),
            capacity_stopped=tuple(capacity_stopped),
            networks_removed=tuple(networks_removed),
        )
        if boot or any(
            (
                report.adopted,
                report.idle_stopped,
                report.capacity_stopped,
                report.networks_removed,
            )
        ):
            log.info("sandbox reconcile: %s", report)
        return report

    def start_housekeeping(self) -> None:
        """Begin the periodic reconcile loop (lifespan wiring is T6.8).

        Interval = ``min(idle_ttl_s/2, 300)s`` floored at 15s: the TTL may
        overshoot by at most one interval, and a reload changing it takes
        effect on this object only when the assembly replaces it — matching
        the per-generation ``SandboxLimits`` rule. With a ``FakeClock`` this
        loop would spin virtual time instead of resting, so tests drive
        :meth:`reconcile` directly; housekeeping is exercised with a real
        clock and a long interval.
        """
        if self._housekeeping is not None:
            return
        interval = max(15.0, min(self.limits.idle_ttl_s / 2, 300.0))

        async def loop() -> None:
            while True:
                await self.clock.sleep(interval)
                try:
                    await self.reconcile()
                except (SandboxDaemonError, OSError) as exc:
                    # A flapping daemon must not kill the loop (or the
                    # service): the next pass retries; ensure/exec surface
                    # the outage to real callers anyway.
                    log.warning("sandbox housekeeping: %s", exc)

        self._housekeeping = asyncio.get_running_loop().create_task(loop())

    async def stop_housekeeping(self) -> None:
        if self._housekeeping is None:
            return
        self._housekeeping.cancel()
        try:
            await self._housekeeping
        except asyncio.CancelledError:
            pass
        self._housekeeping = None

    @property
    def housekeeping_running(self) -> bool:
        return self._housekeeping is not None

    # -- internals -----------------------------------------------------------------

    def _info(
        self, ws: WorkspacePaths, tracked: _Tracked, *, created: bool
    ) -> SandboxInfo:
        return SandboxInfo(
            workspace_user=user_id_segment(ws.user_id),
            image=self.limits.image,
            network_mode=self.limits.network_mode,
            container_ref=tracked.container_id[:12],
            created=created,
        )

    async def _discover(self, seg: str) -> tuple[str, str] | None:
        """The managed container for one user, if any (any state).

        No ``--quiet`` here: docker **ignores ``--format`` when ``-q`` is
        also set** (with a stderr warning nobody reads), which would parse
        every container's state as "" and report running sandboxes as
        stopped — latent while only ``ensure`` consumed this (its
        ``docker start`` on a running container is a no-op), user-visible
        the moment ``state()`` put the word on a page (M17). The argv
        contract is pinned in test_sandbox_docker.py.
        """
        out = await self._docker(
            "ps",
            "--all",
            "--no-trunc",
            "--filter",
            f"label={LABEL_MANAGED}={LABEL_VALUE}",
            "--filter",
            f"label={LABEL_USER}={seg}",
            "--format",
            "{{.ID}} {{.State}}",
        )
        lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
        if not lines:
            return None
        # More than one can only mean manual tampering; newest wins
        # (`docker ps` lists newest-first) and the rest go to the sweeper.
        container_id, _, state = lines[0].partition(" ")
        return container_id, state.lower()

    async def _gate_capacity(self) -> None:
        out = await self._docker(
            "ps",
            "--quiet",
            "--filter",
            f"label={LABEL_MANAGED}={LABEL_VALUE}",
            "--filter",
            "status=running",
        )
        live = len([ln for ln in out.splitlines() if ln.strip()])
        if live >= self.limits.max_live_containers:
            raise SandboxCapacityError(
                f"sandbox capacity reached: {live}/{self.limits.max_live_containers} "
                "containers running; idle ones retire after "
                f"sandbox.idle_ttl_s={self.limits.idle_ttl_s:g}s"
            )

    async def _ensure_network(self, user_id: str, seg: str) -> None:
        name = user_network_name(user_id)
        internal = self.limits.network_mode is NetworkMode.INTERNAL
        args = (
            ["network", "create", "--driver", "bridge", "--internal"]
            if internal
            else [
                "network",
                "create",
                "--driver",
                "bridge",
            ]
        )
        rc, _, err = await self._run(
            [
                self.docker_bin,
                *args,
                "--label",
                f"{LABEL_MANAGED}={LABEL_VALUE}",
                "--label",
                f"{LABEL_USER}={seg}",
                name,
            ]
        )
        if rc != 0 and "already exists" not in err:
            raise SandboxDaemonError(
                f"docker network create {name!r} failed: {_redact(err)[-300:]}"
            )

    async def _sweep_networks(self, *, boot: bool) -> list[str]:
        """Remove managed networks no managed container still needs.

        Per-user networks are created and destroyed *with* the container
        (T6.4 task text): this is the destroy half. Which network a
        container needs is derivable — its name is a pure function of the
        user id the container itself carries as a label — so the sweep
        never has to trust docker's varying network-listing shapes.
        """
        del boot  # the sweep rule is the same on every pass
        rows = await self._managed_networks()
        used = {
            user_network_name(seg)
            for seg in (
                _row_labels(row).get(LABEL_USER, "") for row in await self._managed_ps()
            )
            if seg
        }
        removed: list[str] = []
        for row in rows:
            name = row.get("Name") or row.get("name") or ""
            if not name.startswith(NETWORK_PREFIX) or name in used:
                continue
            rc, _, _ = await self._run([self.docker_bin, "network", "rm", name])
            if rc == 0:
                removed.append(name)
            else:
                # Unreferenced by our books but refused by the daemon:
                # something outside this module attached to it. Leave it
                # and say so; never force.
                log.warning("sandbox network rm refused for %s (in use?)", name)
        return removed

    async def _managed_ps(self) -> list[dict]:
        out = await self._docker(
            "ps",
            "--all",
            "--no-trunc",
            "--filter",
            f"label={LABEL_MANAGED}={LABEL_VALUE}",
            "--format",
            "json",
        )
        return _parse_docker_json(out)

    async def _managed_networks(self) -> list[dict]:
        out = await self._docker(
            "network",
            "ls",
            "--no-trunc",
            "--filter",
            f"label={LABEL_MANAGED}={LABEL_VALUE}",
            "--format",
            "json",
        )
        return _parse_docker_json(out)

    async def _stop_remove(self, container_id: str) -> None:
        """Graceful stop, then rm; a dead-but-present container skips stop."""
        await self._docker("stop", "--time", "5", container_id, allow_fail=True)
        await self._docker("rm", container_id, allow_fail=True)


def _row_labels(row: Mapping) -> dict[str, str]:
    """Labels from a ``docker ps --format json`` row, tolerant of the two
    shapes in the wild: a nested dict ("Label(s)" in some CLIs) or a
    comma-joined "k=v" string."""
    raw = row.get("Label(s)", row.get("Labels", ""))
    if isinstance(raw, Mapping):
        return {str(k): str(v) for k, v in raw.items()}
    labels: dict[str, str] = {}
    for part in str(raw).split(","):
        key, sep, value = part.partition("=")
        if sep:
            labels[key.strip()] = value.strip()
    return labels


def _redact(text: str) -> str:
    """Strip anything that looks like a credential from docker stderr
    before it enters an error message/plan log (§8.6 hygiene; docker
    sometimes echoes --mount/--env values into usage errors)."""
    return re.sub(
        r"(?i)(secret|token|key|password)[=:]\S+", r"\1=<redacted>", text or ""
    )
