"""Unit/integration tests for app.hitl.interrupts (docs/plan.md T8.1).

The plan's verification column, case by case:

* **ask → resolve → 循环恢复** — :func:`test_raise_parks_the_wait_and_resolve_wakes_it`:
  a parked waiter task returns the answered row, the run row makes the whole
  round trip ``running → awaiting_input → running``, and the two events fire
  in order. The "loop" here is the waiter task itself — the real loop's seam
  is T8.2's, and the service must work before that wiring exists.
* **重复 resolve 幂等** — :func:`test_replay_resolve_returns_the_recorded_answer`.
* **超时置 expired** — :func:`test_waiter_timeout_expires_the_wait` (a real,
  tiny ``timeout_s``; the DB deadline itself is clock-driven and asserted in
  :mod:`tests.unit.test_db_interrupts`).
* **重启后可 resolve**（本项的机制半）—
  :func:`test_resolve_without_a_waiter_lands_in_the_row`: the future registry
  is a convenience; with no waiter in this process, resolve still writes the
  answer of record and touches no run status — exactly the state T8.2's
  resume reads after a restart.

Plus the edges the mechanism owns: cancellation retires the row as
``cancelled`` and re-raises (never through ``running``), a failed announcement
rolls the whole raise back, foreign principals cannot even find the row, and
the CAS loser (resolve winning the timeout race) adopts the answer instead of
expiring over it.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from app.agent.events import EventType, InterruptRaisedPayload, InterruptResolvedPayload
from app.core.clock import FakeClock, use_clock
from app.core.errors import ConflictError, NotFoundError
from app.core.principal import Principal
from app.db.interrupts import InterruptRecord, InterruptRepo
from app.db.migrate import migrate_database
from app.db.runs import RunRepo
from app.db.sqlite import SqliteDatabase, open_connection
from app.hitl.interrupts import DEFAULT_INTERRUPT_TIMEOUT_S, Interrupt, InterruptService

U1 = Principal("u1")
U2 = Principal("u2")
TS = "2026-01-01T00:00:00+00:00"


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[SqliteDatabase]:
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
            "INSERT INTO run(id, thread_id, user_id, status, model, max_turns,"
            " started_at, config_version) VALUES ('r1','t1','u1','running','m',"
            " 5,?,1)",
            (TS,),
        )
        conn.commit()
    finally:
        conn.close()
    database = SqliteDatabase.open(db_path)
    try:
        yield database
    finally:
        await database.close()


class Bus:
    """Recording :class:`app.agent.runner.RunEventBus`; may fail on demand."""

    def __init__(self, *, fail_on: EventType | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.fail_on = fail_on

    async def emit(
        self,
        *,
        principal: Principal,
        run_id: str,
        thread_id: str,
        event_type: EventType,
        payload: Mapping[str, Any],
        visibility: str = "ui",
    ) -> None:
        if event_type is self.fail_on:
            raise RuntimeError("bus exploded")
        self.calls.append(
            {
                "principal": principal,
                "run_id": run_id,
                "thread_id": thread_id,
                "event_type": event_type,
                "payload": dict(payload),
            }
        )

    def types(self) -> list[EventType]:
        return [call["event_type"] for call in self.calls]

    def payloads(self, event_type: EventType) -> list[dict[str, Any]]:
        return [c["payload"] for c in self.calls if c["event_type"] is event_type]


def make_service(
    db: SqliteDatabase, *, events: Bus | None = None
) -> tuple[InterruptService, InterruptRepo, RunRepo]:
    interrupts = InterruptRepo(db)
    runs = RunRepo(db)
    return InterruptService(interrupts, runs, events=events), interrupts, runs


async def run_status(runs: RunRepo) -> str:
    row = await runs.get(U1, "r1")
    assert row is not None
    return row.status


async def wait_parked(service: InterruptService, task: asyncio.Task[Any]) -> None:
    """Poll until the waiter is provably registered (and give it a loop turn to
    be), rather than sleeping a guess."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 2.0
    while service.pending_waiters == 0:
        if loop.time() > deadline or task.done():
            raise AssertionError("waiter never parked")
        await asyncio.sleep(0.002)


# ---------------------------------------------------------------------------
# 验收①：raise → resolve → 恢复
# ---------------------------------------------------------------------------


async def test_raise_parks_the_wait_and_resolve_wakes_it(db: SqliteDatabase) -> None:
    bus = Bus()
    service, interrupts, runs = make_service(db, events=bus)
    outcome: asyncio.Task[Interrupt] = asyncio.create_task(
        service.raise_interrupt(
            U1,
            run_id="r1",
            thread_id="t1",
            type="permission",
            prompt={"pattern": "bash(git *)", "note": "命令审批"},
            timeout_s=60.0,
        )
    )
    await wait_parked(service, outcome)

    # While parked: the row is the truth, the run is waiting, the stream was told.
    rows = await interrupts.list(U1, status="pending")
    assert len(rows) == 1
    assert await run_status(runs) == "awaiting_input"
    assert bus.types() == [EventType.INTERRUPT_RAISED]
    raised = InterruptRaisedPayload.model_validate(
        bus.payloads(EventType.INTERRUPT_RAISED)[0]
    )
    assert raised.interrupt_id == rows[0].id
    assert raised.type == "permission"
    assert raised.prompt == {"pattern": "bash(git *)", "note": "命令审批"}

    final = await service.resolve(U1, rows[0].id, response={"approved": True})
    result = await outcome

    assert final.status == "resolved" and final.response == {"approved": True}
    assert final.resolver_user_id == "u1" and final.resolved_at is not None
    assert result == final  # the waiter returns the row of record, not a copy
    assert await run_status(runs) == "running"  # the writer restored itself
    assert service.pending_waiters == 0
    assert bus.types() == [EventType.INTERRUPT_RAISED, EventType.INTERRUPT_RESOLVED]
    resolved = InterruptResolvedPayload.model_validate(
        bus.payloads(EventType.INTERRUPT_RESOLVED)[0]
    )
    assert resolved == InterruptResolvedPayload(
        interrupt_id=rows[0].id, status="resolved", response={"approved": True}
    )


async def test_raise_works_with_no_bus(db: SqliteDatabase) -> None:
    """Events are who-watches bookkeeping; the row and the wake are the
    mechanism. A harness without a bus must complete the same round trip."""
    service, interrupts, runs = make_service(db, events=None)
    outcome = asyncio.create_task(
        service.raise_interrupt(
            U1,
            run_id="r1",
            thread_id="t1",
            type="question",
            prompt={"q": "?"},
            timeout_s=60.0,
        )
    )
    await wait_parked(service, outcome)
    rows = await interrupts.list(U1, status="pending")
    final = await service.resolve(U1, rows[0].id, response={"answer": "a"})
    assert (await outcome) == final
    assert await run_status(runs) == "running"


# ---------------------------------------------------------------------------
# 验收②：重复 resolve 幂等
# ---------------------------------------------------------------------------


async def test_replay_resolve_returns_the_recorded_answer(db: SqliteDatabase) -> None:
    bus = Bus()
    service, interrupts, runs = make_service(db, events=bus)
    outcome = asyncio.create_task(
        service.raise_interrupt(
            U1,
            run_id="r1",
            thread_id="t1",
            type="permission",
            prompt={},
            timeout_s=60.0,
        )
    )
    await wait_parked(service, outcome)
    iid = (await interrupts.list(U1, status="pending"))[0].id

    first = await service.resolve(U1, iid, response={"approved": True})
    await outcome
    # A second resolve — with different bytes — cannot rewrite history: the
    # row is the record, and idempotency is row-level, not body-level.
    replay = await service.resolve(U1, iid, response={"approved": False})
    assert replay == first
    assert (await interrupts.get(U1, iid)).response == {"approved": True}  # type: ignore[union-attr]
    # ...and the replay announces nothing new.
    assert bus.types().count(EventType.INTERRUPT_RESOLVED) == 1
    assert await run_status(runs) == "running"


async def test_resolve_foreign_user_is_absent_and_leaves_the_wait_open(
    db: SqliteDatabase,
) -> None:
    service, interrupts, _runs = make_service(db, events=Bus())
    outcome = asyncio.create_task(
        service.raise_interrupt(
            U1,
            run_id="r1",
            thread_id="t1",
            type="permission",
            prompt={},
            timeout_s=60.0,
        )
    )
    await wait_parked(service, outcome)
    iid = (await interrupts.list(U1, status="pending"))[0].id

    with pytest.raises(NotFoundError):
        await service.resolve(U2, iid, response={"approved": True})

    outcome.cancel()
    with pytest.raises(asyncio.CancelledError):
        await outcome
    assert (await interrupts.get(U2, iid)) is None  # existence itself is private


# ---------------------------------------------------------------------------
# 验收③：超时置 expired
# ---------------------------------------------------------------------------


async def test_waiter_timeout_expires_the_wait(db: SqliteDatabase) -> None:
    bus = Bus()
    service, interrupts, runs = make_service(db, events=bus)
    final = await service.raise_interrupt(
        U1,
        run_id="r1",
        thread_id="t1",
        type="permission",
        prompt={},
        timeout_s=0.05,  # real, tiny: the wait must actually end in-test
    )
    assert final.status == "expired"
    assert final.response is None and final.resolver_user_id is None
    row = await interrupts.get(U1, final.id)
    assert row is not None and row.status == "expired"
    assert await run_status(runs) == "running"  # the writer restores itself
    assert service.pending_waiters == 0
    resolved = InterruptResolvedPayload.model_validate(
        bus.payloads(EventType.INTERRUPT_RESOLVED)[0]
    )
    assert resolved.status == "expired" and resolved.response is None


async def test_default_timeout_is_a_finite_human_scale(db: SqliteDatabase) -> None:
    """The mechanism default exists so callers state nothing and the wait is
    still bounded; a raise without ``timeout_s`` parks against it."""
    service, interrupts, _ = make_service(db, events=Bus())
    assert DEFAULT_INTERRUPT_TIMEOUT_S == 1800.0
    with use_clock(FakeClock(start=datetime(2026, 1, 1, tzinfo=UTC))):
        task = asyncio.create_task(
            service.raise_interrupt(
                U1, run_id="r1", thread_id="t1", type="question", prompt={}
            )
        )
        await wait_parked(service, task)
        row = (await interrupts.list(U1, status="pending"))[0]
        assert row.timeout_at == "2026-01-01T00:30:00+00:00"  # clock: 00:00 + 30 min
        await service.resolve(U1, row.id, response={"done": True})
        result = await asyncio.wait_for(task, timeout=2.0)
    assert result.status == "resolved"


# ---------------------------------------------------------------------------
# cancellation
# ---------------------------------------------------------------------------


async def test_cancelling_the_waiter_retires_the_row(db: SqliteDatabase) -> None:
    """Run cancel reaches a parked wait: the row goes ``cancelled`` (a dead
    run's question must not live in the badge), the status is NOT restored —
    the run is heading to terminal and its terminal author owns the row — and
    the cancellation re-raises, never disguised (invariant #3)."""
    bus = Bus()
    service, interrupts, runs = make_service(db, events=bus)
    task = asyncio.create_task(
        service.raise_interrupt(
            U1,
            run_id="r1",
            thread_id="t1",
            type="permission",
            prompt={},
            timeout_s=60.0,
        )
    )
    await wait_parked(service, task)
    iid = (await interrupts.list(U1, status="pending"))[0].id

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    row = await interrupts.get(U1, iid)
    assert (
        row is not None and row.status == "cancelled" and row.resolver_user_id is None
    )
    assert await run_status(runs) == "awaiting_input"  # untouched, deliberately
    assert service.pending_waiters == 0
    resolved = InterruptResolvedPayload.model_validate(
        bus.payloads(EventType.INTERRUPT_RESOLVED)[0]
    )
    assert resolved.status == "cancelled" and resolved.response is None


# ---------------------------------------------------------------------------
# resolve without a waiter — the restart-shaped case (机制 half of 重启演练;
# the boot-sweep half lives in tests/unit/test_agent_runner.py)
# ---------------------------------------------------------------------------


async def test_resolve_without_a_waiter_lands_in_the_row(db: SqliteDatabase) -> None:
    bus = Bus()
    service, interrupts, runs = make_service(db, events=bus)
    # The state a restart leaves behind: durable row, no future, nobody here.
    rec = await interrupts.create(
        U1, "r1", type="permission", prompt={}, timeout_s=3600
    )
    await runs.set_status(U1, "r1", "awaiting_input")
    assert service.pending_waiters == 0

    final = await service.resolve(U1, rec.id, response={"approved": False})
    assert final.status == "resolved" and final.response == {"approved": False}
    # resolve never moves the run row — the (future) resumed task does that.
    assert await run_status(runs) == "awaiting_input"
    assert bus.types() == [EventType.INTERRUPT_RESOLVED]


async def test_resolve_after_expiry_or_cancel_is_a_conflict(db: SqliteDatabase) -> None:
    service, interrupts, _ = make_service(db, events=None)
    exp = await interrupts.create(U1, "r1", type="question", prompt={}, timeout_s=3600)
    await interrupts.settle(U1, exp.id, status="expired")
    with pytest.raises(ConflictError):
        await service.resolve(U1, exp.id, response={"answer": "late"})

    can = await interrupts.create(U1, "r1", type="question", prompt={}, timeout_s=3600)
    await interrupts.settle(U1, can.id, status="cancelled")
    with pytest.raises(ConflictError):
        await service.resolve(U1, can.id, response={"answer": "late"})


async def test_waiter_adopts_answer_written_while_run_was_terminated(
    db: SqliteDatabase,
) -> None:
    """A resolve landed, then the run reached terminal *before* its own waiter
    could restore the status: the restore must walk away (absorbing rule — the
    terminal author owns the row) while the wait still returns the answered
    row. This is the drain shape: the answer is real, the run is over."""
    service, interrupts, runs = make_service(db, events=Bus())
    task = asyncio.create_task(
        service.raise_interrupt(
            U1,
            run_id="r1",
            thread_id="t1",
            type="permission",
            prompt={},
            timeout_s=60.0,
        )
    )
    await wait_parked(service, task)
    iid = (await interrupts.list(U1, status="pending"))[0].id
    await service.resolve(U1, iid, response={"approved": True})
    # Beat the waiter back in: the terminal write wins before its restore.
    await runs.set_status(U1, "r1", "cancelled")
    result = await task
    assert result.status == "resolved" and result.response == {"approved": True}
    assert await run_status(runs) == "cancelled"  # not rewritten to running


async def test_restore_refuses_to_reopen_a_terminal_run(
    db: SqliteDatabase,
) -> None:
    """``_restore_running``'s guard, deterministically: when the row has gone
    terminal while the wait was parked (the supervisor writing the cancel), the
    wake must not resurrect it — ``ConflictError`` is a walk-away signal, and
    the answered wait still returns its row of record. (The wake ordering makes
    the natural drain shape racy; this pins the guard itself.)"""

    class RaceRuns(RunRepo):
        async def set_status(self, principal, run_id, status, *, error_code=None):  # type: ignore[no-untyped-def]
            if status == "running":
                raise ConflictError("run is already terminal (cancelled)")
            return await super().set_status(
                principal, run_id, status, error_code=error_code
            )

    interrupts = InterruptRepo(db)
    service = InterruptService(interrupts, RaceRuns(db), events=Bus())
    task = asyncio.create_task(
        service.raise_interrupt(
            U1,
            run_id="r1",
            thread_id="t1",
            type="permission",
            prompt={},
            timeout_s=60.0,
        )
    )
    await wait_parked(service, task)
    iid = (await interrupts.list(U1, status="pending"))[0].id
    final = await service.resolve(U1, iid, response={"ok": True})
    result = await task
    assert result == final and result.status == "resolved"
    row = await RunRepo(db).get(U1, "r1")
    assert row is not None and row.status == "awaiting_input"  # not reopened


async def test_resolve_still_lands_when_the_announcement_fails(
    db: SqliteDatabase,
) -> None:
    """Reporting is not correctness: a bus that breaks on the resolved event
    must not turn an answered approval back into an error — the row is the
    record and the waiter still wakes."""
    bus = Bus(fail_on=EventType.INTERRUPT_RESOLVED)
    service, interrupts, runs = make_service(db, events=bus)
    task = asyncio.create_task(
        service.raise_interrupt(
            U1,
            run_id="r1",
            thread_id="t1",
            type="permission",
            prompt={},
            timeout_s=60.0,
        )
    )
    await wait_parked(service, task)
    iid = (await interrupts.list(U1, status="pending"))[0].id
    final = await service.resolve(U1, iid, response={"approved": False})
    result = await task
    assert final.status == "resolved" and result == final
    assert (await interrupts.get(U1, iid)).status == "resolved"  # type: ignore[union-attr]
    assert await run_status(runs) == "running"
    assert bus.types() == [EventType.INTERRUPT_RAISED]  # the failed one isn't recorded


# ---------------------------------------------------------------------------
# raise-side failure seams
# ---------------------------------------------------------------------------


async def test_announcement_failure_rolls_the_raise_back(db: SqliteDatabase) -> None:
    """An ask nobody could ever see is not an ask: the row retires, the run
    status is undone, the registry stays empty, and the caller gets the
    error (T8.2's gate reads it as fail-closed)."""
    bus = Bus(fail_on=EventType.INTERRUPT_RAISED)
    service, interrupts, runs = make_service(db, events=bus)
    with pytest.raises(RuntimeError, match="bus exploded"):
        await service.raise_interrupt(
            U1,
            run_id="r1",
            thread_id="t1",
            type="permission",
            prompt={},
            timeout_s=60.0,
        )
    assert await run_status(runs) == "running"
    assert service.pending_waiters == 0
    assert await interrupts.list(U1, status="pending") == []
    rows = await interrupts.list(U1)
    assert [r.status for r in rows] == ["cancelled"]


async def test_rollback_survives_a_broken_repo(db: SqliteDatabase) -> None:
    """The worst combination: the raise cannot be announced *and* the row
    cannot be retired. The announcement error still surfaces — it is the
    caller's truth — and the failed rollback only logs. The row stays pending
    against a run that moved on, which is exactly the residue the boot sweeper
    exists to age out; the mechanism's job here is not to lose the original
    error behind its own cleanup error."""

    class Unsettleable(InterruptRepo):
        async def settle(  # type: ignore[override]
            self,
            principal: Principal,
            interrupt_id: str,
            *,
            status: str,
            response: Mapping[str, Any] | None = None,
        ) -> tuple[InterruptRecord, bool]:
            raise RuntimeError("db died mid-rollback")

    bus = Bus(fail_on=EventType.INTERRUPT_RAISED)
    service = InterruptService(Unsettleable(db), RunRepo(db), events=bus)
    with pytest.raises(RuntimeError, match="bus exploded"):
        await service.raise_interrupt(
            U1,
            run_id="r1",
            thread_id="t1",
            type="permission",
            prompt={},
            timeout_s=60.0,
        )
    assert service.pending_waiters == 0
    assert await run_status(RunRepo(db)) == "running"  # status undo used the real repo


async def test_raise_refuses_a_dead_run_without_moving_anything(
    db: SqliteDatabase,
) -> None:
    runs = RunRepo(db)
    await runs.set_status(U1, "r1", "completed")
    service, interrupts, _ = make_service(db, events=Bus())
    with pytest.raises(ConflictError):
        await service.raise_interrupt(
            U1,
            run_id="r1",
            thread_id="t1",
            type="permission",
            prompt={},
            timeout_s=60.0,
        )
    assert await run_status(runs) == "completed"
    assert service.pending_waiters == 0
    assert await interrupts.list(U1) == []  # refused before writing any row


async def test_status_race_before_the_wait_settles_the_row(db: SqliteDatabase) -> None:
    """If the run reaches terminal between the row write and the status move,
    the raise unwinds its own row and propagates — it never parks a pending
    ask on a terminal run."""

    class Stamped(RunRepo):
        """The real repo's absorbing rule, met one beat earlier than the
        service expects: the terminal write won before our status move."""

        async def set_status(self, principal, run_id, status, *, error_code=None):  # type: ignore[no-untyped-def]
            if status == "awaiting_input":
                await super().set_status(principal, run_id, "failed", error_code="x")
                raise ConflictError("run is already terminal (failed)")
            return await super().set_status(
                principal, run_id, status, error_code=error_code
            )

    interrupts = InterruptRepo(db)
    runs = Stamped(db)
    service = InterruptService(interrupts, runs, events=Bus())
    with pytest.raises(ConflictError):
        await service.raise_interrupt(
            U1,
            run_id="r1",
            thread_id="t1",
            type="permission",
            prompt={},
            timeout_s=60.0,
        )
    assert [r.status for r in await interrupts.list(U1)] == ["cancelled"]


# ---------------------------------------------------------------------------
# CAS races, deterministically: the waiter who loses adopts
# ---------------------------------------------------------------------------


async def test_expired_waiter_adopts_a_resolve_that_won_the_race(
    db: SqliteDatabase,
) -> None:
    """The timeout fired, but a resolve landed first — the loser must adopt
    the answer of record, not overwrite it with ``expired``, and must not
    announce a second ending."""
    bus = Bus()
    interrupts = InterruptRepo(db)
    runs = RunRepo(db)

    adopted = InterruptRecord(
        id="",  # replaced below
        run_id="r1",
        tool_call_id=None,
        type="permission",
        prompt={},
        status="resolved",
        response={"approved": True},
        created_at=TS,
        timeout_at=TS,
        resolved_at=TS,
        resolver_user_id="u1",
    )

    class Loser(InterruptRepo):
        async def settle(  # type: ignore[override]
            self,
            principal: Principal,
            interrupt_id: str,
            *,
            status: str,
            response: Mapping[str, Any] | None = None,
        ) -> tuple[InterruptRecord, bool]:
            if status == "expired":
                return (
                    InterruptRecord(**{**adopted.__dict__, "id": interrupt_id}),
                    False,
                )
            return await super().settle(
                principal, interrupt_id, status=status, response=response
            )

    service = InterruptService(Loser(db), runs, events=bus)
    task = asyncio.create_task(
        service.raise_interrupt(
            U1,
            run_id="r1",
            thread_id="t1",
            type="permission",
            prompt={},
            timeout_s=0.03,
        )
    )
    result = await task
    assert result.status == "resolved" and result.response == {"approved": True}
    # The loser publishes nothing: no INTERRUPT_RESOLVED with status expired.
    assert bus.types() == [EventType.INTERRUPT_RAISED]
    assert await run_status(runs) == "running"
    # The real table saw no expired write — the fake's verdict was adopted,
    # not mirrored (the CAS protocol's loser side, isolated).
    assert [r.status for r in await interrupts.list(U1)] == ["pending"]


# ---------------------------------------------------------------------------
# the contract model
# ---------------------------------------------------------------------------


async def test_interrupt_model_is_the_rows_read_shape(db: SqliteDatabase) -> None:
    interrupts = InterruptRepo(db)
    with use_clock(FakeClock(start=datetime(2026, 1, 1, tzinfo=UTC))):
        rec = await interrupts.create(
            U1, "r1", type="elicitation", prompt={"x": 1}, timeout_s=90
        )
    model = Interrupt.from_record(rec)
    assert model.id == rec.id
    assert model.type == "elicitation"
    assert model.created_at == datetime(2026, 1, 1, tzinfo=UTC)
    assert model.timeout_at == datetime(2026, 1, 1, 0, 1, 30, tzinfo=UTC)
    assert model.status == "pending" and model.response is None
    with pytest.raises(ValidationError):
        Interrupt.model_validate({**model.model_dump(), "surprise": 1})


# ---------------------------------------------------------------------------
# await_open (T8.2): re-arming a wait whose announcer died with a process
# ---------------------------------------------------------------------------


async def test_await_open_parks_on_the_existing_row_without_announcing(
    db: SqliteDatabase,
) -> None:
    """A wait that already exists gets a waiter attached, not a second row and not a
    second ``interrupt.raised`` — the announcement is a fact about *when the question was
    asked*, and a reconnecting client reads it from the log or from ``GET /interrupts``.

    The whole thing runs under one fake clock: ``await_open`` reads the row's
    ``timeout_at`` to size its countdown, so a deadline computed against a frozen clock and
    measured against a live one is already expired before it is parked — the bug this test
    would otherwise hide behind.
    """
    interrupts = InterruptRepo(db)
    runs = RunRepo(db)
    bus = Bus()
    service = InterruptService(interrupts, runs, events=bus)
    clock = FakeClock(start=datetime(2026, 1, 1, tzinfo=UTC))
    with use_clock(clock):
        created = await interrupts.create(
            U1, "r1", type="permission", prompt={"tool": "bash"}, timeout_s=60
        )
        task = asyncio.create_task(
            service.await_open(U1, created.id, run_id="r1", thread_id="t1")
        )
        # Polled, not yielded once: re-arming does a row read *then* a status write, and
        # both cross the writer thread, so a single ``sleep(0)`` arrives at the assertion
        # before the commit does.
        for _ in range(200):
            await asyncio.sleep(0)
            if await run_status(runs) == "awaiting_input":
                break
        assert await run_status(runs) == "awaiting_input", (
            "the re-armed wait parks the run"
        )
        assert len(await interrupts.list(U1)) == 1, "one question, one row"
        assert bus.types() == [], "a re-armed wait announces nothing new"

        answered = await service.resolve(
            U1, created.id, response={"decision": "allow", "scope": "once"}
        )
        assert answered.status == "resolved"
        woke = await asyncio.wait_for(task, timeout=5)
    assert woke.status == "resolved" and woke.response == answered.response
    assert await run_status(runs) == "running", "the waiter restores its own status"


async def test_await_open_expires_a_deadline_that_passed_unwatched(
    db: SqliteDatabase,
) -> None:
    """The re-arm path settles an overdue row instead of parking on it: a resumed run is
    not a row the boot sweep owns, so the deadline has to be honoured by whoever waits
    next."""
    interrupts = InterruptRepo(db)
    runs = RunRepo(db)
    bus = Bus()
    service = InterruptService(interrupts, runs, events=bus)
    with use_clock(FakeClock(start=datetime(2026, 1, 1, tzinfo=UTC))):
        created = await interrupts.create(
            U1, "r1", type="permission", prompt={}, timeout_s=1
        )
    with use_clock(FakeClock(start=datetime(2026, 1, 1, 0, 10, tzinfo=UTC))):
        result = await asyncio.wait_for(
            service.await_open(U1, created.id, run_id="r1", thread_id="t1"), timeout=5
        )
    assert result.status == "expired", result
    assert bus.payloads(EventType.INTERRUPT_RESOLVED)[-1]["status"] == "expired"
    assert await run_status(runs) == "running", (
        "nothing was parked, so nothing to restore"
    )


async def test_await_open_returns_a_row_that_is_already_answered(
    db: SqliteDatabase,
) -> None:
    """The adoption read: an answer that landed while no process held the question comes
    back as-is, publishes nothing, and leaves the run row alone (nobody parked it)."""
    interrupts = InterruptRepo(db)
    runs = RunRepo(db)
    bus = Bus()
    service = InterruptService(interrupts, runs, events=bus)
    with use_clock(FakeClock(start=datetime(2026, 1, 1, tzinfo=UTC))):
        created = await interrupts.create(
            U1, "r1", type="permission", prompt={}, timeout_s=60
        )
        await interrupts.settle(
            U1, created.id, status="resolved", response={"decision": "allow"}
        )
        again = await service.await_open(U1, created.id, run_id="r1", thread_id="t1")
    assert again.status == "resolved" and again.response == {"decision": "allow"}
    assert bus.types() == [], "an adopted answer publishes nothing new"
    assert await run_status(runs) == "running"


async def test_await_open_refuses_a_row_it_cannot_name(db: SqliteDatabase) -> None:
    """Ownership on the re-arm path too: a foreign wait is absent, so this raises rather
    than attaching a waiter to someone else's approval."""
    interrupts = InterruptRepo(db)
    service = InterruptService(interrupts, RunRepo(db))
    with pytest.raises(NotFoundError):
        await service.await_open(U2, "does-not-exist", run_id="r1", thread_id="t1")
    created = await interrupts.create(
        U1, "r1", type="permission", prompt={}, timeout_s=60
    )
    with pytest.raises(NotFoundError):
        await service.await_open(U2, created.id, run_id="r1", thread_id="t1")


def test_an_unparseable_deadline_reads_as_overdue() -> None:
    """A row this module cannot read must not become a wait that never ends: the countdown
    is negative, so the caller settles it instead of parking on it."""
    from app.hitl.interrupts import _seconds_until

    assert _seconds_until("not-a-timestamp") <= 0
