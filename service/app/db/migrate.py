"""Hand-written SQL migrations (docs/plan.md T2.2, ADR-003: no Alembic).

Layout: ``app/db/migrations/NNNN_name.sql`` applied in ascending version
order; applied history lives in ``schema_version(version, applied_at,
name)`` (plan §6) which *this* module creates — it is not itself a
migration. The current inventory is ``0001_init.sql`` (the 14 runtime-fact
tables of plan §6).

Contract:

- **Idempotent**: running against an already-current database is a no-op
  and returns an empty ``applied`` list. Safe to call on every startup.
- **Atomic per file**: each migration runs inside one explicit
  ``BEGIN``…``COMMIT`` (SQLite DDL is transactional). Statements are
  split with ``sqlite3.complete_statement`` and executed one by one —
  ``executescript`` is deliberately *not* used: it issues an implicit
  COMMIT of any open transaction before running, which would break the
  per-file wrapper. A failed file leaves the schema exactly as it was and
  names the failing statement in the error.
- **Files are immutable history**: a version that is applied must still
  have its file, with the same name (``name`` comes from the filename) —
  deletions/renames are reported as explicit errors, not silently
  skipped. Version numbers must be exactly ``NNNN_`` lowercase, unique,
  and gapless from 0001 (a "missing file" is therefore a loud, named
  error; two files sharing a number is a duplicate-version error).
- **No transaction control inside files**: ``BEGIN``/``COMMIT``/
  ``ROLLBACK`` as a statement's first keyword is rejected (the runner
  owns transaction boundaries; a stray ``BEGIN`` would also be the
  classic silent-partial-apply footgun).
- Deliberate gap (v1): no content checksum in ``schema_version`` —
  *editing* an applied file's contents is undetected drift. If T13
  hardening wants it, the check belongs here (add column + 000N).

Startup wiring (T5.2 lifespan): call :func:`migrate_database` **before**
``SqliteDatabase.open`` — migrations use their own connection (the
single-writer pool does not exist yet, ADR-015 note in plan §6), and
``foreign_keys``/``busy_timeout`` come from the same factory as always.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from app.core import clock

from .sqlite import SqliteError, open_connection

# Default migration home, next to this module (plan §6 path contract).
DEFAULT_MIGRATIONS_DIR: Final[Path] = Path(__file__).resolve().parent / "migrations"

# NNNN_name.sql — 4 digits, lowercase snake body. Anything else in the
# directory that ends in .sql is an error (not silently ignored).
_MIGRATION_NAME_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?P<version>\d{4})_(?P<name>[a-z][a-z0-9_]*)\.sql$"
)

# Statement-initial transaction control is the runner's job (module
# docstring); END is NOT rejected here because trigger bodies use it —
# v1 migrations have no triggers, and complete_statement handles bodies.
_TX_CONTROL_RE: Final[re.Pattern[str]] = re.compile(
    r"^\s*(?:--[^\n]*\n\s*)*(BEGIN|COMMIT|ROLLBACK)\b", re.IGNORECASE
)


class MigrationError(SqliteError):
    """Any migration problem: bad inventory, missing/renamed file,
    out-of-order version, or a statement that failed to apply."""


@dataclass(frozen=True)
class MigrationFile:
    version: int
    name: str
    path: Path
    sha256: str  # content hash; surfaced in the report/log line, not stored

    @property
    def label(self) -> str:
        return f"{self.version:04d}_{self.name}"


@dataclass(frozen=True)
class MigrationReport:
    from_version: int
    to_version: int
    applied: tuple[MigrationFile, ...]

    @property
    def up_to_date(self) -> bool:
        return not self.applied


def discover_migrations(
    migrations_dir: Path = DEFAULT_MIGRATIONS_DIR,
) -> tuple[MigrationFile, ...]:
    """Read and validate the migration inventory (order, names, gaps).

    Non-``.sql`` entries (READMEs) are ignored; a ``.sql`` file whose name
    does not match ``NNNN_name.sql`` raises, so typos cannot hide as
    "skipped".
    Raises:
        MigrationError: directory missing, no migrations, bad file name,
            duplicate version, or a gap in the numbering.
    """
    if not migrations_dir.is_dir():
        raise MigrationError(f"migrations directory not found: {migrations_dir}")
    files: list[MigrationFile] = []
    for entry in sorted(migrations_dir.iterdir()):
        if not entry.is_file() or not entry.name.endswith(".sql"):
            continue  # README.md & friends
        match = _MIGRATION_NAME_RE.match(entry.name)
        if match is None:
            raise MigrationError(
                f"migration file name {entry.name!r} does not match "
                "NNNN_name.sql (lowercase, 4-digit version)"
            )
        data = entry.read_bytes()
        files.append(
            MigrationFile(
                version=int(match["version"]),
                name=match["name"],
                path=entry,
                sha256=hashlib.sha256(data).hexdigest(),
            )
        )
    if not files:
        raise MigrationError(f"no migrations found in {migrations_dir}")
    files.sort(key=lambda f: f.version)
    seen = [f.version for f in files]
    duplicates = sorted({v for v in seen if seen.count(v) > 1})
    if duplicates:
        names = ", ".join(f"0{v:03d}_…" for v in duplicates)
        raise MigrationError(f"duplicate migration version(s): {names}")
    expected = 1
    for f in files:
        if f.version != expected:
            raise MigrationError(
                f"migration versions must be gapless starting at 0001: "
                f"expected {expected:04d}_*.sql, found {f.path.name}"
            )
        expected += 1
    return tuple(files)


def current_version(conn: sqlite3.Connection) -> int:
    """Highest applied schema version: 0 for a fresh database or one whose
    ``schema_version`` table exists but is empty (the table is created by
    :func:`migrate`, so a plain factory connection has no such table)."""
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='schema_version'"
    ).fetchone()
    if row is None:
        return 0
    value = conn.execute("SELECT max(version) FROM schema_version").fetchone()[0]
    return int(value) if value is not None else 0


def _iter_statements(script: str, origin: str) -> list[str]:
    """Split SQL into complete statements (trigger-body aware, unlike a
    naive ``;`` split). Raises on an unterminated trailing statement —
    but tolerates trailing comment-only text."""
    statements: list[str] = []
    buffer: list[str] = []
    for line in script.splitlines(keepends=True):
        buffer.append(line)
        if sqlite3.complete_statement("".join(buffer)):
            statement = "".join(buffer).strip()
            buffer.clear()
            if statement.strip(";. \t\r\n"):
                statements.append(statement)
    leftover = "".join(buffer)
    code_lines = [
        ln
        for ln in leftover.splitlines()
        if ln.strip() and not ln.strip().startswith("--")
    ]
    if code_lines:
        raise MigrationError(
            f"{origin}: unterminated statement at end of file: "
            f"{code_lines[0].strip()[:80]!r}…"
        )
    return statements


def _check_statement(statement: str, origin: str, index: int) -> str:
    """Reject statement-initial transaction control (clear message beats
    SQLite's 'cannot start a transaction within a transaction')."""
    match = _TX_CONTROL_RE.match(statement)
    if match is not None:
        raise MigrationError(
            f"{origin}: statement #{index} starts with "
            f"{match.group(1).upper()} — transaction control belongs to the "
            "migration runner, not to migration files"
        )
    return statement


def _has_applied_history(conn: sqlite3.Connection) -> list[tuple[int, str]]:
    return [
        (int(row[0]), str(row[1]))
        for row in conn.execute(
            "SELECT version, name FROM schema_version ORDER BY version"
        )
    ]


def migrate(
    conn: sqlite3.Connection,
    migrations_dir: Path = DEFAULT_MIGRATIONS_DIR,
) -> MigrationReport:
    """Apply pending migrations to *conn* (open them yourself; typically
    via :func:`migrate_database`).

    The connection must already be one from
    :func:`app.db.sqlite.open_connection` (autocommit, foreign_keys ON);
    this function manages its own ``BEGIN``/``COMMIT`` per file.
    """
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_version ("
        "  version INTEGER PRIMARY KEY,"
        "  applied_at TEXT NOT NULL,"
        "  name TEXT NOT NULL)"
    )
    files = discover_migrations(migrations_dir)
    by_version = {f.version: f for f in files}
    history = _has_applied_history(conn)

    # Applied versions must still exist on disk with the same name —
    # deletions and renames are loud failures, not silent skips.
    for version, name in history:
        found = by_version.get(version)
        if found is None:
            raise MigrationError(
                f"schema_version row {version} has no migration file: expected "
                f"{version:04d}_{name}.sql in {migrations_dir} — applied "
                "migrations are immutable history"
            )
        if found.name != name:
            raise MigrationError(
                f"migration {version} was applied as {name!r} but the file is "
                f"now {found.name!r} — applied migrations are immutable history"
            )

    from_version = current_version(conn)
    # A file below the applied max that is NOT in history: the DB was
    # touched out of band, or an old file was deleted then re-added under
    # its version. Refuse to guess.
    applied_versions = {version for version, _ in history}
    for f in files:
        if f.version < from_version and f.version not in applied_versions:
            raise MigrationError(
                f"{f.path.name} (version {f.version}) predates the applied "
                f"schema version {from_version} but is not recorded in "
                "schema_version — refusing to run out-of-order"
            )

    applied: list[MigrationFile] = []
    for f in files:
        if f.version in applied_versions:
            continue
        _apply_file(conn, f)
        applied.append(f)
    return MigrationReport(
        from_version=from_version,
        to_version=applied[-1].version if applied else from_version,
        applied=tuple(applied),
    )


def _apply_file(conn: sqlite3.Connection, f: MigrationFile) -> None:
    script = f.path.read_text(encoding="utf-8")
    statements = [
        _check_statement(s, f.path.name, i)
        for i, s in enumerate(_iter_statements(script, f.path.name), start=1)
    ]
    conn.execute("BEGIN")
    try:
        for index, statement in enumerate(statements, start=1):
            try:
                conn.execute(statement)
            except sqlite3.Error as exc:
                preview = " ".join(statement.split())[:120]
                raise MigrationError(
                    f"{f.path.name}: failed at statement #{index}/{len(statements)}"
                    f" ({exc}); statement: {preview!r}"
                ) from exc
        conn.execute(
            "INSERT INTO schema_version(version, applied_at, name) VALUES (?, ?, ?)",
            (f.version, clock.now().isoformat(), f.name),
        )
    except BaseException:
        conn.rollback()
        raise
    conn.commit()


def migrate_database(
    database_path: Path | str,
    migrations_dir: Path = DEFAULT_MIGRATIONS_DIR,
) -> MigrationReport:
    """The startup hook (T5.2 lifespan; also usable from CLIs/scripts).

    Opens its own factory connection (the single-writer pool of
    :class:`app.db.sqlite.SqliteDatabase` does not exist yet at this
    point), applies everything pending — idempotently — and closes.
    Fail-fast on any inventory/history problem (raises
    :class:`MigrationError`).
    """
    conn = open_connection(Path(database_path))
    try:
        return migrate(conn, migrations_dir)
    finally:
        conn.close()
