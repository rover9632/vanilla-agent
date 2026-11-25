#!/usr/bin/env python3
"""Disable (or re-enable) an account, and cut its live sessions (docs/plan.md T3.3).

§13-D3's consequence in one file: there is no admin role and no admin endpoint,
so **this is the only way to change `users.status`**. Nothing inside the service
holds that handle — `UserRepo` has no status method, and a test asserts neither
`app/auth` nor `app/api` even names `set_status_sync`.

What "disable" means operationally, in the order it takes effect:

* `sessions` rows are **not** deleted here. A disabled account's sessions stop
  resolving at the first request after this commit, because
  `app.db.sessions.SessionRepo.resolve` requires `users.status = 'active'` in
  its JOIN (§8.2/T3.2). The rows age out on their own; re-enabling restores
  access without forcing anyone to log in again.
* New logins are refused with the same generic 401 as a wrong password, so a
  disabled account does not announce itself to whoever is guessing.
* The audit row records previous status, the reason given, and how many
  sessions were live at the moment of the change — the evidence an operator
  needs months later when someone asks "when did that stop and why".

Idempotent: already-disabled + disable = a no-op and *no* audit row, so a
retry after a dropped SSH session does not fake a second intervention.

EXAMPLES below are what `--help` prints.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _ops

_ops.bootstrap()

from app.db.audit import AuditAction, record_sync
from app.db.users import set_status_sync

EXAMPLES = """examples:
  disable_user.py --email spam@example.test --reason "bulk signups from one host"
  disable_user.py --user-id 019b... --reason "abuse report #123"
  disable_user.py --email ada@example.test --enable --reason "false positive, restored"
"""


def main(argv: list[str] | None = None) -> int:
    parser = _ops.make_parser(
        description="Disable an account (or restore it with --enable).",
        epilog=EXAMPLES,
    )
    parser.add_argument(
        "--user-id", metavar="ID", help="account id (exactly one of id/email)"
    )
    parser.add_argument(
        "--email", metavar="ADDRESS", help="account email, case-insensitive"
    )
    parser.add_argument(
        "--enable",
        action="store_true",
        help="restore an account that was disabled (the undo path)",
    )
    parser.add_argument(
        "--reason",
        default=None,
        help="free text recorded in the audit row; not required, but it is the "
        "only thing that will explain this intervention later",
    )
    args = parser.parse_args(argv)

    path = _ops.resolve_database_path(args)
    conn = _ops.open_db(path, write=True)
    try:
        user = _ops.resolve_target(conn, args)
        target_status = "active" if args.enable else "disabled"
        action = AuditAction.USER_ENABLED if args.enable else AuditAction.USER_DISABLED

        if user.status == target_status:
            _ops.emit(
                args,
                human=f"{user.email} is already {target_status} — nothing changed, nothing audited",
                payload={
                    "changed": False,
                    "id": user.id,
                    "email": user.email,
                    "status": user.status,
                },
            )
            return 0

        live = _ops.connect_sessions(conn, user.id)
        with _ops.transaction(conn):
            set_status_sync(conn, user.id, target_status)
            record_sync(
                conn,
                action,
                user_id=user.id,
                target=user.id,
                detail={
                    "status": target_status,
                    "previous": user.status,
                    "sessions_live": live,
                    "reason": args.reason,
                },
            )
    finally:
        conn.close()

    consequence = (
        f"{live} live session(s) stop resolving on their next request; the rows "
        "are kept, so --enable restores them without a re-login"
        if target_status == "disabled"
        else f"{live} live session(s) resolve again as of this commit"
    )
    _ops.emit(
        args,
        human=f"{user.email} -> {target_status} ({consequence})",
        payload={
            "changed": True,
            "id": user.id,
            "email": user.email,
            "previous": user.status,
            "status": target_status,
            "sessions_live": live,
            "reason": args.reason,
        },
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
