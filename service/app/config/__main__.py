"""``python -m app.config check|dump`` — the operator-side config CLI.

Plan §7 moved everything an operator needs to a shell: no HTTP surface for
config (no admin role exists — §13-D3), so this module IS the review tool:

- ``check`` runs :func:`app.config.check.run_config_check` and exits 1 when
  any error-level finding exists (``make config-check`` chains it, and the
  Makefile's import-guard makes the target a hard gate the day this file
  exists — T0.4).
- ``dump`` prints the fully merged capability view (models + provenance +
  warnings) for human review, masking every secret field. ``dump`` runs
  against the REAL environment with no audit placeholders: a dump that
  succeeds is exactly a bootable config.

Environment resolution mirrors the service: ``$REPO_ROOT/.env`` values,
overridden by the process environment (same precedence pydantic-settings
uses). ``LISTEN_ADDR`` / ``CONFIG_ALLOW_LOCAL`` are read as raw strings
here on purpose — the CLI must still work when ``EnvSettings`` would
refuse to construct (e.g. no API key on a lint runner); the full env
validation gate is startup's job, not the checker's.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from app.config import check as checks
from app.config.issue import ConfigIssue
from app.config.loader import load_config_files, load_local_overlays
from app.config.snapshot import (
    ConfigLoadError,
    ConfigSnapshot,
    assemble_snapshot,
)
from app.core.env import REPO_ROOT, config_environ

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})


def _truthy(raw: str) -> bool:
    """Same vocabulary EnvSettings accepts for its boolean flags."""
    return raw.strip().lower() in _TRUE_VALUES


def _environ() -> dict[str, str]:
    """The single source of truth for `${env:}` expansion (see
    :func:`app.core.env.config_environ`): the service boot path (T5.2) and the
    tests must disagree with the CLI on neither precedence nor file location,
    because a config that checks green here and then fails to boot is the worst
    possible failure mode for a pre-deploy validator."""
    return config_environ()


def _paths(args: argparse.Namespace) -> tuple[Path, Path]:
    repo_root = Path(args.repo_root).expanduser() if args.repo_root else REPO_ROOT
    if not repo_root.is_absolute():
        repo_root = (Path.cwd() / repo_root).resolve()
    raw = args.config_dir or os.environ.get("CONFIG_DIR") or "config"
    config_dir = Path(raw).expanduser()
    if not config_dir.is_absolute():
        config_dir = repo_root / config_dir
    return repo_root, config_dir


def _print_issues(issues: list[ConfigIssue]) -> None:
    for issue in issues:
        loc = f"{issue.source or '<unknown>'}" + (
            f":{issue.path}" if issue.path else ""
        )
        print(f"[{issue.level.upper():7}] {loc}: {issue.message}")


def cmd_check(args: argparse.Namespace) -> int:
    repo_root, config_dir = _paths(args)
    env = _environ()
    listen = (env.get("LISTEN_ADDR") or "").strip() or None
    issues, snapshot = checks.run_config_check(
        repo_root=repo_root,
        config_dir=config_dir,
        environ=env,
        allow_local=_truthy(env.get("CONFIG_ALLOW_LOCAL", "")),
        listen_addr=listen,
    )
    _print_issues(issues)
    errors = [i for i in issues if i.level == "error"]
    warnings = [i for i in issues if i.level == "warning"]
    # T9.2 adds the skill count (and T10.1 the agent count): after editing a
    # SKILL.md or an agents/*.md, "did it get picked up" is the question, and the
    # documents' file count cannot answer it (the resource trees are deliberately not
    # in `sources`, which tracks roster documents).
    tail = (
        f"assembled from {len(snapshot.sources)} files, "
        f"{len(snapshot.skills)} skill(s), {len(snapshot.agents)} agent(s)"
        if snapshot
        else "core pipeline REFUSED assembly"
    )
    print(f"config-check: {len(errors)} error(s), {len(warnings)} warning(s); {tail}")
    return 1 if errors else 0


def _masked_mcp_server(server: Any) -> dict[str, Any]:
    """Server row for dump: env/header NAMES only, values never (§7/§8.6)."""
    return {
        "name": server.name,
        "transport": server.transport.value,
        "enabled": server.enabled,
        "requires_approval": server.requires_approval,
        "command": server.command,
        "args": server.args,
        "env_names": sorted(server.env),
        "url": server.url,
        "header_names": sorted(server.headers),
        "connect_timeout_s": server.connect_timeout_s,
    }


def _skill_rows(snapshot: ConfigSnapshot) -> list[dict[str, Any]]:
    """Skill rows for dump/report — a projection of ``snapshot.skills`` (T9.2).

    The CLI is the operator surface, so it carries what the user-facing
    ``/capabilities`` must not: which file authored the skill, which tree it came
    from (operator or ``plugin:<name>``) and the content hash that answers "is the
    running snapshot the one my commit describes?". ``body_bytes`` is here because
    the index section of the system prompt is sized by it (T9.3).
    """
    rows: list[dict[str, Any]] = []
    for entry in snapshot.skills:
        doc = entry.doc
        skill = doc.frontmatter
        rows.append(
            {
                "kind": "skill",
                "slug": doc.slug,
                "source": doc.source,
                "origin": entry.origin,
                "content_sha256": doc.content_sha256,
                "body_bytes": doc.body_bytes,
                "name": skill.name,
                "description": skill.description,
                "when_to_use": skill.when_to_use,
                "version": skill.version,
                "model": skill.model,
                "allowed_tools": skill.allowed_tools,
            }
        )
    return rows


def _agent_rows(snapshot: ConfigSnapshot) -> list[dict[str, Any]]:
    """Agent rows for dump/report — a projection of ``snapshot.agents`` (T10.1).

    The same operator-facing extras the skill rows carry: ``origin`` (which tree
    authored this definition), ``content_sha256`` ("is the running snapshot the one my
    commit describes"), and ``body_bytes`` — here more than a size note, because an
    agent body is a system prompt that the child run pays for on EVERY turn, so a
    large one is a budget fact. The declared budget fields are included and the
    resolved ones are not: a dump describes the config tree, and
    :func:`app.subagents.index.resolve_agent` is the runtime's answer to what the tree
    means for one generation. The body itself stays out of the report, same as a skill's.
    """
    rows: list[dict[str, Any]] = []
    for entry in snapshot.agents:
        doc = entry.doc
        agent = doc.frontmatter
        rows.append(
            {
                "kind": "agent",
                "slug": doc.name,
                "source": doc.source,
                "origin": entry.origin,
                "content_sha256": doc.content_sha256,
                "body_bytes": doc.body_bytes,
                "name": agent.name,
                "description": agent.description,
                "tools": agent.tools,
                "exclude_tools": agent.exclude_tools,
                "model": agent.model,
                "max_turns": agent.max_turns,
                "timeout_s": agent.timeout_s,
                "permission_mode": (
                    agent.permission_mode.value if agent.permission_mode else None
                ),
            }
        )
    return rows


def _report(snapshot: ConfigSnapshot) -> dict[str, Any]:
    skills = _skill_rows(snapshot)
    agents = _agent_rows(snapshot)
    catalog = snapshot.tools.tools
    enabled = sorted(
        n for n in sorted(type(catalog).model_fields) if getattr(catalog, n).enabled
    )
    disabled = sorted(
        n for n in sorted(type(catalog).model_fields) if not getattr(catalog, n).enabled
    )
    return {
        "version": snapshot.version,
        "loaded_at": snapshot.loaded_at.isoformat(),
        "sources": [dict(zip(("file", "sha256"), pair)) for pair in snapshot.sources],
        "provider": {
            "base_url": snapshot.settings.provider.base_url,
            "api_key": "**********",  # never dump, even for operators (§8.6)
            "model_name": snapshot.settings.provider.model_name,
            "temperature": snapshot.settings.provider.temperature,
            "top_p": snapshot.settings.provider.top_p,
            "max_tokens": snapshot.settings.provider.max_tokens,
            "timeout_s": snapshot.settings.provider.timeout_s,
            "retries": snapshot.settings.provider.retries,
            "allowed_models": list(snapshot.settings.provider.effective_allowed_models),
            "image_models": list(snapshot.settings.provider.image_models),
        },
        "limits": snapshot.settings.limits.model_dump(),
        "attachments": snapshot.settings.attachments.model_dump(),
        "sandbox": snapshot.settings.sandbox.model_dump(),
        "registration": snapshot.settings.registration.model_dump(),
        "permissions": {
            "default_mode": snapshot.permissions.default_mode.value,
            "policy": snapshot.permissions.policy.model_dump(),
            "allowed_modes": [
                m.value for m in snapshot.settings.permissions.allowed_modes
            ],
            "rules": [
                {"origin": origin.label, **rule.model_dump(exclude={"source"})}
                for rule, origin in zip(
                    snapshot.permissions.rules, snapshot.rule_origins
                )
            ],
            "mode_presets": {
                mode.value: [rule.model_dump() for rule in rules]
                for mode, rules in snapshot.permissions.mode_presets.items()
            },
        },
        "tools": {
            "enabled": enabled,
            "disabled": disabled,
            "defaults": snapshot.tools.defaults.model_dump(),
        },
        "skills": skills,
        "agents": agents,
        "hooks": [
            {"origin": origin.label, **hook.model_dump()}
            for hook, origin in zip(snapshot.hooks.hooks, snapshot.hook_origins)
        ],
        "mcp": {
            "connect_timeout_s": snapshot.mcp.connect_timeout_s,
            "servers": [_masked_mcp_server(s) for s in snapshot.mcp.servers],
        },
        "plugins": [p.model_dump() for p in snapshot.plugins.plugins],
        "warnings": [
            {"source": i.source, "path": i.path, "message": i.message}
            for i in snapshot.issues
        ],
    }


def cmd_dump(args: argparse.Namespace) -> int:
    repo_root, config_dir = _paths(args)
    env = _environ()
    loaded = load_config_files(repo_root=repo_root, config_dir=config_dir, environ=env)
    overlays = load_local_overlays(
        repo_root=repo_root,
        config_dir=config_dir,
        environ=env,
        allow_local=_truthy(env.get("CONFIG_ALLOW_LOCAL", "")),
    )
    try:
        snapshot = assemble_snapshot(
            loaded,
            overlays,
            contributions=(),
            repo_root=repo_root,
            config_dir=config_dir,
            version=1,
        )
    except ConfigLoadError as exc:
        _print_issues(list(exc.issues))
        print(
            "config dump refused: this config would not start (fix the "
            "errors above, or run `check` for the audit view)",
            file=sys.stderr,
        )
        return 1
    print(
        json.dumps(
            _report(snapshot),
            indent=2,
            ensure_ascii=False,
            default=str,
        )
    )
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    """§7/T1.8: full diagnostic view for review and drift-diffing —
    audit findings + merged snapshot (sources sha256 included). Secret
    fields stay masked exactly as in ``dump``; the report still names
    internal file layout, so it is operator-side by policy (§7: users
    get /capabilities, not this)."""
    repo_root, config_dir = _paths(args)
    env = _environ()
    listen = (env.get("LISTEN_ADDR") or "").strip() or None
    issues, snapshot = checks.run_config_check(
        repo_root=repo_root,
        config_dir=config_dir,
        environ=env,
        allow_local=_truthy(env.get("CONFIG_ALLOW_LOCAL", "")),
        listen_addr=listen,
    )
    errors = [i for i in issues if i.level == "error"]
    payload = {
        "repo_root": str(repo_root),
        "config_dir": str(config_dir),
        "config_check": {
            "errors": len(errors),
            "warnings": len(issues) - len(errors),
            "issues": [i.model_dump() for i in issues],
        },
        # the snapshot may exist even with errors (audit placeholders);
        # startup semantics are in the errors count above.
        "snapshot": (_report(snapshot) if snapshot is not None else None),
    }
    print(json.dumps(payload, indent=2, ensure_ascii=False, default=str))
    return 1 if errors else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.config",
        description="vanilla-agent config tooling (§7: operator shell "
        "surface; there is no HTTP equivalent)",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    for name, func in (
        ("check", cmd_check),
        ("dump", cmd_dump),
        ("report", cmd_report),
    ):
        subparser = sub.add_parser(name)
        subparser.add_argument(
            "--repo-root",
            default=None,
            help="repository root (default: $REPO_ROOT or the checkout layout)",
        )
        subparser.add_argument(
            "--config-dir",
            default=None,
            help="config directory (default: $CONFIG_DIR or <repo-root>/config)",
        )
        subparser.set_defaults(func=func)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
