"""`users` repo (docs/plan.md §6, consumed by M3).

Two identity rows' worth of SQL lives here, and it is the first repo that
cannot obey §8.2's uniform shape — so the exception is spelled out rather
than hidden:

- **Authed methods take a :class:`~app.core.principal.Principal`** and carry
  no user_id argument, exactly like the M2 repos (`get`, `touch_last_login`,
  `set_password`).
- **Pre-auth methods are the login/register lookups, and they are keyed by a
  secret the caller already holds or claims.** `get_by_email` answers "does
  this claimed identity exist, and what are its credentials" — the caller is
  not yet an actor, so there is no principal to demand. It returns only what
  the auth flow needs and never another user's rows: an email is not a
  capability, which is precisely why §8.11 puts the register/login rate
  buckets in front of it (T3.4) and why the login response is the same
  generic 401 whether the email is unknown, disabled, or wrong-password.
- **Shell-side helpers are module functions taking a connection**
  (`list_sync`, `set_status_sync`, `set_quota_sync`) and are **not** reachable
  from HTTP:配额与禁用 only change from a terminal (§13-D3, ADR-004). They
  mirror the precedent in :mod:`app.db.audit`.

`status` is deliberately absent from every async write method here: nothing
running inside the service may enable or disable an account.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Final

from app.core.errors import NotFoundError
from app.core.principal import Principal

from ._common import EntityId, as_entity_id, new_entity_id, now_iso
from .sqlite import SqliteDatabase

STATUS_ACTIVE: Final = "active"
STATUS_DISABLED: Final = "disabled"
_STATUSES: Final = frozenset({STATUS_ACTIVE, STATUS_DISABLED})

_COLUMNS: Final = (
    "id, email, pw_hash, pw_alg, status, max_concurrent_runs,"
    " daily_token_budget, created_at, last_login_at, register_ip"
)


@dataclass(frozen=True)
class User:
    """One row of `users`. `pw_hash`/`pw_alg` are credential material: never
    serialize this object into a response (§7's user views carry identity,
    not credentials)."""

    id: str
    email: str
    pw_hash: str
    pw_alg: str
    status: str
    max_concurrent_runs: int
    daily_token_budget: int
    created_at: str
    last_login_at: str | None
    register_ip: str | None

    @property
    def is_active(self) -> bool:
        return self.status == STATUS_ACTIVE

    @property
    def principal(self) -> Principal:
        return Principal(self.id)


def _to_user(row: sqlite3.Row) -> User:
    return User(
        id=str(row["id"]),
        email=str(row["email"]),
        pw_hash=str(row["pw_hash"]),
        pw_alg=str(row["pw_alg"]),
        status=str(row["status"]),
        max_concurrent_runs=int(row["max_concurrent_runs"]),
        daily_token_budget=int(row["daily_token_budget"]),
        created_at=str(row["created_at"]),
        last_login_at=None
        if row["last_login_at"] is None
        else str(row["last_login_at"]),
        register_ip=None if row["register_ip"] is None else str(row["register_ip"]),
    )


def _clean_email(email: str) -> str:
    """Trim, reject whitespace/控制字符, keep case.

    The column is `UNIQUE COLLATE NOCASE`, so "A@x" and "a@x" are one account
    regardless of what we store; case is preserved for display. Syntax is
    registration's business (T3.3 validates the body); this only guarantees a
    key that cannot collide with itself by trailing space.
    """
    if not isinstance(email, str):
        raise TypeError("email must be a string")
    cleaned = email.strip()
    if not cleaned:
        raise ValueError("email must not be empty")
    if any(ord(ch) < 0x21 or ord(ch) == 0x7F for ch in cleaned):
        raise ValueError("email must not contain whitespace or control characters")
    return cleaned


class UserRepo:
    """Service-side (authenticated or pre-auth) access to `users`."""

    def __init__(self, db: SqliteDatabase) -> None:
        self._db = db

    # --- pre-auth reads (see module docstring for why these have no principal) --

    async def get_by_email(self, email: str) -> User | None:
        """The login lookup. Missing → None; the caller must not distinguish
        "no such account" from "wrong password" (§7/§8.1)."""
        key = _clean_email(email)
        return await self._db.read(
            lambda conn: _maybe(
                conn.execute(
                    f"SELECT {_COLUMNS} FROM users WHERE email = ?", (key,)
                ).fetchone()
            )
        )

    async def email_exists(self, email: str) -> bool:
        """Cheaper probe for the registration path (T3.3) — same COLLATE
        NOCASE semantics as :meth:`get_by_email`."""
        key = _clean_email(email)
        return await self._db.read(
            lambda conn: (
                conn.execute("SELECT 1 FROM users WHERE email = ?", (key,)).fetchone()
                is not None
            )
        )

    # --- authed reads / writes --------------------------------------------------

    async def get(self, principal: Principal) -> User | None:
        """The caller's own row. Returns None only if the account vanished
        under a still-valid session (deleted user), which §8.2's shape makes
        un-probeable: there is no id argument to point at someone else."""
        return await self._db.read(
            lambda conn: _maybe(
                conn.execute(
                    f"SELECT {_COLUMNS} FROM users WHERE id = ?", (principal.user_id,)
                ).fetchone()
            )
        )

    # --- writes -----------------------------------------------------------------

    async def create(
        self,
        *,
        email: str,
        pw_hash: str,
        pw_alg: str,
        max_concurrent_runs: int,
        daily_token_budget: int,
        register_ip: str | None = None,
        user_id: EntityId | None = None,
    ) -> User:
        """Insert a new account at `status='active'`.

        Quota values are required, not defaulted: §8.11 makes the conservative
        defaults a *deployment* decision read from `settings.yaml`, so the
        caller (T3.3's register endpoint) must have looked them up. Re-hashing
        or re-creating a row for an existing email fails on the UNIQUE
        constraint — the caller maps that to §7's conflict, it is not silently
        merged.
        """
        _validate_pair(pw_hash, pw_alg)
        if max_concurrent_runs < 1:
            raise ValueError("max_concurrent_runs must be >= 1")
        if daily_token_budget < 0:
            raise ValueError("daily_token_budget must be >= 0")
        key = _clean_email(email)
        uid = new_entity_id() if user_id is None else as_entity_id(user_id)
        ts = now_iso()

        def op(conn: sqlite3.Connection) -> User:
            conn.execute(
                "INSERT INTO users (id, email, pw_hash, pw_alg, status,"
                " max_concurrent_runs, daily_token_budget, created_at,"
                " last_login_at, register_ip) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)",
                (
                    uid,
                    key,
                    pw_hash,
                    pw_alg,
                    STATUS_ACTIVE,
                    max_concurrent_runs,
                    daily_token_budget,
                    ts,
                    register_ip,
                ),
            )
            row = conn.execute(
                f"SELECT {_COLUMNS} FROM users WHERE id = ?", (uid,)
            ).fetchone()
            assert row is not None  # we just committed it in this transaction
            return _to_user(row)

        return await self._db.write(op)

    async def touch_last_login(self, principal: Principal) -> str:
        ts = now_iso()
        await self._db.write(lambda conn: stamp_login_sync(conn, principal.user_id, ts))
        return ts

    async def set_password(
        self, principal: Principal, *, pw_hash: str, pw_alg: str
    ) -> None:
        """Standalone credential rewrite (T3.3's CLI-free paths). The auth
        service's login/upgrade path uses :func:`stamp_login_sync` and
        :func:`apply_password_sync` inside one transaction instead."""
        await self._db.write(
            lambda conn: apply_password_sync(
                conn, principal.user_id, pw_hash=pw_hash, pw_alg=pw_alg
            )
        )


def _maybe(row: sqlite3.Row | None) -> User | None:
    return None if row is None else _to_user(row)


def _validate_pair(pw_hash: str, pw_alg: str) -> None:
    """Reject anything that is not a `app.auth.passwords.PasswordRecord` pair.

    A credential without its parameter string is the one write this schema
    makes unrecoverable: the row can never be verified or upgraded.
    """
    if not isinstance(pw_hash, str) or "$" not in pw_hash or pw_hash.strip() == "":
        raise ValueError("pw_hash must be the '<salt_hex>$<digest_hex>' form")
    if not isinstance(pw_alg, str) or not pw_alg.startswith("scrypt$"):
        raise ValueError("pw_alg must be a scrypt profile string")


# --- transaction fragments (they raise NotFoundError, and take the caller's
# --- connection so a multi-statement auth write commits or rolls back as one) ---


def stamp_login_sync(conn: sqlite3.Connection, user_id: EntityId, ts: str) -> None:
    if (
        conn.execute(
            "UPDATE users SET last_login_at = ? WHERE id = ?",
            (ts, as_entity_id(user_id)),
        ).rowcount
        != 1
    ):
        raise NotFoundError("user not found")


def apply_password_sync(
    conn: sqlite3.Connection, user_id: EntityId, *, pw_hash: str, pw_alg: str
) -> None:
    _validate_pair(pw_hash, pw_alg)
    if (
        conn.execute(
            "UPDATE users SET pw_hash = ?, pw_alg = ? WHERE id = ?",
            (pw_hash, pw_alg, as_entity_id(user_id)),
        ).rowcount
        != 1
    ):
        raise NotFoundError("user not found")


# --- shell-side helpers -------------------------------------------------------
#
# Ops CLIs only (`scripts/list_users.py`, `disable_user.py`,
# `set_user_quota.py`); no HTTP surface may reach them — a test in
# tests/unit/test_auth_sessions.py pins that app/auth and app/api never name
# `set_status_sync`, because §13-D3's "配额与禁用只能走 CLI" is only real if
# the service physically has no handle on it.


def list_sync(
    conn: sqlite3.Connection,
    *,
    limit: int = 100,
    email: str | None = None,
    status: str | None = None,
) -> list[User]:
    """`scripts/list_users.py` (§7: 运维面). Cross-user enumeration is exactly
    what the HTTP surface must not be able to do.

    Filters apply before the LIMIT, so `--status disabled` answers "who is
    disabled" rather than "how many of the newest N are disabled".
    """
    if limit < 1:
        raise ValueError(f"limit must be >= 1 (got {limit})")
    if status is not None and status not in _STATUSES:
        raise ValueError(f"status must be one of {sorted(_STATUSES)}")
    where: list[str] = []
    params: list[object] = []
    if email is not None:
        where.append("email = ?")
        params.append(_clean_email(email))
    if status is not None:
        where.append("status = ?")
        params.append(status)
    sql = f"SELECT {_COLUMNS} FROM users"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY created_at DESC, id LIMIT ?"
    params.append(limit)
    return [_to_user(r) for r in conn.execute(sql, params).fetchall()]


def get_sync(conn: sqlite3.Connection, user_id: EntityId) -> User | None:
    """Fetch one account by id, for the CLIs (`disable_user`, `set_user_quota`
    resolve their `--user-id`/`--email` target through this)."""
    row = conn.execute(
        f"SELECT {_COLUMNS} FROM users WHERE id = ?", (as_entity_id(user_id),)
    ).fetchone()
    return None if row is None else _to_user(row)


def get_by_email_sync(conn: sqlite3.Connection, email: str) -> User | None:
    """The CLIs' email lookup (same COLLATE NOCASE semantics as the async one)."""
    row = conn.execute(
        f"SELECT {_COLUMNS} FROM users WHERE email = ?", (_clean_email(email),)
    ).fetchone()
    return None if row is None else _to_user(row)


def set_status_sync(conn: sqlite3.Connection, user_id: str, status: str) -> None:
    """`scripts/disable_user.py` (T3.3). The only in-code path to `status`."""
    if status not in _STATUSES:
        raise ValueError(f"status must be one of {sorted(_STATUSES)}")
    uid = as_entity_id(user_id)
    if (
        conn.execute("UPDATE users SET status = ? WHERE id = ?", (status, uid)).rowcount
        != 1
    ):
        raise LookupError(f"no user {uid}")


def set_quota_sync(
    conn: sqlite3.Connection,
    user_id: str,
    *,
    max_concurrent_runs: int | None = None,
    daily_token_budget: int | None = None,
) -> None:
    """`scripts/set_user_quota.py` (T3.3)."""
    if max_concurrent_runs is None and daily_token_budget is None:
        raise ValueError("nothing to change: pass a quota field")
    if max_concurrent_runs is not None and max_concurrent_runs < 1:
        raise ValueError("max_concurrent_runs must be >= 1")
    if daily_token_budget is not None and daily_token_budget < 0:
        raise ValueError("daily_token_budget must be >= 0")
    sets: list[str] = []
    params: list[object] = []
    if max_concurrent_runs is not None:
        sets.append("max_concurrent_runs = ?")
        params.append(max_concurrent_runs)
    if daily_token_budget is not None:
        sets.append("daily_token_budget = ?")
        params.append(daily_token_budget)
    uid = as_entity_id(user_id)
    params.append(uid)
    sql = f"UPDATE users SET {', '.join(sets)} WHERE id = ?"
    if conn.execute(sql, params).rowcount != 1:
        raise LookupError(f"no user {uid}")
