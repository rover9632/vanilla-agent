"""`sessions` repo (docs/plan.md §6, consumed by T3.2).

Cookie sessions per §8.1: the browser holds the raw token, this table holds
only `sha256(token)` (so a DB dump is not a credential list), and **there is
no `revoked` flag — a session exists while its row exists**. Logout and
password change therefore DELETE rows; "revoke" and "delete" are the same
operation here, which is also why nothing has to remember to clear a flag.

Ownership shape (§8.2) has one pre-auth hole and it is intentional:
:meth:`SessionRepo.resolve` is keyed by `token_hash`, not by a principal,
because it is *how a principal comes into existence* — the caller has already
proven possession of the secret, and there is no actor to demand yet. Every
method that runs after resolution takes a :class:`~app.core.principal.Principal`
and carries no user_id parameter, so a resolved session can only be touched,
renewed or revoked by its own owner.

The `status='active'` predicate lives in :meth:`resolve`'s JOIN, not in the
auth service: "a disabled account's existing sessions stop working" is then a
property of the read path itself, so no caller can forget to check.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from typing import Final

from app.core.errors import NotFoundError
from app.core.principal import Principal

from ._common import EntityId, as_entity_id, new_entity_id, now_iso
from .sqlite import SqliteDatabase

_COLUMNS: str = "id, user_id, expires_at, last_seen_at"
_JOIN_COLUMNS: str = "s.id, s.user_id, s.expires_at, s.last_seen_at"
_TOKEN_HASH_RE: Final = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class Session:
    """A live session, as the auth layer needs it. `token_hash` is
    deliberately not carried out of the repo."""

    id: str
    user_id: str
    expires_at: str
    last_seen_at: str

    @property
    def principal(self) -> Principal:
        return Principal(self.user_id)


def _to_session(row: sqlite3.Row) -> Session:
    return Session(
        id=str(row["id"]),
        user_id=str(row["user_id"]),
        expires_at=str(row["expires_at"]),
        last_seen_at=str(row["last_seen_at"]),
    )


def _checked_hash(token_hash: str) -> str:
    """A sha256 hex digest, nothing else.

    The whole point of the column is that it is *not* the token; accepting a
    43-character `token_urlsafe` string because a caller forgot to hash would
    turn a DB read into a session mint.
    """
    if not _TOKEN_HASH_RE.match(token_hash):
        raise ValueError("token_hash must be a 64-char lowercase sha256 hex digest")
    return token_hash


class SessionRepo:
    def __init__(self, db: SqliteDatabase) -> None:
        self._db = db

    # --- pre-auth read (see module docstring) ----------------------------------

    async def resolve(
        self, token_hash: str, *, now: str | None = None
    ) -> Session | None:
        """The one lookup a request may make before there is an actor.

        Returns None for unknown token, expired row, **and disabled or deleted
        account alike** — the disabled case is the plan's T3.2 gate ("注册后
        被 disable → 已存在的 session 立即失效"), and it is answered here
        rather than by every caller.
        """
        ts = now_iso() if now is None else now
        key = _checked_hash(token_hash)
        sql = (
            f"SELECT {_JOIN_COLUMNS} FROM sessions s"
            " JOIN users u ON u.id = s.user_id"
            " WHERE s.token_hash = ? AND s.expires_at > ? AND u.status = 'active'"
        )

        def op(conn: sqlite3.Connection) -> Session | None:
            row = conn.execute(sql, (key, ts)).fetchone()
            return None if row is None else _to_session(row)

        return await self._db.read(op)

    # --- authed writes ----------------------------------------------------------

    async def issue(
        self,
        principal: Principal,
        *,
        token_hash: str,
        expires_at: str,
        user_agent: str | None = None,
        ip: str | None = None,
        session_id: EntityId | None = None,
    ) -> str:
        """Insert one session, pruning that user's already-expired rows in the
        same write.

        Pruning is scoped to the user and bounded by the delete, so login
        cost does not grow with the table; a global sweep is retention policy
        (T13.5), not something to hang off an authentication event.
        """
        key = _checked_hash(token_hash)
        sid = new_entity_id() if session_id is None else as_entity_id(session_id)
        ts = now_iso()

        def op(conn: sqlite3.Connection) -> str:
            conn.execute(
                "DELETE FROM sessions WHERE user_id = ? AND expires_at <= ?",
                (principal.user_id, ts),
            )
            conn.execute(
                "INSERT INTO sessions (id, user_id, token_hash, expires_at,"
                " last_seen_at, user_agent, ip) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (sid, principal.user_id, key, expires_at, ts, user_agent, ip),
            )
            return sid

        return await self._db.write(op)

    async def touch(
        self,
        principal: Principal,
        session_id: EntityId,
        *,
        last_seen_at: str | None = None,
        expires_at: str | None = None,
    ) -> bool:
        """Renew the row's clock. False means the session is gone (logged out,
        revoked by a password change, or pruned) between resolve and touch —
        which the auth layer treats as "this request is unauthenticated", not
        as an error."""
        sets: list[str] = []
        params: list[object] = []
        if last_seen_at is not None:
            sets.append("last_seen_at = ?")
            params.append(last_seen_at)
        if expires_at is not None:
            sets.append("expires_at = ?")
            params.append(expires_at)
        if not sets:
            raise ValueError("touch needs last_seen_at and/or expires_at")
        params.extend([principal.user_id, as_entity_id(session_id)])
        sql = f"UPDATE sessions SET {', '.join(sets)} WHERE user_id = ? AND id = ?"
        return await self._db.write(
            lambda conn: conn.execute(sql, params).rowcount == 1
        )

    async def revoke(self, principal: Principal, session_id: EntityId) -> bool:
        """Log out this one session. Idempotent: False when it is already gone."""
        sql = "DELETE FROM sessions WHERE user_id = ? AND id = ?"
        return await self._db.write(
            lambda conn: (
                conn.execute(
                    sql, (principal.user_id, as_entity_id(session_id))
                ).rowcount
                == 1
            )
        )

    async def revoke_all(
        self, principal: Principal, *, except_session_id: EntityId | None = None
    ) -> int:
        sql, params = _revoke_all_sql(principal.user_id, except_session_id)
        return await self._db.write(lambda conn: conn.execute(sql, params).rowcount)

    # --- authed reads -----------------------------------------------------------

    async def list_active(
        self, principal: Principal, *, now: str | None = None, limit: int = 50
    ) -> list[Session]:
        """Own sessions only — the account-settings view's "other devices"
        list. (There is no cross-user variant on this class; the shell helper
        below is CLI-only.)"""
        if limit < 1:
            raise ValueError(f"limit must be >= 1 (got {limit})")
        ts = now_iso() if now is None else now
        sql = (
            f"SELECT {_COLUMNS} FROM sessions WHERE user_id = ? AND expires_at > ?"
            " ORDER BY last_seen_at DESC, id LIMIT ?"
        )
        return await self._db.read(
            lambda conn: [
                _to_session(r)
                for r in conn.execute(sql, (principal.user_id, ts, limit))
            ]
        )


def _revoke_all_sql(
    user_id: str, except_session_id: EntityId | None
) -> tuple[str, list[object]]:
    sql = "DELETE FROM sessions WHERE user_id = ?"
    params: list[object] = [user_id]
    if except_session_id is not None:
        sql += " AND id <> ?"
        params.append(as_entity_id(except_session_id))
    return sql, params


# --- transaction fragments ----------------------------------------------------


def issue_sync(
    conn: sqlite3.Connection,
    user_id: EntityId,
    *,
    token_hash: str,
    expires_at: str,
    last_seen_at: str | None = None,
    user_agent: str | None = None,
    ip: str | None = None,
    session_id: EntityId | None = None,
) -> str:
    """Insert a session on the caller's connection (used by the login
    transaction, which writes user stamps and the session together)."""
    key = _checked_hash(token_hash)
    sid = new_entity_id() if session_id is None else as_entity_id(session_id)
    conn.execute(
        "INSERT INTO sessions (id, user_id, token_hash, expires_at, last_seen_at,"
        " user_agent, ip) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            sid,
            as_entity_id(user_id),
            key,
            expires_at,
            last_seen_at or now_iso(),
            user_agent,
            ip,
        ),
    )
    return sid


def revoke_all_sync(
    conn: sqlite3.Connection,
    user_id: EntityId,
    *,
    except_session_id: EntityId | None = None,
) -> int:
    """Kick every other session of this user (password change). Raises
    NotFoundError on an unknown user so a typo'd id cannot "succeed" silently."""
    uid = as_entity_id(user_id)
    if conn.execute("SELECT 1 FROM users WHERE id = ?", (uid,)).fetchone() is None:
        raise NotFoundError("user not found")
    sql, params = _revoke_all_sql(uid, except_session_id)
    return conn.execute(sql, params).rowcount


# --- shell-side helpers (ops CLIs only) ---------------------------------------


def list_all_sync(
    conn: sqlite3.Connection, user_id: EntityId, *, now: str | None = None
) -> list[Session]:
    """`scripts/list_users.py` (T3.3): whose sessions are live. Cross-user by
    design — this is the shell surface, not the HTTP one."""
    ts = now_iso() if now is None else now
    rows = conn.execute(
        f"SELECT {_COLUMNS} FROM sessions WHERE user_id = ? AND expires_at > ?"
        " ORDER BY last_seen_at DESC, id",
        (as_entity_id(user_id), ts),
    ).fetchall()
    return [_to_session(r) for r in rows]


def prune_expired_sync(
    conn: sqlite3.Connection, *, before: str | None = None, limit: int = 500
) -> int:
    """Delete dead rows (T13.5 retention; cheap enough for a cron)."""
    if limit < 1:
        raise ValueError(f"limit must be >= 1 (got {limit})")
    ts = now_iso() if before is None else before
    rows = conn.execute(
        "SELECT id FROM sessions WHERE expires_at <= ? LIMIT ?", (ts, limit)
    ).fetchall()
    if not rows:
        return 0
    marks = ",".join("?" for _ in rows)
    conn.execute(f"DELETE FROM sessions WHERE id IN ({marks})", [r["id"] for r in rows])
    return len(rows)
