"""Unit tests for app.mcp.config + the mcp.yaml loader gate (docs/plan.md T11.1).

Verification per the plan column: config validation, missing-env errors that
name the variable, and escaping paths refused. The path doctrine under test
is deliberately two-sided — what gets rejected (``..`` segments, ``./`` and
command-relative claims escaping ``config/``, ``~``) AND what must NOT be
rejected (PATH-lookup names, absolute ``${env:}``-shaped host facts,
``@scope/pkg`` argv, ``0..255``-style words), because a gate that fires on
the canonical ``npx -y @scope/pkg`` invocation is a gate operators route
around. On top of the listed cases: the plan resolves the two-layer connect
timeout, keeps disabled servers for status reporting while
``connectable`` narrows to the launch set, keeps every secret a
``SecretStr`` (repr-safe), anchors ``./`` claims to the repo root, and
re-audits a hand-built roster that never passed the loader.
"""

from __future__ import annotations

import textwrap
from collections.abc import Mapping
from pathlib import Path

import pytest
from pydantic import SecretStr

from app.config.loader import LoadedConfig, load_config_files
from app.config.schema import MCPConfig, MCPServerConfig, MCPTransport
from app.mcp.config import MCPPlan, MCPPlanError, MCPServerPlan, build_mcp_plan

SETTINGS = """
provider:
  base_url: https://llm.example.com/v1
  api_key: sk-test-not-a-real-key
  model_name: vanilla-mini
"""

FULL_ENV: Mapping[str, str] = {
    "VA_T11_TOKEN": "tok-fixture-value",
    "VA_T11_BEARER": "bearer-fixture-value",
    "VA_T11_ABS_ROOT": "/srv/deployed-data",
}


def load_mcp_tree(
    tmp_path: Path, mcp_body: str, environ: Mapping[str, str] | None = FULL_ENV
) -> LoadedConfig:
    """Write settings.yaml + one mcp.yaml into the standard layout and load."""
    config_dir = tmp_path / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    (config_dir / "settings.yaml").write_text(
        textwrap.dedent(SETTINGS).lstrip("\n"), encoding="utf-8"
    )
    (config_dir / "mcp.yaml").write_text(
        textwrap.dedent(mcp_body).lstrip("\n"), encoding="utf-8"
    )
    return load_config_files(
        repo_root=tmp_path,
        config_dir=config_dir,
        environ=dict(environ) if environ is not None else {},
    )


VALID_ROSTER = """
connect_timeout_s: 30
servers:
  - name: fs
    transport: stdio
    command: npx
    args: ["-y", "@modelcontextprotocol/server-filesystem", "./config/mcp/fs-root"]
    env:
      TOKEN: ${env:VA_T11_TOKEN}
    requires_approval: false
  - name: remote
    transport: streamable_http
    url: https://mcp.example.com/mcp
    headers:
      AUTHORIZATION: Bearer ${env:VA_T11_BEARER}
    enabled: false
    connect_timeout_s: 7.5
"""


def test_valid_roster_loads_clean_and_builds(tmp_path: Path) -> None:
    loaded = load_mcp_tree(tmp_path, VALID_ROSTER)
    assert [i for i in loaded.errors if "mcp" in i.source] == []
    assert loaded.mcp is not None

    plan = build_mcp_plan(
        loaded.mcp, repo_root=tmp_path, config_dir=tmp_path / "config"
    )
    fs = plan.by_name("fs")
    remote = plan.by_name("remote")
    assert fs is not None and remote is not None

    # stdio entry: launch shape
    assert fs.command == "npx"  # PATH lookup, untouched
    assert fs.args[0] == "-y"
    assert fs.args[1] == "@modelcontextprotocol/server-filesystem"
    assert fs.args[2] == str(tmp_path / "config/mcp/fs-root")  # ./ claim anchored
    assert fs.env["TOKEN"].get_secret_value() == "tok-fixture-value"
    assert fs.cwd == tmp_path
    assert fs.connect_timeout_s == 30.0  # falls through to the roster default
    assert fs.requires_approval is False
    assert fs.url is None and not fs.headers

    # http entry: disabled but present (status must tell it from absent)
    assert remote.connect_timeout_s == 7.5  # own value wins
    assert remote.url == "https://mcp.example.com/mcp"
    assert (
        remote.headers["AUTHORIZATION"].get_secret_value()
        == "Bearer bearer-fixture-value"
    )
    assert remote.command is None and remote.cwd is None
    assert [s.name for s in plan.connectable] == ["fs"]


def test_plan_repr_never_carries_resolved_secrets(tmp_path: Path) -> None:
    loaded = load_mcp_tree(tmp_path, VALID_ROSTER)
    assert loaded.mcp is not None
    plan = build_mcp_plan(
        loaded.mcp, repo_root=tmp_path, config_dir=tmp_path / "config"
    )
    text = repr(plan)
    assert "tok-fixture-value" not in text
    assert "bearer-fixture-value" not in text
    assert "**********" in text


@pytest.mark.parametrize(
    ("var", "needle"),
    [
        ("VA_T11_TOKEN", "VA_T11_TOKEN"),  # stdio env value
        ("VA_T11_BEARER", "VA_T11_BEARER"),  # http header value
    ],
)
def test_missing_env_var_error_names_the_variable(
    tmp_path: Path, var: str, needle: str
) -> None:
    environ = {k: v for k, v in FULL_ENV.items() if k != var}
    loaded = load_mcp_tree(tmp_path, VALID_ROSTER, environ=environ)
    errors = [i for i in loaded.errors if "mcp" in i.source]
    assert len(errors) == 1
    assert needle in errors[0].message
    # Fault isolation (same contract as every other document): the model
    # with placeholder garbage is not handed out.
    assert loaded.mcp is None


def test_empty_env_var_is_also_a_clear_error(tmp_path: Path) -> None:
    environ = {**FULL_ENV, "VA_T11_TOKEN": ""}
    loaded = load_mcp_tree(tmp_path, VALID_ROSTER, environ=environ)
    errors = [i for i in loaded.errors if "mcp" in i.source]
    assert len(errors) == 1
    assert "VA_T11_TOKEN" in errors[0].message


def test_schema_shape_validation_survives_to_the_gate(tmp_path: Path) -> None:
    loaded = load_mcp_tree(
        tmp_path,
        """
        servers:
          - name: wrong-shape
            transport: stdio
            url: https://mcp.example.com/mcp
        """,
    )
    assert loaded.mcp is None
    assert any("stdio servers require" in i.message for i in loaded.errors)


def roster_with(*server_lines: str) -> str:
    """One stdio server named ``fs`` carrying the given field lines."""
    lines = "".join(f"    {line}\n" for line in server_lines)
    return f"servers:\n  - name: fs\n    transport: stdio\n{lines}"


ESCAPING_CASES = [
    pytest.param(("command: ../evil/srv.py",), id="command-dotdot"),
    pytest.param(("command: ./service/app/main.py",), id="command-dot-slash-escape"),
    pytest.param(("command: ~/bin/srv",), id="command-tilde"),
    pytest.param(("command: data/srv",), id="command-bare-relative-escape"),
    pytest.param(
        ("command: npx", 'args: ["--root", "../../etc"]'), id="args-dotdot-token"
    ),
    pytest.param(
        ("command: npx", 'args: ["--root=../etc/passwd"]'), id="args-equals-glued"
    ),
    pytest.param(("command: npx", 'args: ["./service/setup.py"]'), id="args-dot-slash"),
]


@pytest.mark.parametrize("server_lines", ESCAPING_CASES)
def test_path_escapes_are_refused_at_the_door(
    tmp_path: Path, server_lines: tuple[str, ...]
) -> None:
    loaded = load_mcp_tree(tmp_path, roster_with(*server_lines))
    errors = [i for i in loaded.errors if i.source.startswith("config/mcp.yaml")]
    assert len(errors) == 1
    assert errors[0].path.startswith("servers[0].")
    assert "fs" in errors[0].message  # the diagnosis names its server
    # Containment errors do NOT void the model (plugins/hooks precedent):
    # the refusal happens at has_errors, the diagnosis stays in issues.
    assert loaded.mcp is not None
    # ...and the plan builder re-audits the same roster (defence in depth).
    with pytest.raises(MCPPlanError) as excinfo:
        build_mcp_plan(loaded.mcp, repo_root=tmp_path, config_dir=tmp_path / "config")
    assert str(errors[0].path) in str(excinfo.value)


def test_boring_argv_words_are_not_paths(tmp_path: Path) -> None:
    """The gate must not fire on the canonical npx invocation, PATH names,
    host-absolute facts, or slash-bearing non-path arguments."""
    loaded = load_mcp_tree(
        tmp_path,
        """
        servers:
          - name: fs
            transport: stdio
            command: mcp-server-filesystem
            args: ["-y", "@modelcontextprotocol/server-filesystem", "0..255",
                   "--port=8080", "config/mcp/fs-root"]
          - name: host-abs
            transport: stdio
            command: ${env:VA_T11_ABS_ROOT}
            args: ["--root", "${env:VA_T11_ABS_ROOT}"]
          - name: inside
            transport: stdio
            command: config/mcp/bin/srv
        """,
    )
    assert [i for i in loaded.errors if i.source.startswith("config/mcp.yaml")] == []
    assert loaded.mcp is not None
    plan = build_mcp_plan(
        loaded.mcp, repo_root=tmp_path, config_dir=tmp_path / "config"
    )
    fs = plan.by_name("fs")
    assert fs is not None
    # bare relative argv words stay opaque: spawn-time cwd pins their meaning
    assert fs.args[4] == "config/mcp/fs-root"
    # a slash-bearing relative COMMAND is exec-resolved, so it gets anchored
    inside = plan.by_name("inside")
    assert inside is not None
    assert inside.command == str(tmp_path / "config/mcp/bin/srv")


def test_hand_built_roster_is_reaudited_by_the_builder() -> None:
    """The builder's re-audit is the door for rosters that never passed the
    loader (plugin contributions arrive this way until T12.4 gates them)."""
    roster = MCPConfig(
        servers=[
            MCPServerConfig(
                name="plugged",
                transport=MCPTransport.STDIO,
                command="../outside/srv",
                args=["--root", "./escape"],
            )
        ]
    )
    with pytest.raises(MCPPlanError) as excinfo:
        build_mcp_plan(roster, repo_root=Path("/r"), config_dir=Path("/r/config"))
    assert len(excinfo.value.problems) == 2
    assert all("plugged" in p for p in excinfo.value.problems)


def test_plan_structural_pins() -> None:
    with pytest.raises(ValueError, match="requires command"):
        MCPServerPlan(
            name="x",
            transport=MCPTransport.STDIO,
            connect_timeout_s=1.0,
            requires_approval=True,
            enabled=True,
            cwd=Path("/r"),
        )
    with pytest.raises(ValueError, match="requires cwd"):
        MCPServerPlan(
            name="x",
            transport=MCPTransport.STDIO,
            connect_timeout_s=1.0,
            requires_approval=True,
            enabled=True,
            command="npx",
        )
    with pytest.raises(ValueError, match="must not carry"):
        MCPServerPlan(
            name="x",
            transport=MCPTransport.STREAMABLE_HTTP,
            connect_timeout_s=1.0,
            requires_approval=True,
            enabled=True,
            url="https://e.com/mcp",
            command="npx",
        )
    dup = MCPServerPlan(
        name="x",
        transport=MCPTransport.STREAMABLE_HTTP,
        connect_timeout_s=1.0,
        requires_approval=True,
        enabled=True,
        url="https://e.com/mcp",
    )
    with pytest.raises(ValueError, match="duplicate MCP plan server"):
        MCPPlan(servers=(dup, dup))


def test_empty_roster_is_a_valid_empty_plan(tmp_path: Path) -> None:
    loaded = load_mcp_tree(tmp_path, "servers: []\n")
    assert loaded.mcp is not None
    plan = build_mcp_plan(
        loaded.mcp, repo_root=tmp_path, config_dir=tmp_path / "config"
    )
    assert plan.servers == () and plan.connectable == ()


def test_secret_values_stay_secret_strs_in_the_plan(tmp_path: Path) -> None:
    loaded = load_mcp_tree(tmp_path, VALID_ROSTER)
    assert loaded.mcp is not None
    plan = build_mcp_plan(
        loaded.mcp, repo_root=tmp_path, config_dir=tmp_path / "config"
    )
    assert plan.by_name("fs") is not None
    assert all(
        isinstance(v, SecretStr)
        for s in plan.servers
        for v in (*s.env.values(), *s.headers.values())
    )
