"""The ``agents/<name>.md`` grammar (docs/plan.md T10.1, ADR-008, §5).

The division of labour is M9's, restated for the second resource kind:

* :class:`app.config.schema.AgentFrontmatter` (T1.1) owns the FIELD vocabulary —
  which keys exist, that ``tools`` and ``exclude_tools`` are mutually exclusive,
  that ``permission_mode`` is one of four spellings, that every number is positive.
* :mod:`app.skills.frontmatter` (T9.1) owns the FENCE and the read bound, so this
  module calls :func:`~app.skills.frontmatter.read_resource_file` instead of writing
  a second splitter (a guard case in ``test_skills_frontmatter.py`` fails if anyone
  copies the closing-fence literal into another file).
* this module owns what only the *file* and its *directory* can answer: the address
  of an agent (its filename stem, §5's ``agents/<name>.md``), the two properties that
  make a body usable as a system prompt, and one-name-one-document across roots.
* NOT here: anything needing the assembled snapshot — a ``tools`` entry
  ``tools.yaml`` disables, a ``model`` outside ``allowed_models``, a
  ``permission_mode`` this deployment forbids, a budget past ``settings.limits``.
  Those are :func:`app.config.refs.agent_reference_issues`, called by
  :meth:`app.config.snapshot.ConfigSnapshot.validate` since T10.1, i.e. on the boot
  path (the same door T9.4 built for skills: "this generation does not exist" rather
  than "config-check is unhappy").

Why an agent definition is scanned at assembly time at all — skills needed it to
serve ``skill_load``, and agents have no equivalent loader: the reason is the run.
T10.2's ``task`` tool takes the body as the child's system prompt and the
``max_turns``/``timeout_s`` as the child's budget, and a child run outlives any
reload the parent survives. Reading those from a fresh ``open()`` at spawn time
would let a commit landing mid-run change what an in-flight parent's child *is*
(invariant #6, §3), and would also give the audit surface and the runtime two
strictness settings for the same file. One scan per assembly, one answer per
generation — which is what :mod:`app.subagents.index` hangs off ``ConfigSnapshot``.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from app.config.issue import ConfigIssue
from app.config.loader import validate_model
from app.config.schema import AgentFrontmatter, is_slug
from app.skills.frontmatter import read_resource_file

__all__ = [
    "AGENT_SUFFIX",
    "MAX_AGENT_BODY_BYTES",
    "AgentDoc",
    "parse_agent_file",
    "scan_agents",
]

#: The suffix that makes a file in ``agents/`` an agent. Exact and
#: case-sensitive, like ``SKILL_FILENAME``: ``Reader.MD`` is a file nothing
#: reads, and :func:`scan_agents` says so rather than walking past it.
AGENT_SUFFIX: Final = ".md"

#: Body bound — the *recurring* quantity, and the reason it is not
#: :data:`app.skills.frontmatter.MAX_SKILL_BODY_BYTES`.
#:
#: A skill body is paid once, as one ``skill_load`` result; an agent body is the
#: child run's system prompt and is therefore sent on **every** turn of that run
#: (T10.2), under a budget this project deliberately does not shrink per child.
#: 8 KiB ≈ 2k tokens, which keeps one oversized definition's recurring cost near
#: what one skill load costs once, and is still ~2.7k CJK characters — far past any
#: role description worth writing. Anchors: the shipped main persona is ~1.1 KiB
#: and the shipped example agent ~0.5 KiB, so this bound is ~7× the main agent's
#: own prompt rather than a number picked to be large. The file read bound
#: (64 KiB, shared) is 8× that; without a body bound it would be the only ceiling,
#: and "the only ceiling" is the shape T9.1's two-bound rule exists to avoid.
MAX_AGENT_BODY_BYTES: Final = 8 * 1024


@dataclass(frozen=True)
class AgentDoc:
    """One parsed, validated ``agents/<name>.md``.

    Carries the body for the same reason :class:`app.skills.frontmatter.SkillDoc`
    carries its own: the text becomes a prompt, and a prompt that is re-read on
    demand is a prompt that can change underneath an in-flight run (invariant #6).
    ``source`` is the §4 display path (never absolute — host paths do not reach
    prompt text or API responses, §8.6) and ``content_sha256` is the hash of the
    *whole file as read*, computed from the same bytes as the body rather than by a
    second ``open()``: the reviewed unit is the file, so editing a comment moves it
    too, which is the honest answer to "which definition did that child run use".

    Unlike ``SkillDoc`` there is no ``directory``: an agent owns exactly one file,
    so there is no subtree to list and no companion files to serve. The field that
    *is* kept is ``root`` — provenance is a fact about the scan, not a shape a
    consumer should infer from a path (a plugin's tree could nest inside another
    plugin's the day someone writes ``path: config/plugins/a``).
    """

    #: The address a ``task`` call names (= the filename stem, verified to be a
    #: slug before the file is even opened).
    name: str
    source: str
    #: The scanned ``agents`` root this document lives under (``<root>/<name>.md``).
    root: Path
    frontmatter: AgentFrontmatter
    body: str
    content_sha256: str

    @property
    def body_bytes(self) -> int:
        """What :data:`MAX_AGENT_BODY_BYTES` measures: UTF-8 bytes, the unit every
        other cap in the config layer uses."""
        return len(self.body.encode("utf-8"))


def _stem_issue(stem: str, source: str) -> ConfigIssue:
    """The address itself is not a legal agent name.

    Asked *before the file is opened* and before the field model, exactly as
    :func:`app.skills.frontmatter._directory_issue` does for a skill's directory:
    ``Reader.md`` would otherwise produce a ``name``-pattern violation (the field is
    a ``SlugStr`` too) and send the operator to edit frontmatter when the filename is
    the problem. One mistake, one finding, pointing at the half that is wrong.
    """
    return ConfigIssue.error(
        source,
        "",
        f"agent file name {stem!r} is not a valid agent name: lowercase letters, "
        "digits and inner hyphens, at most 64 characters (`agents/<name>.md`, §5)",
    )


def _name_claim_issue(
    frontmatter: AgentFrontmatter, stem: str, source: str
) -> ConfigIssue:
    """The frontmatter's ``name`` disagrees with the file it sits in."""
    return ConfigIssue.error(
        source,
        "name",
        f"frontmatter name {frontmatter.name!r} does not match the file name {stem!r} "
        "— the file name is the address a `task` call names (§5), so one of the two "
        "is wrong",
    )


def parse_agent_file(
    path: Path, *, source: str
) -> tuple[AgentDoc | None, list[ConfigIssue]]:
    """Parse and validate one ``agents/<name>.md``: stem, fence, fields, body.

    One document, all of its file-level rules, no directory walking (that is
    :func:`scan_agents`). A failed rule yields no document *and* its finding: the
    name is what an index entry and a ``task`` argument are keyed by, so a
    half-valid definition has no honest place in either — refusing it is the whole
    answer, and it is a tightening of T1.6's behaviour on purpose. Until T10.1 the
    audit surface reported a name mismatch *and still emitted the row*, because
    agents were only ever read by config-check and nothing was refused; now the row
    would be a ``/capabilities`` card and a dump line for a definition that
    cannot boot.

    ``source`` is a required keyword because the obvious default, ``str(path)``,
    would put an absolute path into a finding and into a dump row: callers pass
    what :func:`app.config.loader.display_name` gives them.
    """
    stem = path.stem
    if not is_slug(stem):
        # Before the read: the address is wrong, and no field of the document can be
        # trusted to mean anything until it is not.
        return None, [_stem_issue(stem, source)]
    raw, data, body, issues = read_resource_file(path, source=source)
    if data is None or raw is None:
        return None, issues
    frontmatter, model_issues = validate_model(AgentFrontmatter, data, source)
    if frontmatter is None:
        return None, model_issues
    if frontmatter.name != stem:
        return None, [_name_claim_issue(frontmatter, stem, source)]
    if not body:
        return (
            None,
            [
                ConfigIssue.error(
                    source,
                    "body",
                    "agent body is empty — the body IS this subagent's system prompt "
                    "(ADR-008), so a definition with no body defines nothing. "
                    "'Use the main persona' is a spawn-time choice (T10.2's "
                    "`persona=None`), not something a config file spells blank",
                )
            ],
        )
    doc = AgentDoc(
        name=stem,
        source=source,
        # §5 fixes the layout as `<agents root>/<name>.md`, so the root is the
        # parent — not a guess a caller has to pass along and keep true.
        root=path.parent,
        frontmatter=frontmatter,
        body=body,
        content_sha256=hashlib.sha256(raw).hexdigest(),
    )
    if doc.body_bytes > MAX_AGENT_BODY_BYTES:
        return (
            None,
            [
                ConfigIssue.error(
                    source,
                    "body",
                    f"agent body is {doc.body_bytes} bytes, over the "
                    f"{MAX_AGENT_BODY_BYTES}-byte bound: the body is the child run's "
                    "system prompt and is sent on EVERY turn of that run — cut it "
                    "down, or move the procedure into a skill body instead "
                    "(`skill_load` pays once)",
                )
            ],
        )
    return doc, []


def scan_agents(
    roots: Sequence[Path], *, display: Callable[[Path], str]
) -> tuple[list[AgentDoc], list[ConfigIssue]]:
    """Parse every ``<root>/<name>.md`` under ``roots``, plus the tree rules.

    ``roots`` is plural for the collision rule's sake: :mod:`app.subagents.index`
    passes ``config/agents`` plus each enabled plugin's ``agents/``, so one name
    claimed by two trees needs exactly one winner and one finding. The shape is
    :func:`app.skills.frontmatter.scan_skills` with the directory level removed —
    an agent is a file, a skill is a directory holding one — and the failure modes
    it reports are the analogous ones: the root being a file, a *directory* in the
    agents position, a file with the wrong suffix, and a name already taken.
    A missing root is not a finding: shipping no subagents at all is a legal
    deployment (§5's roster does not require the directory).

    Returns documents sorted by name, because the index they feed is a
    snapshot-derived view and an order that came from ``iterdir`` would make two
    boots of one configuration disagree about which agent is first.
    """
    docs: dict[str, AgentDoc] = {}
    issues: list[ConfigIssue] = []
    for root in roots:
        if not root.exists():
            continue
        if not root.is_dir():
            issues.append(
                ConfigIssue.error(
                    display(root),
                    "",
                    f"{root.name!r} sits in the agents position but is not a "
                    "directory — agents live at `agents/<name>.md` (§5)",
                )
            )
            continue
        for entry in sorted(root.iterdir()):
            if entry.name.startswith("."):
                continue  # editor/VCS droppings; §5's roster exempts them too
            if entry.is_dir():
                issues.append(
                    ConfigIssue.error(
                        display(entry),
                        "",
                        "an agent is a single `<name>.md` file in this directory; a "
                        "directory here is read by nothing (§5). Companion files "
                        "belong to a skill (`skills/<slug>/references/…`), not to an "
                        "agent",
                    )
                )
                continue
            if entry.suffix != AGENT_SUFFIX:
                issues.append(
                    ConfigIssue.error(
                        display(entry),
                        "",
                        f"'{entry.name}' is not an agent definition — only "
                        f"`<name>{AGENT_SUFFIX}` files are read from `agents/`, and "
                        "the suffix is exact and case-sensitive (§5)",
                    )
                )
                continue
            doc, file_issues = parse_agent_file(entry, source=display(entry))
            issues.extend(file_issues)
            if doc is None:
                continue
            claimed = docs.get(doc.name)
            if claimed is not None:
                issues.append(
                    ConfigIssue.error(
                        doc.source,
                        "name",
                        f"agent name {doc.name!r} is already claimed by "
                        f"{claimed.source} — one name must resolve to one definition, "
                        "or which body a `task` call spawns depends on scan order (§5)",
                    )
                )
                continue
            docs[doc.name] = doc
    return [docs[name] for name in sorted(docs)], issues
