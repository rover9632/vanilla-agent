"""The shipped ``config/`` tree loads as a clean snapshot (docs/plan.md T1.5).

T1.5's verification column, adapted to what exists before the T1.6 CLI
(``make config-check`` currently SKIPs by design — its guard turns this into
a hard gate the day T1.6 lands):

- the real repository ``config/`` assembles with zero issues;
- the snapshot lists the expected tools/skills/agents;
- the shipped posture is pinned: ``network_mode == none`` (D8),
  ``registration.open == true`` with the §8.11 consequence documented and
  enforced by config-check in T1.6, http_fetch deny-all, disallow_bypass on,
  and the enabled/disabled split of the builtin roster (see ``EXPECTED_ENABLED``
  for what is off, and for why that set is a config fact rather than a safety
  argument).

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

from app.config.schema import (
    BUILTIN_TOOL_NAMES,
    NetworkMode,
    PermissionMode,
    SkillFrontmatter,
)
from app.config.snapshot import ConfigSnapshot, load_config
from app.skills.frontmatter import MAX_SKILL_BODY_BYTES, SKILL_FILENAME
from app.subagents.defs import MAX_AGENT_BODY_BYTES

REPO_ROOT = Path(__file__).resolve().parents[3]
CONFIG_DIR = REPO_ROOT / "config"

TEST_ENVIRON = {"OPENAI_API_KEY": "sk-test-not-a-real-key"}

#: The fourteen builtin tools this build implements, and which of them the shipped config
#: leaves on. One group is off, for one reason: **no build has a handler for it yet**
#: (`task` landed with T10.2, `todo_write` with M8's later items). Listing one
#: as enabled makes `config-check` clean and `GET /capabilities` promise a call the model can
#: never make, so the schema default is disabled too and the capability arrives in the same
#: change as its code — see ``test_config_schema.py``, which pins "disabled names == names
#: without a handler" on both sides. `ask_user` (T8.3), the plan-mode pair (T8.4) and
#: `skill_load` (T9.3) joined the enabled set that way.
#:
#: The four write-class tools are here because an operator turned them on in
#: ``config/tools.yaml`` (ADR-015: a capability change is a config edit + reload, never a
#: runtime role). **That is a config decision, not a safety claim** — what an agent may
#: actually do with them is decided one layer down, and this set must not be read as
#: "writes are now unrestricted":
#:
#: * ``default`` mode asks on every non-``read_only`` tool (``app/permissions/modes.py``,
#:   driven by the ``ToolSpec`` attributes, not by a list here);
#: * ``acceptEdits`` pre-approves editing (``write_file``/``edit_file``) and still asks on
#:   the destructive pair (``delete_file``/``move_file``) — the ``destructive`` flag is the
#:   line, same as T6.x;
#: * ``plan`` mode denies all of them, and ``bypass`` is unavailable (``disallow_bypass``).
#:
#: Flipping one of these four back to ``false`` is a one-line config edit; the test failing
#: here is the intended cost, so a posture change is a diff someone reads.
EXPECTED_ENABLED = {
    "read_file",
    "list_dir",
    "glob",
    "grep",
    "write_file",
    "edit_file",
    "delete_file",
    "move_file",
    "ask_user",
    "bash",
    "http_fetch",
    "enter_plan_mode",
    "exit_plan_mode",
    # T9.3: the handler and the enabled bit landed in the same change, which is the
    # rule ``test_config_schema.py`` guards from the other side.
    "skill_load",
    # T10.2: the same rule again — the enabled bit and the handler (``task.py`` +
    # ``app/agent/spawn.py``) landed in one change.
    "task",
}
EXPECTED_DISABLED = {"todo_write"}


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


#: The shipped examples, in the order `SkillIndex` sorts them (slug order is the
#: prompt's order — T9.2), and what each one exists to demonstrate (docs/skills.md §5).
#: Adding a fourth skill means adding a line here, and the row is the review: a new
#: shipped example has to earn its index line with something the others do not show.
SHIPPED_SKILLS: dict[str, str] = {
    "code-review": "companion files + a tool that needs approval",
    "repo-map": "host-side-only procedure that survives a missing sandbox",
    "summarize-file": "the minimal shape",
}


async def test_shipped_skills_are_in_the_snapshot_index() -> None:
    # "thread 启动时读当前快照" starts here: every shipped skill must reach the assembled
    # index with provenance and a content hash, from the same scan config-check runs — so
    # an operator can compare the running snapshot against the commit it was assembled from.
    snap = await snapshot()
    assert snap.skills.slugs == tuple(sorted(SHIPPED_SKILLS))
    for slug in SHIPPED_SKILLS:
        entry = snap.skills.get(slug)
        assert entry is not None, slug
        assert entry.origin == "operator"
        path = CONFIG_DIR / "skills" / slug / SKILL_FILENAME
        assert entry.doc.content_sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
        assert entry.doc.body.startswith(f"# {slug}")
        assert entry.doc.frontmatter.allowed_tools  # narrows the surface, never widens


#: The shipped subagent definitions (T10.1's roster, plus T10.4a's second example): the
#: two shapes a definition can take, one per file — `reader` narrows by EXCLUSION and
#: declares the plan floor, `worker` omits the toolset (inherit-minus-task) and runs in
#: the default mode, so the manual delegation demo has an agent that can act. `tools`
#: and `exclude_tools` cannot both appear, so two files is the minimum that keeps both
#: shapes load-bearing.
SHIPPED_AGENTS = ("reader", "worker")


async def test_shipped_agents_are_in_the_snapshot_index() -> None:
    """The same claim the skill case makes, one layer over: the running snapshot lists
    the definitions the commit describes, with provenance and a content hash, so "did my
    agents/*.md edit take effect" has an answer that is not a file walk."""
    snap = await snapshot()
    assert snap.agents.names == SHIPPED_AGENTS
    for name in SHIPPED_AGENTS:
        entry = snap.agents.get(name)
        assert entry is not None, name
        assert entry.origin == "operator"
        path = CONFIG_DIR / "agents" / f"{name}.md"
        assert entry.doc.content_sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
        assert entry.doc.frontmatter.description
        # The example must stay resolvable on its own terms: T10.2 spawns by name, so a
        # rename of the file without the frontmatter would fail the boot, not the spawn.
        assert entry.doc.name == path.stem


async def test_default_posture_is_the_pinned_safest_one() -> None:
    snap = await snapshot()
    assert snap.settings.sandbox.network_mode is NetworkMode.NONE  # D8
    assert snap.settings.registration.open is True  # §8.11 (config-check
    # must ERROR when the service later listens off-loopback — T1.6/T13.6)
    assert snap.permissions.policy.disallow_bypass is True
    assert PermissionMode.BYPASS not in snap.settings.permissions.allowed_modes
    assert snap.settings.sandbox.max_live_containers == 8  # §8.10b default
    assert snap.settings.limits.max_concurrent_runs == 1
    # M14/ADR-016: the shipped image gate is closed — no model receives image
    # parts until an operator names one (the default provider here is not a
    # vision endpoint, and a 400 mid-run is not a config).
    assert snap.settings.provider.image_models == []
    att = snap.settings.attachments
    assert att.max_file_bytes == 8 * 1024 * 1024 and att.max_per_message == 8
    assert att.max_images_per_message == 3 and att.staged_ttl_s == 86_400.0


async def test_tool_surface_is_the_reviewed_default_set() -> None:
    snap = await snapshot()
    catalog = snap.tools.tools
    enabled = {n for n in BUILTIN_TOOL_NAMES if getattr(catalog, n).enabled}
    assert enabled == EXPECTED_ENABLED
    assert {
        n for n in BUILTIN_TOOL_NAMES if not getattr(catalog, n).enabled
    } == EXPECTED_DISABLED
    assert catalog.http_fetch.allowed_domains == []  # fail closed
    assert catalog.bash.hard_timeout_s == 300.0


async def test_permission_examples_cover_three_effects_with_provenance() -> None:
    """The shipped rule set, pinned as an inventory rather than a count.

    Four rules, three effects — and the pair worth reading is the two command-prefix entries
    that differ **only** in effect: `bash(git *)` asks while `bash(ls *)` allows. That is the
    property a reader of this file should take away: the engine decides from the `effect`
    field, never from what a pattern looks like, so a command that "looks read-only" is
    allowed only because somebody wrote `allow` over it (and the reverse — a deny that is
    really a `rm -rf` guard — has to catch chained invocations, T7.1's other point).
    """
    snap = await snapshot()
    effects = [r.effect.value for r in snap.permissions.rules]
    assert sorted(effects) == ["allow", "allow", "ask", "deny"]
    assert len(snap.permissions.rules) == 4
    assert all(o.source == "config/permissions.yaml" for o in snap.rule_origins)
    assert [o.index for o in snap.rule_origins] == [0, 1, 2, 3]
    # T7.1: every shipped rule is grammar-valid AND the examples keep their shape variety
    # rather than all being one shape. The load path already guarantees parseability (the
    # schema validator refuses bad grammar with the whole file).
    from app.permissions.rules import parse_pattern

    parsed = [parse_pattern(r.pattern) for r in snap.permissions.rules]
    assert [p.tool for p in parsed] == ["bash", "bash", "read_file", "bash"]
    assert [p.principal_wildcard for p in parsed] == [
        "prefix",
        "prefix",
        None,
        "prefix",
    ]
    assert len({r.pattern for r in snap.permissions.rules}) == len(parsed), (
        "no shipped rule is a duplicate of another — four rules mean four decisions"
    )


async def test_env_references_resolve_to_the_single_global_key() -> None:
    # D2/§13: exactly one provider secret is referenced process-wide; this
    # also proves the shipped api_key ${env:} reference actually expands.
    referenced: set[str] = set()
    for path in sorted(CONFIG_DIR.glob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))

        def walk(node: object) -> None:
            if isinstance(node, dict):
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)
            elif isinstance(node, str):
                referenced.update(re.findall(r"\$\{env:([A-Za-z_]\w*)\}", node))

        walk(data)
    assert referenced == {"OPENAI_API_KEY"}
    snap = await snapshot()
    assert (
        snap.settings.provider.api_key.get_secret_value()
        == TEST_ENVIRON["OPENAI_API_KEY"]
    )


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


async def test_example_skill_and_agent_exist_and_stay_in_bounds() -> None:
    skill_files = sorted(CONFIG_DIR.glob("skills/*/SKILL.md"))
    agent_files = sorted(CONFIG_DIR.glob("agents/*.md"))
    assert {p.parent.name for p in skill_files} == set(SHIPPED_SKILLS)
    assert {p.stem for p in agent_files} == set(SHIPPED_AGENTS)
    assert len(agent_files) == len(SHIPPED_AGENTS)

    snap = await snapshot()
    enabled = {n for n in BUILTIN_TOOL_NAMES if getattr(snap.tools.tools, n).enabled}
    for path in skill_files:
        skill = SkillFrontmatter.model_validate(_frontmatter(path))
        assert skill.name == path.parent.name  # slug == directory
        assert skill.allowed_tools is not None
        # T9.4's rule, asserted from the outside: this tree assembles (and therefore has
        # already passed `validate`, which refuses a widening skill since T9.4 — a skill
        # that named a tool the roster disables would make the shipped config unbootable,
        # and that file is the one place reporting it as a load error rather than as a
        # capability claim). Stated here anyway so a failure names the SKILL.md, not the
        # door that refused it.
        assert set(skill.allowed_tools) <= enabled, path

    # T10.1: the shipped agent is a SNAPSHOT entry now, so the assertions read the
    # index instead of re-parsing the file — and the tree assembling at all is itself
    # the proof that `agent_reference_issues` found nothing (an out-of-roster tool, a
    # model outside allowed_models, a forbidden mode or a budget past settings.limits
    # would make the shipped config unbootable, exactly like the widening-skill case
    # above). Stated here so a failure names the agents/*.md, not the door.
    for path in agent_files:
        entry = snap.agents.get(path.stem)
        assert entry is not None, path
        assert entry.origin == "operator"
        agent = entry.doc.frontmatter
        assert set(agent.exclude_tools or ()) <= BUILTIN_TOOL_NAMES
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
        assert entry.doc.body.strip(), "the shipped example's body is its prompt"


#: Every shipped example carries the fields docs/skills.md tells an author to carry, so a
#: reader who copies one copies the shape and not just the prose. `when_to_use` is the
#: index line's second half (the model's only clue before it loads a body), and `version`
#: is what makes "which copy did that run read" answerable from a transcript.
@pytest.mark.parametrize("slug", sorted(SHIPPED_SKILLS))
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


async def test_code_review_companions_exist_and_are_named_from_the_body() -> None:
    """The companion-file shape, gated rather than trusted.

    docs/skills.md sells `references/…` as "the listing is actionable", so the shipped
    example that demonstrates it must actually have files there, they must fit the same
    16 KiB budget `skill_load` answers with, and — the part a reworded body rots first —
    every `references/<path>` the prose names must exist on disk. A skill that points at a
    missing companion teaches the model to make a call that always fails.
    """
    directory = CONFIG_DIR / "skills" / "code-review"
    body = (directory / SKILL_FILENAME).read_text(encoding="utf-8")
    named = set(re.findall(r"references/[A-Za-z0-9_./-]+\.md", body))
    assert named, "the example is supposed to demonstrate companion reads"
    on_disk = {
        f"references/{p.relative_to(directory / 'references').as_posix()}"
        for p in (directory / "references").glob("*.md")
    }
    assert named == on_disk, (sorted(named), sorted(on_disk))
    for rel in sorted(on_disk):
        text = (directory / rel).read_text(encoding="utf-8")
        assert text.strip(), rel
        assert len(text.encode("utf-8")) <= MAX_SKILL_BODY_BYTES, rel


async def test_docs_skills_documents_every_shipped_skill_and_door() -> None:
    """The doc an author reads must stay attached to the code that judges them.

    Anchor-by-string (the same cheap contract as the README test above): each shipped slug
    appears, and so do the four facts that are expensive to learn by surprise — the 16 KiB
    body bound, that a widening declaration refuses the BOOT (not merely complains), that
    `allowed_tools` authorizes nothing, and that companion files are readable but not
    executable inside the container. Renaming `app/config/refs.py` or flipping the level of
    a finding is a doc change this test will demand in the same commit.
    """
    doc = (REPO_ROOT / "docs" / "skills.md").read_text(encoding="utf-8")
    for slug in SHIPPED_SKILLS:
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
