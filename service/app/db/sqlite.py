"""SQLite connection factory and asyncio access layer (docs/plan.md T2.1).

ADR-003: stdlib ``sqlite3``, WAL + ``busy_timeout`` + a single-writer
executor. This module is the *only* place the service opens SQLite
connections; repos (T2.3+) go through :class:`SqliteDatabase` instead of
touching ``sqlite3`` themselves.

Threading model — the whole point of this module:

- **Writes** are serialized on one dedicated executor thread with one
  dedicated connection. The connection is created *on that thread* and
  keeps ``check_same_thread=True``, so SQLite itself enforces confinement
  if a caller ever captures the connection and abuses it. Executor
  submission order is execution order: two tasks' write transactions never
  interleave statements, and a mid-transaction ``await`` is impossible
  (a transaction runs to commit-or-rollback inside a single job).
- **Reads** run concurrently on a pool of *read-only* connections
  (``mode=ro`` — a write through them fails at the SQLite layer, not just
  by convention), each callback wrapped in one deferred read transaction
  so multi-statement reads see a single committed snapshot. WAL lets
  readers proceed even while the writer holds an open transaction; each
  read leases exactly one pooled connection
  (``check_same_thread=False`` is safe only because of that lease), and a
  lease is returned only after its executor job has truly finished, so one
  connection is never in two threads at once.
- **Cancellation**: an asyncio cancellation can interrupt an ``await``, not
  a running thread. A write transaction already started therefore always
  completes (commit or rollback) on its thread; the awaiting caller still
  sees ``CancelledError`` even if the write itself succeeded — callers
  that must know the outcome re-read. Transaction *finish* statements are
  additionally never dropped while queued (see
  :meth:`SqliteDatabase._await_job`), so a cancelled transaction can never
  leave the shared writer connection sitting inside an open transaction.

Transaction surfaces (both hold one process-wide write lock):

- :meth:`SqliteDatabase.write` — the primary one: a *sync* callback runs
  inside ``BEGIN IMMEDIATE`` … ``COMMIT``; raising rolls back. The
  callback is the transaction boundary; keep it short (no awaits inside
  are possible, by construction).
- :meth:`SqliteDatabase.transaction` — an async context manager for flows
  that must branch on results between statements (``row = await
  tx.query_one(...)``, then more statements). Every statement is a
  separate writer-thread job under the held write lock, so no other
  task's writes interleave.

Cross-thread footguns this API closes: calling ``db.write``/``db.read``/
``db.transaction`` from inside an active transaction of the same task
(including a sub-task spawned from it — the marker travels with the
context) is a usage error and raises instead of deadlocking on the write
lock or returning stale reads; ``BEGIN``/``COMMIT`` inside a callback, or
a second connection writing to the same file outside this module, are
unsupported usage (before the pool exists — startup migrations, T2.2 —
use :func:`open_connection` directly and close it).

Fail-fast per ADR-003: SQLite < 3.37 (no UPSERT / JSON1 guarantees) or a
filesystem where WAL cannot be enabled raises :class:`SqliteConfigError`
at connect time rather than degrading silently.
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import suppress
from contextvars import ContextVar, Token
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Any, Self, TypeVar

T = TypeVar("T")

# ADR-003 names 3.37 as the floor (UPSERT + JSON1); older libraries fail
# at open time, never mid-migration.
MIN_SQLITE_VERSION: tuple[int, int] = (3, 37)

# plan §6: `PRAGMA busy_timeout=5000` — covers the only remaining lock
# source: an external writer (a CLI debugging the same file). Inside this
# process the single writer serializes by design.
DEFAULT_BUSY_TIMEOUT_MS = 5000

# Concurrent readers beyond this queue instead of failing; WAL reads are
# short indexed queries, and 4 comfortably covers the fan-out this service
# sees (an SSE replay polling while a run appends events).
DEFAULT_READ_CONNECTIONS = 4

# WAL-safe pairing: fsync happens at checkpoint, not per commit. Losing
# the last commits on *power* loss is acceptable for v1 (ADR-014: single
# node, event_log is append-only, clients retry); process crashes never
# lose committed data. `FULL` is available for deployments that disagree.
DEFAULT_SYNCHRONOUS = "NORMAL"
_ALLOWED_SYNCHRONOUS = frozenset({"OFF", "NORMAL", "FULL", "EXTRA"})

# sqlite3.Row: indexable by name and position, convertible with
# ``dict(row)`` in repos.
Row = sqlite3.Row

Params = Sequence[Any] | Mapping[str, Any]


class SqliteError(RuntimeError):
    """Base for this module's own errors. sqlite3 failures raise the
    standard :mod:`sqlite3` classes instead, so repos keep distinguishing
    ``IntegrityError`` and friends."""


class SqliteConfigError(SqliteError):
    """The database cannot be opened *as specified* (old SQLite, WAL
    refused, invalid pragma values). Fail fast, per ADR-003."""


class SqliteUsageError(SqliteError):
    """Programming error against this API (nested transaction, use after
    close). Correct code never hits these; they stay plain RuntimeErrors,
    not AppError subclasses."""


def _require_supported_version() -> None:
    if sqlite3.sqlite_version_info < MIN_SQLITE_VERSION:
        got = ".".join(str(part) for part in sqlite3.sqlite_version_info)
        want = ".".join(str(part) for part in MIN_SQLITE_VERSION)
        raise SqliteConfigError(
            f"sqlite library version {got} is below the required {want} "
            "(UPSERT + JSON1, ADR-003); upgrade the deployment environment"
        )


def _validate_pragma_options(busy_timeout_ms: int, synchronous: str) -> None:
    if busy_timeout_ms < 0:
        raise SqliteConfigError(f"busy_timeout_ms must be >= 0 (got {busy_timeout_ms})")
    if synchronous.upper() not in _ALLOWED_SYNCHRONOUS:
        raise SqliteConfigError(
            f"synchronous must be one of {sorted(_ALLOWED_SYNCHRONOUS)} "
            f"(got {synchronous!r})"
        )


def open_connection(
    path: Path | str,
    *,
    readonly: bool = False,
    busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
    synchronous: str = DEFAULT_SYNCHRONOUS,
) -> sqlite3.Connection:
    """Connection factory applying the plan §6 pragma set, fail-fast.

    * Writer (``readonly=False``): creates the parent directory, enables
      WAL (and verifies it actually took — filesystems that refuse it
      would silently downgrade to a locking-hostile journal), sets
      ``busy_timeout``, ``foreign_keys``, ``synchronous``. Stays
      ``check_same_thread=True``: the connection belongs to one thread.
    * Reader (``readonly=True``): opened via ``mode=ro`` so writes raise
      at the SQLite layer; the DB (and its WAL sidecars) must already
      exist. ``check_same_thread=False``: :class:`SqliteDatabase` leases
      each pooled connection to one thread at a time.

    ``isolation_level=None`` everywhere: pysqlite's implicit-transaction
    magic is off; this module controls ``BEGIN`` explicitly.
    """
    _require_supported_version()
    _validate_pragma_options(busy_timeout_ms, synchronous)
    resolved = Path(path).resolve()
    if readonly:
        uri = resolved.as_uri() + "?mode=ro"
    else:
        resolved.parent.mkdir(parents=True, exist_ok=True)
        uri = resolved.as_uri()
    conn = sqlite3.connect(
        uri,
        uri=True,
        isolation_level=None,
        check_same_thread=not readonly,
    )
    # Attribute rather than the connect() kwarg: typeshed types the kwarg
    # as `Callable[[Cursor], RowFactory]`, which the Row *type* itself
    # (the documented form) does not satisfy.
    conn.row_factory = Row
    try:
        conn.execute(f"PRAGMA busy_timeout={busy_timeout_ms}")
        conn.execute("PRAGMA foreign_keys=ON")
        if not readonly:
            conn.execute(f"PRAGMA synchronous={synchronous.upper()}")
            mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            if str(mode).lower() != "wal":
                raise SqliteConfigError(
                    f"cannot enable WAL on {resolved} (journal_mode returned "
                    f"{mode!r}); the filesystem does not support it (ADR-003)"
                )
        # Verify, don't trust: a silently reset busy_timeout would turn
        # lock contention into spurious OperationalErrors.
        if int(conn.execute("PRAGMA busy_timeout").fetchone()[0]) != busy_timeout_ms:
            raise SqliteConfigError(
                f"PRAGMA busy_timeout read-back mismatch on {resolved}"
            )
        if int(conn.execute("PRAGMA foreign_keys").fetchone()[0]) != 1:
            raise SqliteConfigError(
                f"PRAGMA foreign_keys read-back mismatch on {resolved}"
            )
    except Exception:
        conn.close()
        raise
    return conn


@dataclass(frozen=True)
class WriteResult:
    """Outcome of one DML statement (``lastrowid`` is None for non-INSERT)."""

    rowcount: int
    lastrowid: int | None


def _execute(conn: sqlite3.Connection, sql: str, params: Params) -> WriteResult:
    cur = conn.execute(sql, params)
    return WriteResult(cur.rowcount, cur.lastrowid)


def _executemany(conn: sqlite3.Connection, sql: str, seq: Sequence[Params]) -> int:
    return conn.executemany(sql, seq).rowcount


def _query(conn: sqlite3.Connection, sql: str, params: Params) -> list[Row]:
    return list(conn.execute(sql, params).fetchall())


class Transaction:
    """Handle for an open async transaction (``db.transaction()``).

    Every method is one writer-thread job; the enclosing
    :class:`_TransactionContext` holds the write lock across the whole
    block, so statements between ``BEGIN IMMEDIATE`` and ``COMMIT`` are
    contiguous in writer-thread time even though the *body* awaits
    between them. The handle is sealed when the ``async with`` block
    exits; using it afterwards raises.
    """

    def __init__(self, db: SqliteDatabase) -> None:
        self._db = db
        self._sealed = False

    @property
    def active(self) -> bool:
        """True while the enclosing ``async with`` body is running."""
        return not self._sealed

    async def execute(self, sql: str, params: Params = ()) -> WriteResult:
        """Run one DML (or DDL) statement; returns rowcount/lastrowid.

        For ``INSERT ... RETURNING`` use :meth:`query` instead — execute
        does not fetch rows.
        """
        return await self._job(
            lambda: _execute(self._db._require_writer_conn(), sql, params)
        )

    async def executemany(self, sql: str, seq: Iterable[Params]) -> int:
        """Batch DML (delta batching, T2.3); returns total rowcount."""
        rows = list(seq)
        return await self._job(
            lambda: _executemany(self._db._require_writer_conn(), sql, rows)
        )

    async def query(self, sql: str, params: Params = ()) -> list[Row]:
        """Read *inside* the transaction — sees its own uncommitted
        writes; the reader pool deliberately does not (until commit)."""
        return await self._job(
            lambda: _query(self._db._require_writer_conn(), sql, params)
        )

    async def query_one(self, sql: str, params: Params = ()) -> Row | None:
        rows = await self.query(sql, params)
        return rows[0] if rows else None

    async def _job(self, fn: Callable[[], T]) -> T:
        if self._sealed:
            raise SqliteUsageError("transaction handle used after its block exited")
        return await self._db._submit_writer(fn, drop_if_cancelled=True)


# Marker for "this task (or a sub-task) is inside db.transaction()";
# write/read/re-enter consult it (see module docstring). There is one
# database instance per process (ADR-014); the check is by identity so
# unrelated instances would not be blocked, but none exist.
_ACTIVE_TX: ContextVar[SqliteDatabase | None] = ContextVar(
    "vanilla_db_active_tx", default=None
)


class SqliteDatabase:
    """Asyncio facade over one SQLite file: single writer + concurrent readers.

    Construct with :meth:`open` (synchronous; connects the writer so
    directory creation and pragma errors surface immediately). Close with
    :meth:`close` at shutdown (T13.5 wires it into the app lifespan).
    One instance per file, bound to the loop its methods are first driven
    from (ADR-014: one process, one loop).
    """

    def __init__(
        self,
        path: Path,
        *,
        busy_timeout_ms: int,
        synchronous: str,
        read_connections: int,
    ) -> None:
        self._path = path
        self._busy_timeout_ms = busy_timeout_ms
        self._synchronous = synchronous
        self._read_connections = read_connections

        self._writer_conn: sqlite3.Connection | None = None
        self._writer_executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="db-writer"
        )
        self._read_executor: ThreadPoolExecutor | None = None
        self._read_conns: list[sqlite3.Connection] = []
        self._read_pool: asyncio.Queue[sqlite3.Connection] = asyncio.Queue()

        self._write_lock = asyncio.Lock()
        self._closed = True  # flipped False by open(), guarded by the lock

    # --- lifecycle -----------------------------------------------------------

    @classmethod
    def open(
        cls,
        path: Path | str,
        *,
        busy_timeout_ms: int = DEFAULT_BUSY_TIMEOUT_MS,
        synchronous: str = DEFAULT_SYNCHRONOUS,
        read_connections: int = DEFAULT_READ_CONNECTIONS,
    ) -> Self:
        """Open the database (writer connection + read pool) — fail fast.

        Synchronous by design: callers reach it from startup code
        (lifespan, CLIs) independent of a running loop.
        Raises:
            SqliteConfigError: unsupported SQLite/WAL/filesystem, invalid
                options, unwritable path.
        """
        if read_connections < 1:
            raise SqliteConfigError(
                f"read_connections must be >= 1 (got {read_connections})"
            )
        _validate_pragma_options(busy_timeout_ms, synchronous)
        db = cls(
            Path(path),
            busy_timeout_ms=busy_timeout_ms,
            synchronous=synchronous,
            read_connections=read_connections,
        )
        try:
            # The writer connection MUST be created on the writer thread
            # (check_same_thread stays ON). submit().result() is safe
            # here: the executor is idle and no loop is involved yet.
            db._writer_conn = db._writer_executor.submit(
                open_connection,
                db._path,
                readonly=False,
                busy_timeout_ms=busy_timeout_ms,
                synchronous=synchronous,
            ).result()
            db._read_executor = ThreadPoolExecutor(
                max_workers=read_connections, thread_name_prefix="db-read"
            )
            for _ in range(read_connections):
                conn = open_connection(
                    db._path,
                    readonly=True,
                    busy_timeout_ms=busy_timeout_ms,
                    synchronous=synchronous,
                )
                db._read_conns.append(conn)
                db._read_pool.put_nowait(conn)
        except Exception:
            db._close_sync_best_effort()
            raise
        db._closed = False
        return db

    def _close_sync_best_effort(self) -> None:
        """Cleanup for a half-opened instance (no loop available): close
        whatever exists, never mask the original error."""
        for conn in self._read_conns:
            with suppress(Exception):
                conn.close()
        self._read_conns.clear()
        if self._read_executor is not None:
            self._read_executor.shutdown(wait=False)
            self._read_executor = None
        conn, self._writer_conn = self._writer_conn, None
        if conn is not None:
            with suppress(Exception):
                # Still on the writer thread; if the thread never got the
                # job the object is dead anyway — best effort.
                self._writer_executor.submit(conn.close).result(timeout=5)
        self._writer_executor.shutdown(wait=False)

    @property
    def path(self) -> Path:
        return self._path

    @property
    def closed(self) -> bool:
        return self._closed

    async def close(self) -> None:
        """Drain and close. Idempotent.

        Waits for any in-flight write/transaction (the write lock), then
        closes the writer connection on its thread and shuts the read pool
        down after its queued jobs drained. Reads that were waiting on the
        pool may still fail afterwards with a closed-connection error —
        shutdown callers must expect that (T13.5).
        """
        if self._closed:
            return
        async with self._write_lock:
            self._closed = True
            if self._writer_conn is not None:
                conn, self._writer_conn = self._writer_conn, None
                await self._submit_writer(conn.close, drop_if_cancelled=False)
            self._writer_executor.shutdown(wait=False)
        executor, self._read_executor = self._read_executor, None
        if executor is not None:
            # shutdown in a helper thread: it waits for queued read jobs,
            # and close() must not block the loop doing the waiting.
            await asyncio.get_running_loop().run_in_executor(None, executor.shutdown)
        for conn in self._read_conns:
            with suppress(sqlite3.Error):
                conn.close()
        self._read_conns.clear()

    # --- primary API -----------------------------------------------------------

    async def write(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        """Run *fn* on the writer connection inside ``BEGIN IMMEDIATE`` …
        ``COMMIT``; any exception rolls the whole thing back and re-raises.

        *fn* is sync and receives the confined writer connection: do not
        store it, do not manage transactions on it. Return anything; a
        common idiom is the id of what was inserted.

        Atomicity: the callback is one executor job — it cannot be
        interleaved with another write, and cancellation can only abort it
        *before it starts* (queued); once running it commits or rolls back
        to completion on its thread.
        """
        self._check_open("write")
        self._check_not_in_transaction("write")
        async with self._write_lock:
            return await self._submit_writer(
                lambda: self._run_in_txn(fn), drop_if_cancelled=True
            )

    async def read(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        """Run *fn* on a pooled read-only connection (concurrent with the
        writer, per WAL). Sees the last **committed** state, never an
        in-flight transaction's own writes — read those through the
        :class:`Transaction` handle instead.

        Snapshot semantics: the whole callback runs inside one deferred
        read transaction, so every statement in it observes the *same*
        committed snapshot (a multi-statement read of parent+child counts
        cannot observe a half-applied write between the statements).
        Without this, each statement would get its own implicit snapshot
        and repos would re-implement BEGIN ad hoc. Do not manage
        transactions on the connection inside *fn*.

        The connection lease is returned only after its job finished, even
        across cancellation, so leases cannot go concurrent.
        """
        self._check_open("read")
        self._check_not_in_transaction("read")
        pool = self._read_pool
        executor = self._read_executor
        if executor is None:  # closed while we were scheduled
            raise SqliteUsageError("read on a closed database")
        conn = await pool.get()
        try:
            # drop_if_cancelled=False: even a cancellation arriving before
            # the job starts leaves conn safely unused, but waiting for
            # completion is the simpler invariant to keep true.
            job = executor.submit(self._run_in_snapshot, conn, fn)
            return await self._await_job(job, drop_if_cancelled=False)
        finally:
            pool.put_nowait(conn)

    def transaction(self) -> _TransactionContext:
        """Async context manager for one write transaction::

            async with db.transaction() as tx:
                row = await tx.query_one("SELECT id FROM t WHERE v=?", (v,))
                if row is None:
                    await tx.execute("INSERT INTO t(v) VALUES(?)", (v,))

        Holds the write lock across the block; commits on clean exit,
        rolls back on *any* exception including cancellation (the
        rollback itself cannot be dropped — see :meth:`_await_job`).
        Cannot be nested, and no ``write``/``read`` may be issued from the
        same task inside it.
        """
        return _TransactionContext(self)

    # --- internals -----------------------------------------------------------

    def _run_in_txn(self, fn: Callable[[sqlite3.Connection], T]) -> T:
        conn = self._require_writer_conn()
        conn.execute("BEGIN IMMEDIATE")
        try:
            out = fn(conn)
        except BaseException:
            # conn.rollback() is a safe no-op if the transaction already
            # ended inside fn; the original error keeps precedence.
            conn.rollback()
            raise
        conn.commit()
        return out

    def _run_in_snapshot(
        self, conn: sqlite3.Connection, fn: Callable[[sqlite3.Connection], T]
    ) -> T:
        # Deferred BEGIN: in WAL a reader never blocks on the write lock;
        # the snapshot is taken at fn's first statement. Commit on success;
        # any error rolls back so the pooled connection returns to the
        # queue WITHOUT a lingering snapshot (the next borrower would
        # otherwise read stale data off it).
        conn.execute("BEGIN")
        try:
            out = fn(conn)
        except BaseException:
            conn.rollback()
            raise
        conn.commit()
        return out

    def _require_writer_conn(self) -> sqlite3.Connection:
        if self._writer_conn is None:  # closed under us / misuse
            raise SqliteUsageError("database is closed")
        return self._writer_conn

    def _check_open(self, what: str) -> None:
        if self._closed:
            raise SqliteUsageError(f"{what} on a closed database")

    def _check_not_in_transaction(self, what: str) -> None:
        if _ACTIVE_TX.get() is self:
            raise SqliteUsageError(
                f"{what}() inside an active transaction of this task: "
                "use the Transaction handle (write would deadlock on the "
                "write lock, read would miss the transaction's own writes)"
            )

    async def _submit_writer(
        self, fn: Callable[[], T], *, drop_if_cancelled: bool
    ) -> T:
        """Run one job on the writer thread; see :meth:`_await_job` for
        the cancellation contract."""
        job = self._writer_executor.submit(fn)
        return await self._await_job(job, drop_if_cancelled=drop_if_cancelled)

    async def _await_job(self, job: Future[T], *, drop_if_cancelled: bool) -> T:
        """Await an executor job such that the *thread job's completion*
        is always observed before we release whatever it borrowed (a
        connection lease, an open transaction), however many times this
        task is cancelled.

        Cancellation arriving while the job is still queued:
        ``drop_if_cancelled`` cancels it (never ran — nothing to undo) and
        re-raises immediately; without that flag we keep waiting until
        the job is done either way. Cancellation arriving while the job
        runs: we always wait for the job to finish, then re-raise —
        callers see ``CancelledError`` even if the underlying write
        committed (a thread cannot be interrupted mid-sqlite3-call; that
        is inherent to thread offloading, documented at module level).
        """
        loop = asyncio.get_running_loop()
        finished = asyncio.Event()
        job.add_done_callback(lambda _f: loop.call_soon_threadsafe(finished.set))
        cancelled = False
        while not job.done():
            try:
                await finished.wait()
            except asyncio.CancelledError:
                if drop_if_cancelled and not job.done() and job.cancel():
                    raise
                cancelled = True
        try:
            result = job.result()  # propagates the job's own exception
        except BaseException as exc:
            # Cancellation outranks a job failure for the caller, but the
            # failure must stay visible (integrity errors, busy timeouts)
            # — it rides along as __cause__.
            if cancelled:
                raise asyncio.CancelledError from exc
            raise
        if cancelled:
            raise asyncio.CancelledError
        return result


class _TransactionContext:
    """Awaitable context manager returned by :meth:`SqliteDatabase.transaction`.

    A class (not ``@asynccontextmanager``) so the cancel-safe finish
    logic lives in ordinary methods: throwing into a suspended
    generator's ``yield`` while the host task is being cancelled is
    exactly where cleanup statements get lost.
    """

    def __init__(self, db: SqliteDatabase) -> None:
        self._db = db
        self._tx: Transaction | None = None
        self._token: Token[SqliteDatabase | None] | None = None

    async def __aenter__(self) -> Transaction:
        db = self._db
        db._check_open("transaction")
        db._check_not_in_transaction("transaction")
        await db._write_lock.acquire()
        try:
            conn = db._require_writer_conn()
            # BEGIN must reach the thread even under immediate
            # cancellation, or we would release the lock with an open
            # transaction nobody rolls back. If the wait itself was
            # cancelled after BEGIN ran, roll back here.
            await db._submit_writer(
                lambda: conn.execute("BEGIN IMMEDIATE"), drop_if_cancelled=False
            )
        except BaseException:
            await self._rollback_quietly()
            db._write_lock.release()
            raise
        tx = Transaction(db)
        self._tx = tx
        self._token = _ACTIVE_TX.set(db)
        return tx

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        db = self._db
        tx = self._tx
        assert tx is not None
        try:
            if exc_type is None:
                await self._commit_quietly_or_raise()
            else:
                await self._rollback_quietly()
        finally:
            tx._sealed = True
            if self._token is not None:
                _ACTIVE_TX.reset(self._token)
                self._token = None
            db._write_lock.release()

    async def _commit_quietly_or_raise(self) -> None:
        conn = self._db._require_writer_conn()
        try:
            # Critical: the body completed; dropping the COMMIT under a
            # late cancellation would silently lose the transaction.
            await self._db._submit_writer(conn.commit, drop_if_cancelled=False)
        except asyncio.CancelledError:
            # Cancelled during the commit wait — the statement still ran
            # to completion; roll back whatever could be left open (a
            # no-op when the commit succeeded) and re-raise.
            await self._rollback_quietly()
            raise

    async def _rollback_quietly(self) -> None:
        conn = self._db._writer_conn
        if conn is None:  # closed mid-flight (only reachable at shutdown races)
            return
        try:
            await self._db._submit_writer(conn.rollback, drop_if_cancelled=False)
        except (asyncio.CancelledError, sqlite3.Error):
            # Rollback is critical; _await_job guarantees the statement
            # completed on the writer thread before raising, so "quiet"
            # here is about the *wait*, not about leaving the txn open.
            pass
