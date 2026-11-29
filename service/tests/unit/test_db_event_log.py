"""Unit tests for app.db.event_log (docs/plan.md T2.3).

Verification column, item by item:
* seq gapless per run (DB-assigned);
* global cursor id monotonic across runs;
* replay without gaps or duplicates (cursor pagination, thread-scoped);
* batched writes preserve order.
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from app.core.clock import FakeClock
from app.core.errors import NotFoundError
from app.core.principal import Principal
from app.db.event_log import (
    BatchPolicy,
    EventBatcher,
    EventInput,
    EventLogRepo,
    EventRef,
)
from app.db.migrate import migrate_database
from app.db.sqlite import SqliteDatabase

TS = "2026-01-01T00:00:00+00:00"
P = Principal("u1")  # the seeded fixture owner (see `repo` below)


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[SqliteDatabase]:
    path = tmp_path / "vanilla.db"
    migrate_database(path)
    d = SqliteDatabase.open(path)
    try:
        yield d
    finally:
        await d.close()


@pytest.fixture
async def repo(db: SqliteDatabase) -> AsyncIterator[EventLogRepo]:
    """Migrated DB seeded with u1 + threads t1/t2 + runs r1,r2 (t1) / r3 (t2)."""

    def seed(conn: sqlite3.Connection) -> int:
        conn.execute(
            "INSERT INTO users(id, email, pw_hash, pw_alg, max_concurrent_runs,"
            " daily_token_budget, created_at) VALUES ('u1','a@b','h','s',1,1,?)",
            (TS,),
        )
        for tid in ("t1", "t2"):
            conn.execute(
                "INSERT INTO thread(id, user_id, model, permission_mode,"
                " created_at, updated_at) VALUES (?,'u1','m','d',?,?)",
                (tid, TS, TS),
            )
        for rid, tid in (("r1", "t1"), ("r2", "t1"), ("r3", "t2")):
            conn.execute(
                "INSERT INTO run(id, thread_id, user_id, status, model, max_turns,"
                " started_at, config_version) VALUES (?,?,?,'running','m',1,?,1)",
                (rid, tid, "u1", TS),
            )
        return 1

    assert await db.write(seed) == 1
    yield EventLogRepo(db)


def ev(
    run: str = "r1",
    thread: str = "t1",
    kind: str = "text.delta",
    payload: dict[str, object] | None = None,
    **kw: object,
) -> EventInput:
    return EventInput(
        run_id=run,
        thread_id=thread,
        event_type=kind,
        payload={"text": "x"} if payload is None else payload,
        **kw,  # type: ignore[arg-type]
    )


# --- append: (cursor, seq) --------------------------------------------------------


async def test_append_returns_cursor_and_seq_gapless(repo: EventLogRepo) -> None:
    refs = [await repo.append(P, ev()) for _ in range(3)]
    assert [r.seq for r in refs] == [1, 2, 3]  # 连续无缺
    assert refs == sorted(refs, key=lambda r: r.cursor)
    assert len({r.cursor for r in refs}) == 3
    # cursor == row id: replay reads them back in cursor order with these seqs.
    stored = await repo.replay(P, "t1")
    assert [(s.cursor, s.seq) for s in stored] == [tuple(r) for r in refs]


async def test_global_id_monotonic_across_runs(repo: EventLogRepo) -> None:
    r_a1 = await repo.append(P, ev(run="r1"))
    r_b1 = await repo.append(P, ev(run="r2"))
    r_a2 = await repo.append(P, ev(run="r1"))
    # per-run seq spaces restart; global cursor interleaves by insertion.
    assert (r_a1.seq, r_a2.seq) == (1, 2) and r_b1.seq == 1
    assert r_a1.cursor < r_b1.cursor < r_a2.cursor

    # 20 concurrent appends across the two runs (10 each): every run's seq
    # space ends gapless, and cursors remain strictly ordered on read-back.
    async def one(i: int) -> EventRef:
        run = "r1" if i % 2 else "r2"
        return await repo.append(P, ev(run=run, payload={"i": i}))

    await asyncio.gather(*(one(i) for i in range(20)))
    stored = await repo.replay(P, "t1")
    r1 = [s.seq for s in stored if s.run_id == "r1"]
    r2 = [s.seq for s in stored if s.run_id == "r2"]
    assert sorted(r1) == list(range(1, 13))  # 2 + 10
    assert sorted(r2) == list(range(1, 12))  # 1 + 10
    assert [s.cursor for s in stored] == sorted(s.cursor for s in stored)


async def test_unowned_run_and_thread_are_rejected(repo: EventLogRepo) -> None:
    """T2.4 scoping: ghost ids raise NotFoundError (FK remains the
    defense-in-depth net); a foreign principal replays empty."""
    with pytest.raises(NotFoundError):
        await repo.append(P, ev(run="ghost"))
    with pytest.raises(NotFoundError):
        await repo.append(P, ev(thread="ghost-thread"))
    with pytest.raises(sqlite3.IntegrityError):
        await repo.append(P, ev(visibility="bogus"))  # schema CHECK (defense in depth)
    await repo.append(P, ev())
    assert await repo.replay(P, "t1") != []
    assert await repo.replay(Principal("intruder"), "t1") == []


async def test_payload_roundtrip_including_unicode(repo: EventLogRepo) -> None:
    await repo.append(P, ev(payload={"text": "你好 🚀", "nested": {"k": [1, 2]}}))
    (stored,) = await repo.replay(P, "t1")
    assert stored.payload == {"text": "你好 🚀", "nested": {"k": [1, 2]}}


# --- replay: no gaps, no dupes ------------------------------------------------------


async def test_replay_pages_without_gaps_or_dupes(repo: EventLogRepo) -> None:
    for _ in range(10):
        await repo.append(P, ev())
    everything = await repo.replay(P, "t1")
    assert [s.cursor for s in everything] == sorted(s.cursor for s in everything)
    assert len({s.cursor for s in everything}) == 10
    paged: list[int] = []
    after = 0
    while True:
        page = await repo.replay(P, "t1", after_cursor=after, limit=3)
        if not page:
            break
        paged.extend(s.cursor for s in page)
        after = page[-1].cursor
    assert paged == [s.cursor for s in everything]  # 无缺无重
    # after_cursor mid-stream returns only newer rows.
    tail = await repo.replay(P, "t1", after_cursor=everything[4].cursor)
    assert [s.cursor for s in tail] == [s.cursor for s in everything[5:]]


async def test_replay_is_thread_scoped(repo: EventLogRepo) -> None:
    await repo.append(P, ev())
    await repo.append(P, ev(run="r3", thread="t2"))
    assert [s.run_id for s in await repo.replay(P, "t1")] == ["r1"]
    assert [s.run_id for s in await repo.replay(P, "t2")] == ["r3"]


async def test_replay_visibility_filter(repo: EventLogRepo) -> None:
    await repo.append(P, ev())
    await repo.append(P, ev(visibility="internal"))
    ui = await repo.replay(P, "t1", visibility="ui")
    assert [s.visibility for s in ui] == ["ui"]
    everything = await repo.replay(P, "t1")  # None -> all
    assert [s.visibility for s in everything] == ["ui", "internal"]


async def test_run_events_pages_one_run_in_seq_order(repo: EventLogRepo) -> None:
    """§7's `GET /runs/{id}/events` — the run-local read T2.3 explicitly deferred to
    its API owner. Two different axes on purpose: `replay` is thread-scoped by global
    cursor (SSE reconnect), this is run-scoped by `seq` (invariant #2's replay order),
    so a trace panel walks one attempt without seeing its siblings on the thread."""
    await repo.append(P, ev("r1"))
    await repo.append(P, ev("r2"))
    await repo.append(P, ev("r1"))
    await repo.append(P, ev("r1", kind="run.status", visibility="internal"))
    await repo.append(P, ev("r3", thread="t2"))

    ui = await repo.run_events(P, "r1")
    assert [row.seq for row in ui] == [1, 2]
    assert {row.run_id for row in ui} == {"r1"}
    assert all(row.visibility == "ui" for row in ui)

    everything = await repo.run_events(P, "r1", visibility=None)
    assert [row.seq for row in everything] == [1, 2, 3]

    assert [row.seq for row in await repo.run_events(P, "r1", after_seq=1)] == [2]
    assert len(await repo.run_events(P, "r1", limit=1)) == 1
    assert [row.run_id for row in await repo.run_events(P, "r2")] == ["r2"]
    # A caller who is not the thread's owner gets the same empty answer as a run that
    # does not exist (§8.2: foreign and missing must not be distinguishable).
    assert await repo.run_events(Principal("u9"), "r1") == []
    assert await repo.run_events(P, "no-such-run") == []
    with pytest.raises(ValueError, match="limit"):
        await repo.run_events(P, "r1", limit=0)
    with pytest.raises(ValueError, match="after_seq"):
        await repo.run_events(P, "r1", after_seq=-1)


async def test_replay_rejects_bad_limit(repo: EventLogRepo) -> None:
    with pytest.raises(ValueError, match="limit"):
        await repo.replay(P, "t1", limit=0)


# --- batched merged writes -----------------------------------------------------------


async def test_batch_flushes_on_count_trigger(repo: EventLogRepo) -> None:
    batcher = EventBatcher(repo, P, policy=BatchPolicy(max_events=3, max_age_s=1000))
    assert await batcher.append(ev(payload={"i": 1})) == ()
    assert await batcher.append(ev(payload={"i": 2})) == ()
    assert batcher.pending == 2
    forced = await batcher.append(ev(payload={"i": 3}))  # hits the count trigger
    assert isinstance(forced, tuple) and len(forced) == 3
    assert [r.seq for r in forced] == [1, 2, 3]
    stored = await repo.replay(P, "t1")
    assert [s.payload["i"] for s in stored] == [1, 2, 3]  # 批量后仍保序


async def test_batch_flushes_on_age_trigger(repo: EventLogRepo) -> None:
    fake = FakeClock()
    with fake.install():
        batcher = EventBatcher(
            repo, P, policy=BatchPolicy(max_events=100, max_age_s=0.2)
        )
        assert await batcher.append(ev()) == ()
        assert await batcher.flush_if_due() == ()  # 时钟未动
        fake.advance(0.1)
        assert not batcher.due()
        assert await batcher.flush_if_due() == ()
        fake.advance(0.15)
        refs = await batcher.flush_if_due()
        assert len(refs) == 1 and refs[0].seq == 1
        assert batcher.pending == 0
        assert await batcher.flush() == ()  # empty flush is a no-op


async def test_batch_preserves_order_across_runs(repo: EventLogRepo) -> None:
    batcher = EventBatcher(repo, P, policy=BatchPolicy(max_events=100, max_age_s=1000))
    await batcher.append(ev(run="r1"))
    await batcher.append(ev(run="r2"))
    await batcher.append(ev(run="r1"))
    refs = await batcher.flush()
    assert len(refs) == 3
    stored = await repo.replay(P, "t1")
    # cursor order == arrival order; per-run seq gapless 1..n.
    assert [(s.run_id, s.seq) for s in stored] == [("r1", 1), ("r2", 1), ("r1", 2)]
    assert [s.cursor for s in stored] == [r.cursor for r in refs]


async def test_interleaving_requires_explicit_flush_before_urgent_append(
    repo: EventLogRepo,
) -> None:
    """The recorder contract (module docstring): urgent events must be
    preceded by a batcher flush or cursor order diverges from logical
    order. Pin the correct usage AND the wrong usage so M4 cannot
    "discover" this by accident."""
    batcher = EventBatcher(repo, P, policy=BatchPolicy(max_events=100, max_age_s=1000))
    await batcher.append(ev(payload={"n": 1}))
    await batcher.flush()  # correct: drain first
    urgent = await repo.append(P, ev(kind="run.finished", payload={"n": 2}))
    later = await batcher.append(ev(payload={"n": 3}))
    assert later == ()
    rest = await batcher.flush()
    order = [(s.payload["n"], s.cursor) for s in await repo.replay(P, "t1")]
    assert [n for n, _ in order] == [1, 2, 3]
    assert order[0][1] < urgent.cursor < rest[0].cursor


async def test_batch_policy_validation(repo: EventLogRepo) -> None:
    with pytest.raises(ValueError, match="max_events"):
        BatchPolicy(max_events=0)
    with pytest.raises(ValueError, match="max_age_s"):
        BatchPolicy(max_age_s=-0.1)
    fresh = EventBatcher(repo, P)
    assert fresh.pending == 0 and not fresh.due()  # 空缓冲永不 due
    assert await fresh.flush() == ()


async def test_append_batched_empty_and_single_match(repo: EventLogRepo) -> None:
    assert await repo.append_batched(P, []) == ()
    direct = await repo.append(P, ev(payload={"i": 1}))
    one, two = await repo.append_batched(
        P, [ev(payload={"i": 2}), ev(payload={"i": 3})]
    )
    assert isinstance(direct, EventRef)
    stored = await repo.replay(P, "t1")
    # One merged transaction keeps seq contiguous with the single append.
    assert [s.seq for s in stored] == [1, 2, 3]
    assert (one.seq, two.seq) == (2, 3)
