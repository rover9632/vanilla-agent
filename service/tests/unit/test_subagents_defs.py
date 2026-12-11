"""Unit tests for app.subagents.defs (docs/plan.md T10.1).

Plan column, verbatim: "``subagents/defs.py``：``config/agents/<name>.md``
frontmatter（name、description、tools/exclude_tools、model、max_turns、
permission_mode、timeout_s）→ ``AgentIndex`` 进 snapshot；非法工具名/越界 model 在
config-check 报错". Verification: "单测：非法 tools 报错、默认值继承 settings、bypass
mode 被 policy 拒".

Split across files on purpose, mirroring M9's ``test_skills_frontmatter.py`` /
``test_skills_index.py`` pair: this file owns **the file grammar** — the filename stem
as the agent's address, the body's two properties, and one-name-one-document across
roots. The reference rules from the plan column (tool names, model, mode, budgets)
need the assembled snapshot, so they are tested in ``test_config_snapshot.py`` /
``test_config_check.py`` through :func:`app.config.refs.agent_reference_issues`, and
the inheritance rule in ``test_subagents_index.py``.

Hermeticity: tmp trees only; the shipped ``config/`` is never read.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path

import pytest

from app.config.issue import ConfigIssue
from app.skills.frontmatter import MAX_RESOURCE_FILE_BYTES
from app.subagents.defs import (
    AGENT_SUFFIX,
    MAX_AGENT_BODY_BYTES,
    AgentDoc,
    parse_agent_file,
    scan_agents,
)


def agent_text(name: str, extra: str = "") -> str:
    return f"---\nname: {name}\ndescription: does a thing\n{extra}---\n\nbody\n"


def write_agent(root: Path, name: str, text: str | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{name}{AGENT_SUFFIX}"
    path.write_text(text if text is not None else agent_text(name), encoding="utf-8")
    return path


def display_under(root: Path) -> Callable[[Path], str]:
    return lambda path: str(path.relative_to(root))


def parse(path: Path) -> tuple[AgentDoc | None, list[ConfigIssue]]:
    return parse_agent_file(path, source=path.name)


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


# ---------------------------------------------------------------------------
# The happy path: what a valid file yields
# ---------------------------------------------------------------------------


def test_a_valid_file_yields_a_document_with_its_bytes(tmp_path: Path) -> None:
    path = write_agent(
        tmp_path, "reader", agent_text("reader", "max_turns: 4\ntimeout_s: 30\n")
    )
    doc, issues = parse(path)
    assert issues == []
    assert doc is not None
    assert doc.name == "reader"
    assert doc.root == tmp_path
    assert doc.body == "body"
    assert doc.body_bytes == 4
    frontmatter = doc.frontmatter
    assert frontmatter.max_turns == 4
    assert frontmatter.timeout_s == 30.0
    # tools/exclude_tools stay exactly as declared: narrowing against this
    # generation's enabled set is a snapshot judgement, not a file one.
    assert frontmatter.tools is None and frontmatter.exclude_tools is None
    assert doc.content_sha256 == _sha(path.read_bytes())


def test_the_hash_is_of_the_file_not_of_the_body(tmp_path: Path) -> None:
    # Same reading as the skill index: the reviewed unit is the file, so a comment
    # edit moves the hash while the prompt does not change.
    path = write_agent(tmp_path, "reader", agent_text("reader"))
    first, _ = parse(path)
    path.write_text(
        agent_text("reader", "version-note: 1\n").replace(
            "version-note: 1\n", "# a comment\n"
        ),
        encoding="utf-8",
    )
    second, issues = parse(path)
    assert issues == []
    assert first is not None and second is not None
    assert second.body == first.body
    assert second.content_sha256 != first.content_sha256


# ---------------------------------------------------------------------------
# Identity: the filename is the address
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("stem", ["PDF", "my_agent", "-x", "x-", "a" * 65, "x y"])
def test_an_illegal_file_name_is_reported_before_the_file_is_read(
    tmp_path: Path, stem: str
) -> None:
    # The file's own frontmatter is fine here, so a finding about `name` would be
    # an answer to a question nobody asked: the actionable half is the filename.
    path = write_agent(tmp_path, stem, agent_text(stem))
    doc, issues = parse(path)
    assert doc is None
    assert len(issues) == 1
    assert issues[0].path == ""
    assert "is not a valid agent name" in issues[0].message


def test_an_illegal_file_name_with_a_broken_body_reports_only_the_name(
    tmp_path: Path,
) -> None:
    # Proves the order: nothing about the file's content can be trusted (or
    # reported) until the address is right.
    path = write_agent(tmp_path, "BAD_NAME", "no fence at all\n")
    _doc, issues = parse(path)
    assert len(issues) == 1 and "valid agent name" in issues[0].message


def test_name_disagreeing_with_the_file_name_is_refused(tmp_path: Path) -> None:
    path = write_agent(tmp_path, "reader", agent_text("helper"))
    doc, issues = parse(path)
    assert doc is None
    assert len(issues) == 1
    assert issues[0].path == "name"
    assert "'helper'" in issues[0].message and "'reader'" in issues[0].message


# ---------------------------------------------------------------------------
# The fence and the field model are inherited, not restated
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "path", "needle"),
    [
        ("no fence\n", "", "missing YAML frontmatter"),
        ("---\nname: reader\n", "", "unterminated"),
        ("---\n---\nbody\n", "", "frontmatter is empty"),
        ("---\r\nname: reader\r\n---\r\nbody\r\n", "", "CRLF"),
        (
            "---\nname: reader\nname: reader\ndescription: d\n---\nbody\n",
            "",
            "duplicate",
        ),
        (
            "---\nname: reader\ndescription: d\nunknown_key: 1\n---\nbody\n",
            "unknown_key",
            "Extra inputs",
        ),
        (
            "---\nname: reader\ndescription: d\ntools: [a]\nexclude_tools: [b]\n---\nbody\n",
            "",
            "not both",
        ),
        ("---\ndescription: d\n---\nbody\n", "name", "Field required"),
        ("---\nname: reader\n---\nbody\n", "description", "Field required"),
    ],
)
def test_a_broken_file_reports_the_rule_it_broke(
    tmp_path: Path, text: str, path: str, needle: str
) -> None:
    file = write_agent(tmp_path, "reader", text)
    doc, issues = parse(file)
    assert doc is None
    assert len(issues) == 1
    assert issues[0].path == path
    assert needle in issues[0].message


def test_permission_mode_is_checked_by_value_not_by_type(tmp_path: Path) -> None:
    # `strict=True` would refuse every enum in the config layer; the *Input alias
    # admits the YAML spelling by value and still refuses anything else.
    path = write_agent(
        tmp_path, "reader", agent_text("reader", "permission_mode: pln\n")
    )
    doc, issues = parse(path)
    assert doc is None
    assert issues[0].path == "permission_mode"


@pytest.mark.parametrize("value", ["0", "-3", "'ten'"])
def test_a_non_positive_or_non_numeric_budget_is_a_field_error(
    tmp_path: Path, value: str
) -> None:
    path = write_agent(
        tmp_path, "reader", agent_text("reader", f"max_turns: {value}\n")
    )
    doc, issues = parse(path)
    assert doc is None
    assert issues[0].path == "max_turns"


# ---------------------------------------------------------------------------
# The body: it is a prompt, so it has two properties
# ---------------------------------------------------------------------------


def test_an_empty_body_is_refused(tmp_path: Path) -> None:
    path = write_agent(tmp_path, "reader", "---\nname: reader\ndescription: d\n---\n")
    doc, issues = parse(path)
    assert doc is None
    assert issues[0].path == "body"
    assert "system prompt" in issues[0].message


@pytest.mark.parametrize(("delta", "refused"), [(-1, False), (0, False), (1, True)])
def test_the_body_bound_is_measured_in_bytes_and_refuses_over_it(
    tmp_path: Path, delta: int, refused: bool
) -> None:
    """The bound is on the *body* — the frontmatter has field-level bounds of its
    own (``DescriptionStr``'s 1024 chars), so padding there would not test this."""
    fill = MAX_AGENT_BODY_BYTES + delta
    text = f"---\nname: reader\ndescription: d\n---\n{'x' * fill}\n"
    path = write_agent(tmp_path, "reader", text)
    doc, issues = parse(path)
    if refused:
        assert doc is None
        assert issues[0].path == "body"
        assert "system prompt" in issues[0].message
    else:
        assert doc is not None and issues == []
        assert doc.body_bytes == fill


def test_the_body_bound_is_bytes_not_characters(tmp_path: Path) -> None:
    # CJK bodies are ~3 bytes per character: a body that would fit under a
    # character count can still be over the byte bound, and the bound is what the
    # prompt pays for.
    text = (
        "---\nname: reader\ndescription: d\n---\n"
        + "读" * (MAX_AGENT_BODY_BYTES // 3 + 1)
        + "\n"
    )
    path = write_agent(tmp_path, "reader", text)
    doc, issues = parse(path)
    assert doc is None and issues[0].path == "body"
    assert str(MAX_AGENT_BODY_BYTES) in issues[0].message


def test_the_body_bound_is_smaller_than_the_read_bound() -> None:
    # A body bound at or above the read bound would be a number nothing can reach:
    # the file cap refuses first, so this pairing is the whole reason there are two.
    assert MAX_AGENT_BODY_BYTES < MAX_RESOURCE_FILE_BYTES


# ---------------------------------------------------------------------------
# scan_agents: the tree rules
# ---------------------------------------------------------------------------


def test_agents_are_returned_in_name_order(tmp_path: Path) -> None:
    root = tmp_path / "config" / "agents"
    write_agent(root, "zulu")
    write_agent(root, "alpha")
    docs, issues = scan_agents([root], display=display_under(tmp_path))
    assert issues == []
    assert [d.name for d in docs] == ["alpha", "zulu"]


def test_a_missing_root_contributes_nothing_and_says_nothing(tmp_path: Path) -> None:
    docs, issues = scan_agents([tmp_path / "config" / "agents"], display=str)
    assert docs == [] and issues == []


def test_a_root_that_is_a_file_is_a_finding(tmp_path: Path) -> None:
    path = tmp_path / "config" / "agents"
    path.parent.mkdir(parents=True)
    path.write_text("not a directory\n", encoding="utf-8")
    docs, issues = scan_agents([path], display=display_under(tmp_path))
    assert docs == []
    assert "not a directory" in issues[0].message


def test_a_directory_in_the_agents_position_is_a_finding(tmp_path: Path) -> None:
    root = tmp_path / "config" / "agents"
    (root / "helper").mkdir(parents=True)
    write_agent(root, "reader")
    docs, issues = scan_agents([root], display=display_under(tmp_path))
    # The good one survives: one mistake does not hide the rest (T9.1's rule).
    assert [d.name for d in docs] == ["reader"]
    assert len(issues) == 1
    assert "single `<name>.md` file" in issues[0].message


@pytest.mark.parametrize("name", ["notes.txt", "reader.MD", "reader.md.bak"])
def test_a_file_with_the_wrong_suffix_is_a_finding(tmp_path: Path, name: str) -> None:
    root = tmp_path / "config" / "agents"
    root.mkdir(parents=True)
    (root / name).write_text(agent_text("reader"), encoding="utf-8")
    docs, issues = scan_agents([root], display=display_under(tmp_path))
    assert docs == []
    assert len(issues) == 1 and "is not an agent definition" in issues[0].message


def test_dotted_entries_are_skipped(tmp_path: Path) -> None:
    root = tmp_path / "config" / "agents"
    write_agent(root, "reader")
    (root / ".reader.md.swp").write_text("junk\n", encoding="utf-8")
    docs, issues = scan_agents([root], display=display_under(tmp_path))
    assert [d.name for d in docs] == ["reader"] and issues == []


def test_the_same_name_in_two_roots_is_refused(tmp_path: Path) -> None:
    operator = tmp_path / "config" / "agents"
    plugin = tmp_path / "config" / "plugins" / "pdf" / "agents"
    write_agent(operator, "reader")
    write_agent(plugin, "reader", agent_text("reader", "max_turns: 2\n"))
    docs, issues = scan_agents([operator, plugin], display=display_under(tmp_path))
    assert [d.name for d in docs] == ["reader"]
    assert docs[0].body == "body"
    assert len(issues) == 1
    assert issues[0].path == "name"
    assert "already claimed by config/agents/reader.md" in issues[0].message


def test_findings_never_leak_the_host_path(tmp_path: Path) -> None:
    root = tmp_path / "config" / "agents"
    write_agent(root, "BAD NAME")
    (root / "notes.txt").write_text("x\n", encoding="utf-8")
    _docs, issues = scan_agents([root], display=display_under(tmp_path))
    assert issues
    for issue in issues:
        assert str(tmp_path) not in issue.source
        assert issue.source.startswith("config/agents/")
