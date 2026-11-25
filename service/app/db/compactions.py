"""`compaction` repo (docs/plan.md T2.4).

Context compaction records (§6): which `[from_seq, to_seq]` span of a
thread was replaced by which summary artifact, and the token delta. The
ContextBuilder (T13.1) reads `latest()` to decide where the live context
window starts; the summary body itself is an artifact (T2.5), not a row
here.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.core.errors import NotFoundError
from app.core.principal import Principal

from ._common import EntityId, as_entity_id
from .sqlite import SqliteDatabase

_COMP_COLUMNS = (
    "id, thread_id, run_id, from_seq, to_seq, summary_artifact_id,"
    " tokens_before, tokens_after"
)


@dataclass(frozen=True)
class Compaction:
    id: int
    thread_id: str
    run_id: str | None
    from_seq: int
    to_seq: int
    summary_artifact_id: str | None
    tokens_before: int
    tokens_after: int


def _comp(row) -> Compaction:
    return Compaction(
        id=int(row["id"]),
        thread_id=str(row["thread_id"]),
        run_id=None if row["run_id"] is None else str(row["run_id"]),
        from_seq=int(row["from_seq"]),
        to_seq=int(row["to_seq"]),
        summary_artifact_id=(
            None
            if row["summary_artifact_id"] is None
            else str(row["summary_artifact_id"])
        ),
        tokens_before=int(row["tokens_before"]),
        tokens_after=int(row["tokens_after"]),
    )


class CompactionRepo:
    def __init__(self, db: SqliteDatabase) -> None:
        self._db = db

    async def record(
        self,
        principal: Principal,
        thread_id: EntityId,
        *,
        from_seq: int,
        to_seq: int,
        tokens_before: int,
        tokens_after: int,
        run_id: EntityId | None = None,
        summary_artifact_id: EntityId | None = None,
    ) -> Compaction:
        """Log one compaction. The thread (and run, when given) must
        belong to the principal; `to_seq >= from_seq` and non-negative
        token counts mirror the schema checks but fail with a clear
        ValueError before the transaction."""
        if from_seq < 1:
            raise ValueError(f"from_seq must be >= 1 (got {from_seq})")
        if to_seq < from_seq:
            raise ValueError(f"to_seq ({to_seq}) must be >= from_seq ({from_seq})")
        if tokens_before < 0 or tokens_after < 0:
            raise ValueError("token counts must be >= 0")
        tid = as_entity_id(thread_id)
        rid = None if run_id is None else as_entity_id(run_id)
        aid = None if summary_artifact_id is None else as_entity_id(summary_artifact_id)
        user_id = principal.user_id

        def op(conn) -> Compaction:
            thread = conn.execute(
                "SELECT id FROM thread WHERE id = ? AND user_id = ?",
                (tid, user_id),
            ).fetchone()
            if thread is None:
                raise NotFoundError("thread not found")
            if rid is not None:
                run = conn.execute(
                    "SELECT id FROM run WHERE id = ? AND user_id = ?",
                    (rid, user_id),
                ).fetchone()
                if run is None:
                    raise NotFoundError("run not found")
            cur = conn.execute(
                f"INSERT INTO compaction ({_COMP_COLUMNS}) VALUES"
                " (NULL, ?, ?, ?, ?, ?, ?, ?)",
                (tid, rid, from_seq, to_seq, aid, tokens_before, tokens_after),
            )
            row = conn.execute(
                f"SELECT {_COMP_COLUMNS} FROM compaction WHERE id = ?",
                (cur.lastrowid,),
            ).fetchone()
            assert row is not None
            return _comp(row)

        return await self._db.write(op)

    async def latest(
        self, principal: Principal, thread_id: EntityId
    ) -> Compaction | None:
        tid = as_entity_id(thread_id)
        user_id = principal.user_id

        def op(conn) -> Compaction | None:
            row = conn.execute(
                f"SELECT c.{_COMP_COLUMNS.replace(', ', ', c.')} FROM compaction c"
                " JOIN thread t ON t.id = c.thread_id"
                " WHERE c.thread_id = ? AND t.user_id = ?"
                " ORDER BY c.id DESC LIMIT 1",
                (tid, user_id),
            ).fetchone()
            return _comp(row) if row is not None else None

        return await self._db.read(op)
