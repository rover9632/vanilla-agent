"""MCP client surface (docs/plan.md M11, ADR-007).

The server roster is config-as-code — ``config/mcp.yaml``, connected on
``initialize`` + ``tools/list``, and the tool catalog lives **only in memory**
(no ``mcp_server``/``mcp_tool`` tables; plan §6 deleted them in r2). The
official ``mcp`` SDK owns the protocol lifecycle; this package owns only the
project's side of it:

* :mod:`app.mcp.config` (T11.1) — the spawn-ready view: ``MCPConfig`` ->
  ``MCPPlan`` (per-server resolved timeouts, secrets kept as ``SecretStr``,
  exec-ready argv). Import-light on purpose: nothing here needs the SDK.
* ``clients.py`` (T11.2) — connection lifecycle, the in-memory tool catalog,
  health/backoff, graceful shutdown; it maps plan entries onto the SDK's
  ``StdioServerParameters``/streamable-HTTP client and grows the plan view
  with connected tools (architecture §2's ``MCPPlan(+已连工具)``).
* ``bridge.py`` (T11.3) — ``mcp__<server>__<tool>`` registration and the
  annotations -> default-permission mapping (never auto-allow).
* ``elicitation.py`` (T11.4) — server->client elicitation as interrupts;
  ``sampling`` explicitly unsupported.

Per ADR-007 the service is client-only: we do not implement or mount our own
MCP server, and ``cryptography`` stays a transitive dependency (never a
direct one, never imported by ``app/**``). Import direction mirrors
:mod:`app.skills` / :mod:`app.subagents`: this package reads
``app.config`` and knows nothing about the runtime that consumes it;
``app.agent``/``app.api`` reach MCP facts through the assembled registry,
never by importing these modules directly (guards arrive with T11.3).
"""
