"""Unit tests for app.db.sqlite (docs/plan.md T2.1).

The headline gate from the plan's verification column: 200 concurrent
write transactions against a temp-file database with no
``database is locked``. Everything else pins the module contract:
pragma set + fail-fast at the factory, thread confinement, transaction
commit/rollback/nesting/cancellation semantics, and the read-pool
visibility rules (readers see committed state only; the transaction
handle sees its own writes).
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import pytest

from app.db.sqlite import (
    DEFAULT_BUSY_TIMEOUT_MS,
    MIN_SQLITE_VERSION,
    Row,
    SqliteConfigError,
    SqliteDatabase,
    SqliteUsageError,
    Transaction,
    WriteResult,
    open_connection,
)

CREATE_T = (
    "CREATE TABLE t (id INTEGER PRIMARY KEY AUTOINCREMENT, v INTEGER NOT NULL UNIQUE)"
)
CREATE_PARENT = "CREATE TABLE parent (id INTEGER PRIMARY KEY)"
CREATE_CHILD = (
    "CREATE TABLE child (id INTEGER PRIMARY KEY, "
    "pid INTEGER NOT NULL REFERENCES parent(id))"
)


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[SqliteDatabase]:
    d = SqliteDatabase.open(tmp_path / "vanilla.db")
    try:
        yield d
    finally:
        await d.close()


@pytest.fixture
async def db_t(db: SqliteDatabase) -> AsyncIterator[SqliteDatabase]:
    """Database with table ``t`` already created."""
    await db.write(lambda conn: conn.execute(CREATE_T).rowcount)
    yield db


def ins_op(i: int) -> Callable[[sqlite3.Connection], int]:
    def op(conn: sqlite3.Connection) -> int:
        return conn.execute("INSERT INTO t(v) VALUES(?)", (i,)).rowcount

    return op


def count_op(table: str = "t") -> Callable[[sqlite3.Connection], int]:
    def op(conn: sqlite3.Connection) -> int:
        row: Row | None = conn.execute(f"SELECT count(*) AS n FROM {table}").fetchone()
        assert row is not None
        return int(row["n"])

    return op


# --- connection factory ---------------------------------------------------------


def test_factory_applies_pragma_set(tmp_path: Path) -> None:
    conn = open_connection(tmp_path / "sub" / "vanilla.db")  # parent created
    try:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert (
            conn.execute("PRAGMA busy_timeout").fetchone()[0] == DEFAULT_BUSY_TIMEOUT_MS
        )
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 1  # NORMAL
        # Explicit-BEGIN discipline: no pysqlite implicit-transaction magic.
        assert conn.isolation_level is None
        assert conn.in_transaction is False
        conn.execute(CREATE_T)
        conn.execute("INSERT INTO t(v) VALUES (1)")
        assert conn.in_transaction is False  # autocommitted
        assert conn.execute("SELECT v FROM t").fetchone()[0] == 1
    finally:
        conn.close()


def test_factory_rejects_old_sqlite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ancient = (MIN_SQLITE_VERSION[0] - 1, 0, 0)
    monkeypatch.setattr(sqlite3, "sqlite_version_info", ancient)
    with pytest.raises(SqliteConfigError, match="below the required"):
        open_connection(tmp_path / "vanilla.db")
    with pytest.raises(SqliteConfigError):
        SqliteDatabase.open(tmp_path / "other.db")
    # Boundary: exactly the floor version is accepted (ADR-003).
    monkeypatch.setattr(sqlite3, "sqlite_version_info", (*MIN_SQLITE_VERSION, 0))
    open_connection(tmp_path / "ok.db").close()


def test_factory_rejects_invalid_options(tmp_path: Path) -> None:
    with pytest.raises(SqliteConfigError, match="busy_timeout_ms"):
        open_connection(tmp_path / "a.db", busy_timeout_ms=-1)
    with pytest.raises(SqliteConfigError, match="synchronous"):
        open_connection(tmp_path / "a.db", synchronous="WHEN_I_WAS_YOUNG")
    with pytest.raises(SqliteConfigError, match="read_connections"):
        SqliteDatabase.open(tmp_path / "a.db", read_connections=0)


def test_reader_connections_are_physically_readonly(tmp_path: Path) -> None:
    writer = open_connection(tmp_path / "vanilla.db")
    writer.execute(CREATE_T)  # autocommit: no explicit BEGIN involved
    # No file yet -> a ro open must fail, not create one.
    with pytest.raises(sqlite3.OperationalError):
        open_connection(tmp_path / "missing.db", readonly=True).close()
    reader = open_connection(tmp_path / "vanilla.db", readonly=True)
    try:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            reader.execute("INSERT INTO t(v) VALUES (1)")
    finally:
        reader.close()
        writer.close()


async def test_foreign_keys_enforced(db: SqliteDatabase) -> None:
    await db.write(lambda conn: conn.execute(CREATE_PARENT).rowcount)
    await db.write(lambda conn: conn.execute(CREATE_CHILD).rowcount)
    with pytest.raises(sqlite3.IntegrityError):
        await db.write(
            lambda conn: (
                conn.execute("INSERT INTO child(id, pid) VALUES (1, 404)").rowcount
            )
        )
    assert await db.read(count_op("child")) == 0


# --- single writer + concurrent readers (the T2.1 gate) ---------------------------


async def test_two_hundred_concurrent_writes_no_database_locked(
    db_t: SqliteDatabase,
) -> None:
    """The verification row of T2.1: 200 parallel write transactions,
    interleaved with live readers, against a temp-file DB, without a
    single ``database is locked``. (If it ever regresses, the gather
    raises sqlite3.OperationalError and this test fails.)"""
    write_threads: set[int] = set()

    async def one(i: int) -> None:
        await asyncio.sleep(0)  # force maximal task interleaving
        rowcount, ident = await db_t.write(
            lambda conn: (
                conn.execute("INSERT INTO t(v) VALUES(?)", (i,)).rowcount,
                threading.get_ident(),
            )
        )
        assert rowcount == 1
        write_threads.add(ident)

    async def poll() -> None:
        for _ in range(10):
            await asyncio.sleep(0)
            n = await db_t.read(count_op())
            assert 0 <= n <= 200

    await asyncio.gather(*[one(i) for i in range(200)], *[poll() for _ in range(5)])

    row = await db_t.read(
        lambda conn: conn.execute("SELECT count(*) AS n, sum(v) AS s FROM t").fetchone()
    )
    assert row["n"] == 200
    assert row["s"] == sum(range(200))
    # Exactly one writer thread, and it is neither the event loop thread
    # nor any read-pool thread.
    assert len(write_threads) == 1
    assert next(iter(write_threads)) != threading.get_ident()
    read_threads = {
        await db_t.read(lambda _conn: threading.get_ident()) for _ in range(8)
    }
    assert read_threads.isdisjoint(write_threads)
    assert threading.get_ident() not in read_threads


async def test_busy_timeout_absorbs_external_writer(db_t: SqliteDatabase) -> None:
    """A second process/connection holding the write lock for a short
    time must cost latency, not errors (that is what busy_timeout=5000 is
    for), and readers keep flowing while the writer waits."""
    path = db_t.path
    raw = open_connection(path)
    try:
        raw.execute("BEGIN IMMEDIATE")
        raw.execute("INSERT INTO t(v) VALUES (999)")

        waiter: asyncio.Task[int] = asyncio.create_task(db_t.write(ins_op(1000)))
        await asyncio.sleep(0.05)
        assert not waiter.done()  # parked in SQLite's busy handler, no error
        # WAL: readers are never blocked by the writer.
        assert await db_t.read(count_op()) == 0

        raw.commit()
        assert await waiter == 1
        assert await db_t.read(count_op()) == 2
    finally:
        raw.close()


# --- write() transactions ----------------------------------------------------------


async def test_write_returns_value_and_commits(db_t: SqliteDatabase) -> None:
    lastrowid = await db_t.write(
        lambda conn: conn.execute("INSERT INTO t(v) VALUES (7)").lastrowid
    )
    assert lastrowid == 1
    assert await db_t.read(count_op()) == 1


async def test_write_rolls_back_on_python_error(db_t: SqliteDatabase) -> None:
    with pytest.raises(ValueError, match="nope"):

        def op(conn: sqlite3.Connection) -> int:
            conn.execute("INSERT INTO t(v) VALUES (1)")
            raise ValueError("nope")

        await db_t.write(op)
    assert await db_t.read(count_op()) == 0


async def test_write_rolls_back_on_integrity_error(db_t: SqliteDatabase) -> None:
    """A UNIQUE violation inside the callback must undo the whole
    transaction, including the statements that succeeded before it."""

    def op(conn: sqlite3.Connection) -> int:
        conn.execute("INSERT INTO t(v) VALUES (1)")
        conn.execute("INSERT INTO t(v) VALUES (2)")
        conn.execute("INSERT INTO t(v) VALUES (1)")  # clash -> IntegrityError
        return 3

    with pytest.raises(sqlite3.IntegrityError):
        await db_t.write(op)
    assert await db_t.read(count_op()) == 0


# --- transaction() context manager ---------------------------------------------------


async def test_transaction_commits_and_sees_own_writes(db_t: SqliteDatabase) -> None:
    started = asyncio.Event()
    park = asyncio.Event()
    seen_in_tx: list[Row] = []

    async def body() -> None:
        async with db_t.transaction() as tx:
            res = await tx.execute("INSERT INTO t(v) VALUES (1)", ())
            assert isinstance(res, WriteResult) and res.rowcount == 1
            assert res.lastrowid == 1
            row = await tx.query_one("SELECT v FROM t WHERE v = 1")
            assert row is not None
            seen_in_tx.append(row)
            started.set()
            await park.wait()
            await tx.executemany("INSERT INTO t(v) VALUES (?)", [(2,), (3,)])

    task = asyncio.create_task(body())
    await started.wait()
    # The pooled readers see the *committed* state only: the open
    # transaction is invisible to them until commit.
    assert await db_t.read(count_op()) == 0
    park.set()
    await task
    assert len(seen_in_tx) == 1 and seen_in_tx[0]["v"] == 1
    assert await db_t.read(count_op()) == 3


async def test_transaction_rolls_back_on_exception(db_t: SqliteDatabase) -> None:
    with pytest.raises(RuntimeError, match="boom"):
        async with db_t.transaction() as tx:
            await tx.execute("INSERT INTO t(v) VALUES (1)")
            rowcount = await tx.executemany("INSERT INTO t(v) VALUES (?)", [(2,), (3,)])
            assert rowcount == 2
            raise RuntimeError("boom")
    assert await db_t.read(count_op()) == 0
    # The writer connection recovered cleanly (no dangling transaction):
    assert await db_t.write(ins_op(9)) == 1


async def test_transaction_rolls_back_on_cancellation(db_t: SqliteDatabase) -> None:
    started = asyncio.Event()
    park = asyncio.Event()

    async def body() -> None:
        async with db_t.transaction() as tx:
            await tx.execute("INSERT INTO t(v) VALUES (1)")
            started.set()
            await park.wait()  # cancelled here, between statements

    task = asyncio.create_task(body())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await db_t.read(count_op()) == 0
    # Lock released, connection clean: both transaction surfaces still work.
    assert await db_t.write(ins_op(5)) == 1
    async with db_t.transaction() as tx:
        await tx.execute("INSERT INTO t(v) VALUES (6)")
    assert await db_t.read(count_op()) == 2


async def test_cancelled_write_completes_before_propagating_cancellation(
    db_t: SqliteDatabase,
) -> None:
    """A transaction already running on the writer thread cannot be
    interrupted: cancelling the await waits for commit-or-rollback, then
    re-raises CancelledError. Here the transaction *commits* while the
    caller is being cancelled — the documented outcome."""
    gate = threading.Event()

    def op(conn: sqlite3.Connection) -> int:
        conn.execute("INSERT INTO t(v) VALUES (1)")
        gate.wait(10)
        return 1

    task = asyncio.create_task(db_t.write(op))
    await asyncio.sleep(0.05)  # let the job pick up and park on the gate
    task.cancel()
    gate.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await db_t.read(count_op()) == 1


async def test_transaction_atomicity_under_concurrent_pairs(
    db_t: SqliteDatabase,
) -> None:
    """Two correlated inserts in one transaction are never observed
    torn, even with other transactions hammering the same tables."""
    await db_t.write(lambda conn: conn.execute(CREATE_PARENT).rowcount)
    await db_t.write(lambda conn: conn.execute(CREATE_CHILD).rowcount)

    async def pair(i: int) -> None:
        async with db_t.transaction() as tx:
            await tx.execute("INSERT INTO parent(id) VALUES (?)", (i,))
            await asyncio.sleep(0)  # await *inside* the transaction
            await tx.execute("INSERT INTO child(id, pid) VALUES (?, ?)", (i + 1000, i))

    torn: list[tuple[int, int]] = []

    async def watch() -> None:
        for _ in range(40):
            await asyncio.sleep(0)
            np_, nc = await db_t.read(
                lambda conn: (
                    conn.execute("SELECT count(*) FROM parent").fetchone()[0],
                    conn.execute("SELECT count(*) FROM child").fetchone()[0],
                )
            )
            if np_ != nc:
                torn.append((np_, nc))

    await asyncio.gather(*[pair(i) for i in range(30)], *[watch() for _ in range(3)])
    assert torn == []
    assert await db_t.read(count_op("parent")) == 30
    assert await db_t.read(count_op("child")) == 30


# --- usage guards ---------------------------------------------------------------------


async def test_nesting_and_reentry_are_refused(db_t: SqliteDatabase) -> None:
    async with db_t.transaction() as tx:
        assert tx.active
        with pytest.raises(SqliteUsageError, match="inside an active transaction"):
            await db_t.write(ins_op(1))
        with pytest.raises(SqliteUsageError, match="inside an active transaction"):
            await db_t.read(count_op())
        with pytest.raises(SqliteUsageError, match="inside an active transaction"):
            async with db_t.transaction():
                pass  # pragma: no cover
        # Even a sub-task inherits the marker (contextvar semantics).
        with pytest.raises(SqliteUsageError, match="inside an active transaction"):
            await asyncio.gather(db_t.read(count_op()))
        await tx.execute("INSERT INTO t(v) VALUES (1)")
    assert not tx.active


async def test_sealed_handle_raises(db_t: SqliteDatabase) -> None:
    tx: Transaction
    async with db_t.transaction() as live:
        tx = live
    with pytest.raises(SqliteUsageError, match="after its block exited"):
        await tx.execute("INSERT INTO t(v) VALUES (1)")
    with pytest.raises(SqliteUsageError):
        await tx.query("SELECT 1")


async def test_use_after_close_raises_and_close_is_idempotent(
    db_t: SqliteDatabase,
) -> None:
    await db_t.close()
    assert db_t.closed
    with pytest.raises(SqliteUsageError, match="closed"):
        await db_t.write(ins_op(1))
    with pytest.raises(SqliteUsageError, match="closed"):
        await db_t.read(count_op())
    with pytest.raises(SqliteUsageError, match="closed"):
        async with db_t.transaction():
            pass
    await db_t.close()  # idempotent


# --- read pool --------------------------------------------------------------------------


async def test_failed_read_does_not_pin_the_pool_snapshot(
    db_t: SqliteDatabase,
) -> None:
    """An exception inside a read callback must end its snapshot
    transaction; a lingering BEGIN would make the next borrower of that
    pooled connection read stale data."""
    await db_t.write(ins_op(1))

    def boom(conn: sqlite3.Connection) -> int:
        conn.execute("SELECT count(*) FROM t").fetchone()
        raise RuntimeError("reader died mid-snapshot")

    with pytest.raises(RuntimeError, match="reader died"):
        await db_t.read(boom)
    await db_t.write(ins_op(2))
    assert await db_t.read(count_op()) == 2


async def test_reads_beyond_pool_size_queue_and_complete(
    db_t: SqliteDatabase,
) -> None:
    await db_t.write(ins_op(1))

    def slow_count(conn: sqlite3.Connection) -> int:
        row = conn.execute("SELECT count(*) AS n FROM t, t AS t2, t AS t3").fetchone()
        assert row is not None
        return int(row["n"])

    results = await asyncio.gather(*(db_t.read(slow_count) for _ in range(12)))
    assert results == [1] * 12


async def test_open_accepts_str_path_and_reopen_sees_data(tmp_path: Path) -> None:
    path = str(tmp_path / "vanilla.db")
    db = SqliteDatabase.open(path)
    try:
        await db.write(lambda conn: conn.execute(CREATE_T).rowcount)
        assert await db.write(ins_op(1)) == 1
    finally:
        await db.close()
    again = SqliteDatabase.open(path, read_connections=1)
    try:
        assert await again.read(count_op()) == 1
    finally:
        await again.close()
