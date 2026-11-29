"""`event_log` repository — append, replay, batched writes (docs/plan.md T2.3).

The truth stream (ADR-002): every externally visible run fact lands here,
`event_log.id` is the global SSE cursor (§7) and `(run_id, seq)` is the
run-local replay order (§3 invariant #2). Repos above this one (T2.4+)
never write events directly; the agent's EventRecorder (T4.x) drives this
one.

Design decisions:

- **Every method is principal-scoped (T2.4 rule, §8.2)**: writes verify the
  run belongs to the caller, reads JOIN ``event_log -> thread`` on the
  principal's user id. ``event_log`` has no user_id column of its own, so
  the predicate is enforced through the thread — a foreign thread id
  yields an empty replay and a foreign run id raises ``NotFoundError``
  (indistinguishable from missing, no existence oracle).
- **seq is DB-assigned, per run**: ``COALESCE(MAX(seq),0)+1`` inside the
  same write transaction as the INSERT. The single-writer connection
  (T2.1) serializes every write, so the read-then-insert cannot race —
  no conflict handling exists on this path by construction, and
  invariant #1 (only the run's task appends to its run) matches the
  schema's ``UNIQUE (run_id, seq)`` exactly.
- **Batched merged writes** (plan §12 "delta 批量合并写入"): many events
  merge into ONE writer transaction via :class:`EventBatcher`, never one
  transaction per token. Rows stay one-per-event — content-level delta
  coalescing is deliberately NOT done here: payload shapes (text delta vs
  reasoning vs tool args) are finalized in M4/M5, and merged rows would
  break the per-delta cursor granularity §7 promises SSE clients. A
  reconnecting client gets its gap closed by `replay`'s rows as-is.
- **Pull-based flush**: the batcher owns no background task. The caller
  (EventRecorder) flushes at its ``await`` boundaries via
  :meth:`EventBatcher.flush_if_due` and MUST force :meth:`flush` when a
  run reaches any terminal state or raises — so cancellation/error paths
  cannot strand buffered events (invariant #3's checkpoint discipline).
  Buffer age uses :mod:`app.core.clock` (FakeClock-testable).
- **Live fan-out timing is flush timing.** Deltas buffered for up to
  ``max_age_s`` reach the SSE hub only when flushed; that is the §12
  tradeoff made explicit, not an accident. The EventHub (T5.1) subscribes
  to flushed :class:`EventRef` lists.
- Redaction (§8.6) happens BEFORE `append` (recorder-side); this module
  stores payloads verbatim behind the schema's ``json_valid`` CHECK.

Scope guards: retention trimming is T13.5; the trace inspector's run-local
read path (`GET /runs/{id}/events?after_seq=`) lands with its API owner
(T5.x) — `replay` here is thread/cursor-oriented per §7.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from app.core import clock as clock_mod
from app.core.errors import NotFoundError
from app.core.principal import Principal

from .sqlite import SqliteDatabase

# §7 defaults; the API layer may override per call.
DEFAULT_REPLAY_LIMIT = 500
DEFAULT_BATCH_MAX_EVENTS = 64
# plan T2.3: "每 N 个或 200ms".
DEFAULT_BATCH_MAX_AGE_S = 0.2


class EventRef(NamedTuple):
    """What an append yields: the global cursor (``event_log.id``, SSE
    Last-Event-ID) and the run-local seq (§3 invariant #2)."""

    cursor: int
    seq: int


@dataclass(frozen=True)
class EventInput:
    """One event before it lands. `event_type` carries the dot-lowercase
    EventType value (§4 — named to not shadow the builtin); the payload is
    stored verbatim (redaction happens upstream, §8.6)."""

    run_id: str
    thread_id: str
    event_type: str
    payload: Mapping[str, Any]
    source_run_id: str | None = None
    visibility: str = "ui"
    ts: str | None = None  # None -> stamped from app.core.clock at append


@dataclass(frozen=True)
class StoredEvent:
    """A materialized `event_log` row (payload decoded back to a dict)."""

    cursor: int
    run_id: str
    thread_id: str
    seq: int
    ts: str
    event_type: str
    payload: dict[str, Any] = field(default_factory=dict)
    source_run_id: str | None = None
    visibility: str = "ui"


_INSERT_SQL = (
    "INSERT INTO event_log (run_id, thread_id, seq, ts, type, payload_json,"
    " source_run_id, visibility) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
)
_SEQ_SQL = "SELECT COALESCE(MAX(seq), 0) + 1 FROM event_log WHERE run_id = ?"


class EventLogRepo:
    """Storage surface for the truth stream. All reads return committed
    state only (T2.1 reader-pool semantics)."""

    def __init__(self, db: SqliteDatabase) -> None:
        self._db = db

    async def append(self, principal: Principal, event: EventInput) -> EventRef:
        """Durably write ONE event (its own writer transaction)."""
        refs = await self.append_batched(principal, [event])
        assert refs  # non-empty input -> non-empty output
        return refs[0]

    async def append_batched(
        self, principal: Principal, events: Sequence[EventInput]
    ) -> tuple[EventRef, ...]:
        """Write many events in one writer transaction, preserving their
        order: per-run seqs stay gapless and global cursors follow
        insertion order (the verification column of T2.3). Returns refs in
        the same order as *events*.

        Each distinct run/thread referenced must belong to *principal*
        (checked once per id inside the transaction; NotFoundError —
        foreign and missing are the same answer).
        """
        if not events:
            return ()
        now_iso = clock_mod.now().isoformat()
        user_id = principal.user_id

        def op(conn: Any) -> tuple[EventRef, ...]:
            refs: list[EventRef] = []
            runs: set[str] = set()
            threads: set[str] = set()
            for e in events:
                if e.run_id not in runs:
                    if (
                        conn.execute(
                            "SELECT id FROM run WHERE id = ? AND user_id = ?",
                            (e.run_id, user_id),
                        ).fetchone()
                        is None
                    ):
                        raise NotFoundError("run not found")
                    runs.add(e.run_id)
                if e.thread_id not in threads:
                    if (
                        conn.execute(
                            "SELECT id FROM thread WHERE id = ? AND user_id = ?",
                            (e.thread_id, user_id),
                        ).fetchone()
                        is None
                    ):
                        raise NotFoundError("thread not found")
                    threads.add(e.thread_id)
                seq = int(conn.execute(_SEQ_SQL, (e.run_id,)).fetchone()[0])
                cur = conn.execute(
                    _INSERT_SQL,
                    (
                        e.run_id,
                        e.thread_id,
                        seq,
                        e.ts or now_iso,
                        e.event_type,
                        json.dumps(
                            e.payload, ensure_ascii=False, separators=(",", ":")
                        ),
                        e.source_run_id,
                        e.visibility,
                    ),
                )
                assert cur.lastrowid is not None
                refs.append(EventRef(cursor=int(cur.lastrowid), seq=seq))
            return tuple(refs)

        return await self._db.write(op)

    async def replay(
        self,
        principal: Principal,
        thread_id: str,
        *,
        after_cursor: int = 0,
        limit: int = DEFAULT_REPLAY_LIMIT,
        visibility: str | None = None,
    ) -> list[StoredEvent]:
        """The gap-close read (§7: Last-Event-ID -> replay what was
        missed, ordered by global cursor). Scoped through the thread's
        owner: a foreign thread replays empty. `visibility=None` includes
        internal events (diagnostics); streams pass ``'ui'``.

        No-gaps/no-dupes across successive pages follows from cursor
        pagination: pass the last returned cursor as `after_cursor`.
        """
        if limit < 1:
            raise ValueError(f"limit must be >= 1 (got {limit})")
        sql = (
            "SELECT e.id, e.run_id, e.thread_id, e.seq, e.ts, e.type,"
            " e.payload_json, e.source_run_id, e.visibility FROM event_log e"
            " JOIN thread t ON t.id = e.thread_id"
            " WHERE e.thread_id = ? AND e.id > ? AND t.user_id = ?"
        )
        params: list[Any] = [thread_id, after_cursor, principal.user_id]
        if visibility is not None:
            sql += " AND e.visibility = ?"
            params.append(visibility)
        sql += " ORDER BY e.id LIMIT ?"
        params.append(limit)
        return await self._db.read(lambda conn: _materialize(conn, sql, params))

    async def run_events(
        self,
        principal: Principal,
        run_id: str,
        *,
        after_seq: int = 0,
        limit: int = DEFAULT_REPLAY_LIMIT,
        visibility: str | None = "ui",
    ) -> list[StoredEvent]:
        """One run's events in ``seq`` order — §7's
        ``GET /runs/{id}/events?after_seq=&limit=``, the read this module's docstring
        deferred to the API owner (T5.2b).

        Run-local rather than thread/cursor-local because that is what a trace
        panel pages on: ``(run_id, seq)`` is invariant #2's replay order, and a
        client walking it never needs to know that other runs share the thread.
        Ownership is enforced through the thread (``event_log`` has no user column),
        so a foreign or deleted run yields ``[]`` — the route turns "no such run"
        into a 404 from the run row, and this read never distinguishes the two
        (§8.2: missing and foreign are one answer).

        ``visibility=None`` includes internal events; the trace inspector wants
        them (it is the diagnostic view), while §7's stream-facing default is ui.
        """
        if limit < 1:
            raise ValueError(f"limit must be >= 1 (got {limit})")
        if after_seq < 0:
            raise ValueError(f"after_seq must be >= 0 (got {after_seq})")
        sql = (
            "SELECT e.id, e.run_id, e.thread_id, e.seq, e.ts, e.type,"
            " e.payload_json, e.source_run_id, e.visibility FROM event_log e"
            " JOIN thread t ON t.id = e.thread_id"
            " WHERE e.run_id = ? AND e.seq > ? AND t.user_id = ?"
        )
        params: list[Any] = [run_id, after_seq, principal.user_id]
        if visibility is not None:
            sql += " AND e.visibility = ?"
            params.append(visibility)
        sql += " ORDER BY e.seq LIMIT ?"
        params.append(limit)
        return await self._db.read(lambda conn: _materialize(conn, sql, params))


def _materialize(conn: Any, sql: str, params: Sequence[Any]) -> list[StoredEvent]:
    return [
        StoredEvent(
            cursor=int(row["id"]),
            run_id=str(row["run_id"]),
            thread_id=str(row["thread_id"]),
            seq=int(row["seq"]),
            ts=str(row["ts"]),
            event_type=str(row["type"]),
            payload=json.loads(str(row["payload_json"])),
            source_run_id=(
                None if row["source_run_id"] is None else str(row["source_run_id"])
            ),
            visibility=str(row["visibility"]),
        )
        for row in conn.execute(sql, list(params)).fetchall()
    ]


@dataclass(frozen=True)
class BatchPolicy:
    """Flush triggers: count threshold (bounded memory per event storm)
    and max buffer age (bounded live-stream staleness)."""

    max_events: int = DEFAULT_BATCH_MAX_EVENTS
    max_age_s: float = DEFAULT_BATCH_MAX_AGE_S

    def __post_init__(self) -> None:
        if self.max_events < 1:
            raise ValueError(f"max_events must be >= 1 (got {self.max_events})")
        if self.max_age_s < 0:
            raise ValueError(f"max_age_s must be >= 0 (got {self.max_age_s})")


class EventBatcher:
    """Write-side batching over :class:`EventLogRepo`.

    Usage (EventRecorder, T4.x)::

        batcher = EventBatcher(repo, principal)     # one per run/task
        ...
        flushed = await batcher.append(delta)      # usually ()
        for ref in flushed: hub.publish(ref)       # cursor-known-now
        ...
        flushed = await batcher.flush_if_due()     # at await boundaries
        ...
        final = await batcher.flush()              # terminal state: MUST flush

    `append` returns whatever the count trigger forced out; the rest is
    collected by `flush_if_due` (age trigger) or a final `flush`. A run's
    recorder must drain in a ``finally`` so cancellation cannot lose
    buffered events (the repo cannot enforce this — nobody knows a run
    ended except its task).
    """

    def __init__(
        self,
        repo: EventLogRepo,
        principal: Principal,
        *,
        policy: BatchPolicy = BatchPolicy(),
    ) -> None:
        self._repo = repo
        self._principal = principal
        self._policy = policy
        self._buffer: list[EventInput] = []
        self._first_at: float | None = None  # monotonic; None when empty

    @property
    def pending(self) -> int:
        return len(self._buffer)

    def due(self) -> bool:
        """True when the oldest buffered event has aged out."""
        if self._first_at is None:
            return False
        return clock_mod.monotonic() - self._first_at >= self._policy.max_age_s

    async def append(self, event: EventInput) -> tuple[EventRef, ...]:
        """Buffer one event; returns events force-flushed by the count
        trigger (normally an empty tuple — the event itself included)."""
        self._buffer.append(event)
        if self._first_at is None:
            self._first_at = clock_mod.monotonic()
        if len(self._buffer) >= self._policy.max_events:
            return await self.flush()
        return ()

    async def flush_if_due(self) -> tuple[EventRef, ...]:
        """Flush iff the age trigger fired; empty tuple otherwise."""
        return await self.flush() if self.due() else ()

    async def flush(self) -> tuple[EventRef, ...]:
        """Write everything buffered, one merged transaction, in buffer
        order. Safe with an empty buffer (no-op, returns ``()``)."""
        events, self._buffer = self._buffer, []
        self._first_at = None
        if not events:
            return ()
        return await self._repo.append_batched(self._principal, events)
