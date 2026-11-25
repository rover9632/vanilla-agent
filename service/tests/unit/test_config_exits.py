"""Assembly-surface exits (docs/plan.md T1.8): /capabilities & /mcp/status,
the SIGHUP reload handler, and the `report` CLI.

Verification column, item by item:

- ``dump`` output contains source sha256 — asserted on ``report`` (its
  superset) and already pinned in T1.6's dump test.
- ``/capabilities`` response body greps to nothing for launch-line words,
  env/header variable names, file paths (§7's red line — enforced as a
  regex sweep over the RAW text, not the parsed model).
- ``kill -HUP`` bumps the snapshot version; a held old reference does not
  move (real ``signal.raise_signal`` through the loop handler, not a
  mocked call).
- no admin surface: grep-style source scan for ``require_admin`` /
  ``/admin`` / HTTP ``/config`` paths — the same guard-test family as
  T0.4's hygiene tests.

Hermetic notes: the §8.7 uid probe is parked at -1 (test_config_trust.py
owns enforcement); API tests mount routers onto a standalone FastAPI app
(the session middleware wrapper lands in T3, the app assembly in T5.2).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import signal
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.capabilities import TOOL_METADATA, build_router
from app.config.reload import SighupReloader
from app.config.schema import BUILTIN_TOOL_NAMES
from app.config.snapshot import ConfigStore, ReloadReport

SERVICE_DIR = Path(__file__).resolve().parents[2]
SETTINGS = """provider:
  base_url: https://llm.example.com/v1
  api_key: not-a-real-key-at-all
  model_name: v1
"""
ROSTER_DEFAULTS: dict[str, str] = {
    "settings.yaml": SETTINGS,
    "tools.yaml": "tools:\n  write_file: {enabled: false}\n",
    "permissions.yaml": "",
    "hooks.yaml": "",
    "mcp.yaml": """connect_timeout_s: 5
servers:
  - name: fs-demo
    transport: stdio
    command: fs-server-binary
    args: ["--root", "config/plugins"]
    env:
      FS_TOKEN: bearer-ish-value
  - name: remote-demo
    transport: streamable_http
    url: https://mcp.example.com/rpc
    headers:
      Authorization: Bearer whatever
""",
    "plugins.yaml": "",
}

SKILL = """---
name: summarize-file
description: summarize a file for the reader
when_to_use: when asked for a digest
allowed_tools: [read_file]
---

body
"""
AGENT = """---
name: reader
description: read-only searcher subagent
exclude_tools: [bash]
---

body
"""


@pytest.fixture(autouse=True)
def _service_is_a_different_account(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.config.trust._current_uid", lambda: -1)


def make_tree(tmp_path: Path, **overrides: str) -> Path:
    config = tmp_path / "config"
    config.mkdir(parents=True, exist_ok=True)
    files = {**ROSTER_DEFAULTS, **overrides}
    for name, body in files.items():
        (config / name).write_text(body, encoding="utf-8")
    (config / "skills" / "summarize-file").mkdir(parents=True, exist_ok=True)
    (config / "skills" / "summarize-file" / "SKILL.md").write_text(
        SKILL, encoding="utf-8"
    )
    (config / "agents").mkdir(parents=True, exist_ok=True)
    (config / "agents" / "reader.md").write_text(AGENT, encoding="utf-8")
    return tmp_path


async def boot(tmp_path: Path) -> ConfigStore:
    return await ConfigStore.bootstrap(
        repo_root=tmp_path, config_dir=tmp_path / "config", environ={}
    )


def client_for(store: ConfigStore, tmp_path: Path) -> TestClient:
    app = FastAPI()
    app.include_router(
        build_router(store, config_dir=tmp_path / "config", repo_root=tmp_path)
    )
    return TestClient(app)


# ---------------------------------------------------------------------------
# GET /capabilities — user-side view, red-line grep over RAW text
# ---------------------------------------------------------------------------


async def test_capabilities_lists_tools_skills_agents(tmp_path: Path) -> None:
    tree = make_tree(tmp_path)
    store = await boot(tree)
    body = client_for(store, tree).get("/capabilities")
    assert body.status_code == 200
    data = body.json()
    names = [t["name"] for t in data["tools"]]
    assert "write_file" not in names  # disabled by tools.yaml
    assert {"read_file", "bash", "grep"} <= set(names)
    flags = {t["name"]: t for t in data["tools"]}
    assert flags["read_file"]["requires_approval"] is False
    assert flags["bash"]["requires_approval"] is True  # ADR-009 posture
    assert flags["read_file"]["description"]
    assert [s["slug"] for s in data["skills"]] == ["summarize-file"]
    assert data["skills"][0]["when_to_use"] == "when asked for a digest"
    assert [a["slug"] for a in data["agents"]] == ["reader"]


async def test_capabilities_response_respects_the_red_line(tmp_path: Path) -> None:
    tree = make_tree(tmp_path)
    store = await boot(tree)
    client = client_for(store, tree)
    for path in ("/capabilities", "/mcp/status"):
        raw = client.get(path).text
        # §7's exact column: grep 不到 command/env/.yaml 路径
        assert not re.search(r"\bcommand\b", raw, re.IGNORECASE), path
        assert not re.search(r"\benv\b", raw, re.IGNORECASE), path
        assert ".yaml" not in raw, path
        assert "config/" not in raw, path
    status_raw = client.get("/mcp/status").text
    for leak in (
        "fs-server-binary",
        "--root",
        "FS_TOKEN",
        "Authorization",
        "bearer-ish-value",
        "mcp.example.com",
        "Bearer",
    ):
        assert leak not in status_raw, leak


async def test_capabilities_follows_reload_generation(tmp_path: Path) -> None:
    tree = make_tree(tmp_path)
    store = await boot(tree)
    client = client_for(store, tree)
    assert "bash" in [t["name"] for t in client.get("/capabilities").json()["tools"]]
    (tree / "config" / "tools.yaml").write_text(
        "tools:\n  write_file: {enabled: false}\n  bash: {enabled: false}\n",
        encoding="utf-8",
    )
    report = await store.reload(repo_root=tree, config_dir=tree / "config", environ={})
    assert report.ok
    names = [t["name"] for t in client.get("/capabilities").json()["tools"]]
    assert "bash" not in names  # per-request read of store.current
    assert store.current.version == 2


async def test_mcp_status_reports_roster_truth_only(tmp_path: Path) -> None:
    tree = make_tree(tmp_path)
    store = await boot(tree)
    data = client_for(store, tree).get("/mcp/status").json()
    assert [s["name"] for s in data] == ["fs-demo", "remote-demo"]
    assert data[0]["transport"] == "stdio"
    assert data[0]["requires_approval"] is True
    # live state lands with T11.2; until then the placeholder is explicit
    assert all(s["state"] == "not_connected" for s in data)
    assert all(s["tool_count"] is None for s in data)


def test_tool_metadata_table_is_the_migration_anchor() -> None:
    # When T6.1 derives these rows from ToolSpec, deleting this table is
    # the reminder that BUILTIN_TOOL_NAMES coverage must carry over.
    assert set(TOOL_METADATA) == set(BUILTIN_TOOL_NAMES)


# ---------------------------------------------------------------------------
# SIGHUP handler: the only reload trigger (§7)
# ---------------------------------------------------------------------------


async def _signal_and_drain(reloader: SighupReloader) -> None:
    os.kill(os.getpid(), signal.SIGHUP)
    for _ in range(50):
        await asyncio.sleep(0)
        if reloader.pending:
            break
    assert reloader.pending or reloader.last_report is not None
    await reloader.drain()


async def test_sighup_bumps_generation_and_holders_stay_whole(tmp_path: Path) -> None:
    tree = make_tree(tmp_path)
    store = await boot(tree)
    held = store.current
    (tree / "config" / "settings.yaml").write_text(
        SETTINGS.replace("model_name: v1", "model_name: v2"), encoding="utf-8"
    )

    reloader = SighupReloader(
        store, repo_root=tree, config_dir=tree / "config", environ={}
    )
    reloader.install()
    try:
        await _signal_and_drain(reloader)
    finally:
        reloader.uninstall()

    assert store.current.version == 2
    assert store.current.settings.provider.model_name == "v2"
    assert held.version == 1  # the run that captured v1 keeps every byte
    assert held.settings.provider.model_name == "v1"
    report = reloader.last_report
    assert report is not None and report.ok


async def test_sighup_with_broken_config_keeps_serving_old(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    tree = make_tree(tmp_path)
    store = await boot(tree)
    original = store.current
    (tree / "config" / "settings.yaml").write_text(
        "provider: [broken\n", encoding="utf-8"
    )
    reloader = SighupReloader(
        store, repo_root=tree, config_dir=tree / "config", environ={}
    )
    reloader.install()
    with caplog.at_level(logging.INFO, logger="app.config.reload"):
        try:
            await _signal_and_drain(reloader)
        finally:
            reloader.uninstall()
    assert store.current is original
    report = reloader.last_report
    assert report is not None and not report.ok
    # plan §12: reload 结果打印进日志 — refusal is ERROR-level and specific
    messages = [r.getMessage() for r in caplog.records]
    assert any("REFUSED" in m and "still serving v1" in m for m in messages)


async def test_sighups_coalesce_while_one_reload_runs(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deterministic: the reload is gated on an event, so the follow-up
    signals provably arrive while one reload is in flight."""
    tree = make_tree(tmp_path)
    store = await boot(tree)
    real_reload = store.reload
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_reload(**kwargs):  # type: ignore[override]
        started.set()
        await release.wait()
        return await real_reload(**kwargs)

    monkeypatch.setattr(store, "reload", slow_reload)
    reloader = SighupReloader(
        store, repo_root=tree, config_dir=tree / "config", environ={}
    )
    reloader.install()
    try:
        os.kill(os.getpid(), signal.SIGHUP)
        await asyncio.wait_for(started.wait(), timeout=5)
        os.kill(os.getpid(), signal.SIGHUP)
        os.kill(os.getpid(), signal.SIGHUP)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        release.set()
        await reloader.drain()
    finally:
        reloader.uninstall()
    assert store.current.version == 2  # three signals, one generation
    skipped = [r for r in caplog.records if "already in flight" in r.getMessage()]
    assert len(skipped) == 2


async def test_install_uninstall_roundtrip(tmp_path: Path) -> None:
    """Roundtrip against whatever disposition the runner started with —
    and NOTE: after uninstall we never re-deliver SIGHUP; SIG_DFL for
    SIGHUP terminates the process (job-control default), so this test
    asserts the handler table, not live signal behaviour."""
    before = signal.getsignal(signal.SIGHUP)
    tree = make_tree(tmp_path)
    store = await boot(tree)
    reloader = SighupReloader(
        store, repo_root=tree, config_dir=tree / "config", environ={}
    )
    reloader.install()
    assert signal.getsignal(signal.SIGHUP) is not before
    assert reloader._installed_loop is not None
    reloader.uninstall()
    assert signal.getsignal(signal.SIGHUP) is before
    assert reloader._installed_loop is None
    reloader.uninstall()  # idempotent


# ---------------------------------------------------------------------------
# `report` CLI: full diagnostic for review/drift diffing
# ---------------------------------------------------------------------------


def _run_cli(tree: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "app.config", *args, "--repo-root", str(tree)],
        check=False,
        cwd=SERVICE_DIR,
        env={"PATH": os.environ["PATH"], "REPO_ROOT": str(tree)},
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_report_cli_clean_tree(tmp_path: Path) -> None:
    tree = make_tree(tmp_path)
    result = _run_cli(tree, "report")
    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["config_check"]["errors"] == 0
    # §T1.8 column: output contains source sha256 — via the snapshot block
    sources = payload["snapshot"]["sources"]
    assert {s["file"] for s in sources} >= {"config/settings.yaml", "config/mcp.yaml"}
    assert all(len(s["sha256"]) == 64 for s in sources)
    # secrets masked there too (report is operator-side but logs/tickets
    # are leak-prone): never the literal config value
    assert "not-a-real-key-at-all" not in result.stdout


def test_report_cli_flags_reference_error(tmp_path: Path) -> None:
    tree = make_tree(tmp_path)
    (tree / "config" / "skills" / "summarize-file" / "SKILL.md").write_text(
        SKILL.replace("allowed_tools: [read_file]", "allowed_tools: [no_such_tool]"),
        encoding="utf-8",
    )
    result = _run_cli(tree, "report")
    assert result.returncode == 1
    payload = json.loads(result.stdout)
    assert payload["config_check"]["errors"] >= 1
    assert any(
        "no_such_tool" in i["message"] for i in payload["config_check"]["issues"]
    )


# ---------------------------------------------------------------------------
# Guard: no admin surface anywhere (§7/D3) — grep-style, like T0.4's
# hygiene tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "needle",
    [
        "require_admin",
        "/admin",
        "admin_role",
        '"/config/report"',
        '"/plugins"',
    ],
)
def test_no_admin_or_http_config_surface_exists(needle: str) -> None:
    offenders = []
    for path in sorted((SERVICE_DIR / "app").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if needle in text:
            offenders.append(
                str(path.relative_to(SERVICE_DIR)) + f" contains {needle!r}"
            )
    assert offenders == []


# ---------------------------------------------------------------------------
# T2.6 — the reload audit sink seam (production closure lands with T5.2)
# ---------------------------------------------------------------------------


async def test_reload_audit_sink_receives_report(tmp_path: Path) -> None:
    tree = make_tree(tmp_path)
    store = await boot(tree)
    seen: list[ReloadReport] = []

    async def sink(report: ReloadReport) -> None:
        seen.append(report)

    reloader = SighupReloader(
        store, repo_root=tree, config_dir=tree / "config", environ={}, audit=sink
    )
    reloader.install()
    try:
        await _signal_and_drain(reloader)
    finally:
        reloader.uninstall()
    assert len(seen) == 1 and seen[0].ok
    assert seen[0] is reloader.last_report
    assert store.current.version == 2


async def test_audit_sink_failure_never_flips_reload_outcome(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    tree = make_tree(tmp_path)
    store = await boot(tree)

    async def bad_sink(report: ReloadReport) -> None:
        raise RuntimeError("audit trail is broken")

    reloader = SighupReloader(
        store, repo_root=tree, config_dir=tree / "config", environ={}, audit=bad_sink
    )
    reloader.install()
    with caplog.at_level(logging.ERROR, logger="app.config.reload"):
        try:
            await _signal_and_drain(reloader)
        finally:
            reloader.uninstall()
    # The reload itself succeeded; the broken trail is logged loudly,
    # never swallowed, never folded into the config outcome.
    assert store.current.version == 2
    assert reloader.last_report is not None and reloader.last_report.ok
    assert any("audit sink failed" in r.getMessage() for r in caplog.records)
