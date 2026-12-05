"""Unit tests for app.db.audit (docs/plan.md T2.6).

Verification column: writes + per-user filtered reads; **no HTTP write
path** (enforced as an import/route-shape guard, plus the append-only
source guard).
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from app.core.clock import FakeClock
from app.core.principal import Principal
from app.db.audit import (
    AuditAction,
    AuditRepo,
    list_sync,
    record_sync,
)
from app.db.migrate import migrate_database
from app.db.sqlite import SqliteDatabase, open_connection

U1 = Principal("u1")
U2 = Principal("u2")
API_DIR = Path(__file__).resolve().parents[2] / "app" / "api"


@pytest.fixture
async def repo(tmp_path: Path) -> AsyncIterator[AuditRepo]:
    path = tmp_path / "vanilla.db"
    migrate_database(path)
    conn = open_connection(path)
    try:
        for uid in ("u1", "u2"):
            conn.execute(
                "INSERT INTO users(id, email, pw_hash, pw_alg,"
                " max_concurrent_runs, daily_token_budget, created_at)"
                " VALUES (?,?,'h','s',1,1000,'2026-01-01T00:00:00+00:00')",
                (uid, f"{uid}@example.test"),
            )
    finally:
        conn.close()
    db = SqliteDatabase.open(path)
    try:
        yield AuditRepo(db)
    finally:
        await db.close()


# --- writes + filtered reads --------------------------------------------------------


async def test_write_and_per_user_filtered_read(repo: AuditRepo) -> None:
    rid = await repo.record(
        AuditAction.LOGIN, principal=U1, target="u1", ip="203.0.113.7"
    )
    assert rid >= 1
    await repo.record(AuditAction.LOGIN, principal=U2, target="u2")
    await repo.record(AuditAction.DENY, principal=U1, target="t1:read_file")
    # anonymous event (failed login for unknown account)
    await repo.record(AuditAction.LOGIN, target="ghost", ip="203.0.113.9")

    mine = await repo.list(U1)
    assert [e.action for e in mine] == ["deny", "login"]  # newest first
    assert all(e.user_id == "u1" for e in mine)
    assert mine[1].ip == "203.0.113.7" and mine[0].target == "t1:read_file"
    assert [e.user_id for e in await repo.list(U2)] == ["u2"]
    # anonymous rows are visible to no HTTP principal (§8.2 shell split)
    assert all(e.user_id is not None for e in await repo.list(U1))


async def test_list_filters(repo: AuditRepo) -> None:
    await repo.record(AuditAction.LOGIN, principal=U1)
    await repo.record(AuditAction.LOGOUT, principal=U1)
    assert [e.action for e in await repo.list(U1, action="logout")] == ["logout"]
    assert await repo.list(U1, since="2099-01-01T00:00:00+00:00") == []
    assert len(await repo.list(U1, limit=1)) == 1
    with pytest.raises(ValueError, match="limit"):
        await repo.list(U1, limit=0)


async def test_ts_comes_from_injected_clock(repo: AuditRepo) -> None:
    fake = FakeClock()
    with fake.install():
        await repo.record(AuditAction.APPROVE, principal=U1)
    (entry,) = await repo.list(U1)
    assert entry.ts == fake.now().isoformat()


async def test_detail_roundtrip_and_redaction(repo: AuditRepo) -> None:
    await repo.record(
        AuditAction.SESSION_GRANT,
        principal=U1,
        target="bash(git:status)",
        detail={"token": "sk-abcdefghijklmnop", "note": "你好"},
    )
    (entry,) = await repo.list(U1)
    assert entry.detail["note"] == "你好"
    assert "sk-abcdefghijklmnop" not in entry.detail["token"]
    assert entry.detail["token"].startswith("[redacted:")
    # raw column too — redaction must precede storage, not just reads
    conn = open_connection(repo._db.path, readonly=True)
    try:
        raw = conn.execute(
            "SELECT detail_json FROM audit_log WHERE id = ?", (entry.id,)
        ).fetchone()[0]
    finally:
        conn.close()
    assert "sk-abcdefghijklmnop" not in str(raw)


async def test_unknown_action_rejected_everywhere(repo: AuditRepo) -> None:
    for call in (
        repo.record("sudo_earned", principal=U1),
        repo.list(U1, action="sudo_earned"),
    ):
        with pytest.raises(ValueError, match="unknown audit action"):
            await call


# --- sync CLI side (T3.3 scripts) ---------------------------------------------------


async def test_sync_helpers_share_the_trail(repo: AuditRepo) -> None:
    await repo.record(AuditAction.LOGIN, principal=U1)
    conn = open_connection(repo._db.path)
    try:
        # ops scripts run as the shell principal: user_id names the victim
        rid = record_sync(
            conn,
            AuditAction.USER_DISABLED,
            user_id="u2",
            target="u2",
            detail={"reason": "spam"},
        )
        assert rid >= 1
        everyone = list_sync(conn)
        assert {e.action for e in everyone} == {"login", "user_disabled"}
        assert [e.user_id for e in list_sync(conn, user_id="u2")] == ["u2"]
        assert len(list_sync(conn, action="login")) == 1
        with pytest.raises(ValueError, match="limit"):
            list_sync(conn, limit=0)
    finally:
        conn.close()


# --- guards: append-only + no HTTP write path ---------------------------------------


def test_module_is_append_only() -> None:
    source = Path(__file__).resolve().parents[2] / "app" / "db" / "audit.py"
    text = source.read_text(encoding="utf-8").upper()
    # SQL-level mutation verbs against the table must not appear (prose in
    # docstrings notwithstanding — match statements, not words):
    assert "UPDATE AUDIT_LOG" not in text
    assert "DELETE FROM" not in text
    for name in ("delete", "purge", "update", "erase", "truncate"):
        assert not hasattr(AuditRepo, name)


def test_no_http_write_or_read_surface() -> None:
    """No app/api file may reference the audit repo at all: actions are
    server-decided side effects living in service modules (T3.x auth
    service records login via AuditRepo — the ROUTE never does). If T3.x
    needs audit in a handler-adjacent module, this guard moves to
    'handlers import services, services import audit' — the invariant is
    that request bodies can never name an audit action."""
    assert API_DIR.is_dir(), "app/api vanished; update this guard deliberately"
    for py in sorted(API_DIR.rglob("*.py")):
        text = py.read_text(encoding="utf-8")
        assert "app.db.audit" not in text, py.name
        assert "AuditRepo" not in text, py.name
        assert "record_sync" not in text, py.name
    # and no audit-shaped route path may be declared (scan the router
    # decorators statically — bootstrapping the real config store in a
    # test would trip the §8.7 trust boundary on dev boxes)
    for py in sorted(API_DIR.rglob("*.py")):
        for m in re.finditer(
            r'@\w+\.(get|post|put|patch|delete|api_route)\(\s*[\'"]([^\'"]+)',
            py.read_text(encoding="utf-8"),
        ):
            assert "audit" not in m.group(2).lower(), f"{py.name}: {m.group(2)}"


# --- enum vocabulary -----------------------------------------------------------------


def test_action_enum_values_are_the_plan_vocabulary() -> None:
    assert {a.value for a in AuditAction} == {
        "login",
        # T3.2 added these two: a failed login is operator evidence (anonymous
        # row, §8.2) and a password change is the one credential event whose
        # consequence — every other session revoked — deserves a trail entry.
        "login_failed",
        "password_changed",
        "logout",
        "session_grant",
        # T8.4: a plan approval can move a thread to another permission mode, and that mode
        # lives only in process memory — so this row is the sole durable trace of it, exactly
        # as session_grant is for a remembered pattern.
        "thread_mode",
        "approve",
        "deny",
        "reload",
        "config_check_failed",
        "user_registered",  # T3.3 open registration
        "user_disabled",
        "user_enabled",  # T3.3: disable_user --enable
        "user_quota_changed",
        "usage_anomaly",
        "global_breaker",
        "container_cap",
    }
    # StrEnum members with explicit values (§4 note 2 discipline)
    assert AuditAction.SESSION_GRANT == "session_grant"
    assert str(AuditAction.RELOAD) == "reload"


async def test_strings_accepted_for_enum_members(repo: AuditRepo) -> None:
    await repo.record("approve", principal=U1)  # plain str == member value
    (entry,) = await repo.list(U1, action=AuditAction.APPROVE)
    assert entry.action == "approve"
