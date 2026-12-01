"""The sandbox seam (docs/plan.md §4/§8.4, M6).

T6.3 lands the contract and its test double, not the production engine:
:mod:`app.sandbox.base` defines the :class:`Sandbox` protocol, the value
types crossing it, and the consumption of ``settings.sandbox`` (limits +
image resolution); :mod:`app.sandbox.fake` provides ``FakeSandbox`` for
hermetic unit tests; :mod:`app.sandbox.build` holds the pure half of
``make sandbox-build`` (compose build inputs, translate build failures).
``DockerSandbox`` — the only implementation that touches the ``docker``
CLI, container labels, and network objects — is T6.4.

Import direction: this package reads ``app.config``/``app.core``/
``app.workspace`` and nothing above it. The tool layer consumes the seam
*structurally* (``ToolContext.sandbox`` stays ``object`` because the
tools-layer guard forbids importing ``app.sandbox`` — see
``tests/unit/test_tools_registry.py``), and the agent loop hands the
instance in at assembly time (T6.8).
"""

from app.sandbox.base import (
    DEFAULT_IMAGE,
    ExecResult,
    Sandbox,
    SandboxError,
    SandboxInfo,
    SandboxLimits,
    parse_size_spec,
    resolve_sandbox_image,
)
from app.sandbox.fake import FakeExecCall, FakeSandbox

__all__ = [
    "DEFAULT_IMAGE",
    "ExecResult",
    "FakeExecCall",
    "FakeSandbox",
    "Sandbox",
    "SandboxError",
    "SandboxInfo",
    "SandboxLimits",
    "parse_size_spec",
    "resolve_sandbox_image",
]
