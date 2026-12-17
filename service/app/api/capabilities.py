"""User-facing read-only capability views (§7: `/capabilities`, `/mcp/status`).

With open registration and no admin role (ADR-004/D3), these endpoints are
the ENTIRE window ordinary users get onto the assembled config — and the
plan is explicit about what must NOT be in it: no launch lines, no
env/header variable names, no file paths, no source hashes (§7: "给开放
注册用户一张攻击目标地图没有好处"). A visitor may learn what they can
invoke; they may not learn how the system is wired. T1.8's verification
pins that as a grep test over the raw response bodies.

Provisional, flagged honestly:

* tools come from the specs themselves (T6.8): ``app/tools/builtin`` is the single
  authority for a builtin's blurb and its approval posture, so the sidebar cannot
  advertise a tool the runtime does not have or a posture the dispatcher contradicts.
  The consequence is deliberate and worth stating: a name that ``tools.yaml`` enables
  but this build has not implemented (``task`` until M10, ``todo_write`` with M8's
  later items) is **absent** here rather than listed-as-unavailable. This view
  answers "what can I invoke", and six cards that all fail with "not wired in this
  build" answer a different question badly.
* the blurb is the spec's first sentence, which was written for a model rather than
  for a user — short and accurate, occasionally imperative in voice ("Replace
  old_string with new_string…"). Rewriting twelve blurbs is a copy task, not a second
  source of truth; the alternative (a table of user prose beside the specs) is exactly
  the drift this milestone removed.
* **skills and agents come from the snapshot, not from disk** (T9.2, T10.1):
  `store.current.skills` / `store.current.agents` are the same generation-pinned indexes
  the service assembled, so this list cannot describe a resource the running snapshot
  does not have — and a request no longer re-walks `config/`. Before those two slices
  both lists were a preview of whatever was on disk at request time.

The consequence for the router's shape: it needs no filesystem arguments any more.
`config_dir`/`repo_root` survived on `build_router` only because `scan_agents` read the
`agents/` directory per request; with `AgentIndex` in the snapshot the last reader is
gone, so `GET /capabilities` is now a pure read of `store.current`.

* `/mcp/status` joins two truths per server (T11.5): the ROSTER (what the
  generation's files say — name/transport/enabled/approval, read from
  ``store.current``) and the LIVE state (what the connections are doing right
  now — ``MCPClients``' health, catalog count, sanitized last error). A server
  the roster knows but the manager has no live entry for reads
  ``not_connected``; the reverse (a live entry the roster lost) cannot render,
  because the roster drives the rows — a server removed by reload disappears
  from this view with its generation, which is the honest reading.

The routers read ``store.current`` per request: after a SIGHUP reload the
very next call reflects the new generation, while executing runs keep
theirs (invariant #6).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, Literal

from fastapi import APIRouter
from pydantic import BaseModel

from app.config.snapshot import ConfigStore
from app.tools.base import ToolSpec
from app.tools.builtin import BUILTIN_TOOL_SPECS

if TYPE_CHECKING:  # pragma: no cover - annotations only (PEP 563)
    from app.mcp.clients import MCPClients

# ---------------------------------------------------------------------------
# Builtin tools, derived from their specs (T6.8)
# ---------------------------------------------------------------------------

#: How much of a spec description a capability row carries. The specs are written for
#: the model and run to several sentences; a sidebar row is one. Cut at the first
#: sentence end so the row is a clause rather than a word chopped in half.
CAPABILITY_BLURB_MAX_CHARS: Final = 160


def _blurb(description: str) -> str:
    """The spec's first sentence, bounded — the tool's one-line summary for a human.

    First *line* is not enough: a spec description is one wrapped paragraph, and the
    line boundary is a source-formatting accident. A sentence is what the author meant
    to be self-contained, which is the same reason the catalog projection
    (``app.agent.context``) takes the first line of a *foreign* description: the leading
    clause is the only part guaranteed to survive a rewrite of the detail below it.
    """
    first = description.strip().splitlines()[0].strip()
    if len(first) <= CAPABILITY_BLURB_MAX_CHARS:
        return first
    window = first[:CAPABILITY_BLURB_MAX_CHARS]
    cut = max(window.rfind(". "), window.rfind("? "), window.rfind("! "))
    if cut <= 0:
        return window.rstrip() + "…"
    return window[: cut + 1]


#: name -> spec, for every builtin this build can actually serve: the declared name
#: plus a handler. Six of the sixteen catalog names are declared-but-unimplemented
#: (M8–M10), and a tool nobody implements is not a capability.
def implemented_tools() -> dict[str, ToolSpec]:
    """The spec table, keyed by name. A function rather than a module constant so the
    import of :mod:`app.tools.builtin` stays out of this module's import graph for the
    CLI paths that build the router without ever calling it."""
    return {spec.name: spec for spec in BUILTIN_TOOL_SPECS if spec.handler is not None}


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
    #: Live state (T11.5), from :class:`app.mcp.clients.MCPClients`:
    #: ``not_connected`` = rostered but no live entry (disabled, not yet
    #: started, or removed); the manager's ``disabled`` health folds into it —
    #: the row's own ``enabled`` bit is the fact, the state must not restate
    #: it as a second truth. ``last_error`` is the manager's SANITIZED text
    #: (§7: no command line, no env names, no endpoint details).
    state: Literal["not_connected", "connecting", "connected", "degraded"] = (
        "not_connected"
    )
    tool_count: int | None = None
    last_error: str | None = None


# ---------------------------------------------------------------------------
# Router assembly (mount-time wiring; T5.2 puts this in app.main)
# ---------------------------------------------------------------------------


def capabilities_view(store: ConfigStore) -> CapabilitiesResponse:
    snapshot = store.current
    catalog = snapshot.tools.tools
    specs = implemented_tools()
    tools = [
        CapabilityTool(
            name=name,
            description=_blurb(specs[name].description),
            # ADR-009's posture, read off the spec that will be executed rather than
            # restated here: read-only runs through, anything else asks. The engine
            # (T7.2) consumes the same flag, so the sidebar and the gate cannot
            # disagree about which tools a user is being asked to approve.
            requires_approval=not specs[name].read_only,
        )
        for name in sorted(specs)
        if getattr(catalog, name).enabled
    ]
    skills = [
        CapabilitySkill(
            slug=entry.doc.slug,
            name=entry.doc.frontmatter.name,
            description=entry.doc.frontmatter.description,
            when_to_use=entry.doc.frontmatter.when_to_use,
        )
        for entry in snapshot.skills
    ]
    agents = [
        CapabilityAgent(
            slug=entry.doc.name,
            name=entry.doc.frontmatter.name,
            description=entry.doc.frontmatter.description,
        )
        for entry in snapshot.agents
    ]
    return CapabilitiesResponse(tools=tools, skills=skills, agents=agents)


#: Live-state vocabulary this view publishes; ``disabled`` is deliberately
#: absent (the row's ``enabled`` bit owns that fact).
_STATE_TO_WIRE: Final[dict[str, str]] = {
    "connecting": "connecting",
    "connected": "connected",
    "degraded": "degraded",
}


def mcp_status_view(
    store: ConfigStore, manager: MCPClients | None = None
) -> list[MCPServerStatus]:
    live = {s.name: s for s in manager.status()} if manager is not None else {}
    rows: list[MCPServerStatus] = []
    for server in store.current.mcp.servers:
        health = live.get(server.name)
        state = (
            _STATE_TO_WIRE.get(health.health.value, "not_connected")
            if health
            else "not_connected"
        )
        rows.append(
            MCPServerStatus(
                name=server.name,
                transport=server.transport.value,
                enabled=server.enabled,
                requires_approval=server.requires_approval,
                state=state,  # type: ignore[arg-type]  # literal-checked by the map
                tool_count=len(manager.tools(server.name))
                if manager is not None
                else None,
                last_error=health.last_error if health is not None else None,
            )
        )
    return rows


def build_router(store: ConfigStore, mcp: MCPClients | None = None) -> APIRouter:
    """Read-only routers. Mount them FIRST when assembling `app.main`
    (T5.2) and let the session/CSRF middleware (T3) wrap them — §7's
    exemption whitelist is only `login/register/healthz`; these endpoints
    REQUIRE a session, they just don't distinguish between users because
    capabilities are shared (ADR-015).

    Takes the store and nothing else since T10.1: every row is a read of
    ``store.current``, so this router cannot describe a file the running generation
    never assembled (and no request touches the filesystem)."""
    router = APIRouter()

    @router.get("/capabilities", response_model=CapabilitiesResponse)
    async def capabilities() -> CapabilitiesResponse:
        return capabilities_view(store)

    @router.get("/mcp/status", response_model=list[MCPServerStatus])
    async def mcp_status() -> list[MCPServerStatus]:
        return mcp_status_view(store, mcp)

    return router
