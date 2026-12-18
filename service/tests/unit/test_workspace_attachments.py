"""Unit tests for app.workspace.attachments (docs/plan.md T14.4).

The sweep is the reclaim half of ADR-016 — "an upload without a future
eventually leaves no bytes behind" — so the cases target the two passes and
the boundary each must NOT cross:

* **pass 1 (row-driven TTL)**: a staged row past the TTL is CAS'd to
  discarded and its file+directory removed; a fresh staged row and every
  consumed row are left whole (a consumed row's bytes are workspace content
  and its row feeds T14.7);
* **pass 2 (directory-driven reconciliation)**: an orphan directory (a crash
  left bytes with no row) is reclaimed once aged past the TTL, but a FRESH
  orphan is spared — that is the live-upload race window (file written, row
  milliseconds away), and eating it would delete a user's just-completed
  upload;
* **failure isolation**: a filesystem error counts and logs, never raises
  (the loop must survive a disk hiccup).

Every staged row is created with an explicit ``attachment_id`` equal to its
directory name — that equality (row id == the ``attachments/<thread>/<id>/``
segment) is exactly what pass 2 keys on, so the tests would be fiction if the
row id and the directory diverged.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.core.clock import FakeClock, use_clock
from app.core.principal import Principal
from app.db.attachments import (
    ATTACHMENT_CONSUMED,
    ATTACHMENT_DISCARDED,
    ATTACHMENT_STAGED,
    AttachmentRecord,
    AttachmentRepo,
)
from app.db.migrate import migrate_database
from app.db.sqlite import SqliteDatabase, open_connection
from app.workspace.attachments import (
    ATTACHMENTS_DIR_NAME,
    AttachmentHousekeeper,
    SweepReport,
    attachment_area,
)
from app.workspace.paths import WORKSPACES_DIR_NAME, workspace_root

U1 = Principal("u1")
TS = "2026-01-01T00:00:00+00:00"
TTL = 86_400.0  # the suite injects this into the housekeeper; not a config read
SHA = "cd" * 32


@pytest.fixture
async def env(
    tmp_path: Path,
) -> AsyncIterator[tuple[Path, SqliteDatabase, AttachmentRepo, FakeClock]]:
    """A real DATA_DIR (with a user workspace) over a migrated db, on a fake
    clock so TTL arithmetic is exact."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    db_path = data_dir / "vanilla.db"
    migrate_database(db_path)
    conn = open_connection(db_path)
    try:
        conn.execute("BEGIN")
        conn.execute(
            "INSERT INTO users(id, email, pw_hash, pw_alg,"
            " max_concurrent_runs, daily_token_budget, created_at)"
            " VALUES ('u1','u1@example.test','h','s',1,1000,?)",
            (TS,),
        )
        (data_dir / WORKSPACES_DIR_NAME / "u1").mkdir(parents=True)
        conn.execute(
            "INSERT INTO thread(id, user_id, model, permission_mode,"
            " created_at, updated_at) VALUES ('t1','u1','m','default',?,?)",
            (TS, TS),
        )
        conn.commit()
    finally:
        conn.close()
    db = SqliteDatabase.open(db_path)
    fc = FakeClock(start=datetime(2026, 1, 1, tzinfo=UTC))
    try:
        with use_clock(fc):
            yield data_dir, db, AttachmentRepo(db), fc
    finally:
        await db.close()


def rel(aid: str, name: str = "f.png") -> str:
    return f"{ATTACHMENTS_DIR_NAME}/t1/{aid}/{name}"


async def stage(repo: AttachmentRepo, aid: str) -> AttachmentRecord:
    """A staged row whose id IS its directory name (pass 2 keys on this)."""
    return await repo.stage(
        U1,
        "t1",
        display_name="f.png",
        media_type="image/png",
        size=7,
        sha256=SHA,
        workdir_path=rel(aid),
        attachment_id=aid,
    )


def make_upload(
    data_dir: Path, user_id: str, workdir_path: str, *, age_s: float, fc: FakeClock
) -> Path:
    target = data_dir / WORKSPACES_DIR_NAME / user_id / workdir_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"payload")
    stamp = (fc.now() - timedelta(seconds=age_s)).timestamp()
    os.utime(target, (stamp, stamp))
    os.utime(target.parent, (stamp, stamp))
    return target


def keeper(data_dir: Path, repo: AttachmentRepo) -> AttachmentHousekeeper:
    return AttachmentHousekeeper(data_dir=data_dir, repo=repo, get_ttl_s=lambda: TTL)


# --- pass 1: row-driven TTL expiry ----------------------------------------------


async def test_expired_staged_row_and_bytes_gone(env) -> None:
    data_dir, _, repo, fc = env
    rec = await stage(repo, "a1")
    target = make_upload(data_dir, "u1", rec.workdir_path, age_s=0, fc=fc)
    fc.advance(TTL + 1)  # row at TS is now past the TTL at sweep time
    report = await keeper(data_dir, repo).sweep()
    assert (await repo.get(U1, rec.id)).status == ATTACHMENT_DISCARDED
    assert not target.exists()
    assert not target.parent.exists()  # private directory collapsed
    assert report.expired == 1 and report.bytes_removed == 1
    assert report.errors == 0 and report.orphans_removed == 0


async def test_fresh_staged_row_is_spared(env) -> None:
    data_dir, _, repo, fc = env
    rec = await stage(repo, "fresh")
    target = make_upload(data_dir, "u1", rec.workdir_path, age_s=0, fc=fc)
    report = await keeper(data_dir, repo).sweep()
    assert (await repo.get(U1, rec.id)).status == ATTACHMENT_STAGED
    assert target.is_file()
    assert report == SweepReport()


async def test_consumed_never_touched_even_when_old(env) -> None:
    """The load-bearing negative: consumed bytes are workspace content (and
    feed T14.7). Age does not turn them into garbage."""
    data_dir, _, repo, fc = env
    rec = await stage(repo, "used")
    await repo.consume(U1, [rec.id])
    target = make_upload(data_dir, "u1", rec.workdir_path, age_s=0, fc=fc)
    fc.advance(TTL + 100)
    report = await keeper(data_dir, repo).sweep()
    assert (await repo.get(U1, rec.id)).status == ATTACHMENT_CONSUMED
    assert target.is_file()
    assert report == SweepReport()


# --- pass 2: directory-driven reconciliation -------------------------------------


async def test_orphan_directory_reclaimed_when_aged(env) -> None:
    data_dir, _, repo, fc = env
    orphan = data_dir / WORKSPACES_DIR_NAME / "u1" / rel("ghost")
    orphan.parent.mkdir(parents=True)
    orphan.write_bytes(b"x")
    old = (fc.now() - timedelta(seconds=TTL + 1)).timestamp()
    os.utime(orphan, (old, old))
    os.utime(orphan.parent, (old, old))
    report = await keeper(data_dir, repo).sweep()
    assert not orphan.parent.exists()
    assert report.orphans_removed == 1 and report.expired == 0


async def test_fresh_orphan_is_spared(env) -> None:
    """The live-upload race: file just landed, row milliseconds away. A young
    orphan must NOT be eaten, or we delete a completed upload."""
    data_dir, _, repo, _ = env
    inflight = data_dir / WORKSPACES_DIR_NAME / "u1" / rel("race")
    inflight.parent.mkdir(parents=True)
    inflight.write_bytes(b"x")  # mtime == now → fresh
    report = await keeper(data_dir, repo).sweep()
    assert inflight.is_file()
    assert report.orphans_removed == 0


async def test_discarded_row_directory_reclaimed_without_wait(env) -> None:
    """A discarded row whose file outlived a failed delete is retried with NO
    freshness wait — it already served its TTL."""
    data_dir, _, repo, fc = env
    rec = await stage(repo, "retry")
    target = make_upload(data_dir, "u1", rec.workdir_path, age_s=0, fc=fc)
    await repo.discard_expired(fc.now().isoformat())  # force to discarded
    report = await keeper(data_dir, repo).sweep()
    assert not target.exists()
    assert report.orphans_removed == 1


async def test_a_fully_removed_upload_collapses_empty_thread_dir(env) -> None:
    data_dir, _, repo, fc = env
    rec = await stage(repo, "last")
    make_upload(data_dir, "u1", rec.workdir_path, age_s=0, fc=fc)
    fc.advance(TTL + 1)
    await keeper(data_dir, repo).sweep()
    area = data_dir / WORKSPACES_DIR_NAME / "u1" / ATTACHMENTS_DIR_NAME
    assert not (area / "t1").exists()  # empty thread dir tidied
    assert not area.exists()  # and the area once it is empty


# --- failure isolation ------------------------------------------------------------


async def test_filesystem_error_counts_and_does_not_raise(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir, _, repo, fc = env
    rec = await stage(repo, "fail")
    make_upload(data_dir, "u1", rec.workdir_path, age_s=0, fc=fc)
    fc.advance(TTL + 1)

    def boom(*_args, **_kwargs) -> None:
        raise OSError("disk busy")

    # Patched at module scope so BOTH delete paths see it: _remove_upload's
    # direct os.unlink AND shutil.rmtree's internal call (pass 2's orphan
    # reclaim of the just-discarded row). A real OSError — not the TypeError
    # a wrong-arity stub would leak through the `except OSError` guard.
    monkeypatch.setattr(os, "unlink", boom)
    report = await keeper(data_dir, repo).sweep()
    assert report.errors >= 1  # counted, not raised
    assert (await repo.get(U1, rec.id)).status == ATTACHMENT_DISCARDED
    # the row moved on even though the bytes could not; the file is still
    # there, and a later sweep retries it (discarded rows reclaim without wait)
    assert (data_dir / WORKSPACES_DIR_NAME / "u1" / rec.workdir_path).is_file()


async def test_expired_row_whose_file_user_already_deleted(env) -> None:
    """Absence is success, not error: the user cleaned their workspace, the
    row still expires, and the sweep reports it as reclaimed."""
    data_dir, _, repo, fc = env
    rec = await stage(repo, "gone")  # no make_upload — file never lands
    fc.advance(TTL + 1)
    report = await keeper(data_dir, repo).sweep()
    assert (await repo.get(U1, rec.id)).status == ATTACHMENT_DISCARDED
    assert report.expired == 1 and report.bytes_removed == 1 and report.errors == 0


async def test_strays_in_the_tree_are_left_alone(env) -> None:
    """The walk's negative space: a user with no attachments area, a loose
    file at the area root, and a non-directory entry in a thread directory —
    none are directories it claims, none are touched."""
    data_dir, _, repo, _ = env
    users = data_dir / WORKSPACES_DIR_NAME
    (users / "u2").mkdir()  # no area at all
    area = users / "u1" / ATTACHMENTS_DIR_NAME
    thread = area / "t1"
    thread.mkdir(parents=True)
    (area / "loose.txt").write_bytes(b"x")
    (thread / "not-a-dir").write_bytes(b"x")
    report = await keeper(data_dir, repo).sweep()
    assert report == SweepReport()
    assert (area / "loose.txt").is_file()
    assert (thread / "not-a-dir").is_file()


# --- loop shape -------------------------------------------------------------


async def test_start_is_idempotent_and_stop_clears(env) -> None:
    data_dir, _, repo, _ = env
    hk = keeper(data_dir, repo)
    reached = asyncio.Event()

    async def park(_s: float) -> None:
        reached.set()
        await asyncio.Event().wait()  # never returns; stop() cancels it

    hk._sleep = park
    assert not hk.housekeeping_running
    hk.start_housekeeping()
    hk.start_housekeeping()  # idempotent
    assert hk.housekeeping_running
    await asyncio.wait_for(reached.wait(), timeout=1)
    await hk.stop_housekeeping()
    assert not hk.housekeeping_running
    await hk.stop_housekeeping()  # stopping a stopped loop is safe


async def test_loop_swallows_sweep_errors_and_survives(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One disk hiccup must not end the reaper (the sandbox rule): the loop
    logs and re-enters sleep."""
    data_dir, _, repo, _ = env
    hk = keeper(data_dir, repo)
    ticked = asyncio.Event()
    back_again = asyncio.Event()

    async def sleep_once_then_park(_s: float) -> None:
        if not ticked.is_set():
            ticked.set()
            return
        back_again.set()
        await asyncio.Event().wait()

    async def bad_sweep() -> None:
        raise OSError("disk gone")

    hk._sleep = sleep_once_then_park
    monkeypatch.setattr(hk, "sweep", bad_sweep)
    hk.start_housekeeping()
    # Reaching the SECOND sleep proves the OSError was absorbed inside the
    # loop, not propagated out of the task.
    await asyncio.wait_for(back_again.wait(), timeout=1)
    assert hk.housekeeping_running
    await hk.stop_housekeeping()
    assert not hk.housekeeping_running


async def test_interval_is_ttl_derived_and_bounded(env) -> None:
    """``max(60, min(ttl/2, 3600))``: a day-TTL sweeps hourly; a tiny TTL
    still respects the floor."""
    data_dir, _, repo, _ = env
    seen: list[float] = []

    async def capture(interval: float) -> None:
        seen.append(interval)
        await asyncio.Event().wait()

    for ttl in (86_400, 60, 100):
        hk = AttachmentHousekeeper(
            data_dir=data_dir, repo=repo, get_ttl_s=lambda t=ttl: t
        )
        hk._sleep = capture
        hk.start_housekeeping()
        await asyncio.sleep(0)  # let the loop reach its first sleep
        await hk.stop_housekeeping()
    assert seen == [3600.0, 60.0, 60.0]


# --- layout authorship -------------------------------------------------------


def test_attachment_area_matches_endpoint_layout() -> None:
    """One spelling for the area, shared by the writer (T14.3) and this
    sweep — ``attachment_area`` must equal the ``attachments/`` prefix the
    endpoint composes."""
    root = workspace_root(Path("/data"), "u1")
    assert attachment_area(root) == root / "attachments"
