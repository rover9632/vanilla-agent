"""Shared plumbing for the operator CLIs (docs/plan.md §7/§11, T3.3).

Why these exist at all: §13-D3 removed the admin role and every admin endpoint,
so the *only* way to change an account's status or quota is a shell command run
by whoever owns the host. That makes these three scripts part of the security
model, not convenience wrappers, and they are written accordingly:

- they reuse the service's own connection factory (`app.db.sqlite`), audit
  vocabulary (`app.db.audit.record_sync`) and repo helpers (`app.db.users`)
  rather than growing parallel "ops SQL" that could drift from the schema;
- every mutation is one transaction that includes its audit row, so an
  intervention can never exist without its evidence;
- they never print or store a credential: the user row is read as *columns*, and
  `pw_hash`/`pw_alg` are dropped on the way in (see `USER_COLUMNS`).

`scripts/` is not a package and has no build step: each entry point calls
:func:`bootstrap()` first, which puts the repo's `service/` directory (for
`import app`) and this directory (for `import _ops`) on `sys.path`. That is what
lets the same file work as `uv run python scripts/list_users.py` from the repo
root, or `uv run python ../scripts/list_users.py` from `service/` the way the
Makefile invokes the other tools.
"""

from __future__ import annotations

import argparse
import contextlib
import sqlite3
import sys
from collections.abc import Generator
from pathlib import Path
from typing import Any, NoReturn

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
SERVICE_DIR = REPO_ROOT / "service"

#: The user columns an operator may look at. Deliberately a whitelist rather
#: than `SELECT *`: a future credential-ish column must not reach a terminal
#: (and a `--json` consumer) just because someone added it to `users`.
USER_COLUMNS = (
    "id",
    "email",
    "status",
    "max_concurrent_runs",
    "daily_token_budget",
    "created_at",
    "last_login_at",
    "register_ip",
)


def bootstrap() -> None:
    """Make `import app` and `import _ops` resolve from any cwd."""
    for path in (str(SERVICE_DIR), str(SCRIPTS_DIR)):
        if path not in sys.path:
            sys.path.insert(0, path)


def add_common_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--database",
        type=Path,
        default=None,
        metavar="PATH",
        help="SQLite file to operate on; skips the deployment environment "
        "entirely (no OPENAI_API_KEY needed — this tool never calls a provider)",
    )
    parser.add_argument(
        "--no-dotenv",
        action="store_true",
        help="ignore the repo's .env when resolving the database path",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="machine-readable output (audit rows and the service see the same data)",
    )


def resolve_database_path(args: argparse.Namespace) -> Path:
    """`--database`, else the deployment environment's DATABASE_PATH.

    With an explicit path the env is not read at all: an emergency disable from
    a shell that has no provider key configured must still work, and a tool
    that does not need a secret should not require one to start.
    """
    if args.database is not None:
        return Path(args.database).resolve()
    from app.core.env import AUTO_DOTENV, EnvError, load_env

    try:
        env = load_env(dotenv_path=None if args.no_dotenv else AUTO_DOTENV)
    except EnvError as exc:  # the message already lists every problem, no values
        fail(f"{exc}\n(or pass --database PATH to skip the deployment env)")
    return Path(env.database_path).resolve()


def open_db(path: Path, *, write: bool) -> sqlite3.Connection:
    """The service's own factory: same pragmas, same fail-fast checks."""
    from app.db.sqlite import SqliteError, open_connection

    if not path.exists():
        if not write:
            fail(f"database not found at {path} (typo, or the service never started?)")
        print(f"note: creating {path}", file=sys.stderr)
    try:
        return open_connection(path, readonly=not write)
    except SqliteError as exc:
        fail(f"cannot open {path}: {exc}")  # NoReturn


@contextlib.contextmanager
def transaction(conn: sqlite3.Connection) -> Generator[None]:
    """One writer for mutation + audit (isolation_level is None by design in
    this codebase, so the control statements are ours to write)."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def resolve_target(
    conn: sqlite3.Connection, args: argparse.Namespace
) -> Any:  # -> app.db.users.User
    """The `--user-id` / `--email` pair, exactly one of which must be given."""
    from app.db.users import get_by_email_sync, get_sync

    if bool(args.user_id) == bool(args.email):
        fail("exactly one of --user-id or --email is required")
    ident = args.user_id if args.user_id else args.email
    try:
        user = (
            get_sync(conn, args.user_id)
            if args.user_id
            else get_by_email_sync(conn, args.email)
        )
    except ValueError as exc:  # a malformed email is not a lookup key
        fail(f"--email {ident!r} is not a usable address: {exc}")
    if user is None:
        fail(f"no account matches {ident!r}")
    return user


def connect_sessions(conn: sqlite3.Connection, user_id: str) -> int:
    """Live sessions for the account — the number that tells an operator
    whether a disable actually cut anything off (§8.2's "session 立即失效")."""
    from app.core import clock
    from app.db.sessions import list_all_sync

    return len(list_all_sync(conn, user_id, now=clock.now().isoformat()))


def table(
    headers: tuple[str, ...],
    rows: list[list[str]],
    *,
    numeric: frozenset[int] = frozenset(),
) -> str:
    """Fixed-width text output. Empty cells render as `-` so a NULL column
    (`last_login_at` for an account that never logged in) stays visible."""
    widths = [
        max([len(h)] + [len(row[i]) for row in rows]) for i, h in enumerate(headers)
    ]

    def fmt(cells: tuple[str, ...] | list[str]) -> str:
        return "  ".join(
            (str(cell) if cell else "-").rjust(widths[i])
            if i in numeric
            else (str(cell) if cell else "-").ljust(widths[i])
            for i, cell in enumerate(cells)
        )

    return "\n".join([fmt(headers), *(fmt(row) for row in rows)])


def emit(args: argparse.Namespace, *, human: str, payload: object) -> None:
    """One output switch for all three tools."""
    if args.json:
        import json

        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    else:
        print(human)


def fail(message: str) -> NoReturn:
    print(f"error: {message}", file=sys.stderr)
    raise SystemExit(2)


def make_parser(description: str, epilog: str = "") -> argparse.ArgumentParser:
    """A parser carrying the common flags, for the script to extend.

    `prog` comes from `sys.argv[0]`, so usage lines name the script itself
    whatever the cwd it was invoked from.
    """
    parser = argparse.ArgumentParser(
        prog=Path(sys.argv[0]).name,
        description=description,
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    add_common_args(parser)
    return parser
