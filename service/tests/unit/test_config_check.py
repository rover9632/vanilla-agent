"""Unit tests for app.config.check + the CLI (docs/plan.md T1.6).

Plan column, verbatim: "故意引用不存在工具 → 非零退出；故意放一个 `sk-` →
error；故意写一个近似拼错的部署变量名 → error 且提示正主". Engine-level
counterparts of all three, plus the full T1.6 surface: placeholder audit
mode for unset env references, the §8.11 listen gate, §8.10b sizing,
secret scan (including untracked *.local.yaml — §8.6's false-comfort
point), unknown-file detection, reference integrity across
skills/agents/rules/plugins/hooks, and CLI exit codes / dump masking via
subprocess.

Hermeticity: the engine takes every environment probe as a parameter; CLI
subprocesses get a minimal env with REPO_ROOT pinned at the tmp tree (so
even the developer's real .env cannot leak into expectations).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from hermetic_env import hermetic_environ

from app.config.check import run_config_check
from app.config.issue import ConfigIssue
from app.skills.frontmatter import MAX_SKILL_BODY_BYTES
from app.subagents.defs import MAX_AGENT_BODY_BYTES

SERVICE_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = SERVICE_DIR.parent

BIG_RAM = 128 * 1024**3

#: The six builtin names this build declares but does not implement, so their catalog
#: default is ``enabled: false`` (T6.8). ``test_config_schema.py`` pins this against
#: ``BUILTIN_TOOL_SPECS``; here it is the expected shape of a default-catalog report.
#: The catalog names with no handler in this build — `ask_user` left this list in T8.3 and
#: the plan-mode pair in T8.4, which is the "default flips in the same change as the handler"
#: rule in ``app/config/schema.py`` being enforced from the other side.
_UNIMPLEMENTED_NAMES = frozenset(
    {
        # `task` left this set with T10.2's handler; the comment above the definition is the
        # rule that makes the list and the roster agree.
        "todo_write",
    }
)

SETTINGS_OK = """provider:
  base_url: https://llm.example.com/v1
  api_key: "${env:T6_KEY}"
  model_name: test-model
"""


@pytest.fixture(autouse=True)
def _service_is_a_different_account(monkeypatch: pytest.MonkeyPatch) -> None:
    """Audit tests are about config CONTENT; the §8.7 ownership probe
    would otherwise flag every tmp file (runner == owner). Enforcement has
    its own tests in test_config_trust.py."""
    monkeypatch.setattr("app.config.trust._current_uid", lambda: -1)


def build_tree(tmp_path: Path, files: dict[str, str]) -> Path:
    """Write a full config tree (six roster docs at minimum) under tmp."""
    config = tmp_path / "config"
    config.mkdir(parents=True, exist_ok=True)
    roster = {
        "settings.yaml": SETTINGS_OK,
        "tools.yaml": "",
        "permissions.yaml": "",
        "hooks.yaml": "",
        "mcp.yaml": "",
        "plugins.yaml": "",
    }
    roster.update(files)
    for name, body in roster.items():
        target = config / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
    return tmp_path


def write_resource(tmp_path: Path, rel: str, body: str) -> None:
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def skill_body(name: str, allowed: str = "[read_file]") -> str:
    return (
        f"---\nname: {name}\ndescription: test skill\n"
        f"allowed_tools: {allowed}\n---\n\nbody\n"
    )


def agent_body(name: str, extra: str = "") -> str:
    return f"---\nname: {name}\ndescription: test agent\n{extra}---\n\nbody\n"


def check(
    tmp_path: Path,
    *,
    environ: dict[str, str] | None = None,
    listen_addr: str | None = "127.0.0.1:8000",
    memory: int | None = BIG_RAM,
    dotenv_keys: list[str] | None = None,
) -> list[ConfigIssue]:
    issues, _snap = run_config_check(
        repo_root=tmp_path,
        environ={"T6_KEY": "value-not-a-secret", **(environ or {})},
        listen_addr=listen_addr,
        host_memory=lambda: memory,
        dotenv_keys=lambda: dotenv_keys or [],
    )
    return issues


def errs(issues: list[ConfigIssue]) -> list[ConfigIssue]:
    return [i for i in issues if i.level == "error"]


# ---------------------------------------------------------------------------
# Clean tree + placeholder audit mode
# ---------------------------------------------------------------------------


def test_clean_tree_has_zero_findings(tmp_path: Path) -> None:
    tree = build_tree(tmp_path, {})
    assert check(tree) == []


def test_unset_reference_gets_placeholder_and_warning(tmp_path: Path) -> None:
    tree = build_tree(tmp_path, {})
    issues, snapshot = run_config_check(
        repo_root=tree,
        environ={},
        listen_addr="127.0.0.1",
        host_memory=lambda: BIG_RAM,
        dotenv_keys=list,
    )
    warnings = [i for i in issues if i.level == "warning"]
    assert any(
        "T6_KEY is unset" in i.message and "placeholder" in i.message for i in warnings
    )
    # Audit mode still assembles — that is the whole point on CI machines.
    assert snapshot is not None
    # ...and the placeholder never looks like a planted secret to the scan.
    assert errs(issues) == []


# ---------------------------------------------------------------------------
# Reference integrity (plan column #1: 引用不存在工具 → error)
# ---------------------------------------------------------------------------


def test_skill_referencing_disabled_tool_is_error(tmp_path: Path) -> None:
    """T9.4 moved this judgement onto the boot path, and the audit followed it rather
    than duplicating it: the finding now arrives through the pipeline's refusal, which
    is why the tree also gets the "deeper audits skipped" warning it used to not need.

    Same message, same source, same path as before the move — what an operator reads did
    not change, only who produced it (``app.config.refs`` via
    :meth:`app.config.snapshot.ConfigSnapshot.validate`).
    """
    tree = build_tree(
        tmp_path,
        {
            "tools.yaml": """
tools:
  write_file: {enabled: false}
"""
        },
    )
    write_resource(
        tree,
        "config/skills/writer/SKILL.md",
        skill_body("writer", allowed="[write_file]"),
    )
    issues = check(tree)
    assert len(errs(issues)) == 1
    assert "disables" in errs(issues)[0].message
    assert errs(issues)[0].source.endswith("SKILL.md")
    assert errs(issues)[0].path == "allowed_tools"
    # One author: the reference stage did not ALSO report it. Without the dedupe in
    # run_config_check this is where a doubled line would show up.
    assert sum("config/tools.yaml disables" in i.message for i in issues) == 1
    assert any("refused assembly" in i.message for i in issues if i.level == "warning")


def test_a_skill_denied_by_the_rules_reaches_the_audit_as_a_warning(
    tmp_path: Path,
) -> None:
    """The warning-shaped half of T9.4 rides into the report through
    ``snapshot.issues`` — proof that assembly carries cross-file warnings instead of
    computing them into a discarded local.
    """
    tree = build_tree(
        tmp_path,
        {
            "permissions.yaml": """
rules:
  - effect: deny
    pattern: grep
""",
        },
    )
    write_resource(
        tree,
        "config/skills/hunter/SKILL.md",
        skill_body("hunter", allowed="[grep]"),
    )
    issues = check(tree)
    hits = [i for i in issues if i.path == "allowed_tools"]
    assert len(hits) == 1
    assert hits[0].level == "warning"
    assert not errs(issues)  # the tree still boots


def test_skill_referencing_unknown_tool_is_error(tmp_path: Path) -> None:
    tree = build_tree(tmp_path, {})
    write_resource(
        tree, "config/skills/s1/SKILL.md", skill_body("s1", allowed="[read_fiile]")
    )
    issues = check(tree)
    assert len(errs(issues)) == 1
    assert "unknown tool reference" in errs(issues)[0].message


def test_mcp_server_references(tmp_path: Path) -> None:
    tree = build_tree(
        tmp_path,
        {
            "mcp.yaml": """
servers:
  - {name: live-server, transport: stdio, command: mcp-a}
  - {name: dead-server, transport: stdio, command: mcp-b, enabled: false}
"""
        },
    )
    write_resource(
        tree,
        "config/skills/m/SKILL.md",
        skill_body(
            "m",
            allowed='["mcp__live-server__t", "mcp__dead-server__t", '
            '"mcp__ghost-server__t", "mcp__*__t"]',
        ),
    )
    issues = check(tree)
    messages = " | ".join(i.message for i in issues)
    assert "ghost-server" in messages and "does not register" in messages
    assert "dead-server" in messages and "disabled" in messages
    # live-server fine; wildcard opens namespace with servers registered
    assert len(errs(issues)) == 1  # only ghost-server is an error


def test_agent_model_and_mode_are_bounded(tmp_path: Path) -> None:
    tree = build_tree(tmp_path, {})
    write_resource(
        tree,
        "config/agents/a1.md",
        agent_body("a1", extra="model: not-allowed\npermission_mode: bypass\n"),
    )
    issues = check(tree)
    paths = {i.path for i in errs(issues)}
    assert paths == {"model", "permission_mode"}
    assert any("allowed_models" in i.message for i in errs(issues))


def test_image_models_outside_the_allow_set_reach_the_audit(tmp_path: Path) -> None:
    """M14/ADR-016 reference integrity, single-file kind: image_models is a
    capability statement about allowed models, so a name outside the allow-set
    is refused at load (same door as the default-model rule) and shows up as
    an error naming the field — an operator must not learn about it from a
    provider 400 at chat time."""
    tree = build_tree(
        tmp_path,
        {
            "settings.yaml": SETTINGS_OK
            + """
  image_models: [ghost-vision]
"""
        },
    )
    hits = [i for i in errs(check(tree)) if "image_models" in i.message]
    assert len(hits) == 1
    assert hits[0].source == "config/settings.yaml"

    # The clean form (a declared model) loads with zero findings.
    tree_ok = build_tree(
        tmp_path,
        {
            "settings.yaml": SETTINGS_OK
            + """
  image_models: [test-model]
"""
        },
    )
    assert check(tree_ok) == []


def test_permission_rule_unknown_tool_segments_checked(tmp_path: Path) -> None:
    """Reference integrity for rules whose grammar is VALID but whose tool
    name does not resolve (T7.1 turned pattern SYNTAX into a load error, so
    the wildcard-bearing forms that survive to here are grammatical and get
    their name/server segments checked). `read_fiile` is a typo'd builtin;
    `mcp__ghost__*` wildcards an unregistered server — both errors at their
    own ``rules[N].pattern`` path."""
    tree = build_tree(
        tmp_path,
        {
            "mcp.yaml": """
servers:
  - {name: live-server, transport: stdio, command: "x"}
""",
            "permissions.yaml": """
rules:
  - {effect: allow, pattern: read_file}
  - {effect: ask, pattern: "read_fiile"}
  - {effect: ask, pattern: "mcp__ghost__*"}
  - {effect: ask, pattern: "mcp__live-server__*"}
  - {effect: deny, pattern: "mcp__live-server__rm"}
""",
        },
    )
    issues = check(tree)
    bad_paths = {i.path for i in errs(issues)}
    assert bad_paths == {"rules[1].pattern", "rules[2].pattern"}
    # the valid wildcard + exact-mcp forms produce no finding of their own
    assert "rules[3].pattern" not in bad_paths
    assert "rules[4].pattern" not in bad_paths


def test_permission_rule_mcp_all_needs_a_server(tmp_path: Path) -> None:
    """`mcp__*` (every server's tools) is grammatical but references the
    namespace as a whole: with NO server registered it protects nothing, so
    the reference check flags it; register one and it is honest."""
    tree = build_tree(
        tmp_path,
        {"permissions.yaml": "rules:\n  - {effect: deny, pattern: 'mcp__*'}\n"},
    )
    errs_paths = {i.path for i in errs(check(tree))}
    assert "rules[0].pattern" in errs_paths
    assert "no server is registered" in " ".join(i.message for i in errs(check(tree)))

    tree2 = build_tree(
        tmp_path,
        {
            "mcp.yaml": "servers:\n  - {name: s, transport: stdio, command: x}\n",
            "permissions.yaml": "rules:\n  - {effect: deny, pattern: 'mcp__*'}\n",
        },
    )
    assert "rules[0].pattern" not in {i.path for i in errs(check(tree2))}


def test_bad_rule_pattern_is_a_load_error_not_a_reference_error(
    tmp_path: Path,
) -> None:
    """Grammar rejection happens while parsing permissions.yaml, so the whole
    document fails (snapshot is None) and the message is the grammar's own,
    located at ``rules[N].pattern`` — it does NOT reach the tool-reference
    pass (which never saw a model)."""
    tree = build_tree(
        tmp_path,
        {"permissions.yaml": "rules:\n  - {effect: deny, pattern: '*'}\n"},
    )
    issues = check(tree)
    assert any(
        i.path.endswith("rules[0].pattern") and i.level == "error" for i in issues
    ), issues
    # the failure is a parse error, so no reference-integrity issue follows
    assert not any("neither a builtin" in i.message for i in issues)


def test_reference_pass_reports_grammar_failure_it_cannot_normaly_see(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The belt branch in ``_walk_rules``: the schema refuses bad grammar at
    load, so a snapshot reaching the reference pass with an unparsable
    pattern means it BYPASSED the schema (a future assembly bug, not a user
    typo). The check must report it as a finding, not crash the run. Forced
    by patching the grammar only in check.py's namespace — schema.py keeps
    the real one, so a valid tree still loads and reaches the pass."""
    from app.permissions.rules import PatternSyntaxError, parse_pattern

    def exploding_parse(raw: str):  # type: ignore[no-untyped-def]
        raise PatternSyntaxError(raw, "forced by test")

    tree = build_tree(
        tmp_path,
        {"permissions.yaml": "rules:\n  - {effect: deny, pattern: read_file}\n"},
    )
    monkeypatch.setattr("app.config.check.parse_pattern", exploding_parse)
    issues = check(tree)  # must not raise
    assert any(
        i.path == "rules[0].pattern" and "forced by test" in i.message
        for i in errs(issues)
    ), issues
    monkeypatch.setattr("app.config.check.parse_pattern", parse_pattern)
    assert check(tree) == []  # the tree itself is clean; only the patch was


def test_plugin_directory_and_hook_script_must_exist(tmp_path: Path) -> None:
    tree = build_tree(
        tmp_path,
        {
            "plugins.yaml": """
plugins:
  - {name: p-present, path: config/plugins/p-present}
  - {name: p-missing, path: config/plugins/p-missing}
""",
            "hooks.yaml": """
hooks:
  - {event: PreToolUse, matcher: bash, kind: command,
     target: config/hooks/guard.sh}
""",
        },
    )
    (tree / "config" / "plugins" / "p-present").mkdir(parents=True)
    issues = check(tree)
    error_paths = {i.path for i in errs(issues)}
    assert "plugins[1].path" in error_paths  # missing directory
    assert "hooks[0].target" in error_paths  # missing script
    assert any(
        "plugin.json" in i.message for i in issues if i.level == "warning"
    )  # present but manifest-less
    # make every declared thing exist -> clean
    write_resource(tree, "config/hooks/guard.sh", "#!/bin/sh\nexit 0\n")
    # T1.7 trust audit joins the party: the spawnable script also needs
    # its exec bit (argv-direct spawn, §8.7).
    os.chmod(tree / "config/hooks/guard.sh", 0o755)
    for name in ("p-present", "p-missing"):
        manifest = tree / "config/plugins" / name / ".vanilla-plugin" / "plugin.json"
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text("{}", encoding="utf-8")
    assert check(tree) == []


# ---------------------------------------------------------------------------
# Secret scan (plan column #2: 故意放一个 sk- → error)
# ---------------------------------------------------------------------------


def test_planted_sk_secret_is_an_error(tmp_path: Path) -> None:
    tree = build_tree(
        tmp_path,
        {
            "mcp.yaml": """
servers:
  - name: s1
    transport: streamable_http
    url: https://mcp.example.com/rpc
    headers:
      Authorization: Bearer sk-reallookingsecret123
"""
        },
    )
    issues = check(tree)
    hits = [i for i in errs(issues) if "plaintext-secret" in i.message]
    assert len(hits) == 1
    assert "sk-style key" in hits[0].message
    assert hits[0].source.startswith("config/mcp.yaml:")


def test_secret_scan_covers_untracked_local_yaml(tmp_path: Path) -> None:
    """§8.6's false-comfort point: the gate-closed overlay is STILL scanned."""
    tree = build_tree(tmp_path, {})
    write_resource(
        tree,
        "config/settings.local.yaml",
        """provider:
  base_url: https://llm.example.com/v1
  api_key: sk-plantedinlocalfile99
  model_name: test-model
""",
    )
    issues = check(tree)  # allow_local defaults to False
    assert any("sk-style key" in i.message for i in errs(issues))


def test_secret_scan_other_patterns_and_ignore_marker(tmp_path: Path) -> None:
    tree = build_tree(
        tmp_path,
        {
            "hooks.yaml": "# config/hooks.yaml\nhooks: []\n",
        },
    )
    write_resource(
        tree,
        "config/plugins/p/notes.md",
        """
-----BEGIN RSA PRIVATE KEY-----
MIIB...
""",
    )
    issues = check(tree)
    assert any("PEM private-key header" in i.message for i in errs(issues))

    # ignore marker suppresses its own line only — never a neighbor
    tree2 = build_tree(
        tmp_path / "t2",
        {
            "tools.yaml": (
                "defaults: {timeout_s: 60}"
                "  # doc sample sk-notrealsecretvalue config-check:ignore\n"
                "tools: {read_file: {timeout_s: 5}}"
                "  # sk-secondplantedsecret\n"
            )
        },
    )
    hits = [i for i in check(tree2) if "plaintext-secret" in i.message]
    assert len(hits) == 1
    assert hits[0].source.endswith(":2")  # the unmarked second line

    # long base64 runs error in YAML, tolerated in prose
    tree3 = build_tree(tmp_path / "t3", {})
    write_resource(tree3, "config/skills/s/SKILL.md", skill_body("s") + "A" * 60 + "\n")
    # valid skill, prose carries a data-URI-ish blob: markdown is scanned
    # for keys/PEM/JWT only — not base64 runs.
    assert check(tree3) == []
    tree4 = build_tree(tmp_path / "t4", {"hooks.yaml": f"hooks: []\n# {'A' * 60}\n"})
    hits = [i for i in check(tree4) if "long base64" in i.message]
    assert len(hits) == 1


def test_jwt_hit_wildcard_without_servers_and_skill_model(tmp_path: Path) -> None:
    # JWT shape in a yaml value
    tree = build_tree(
        tmp_path,
        {
            "mcp.yaml": """
servers: []
""",
        },
    )
    write_resource(tree, "config/plugins/jwt.md", "not scanned prose\n")
    write_resource(
        tree,
        "config/settings.local.yaml",
        SETTINGS_OK.replace(
            "${env:T6_KEY}",
            "Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NS5zdHJpbmcifQ.sig",
        ),
    )
    issues = check(tree)
    assert any("JWT" in i.message for i in errs(issues))

    # wildcard reference with NO registered server -> error
    tree2 = build_tree(tmp_path / "t2", {})
    write_resource(
        tree2, "config/skills/w/SKILL.md", skill_body("w", allowed='["mcp__*__t"]')
    )
    assert any("no server is registered" in i.message for i in errs(check(tree2)))

    # skill model outside allowed_models -> error (mirrors the agent rule)
    tree3 = build_tree(tmp_path / "t3", {})
    write_resource(
        tree3,
        "config/skills/sm/SKILL.md",
        """---
name: sm
description: d
model: ghost-model
---

body
""",
    )
    hits = [i for i in errs(check(tree3)) if i.path == "model"]
    assert len(hits) == 1 and "ghost-model" in hits[0].message


@pytest.mark.parametrize(
    ("body", "fragment"),
    [
        ("no frontmatter at all", "missing YAML frontmatter"),
        ("---\nname: x\n", "unterminated YAML frontmatter"),
        # T9.1 moved the fence onto the loader's own YAML stage, so these two
        # read the way a config-document error reads (same author, same wording)
        # and the `source` carries the offending line.
        ("---\n{invalid: [\n---\n", "YAML syntax error"),
        ("---\n- just\n- a\n- list\n---\n", "must be a mapping"),
    ],
)
def test_frontmatter_failure_modes_report_cleanly(tmp_path, body, fragment) -> None:
    tree = build_tree(tmp_path, {})
    write_resource(tree, "config/skills/bad/SKILL.md", body)
    issues = check(tree)
    assert any(fragment in i.message for i in errs(issues))


def test_t9_1_grammar_rules_reach_the_audit_surface(tmp_path: Path) -> None:
    # The four findings only the file/tree rules can produce, asserted through the
    # check engine: from T9.2 the boot path scans the same roots, so this is where
    # "an unbuildable skill is a config error, not a surprise at request time"
    # gets pinned. One finding per mistake — a broken resource must not also
    # surface as a phantom row or a second complaint.
    tree = build_tree(tmp_path, {})
    write_resource(tree, "config/skills/other/SKILL.md", skill_body("not-the-dir"))
    write_resource(
        tree,
        "config/skills/huge/SKILL.md",
        skill_body("huge") + "a" * (MAX_SKILL_BODY_BYTES + 1),
    )
    write_resource(tree, "config/skills/low/skill.md", skill_body("low"))
    write_resource(tree, "config/skills/notes.md", "stray prose\n")
    issues = errs(check(tree))
    joined = " | ".join(i.message for i in issues)
    for fragment in (
        "does not match the directory slug",
        "over the",
        "has no SKILL.md",
        "is read by nothing",
    ):
        assert fragment in joined, fragment
    assert len(issues) == 4
    assert all(i.source.startswith("config/skills/") for i in issues)


def test_host_memory_probe_reads_meminfo_shapes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from app.config import check as check_mod

    fake = tmp_path / "meminfo"
    fake.write_text("MemTotal:       32768 kB\nMemFree: 1 kB\n")
    real = Path
    monkeypatch.setattr(
        check_mod, "Path", lambda *_a, **_k: real("/proc/meminfo") if not _a else fake
    )
    assert check_mod.host_total_memory_bytes() == 32768 * 1024
    missing = tmp_path / "nope"
    monkeypatch.setattr(check_mod, "Path", lambda *_a, **_k: missing)
    assert check_mod.host_total_memory_bytes() is None


def test_default_dotenv_key_audit_uses_runtime_repo_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.config import check as check_mod

    (tmp_path / ".env").write_text("SOME_KEY=1\nOTHER_KEY=2\n", encoding="utf-8")
    monkeypatch.setattr(check_mod, "default_dotenv_path", lambda: tmp_path / ".env")
    assert check_mod.default_dotenv_key_audit() == ["OTHER_KEY", "SOME_KEY"]


# ---------------------------------------------------------------------------
# Unknown files + dotenv typos (plan column #3: 近似拼错 → error 提示正主)
# ---------------------------------------------------------------------------


def test_unknown_config_files_warn_with_suggestions(tmp_path: Path) -> None:
    tree = build_tree(tmp_path, {})
    write_resource(tree, "config/settings.local.yml", "provider: {}\n")
    write_resource(tree, "config/notes.txt", "hi\n")
    (tree / "config" / "scratch").mkdir()
    (tree / "config" / "scratch" / "x.txt").write_text("hi\n")
    issues = check(tree)
    warnings = [i.message for i in issues if i.level == "warning"]
    assert any("did you mean" in m and "settings.local.yaml" in m for m in warnings)
    assert any("unknown file" in m for m in warnings)
    assert any("unexpected directory" in m for m in warnings)
    assert errs(issues) == []  # unknown files warn, never block


def test_dotenv_near_miss_typo_points_at_the_real_variable(tmp_path: Path) -> None:
    tree = build_tree(tmp_path, {})
    issues = check(
        tree,
        dotenv_keys=[
            "SESSION_TTL_DAY",  # near-miss of SESSION_TTL_DAYS
            "SECRET_MASTER_EXTRA",  # legit extra key, tolerated
            "MY_PROXY_URL",  # unrelated, tolerated
        ],
    )
    typed = errs(issues)
    assert len(typed) == 1
    assert typed[0].source == ".env" and typed[0].path == "SESSION_TTL_DAY"
    assert "did you mean SESSION_TTL_DAYS" in typed[0].message
    assert "SECRET_MASTER_EXTRA" not in " ".join(i.message for i in issues)


# ---------------------------------------------------------------------------
# §8.11 listen gate + §8.10b sizing
# ---------------------------------------------------------------------------


def test_open_registration_listen_gate(tmp_path: Path) -> None:
    tree = build_tree(tmp_path, {})
    # non-loopback + open -> error (§8.11, the T1.5-mandated visibility)
    issues = check(tree, listen_addr="0.0.0.0:8000")
    assert any(i.level == "error" and "non-loopback" in i.message for i in issues)
    # undeclared -> warning (the check never guesses)
    assert any(
        "LISTEN_ADDR undeclared" in i.message
        for i in check(tree, listen_addr=None)
        if i.level == "warning"
    )
    # loopback forms are clean
    for addr in ("127.0.0.1", "127.5.5.5:8000", "localhost:3000", "::1", "[::1]:8080"):
        assert not [
            i for i in check(tree, listen_addr=addr) if "registration" in i.path
        ], addr


def test_closed_registration_needs_no_listen_declaration(tmp_path: Path) -> None:
    tree = build_tree(
        tmp_path,
        {
            "settings.yaml": SETTINGS_OK
            + """
registration:
  open: false
"""
        },
    )
    # Closed registration ⇒ no LISTEN finding at all (§8.11's gate is about
    # open signup, not the bind). Scoped to registration findings so the
    # unrelated fetch-egress warning (ADR-017, its own case below) cannot
    # mask a regression in the gate this case is about.
    assert [
        i for i in check(tree, listen_addr="0.0.0.0") if "registration" in i.path
    ] == []


def test_fetch_egress_ask_gate_warns_only_on_public_bind(tmp_path: Path) -> None:
    """ADR-017's visibility gate: ``unlisted: ask`` × non-loopback bind nags —
    and every one of the three exits silences it (deny posture, tool off,
    loopback bind). An unset LISTEN_ADDR stays silent too: config-check
    guesses nothing, and the registration gate already nags that missing
    fact once — two findings for one blank would be report noise."""

    def egress() -> list[ConfigIssue]:
        return [
            i
            for i in check(tree, listen_addr=addr)
            if i.path == "tools.http_fetch.unlisted"
        ]

    tree = build_tree(tmp_path, {})
    # Default catalog: http_fetch enabled, unlisted defaults to ask.
    addr = "0.0.0.0"
    hits = egress()
    assert len(hits) == 1 and hits[0].level == "warning"
    assert "unlisted: deny" in hits[0].message  # the finding names its own exit
    # Loopback forms are silent…
    for addr in ("127.0.0.1", "::1", "localhost:3000"):
        assert egress() == [], addr
    # …as is the unset declaration…
    addr = None
    assert egress() == []
    # …the deny posture…
    addr = "0.0.0.0"
    build_tree(tmp_path, {"tools.yaml": "tools:\n  http_fetch:\n    unlisted: deny\n"})
    assert egress() == []
    # …and a switched-off tool.
    build_tree(
        tmp_path,
        {
            "tools.yaml": "tools:\n  http_fetch:\n    enabled: false\n    unlisted: ask\n"
        },
    )
    assert egress() == []


def test_container_sizing_warns_on_overshoot_and_unknown_ram(tmp_path: Path) -> None:
    tree = build_tree(tmp_path, {})
    # 8 × 2g = 16 GiB needs >= 48 GiB host RAM for the 1/3 rule (§8.10b)
    assert any(
        "§8.10b" in i.message
        for i in check(tree, memory=16 * 1024**3)
        if i.level == "warning"
    )
    assert any(
        "host RAM unknown" in i.message
        for i in check(tree, memory=None)
        if i.level == "warning"
    )
    assert not any("§8.10b" in i.message for i in check(tree, memory=64 * 1024**3))


# ---------------------------------------------------------------------------
# The real shipped config must pass (make lint depends on it)
# ---------------------------------------------------------------------------


def test_repo_config_passes_with_zero_errors() -> None:
    issues, snapshot = run_config_check(
        repo_root=REPO_ROOT,
        environ=hermetic_environ(),
        listen_addr="127.0.0.1:8000",
        host_memory=lambda: BIG_RAM,
        dotenv_keys=list,
    )
    assert errs(issues) == []
    assert snapshot is not None


# ---------------------------------------------------------------------------
# CLI: subprocess exit codes and dump masking
# ---------------------------------------------------------------------------


def _cli_env(tmp_path: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    return {
        # PATH is added by _run_cli from the real environ; REPO_ROOT pins the
        # dotenv lookup away from the developer's actual .env.
        "REPO_ROOT": str(tmp_path),
        "T6_KEY": "value-not-a-secret",
        "LISTEN_ADDR": "127.0.0.1:8000",
        **(extra or {}),
    }


def _run_cli(
    tree: Path, *args: str, env_extra: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    import os as _os

    env = {"PATH": _os.environ["PATH"], **_cli_env(tree, env_extra)}
    return subprocess.run(
        [sys.executable, "-m", "app.config", *args, "--repo-root", str(tree)],
        check=False,  # exit codes ARE the assertions here
        cwd=SERVICE_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_cli_check_exit_codes(tmp_path: Path) -> None:
    tree = build_tree(tmp_path, {})
    clean = _run_cli(tree, "check")
    assert clean.returncode == 0
    assert "config-check: 0 error(s)" in clean.stdout

    write_resource(
        tree, "config/skills/bad/SKILL.md", skill_body("bad", allowed="[no_such_tool]")
    )
    broken = _run_cli(tree, "check")
    assert broken.returncode == 1  # plan column: 非零退出
    assert "[ERROR" in broken.stdout
    assert "config-check: 1 error(s)" in broken.stdout


def test_cli_check_refuses_a_skill_naming_a_tool_the_roster_disables(
    tmp_path: Path,
) -> None:
    """T9.4's verification column, verbatim: "故意引用被 ``tools.yaml`` 关掉的工具 →
    config-check 非零退出".

    The distinction from the case above is the point: ``no_such_tool`` never existed,
    while ``write_file`` is a real tool this deployment turned off — a claim about
    capabilities, not a typo. Since T9.4 both also refuse the BOOT, and this subprocess
    run is the operator's copy of that answer (`write_file` is enabled by the schema
    default here, so the tree has to disable it explicitly).
    """
    tree = build_tree(
        tmp_path,
        {"tools.yaml": "tools:\n  write_file: {enabled: false}\n"},
    )
    write_resource(
        tree,
        "config/skills/writer/SKILL.md",
        skill_body("writer", allowed="[write_file]"),
    )
    result = _run_cli(tree, "check")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "config/tools.yaml disables" in result.stdout
    assert "config-check: 1 error(s)" in result.stdout


def test_cli_check_listens_to_env_listen_addr(tmp_path: Path) -> None:
    tree = build_tree(tmp_path, {})
    result = _run_cli(tree, "check", env_extra={"LISTEN_ADDR": "0.0.0.0"})
    assert result.returncode == 1
    assert "non-loopback" in result.stdout


def test_cli_check_counts_the_scanned_skills(tmp_path: Path) -> None:
    # The operator-visible half of T9.2: after editing a SKILL.md, "did it get
    # picked up" is the question, and `sources` (roster documents only) cannot
    # answer it — so the summary names the resource scan beside the file count.
    tree = build_tree(tmp_path, {})
    write_resource(tree, "config/skills/demo/SKILL.md", skill_body("demo"))
    result = _run_cli(tree, "check", env_extra={"T6_KEY": "value-not-a-secret"})
    assert result.returncode == 0, result.stdout
    assert "1 skill(s)" in result.stdout


def test_cli_dump_masks_secrets_and_lists_resources(tmp_path: Path) -> None:
    tree = build_tree(tmp_path, {})
    write_resource(
        tree,
        "config/skills/demo/SKILL.md",
        skill_body("demo", allowed="[read_file, glob]"),
    )
    write_resource(tree, "config/agents/helper.md", agent_body("helper"))
    result = _run_cli(tree, "dump", env_extra={"T6_KEY": "SUPERSECRET9999"})
    assert result.returncode == 0
    report = json.loads(result.stdout)
    assert "SUPERSECRET9999" not in result.stdout
    assert report["provider"]["api_key"] == "**********"
    assert [s["slug"] for s in report["skills"]] == ["demo"]
    assert [a["slug"] for a in report["agents"]] == ["helper"]
    skill = report["skills"][0]
    # T9.2: dump/report is the OPERATOR surface, so it carries the three things
    # `/capabilities` must not — provenance, the content hash that answers "is the
    # running snapshot the one my commit describes", and the body's size (the
    # prompt-side cost of T9.3's index section). The body itself stays out: it is
    # prose that belongs in the file, and dumping it would make the CLI a second
    # copy of every skill.
    assert skill["origin"] == "operator"
    assert len(skill["content_sha256"]) == 64
    assert skill["body_bytes"] == len("body")
    assert skill["source"] == "config/skills/demo/SKILL.md"
    assert "body" not in skill
    # The default catalog is not "nothing off" any more (T6.8): the names with no
    # handler in any build are disabled *by default*, so a tree that never mentions
    # tools.yaml reports the truth — twelve live tools (T8.3 added ask_user, T9.3
    # skill_load), two waiting for their milestone.
    assert set(report["tools"]["disabled"]) == _UNIMPLEMENTED_NAMES
    assert "read_file" not in report["tools"]["disabled"]
    assert report["version"] == 1
    assert report["sources"][0]["file"] == "config/settings.yaml"


def test_enabled_plugin_skills_reach_the_report_with_provenance(tmp_path: Path) -> None:
    # End-to-end through the CLI: plugins.yaml -> snapshot.skills -> report rows.
    # This is the wiring case the index unit tests cannot make, because it needs the
    # real loader (path resolution, containment, trust audit) to agree with the scan.
    tree = build_tree(
        tmp_path,
        {
            "plugins.yaml": "plugins:\n"
            "  - {name: pdf, path: config/plugins/pdf, enabled: true}\n"
            # `sleeping` rather than `off`: YAML 1.1 reads the bare word `off` as
            # the boolean False, and PluginEntry.name is a strict string — so the
            # shape that looks natural in a flow mapping is a load error.
            "  - {name: sleeping, path: config/plugins/sleeping, enabled: false}\n"
        },
    )
    write_resource(tree, "config/skills/mine/SKILL.md", skill_body("mine"))
    write_resource(
        tree, "config/plugins/pdf/skills/pdf-notes/SKILL.md", skill_body("pdf-notes")
    )
    write_resource(
        tree, "config/plugins/sleeping/skills/nope/SKILL.md", skill_body("nope")
    )
    result = _run_cli(tree, "dump")
    assert result.returncode == 0, result.stdout
    report = json.loads(result.stdout)
    assert [(s["slug"], s["origin"]) for s in report["skills"]] == [
        ("mine", "operator"),
        ("pdf-notes", "plugin:pdf"),
    ]


def test_cli_dump_refuses_unbootable_config(tmp_path: Path) -> None:
    tree = build_tree(tmp_path, {"settings.yaml": "provider: [broken\n"})
    result = _run_cli(tree, "dump")
    assert result.returncode == 1
    assert "refused" in result.stderr


def test_app_main_marker_imports_clean_and_boots_uvicorn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T1.6's sentinel contract, updated for T5.2.

    The first half is unchanged and load-bearing: `import app.__main__` must be
    side-effect-free (returncode 0, empty stdout) — that clean import is what
    flips the Makefile `config-check` target from SKIP to the real check.

    The second half changed: `python -m app` used to be a stub that refused to
    run until the entrypoint existed. Now the entrypoint exists, so the runner
    boots uvicorn against `app.main:app`. We assert that by intercepting
    `uvicorn.run` in-process (spawning a real server in a subprocess would bind
    a port and hang) rather than by running it.
    """
    marker = subprocess.run(
        [sys.executable, "-c", "import app.__main__"],
        check=False,
        cwd=SERVICE_DIR,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert marker.returncode == 0 and marker.stdout == ""

    import uvicorn

    from app.__main__ import main

    calls: list[tuple[tuple[object, ...], dict[str, object]]] = []
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: calls.append((a, k)))
    assert main() == 0
    assert calls and calls[0][0][0] == "app.main:app"


# ---------------------------------------------------------------------------
# T10.1 — agents are a snapshot field, so what this audit still reports about
# them arrives through the assembly refusal, and the rows come from the index
# ---------------------------------------------------------------------------


def test_t10_1_grammar_rules_reach_the_audit_surface(tmp_path: Path) -> None:
    """The agent-side twin of T9.1's case: only the file/tree rules can produce these,
    and each mistake is one finding (no phantom row, no second complaint).
    """
    tree = build_tree(tmp_path, {})
    write_resource(tree, "config/agents/BAD NAME.md", agent_body("BAD NAME"))
    write_resource(tree, "config/agents/helper.md", agent_body("other"))
    write_resource(tree, "config/agents/notes.txt", "stray prose\n")
    (tree / "config" / "agents" / "nested").mkdir()  # a DIRECTORY in the agents tree
    issues = errs(check(tree))
    joined = " | ".join(i.message for i in issues)
    for fragment in (
        "is not a valid agent name",
        "does not match the file name",
        "is not an agent definition",
        "single `<name>.md` file",
    ):
        assert fragment in joined, fragment
    assert len(issues) == 4
    assert all(i.source.startswith("config/agents/") for i in issues)


def test_an_empty_agent_body_and_an_oversized_one_are_errors(tmp_path: Path) -> None:
    tree = build_tree(tmp_path, {})
    write_resource(
        tree, "config/agents/hollow.md", "---\nname: hollow\ndescription: d\n---\n"
    )
    write_resource(
        tree,
        "config/agents/huge.md",
        "---\nname: huge\ndescription: d\n---\n" + "x" * (MAX_AGENT_BODY_BYTES + 1),
    )
    joined = " | ".join(i.message for i in errs(check(tree)))
    assert "agent body is empty" in joined
    assert "over the" in joined and "system prompt" in joined


def test_agent_mode_and_model_are_two_independent_rules(tmp_path: Path) -> None:
    """A nesting bug from T1.6 that the move to the boot path fixes for good.

    The old loop put the ``permission_mode`` check INSIDE the ``model`` failure, so an
    agent with a legal model and a forbidden mode reported nothing at all. The two are
    separate fields, so the second case is the one that used to disappear.
    """
    both = build_tree(tmp_path / "both", {})
    write_resource(
        both,
        "config/agents/a1.md",
        agent_body("a1", extra="model: not-allowed\npermission_mode: bypass\n"),
    )
    paths = {i.path for i in errs(check(both))}
    assert {"model", "permission_mode"} <= paths

    # A SEPARATE tree: the finding this case exists for is the one that used to vanish,
    # so it must be the only mode-shaped mistake in its own assembly.
    mode_only = build_tree(tmp_path / "mode-only", {})
    write_resource(
        mode_only,
        "config/agents/a2.md",
        agent_body("a2", extra="permission_mode: bypass\n"),
    )
    issues = errs(check(mode_only))
    (hit,) = [i for i in issues if i.path == "permission_mode"]
    assert "policy.disallow_bypass" in hit.message or "allowed_modes" in hit.message
    assert [i for i in issues if i.path == "model"] == []


def test_an_agent_naming_a_disabled_tool_is_a_check_error(tmp_path: Path) -> None:
    """The claim-shaped list is checked as a claim: the name resolves, the capability
    does not exist in this generation.
    """
    tree = build_tree(tmp_path, {"tools.yaml": "tools:\n  task: {enabled: false}\n"})
    write_resource(
        tree,
        "config/agents/nester.md",
        agent_body("nester", extra="tools: [task, read_file]\n"),
    )
    issues = errs(check(tree))
    (hit,) = [i for i in issues if i.path == "tools"]
    assert "config/tools.yaml disables" in hit.message
    assert "an agent may narrow the surface" in hit.message
    assert hit.source == "config/agents/nester.md"


def test_an_agent_tool_denied_by_a_rule_warns(tmp_path: Path) -> None:
    """Same permissions-side overlap T9.4 established for skills, same level: two
    reviewed files disagreeing is not an illegal config.
    """
    tree = build_tree(
        tmp_path,
        {"permissions.yaml": 'rules:\n  - effect: deny\n    pattern: "grep"\n'},
    )
    write_resource(
        tree, "config/agents/hunter.md", agent_body("hunter", extra="tools: [grep]\n")
    )
    issues = check(tree)
    (hit,) = [i for i in issues if i.path == "tools"]
    assert hit.level == "warning"
    assert "denied outright by the rule" in hit.message


def test_cli_check_refuses_an_agent_naming_a_tool_the_roster_disables(
    tmp_path: Path,
) -> None:
    """§9 T10.1's acceptance, on the CLI: 非法工具名/越界 model 在 config-check 报错 —
    a non-zero exit and the one ERROR line, because an operator's `make config-check`
    and the service's boot answer with the same words.
    """
    tree = build_tree(tmp_path, {})
    write_resource(
        tree,
        "config/agents/typer.md",
        agent_body("typer", extra="exclude_tools: [no_such_tool]\n"),
    )
    result = _run_cli(tree, "check")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "unknown tool reference" in result.stdout
    assert "config-check: 1 error(s)" in result.stdout


def test_cli_check_counts_agents_in_the_summary(tmp_path: Path) -> None:
    tree = build_tree(tmp_path, {})
    write_resource(tree, "config/agents/reader.md", agent_body("reader"))
    write_resource(tree, "config/agents/helper.md", agent_body("helper"))
    result = _run_cli(tree, "check")
    assert result.returncode == 0, result.stdout
    assert "2 agent(s)" in result.stdout


def test_cli_dump_reports_agent_rows_from_the_index(tmp_path: Path) -> None:
    """The rows are a projection of ``snapshot.agents`` now, so they carry what the
    operator needs and nothing the user-facing view must not: provenance, the content
    hash, the body's size, and the declared (not resolved) budget fields.
    """
    tree = build_tree(tmp_path, {})
    write_resource(
        tree,
        "config/agents/reader.md",
        agent_body(
            "reader", extra="max_turns: 4\ntimeout_s: 60\npermission_mode: plan\n"
        ),
    )
    result = _run_cli(tree, "dump", env_extra={"T6_KEY": "SUPERSECRET9999"})
    assert result.returncode == 0, result.stdout
    report = json.loads(result.stdout)
    assert [a["slug"] for a in report["agents"]] == ["reader"]
    agent = report["agents"][0]
    assert agent["origin"] == "operator"
    assert len(agent["content_sha256"]) == 64
    assert agent["body_bytes"] == len("body")
    assert agent["max_turns"] == 4 and agent["timeout_s"] == 60
    assert agent["permission_mode"] == "plan"
    assert agent["exclude_tools"] is None and agent["tools"] is None
    # the body itself stays out of the CLI: a dump that copies every prompt is a
    # second copy of config/, and the operator already has the file
    assert "test agent" in agent["description"]
    assert "SUPERSECRET9999" not in result.stdout
    assert str(tmp_path) not in result.stdout


def test_enabled_plugin_agents_reach_the_report_with_provenance(tmp_path: Path) -> None:
    tree = build_tree(
        tmp_path,
        {
            "plugins.yaml": "plugins:\n"
            "  - {name: pdf, path: config/plugins/pdf, enabled: true}\n"
            "  - {name: sleeping, path: config/plugins/sleeping, enabled: false}\n"
        },
    )
    write_resource(tree, "config/agents/mine.md", agent_body("mine"))
    write_resource(
        tree, "config/plugins/pdf/agents/pdf-reader.md", agent_body("pdf-reader")
    )
    write_resource(tree, "config/plugins/sleeping/agents/nope.md", agent_body("nope"))
    result = _run_cli(tree, "dump")
    assert result.returncode == 0, result.stdout
    report = json.loads(result.stdout)
    assert [(a["slug"], a["origin"]) for a in report["agents"]] == [
        ("mine", "operator"),
        ("pdf-reader", "plugin:pdf"),
    ]
