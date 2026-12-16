"""Unit tests for app.mcp.bridge (docs/plan.md T11.3).

Verification per the plan column: ``mcp__<server>__<tool>`` registration with
schema passthrough, result normalization (text/image/resource) with honest
placeholders, errors settling as failures, and the annotations -> default
permission matrix — the fail-closed half of which is the plan's
"不自动放行": a server's self-declared ``readOnlyHint`` NEVER auto-allows
while its server ``requires_approval`` stands (the annotation is untrusted
input per §8.5; the operator's reviewed bit is what exempts). On top:
name sanitation with collision-drop findings (silent renaming would weld
ambiguity into the permission grammar), per-tool drop on a broken server
schema without losing the server's other tools, handlers addressing the RAW
tool name while the registry identity is sanitized, and the (version,
mcp-epoch) cache key of ToolRegistries — a catalog change rebuilds for
FUTURE runs while the same key is served from cache, not re-derived per run.

The manager here is a duck-typed stub (tools/client/epoch); the real
full-stack cases — approval cards, untrusted wrapping, tool rows — are
``test_mcp_bridge_e2e.py``.
"""

from __future__ import annotations

from typing import Any, cast

from mcp import types
from pydantic import BaseModel

from app.agent.assembly import ToolRegistries
from app.config.schema import MCPConfig, MCPServerConfig, MCPTransport, ToolConfig
from app.mcp.bridge import (
    McpToolBridge,
    build_mcp_specs,
    mcp_tool_name,
    normalize_call_result,
)
from app.tools.base import ToolSpec

# ---------------------------------------------------------------------------
# stubs
# ---------------------------------------------------------------------------


class StubManager:
    """Duck-types the MCPClients surface the bridge reads."""

    def __init__(self) -> None:
        self.catalogs: dict[str, tuple[types.Tool, ...]] = {}
        self.clients: dict[str, Any] = {}
        self.epoch = 0

    def tools(self, name: str) -> tuple[types.Tool, ...]:
        return self.catalogs.get(name, ())

    def client(self, name: str) -> Any | None:
        return self.clients.get(name)

    async def call_tool(
        self, server: str, tool: str, arguments: dict[str, Any], *, run: Any = None
    ) -> Any | None:
        client = self.clients.get(server)
        if client is None:
            return None
        return await client.call_tool(tool, arguments)


class StubClient:
    def __init__(self, results: list[Any], raises: BaseException | None = None) -> None:
        self.results = results
        self.raises = raises
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call_tool(
        self, name: str, arguments: dict[str, Any] | None = None
    ) -> Any:
        self.calls.append((name, dict(arguments or {})))
        if self.raises is not None:
            raise self.raises
        return self.results.pop(0)


class Snap:
    """The three attributes of a snapshot the bridge and registry build read."""

    def __init__(self, mcp: MCPConfig, version: int = 1) -> None:
        self.mcp = mcp
        self.version = version
        self.tools = ToolConfig()

    def source_for(self, filename: str) -> str:
        return f"config/{filename}"


def tool(
    name: str, *, read: bool | None = None, dest: bool | None = None
) -> types.Tool:
    ann = (
        None
        if read is None and dest is None
        else types.ToolAnnotations(read_only_hint=read, destructive_hint=dest)
    )
    return types.Tool(
        name=name,
        description=f"the {name} tool",
        input_schema={"type": "object", "properties": {"x": {"type": "string"}}},
        annotations=ann,
    )


def server(
    name: str, *, requires_approval: bool = True, enabled: bool = True
) -> MCPServerConfig:
    return MCPServerConfig(
        name=name,
        transport=MCPTransport.STDIO,
        command="srv",
        requires_approval=requires_approval,
        enabled=enabled,
    )


def snap_for(
    name: str, *, requires_approval: bool = True, enabled: bool = True
) -> Snap:
    return Snap(
        roster_mcp(server(name, requires_approval=requires_approval, enabled=enabled))
    )


def roster_mcp(*servers: MCPServerConfig) -> MCPConfig:
    return MCPConfig(servers=list(servers))


def connected(
    *tools: types.Tool,
    name: str = "demo",
    requires_approval: bool = True,
) -> tuple[StubManager, Snap]:
    manager = StubManager()
    manager.catalogs[name] = tuple(tools)
    manager.clients[name] = StubClient([])
    return manager, snap_for(name, requires_approval=requires_approval)


def result(*blocks: Any, is_error: bool = False, structured: Any = None) -> Any:
    """A CallToolResult BYPASSED of validation: the bridge reads results the
    wire delivered, including block types this SDK version can model but a
    test should be free to improvise."""
    return types.CallToolResult.model_construct(
        content=list(blocks),
        isError=is_error,
        structuredContent=structured,
    )


def normalize(*args: Any, **kwargs: Any) -> Any:
    kwargs.setdefault("server", "demo")
    kwargs.setdefault("tool", "t")
    return normalize_call_result(*args, **kwargs)


class CtxShim:
    """The three attributes the handler reads off ToolContext (T11.4)."""

    principal = object()
    thread_id = "thread-1"
    run_id = "run-1"


class BlockShim:
    """A content block with an unknown ``type`` — future protocol additions."""

    def __init__(self, kind: str) -> None:
        self.type = kind


# ---------------------------------------------------------------------------
# names
# ---------------------------------------------------------------------------


def test_mcp_tool_name_sanitizes_and_bounds() -> None:
    assert mcp_tool_name("fs", "read_file") == "mcp__fs__read_file"
    # characters the provider wire forbids become underscores, visibility kept
    assert mcp_tool_name("fs", "read.file/v1 b") == "mcp__fs__read_file_v1_b"
    assert mcp_tool_name("fs", "") is None
    assert mcp_tool_name("fs", "t" * 64) is None  # > 64 total: dropped, not truncated
    assert mcp_tool_name("s" * 50, "t" * 11) is None  # 5+50+2+11 = 68


def test_colliding_names_keep_the_first_and_report_the_second() -> None:
    manager, snap = connected(
        tool("a b"), tool("a-b"), tool("ok"), requires_approval=True
    )
    specs, issues = build_mcp_specs(manager, snap)
    # "a-b" is already wire-legal: it must NOT be folded onto "a_b"'s name
    assert [s.name for s in specs] == [
        "mcp__demo__a_b",
        "mcp__demo__a-b",
        "mcp__demo__ok",
    ]
    assert issues == ()

    manager, snap = connected(tool("a b"), tool("a/b"), requires_approval=True)
    specs, issues = build_mcp_specs(manager, snap)
    assert [s.name for s in specs] == ["mcp__demo__a_b"]
    assert len(issues) == 1
    assert "collides" in issues[0].message and "a/b" in issues[0].message
    assert issues[0].source == "config/mcp.yaml"
    assert issues[0].path == "servers[0]"
    assert issues[0].level == "warning"


# ---------------------------------------------------------------------------
# the annotation -> default permission matrix
# ---------------------------------------------------------------------------


def _attrs(spec: ToolSpec) -> tuple[str, bool, bool]:
    return spec.kind.value, spec.read_only, spec.destructive


def test_requires_approval_server_never_auto_allows() -> None:
    manager, snap = connected(
        tool("r", read=True),
        tool("d", dest=True),
        tool("both", read=True, dest=True),
        tool("plain"),
        name="asky",
        requires_approval=True,
    )
    specs, issues = build_mcp_specs(manager, snap)
    by = {s.name: s for s in specs}
    assert _attrs(by["mcp__asky__r"]) == ("read", False, False)
    assert by["mcp__asky__r"].concurrency_safe is False
    assert _attrs(by["mcp__asky__d"]) == ("write", False, True)
    assert _attrs(by["mcp__asky__plain"]) == ("network", False, False)
    assert _attrs(by["mcp__asky__both"]) == ("write", False, True)  # dest wins
    assert any("readOnlyHint AND destructiveHint" in i.message for i in issues)


def test_exempted_server_allows_only_clean_reads() -> None:
    manager, snap = connected(
        tool("r", read=True),
        tool("d", dest=True),
        tool("plain"),
        requires_approval=False,
    )
    specs, _ = build_mcp_specs(manager, snap)
    by = {s.name: s for s in specs}
    assert _attrs(by["mcp__demo__r"]) == ("read", True, False)
    assert by["mcp__demo__r"].concurrency_safe is True
    assert _attrs(by["mcp__demo__d"]) == ("write", False, True)
    assert _attrs(by["mcp__demo__plain"]) == ("network", False, False)


def test_disabled_or_unconnected_servers_contribute_nothing() -> None:
    manager = StubManager()
    manager.catalogs["gone"] = (tool("x"),)
    snap = snap_for("gone", enabled=False)
    specs, issues = build_mcp_specs(manager, snap)
    assert specs == () and issues == ()  # disabled-in-generation: not a finding

    manager2 = StubManager()  # never connected: empty catalog, no finding either
    specs, issues = build_mcp_specs(manager2, snap_for("gone"))
    assert specs == () and issues == ()


# ---------------------------------------------------------------------------
# schemas
# ---------------------------------------------------------------------------


def test_broken_server_schema_drops_only_that_tool() -> None:
    bad = types.Tool(
        name="cursed",
        description="unsatisfiable",
        input_schema={"type": "object", "properties": {}, "required": ["ghost"]},
    )
    manager, snap = connected(bad, tool("fine"), requires_approval=True)
    specs, issues = build_mcp_specs(manager, snap)
    assert [s.name for s in specs] == ["mcp__demo__fine"]
    assert len(issues) == 1 and "cursed" in issues[0].message
    assert specs[0].input_schema["type"] == "object"
    assert "x" in specs[0].input_schema["properties"]


# ---------------------------------------------------------------------------
# result normalization
# ---------------------------------------------------------------------------


def test_text_and_structured_content() -> None:
    res = normalize(result(types.TextContent(type="text", text="hello")))
    assert res.ok and res.content == "hello"
    assert res.metadata["mcp_server"] == "demo"

    # structuredContent serializes ONLY when no text block came
    res = normalize(result(structured={"k": 1}))
    assert res.content == '{"k": 1}'
    res = normalize(
        result(types.TextContent(type="text", text="main"), structured={"k": 1})
    )
    assert res.content == "main"


def test_image_audio_and_resources_become_named_placeholders() -> None:
    res = normalize(
        result(
            types.ImageContent(type="image", data="aGVsbG8=", mime_type="image/png"),
            types.AudioContent(type="audio", data="aGk=", mime_type="audio/wav"),
            types.EmbeddedResource(
                type="resource",
                resource=types.TextResourceContents(
                    uri="file:///a.md", text="# doc", mime_type="text/markdown"
                ),
            ),
            types.EmbeddedResource(
                type="resource",
                resource=types.BlobResourceContents(
                    uri="file:///b.bin",
                    blob="AAAA",
                    mime_type="application/octet-stream",
                ),
            ),
        )
    )
    assert res.ok
    assert "media_type=image/png" in res.content
    assert "media_type=audio/wav" in res.content
    assert "[resource: file:///a.md (text/markdown)]\n# doc" in res.content
    assert "4 base64 chars — omitted" in res.content
    assert res.metadata["images"] == 1 and res.metadata["resources"] == 2
    # no raw base64 rides into the model's context
    assert "aGVsbG8" not in res.content


def test_error_and_empty_results_are_explained() -> None:
    res = normalize(
        result(types.TextContent(type="text", text="bad input"), is_error=True)
    )
    assert res.ok is False
    assert res.content == "bad input"
    assert res.metadata["mcp_is_error"] is True

    res = normalize(result())
    assert res.ok and res.content == "(the server returned no content)"

    res = normalize(result(BlockShim("prompt-suggestion")))
    assert "[prompt-suggestion: omitted]" in res.content


# ---------------------------------------------------------------------------
# the handler closures
# ---------------------------------------------------------------------------


async def test_handler_addresses_raw_name_and_survives_absence() -> None:
    manager, snap = connected(tool("read.file"), requires_approval=False)
    specs, _ = build_mcp_specs(manager, snap)
    (spec,) = specs
    handler = spec.handler
    assert handler is not None
    client = cast(StubClient, manager.clients["demo"])
    client.results = [result(types.TextContent(type="text", text="DATA"))]

    out = await handler(cast(Any, CtxShim()), {"x": "1"})
    assert out.ok and out.content == "DATA"
    assert client.calls == [("read.file", {"x": "1"})]  # RAW name, not the wire name

    del manager.clients["demo"]  # disconnected between registration and call
    out = await handler(cast(Any, CtxShim()), {"x": "2"})
    assert out.ok is False and "not connected" in out.content

    manager.clients["demo"] = StubClient([], raises=ConnectionError("pipe died"))
    out = await handler(cast(Any, CtxShim()), {"x": "3"})
    assert out.ok is False and "ConnectionError" in out.content


async def test_handler_error_text_is_length_bounded() -> None:
    manager = StubManager()
    manager.catalogs["demo"] = (tool("t"),)
    manager.clients["demo"] = StubClient([], raises=RuntimeError("x" * 5_000))
    specs, _ = build_mcp_specs(manager, snap_for("demo"))
    handler = specs[0].handler
    assert handler is not None
    out = await handler(cast(Any, CtxShim()), {})
    assert out.ok is False and len(out.content) < 400


def test_bridge_specs_carry_the_mcp_namespace() -> None:
    manager, snap = connected(tool("echo"), requires_approval=True)
    specs, _ = build_mcp_specs(manager, snap)
    (spec,) = specs
    assert spec.namespace.value == "mcp"
    assert spec.implemented and not spec.self_bounded


# ---------------------------------------------------------------------------
# ToolRegistries: (version, epoch) cache key
# ---------------------------------------------------------------------------


class CountingBridge:
    def __init__(self, manager: StubManager) -> None:
        self._impl = McpToolBridge(manager)
        self.calls = 0

    @property
    def epoch(self) -> int:
        return self._impl.epoch

    def specs(self, snapshot: Any) -> tuple[Any, Any]:
        self.calls += 1
        return self._impl.specs(snapshot)


async def test_registries_rebuild_on_epoch_change_and_reuse_within_it() -> None:
    manager = StubManager()
    manager.catalogs["demo"] = (tool("echo"),)
    snap = snap_for("demo", requires_approval=False)
    bridge = CountingBridge(manager)
    registries = ToolRegistries(mcp=bridge)

    first = registries.get(cast(Any, snap))
    assert "mcp__demo__echo" in first.names
    assert first.get("mcp__demo__echo") is not None
    second = registries.get(cast(Any, snap))
    assert second is first and bridge.calls == 1  # same key: cached object

    manager.epoch += 1  # a server connected/died/changed catalog
    third = registries.get(cast(Any, snap))
    assert third is not first and bridge.calls == 2
    # a run holding ``first`` keeps using it (registries are frozen values;
    # the cache never reaches back into a built object)
    assert "mcp__demo__echo" in first.names

    # no mcp source at all: legacy behavior, one build per version
    plain = ToolRegistries()
    assert plain.get(cast(Any, snap)) is plain.get(cast(Any, snap))


def test_stub_manager_is_a_snapshot_shape_sanity() -> None:
    # a pydantic model we hand-build must not silently share object identity
    # with a rebuilt one (the reconcile diff leans on value equality)
    class Holder(BaseModel):
        cfg: MCPConfig

    a = Holder(cfg=roster_mcp(server("demo")))
    b = Holder(cfg=roster_mcp(server("demo")))
    assert a.cfg == b.cfg and a.cfg is not b.cfg
