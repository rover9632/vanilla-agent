"""Integration + unit tests for the T2.4 repos.

The plan's verification column for T2.4:

* integration: create thread -> write messages -> run a run -> read back
  in the same order;
* 越权读返回空: every foreign lookup yields None/[] (and foreign writes
  raise NotFoundError, indistinguishable from missing).
"""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from app.core.clock import FakeClock, use_clock
from app.core.errors import ConflictError, NotFoundError
from app.core.principal import Principal
from app.db import compactions as comp_mod
from app.db import messages as msg_mod
from app.db import runs as run_mod
from app.db import threads as th_mod
from app.db import tool_calls as tc_mod
from app.db import usage as usage_mod
from app.db.event_log import EventInput, EventLogRepo
from app.db.migrate import migrate_database
from app.db.sqlite import SqliteDatabase

U1 = Principal("u1")
U2 = Principal("u2")
TS = "2026-01-01T00:00:00+00:00"


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[SqliteDatabase]:
    path = tmp_path / "vanilla.db"
    migrate_database(path)

    def seed(conn: sqlite3.Connection) -> int:
        for uid in ("u1", "u2"):
            conn.execute(
                "INSERT INTO users(id, email, pw_hash, pw_alg,"
                " max_concurrent_runs, daily_token_budget, created_at)"
                " VALUES (?,?,'h','s',1,1000,?)",
                (uid, f"{uid}@example.test", TS),
            )
        conn.execute(
            "INSERT INTO workspace(id, user_id, root_path, created_at)"
            " VALUES ('w1','u1','workspaces/u1',?)",
            (TS,),
        )
        return 3

    assert await db_write(path, seed) == 3
    d = SqliteDatabase.open(path)
    try:
        yield d
    finally:
        await d.close()


async def db_write(path: Path, fn: object) -> int:
    # Same factory the app uses (WAL/foreign_keys on) so the seed runs
    # under the real pragma regime.
    from app.db.sqlite import open_connection

    conn = open_connection(path)
    try:
        return fn(conn)  # type: ignore[operator]
    finally:
        conn.close()


@pytest.fixture
async def repos(db: SqliteDatabase) -> Repos:
    return Repos(db)


class Repos:
    """Bundle, mirroring how the app lifespan (T5.2) will wire them."""

    def __init__(self, db: SqliteDatabase) -> None:
        self.threads = th_mod.ThreadRepo(db)
        self.messages = msg_mod.MessageRepo(db)
        self.runs = run_mod.RunRepo(db)
        self.tool_calls = tc_mod.ToolCallRepo(db)
        self.usage = usage_mod.UsageRepo(db)
        self.compactions = comp_mod.CompactionRepo(db)
        self.events = EventLogRepo(db)


# --- the plan §9 integration gate --------------------------------------------------


async def test_thread_messages_run_roundtrip_keeps_order(repos: Repos) -> None:
    thread = await repos.threads.create(
        U1,
        model="gpt-x",
        permission_mode="default",
        title="demo",
        workspace_id="w1",
    )
    assert thread.status == "open" and thread.workspace_id == "w1"

    user_msg, created = await repos.messages.append(
        U1,
        thread.id,
        role="user",
        parts=[msg_mod.PartInput("text", {"text": "第一条 🚀"})],
        client_msg_id="c-1",
    )
    assert created is True and user_msg.seq == 1

    run = await repos.runs.create(
        U1,
        thread.id,
        model="gpt-x",
        max_turns=5,
        config_version=7,
        params={"reason": "unit"},
    )
    assert run.status == "pending" and run.params == {"reason": "unit"}
    run = await repos.runs.set_status(U1, run.id, "running")
    assert run.status == "running" and run.finished_at is None

    # §7 idempotency: the retried submission must return the SAME row (the
    # caller then hands back the same run_id) — not a second message.
    again, created_again = await repos.messages.append(
        U1,
        thread.id,
        role="user",
        parts=[msg_mod.PartInput("text", {"text": "第一条 🚀"})],
        client_msg_id="c-1",
    )
    assert created_again is False and again.id == user_msg.id

    await repos.tool_calls.start(
        U1,
        run.id,
        call_id="call_1",
        tool_name="read_file",
        namespace="builtin",
        kind="read",
        args={"path": "a.md"},
    )
    assert (
        await repos.tool_calls.finish(
            U1,
            run.id,
            "call_1",
            status="completed",
            duration_ms=12,
            permission_effect="allow",
            rule_source="permissions.yaml:12",
            grant_scope="none",
        )
        is True
    )
    await repos.usage.record(
        U1,
        run_id=run.id,
        thread_id=thread.id,
        model="gpt-x",
        in_tok=100,
        out_tok=30,
        cache_read_tok=5,
        cost_usd=0.01,
        tool_calls=1,
    )
    await repos.runs.add_usage(
        U1, run.id, in_tok=100, out_tok=30, cache_read_tok=5, cost_usd=0.01
    )
    run = await repos.runs.set_status(U1, run.id, "completed")
    assert run.finished_at is not None and run.in_tok == 100

    asst_msg, _ = await repos.messages.append(
        U1,
        thread.id,
        role="assistant",
        run_id=run.id,
        parts=[
            msg_mod.PartInput("thinking", {"text": "think"}),
            msg_mod.PartInput("tool_call", {"call_id": "call_1"}),
            msg_mod.PartInput("tool_result", {"ok": True}),
            msg_mod.PartInput("text", {"text": "done"}),
        ],
    )
    assert asst_msg.seq == 2 and asst_msg.role == "assistant"

    # 读回顺序一致: messages by seq, parts by id, tool calls by id.
    history = await repos.messages.list(U1, thread.id)
    assert [m.seq for m in history] == [1, 2]
    assert [m.id for m in history] == [user_msg.id, asst_msg.id]
    assert [p.type for p in history[1].parts] == [
        "thinking",
        "tool_call",
        "tool_result",
        "text",
    ]
    assert history[0].parts[0].payload == {"text": "第一条 🚀"}  # 非 ASCII 原样往返
    calls = await repos.tool_calls.list_by_run(U1, run.id)
    assert [c.call_id for c in calls] == ["call_1"]
    assert (
        calls[0].status == "completed" and calls[0].rule_source == "permissions.yaml:12"
    )
    assert calls[0].args == {"path": "a.md"}

    fetched = await repos.runs.get(U1, run.id)
    assert fetched is not None and fetched.status == "completed"
    assert fetched.turn_count == 0
    bumped = await repos.runs.bump_turn(U1, run.id)
    assert bumped.turn_count == 1

    # The thread's activity pointer moved to the run that just ran.
    reloaded = await repos.threads.get(U1, thread.id)
    assert reloaded is not None and reloaded.last_run_id == run.id

    totals = await repos.usage.totals(U1)
    assert totals.entries == 1 and totals.in_tok == 100 and totals.total_tokens == 135


async def test_events_and_messages_share_thread_ordering(repos: Repos) -> None:
    """Event-log cursor order and message seq order are independent but
    both monotonic over the same interleaved writes (T2.3 contract)."""
    thread = await repos.threads.create(U1, model="m", permission_mode="default")
    run = await repos.runs.create(
        U1, thread.id, model="m", max_turns=2, config_version=1
    )
    seqs = []
    for i in range(5):
        await repos.messages.append(U1, thread.id, role="assistant", run_id=run.id)
        seqs.append(
            await repos.events.append(
                U1,
                EventInput(
                    run_id=run.id,
                    thread_id=thread.id,
                    event_type="text.delta",
                    payload={"text": f"tok{i}"},
                ),
            )
        )
    assert [s.seq for s in seqs] == [1, 2, 3, 4, 5]
    history = await repos.messages.list(U1, thread.id)
    assert [m.seq for m in history] == [1, 2, 3, 4, 5]
    events = await repos.events.replay(U1, thread.id)
    assert [e.payload["text"] for e in events] == [f"tok{i}" for i in range(5)]


# --- 越权读返回空 / 越权写=not found ------------------------------------------------


async def test_foreign_reads_are_empty(repos: Repos) -> None:
    thread = await repos.threads.create(U1, model="m", permission_mode="default")
    await repos.messages.append(
        U1, thread.id, role="user", parts=[msg_mod.PartInput("text", {"t": 1})]
    )
    run = await repos.runs.create(
        U1, thread.id, model="m", max_turns=1, config_version=1
    )
    await repos.tool_calls.start(
        U1, run.id, call_id="c", tool_name="x", namespace="builtin"
    )
    await repos.usage.record(U1, run_id=run.id, model="m", in_tok=10)
    await repos.compactions.record(
        U1, thread.id, from_seq=1, to_seq=1, tokens_before=9, tokens_after=1
    )
    await repos.events.append(
        U1,
        EventInput(run_id=run.id, thread_id=thread.id, event_type="usage", payload={}),
    )

    # Every read surface: foreign principal sees nothing.
    assert await repos.threads.get(U2, thread.id) is None
    assert await repos.threads.list(U2) == []
    assert await repos.messages.list(U2, thread.id) == []
    assert (
        await repos.messages.get(
            U2, thread.id, (await repos.messages.list(U1, thread.id))[0].id
        )
        is None
    )
    assert await repos.runs.get(U2, run.id) is None
    assert await repos.runs.list_by_thread(U2, thread.id) == []
    assert await repos.tool_calls.list_by_run(U2, run.id) == []
    assert (await repos.usage.totals(U2)).entries == 0
    assert await repos.usage.totals_by_model(U2) == {}
    assert await repos.compactions.latest(U2, thread.id) is None
    assert await repos.events.replay(U2, thread.id, visibility="ui") == []
    # U1 still sees everything (nothing was hidden from the owner).
    assert (await repos.usage.totals(U1)).in_tok == 10
    assert len(await repos.messages.list(U1, thread.id)) == 1


async def test_foreign_writes_are_not_found(repos: Repos) -> None:
    thread = await repos.threads.create(U1, model="m", permission_mode="default")
    run = await repos.runs.create(
        U1, thread.id, model="m", max_turns=1, config_version=1
    )
    with pytest.raises(NotFoundError):
        await repos.messages.append(U2, thread.id, role="user")
    with pytest.raises(NotFoundError):
        await repos.runs.create(U2, thread.id, model="m", max_turns=1, config_version=1)
    with pytest.raises(NotFoundError):
        await repos.runs.set_status(U2, run.id, "completed")
    with pytest.raises(NotFoundError):
        await repos.runs.request_cancel(U2, run.id)
    with pytest.raises(NotFoundError):
        await repos.runs.add_usage(U2, run.id, in_tok=1)
    with pytest.raises(NotFoundError):
        await repos.tool_calls.start(
            U2, run.id, call_id="x", tool_name="t", namespace="builtin"
        )
    with pytest.raises(NotFoundError):
        await repos.usage.record(U2, run_id=run.id, model="m")
    with pytest.raises(NotFoundError):
        await repos.compactions.record(
            U2, thread.id, from_seq=1, to_seq=1, tokens_before=1, tokens_after=1
        )
    with pytest.raises(NotFoundError):
        await repos.threads.update(U2, thread.id, title="mine now")
    with pytest.raises(NotFoundError):
        await repos.threads.archive(U2, thread.id)
    with pytest.raises(NotFoundError):
        await repos.events.append(
            U2,
            EventInput(
                run_id=run.id, thread_id=thread.id, event_type="error", payload={}
            ),
        )
    # And no side effects leaked into U1's data.
    assert (await repos.threads.get(U1, thread.id)).last_run_id == run.id  # type: ignore[union-attr]
    assert (await repos.runs.get(U1, run.id)).status == "pending"  # type: ignore[union-attr]


async def test_missing_ids_are_also_not_found(repos: Repos) -> None:
    """Foreign and nonexistent are the same answer — no existence oracle."""
    thread = await repos.threads.create(U1, model="m", permission_mode="default")
    for coro in (
        repos.threads.update(U1, "does-not-exist", title="x"),
        repos.messages.append(U1, "does-not-exist", role="user"),
        repos.runs.create(
            U1, "does-not-exist", model="m", max_turns=1, config_version=1
        ),
        repos.tool_calls.start(
            U1, "ghost", call_id="c", tool_name="t", namespace="builtin"
        ),
        repos.compactions.record(
            U1, "ghost", from_seq=1, to_seq=1, tokens_before=1, tokens_after=1
        ),
        repos.usage.record(U1, run_id="ghost", model="m"),
    ):
        with pytest.raises(NotFoundError):
            await coro
    assert thread.user_id == "u1"


# --- thread repo --------------------------------------------------------------------


async def test_thread_list_and_archive(repos: Repos) -> None:
    t1 = await repos.threads.create(U1, model="m", permission_mode="default")
    t2 = await repos.threads.create(U1, model="m", permission_mode="default", title="b")
    opened = await repos.threads.list(U1)
    assert {t.id for t in opened} == {t1.id, t2.id}
    archived = await repos.threads.archive(U1, t1.id)
    assert archived.status == "archived" and archived.archived_at is not None
    assert [t.id for t in await repos.threads.list(U1)] == [t2.id]
    assert {t.id for t in await repos.threads.list(U1, include_archived=True)} == {
        t1.id,
        t2.id,
    }
    # Idempotent archive + no-op list limits.
    assert (await repos.threads.archive(U1, t1.id)).archived_at == archived.archived_at
    with pytest.raises(ValueError, match="limit"):
        await repos.threads.list(U1, limit=0)


async def test_archived_thread_rejects_writes(repos: Repos) -> None:
    thread = await repos.threads.create(U1, model="m", permission_mode="default")
    await repos.threads.archive(U1, thread.id)
    with pytest.raises(ConflictError):
        await repos.messages.append(U1, thread.id, role="user")
    with pytest.raises(ConflictError):
        await repos.runs.create(U1, thread.id, model="m", max_turns=1, config_version=1)


async def test_thread_create_validates_inputs(repos: Repos) -> None:
    with pytest.raises(ValueError, match="non-empty"):
        await repos.threads.create(U1, model="  ", permission_mode="default")
    with pytest.raises(NotFoundError):
        await repos.threads.create(
            U1, model="m", permission_mode="default", workspace_id="nope"
        )
    with pytest.raises(NotFoundError):  # w1 belongs to u1, not u2
        await repos.threads.create(
            U2, model="m", permission_mode="default", workspace_id="w1"
        )


# --- message repo -------------------------------------------------------------------


async def test_message_seq_is_gapless_under_concurrency(repos: Repos) -> None:
    import asyncio

    thread = await repos.threads.create(U1, model="m", permission_mode="default")
    results = await asyncio.gather(
        *(
            repos.messages.append(
                U1, thread.id, role="user", parts=[msg_mod.PartInput("text", {"i": i})]
            )
            for i in range(15)
        )
    )
    seqs = sorted(m.seq for m, created in results if created)
    assert seqs == list(range(1, 16))  # 无缺无重
    listed = await repos.messages.list(U1, thread.id)
    assert [m.seq for m in listed] == list(range(1, 16))
    # Forward paging by seq.
    page = await repos.messages.list(U1, thread.id, after_seq=10, limit=100)
    assert [m.seq for m in page] == list(range(11, 16))


async def test_message_validation(repos: Repos) -> None:
    thread = await repos.threads.create(U1, model="m", permission_mode="default")
    with pytest.raises(ValueError, match="role"):
        await repos.messages.append(U1, thread.id, role="wizard")
    with pytest.raises(ValueError, match="part type"):
        await repos.messages.append(
            U1, thread.id, role="user", parts=[msg_mod.PartInput("audio", {})]
        )
    with pytest.raises(NotFoundError):  # run belongs to another thread
        other = await repos.threads.create(U1, model="m", permission_mode="default")
        run = await repos.runs.create(
            U1, other.id, model="m", max_turns=1, config_version=1
        )
        await repos.messages.append(U1, thread.id, role="assistant", run_id=run.id)


async def test_add_part_appends_in_order(repos: Repos) -> None:
    thread = await repos.threads.create(U1, model="m", permission_mode="default")
    msg, _ = await repos.messages.append(
        U1, thread.id, role="assistant", parts=[msg_mod.PartInput("text", {"t": "a"})]
    )
    await repos.messages.add_part(
        U1, thread.id, msg.id, msg_mod.PartInput("text", {"t": "b"})
    )
    fetched = await repos.messages.get(U1, thread.id, msg.id)
    assert fetched is not None
    assert [p.payload["t"] for p in fetched.parts] == ["a", "b"]
    assert fetched.parts[1].id > fetched.parts[0].id


async def test_thread_list_pages_by_keyset_without_gaps(repos: Repos) -> None:
    """§7's cursor-paged thread list, at the repository: the cursor is the last row's
    ``(updated_at, id)``, and the id tie-break is what keeps two threads touched in the
    same instant from straddling a page boundary in an unreproducible order."""
    # A frozen clock is the point: five threads created in the same instant share
    # `updated_at`, which is exactly the case the `id` tie-break exists for. Without the
    # freeze, wall-clock milliseconds hide the bug instead of testing it.
    with use_clock(FakeClock()):
        created = [
            await repos.threads.create(
                U1, model="m", permission_mode="default", title=f"t{i}"
            )
            for i in range(5)
        ]
    seen: list[str] = []
    before: tuple[str, str] | None = None
    for _ in range(10):  # bounded: a cursor that walks in a circle is the bug
        page = await repos.threads.list(
            U1,
            limit=2,
            before_updated_at=before[0] if before else None,
            before_id=before[1] if before else None,
        )
        if not page:
            break
        seen.extend(row.id for row in page)
        before = (page[-1].updated_at, page[-1].id)
        if len(page) < 2:
            break
    assert sorted(seen) == sorted(row.id for row in created)
    assert len(set(seen)) == len(seen)

    with pytest.raises(ValueError, match="both updated_at and id"):
        await repos.threads.list(U1, before_updated_at=created[0].updated_at)


async def test_run_active_for_answers_the_per_thread_question(repos: Repos) -> None:
    """T5.2a's concurrency guard reads through this, so the predicate is the contract:
    every member of ``RUN_ACTIVE`` counts (``pending`` too — a row whose task has not
    reached its first write is still a taken slot), terminal does not, another owner's
    thread is empty rather than an error (§8.2)."""
    thread = await repos.threads.create(U1, model="m", permission_mode="default")
    assert await repos.runs.active_for(U1, thread.id) is None

    pending = await repos.runs.create(
        U1, thread.id, model="m", max_turns=2, config_version=1
    )
    seen = await repos.runs.active_for(U1, thread.id)
    assert seen is not None and seen.id == pending.id
    assert await repos.runs.active_for(U2, thread.id) is None

    done = await repos.runs.set_status(U1, pending.id, "completed")
    assert done.status == "completed"
    assert await repos.runs.active_for(U1, thread.id) is None

    for status in ("running", "awaiting_input"):
        row = await repos.runs.create(
            U1,
            thread.id,
            model="m",
            max_turns=2,
            config_version=1,
            status="pending",
        )
        await repos.runs.set_status(U1, row.id, status)
        found = await repos.runs.active_for(U1, thread.id)
        assert found is not None and found.id == row.id, status
        await repos.runs.set_status(U1, row.id, "cancelled")

    # Two active rows (only T8/M8 can make one today): the newest wins, deterministically,
    # because `started_at` ties resolve on the UUIDv7 id.
    older = await repos.runs.create(
        U1, thread.id, model="m", max_turns=2, config_version=1, status="running"
    )
    newer = await repos.runs.create(
        U1, thread.id, model="m", max_turns=2, config_version=1, status="pending"
    )
    assert newer.id > older.id
    newest = await repos.runs.active_for(U1, thread.id)
    assert newest is not None and newest.id == newer.id


async def test_message_find_by_client_msg_id_is_thread_and_owner_scoped(
    repos: Repos,
) -> None:
    """The idempotency lookup (T5.2a step 2). Per-thread uniqueness is the index's
    shape, so the same client id on two threads is two submissions — and the row comes
    back without parts, because the replay answer needs only ``run_id``."""
    thread = await repos.threads.create(U1, model="m", permission_mode="default")
    other = await repos.threads.create(U1, model="m", permission_mode="default")
    assert await repos.messages.find_by_client_msg_id(U1, thread.id, "c-1") is None

    run = await repos.runs.create(
        U1, thread.id, model="m", max_turns=2, config_version=1
    )
    stored, created = await repos.messages.append(
        U1,
        thread.id,
        role="user",
        parts=[msg_mod.PartInput("text", {"text": "hello"})],
        run_id=run.id,
        client_msg_id="c-1",
    )
    assert created is True
    found = await repos.messages.find_by_client_msg_id(U1, thread.id, "c-1")
    assert found is not None and found.id == stored.id
    assert (found.run_id, found.role) == (run.id, "user")
    assert found.parts == (), "the replay path must not pay a part scan"

    # same client id, different thread: no collision, and no cross-talk in the lookup
    second, created_again = await repos.messages.append(
        U1, other.id, role="user", client_msg_id="c-1"
    )
    assert created_again is True and second.id != stored.id
    on_other = await repos.messages.find_by_client_msg_id(U1, other.id, "c-1")
    assert on_other is not None and on_other.id == second.id
    assert await repos.messages.find_by_client_msg_id(U2, thread.id, "c-1") is None
    with pytest.raises(ValueError, match="non-empty"):
        await repos.messages.find_by_client_msg_id(U1, thread.id, "  ")


# --- run repo -------------------------------------------------------------------------


async def test_run_lifecycle_and_cancel(repos: Repos) -> None:
    thread = await repos.threads.create(U1, model="m", permission_mode="default")
    run = await repos.runs.create(
        U1, thread.id, model="m", max_turns=2, config_version=3, status="running"
    )
    assert await repos.runs.request_cancel(U1, run.id) is True
    assert await repos.runs.request_cancel(U1, run.id) is False  # idempotent
    done = await repos.runs.set_status(U1, run.id, "cancelled")
    assert done.status == "cancelled" and done.finished_at is not None
    assert await repos.runs.request_cancel(U1, run.id) is False  # terminal
    assert (
        await repos.runs.set_status(U1, run.id, "cancelled")
    ).finished_at == done.finished_at


async def test_run_terminal_state_is_absorbing(repos: Repos) -> None:
    """T4.4's guard, in both directions of the mistake it prevents: a crash
    handler stamping ``failed`` over a run that already reported ``completed``,
    and a bug resurrecting a terminal row to ``running``. Re-entering the *same*
    terminal state stays a no-op, because a retried write is not an error."""
    thread = await repos.threads.create(U1, model="m", permission_mode="default")
    run = await repos.runs.create(
        U1, thread.id, model="m", max_turns=2, config_version=1, status="running"
    )
    done = await repos.runs.set_status(U1, run.id, "completed")
    assert (await repos.runs.set_status(U1, run.id, "completed")).finished_at == (
        done.finished_at
    )
    with pytest.raises(ConflictError, match="already terminal"):
        await repos.runs.set_status(U1, run.id, "failed", error_code="boom")
    with pytest.raises(ConflictError, match="already terminal"):
        await repos.runs.set_status(U1, run.id, "running")
    still = await repos.runs.get(U1, run.id)
    assert still is not None
    assert (still.status, still.error_code) == ("completed", None)


async def test_run_params_snapshot_is_overwritable(repos: Repos) -> None:
    """``params_json`` is an audit snapshot, not a ledger: the endpoint records
    the request it built and the loop overwrites it with the terminal picture
    (notes, sizes, outcome). The ordered truth stays in ``event_log``."""
    thread = await repos.threads.create(U1, model="m", permission_mode="default")
    run = await repos.runs.create(
        U1,
        thread.id,
        model="m",
        max_turns=2,
        config_version=1,
        params={"model": "m", "turns": 0},
    )
    assert run.params["turns"] == 0
    after = await repos.runs.set_params(
        U1, run.id, {"model": "m", "turns": 2, "notes": ["tools_unwired"]}
    )
    assert after.params == {"model": "m", "turns": 2, "notes": ["tools_unwired"]}
    with pytest.raises(NotFoundError):
        await repos.runs.set_params(U2, run.id, {})


async def test_run_validation(repos: Repos) -> None:
    thread = await repos.threads.create(U1, model="m", permission_mode="default")
    with pytest.raises(ValueError, match="status"):
        await repos.runs.create(
            U1, thread.id, model="m", max_turns=1, config_version=1, status="zombie"
        )
    with pytest.raises(ValueError, match="max_turns"):
        await repos.runs.create(U1, thread.id, model="m", max_turns=0, config_version=1)
    with pytest.raises(ValueError, match="non-negative"):
        run = await repos.runs.create(
            U1, thread.id, model="m", max_turns=1, config_version=1
        )
        await repos.runs.add_usage(U1, run.id, in_tok=-5)
    with pytest.raises(NotFoundError):
        await repos.runs.create(
            U1,
            thread.id,
            model="m",
            max_turns=1,
            config_version=1,
            parent_run_id="ghost",
        )

    thread2 = await repos.threads.create(U1, model="m", permission_mode="default")
    run2 = await repos.runs.create(
        U1, thread2.id, model="m", max_turns=1, config_version=1
    )
    with pytest.raises(ValueError, match="status"):
        await repos.runs.set_status(U1, run2.id, "zombie")
    # turn accounting refuses a run the principal cannot see (same answer as
    # missing: §8.2 does not leak existence).
    with pytest.raises(NotFoundError):
        await repos.runs.bump_turn(U2, run2.id)
    with pytest.raises(NotFoundError):
        await repos.runs.add_usage(U2, run2.id, in_tok=1)


async def test_run_list_newest_first(repos: Repos) -> None:
    thread = await repos.threads.create(U1, model="m", permission_mode="default")
    first = await repos.runs.create(
        U1, thread.id, model="m", max_turns=1, config_version=1
    )
    second = await repos.runs.create(
        U1, thread.id, model="m", max_turns=1, config_version=1
    )
    listed = await repos.runs.list_by_thread(U1, thread.id)
    assert listed[0].id == second.id  # started_at DESC
    assert len(listed) == 2
    assert first.id in [r.id for r in listed]
    with pytest.raises(ValueError, match="limit"):
        await repos.runs.list_by_thread(U1, thread.id, limit=0)


# --- tool_call / usage / compaction -----------------------------------------------------


async def test_tool_call_duplicate_call_id_surfaces_integrity(repos: Repos) -> None:
    thread = await repos.threads.create(U1, model="m", permission_mode="default")
    run = await repos.runs.create(
        U1, thread.id, model="m", max_turns=1, config_version=1
    )
    await repos.tool_calls.start(
        U1, run.id, call_id="dup", tool_name="t", namespace="builtin"
    )
    with pytest.raises(sqlite3.IntegrityError):
        await repos.tool_calls.start(
            U1, run.id, call_id="dup", tool_name="t", namespace="builtin"
        )
    assert (
        await repos.tool_calls.finish(U1, run.id, "nope", status="completed") is False
    )
    with pytest.raises(ValueError, match="terminal status"):
        await repos.tool_calls.finish(U1, run.id, "dup", status="pending")


async def test_tool_call_denied_keeps_rule_evidence(repos: Repos) -> None:
    thread = await repos.threads.create(U1, model="m", permission_mode="default")
    run = await repos.runs.create(
        U1, thread.id, model="m", max_turns=1, config_version=1
    )
    await repos.tool_calls.start(
        U1, run.id, call_id="d1", tool_name="bash", namespace="builtin", kind="exec"
    )
    assert await repos.tool_calls.finish(
        U1,
        run.id,
        "d1",
        status="denied",
        permission_effect="deny",
        rule_source="permissions.yaml:3",
        grant_scope="none",
        error_message="denied by rule",
    )
    (rec,) = await repos.tool_calls.list_by_run(U1, run.id)
    assert rec.status == "denied" and rec.permission_effect == "deny"
    assert rec.error_message == "denied by rule"


async def test_tool_call_lifecycle_is_compare_and_set_at_each_step(
    repos: Repos,
) -> None:
    """T6.2's three-step lifecycle, and why each step is a compare-and-set rather
    than a blind write.

    A call that never ran has no ``started_at`` (the column is written by
    ``mark_running``, not by ``start``) — that is what lets a trace tell "waiting
    on a human" from "executing", and why ``ToolCallRecord.started_at`` is
    optional: rendering NULL as the string ``"None"`` would put a fake timestamp in
    front of the user. ``mark_running`` and ``finish`` each lose to whoever wrote
    first, so a cancel racing a completion cannot rewrite history.
    """
    thread = await repos.threads.create(U1, model="m", permission_mode="default")
    run = await repos.runs.create(
        U1, thread.id, model="m", max_turns=1, config_version=1
    )
    await repos.tool_calls.start(
        U1, run.id, call_id="c1", tool_name="bash", namespace="builtin", kind="exec"
    )
    (pending,) = await repos.tool_calls.list_by_run(U1, run.id)
    assert pending.status == "pending"
    assert pending.started_at is None, "a call that has not executed has no start time"

    assert await repos.tool_calls.mark_running(U1, run.id, "c1")
    (running,) = await repos.tool_calls.list_by_run(U1, run.id)
    assert running.status == "running" and running.started_at is not None
    # Second writer loses: the transition is idempotent-by-refusal, not by repeat.
    assert await repos.tool_calls.mark_running(U1, run.id, "c1") is False

    assert await repos.tool_calls.finish(U1, run.id, "c1", status="completed")
    (done,) = await repos.tool_calls.list_by_run(U1, run.id)
    assert done.status == "completed" and done.finished_at is not None
    # A terminal row is absorbing: a racing cancel (or a retry) changes nothing.
    assert await repos.tool_calls.finish(U1, run.id, "c1", status="cancelled") is False
    (still_done,) = await repos.tool_calls.list_by_run(U1, run.id)
    assert still_done.status == "completed"


async def test_tool_call_cancelled_is_a_terminal_fact(repos: Repos) -> None:
    """``cancelled`` is its own value, not ``failed`` with a note: T13.7's audit
    review has to answer "which step did the user stop" without parsing an
    error_message, and M7's deny is a third thing again."""
    thread = await repos.threads.create(U1, model="m", permission_mode="default")
    run = await repos.runs.create(
        U1, thread.id, model="m", max_turns=1, config_version=1
    )
    await repos.tool_calls.start(
        U1, run.id, call_id="c2", tool_name="read_file", namespace="builtin"
    )
    await repos.tool_calls.mark_running(U1, run.id, "c2")
    assert await repos.tool_calls.finish(
        U1, run.id, "c2", status="cancelled", error_message="cancelled while executing"
    )
    (rec,) = await repos.tool_calls.list_by_run(U1, run.id)
    assert rec.status == "cancelled"
    assert rec.started_at is not None and rec.finished_at is not None
    with pytest.raises(ValueError, match="invalid terminal status"):
        await repos.tool_calls.finish(U1, run.id, "c2", status="running")


async def test_usage_totals_window_and_models(repos: Repos) -> None:
    thread = await repos.threads.create(U1, model="m", permission_mode="default")
    run = await repos.runs.create(
        U1, thread.id, model="m", max_turns=1, config_version=1
    )
    await repos.usage.record(
        U1,
        run_id=run.id,
        thread_id=thread.id,
        model="m",
        in_tok=100,
        out_tok=50,
        tool_calls=2,
        cost_usd=0.5,
    )
    await repos.usage.record(U1, model="other", in_tok=7)
    totals = await repos.usage.totals(U1)
    assert totals.entries == 2 and totals.in_tok == 107 and totals.tool_calls == 2
    assert set(await repos.usage.totals_by_model(U1)) == {"m", "other"}
    # Future window excludes everything (created_at is stamped by the clock).
    assert (
        await repos.usage.totals(U1, since="2099-01-01T00:00:00+00:00")
    ).entries == 0
    assert (
        await repos.usage.totals(U1, since="2026-01-01T00:00:00+00:00")
    ).entries == 2


async def test_usage_totals_without_run_is_allowed(repos: Repos) -> None:
    # run_id/thread_id are nullable: pre-run accounting (e.g. a failed
    # provider call) still lands and counts against the budget.
    await repos.usage.record(U1, model="m", in_tok=3)
    assert (await repos.usage.totals(U1)).in_tok == 3


async def test_compaction_latest_wins(repos: Repos) -> None:
    thread = await repos.threads.create(U1, model="m", permission_mode="default")
    run = await repos.runs.create(
        U1, thread.id, model="m", max_turns=1, config_version=1
    )
    first = await repos.compactions.record(
        U1,
        thread.id,
        run_id=run.id,
        from_seq=1,
        to_seq=5,
        tokens_before=8000,
        tokens_after=900,
    )
    second = await repos.compactions.record(
        U1, thread.id, from_seq=6, to_seq=9, tokens_before=7000, tokens_after=500
    )
    assert first.run_id == run.id and second.run_id is None
    latest = await repos.compactions.latest(U1, thread.id)
    assert latest is not None and latest.id == second.id and latest.to_seq == 9
    assert await repos.compactions.latest(U1, "ghost-thread") is None


async def test_compaction_validation(repos: Repos) -> None:
    thread = await repos.threads.create(U1, model="m", permission_mode="default")
    with pytest.raises(ValueError, match="from_seq"):
        await repos.compactions.record(
            U1, thread.id, from_seq=0, to_seq=1, tokens_before=1, tokens_after=1
        )
    with pytest.raises(ValueError, match="to_seq"):
        await repos.compactions.record(
            U1, thread.id, from_seq=5, to_seq=4, tokens_before=1, tokens_after=1
        )
    with pytest.raises(ValueError, match="token counts"):
        await repos.compactions.record(
            U1, thread.id, from_seq=1, to_seq=2, tokens_before=-1, tokens_after=1
        )


async def test_entity_ids_accept_uuid_objects(repos: Repos) -> None:
    from uuid import UUID

    thread = await repos.threads.create(U1, model="m", permission_mode="default")
    tid = UUID(thread.id)
    assert (await repos.threads.get(U1, tid)) is not None  # type: ignore[arg-type]
    msg, _ = await repos.messages.append(U1, tid, role="user")
    assert (await repos.messages.get(U1, tid, UUID(msg.id))) is not None
    with pytest.raises(ValueError, match="non-empty"):
        await repos.threads.update(U1, "   ", title="x")
