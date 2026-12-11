"""The agent index: which subagent definitions one snapshot carries (docs/plan.md T10.1, §4).

§4's sketch is one line — ``agents: AgentIndex  # subagent 定义`` — and this module is
that line, with four decisions worth stating:

- **the index is a snapshot field, not a spawn-path read.** Before T10.1 the only
  reader of ``config/agents/`` was the audit surface (:mod:`app.config.check`), which
  re-walked the directory whenever it was asked; ``GET /capabilities`` listed rows for
  files the running snapshot had never been assembled from. Now the scan happens once,
  inside :func:`app.config.snapshot.assemble_snapshot`, and every consumer — the audit,
  the capability view, and T10.2's ``task`` tool — reads the same tuple. That is what
  makes "a reload is the only way a subagent changes" true for a live process, and what
  keeps the runtime free of I/O (architecture §6.4).
- **a bad agent refuses the snapshot**, through the same door as a bad skill (T9.2):
  the findings :func:`app.subagents.defs.scan_agents` produces are §4-shaped, and
  errors reach the same ``ConfigLoadError`` gate. Reference integrity is *not* here —
  a ``tools`` entry this generation disables is a fact about the whole snapshot, so it
  is :func:`app.config.refs.agent_reference_issues`' business, run by
  :meth:`app.config.snapshot.ConfigSnapshot.validate`. An index that also judged it
  would be a second author of "is this agent runnable", with a different answer
  available to whoever forgot to call the validator.
- **provenance travels with the entry**, spelled with
  :func:`app.config.merge.plugin_label` so the same vocabulary serves rules, hooks,
  MCP servers, skills and now agents; and the roots are deduplicated, because a plugin
  that declares ``path: config`` would otherwise claim every operator agent twice.
- **defaults are resolved, not restated.** :func:`resolve_agent` is the single place
  that turns "this field was omitted" into a concrete value, because that inheritance
  rule needs the snapshot and there must be exactly one owner of the answer to "what
  budget did this child actually get". It is a pure function of (entry, snapshot), so
  T10.2's spawn and a dump row cannot disagree, and no judgment lives in it: an agent
  that could not be honoured already refused the boot.

Not here: the child run itself. ``spawn.py`` (T10.2) and ``forward.py`` (T10.3) consume
this index; the tool that names it lives with the other builtins in
:mod:`app.tools.builtin`, because a tool's declaration belongs to the roster.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

from app.config.issue import ConfigIssue
from app.config.loader import display_name, resolve_repo_relative
from app.config.merge import plugin_label
from app.config.schema import AgentFrontmatter, PermissionMode, PluginsConfig
from app.subagents.defs import AgentDoc, scan_agents

if TYPE_CHECKING:
    from app.config.snapshot import ConfigSnapshot

__all__ = [
    "OPERATOR_ORIGIN",
    "AgentEntry",
    "AgentIndex",
    "ResolvedAgent",
    "resolve_agent",
    "scan_agent_index",
]

#: :attr:`AgentEntry.origin` for the operator's own tree (§5's ``config/agents``).
#: Plugin entries label ``plugin:<name>`` through
#: :func:`app.config.merge.plugin_label`, the same vocabulary rules/hooks/MCP
#: servers/skills already use for provenance.
OPERATOR_ORIGIN: Final = "operator"


@dataclass(frozen=True)
class AgentEntry:
    """One indexed definition: the parsed document plus who contributed it.

    The document is embedded rather than flattened, for the reason
    :class:`app.skills.index.SkillEntry` gives: copying the frontmatter fields out
    here would make ``AgentFrontmatter`` and this record two answers to the same
    question.
    """

    doc: AgentDoc
    origin: str


@dataclass(frozen=True)
class AgentIndex:
    """The subagent definitions one snapshot was assembled with, ordered by name.

    Frozen with a tuple inside, like every other part of
    :class:`app.config.snapshot.ConfigSnapshot`: a replaced snapshot stays perfectly
    usable by whoever still references it, so a child spawned by an in-flight parent
    is described by its parent's generation (invariant #6).

    :attr:`AgentDoc.root` is an absolute path for the benefit of whoever touches the
    filesystem and must never reach prompt text or an API response — display-facing
    consumers read :attr:`AgentDoc.source`, the same §8 boundary the skill index
    carries.
    """

    entries: tuple[AgentEntry, ...] = ()

    def __post_init__(self) -> None:
        """Order and uniqueness are structure, not presentation.

        The dump/report rows and (from T10.4) any UI listing of subagents are derived
        from this order, so an order that came from a filesystem walk would make two
        boots of one configuration report different bytes; and one name addressing two
        documents is the ambiguity :func:`app.subagents.defs.scan_agents` already
        refuses. Both are cheap to assert here, which is why no consumer has to defend
        against them.
        """
        names = [entry.doc.name for entry in self.entries]
        if names != sorted(names):
            raise ValueError(
                "AgentIndex entries must be ordered by name — the report rows and the "
                "`task` tool's refusal text are both derived from this order"
            )
        dupes = sorted({name for name in names if names.count(name) > 1})
        if dupes:
            raise ValueError(f"AgentIndex holds one name twice: {', '.join(dupes)}")

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(entry.doc.name for entry in self.entries)

    def get(self, name: str) -> AgentEntry | None:
        """Look one definition up.

        Linear on purpose, as in the skill index: this is a handful of entries read
        once per spawn, and a dict would be a second copy of the same truth that a
        :meth:`dataclasses.replace` of ``entries`` could leave stale.
        """
        for entry in self.entries:
            if entry.doc.name == name:
                return entry
        return None

    def __len__(self) -> int:
        return len(self.entries)

    def __iter__(self) -> Iterator[AgentEntry]:
        return iter(self.entries)


@dataclass(frozen=True)
class ResolvedAgent:
    """One definition with its inherited fields filled in — the shape T10.2 spawns from.

    Every field here is total: no ``None`` survives, so a caller cannot forget a
    default. ``tools`` is the one exception and the exception is meaningful — ``None``
    is "inherit the parent's surface", while ``tools: []`` (legal at the schema level,
    an empty list rather than a missing key) is the different claim "no tools at all":
    a child that only talks. Collapsing the two would make the deliberately mute
    definition indistinguishable from the unstated one, which is §4's absent-vs-empty
    rule in its exact form.

    ``body`` and ``content_sha256`` travel along because they belong to the same
    answer: the body is the child's system prompt (injected through
    ``ContextBuilder(persona=…)``), and the hash lets a run record *which* copy of a
    definition it used without a new column (§6's ``run.params_json``).
    """

    name: str
    source: str
    origin: str
    #: The child run's system prompt (ADR-008: the body is the prompt).
    body: str
    model: str
    permission_mode: PermissionMode
    max_turns: int
    timeout_s: float
    #: ``None`` = inherit; a set = exactly these names (still intersected with what
    #: this generation enables, and still subject to the permission engine — a
    #: definition describes a surface, it never grants one, §8.5).
    tools: frozenset[str] | None
    exclude_tools: frozenset[str]
    content_sha256: str


def _agent_roots(
    *, config_dir: Path, repo_root: Path, plugins: PluginsConfig
) -> Sequence[tuple[Path, str]]:
    """Where agents live: the operator tree, then each enabled plugin's.

    The twin of :func:`app.skills.index._roots`, including both of its defences:
    plugin paths are already normalized and proven to stay inside ``config/`` by the
    loader (re-checking containment here would be a second authority on a rule that
    already refused the load), and the first label wins a tie so a plugin whose
    ``path`` *is* ``config`` does not scan the operator tree twice — without the
    dedupe, every operator agent would collide with itself and the whole tree would
    refuse to assemble over a path that names nothing new.
    """
    roots: dict[Path, str] = {config_dir / "agents": OPERATOR_ORIGIN}
    for plugin in plugins.plugins:
        if not plugin.enabled:
            continue  # ADR-011: `enabled` assembles, `trusted` gates Python only
        directory = Path(resolve_repo_relative(repo_root, plugin.path))
        roots.setdefault(directory / "agents", plugin_label(plugin.name))
    return list(roots.items())


def scan_agent_index(
    *, config_dir: Path, repo_root: Path, plugins: PluginsConfig
) -> tuple[AgentIndex, list[ConfigIssue]]:
    """Build the index for one assembly (§4's ``agents`` field).

    Synchronous filesystem work: called from
    :func:`app.config.snapshot.assemble_snapshot`, which
    :func:`app.config.snapshot.load_config` runs in a worker thread so a reload never
    blocks the one event loop (ADR-014).
    """
    roots = _agent_roots(config_dir=config_dir, repo_root=repo_root, plugins=plugins)
    docs, issues = scan_agents(
        [root for root, _ in roots],
        display=lambda path: display_name(path, config_dir, repo_root),
    )
    # ``AgentDoc.root`` is the root the document was found under, so provenance is a
    # lookup rather than a path-shape guess. A KeyError here would mean scan_agents
    # returned a document from a root it was not given — a programming error, not a
    # config finding, so it is allowed to speak loudly.
    labels = dict(roots)
    return (
        AgentIndex(
            entries=tuple(AgentEntry(doc=doc, origin=labels[doc.root]) for doc in docs)
        ),
        issues,
    )


def resolve_agent(entry: AgentEntry, *, snapshot: ConfigSnapshot) -> ResolvedAgent:
    """Fill in the fields a definition left out (§5's inheritance rule).

    Four inheritances, each with a different owner in the snapshot, and each the
    *only* place that spells it out:

    * ``model`` ← ``settings.provider.model_name`` — the default model, not
      ``allowed_models[0]``: the two are only equal by accident, and the schema
      validator guarantees the first is offerable.
    * ``permission_mode`` ← ``permissions.yaml``'s ``default_mode``, **not**
      ``settings.permissions.allowed_modes``: T7.1 closed that double-write for the
      main loop (the settings block is the vocabulary, the permissions file is the
      default), and a subagent that inherited from the vocabulary list would be a
      second thread of the same bug. Whether the parent's own effective mode should
      win instead is T10.3's decision, and it is written there, not implied here.
    * ``max_turns`` / ``timeout_s`` ← ``settings.limits`` — the same numbers the main
      run's :class:`app.agent.context.ResolvedParams` carries, so "a child gets what
      the deployment budgets" needs no new config key.

    A declared value passes through unchanged: refusing or clamping here would be
    re-judging a claim the boot path already judged (:func:`app.config.refs.agent_reference_issues`
    is the one author of "may this definition ask for it"), and a silent clamp would
    make ``run.params_json`` describe a budget nobody wrote.
    """
    frontmatter: AgentFrontmatter = entry.doc.frontmatter
    limits = snapshot.settings.limits
    return ResolvedAgent(
        name=entry.doc.name,
        source=entry.doc.source,
        origin=entry.origin,
        body=entry.doc.body,
        model=frontmatter.model or snapshot.settings.provider.model_name,
        permission_mode=frontmatter.permission_mode
        or snapshot.permissions.default_mode,
        max_turns=frontmatter.max_turns
        if frontmatter.max_turns is not None
        else limits.max_turns,
        timeout_s=(
            frontmatter.timeout_s
            if frontmatter.timeout_s is not None
            else float(limits.wall_clock_s)
        ),
        tools=None if frontmatter.tools is None else frozenset(frontmatter.tools),
        exclude_tools=frozenset(frontmatter.exclude_tools or ()),
        content_sha256=entry.doc.content_sha256,
    )
