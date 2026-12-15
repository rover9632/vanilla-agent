"""The MCP launch plan: ``config/mcp.yaml`` as spawn-ready values (T11.1, ADR-007).

:func:`build_mcp_plan` turns a validated :class:`~app.config.schema.MCPConfig`
into an :class:`MCPPlan` — the closed set of things ``clients.py`` (T11.2)
needs to connect every rostered server, with nothing left to re-parse and
nothing secret in plain sight. Four decisions are worth their provenance:

- **the plan is built per snapshot generation, not stored on the snapshot.**
  ``ConfigSnapshot.mcp`` stays the raw roster because the loader door owns
  its findings' source/line attribution; the plan is derived once per
  generation by the lifespan wiring (T11.2), the same way provider
  credentials travel with the snapshot and clients are keyed by generation
  (ADR-011). §2's ``MCPPlan(+已连工具)`` box grows its connected tools in
  ``clients.py`` — this module deliberately holds no SDK types, so importing
  it costs nothing while the SDK's client tree (ADR-007) is irrelevant.
- **path doctrine lives in the loader, and this module re-audits through
  it.** :func:`app.config.loader.declared_path_problems` is the single
  author of "is this argv token a path, and does it escape config/";
  ``mcp.yaml`` gets judged by the same door as ``plugins.yaml``/
  ``hooks.yaml`` (boot refuses, reload keeps the old snapshot,
  ``config-check`` reports the same finding). The re-audit here is
  defence-in-depth for hand-built inputs: plugin-contributed servers
  (T12.4) bypass the base-document stage, and a plan builder that quietly
  emitted an escaping command would be a second answer to that question.
- **disabled servers stay in the plan.** ``GET /mcp/status`` (T11.5) must
  tell "disabled" from "absent", so the plan keeps every roster entry and
  :attr:`MCPPlan.connectable` narrows to what actually gets launched.
- **secrets never leave ``SecretStr``.** ``env``/``headers`` values arrived
  through ``${env:VAR}`` expansion (resolved values, file contents may not
  carry secrets — plan §5) and stay unwrapped-by-default here, so a plan
  that lands in a log or a report reprs as ``**********``. Unpacking is
  ``clients.py``'s explicit act at spawn time.

A relative argv word without a path prefix (``config/mcp/fs-root``, plan
§5's example) is *opaque to the gates but not to the child*: stdio servers
are spawned with ``cwd`` = the repo root (carried per entry), which pins
what such a word means — this is the one fact a T11.2 connector must not
forget, and it lives in :attr:`MCPServerPlan.cwd` rather than in prose.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import SecretStr

from app.config.loader import declared_path_problems, resolve_repo_relative
from app.config.schema import MCPConfig, MCPServerConfig, MCPTransport

__all__ = [
    "MCPPlan",
    "MCPPlanError",
    "MCPServerPlan",
    "build_mcp_plan",
]


@dataclass(frozen=True)
class MCPServerPlan:
    """One roster entry, resolved to launch shape.

    The transport halves are XOR by ``__post_init__`` — the same shape the
    schema pins for config files, pinned again because this class is also
    constructible by tests and by T12's plugin path, and a wrong-shape entry
    must not survive its constructor long enough to reach a connector.
    """

    name: str
    transport: MCPTransport
    #: Per-server value, already fallen through to the roster default —
    #: consumers never re-implement the two-layer timeout rule.
    connect_timeout_s: float
    #: T11.3's hook: every tool on this server asks by default.
    requires_approval: bool
    #: Roster truth is kept (status reporting), launch filters via
    #: :attr:`MCPPlan.connectable`.
    enabled: bool
    # -- transport=stdio --------------------------------------------------
    #: PATH-lookup name (``npx``) or an exec-ready path: a relative
    #: ``./``-claim has been anchored to the repo root by the builder.
    command: str | None = None
    args: tuple[str, ...] = ()
    env: Mapping[str, SecretStr] = field(default_factory=dict)
    #: stdio children resolve bare relative argv words against this
    #: directory (the repo root; see module docstring).
    cwd: Path | None = None
    # -- transport=streamable_http ----------------------------------------
    url: str | None = None
    headers: Mapping[str, SecretStr] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.transport is MCPTransport.STDIO:
            if self.command is None:
                raise ValueError(f"stdio plan {self.name!r} requires command")
            if self.url is not None or self.headers:
                raise ValueError(f"stdio plan {self.name!r} must not carry url/headers")
            if self.cwd is None:
                raise ValueError(f"stdio plan {self.name!r} requires cwd")
        else:
            if self.url is None:
                raise ValueError(f"streamable_http plan {self.name!r} requires url")
            if self.command is not None or self.args or self.env or self.cwd:
                raise ValueError(
                    f"streamable_http plan {self.name!r} must not carry "
                    "command/args/env/cwd"
                )


@dataclass(frozen=True)
class MCPPlan:
    """The whole roster in launch shape, config-file order preserved."""

    servers: tuple[MCPServerPlan, ...]

    def __post_init__(self) -> None:
        names = [server.name for server in self.servers]
        dup = sorted({n for n in names if names.count(n) > 1})
        if dup:
            raise ValueError(f"duplicate MCP plan server(s): {', '.join(dup)}")

    @property
    def connectable(self) -> tuple[MCPServerPlan, ...]:
        """What ``clients.py`` actually launches: enabled entries only."""
        return tuple(server for server in self.servers if server.enabled)

    def by_name(self, name: str) -> MCPServerPlan | None:
        for server in self.servers:
            if server.name == name:
                return server
        return None


class MCPPlanError(ValueError):
    """Plan refused; carries EVERY problem (collect, never fail-fast — the
    same contract the config doors use)."""

    def __init__(self, problems: tuple[str, ...]) -> None:
        self.problems = problems
        super().__init__("MCP plan refused:\n  " + "\n  ".join(problems))


def _launch_command(command: str, repo_root: Path) -> str:
    """Anchor a slash-bearing relative command to the repo root.

    execvp semantics make ``config/mcp/bin/srv`` (and any ``./`` variant) a
    cwd-relative path; absolutizing removes the cwd from the answer. Bare
    names stay bare — PATH lookup is their whole point. The loader's path
    doctrine already refused anything escaping config/, so the only
    relative forms that reach here are PATH names or config-contained
    claims.
    """
    if "/" in command and not command.startswith("/"):
        return resolve_repo_relative(repo_root, command)
    return command


def _launch_arg(token: str, repo_root: Path) -> str:
    """Anchor an explicit ``./``-claim inside an argv token; pass the rest.

    Flag spelling (``--root=./x`` -> ``--root=/abs/x``) is preserved because
    the ``=`` split is ours, made with the same rule
    :func:`app.config.loader.declared_path_problems` uses — one shape for
    judging and rewriting, or the two drift.
    """
    if token.startswith("-") and "=" in token:
        prefix, value = token.split("=", 1)
        sep = "="
    else:
        prefix, sep, value = "", "", token
    if not value.startswith("./"):
        return token
    anchored = resolve_repo_relative(repo_root, value)
    return f"{prefix}={anchored}" if sep else anchored


def build_mcp_plan(
    mcp: MCPConfig,
    *,
    repo_root: Path,
    config_dir: Path,
) -> MCPPlan:
    """Derive the launch plan for one roster (module docstring for the who/when).

    Raises:
        MCPPlanError: an escaping/claiming argv token reached a model that
            never passed the loader's containment stage (a hand-built or
            plugin-contributed roster). ``mcp.yaml`` loaded through the
            normal doors cannot produce this — the door already refused it.
    """
    problems: list[str] = []
    for index, server in enumerate(mcp.servers):
        if server.transport is not MCPTransport.STDIO:
            continue
        judged: list[tuple[str, str, bool]] = []
        if server.command is not None:
            judged.append((f"servers[{index}].command", server.command, True))
        judged += [
            (f"servers[{index}].args[{arg_index}]", token, False)
            for arg_index, token in enumerate(server.args)
        ]
        for path, token, in_command in judged:
            problem = declared_path_problems(
                token,
                repo_root=repo_root,
                config_dir=config_dir,
                in_command=in_command,
            )
            if problem is not None:
                problems.append(f"server {server.name!r} at {path}: {problem}")
    if problems:
        raise MCPPlanError(tuple(problems))
    return MCPPlan(servers=tuple(_server_plan(s, mcp, repo_root) for s in mcp.servers))


def _server_plan(
    server: MCPServerConfig, roster: MCPConfig, repo_root: Path
) -> MCPServerPlan:
    stdio = server.transport is MCPTransport.STDIO
    return MCPServerPlan(
        name=server.name,
        transport=server.transport,
        connect_timeout_s=(
            server.connect_timeout_s
            if server.connect_timeout_s is not None
            else roster.connect_timeout_s
        ),
        requires_approval=server.requires_approval,
        enabled=server.enabled,
        command=(
            _launch_command(server.command, repo_root)
            if stdio and server.command is not None
            else None
        ),
        args=tuple(_launch_arg(token, repo_root) for token in server.args)
        if stdio
        else (),
        env=dict(server.env) if stdio else {},
        cwd=repo_root if stdio else None,
        url=str(server.url) if server.url is not None else None,
        headers=dict(server.headers),
    )
