"""Unit tests for app.db.migrate + migrations/0001_init.sql (docs/plan.md T2.2).

Three gates from the plan's verification column, plus the schema's own
semantics:
* empty DB -> v2 (and the inventory is *exactly* the 15 tables of §6 — no
  registry/config tables, no role/admin leftovers; 0002 adds M14's
  `attachment`, so this file pins the sequence, not just the first file);
* re-running does nothing and breaks nothing (idempotent);
* a missing file is a loud, named error (gap, deletion, rename all
  covered), and a failed migration leaves the schema untouched.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.core.clock import DEFAULT_FAKE_START, FakeClock
from app.db import attachments as attachment_repo
from app.db import interrupts, tool_calls
from app.db import runs as run
from app.db.interrupts import (
    INTERRUPT_PENDING,
    INTERRUPT_STATUSES,
    INTERRUPT_TERMINAL,
)
from app.db.migrate import (
    MigrationError,
    current_version,
    discover_migrations,
    migrate_database,
)
from app.db.sqlite import SqliteDatabase, open_connection

# plan §6, verbatim: 15 runtime-fact tables (attachment joined with M14/
# ADR-016); schema_version is the runner's.
EXPECTED_TABLES = frozenset(
    {
        "users",
        "sessions",
        "workspace",
        "thread",
        "message",
        "message_part",
        "run",
        "event_log",
        "tool_call",
        "interrupt",
        "artifact",
        "attachment",
        "usage",
        "compaction",
        "audit_log",
        "schema_version",
    }
)

# ADR-015: anything configuration-shaped must NOT be in the DB.
FORBIDDEN_TABLE_FRAGMENTS = (
    "permission_rule",
    "skill",
    "subagent_def",
    "mcp",
    "plugin",
    "hook",
    "secret",
    "settings",
    "sandbox_release",
    "registry",
)


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "vanilla.db"


@pytest.fixture
def mdir(tmp_path: Path) -> Path:
    d = tmp_path / "migrations"
    d.mkdir()
    return d


def write_migration(directory: Path, filename: str, sql: str) -> Path:
    path = directory / filename
    path.write_text(sql, encoding="utf-8")
    return path


def tables(conn: sqlite3.Connection) -> set[str]:
    # sqlite_% are internal system tables (sqlite_sequence comes with
    # AUTOINCREMENT) — not part of our schema inventory.
    return {
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%'"
        )
    }


# --- the plan §9 verification column -------------------------------------------


def test_empty_db_migrates_to_v2_with_exactly_15_tables(db_path: Path) -> None:
    report = migrate_database(db_path)  # real migrations dir
    assert report.from_version == 0
    assert report.to_version == 2
    assert [f.label for f in report.applied] == ["0001_init", "0002_attachments"]
    conn = open_connection(db_path)
    try:
        assert tables(conn) == set(EXPECTED_TABLES)
        assert current_version(conn) == 2
        rows = conn.execute("SELECT version, name FROM schema_version").fetchall()
        assert [tuple(r) for r in rows] == [(1, "init"), (2, "attachments")]
        # applied_at is a real ISO timestamp from app.core.clock.
        applied_at = conn.execute(
            "SELECT applied_at FROM schema_version WHERE version=2"
        ).fetchone()[0]
        datetime.fromisoformat(applied_at).astimezone(UTC)  # parses
    finally:
        conn.close()


def test_no_forbidden_tables(db_path: Path) -> None:
    """ADR-015 inventory guard: registry/config tables must not exist —
    the DB only ever holds runtime facts."""
    migrate_database(db_path)
    conn = open_connection(db_path)
    try:
        for name in tables(conn):
            for fragment in FORBIDDEN_TABLE_FRAGMENTS:
                assert fragment not in name, f"{name} smells like {fragment}"
    finally:
        conn.close()


def test_repeat_run_is_a_noop(db_path: Path) -> None:
    first = migrate_database(db_path)
    assert not first.up_to_date
    conn = open_connection(db_path)
    try:
        conn.execute(
            "INSERT INTO users(id, email, pw_hash, pw_alg, max_concurrent_runs,"
            " daily_token_budget, created_at) VALUES"
            " ('u1', 'a@b.c', 'x', 'scrypt', 1, 100, '2026-01-01T00:00:00+00:00')"
        )
    finally:
        conn.close()
    second = migrate_database(db_path)
    assert second.up_to_date
    assert second.from_version == 2 and second.to_version == 2
    conn = open_connection(db_path)
    try:
        assert conn.execute("SELECT count(*) FROM schema_version").fetchone()[0] == 2
        assert conn.execute("SELECT count(*) FROM users").fetchone()[0] == 1
    finally:
        conn.close()


def test_missing_dir_is_clear(tmp_path: Path, db_path: Path) -> None:
    with pytest.raises(MigrationError, match="migrations directory not found"):
        migrate_database(db_path, tmp_path / "nowhere")


def test_gap_in_files_names_the_missing_file(mdir: Path, db_path: Path) -> None:
    write_migration(mdir, "0001_init.sql", "CREATE TABLE a (x INT);")
    write_migration(mdir, "0003_third.sql", "CREATE TABLE c (x INT);")
    with pytest.raises(
        MigrationError, match="expected 0002_\\*.sql, found 0003_third.sql"
    ):
        migrate_database(db_path, mdir)


def test_deleted_applied_migration_is_loud(mdir: Path, db_path: Path) -> None:
    write_migration(mdir, "0001_init.sql", "CREATE TABLE a (x INT);")
    write_migration(mdir, "0002_second.sql", "CREATE TABLE b (x INT);")
    migrate_database(db_path, mdir)
    (mdir / "0002_second.sql").unlink()
    with pytest.raises(
        MigrationError, match=r"row 2 has no migration file.*0002_second"
    ):
        migrate_database(db_path, mdir)


def test_renamed_applied_migration_is_loud(mdir: Path, db_path: Path) -> None:
    write_migration(mdir, "0001_init.sql", "CREATE TABLE a (x INT);")
    migrate_database(db_path, mdir)
    (mdir / "0001_init.sql").rename(mdir / "0001_init_renamed.sql")
    with pytest.raises(MigrationError, match="applied as 'init' but the file is now"):
        migrate_database(db_path, mdir)


def test_failed_migration_leaves_schema_untouched(mdir: Path, db_path: Path) -> None:
    """Atomic per file: the tables and rows a failed migration created
    before blowing up must not exist afterwards, and schema_version must
    not record it."""
    write_migration(mdir, "0001_init.sql", "CREATE TABLE a (x INT);")
    write_migration(
        mdir,
        "0002_broken.sql",
        "CREATE TABLE good (x INT);\n"
        "INSERT INTO good VALUES (42);\n"
        "INSERT INTO nonexistent_table VALUES (1);\n",
    )
    # Applies 0001; 0002 fails at statement 3 and the whole file rolls back.
    with pytest.raises(
        MigrationError, match=r"0002_broken\.sql: failed at statement #3"
    ):
        migrate_database(db_path, mdir)
    conn = open_connection(db_path)
    try:
        assert current_version(conn) == 1
        assert "good" not in tables(conn)  # rolled back, not half-applied
        history = conn.execute("SELECT version FROM schema_version").fetchall()
        assert [tuple(r) for r in history] == [(1,)]
    finally:
        conn.close()
    # A retry fails the same way, and leaves the same clean state.
    with pytest.raises(MigrationError, match="0002_broken.sql: failed at statement #3"):
        migrate_database(db_path, mdir)


def test_transaction_control_in_file_rejected(mdir: Path, db_path: Path) -> None:
    write_migration(mdir, "0001_init.sql", "CREATE TABLE a (x INT);")
    write_migration(
        mdir, "0002_naughty.sql", "BEGIN;\nCREATE TABLE b (x INT);\nCOMMIT;\n"
    )
    with pytest.raises(MigrationError, match="transaction control belongs"):
        migrate_database(db_path, mdir)
    conn = open_connection(db_path)
    try:
        assert current_version(conn) == 1 and "b" not in tables(conn)
    finally:
        conn.close()


def test_inventory_validation(mdir: Path) -> None:
    with pytest.raises(MigrationError, match="no migrations"):
        discover_migrations(mdir)
    write_migration(mdir, "README.md", "ignored, not a .sql")
    with pytest.raises(MigrationError, match="no migrations"):
        discover_migrations(mdir)
    write_migration(mdir, "01_short.sql", "SELECT 1;")
    with pytest.raises(MigrationError, match="does not match NNNN_name.sql"):
        discover_migrations(mdir)
    (mdir / "01_short.sql").unlink()
    write_migration(mdir, "0002_UPPER.sql", "SELECT 1;")
    with pytest.raises(MigrationError, match="does not match"):
        discover_migrations(mdir)
    (mdir / "0002_UPPER.sql").unlink()
    write_migration(mdir, "0001_a.sql", "SELECT 1;")
    write_migration(mdir, "0001_b.sql", "SELECT 2;")
    with pytest.raises(MigrationError, match="duplicate migration version"):
        discover_migrations(mdir)


def test_out_of_order_version_refused(mdir: Path, db_path: Path) -> None:
    write_migration(mdir, "0001_init.sql", "CREATE TABLE a (x INT);")
    write_migration(mdir, "0002_second.sql", "CREATE TABLE b (x INT);")
    write_migration(mdir, "0003_third.sql", "CREATE TABLE c (x INT);")
    # Fake an out-of-band history: DB claims 2 and 3 applied, but 0001
    # was never recorded. The runner must refuse rather than "catch up".
    conn = open_connection(db_path)
    conn.execute(
        "CREATE TABLE schema_version (version INTEGER PRIMARY KEY,"
        " applied_at TEXT NOT NULL, name TEXT NOT NULL)"
    )
    conn.execute("INSERT INTO schema_version VALUES (2, 'ts', 'second')")
    conn.execute("INSERT INTO schema_version VALUES (3, 'ts', 'third')")
    conn.close()
    with pytest.raises(MigrationError, match="refusing to run out-of-order"):
        migrate_database(db_path, mdir)


def test_current_version_states(tmp_path: Path) -> None:
    """Fresh connection (no schema_version table), empty history table,
    and applied rows — all three shapes of the version probe."""
    conn = open_connection(tmp_path / "fresh.db")
    try:
        assert current_version(conn) == 0
        conn.execute(
            "CREATE TABLE schema_version (version INTEGER PRIMARY KEY,"
            " applied_at TEXT NOT NULL, name TEXT NOT NULL)"
        )
        assert current_version(conn) == 0  # 空表
        conn.execute("INSERT INTO schema_version VALUES (7,'ts','x')")
        assert current_version(conn) == 7
    finally:
        conn.close()


def test_applied_at_uses_injected_clock(mdir: Path, db_path: Path) -> None:
    write_migration(mdir, "0001_init.sql", "CREATE TABLE a (x INT);")
    fake = FakeClock()
    with fake.install():
        migrate_database(db_path, mdir)
    conn = open_connection(db_path)
    try:
        ts = conn.execute("SELECT applied_at FROM schema_version").fetchone()[0]
        assert datetime.fromisoformat(ts) == DEFAULT_FAKE_START
    finally:
        conn.close()


def test_unterminated_statement_is_named(mdir: Path, db_path: Path) -> None:
    write_migration(
        mdir, "0001_hanging.sql", "CREATE TABLE a (x INT);\nCREATE TABLE b (x INT)"
    )
    with pytest.raises(MigrationError, match="unterminated statement"):
        migrate_database(db_path, mdir)


# --- run status CHECK vs the repo's authority (T4.4 state machine) ------------


_RUN_STATUS_CHECK_RE = re.compile(r"CHECK \(status IN \(([^)]*)\)\)", re.DOTALL)


def test_run_status_check_equals_the_repo_sets(conn1: sqlite3.Connection) -> None:
    """``app/db/runs.py``'s ``RUN_ACTIVE | RUN_TERMINAL`` is what the loop may
    write; the schema CHECK is defense in depth. Neither is allowed to drift:
    a value only the DDL knows about is a state nothing can read back, and a
    value only the code knows about is a row the DB refuses at runtime — which
    is a broken run, discovered by a user.

    This is also what makes tightening ``0001_init.sql`` in place (rather than
    via a new migration) safe: the guarantee is checked structurally instead of
    living only in prose.
    """
    ddl = conn1.execute("SELECT sql FROM sqlite_master WHERE name='run'").fetchone()[0]
    match = _RUN_STATUS_CHECK_RE.search(ddl)
    assert match, "the run.status CHECK is not parseable — schema drift by hand"
    declared = set(re.findall(r"'([a-z_]+)'", match.group(1)))
    assert declared == run.RUN_STATUSES, (
        f"DDL allows {sorted(declared)} but the repo allows {sorted(run.RUN_STATUSES)}"
    )
    # `cancelling` was deliberately removed (T4.4): cancellation is the
    # cancel_requested bit, not a state.
    assert "cancelling" not in declared


def test_run_status_check_rejects_the_removed_state(
    conn1: sqlite3.Connection,
) -> None:
    """Not just absent from the DDL — actually refused, so an old code path (or
    a hand-edited row) cannot create a run nobody's reconciliation understands."""
    ts = "2026-01-01T00:00:00+00:00"
    conn1.execute(
        "INSERT INTO users(id, email, pw_hash, pw_alg, max_concurrent_runs,"
        " daily_token_budget, created_at) VALUES ('ur','ur@x.test','h','s',1,10,?)",
        (ts,),
    )
    conn1.execute(
        "INSERT INTO thread(id, user_id, model, permission_mode, created_at,"
        " updated_at) VALUES ('tr','ur','m','default',?,?)",
        (ts, ts),
    )
    with pytest.raises(sqlite3.IntegrityError, match="status IN"):
        conn1.execute(
            "INSERT INTO run(id, thread_id, user_id, status, model, max_turns,"
            " started_at, config_version) VALUES ('rr','tr','ur','cancelling',"
            " 'm',5,?,1)",
            (ts,),
        )


def test_run_repo_refuses_unknown_status_too() -> None:
    """The same guarantee on the code side: the repo would have raised before
    the DB ever saw the value."""
    assert "cancelling" not in run.RUN_STATUSES
    assert run.RUN_ACTIVE | run.RUN_TERMINAL == run.RUN_STATUSES


# --- 0001_init.sql semantics ------------------------------------------------------


@pytest.fixture
def conn1(db_path: Path) -> Iterator[sqlite3.Connection]:
    migrate_database(db_path)
    conn = open_connection(db_path)
    try:
        yield conn
    finally:
        conn.close()


def test_seed_every_table(conn1: sqlite3.Connection) -> None:
    """One minimal row in each of the 15 tables — proves the DDL is not
    just parseable but coherent (FK order, required columns, defaults)."""
    ts = "2026-01-01T00:00:00+00:00"
    conn1.execute("BEGIN")
    try:
        conn1.execute(
            "INSERT INTO users(id, email, pw_hash, pw_alg, max_concurrent_runs,"
            " daily_token_budget, created_at) VALUES (?,?,?,?,?,?,?)",
            ("u1", "Seed@Example.COM", "deadbeef", "scrypt-r16", 1, 200_000, ts),
        )
        conn1.execute(
            "INSERT INTO sessions(id, user_id, token_hash, expires_at, last_seen_at)"
            " VALUES ('s1','u1','hash1','2026-02-01T00:00:00+00:00',?)",
            (ts,),
        )
        conn1.execute(
            "INSERT INTO workspace(id, user_id, root_path, created_at)"
            " VALUES ('w1','u1','workspaces/u1',?)",
            (ts,),
        )
        conn1.execute(
            "INSERT INTO thread(id, user_id, workspace_id, model, permission_mode,"
            " created_at, updated_at) VALUES ('t1','u1','w1','gpt-x','default',?,?)",
            (ts, ts),
        )
        conn1.execute(
            "INSERT INTO run(id, thread_id, user_id, status, model, max_turns,"
            " started_at, config_version) VALUES ('r1','t1','u1','running',"
            " 'gpt-x',20,?,3)",
            (ts,),
        )
        conn1.execute(
            "INSERT INTO artifact(id, sha256, kind, media_type, size, storage, path,"
            " created_at) VALUES ('ar1',?,'tool_output','text/plain',5,'path',"
            " 'artifacts/aa/aabb',?)",
            ("aa" + "bb" * 31, ts),
        )
        conn1.execute(
            "INSERT INTO message(id, thread_id, seq, role, run_id, client_msg_id,"
            " created_at) VALUES ('m1','t1',1,'user','r1','c1',?)",
            (ts,),
        )
        conn1.execute(
            "INSERT INTO message_part(message_id, type, body_json, artifact_id)"
            " VALUES ('m1','text','{\"text\": \"hi\"}',NULL)"
        )
        conn1.execute(
            "INSERT INTO event_log(run_id, thread_id, seq, ts, type, payload_json)"
            " VALUES ('r1','t1',1,?,'run.started','{}')",
            (ts,),
        )
        conn1.execute(
            "INSERT INTO tool_call(run_id, call_id, tool_name, namespace, kind, status)"
            " VALUES ('r1','call_1','bash','builtin','exec','pending')"
        )
        conn1.execute(
            "INSERT INTO interrupt(id, run_id, type, prompt_json, created_at, timeout_at)"
            " VALUES ('i1','r1','permission','{}',?,?)",
            (ts, ts),
        )
        conn1.execute(
            "INSERT INTO attachment(id, user_id, thread_id, display_name, media_type,"
            " size, sha256, workdir_path, status, created_at)"
            " VALUES ('at1','u1','t1','note.txt','text/plain',3,?,"
            " 'attachments/t1/at1/note.txt','staged',?)",
            ("ab" * 32, ts),
        )
        conn1.execute(
            "INSERT INTO usage(user_id, run_id, thread_id, model, in_tok, out_tok,"
            " created_at) VALUES ('u1','r1','t1','gpt-x',10,5,?)",
            (ts,),
        )
        conn1.execute(
            "INSERT INTO compaction(thread_id, run_id, from_seq, to_seq,"
            " tokens_before, tokens_after) VALUES ('t1','r1',1,5,8000,900)"
        )
        conn1.execute(
            "INSERT INTO audit_log(user_id, ts, action, target, detail_json, ip)"
            " VALUES ('u1',?,'login','u1','{}','203.0.113.7')",
            (ts,),
        )
        conn1.execute("COMMIT")
    except BaseException:
        conn1.execute("ROLLBACK")
        raise
    business = set(EXPECTED_TABLES) - {"schema_version"}
    for table in sorted(business):
        assert conn1.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 1, table


def test_unique_constraints(conn1: sqlite3.Connection) -> None:
    ts = "2026-01-01T00:00:00+00:00"
    conn1.execute(
        "INSERT INTO users(id, email, pw_hash, pw_alg, max_concurrent_runs,"
        " daily_token_budget, created_at) VALUES"
        " ('u1','a@b.c','h','scrypt',1,10,?)",
        (ts,),
    )
    conn1.execute(
        "INSERT INTO thread(id, user_id, model, permission_mode, created_at,"
        " updated_at) VALUES ('t1','u1','m','default',?,?)",
        (ts, ts),
    )
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        conn1.execute(
            "INSERT INTO users(id, email, pw_hash, pw_alg, max_concurrent_runs,"
            " daily_token_budget, created_at) VALUES"
            " ('u2','A@B.C','h','scrypt',1,10,?)",
            (ts,),
        )  # email unique is NOCASE
    for seq, cid in ((1, "c1"), (2, None), (3, None)):
        conn1.execute(
            "INSERT INTO message(id, thread_id, seq, role, created_at, client_msg_id)"
            " VALUES (?,?,?, 'user', ?, ?)",
            (f"m{seq}", "t1", seq, ts, cid),
        )
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        conn1.execute(
            "INSERT INTO message(id, thread_id, seq, role, created_at) VALUES"
            " ('m9','t1',1,'user',?)",
            (ts,),
        )  # (thread, seq) unique
    with pytest.raises(sqlite3.IntegrityError):
        conn1.execute(
            "INSERT INTO message(id, thread_id, seq, role, created_at, client_msg_id)"
            " VALUES ('m10','t1',9,'user',?,'c1')",
            (ts,),
        )  # §7 idempotency: client_msg_id unique per thread; NULLs exempt


def test_event_log_cursor_and_seq(conn1: sqlite3.Connection) -> None:
    ts = "2026-01-01T00:00:00+00:00"
    conn1.execute(
        "INSERT INTO users(id, email, pw_hash, pw_alg, max_concurrent_runs,"
        " daily_token_budget, created_at) VALUES ('u1','a@b','h','s',1,1,?)",
        (ts,),
    )
    conn1.execute(
        "INSERT INTO thread(id, user_id, model, permission_mode, created_at,"
        " updated_at) VALUES ('t1','u1','m','d',?,?)",
        (ts, ts),
    )
    conn1.execute(
        "INSERT INTO run(id, thread_id, user_id, status, model, max_turns,"
        " started_at, config_version) VALUES ('r1','t1','u1','running','m',1,?,1)",
        (ts,),
    )
    for seq in (1, 2):
        conn1.execute(
            "INSERT INTO event_log(run_id, thread_id, seq, ts, type, payload_json)"
            " VALUES ('r1','t1',?,?,'text.delta','{}')",
            (seq, ts),
        )
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        conn1.execute(
            "INSERT INTO event_log(run_id, thread_id, seq, ts, type, payload_json)"
            " VALUES ('r1','t1',1,?,'text.delta','{}')",
            (ts,),
        )  # (run_id, seq) unique — invariant #2
    with pytest.raises(sqlite3.IntegrityError):
        conn1.execute(
            "INSERT INTO event_log(run_id, thread_id, seq, ts, type, payload_json)"
            " VALUES ('r1','t1',3,?,'text.delta','{not json')",
            (ts,),
        )  # JSON1 CHECK
    ids = [r[0] for r in conn1.execute("SELECT id FROM event_log ORDER BY id")]
    assert ids == sorted(ids) and len(ids) == 2  # global cursor monotonic


def test_fk_enforcement_and_cascade(conn1: sqlite3.Connection) -> None:
    ts = "2026-01-01T00:00:00+00:00"
    with pytest.raises(sqlite3.IntegrityError):
        conn1.execute(
            "INSERT INTO event_log(run_id, thread_id, seq, ts, type, payload_json)"
            " VALUES ('ghost','ghost',1,?,'x','{}')",
            (ts,),
        )
    conn1.execute(
        "INSERT INTO users(id, email, pw_hash, pw_alg, max_concurrent_runs,"
        " daily_token_budget, created_at) VALUES ('u1','a@b','h','s',1,1,?)",
        (ts,),
    )
    conn1.execute(
        "INSERT INTO thread(id, user_id, model, permission_mode, created_at,"
        " updated_at) VALUES ('t1','u1','m','d',?,?)",
        (ts, ts),
    )
    conn1.execute(
        "INSERT INTO run(id, thread_id, user_id, status, model, max_turns,"
        " started_at, config_version) VALUES ('r1','t1','u1','running','m',1,?,1)",
        (ts,),
    )
    conn1.execute(
        "INSERT INTO message(id, thread_id, seq, role, created_at) VALUES"
        " ('m1','t1',1,'user',?)",
        (ts,),
    )
    conn1.execute(
        "INSERT INTO message_part(message_id, type, body_json) VALUES"
        " ('m1','text','{}')"
    )
    conn1.execute(
        "INSERT INTO event_log(run_id, thread_id, seq, ts, type, payload_json)"
        " VALUES ('r1','t1',1,?,'run.started','{}')",
        (ts,),
    )
    conn1.execute(
        "INSERT INTO audit_log(user_id, ts, action) VALUES ('u1',?,'login')",
        (ts,),
    )
    conn1.execute(
        "INSERT INTO attachment(id, user_id, thread_id, display_name, media_type,"
        " size, sha256, workdir_path, status, created_at) VALUES"
        " ('at1','u1','t1','f.txt','text/plain',1,?, 'attachments/t1/at1/f.txt',"
        " 'staged',?)",
        ("ab" * 32, ts),
    )
    conn1.execute("DELETE FROM users WHERE id='u1'")
    # 用户抹除 = 运行时数据全清（级联链贯通）……
    for table in (
        "thread",
        "run",
        "message",
        "message_part",
        "event_log",
        "attachment",
    ):
        assert conn1.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0, table
    # ……唯独审计留存（SET NULL，安全证据不随账号消失）。
    row = conn1.execute("SELECT user_id FROM audit_log").fetchone()
    assert row is not None and row[0] is None


def test_checks_and_strict_typing(conn1: sqlite3.Connection) -> None:
    ts = "2026-01-01T00:00:00+00:00"
    conn1.execute(
        "INSERT INTO users(id, email, pw_hash, pw_alg, max_concurrent_runs,"
        " daily_token_budget, created_at) VALUES ('u1','a@b','h','s',1,1,?)",
        (ts,),
    )
    conn1.execute(
        "INSERT INTO thread(id, user_id, model, permission_mode, created_at,"
        " updated_at) VALUES ('t1','u1','m','d',?,?)",
        (ts, ts),
    )
    conn1.execute(
        "INSERT INTO run(id, thread_id, user_id, status, model, max_turns,"
        " started_at, config_version) VALUES ('r1','t1','u1','running','m',1,?,1)",
        (ts,),
    )
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        conn1.execute(
            "INSERT INTO run(id, thread_id, user_id, status, model, max_turns,"
            " started_at, config_version) VALUES ('r2','t1','u1','zombie','m',1,?,1)",
            (ts,),
        )
    with pytest.raises(sqlite3.IntegrityError):
        conn1.execute(
            "INSERT INTO artifact(id, sha256, kind, media_type, size, storage, path,"
            " created_at) VALUES ('ar1',?,'file','text/x','4','path',?,?)",
            ("a" * 64, None, ts),
        )  # storage='path' 但 path 为 NULL -> CHECK
    with pytest.raises(sqlite3.IntegrityError):
        conn1.execute(
            "INSERT INTO users(id, email, pw_hash, pw_alg, max_concurrent_runs,"
            " daily_token_budget, created_at) VALUES"
            " ('u2','x@y','h','s',1,'lots of','2026-01-01T00:00:00+00:00')"
        )  # STRICT: TEXT 进不了 INTEGER 列
    with pytest.raises(sqlite3.IntegrityError):
        conn1.execute(
            "INSERT INTO message(id, thread_id, seq, role) VALUES ('m1','t1',1,'user')"
        )  # created_at NOT NULL：时间必须来自应用时钟，DB 不收默认值
    row = conn1.execute(
        "SELECT status FROM interrupt WHERE 0"
    )  # 占位：默认 status 由 seed 测试覆盖，这里验证 tool_call enum
    assert row.fetchone() is None
    with pytest.raises(sqlite3.IntegrityError):
        conn1.execute(
            "INSERT INTO tool_call(run_id, call_id, tool_name, namespace, status)"
            " VALUES ('r1','c1','x','alien','pending')"
        )  # namespace 闭集（§4）


async def test_migrated_db_drives_the_pool(db_path: Path) -> None:
    """T5.2 lifespan order end-to-end: migrate first (own connection),
    then the SqliteDatabase pool reads/writes the same file."""
    report = migrate_database(db_path)
    assert report.to_version == 2
    db = SqliteDatabase.open(db_path)
    try:
        ts = "2026-01-01T00:00:00+00:00"
        assert (
            await db.read(
                lambda c: c.execute("SELECT count(*) FROM users").fetchone()[0]
            )
            == 0
        )
        await db.write(
            lambda c: (
                c.execute(
                    "INSERT INTO users(id, email, pw_hash, pw_alg, max_concurrent_runs,"
                    " daily_token_budget, created_at) VALUES ('u1','a@b','h','s',1,1,?)",
                    (ts,),
                ).lastrowid
            )
        )
        assert (
            await db.read(
                lambda c: c.execute("SELECT count(*) FROM users").fetchone()[0]
            )
            == 1
        )
        assert (
            await db.read(lambda c: str(c.execute("PRAGMA journal_mode").fetchone()[0]))
            == "wal"
        )
    finally:
        await db.close()


# --- tool_call status CHECK vs the repo's authority (T6.2 lifecycle) -------------


_TC_STATUS_CHECK_RE = re.compile(r"CHECK \(status IN \(([^)]*)\)\)", re.DOTALL)


def test_tool_call_status_check_equals_the_repo_sets(
    conn1: sqlite3.Connection,
) -> None:
    """Same structural guarantee as ``run.status``, for the lifecycle T6.2
    settled: ``pending`` -> ``running`` -> one of ``completed``/``failed``/
    ``denied``/``cancelled``.

    ``cancelled`` exists because a cancelled call is an intent, not a tool error
    (invariant #3's audit half), and ``running`` exists because M7 parks a call in
    ``pending`` while a human decides — so the two must not collapse into one
    value. A drift here is invisible until a user reads a trace that says the
    wrong thing about their own cancel.
    """
    ddl = conn1.execute(
        "SELECT sql FROM sqlite_master WHERE name='tool_call'"
    ).fetchone()[0]
    match = _TC_STATUS_CHECK_RE.search(ddl)
    assert match, "the tool_call.status CHECK is not parseable — schema drift by hand"
    declared = set(re.findall(r"'([a-z_]+)'", match.group(1)))
    assert declared == tool_calls.TOOL_CALL_STATUSES, (
        f"DDL allows {sorted(declared)} but the repo allows "
        f"{sorted(tool_calls.TOOL_CALL_STATUSES)}"
    )
    assert declared == {
        "pending",
        "running",
        "completed",
        "failed",
        "denied",
        "cancelled",
    }


def test_tool_call_repo_sets_partition_the_status_set() -> None:
    """The code-side half: the repo would raise before the DB ever saw an unknown
    value, and the two halves of the set are disjoint (a row cannot be both
    in-flight and finished)."""
    assert not tool_calls.TOOL_CALL_ACTIVE & tool_calls.TOOL_CALL_TERMINAL
    assert (
        tool_calls.TOOL_CALL_ACTIVE | tool_calls.TOOL_CALL_TERMINAL
        == tool_calls.TOOL_CALL_STATUSES
    )
    assert "cancelled" in tool_calls.TOOL_CALL_TERMINAL


# --- interrupt status/type CHECK vs the repo's authority (T8.1 lifecycle) ---------


_I_STATUS_CHECK_RE = re.compile(r"CHECK \(status IN \(([^)]*)\)\)", re.DOTALL)
_I_TYPE_CHECK_RE = re.compile(r"CHECK \(type IN \(([^)]*)\)\)", re.DOTALL)


def test_interrupt_check_equals_the_repo_sets(conn1: sqlite3.Connection) -> None:
    """The row vocabulary T8.1 starts writing is the one 0001 froze: one open
    status and three absorbing ones, four HITL kinds. The reclaim narrowing
    reads ``status='pending'`` as an SQL literal, so a DDL-only or code-only
    value here would silently change *which rows a boot sweep keeps* — a
    guarantee that has to be structural, not reviewed by eye each time."""
    ddl = conn1.execute(
        "SELECT sql FROM sqlite_master WHERE name='interrupt'"
    ).fetchone()[0]
    smatch = _I_STATUS_CHECK_RE.search(ddl)
    assert smatch, "the interrupt.status CHECK is not parseable — schema drift by hand"
    declared = set(re.findall(r"'([a-z_]+)'", smatch.group(1)))
    assert declared == interrupts.INTERRUPT_STATUSES, (
        f"DDL allows {sorted(declared)} but the repo allows"
        f" {sorted(interrupts.INTERRUPT_STATUSES)}"
    )
    tmatch = _I_TYPE_CHECK_RE.search(ddl)
    assert tmatch, "the interrupt.type CHECK is not parseable — schema drift by hand"
    types = set(re.findall(r"'([a-z_]+)'", tmatch.group(1)))
    assert types == interrupts.INTERRUPT_TYPES, (
        f"DDL allows {sorted(types)} but the repo allows"
        f" {sorted(interrupts.INTERRUPT_TYPES)}"
    )


def test_interrupt_repo_sets_partition_the_status_set() -> None:
    """Code side: exactly one non-terminal status (the whole CAS protocol is
    built on ``status='pending'`` being the *only* claimable state), and the
    partition holds."""
    assert INTERRUPT_PENDING not in INTERRUPT_TERMINAL
    assert {INTERRUPT_PENDING} | INTERRUPT_TERMINAL == INTERRUPT_STATUSES


# --- attachment.status vs the repo sets (T14.2, ADR-016) -------------------------


def _seed_user_thread(conn: sqlite3.Connection) -> None:
    ts = "2026-01-01T00:00:00+00:00"
    conn.execute(
        "INSERT INTO users(id, email, pw_hash, pw_alg, max_concurrent_runs,"
        " daily_token_budget, created_at) VALUES ('ur','ur@x.test','h','s',1,10,?)",
        (ts,),
    )
    conn.execute(
        "INSERT INTO thread(id, user_id, model, permission_mode, created_at,"
        " updated_at) VALUES ('tr','ur','m','default',?,?)",
        (ts, ts),
    )


def _insert_attachment(
    conn: sqlite3.Connection, aid: str, *, status: str, consumed_at: str | None
) -> None:
    ts = "2026-01-01T00:00:00+00:00"
    conn.execute(
        "INSERT INTO attachment(id, user_id, thread_id, display_name, media_type,"
        " size, sha256, workdir_path, status, created_at, consumed_at)"
        " VALUES (?, 'ur', 'tr', 'f.txt', 'text/plain', 1, ?, 'attachments/tr/f.txt',"
        " ?, ?, ?)",
        (aid, "ab" * 32, status, ts, consumed_at),
    )


def test_attachment_status_check_equals_the_repo_sets(
    conn1: sqlite3.Connection,
) -> None:
    """The lifecycle T14.2 starts writing is the one 0002 froze: one open
    status, two absorbing ones. Every terminal write in the repo is a CAS on
    ``status='staged'``, so a DDL-only or code-only value would silently
    change which rows are claimable — the interrupt/tool_call guarantee,
    restated for the 15th table."""
    ddl = conn1.execute(
        "SELECT sql FROM sqlite_master WHERE name='attachment'"
    ).fetchone()[0]
    match = _I_STATUS_CHECK_RE.search(ddl)
    assert match, "the attachment.status CHECK is not parseable — schema drift by hand"
    declared = set(re.findall(r"'([a-z_]+)'", match.group(1)))
    assert declared == attachment_repo.ATTACHMENT_STATUSES, (
        f"DDL allows {sorted(declared)} but the repo allows"
        f" {sorted(attachment_repo.ATTACHMENT_STATUSES)}"
    )


def test_attachment_repo_sets_partition_the_status_set() -> None:
    assert attachment_repo.ATTACHMENT_STAGED not in attachment_repo.ATTACHMENT_TERMINAL
    assert {
        attachment_repo.ATTACHMENT_STAGED
    } | attachment_repo.ATTACHMENT_TERMINAL == attachment_repo.ATTACHMENT_STATUSES


def test_attachment_status_is_closed_and_pairing_enforced(
    conn1: sqlite3.Connection,
) -> None:
    """Three refusals, each the negative image of a repo promise: the status
    set is closed; ``consumed_at`` exists exactly for consumed rows (the
    interrupt.resolved_at pairing discipline); and there is deliberately NO
    UNIQUE on sha256 — dedup across users would resurrect the artifact-store
    collision ADR-016 exists to avoid, so two identical uploads must pass."""
    _seed_user_thread(conn1)
    with pytest.raises(sqlite3.IntegrityError, match="status IN"):
        _insert_attachment(conn1, "a0", status="queued", consumed_at=None)
    with pytest.raises(sqlite3.IntegrityError):
        _insert_attachment(conn1, "a1", status="consumed", consumed_at=None)
    with pytest.raises(sqlite3.IntegrityError):
        _insert_attachment(
            conn1,
            "a2",
            status="staged",
            consumed_at="2026-01-02T00:00:00+00:00",
        )
    _insert_attachment(conn1, "a3", status="staged", consumed_at=None)
    _insert_attachment(conn1, "a4", status="staged", consumed_at=None)  # same sha256
    assert (
        conn1.execute("SELECT count(*) FROM attachment").fetchone()[0] == 2
    )  # the two rejected pairs never landed
