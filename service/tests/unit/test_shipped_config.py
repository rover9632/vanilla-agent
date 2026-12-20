"""The shipped ``config/`` tree loads as a clean snapshot (docs/plan.md T1.5, restated).

The file's test policy is the repo-wide rule of docs/plan.md §10「配置值与测试」: these
cases watch
**legality and coherence** of the shipped tree — it assembles with zero issues, the
indices mirror the files, provenance holds, examples obey the same reference rules the
boot door enforces, no plaintext secret anywhere — and not its **values**. Limits,
budgets, timeouts, model names, the enabled/disabled roster, the permission-rule
inventory and the skill/agent slug list are operator choices that move freely; a legal
config edit must never require a test edit. What a bad value CAN still break is the
boot itself — schema validation and :meth:`ConfigSnapshot.validate` run on every load,
and the first test here is exactly that report.

The one shipped roster bit still asserted by name is ``todo_write``: that builtin has
no handler in this build, so its disabled switch is not a posture preference but the
honest answer to what ``GET /capabilities`` may promise (enabling it would advertise a
capability the runtime cannot serve). ``test_config_schema.py`` guards the code-side
half of the same fact; functional suites that need an on/off case build their own tree.

Deliberately tolerant of ONE developer-machine condition: stray
``config/*.local.yaml`` files (git-ignored). With the gate closed they only
warn, and the tests filter exactly that warning class — anything else in
``issues`` is a finding.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest
import yaml
from hermetic_env import hermetic_environ

from app.config.loader import (
    CONFIG_FILES,
    env_references_in,
    parse_yaml_document,
)
from app.config.schema import BUILTIN_TOOL_NAMES, SkillFrontmatter
from app.config.snapshot import ConfigSnapshot, load_config
from app.skills.frontmatter import MAX_SKILL_BODY_BYTES, SKILL_FILENAME
from app.subagents.defs import MAX_AGENT_BODY_BYTES
from app.tools.builtin import BUILTIN_TOOL_SPECS

REPO_ROOT = Path(__file__).resolve().parents[3]
CONFIG_DIR = REPO_ROOT / "config"

TEST_ENVIRON = hermetic_environ()

#: The builtin names that must stay switched off because this build has no handler
#: behind them — a code fact, which is why it survives the no-value-pins policy:
#: ``config-check`` cannot make an unimplemented capability honest, only this gate can.
#: Every other roster choice (which implemented tools are ON) is deliberately not
#: asserted here; the loader refuses enabled-but-unimplemented names anyway.
EXPECTED_DISABLED = {"todo_write"}

#: The example roster is read off the tree, never restated: these files exist to
#: demonstrate their shapes, and which shapes ship is the operator's editorial call.
SKILL_SLUGS = sorted(
    p.parent.name for p in (CONFIG_DIR / "skills").glob(f"*/{SKILL_FILENAME}")
)


def _frontmatter(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n"), path
    end = text.index("\n---\n", 3)
    data = yaml.safe_load(text[3:end])
    assert isinstance(data, dict), path
    return data


async def snapshot() -> ConfigSnapshot:
    return await load_config(
        repo_root=REPO_ROOT, config_dir=CONFIG_DIR, environ=TEST_ENVIRON
    )


def non_local_issues(snap: ConfigSnapshot) -> list[str]:
    return [
        f"{i.level} {i.source}: {i.message}"
        for i in snap.issues
        if ".local." not in i.source
    ]


# ---------------------------------------------------------------------------


async def test_shipped_config_assembles_without_findings() -> None:
    """THE shipped-config test: the tree boots clean.

    Everything value-shaped this file no longer asserts is still judged here, because
    assembly runs the whole schema, the ``${env:}`` expansion (a reference this suite
    does not provide is an ERROR, so the roster of required env vars may not silently
    grow past what the boot can satisfy), and every cross-file coherence rule in
    ``validate()`` — image-model gating, mode pairs, resource reference integrity.
    """
    snap = await snapshot()
    assert non_local_issues(snap) == []
    assert snap.validate() == []
    assert snap.version == 1
    # every roster file physically present -> recorded with real shas
    names = {Path(name).name for name, _ in snap.sources}
    assert {
        "settings.yaml",
        "tools.yaml",
        "permissions.yaml",
        "hooks.yaml",
        "mcp.yaml",
        "plugins.yaml",
    } <= names


async def test_shipped_skills_reach_the_snapshot_index_with_provenance() -> None:
    # "thread 启动时读当前快照" starts here: every skill on disk must reach the assembled
    # index (and nothing may reach the index from elsewhere) with provenance and a content
    # hash, from the same scan config-check runs — so an operator can compare the running
    # snapshot against the commit it was assembled from. Which slugs exist is not claimed.
    snap = await snapshot()
    disk = sorted(p.parent.name for p in CONFIG_DIR.glob(f"skills/*/{SKILL_FILENAME}"))
    assert snap.skills.slugs == tuple(disk)
    for slug in snap.skills.slugs:
        entry = snap.skills.get(slug)
        assert entry is not None, slug
        assert entry.origin == "operator"
        path = CONFIG_DIR / "skills" / slug / SKILL_FILENAME
        assert entry.doc.content_sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
        # The heading convention docs/skills.md teaches: a loaded body announces itself.
        assert entry.doc.body.startswith(f"# {slug}"), slug


async def test_shipped_agents_reach_the_snapshot_index_with_provenance() -> None:
    """The same claim the skill case makes, one layer over: the index mirrors the
    files, with provenance and a content hash, so "did my agents/*.md edit take
    effect" has an answer that is not a file walk."""
    snap = await snapshot()
    disk = sorted(p.stem for p in CONFIG_DIR.glob("agents/*.md"))
    assert sorted(snap.agents.names) == disk
    for name in snap.agents.names:
        entry = snap.agents.get(name)
        assert entry is not None, name
        assert entry.origin == "operator"
        path = CONFIG_DIR / "agents" / f"{name}.md"
        assert entry.doc.content_sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
        assert entry.doc.frontmatter.description
        # The example must stay resolvable on its own terms: T10.2 spawns by name, so a
        # rename of the file without the frontmatter would fail the boot, not the spawn.
        assert entry.doc.name == path.stem


async def test_no_shipped_tool_promises_more_than_this_build_serves() -> None:
    """Two roster facts, both legality rather than preference: nothing enabled
    lacks a handler (the projection would promise an unservable call), and the
    one known-unimplemented name stays off (see ``EXPECTED_DISABLED``)."""
    snap = await snapshot()
    catalog = snap.tools.tools
    implemented = {spec.name for spec in BUILTIN_TOOL_SPECS if spec.handler is not None}
    enabled = {n for n in BUILTIN_TOOL_NAMES if getattr(catalog, n).enabled}
    assert enabled <= implemented, sorted(enabled - implemented)
    disabled = {n for n in BUILTIN_TOOL_NAMES if not getattr(catalog, n).enabled}
    assert EXPECTED_DISABLED <= disabled, "todo_write still has no handler"


async def test_shipped_permission_rules_are_valid_and_fully_provenanced() -> None:
    """Grammar and provenance, not inventory: WHICH rules ship and what effects they
    carry is operator business; that every one parses, maps to a real entry in the
    file, and duplicates nothing is what a test may demand of a value-free kind. The
    engine decides from the ``effect`` field, never from what a pattern looks like —
    the behaviour tests live in ``test_permissions_*`` on their own fixtures."""
    snap = await snapshot()
    assert all(o.source == "config/permissions.yaml" for o in snap.rule_origins)
    assert [o.index for o in snap.rule_origins] == list(
        range(len(snap.permissions.rules))
    )
    from app.permissions.rules import parse_pattern

    for rule in snap.permissions.rules:
        assert parse_pattern(rule.pattern) is not None, rule.pattern
    patterns = [r.pattern for r in snap.permissions.rules]
    assert len(set(patterns)) == len(patterns), "no shipped rule duplicates another"


async def test_every_shipped_env_reference_has_a_hermetic_value() -> None:
    """The name set is the template's, and this is the seam that proves it.

    ``config/*.yaml`` reaches credentials through ``${env:NAME}``, so an enabled
    server with a new reference silently breaks EVERY shipped-config boot until
    the test env grows that name — which is exactly how 25 app tests went red
    once (r3.107). Deriving the env from ``.env.example`` fixes the mechanism;
    this assertion catches the case where the config grows a reference and the
    template is what someone forgot.

    The scanned set is ``loader.CONFIG_FILES`` rather than a glob: that tuple is
    what the expander actually runs on, so a new assembly file is covered the
    day it is added, and ``*.local.yaml`` (an untracked host fact, §8.7) is
    excluded by construction instead of by a suffix check here.
    """
    refs: set[str] = set()
    for filename, _model, _required in CONFIG_FILES:
        path = CONFIG_DIR / filename
        data, issues = parse_yaml_document(path.read_text(encoding="utf-8"), path.name)
        assert issues == [], issues
        refs |= env_references_in(data)
    missing = refs - set(hermetic_environ())
    assert not missing, (
        f"config references {sorted(missing)} that .env.example does not name "
        "(tests/unit/hermetic_env.py derives the hermetic boot env from it)"
    )


async def test_shipped_provider_key_expands_from_the_environment() -> None:
    # §8.6/D2's testable half, value-free: the assembled key is one of the values
    # THIS suite injected, so the config reaches its credential through `${env:}`
    # and not a literal. (Which variable name it references is the config's
    # choice — an unresolvable reference would already have failed assembly.)
    snap = await snapshot()
    key = snap.settings.provider.api_key.get_secret_value()
    assert key and key in TEST_ENVIRON.values()


async def test_shipped_config_contains_no_plaintext_secrets() -> None:
    # Mini-version of the T1.6 scanner: sk- shapes, PEM headers, JWTs —
    # across ALL config files including comments (raw bytes, not YAML).
    patterns = [
        re.compile(r"sk-[A-Za-z0-9_-]{10,}"),
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
        re.compile(r"eyJ[A-Za-z0-9_-]{10,}\."),
    ]
    offenders = []
    for path in sorted(CONFIG_DIR.rglob("*")):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        for pat in patterns:
            if pat.search(text):
                offenders.append(f"{path.relative_to(REPO_ROOT)}: {pat.pattern}")
    assert offenders == []


async def test_shipped_examples_stay_inside_the_roster_that_boots() -> None:
    """The bounds every resource file shares, checked against the ASSEMBLED tree
    rather than a list kept here: the index mirrors the disk, a skill narrows the
    enabled surface without widening it, and an agent's declared budgets/modes/tools
    fit inside what ``settings.yaml`` offers — which is also what makes the tree
    bootable (``validate`` refuses a widening reference), restated so a failure
    names the SKILL.md or agents/*.md rather than the door that refused it."""
    snap = await snapshot()
    skill_files = sorted(CONFIG_DIR.glob(f"skills/*/{SKILL_FILENAME}"))
    agent_files = sorted(CONFIG_DIR.glob("agents/*.md"))
    assert {p.parent.name for p in skill_files} == set(snap.skills.slugs)
    assert {p.stem for p in agent_files} == set(snap.agents.names)

    enabled = {n for n in BUILTIN_TOOL_NAMES if getattr(snap.tools.tools, n).enabled}
    for path in skill_files:
        skill = SkillFrontmatter.model_validate(_frontmatter(path))
        assert skill.name == path.parent.name  # slug == directory
        assert set(skill.allowed_tools or ()) <= enabled, path

    for path in agent_files:
        entry = snap.agents.get(path.stem)
        assert entry is not None, path
        assert entry.origin == "operator"
        agent = entry.doc.frontmatter
        assert set(agent.tools or ()) | set(agent.exclude_tools or ()) <= (
            BUILTIN_TOOL_NAMES
        ), path
        assert (
            agent.permission_mode is None
            or agent.permission_mode in snap.settings.permissions.allowed_modes
        )
        assert (
            agent.max_turns is None or agent.max_turns <= snap.settings.limits.max_turns
        )
        assert (
            agent.timeout_s is None
            or agent.timeout_s <= snap.settings.limits.wall_clock_s
        )
        assert entry.doc.body_bytes <= MAX_AGENT_BODY_BYTES
        assert entry.doc.body.strip(), path


#: Every shipped example carries the fields docs/skills.md tells an author to carry, so a
#: reader who copies one copies the shape and not just the prose. `when_to_use` is the
#: index line's second half (the model's only clue before it loads a body), and `version`
#: is what makes "which copy did that run read" answerable from a transcript.
@pytest.mark.parametrize("slug", SKILL_SLUGS)
async def test_shipped_skills_carry_the_fields_the_doc_preaches(slug: str) -> None:
    entry = (await snapshot()).skills.get(slug)
    assert entry is not None
    frontmatter = entry.doc.frontmatter
    assert frontmatter.when_to_use, slug
    assert frontmatter.version, slug
    assert entry.doc.body_bytes <= MAX_SKILL_BODY_BYTES, slug
    # A body that ships companions has to say how to fetch them — the listing alone is
    # not actionable, and prose that names a file without the call shape is how a skill
    # ends up with a step the model performs by guessing.
    directory = CONFIG_DIR / "skills" / slug
    companions = [
        path
        for path in directory.rglob("*")
        if path.is_file() and path.relative_to(directory).as_posix() != SKILL_FILENAME
    ]
    if companions:
        assert 'skill_load(slug="' in entry.doc.body, slug


async def test_companion_files_an_example_names_exist_on_disk() -> None:
    """The companion-file shape, gated rather than trusted — per example, never by
    name. docs/skills.md sells `references/…` as "the listing is actionable", so any
    shipped skill whose prose names `references/<path>` must actually have those files
    there, inside the same 16 KiB budget `skill_load` answers with, and non-empty.
    Prose that points at a missing companion teaches the model to make a call that
    always fails; whether the tree demonstrates the shape at all is editorial."""
    for directory in sorted(p for p in (CONFIG_DIR / "skills").iterdir() if p.is_dir()):
        skill_file = directory / SKILL_FILENAME
        if not skill_file.exists():
            continue
        body = skill_file.read_text(encoding="utf-8")
        named = set(re.findall(r"references/[A-Za-z0-9_./-]+\.md", body))
        if not named:
            continue
        on_disk = {
            f"references/{p.relative_to(directory / 'references').as_posix()}"
            for p in (directory / "references").glob("*.md")
        }
        assert named == on_disk, (directory.name, sorted(named), sorted(on_disk))
        for rel in sorted(on_disk):
            text = (directory / rel).read_text(encoding="utf-8")
            assert text.strip(), rel
            assert len(text.encode("utf-8")) <= MAX_SKILL_BODY_BYTES, rel


async def test_docs_skills_documents_every_shipped_skill_and_door() -> None:
    """The doc an author reads must stay attached to the code that judges them.

    Anchor-by-string (the same cheap contract as the README test below): each skill on
    disk appears — slugs read off the tree, not restated — and so do the four facts
    that are expensive to learn by surprise: the 16 KiB body bound, that a widening
    declaration refuses the BOOT (not merely complains), that `allowed_tools` authorizes
    nothing, and that companion files are readable but not executable inside the
    container. Renaming `app/config/refs.py` or flipping the level of a finding is a doc
    change this test will demand in the same commit.
    """
    doc = (REPO_ROOT / "docs" / "skills.md").read_text(encoding="utf-8")
    for slug in SKILL_SLUGS:
        assert slug in doc, slug
    for anchor in (
        "MAX_SKILL_BODY_BYTES",
        "16 KiB",
        "allowed_tools",
        "kill -HUP",
        "不能在容器里执行",
        "app/config/refs.py",
        "拒启动",
    ):
        assert anchor in doc, anchor


async def test_config_readme_documents_every_roster_file() -> None:
    readme = (CONFIG_DIR / "README.md").read_text(encoding="utf-8")
    for filename in (
        "settings.yaml",
        "tools.yaml",
        "permissions.yaml",
        "hooks.yaml",
        "mcp.yaml",
        "plugins.yaml",
    ):
        assert filename in readme, filename
    for anchor in ("${env:", "kill -HUP", "*.local.yaml", "network_mode"):
        assert anchor in readme, anchor
