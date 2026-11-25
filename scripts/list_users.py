#!/usr/bin/env python3
"""List accounts with their quotas and live sessions (docs/plan.md §7, T3.3).

The read side of the shell surface. Cross-user enumeration is *only* possible
from here: §8.2's rule is that no HTTP endpoint takes another user's id as a
query parameter, and `/usage/summary` has no `?user_id=` variant, so this script
is how an operator answers "what did registering on this box produce?".

Read-only by construction: the connection is opened `mode=ro`, so a typo cannot
mutate anything and the tool does not need write access to the file.

Invocation is documented in EXAMPLES below (kept in one string so --help and
the module docstring cannot disagree).
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _ops

_ops.bootstrap()

from app.db.sessions import list_all_sync
from app.db.users import list_sync

HEADERS = (
    "EMAIL",
    "STATUS",
    "RUNS",
    "DAILY_TOKENS",
    "SESSIONS",
    "CREATED",
    "LAST_LOGIN",
    "ID",
)
#: Columns that are counts, right-aligned so a column of numbers is scannable.
NUMERIC = frozenset({2, 3, 4})


EXAMPLES = """examples:
  list_users.py
  list_users.py --status disabled
  list_users.py --email ada@example.test --json
  list_users.py --database data/vanilla.db
"""


def main(argv: list[str] | None = None) -> int:
    parser = _ops.make_parser(
        description="List user accounts, quotas and live sessions.",
        epilog=EXAMPLES,
    )
    parser.add_argument(
        "--email",
        metavar="ADDRESS",
        help="one account only (matched case-insensitively, as the schema does)",
    )
    parser.add_argument(
        "--status",
        choices=("active", "disabled"),
        help="filter by account status; 'disabled' is the queue an operator reads",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=100,
        help="most recent accounts to show (default 100)",
    )
    args = parser.parse_args(argv)

    path = _ops.resolve_database_path(args)
    if args.limit < 1:
        # argparse already typed it; this is the message an operator needs.
        _ops.fail("--limit must be >= 1")
    conn = _ops.open_db(path, write=False)
    try:
        try:
            users = list_sync(
                conn, limit=args.limit, email=args.email, status=args.status
            )
        except ValueError as exc:
            # Only reachable through `--email` (status is an argparse choice).
            _ops.fail(f"--email: {exc}")
            return 2  # unreachable: fail() exits
        rows: list[list[str]] = []
        payload: list[dict[str, object]] = []
        for user in users:
            live = len(list_all_sync(conn, user.id))
            rows.append(
                [
                    user.email,
                    user.status,
                    str(user.max_concurrent_runs),
                    str(user.daily_token_budget),
                    str(live),
                    user.created_at,
                    user.last_login_at or "",
                    user.id,
                ]
            )
            payload.append(
                {column: getattr(user, column) for column in _ops.USER_COLUMNS}
                | {"live_sessions": live}
            )
        footer = f"\n{len(users)} account(s)" + (
            f", showing the newest {args.limit}" if len(users) >= args.limit else ""
        )
        human = (
            _ops.table(HEADERS, rows, numeric=NUMERIC) + footer
            if rows
            else f"no accounts match{footer}"
        )
        _ops.emit(args, human=human, payload={"database": str(path), "users": payload})
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
