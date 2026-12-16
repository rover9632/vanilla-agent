"""MCP tools as registry specs: ``mcp__<server>__<tool>`` (docs/plan.md T11.3, ADR-007).

The bridge is the only place the MCP world touches the tool pipeline, and it
owns exactly four conversions:

- **names.** ``mcp__<server>__<tool>`` is provider-wire grammar
  (:data:`app.agent.model.TOOL_NAME_PATTERN`, 64 chars of ``[A-Za-z0-9_-]``);
  a server's tool name is untrusted text, so the tool segment is sanitized
  character-by-character and a name that still cannot fit — or collides with
  a sibling after sanitizing — DROPS with a finding naming the raw value.
  Silent renaming would weld ambiguity into the permission grammar (rules
  match these names), and silent dropping would lose capability invisibly.
- **default permissions.** The engine answers rule-silence from
  ``kind``/``read_only``/``destructive`` (:mod:`app.permissions.modes`), and
  MCP annotations are a server TALKING ABOUT ITSELF (§8.5: input, not a
  promise). So the mapping is fail-closed on two axes:
  ``destructiveHint`` ⇒ ``kind=write, destructive=True`` (asks in every
  mode except bypass, which still cannot lift operator denies);
  ``readOnlyHint`` ⇒ ``kind=read`` but ``read_only=True`` ONLY when the
  operator's ``mcp.yaml`` also says ``requires_approval: false`` — a
  self-declared read never auto-allows by itself ("不自动放行");
  no hint (or the hint pair contradicting) ⇒ ``kind=network`` (asks
  everywhere by default, plan-denied). The annotations therefore control
  the DEFAULT, never out-rank operator rules — rules layer above attributes.
- **schemas.** Declared verbatim (:func:`app.tools.base.check_external_schema`
  runs inside :meth:`ToolSpec.external`); an unsatisfiable server schema
  drops that one tool with a finding, the rest of the server stays.
- **results.** The dispatcher spills the FLATTENED text (parts degrade to
  ``[type]`` placeholders there), so normalization to a single string is the
  bridge's job, done once and honestly: text passes through; images/audio
  become a named, sized placeholder (the model is told what it cannot see —
  image modality for tool results is ADR-016's channel and MCP does not
  enter it in this build); embedded resources inline their text and bound
  their blobs; ``structuredContent`` serializes only when no text block
  came; a completely empty result says so rather than returning "".
  ``isError`` lands as ``ToolResult(ok=False)`` with the server's own text,
  which the dispatcher stamps ``failed``/``handler_error`` — the
  TOOL_CALL_FAILED frame the plan column asks for, with no new failure
  code invented.

Registration flows through :class:`McpToolBridge`, the object
:class:`app.agent.assembly.ToolRegistries` asks per build: ``epoch`` (the
manager's catalog-transition counter) extends the cache key so a connect or
drop produces a NEW registry for FUTURE runs while running runs keep theirs
(invariant #6 at the only layer that can see connections); ``specs(snapshot)``
maps the tools of each server that is BOTH enabled in that generation and
connected right now, and handlers close over the manager — bridge specs are
per-generation objects, so a closure here does not violate the
"module-constant specs share no state" rule that binds ``BUILTIN_TOOL_SPECS``.

Import direction: this is the first ``app.mcp -> app.tools`` edge (legit —
the bridge CONSUMES the tool contract; nothing in ``app.tools`` learns that
MCP exists, and the registry gates ``mcp__`` names via ``mcp.yaml`` already).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any, Final, Protocol

from mcp import types as mcp_types

from app.agent.model import TOOL_NAME_PATTERN
from app.config.issue import ConfigIssue
from app.config.schema import MCPConfig
from app.config.snapshot import ConfigSnapshot
from app.mcp.elicitation import MCPCallContext
from app.tools.base import (
    MCP_TOOL_PREFIX,
    ToolContext,
    ToolKind,
    ToolNamespace,
    ToolResult,
    ToolSpec,
    ToolSpecError,
)


class McpCatalog(Protocol):
    """The slice of :class:`app.mcp.clients.MCPClients` the bridge reads.

    Typed structurally because the bridge's unit tests hand in stubs, and a
    protocol keeps that honest without the tests lying about the type.
    ``call_tool`` is the manager's, not the SDK client's: it carries the
    per-server call lock and the elicitation rendezvous (T11.4), and returns
    ``None`` for "no live session" — the bridge's one disconnect signal.
    """

    @property
    def epoch(self) -> int: ...
    def tools(self, name: str) -> tuple[mcp_types.Tool, ...]: ...
    async def call_tool(
        self,
        server: str,
        tool: str,
        arguments: dict[str, Any],
        *,
        run: Any = None,
    ) -> Any | None: ...


class RosterSnapshot(Protocol):
    """What ``build_mcp_specs`` needs from the run's snapshot generation."""

    @property
    def mcp(self) -> MCPConfig: ...
    def source_for(self, filename: str) -> str: ...


__all__ = [
    "McpToolBridge",
    "build_mcp_specs",
    "mcp_tool_name",
]

_TOOL_NAME_RE: Final = re.compile(TOOL_NAME_PATTERN)
_TOOL_NAME_MAX: Final = 64


def mcp_tool_name(server: str, raw_tool: str) -> str | None:
    """The namespaced wire name, or None when it cannot be made legal.

    Character replacement is deliberately lossy-but-visible: the CALL the
    bridge later makes uses the server's RAW name, only the registry/wire
    identity is sanitized — a rename that reached the call would address a
    different tool.
    """
    if not raw_tool:
        return None
    core = re.sub(r"[^A-Za-z0-9_-]", "_", raw_tool)
    name = f"{MCP_TOOL_PREFIX}{server}__{core}"
    if len(name) > _TOOL_NAME_MAX or not _TOOL_NAME_RE.match(name):
        return None
    return name


def _annotation_flags(tool: Any) -> tuple[bool, bool, bool]:
    """``(read_only_hint, destructive_hint, contradictory)``.

    Snake-case attributes on purpose: the SDK's wire aliases are
    ``readOnlyHint``/``destructiveHint``, but the PYTHON attributes are
    ``read_only_hint``/``destructive_hint`` — reading the alias off the model
    silently returns the default, which would make every annotation the
    server bothered to send invisible (bought from a passing-looking bug).
    """
    ann = getattr(tool, "annotations", None)
    read = bool(getattr(ann, "read_only_hint", False)) if ann is not None else False
    dest = bool(getattr(ann, "destructive_hint", False)) if ann is not None else False
    return read, dest, read and dest


def _permission_attributes(
    tool: Any, *, requires_approval: bool
) -> tuple[ToolKind, bool, bool, bool, str | None]:
    """(kind, read_only, destructive, concurrency_safe, note-or-None)."""
    read, dest, contradictory = _annotation_flags(tool)
    note = (
        "annotations claim readOnlyHint AND destructiveHint; the destructive "
        "reading wins (fail-closed)"
        if contradictory
        else None
    )
    if dest:
        return ToolKind.WRITE, False, True, False, note
    if read:
        if requires_approval:
            # kind is honest (it is a read), the permission effect is not
            # (the operator did not exempt this server from asking).
            return ToolKind.READ, False, False, False, None
        return ToolKind.READ, True, False, True, None
    return ToolKind.NETWORK, False, False, False, None


def _block_text(block: Any) -> str:
    kind = getattr(block, "type", None)
    if kind == "text":
        text = getattr(block, "text", "")
        return text if isinstance(text, str) else "[text: unreadable]"
    if kind == "image":
        mime = getattr(block, "mime_type", "unknown")
        data = getattr(block, "data", "") or ""
        return (
            f"[image: media_type={mime}, {len(data)} base64 chars — no pixels "
            "reach the model from tool results in this build]"
        )
    if kind == "audio":
        mime = getattr(block, "mime_type", "unknown")
        data = getattr(block, "data", "") or ""
        return f"[audio: media_type={mime}, {len(data)} base64 chars — omitted]"
    if kind == "resource_link":
        uri = getattr(block, "uri", "?")
        title = getattr(block, "name", None) or uri
        return f"[resource link: {title} ({uri})]"
    if kind in ("resource", "embedded_resource"):
        # two spellings on purpose: the classic wire says
        # ``embedded_resource``, SDK 2.x models it as ``resource``.
        res = getattr(block, "resource", None)
        uri = getattr(res, "uri", "?") if res is not None else "?"
        mime = getattr(res, "mime_type", "unknown") if res is not None else "unknown"
        text = getattr(res, "text", None) if res is not None else None
        if isinstance(text, str) and text:
            return f"[resource: {uri} ({mime})]\n{text}"
        blob = getattr(res, "blob", "") if res is not None else ""
        return f"[resource: {uri} ({mime}), {len(blob or '')} base64 chars — omitted]"
    return f"[{kind or 'block'}: omitted]"


def normalize_call_result(result: Any, *, server: str, tool: str) -> ToolResult:
    """``CallToolResult`` -> one honest text result (module docstring, rule 4)."""
    blocks = list(getattr(result, "content", None) or [])
    parts: list[str] = []
    saw_text = False
    counts = {"images": 0, "resources": 0}
    for block in blocks:
        rendered = _block_text(block)
        parts.append(rendered)
        kind = getattr(block, "type", None)
        if kind == "text":
            saw_text = True
        elif kind == "image":
            counts["images"] += 1
        elif kind in ("resource", "embedded_resource"):
            counts["resources"] += 1
    structured = getattr(result, "structured_content", None)
    if structured is not None and not saw_text:
        try:
            parts.append(json.dumps(structured, ensure_ascii=False, sort_keys=True))
        except (TypeError, ValueError):
            parts.append("[structuredContent: not JSON-representable]")
    content = "\n".join(p for p in parts if p).strip()
    if not content:
        content = "(the server returned no content)"
    is_error = bool(getattr(result, "is_error", False))
    metadata: dict[str, Any] = {"mcp_server": server, "mcp_tool": tool, **counts}
    if is_error:
        metadata["mcp_is_error"] = True
        return ToolResult(ok=False, content=content, metadata=metadata)
    return ToolResult(ok=True, content=content, metadata=metadata)


def _make_handler(
    manager: McpCatalog, server: str, raw_tool: str
) -> Any:  # -> ToolHandler
    async def _call(ctx: ToolContext, args: Mapping[str, Any]) -> ToolResult:
        run = MCPCallContext(
            principal=ctx.principal,
            thread_id=ctx.thread_id,
            run_id=ctx.run_id,
        )
        try:
            result = await manager.call_tool(server, raw_tool, dict(args), run=run)
        except Exception as exc:  # noqa: BLE001 — transport death mid-call
            return ToolResult.error(
                f"MCP call to {server!r}.{raw_tool!r} failed: "
                f"{type(exc).__name__}: {str(exc)[:200]}",
                mcp_server=server,
                mcp_tool=raw_tool,
            )
        if result is None:
            return ToolResult.error(
                f"MCP server {server!r} is not connected right now; the call "
                "did not run",
                mcp_server=server,
                mcp_tool=raw_tool,
            )
        return normalize_call_result(result, server=server, tool=raw_tool)

    return _call


def build_mcp_specs(
    manager: McpCatalog, snapshot: RosterSnapshot
) -> tuple[tuple[ToolSpec, ...], tuple[ConfigIssue, ...]]:
    """Declared, buildable specs for this generation × this connection set.

    Collect-don't-fail-fast, same posture as the registry: every dropped
    tool lands as a warning finding naming the reason; nothing here raises
    past a malformed spec. Servers absent, disabled-in-generation, or not
    connected simply contribute nothing (their absence is visible on
    ``manager.status()``, not invented as a finding here — "not connected
    yet" is transient health, a config finding would restate it as if it
    were a file error).
    """
    specs: list[ToolSpec] = []
    issues: list[ConfigIssue] = []
    source = snapshot.source_for("mcp.yaml")
    taken: set[str] = set()
    for index, server in enumerate(snapshot.mcp.servers):
        if not server.enabled:
            continue
        base = f"servers[{index}]"
        for tool in manager.tools(server.name):
            raw_name = getattr(tool, "name", "") or ""
            name = mcp_tool_name(server.name, raw_name)
            if name is None:
                issues.append(
                    ConfigIssue.warning(
                        source,
                        base,
                        f"MCP tool {raw_name!r} on server {server.name!r} "
                        "cannot get a legal mcp__ name (>64 chars or empty "
                        "after sanitizing); the tool is not registered",
                    )
                )
                continue
            if name in taken:
                issues.append(
                    ConfigIssue.warning(
                        source,
                        base,
                        f"MCP tool name {name!r} collides (sanitized from "
                        f"{raw_name!r}); the earlier declaration wins",
                    )
                )
                continue
            kind, read_only, destructive, concurrency, note = _permission_attributes(
                tool, requires_approval=server.requires_approval
            )
            if note is not None:
                issues.append(
                    ConfigIssue.warning(source, base, f"MCP tool {name!r}: {note}")
                )
            description = (getattr(tool, "description", None) or "").strip()
            schema = getattr(tool, "input_schema", None)
            try:
                spec = ToolSpec.external(
                    name=name,
                    description=description
                    or f"MCP tool {raw_name!r} on server {server.name!r}.",
                    namespace=ToolNamespace.MCP,
                    kind=kind,
                    input_schema=(
                        schema if isinstance(schema, Mapping) else {"type": "object"}
                    ),
                    handler=_make_handler(manager, server.name, raw_name),
                    read_only=read_only,
                    destructive=destructive,
                    concurrency_safe=concurrency,
                )
            except ToolSpecError as exc:
                issues.append(
                    ConfigIssue.warning(
                        source,
                        base,
                        f"MCP tool {name!r} was dropped: {exc}",
                    )
                )
                continue
            taken.add(name)
            specs.append(spec)
    return tuple(specs), tuple(issues)


class McpToolBridge:
    """The ``ToolRegistries`` source object (assembly-side protocol holder).

    Keeping this a named object instead of bare functions is what lets the
    registry cache key (``epoch``) and the spec production (``specs``) travel
    as one unit — the pair must be read together or the cache can serve a
    registry for a different catalog than its key names.
    """

    def __init__(self, manager: McpCatalog) -> None:
        self._manager = manager

    @property
    def epoch(self) -> int:
        return self._manager.epoch

    def specs(
        self, snapshot: ConfigSnapshot
    ) -> tuple[Sequence[ToolSpec], Sequence[ConfigIssue]]:
        return build_mcp_specs(self._manager, snapshot)
