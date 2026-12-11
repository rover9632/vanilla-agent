"""Shared fixtures for the T6.1 tool-layer tests.

Same role :mod:`http_app` plays for the API tests: the plumbing lives here so a
test module reads as assertions rather than as construction code.

:meth:`make_snapshot` follows ``test_agent_context.py``'s helper — a snapshot
assembled through the real pydantic models, so a config-shape mistake is caught
the way production would catch it rather than being papered over by a hand-built
object. ``sources`` is left empty, which makes
:meth:`ConfigSnapshot.source_for` answer with the default layout names (the
finding paths a test asserts on are then stable).
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from app.config.merge import Origin
from app.config.schema import (
    HookConfig,
    MCPConfig,
    MCPServerConfig,
    MCPTransport,
    PermissionsConfig,
    PluginsConfig,
    Settings,
    ToolConfig,
)
from app.config.snapshot import ConfigSnapshot
from app.core.clock import DEFAULT_FAKE_START
from app.skills.index import SkillIndex
from app.subagents.index import AgentIndex
from app.tools.base import (
    TOOL_ARGS_MODEL_CONFIG,
    ToolContext,
    ToolKind,
    ToolNamespace,
    ToolResult,
    ToolSpec,
)


class ReadFileArgs(BaseModel):
    """A realistic builtin shape: one required field, two optional ones."""

    model_config = TOOL_ARGS_MODEL_CONFIG

    path: str = Field(description="workspace-relative path")
    offset: int = Field(default=0, ge=0)
    limit: int | None = None


class NoArgs(BaseModel):
    model_config = TOOL_ARGS_MODEL_CONFIG


async def ok_handler(_ctx: ToolContext, _args: Any) -> ToolResult:
    """A handler that exists — the difference between a *declared* tool and a
    callable one is what ``handler=None`` encodes (§4, T6.1)."""
    return ToolResult.text("done")


def make_snapshot(
    *,
    tools: Any | None = None,
    mcp_servers: list[MCPServerConfig] | None = None,
    version: int = 1,
    sandbox: dict[str, Any] | None = None,
    skills: Any = None,
    agents: Any = None,
) -> ConfigSnapshot:
    """A snapshot with only what a tool test needs set explicitly.

    ``tools`` is a validated :class:`ToolConfig` (use :func:`tools_config` for
    the dict form); ``sandbox`` overrides individual ``settings.sandbox`` keys
    (T6.6 needs a network mode other than the default ``none``).
    """
    settings = Settings.model_validate(
        {
            "provider": {
                "base_url": "https://llm.example.com/v1",
                "api_key": "sk-test-not-a-real-key",
                "model_name": "m-base",
            },
            "limits": {"max_turns": 4},
            **({"sandbox": sandbox} if sandbox is not None else {}),
        }
    )
    mcp = MCPConfig(servers=list(mcp_servers or []))
    return ConfigSnapshot(
        version=version,
        loaded_at=DEFAULT_FAKE_START,
        sources=(),
        settings=settings,
        tools=tools if tools is not None else ToolConfig(),
        permissions=PermissionsConfig.model_validate({}),
        hooks=HookConfig(),
        mcp=mcp,
        plugins=PluginsConfig(),
        skills=skills if skills is not None else SkillIndex(),
        agents=agents if agents is not None else AgentIndex(),
        # ConfigSnapshot.__post_init__ requires provenance aligned 1:1 with the
        # merged entries, exactly as the merge layer (T1.4) produces it.
        mcp_origins=tuple(
            Origin(source="config/mcp.yaml", index=index)
            for index in range(len(mcp.servers))
        ),
    )


def tools_config(payload: dict[str, Any]) -> ToolConfig:
    """``tools.yaml`` shape, validated for real (typos in field names raise)."""
    return ToolConfig.model_validate(payload)


def mcp_server(name: str, *, enabled: bool = True) -> MCPServerConfig:
    return MCPServerConfig(
        name=name,
        transport=MCPTransport.STDIO,
        command="true",
        enabled=enabled,
    )


def builtin_spec(
    name: str = "read_file",
    *,
    description: str = "read a workspace text file",
    kind: ToolKind = ToolKind.READ,
    args_model: Any = ReadFileArgs,
    handler: Any = ok_handler,
    **flags: Any,
) -> ToolSpec:
    return ToolSpec.builtin(
        name, description, args_model, kind, handler=handler, **flags
    )


def external_spec(
    name: str = "mcp__docs__search",
    *,
    namespace: ToolNamespace = ToolNamespace.MCP,
    kind: ToolKind = ToolKind.READ,
    schema: dict[str, Any] | None = None,
    handler: Any = ok_handler,
    description: str = "search the docs",
    **flags: Any,
) -> ToolSpec:
    return ToolSpec.external(
        name,
        description,
        namespace,
        kind,
        schema
        if schema is not None
        else {"type": "object", "properties": {"q": {"type": "string"}}},
        handler=handler,
        **flags,
    )


def sandbox_context(
    workspace: Any,
    sandbox: Any = None,
    *,
    budget: int = 65536,
    timeout_s: float = 60.0,
    snapshot: Any = None,
    thread_id: str = "t1",
    run_id: str = "r1",
    call_id: str = "c1",
    user_id: str | None = None,
) -> ToolContext:
    """A :class:`ToolContext` for the in-container tools (T6.6).

    ``sandbox`` is whatever object the assembly would inject — a ``FakeSandbox``, a
    real one, or ``None`` to test the refusal. Identity defaults to one user in one
    thread; the in-container tests that need a second thread or user pass them.
    """
    from app.core.clock import FakeClock
    from app.core.principal import Principal
    from app.tools.base import ToolLimits

    return ToolContext(
        principal=Principal(user_id or workspace.user_id),
        thread_id=thread_id,
        run_id=run_id,
        call_id=call_id,
        workspace=workspace,
        limits=ToolLimits(timeout_s=timeout_s, max_result_bytes=budget),
        snapshot=snapshot if snapshot is not None else make_snapshot(),
        clock=FakeClock(),
        sandbox=sandbox,
    )
