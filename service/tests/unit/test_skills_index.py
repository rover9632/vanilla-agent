"""Unit tests for app.skills.index (docs/plan.md T9.2).

Plan column, verbatim: "``SkillIndex`` 进 snapshot：扫 ``config/skills/`` +
``config/plugins/*/skills/``，内容 sha256 变更 → reload 后新 version 生效；thread
启动时读当前快照". Verification: "改文件→reload→index 更新；未 reload 时旧快照不变
（不撕裂）".

Split across files on purpose: this one owns *what the scan produces* (which roots,
whose origin, which hash, which findings, and the index's own structural
guarantees), while the reload/tearing half of the acceptance is snapshot-store
behavior and lives in ``test_config_snapshot.py`` — plus the ``/capabilities``
no-re-scan case in ``test_config_exits.py``.

Hermeticity: tmp trees only; the shipped ``config/`` is never read.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from app.config.issue import ConfigIssue
from app.config.merge import plugin_label
from app.config.schema import PluginsConfig
from app.skills.index import OPERATOR_ORIGIN, SkillIndex, scan_skill_index

SERVICE_DIR = Path(__file__).resolve().parents[2]

NO_PLUGINS = PluginsConfig()


def skill_text(slug: str, description: str = "does a thing") -> str:
    return (
        f"---\nname: {slug}\ndescription: {description}\n"
        f"allowed_tools: [read_file]\n---\n\n# {slug}\n\nstep\n"
    )


def write_skill(skills_root: Path, slug: str, text: str | None = None) -> Path:
    directory = skills_root / slug
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "SKILL.md"
    path.write_text(text if text is not None else skill_text(slug), encoding="utf-8")
    return path


def scan(
    tmp_path: Path,
    *,
    plugins: PluginsConfig = NO_PLUGINS,
) -> tuple[SkillIndex, list[ConfigIssue]]:
    return scan_skill_index(
        config_dir=tmp_path / "config", repo_root=tmp_path, plugins=plugins
    )


def plugins_config(*entries: tuple[str, str, bool]) -> PluginsConfig:
    """``(name, path, enabled)`` triples -> the assembled plugins document."""
    return PluginsConfig.model_validate(
        {
            "plugins": [
                {"name": name, "path": path, "enabled": enabled}
                for name, path, enabled in entries
            ]
        }
    )


# ---------------------------------------------------------------------------
# Which roots are scanned
# ---------------------------------------------------------------------------


def test_operator_tree_is_indexed_in_slug_order(tmp_path: Path) -> None:
    skills = tmp_path / "config" / "skills"
    write_skill(skills, "zulu")
    write_skill(skills, "alpha")
    index, issues = scan(tmp_path)
    assert issues == []
    assert index.slugs == ("alpha", "zulu")
    assert len(index) == 2
    assert [entry.origin for entry in index] == [OPERATOR_ORIGIN, OPERATOR_ORIGIN]


def test_missing_skills_dir_is_an_empty_index_without_a_finding(
    tmp_path: Path,
) -> None:
    # Shipping no skills is legal (§5); a finding here would be the "absent reads
    # as broken" mistake in the other direction from the one §4 warns about.
    index, issues = scan(tmp_path)
    assert index.entries == () and issues == []


def test_enabled_plugin_contributes_its_own_skills(tmp_path: Path) -> None:
    plugin = tmp_path / "config" / "plugins" / "pdf"
    write_skill(plugin / "skills", "pdf-notes", skill_text("pdf-notes", "plugin copy"))
    write_skill(plugin / "skills", "PDF")  # illegal slug: uppercase
    index, issues = scan(
        tmp_path, plugins=plugins_config(("pdf", "config/plugins/pdf", True))
    )
    assert index.slugs == ("pdf-notes",)
    assert index.entries[0].origin == plugin_label("pdf")
    # the broken sibling is reported and contributes nothing (T9.1's rule)
    assert issues and "not a valid slug" in issues[0].message


def test_disabled_plugin_contributes_nothing(tmp_path: Path) -> None:
    plugin = tmp_path / "config" / "plugins" / "pdf"
    write_skill(plugin / "skills", "pdf-notes")
    index, issues = scan(
        tmp_path, plugins=plugins_config(("pdf", "config/plugins/pdf", False))
    )
    assert index.entries == () and issues == []


def test_plugin_without_a_skills_dir_is_not_a_finding(tmp_path: Path) -> None:
    # "plugin directory does not exist" is config-check's existing error (T1.6);
    # a plugin that simply ships no skills must not be shouted about twice.
    (tmp_path / "config" / "plugins" / "empty").mkdir(parents=True)
    index, issues = scan(
        tmp_path, plugins=plugins_config(("empty", "config/plugins/empty", True))
    )
    assert index.entries == () and issues == []


def test_plugin_path_naming_the_whole_config_dir_is_not_scanned_twice(
    tmp_path: Path,
) -> None:
    # A plugin declared with `path: config` puts its `skills/` at the operator
    # root. Without dedupe every operator skill would collide with itself and the
    # tree would refuse to assemble over a path that names nothing new.
    write_skill(tmp_path / "config" / "skills", "alpha")
    index, issues = scan(tmp_path, plugins=plugins_config(("odd", "config", True)))
    assert issues == []
    assert index.slugs == ("alpha",)
    assert index.entries[0].origin == OPERATOR_ORIGIN


# ---------------------------------------------------------------------------
# Provenance, hashes, findings
# ---------------------------------------------------------------------------


def test_operator_and_plugin_roots_are_both_read(tmp_path: Path) -> None:
    write_skill(tmp_path / "config" / "skills", "alpha")
    write_skill(tmp_path / "config" / "plugins" / "pdf" / "skills", "pdf-notes")
    index, issues = scan(
        tmp_path, plugins=plugins_config(("pdf", "config/plugins/pdf", True))
    )
    assert issues == []
    assert [(entry.doc.slug, entry.origin) for entry in index] == [
        ("alpha", OPERATOR_ORIGIN),
        ("pdf-notes", plugin_label("pdf")),
    ]


def test_cross_root_slug_collision_keeps_the_operator_copy(tmp_path: Path) -> None:
    write_skill(tmp_path / "config" / "skills", "pdf-notes", skill_text("pdf-notes"))
    write_skill(
        tmp_path / "config" / "plugins" / "pdf" / "skills",
        "pdf-notes",
        skill_text("pdf-notes", "plugin copy"),
    )
    index, issues = scan(
        tmp_path, plugins=plugins_config(("pdf", "config/plugins/pdf", True))
    )
    assert index.slugs == ("pdf-notes",)
    assert index.entries[0].origin == OPERATOR_ORIGIN
    assert index.entries[0].doc.frontmatter.description == "does a thing"
    hits = [issue for issue in issues if "already claimed" in issue.message]
    assert len(hits) == 1
    assert hits[0].level == "error"
    # the finding names both sides, because "which one won" is the question asked
    assert "config/plugins/pdf/skills/pdf-notes/SKILL.md" == hits[0].source
    assert "config/skills/pdf-notes/SKILL.md" in hits[0].message


def test_hash_follows_file_content(tmp_path: Path) -> None:
    path = write_skill(tmp_path / "config" / "skills", "alpha")
    first = scan(tmp_path)[0].get("alpha")
    assert first is not None
    path.write_text(
        path.read_text(encoding="utf-8") + "\none more step\n", encoding="utf-8"
    )
    second = scan(tmp_path)[0].get("alpha")
    assert second is not None
    assert first.doc.content_sha256 != second.doc.content_sha256
    assert second.doc.body.endswith("one more step")


def test_broken_skill_yields_a_finding_and_no_entry(tmp_path: Path) -> None:
    write_skill(
        tmp_path / "config" / "skills",
        "alpha",
        skill_text("other"),  # directory says alpha, frontmatter says other
    )
    index, issues = scan(tmp_path)
    assert index.entries == ()
    assert len(issues) == 1
    assert issues[0].level == "error"
    assert "does not match the directory slug" in issues[0].message


def test_display_source_is_config_relative_not_absolute(tmp_path: Path) -> None:
    write_skill(tmp_path / "config" / "skills", "alpha")
    entry = scan(tmp_path)[0].get("alpha")
    assert entry is not None
    assert entry.doc.source == "config/skills/alpha/SKILL.md"
    assert str(tmp_path) not in entry.doc.source


# ---------------------------------------------------------------------------
# The index's own structure
# ---------------------------------------------------------------------------


def test_lookup_len_and_iteration(tmp_path: Path) -> None:
    write_skill(tmp_path / "config" / "skills", "alpha")
    index, _ = scan(tmp_path)
    assert index.get("alpha") is not None
    assert index.get("ghost") is None
    assert len(index) == 1
    assert [entry.doc.slug for entry in index] == ["alpha"]
    assert bool(index)


def test_index_refuses_unsorted_entries(tmp_path: Path) -> None:
    for slug in ("alpha", "zulu"):
        write_skill(tmp_path / "config" / "skills", slug)
    index, _ = scan(tmp_path)
    with pytest.raises(ValueError, match="ordered by slug"):
        SkillIndex(entries=tuple(reversed(index.entries)))


def test_index_refuses_a_duplicate_slug(tmp_path: Path) -> None:
    write_skill(tmp_path / "config" / "skills", "alpha")
    entry = scan(tmp_path)[0].entries[0]
    with pytest.raises(ValueError, match="twice"):
        SkillIndex(entries=(entry, entry))


def test_empty_index_is_constructible() -> None:
    assert len(SkillIndex()) == 0 and SkillIndex().entries == ()


# ---------------------------------------------------------------------------
# Guard: the request path reads the snapshot, never the filesystem
# ---------------------------------------------------------------------------


def _imported(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def _names(path: Path) -> tuple[set[str], set[str]]:
    """(attribute names read, string constants) of one module — the cheap version of
    "does this file talk about skills", for a guard that must not depend on imports."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    attrs = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    strings = {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }
    return attrs, strings


def test_the_authorizer_never_sees_a_skill() -> None:
    """§8.5's second clause, as a compile-time fact: *skill declarations cannot authorize*.

    A ``SKILL.md`` says what it wants (``allowed_tools``), and T9.4's answer to "who says
    the last word" is: the rules do. That holds only if nothing downstream reads the
    declaration as a grant, so :mod:`app.permissions` — the package that turns a snapshot
    into an allow/ask/deny — must not be able to see a skill at all. The behavioural
    twin of this guard lives in ``test_permissions_engine.py`` (same conclusion, reached
    by feeding a widening declaration through a real engine); this one is what keeps the
    conclusion from rotting when someone adds the next layer.

    Three ways to look at a skill, all banned here: importing the package, reading a
    ``.skills`` attribute (``snapshot.skills``), and naming the frontmatter key
    ``allowed_tools`` (the string is what a ``getattr``-shaped or dict-keyed reach would
    leave behind). ``app/config/refs.py`` is the one place allowed to pair the two, and it
    produces findings, never decisions.
    """
    offenders: list[str] = []
    for path in sorted((SERVICE_DIR / "app" / "permissions").rglob("*.py")):
        imports = sorted(n for n in _imported(path) if n.startswith("app.skills"))
        if imports:
            offenders.append(f"{path.name}: imports {imports}")
            continue
        attrs, strings = _names(path)
        if "skills" in attrs:
            offenders.append(f"{path.name}: reads a .skills attribute")
        if "allowed_tools" in strings:
            offenders.append(f"{path.name}: names allowed_tools")
    assert offenders == []


@pytest.mark.parametrize("package", ["api", "agent"])
def test_runtime_layers_do_not_parse_skill_files_themselves(package: str) -> None:
    """``app/api`` and ``app/agent`` may only read ``snapshot.skills``.

    T9.2's point is one scan per assembly. A request-path parser would resurrect
    the old divergence — a sidebar describing files the running snapshot never
    had, and skill bodies that could change underneath an in-flight run (invariant
    #6). Same guard family as the zero-I/O pin on ``ContextBuilder`` and the tool
    layer's ban on reaching back into the runtime.

    T9.2 shipped this with one acknowledged exception — ``app.api.capabilities``
    still imported ``app.config.check.scan_agents``, because agent rows were the
    disk-reading half. T10.1 removed the exception (and with it the
    ``config_dir``/``repo_root`` parameters the router carried for it), so the ban is
    unconditional from here; the agents twin lives in ``test_subagents_index.py``.
    """
    banned = ("app.skills.frontmatter", "app.skills.index")
    offenders = []
    for path in sorted((SERVICE_DIR / "app" / package).rglob("*.py")):
        hits = sorted(name for name in _imported(path) if name.startswith(banned))
        if hits:
            offenders.append(f"{path.relative_to(SERVICE_DIR)}: {hits}")
    assert offenders == []
