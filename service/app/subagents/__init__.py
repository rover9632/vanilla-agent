"""Subagents: what a `config/agents/<name>.md` *is* (docs/plan.md M10, ADR-008).

A subagent is one Markdown file with a YAML frontmatter block: the frontmatter is
the budget and the tool surface of a child run, the body is that run's system
prompt. The `task` tool (T10.2) spawns the child from this definition and nothing
else — there is no `subagent_def` table (plan §6 deleted it in r2) and no endpoint
that edits one: changing a subagent is a commit plus a reload (ADR-015).

Landing order inside the package:

* :mod:`app.subagents.defs` (T10.1) — the file grammar: the filename stem as the
  agent's address, the body bound, and one-name-one-document across scan roots. It
  reads the fence and the read bound from :mod:`app.skills.frontmatter` rather than
  restating them, because two splitters of `---` would give the audit surface and
  the boot surface different verdicts about the same file.
* :mod:`app.subagents.index` (T10.1) — the assembled view: ``AgentIndex`` on
  ``ConfigSnapshot``, scanned from ``config/agents`` plus every enabled plugin's
  ``agents/``, and :func:`app.subagents.index.resolve_agent` for the inheritance
  rule ("omitted means the generation's own value").
* The tool that spawns a child (T10.2, ``task``) is **not in this package**, same as
  ``skill_load`` is not in ``app.skills``: a tool's declaration belongs to the
  registry's roster. Nor are the two runtime modules — the plan's rows named them
  ``spawn.py``/``forward.py`` without fixing a directory, and both landed in
  :mod:`app.agent`: deriving a run needs the assembly's recipe (``app/agent/spawn.py``),
  and joining a child's stream to its parent's is a read-side rule the hub applies
  (``app/agent/forward.py``, T10.3). What would be wrong about a copy of either here is the
  same fact that keeps ``defs`` out of ``app/agent``: this package knows the *definition*,
  and nothing about runs, hubs, or supervisors. What ``app/agent`` may read here is
  ``index.resolve_agent`` and never ``defs`` (guarded in ``tests/unit/test_subagents_index.py``).

Import direction mirrors :mod:`app.skills`: this package reads ``app.config`` and
knows nothing about the runtime that consumes it. ``app.api`` and ``app/agent``
import neither — they read ``snapshot.agents`` (a guard case in
``tests/unit/test_subagents_index.py`` pins it, same as T9.2's skill guard).
"""
