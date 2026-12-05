"""`tool_call` repo (docs/plan.md T2.4; lifecycle written by T6.2).

Audit + trace rows (T6.2 writes them from the dispatcher, T10.4 renders
them). `tool_call` has no user_id column of its own — the §8.2 predicate
is JOIN-enforced through its run, so a foreign run can never be written
or listed through this repo. ``rule_source``/``grant_scope`` persist the
permission decision as *evidence only* (ADR-015: nothing here points
back to a writable rule row; session grants live in memory).

Lifecycle, as T6.2 settled it: ``start`` registers a dispatched call
(``pending``, no ``started_at`` yet), ``mark_running`` stamps the moment
the handler is actually invoked, and ``finish`` writes one terminal
status. The extra write is deliberate: M7 parks a call in ``pending``
while a human decides, so ``pending`` and ``running`` are different facts
and a trace must be able to tell "approved, executing" from "waiting for
approval". ``cancelled`` is terminal and distinct from ``failed`` because
a cancelled run is an intent, not a tool error (§3 invariant #3: our
cancellation never disguises itself as anything else) — the same
reasoning T4.4 applied to run states.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.core.errors import NotFoundError
from app.core.principal import Principal

from ._common import EntityId, as_entity_id, dumps, loads, now_iso
from .sqlite import SqliteDatabase

#: Non-terminal: a call the dispatcher has registered but not (yet) run.
TOOL_CALL_ACTIVE = frozenset({"pending", "running"})
#: Terminal and absorbing, like the run states: ``finish`` may only move a
#: row into one of these.
TOOL_CALL_TERMINAL = frozenset({"completed", "failed", "denied", "cancelled"})
TOOL_CALL_STATUSES = TOOL_CALL_ACTIVE | TOOL_CALL_TERMINAL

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
    #: NULL until ``mark_running`` (T6.2): a call that was denied, or that never
    #: left the gate, has no execution start to report — and ``str(None)`` would
    #: have stored the four-character string ``"None"`` as if it were a timestamp.
    started_at: str | None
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
        started_at=None if row["started_at"] is None else str(row["started_at"]),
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
        """Register a dispatched call (status ``pending``, ``started_at``
        still NULL); returns the row id. The run must belong to the
        principal (NotFoundError otherwise). A duplicate ``(run_id,
        call_id)`` surfaces as ``sqlite3.IntegrityError`` — the dispatcher
        treats that as a replayed id and fails the call rather than
        writing a second row (the UNIQUE is also what makes ``finish``
        address one row)."""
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
                " kind, args_json, status) VALUES"
                " (?, ?, ?, ?, ?, ?, 'pending')",
                (rid, call_id, tool_name, namespace, kind, dumps(args)),
            )
            return int(cur.lastrowid or 0)

        return await self._db.write(op)

    async def mark_running(
        self, principal: Principal, run_id: EntityId, call_id: str
    ) -> bool:
        """``pending`` -> ``running`` and stamp ``started_at`` (T6.2).

        A compare-and-set: the WHERE clause carries ``status='pending'``, so a
        second call (or one racing a cancel) returns False instead of rewriting
        history. The gap between ``start`` and this write is exactly "gated but
        not yet executing" — which is what M7's approval wait makes visible.
        """
        rid = as_entity_id(run_id)
        user_id = principal.user_id

        def op(conn) -> bool:
            cur = conn.execute(
                "UPDATE tool_call SET status = 'running', started_at = ?"
                " WHERE run_id = ? AND call_id = ? AND status = 'pending'"
                "   AND EXISTS (SELECT 1 FROM run r WHERE r.id = tool_call.run_id"
                "     AND r.user_id = ?)",
                (now_iso(), rid, call_id, user_id),
            )
            return cur.rowcount > 0

        return await self._db.write(op)

    async def reassert_running(
        self, principal: Principal, run_id: EntityId, call_id: str
    ) -> bool:
        """True if the call's row is *still* ``running`` — the adopted-call CAS (T8.3).

        :meth:`mark_running` is a ``pending`` -> ``running`` transition, and that is the
        right gate for a call this process just registered: a cancel that closed the row
        between ``start`` and execution must stop the handler. A **resumed** call has no
        ``pending`` phase left — the row was already ``running`` when the previous process
        died inside a self-bounded tool's wait (docs/plan.md T8.3's ``ask_user``), and the
        dispatcher's re-entry has to answer the same question without lying about it:
        is this row still the one I own, or did something else close it?

        The UPDATE rewrites no column — ``status = 'running'`` matches itself and
        ``started_at`` is deliberately untouched, because that stamp records when the call
        *first* began, across the crash (T6.2's "duration measures execution", and a resume
        must not re-date the start). It is a compare-and-set in the only sense that matters:
        the WHERE clause carries the status, so a row that went terminal (a cancel that raced
        the resume) returns False and the handler does not run.

        Only called after :meth:`mark_running` returned False, so a ``pending`` row cannot
        reach it: the caller has already proved the row was not freshly started.
        """
        rid = as_entity_id(run_id)
        user_id = principal.user_id

        def op(conn) -> bool:
            cur = conn.execute(
                "UPDATE tool_call SET status = 'running'"
                " WHERE run_id = ? AND call_id = ? AND status = 'running'"
                "   AND EXISTS (SELECT 1 FROM run r WHERE r.id = tool_call.run_id"
                "     AND r.user_id = ?)",
                (rid, call_id, user_id),
            )
            return cur.rowcount > 0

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
        row matched (unknown call id, or one already terminal — the row is a
        record, not a re-writable field; the dispatcher logs and moves on).
        Foreign runs are invisible by construction.

        ``duration_ms`` measures execution, not dispatch: it is the handler's
        wall time, so a call that parked in ``pending`` awaiting an M7 approval
        does not bill the human's thinking time to the tool."""
        if status not in TOOL_CALL_TERMINAL:
            raise ValueError(
                f"invalid terminal status {status!r} (want "
                f"{sorted(TOOL_CALL_TERMINAL)})"
            )
        rid = as_entity_id(run_id)
        aid = None if artifact_id is None else as_entity_id(artifact_id)
        user_id = principal.user_id
        ts = now_iso()

        # The active set is bound as parameters (not interpolated) so this
        # predicate cannot drift from TOOL_CALL_ACTIVE by way of a hand-edited
        # literal — the same reason it reads from the constant in the first place.
        active = sorted(TOOL_CALL_ACTIVE)
        marks = ", ".join("?" for _ in active)

        def op(conn) -> bool:
            cur = conn.execute(
                "UPDATE tool_call SET status = ?, finished_at = ?,"
                " duration_ms = ?, exit_code = ?, artifact_id = ?,"
                " error_message = ?, permission_effect = ?, rule_source = ?,"
                " grant_scope = ?"
                f" WHERE run_id = ? AND call_id = ? AND status IN ({marks})"
                " AND EXISTS ("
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
                    *active,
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
