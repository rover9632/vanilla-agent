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

#: The `text` part payload key (and value) that says *this user row arrived through
#: §7's `/threads/{id}/steer` rather than as the turn that opened a run*.
#:
#: It is not needed to *find* steers — a `user` row whose `run_id` is this run and whose
#: `seq` is above the run's origin row can only have come from that endpoint — so it is
#: not a selection predicate but a **label**, and it exists for the readers that have to
#: tell a user "this is a note you added to a run in flight" instead of "this is your
#: message". `app.agent.context.render_history` ignores unknown payload keys, so marking a
#: row this way cannot change what the model is sent: the same text, the same role, the
#: same byte-for-byte rendering as an ordinary turn.
STEER_MARKER_KEY = "kind"
STEER_MARKER_VALUE = "steer"


def steer_text_part_payload(text: str) -> dict[str, Any]:
    """The payload of a steering note's single text part (§7's `/steer`)."""
    return {"text": text, STEER_MARKER_KEY: STEER_MARKER_VALUE}


def is_steer(row: Message) -> bool:
    """Whether a stored row carries the steering label.

    Checked on any `text` part, because the label's home is the row's text and a row may
    legitimately hold more than one part: `render_history` joins them.
    """
    return any(
        part.type == "text" and part.payload.get(STEER_MARKER_KEY) == STEER_MARKER_VALUE
        for part in row.parts
    )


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
        root_runs_only: bool = False,
    ) -> list[Message]:
        """History in ``seq`` order (forward-paged: pass the last seq as
        ``after_seq``; foreign/missing thread yields ``[]``). Parts are
        fetched in one grouped query — a snapshot read (§6 ordering).

        ``root_runs_only`` (T10.2) drops the rows a **subagent's** run wrote, keeping everything
        belonging to the thread or to a run the user started — including a row with no
        ``run_id``, and one whose run row is gone, because neither is evidence of a delegation
        and a reader that silently loses unattributable rows is a reader nobody can debug.

        The filter lives in SQL rather than in the caller because the caller *pages*: filtering
        after a page of 200 would make ``MAX_HISTORY_PAGES`` count rows the run never receives,
        so a thread whose subagents filled half its rows would be refused as "too long" or
        truncated at a page boundary. The predicate is a correlated ``NOT EXISTS`` on
        ``run``'s primary key — one index probe per row — and the alternative (denormalising
        "is this a subagent row" onto ``message``) would be a second copy of a fact the run row
        already owns."""
        if limit < 1:
            raise ValueError(f"limit must be >= 1 (got {limit})")
        tid = as_entity_id(thread_id)
        user_id = principal.user_id

        # ``message.run_id`` is nullable and ``ON DELETE SET NULL`` (§6), so a row whose run row
        # was deleted arrives here as NULL and keeps its place: the predicate asks "is this row's
        # run provably a child", and the answer to a row that can no longer say is "keep it" —
        # losing turns silently is the worse failure. (The same reasoning is why a
        # thread's rows are filtered by the run's parentage rather than by a status or role:
        # the one fact that distinguishes a subagent's dialogue is the row that linked it.)
        roots = (
            " AND (m.run_id IS NULL OR NOT EXISTS (SELECT 1 FROM run r"
            " WHERE r.id = m.run_id AND r.parent_run_id IS NOT NULL))"
            if root_runs_only
            else ""
        )

        def op(conn) -> list[Message]:
            rows = conn.execute(
                f"SELECT m.{_MESSAGE_COLUMNS.replace(', ', ', m.')} FROM message m"
                " JOIN thread t ON t.id = m.thread_id"
                f" WHERE m.thread_id = ? AND t.user_id = ? AND m.seq > ?{roots}"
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

    async def list_run_user_messages(
        self,
        principal: Principal,
        run_id: EntityId,
        *,
        after_seq: int = 0,
        limit: int = 50,
    ) -> list[Message]:
        """A run's **user** rows above `after_seq`, by `seq` (the steering queue's read).

        Scoped by `run_id`, so no thread lookup is needed to *find* rows — but the principal
        predicate is not optional: a run id a caller guessed must read as empty, not as
        somebody else's transcript (§8.2's missing/foreign agreement).

        `role = 'user'` is in the `WHERE`, not left to the caller, and that is a correctness
        detail rather than an optimization: the queue reads at most one batch per boundary, so
        a scan that also returned the run's own assistant and tool rows would spend the batch
        on rows it immediately skips and deliver the actual note a turn late.

        Rows come back with their parts because the consumer decides what a row *is* from the
        payload (:func:`is_steer`), and a scan without parts would force a second query per row.
        """
        if limit < 1:
            raise ValueError(f"limit must be >= 1 (got {limit})")
        rid = as_entity_id(run_id)
        user_id = principal.user_id

        def op(conn) -> list[Message]:
            rows = conn.execute(
                f"SELECT m.{_MESSAGE_COLUMNS.replace(', ', ', m.')} FROM message m"
                " JOIN run r ON r.id = m.run_id"
                " WHERE m.run_id = ? AND r.user_id = ? AND m.role = 'user'"
                " AND m.seq > ?"
                " ORDER BY m.seq LIMIT ?",
                (rid, user_id, after_seq, limit),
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

    async def count_steers_pending(
        self, principal: Principal, run_id: EntityId, *, marked_only: bool = True
    ) -> int:
        """How many of this run's notes no turn boundary has read yet (T8.6's bound).

        "Unread" is derived from position, because that is the only form of the fact that
        survives the process that wrote the note: a user row whose ``seq`` is above the
        newest ``assistant``/``tool`` row of the same run was written after the run last
        took a turn, so it is at or below the queue's live watermark or it is waiting for
        the next boundary. Notes the in-flight turn has already injected but has not yet
        produced a row for are counted too — the over-count is deliberate and documented at
        :meth:`app.agent.steering.SteerQueue.count_queued`.

        A run with no assistant row yet (cancelled in turn one, or parked before it) has no
        such marker, hence the ``COALESCE`` to 0: every note of that run is then unread,
        which is true.

        ``marked_only`` asks for rows carrying :data:`STEER_MARKER_KEY`. The default is the
        honest one — the payload marker is what makes a row a note rather than a turn — and
        the flag exists because the payload test is a scan over parts, so a caller that
        wants "every user row above the last turn" can have it for one scalar subquery.
        """
        rid = as_entity_id(run_id)
        user_id = principal.user_id
        marker = ""
        if marked_only:
            marker = (
                " AND EXISTS (SELECT 1 FROM message_part p"
                " WHERE p.message_id = m.id"
                " AND p.type = 'text'"
                " AND json_extract(p.body_json, '$."
                f"{STEER_MARKER_KEY}') = '{STEER_MARKER_VALUE}')"
            )

        def op(conn) -> int:
            row = conn.execute(
                "SELECT COUNT(*) FROM message m"
                " JOIN run r ON r.id = m.run_id"
                " WHERE m.run_id = ? AND r.user_id = ? AND m.role = 'user'"
                " AND m.seq > COALESCE(("
                "   SELECT MAX(seq) FROM message WHERE run_id = ?"
                "   AND role IN ('assistant','tool')), 0)"
                f"{marker}",
                (rid, user_id, rid),
            ).fetchone()
            return int(row[0]) if row is not None else 0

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
