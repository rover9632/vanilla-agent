"""The ``SKILL.md`` grammar (docs/plan.md T9.1, ADR-008, §5).

The field shapes already have an owner. :class:`app.config.schema.SkillFrontmatter`
(T1.1) says which keys are required, what type each one is, how long it may be,
and that an unknown key is an error. What a pydantic model cannot say is
everything that needs the *file* or the *tree* rather than a mapping, and those
rules are what lives here:

- **the fence** (:func:`split_frontmatter`, :func:`read_resource_file`) —
  ``---\\n<yaml>\\n---\\n<body>``. The YAML half runs through
  :func:`app.config.loader.parse_yaml_document`, so frontmatter inherits config's
  strictness: duplicate keys, a non-mapping document and a second document are
  errors. A fenced block is just as much config as the six documents are
  (ADR-015), and until now it was parsed by ``yaml.safe_load``, which let a
  doubled ``description:`` key pick a silent winner.
- **identity** (the slug rules in :func:`parse_skill_file`) — the *directory* is
  the address: ``skills/<slug>/SKILL.md`` (§5), and the slug is what a model
  types into ``skill_load``. ``name`` in the frontmatter is therefore a claim
  about that address, and this is where the claim gets checked against it. The
  directory is validated *first, before the file is opened*, and then the claim —
  both through the schema's own ``SlugStr`` (:func:`is_skill_slug`) rather than a
  second regex. The order is the substance: a folder named ``PDF`` would otherwise
  fail the model's ``name`` constraint and report a field problem for a directory
  mistake, and ``My_Skill`` with ``name: my-skill`` would report a mismatch when
  the actionable half is the folder.
- **size** (:data:`MAX_RESOURCE_FILE_BYTES`, :data:`MAX_SKILL_BODY_BYTES`) — two
  bounds, because two things go wrong. The read bound is what keeps a boot scan
  (T9.2 reads every SKILL.md into the snapshot) from being held hostage by a
  10 GB file, and it is enforced *while* reading rather than by ``stat`` before
  it: a path's size can change between the two calls, and a fifo has no size.
  The body bound is about the prompt: a body is injected as ``skill_load``'s
  result, and 16 KiB leaves a legitimate skill at least 4× the shipped default
  ``max_result_bytes`` (64 KiB, ``config/tools.yaml``) of room for the
  ``<untrusted>`` wrapper and the companion-file listing T9.3 appends — so a
  skill that passes this check can never be silently truncated by the tool that
  serves it. 16 KiB is also ~5.5k CJK characters, well past any procedure worth
  injecting whole.
- **one slug, one document** (:func:`scan_skills`) — a slug has exactly one
  winner *across the roots being scanned*, not per directory. Within one root a
  collision is unreachable (two directories cannot share a name, and the
  case-variant pair ``Foo``/``foo`` is caught by the slug rule first); the rule
  exists for the multi-root case T9.2 brings, where ``config/skills/pdf`` and an
  enabled plugin's ``skills/pdf`` would otherwise resolve to whichever directory
  the filesystem happened to walk first. That is a silent capability swap on
  reload, which is the one thing reviewable config (ADR-015) exists to prevent.
  So :func:`scan_skills` takes roots precisely so this rule has one author — and
  it returns documents sorted by slug, because the skill index is a section of
  the system prompt (architecture §6.4) and an index ordered by ``glob`` would
  make two boots of one configuration render different prompt bytes.

Not here, on purpose: **reference integrity**. ``allowed_tools`` naming a tool
that ``tools.yaml`` disables, or ``model`` outside ``allowed_models``, needs the
assembled snapshot — so that judgement belongs to :mod:`app.config.refs`, which
:meth:`app.config.snapshot.ConfigSnapshot.validate` calls on the boot path since T9.4
(one grammar for both audiences, no re-derivation here). Everything in this module is answerable from
the file tree alone, which is what lets the same functions serve config-check,
``/capabilities`` and T9.2's index without any of them owning a rule the others
merely restate.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from app.config.issue import ConfigIssue
from app.config.loader import parse_yaml_document, validate_model
from app.config.schema import SkillFrontmatter, is_slug

__all__ = [
    "MAX_RESOURCE_FILE_BYTES",
    "MAX_SKILL_BODY_BYTES",
    "SKILL_FILENAME",
    "SkillDoc",
    "is_skill_slug",
    "parse_skill_file",
    "read_resource_file",
    "scan_skills",
    "split_frontmatter",
]

#: The one file that makes a directory a skill. The name is exact and
#: case-sensitive: ``skill.md`` is a file nobody reads, which is why
#: :func:`scan_skills` reports a directory that lacks this one rather than
#: walking past it.
SKILL_FILENAME: Final = "SKILL.md"

#: Read bound for any config *resource* file — skills and (since T10.1) agents both
#: come through :func:`read_resource_file`, which is why the name is not
#: skill-specific. The frontmatter gets the difference between this and the body
#: bound (:data:`MAX_SKILL_BODY_BYTES` here, ``MAX_AGENT_BODY_BYTES`` in
#: :mod:`app.subagents.defs`), and is bounded field-by-field in
#: ``app/config/schema.py`` besides.
MAX_RESOURCE_FILE_BYTES: Final = 64 * 1024

#: Body bound — the injected quantity. See the module docstring for the
#: ``max_result_bytes`` arithmetic this is pinned against.
MAX_SKILL_BODY_BYTES: Final = 16 * 1024

_FENCE: Final = "---\n"
_FENCE_CLOSE: Final = "\n---\n"


@dataclass(frozen=True)
class SkillDoc:
    """One parsed, validated ``SKILL.md``.

    Carries the *body* as well as the frontmatter, and that is the shape T9.2
    wants: :class:`app.skills.index.SkillIndex` holds these, so ``skill_load``
    serves the body its snapshot was born with instead of re-reading the file — a
    mid-run edit then cannot change what an in-flight run sees (invariant #6, §3),
    and no scan happens on the request path (architecture §6.4's zero-I/O rule for
    rendering). ``source`` is the §4 display path of this file, kept because a
    finding and a dump row must both be able to say where a skill came from.

    ``content_sha256`` is the hash of the **file as read**, not of the body: the
    reviewed unit is the file (that is what a commit changes), so editing a
    comment moves it too — which is the honest answer to "which skill did this run
    use", not an over-report. It is computed from the same bytes as the body
    rather than by re-reading, because a second read could see a different file
    and then the hash and the body would disagree about which document they
    describe.
    """

    slug: str
    source: str
    directory: Path
    #: The scanned skills root this document lives under (``<root>/<slug>/
    #: SKILL.md``). Carried because provenance is a *fact about the scan*, not
    #: something a consumer should re-derive from path shapes: T9.2 labels an
    #: index entry ``operator`` or ``plugin:<name>`` by matching this, and a
    #: prefix heuristic would break the day one plugin's tree nests inside
    #: another.
    root: Path
    frontmatter: SkillFrontmatter
    body: str
    content_sha256: str

    @property
    def body_bytes(self) -> int:
        """What the bound measures: UTF-8 bytes, the unit every other cap here
        uses (``max_result_bytes``, ``max_response_bytes``)."""
        return len(self.body.encode("utf-8"))


def is_skill_slug(value: object) -> bool:
    """Whether ``value`` may be a skill slug (= a skill directory name).

    A named wrapper on :func:`app.config.schema.is_slug` rather than a second
    implementation: ``SlugStr`` is already the type ``SkillFrontmatter.name`` is
    checked against, and the directory rule must be *the same rule* or the two
    halves of the identity check can disagree about what a legal name is. The
    wrapper exists because "is this directory a skill slug" is the question this
    module answers, and a caller reading ``is_skill_slug(directory.name)`` should
    not have to know that agent filenames ask the identical question of the
    identical type (T10.1 calls :func:`app.config.schema.is_slug` for that one).
    """
    return is_slug(value)


# ---------------------------------------------------------------------------
# The fence (shared: agents/*.md reads through here too, T10.1)
# ---------------------------------------------------------------------------


def split_frontmatter(
    text: str, *, source: str
) -> tuple[dict[str, Any] | None, str, list[ConfigIssue]]:
    """Split ``---\\n<yaml>\\n---\\n<body>`` into ``(mapping, body, issues)``.

    ``mapping`` is ``None`` whenever ``issues`` is non-empty, so a caller tests
    one thing. The pure-text half of :func:`read_resource_file`; separate
    because the fence rules are worth testing without a filesystem, and because a
    caller that already holds the text (a plugin that inlines a skill, T12.4)
    should not have to write it to disk to validate it.
    """
    if "\r\n" in text:
        return (
            None,
            "",
            [
                ConfigIssue.error(
                    source,
                    "",
                    "file uses CRLF line endings — these files use '\\n'; refusing "
                    "beats normalizing, because the body returned here would then "
                    "differ from the bytes T9.2 hashes",
                )
            ],
        )
    if not text.startswith(_FENCE):
        return (
            None,
            "",
            [
                ConfigIssue.error(
                    source, "", "missing YAML frontmatter (file must start with '---')"
                )
            ],
        )
    end = text.find(_FENCE_CLOSE, len(_FENCE) - 1)
    if end == -1:
        return (
            None,
            "",
            [ConfigIssue.error(source, "", "unterminated YAML frontmatter")],
        )
    # The leading newline is padding, not content: the block starts on the file's
    # second line (the opening fence is line 1), and ``parse_yaml_document``
    # reports ``source:<line>`` for a syntax error — unpadded, every YAML
    # complaint would point one line above where the operator should look.
    data, issues = parse_yaml_document("\n" + text[len(_FENCE) : end], source)
    if issues:
        return None, "", issues
    if data is None:
        return (
            None,
            "",
            [
                ConfigIssue.error(
                    source,
                    "",
                    "frontmatter is empty (no keys between the '---' fences)",
                )
            ],
        )
    # No "is it a mapping" branch: `parse_yaml_document` already refuses a
    # document whose top level is not a mapping, and restating that rule here
    # would only produce a second wording for one mistake.
    assert isinstance(data, dict)  # for the checker; the line above is why it holds
    # Only the fence's own newlines are trimmed. Indentation and blank lines
    # *inside* the body are Markdown content (a fenced code block, a list), and
    # rewriting them would be editing someone's procedure on its way to the
    # model.
    return data, text[end + len(_FENCE_CLOSE) :].strip("\n"), []


def read_resource_file(
    path: Path, *, source: str
) -> tuple[bytes | None, dict[str, Any] | None, str, list[ConfigIssue]]:
    """One read of one config *resource* file: bound → decode → fence.

    Returns ``(raw, mapping, body, issues)``; ``mapping`` is ``None`` whenever
    ``issues`` is non-empty, so a caller tests one thing. Single author on purpose
    — a skill and an agent document must not be able to disagree about what a
    too-large or undecodable file means, and the raw bytes come back alongside so
    a content hash describes exactly the bytes the body came from (skills hash them
    in :func:`parse_skill_file`; agents in :func:`app.subagents.defs.parse_agent_file`).

    Public since T10.1, when the agent grammar became its second consumer — and the
    bytes-carrying shape is the only one now, because the previous ``read_frontmatter_file``
    (same call minus ``raw``) lost its last caller when ``config-check`` stopped reading
    ``agents/*.md`` off disk. Two spellings of one read is how the two resources drift
    apart on what a too-large file means.
    """
    try:
        with path.open("rb") as handle:
            # N+1 rather than N: "is it over the bound" and "what are its bytes"
            # then come from one open() instead of a stat() the file may have
            # outgrown by the time we read it.
            raw = handle.read(MAX_RESOURCE_FILE_BYTES + 1)
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        return (
            None,
            None,
            "",
            [ConfigIssue.error(source, "", f"cannot read file ({reason})")],
        )
    if len(raw) > MAX_RESOURCE_FILE_BYTES:
        return (
            None,
            None,
            "",
            [
                ConfigIssue.error(
                    source,
                    "",
                    f"file is larger than the {MAX_RESOURCE_FILE_BYTES}-byte read "
                    "bound (§5: resources are reviewed text files, not storage)",
                )
            ],
        )
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        return (
            None,
            None,
            "",
            [
                ConfigIssue.error(
                    source,
                    "",
                    f"cannot read file (not valid UTF-8 at byte {exc.start})",
                )
            ],
        )
    data, body, issues = split_frontmatter(text, source=source)
    return raw, data, body, issues


# ---------------------------------------------------------------------------
# Skills: identity, size, conflict
# ---------------------------------------------------------------------------


def _directory_issue(slug: str, source: str) -> ConfigIssue:
    """The address itself is not a legal slug.

    Asked *before the file is opened*, and before the field model: a directory
    called ``PDF`` produces a ``SkillFrontmatter.name`` violation for the same
    mistake (the field is a ``SlugStr`` too), and "field 'name' does not match the
    pattern" sends the operator to edit the frontmatter of a file whose folder is
    the problem. One mistake, one finding, pointing at the half that is wrong.
    """
    return ConfigIssue.error(
        source,
        "",
        f"skill directory name {slug!r} is not a valid slug: lowercase letters, "
        "digits and inner hyphens, at most 64 characters "
        "(`skills/<slug>/SKILL.md`, §5)",
    )


def _name_claim_issue(
    frontmatter: SkillFrontmatter, slug: str, source: str
) -> ConfigIssue:
    """The frontmatter's ``name`` disagrees with the directory it sits in."""
    return ConfigIssue.error(
        source,
        "name",
        f"frontmatter name {frontmatter.name!r} does not match the directory slug "
        f"{slug!r} — the directory is the address a model types into `skill_load`, "
        "so one of the two is wrong",
    )


def parse_skill_file(
    path: Path, *, source: str
) -> tuple[SkillDoc | None, list[ConfigIssue]]:
    """Parse and validate one ``SKILL.md``: slug, fence, fields, body.

    One document, all of its file-level rules, no directory walking (that is
    :func:`scan_skills`). A failed rule yields no document *and* its finding: the
    identity is what a row would be keyed by, so a half-valid skill has no honest
    representation in an index or in ``/capabilities`` — refusing it is the
    whole answer. ``source`` is a required keyword because the obvious default,
    ``str(path)``, puts an absolute path into a finding and into a dump row:
    callers pass what :func:`app.config.loader.display_name` gives them.
    """
    slug = path.parent.name
    if not is_skill_slug(slug):
        # Before the read: the address is wrong, and no field of the document can
        # be trusted to mean anything until it is not.
        return None, [_directory_issue(slug, source)]
    raw, data, body, issues = read_resource_file(path, source=source)
    if data is None or raw is None:
        return None, issues
    frontmatter, model_issues = validate_model(SkillFrontmatter, data, source)
    if frontmatter is None:
        return None, model_issues
    if frontmatter.name != slug:
        return None, [_name_claim_issue(frontmatter, slug, source)]
    if not body:
        return (
            None,
            [
                ConfigIssue.error(
                    source,
                    "body",
                    "skill body is empty — the index would advertise a procedure "
                    "that loads as nothing (ADR-008)",
                )
            ],
        )
    doc = SkillDoc(
        slug=slug,
        source=source,
        directory=path.parent,
        # §5 fixes the layout as `<skills root>/<slug>/SKILL.md`, so the root is
        # the grandparent — not a guess a caller has to pass along and keep true.
        root=path.parent.parent,
        frontmatter=frontmatter,
        body=body,
        content_sha256=hashlib.sha256(raw).hexdigest(),
    )
    if doc.body_bytes > MAX_SKILL_BODY_BYTES:
        return (
            None,
            [
                ConfigIssue.error(
                    source,
                    "body",
                    f"skill body is {doc.body_bytes} bytes, over the "
                    f"{MAX_SKILL_BODY_BYTES}-byte bound: it is injected as a "
                    "`skill_load` result and must fit that tool's result budget "
                    "with room for its wrapper — move the long part into a "
                    "companion file (T9.3 lists them)",
                )
            ],
        )
    return doc, []


def scan_skills(
    roots: Sequence[Path], *, display: Callable[[Path], str]
) -> tuple[list[SkillDoc], list[ConfigIssue]]:
    """Parse every ``<root>/<slug>/SKILL.md`` under ``roots``, plus the tree rules.

    ``roots`` is plural for the collision rule's sake: config-check and
    ``/capabilities`` pass one root today (``config/skills``), while T9.2 and
    T12.4 pass that plus each enabled plugin's ``skills/``. A missing root is not
    a finding — shipping no skills at all is a legal deployment, and §4's "absent
    must not be silently different from empty" is a rule about the six documents,
    which the loader already reports on.
    """
    docs: dict[str, SkillDoc] = {}
    issues: list[ConfigIssue] = []
    for root in roots:
        if not root.exists():
            continue
        if not root.is_dir():
            issues.append(
                ConfigIssue.error(
                    display(root),
                    "",
                    f"{root.name!r} sits in the skills position but is not a "
                    "directory — skills live at `skills/<slug>/SKILL.md` (§5)",
                )
            )
            continue
        for entry in sorted(root.iterdir()):
            if entry.name.startswith("."):
                continue  # editor/VCS droppings; §5's roster exempts them too
            if not entry.is_dir():
                issues.append(
                    ConfigIssue.error(
                        display(entry),
                        "",
                        "a skill is a *directory* holding SKILL.md; a file here "
                        "is read by nothing (§5)",
                    )
                )
                continue
            skill_file = entry / SKILL_FILENAME
            if not skill_file.is_file():
                issues.append(
                    ConfigIssue.error(
                        display(skill_file),
                        "",
                        f"skill directory has no {SKILL_FILENAME} — the name is "
                        "exact and case-sensitive (not `skill.md`), and its "
                        "parent directory is the slug (§5)",
                    )
                )
                continue
            doc, file_issues = parse_skill_file(skill_file, source=display(skill_file))
            issues.extend(file_issues)
            if doc is None:
                continue
            claimed = docs.get(doc.slug)
            if claimed is not None:
                issues.append(
                    ConfigIssue.error(
                        doc.source,
                        "name",
                        f"slug {doc.slug!r} is already claimed by {claimed.source} "
                        "— one slug must resolve to one document, or which body "
                        "`skill_load` returns depends on scan order (§5)",
                    )
                )
                continue
            docs[doc.slug] = doc
    return [docs[slug] for slug in sorted(docs)], issues
