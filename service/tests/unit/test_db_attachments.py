"""Unit tests for app.db.attachments (docs/plan.md T14.2, repo half).

The row is the ledger behind every M14 promise, so these cases guard exactly
three properties:

* **ownership** (§8.2) — a foreign row is absent on every path, and the one
  principal-less method is process maintenance with the documented
  precedent; a signature guard pins that shape structurally;
* **terminal is absorbing and first-write-wins** — ``consume`` is a batch
  CAS on ``status='staged'`` inside ONE transaction, so a half-consumed
  submit is unrepresentable (the rollback test is the load-bearing one);
* **upload order is a read-side fact with one author** — ``(created_at, id)``
  ascending, because T14.7's "first-uploaded ≤3 images" rule is only ever
  spelled by this ordering.

The file/byte half (multipart, magic sniffing, workspace write) lives with
the upload endpoint in T14.3; the TTL sweeper that calls ``discard_expired``
is T14.4.
"""

from __future__ import annotations

import inspect
import sqlite3
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.core.clock import FakeClock, use_clock
from app.core.errors import ConflictError, NotFoundError
from app.core.principal import Principal
from app.db.attachments import (
    ATTACHMENT_CONSUMED,
    ATTACHMENT_DISCARDED,
    ATTACHMENT_STAGED,
    MAX_DISPLAY_NAME_CHARS,
    MAX_MEDIA_TYPE_CHARS,
    MAX_WORKDIR_PATH_CHARS,
    AttachmentRepo,
)
from app.db.migrate import migrate_database
from app.db.sqlite import SqliteDatabase, open_connection

U1 = Principal("u1")
U2 = Principal("u2")
TS = "2026-01-01T00:00:00+00:00"
SHA = "ab" * 32


@pytest.fixture
async def env(
    tmp_path: Path,
) -> AsyncIterator[tuple[AttachmentRepo, FakeClock]]:
    """Two users, one thread each — ownership needs a foreign row that
    exists, not a phantom id (the interrupts fixture's reasoning). The
    FakeClock handle is yielded so ordering tests advance time on purpose."""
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
        conn.commit()
    finally:
        conn.close()
    db = SqliteDatabase.open(db_path)
    fc = FakeClock(start=datetime(2026, 1, 1, tzinfo=UTC))
    try:
        with use_clock(fc):
            yield AttachmentRepo(db), fc
    finally:
        await db.close()


def stage_kwargs(**over: object) -> dict[str, object]:
    kwargs: dict[str, object] = {
        "display_name": "diagram.png",
        "media_type": "image/png",
        "size": 4096,
        "sha256": SHA,
        "workdir_path": "attachments/t1/a/diagram.png",
    }
    kwargs.update(over)
    return kwargs


async def test_stage_records_the_upload_fact(env) -> None:
    repo, _ = env
    rec = await repo.stage(U1, "t1", **stage_kwargs())
    assert rec.status == ATTACHMENT_STAGED and rec.consumed_at is None
    assert (rec.user_id, rec.thread_id) == ("u1", "t1")
    assert rec.created_at == TS  # the injected clock, once, at row birth
    assert rec.id and rec.display_name == "diagram.png"


async def test_stage_honors_a_precalled_id_and_unique_catches_replay(
    env,
) -> None:
    """The uploader composes the landing path around the id BEFORE the row
    exists (file first, row second) — so the row must adopt that id, and a
    bug replaying it hits PRIMARY KEY, not a silent second row."""
    repo, _ = env
    rec = await repo.stage(U1, "t1", attachment_id="fixed-id", **stage_kwargs())
    assert rec.id == "fixed-id"
    with pytest.raises(sqlite3.IntegrityError):
        await repo.stage(U1, "t1", attachment_id="fixed-id", **stage_kwargs())


async def test_stage_requires_an_owned_thread(env) -> None:
    repo, _ = env
    with pytest.raises(NotFoundError):
        await repo.stage(U1, "ghost", **stage_kwargs())
    # u1 staging against u2's thread: the thread reads as absent (§8.2).
    with pytest.raises(NotFoundError):
        await repo.stage(U1, "t2", **stage_kwargs())


async def test_stage_validates_the_shape_before_the_db(env) -> None:
    repo, _ = env
    bad = [
        stage_kwargs(display_name=""),
        stage_kwargs(display_name=" padded "),
        stage_kwargs(display_name="x" * (MAX_DISPLAY_NAME_CHARS + 1)),
        stage_kwargs(media_type="not-a-mime"),
        stage_kwargs(media_type="i" * MAX_MEDIA_TYPE_CHARS),  # no subtype
        stage_kwargs(media_type="image/png" + "y" * 127),
        stage_kwargs(sha256="AB" * 32),  # uppercase is not the canonical form
        stage_kwargs(sha256="ab" * 31),
        stage_kwargs(sha256="zz" * 32),
        stage_kwargs(size=-1),
        stage_kwargs(size=True),  # bool is not a size
        stage_kwargs(size="4096"),
        stage_kwargs(workdir_path="/etc/passwd"),
        stage_kwargs(workdir_path="attachments/../secrets"),
        stage_kwargs(workdir_path="a" * (MAX_WORKDIR_PATH_CHARS + 1)),
        stage_kwargs(display_name="nul\x00name"),
    ]
    for kwargs in bad:
        with pytest.raises(ValueError):
            await repo.stage(U1, "t1", **kwargs)  # type: ignore[arg-type]
    assert await repo.list_for_thread(U1, "t1") == []


async def test_statuses_by_id_is_the_reconciler_view(env) -> None:
    """The maintenance read crosses users on purpose (the sweep has to), and
    carries status — the finer question T14.4 asks ("discard this directory"
    is true for a *discarded* row whose delete once failed, false for a
    staged one mid-flight)."""
    repo, _ = env
    mine = await repo.stage(U1, "t1", **stage_kwargs())
    theirs = await repo.stage(U2, "t2", **stage_kwargs(display_name="other.png"))
    await repo.consume(U2, [theirs.id])
    statuses = await repo.statuses_by_id()
    assert statuses == {mine.id: ATTACHMENT_STAGED, theirs.id: ATTACHMENT_CONSUMED}


async def test_get_reads_foreign_and_missing_as_absent(env) -> None:
    repo, _ = env
    rec = await repo.stage(U1, "t1", **stage_kwargs())
    assert await repo.get(U1, rec.id) == rec
    assert await repo.get(U2, rec.id) is None
    assert await repo.get(U1, "ghost") is None


async def test_list_orders_by_upload_time_then_id(env) -> None:
    repo, fc = env
    first = await repo.stage(U1, "t1", **stage_kwargs(display_name="one.png"))
    # Advance the clock: created_at decides first, exactly like the plan §6
    # note ("最先上传" = (created_at, id)).
    fc.advance(1.0)
    second = await repo.stage(U1, "t1", **stage_kwargs(display_name="two.png"))
    third = await repo.stage(U1, "t1", **stage_kwargs(display_name="three.png"))
    ordered = await repo.list_for_thread(U1, "t1")
    assert [r.id for r in ordered] == [first.id, second.id, third.id]
    # Second and third share a timestamp — the id tiebreak keeps write order
    # (ids mint monotonic, T0.3).
    assert second.created_at == third.created_at
    assert second.id < third.id
    # Scope: rows are listed per thread; no read here crosses threads or users.
    assert await repo.list_for_thread(U2, "t1") == []
    assert await repo.list_for_thread(U1, "t2") == []


async def test_list_status_filter_and_limit(env) -> None:
    repo, _ = env
    a = await repo.stage(U1, "t1", **stage_kwargs(display_name="a.png"))
    b = await repo.stage(U1, "t1", **stage_kwargs(display_name="b.png"))
    await repo.consume(U1, [a.id])
    assert [r.id for r in await repo.list_for_thread(U1, "t1", status="staged")] == [
        b.id
    ]
    assert [r.id for r in await repo.list_for_thread(U1, "t1", status="consumed")] == [
        a.id
    ]
    assert len(await repo.list_for_thread(U1, "t1", limit=1)) == 1
    with pytest.raises(ValueError):
        await repo.list_for_thread(U1, "t1", status="queued")
    with pytest.raises(ValueError):
        await repo.list_for_thread(U1, "t1", limit=0)


async def test_consume_moves_staged_to_consumed_in_order(env) -> None:
    repo, _ = env
    a = await repo.stage(U1, "t1", **stage_kwargs(display_name="a.png"))
    b = await repo.stage(U1, "t1", **stage_kwargs(display_name="b.png"))
    got = await repo.consume(U1, [b.id, a.id])
    assert [r.id for r in got] == [b.id, a.id]  # caller order is kept
    for r in got:
        assert r.status == ATTACHMENT_CONSUMED
        assert r.consumed_at == TS  # one stamp for the whole batch
    assert await repo.get(U1, a.id) == got[1]


async def test_consume_is_cas_and_absorbing(env) -> None:
    repo, fc = env
    rec = await repo.stage(U1, "t1", **stage_kwargs())
    await repo.consume(U1, [rec.id])  # the winner: recorded at T0
    fc.advance(5.0)
    with pytest.raises(ConflictError):
        await repo.consume(U1, [rec.id])  # second consumption of the same row
    after = await repo.get(U1, rec.id)
    assert after is not None
    assert after.status == ATTACHMENT_CONSUMED
    assert after.consumed_at == TS  # the first stamp survives; a loser rewrites nothing
    # A duplicate id *inside one batch* is the same conflict, seen one
    # transaction in: the second pass hits its own consumed row.
    fresh = await repo.stage(U1, "t1", **stage_kwargs(display_name="x.png"))
    with pytest.raises(ConflictError):
        await repo.consume(U1, [fresh.id, fresh.id])


async def test_consume_batch_is_all_or_nothing(env) -> None:
    """The rollback half is the point: a submit that fails on the third
    attachment must leave the first two staged, or their bytes are stranded
    behind an error the user cannot retry."""
    repo, _ = env
    a = await repo.stage(U1, "t1", **stage_kwargs(display_name="a.png"))
    b = await repo.stage(U1, "t1", **stage_kwargs(display_name="b.png"))
    with pytest.raises(ConflictError):
        await repo.consume(U1, [a.id, b.id, b.id])  # b twice: CAS fails on pass 2
    assert (await repo.get(U1, a.id)) is not None
    assert (await repo.get(U1, a.id)).status == ATTACHMENT_STAGED
    assert (await repo.get(U1, b.id)).status == ATTACHMENT_STAGED
    with pytest.raises(NotFoundError):
        await repo.consume(U1, [a.id, "ghost"])
    assert (await repo.get(U1, a.id)).status == ATTACHMENT_STAGED  # rolled back too


async def test_consume_scoping_and_empty(env) -> None:
    repo, _ = env
    rec = await repo.stage(U1, "t1", **stage_kwargs())
    # u2 cannot consume u1's row, and cannot learn it exists (§8.2: absent).
    with pytest.raises(NotFoundError):
        await repo.consume(U2, [rec.id])
    assert (await repo.get(U1, rec.id)).status == ATTACHMENT_STAGED
    with pytest.raises(ValueError):
        await repo.consume(U1, [])


async def test_discard_expired_only_old_staged(env) -> None:
    repo, fc = env
    old = await repo.stage(U1, "t1", **stage_kwargs(display_name="old.png"))
    # Sweep with cutoff == old.created_at: the lexicographic `<=` claims on
    # EQUALITY too — the inclusive boundary is tested by being used.
    got = await repo.discard_expired(old.created_at)
    assert [r.id for r in got] == [old.id]
    assert got[0].status == ATTACHMENT_DISCARDED
    assert got[0].consumed_at is None  # the pairing CHECK holds through the sweep
    assert got[0].workdir_path  # the file pointer the caller (T14.4) deletes by
    # Absorbing: a second sweep of any cutoff >= the first never re-claims.
    assert await repo.discard_expired(old.created_at) == []

    fc.advance(1.0)
    used = await repo.stage(U1, "t1", **stage_kwargs(display_name="used.png"))
    sib = await repo.stage(U1, "t1", **stage_kwargs(display_name="sib.png"))
    await repo.consume(U1, [used.id])
    # Same-timestamp pair: the sweep takes the staged sibling and never
    # touches the consumed one — status, not time, is the claim predicate.
    again = await repo.discard_expired(sib.created_at)
    assert [r.id for r in again] == [sib.id]
    assert (await repo.get(U1, used.id)).status == ATTACHMENT_CONSUMED
    # The rows discarded in the FIRST sweep stay out of later ones (old is
    # gone from list(staged) forever).
    assert [r.id for r in await repo.list_for_thread(U1, "t1", status="staged")] == []


def test_repo_method_signatures_are_principal_first_or_named_maintenance() -> None:
    """§8.2 防呆, restated for the new repo (the interrupts precedent): every
    user-facing method takes the Principal first and no user_id parameter;
    the ONLY exceptions are the two process-maintenance methods (the TTL
    sweep and the orphan-reconciliation id set), named here so a future
    principal-less method has to be added to this list on purpose."""
    exceptions = {"discard_expired", "statuses_by_id"}
    for name, method in inspect.getmembers(AttachmentRepo, inspect.isfunction):
        if name.startswith("_"):
            continue
        params = list(inspect.signature(method).parameters)
        if name == "statuses_by_id":
            assert params == ["self"], name
            continue
        if name in exceptions:
            assert params == ["self", "cutoff"], name
            continue
        assert params[0] == "self" or params[0] == "principal", params
        assert params[1] == "principal", name
        assert "user_id" not in params, name
