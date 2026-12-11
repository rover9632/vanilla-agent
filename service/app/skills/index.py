"""The skill index: which skills one snapshot carries (docs/plan.md T9.2, §4).

§4's sketch has one line for this object — ``skills: SkillIndex  # slug → 元数据 +
正文路径 + 内容 hash`` — and this module is that line, with three decisions worth
stating:

- **the index is a snapshot field, not a request-path scan.** Before T9.2 the
  audit surface (:mod:`app.config.check`) and ``GET /capabilities`` each re-read
  ``config/skills/`` whenever they were asked, so the capability list a user saw
  could describe files the running snapshot had never been assembled from — and
  an in-flight run's skills could change underneath it (invariant #6, §3). Now the
  scan happens once, inside :func:`app.config.snapshot.assemble_snapshot`, and
  every consumer reads the same tuple. That is also what makes a reload the only
  way a skill changes for a live process, and what keeps ``ContextBuilder`` free of
  I/O when T9.3 feeds it this index (architecture §6.4).
- **a bad skill refuses the snapshot.** The findings :func:`app.skills.frontmatter.scan_skills`
  produces are §4-shaped, and errors are handed to the same
  ``ConfigLoadError`` gate as a bad ``tools.yaml`` — "the config tree is wrong"
  has one meaning here (ADR-015). The alternative, skipping the broken skill and
  booting, would make a typo silently shrink the capability surface, which is the
  failure mode §4's "absent must not be silently different from empty" exists to
  prevent. Reload keeps the previous snapshot when this refuses, so a bad edit is
  recoverable by fixing the file rather than by rolling the service back.
- **provenance travels with the entry.** ``config/skills`` and
  ``config/plugins/<p>/skills`` are both scanned (enabled plugins only — §5/ADR-011:
  ``enabled`` assembles, ``trusted`` only gates in-process Python), and a report row
  must be able to say which of the two authored a skill. ``origin`` is that answer,
  spelled with :func:`app.config.merge.plugin_label` so the same label serves rules,
  hooks, MCP servers and now resources. Which *file* the skill came from is not
  duplicated here: :attr:`SkillDoc.source` already carries the §4 display path.

Not here: **what a skill may reference**. ``allowed_tools`` membership and
``model ∈ allowed_models`` are facts about the whole generation, not about this field,
so they are :mod:`app.config.refs`' business, run by
:meth:`app.config.snapshot.ConfigSnapshot.validate` on the boot path (T9.4) — an index
that also judged them would be a second author of "is this skill runnable here", with a
different answer available to whoever forgot to call the validator. The prompt-shaped
index section is T9.3's; this object only answers "which skills exist, with what bytes".
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from app.config.issue import ConfigIssue
from app.config.loader import display_name, resolve_repo_relative
from app.config.merge import plugin_label
from app.config.schema import PluginsConfig
from app.skills.frontmatter import SkillDoc, scan_skills

__all__ = [
    "OPERATOR_ORIGIN",
    "SkillEntry",
    "SkillIndex",
    "scan_skill_index",
]

#: :attr:`SkillEntry.origin` for the operator's own tree (§5's ``config/skills``).
#: Plugin entries label ``plugin:<name>`` through
#: :func:`app.config.merge.plugin_label`, the same vocabulary rules/hooks/MCP
#: servers already use for provenance.
OPERATOR_ORIGIN: Final = "operator"


@dataclass(frozen=True)
class SkillEntry:
    """One indexed skill: the parsed document plus who contributed it.

    The document is embedded rather than flattened on purpose: the frontmatter is
    the list of what a skill declares, and copying its fields out here would make
    ``SkillFrontmatter`` and this record two answers to the same question — the
    drift starts the day someone adds a field to one of them.
    """

    doc: SkillDoc
    origin: str


@dataclass(frozen=True)
class SkillIndex:
    """The skills one snapshot was assembled with, ordered by slug.

    Frozen with a tuple inside, like every other part of
    :class:`app.config.snapshot.ConfigSnapshot`: a replaced snapshot stays
    perfectly usable by whoever still references it, so the bodies an in-flight run
    reads are the ones it was born with (invariant #6).

    One containment rule travels with it: :attr:`SkillDoc.directory` and
    :attr:`SkillDoc.root` are absolute paths for the benefit of whoever touches the
    filesystem (T9.3 lists companion files from them) and must never reach prompt
    text or an API response — the same §8 boundary that keeps host facts out of the
    context, which is why every display-facing consumer reads
    :attr:`SkillDoc.source` instead.
    """

    entries: tuple[SkillEntry, ...] = ()

    def __post_init__(self) -> None:
        """Order and uniqueness are structure, not presentation.

        The index is a section of the system prompt (T9.3, architecture §6.4), so
        an order that came from a filesystem walk would make two boots of one
        configuration render different bytes; and one slug addressing two
        documents is the ambiguity :func:`app.skills.frontmatter.scan_skills`
        already refuses. Both are cheap to assert here, which is why no consumer
        has to defend against them.
        """
        slugs = [entry.doc.slug for entry in self.entries]
        if slugs != sorted(slugs):
            raise ValueError(
                "SkillIndex entries must be ordered by slug — the prompt section "
                "and the dump rows are both derived from this order"
            )
        dupes = sorted({slug for slug in slugs if slugs.count(slug) > 1})
        if dupes:
            raise ValueError(f"SkillIndex holds one slug twice: {', '.join(dupes)}")

    @property
    def slugs(self) -> tuple[str, ...]:
        return tuple(entry.doc.slug for entry in self.entries)

    def get(self, slug: str) -> SkillEntry | None:
        """Look one skill up.

        Linear on purpose: this is a handful of entries read once per tool call,
        and a dict would be a second copy of the same truth that a
        :meth:`dataclasses.replace` of ``entries`` could leave stale.
        """
        for entry in self.entries:
            if entry.doc.slug == slug:
                return entry
        return None

    def __len__(self) -> int:
        return len(self.entries)

    def __iter__(self) -> Iterator[SkillEntry]:
        return iter(self.entries)


def _roots(
    *, config_dir: Path, repo_root: Path, plugins: PluginsConfig
) -> Sequence[tuple[Path, str]]:
    """Where skills live: the operator tree, then each enabled plugin's.

    Plugin paths come from ``plugins.yaml`` and are already normalized and proven
    to stay inside ``config/`` by the loader (T1.2's ``resolve_repo_relative`` +
    ``path_within``, re-applied to overlays in T1.4) —
    this function runs on the assembled model, so re-checking containment would be
    a second authority on a rule that already refused the load. A missing
    directory contributes nothing rather than a finding: ``config/skills`` itself
    is optional (§5), and "plugin directory does not exist" is config-check's
    existing error (T1.6), not something the index should shout about twice.
    """
    # First label wins a tie, and the operator tree is always first: a plugin whose
    # path *is* ``config`` (legal per the loader, silly per §5) must not be scanned
    # twice, or every operator skill would collide with itself and the whole tree
    # would refuse to assemble over a path that names nothing new.
    roots: dict[Path, str] = {config_dir / "skills": OPERATOR_ORIGIN}
    for plugin in plugins.plugins:
        if not plugin.enabled:
            continue  # ADR-011: `enabled` assembles, `trusted` gates Python only
        directory = Path(resolve_repo_relative(repo_root, plugin.path))
        roots.setdefault(directory / "skills", plugin_label(plugin.name))
    return list(roots.items())


def scan_skill_index(
    *, config_dir: Path, repo_root: Path, plugins: PluginsConfig
) -> tuple[SkillIndex, list[ConfigIssue]]:
    """Build the index for one assembly (§4's ``skills`` field).

    Synchronous filesystem work: called from
    :func:`app.config.snapshot.assemble_snapshot`, which
    :func:`app.config.snapshot.load_config` runs in a worker thread so a reload
    never blocks the one event loop (ADR-014).
    """
    roots = _roots(config_dir=config_dir, repo_root=repo_root, plugins=plugins)
    docs, issues = scan_skills(
        [root for root, _ in roots],
        display=lambda path: display_name(path, config_dir, repo_root),
    )
    # ``SkillDoc.root`` is the root the document was found under, so provenance is
    # a lookup rather than a path-shape guess.
    labels = dict(roots)
    # A KeyError here would mean scan_skills returned a document from a root it was
    # not given — a programming error, not a config finding, so it is allowed to
    # speak loudly rather than label the entry with a guess.
    return (
        SkillIndex(
            entries=tuple(SkillEntry(doc=doc, origin=labels[doc.root]) for doc in docs)
        ),
        issues,
    )
