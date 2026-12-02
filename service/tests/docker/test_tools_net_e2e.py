"""T6.7 docker-marked acceptance: the documented network asymmetry.

The plan's verification line for T6.7 is deliberately a *negative* control:
"容器内可直连白名单外主机（记录为**已知不对称**，非缺陷）". This file is where
that sentence stops being prose and becomes an executed assertion:

* a real HTTP server runs **on the host** of the sandbox's own bridge network
  (bound to all interfaces; the per-user network's gateway address is how the
  container reaches it). No internet is involved — under ``internal`` the
  container has no egress, yet the gateway is still reachable, which is
  exactly the same-segment pivot §12 names as the cost of relaxing the profile;
* ``bash`` inside that container fetches the server successfully —
  ``http_fetch``'s allowlist never appears on that path, and this test asserts
  the consequence rather than hiding it;
* ``http_fetch``, run from the host process against the *same* address, refuses
  it (the SSRF rule "a private address is not a fetch site") **even with the
  address explicitly allowlisted** — and the server's request counter proves it
  never connected.

The pair is the whole point: the allowlist guards one host-side tool, not the
machine's egress (docs/sandbox.md §7). A future "improvement" that quietly
makes one side look like the other fails here.

If a deployment's host firewall drops INPUT traffic from docker bridges, the
container-side fetch fails and this test fails — that is the deployment's
documented topology diverging from the assumption, not a code regression.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from conftest import TEST_TAG, raw_docker

from app.config.schema import NetworkMode, SandboxConfig
from app.core.clock import FakeClock
from app.core.principal import Principal
from app.sandbox.base import SandboxLimits
from app.sandbox.docker import (
    LABEL_MANAGED,
    LABEL_USER,
    DockerSandbox,
    user_network_name,
)
from app.tools.base import ToolContext, ToolLimits, ToolResult, ToolSpec
from app.tools.builtin import BUILTIN_TOOL_SPECS
from app.workspace.paths import WorkspacePaths

pytestmark = pytest.mark.docker

SPECS: dict[str, ToolSpec] = {spec.name: spec for spec in BUILTIN_TOOL_SPECS}

#: The document the host serves; its text is the assertion.
BODY = b"KNOWN-ASYMMETRY-HOST-SITE\n"


class _CountingHandler(BaseHTTPRequestHandler):
    """Serves one document and counts hits, so "never connected" is provable."""

    hits = 0

    def do_GET(self) -> None:
        type(self).hits += 1
        self.send_response(200)
        self.send_header("content-type", "text/plain")
        self.send_header("content-length", str(len(BODY)))
        self.end_headers()
        self.wfile.write(BODY)

    def log_message(self, format: str, *args: Any) -> None:
        pass  # silence: stderr of a test server must not flood the report


class Harness:
    """Sandbox per network mode + a host-served site on the bridge gateway."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.user_ids: list[str] = []
        self._sandboxes: dict[NetworkMode, DockerSandbox] = {}
        _CountingHandler.hits = 0
        # 0.0.0.0 so the docker bridge (and its gateway address) can reach us;
        # the served content is a fixed marker, nothing sensitive.
        self.server = ThreadingHTTPServer(("0.0.0.0", 0), _CountingHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port: int = self.server.server_address[1]

    def sandbox(self, mode: NetworkMode) -> DockerSandbox:
        if mode not in self._sandboxes:
            limits = SandboxLimits.from_config(
                SandboxConfig.model_validate(
                    {"network_mode": mode.value, "image_tag": TEST_TAG}
                )
            )
            self._sandboxes[mode] = DockerSandbox(limits=limits)
        return self._sandboxes[mode]

    def user(self, name: str) -> WorkspacePaths:
        user_id = f"{name}-{uuid.uuid4()}"
        self.user_ids.append(user_id)
        root = self.tmp_path / "workspaces" / user_id[:8]
        root.mkdir(parents=True, exist_ok=True)
        return WorkspacePaths(user_id=user_id, root=root)

    def gateway(self, user_id: str) -> str:
        """The per-user network's gateway — a host address the container can see."""
        out = raw_docker(
            "network",
            "inspect",
            "-f",
            "{{range .IPAM.Config}}{{.Gateway}} {{end}}",
            user_network_name(user_id),
            timeout=30,
        )
        token = out.stdout.split()[0] if out.stdout.split() else ""
        assert token, f"no gateway on {user_network_name(user_id)}: {out.stderr}"
        return token

    def remove_all(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        for user_id in self.user_ids:
            listing = raw_docker(
                "ps",
                "--all",
                "--quiet",
                "--no-trunc",
                "--filter",
                f"label={LABEL_MANAGED}=1",
                "--filter",
                f"label={LABEL_USER}={user_id}",
            )
            for cid in listing.stdout.split():
                raw_docker("rm", "-f", cid, timeout=90)
            raw_docker("network", "rm", user_network_name(user_id), timeout=30)


@pytest.fixture
def hx(tmp_path: Path) -> Iterator[Harness]:
    h = Harness(tmp_path)
    try:
        yield h
    finally:
        h.remove_all()


def snapshot_for(http_fetch_entry: dict[str, Any] | None = None) -> Any:
    """A snapshot with the sandbox mode and the tool knobs the case names."""
    from app.config.merge import Origin
    from app.config.schema import (
        HookConfig,
        MCPConfig,
        PermissionsConfig,
        PluginsConfig,
        Settings,
        ToolConfig,
    )
    from app.config.snapshot import ConfigSnapshot
    from app.core.clock import DEFAULT_FAKE_START

    settings = Settings.model_validate(
        {
            "provider": {
                "base_url": "https://llm.example.test/v1",
                "api_key": "sk-test-not-a-real-key",
                "model_name": "m-base",
            },
            "sandbox": {"network_mode": NetworkMode.INTERNAL.value},
        }
    )
    tools_payload: dict[str, Any] = {}
    if http_fetch_entry is not None:
        tools_payload["tools"] = {"http_fetch": http_fetch_entry}
    return ConfigSnapshot(
        version=1,
        loaded_at=DEFAULT_FAKE_START,
        sources=(),
        settings=settings,
        tools=ToolConfig.model_validate(tools_payload),
        permissions=PermissionsConfig.model_validate({}),
        hooks=HookConfig(),
        mcp=MCPConfig(servers=[]),
        plugins=PluginsConfig(),
        mcp_origins=tuple[Origin, ...](),
    )


def context(
    ws: WorkspacePaths,
    sandbox: Any = None,
    *,
    http_fetch_entry: dict[str, Any] | None = None,
) -> ToolContext:
    return ToolContext(
        principal=Principal(ws.user_id),
        thread_id="t1",
        run_id="r1",
        call_id=f"c-{uuid.uuid4().hex[:8]}",
        workspace=ws,
        limits=ToolLimits(timeout_s=60.0, max_result_bytes=65536),
        snapshot=snapshot_for(http_fetch_entry),
        clock=FakeClock(),
        sandbox=sandbox,
    )


async def call(name: str, ctx: ToolContext, **args: Any) -> ToolResult:
    spec = SPECS[name]
    assert spec.args_model is not None and spec.handler is not None
    data = spec.args_model.model_validate(args).model_dump(mode="json")
    return await spec.handler(ctx, data)


def text(result: ToolResult) -> str:
    assert isinstance(result.content, str)
    return result.content


# ---------------------------------------------------------------------------
# the asymmetry, executed
# ---------------------------------------------------------------------------


class TestFetchAsymmetry:
    async def test_container_reaches_a_host_the_allowlist_would_refuse(
        self, hx: Harness
    ) -> None:
        """The recorded known-asymmetry half.

        ``internal`` proves the shape without an internet dependency: the
        container has *no egress*, yet the bridge gateway — a host on the
        segment, a site http_fetch would never serve — answers. Relaxing to
        ``per_user_bridge`` widens this from the segment to the world; nothing
        about ``http_fetch``'s configuration narrows it back.
        """
        ws = hx.user("asym")
        sandbox = hx.sandbox(NetworkMode.INTERNAL)
        await sandbox.ensure(ws)
        gw = hx.gateway(ws.user_id)
        result = await call(
            "bash",
            context(ws, sandbox),
            command=(
                "python3 -c 'import urllib.request; "
                f'print(urllib.request.urlopen("http://{gw}:{hx.port}/", timeout=10).read().decode())\''
            ),
        )
        assert result.ok, text(result)
        assert b"KNOWN-ASYMMETRY-HOST-SITE".decode() in text(result)
        assert _CountingHandler.hits >= 1

    async def test_http_fetch_refuses_the_same_address_even_allowlisted(
        self, hx: Harness
    ) -> None:
        """The other half: from the service process, the same host is unreachable.

        The address is placed *on the allowlist* on purpose — the refusal must
        come from the SSRF rule, proving entries name sites and never license
        internal probing (docs/sandbox.md §7). The hit counter must not move:
        the guard fires before the socket.
        """
        ws = hx.user("ssrf")
        gw = "172.16.9.9"  # representative private-segment literal; no DNS needed
        hits_before = _CountingHandler.hits
        ctx = context(
            ws, None, http_fetch_entry={"allowed_domains": [gw, "gw.invalid.test"]}
        )
        result = await call("http_fetch", ctx, url=f"http://{gw}:{hx.port}/")
        assert not result.ok
        assert "private" in text(result)
        assert _CountingHandler.hits == hits_before
        # And a real gateway-shaped target behaves identically: same rule, this
        # deployment's own segment (the address is only used as a URL subject,
        # never fetched — the guard answers before connecting).
        await hx.sandbox(NetworkMode.INTERNAL).ensure(ws)
        real = hx.gateway(ws.user_id)
        ctx2 = context(ws, None, http_fetch_entry={"allowed_domains": [real]})
        refused = await call("http_fetch", ctx2, url=f"http://{real}:{hx.port}/")
        assert not refused.ok and "private" in text(refused)
        assert _CountingHandler.hits == hits_before
