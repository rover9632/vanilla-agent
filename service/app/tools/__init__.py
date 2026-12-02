"""The tool layer (docs/plan.md M6).

Three parts, matching the milestone's own split: :mod:`app.tools.base` (the
contract a tool is declared against), :mod:`app.tools.registry` (the
snapshot-derived registry that decides which declared tools a run may
actually call, with what limits, and how their arguments are validated),
and :mod:`app.tools.builtin` (what a call does — the workspace file tools of
T6.5 today, search/shell in T6.6, net in T6.7).

The dispatcher (:mod:`app.tools.dispatcher`, T6.2) executes what the registry
allows, and :meth:`app.agent.assembly.RunAssembler.submit` hands one to every run
(T6.8) — so a production run has a runner, and :mod:`app.agent.loop` still answers
a call honestly when a build does not.

Import direction is deliberate: ``app.tools`` may read
``app.agent.model`` (a leaf: ``ModelTool``/``TOOL_NAME_PATTERN``) and the
config/core/workspace layers, and is read by ``app.agent.*``. Nothing under
``app.tools`` imports ``app.agent.loop``/``app.agent.context``/``app.sandbox``
— a guard case in ``tests/unit/test_tools_registry.py`` pins it, because the
first tool implementation is where that edge would quietly appear.
"""

from app.tools.base import (
    ArgsOutcome,
    PermissionTarget,
    ToolContext,
    ToolContractError,
    ToolHandler,
    ToolKind,
    ToolLimits,
    ToolNamespace,
    ToolResult,
    ToolSpec,
    build_input_schema,
)
from app.tools.registry import (
    ToolBinding,
    ToolLookup,
    ToolRegistry,
    ToolRegistryError,
)

__all__ = [
    "ArgsOutcome",
    "PermissionTarget",
    "ToolBinding",
    "ToolContext",
    "ToolContractError",
    "ToolHandler",
    "ToolKind",
    "ToolLimits",
    "ToolLookup",
    "ToolNamespace",
    "ToolRegistry",
    "ToolRegistryError",
    "ToolResult",
    "ToolSpec",
    "build_input_schema",
]
