"""The sandbox contract and the consumption of ``settings.sandbox`` (T6.3).

One sentence of threat model, because everything below follows from it
(ADR-005, plan §8.4, §13-D8): every command an agent runs executes inside a
long-lived per-workspace container whose *default* network mode is ``none`` —
no DNS, no gateway, no metadata endpoint. The sandbox is an execution
boundary, not a feature: this module therefore defines only the seam
(ensure/exec/release), the values that cross it, and how the config knobs
become concrete limits. It deliberately contains **no docker code** — that
is ``DockerSandbox``'s job in T6.4; ``FakeSandbox`` here is the reference
implementation of these semantics for unit tests.

The seam types are frozen dataclasses, not pydantic models: they are
internal runtime values (nothing here crosses the wire or lands in the DB),
and the wire-facing tool result is built by the tool layer from
:class:`ExecResult`, never from this type directly.

``ToolContext.sandbox`` stays typed ``object`` on purpose — the tools-layer
import guard bans ``app.tools -> app.sandbox`` (execution belongs to the
sandbox, argument to the tool), so the edge is structural (duck-typing) and
this docstring is the contract the tool author reads.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol, runtime_checkable

from app.config.schema import NetworkMode, SandboxConfig
from app.core.env import DEFAULT_SANDBOX_IMAGE
from app.workspace.paths import WorkspacePaths

#: Re-exported so consumers of the seam do not import ``app.core.env`` (the
#: only reader of process env); ``make sandbox-build`` falls back to it when
#: neither ``settings.sandbox.image_tag`` nor ``SANDBOX_IMAGE`` is set.
DEFAULT_IMAGE = DEFAULT_SANDBOX_IMAGE

#: Exit code convention for a run killed by its sandbox-side timeout. Matches
#: GNU ``timeout(1)`` so a shell-level 124 and a seam-level 124 mean the same
#: thing to the tool layer (T6.6 translates it into model-readable text).
TIMEOUT_EXIT_CODE = 124

#: ``settings.yaml`` type for ``sandbox.memory`` is pattern-checked
#: (``SizeSpecStr``), but the *value* still has to become bytes before
#: anything can enforce or sanity-check it (§8.10b sizing rule).
_SIZE_PATTERN = re.compile(r"^(\d+)(?:([kmgt])([bm])?)?$", re.IGNORECASE)
_SIZE_UNITS = {"k": 1024, "m": 1024**2, "g": 1024**3, "t": 1024**4}


class SandboxError(RuntimeError):
    """Base for every sandbox-side failure that is *not* a command result.

    A non-zero exit code is a normal :class:`ExecResult`, never an exception;
    ``SandboxError`` and its subclasses are for the seam itself refusing to
    do the work (container missing, capacity gate closed, docker gone).
    """


class SandboxCapacityError(SandboxError):
    """``max_live_containers`` is full (§8.10b's 429 path).

    Raised by :meth:`Sandbox.ensure` — never by ``exec``. The gate refuses
    *growth* only; reusing a live workspace never trips it, and the LRU
    convergence that brings an over-cap fleet back down runs in
    ``reconcile``, not here (an ensure must not silently tear down another
    user's live container to make room for itself).
    """


class SandboxDaemonError(SandboxError):
    """The docker substrate itself is unavailable or non-conforming.

    The fail-fast vocabulary of ``DockerSandbox.probe`` (ADR-005: daemon
    reachable, cgroup v2, the network capabilities the configured mode
    needs, the image present) — and of any docker CLI call that fails with
    docker's own error rather than the command's exit code.
    """


@dataclass(frozen=True)
class ExecResult:
    """One completed in-container command.

    ``stdout``/``stderr`` are already decoded (UTF-8 with replacement):
    the container emits bytes, and a tool must never have to guess an
    encoding. Both are the *full* capture — size capping is the tool
    layer's job (T6.1 ``ToolLimits.max_result_bytes`` + dispatcher spill,
    T6.2), because only the tool knows which half matters to the model.
    """

    exit_code: int
    stdout: str
    stderr: str
    #: True when the command was killed for exceeding ``timeout_s``
    #: (contract: implementations kill the process group, then report).
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out


@dataclass(frozen=True)
class SandboxInfo:
    """What :meth:`Sandbox.ensure` reports back about the live container."""

    workspace_user: str
    image: str
    network_mode: NetworkMode
    #: Implementation-side handle: container id for DockerSandbox (T6.4),
    #: a synthetic per-workspace id for FakeSandbox. Never parsed — only
    #: logged/compared.
    container_ref: str
    #: True on the call that actually created the underlying container,
    #: False on reuse (the restart-reconciliation path of ADR-005 makes
    #: reuse the common case, so tests need to observe it).
    created: bool = False


@dataclass(frozen=True)
class SandboxState:
    """What :meth:`Sandbox.state` reports about one workspace's container.

    Two facts only, on purpose: presence and the container handle come
    from the substrate, while image/network/TTL are *deployment
    configuration* — the status surface (T17.3) reads those from the live
    config snapshot rather than the seam, so neither can drift into a
    stale copy of the other.
    """

    state: Literal["absent", "running", "stopped"]
    #: Short container id, display-only — same rule as
    #: :attr:`SandboxInfo.container_ref`: logged/compared, never parsed.
    container_ref: str | None = None


@dataclass(frozen=True)
class SandboxLimits:
    """The *consumed* form of ``settings.sandbox``: every guardrail a
    sandbox implementation enforces, resolved once per config generation.

    This is the single place ``sandbox.memory`` becomes bytes and the image
    reference is decided, so the §8.10b sizing rule (``containers × memory
    ≲ 1/3 host RAM``), config-check, and the container flags in T6.4 all
    read the same numbers instead of re-deriving them.

    Frozen and copied wholesale into the sandbox at assembly time
    (invariant #6): a SIGHUP between ``ensure`` and ``exec`` must not
    change the limits of a running container.
    """

    memory_bytes: int
    cpus: float
    pids_limit: int
    network_mode: NetworkMode
    max_live_containers: int
    idle_ttl_s: float
    image: str
    #: Which configuration decided ``image`` — for logs and the
    #: ``config dump`` audit trail, never for behavior.
    image_source: str = field(default="")

    @classmethod
    def from_config(
        cls,
        cfg: SandboxConfig,
        *,
        env_image: str = DEFAULT_IMAGE,
    ) -> SandboxLimits:
        """Resolve one ``SandboxConfig`` into enforced limits.

        ``env_image`` is the deployment-side fallback (``SANDBOX_IMAGE``);
        the config generation always wins when it names a tag, because
        "which toolchain the agent can rely on" is a reviewed decision
        (T6.3: 镜像版本与 ``settings.sandbox.image_tag`` 绑定).
        """
        image, source = resolve_sandbox_image(cfg.image_tag, env_image)
        return cls(
            memory_bytes=parse_size_spec(cfg.memory),
            cpus=cfg.cpus,
            pids_limit=cfg.pids_limit,
            network_mode=NetworkMode(cfg.network_mode),
            max_live_containers=cfg.max_live_containers,
            idle_ttl_s=cfg.idle_ttl_s,
            image=image,
            image_source=source,
        )


def parse_size_spec(spec: str) -> int:
    """``"2g"``/``"512mb"``/``"4096"`` -> bytes.

    Accepts exactly the ``SizeSpecStr`` grammar (schema.py: digits plus an
    optional k/m/g/t suffix, case-insensitive, optional trailing ``b``) and
    raises ``SandboxError`` otherwise — a config value that reaches here
    unparsed means a caller bypassed the pydantic model, which is a bug
    worth naming rather than a default worth guessing.
    """
    match = _SIZE_PATTERN.match(spec.strip())
    if match is None:
        raise SandboxError(f"not a size spec (digits + optional k/m/g/t): {spec!r}")
    digits, unit, _ = match.groups()
    value = int(digits)
    return value * _SIZE_UNITS[unit.lower()] if unit else value


def resolve_sandbox_image(
    config_tag: str | None,
    env_image: str = DEFAULT_IMAGE,
) -> tuple[str, str]:
    """Decide the image reference: ``settings.sandbox.image_tag`` >
    ``SANDBOX_IMAGE`` env > ``DEFAULT_IMAGE``; returns (image, source)."""
    if config_tag is not None and config_tag.strip():
        return config_tag.strip(), "settings.sandbox.image_tag"
    if env_image and env_image != DEFAULT_IMAGE:
        return env_image, "env SANDBOX_IMAGE"
    return DEFAULT_IMAGE, "default"


@runtime_checkable
class Sandbox(Protocol):
    """Execution seam: one long-lived container per workspace (ADR-005).

    Implementations: ``DockerSandbox`` (:mod:`app.sandbox.docker`, T6.4,
    production), ``FakeSandbox`` (:mod:`app.sandbox.fake`, the hermetic
    reference twin), ``LocalSandbox`` (dev-only, behind
    ``ALLOW_LOCAL_SANDBOX=1``; lands with the assembly that needs it).
    Callers are the *tool layer*, and only through tools that declare they
    run in-container (bash/search in T6.6) — fs tools stay host-side on
    the bind mount per ADR-006.

    Lifecycle rules every implementation owes the caller:

    * :meth:`ensure` is idempotent and cheap when the container is already
      live; it is also where the capacity gate (``max_live_containers``)
      applies, and must raise (``SandboxCapacityError`` in T6.4) rather
      than silently evict.
    * :meth:`exec` never mutates sandbox-side state except through the
      command itself; ``cwd=None`` means the workspace root (``/work``).
      ``env`` is merged over the implementation's allowlisted baseline —
      callers cannot inject ``PATH`` or provider credentials this way.
    * On ``timeout_s`` expiry the implementation kills the process group
      and returns ``ExecResult(timed_out=True, exit_code=TIMEOUT_EXIT_CODE)``;
      it never lets a wedged container hang the run (the dispatcher's
      per-tool timeout in T6.2 is the *outer* bound; this is the inner one
      that actually frees resources).
    * :meth:`release` detaches this *session* from the workspace; whether
      the container keeps living for the idle-TTL recycler (T6.4's
      ``reconcile``) is an implementation detail, not visible here.
    * :meth:`state` answers what the substrate holds for this workspace
      *right now* — across processes and restarts, because the docker
      ledger is container labels, not this process's memory. It never
      creates, starts, or reaps anything, and "no container" is a normal
      answer (``absent``), never an error; substrate failures raise
      :class:`SandboxDaemonError` like any other seam refusal.
    * :meth:`stop` tears the container down (not just this session's
      hold on it) plus whatever per-user bookkeeping the reconcile pass
      would otherwise sweep; idempotent — an absent container is a
      no-op. Where ``release`` is a session leaving, ``stop`` is the
      container dying.
    """

    async def ensure(self, ws: WorkspacePaths) -> SandboxInfo: ...

    async def exec(
        self,
        ws: WorkspacePaths,
        *,
        argv: Sequence[str],
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        timeout_s: float | None = None,
    ) -> ExecResult: ...

    async def release(self, ws: WorkspacePaths) -> None: ...

    async def state(self, ws: WorkspacePaths) -> SandboxState: ...

    async def stop(self, ws: WorkspacePaths) -> None: ...


def sandbox_limits(snapshot: object) -> SandboxLimits:
    """Convenience for assembly code (T6.8): limits out of a live snapshot.

    Typed loosely on purpose — the caller holds a ``ConfigSnapshot`` and
    ``app.sandbox`` must not grow an import cycle around it; we read the
    ``settings.sandbox`` attribute structurally and re-raise mistakes as
    ``SandboxError`` naming the path that was missing.
    """
    settings = getattr(snapshot, "settings", None)
    cfg = getattr(settings, "sandbox", None)
    if not isinstance(cfg, SandboxConfig):
        raise SandboxError("snapshot.settings.sandbox is not a SandboxConfig")
    return SandboxLimits.from_config(cfg)
