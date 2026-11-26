"""Per-user workspace storage (docs/plan.md M3, ADR-006).

This package is *storage*, not auth: it owns the host-side directory that a
single user's files live in, and the rules that keep a path from leaving it.
ADR-006 puts the file tools on the host side operating the bind-mounted
directory (the same bytes the container sees at `/work`), so the host-side
path boundary is a real security control, not a convenience — it is what makes
"workspace 只 bind mount 该用户目录" (§8.4) hold for the read/write/edit tools
that run outside the container.

Only :mod:`app.workspace.paths` exists so far (T3.5): the path-safety layer.
The `workspace` DB row (root_path, container_ref, idle_deadline — §6) and the
sandbox lifecycle (T6.4) are a separate concern; this module knows nothing
about either. It depends only on ``app.core`` (for nothing but types today).
"""
