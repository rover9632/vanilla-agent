"""The tool layer (docs/plan.md M6).

Two modules today, matching T6.1's scope: :mod:`app.tools.base` (the
contract a tool is declared against) and :mod:`app.tools.registry` (the
snapshot-derived registry that decides which declared tools a run may
actually call, with what limits, and how their arguments are validated).

Everything else in M6 arrives around them: the dispatcher (:mod:
`app.tools.dispatcher`, T6.2) executes what the registry allows, the
sandbox (T6.3/T6.4) and the builtin implementations (T6.5–T6.7) supply the
specs, and T6.8 wires the result into the agent loop.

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
