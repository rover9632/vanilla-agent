"""T6.6 docker-marked acceptance for the in-container tools.

What unit tests against :class:`app.sandbox.fake.FakeSandbox` cannot show, and what
this file therefore owns:

* ``bash`` really runs in the image — ``git status`` in a bind-mounted workspace,
  exit codes, and a ``sleep`` that is actually killed (with nothing left behind);
* the prebaked toolchain really answers — ``fd``/``rg`` produce the paths the tools
  hand back, so the argv assertions in
  :mod:`tests.unit.test_tools_search` are pinned to binaries that exist;
* **the network-translation acceptance case**: under the default ``none`` profile,
  ``python3 -c "urllib.request.urlopen('https://example.com')"`` must come back as
  an explanation, and must *not* come back as a traceback;
* ADR-006 end to end: bytes a file tool wrote on the host are what the shell sees,
  and vice versa, in the same workspace, in the same container generation.

Containers are removed by label in teardown (leaked ones would poison a later
capacity count), matching :mod:`tests.docker.test_sandbox_docker_e2e`.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Iterator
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
USER_A = str(uuid.uuid4())
USER_B = str(uuid.uuid4())


def limits_for(mode: NetworkMode = NetworkMode.NONE, **cfg: Any) -> SandboxLimits:
    return SandboxLimits.from_config(
        SandboxConfig.model_validate(
            {"network_mode": mode.value, "image_tag": TEST_TAG, **cfg}
        )
    )


def snapshot_for(
    *, network_mode: NetworkMode = NetworkMode.NONE, hard_timeout_s: float | None = None
) -> Any:
    """A config snapshot whose ``settings.sandbox`` agrees with the real sandbox.

    Built here rather than imported from the unit suite's helpers: this directory is
    its own rootdir for pytest's import mode, and the shape it needs is ten lines.
    """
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

    settings_payload: dict[str, Any] = {
        "provider": {
            "base_url": "https://llm.example.test/v1",
            "api_key": "sk-test-not-a-real-key",
            "model_name": "m-base",
        },
        "sandbox": {"network_mode": network_mode.value},
    }
    tools_payload: dict[str, Any] = {}
    if hard_timeout_s is not None:
        tools_payload["tools"] = {"bash": {"hard_timeout_s": hard_timeout_s}}
    return ConfigSnapshot(
        version=1,
        loaded_at=DEFAULT_FAKE_START,
        sources=(),
        settings=Settings.model_validate(settings_payload),
        tools=ToolConfig.model_validate(tools_payload),
        permissions=PermissionsConfig.model_validate({}),
        hooks=HookConfig(),
        mcp=MCPConfig(servers=[]),
        plugins=PluginsConfig(),
        mcp_origins=tuple[Origin, ...](),
    )


class Harness:
    """One sandbox per network mode, plus label-keyed teardown."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.user_ids: list[str] = []
        self._sandboxes: dict[NetworkMode, DockerSandbox] = {}

    def sandbox(self, mode: NetworkMode = NetworkMode.NONE) -> DockerSandbox:
        if mode not in self._sandboxes:
            self._sandboxes[mode] = DockerSandbox(limits=limits_for(mode))
        return self._sandboxes[mode]

    def user(self, name: str) -> WorkspacePaths:
        user_id = f"{name}-{uuid.uuid4()}"
        self.user_ids.append(user_id)
        root = self.tmp_path / "workspaces" / user_id[:8]
        root.mkdir(parents=True, exist_ok=True)
        return WorkspacePaths(user_id=user_id, root=root)

    def remove_all(self) -> None:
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


def context(
    ws: WorkspacePaths,
    sandbox: Any,
    *,
    thread_id: str = "t1",
    call_id: str | None = None,
    timeout_s: float = 60.0,
    budget: int = 65536,
    network_mode: NetworkMode = NetworkMode.NONE,
    hard_timeout_s: float | None = None,
) -> ToolContext:
    return ToolContext(
        principal=Principal(ws.user_id),
        thread_id=thread_id,
        run_id="r1",
        call_id=call_id or f"c-{uuid.uuid4().hex[:8]}",
        workspace=ws,
        limits=ToolLimits(timeout_s=timeout_s, max_result_bytes=budget),
        snapshot=snapshot_for(network_mode=network_mode, hard_timeout_s=hard_timeout_s),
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
# bash in a real container
# ---------------------------------------------------------------------------


class TestBashInContainer:
    async def test_git_status_runs_in_the_workspace(self, hx: Harness) -> None:
        """The plan's own example: a repo-shaped command over bind-mounted bytes,
        where the image's ``safe.directory='*'`` is what makes git cooperate."""
        ws = hx.user("git")
        (ws.root / "README.md").write_text("# hello\n")
        init = await call(
            "bash",
            context(ws, hx.sandbox(), call_id="git-1"),
            command="git init -q && git add -A && git status --short",
        )
        assert init.ok, text(init)
        assert "README.md" in text(init)
        status = await call(
            "bash",
            context(ws, hx.sandbox(), call_id="git-2"),
            command="git status --short",
        )
        assert status.ok, text(status)
        assert "README.md" in text(status)

    async def test_cwd_persists_across_calls_in_one_thread(self, hx: Harness) -> None:
        ws = hx.user("cwd")
        sandbox = hx.sandbox()
        first = await call(
            "bash",
            context(ws, sandbox, thread_id="ta", call_id="a"),
            command="mkdir -p src/pkg && cd src/pkg",
        )
        assert first.ok and "cwd is now ``src/pkg``" in text(first)
        second = await call(
            "bash", context(ws, sandbox, thread_id="ta", call_id="b"), command="pwd"
        )
        assert second.ok and text(second).strip().startswith("/work/src/pkg")

    async def test_a_shell_that_leaves_the_workspace_comes_back(
        self, hx: Harness
    ) -> None:
        ws = hx.user("outside")
        sandbox = hx.sandbox()
        away = await call(
            "bash", context(ws, sandbox, call_id="a"), command="cd /tmp && pwd"
        )
        assert away.ok and "outside the workspace" in text(away)
        back = await call("bash", context(ws, sandbox, call_id="b"), command="pwd")
        assert text(back).strip() == "/work"

    async def test_a_missing_command_points_at_the_manifest(self, hx: Harness) -> None:
        """Under ``none`` the answer to "can I install it" is no, so the refusal names
        what does exist instead of leaving the model to guess."""
        ws = hx.user("missing")
        result = await call(
            "bash",
            context(ws, hx.sandbox()),
            command="npm install --silent || true; npm -v",
        )
        assert not result.ok
        assert "exit 127" in text(result)
        assert "docs/sandbox.md" in text(result)

    async def test_the_timeout_kills_the_command_and_leaves_nothing_running(
        self, hx: Harness
    ) -> None:
        ws = hx.user("slow")
        sandbox = hx.sandbox()
        started = time.monotonic()
        result = await call(
            "bash", context(ws, sandbox, call_id="slow"), command="sleep 60", timeout=3
        )
        elapsed = time.monotonic() - started
        assert not result.ok
        assert result.metadata["exit_code"] == 124
        assert "killed after" in text(result)
        assert elapsed < 20, elapsed
        # The image has no `ps`; /proc is the oracle. A leaked sleep accumulates
        # until --pids-limit poisons every later exec in this container, which is
        # exactly why the kill happens inside the container (docs/sandbox.md §5).
        # The probe is written on the host — the same bytes, which is ADR-006.
        (ws.root / "probe.py").write_text(
            "import glob\n"
            "rows = []\n"
            "for path in glob.glob('/proc/[0-9]*/cmdline'):\n"
            "    try:\n"
            "        data = open(path, 'rb').read()\n"
            "    except OSError:\n"
            "        continue\n"
            "    if b'sleep' in data and b'infinity' not in data:\n"
            "        rows.append(data.decode('utf-8', 'ignore'))\n"
            "print(rows)\n"
        )
        scan = await call(
            "bash", context(ws, sandbox, call_id="ps"), command="python3 probe.py"
        )
        assert scan.ok, text(scan)
        assert text(scan).strip() == "[]", text(scan)

    async def test_exit_code_and_stderr_reach_the_model(self, hx: Harness) -> None:
        ws = hx.user("codes")
        result = await call(
            "bash", context(ws, hx.sandbox()), command="ls /nope; echo out; exit 3"
        )
        assert not result.ok
        assert result.metadata["exit_code"] == 3
        body = text(result)
        assert "out" in body and "[stderr]" in body and "[exit 3]" in body


# ---------------------------------------------------------------------------
# search in a real container
# ---------------------------------------------------------------------------


class TestSearchInContainer:
    @pytest.fixture
    def tree(self, hx: Harness) -> tuple[WorkspacePaths, Any]:
        ws = hx.user("search")
        (ws.root / "src").mkdir()
        (ws.root / "src" / "a.py").write_text("TODO fix the parser\nx = 1\n")
        (ws.root / "src" / "b.py").write_text("done = True\n")
        (ws.root / "README.md").write_text("TODO list lives in src\n")
        return ws, hx.sandbox()

    async def test_glob_finds_what_the_host_wrote(self, tree: Any) -> None:
        """ADR-006 end to end: the bytes a file tool put on the host are the bytes
        ``fd`` walks, and the paths come back in the file tools' spelling."""
        ws, sandbox = tree
        result = await call("glob", context(ws, sandbox), pattern="*.py")
        assert result.ok
        assert text(result) == "src/a.py\nsrc/b.py"

    async def test_glob_is_scoped_to_the_requested_directory(self, tree: Any) -> None:
        ws, sandbox = tree
        result = await call("glob", context(ws, sandbox), pattern="*.md", path="src")
        assert result.ok and "no files match" in text(result)

    async def test_grep_reports_workspace_relative_hits(self, tree: Any) -> None:
        ws, sandbox = tree
        result = await call("grep", context(ws, sandbox), pattern="TODO")
        assert result.ok
        lines = text(result).split("\n\n")
        assert lines[0] == "README.md:1:TODO list lives in src"
        assert lines[1] == "src/a.py:1:TODO fix the parser"
        assert result.metadata["files"] == 2

    async def test_grep_with_a_filter_and_fixed_strings(self, tree: Any) -> None:
        ws, sandbox = tree
        filtered = await call("grep", context(ws, sandbox), pattern="TODO", glob="*.py")
        assert filtered.ok and "README.md" not in text(filtered)
        literal = await call(
            "grep", context(ws, sandbox), pattern="x = 1", fixed_strings=True
        )
        assert literal.ok and "src/a.py:2:x = 1" in text(literal)

    async def test_grep_no_match_is_an_answer(self, tree: Any) -> None:
        ws, sandbox = tree
        result = await call("grep", context(ws, sandbox), pattern="nope-not-here")
        assert result.ok and "no matches" in text(result)

    async def test_a_search_cannot_be_pointed_outside(
        self, tree: Any, hx: Harness
    ) -> None:
        ws, sandbox = tree
        other = hx.user("other")
        (other.root / "secret.txt").write_text("not yours\n")
        cases = [
            ("glob", {"pattern": "*.txt", "path": f"../{other.user_id[:8]}"}),
            ("grep", {"pattern": "yours", "path": "/etc"}),
        ]
        for name, args in cases:
            result = await call(name, context(ws, sandbox), **args)
            assert not result.ok, (name, args)
            assert "workspace" in text(result), (name, args)

    async def test_search_and_shell_agree_on_one_file(self, tree: Any) -> None:
        """The same bytes seen by two engines and one host-side file tool."""
        ws, sandbox = tree
        ctx = context(ws, sandbox)
        read = await call("read_file", ctx, path="src/a.py")
        shelled = await call("bash", ctx, command="cat src/a.py")
        assert "TODO fix the parser" in text(read)
        assert text(shelled).strip() == "TODO fix the parser\nx = 1"


# ---------------------------------------------------------------------------
# network failures, per mode (§13-D8)
# ---------------------------------------------------------------------------

#: The plan's acceptance command. Quoting is single-outside/double-inside so the
#: string needs no escapes: this is the case whose *shape* matters (a traceback in,
#: guidance out), not a lesson in shell quoting.
URLOPEN = (
    "python3 -c 'import urllib.request; "
    'urllib.request.urlopen("https://example.com")\''
)


class TestNetworkTranslation:
    async def test_none_profile_explains_instead_of_dumping_a_traceback(
        self, hx: Harness
    ) -> None:
        """The plan's acceptance case, verbatim, in a real ``--network none``
        container: guidance in, stack trace out."""
        ws = hx.user("net-none")
        result = await call(
            "bash",
            context(ws, hx.sandbox(NetworkMode.NONE), network_mode=NetworkMode.NONE),
            command=URLOPEN,
        )
        assert not result.ok
        body = text(result)
        assert "network_mode: none" in body
        assert "expected behavior" in body
        assert "kill -HUP" in body
        assert "Traceback (most recent call last)" not in body
        assert "Temporary failure in name resolution" in body

    async def test_none_profile_names_a_raw_ip_failure_too(self, hx: Harness) -> None:
        """DNS wording is one fingerprint; a literal-address connect gives ENETUNREACH
        instead, and the same promise has to hold."""
        ws = hx.user("net-ip")
        result = await call(
            "bash",
            context(ws, hx.sandbox(NetworkMode.NONE), network_mode=NetworkMode.NONE),
            command=(
                "python3 -c 'import socket;s=socket.socket();s.settimeout(3);"
                's.connect(("198.51.100.7",80))\''
            ),
        )
        assert not result.ok
        assert "no route to the network" in text(result)

    async def test_internal_profile_names_its_own_boundary(self, hx: Harness) -> None:
        ws = hx.user("net-int")
        result = await call(
            "bash",
            context(
                ws,
                hx.sandbox(NetworkMode.INTERNAL),
                network_mode=NetworkMode.INTERNAL,
            ),
            command=URLOPEN,
        )
        assert not result.ok
        body = text(result)
        assert "internal-only" in body
        assert "expected behavior" not in body
        assert "Traceback (most recent call last)" not in body

    async def test_a_non_network_failure_keeps_its_traceback(self, hx: Harness) -> None:
        """Folding is scoped to network failures: an agent's own bug is evidence, and
        quietly rewriting command output would hide it."""
        ws = hx.user("trace")
        result = await call(
            "bash",
            context(ws, hx.sandbox()),
            command="python3 -c \"raise ValueError('boom')\"",
        )
        assert not result.ok
        assert "Traceback (most recent call last)" in text(result)
        assert "network" not in text(result).lower()
