"""Unit tests for app.db.interrupts (docs/plan.md T8.1, repo half).

The row is the whole promise HITL makes across a restart, so these cases
guard the row's three load-bearing properties:

* **ownership is the run JOIN** (§8.2) — a foreign interrupt reads as absent
  everywhere, and one method (``expire_overdue``) is process maintenance with
  no principal, guarded like ``reclaim_active`` is;
* **terminal is absorbing and first-write-wins** — every terminal write is a
  compare-and-set on ``status='pending'``, so settle races resolve into one
  answer of record, not two claims;
* **the columns mean what §6 says they mean** — ``response_json``/
  ``resolver_user_id`` exist exactly for ``resolved``; an expiry has no
  answer and no author.

The service-side half (wait, wake, run-status moves, events) lives in
:mod:`tests.unit.test_hitl_interrupts`; the boot narrowing lives in
:mod:`tests.unit.test_agent_runner`.
"""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from app.core.clock import FakeClock, use_clock
from app.core.errors import ConflictError, NotFoundError
from app.core.principal import Principal
from app.db.interrupts import (
    INTERRUPT_JSON_MAX_CHARS,
    INTERRUPT_PENDING,
    INTERRUPT_STATUSES,
    INTERRUPT_TERMINAL,
    INTERRUPT_TYPES,
    InterruptRecord,
    InterruptRepo,
)
from app.db.migrate import migrate_database
from app.db.runs import RunRepo
from app.db.sqlite import SqliteDatabase, open_connection

U1 = Principal("u1")
U2 = Principal("u2")
TS = "2026-01-01T00:00:00+00:00"


@pytest.fixture
async def env(
    tmp_path: Path,
) -> AsyncIterator[tuple[SqliteDatabase, InterruptRepo, RunRepo]]:
    """Two users, one thread/run each — the ownership split needs a foreign
    row that *exists*, not a phantom id."""
    db_path = tmp_path / "vanilla.db"
    migrate_database(db_path)
    conn = open_connection(db_path)
    try:
        conn.execute("BEGIN")
        for uid in ("u1", "u2"):
            conn.execute(
                "INSERT INTO users(id, email, pw_hash, pw_alg,"
                " max_concurrent_runs, daily_token_budget, created_at)"
                " VALUES (?,?,'h','s',1,1000,?)",
                (uid, f"{uid}@example.test", TS),
            )
        conn.execute(
            "INSERT INTO thread(id, user_id, model, permission_mode,"
            " created_at, updated_at) VALUES ('t1','u1','m','default',?,?)",
            (TS, TS),
        )
        conn.execute(
            "INSERT INTO thread(id, user_id, model, permission_mode,"
            " created_at, updated_at) VALUES ('t2','u2','m','default',?,?)",
            (TS, TS),
        )
        conn.execute(
            "INSERT INTO run(id, thread_id, user_id, status, model, max_turns,"
            " started_at, config_version) VALUES ('r1','t1','u1','running','m',"
            " 5,?,1)",
            (TS,),
        )
        conn.execute(
            "INSERT INTO run(id, thread_id, user_id, status, model, max_turns,"
            " started_at, config_version) VALUES ('r2','t2','u2','running','m',"
            " 5,?,1)",
            (TS,),
        )
        # A subagent's run (T10.3): same user, same thread, one parent — the shape the
        # reclaim sweep and the wait reads now have to distinguish, since a child's wait is
        # never a kept wait.
        conn.execute(
            "INSERT INTO run(id, thread_id, user_id, parent_run_id, agent_name, status,"
            " model, max_turns, started_at, config_version) VALUES"
            " ('r3','t1','u1','r1','reader','awaiting_input','m',5,?,1)",
            (TS,),
        )
        # One real tool_call row for the permission-kind FK (the DDL makes
        # tool_call_id a foreign key, nullable — the other half is exercised
        # by the NULL default in every other case).
        conn.execute(
            "INSERT INTO tool_call(id, run_id, call_id, tool_name, namespace,"
            " kind, status) VALUES (7,'r1','call_7','bash','builtin','exec',"
            " 'pending')"
        )
        conn.commit()
    finally:
        conn.close()
    db = SqliteDatabase.open(db_path)
    try:
        with use_clock(FakeClock(start=datetime(2026, 1, 1, tzinfo=UTC))):
            yield db, InterruptRepo(db), RunRepo(db)
    finally:
        await db.close()


async def make_interrupt(
    repo: InterruptRepo,
    principal: Principal = U1,
    run_id: str = "r1",
    **kwargs: Any,
) -> InterruptRecord:
    params: dict[str, Any] = {
        "type": "permission",
        "prompt": {"q": "允许吗"},
        "timeout_s": 60.0,
    }
    params.update(kwargs)
    return await repo.create(principal, run_id, **params)


# —— create ——


async def test_create_parks_the_pending_row(env) -> None:
    _, repo, _ = env
    rec = await make_interrupt(repo, tool_call_id=7)
    assert rec.status == "pending"
    assert rec.run_id == "r1"
    assert rec.type == "permission"
    assert rec.tool_call_id == 7
    assert rec.prompt == {"q": "允许吗"}  # non-ASCII survives the JSON round-trip
    assert rec.response is None
    assert rec.resolver_user_id is None
    assert rec.resolved_at is None
    assert rec.created_at == TS
    # timeout_at is this row's own deadline, computed once from the injected
    # clock at the moment the row exists.
    assert rec.timeout_at == "2026-01-01T00:01:00+00:00"


async def test_create_requires_an_owned_active_run(env) -> None:
    _, repo, runs = env
    with pytest.raises(NotFoundError):
        await make_interrupt(repo, run_id="nope")
    with pytest.raises(NotFoundError):
        # u1 cannot park on u2's run — and cannot learn it exists either.
        await make_interrupt(repo, run_id="r2")
    await runs.set_status(U1, "r1", "cancelled")
    with pytest.raises(ConflictError):
        # Own run, terminal: the caller's wait-path bug, reported as such.
        await make_interrupt(repo)


async def test_create_validates_its_inputs_before_touching_db(env) -> None:
    db, repo, _ = env
    with pytest.raises(ValueError, match="type"):
        await make_interrupt(repo, type="vibes")
    with pytest.raises(ValueError, match="timeout"):
        await make_interrupt(repo, timeout_s=0)
    with pytest.raises(ValueError, match="timeout"):
        await make_interrupt(repo, timeout_s=float("inf"))
    with pytest.raises(ValueError, match="timeout"):
        await make_interrupt(repo, timeout_s=float("nan"))
    with pytest.raises(ValueError, match="prompt"):
        await make_interrupt(repo, prompt={"blob": "x" * INTERRUPT_JSON_MAX_CHARS})
    count = await db.read(
        lambda c: c.execute("SELECT count(*) FROM interrupt").fetchone()[0]
    )
    assert count == 0


# —— get / list ——


async def test_get_is_owner_scoped(env) -> None:
    _, repo, _ = env
    rec = await make_interrupt(repo)
    assert (await repo.get(U1, rec.id)).status == "pending"  # type: ignore[union-attr]
    assert await repo.get(U2, rec.id) is None
    assert await repo.get(U1, "i-missing") is None


async def test_list_filters_orders_and_pages(env) -> None:
    _, repo, _ = env
    first = await make_interrupt(repo, type="question")
    second = await make_interrupt(repo, type="plan_approval")
    mine = await make_interrupt(repo, run_id="r2", principal=U2)

    pend = await repo.list(U1)
    # newest first (§7's badge page); ids are UUIDv7 so creation order holds
    assert [r.id for r in pend] == [second.id, first.id]
    assert await repo.list(U1, status="pending") == pend
    assert await repo.list(U1, status="resolved") == []
    assert [r.id for r in await repo.list(U2)] == [mine.id]  # 跨用户不串
    assert [r.id for r in await repo.list(U1, limit=1)] == [second.id]

    with pytest.raises(ValueError, match="status"):
        await repo.list(U1, status="zombie")
    with pytest.raises(ValueError, match="limit"):
        await repo.list(U1, limit=0)


# —— settle ——


async def test_settle_resolved_wins_the_row_once(env) -> None:
    _, repo, _ = env
    rec = await make_interrupt(repo)

    after, wrote = await repo.settle(U1, rec.id, status="resolved", response={"ok": 1})
    assert wrote
    assert after.status == "resolved"
    assert after.response == {"ok": 1}
    assert after.resolver_user_id == "u1"
    assert after.resolved_at == TS

    # Replay: the first answer is the record. A second writer — even a second
    # *call with different bytes* — reads back what landed first.
    again, wrote2 = await repo.settle(U1, rec.id, status="resolved", response={"ok": 2})
    assert not wrote2
    assert again.response == {"ok": 1}
    assert again.resolver_user_id == "u1"


async def test_settle_expired_and_cancelled_have_no_answer(env) -> None:
    _, repo, _ = env
    exp = await make_interrupt(repo)
    after, wrote = await repo.settle(U1, exp.id, status="expired")
    assert wrote and after.status == "expired"
    assert after.response is None
    assert after.resolver_user_id is None  # an expiry has no author
    assert after.resolved_at is not None  # but it has a time

    can = await make_interrupt(repo)
    after, wrote = await repo.settle(U1, can.id, status="cancelled")
    assert wrote and after.status == "cancelled"


async def test_settle_validates_its_contract(env) -> None:
    _, repo, _ = env
    rec = await make_interrupt(repo)
    with pytest.raises(ValueError, match="terminal"):
        await repo.settle(U1, rec.id, status="pending")
    with pytest.raises(ValueError, match="response"):
        await repo.settle(U1, rec.id, status="resolved")
    with pytest.raises(ValueError, match="response"):
        await repo.settle(U1, rec.id, status="expired", response={"ok": 1})
    with pytest.raises(NotFoundError):
        await repo.settle(U2, rec.id, status="resolved", response={})
    with pytest.raises(ValueError, match="response"):
        await repo.settle(
            U1,
            rec.id,
            status="resolved",
            response={"b": "x" * INTERRUPT_JSON_MAX_CHARS},
        )
    # the rejected attempt changed nothing:
    assert (await repo.get(U1, rec.id)).status == "pending"  # type: ignore[union-attr]


async def test_settle_cas_loses_to_a_concurrent_writer(env) -> None:
    """The CAS is the arbiter, not the caller's read: a second settle of any
    terminal kind returns the row of record and wrote=False."""
    db, repo, _ = env
    rec = await make_interrupt(repo)

    def storm(conn: sqlite3.Connection) -> tuple[int, int]:
        first = conn.execute(
            "UPDATE interrupt SET status='resolved', response_json='{}',"
            " resolved_at=?, resolver_user_id='u1' WHERE id=? AND status='pending'",
            (TS, rec.id),
        ).rowcount
        second = conn.execute(
            "UPDATE interrupt SET status='expired', resolved_at=?"
            " WHERE id=? AND status='pending'",
            (TS, rec.id),
        ).rowcount
        return first, second

    assert await db.write(storm) == (1, 0)
    after, wrote = await repo.settle(U1, rec.id, status="cancelled")
    assert not wrote and after.status == "resolved"


# —— expire_overdue (the boot sweeper) ——


async def test_expire_overdue_sweeps_only_due_pending_rows(env) -> None:
    _, repo, _ = env
    start = datetime(2026, 1, 1, tzinfo=UTC)
    with use_clock(FakeClock(start=start)):
        due = await make_interrupt(repo, timeout_s=10)
        later = await make_interrupt(repo, timeout_s=3600)
        answered = await make_interrupt(repo, timeout_s=10)
        await repo.settle(U1, answered.id, status="resolved", response={"ok": 1})

    with use_clock(FakeClock(start=datetime(2026, 1, 1, 0, 5, tzinfo=UTC))):
        expired = await repo.expire_overdue()
        assert [r.id for r in expired] == [due.id]
        # Second boot: nothing left to claim (the sweep is idempotent).
        assert await repo.expire_overdue() == []

    row = await repo.get(U1, due.id)
    assert row.status == "expired" and row.response is None  # type: ignore[union-attr]
    assert (await repo.get(U1, later.id)).status == "pending"  # type: ignore[union-attr]
    assert (await repo.get(U1, answered.id)).status == "resolved"  # type: ignore[union-attr]


async def test_expire_overdue_does_not_reach_foreign_rows(env) -> None:
    """It has no principal *by design* (it is the boot sweep), so "no HTTP
    surface" is guarded at the caller list, not here — but its CAS still must
    not rewrite a row another settle owns. The settle path's ownership JOIN
    covers the user-facing half."""
    _, repo, _ = env
    start = datetime(2026, 1, 1, tzinfo=UTC)
    with use_clock(FakeClock(start=start)):
        foreign = await make_interrupt(repo, principal=U2, run_id="r2", timeout_s=5)
    with use_clock(FakeClock(start=datetime(2026, 1, 1, 0, 1, tzinfo=UTC))):
        expired = await repo.expire_overdue()
    assert [r.id for r in expired] == [foreign.id]  # boot sees all users —
    with pytest.raises(NotFoundError):
        await repo.settle(U1, foreign.id, status="resolved", response={})  # users don't


# —— cancel_pending_for_runs / oldest_pending_for_run (T10.3) ——


async def test_a_parked_child_is_not_a_kept_wait(env) -> None:
    """:meth:`app.db.runs.RunRepo.reclaim_active` keeps a root run's wait and never a child's.

    The distinction is the whole of "子树随根回收": a child's run is a step inside a parent turn
    that a restart deleted, so nothing can drive its wait onward — keeping it would leave the
    badge counting a question no answer can revive.
    """
    _, _, runs = env
    # r1 (root) parks with a pending ask; r3 (the child) parks the same way.
    _, interrupts, _ = env
    with use_clock(FakeClock(start=datetime(2026, 1, 1, tzinfo=UTC))):
        await make_interrupt(interrupts, run_id="r1", timeout_s=3600)
        await make_interrupt(interrupts, run_id="r3", timeout_s=3600)
    reclaimed, kept = await runs.reclaim_active(error_code="process_restarted")
    assert {run.id for run in kept} == {"r1"}, [run.id for run in kept]
    # r2 is the other user's dangling root (no wait at all) — reclaimed as before, so the only
    # difference T10.3 makes is the parked child landing in the reclaimed list.
    assert {run.id for run in reclaimed} == {"r2", "r3"}, [run.id for run in reclaimed]
    assert (await runs.get(U1, "r3")).status == "failed"  # type: ignore[union-attr]
    # The root's row is untouched. (It reads ``running`` rather than ``awaiting_input`` because
    # only :class:`app.hitl.interrupts.InterruptService` stamps that; the repo's keep clause
    # reads the wait, which is the durable half.)
    assert (await runs.get(U1, "r1")).status == "running"  # type: ignore[union-attr]


async def test_cancel_pending_for_runs_settles_only_the_named_runs(env) -> None:
    _, repo, _ = env
    mine = await make_interrupt(repo, run_id="r3", timeout_s=3600)
    other = await make_interrupt(repo, run_id="r1", timeout_s=3600)
    cancelled = await repo.cancel_pending_for_runs(["r3"])
    assert cancelled == [mine.id]
    assert (await repo.get(U1, mine.id)).status == "cancelled"  # type: ignore[union-attr]
    assert (await repo.get(U1, other.id)).status == "pending"  # type: ignore[union-attr]
    # A cancelled row carries no answer: an approval that was withdrawn is not an approval.
    row = await repo.get(U1, mine.id)
    assert row is not None and row.response is None and row.resolver_user_id is None
    # Idempotent, and an empty request costs nothing.
    assert await repo.cancel_pending_for_runs(["r3"]) == []
    assert await repo.cancel_pending_for_runs([]) == []


async def test_cancel_pending_for_runs_never_overwrites_an_answer(env) -> None:
    """The CAS is the point: a human who answered first owns the record."""
    _, repo, _ = env
    answered = await make_interrupt(repo, run_id="r3", timeout_s=3600)
    await repo.settle(
        U1, answered.id, status="resolved", response={"decision": "allow"}
    )
    assert await repo.cancel_pending_for_runs(["r3"]) == []
    row = await repo.get(U1, answered.id)
    assert row is not None and row.status == "resolved"
    assert row.response == {"decision": "allow"}


async def test_oldest_pending_for_run_reads_one_runs_wait(env) -> None:
    _, repo, _ = env
    child = await make_interrupt(repo, run_id="r3", timeout_s=3600)
    await make_interrupt(repo, run_id="r1", timeout_s=3600)
    found = await repo.oldest_pending_for_run(U1, "r3")
    assert found is not None and found.id == child.id
    # A settled wait is not a wait, and a foreign caller reads nothing at all (§8.2).
    await repo.settle(U1, child.id, status="cancelled")
    assert await repo.oldest_pending_for_run(U1, "r3") is None
    assert await repo.oldest_pending_for_run(U2, "r1") is None


# —— vocabulary ——


async def test_status_and_type_sets_are_the_ddls() -> None:
    """The pair this module asserts against 0001 is pinned from the schema side
    in ``test_db_migrate.py``; here is the code side: the partition holds and
    the sets are what §4/§6 published."""
    assert INTERRUPT_TYPES == {
        "permission",
        "question",
        "plan_approval",
        "elicitation",
    }
    assert INTERRUPT_STATUSES == {"pending", "resolved", "expired", "cancelled"}
    assert INTERRUPT_PENDING not in INTERRUPT_TERMINAL
    assert INTERRUPT_STATUSES == {INTERRUPT_PENDING} | INTERRUPT_TERMINAL


def test_wire_vocabularies_restate_the_repo_sets() -> None:
    """T7.1's restatement-with-a-guard idiom: ``app.agent.events`` may not
    import ``app.db`` (its module docstring says so), so the raised payload's
    ``type`` Literal and the hitl model's status Literal are *copies* — this
    is the seam that keeps the copies from drifting into two vocabularies."""
    from typing import get_args

    from app.agent.events import InterruptRaisedPayload, InterruptResolvedPayload
    from app.hitl.interrupts import Interrupt

    assert set(get_args(InterruptRaisedPayload.model_fields["type"].annotation)) == (
        INTERRUPT_TYPES
    )
    assert set(
        get_args(InterruptResolvedPayload.model_fields["status"].annotation)
    ) == (INTERRUPT_TERMINAL)
    assert set(get_args(Interrupt.model_fields["status"].annotation)) == (
        INTERRUPT_STATUSES
    )
    assert set(get_args(Interrupt.model_fields["type"].annotation)) == INTERRUPT_TYPES
