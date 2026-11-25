#!/usr/bin/env python3
"""Change one account's quota (docs/plan.md T3.3, §8.10).

The other half of §13-D3: `users.max_concurrent_runs` and
`users.daily_token_budget` are seeded at registration from `settings.yaml` and
are mutable **only** from here. There is no HTTP endpoint for either — with open
registration, an in-app knob to raise your own budget is not a feature.

Both numbers are validated the way the schema validates them (runs >= 1,
tokens >= 0) by `app.db.users.set_quota_sync`, so a typo fails before anything
is written. The audit row carries before and after, which is what makes a
later "why is this account capped at 50k" answerable.

EXAMPLES below are what `--help` prints.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _ops

_ops.bootstrap()

from app.db.audit import AuditAction, record_sync
from app.db.users import get_sync, set_quota_sync

EXAMPLES = """examples:
  set_user_quota.py --email ada@example.test --daily-token-budget 50000
  set_user_quota.py --email ada@example.test --max-concurrent-runs 2 --daily-token-budget 1000000
  set_user_quota.py --user-id 019b... --daily-token-budget 0 --reason "pending abuse review"
"""


def main(argv: list[str] | None = None) -> int:
    parser = _ops.make_parser(
        description="Raise or lower one account's concurrency and daily-token budget.",
        epilog=EXAMPLES,
    )
    parser.add_argument(
        "--user-id", metavar="ID", help="account id (exactly one of id/email)"
    )
    parser.add_argument(
        "--email", metavar="ADDRESS", help="account email, case-insensitive"
    )
    parser.add_argument(
        "--max-concurrent-runs",
        type=int,
        metavar="N",
        help="§8.10 per-user concurrency cap (>= 1; the shipped default is 1)",
    )
    parser.add_argument(
        "--daily-token-budget",
        type=int,
        metavar="N",
        help="§8.10 per-user daily token budget (>= 0; 0 means no headroom at all)",
    )
    parser.add_argument("--reason", default=None, help="recorded in the audit row")
    args = parser.parse_args(argv)

    if args.max_concurrent_runs is None and args.daily_token_budget is None:
        _ops.fail(
            "nothing to change: pass --max-concurrent-runs and/or --daily-token-budget"
        )

    path = _ops.resolve_database_path(args)
    conn = _ops.open_db(path, write=True)
    try:
        user = _ops.resolve_target(conn, args)
        before = {
            "max_concurrent_runs": user.max_concurrent_runs,
            "daily_token_budget": user.daily_token_budget,
        }
        try:
            with _ops.transaction(conn):
                set_quota_sync(
                    conn,
                    user.id,
                    max_concurrent_runs=args.max_concurrent_runs,
                    daily_token_budget=args.daily_token_budget,
                )
                after_user = get_sync(conn, user.id)
                if after_user is None:  # deleted between the two statements
                    raise RuntimeError("account vanished mid-transaction")
                after = {
                    "max_concurrent_runs": after_user.max_concurrent_runs,
                    "daily_token_budget": after_user.daily_token_budget,
                }
                record_sync(
                    conn,
                    AuditAction.USER_QUOTA_CHANGED,
                    user_id=after_user.id,
                    target=after_user.id,
                    detail={"before": before, "after": after, "reason": args.reason},
                )
        except ValueError as exc:  # the schema's own bounds, reported plainly
            _ops.fail(str(exc))
            return 2  # unreachable: fail() exits
    finally:
        conn.close()

    def diff(key: str) -> str:
        return f"  {key:<20}: {before[key]} -> {after[key]}"

    lines = [
        f"{after_user.email} (id {after_user.id})",
        diff("max_concurrent_runs"),
        diff("daily_token_budget"),
        "  audited as user_quota_changed",
    ]
    if args.reason:
        lines.append(f"  reason: {args.reason}")
    _ops.emit(
        args,
        human="\n".join(lines),
        payload={
            "id": after_user.id,
            "email": after_user.email,
            "before": before,
            "after": after,
            "reason": args.reason,
        },
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
