"""`tool_call` repo (docs/plan.md T2.4).

Audit + trace rows (T6.2 writes them from the dispatcher, T10.4 renders
them). `tool_call` has no user_id column of its own — the §8.2 predicate
is JOIN-enforced through its run, so a foreign run can never be written
or listed through this repo. ``rule_source``/``grant_scope`` persist the
permission decision as *evidence only* (ADR-015: nothing here points
back to a writable rule row; session grants live in memory).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.core.errors import NotFoundError
from app.core.principal import Principal

from ._common import EntityId, as_entity_id, dumps, loads, now_iso
from .sqlite import SqliteDatabase

_TC_COLUMNS = (
    "id, run_id, call_id, tool_name, namespace, kind, args_json, status,"
    " started_at, finished_at, duration_ms, exit_code, artifact_id,"
    " permission_effect, rule_source, grant_scope, error_message"
)


@dataclass(frozen=True)
class ToolCallRecord:
    id: int
    run_id: str
    call_id: str
    tool_name: str
    namespace: str
    kind: str | None
    args: dict[str, Any]
    status: str
    started_at: str
    finished_at: str | None
    duration_ms: int | None
    exit_code: int | None
    artifact_id: str | None
    permission_effect: str | None
    rule_source: str | None
    grant_scope: str | None
    error_message: str | None


def _record(row) -> ToolCallRecord:
    return ToolCallRecord(
        id=int(row["id"]),
        run_id=str(row["run_id"]),
        call_id=str(row["call_id"]),
        tool_name=str(row["tool_name"]),
        namespace=str(row["namespace"]),
        kind=None if row["kind"] is None else str(row["kind"]),
        args=loads(str(row["args_json"])),
        status=str(row["status"]),
        started_at=str(row["started_at"]),
        finished_at=None if row["finished_at"] is None else str(row["finished_at"]),
        duration_ms=None if row["duration_ms"] is None else int(row["duration_ms"]),
        exit_code=None if row["exit_code"] is None else int(row["exit_code"]),
        artifact_id=(None if row["artifact_id"] is None else str(row["artifact_id"])),
        permission_effect=(
            None if row["permission_effect"] is None else str(row["permission_effect"])
        ),
        rule_source=(None if row["rule_source"] is None else str(row["rule_source"])),
        grant_scope=(None if row["grant_scope"] is None else str(row["grant_scope"])),
        error_message=(
            None if row["error_message"] is None else str(row["error_message"])
        ),
    )


class ToolCallRepo:
    def __init__(self, db: SqliteDatabase) -> None:
        self._db = db

    async def start(
        self,
        principal: Principal,
        run_id: EntityId,
        *,
        call_id: str,
        tool_name: str,
        namespace: str,
        kind: str | None = None,
        args: Mapping[str, Any] | None = None,
    ) -> int:
        """Register a dispatched call (status ``pending``); returns the
        row id. The run must belong to the principal (NotFoundError
        otherwise). A duplicate ``(run_id, call_id)`` surfaces as
        ``sqlite3.IntegrityError`` — the dispatcher treats that as a
        programming error (model replayed an id)."""
        rid = as_entity_id(run_id)
        user_id = principal.user_id
        if not call_id:
            raise ValueError("call_id must be non-empty")

        def op(conn) -> int:
            run = conn.execute(
                "SELECT id FROM run WHERE id = ? AND user_id = ?",
                (rid, user_id),
            ).fetchone()
            if run is None:
                raise NotFoundError("run not found")
            cur = conn.execute(
                "INSERT INTO tool_call (run_id, call_id, tool_name, namespace,"
                " kind, args_json, status, started_at) VALUES"
                " (?, ?, ?, ?, ?, ?, 'pending', ?)",
                (rid, call_id, tool_name, namespace, kind, dumps(args), now_iso()),
            )
            return int(cur.lastrowid or 0)

        return await self._db.write(op)

    async def finish(
        self,
        principal: Principal,
        run_id: EntityId,
        call_id: str,
        *,
        status: str,
        duration_ms: int | None = None,
        exit_code: int | None = None,
        artifact_id: EntityId | None = None,
        error_message: str | None = None,
        permission_effect: str | None = None,
        rule_source: str | None = None,
        grant_scope: str | None = None,
    ) -> bool:
        """Stamp the terminal facts of one call. Returns False when no
        row matched (unknown call id — the dispatcher logs, never
        raises); foreign runs are invisible by construction."""
        if status not in ("completed", "failed", "denied"):
            raise ValueError(f"invalid terminal status {status!r}")
        rid = as_entity_id(run_id)
        aid = None if artifact_id is None else as_entity_id(artifact_id)
        user_id = principal.user_id
        ts = now_iso()

        def op(conn) -> bool:
            cur = conn.execute(
                "UPDATE tool_call SET status = ?, finished_at = ?,"
                " duration_ms = ?, exit_code = ?, artifact_id = ?,"
                " error_message = ?, permission_effect = ?, rule_source = ?,"
                " grant_scope = ?"
                " WHERE run_id = ? AND call_id = ? AND EXISTS ("
                "   SELECT 1 FROM run r WHERE r.id = tool_call.run_id"
                "     AND r.user_id = ?)",
                (
                    status,
                    ts,
                    duration_ms,
                    exit_code,
                    aid,
                    error_message,
                    permission_effect,
                    rule_source,
                    grant_scope,
                    rid,
                    call_id,
                    user_id,
                ),
            )
            return cur.rowcount > 0

        return await self._db.write(op)

    async def list_by_run(
        self, principal: Principal, run_id: EntityId
    ) -> list[ToolCallRecord]:
        """Trace order = dispatch order (append-only id)."""
        rid = as_entity_id(run_id)
        user_id = principal.user_id
        return await self._db.read(
            lambda conn: [
                _record(r)
                for r in conn.execute(
                    f"SELECT tc.{_TC_COLUMNS.replace(', ', ', tc.')} FROM tool_call tc"
                    " JOIN run r ON r.id = tc.run_id"
                    " WHERE tc.run_id = ? AND r.user_id = ? ORDER BY tc.id",
                    (rid, user_id),
                )
            ]
        )
