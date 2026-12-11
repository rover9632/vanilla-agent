"""Unit tests for app.skills.frontmatter (docs/plan.md T9.1).

Plan column, verbatim: "单测：缺字段、非法 YAML、slug 冲突报 error". All four
rule families from the module docstring get their own group — the fence, the
slug identity, the two size bounds, one-slug-one-document — plus the tree rules
:func:`scan_skills` owns (stray file, directory without SKILL.md, nesting).

Hermeticity: everything is written under ``tmp_path``; the shipped ``config/``
tree is never read (the constants' compatibility case reads a ``schema`` default,
which is a code fact, not a machine one).
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path

import pytest

from app.config.issue import ConfigIssue
from app.config.schema import SkillFrontmatter, ToolDefaults
from app.skills import frontmatter as frontmatter_module
from app.skills.frontmatter import (
    MAX_RESOURCE_FILE_BYTES,
    MAX_SKILL_BODY_BYTES,
    SKILL_FILENAME,
    SkillDoc,
    is_skill_slug,
    parse_skill_file,
    read_resource_file,
    scan_skills,
    split_frontmatter,
)

GOOD = """---
name: alpha
description: does a thing
allowed_tools: [read_file]
---

# Alpha

step one
"""


def write_skill(root: Path, slug: str, body: str) -> Path:
    directory = root / slug
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / SKILL_FILENAME
    path.write_text(body, encoding="utf-8")
    return path


def good_skill(slug: str, description: str = "does a thing") -> str:
    """:data:`GOOD` under another slug. The identity rule ties ``name`` to the
    directory, so a fixture that moves one has to move the other — that coupling
    is the test, not an inconvenience to paper over inside ``write_skill``."""
    return GOOD.replace("name: alpha", f"name: {slug}").replace(
        "does a thing", description
    )


def display_under(root: Path, prefix: str = "config/skills/") -> Callable[[Path], str]:
    """The §4 display-path stand-in the real callers build with
    :func:`app.config.loader.display_name`."""

    def display(path: Path) -> str:
        return prefix + path.relative_to(root).as_posix()

    return display


def messages(issues: list[ConfigIssue]) -> str:
    return " | ".join(issue.message for issue in issues)


# ---------------------------------------------------------------------------
# The fence
# ---------------------------------------------------------------------------


def test_split_returns_mapping_and_verbatim_body() -> None:
    data, body, issues = split_frontmatter(GOOD, source="config/skills/x/SKILL.md")
    assert issues == []
    assert data is not None and data["name"] == "alpha"
    # Only the fence's own newlines go: the heading, the blank line between
    # paragraphs and the indented content are the procedure as written.
    assert body == "# Alpha\n\nstep one"


def test_split_keeps_indented_body_intact() -> None:
    text = "---\nname: x\ndescription: d\n---\n\n    pip install foo\n\n- [ ] a\n"
    _data, body, issues = split_frontmatter(text, source="s")
    assert issues == []
    assert body == "    pip install foo\n\n- [ ] a"


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        ("no frontmatter at all", "missing YAML frontmatter"),
        ("---\nname: x\n", "unterminated YAML frontmatter"),
        ("---\n---\n", "frontmatter is empty"),
        ("---\n\n\n---\nbody\n", "frontmatter is empty"),
        ("---\n- just\n- a\n- list\n---\n", "must be a mapping"),
        ("---\nname: x\r\ndescription: d\r\n---\nbody\r\n", "CRLF"),
        (
            "---\nname: x\ndescription: d\nname: y\n---\nbody\n",
            "duplicate mapping key",
        ),
        ("---\nname: [unclosed\n---\nbody\n", "YAML syntax error"),
    ],
)
def test_split_refuses_the_bad_shapes(text: str, fragment: str) -> None:
    data, body, issues = split_frontmatter(text, source="config/skills/x/SKILL.md")
    assert data is None
    assert body == ""
    assert any(fragment in i.message for i in issues), messages(issues)
    assert all(i.level == "error" for i in issues)


def test_yaml_error_line_points_at_the_file_not_the_block() -> None:
    # The opening fence is line 1, so the block's line 1 is the file's line 2:
    # an unpadded parse would report 2 and send the operator to the fence.
    text = "---\nname: [unclosed\n---\nbody\n"
    _data, _body, issues = split_frontmatter(text, source="config/skills/x/SKILL.md")
    assert issues and issues[0].source.endswith("SKILL.md:2")


def test_split_allows_a_blank_line_after_the_opening_fence() -> None:
    data, body, issues = split_frontmatter(
        "---\n\nname: x\ndescription: d\n---\nbody\n", source="s"
    )
    assert issues == []
    assert data is not None and data["name"] == "x"
    assert body == "body"


# ---------------------------------------------------------------------------
# read_resource_file: the file-level rules (shared with agents/, T10.1)
# ---------------------------------------------------------------------------


def test_missing_file_is_a_named_read_failure(tmp_path: Path) -> None:
    _raw, data, body, issues = read_resource_file(
        tmp_path / "gone.md", source="config/skills/gone/SKILL.md"
    )
    assert data is None and body == ""
    assert any("cannot read file" in i.message for i in issues)


def test_directory_instead_of_file_is_a_read_failure(tmp_path: Path) -> None:
    (tmp_path / SKILL_FILENAME).mkdir()
    _raw, _data, _body, issues = read_resource_file(
        tmp_path / SKILL_FILENAME, source="s"
    )
    assert any("cannot read file" in i.message for i in issues)


def test_non_utf8_is_reported_with_its_byte_offset(tmp_path: Path) -> None:
    path = tmp_path / SKILL_FILENAME
    # Byte 10 is the first undecodable one: `---` + newline + `name:` + space.
    # The offset is what makes "this file is not text" a fixable report.
    path.write_bytes(b"---\nname: \xff\xfe\n---\nbody\n")
    _raw, _data, _body, issues = read_resource_file(path, source="config/x/SKILL.md")
    assert any("not valid UTF-8 at byte 10" in i.message for i in issues)


def padded_skill(total: int) -> str:
    """A valid skill padded with YAML comments to exactly ``total`` bytes.

    Comments are the only legitimate way to grow a file without growing a body
    past its own (smaller) cap — which is exactly the point of the two bounds.
    """
    head = "---\nname: x\ndescription: d\n"
    tail = "---\nbody\n"
    pad_length = total - len(head) - len(tail)
    assert pad_length >= 3
    text = head + "# " + "p" * (pad_length - 3) + "\n" + tail
    assert len(text.encode("utf-8")) == total
    return text


@pytest.mark.parametrize(("delta", "refused"), [(-1, False), (0, False), (1, True)])
def test_read_bound_is_enforced_while_reading(
    tmp_path: Path, delta: int, refused: bool
) -> None:
    # At the bound the file still parses; one byte over it is refused before any
    # of its content is trusted — and the bound came from the read itself, not
    # from a stat the file could have outgrown.
    path = tmp_path / SKILL_FILENAME
    path.write_text(padded_skill(MAX_RESOURCE_FILE_BYTES + delta), encoding="utf-8")
    _raw, data, _body, issues = read_resource_file(path, source="config/x/SKILL.md")
    assert (data is None) is refused
    assert any("read bound" in i.message for i in issues) is refused


# ---------------------------------------------------------------------------
# is_skill_slug
# ---------------------------------------------------------------------------


# ``double--hyphen`` is legal: SlugStr forbids ``_`` (so an MCP server slug can
# never make ``mcp__<server>__<tool>`` ambiguous) but says nothing about runs of
# hyphens, and this module does not add a stricter rule than the schema's.
@pytest.mark.parametrize(
    "value", ["summarize-file", "a", "pdf-notes", "double--hyphen", "x" * 64]
)
def test_valid_slugs(value: str) -> None:
    assert is_skill_slug(value)


@pytest.mark.parametrize(
    "value",
    [
        "",
        "Foo",
        "my_skill",
        "-leading",
        "trailing-",
        "x" * 65,
        "a.b",
        " spaced ",
        "中文",
        None,
        7,
    ],
)
def test_invalid_slugs(value: object) -> None:
    assert not is_skill_slug(value)


# ---------------------------------------------------------------------------
# parse_skill_file: fields + identity + body
# ---------------------------------------------------------------------------


def test_parses_a_good_skill_into_a_doc(tmp_path: Path) -> None:
    path = write_skill(tmp_path, "alpha", GOOD)
    doc, issues = parse_skill_file(path, source="config/skills/alpha/SKILL.md")
    assert issues == []
    assert doc is not None
    assert (doc.slug, doc.source) == ("alpha", "config/skills/alpha/SKILL.md")
    assert doc.directory == path.parent
    # T9.2 reads provenance off this (§5's `<root>/<slug>/SKILL.md` layout)
    assert doc.root == tmp_path
    assert doc.content_sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
    assert doc.body.startswith("# Alpha")
    assert doc.body_bytes == len(doc.body.encode("utf-8"))
    fm: SkillFrontmatter = doc.frontmatter
    assert fm.description == "does a thing"
    assert fm.allowed_tools == ["read_file"]
    assert fm.when_to_use is None and fm.model is None and fm.version is None


def test_hash_is_of_the_file_not_of_the_body(tmp_path: Path) -> None:
    # A comment change moves the hash and leaves the body alone. That is the
    # intended answer to "which skill did this run use": the reviewed unit is the
    # file, so this is an over-report rather than a blind spot.
    first = write_skill(tmp_path / "a", "alpha", GOOD)
    second = write_skill(
        tmp_path / "b", "alpha", GOOD.replace("---\n", "---\n# a comment\n", 1)
    )
    assert second != first  # two trees, same slug, different bytes
    doc_a, issues_a = parse_skill_file(first, source="config/skills/alpha/SKILL.md")
    doc_b, issues_b = parse_skill_file(second, source="config/skills/alpha/SKILL.md")
    assert issues_a == [] and issues_b == []
    assert doc_a is not None and doc_b is not None
    assert doc_a.body == doc_b.body
    assert doc_a.content_sha256 != doc_b.content_sha256
    assert len(doc_a.content_sha256) == 64


def test_optional_fields_round_trip(tmp_path: Path) -> None:
    path = write_skill(
        tmp_path,
        "beta",
        "---\nname: beta\ndescription: d\nwhen_to_use: 需要摘要时\n"
        "model: some-model\nversion: 1.2.3\n---\nbody\n",
    )
    doc, issues = parse_skill_file(path, source="s")
    assert issues == [] and doc is not None
    assert doc.frontmatter.when_to_use == "需要摘要时"
    assert doc.frontmatter.model == "some-model"
    assert doc.frontmatter.version == "1.2.3"


@pytest.mark.parametrize(
    ("frontmatter", "path", "fragment"),
    [
        ("description: d\n", "name", "Field required"),
        ("name: alpha\n", "description", "Field required"),
        ("name: alpha\ndescription: d\nauthor: someone\n", "author", "Extra inputs"),
        ('name: alpha\ndescription: " "\n', "description", "at least 1 character"),
        ("name: alpha\ndescription:\n", "description", "valid string"),
        (
            "name: alpha\ndescription: d\nallowed_tools: read_file\n",
            "allowed_tools",
            "valid list",
        ),
        (
            "name: alpha\ndescription: d\nallowed_tools: [7]\n",
            "allowed_tools[0]",
            "valid string",
        ),
        ("name: ALPHA\ndescription: d\n", "name", "match pattern"),
        ("name: alpha\ndescription: d\nversion: 1.0\n", "version", "valid string"),
    ],
)
def test_field_rules_report_their_own_path(
    tmp_path: Path, frontmatter: str, path: str, fragment: str
) -> None:
    file_path = write_skill(tmp_path, "alpha", f"---\n{frontmatter}---\n\nbody\n")
    doc, issues = parse_skill_file(file_path, source="config/skills/alpha/SKILL.md")
    assert doc is None, "a document that fails validation has no row"
    assert any(i.path == path and fragment in i.message for i in issues), messages(
        issues
    )


def test_bad_directory_name_is_named_as_such(tmp_path: Path) -> None:
    # The frontmatter's own name is legal and different; reporting the mismatch
    # would hide the real mistake, which is the directory.
    path = write_skill(
        tmp_path,
        "My_Skill",
        "---\nname: my-skill\ndescription: d\n---\nbody\n",
    )
    doc, issues = parse_skill_file(path, source="config/skills/My_Skill/SKILL.md")
    assert doc is None
    assert any("is not a valid slug" in i.message for i in issues)
    assert not any("does not match" in i.message for i in issues)


def test_name_must_equal_the_directory(tmp_path: Path) -> None:
    path = write_skill(tmp_path, "alpha", GOOD.replace("name: alpha", "name: gamma"))
    doc, issues = parse_skill_file(path, source="config/skills/alpha/SKILL.md")
    assert doc is None
    hit = [i for i in issues if "does not match" in i.message]
    assert len(hit) == 1
    assert hit[0].path == "name"
    assert "'gamma'" in hit[0].message and "'alpha'" in hit[0].message


def test_empty_body_is_refused(tmp_path: Path) -> None:
    path = write_skill(tmp_path, "alpha", "---\nname: alpha\ndescription: d\n---\n\n\n")
    doc, issues = parse_skill_file(path, source="s")
    assert doc is None
    assert any(i.path == "body" and "empty" in i.message for i in issues)


@pytest.mark.parametrize(("delta", "refused"), [(-1, False), (0, False), (1, True)])
def test_body_bound_is_bytes_and_is_exact(
    tmp_path: Path, delta: int, refused: bool
) -> None:
    body = "a" * (MAX_SKILL_BODY_BYTES + delta)
    path = write_skill(
        tmp_path, "alpha", f"---\nname: alpha\ndescription: d\n---\n{body}\n"
    )
    doc, issues = parse_skill_file(path, source="config/skills/alpha/SKILL.md")
    assert (doc is None) is refused
    assert any("over the" in i.message for i in issues) is refused


def test_body_bound_counts_bytes_not_characters(tmp_path: Path) -> None:
    # A CJK body is the same number of characters at three times the bytes, and
    # the bound measures what the tool result carries: bytes.
    chars = MAX_SKILL_BODY_BYTES // 3
    path = write_skill(
        tmp_path,
        "alpha",
        f"---\nname: alpha\ndescription: d\n---\n{'文' * chars}\n",
    )
    doc, issues = parse_skill_file(path, source="s")
    assert issues == [] and doc is not None
    assert doc.body_bytes <= MAX_SKILL_BODY_BYTES < chars * 4


def test_findings_never_carry_an_absolute_path(tmp_path: Path) -> None:
    # §4's `source` shape + the repo's privacy rule: the caller supplies the
    # display path, and nothing here falls back to str(path).
    path = write_skill(tmp_path, "alpha", "---\nname: gamma\ndescription: d\n---\nb\n")
    _doc, issues = parse_skill_file(path, source="config/skills/alpha/SKILL.md")
    assert issues
    for issue in issues:
        assert issue.source == "config/skills/alpha/SKILL.md"
        assert str(tmp_path) not in issue.source + issue.message


# ---------------------------------------------------------------------------
# scan_skills: the tree rules
# ---------------------------------------------------------------------------


def test_clean_root_returns_docs_sorted_by_slug(tmp_path: Path) -> None:
    for slug in ("zulu", "alpha", "mike"):
        write_skill(tmp_path, slug, GOOD.replace("name: alpha", f"name: {slug}"))
    docs, issues = scan_skills([tmp_path], display=display_under(tmp_path))
    assert issues == []
    assert [d.slug for d in docs] == ["alpha", "mike", "zulu"]
    assert all(isinstance(d, SkillDoc) for d in docs)
    # the display path is what a finding and a dump row will cite
    assert [d.source for d in docs] == [
        f"config/skills/{s}/{SKILL_FILENAME}" for s in ("alpha", "mike", "zulu")
    ]


def test_missing_root_is_not_a_finding(tmp_path: Path) -> None:
    docs, issues = scan_skills([tmp_path / "skills"], display=display_under(tmp_path))
    assert docs == [] and issues == []


def test_root_that_is_a_file_is_a_finding(tmp_path: Path) -> None:
    root = tmp_path / "skills"
    root.write_text("i am not a directory\n", encoding="utf-8")
    docs, issues = scan_skills([root], display=display_under(tmp_path))
    assert docs == []
    assert any("not a directory" in i.message for i in issues)
    assert issues[0].source == "config/skills/skills"


def test_stray_file_in_a_skills_root_is_a_finding(tmp_path: Path) -> None:
    write_skill(tmp_path, "alpha", GOOD)
    (tmp_path / "notes.md").write_text("---\nname: notes\n---\n", encoding="utf-8")
    docs, issues = scan_skills([tmp_path], display=display_under(tmp_path))
    assert [d.slug for d in docs] == ["alpha"]
    assert any("is read by nothing" in i.message for i in issues)
    assert issues[0].source == "config/skills/notes.md"


def test_directory_without_skill_md_is_a_finding(tmp_path: Path) -> None:
    directory = tmp_path / "alpha"
    directory.mkdir()
    (directory / "skill.md").write_text(GOOD, encoding="utf-8")
    docs, issues = scan_skills([tmp_path], display=display_under(tmp_path))
    assert docs == []
    hit = [i for i in issues if "has no SKILL.md" in i.message]
    assert len(hit) == 1
    assert "case-sensitive" in hit[0].message
    # the operator is told the exact file to create
    assert hit[0].source == f"config/skills/alpha/{SKILL_FILENAME}"


def test_nested_skill_directory_is_not_walked(tmp_path: Path) -> None:
    write_skill(
        tmp_path / "alpha", "nested", GOOD.replace("name: alpha", "name: nested")
    )
    docs, issues = scan_skills([tmp_path], display=display_under(tmp_path))
    assert docs == []
    assert any("has no SKILL.md" in i.message for i in issues)


def test_dot_entries_are_skipped(tmp_path: Path) -> None:
    (tmp_path / ".gitkeep").write_text("", encoding="utf-8")
    (tmp_path / ".hidden").mkdir()
    docs, issues = scan_skills([tmp_path], display=display_under(tmp_path))
    assert docs == [] and issues == []


def test_duplicate_slug_across_roots_is_an_error(tmp_path: Path) -> None:
    # The case T9.2 brings: an operator skill and a plugin skill claiming one
    # address. Which body `skill_load` would return is otherwise walk order.
    operator = tmp_path / "skills"
    plugin = tmp_path / "plugins" / "pdf" / "skills"
    write_skill(operator, "pdf-notes", good_skill("pdf-notes"))
    write_skill(plugin, "pdf-notes", good_skill("pdf-notes", "plugin copy"))
    docs, issues = scan_skills(
        [operator, plugin],
        display=lambda path: "config/" + path.relative_to(tmp_path).as_posix(),
    )
    assert [d.slug for d in docs] == ["pdf-notes"], "the first claimer keeps the slug"
    assert docs[0].frontmatter.description == "does a thing"
    hits = [i for i in issues if "already claimed" in i.message]
    assert len(hits) == 1
    assert hits[0].path == "name"
    assert hits[0].source == "config/plugins/pdf/skills/pdf-notes/SKILL.md"
    assert "config/skills/pdf-notes/SKILL.md" in hits[0].message


def test_one_broken_skill_does_not_hide_the_others(tmp_path: Path) -> None:
    write_skill(tmp_path, "good", good_skill("good"))
    write_skill(tmp_path, "bad", "---\nname: bad\n---\nbody\n")
    write_skill(tmp_path, "worse", "no fence here\n")
    docs, issues = scan_skills([tmp_path], display=display_under(tmp_path))
    assert [d.slug for d in docs] == ["good"]
    assert len(issues) == 2
    assert all(i.source.startswith("config/skills/") for i in issues)


# ---------------------------------------------------------------------------
# Guard: the fence has one author
# ---------------------------------------------------------------------------

#: The closing-fence literal, as it must appear in source to *split* on it.
FENCE_LITERAL = "\\n---\\n"


def test_no_second_frontmatter_splitter_exists() -> None:
    """``app/`` may not grow another frontmatter parser.

    Before T9.1 the fence was implemented inside ``app.config.check`` while the
    models lived in ``app.config.schema`` and the loader had its own YAML stage —
    three places that each had an opinion about what ``---`` means. The audit
    surface and T9.2's boot surface must report *the same* verdict about the same
    file, which only holds while one function splits it. When T10.1 parsed
    ``agents/*.md`` it imports :func:`read_resource_file`; this case is what
    makes "and also copy the splitting code" fail a test instead of a review.
    """
    app_dir = Path(frontmatter_module.__file__).parent.parent
    owners = sorted(
        str(path.relative_to(app_dir))
        for path in app_dir.rglob("*.py")
        if FENCE_LITERAL in path.read_text(encoding="utf-8")
    )
    assert owners == ["skills/frontmatter.py"]


# ---------------------------------------------------------------------------
# The constants' compatibility (why each number is that number)
# ---------------------------------------------------------------------------


def test_body_bound_leaves_room_in_a_tool_result() -> None:
    # A skill that passes this check must fit the tool that serves it: the
    # shipped default result budget, with ≥4× headroom for the <untrusted>
    # wrapper and the companion-file listing T9.3 appends.
    assert MAX_SKILL_BODY_BYTES * 4 <= ToolDefaults().max_result_bytes
    assert MAX_SKILL_BODY_BYTES < MAX_RESOURCE_FILE_BYTES
