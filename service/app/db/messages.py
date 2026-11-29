"""`message` + `message_part` repos (docs/plan.md T2.4).

Ordering contract (§6): rows carry a per-thread gapless ``seq`` assigned
in the append transaction — same pattern as ``event_log`` (T2.3), same
reasoning (T2.1's serialized writer makes MAX+1 race-free). Parts keep
insert order (``ORDER BY id``, append-only); the two together mean the
history rendered from the DB replays exactly as written.

§7 idempotency: ``client_msg_id`` dedupes per thread — a repeated
submission returns the existing message with ``created=False`` (the
caller returns the same ``run_id`` that was handed out the first time).

Archived threads reject appends with :class:`ConflictError`
("current resource state forbids the action").
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from app.core.errors import ConflictError, NotFoundError
from app.core.principal import Principal

from ._common import (
    EntityId,
    as_entity_id,
    dumps,
    loads,
    new_entity_id,
    now_iso,
)
from .sqlite import SqliteDatabase

MessageRole = str  # closed set enforced below; Literal kept for M4 ergonomics
PART_TYPES = ("text", "tool_call", "tool_result", "thinking", "image", "file")
ROLES = ("system", "user", "assistant", "tool")


@dataclass(frozen=True)
class PartInput:
    """A message part before it lands (payload stored verbatim)."""

    type: str
    payload: Mapping[str, Any] = field(default_factory=dict)
    artifact_id: EntityId | None = None


@dataclass(frozen=True)
class MessagePart:
    id: int
    type: str
    payload: dict[str, Any]
    artifact_id: str | None


@dataclass(frozen=True)
class Message:
    id: str
    thread_id: str
    seq: int
    role: str
    run_id: str | None
    client_msg_id: str | None
    created_at: str
    parts: tuple[MessagePart, ...] = ()


_MESSAGE_COLUMNS = "id, thread_id, seq, role, run_id, client_msg_id, created_at"


def _part(row) -> MessagePart:
    return MessagePart(
        id=int(row["id"]),
        type=str(row["type"]),
        payload=loads(str(row["body_json"])),
        artifact_id=(None if row["artifact_id"] is None else str(row["artifact_id"])),
    )


def _message(row, parts: Sequence[MessagePart] = ()) -> Message:
    return Message(
        id=str(row["id"]),
        thread_id=str(row["thread_id"]),
        seq=int(row["seq"]),
        role=str(row["role"]),
        run_id=None if row["run_id"] is None else str(row["run_id"]),
        client_msg_id=(
            None if row["client_msg_id"] is None else str(row["client_msg_id"])
        ),
        created_at=str(row["created_at"]),
        parts=tuple(parts),
    )


class MessageRepo:
    def __init__(self, db: SqliteDatabase) -> None:
        self._db = db

    async def append(
        self,
        principal: Principal,
        thread_id: EntityId,
        *,
        role: str,
        parts: Sequence[PartInput] = (),
        run_id: EntityId | None = None,
        client_msg_id: str | None = None,
    ) -> tuple[Message, bool]:
        """Append one message (with its parts) to a thread the principal
        owns. Returns ``(message, created)``; ``created=False`` only via
        the ``client_msg_id`` dedupe path.

        Raises:
            NotFoundError: thread missing/foreign, or ``run_id`` given but
                missing/foreign/not in this thread.
            ConflictError: thread archived.
            ValueError: unknown role / part type.
        """
        if role not in ROLES:
            raise ValueError(f"unknown message role {role!r}")
        for part in parts:
            if part.type not in PART_TYPES:
                raise ValueError(f"unknown message part type {part.type!r}")
        tid = as_entity_id(thread_id)
        rid = None if run_id is None else as_entity_id(run_id)
        user_id = principal.user_id

        def op(conn) -> tuple[Message, bool]:
            thread = conn.execute(
                "SELECT id, status FROM thread WHERE id = ? AND user_id = ?",
                (tid, user_id),
            ).fetchone()
            if thread is None:
                raise NotFoundError("thread not found")
            if str(thread["status"]) != "open":
                raise ConflictError("thread is archived")
            if rid is not None:
                run = conn.execute(
                    "SELECT id FROM run WHERE id = ? AND user_id = ? AND thread_id = ?",
                    (rid, user_id, tid),
                ).fetchone()
                if run is None:
                    raise NotFoundError("run not found")
            if client_msg_id is not None:
                existing = conn.execute(
                    f"SELECT {_MESSAGE_COLUMNS} FROM message"
                    " WHERE thread_id = ? AND client_msg_id = ?",
                    (tid, client_msg_id),
                ).fetchone()
                if existing is not None:
                    return _message(existing), False
            seq = int(
                conn.execute(
                    "SELECT COALESCE(MAX(seq), 0) + 1 FROM message WHERE thread_id = ?",
                    (tid,),
                ).fetchone()[0]
            )
            mid = new_entity_id()
            ts = now_iso()
            conn.execute(
                f"INSERT INTO message ({_MESSAGE_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (mid, tid, seq, role, rid, client_msg_id, ts),
            )
            part_rows: list[MessagePart] = []
            for part in parts:
                aid = (
                    None if part.artifact_id is None else as_entity_id(part.artifact_id)
                )
                cur = conn.execute(
                    "INSERT INTO message_part (message_id, type, body_json,"
                    " artifact_id) VALUES (?, ?, ?, ?)",
                    (mid, part.type, dumps(part.payload), aid),
                )
                part_rows.append(
                    MessagePart(
                        id=int(cur.lastrowid or 0),
                        type=part.type,
                        payload=dict(part.payload),
                        artifact_id=aid,
                    )
                )
            row = conn.execute(
                f"SELECT {_MESSAGE_COLUMNS} FROM message WHERE id = ?", (mid,)
            ).fetchone()
            assert row is not None
            return _message(row, part_rows), True

        return await self._db.write(op)

    async def list(
        self,
        principal: Principal,
        thread_id: EntityId,
        *,
        after_seq: int = 0,
        limit: int = 200,
    ) -> list[Message]:
        """History in ``seq`` order (forward-paged: pass the last seq as
        ``after_seq``; foreign/missing thread yields ``[]``). Parts are
        fetched in one grouped query — a snapshot read (§6 ordering)."""
        if limit < 1:
            raise ValueError(f"limit must be >= 1 (got {limit})")
        tid = as_entity_id(thread_id)
        user_id = principal.user_id

        def op(conn) -> list[Message]:
            rows = conn.execute(
                f"SELECT m.{_MESSAGE_COLUMNS.replace(', ', ', m.')} FROM message m"
                " JOIN thread t ON t.id = m.thread_id"
                " WHERE m.thread_id = ? AND t.user_id = ? AND m.seq > ?"
                " ORDER BY m.seq LIMIT ?",
                (tid, user_id, after_seq, limit),
            ).fetchall()
            if not rows:
                return []
            ids = [str(r["id"]) for r in rows]
            marks = ", ".join("?" for _ in ids)
            part_rows = conn.execute(
                "SELECT id, message_id, type, body_json, artifact_id"
                f" FROM message_part WHERE message_id IN ({marks})"
                " ORDER BY message_id, id",
                ids,
            ).fetchall()
            grouped: dict[str, list[MessagePart]] = {}
            for prow in part_rows:
                grouped.setdefault(str(prow["message_id"]), []).append(_part(prow))
            return [_message(r, grouped.get(str(r["id"]), ())) for r in rows]

        return await self._db.read(op)

    async def find_by_client_msg_id(
        self, principal: Principal, thread_id: EntityId, client_msg_id: str
    ) -> Message | None:
        """The message an earlier submit stored under this client id (§7's
        idempotent replay, T5.2a).

        Parts are deliberately not loaded: a replay answer needs ``run_id`` and
        nothing else, and paying a part scan to say "that was already submitted"
        would make the retry path more expensive than the one it replaces. The
        predicate runs through the thread's owner, so a foreign thread is *not
        found* — the same answer as no message (§8.2).

        This read is a fast path, not the arbiter: ``append`` resolves a genuine
        collision inside its own write transaction (one writer, T2.1), and the
        unique index ``idx_message_client_msg`` is the constraint that makes that
        guarantee outlast this process.
        """
        if not client_msg_id or not client_msg_id.strip():
            raise ValueError("client_msg_id must be non-empty for a lookup")
        tid = as_entity_id(thread_id)
        user_id = principal.user_id

        def op(conn) -> Message | None:
            row = conn.execute(
                f"SELECT m.{_MESSAGE_COLUMNS.replace(', ', ', m.')} FROM message m"
                " JOIN thread t ON t.id = m.thread_id"
                " WHERE m.thread_id = ? AND m.client_msg_id = ? AND t.user_id = ?",
                (tid, client_msg_id, user_id),
            ).fetchone()
            return _message(row) if row is not None else None

        return await self._db.read(op)

    async def get(
        self, principal: Principal, thread_id: EntityId, message_id: EntityId
    ) -> Message | None:
        tid = as_entity_id(thread_id)
        mid = as_entity_id(message_id)
        user_id = principal.user_id

        def op(conn) -> Message | None:
            row = conn.execute(
                f"SELECT m.{_MESSAGE_COLUMNS.replace(', ', ', m.')} FROM message m"
                " JOIN thread t ON t.id = m.thread_id"
                " WHERE m.id = ? AND m.thread_id = ? AND t.user_id = ?",
                (mid, tid, user_id),
            ).fetchone()
            if row is None:
                return None
            parts = conn.execute(
                "SELECT id, type, body_json, artifact_id FROM message_part"
                " WHERE message_id = ? ORDER BY id",
                (mid,),
            ).fetchall()
            return _message(row, [_part(p) for p in parts])

        return await self._db.read(op)

    async def add_part(
        self,
        principal: Principal,
        thread_id: EntityId,
        message_id: EntityId,
        part: PartInput,
    ) -> int:
        """Append one part to an existing message (streaming assembly);
        returns the part id. Raises NotFoundError on foreign/missing
        targets, ValueError on unknown part type."""
        if part.type not in PART_TYPES:
            raise ValueError(f"unknown message part type {part.type!r}")
        tid = as_entity_id(thread_id)
        mid = as_entity_id(message_id)
        user_id = principal.user_id
        aid = None if part.artifact_id is None else as_entity_id(part.artifact_id)

        def op(conn) -> int:
            found = conn.execute(
                "SELECT m.id FROM message m JOIN thread t ON t.id = m.thread_id"
                " WHERE m.id = ? AND m.thread_id = ? AND t.user_id = ?",
                (mid, tid, user_id),
            ).fetchone()
            if found is None:
                raise NotFoundError("message not found")
            cur = conn.execute(
                "INSERT INTO message_part (message_id, type, body_json,"
                " artifact_id) VALUES (?, ?, ?, ?)",
                (mid, part.type, dumps(part.payload), aid),
            )
            return int(cur.lastrowid or 0)

        return await self._db.write(op)
