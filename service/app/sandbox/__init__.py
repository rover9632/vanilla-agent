"""The sandbox seam (docs/plan.md §4/§8.4, M6).

:mod:`app.sandbox.base` defines the :class:`Sandbox` protocol, the value
types crossing it, and the consumption of ``settings.sandbox`` (limits +
image resolution); :mod:`app.sandbox.fake` provides ``FakeSandbox``, the
hermetic reference implementation of the seam semantics;
:mod:`app.sandbox.build` holds the pure half of ``make sandbox-build``
(compose build inputs, translate build failures). ``DockerSandbox``
(:mod:`app.sandbox.docker`) is the production engine — the only module in
here that touches the ``docker`` CLI, container labels, and network
objects; its lifespan wiring (probe at boot, ``reconcile(boot=True)``,
housekeeping) landed with T6.8 and is gated by ``SANDBOX_MODE``.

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
    SandboxCapacityError,
    SandboxDaemonError,
    SandboxError,
    SandboxInfo,
    SandboxLimits,
    parse_size_spec,
    resolve_sandbox_image,
)
from app.sandbox.docker import DockerSandbox
from app.sandbox.fake import FakeExecCall, FakeSandbox

__all__ = [
    "DEFAULT_IMAGE",
    "DockerSandbox",
    "ExecResult",
    "FakeExecCall",
    "FakeSandbox",
    "Sandbox",
    "SandboxCapacityError",
    "SandboxDaemonError",
    "SandboxError",
    "SandboxInfo",
    "SandboxLimits",
    "parse_size_spec",
    "resolve_sandbox_image",
]
