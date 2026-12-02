"""User-facing read-only capability views (§7: `/capabilities`, `/mcp/status`).

With open registration and no admin role (ADR-004/D3), these endpoints are
the ENTIRE window ordinary users get onto the assembled config — and the
plan is explicit about what must NOT be in it: no launch lines, no
env/header variable names, no file paths, no source hashes (§7: "给开放
注册用户一张攻击目标地图没有好处"). A visitor may learn what they can
invoke; they may not learn how the system is wired. T1.8's verification
pins that as a grep test over the raw response bodies.

Provisional, flagged honestly:

* tool blurbs/approval defaults come from ``TOOL_METADATA`` below, NOT from
  T6.1's registry — deliberately, and now only partly: nine builtins have specs
  (T6.5's file tools and T6.6's ``glob``/``grep``/``bash`` in
  ``app/tools/builtin/``), the rest of the catalog still has none (T6.7, M8–M10),
  and a registry-derived list would show users half a toolset. The table disappears when the last spec lands and T6.8 wires the
  registry in. Until then the split is pinned two ways: the key set equals the
  builtin catalog (so a migration cannot silently drop a tool), and for every tool
  that *does* have a spec its ``read_only`` flag equals the `requires_approval`
  promised here (``tests/unit/test_tools_fs.py``) — otherwise the sidebar would
  advertise a posture the permission engine contradicts.
* skill/agent rows reuse the SAME frontmatter parser as config-check
  (`app.config.check.scan_resources`) — one grammar, two consumers. They
  are re-scanned per request from the config tree, because the snapshot
  is deliberately path-free; that makes these two lists a UI PREVIEW of
  what is on disk. The authoritative, generation-pinned skill/agent
  indexes arrive with T9.2/T10.1 (§4), at which point this scan moves
  into the snapshot and the parameters here disappear.
* `/mcp/status` carries roster truth only (name/transport/enabled/
  approval); live connection state, tool counts and last-error arrive
  with the client lifecycle (T11.2).

The routers read ``store.current`` per request: after a SIGHUP reload the
very next call reflects the new generation, while executing runs keep
theirs (invariant #6).
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel

from app.config.check import scan_resources
from app.config.schema import BUILTIN_TOOL_NAMES
from app.config.snapshot import ConfigStore

# ---------------------------------------------------------------------------
# Provisional builtin-tool metadata — replaced by the specs, one milestone at a
# time: file tools (T6.5) and search/shell (T6.6) already have them; the rest
# arrive with T6.7 and M8–M10, and T6.8 is when this table goes away entirely.
# ---------------------------------------------------------------------------

#: name -> (blurb for end users, read-only?). Approval posture follows
#: ADR-009: read-only runs through, anything else asks first. Blurbs
#: deliberately avoid the red-line words from the module docstring.
TOOL_METADATA: dict[str, tuple[str, bool]] = {
    "read_file": ("read a workspace text file", True),
    "write_file": ("create or overwrite a workspace file", False),
    "edit_file": ("apply an exact-text replacement in a file", False),
    "delete_file": ("remove a workspace file", False),
    "move_file": ("rename or move a workspace file", False),
    "list_dir": ("list the entries of a workspace directory", True),
    "glob": ("find files by name pattern", True),
    "grep": ("search file contents by pattern", True),
    "bash": ("run a sandboxed shell operation in the workspace", False),
    "http_fetch": ("fetch a text response from an allowlisted site", False),
    "ask_user": ("pause to ask you a structured question", True),
    "skill_load": ("load a skill's full instructions by slug", True),
    "task": ("delegate a scoped job to a subagent", False),
    "todo_write": ("maintain the thread-level task list", False),
    "enter_plan_mode": ("switch this thread into planning", True),
    "exit_plan_mode": ("present the plan for approval", True),
}

assert set(TOOL_METADATA) == BUILTIN_TOOL_NAMES  # migration anchor (T6.5)


# ---------------------------------------------------------------------------
# Response models (T5.3 generates the TS types from these)
# ---------------------------------------------------------------------------


class CapabilityTool(BaseModel):
    name: str
    description: str
    requires_approval: bool


class CapabilitySkill(BaseModel):
    slug: str
    name: str
    description: str
    when_to_use: str | None = None


class CapabilityAgent(BaseModel):
    slug: str
    name: str
    description: str


class CapabilitiesResponse(BaseModel):
    """What this deployment lets any registered user invoke (§7).

    Deliberately absent: config version, source hashes, hook matchers,
    plugin paths, MCP launch details — the full diagnostic view belongs
    to the operator CLI (`python -m app.config report`).
    """

    tools: list[CapabilityTool]
    skills: list[CapabilitySkill]
    agents: list[CapabilityAgent]


class MCPServerStatus(BaseModel):
    name: str
    transport: Literal["stdio", "streamable_http"]
    enabled: bool
    requires_approval: bool
    #: live states (connected / counts / errors) arrive with T11.2.
    state: Literal["not_connected"] = "not_connected"
    tool_count: int | None = None
    last_error: str | None = None


# ---------------------------------------------------------------------------
# Router assembly (mount-time wiring; T5.2 puts this in app.main)
# ---------------------------------------------------------------------------


def capabilities_view(
    store: ConfigStore, *, config_dir: Path, repo_root: Path
) -> CapabilitiesResponse:
    snapshot = store.current
    catalog = snapshot.tools.tools
    tools = [
        CapabilityTool(
            name=name,
            description=TOOL_METADATA[name][0],
            requires_approval=not TOOL_METADATA[name][1],
        )
        for name in sorted(TOOL_METADATA)
        if getattr(catalog, name).enabled
    ]
    rows, _scan_issues = scan_resources(config_dir, repo_root=repo_root)
    skills = [
        CapabilitySkill(
            slug=r["slug"],
            name=r["name"],
            description=r["description"],
            when_to_use=r.get("when_to_use"),
        )
        for r in rows
        if r["kind"] == "skill"
    ]
    agents = [
        CapabilityAgent(slug=r["slug"], name=r["name"], description=r["description"])
        for r in rows
        if r["kind"] == "agent"
    ]
    return CapabilitiesResponse(tools=tools, skills=skills, agents=agents)


def mcp_status_view(store: ConfigStore) -> list[MCPServerStatus]:
    return [
        MCPServerStatus(
            name=server.name,
            transport=server.transport.value,
            enabled=server.enabled,
            requires_approval=server.requires_approval,
        )
        for server in store.current.mcp.servers
    ]


def build_router(store: ConfigStore, *, config_dir: Path, repo_root: Path) -> APIRouter:
    """Read-only routers. Mount them FIRST when assembling `app.main`
    (T5.2) and let the session/CSRF middleware (T3) wrap them — §7's
    exemption whitelist is only `login/register/healthz`; these endpoints
    REQUIRE a session, they just don't distinguish between users because
    capabilities are shared (ADR-015)."""
    router = APIRouter()

    @router.get("/capabilities", response_model=CapabilitiesResponse)
    async def capabilities() -> CapabilitiesResponse:
        return capabilities_view(store, config_dir=config_dir, repo_root=repo_root)

    @router.get("/mcp/status", response_model=list[MCPServerStatus])
    async def mcp_status() -> list[MCPServerStatus]:
        return mcp_status_view(store)

    return router
