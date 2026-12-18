"""Builtin tool implementations (docs/plan.md T6.5–T6.7).

The specs assembled here are what :meth:`app.tools.registry.ToolRegistry.build` is
*given*: the registry decides enabled/clamped/budgeted, this package decides what a
call actually does. Splitting it that way is what made T6.1's policy testable before
a single tool existed, and it is why nothing here reads ``tools.yaml`` for an
``enabled`` bit — a tool that could answer its own gating is a tool that enables
itself (:mod:`app.tools.base`'s module docstring).

:data:`BUILTIN_TOOL_SPECS` is the whole roster for this build, and the order of its
assembly does not matter: the registry sorts by name so a catalog renders byte-stably
across generations (§4's determinism rule). T6.6 adds ``search``/``shell``, T6.7
``net``, and M8–M10 the interactive/meta tools; each lands as another tuple here and
another line in ``config/tools.yaml``'s catalog, which already names them.

Host-side versus container-side is a per-module fact, not a package rule: ``fs``
touches the bind-mounted workspace directly (ADR-006) and never imports
:mod:`app.sandbox` — which the tools-layer guard forbids anyway — while T6.6's
``bash``/``grep`` reach the same bytes only through ``ctx.sandbox``.
"""

from __future__ import annotations

from typing import Final

from app.tools.base import ToolSpec
from app.tools.builtin.ask import ASK_TOOL_SPECS
from app.tools.builtin.fs import FS_TOOL_SPECS
from app.tools.builtin.net import NET_TOOL_SPECS
from app.tools.builtin.plan import PLAN_TOOL_SPECS
from app.tools.builtin.search import SEARCH_TOOL_SPECS
from app.tools.builtin.shell import SHELL_TOOL_SPECS
from app.tools.builtin.skill import SKILL_TOOL_SPECS
from app.tools.builtin.task import TASK_TOOL_SPECS

__all__ = [
    "ASK_TOOL_SPECS",
    "BUILTIN_TOOL_SPECS",
    "FS_TOOL_SPECS",
    "NET_TOOL_SPECS",
    "PLAN_TOOL_SPECS",
    "SEARCH_TOOL_SPECS",
    "SHELL_TOOL_SPECS",
    "SKILL_TOOL_SPECS",
    "TASK_TOOL_SPECS",
]

#: Every builtin tool this build can serve, for the assembly that builds a registry
#: (T6.8). A name in ``config/tools.yaml`` with no entry here is reported as an
#: enabled-but-unimplemented warning by the registry — deliberately not an error, so
#: a deployment can carry configuration for tools a later build adds.
#:
#: The halves differ in where they act: ``fs`` touches the workspace on the host
#: (ADR-006) and needs nothing but a directory, ``search``/``shell`` run inside the
#: container and answer with a refusal when no sandbox was wired, ``net`` reaches out of
#: the machine from the service process under its own ADR-017 gate (card-exempt /
#: denied rosters, ``unlisted``) and SSRF rules (docs/sandbox.md §6), ``skill``
#: reads the configuration the run was born with
#: (T9.3: the body from the snapshot, companion files from the host under that skill's
#: own directory), and ``ask`` reaches neither the workspace nor the network — it
#: reaches a person, through the HITL channel on ``ctx.questions`` and on the human's
#: clock rather than the run's (T8.3). ``plan`` reaches the same person for a different
#: effect: not an answer into this call's history, but a change to which rules the *next*
#: calls are judged by — a permission-mode switch, offered as a choice they make (T8.4).
#: ``task`` reaches neither a person nor a file: it reaches *another run*, through the
#: spawn channel on ``ctx.subagents``, and its answer is that run's final text (§9 T10.2).
BUILTIN_TOOL_SPECS: Final[tuple[ToolSpec, ...]] = (
    *FS_TOOL_SPECS,
    *SEARCH_TOOL_SPECS,
    *SHELL_TOOL_SPECS,
    *NET_TOOL_SPECS,
    *ASK_TOOL_SPECS,
    *PLAN_TOOL_SPECS,
    *SKILL_TOOL_SPECS,
    *TASK_TOOL_SPECS,
)
