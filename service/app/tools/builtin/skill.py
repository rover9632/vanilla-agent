"""``skill_load``: the on-demand half of progressive disclosure (plan T9.3, ADR-008).

The system prompt carries only the skill *index* (slug + description + when-to-use,
one bounded line each — :func:`app.agent.context._skills_text`), and this tool turns
one of those lines into the procedure itself. Two consequences worth stating, because
they are the reason the tool is small:

- **the body comes from the snapshot, never from the file.** ``ctx.snapshot.skills``
  holds the parsed document, so a run reads the bytes its generation assembled —
  editing ``config/skills/x/SKILL.md`` and reloading does not change what an
  in-flight run sees (invariant #6), and answering a call touches no filesystem for
  the body. Companion files are the exception, and a deliberate one: they are not in
  the snapshot (§5 lists them as siblings, not as content), so reading one is a host
  read confined to that skill's own directory.
- **the result is not quarantined** (§8.5). ``app.agent.context``
  :data:`~app.agent.context.INSTRUCTION_RESULT_TOOLS` names this tool, so its text
  arrives as what it is — an instruction the operator reviewed and committed — rather
  than as evidence the model is told never to obey. That exemption is a rendering
  policy owned by the module that owns the quarantine rule, *not* a flag a tool can
  set on itself: widening the trusted zone has to be an edit to §8.5's contract, in
  the file where the contract is written.

Budget: a body is bounded at :data:`app.skills.frontmatter.MAX_SKILL_BODY_BYTES`
(16 KiB) by T9.1's config-check, and companion reads use the same bound, so one
``skill_load`` result is always well inside the shipped 64 KiB result budget —
the tool never spills a skill to an artifact, and the model never gets half a
procedure with a pointer to go fetch the rest. No per-run load cap: the context
budget has one owner already (``max_turns``/``wall_clock_s``, and T13.2's
compaction), and a second, tool-local number would be a second author of the same
decision (plan T9.3's account).

What this tool cannot do: **run** a companion file. The sandbox mounts the user's
workspace at ``/work`` and nothing from ``config/`` (§8.4), so a skill that says
"execute ``scripts/x.py``" can show the model that script but not run it — a skill
that needs execution must inline its steps into a form the workspace tools can act
on, or the deployment has to mount that resource (a sandbox change, not a tool one).
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any, Final

from pydantic import BaseModel, Field, StringConstraints

from app.skills.frontmatter import MAX_SKILL_BODY_BYTES, SKILL_FILENAME
from app.skills.index import SkillEntry
from app.tools.base import (
    TOOL_ARGS_MODEL_CONFIG,
    ToolContext,
    ToolKind,
    ToolResult,
    ToolSpec,
)
from app.workspace.paths import WorkspacePathError, resolve_within

__all__ = ["SKILL_TOOL_SPECS", "skill_load"]

#: Entries listed for one skill before the listing says it stopped.
LISTING_MAX_ENTRIES: Final = 100

#: Directory levels walked for that listing (``references/a/b/c.md`` is already
#: deeper than any skill §5 sketches; the cap exists so a symlink-free but
#: pathological tree cannot make the listing recurse without bound).
LISTING_MAX_DEPTH: Final = 4

#: How many slugs an unknown-slug refusal names. The index is in the prompt
#: already; this is the recovery path for the case where it was not (a subagent
#: whose tool subset lacks the section, or a typo the model did not re-read).
REFUSAL_SLUG_EXAMPLES: Final = 12

SlugArg = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)
]
ResourceArg = Annotated[str, StringConstraints(min_length=1, max_length=4096)]


class SkillLoadArgs(BaseModel):
    """``skill_load``'s argument truth (derived into the wire schema, T6.1)."""

    model_config = TOOL_ARGS_MODEL_CONFIG

    slug: SlugArg = Field(
        description="skill slug, exactly as it appears in the skills index"
    )
    resource: ResourceArg | None = Field(
        default=None,
        description=(
            "path of one companion file inside this skill, relative to the skill "
            "directory; omit to read the skill body and its file list"
        ),
    )


def _entry_note(entry: SkillEntry) -> str:
    """The header line that survives the §8.5 exemption.

    A quarantined result is labelled by its wrapper; an exempt one carries no such
    marker, so the text itself has to say whose bytes these are — for the model
    ("this is the procedure you asked for, in this generation") and for whoever
    reads the transcript afterwards.
    """
    skill = entry.doc.frontmatter
    facts: list[str] = [f"# skill: {entry.doc.slug}"]
    if skill.version:
        facts.append(f"declared version {skill.version}")
    if skill.model:
        facts.append(f"declared model {skill.model}")
    if skill.allowed_tools is not None:
        # Stated, not enforced — the word is "asks" on purpose. T9.4 settled who answers
        # it: the permission engine is the only authorizer (§8.5), a declaration reaches
        # it nowhere (guard in test_skills_index.py, behaviour in
        # test_permissions_engine.py), and config-check/validate report the disagreement
        # instead of the runtime honouring it. A header that implied a grant would make
        # this tool the second authorizer.
        facts.append("it asks for these tools: " + ", ".join(skill.allowed_tools))
    if len(facts) == 1:
        return facts[0]
    return facts[0] + " (" + "; ".join(facts[1:]) + ")"


def _size_label(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    return f"{size / 1024:.1f} KB"


def _list_companions(directory: Path) -> tuple[list[str], bool]:
    """Relative POSIX paths of a skill's own files, excluding its ``SKILL.md``.

    Returns ``(lines, truncated)``, sorted by path: this text goes into the model's
    context, so a listing that changed with filesystem walk order would read like a
    different skill on another boot (the same determinism rule §4 puts on the catalog).

    Symlinked directories are marked and not entered, and broken links are skipped —
    a link out of the skill directory must not turn a listing into a host-tree walk
    (§5's containment is a boundary, not a hint). Dotfiles are skipped, matching the
    scanner's own exemption. One unreadable entry degrades that entry, never the
    listing: the body is why the model called.
    """
    items: list[tuple[str, str]] = []
    stack: list[tuple[Path, int]] = [(directory, 0)]
    truncated = False
    while stack and not truncated:
        current, depth = stack.pop()
        try:
            entries = list(current.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.name.startswith(".") or (
                entry.is_symlink() and not entry.exists()
            ):
                continue
            relative = entry.relative_to(directory).as_posix()
            if entry.is_dir():
                if entry.is_symlink():
                    items.append((relative + "/", " @"))
                    continue
                items.append((relative + "/", ""))
                if depth + 1 < LISTING_MAX_DEPTH:
                    stack.append((entry, depth + 1))
                continue
            if entry.name == SKILL_FILENAME and depth == 0:
                continue  # its contents came back as the body above
            try:
                suffix = f" ({_size_label(entry.stat().st_size)})"
            except OSError:
                suffix = ""
            items.append((relative, suffix))
            if len(items) >= LISTING_MAX_ENTRIES:
                truncated = True
                break
    return [f"- {path}{suffix}" for path, suffix in sorted(items)], truncated


def _body_result(entry: SkillEntry) -> ToolResult:
    """Header + body + the file list that makes the body's references actionable."""
    lines, truncated = _list_companions(entry.doc.directory)
    slug = entry.doc.slug
    out = [_entry_note(entry), "", entry.doc.body.strip("\n")]
    if lines:
        out += [
            "",
            f"Companion files ({len(lines)}"
            + (", truncated" if truncated else "")
            + f') — read one with skill_load(slug="{slug}", resource="<path>"):',
            *lines,
        ]
    else:
        out += ["", "Companion files: none."]
    return ToolResult(ok=True, content="\n".join(out))


def _resource_refusal(entry: SkillEntry, resource: str, why: str) -> ToolResult:
    listed, _ = _list_companions(entry.doc.directory)
    hint = (
        " Available: " + ", ".join(line.lstrip("- ").split(" (")[0] for line in listed)
        if listed
        else " This skill ships no companion files."
    )
    return ToolResult.error(
        f"cannot read resource '{resource}' of skill '{entry.doc.slug}': {why}." + hint
    )


def _resource_result(entry: SkillEntry, resource: str) -> ToolResult:
    """Read one companion file, confined to the skill's own directory.

    The boundary is not authored here: :func:`app.workspace.paths.resolve_within` is
    this repo's one realpath-containment check (it refuses empty/absolute/NUL input,
    flattens symlinks, and is separator-boundary aware), and reusing it is what keeps
    "inside" meaning the same thing for a workspace file and for a skill's (§5's
    containment is a control, not a hint). Its own wording is about a workspace, so the
    refusal re-words it here; neither the refusal nor the exception text ever carries a
    resolved host path (§8.6) — the label uses the caller's own spelling.
    """
    try:
        target = resolve_within(entry.doc.directory, resource)
    except WorkspacePathError:
        return _resource_refusal(
            entry, resource, "the path must stay inside the skill's own directory"
        )
    if not target.exists():
        return _resource_refusal(entry, resource, "there is no such file")
    if target.is_dir():
        return _resource_refusal(
            entry, resource, "it is a directory — ask for a file inside it"
        )
    try:
        with target.open("rb") as handle:
            raw = handle.read(MAX_SKILL_BODY_BYTES + 1)
    except OSError as exc:
        # Only the caller's own spelling and the OS reason: str(exc) would print the
        # host path the skill directory lives at (§8.6).
        return _resource_refusal(
            entry, resource, f"the file could not be read ({exc.strerror or 'error'})"
        )
    if len(raw) > MAX_SKILL_BODY_BYTES:
        return _resource_refusal(
            entry,
            resource,
            f"it is larger than the {MAX_SKILL_BODY_BYTES}-byte limit one skill "
            "result may carry",
        )
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return _resource_refusal(
            entry, resource, "it is not UTF-8 text (skill resources are read as text)"
        )
    return ToolResult(
        ok=True,
        content=(
            f"# skill resource: {entry.doc.slug}/{resource}\n\n" + text.strip("\n")
        ),
    )


def _unknown_skill(slug: str, entries: tuple[Any, ...]) -> ToolResult:
    named = [entry.doc.slug for entry in entries[:REFUSAL_SLUG_EXAMPLES]]
    if not named:
        return ToolResult.error(
            f"no skill '{slug}': this configuration generation has no skills at all "
            "(config/skills holds none). Do the task directly, or say what is missing."
        )
    more = (
        f" … and {len(entries) - len(named)} more" if len(entries) > len(named) else ""
    )
    return ToolResult.error(
        f"no skill '{slug}'. Available: {', '.join(named)}{more}. Use a slug exactly "
        "as the index lists it, and do not invent a skill that is not listed."
    )


async def skill_load(ctx: ToolContext, args: Mapping[str, Any]) -> ToolResult:
    """Answer one ``skill_load`` from the run's own generation (T9.2's index)."""
    entry = ctx.snapshot.skills.get(args["slug"])
    if entry is None:
        return _unknown_skill(args["slug"], ctx.snapshot.skills.entries)
    resource = args.get("resource")
    if resource is None:
        return await asyncio.to_thread(_body_result, entry)
    return await asyncio.to_thread(_resource_result, entry, resource)


def _skill_target(args: Mapping[str, Any]) -> str | None:
    """Permission target is the slug, so a rule can read ``skill_load(pdf-notes)``."""
    slug = args.get("slug")
    return slug if isinstance(slug, str) and slug else None


SKILL_TOOL_SPECS: Final[tuple[ToolSpec, ...]] = (
    ToolSpec.builtin(
        "skill_load",
        "Read one skill from the index: its full procedure, then the list of files "
        "shipped alongside it. Pass slug exactly as the index spells it; pass "
        "resource too (path relative to that skill's directory) to read one of "
        "those files. Loading is free of side effects but costs context, so load "
        "the one skill you intend to follow, not several speculatively.",
        SkillLoadArgs,
        ToolKind.READ,
        handler=skill_load,
        read_only=True,
        concurrency_safe=True,
        permission_target=_skill_target,
    ),
)
