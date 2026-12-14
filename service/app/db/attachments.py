"""`attachment` repo (docs/plan.md §6's 15th table; the fact half of M14/ADR-016).

One row per uploaded file. The row records *facts about a workspace file* —
the bytes themselves live in the user's workspace (``workdir_path``, visible
to the container at ``/work/...`` per ADR-006), which is why this table does
not reference ``artifact``: that store is content-addressed and globally
deduped, and two users uploading identical bytes would collide on its
``sha256`` UNIQUE while neither copy would be visible to the file tools. The
sha here is the audit value captured at upload, nothing more.

Lifecycle: ``staged`` (bytes on disk, no message references them yet) ->
``consumed`` (a submit wrote this attachment's parts; first writer wins via
CAS like every M8 absorbing state) or -> ``discarded`` (the T14.4 TTL sweep).
``consume`` is deliberately **batch and all-or-nothing**: a message consumes
its whole attachment list or none of it, because a half-consumed submit would
write parts for files the next retry refuses to re-consume — the user would
watch an attachment vanish from a message that failed.

Ownership rides the ``user_id`` column directly (this table has one, §6) —
a foreign row reads as absent on every path, never as forbidden (§8.2). The
one principal-less method (:meth:`AttachmentRepo.discard_expired`) is
process maintenance with the same justification as
``InterruptRepo.expire_overdue``: the sweep cannot know whose abandoned
uploads died with a paused composer, and every user-facing path carries a
principal.

The status vocabulary is pinned three ways: the 0002 DDL CHECK,
:data:`ATTACHMENT_STATUSES`, and the partition constants below — structure
guards in ``tests/unit/test_db_migrate.py`` keep all sides equal (the
interrupt/tool_call precedent).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from app.core.errors import ConflictError, NotFoundError
from app.core.principal import Principal

from ._common import EntityId, as_entity_id, new_entity_id, now_iso
from .sqlite import SqliteDatabase

#: The one open status: bytes are staged, no message owns them yet.
ATTACHMENT_STAGED: Final = "staged"
#: Absorbing: a submit consumed the row (and wrote its parts).
ATTACHMENT_CONSUMED: Final = "consumed"
#: Absorbing: the TTL sweep reclaimed an unconsumed upload (T14.4).
ATTACHMENT_DISCARDED: Final = "discarded"
ATTACHMENT_TERMINAL: Final = frozenset({ATTACHMENT_CONSUMED, ATTACHMENT_DISCARDED})
ATTACHMENT_STATUSES: Final = frozenset({ATTACHMENT_STAGED}) | ATTACHMENT_TERMINAL

#: Column bounds mirrored from the 0002 CHECKs — the repo refuses before
#: SQLite does, so the caller sees a named ValueError instead of an
#: IntegrityError, and the DDL guard test pins the two sides equal.
MAX_DISPLAY_NAME_CHARS: Final = 255
MAX_MEDIA_TYPE_CHARS: Final = 127
MAX_WORKDIR_PATH_CHARS: Final = 512

_SHA256_RE: Final = re.compile(r"\A[0-9a-f]{64}\Z")
_MEDIA_TYPE_RE: Final = re.compile(
    r"\A[!#$%&'*+.^_`|~0-9A-Za-z-]+/[!#$%&'*+.^_`|~0-9A-Za-z-]+\Z"
)

_ATTACHMENT_COLUMNS = (
    "id, user_id, thread_id, display_name, media_type, size, sha256,"
    " workdir_path, status, created_at, consumed_at"
)


@dataclass(frozen=True)
class AttachmentRecord:
    id: str
    user_id: str
    thread_id: str
    display_name: str
    media_type: str
    size: int
    #: sha256 of the bytes as they landed. Audit only — never a dedup key
    #: (ADR-016: the file may legitimately be edited in the workspace after).
    sha256: str
    #: Workspace-relative path (no leading slash, no `..`); inside the
    #: container this is `/work/<workdir_path>`.
    workdir_path: str
    status: str
    created_at: str
    #: Non-NULL exactly when ``status == 'consumed'`` (the DDL pairs them).
    consumed_at: str | None


def _record(row) -> AttachmentRecord:
    return AttachmentRecord(
        id=str(row["id"]),
        user_id=str(row["user_id"]),
        thread_id=str(row["thread_id"]),
        display_name=str(row["display_name"]),
        media_type=str(row["media_type"]),
        size=int(row["size"]),
        sha256=str(row["sha256"]),
        workdir_path=str(row["workdir_path"]),
        status=str(row["status"]),
        created_at=str(row["created_at"]),
        consumed_at=None if row["consumed_at"] is None else str(row["consumed_at"]),
    )


def _checked_text(value: str, *, field: str, max_chars: int) -> str:
    if not value or value != value.strip():
        raise ValueError(f"attachment {field} must be a non-empty stripped string")
    if len(value) > max_chars:
        raise ValueError(
            f"attachment {field} exceeds {max_chars} characters ({len(value)})"
        )
    if "\x00" in value:
        raise ValueError(f"attachment {field} must not contain NUL")
    return value


def _checked_sha256(value: str) -> str:
    if not _SHA256_RE.match(value):
        raise ValueError("attachment sha256 must be 64 lowercase hex characters")
    return value


def _checked_media_type(value: str) -> str:
    # The repo stores what the uploader *proved by magic bytes* (T14.3); the
    # shape check here only keeps garbage out of a model-visible manifest.
    _checked_text(value, field="media_type", max_chars=MAX_MEDIA_TYPE_CHARS)
    if not _MEDIA_TYPE_RE.match(value):
        raise ValueError(
            f"attachment media_type {value!r} is not a bare type/subtype token"
        )
    return value


def _checked_workdir_path(value: str) -> str:
    _checked_text(value, field="workdir_path", max_chars=MAX_WORKDIR_PATH_CHARS)
    # This column *is* a path claim; the write discipline belongs to
    # app.workspace.paths (T3.5), but the repo refuses the two shapes that
    # would silently escape the workspace root no matter what the caller did.
    if value.startswith("/") or any(part == ".." for part in value.split("/")):
        raise ValueError("attachment workdir_path must be workspace-relative")
    return value


class AttachmentRepo:
    def __init__(self, db: SqliteDatabase) -> None:
        self._db = db

    async def stage(
        self,
        principal: Principal,
        thread_id: EntityId,
        *,
        display_name: str,
        media_type: str,
        size: int,
        sha256: str,
        workdir_path: str,
        attachment_id: EntityId | None = None,
    ) -> AttachmentRecord:
        """Record a staged upload against an **owned** thread; returns the row.

        The thread must exist and belong to *principal* (§8.2: a foreign
        thread is ``NotFoundError``, indistinguishable from a missing one).
        The bytes themselves are the caller's business — this method only
        records the fact, and the honest order is **file first, row second**
        (a row pointing at nothing is a lie the TTL sweep would chase; a
        file with no row is an orphan the T14.4 directory reconciliation
        reclaims).

        *attachment_id* lets the uploader mint the identity **before**
        writing: the landing path embeds it (``attachments/<thread>/<id>/…``,
        ADR-016), so without this parameter the caller would need the id to
        compose the path and the row to get the id. One id, one address. A
        repeated id raises ``sqlite3.IntegrityError`` (PRIMARY KEY) — the
        repo does not paper over a self-collision, because the only caller
        that could produce one is a bug replaying its own half-write.
        """
        name = _checked_text(
            display_name, field="display_name", max_chars=MAX_DISPLAY_NAME_CHARS
        )
        media = _checked_media_type(media_type)
        digest = _checked_sha256(sha256)
        path = _checked_workdir_path(workdir_path)
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            raise ValueError("attachment size must be a non-negative integer")
        tid = as_entity_id(thread_id)
        user_id = principal.user_id
        aid = new_entity_id() if attachment_id is None else as_entity_id(attachment_id)
        ts = now_iso()

        def op(conn) -> AttachmentRecord:
            owned = conn.execute(
                "SELECT id FROM thread WHERE id = ? AND user_id = ?",
                (tid, user_id),
            ).fetchone()
            if owned is None:
                raise NotFoundError("thread not found")
            conn.execute(
                "INSERT INTO attachment (id, user_id, thread_id, display_name,"
                " media_type, size, sha256, workdir_path, status, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    aid,
                    user_id,
                    tid,
                    name,
                    media,
                    size,
                    digest,
                    path,
                    ATTACHMENT_STAGED,
                    ts,
                ),
            )
            row = conn.execute(
                f"SELECT {_ATTACHMENT_COLUMNS} FROM attachment WHERE id = ?",
                (aid,),
            ).fetchone()
            assert row is not None
            return _record(row)

        return await self._db.write(op)

    async def get(
        self, principal: Principal, attachment_id: EntityId
    ) -> AttachmentRecord | None:
        """The row, or ``None`` (missing *or* foreign — §8.2 makes them one)."""
        aid = as_entity_id(attachment_id)
        user_id = principal.user_id

        def op(conn) -> AttachmentRecord | None:
            row = conn.execute(
                f"SELECT {_ATTACHMENT_COLUMNS} FROM attachment"
                " WHERE id = ? AND user_id = ?",
                (aid, user_id),
            ).fetchone()
            return _record(row) if row is not None else None

        return await self._db.read(op)

    async def list_for_thread(
        self,
        principal: Principal,
        thread_id: EntityId,
        *,
        status: str | None = None,
        limit: int = 100,
    ) -> list[AttachmentRecord]:
        """The thread's attachments in **upload order** (``created_at, id``).

        Ascending, unlike the interrupt badge: this is the order T14.5
        validates a message's references against and the order T14.7 picks
        the first ``max_images_per_message`` images from — "最先上传" is a
        read-side fact only this ordering expresses, so it lives here and
        nowhere else. *status* is an optional filter (the frontend's
        "staged uploads" list wants staged only).
        """
        if status is not None and status not in ATTACHMENT_STATUSES:
            raise ValueError(
                f"invalid attachment status {status!r}"
                f" (want {sorted(ATTACHMENT_STATUSES)} or None)"
            )
        if limit < 1:
            raise ValueError(f"limit must be >= 1 (got {limit})")
        tid = as_entity_id(thread_id)
        user_id = principal.user_id
        sql = (
            f"SELECT {_ATTACHMENT_COLUMNS} FROM attachment"
            " WHERE thread_id = ? AND user_id = ?"
        )
        params: list[object] = [tid, user_id]
        if status is not None:
            sql += " AND status = ?"
            params.append(status)
        sql += " ORDER BY created_at, id LIMIT ?"
        params.append(limit)
        return await self._db.read(
            lambda conn: [_record(r) for r in conn.execute(sql, params)]
        )

    async def consume(
        self, principal: Principal, attachment_ids: Sequence[EntityId]
    ) -> list[AttachmentRecord]:
        """Move *attachment_ids* ``staged`` -> ``consumed`` in order; all or nothing.

        One write transaction, so a failure on the third id rolls back the
        first two — a half-consumed batch would strand the consumed uploads
        behind an error response and make the retry impossible (§7's 400).
        Each transition is the usual CAS on ``status='staged'``:
        a row already terminal raises :class:`ConflictError` (duplicate
        consumption is a caller bug, and the absorbent terminal state is why
        it *can* be one), while an unknown or foreign id raises
        :class:`NotFoundError` like a missing thread (§8.2 — never "it is
        someone else's").

        The caller's list order *is* the user's intended order (T14.5);
        this method neither re-sorts nor de-duplicates — a repeated id hits
        its own CAS on the second pass and becomes a ConflictError.
        """
        ids = [as_entity_id(aid) for aid in attachment_ids]
        if not ids:
            raise ValueError("consume needs at least one attachment id")
        user_id = principal.user_id
        ts = now_iso()

        def op(conn) -> list[AttachmentRecord]:
            records: list[AttachmentRecord] = []
            for aid in ids:
                row = conn.execute(
                    f"SELECT {_ATTACHMENT_COLUMNS} FROM attachment"
                    " WHERE id = ? AND user_id = ?",
                    (aid, user_id),
                ).fetchone()
                if row is None:
                    raise NotFoundError(f"attachment {aid} not found")
                if str(row["status"]) != ATTACHMENT_STAGED:
                    raise ConflictError(f"attachment {aid} is already {row['status']}")
                cur = conn.execute(
                    "UPDATE attachment SET status = ?, consumed_at = ?"
                    " WHERE id = ? AND status = ?",
                    (ATTACHMENT_CONSUMED, ts, aid, ATTACHMENT_STAGED),
                )
                if cur.rowcount != 1:
                    # The read above and this UPDATE share one transaction on
                    # the single writer, so rowcount==0 means a bug wrote the
                    # row mid-flight — not a race. Say conflict, never corrupt.
                    raise ConflictError(f"attachment {aid} changed concurrently")
                after = conn.execute(
                    f"SELECT {_ATTACHMENT_COLUMNS} FROM attachment WHERE id = ?",
                    (aid,),
                ).fetchone()
                assert after is not None
                records.append(_record(after))
            return records

        return await self._db.write(op)

    async def discard_expired(self, cutoff: str) -> list[AttachmentRecord]:
        """CAS every ``staged`` row with ``created_at <= cutoff`` to
        ``discarded``; the rows discarded, in upload order.

        Process-level maintenance with no principal, exactly like
        :meth:`app.db.interrupts.InterruptRepo.expire_overdue` (its
        docstring's reasoning is adopted whole: the sweep cannot know whose
        uploads a abandoned composer left behind). *cutoff* is computed by
        the caller from ``settings.attachments.staged_ttl_s`` (T14.4) —
        the repo holds no clock opinion about TTLs, it only enforces the
        bound it was handed.

        Comparison is lexicographic over the ISO-8601 strings both sides
        wrote via :func:`app.db._common.now_iso` — the same admitted
        one-second imprecision as ``expire_overdue`` (``isoformat`` drops
        ``.000000`` on exact seconds), which is noise at day-scale TTLs.

        Returned records carry ``workdir_path``: the caller deletes the file
        after the row is marked (deleting first would leave a discarded row
        pointing at nothing; a failed delete after the mark is a log line,
        and the next sweep cannot re-claim an already-discarded row).
        """
        _checked_text(cutoff, field="cutoff", max_chars=64)

        def op(conn) -> list[AttachmentRecord]:
            rows = conn.execute(
                f"SELECT {_ATTACHMENT_COLUMNS} FROM attachment"
                " WHERE status = ? AND created_at <= ?"
                " ORDER BY created_at, id",
                (ATTACHMENT_STAGED, cutoff),
            ).fetchall()
            discarded: list[AttachmentRecord] = []
            for row in rows:
                cur = conn.execute(
                    "UPDATE attachment SET status = ? WHERE id = ? AND status = ?",
                    (ATTACHMENT_DISCARDED, str(row["id"]), ATTACHMENT_STAGED),
                )
                if cur.rowcount == 1:
                    after = conn.execute(
                        f"SELECT {_ATTACHMENT_COLUMNS} FROM attachment WHERE id = ?",
                        (str(row["id"]),),
                    ).fetchone()
                    assert after is not None
                    discarded.append(_record(after))
            return discarded

        return await self._db.write(op)

    async def statuses_by_id(self) -> dict[str, str]:
        """``{attachment_id: status}`` for every row, any status, any user.

        Process-level maintenance with **no principal**, for the same reason
        :meth:`discard_expired` has none and with the same non-leak boundary:
        called only by the workspace reconciliation sweep (T14.4) inside the
        process. The reconciler's question is finer than "does a row exist" —
        a **discarded** row whose file survived a failed delete must be
        retried, while a staged/consumed row's directory is someone's live
        upload — so it needs the status, and nothing else: ids are opaque,
        no owner/thread/bytes are returned, and the map cannot be turned
        into a cross-user listing a caller could act on. The §8.2 防呆 test
        names this method as the second sanctioned exception alongside
        ``discard_expired``.
        """
        return await self._db.read(
            lambda conn: {
                str(row["id"]): str(row["status"])
                for row in conn.execute("SELECT id, status FROM attachment")
            }
        )


__all__ = [
    "ATTACHMENT_CONSUMED",
    "ATTACHMENT_DISCARDED",
    "ATTACHMENT_STAGED",
    "ATTACHMENT_STATUSES",
    "ATTACHMENT_TERMINAL",
    "MAX_DISPLAY_NAME_CHARS",
    "MAX_MEDIA_TYPE_CHARS",
    "MAX_WORKDIR_PATH_CHARS",
    "AttachmentRecord",
    "AttachmentRepo",
]
