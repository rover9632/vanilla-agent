"""Unit tests for app.subagents.index (docs/plan.md T10.1).

Split the same way M9 split its two files: this one owns **what the scan produces**
(which roots, whose origin, which hash, which findings, the index's structural
guarantees) plus the inheritance rule :func:`resolve_agent`. The boot-door half of the
acceptance column — an illegal tool name, an out-of-range model, a bypass mode refused
by policy — is :func:`app.config.refs.agent_reference_issues` acting inside
``ConfigSnapshot.validate``, so it is tested in ``test_config_snapshot.py`` (boot and
reload) and ``test_config_check.py`` (the audit surface and the CLI exits).

Hermeticity: tmp trees only; the shipped ``config/`` is never read.
"""

from __future__ import annotations

import ast
import dataclasses
from pathlib import Path

import pytest
from tool_helpers import make_snapshot

from app.config.issue import ConfigIssue
from app.config.merge import plugin_label
from app.config.schema import (
    AgentFrontmatter,
    PermissionMode,
    PermissionsConfig,
    PluginsConfig,
)
from app.subagents.defs import AgentDoc
from app.subagents.index import (
    OPERATOR_ORIGIN,
    AgentEntry,
    AgentIndex,
    resolve_agent,
    scan_agent_index,
)

SERVICE_DIR = Path(__file__).resolve().parents[2]

NO_PLUGINS = PluginsConfig()


def agent_text(name: str, extra: str = "") -> str:
    return f"---\nname: {name}\ndescription: does a thing\n{extra}---\n\nbody\n"


def write_agent(root: Path, name: str, text: str | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{name}.md"
    path.write_text(text if text is not None else agent_text(name), encoding="utf-8")
    return path


def scan(
    tmp_path: Path, *, plugins: PluginsConfig = NO_PLUGINS
) -> tuple[AgentIndex, list[ConfigIssue]]:
    return scan_agent_index(
        config_dir=tmp_path / "config", repo_root=tmp_path, plugins=plugins
    )


def plugins_config(*entries: tuple[str, str, bool]) -> PluginsConfig:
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


def test_operator_tree_is_indexed_in_name_order(tmp_path: Path) -> None:
    agents = tmp_path / "config" / "agents"
    write_agent(agents, "zulu")
    write_agent(agents, "alpha")
    index, issues = scan(tmp_path)
    assert issues == []
    assert index.names == ("alpha", "zulu")
    assert len(index) == 2
    assert [entry.origin for entry in index] == [OPERATOR_ORIGIN, OPERATOR_ORIGIN]


def test_missing_agents_dir_is_an_empty_index_without_a_finding(
    tmp_path: Path,
) -> None:
    # Shipping no subagents is a legal deployment (§5 does not require the directory).
    index, issues = scan(tmp_path)
    assert index.entries == () and issues == []


def test_enabled_plugin_contributes_its_own_agents(tmp_path: Path) -> None:
    plugin = tmp_path / "config" / "plugins" / "pdf"
    write_agent(plugin / "agents", "pdf-reader", agent_text("pdf-reader"))
    write_agent(plugin / "agents", "PDF")  # illegal name: uppercase
    index, issues = scan(
        tmp_path, plugins=plugins_config(("pdf", "config/plugins/pdf", True))
    )
    assert index.names == ("pdf-reader",)
    assert index.entries[0].origin == plugin_label("pdf")
    # the broken sibling is reported and contributes nothing (T10.1's grammar rule)
    assert issues and "valid agent name" in issues[0].message


def test_disabled_plugin_contributes_nothing(tmp_path: Path) -> None:
    plugin = tmp_path / "config" / "plugins" / "pdf"
    write_agent(plugin / "agents", "pdf-reader")
    index, issues = scan(
        tmp_path, plugins=plugins_config(("pdf", "config/plugins/pdf", False))
    )
    assert index.entries == () and issues == []


def test_plugin_without_an_agents_dir_is_not_a_finding(tmp_path: Path) -> None:
    # "plugin directory does not exist" is config-check's existing error (T1.6), so an
    # enabled plugin that simply ships no agents must not be shouted about twice.
    (tmp_path / "config" / "plugins" / "empty").mkdir(parents=True)
    index, issues = scan(
        tmp_path, plugins=plugins_config(("empty", "config/plugins/empty", True))
    )
    assert index.entries == () and issues == []


def test_plugin_path_naming_the_whole_config_dir_is_not_scanned_twice(
    tmp_path: Path,
) -> None:
    # Legal per the loader, silly per §5 — and without the root dedupe every operator
    # agent would collide with itself and the tree would refuse to assemble.
    write_agent(tmp_path / "config" / "agents", "reader")
    index, issues = scan(tmp_path, plugins=plugins_config(("self", "config", True)))
    assert index.names == ("reader",)
    assert issues == []


def test_a_name_claimed_in_two_roots_keeps_the_operator_copy(tmp_path: Path) -> None:
    write_agent(
        tmp_path / "config" / "agents", "reader", agent_text("reader", "max_turns: 3\n")
    )
    write_agent(
        tmp_path / "config" / "plugins" / "pdf" / "agents",
        "reader",
        agent_text("reader", "max_turns: 99\n"),
    )
    index, issues = scan(
        tmp_path, plugins=plugins_config(("pdf", "config/plugins/pdf", True))
    )
    assert index.names == ("reader",)
    assert index.entries[0].doc.frontmatter.max_turns == 3
    assert index.entries[0].origin == OPERATOR_ORIGIN
    assert len(issues) == 1
    assert "already claimed by config/agents/reader.md" in issues[0].message


def test_a_broken_agent_contributes_no_entry_and_one_error(tmp_path: Path) -> None:
    agents = tmp_path / "config" / "agents"
    write_agent(agents, "good")
    write_agent(agents, "bad", "---\nname: bad\n---\n")  # missing description
    index, issues = scan(tmp_path)
    assert index.names == ("good",)
    assert len(issues) == 1 and issues[0].level == "error"


def test_the_hash_follows_the_file_content(tmp_path: Path) -> None:
    agents = tmp_path / "config" / "agents"
    path = write_agent(agents, "reader")
    before, _ = scan(tmp_path)
    path.write_text(agent_text("reader", "# a comment\n"), encoding="utf-8")
    after, _ = scan(tmp_path)
    assert after.entries[0].doc.content_sha256 != before.entries[0].doc.content_sha256


def test_findings_carry_display_paths_not_host_paths(tmp_path: Path) -> None:
    write_agent(
        tmp_path / "config" / "agents",
        "reader",
        "---\nname: wrong\ndescription: d\n---\nbody\n",
    )
    _index, issues = scan(tmp_path)
    assert issues and issues[0].source == "config/agents/reader.md"
    assert str(tmp_path) not in issues[0].source


# ---------------------------------------------------------------------------
# The index's own structural guarantees
# ---------------------------------------------------------------------------


def _entry(name: str, *, origin: str = OPERATOR_ORIGIN, **fields: object) -> AgentEntry:
    frontmatter = AgentFrontmatter.model_validate(
        {"name": name, "description": "d", **fields}
    )
    doc = AgentDoc(
        name=name,
        source=f"config/agents/{name}.md",
        root=Path("/nowhere/agents"),
        frontmatter=frontmatter,
        body="body",
        content_sha256="0" * 64,
    )
    return AgentEntry(doc=doc, origin=origin)


def _index(*entries: AgentEntry) -> AgentIndex:
    return AgentIndex(entries=entries)


def test_an_unsorted_index_is_refused_at_construction() -> None:
    with pytest.raises(ValueError, match="ordered by name"):
        _index(_entry("zulu"), _entry("alpha"))


def test_a_duplicate_name_is_refused_at_construction() -> None:
    with pytest.raises(ValueError, match="twice"):
        _index(_entry("reader"), _entry("reader"))


def test_an_empty_index_is_constructible_and_falsy() -> None:
    index = AgentIndex()
    assert len(index) == 0 and index.names == () and not index
    assert index.get("reader") is None


def test_get_len_iter_and_bool(tmp_path: Path) -> None:
    agents = tmp_path / "config" / "agents"
    write_agent(agents, "reader")
    write_agent(agents, "coder")
    index, _issues = scan(tmp_path)
    assert bool(index)
    assert [entry.doc.name for entry in index] == ["coder", "reader"]
    assert index.get("reader") is not None
    assert index.get("nope") is None


# ---------------------------------------------------------------------------
# resolve_agent: §5's "omitted fields inherit from settings"
# ---------------------------------------------------------------------------


def test_omitted_fields_inherit_the_generation() -> None:
    snapshot = make_snapshot()
    resolved = resolve_agent(_entry("reader"), snapshot=snapshot)
    # model ← provider.model_name, not `allowed_models[0]` (the two are equal only
    # by accident here; the schema guarantees the first is offerable).
    assert resolved.model == snapshot.settings.provider.model_name == "m-base"
    # permission_mode ← permissions.yaml's default_mode.
    assert resolved.permission_mode == snapshot.permissions.default_mode
    # the two budgets ← settings.limits, i.e. what the main run gets.
    assert resolved.max_turns == snapshot.settings.limits.max_turns == 4
    assert resolved.timeout_s == float(snapshot.settings.limits.wall_clock_s)
    # An absent allowlist means "inherit", which is NOT the claim an empty set makes.
    assert resolved.tools is None
    assert resolved.exclude_tools == frozenset()
    assert resolved.body == "body"
    assert resolved.name == "reader" and resolved.origin == OPERATOR_ORIGIN
    assert resolved.source == "config/agents/reader.md"
    assert resolved.content_sha256 == "0" * 64


def test_the_mode_default_comes_from_permissions_not_from_the_vocabulary_list() -> None:
    # T7.1 closed this double-write for the main loop: `settings.permissions` holds the
    # VOCABULARY (allowed_modes) and `permissions.yaml` holds the DEFAULT. A subagent
    # inheriting from the vocabulary list would reopen it — and the list's first element
    # is not the default by any guarantee.
    snapshot = dataclasses.replace(
        make_snapshot(),
        permissions=PermissionsConfig.model_validate({"default_mode": "plan"}),
    )
    assert snapshot.settings.permissions.allowed_modes[0] is PermissionMode.DEFAULT
    resolved = resolve_agent(_entry("reader"), snapshot=snapshot)
    assert resolved.permission_mode is PermissionMode.PLAN


def test_declared_fields_pass_through_unchanged() -> None:
    # No clamping and no re-judging here: `agent_reference_issues` is the one author of
    # "may this definition ask for it", and a silent clamp would put a budget nobody
    # wrote into run.params_json.
    entry = _entry(
        "reader",
        model="m-other",
        max_turns=9999,
        timeout_s=99999.0,
        permission_mode="acceptEdits",
        tools=["read_file", "read_file"],
    )
    resolved = resolve_agent(entry, snapshot=make_snapshot())
    assert resolved.model == "m-other"
    assert resolved.max_turns == 9999
    assert resolved.timeout_s == 99999.0
    assert resolved.permission_mode is PermissionMode.ACCEPT_EDITS
    # a set, so a duplicated declaration collapses rather than becoming two entries
    assert resolved.tools == frozenset({"read_file"})
    assert resolved.exclude_tools == frozenset()


def test_an_exclusive_declaration_resolves_the_other_way() -> None:
    # `tools` and `exclude_tools` cannot both appear (T1.1's model validator), so the
    # allowlist reads as None here rather than as an empty set — the difference
    # between "inherit" and "nothing".
    entry = _entry("cleaner", exclude_tools=["bash", "write_file"])
    resolved = resolve_agent(entry, snapshot=make_snapshot())
    assert resolved.tools is None
    assert resolved.exclude_tools == frozenset({"bash", "write_file"})


def test_resolution_is_pure_and_deterministic() -> None:
    entry = _entry("reader", tools=["grep"])
    snapshot = make_snapshot()
    assert resolve_agent(entry, snapshot=snapshot) == resolve_agent(
        entry, snapshot=snapshot
    )


def test_origin_and_provenance_survive_resolution() -> None:
    entry = _entry("reader", origin=plugin_label("pdf"))
    resolved = resolve_agent(entry, snapshot=make_snapshot())
    assert resolved.origin == "plugin:pdf"


# ---------------------------------------------------------------------------
# Guards: the runtime reads the snapshot, never the tree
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
    tree = ast.parse(path.read_text(encoding="utf-8"))
    attrs = {
        node.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and isinstance(node.attr, str)
    }
    strings = {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }
    return attrs, strings


@pytest.mark.parametrize("package", ["api", "agent"])
def test_runtime_layers_do_not_parse_agent_files_themselves(package: str) -> None:
    """``app/api`` and ``app/agent`` may only read ``snapshot.agents`` — and may
    *resolve* what they find there.

    The twin of T9.2's skill guard, narrowed once in T10.2 and for a stated reason. What
    stays banned is :mod:`app.subagents.defs`: the file-and-tree layer, the only place that
    opens ``config/agents/<name>.md``. "One scan per assembly" is a fact only while nothing on
    the request path reads a file, and T10.1 removed the last offender
    (``app.api.capabilities`` calling ``check.scan_agents`` per request).

    What is now allowed is :mod:`app.subagents.index` — ``resolve_agent``, a pure function of
    ``(entry, snapshot)`` that touches no path. T10.1 wrote that function as the single author
    of "what budget did this child get" precisely so its spawn path and a ``dump`` row could not
    disagree, and banning the import from ``app/agent`` would have left only two ways to obey:
    re-implement the inheritance in the spawn path (the second author, which is what the guard
    family exists to forbid) or never honour a definition at all. The distinction the guard now
    draws is therefore the one the package already draws — **parsing** belongs to the config
    layer, **resolution** may be read by whoever holds a snapshot.

    :func:`app.agent.spawn` is the importer, and the case below pins that it imports the index
    and never the file layer, so the narrowing cannot quietly widen.
    """
    banned = ("app.subagents.defs",)
    offenders = []
    for path in sorted((SERVICE_DIR / "app" / package).rglob("*.py")):
        hits = sorted(name for name in _imported(path) if name.startswith(banned))
        if hits:
            offenders.append(f"{path.relative_to(SERVICE_DIR)}: {hits}")
    assert offenders == []


def test_the_authorizer_never_sees_a_subagent_definition() -> None:
    """§8.5's clause for the second resource kind: a declaration cannot authorize.

    An ``agents/<name>.md`` says what its child run may use; the permission engine is
    the only authorizer, so :mod:`app.permissions` must not be able to see an agent at
    all. The same three reaches the skill guard bans — importing the package, reading a
    ``.agents`` attribute, and naming a frontmatter field a dict-shaped reach would
    leave behind.
    """
    offenders: list[str] = []
    for path in sorted((SERVICE_DIR / "app" / "permissions").rglob("*.py")):
        imports = sorted(n for n in _imported(path) if n.startswith("app.subagents"))
        if imports:
            offenders.append(f"{path.name}: imports {imports}")
            continue
        attrs, strings = _names(path)
        if "agents" in attrs:
            offenders.append(f"{path.name}: reads a .agents attribute")
        if "exclude_tools" in strings:
            offenders.append(f"{path.name}: names exclude_tools")
    assert offenders == []


def test_the_guard_is_not_vacuous() -> None:
    # The permission scan must actually find files, or a broken glob would turn the
    # two guards above into assertions about nothing.
    files = sorted((SERVICE_DIR / "app" / "permissions").rglob("*.py"))
    assert len(files) >= 4
    assert (SERVICE_DIR / "app" / "subagents" / "index.py").is_file()


def test_the_spawn_path_reads_the_index_and_not_the_files() -> None:
    """The narrowing the guard above depends on, pinned from the other side (T10.2).

    Both halves matter, and only this case says the second one out loud: ``app/agent`` may
    import ``app.subagents.index`` — that is what lets
    :func:`app.subagents.index.resolve_agent` stay the one author of a definition's
    inheritance — and it may not import ``app.subagents.defs``, so the *file* layer stays
    unreachable from a live run. A future edit that swapped the import for a
    ``Path.read_text`` of the same file would satisfy neither this test nor the intent, and
    one that dropped the index import entirely would silently re-implement ``resolve_agent``.
    """
    source = (SERVICE_DIR / "app" / "agent" / "spawn.py").read_text(encoding="utf-8")
    imported = _imported(SERVICE_DIR / "app" / "agent" / "spawn.py")
    assert "app.subagents.index" in imported
    assert not {n for n in imported if n.startswith("app.subagents.defs")}
    # And the two calls that constitute "reads the snapshot, does not open a file".
    assert "resolve_agent" in source
    assert "snapshot.agents.get" in source
