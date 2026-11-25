"""Unit tests for app.db.artifacts (docs/plan.md T2.5).

The plan's verification column: duplicate writes hit the same id, the size
cap rejects before anything lands, and concurrent writes do not corrupt.
Plus the binary/media sniffing and the §8.2 scoped-get chain.
"""

from __future__ import annotations

import asyncio
import hashlib
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from app.core.errors import NotFoundError
from app.core.principal import Principal
from app.db.artifacts import (
    ArtifactError,
    ArtifactRecord,
    ArtifactStore,
    ArtifactTooLargeError,
    detect_media_type,
)
from app.db.messages import MessageRepo, PartInput
from app.db.migrate import migrate_database
from app.db.sqlite import SqliteDatabase, open_connection

U1 = Principal("u1")
U2 = Principal("u2")
TS = "2026-01-01T00:00:00+00:00"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


@pytest.fixture
async def env(
    tmp_path: Path,
) -> AsyncIterator[tuple[SqliteDatabase, ArtifactStore, Path]]:
    db_path = tmp_path / "vanilla.db"
    migrate_database(db_path)

    def seed(conn: sqlite3.Connection) -> None:
        for uid in ("u1", "u2"):
            conn.execute(
                "INSERT INTO users(id, email, pw_hash, pw_alg,"
                " max_concurrent_runs, daily_token_budget, created_at)"
                " VALUES (?,?,'h','s',1,1000,?)",
                (uid, f"{uid}@example.test", TS),
            )
        conn.execute(
            "INSERT INTO thread(id, user_id, model, permission_mode,"
            " created_at, updated_at) VALUES ('t1','u1','m','d',?,?)",
            (TS, TS),
        )
        conn.execute(
            "INSERT INTO run(id, thread_id, user_id, status, model, max_turns,"
            " started_at, config_version) VALUES ('r1','t1','u1','running','m',1,?,1)",
            (TS,),
        )

    conn = open_connection(db_path)
    try:
        seed(conn)
    finally:
        conn.close()

    db = SqliteDatabase.open(db_path)
    store = ArtifactStore(db, tmp_path / "data")
    try:
        yield db, store, tmp_path / "data"
    finally:
        await db.close()


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def count_rows(db_path: Path, table: str = "artifact") -> int:
    conn = open_connection(db_path, readonly=True)
    try:
        return int(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0])
    finally:
        conn.close()


# --- basic put: file on disk, row in DB -------------------------------------------


async def test_put_lands_file_and_row(
    env: tuple[SqliteDatabase, ArtifactStore, Path],
) -> None:
    db, store, data_dir = env
    data = b"hello world \xf0\x9f\x9a\x80"
    rec = await store.put(U1, data, kind="tool_output", run_id="r1")
    expected = sha(data)
    assert rec.sha256 == expected
    assert rec.path == f"artifacts/{expected[:2]}/{expected}"
    assert rec.size == len(data) and rec.media_type == "text/plain"
    assert rec.storage == "path" and rec.created_by_run_id == "r1"
    assert (data_dir / rec.path).read_bytes() == data
    assert await store.read_bytes(rec) == data
    assert store.path_for(rec) == (data_dir / rec.path).resolve()
    assert count_rows(db.path) == 1


async def test_duplicate_write_hits_same_id(
    env: tuple[SqliteDatabase, ArtifactStore, Path],
) -> None:
    """验证列：重复写命中同一 id — even with different kind/provenance
    (content-addressed: first writer's provenance stays)."""
    db, store, data_dir = env
    a = await store.put(U1, b"same bytes", kind="tool_output", run_id="r1")
    b = await store.put(U1, b"same bytes", kind="file", filename="notes.md")
    assert a.id == b.id
    assert b.kind == "tool_output"  # 首次写入的溯源
    assert b.media_type == "text/plain"  # filename hint only on first write
    assert count_rows(db.path) == 1
    assert (data_dir / a.path).read_bytes() == b"same bytes"


async def test_dedup_self_heals_missing_file(
    env: tuple[SqliteDatabase, ArtifactStore, Path],
) -> None:
    _, store, data_dir = env
    rec = await store.put(U1, b"payload", kind="file")
    (data_dir / rec.path).unlink()
    again = await store.put(U1, b"payload", kind="file")
    assert again.id == rec.id
    assert (data_dir / again.path).read_bytes() == b"payload"


# --- size cap ----------------------------------------------------------------------


async def test_size_cap_rejects_before_anything_lands(
    env: tuple[SqliteDatabase, ArtifactStore, Path], tmp_path: Path
) -> None:
    db, _, data_dir = env
    tiny = ArtifactStore(db, tmp_path / "tiny", max_bytes=10)
    with pytest.raises(ArtifactTooLargeError) as excinfo:
        await tiny.put(U1, b"x" * 11, kind="tool_output")
    assert excinfo.value.size == 11 and excinfo.value.max_bytes == 10
    assert not data_dir.exists() or not any(data_dir.rglob("x"))
    assert not (tmp_path / "tiny").exists()
    assert count_rows(db.path) == 0


async def test_size_cap_enforced_while_streaming_file(
    env: tuple[SqliteDatabase, ArtifactStore, Path], tmp_path: Path
) -> None:
    db, _, _ = env
    src = tmp_path / "big.bin"
    src.write_bytes(b"y" * 5000)
    tiny = ArtifactStore(db, tmp_path / "tiny", max_bytes=1024)
    with pytest.raises(ArtifactTooLargeError):
        await tiny.put_file(U1, src, kind="file")
    assert count_rows(db.path) == 0
    assert not (tmp_path / "tiny" / "artifacts").exists()
    # no temp litter left in the store tree
    assert (
        list((tmp_path / "tiny").rglob(".tmp-*")) == []
        or not (tmp_path / "tiny").exists()
    )


async def test_put_file_streams_and_dedups(
    env: tuple[SqliteDatabase, ArtifactStore, Path], tmp_path: Path
) -> None:
    db, store, data_dir = env
    src = tmp_path / "report.png"
    src.write_bytes(PNG)
    rec_file = await store.put_file(U1, src, kind="file")
    assert rec_file.media_type == "image/png"  # filename hint wins
    assert (data_dir / rec_file.path).read_bytes() == PNG
    # same bytes via put() -> same content-addressed id
    rec_bytes = await store.put(U1, PNG, kind="tool_output")
    assert rec_bytes.id == rec_file.id
    assert count_rows(db.path) == 1
    with pytest.raises(NotFoundError):
        await store.put_file(U1, tmp_path / "missing.bin", kind="file")
    with pytest.raises(ArtifactError):
        await store.put_file(U1, tmp_path, kind="file")  # directory source


# --- media detection ---------------------------------------------------------------


def test_detect_media_type_matrix() -> None:
    assert detect_media_type(PNG) == "image/png"
    assert detect_media_type(b"\xff\xd8\xff\xe0rest") == "image/jpeg"
    assert detect_media_type(b"GIF89a...") == "image/gif"
    assert detect_media_type(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == "image/webp"
    assert detect_media_type(b"%PDF-1.7") == "application/pdf"
    assert detect_media_type(b"PK\x03\x04zip") == "application/zip"
    assert detect_media_type(b"\x1f\x8b\x08") == "application/gzip"
    assert detect_media_type(b"plain text here") == "text/plain"
    assert detect_media_type(b"\x00binary\x00stuff") == "application/octet-stream"
    assert detect_media_type(b"\xff\xfe\xfd".decode("latin-1").encode("latin-1")) == (
        "application/octet-stream"  # invalid UTF-8, no NUL
    )
    assert detect_media_type(b"") == "text/plain"
    # filename hint overrides sniffing
    assert detect_media_type(b"not really png", filename="a.PNG") == "image/png"
    assert detect_media_type(b"# Title", filename="README.md") == "text/markdown"
    # unknown suffix falls through to sniffing
    assert detect_media_type(b"hello", filename="x.weird") == "text/plain"


async def test_put_kind_and_run_validation(
    env: tuple[SqliteDatabase, ArtifactStore, Path],
) -> None:
    _, store, _ = env
    with pytest.raises(ValueError, match="kind"):
        await store.put(U1, b"x", kind="nonsense")
    with pytest.raises(NotFoundError):  # r-ghost does not exist
        await store.put(U1, b"x", kind="file", run_id="r-ghost")
    # foreign run: same answer as missing (no oracle)
    rec = await store.put(U1, b"prov", kind="tool_output", run_id="r1")
    with pytest.raises(NotFoundError):
        await store.put(U2, b"prov2", kind="file", run_id="r1")
    assert rec.created_by_run_id == "r1"


# --- concurrency ---------------------------------------------------------------------


async def test_concurrent_identical_puts_one_row(
    env: tuple[SqliteDatabase, ArtifactStore, Path],
) -> None:
    db, store, data_dir = env
    data = b"concurrent payload" * 100
    recs = await asyncio.gather(
        *(store.put(U1, data, kind="tool_output") for _ in range(20))
    )
    assert len({r.id for r in recs}) == 1  # 同一 id
    assert count_rows(db.path) == 1
    assert (data_dir / recs[0].path).read_bytes() == data  # 未损坏
    assert sha(data) == recs[0].sha256


async def test_concurrent_distinct_puts_stay_intact(
    env: tuple[SqliteDatabase, ArtifactStore, Path],
) -> None:
    db, store, data_dir = env
    payloads = [bytes([i]) * (1024 + i) for i in range(20)]
    recs = await asyncio.gather(
        *(store.put(U1, p, kind="tool_output") for p in payloads)
    )
    assert len({r.id for r in recs}) == 20
    assert count_rows(db.path) == 20
    for rec, p in zip(recs, payloads, strict=True):
        assert (data_dir / rec.path).read_bytes() == p
        assert rec.sha256 == sha(p) and rec.size == len(p)


# --- §8.2 scoped visibility ----------------------------------------------------------


async def test_get_is_scoped_through_references(
    env: tuple[SqliteDatabase, ArtifactStore, Path],
) -> None:
    db, store, _ = env
    messages = MessageRepo(db)

    # Unreferenced artifact with run provenance: owner sees it via the run.
    owned = await store.put(U1, b"owned bytes", kind="tool_output", run_id="r1")
    assert await store.get(U1, owned.id) is not None
    assert await store.get(U2, owned.id) is None  # 越权读返回空

    # No provenance, no references: invisible even to the writer (an
    # orphan row is GC territory, not a read surface).
    orphan = await store.put(U1, b"orphan bytes", kind="file")
    assert await store.get(U1, orphan.id) is None

    # A message part reference makes it visible through the thread.
    msg, _ = await messages.append(
        U1,
        "t1",
        role="assistant",
        run_id="r1",
        parts=[PartInput("file", {"name": "x.bin"}, artifact_id=orphan.id)],
    )
    assert msg.parts[0].artifact_id == orphan.id
    visible = await store.get(U1, orphan.id)
    assert visible is not None and visible.id == orphan.id
    assert await store.get(U2, orphan.id) is None

    # Missing id: None (same as foreign).
    assert await store.get(U1, "does-not-exist") is None


def test_atomic_writer_failure_leaves_no_temp(tmp_path: Path) -> None:
    store = ArtifactStore.__new__(ArtifactStore)
    store._root = tmp_path / "artifacts"  # type: ignore[attr-defined]

    def failing_writer(target: Path) -> None:
        target.write_bytes(b"partial")
        raise RuntimeError("disk died mid-write")

    digest = "a" * 64
    with pytest.raises(RuntimeError, match="disk died"):
        store._write_atomic(digest, failing_writer)
    assert not (store._root / digest[:2] / digest).exists()
    assert list((store._root / digest[:2]).glob(".tmp-*")) == []


def test_path_containment_guard(tmp_path: Path) -> None:
    forged = ArtifactRecord(
        id="x",
        sha256="a" * 64,
        kind="file",
        media_type="text/plain",
        size=1,
        storage="path",
        path="../../../../etc/passwd",
        created_by_run_id=None,
        created_at=TS,
    )
    # pure guard — no db needed
    store = ArtifactStore.__new__(ArtifactStore)
    store._root = tmp_path / "store" / "artifacts"  # type: ignore[attr-defined]
    with pytest.raises(ArtifactError, match="escapes storage root"):
        store.path_for(forged)


async def test_read_bytes_missing_file_raises(
    env: tuple[SqliteDatabase, ArtifactStore, Path],
) -> None:
    _, store, data_dir = env
    rec = await store.put(U1, b"vanishing", kind="tool_output", run_id="r1")
    (data_dir / rec.path).unlink()
    with pytest.raises(ArtifactError, match="missing on disk"):
        await store.read_bytes(rec)


async def test_store_validates_max_bytes(
    env: tuple[SqliteDatabase, ArtifactStore, Path], tmp_path: Path
) -> None:
    db, _, _ = env
    with pytest.raises(ValueError, match="max_bytes"):
        ArtifactStore(db, tmp_path, max_bytes=0)
