"""Skills: what a `config/skills/<slug>/SKILL.md` *is* (docs/plan.md M9, ADR-008).

A skill is a directory holding one Markdown file with a YAML frontmatter block:
the frontmatter is what the system prompt advertises, the body is what
``skill_load`` returns when the model decides the skill applies (progressive
disclosure — §1.1, ADR-008). Nothing here is stored in the database: skills are
versioned repository files, and the only way to change one is a commit plus a
reload (ADR-015).

Landing order inside the package:

* :mod:`app.skills.frontmatter` (T9.1) — the file grammar: the fence, the slug
  rules that tie a document to its directory name, the two size bounds, and the
  one-slug-one-document rule across several scan roots.
* ``SkillIndex`` (T9.2) — the assembled view: scan the operator's directory and
  every enabled plugin's, hash content, and hang the result off
  ``ConfigSnapshot`` so an in-flight run keeps the bodies it was born with.
* ``skill_load`` (T9.3) — the tool that serves a body plus its companion-file
  listing, read-only and confined to that skill's directory.

The import direction mirrors the tool and permission layers: this package reads
``app.config`` (models, findings, the shared YAML stage) and knows nothing about
the runtime that consumes it. The one reverse edge is intentional —
``app.config.check`` and the ``/capabilities`` read path call in, because
config-check is the audit layer above every assembly surface (it already builds
the tool registry and imports ``app.permissions.rules`` for the same reason).
"""
