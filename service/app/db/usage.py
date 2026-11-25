"""`usage` repo (docs/plan.md T2.4).

The ledger behind §8.10's quota gates: one row per run's per-model
accounting event, all reads filtered by the caller's own principal — the
§7 `/usage/summary` endpoint therefore has no `?user_id=` variant (there
is nobody who may see another user's numbers, §8.2).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.core.errors import NotFoundError
from app.core.principal import Principal

from ._common import EntityId, as_entity_id, now_iso
from .sqlite import SqliteDatabase

_USAGE_COLUMNS = (
    "id, user_id, run_id, thread_id, model, in_tok, out_tok, cache_read_tok,"
    " cache_write_tok, cost_usd, tool_calls, created_at"
)


@dataclass(frozen=True)
class UsageTotals:
    """Aggregate over a window (entries = number of ledger rows)."""

    entries: int = 0
    in_tok: int = 0
    out_tok: int = 0
    cache_read_tok: int = 0
    cache_write_tok: int = 0
    cost_usd: float = 0.0
    tool_calls: int = 0

    @property
    def total_tokens(self) -> int:
        """What §8.10's daily budget counts against."""
        return self.in_tok + self.out_tok + self.cache_read_tok + self.cache_write_tok


class UsageRepo:
    def __init__(self, db: SqliteDatabase) -> None:
        self._db = db

    async def record(
        self,
        principal: Principal,
        *,
        run_id: EntityId | None = None,
        thread_id: EntityId | None = None,
        model: str,
        in_tok: int = 0,
        out_tok: int = 0,
        cache_read_tok: int = 0,
        cache_write_tok: int = 0,
        cost_usd: float = 0.0,
        tool_calls: int = 0,
    ) -> int:
        """Append one accounting row (returns its id). A given run must
        belong to the principal (NotFoundError) — a foreign run id is
        indistinguishable from a missing one."""
        rid = None if run_id is None else as_entity_id(run_id)
        tid = None if thread_id is None else as_entity_id(thread_id)
        user_id = principal.user_id
        ts = now_iso()

        def op(conn) -> int:
            if rid is not None:
                run = conn.execute(
                    "SELECT id FROM run WHERE id = ? AND user_id = ?",
                    (rid, user_id),
                ).fetchone()
                if run is None:
                    raise NotFoundError("run not found")
            cur = conn.execute(
                f"INSERT INTO usage ({_USAGE_COLUMNS}) VALUES"
                " (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    None,
                    user_id,
                    rid,
                    tid,
                    model,
                    in_tok,
                    out_tok,
                    cache_read_tok,
                    cache_write_tok,
                    cost_usd,
                    tool_calls,
                    ts,
                ),
            )
            return int(cur.lastrowid or 0)

        return await self._db.write(op)

    async def totals(
        self, principal: Principal, *, since: str | None = None
    ) -> UsageTotals:
        user_id = principal.user_id

        def op(conn) -> UsageTotals:
            sql = (
                "SELECT count(*) AS n,"
                " COALESCE(sum(in_tok),0), COALESCE(sum(out_tok),0),"
                " COALESCE(sum(cache_read_tok),0), COALESCE(sum(cache_write_tok),0),"
                " COALESCE(sum(cost_usd),0), COALESCE(sum(tool_calls),0)"
                " FROM usage WHERE user_id = ?"
            )
            params: list[Any] = [user_id]
            if since is not None:
                sql += " AND created_at >= ?"
                params.append(since)
            row = conn.execute(sql, params).fetchone()
            assert row is not None
            return UsageTotals(
                entries=int(row[0]),
                in_tok=int(row[1]),
                out_tok=int(row[2]),
                cache_read_tok=int(row[3]),
                cache_write_tok=int(row[4]),
                cost_usd=float(row[5]),
                tool_calls=int(row[6]),
            )

        return await self._db.read(op)

    async def totals_by_model(self, principal: Principal) -> dict[str, UsageTotals]:
        """Per-model split for the usage page (§7)."""
        user_id = principal.user_id

        def op(conn) -> dict[str, UsageTotals]:
            return {
                str(row["model"]): UsageTotals(
                    entries=int(row["n"]),
                    in_tok=int(row["in_tok"]),
                    out_tok=int(row["out_tok"]),
                    cache_read_tok=int(row["cache_read_tok"]),
                    cache_write_tok=int(row["cache_write_tok"]),
                    cost_usd=float(row["cost_usd"]),
                    tool_calls=int(row["tool_calls"]),
                )
                for row in conn.execute(
                    "SELECT model, count(*) AS n,"
                    " sum(in_tok) AS in_tok, sum(out_tok) AS out_tok,"
                    " sum(cache_read_tok) AS cache_read_tok,"
                    " sum(cache_write_tok) AS cache_write_tok,"
                    " sum(cost_usd) AS cost_usd, sum(tool_calls) AS tool_calls"
                    " FROM usage WHERE user_id = ? GROUP BY model",
                    (user_id,),
                )
            }

        return await self._db.read(op)
