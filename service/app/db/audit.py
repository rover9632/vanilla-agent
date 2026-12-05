"""`audit_log` repo + action enum (docs/plan.md T2.6).

Security evidence trail (§6/§7/§8.9/§8.11): login/logout, session grants,
approval decisions, reloads, config-check failures, ops-CLI mutations and
the §8.10 breaker trips. Two structural properties this module keeps:

- **Append-only.** There is no update/delete surface here on purpose —
  audit rows are written once and read forever (pruning is T13.5
  retention policy, not a repo API). A hygiene test pins that the module
  contains no UPDATE/DELETE SQL against the table.
- **No HTTP write path.** Nothing in ``app/api`` may import this module:
  audit actions are server-decided side effects of internal flows (auth
  service, permission engine, lifespan, ops CLIs) — never request-body
  payloads. When T3.x records login events, the call lives in the auth
  *service*, not in a route handler; the guard test enforces the import
  boundary plus "no audit-shaped route paths" on whatever routers exist.

Writes carry an optional principal: anonymous rows are legitimate
(failed login for an unknown account, reload, config-check failure, CLI
runs — the shell principal is the operator, not an app user). Reads
through :meth:`AuditRepo.list` are still principal-scoped (§8.2: users
see their own trail); rows with ``user_id IS NULL`` are visible to no
HTTP principal — cross-user visibility is shell-only via
:func:`list_sync`.

``detail_json`` is serialized and then run through the SAME redactor as
logs and event payloads (§8.6: "在日志里脱敏但在事件里原样发出不算脱敏")
— belt protection for consumers that forget to pre-redact.

Timestamps from :mod:`app.core.clock` (FakeClock-testable), action values
are the plan §9 enum plus forward-declared members for flows the plan
already fixes (each names its consumer TODO; adding actions = editing
this enum, schema has no CHECK on purpose since the DB must not gate the
code's vocabulary silently).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Final

from app.core.logging import redact_secrets
from app.core.principal import Principal

from ._common import dumps, loads, now_iso
from .sqlite import SqliteDatabase


class AuditAction(StrEnum):
    """Closed vocabulary of audited events (§9 T2.6 + planned consumers).

    Must stay in ``MEMBER = "value"`` form — snake_case values are what
    the rows store and what ops tooling greps.
    """

    LOGIN = "login"  # T3.2
    LOGIN_FAILED = "login_failed"  # T3.2 (anonymous: operator evidence, §8.2)
    LOGOUT = "logout"  # T3.2
    PASSWORD_CHANGED = "password_changed"  # T3.2 (/auth/password + sessions revoked)
    SESSION_GRANT = "session_grant"  # §8.9: grant 只进内存，痕迹在这
    # T8.4: the same argument one layer up. A plan approval can move a thread to another
    # permission mode, and that mode lives only in process memory — so without this row,
    # "which conversations is this process currently enforcing loosely, and who said so" has
    # no answer after the fact. ``target`` is ``plan->acceptEdits``: mode names only, never a
    # file or rule location (§13-D6).
    THREAD_MODE = "thread_mode"
    APPROVE = "approve"  # T8.2: resolve(allow) 带身份
    DENY = "deny"  # T8.2: resolve(deny)
    RELOAD = "reload"  # T5.2: SIGHUP outcome (incl. refusals)
    CONFIG_CHECK_FAILED = "config_check_failed"  # T5.2: bootstrap 审计失败
    USER_REGISTERED = "user_registered"  # T3.3: open registration (§8.11)
    USER_DISABLED = "user_disabled"  # T3.3: ops CLI disable_user
    USER_ENABLED = "user_enabled"  # T3.3: disable_user --enable (undo of the above)
    USER_QUOTA_CHANGED = "user_quota_changed"  # T3.3: ops CLI set_user_quota
    USAGE_ANOMALY = "usage_anomaly"  # §8.11(c): 24h 顶到 daily 预算
    GLOBAL_BREAKER = "global_breaker"  # T13.4: global_hourly_tokens 熔断
    CONTAINER_CAP = "container_cap"  # T13.4: max_live_containers 超限拒绝


_ACTIONS: Final[frozenset[str]] = frozenset(value.value for value in AuditAction)

_COLUMNS = "id, user_id, ts, action, target, detail_json, ip"
_INSERT_SQL = (
    "INSERT INTO audit_log (user_id, ts, action, target, detail_json, ip)"
    " VALUES (?, ?, ?, ?, ?, ?)"
)


@dataclass(frozen=True)
class AuditEntry:
    id: int
    user_id: str | None
    ts: str
    action: str
    target: str | None
    detail: dict[str, Any]
    ip: str | None


def _as_action(action: AuditAction | str) -> str:
    value = str(action)
    if value not in _ACTIONS:
        raise ValueError(
            f"unknown audit action {value!r}; extend AuditAction only alongside"
            " the flow that writes it (§9 T2.6 vocabulary)"
        )
    return value


def _entry(row: sqlite3.Row) -> AuditEntry:
    return AuditEntry(
        id=int(row["id"]),
        user_id=None if row["user_id"] is None else str(row["user_id"]),
        ts=str(row["ts"]),
        action=str(row["action"]),
        target=None if row["target"] is None else str(row["target"]),
        detail=loads(
            row["detail_json"]
            if row["detail_json"] is None
            else str(row["detail_json"])
        ),
        ip=None if row["ip"] is None else str(row["ip"]),
    )


def _detail_json(detail: Mapping[str, Any] | None) -> str:
    """Serialize, then redact with the shared §8.6 patterns."""
    return redact_secrets(dumps(detail))


def _build(
    action: AuditAction | str,
    *,
    user_id: str | None,
    target: str | None,
    detail: Mapping[str, Any] | None,
    ip: str | None,
    ts: str,
) -> tuple[Any, ...]:
    return (
        user_id,
        ts,
        _as_action(action),
        target,
        _detail_json(detail),
        ip,
    )


class AuditRepo:
    """Async in-process writer/reader (the service's own flows)."""

    def __init__(self, db: SqliteDatabase) -> None:
        self._db = db

    async def record(
        self,
        action: AuditAction | str,
        *,
        principal: Principal | None = None,
        target: str | None = None,
        detail: Mapping[str, Any] | None = None,
        ip: str | None = None,
    ) -> int:
        """Append one audit row; returns its id. ``principal=None`` marks
        an anonymous event (failed login, reload, CLI — shell principal).
        ``target`` is a human-greppable locator (user id, thread id, rule
        pattern, config path) — never a secret (§8.6 applies to it too)."""
        params = _build(
            action,
            user_id=None if principal is None else principal.user_id,
            target=target,
            detail=detail,
            ip=ip,
            ts=now_iso(),
        )
        return await self._db.write(
            lambda conn: int(conn.execute(_INSERT_SQL, params).lastrowid or 0)
        )

    async def list(
        self,
        principal: Principal,
        *,
        action: AuditAction | str | None = None,
        since: str | None = None,
        limit: int = 100,
    ) -> list[AuditEntry]:
        """Own trail only (§8.2): anonymous rows (user_id NULL) never
        appear to any HTTP principal. Newest first."""
        if limit < 1:
            raise ValueError(f"limit must be >= 1 (got {limit})")
        sql = f"SELECT {_COLUMNS} FROM audit_log WHERE user_id = ?"
        params: list[Any] = [principal.user_id]
        if action is not None:
            sql += " AND action = ?"
            params.append(_as_action(action))
        if since is not None:
            sql += " AND ts >= ?"
            params.append(since)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        return await self._db.read(
            lambda conn: [_entry(r) for r in conn.execute(sql, params)]
        )


# --- shell-side helpers (T3.3 CLIs; NO HTTP surface may use these) -----------------


def record_sync(
    conn: sqlite3.Connection,
    action: AuditAction | str,
    *,
    user_id: str | None = None,
    target: str | None = None,
    detail: Mapping[str, Any] | None = None,
    ip: str | None = None,
) -> int:
    """Synchronous append for ops scripts running on their own
    connection (they act as the shell principal — ``user_id`` only names
    whose account the action concerns, e.g. disable_user's victim)."""
    params = _build(
        action,
        user_id=user_id,
        target=target,
        detail=detail,
        ip=ip,
        ts=now_iso(),
    )
    return int(conn.execute(_INSERT_SQL, params).lastrowid or 0)


def list_sync(
    conn: sqlite3.Connection,
    *,
    user_id: str | None = None,
    action: AuditAction | str | None = None,
    limit: int = 100,
) -> list[AuditEntry]:
    """Cross-user reads are shell-only: ``user_id=None`` sees everything
    (including anonymous rows)."""
    if limit < 1:
        raise ValueError(f"limit must be >= 1 (got {limit})")
    sql = f"SELECT {_COLUMNS} FROM audit_log WHERE 1=1"
    params: list[Any] = []
    if user_id is not None:
        sql += " AND user_id = ?"
        params.append(user_id)
    if action is not None:
        sql += " AND action = ?"
        params.append(_as_action(action))
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    return [_entry(r) for r in conn.execute(sql, params)]
