"""`thread` repo (docs/plan.md T2.4).

§8.2 防呆 shape, uniform across the M2 repos: every method takes a
:class:`app.core.principal.Principal` and there is **no user_id
parameter** — the SQL predicate comes from the principal alone. Reads for
foreign/nonexistent ids return empty (`None`/`[]`); writes raise
:class:`app.core.errors.NotFoundError`, so "exists but not yours" and
"missing" are indistinguishable from outside (§8.2's anti-probing form).

`model`/`permission_mode` are NOT validated here against the config
snapshot (§6 note) — the write-side validation belongs to the API layer
(T5.x) which holds the snapshot; the repo persists what it is told.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.core.errors import NotFoundError
from app.core.principal import Principal

from ._common import EntityId, as_entity_id, new_entity_id, now_iso
from .sqlite import SqliteDatabase

_THREAD_COLUMNS = (
    "id, user_id, workspace_id, title, model, temperature, permission_mode,"
    " status, created_at, updated_at, archived_at, last_run_id"
)


def _row_to_thread(row) -> Thread:  # row: sqlite3.Row
    return Thread(
        id=str(row["id"]),
        user_id=str(row["user_id"]),
        workspace_id=None if row["workspace_id"] is None else str(row["workspace_id"]),
        title=None if row["title"] is None else str(row["title"]),
        model=str(row["model"]),
        temperature=None if row["temperature"] is None else float(row["temperature"]),
        permission_mode=str(row["permission_mode"]),
        status=str(row["status"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
        archived_at=None if row["archived_at"] is None else str(row["archived_at"]),
        last_run_id=(None if row["last_run_id"] is None else str(row["last_run_id"])),
    )


@dataclass(frozen=True)
class Thread:
    id: str
    user_id: str
    workspace_id: str | None
    title: str | None
    model: str
    temperature: float | None
    permission_mode: str
    status: str
    created_at: str
    updated_at: str
    archived_at: str | None
    last_run_id: str | None


class ThreadRepo:
    def __init__(self, db: SqliteDatabase) -> None:
        self._db = db

    async def create(
        self,
        principal: Principal,
        *,
        model: str,
        permission_mode: str,
        title: str | None = None,
        temperature: float | None = None,
        workspace_id: EntityId | None = None,
    ) -> Thread:
        """Open a new thread owned by *principal*.

        ``workspace_id`` (if given) must already belong to the principal —
        a workspace is provisioned lazily by the sandbox layer (T6), so
        this is usually None on the first thread.
        """
        if not model.strip() or not permission_mode.strip():
            raise ValueError("model and permission_mode must be non-empty")
        thread_id = new_entity_id()
        ts = now_iso()
        user_id = principal.user_id

        def op(conn) -> Thread:
            if workspace_id is not None:
                ws = conn.execute(
                    "SELECT id FROM workspace WHERE id = ? AND user_id = ?",
                    (as_entity_id(workspace_id), user_id),
                ).fetchone()
                if ws is None:
                    raise NotFoundError("workspace not found")
            conn.execute(
                "INSERT INTO thread (" + _THREAD_COLUMNS + ") VALUES"
                " (?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, NULL, NULL)",
                (
                    thread_id,
                    user_id,
                    None if workspace_id is None else as_entity_id(workspace_id),
                    title,
                    model,
                    temperature,
                    permission_mode,
                    ts,
                    ts,
                ),
            )
            row = conn.execute(
                f"SELECT {_THREAD_COLUMNS} FROM thread WHERE id = ?", (thread_id,)
            ).fetchone()
            assert row is not None
            return _row_to_thread(row)

        return await self._db.write(op)

    async def get(self, principal: Principal, thread_id: EntityId) -> Thread | None:
        tid = as_entity_id(thread_id)
        user_id = principal.user_id

        def op(conn) -> Thread | None:
            row = conn.execute(
                f"SELECT {_THREAD_COLUMNS} FROM thread WHERE id = ? AND user_id = ?",
                (tid, user_id),
            ).fetchone()
            return _row_to_thread(row) if row is not None else None

        return await self._db.read(op)

    async def list(
        self,
        principal: Principal,
        *,
        include_archived: bool = False,
        limit: int = 50,
    ) -> list[Thread]:
        """§7 thread list, newest activity first. Cursor paging arrives
        with the T5.1 endpoint (§12 says nothing finer is needed here)."""
        if limit < 1:
            raise ValueError(f"limit must be >= 1 (got {limit})")
        sql = (
            f"SELECT {_THREAD_COLUMNS} FROM thread WHERE user_id = ?"
            + ("" if include_archived else " AND status = 'open'")
            + " ORDER BY updated_at DESC LIMIT ?"
        )
        user_id = principal.user_id
        return await self._db.read(
            lambda conn: [
                _row_to_thread(r) for r in conn.execute(sql, (user_id, limit))
            ]
        )

    async def update(
        self,
        principal: Principal,
        thread_id: EntityId,
        *,
        title: str | None = None,
        last_run_id: EntityId | None = None,
    ) -> Thread:
        """Patch title/last-run and bump `updated_at` (activity order).
        Raises NotFoundError when the thread is missing or foreign."""
        if title is None and last_run_id is None:
            raise ValueError("update() needs at least one field")
        tid = as_entity_id(thread_id)
        rid = None if last_run_id is None else as_entity_id(last_run_id)
        user_id = principal.user_id
        ts = now_iso()

        def op(conn) -> Thread:
            sets, params = ["updated_at = ?"], [ts]
            if title is not None:
                sets.append("title = ?")
                params.append(title)
            if rid is not None:
                sets.append("last_run_id = ?")
                params.append(rid)
            params += [tid, user_id]
            cur = conn.execute(
                f"UPDATE thread SET {', '.join(sets)} WHERE id = ? AND user_id = ?",
                params,
            )
            if cur.rowcount != 1:
                raise NotFoundError("thread not found")
            row = conn.execute(
                f"SELECT {_THREAD_COLUMNS} FROM thread WHERE id = ?", (tid,)
            ).fetchone()
            assert row is not None
            return _row_to_thread(row)

        return await self._db.write(op)

    async def archive(self, principal: Principal, thread_id: EntityId) -> Thread:
        """Idempotent: archiving an archived thread succeeds unchanged."""
        tid = as_entity_id(thread_id)
        user_id = principal.user_id
        ts = now_iso()

        def op(conn) -> Thread:
            conn.execute(
                "UPDATE thread SET status = 'archived', archived_at = ?,"
                " updated_at = ? WHERE id = ? AND user_id = ? AND status = 'open'",
                (ts, ts, tid, user_id),
            )
            row = conn.execute(
                f"SELECT {_THREAD_COLUMNS} FROM thread WHERE id = ? AND user_id = ?",
                (tid, user_id),
            ).fetchone()
            if row is None:
                raise NotFoundError("thread not found")
            return _row_to_thread(row)

        return await self._db.write(op)
