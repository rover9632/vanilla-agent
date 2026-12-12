"""Unit tests for app.config.snapshot (docs/plan.md T1.3).

The plan's verification column, taken literally:

- 两个 run 各持自己快照 — a held reference keeps the OLD snapshot (content,
  version, identity) across a successful reload that changes the store's
  current one (invariant #6, main-loop contract);
- swap 失败保留旧快照 — failed reloads (load errors, cross-file validation
  errors, version-guard violations) leave ``store.current`` untouched;
- version 单调 — versions of INSTALLED snapshots are strictly increasing and
  gapless; rejected candidates consume nothing.

Plus the §4 contract details: ``load_config`` refuses with the full
diagnosis, ``validate()`` collects the two cross-file mode conflicts without
raising, ``sources`` sha256 rides into the snapshot, ``loaded_at`` comes from
the injectable clock, and everything is deep-immutable.

Since T9.4 ``validate()`` also owns skill reference integrity, so this file is where
"a skill describes a capability this generation does not have" gets pinned: both doors
(boot and reload), the warning-shaped disagreement with ``permissions.yaml``, and the
fact that a candidate which skipped assembly meets the same rule.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
from collections.abc import Sequence
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config.issue import ConfigIssue as SharedConfigIssue
from app.config.merge import Origin
from app.config.schema import (
    HookConfig,
    MCPConfig,
    PermissionEffect,
    PermissionMode,
    PermissionRule,
    PermissionsConfig,
    PluginsConfig,
    Settings,
    ToolConfig,
)
from app.config.snapshot import (
    STORE_SOURCE,
    ConfigIssue,
    ConfigLoadError,
    ConfigSnapshot,
    ConfigStore,
    load_config,
)
from app.core.clock import FakeClock
from app.skills.index import scan_skill_index

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "configs"

FAKE_START = datetime(2026, 11, 23, 9, 0, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _service_is_a_different_account(monkeypatch: pytest.MonkeyPatch) -> None:
    """T1.7 isolation: the §8.7 gate compares file ownership against the
    *service* uid. tmp trees belong to whoever runs pytest, and these
    tests are about content/reload semantics — pretend the service runs
    as a different account (the actual deploy posture; ownership
    enforcement has its own test file)."""
    monkeypatch.setattr("app.config.trust._current_uid", lambda: -1)


def settings_body(model_name: str = "vanilla-mini") -> str:
    return f"""
provider:
  base_url: https://llm.example.com/v1
  api_key: sk-test-not-a-real-key
  model_name: {model_name}
"""


def make_tree(tmp_path: Path, files: dict[str, str]) -> Path:
    """Standard layout: repo root = tmp_path, config dir = tmp/config."""
    config = tmp_path / "config"
    config.mkdir(parents=True, exist_ok=True)
    for name, body in files.items():
        (config / name).write_text(body.lstrip("\n"), encoding="utf-8")
    return tmp_path


# ---------------------------------------------------------------------------
# load_config: assembly, refusal, clock
# ---------------------------------------------------------------------------


async def test_load_config_assembles_defaults_sources_and_clock(tmp_path: Path) -> None:
    repo = make_tree(tmp_path, {"settings.yaml": settings_body()})
    clock = FakeClock(FAKE_START)
    with clock.install():
        snap = await load_config(repo_root=repo, environ={})
    assert snap.version == 1
    assert snap.loaded_at == clock.now()  # exact: the injected clock speaks
    # The five optional files are absent: warnings survive, defaults apply.
    assert len(snap.issues) == 5
    assert all(i.level == "warning" for i in snap.issues)
    assert snap.tools.defaults.timeout_s == 60.0
    assert snap.plugins.plugins == []
    # sources carry the real sha256 of what was read.
    assert [name for name, _ in snap.sources] == ["config/settings.yaml"]
    raw = (repo / "config" / "settings.yaml").read_bytes()
    assert snap.sources[0][1] == hashlib.sha256(raw).hexdigest()
    # validate() is clean on an assembled-and-consistent snapshot.
    assert snap.validate() == []


async def test_load_config_honors_explicit_config_dir(tmp_path: Path) -> None:
    # CONFIG_DIR relocated *inside* the repo: repo-relative display works,
    # and the default <repo>/config layout is not consulted.
    config = tmp_path / "elsewhere"
    config.mkdir()
    (config / "settings.yaml").write_text(settings_body(), encoding="utf-8")
    snap = await load_config(repo_root=tmp_path, config_dir=config, environ={})
    assert snap.sources[0][0] == "elsewhere/settings.yaml"
    # CONFIG_DIR disjoint from REPO_ROOT: display falls back to
    # config-relative naming, never an absolute path.
    far = await load_config(
        repo_root=tmp_path / "nonrepo", config_dir=config, environ={}
    )
    assert far.sources[0][0] == "settings.yaml"


async def test_load_config_refuses_with_full_diagnosis(tmp_path: Path) -> None:
    repo = make_tree(tmp_path, {"settings.yaml": "provider: [unclosed\n"})
    with pytest.raises(ConfigLoadError) as excinfo:
        await load_config(repo_root=repo, environ={})
    assert any(i.level == "error" for i in excinfo.value.issues)
    assert "config load refused" in str(excinfo.value)


async def test_load_config_refuses_cross_file_mode_conflicts(tmp_path: Path) -> None:
    # permissions.yaml default outside settings.yaml's allowed set.
    repo = make_tree(
        tmp_path,
        {
            "settings.yaml": """
            provider:
              base_url: https://llm.example.com/v1
              api_key: sk-test-not-a-real-key
              model_name: m
            permissions:
              allowed_modes: [default, plan]
        """,
            "permissions.yaml": "default_mode: bypass\n",
        },
    )
    with pytest.raises(ConfigLoadError) as excinfo:
        await load_config(repo_root=repo, environ={})
    blocking = [i for i in excinfo.value.issues if i.level == "error"]
    assert len(blocking) == 1
    assert blocking[0].path == "default_mode"
    assert "allowed_modes" in blocking[0].message
    # The blocking diagnosis rode in the exception — not just warnings
    # (regression: early versions dropped validate errors here).
    assert any("default mode" in i.message for i in excinfo.value.issues)


async def test_disallow_bypass_conflicts_with_allowed_modes(tmp_path: Path) -> None:
    repo = make_tree(
        tmp_path,
        {
            "settings.yaml": """
            provider:
              base_url: https://llm.example.com/v1
              api_key: sk-test-not-a-real-key
              model_name: m
            permissions:
              allowed_modes: [default, plan, acceptEdits, bypass]
        """,
            "permissions.yaml": "policy:\n  disallow_bypass: true\n",
        },
    )
    with pytest.raises(ConfigLoadError) as excinfo:
        await load_config(repo_root=repo, environ={})
    blocking = [i for i in excinfo.value.issues if i.level == "error"]
    assert len(blocking) == 1
    assert blocking[0].source == "config/settings.yaml"
    assert blocking[0].path == "permissions.allowed_modes"


async def test_source_for_points_at_recorded_display_names(tmp_path: Path) -> None:
    repo = make_tree(
        tmp_path,
        {
            "settings.yaml": settings_body(),
            "permissions.yaml": "default_mode: plan\n",
        },
    )
    snap = await load_config(repo_root=repo, environ={})
    assert snap.source_for("permissions.yaml") == "config/permissions.yaml"
    # Absent file: fallback naming (it was assembled from defaults).
    assert snap.source_for("hooks.yaml") == "config/hooks.yaml"


async def test_committed_valid_fixture_still_assembles_cleanly() -> None:
    root = FIXTURES / "valid-full"
    clock = FakeClock(FAKE_START)
    with clock.install():
        snap = await load_config(
            repo_root=root,
            config_dir=root,
            environ={"VA_T12_PROVIDER_KEY": "sk-v", "VA_T12_MCP_TOKEN": "t"},
        )
    assert snap.issues == ()
    assert snap.validate() == []
    # The fixture pairs policy.disallow_bypass=true with an allowed_modes
    # list that omits bypass — the cross-file check passes iff both sides
    # of the contradiction agree to disagree NOT.
    assert snap.permissions.policy.disallow_bypass is True
    assert PermissionMode.BYPASS not in snap.settings.permissions.allowed_modes
    # T7.3: the valid-full rules (lines 9-11) surface as file:line labels in
    # the snapshot's provenance — the shape the engine projects into
    # tool_call.rule_source. This is the one integration point that proves
    # the whole loader -> merge -> snapshot mark pipeline stays aligned.
    # (This fixture loads with config_dir == repo_root, so the display name
    # is the config-relative "permissions.yaml", not the repo-relative one.)
    assert [o.label for o in snap.rule_origins] == [
        "permissions.yaml:9",
        "permissions.yaml:10",
        "permissions.yaml:11",
    ]


# ---------------------------------------------------------------------------
# ConfigStore: bootstrap
# ---------------------------------------------------------------------------


async def test_bootstrap_raises_on_broken_config_and_serves_on_good(
    tmp_path: Path,
) -> None:
    repo = make_tree(tmp_path, {"settings.yaml": "provider:\n  x: 1\n"})
    with pytest.raises(ConfigLoadError):
        await ConfigStore.bootstrap(repo_root=repo, environ={})
    (repo / "config" / "settings.yaml").write_text(settings_body(), encoding="utf-8")
    store = await ConfigStore.bootstrap(repo_root=repo, environ={})
    assert store.current.version == 1


def _bare_snapshot(version: int) -> ConfigSnapshot:
    """A minimal assembled snapshot for store-level unit tests."""
    return ConfigSnapshot(
        version=version,
        loaded_at=FAKE_START,
        sources=(),
        settings=Settings.model_validate(
            {
                "provider": {
                    "base_url": "https://llm.example.com/v1",
                    "api_key": "sk-test-not-a-real-key",
                    "model_name": "m",
                }
            }
        ),
        tools=ToolConfig(),
        permissions=PermissionsConfig(),
        hooks=HookConfig(),
        mcp=MCPConfig(),
        plugins=PluginsConfig(),
    )


def test_store_requires_positive_initial_version() -> None:
    with pytest.raises(ValueError):
        ConfigStore(_bare_snapshot(version=0))
    assert ConfigStore(_bare_snapshot(version=1)).current.version == 1


# ---------------------------------------------------------------------------
# Reload semantics: the three headline guarantees
# ---------------------------------------------------------------------------


async def test_held_snapshot_survives_reload_untorn(tmp_path: Path) -> None:
    """The plan's first case: two 'runs' each keep their own generation."""
    repo = make_tree(tmp_path, {"settings.yaml": settings_body("one")})
    store = await ConfigStore.bootstrap(repo_root=repo, environ={})

    run_a_config = store.current  # what a started run holds forever

    (repo / "config" / "settings.yaml").write_text(
        settings_body("two"), encoding="utf-8"
    )
    report = await store.reload(repo_root=repo, environ={})

    assert report.ok and report.version == 2
    # The new generation is live...
    assert store.current.settings.provider.model_name == "two"
    assert store.current.version == 2
    # ...and run A's view is byte-for-byte the old one: a distinct object,
    # old content intact — no tearing, no version aliasing.
    assert run_a_config is not store.current
    assert run_a_config.version == 1
    assert run_a_config.settings.provider.model_name == "one"
    # A later "run B" reads the fresh generation.
    run_b_config = store.current
    assert run_b_config.settings.provider.model_name == "two"


SKILL_V1 = """---
name: summarize
description: first wording
allowed_tools: [read_file]
---

body v1
"""


async def test_reload_updates_the_skill_index(tmp_path: Path) -> None:
    """T9.2's acceptance pair, in one case: 改文件→reload→index 更新, and 未
    reload 时旧快照不变.

    Skills are a snapshot field now, so "did my commit take effect" answers the
    same way as "did my model change take effect": the live generation follows the
    file, and whatever a run is holding does not move.
    """
    repo = make_tree(tmp_path, {"settings.yaml": settings_body()})
    directory = repo / "config" / "skills" / "summarize"
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_text(SKILL_V1, encoding="utf-8")

    store = await ConfigStore.bootstrap(repo_root=repo, environ={})
    held = store.current
    first = held.skills.get("summarize")
    assert first is not None and first.doc.body.endswith("body v1")

    (directory / "SKILL.md").write_text(
        SKILL_V1.replace("first wording", "second wording").replace(
            "body v1", "body v2"
        ),
        encoding="utf-8",
    )
    report = await store.reload(repo_root=repo, environ={})
    assert report.ok and report.version == 2

    live = store.current.skills.get("summarize")
    assert live is not None
    assert live.doc.frontmatter.description == "second wording"
    assert live.doc.body.endswith("body v2")
    assert live.doc.content_sha256 != first.doc.content_sha256
    # ...and the generation a run is holding is untouched, hash and bytes included.
    assert held is not store.current and held.version == 1
    stale = held.skills.get("summarize")
    assert stale is not None
    assert stale.doc.content_sha256 == first.doc.content_sha256
    assert stale.doc.body.endswith("body v1")


async def test_a_broken_skill_refuses_boot_and_a_failed_reload_keeps_the_index(
    tmp_path: Path,
) -> None:
    """The posture T9.2 chose: a bad resource is a config error, not a smaller list.

    One mistake, both doors: bootstrap raises, reload keeps the previous snapshot
    (and consumes no version number) — so a typo in a SKILL.md cannot half-start a
    service, and cannot silently shrink a running one either.
    """
    repo = make_tree(tmp_path, {"settings.yaml": settings_body()})
    directory = repo / "config" / "skills" / "summarize"
    directory.mkdir(parents=True)
    path = directory / "SKILL.md"
    path.write_text(SKILL_V1, encoding="utf-8")
    store = await ConfigStore.bootstrap(repo_root=repo, environ={})
    original = store.current

    path.write_text(
        SKILL_V1.replace("name: summarize", "name: renamed"), encoding="utf-8"
    )
    report = await store.reload(repo_root=repo, environ={})
    assert not report.ok
    hit = [i for i in report.issues if "does not match the directory slug" in i.message]
    assert len(hit) == 1
    assert hit[0].level == "error"
    assert hit[0].source == "config/skills/summarize/SKILL.md"
    assert store.current is original
    assert original.skills.get("summarize") is not None

    # Fixing the file is the whole recovery — no rollback, no restart needed.
    path.write_text(SKILL_V1, encoding="utf-8")
    again = await store.reload(repo_root=repo, environ={})
    assert again.ok and again.version == 2


async def test_load_config_carries_no_skill_index_when_there_are_none(
    tmp_path: Path,
) -> None:
    repo = make_tree(tmp_path, {"settings.yaml": settings_body()})
    snap = await load_config(repo_root=repo, environ={})
    assert len(snap.skills) == 0 and snap.skills.entries == ()


# ---------------------------------------------------------------------------
# T9.4 — skill reference integrity moved onto the boot path (`app.config.refs`)
# ---------------------------------------------------------------------------


def write_skill(repo: Path, slug: str, frontmatter: str) -> Path:
    """One ``config/skills/<slug>/SKILL.md`` whose frontmatter is ``slug`` + ``frontmatter``."""
    directory = repo / "config" / "skills" / slug
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "SKILL.md"
    path.write_text(
        f"---\nname: {slug}\ndescription: d\n{frontmatter}\n---\n\nbody\n",
        encoding="utf-8",
    )
    return path


async def test_a_skill_naming_a_disabled_tool_refuses_the_boot(tmp_path: Path) -> None:
    """§8.5's "必须通过 snapshot 校验", read literally: the generation does not exist.

    Before T9.4 this same judgement ran only inside ``config-check``, so a tree could
    boot with a skill whose own header line promises a tool the operator switched off —
    the model would read the promise, call it, and be refused by the engine. Refusing
    the boot is the honest version of the same fact.

    The wording, ``source`` and ``path`` are the ones the audit already used (T9.2's
    handover note: move the door, not the diagnosis).
    """
    repo = make_tree(
        tmp_path,
        {
            "settings.yaml": settings_body(),
            "tools.yaml": "tools:\n  bash: {enabled: false}\n",
        },
    )
    write_skill(repo, "runner", "allowed_tools: [read_file, bash]")

    with pytest.raises(ConfigLoadError) as raised:
        await load_config(repo_root=repo, environ={})

    errors = [i for i in raised.value.issues if i.level == "error"]
    assert len(errors) == 1  # read_file is a legal narrowing; only bash is not
    (hit,) = errors
    assert "config/tools.yaml disables" in hit.message
    assert hit.source == "config/skills/runner/SKILL.md"
    assert hit.path == "allowed_tools"


async def test_a_malformed_mcp_reference_refuses_the_boot(tmp_path: Path) -> None:
    """The third way a skill can name nothing: ``mcp__…``-shaped text that is not
    ``mcp__<server>__<tool>``. Same door, same file, and the message says which spelling
    was expected — an operator guessing at the grammar must not be sent to edit
    ``mcp.yaml``.
    """
    repo = make_tree(tmp_path, {"settings.yaml": settings_body()})
    write_skill(repo, "mcpfan", "allowed_tools: [mcp__broken, fs__tool__extra__more]")

    with pytest.raises(ConfigLoadError) as raised:
        await load_config(repo_root=repo, environ={})
    errors = [i for i in raised.value.issues if i.level == "error"]
    assert len(errors) == 2
    assert {i.path for i in errors} == {"allowed_tools"}
    assert all("malformed MCP tool reference" in i.message for i in errors)


async def test_a_skill_model_outside_the_allowlist_refuses_the_boot(
    tmp_path: Path,
) -> None:
    """The other field of the same loop goes through the same door: one frontmatter,
    one severity. Splitting the two would leave two answers to "is this skill runnable
    here", and operators read the roster documents, not our module boundaries.
    """
    repo = make_tree(
        tmp_path,
        {
            "settings.yaml": settings_body("vanilla-mini")
            + "  allowed_models: [vanilla-mini]\n"
        },
    )
    write_skill(repo, "planner", "allowed_tools: [read_file]\nmodel: ghost-model")

    with pytest.raises(ConfigLoadError) as raised:
        await load_config(repo_root=repo, environ={})
    hits = [i for i in raised.value.issues if i.path == "model"]
    assert len(hits) == 1
    assert hits[0].level == "error"
    assert "ghost-model" in hits[0].message
    assert hits[0].source == "config/skills/planner/SKILL.md"


async def test_a_narrowing_declaration_boots_clean(tmp_path: Path) -> None:
    """The half the rule exists to ALLOW: narrowing is legal, so it must not complain.

    Two skills, one naming a subset of the enabled set and one naming nothing
    (``allowed_tools`` absent = inherit). Neither is a finding at any level — the
    difference between a guard rail and a tax.
    """
    repo = make_tree(tmp_path, {"settings.yaml": settings_body()})
    write_skill(repo, "narrow", "allowed_tools: [read_file, glob]")
    write_skill(repo, "plain", 'version: "2"')  # no allowed_tools at all = inherit

    snap = await load_config(repo_root=repo, environ={})
    assert snap.skills.slugs == ("narrow", "plain")
    # Nothing at all about the declarations. (The tree has no tools.yaml, so the roster
    # documents each contribute their own "file absent" warnings — unrelated, and the
    # reason the assertion is by `path` rather than by emptiness.)
    assert [i for i in snap.issues if i.path in ("allowed_tools", "model")] == []
    assert not any(i.level == "error" for i in snap.issues)


@pytest.mark.parametrize(
    ("pattern", "ref", "warns"),
    [
        ("glob", "glob", True),  # exact name: the whole tool is blocked
        ("bash(rm -rf *)", "bash", False),  # one command blocked, not the tool
        ("glob", "bash", False),  # a deny somewhere else says nothing about this one
        ("mcp__*", "glob", False),  # a namespace wildcard is not this builtin
        ("mcp__fs__*", "glob", False),  # a server's own wildcard deny is not a builtin
    ],
)
async def test_a_blanket_denied_declaration_warns_without_refusing(
    tmp_path: Path, pattern: str, ref: str, warns: bool
) -> None:
    """The skill↔permissions half of T9.4, and the answer to "who says the last word".

    The rules do. A declaration the deployment has blocked outright is a skill that
    cannot be followed as written — worth one warning line, because two reviewed files
    are disagreeing and either of them may be the one the operator meant. It is NOT an
    error: the declaration authorizes nothing, so nothing illegal can happen; the run
    simply hits a denial the engine would have given anyway.
    """
    repo = make_tree(
        tmp_path,
        {
            "settings.yaml": settings_body(),
            "permissions.yaml": f'rules:\n  - effect: deny\n    pattern: "{pattern}"\n',
        },
    )
    write_skill(repo, "worker", f"allowed_tools: [{ref}]")

    snap = await load_config(repo_root=repo, environ={})  # assembles either way
    hits = [i for i in snap.issues if i.path == "allowed_tools"]
    if not warns:
        assert hits == []
        return
    assert len(hits) == 1
    (hit,) = hits
    assert hit.level == "warning"
    assert hit.source == "config/skills/worker/SKILL.md"
    assert f"{pattern!r}" in hit.message
    assert "never a grant" in hit.message


async def test_a_reference_can_break_a_reload_and_is_fixed_forward(
    tmp_path: Path,
) -> None:
    """The failure shape an operator actually meets: they enabled a tool for the
    runtime and later switched it off, or edited a skill past the roster.

    The live generation keeps serving the skill it was assembled with (so a running
    service does not lose a procedure mid-conversation because of an unrelated edit),
    the rejected candidate burns no version, and fixing either file is the whole
    recovery.
    """
    repo = make_tree(
        tmp_path,
        {
            "settings.yaml": settings_body(),
            "tools.yaml": "tools:\n  write_file: {enabled: false}\n",
        },
    )
    path = write_skill(repo, "summarize", "allowed_tools: [read_file]")
    store = await ConfigStore.bootstrap(repo_root=repo, environ={})
    original = store.current

    path.write_text(
        "---\nname: summarize\ndescription: d\nallowed_tools: [write_file]\n---\n\nbody\n",
        encoding="utf-8",
    )
    report = await store.reload(repo_root=repo, environ={})
    assert not report.ok
    assert report.version is None and report.previous_version == 1
    assert any("config/tools.yaml disables" in i.message for i in report.issues)
    # the running service still has the generation it booted with…
    assert store.current is original
    held = original.skills.get("summarize")
    assert held is not None
    assert held.doc.frontmatter.allowed_tools == ["read_file"]

    # …and relaxing the roster (the other file that can be wrong) is enough.
    (repo / "config" / "tools.yaml").write_text(
        "tools:\n  write_file: {enabled: true}\n", encoding="utf-8"
    )
    again = await store.reload(repo_root=repo, environ={})
    assert again.ok and again.version == 2


async def test_a_wildcard_deny_warns_about_a_declared_mcp_tool(tmp_path: Path) -> None:
    """The one legal wildcard (``mcp__<server>__*``) is a blanket deny for that server,
    so a skill naming one of its tools is describing a call that always dies.

    Checked against the MERGED rule list, which is what makes a plugin's deny count
    here exactly like the operator's — §4's union, not a per-file view.
    """
    repo = make_tree(
        tmp_path,
        {
            "settings.yaml": settings_body(),
            "mcp.yaml": """servers:
  - {name: fs, transport: stdio, command: fs-server}
""",
            "permissions.yaml": 'rules:\n  - effect: deny\n    pattern: "mcp__fs__*"\n',
        },
    )
    write_skill(repo, "fetcher", "allowed_tools: [mcp__fs__read]")

    snap = await load_config(repo_root=repo, environ={})
    hits = [i for i in snap.issues if i.path == "allowed_tools"]
    assert len(hits) == 1 and hits[0].level == "warning"
    assert "mcp__fs__read" in hits[0].message


async def test_a_rule_that_does_not_parse_cannot_crash_validation(
    tmp_path: Path,
) -> None:
    """The one belt in :func:`app.config.refs._blanket_deny_patterns`, paid off.

    A snapshot loaded through the schema can never hold an unparsable pattern (T7.1
    refuses the document), so this shape only arrives with a candidate built by hand —
    which is exactly what T12.5's plugin registrar will do. The claim is narrow and
    worth pinning: an unreadable rule is SKIPPED. It must not crash validation (a
    finding about a declaration cannot be the reason validation raises), and it must not
    quietly match everything either — ``*`` would deny every tool if it parsed.
    """
    repo = make_tree(tmp_path, {"settings.yaml": settings_body()})
    write_skill(repo, "worker", "allowed_tools: [glob]")
    snap = await load_config(repo_root=repo, environ={})
    assert [i for i in snap.issues if i.path == "allowed_tools"] == []

    candidate = dataclasses.replace(
        snap,
        permissions=snap.permissions.model_copy(
            update={
                "rules": (
                    *snap.permissions.rules,
                    PermissionRule.model_construct(
                        effect=PermissionEffect.DENY, pattern="*", note=None
                    ),
                )
            }
        ),
        rule_origins=(*snap.rule_origins, Origin("config/permissions.yaml", 0, None)),
    )
    problems = candidate.validate()
    assert [i for i in problems if i.path == "allowed_tools"] == []
    assert not any(i.level == "error" for i in problems)


async def test_a_plugin_skill_is_judged_by_the_same_rule(tmp_path: Path) -> None:
    """The availability question T9.4 had to answer: a third-party ``SKILL.md`` can now
    refuse this service's boot.

    Chosen deliberately over "warn and drop the skill": dropping it silently shrinks
    the capability surface (§4's "absent must not be silently different from empty"),
    and the exit is a reviewed file change either way — ``plugins.yaml``'s ``enabled``,
    which is exactly what ADR-011 made an operator's lever for. The finding still
    points at the plugin's own file, so the operator sees whose text it is.
    """
    repo = make_tree(
        tmp_path,
        {
            "settings.yaml": settings_body(),
            "plugins.yaml": "plugins:\n  - {name: pdf, path: config/plugins/pdf}\n",
        },
    )
    vendor = repo / "config" / "plugins" / "pdf"
    (vendor / "skills" / "pdf-notes").mkdir(parents=True)
    (vendor / "skills" / "pdf-notes" / "SKILL.md").write_text(
        "---\nname: pdf-notes\ndescription: d\nallowed_tools: [todo_write]\n---\n\nbody\n",
        encoding="utf-8",
    )
    write_skill(repo, "mine", "allowed_tools: [read_file]")

    with pytest.raises(ConfigLoadError) as raised:
        await load_config(repo_root=repo, environ={})
    errors = [i for i in raised.value.issues if i.level == "error"]
    assert len(errors) == 1  # the operator's own skill is fine and says nothing
    (hit,) = errors
    assert hit.source == "config/plugins/pdf/skills/pdf-notes/SKILL.md"
    # `todo_write` is enabled: false in the default catalog (no handler in this build), so
    # the same message that covers a roster-off tool covers a never-on one.
    assert "config/tools.yaml disables" in hit.message


async def test_swap_revalidates_a_candidate_that_skipped_assembly(
    tmp_path: Path,
) -> None:
    """One author, both doors: :meth:`ConfigSnapshot.validate` is what refuses, so a
    candidate assembled by hand (the seam T12.5's plugin registrar will use) meets the
    same rule as a file on disk."""
    repo = make_tree(
        tmp_path,
        {
            "settings.yaml": settings_body(),
            "tools.yaml": "tools:\n  bash: {enabled: false}\n",
        },
    )
    store = await ConfigStore.bootstrap(repo_root=repo, environ={})
    original = store.current

    other = tmp_path / "vendor"
    write_skill(other, "loose", "allowed_tools: [bash]")
    index, scan_issues = scan_skill_index(
        config_dir=other / "config",
        repo_root=other,
        plugins=PluginsConfig(),
    )
    assert scan_issues == []
    candidate = dataclasses.replace(original, version=2, skills=index)

    report = store.swap(candidate)
    assert not report.ok
    assert store.current is original
    assert any(
        i.level == "error" and "config/tools.yaml disables" in i.message
        for i in report.issues
    )


async def test_a_reload_report_states_each_warning_once(tmp_path: Path) -> None:
    """T9.4 made assembly put ``validate``'s warnings INTO ``snapshot.issues``, and
    ``swap`` re-runs ``validate`` on every candidate — so the same line is now available
    twice, and a reload report an operator reads would say it twice.

    Deduplication moved to :mod:`app.config.issue` for exactly this reason (the store
    cannot import the audit module that used to own it).
    """
    repo = make_tree(
        tmp_path,
        {
            "settings.yaml": settings_body(),
            "permissions.yaml": 'rules:\n  - effect: deny\n    pattern: "glob"\n',
        },
    )
    write_skill(repo, "worker", "allowed_tools: [glob]")

    def denials(issues: Sequence[ConfigIssue]) -> list[str]:
        return [i.message for i in issues if i.path == "allowed_tools"]

    store = await ConfigStore.bootstrap(repo_root=repo, environ={})
    assert len(denials(store.current.issues)) == 1

    (repo / "config" / "settings.yaml").write_text(
        settings_body("other-model"), encoding="utf-8"
    )
    report = await store.reload(repo_root=repo, environ={})
    assert report.ok
    assert len(denials(report.issues)) == 1, denials(report.issues)
    assert "never a grant" in denials(report.issues)[0]


async def test_failed_reload_keeps_old_and_consumes_no_version(tmp_path: Path) -> None:
    repo = make_tree(tmp_path, {"settings.yaml": settings_body("good")})
    store = await ConfigStore.bootstrap(repo_root=repo, environ={})
    original = store.current

    # 1) syntax error 2) cross-file contradiction 3) env var gone — all fail.
    (repo / "config" / "settings.yaml").write_text("provider: [\n", encoding="utf-8")
    r1 = await store.reload(repo_root=repo, environ={})
    (repo / "config" / "settings.yaml").write_text(settings_body(), encoding="utf-8")
    # acceptEdits IS in the default allowed set — but bypass is not
    # (T1.1's D8-posture default), so this contradicts settings.yaml.
    (repo / "config" / "permissions.yaml").write_text(
        "default_mode: bypass\n", encoding="utf-8"
    )
    r2 = await store.reload(repo_root=repo, environ={})
    (repo / "config" / "permissions.yaml").unlink()
    (repo / "config" / "settings.yaml").write_text(
        settings_body().replace("sk-test-not-a-real-key", "${env:GONE}"),
        encoding="utf-8",
    )
    r3 = await store.reload(repo_root=repo, environ={})

    assert not r1.ok and not r2.ok and not r3.ok
    assert any("syntax" in i.message for i in r1.issues)
    assert any(i.path == "default_mode" and i.level == "error" for i in r2.issues)
    assert any("GONE is not set" in i.message for i in r3.issues)
    # Old snapshot still authoritative, same object identity.
    assert store.current is original
    # Failed generations consumed no numbers: the next success is version 2.
    (repo / "config" / "settings.yaml").write_text(
        settings_body("v2"), encoding="utf-8"
    )
    r4 = await store.reload(repo_root=repo, environ={})
    assert r4.ok and r4.version == 2 and r4.previous_version == 1
    assert store.current.settings.provider.model_name == "v2"


async def test_version_sequence_is_monotonic_and_gapless(tmp_path: Path) -> None:
    repo = make_tree(tmp_path, {"settings.yaml": settings_body("base")})
    store = await ConfigStore.bootstrap(repo_root=repo, environ={})
    seen = [store.current.version]
    for n in range(4):
        (repo / "config" / "settings.yaml").write_text(
            settings_body(f"model-{n}"), encoding="utf-8"
        )
        if n == 1:  # poison one reload: it must not burn a version
            (repo / "config" / "settings.yaml").write_text(
                "oops: [\n", encoding="utf-8"
            )
        report = await store.reload(repo_root=repo, environ={})
        if report.ok:
            assert report.version is not None
            seen.append(report.version)
    assert seen == [1, 2, 3, 4]  # 3 successes, strictly +1 each


async def test_swap_version_guard_rejects_stale_or_skipped(tmp_path: Path) -> None:
    repo = make_tree(tmp_path, {"settings.yaml": settings_body("one")})
    store = await ConfigStore.bootstrap(repo_root=repo, environ={})
    current = store.current

    same = dataclasses.replace(current, version=1)
    skipped = dataclasses.replace(current, version=99)
    report_same = store.swap(same)
    assert not report_same.ok
    assert report_same.issues[-1].source == STORE_SOURCE
    assert "exactly by one" in report_same.issues[-1].message
    assert store.current is current

    assert not store.swap(skipped).ok  # gaps are not grown by direct swaps
    ok = store.swap(dataclasses.replace(current, version=2))
    assert ok.ok and ok.version == 2 and store.current.version == 2


async def test_concurrent_reloads_serialize_without_tearing(tmp_path: Path) -> None:
    repo = make_tree(tmp_path, {"settings.yaml": settings_body("one")})
    store = await ConfigStore.bootstrap(repo_root=repo, environ={})
    reports = await asyncio.gather(
        *(store.reload(repo_root=repo, environ={}) for _ in range(5))
    )
    assert all(r.ok and r.version is not None for r in reports)
    versions = sorted(r.version for r in reports if r.version is not None)
    assert versions == [2, 3, 4, 5, 6]  # every reload advanced by exactly 1
    assert store.current.version == 6


async def test_reload_success_report_keeps_load_warnings(tmp_path: Path) -> None:
    repo = make_tree(tmp_path, {"settings.yaml": settings_body("one")})
    store = await ConfigStore.bootstrap(repo_root=repo, environ={})
    report = await store.reload(repo_root=repo, environ={})
    assert report.ok
    # All five optional files are still absent: the report must not present
    # a green reload as a silent one (SIGHUP logs read this).
    assert len([i for i in report.issues if i.level == "warning"]) == 5


# ---------------------------------------------------------------------------
# Immortality of structure & module contracts
# ---------------------------------------------------------------------------


async def test_swap_rejects_cross_file_conflict_without_installing(
    tmp_path: Path,
) -> None:
    """swap() is load_config's second gate: a candidate assembled elsewhere
    (T1.4's merge path) that contradicts itself must be refused without
    touching the store — the whole point of validate-at-swap."""
    repo = make_tree(tmp_path, {"settings.yaml": settings_body("one")})
    store = await ConfigStore.bootstrap(repo_root=repo, environ={})
    original = store.current
    conflicting = dataclasses.replace(
        original,
        version=2,
        permissions=store.current.permissions.model_copy(
            update={"default_mode": PermissionMode.BYPASS}
        ),
    )
    report = store.swap(conflicting)
    assert not report.ok
    assert any(i.path == "default_mode" and i.level == "error" for i in report.issues)
    assert store.current is original  # nothing installed, no version burned
    # A clean reload still works (installs version 2)...
    ok_report = await store.reload(repo_root=repo, environ={})
    assert ok_report.ok and ok_report.version == 2
    # ...and the rejected candidate now fails on BOTH counts: its content
    # conflicts and its version is stale.
    assert not store.swap(conflicting).ok
    repo = make_tree(tmp_path, {"settings.yaml": settings_body("one")})
    snap = await load_config(repo_root=repo, environ={})
    with pytest.raises(FrozenInstanceError):
        snap.version = 2  # type: ignore[misc]
    with pytest.raises(ValidationError):
        snap.settings.provider.model_name = "hacked"  # type: ignore[misc]
    # issues is a tuple: no in-place append even through the container.
    with pytest.raises(AttributeError):
        snap.issues.append(ConfigIssue.error("x", "", "y"))  # type: ignore[attr-defined]


async def test_config_issue_reexport_is_the_same_class() -> None:
    # §4 lists ConfigIssue under this module; the class object must be the
    # single shared one, not a copy (isinstance identity across layers).
    assert ConfigIssue is SharedConfigIssue


def test_assemble_defensive_on_missing_model() -> None:
    from app.config.loader import LoadedConfig, OverlayBundle
    from app.config.snapshot import assemble_snapshot

    broken = LoadedConfig(settings=None)  # error-free by construction...
    empty_overlays = OverlayBundle(overrides={}, issues=(), sources=())
    with pytest.raises(RuntimeError):
        assemble_snapshot(
            broken,
            empty_overlays,
            contributions=(),
            repo_root=Path("."),
            config_dir=Path("."),
            version=1,
        )


def test_snapshot_origins_alignment_is_structural() -> None:
    # A misaligned construction path (here: hand-built provenance) is a
    # programming error, refused at __post_init__, not a silent drift.
    snap = _bare_snapshot(1)
    with pytest.raises(ValueError, match="align 1:1"):
        dataclasses.replace(
            snap,
            permissions=snap.permissions.model_copy(
                update={
                    "rules": [
                        PermissionRule(effect=PermissionEffect.ASK, pattern="bash")
                    ]
                }
            ),
        )


# ---------------------------------------------------------------------------
# T10.1 — agents become a snapshot field, and their references move onto the
# boot path with them (`app.subagents.index` + `agent_reference_issues`)
# ---------------------------------------------------------------------------

AGENT_V1 = """---
name: reader
description: first wording
exclude_tools: [bash]
max_turns: 3
---

prompt v1
"""


def write_agent(repo: Path, name: str, frontmatter: str) -> Path:
    """One ``config/agents/<name>.md`` whose frontmatter is ``name`` + ``frontmatter``."""
    directory = repo / "config" / "agents"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}.md"
    path.write_text(
        f"---\nname: {name}\ndescription: d\n{frontmatter}\n---\n\nbody\n",
        encoding="utf-8",
    )
    return path


async def test_reload_updates_the_agent_index(tmp_path: Path) -> None:
    """T10.1's acceptance pair, same shape as T9.2's: 改文件→reload→index 更新, and
    the held generation does not move.

    This is the property T10.2's ``task`` tool depends on. A child run is built from an
    index entry, and it outlives any reload its parent survives — so if the definition
    were read at spawn time, a commit landing mid-run could change what an in-flight
    parent's child *is*.
    """
    repo = make_tree(tmp_path, {"settings.yaml": settings_body()})
    path = repo / "config" / "agents" / "reader.md"
    path.parent.mkdir(parents=True)
    path.write_text(AGENT_V1, encoding="utf-8")

    store = await ConfigStore.bootstrap(repo_root=repo, environ={})
    held = store.current
    first = held.agents.get("reader")
    assert first is not None and first.doc.body.endswith("prompt v1")
    assert first.doc.frontmatter.max_turns == 3

    path.write_text(
        AGENT_V1.replace("first wording", "second wording").replace(
            "prompt v1", "prompt v2"
        ),
        encoding="utf-8",
    )
    report = await store.reload(repo_root=repo, environ={})
    assert report.ok and report.version == 2

    live = store.current.agents.get("reader")
    assert live is not None
    assert live.doc.frontmatter.description == "second wording"
    assert live.doc.body.endswith("prompt v2")
    assert live.doc.content_sha256 != first.doc.content_sha256
    assert held is not store.current and held.version == 1
    stale = held.agents.get("reader")
    assert stale is not None
    assert stale.doc.content_sha256 == first.doc.content_sha256
    assert stale.doc.body.endswith("prompt v1")


async def test_a_broken_agent_refuses_boot_and_a_failed_reload_keeps_the_index(
    tmp_path: Path,
) -> None:
    """A bad ``agents/*.md`` is a config error, not a smaller list — the T9.2 posture,
    now covering the second resource kind.
    """
    repo = make_tree(tmp_path, {"settings.yaml": settings_body()})
    path = write_agent(repo, "reader", "exclude_tools: [bash]")
    store = await ConfigStore.bootstrap(repo_root=repo, environ={})
    original = store.current

    path.write_text(
        "---\nname: helper\ndescription: d\n---\n\nbody\n", encoding="utf-8"
    )
    report = await store.reload(repo_root=repo, environ={})
    assert not report.ok
    (hit,) = [i for i in report.issues if "does not match the file name" in i.message]
    assert hit.level == "error"
    assert hit.source == "config/agents/reader.md"
    assert hit.path == "name"
    assert store.current is original
    assert original.agents.get("reader") is not None

    path.write_text(
        "---\nname: reader\ndescription: d\n---\n\nbody\n", encoding="utf-8"
    )
    again = await store.reload(repo_root=repo, environ={})
    assert again.ok and again.version == 2


async def test_an_agent_naming_a_disabled_tool_refuses_the_boot(tmp_path: Path) -> None:
    """验收列的第一条：非法 tools 报错.

    An allowlist is claim-shaped: "this agent uses bash" under a roster that disables
    bash describes a subagent that can never do the thing it was written for, so it
    meets the same door as a skill's ``allowed_tools``. ``read_file`` is a legal
    narrowing in the same declaration and says nothing.
    """
    repo = make_tree(
        tmp_path,
        {
            "settings.yaml": settings_body(),
            "tools.yaml": "tools:\n  bash: {enabled: false}\n",
        },
    )
    write_agent(repo, "runner", "tools: [read_file, bash]")

    with pytest.raises(ConfigLoadError) as raised:
        await load_config(repo_root=repo, environ={})
    errors = [i for i in raised.value.issues if i.level == "error"]
    assert len(errors) == 1
    (hit,) = errors
    assert "config/tools.yaml disables" in hit.message
    # the message speaks about the kind that authored it, not about skills
    assert "an agent may narrow the surface, never widen it" in hit.message
    assert hit.source == "config/agents/runner.md"
    assert hit.path == "tools"


async def test_an_agent_naming_an_unknown_tool_refuses_the_boot(tmp_path: Path) -> None:
    """The other half of "非法": a name that resolves to nothing at all."""
    repo = make_tree(tmp_path, {"settings.yaml": settings_body()})
    write_agent(repo, "typer", "exclude_tools: [read_fiile]")

    with pytest.raises(ConfigLoadError) as raised:
        await load_config(repo_root=repo, environ={})
    (hit,) = [i for i in raised.value.issues if i.path == "exclude_tools"]
    assert hit.level == "error"
    assert "neither a builtin tool nor mcp-namespaced" in hit.message


async def test_excluding_a_disabled_tool_boots_clean(tmp_path: Path) -> None:
    """The asymmetry between the two lists is the point of having two.

    ``exclude_tools: [bash]`` under a roster that already disables bash is a claim that
    already holds — the guard-shaped reading (``must_be_enabled=False``) keeps it out of
    the way of a deploy that is switching tools off.
    """
    repo = make_tree(
        tmp_path,
        {
            "settings.yaml": settings_body(),
            "tools.yaml": "tools:\n  bash: {enabled: false}\n",
        },
    )
    write_agent(repo, "quiet", "exclude_tools: [bash]")
    snap = await load_config(repo_root=repo, environ={})
    assert snap.agents.names == ("quiet",)
    assert [i for i in snap.issues if i.path == "exclude_tools"] == []


async def test_an_agent_model_outside_the_allowlist_refuses_the_boot(
    tmp_path: Path,
) -> None:
    """验收列的"越界 model"：same field name, same door, same wording family as skills."""
    repo = make_tree(
        tmp_path,
        {
            "settings.yaml": settings_body("vanilla-mini")
            + "  allowed_models: [vanilla-mini]\n"
        },
    )
    write_agent(repo, "brainy", "model: ghost-model")

    with pytest.raises(ConfigLoadError) as raised:
        await load_config(repo_root=repo, environ={})
    (hit,) = [i for i in raised.value.issues if i.path == "model"]
    assert hit.level == "error"
    assert "agent model 'ghost-model' is not in provider.allowed_models" in hit.message
    assert hit.source == "config/agents/brainy.md"


async def test_a_bypass_agent_is_refused_by_the_policy(tmp_path: Path) -> None:
    """验收列的第三条：bypass mode 被 policy 拒.

    The finding names ``policy.disallow_bypass`` rather than ``allowed_modes``, because
    the operator's next action is different: the vocabulary list is fine, the policy is
    what this definition is crossing. A subagent's mode is chosen by whoever committed
    the file, so it cannot be the hole in a no-bypass deployment.
    """
    repo = make_tree(
        tmp_path,
        {
            "settings.yaml": settings_body()
            + "permissions:\n  allowed_modes: [default, plan, acceptEdits, bypass]\n",
            "permissions.yaml": "policy:\n  disallow_bypass: true\n",
        },
    )
    write_agent(repo, "loose", "permission_mode: bypass")

    with pytest.raises(ConfigLoadError) as raised:
        await load_config(repo_root=repo, environ={})
    (hit,) = [i for i in raised.value.issues if i.path == "permission_mode"]
    assert hit.level == "error"
    assert "policy.disallow_bypass" in hit.message
    assert hit.source == "config/agents/loose.md"


async def test_an_agent_mode_outside_the_vocabulary_is_refused(tmp_path: Path) -> None:
    """The other way a mode fails: the list does not offer it, and no policy is involved.

    Before T10.1 this branch was nested inside the ``model`` check in
    ``config/check.py``, so an agent with a legal model and an illegal mode reported
    nothing at all; the two are independent fields now and are tested independently.
    """
    repo = make_tree(
        tmp_path,
        {
            "settings.yaml": settings_body()
            + "permissions:\n  allowed_modes: [default, plan]\n",
        },
    )
    write_agent(repo, "editing", "permission_mode: acceptEdits")

    with pytest.raises(ConfigLoadError) as raised:
        await load_config(repo_root=repo, environ={})
    (hit,) = [i for i in raised.value.issues if i.path == "permission_mode"]
    assert hit.level == "error"
    assert "not in settings.permissions.allowed_modes" in hit.message


async def test_a_bypass_agent_boots_when_the_policy_allows_it(tmp_path: Path) -> None:
    """The rule is a gate, not a ban: with bypass in the vocabulary and no
    ``disallow_bypass``, the definition is a reviewed operator decision and says
    nothing."""
    repo = make_tree(
        tmp_path,
        {
            "settings.yaml": settings_body()
            + "permissions:\n  allowed_modes: [default, bypass]\n",
            "permissions.yaml": "policy:\n  disallow_bypass: false\n",
        },
    )
    write_agent(repo, "escape", "permission_mode: bypass")
    snap = await load_config(repo_root=repo, environ={})
    assert snap.agents.names == ("escape",)
    assert [i for i in snap.issues if i.path == "permission_mode"] == []


async def test_agent_budgets_past_settings_limits_refuse_the_boot(
    tmp_path: Path,
) -> None:
    """A sub run IS a run, so ``settings.limits`` is its ceiling.

    Nothing in the pipeline clamps a child past the operator's budget, which makes an
    over-large declaration a limit nobody applied — the same reasoning the tool registry
    uses for a knob past a hard cap, applied one layer up and refused instead of clamped
    because a config file, unlike a tool argument, was reviewed.
    """
    repo = make_tree(
        tmp_path,
        {
            "settings.yaml": settings_body()
            + "limits:\n  max_turns: 5\n  wall_clock_s: 60\n"
        },
    )
    write_agent(repo, "greedy", "max_turns: 50\ntimeout_s: 3600")

    with pytest.raises(ConfigLoadError) as raised:
        await load_config(repo_root=repo, environ={})
    hits = {
        i.path: i for i in raised.value.issues if i.path in ("max_turns", "timeout_s")
    }
    assert set(hits) == {"max_turns", "timeout_s"}
    assert hits["max_turns"].level == "error"
    assert "exceeds settings.limits.max_turns (5)" in hits["max_turns"].message
    assert "exceeds settings.limits.wall_clock_s (60.0)" in hits["timeout_s"].message


async def test_agent_budgets_at_the_limit_boot(tmp_path: Path) -> None:
    """The boundary is inclusive: equal is not over, and complaining at equality would
    make the ceiling unusable."""
    repo = make_tree(
        tmp_path,
        {
            "settings.yaml": settings_body()
            + "limits:\n  max_turns: 5\n  wall_clock_s: 60\n"
        },
    )
    write_agent(repo, "exact", "max_turns: 5\ntimeout_s: 60")
    snap = await load_config(repo_root=repo, environ={})
    assert [i for i in snap.issues if i.path in ("max_turns", "timeout_s")] == []


async def test_an_agent_denied_by_a_blanket_rule_warns(tmp_path: Path) -> None:
    """The permissions-side overlap, held to the same reading as skills: a deny rule that
    blocks the whole tool makes the definition unfollowable, but nothing illegal
    happened — two reviewed files disagree, so it is a warning, not a refusal.
    """
    repo = make_tree(
        tmp_path,
        {
            "settings.yaml": settings_body(),
            "permissions.yaml": 'default_mode: plan\nrules:\n  - effect: deny\n    pattern: "glob"\n',
        },
    )
    write_agent(repo, "walker", "tools: [glob, read_file]")
    snap = await load_config(repo_root=repo, environ={})
    warnings = [i for i in snap.issues if i.path == "tools"]
    assert len(warnings) == 1
    assert warnings[0].level == "warning"
    assert "denied outright by the rule" in warnings[0].message


async def test_a_plugin_agent_is_judged_by_the_same_rule(tmp_path: Path) -> None:
    """A third-party ``agents/<name>.md`` can refuse this service's boot, exactly as a
    plugin skill can since T9.4; the exit is ``plugins.yaml``'s ``enabled`` (ADR-011).
    """
    repo = make_tree(
        tmp_path,
        {
            "settings.yaml": settings_body(),
            "plugins.yaml": "plugins:\n  - {name: pdf, path: config/plugins/pdf}\n",
        },
    )
    vendor = repo / "config" / "plugins" / "pdf"
    (vendor / "agents").mkdir(parents=True)
    (vendor / "agents" / "pdf-reader.md").write_text(
        "---\nname: pdf-reader\ndescription: d\ntools: [todo_write]\n---\n\nbody\n",
        encoding="utf-8",
    )
    write_agent(repo, "mine", "exclude_tools: [bash]")

    with pytest.raises(ConfigLoadError) as raised:
        await load_config(repo_root=repo, environ={})
    errors = [i for i in raised.value.issues if i.level == "error"]
    assert len(errors) == 1  # the operator's own agent is fine and says nothing
    (hit,) = errors
    assert hit.source == "config/plugins/pdf/agents/pdf-reader.md"
    assert "config/tools.yaml disables" in hit.message


async def test_swap_revalidates_a_hand_built_agent_candidate(tmp_path: Path) -> None:
    """One author, both doors: an agent that never passed assembly still meets
    ``validate`` — the seam T10.2's tests and T12.5's registrar will use.
    """
    from app.subagents.index import AgentIndex, scan_agent_index

    repo = make_tree(
        tmp_path,
        {
            "settings.yaml": settings_body(),
            "tools.yaml": "tools:\n  bash: {enabled: false}\n",
        },
    )
    store = await ConfigStore.bootstrap(repo_root=repo, environ={})
    original = store.current

    other = tmp_path / "vendor"
    write_agent(other, "loose", "tools: [bash]")
    index, scan_issues = scan_agent_index(
        config_dir=other / "config", repo_root=other, plugins=PluginsConfig()
    )
    assert scan_issues == []
    assert isinstance(index, AgentIndex) and index.names == ("loose",)
    candidate = dataclasses.replace(original, version=2, agents=index)

    report = store.swap(candidate)
    assert not report.ok
    assert store.current is original
    assert any(
        i.level == "error" and "config/tools.yaml disables" in i.message
        for i in report.issues
    )


async def test_an_empty_agents_tree_boots_with_an_empty_index(tmp_path: Path) -> None:
    """No subagents is a legal deployment (§5 never requires the directory), and it must
    read as empty rather than as broken — §4's absent ≠ silently different."""
    repo = make_tree(tmp_path, {"settings.yaml": settings_body()})
    snap = await load_config(repo_root=repo, environ={})
    assert len(snap.agents) == 0 and snap.agents.entries == ()
