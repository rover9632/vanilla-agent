"""A minimal MCP stdio server used ONLY as the T11.2 integration fixture.

ADR-007's "we do not implement or mount our own MCP server" is a statement
about the *product surface*; plan §14 names the SDK's own server machinery as
the test fixture, and this file is exactly that: enough server to give the
connection manager a real subprocess to list tools from, SIGKILL, and watch
reconnect. It is never imported by ``app/**``.

``VANILLA_FIXTURE_PID_FILE``: the SDK spawns children with a minimal default
environment (the roster's ``env`` merges over it), so the fixture must be
told where to record its pid through the plan's own env channel — that is
also what makes the kill test assert against the real child process.
"""

from __future__ import annotations

import asyncio
import os

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

server = MCPServer("vanilla-test-fixture")


@server.tool(
    name="echo",
    description="Echo the input back.",
    annotations=ToolAnnotations(readOnlyHint=True),
)
def echo(text: str) -> str:
    return f"echo:{text}"


@server.tool(
    name="wipe",
    description="A destructive-flavored tool for T11.3's annotation mapping.",
    annotations=ToolAnnotations(destructiveHint=True),
)
def wipe(target: str) -> str:
    return f"wiped:{target}"


def _record_pid() -> None:
    pid_file = os.environ.get("VANILLA_FIXTURE_PID_FILE")
    if pid_file:
        with open(pid_file, "w", encoding="utf-8") as fh:
            fh.write(str(os.getpid()))


async def main() -> None:
    _record_pid()
    await server.run_stdio_async()


if __name__ == "__main__":
    asyncio.run(main())
