"""`artifact` storage: content-addressed bytes on disk (docs/plan.md T2.5).

Layout (§11): ``<DATA_DIR>/artifacts/<sha[0:2]>/<sha>`` — the DB keeps a
metadata row (dedup key ``sha256`` UNIQUE); the bytes live on the
filesystem so large tool outputs never inflate SQLite. The `path` column
stores the **DATA_DIR-relative** string (portability rule: no absolute
paths in the DB).

Key contracts:

- **Dedup**: identical bytes yield the same row id — even across runs and
  users (sha256 UNIQUE is the plan §6 design: artifact is a *global*
  content entity, not per-user data). Provenance columns (kind, media
  type, run) describe the FIRST writer; a re-put with the same bytes
  returns that row untouched.
- **Visibility still obeys §8.2**: an artifact has no user_id column —
  user access flows through the rows that reference it
  (tool_call→run, message_part→message→thread, compaction→thread), all
  of which the repos already JOIN-scope. `get()` re-validates that chain:
  an artifact nobody of yours references is invisible to you, and
  there is no id-enumeration surface.
- **File before row, never the reverse**: a row whose bytes are gone is
  a broken reference; an orphan file is invisible garbage (T13.5 GC).
  Disk writes are atomic (tmp + ``os.replace``) so concurrent writers
  cannot interleave partial bytes into the final path; identical content
  makes the race itself benign. A dedup hit also self-heals a vanished
  file (rewrite before returning).
- **Size cap**: `max_bytes` (constructor; default mirrors the
  TOOL_RESULT_BYTES_HARD_MAX order — the spill policy itself is T13.3,
  which will pass the snapshot-derived number explicitly). Checked for
  `put` up front, enforced *while streaming* for `put_file` so an
  over-cap source never lands.
- **binary/media 判定**: filename hint first, then a small magic table,
  then NUL/UTF-8 sniffing — stdlib only (no libmagic dependency). The
  result is stored; callers map it to message_part type (image/file).

`data_dir` is injected (lifespan passes `EnvSettings.data_dir`); this
module never reads the environment itself.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import sqlite3
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from app.core.errors import NotFoundError
from app.core.principal import Principal

from ._common import EntityId, as_entity_id, new_entity_id, now_iso
from .sqlite import SqliteDatabase


def _write_bytes(target: Path, data: bytes) -> None:
    target.write_bytes(data)


def _copy_file(src: Path, target: Path) -> None:
    shutil.copyfile(src, target)


ARTIFACT_DIR_NAME: Final = "artifacts"
# Same order as schema.TOOL_RESULT_BYTES_HARD_MAX (config layer keeps the
# declared limit; this is the storage backstop). T13.3 wires the explicit
# snapshot value through the constructor.
DEFAULT_MAX_ARTIFACT_BYTES: Final = 8 * 1024 * 1024

_CHUNK = 64 * 1024

_MAGIC: Final[tuple[tuple[bytes, str], ...]] = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"%PDF", "application/pdf"),
    (b"PK\x03\x04", "application/zip"),
    (b"\x1f\x8b", "application/gzip"),
    (b"BM", "image/bmp"),
)
_SUFFIX_TYPES: Final[dict[str, str]] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".svg": "image/svg+xml",
    ".pdf": "application/pdf",
    ".zip": "application/zip",
    ".gz": "application/gzip",
    ".json": "application/json",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".csv": "text/csv",
    ".html": "text/html",
    ".yaml": "text/yaml",
    ".yml": "text/yaml",
    ".toml": "text/toml",
    ".py": "text/x-python",
    ".sh": "text/x-shellscript",
}
_BINARY_FALLBACK: Final = "application/octet-stream"


def detect_media_type(data: bytes, *, filename: str | None = None) -> str:
    """§T2.5 "binary/media 判定": filename hint > magic bytes >
    NUL/UTF-8 sniffing. Stdlib only — no libmagic dependency."""
    if filename:
        hint = _SUFFIX_TYPES.get(Path(filename).suffix.lower())
        if hint is not None:
            return hint
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    for magic, media in _MAGIC:
        if data.startswith(magic):
            return media
    head = data[:_CHUNK]
    if b"\x00" in head:
        return _BINARY_FALLBACK
    try:
        head.decode("utf-8")
    except UnicodeDecodeError:
        return _BINARY_FALLBACK
    return "text/plain"


class ArtifactError(RuntimeError):
    """Base for storage-layer artifact failures."""


class ArtifactTooLargeError(ArtifactError):
    """Payload exceeds `max_bytes` — rejected before anything lands."""

    def __init__(self, size: int, max_bytes: int):
        super().__init__(f"artifact of {size} bytes exceeds the {max_bytes} byte cap")
        self.size = size
        self.max_bytes = max_bytes


@dataclass(frozen=True)
class ArtifactRecord:
    id: str
    sha256: str
    kind: str
    media_type: str
    size: int
    storage: str
    path: str  # DATA_DIR-relative: "artifacts/<sha[0:2]>/<sha>"
    created_by_run_id: str | None
    created_at: str


_ARTIFACT_COLUMNS = (
    "id, sha256, kind, media_type, size, storage, path, created_by_run_id, created_at"
)


def _record(row) -> ArtifactRecord:
    return ArtifactRecord(
        id=str(row["id"]),
        sha256=str(row["sha256"]),
        kind=str(row["kind"]),
        media_type=str(row["media_type"]),
        size=int(row["size"]),
        storage=str(row["storage"]),
        path=str(row["path"]),
        created_by_run_id=(
            None if row["created_by_run_id"] is None else str(row["created_by_run_id"])
        ),
        created_at=str(row["created_at"]),
    )


class ArtifactStore:
    """Put/get for content-addressed artifacts. One instance per process,
    rooted at DATA_DIR (T5.2 lifespan wires it; tests use tmp dirs)."""

    KINDS = frozenset({"tool_output", "file", "compact_summary"})

    def __init__(
        self,
        db: SqliteDatabase,
        data_dir: Path,
        *,
        max_bytes: int = DEFAULT_MAX_ARTIFACT_BYTES,
    ) -> None:
        if max_bytes < 1:
            raise ValueError(f"max_bytes must be >= 1 (got {max_bytes})")
        self._db = db
        self._root = Path(data_dir) / ARTIFACT_DIR_NAME
        self._max_bytes = max_bytes

    # --- put ---------------------------------------------------------------

    async def put(
        self,
        principal: Principal,
        data: bytes,
        *,
        kind: str,
        run_id: EntityId | None = None,
        media_type: str | None = None,
        filename: str | None = None,
    ) -> ArtifactRecord:
        """Store (or dedupe-hit) `data`. The media type is detected when
        not given (`filename` guides the sniffing). Raises
        ArtifactTooLargeError above the cap, NotFoundError for a foreign
        `run_id`."""
        self._validate_kind(kind)
        if len(data) > self._max_bytes:
            raise ArtifactTooLargeError(len(data), self._max_bytes)
        digest = hashlib.sha256(data).hexdigest()
        media = media_type or detect_media_type(data, filename=filename)
        return await self._store(
            principal,
            digest,
            len(data),
            media,
            kind,
            run_id,
            writer=lambda target: _write_bytes(target, data),
        )

    async def put_file(
        self,
        principal: Principal,
        source: Path | str,
        *,
        kind: str,
        run_id: EntityId | None = None,
        media_type: str | None = None,
    ) -> ArtifactRecord:
        """Stream a host-side file (T6.6 file tools / spill path) into the
        store. Size cap is enforced *while reading*, so an oversized
        source never fully lands; sha256 comes from the same pass."""
        self._validate_kind(kind)
        src = Path(source)
        digest, size, head = await asyncio.to_thread(self._hash_file, src)
        media = media_type or detect_media_type(head, filename=src.name)
        return await self._store(
            principal,
            digest,
            size,
            media,
            kind,
            run_id,
            writer=lambda target: _copy_file(src, target),
        )

    def _hash_file(self, src: Path) -> tuple[str, int, bytes]:
        """One pass: sha256, total size (cap-enforced), first chunk for
        sniffing. Raises before writing anything if over cap."""
        h = hashlib.sha256()
        size = 0
        head = b""
        try:
            with src.open("rb") as fh:
                while True:
                    chunk = fh.read(_CHUNK)
                    if not chunk:
                        break
                    if not head:
                        head = chunk
                    size += len(chunk)
                    if size > self._max_bytes:
                        raise ArtifactTooLargeError(size, self._max_bytes)
                    h.update(chunk)
        except FileNotFoundError:
            raise NotFoundError(f"source file not found: {src.name}") from None
        except IsADirectoryError:
            raise ArtifactError(f"source is a directory: {src.name}") from None
        return h.hexdigest(), size, head[:_CHUNK]

    def _validate_kind(self, kind: str) -> None:
        if kind not in self.KINDS:
            raise ValueError(
                f"unknown artifact kind {kind!r} (want {sorted(self.KINDS)})"
            )

    async def _store(
        self,
        principal: Principal,
        digest: str,
        size: int,
        media: str,
        kind: str,
        run_id: EntityId | None,
        *,
        writer: Callable[[Path], None],  # atomically produce the final bytes
    ) -> ArtifactRecord:
        user_id = principal.user_id
        rid = None if run_id is None else as_entity_id(run_id)
        rel = f"{ARTIFACT_DIR_NAME}/{digest[:2]}/{digest}"

        # 0) Run provenance is validated even on the dedup path: claiming a
        # foreign run id must fail identically whether or not the bytes are
        # already stored (no existence oracle via run_id).
        if rid is not None:
            owned = await self._db.read(
                lambda conn: conn.execute(
                    "SELECT id FROM run WHERE id = ? AND user_id = ?",
                    (rid, user_id),
                ).fetchone()
            )
            if owned is None:
                raise NotFoundError("run not found")

        # 1) Dedup fast path (+self-heal): a row with these bytes exists —
        # reuse it; if its file went missing, rewrite before returning.
        existing = await self._db.read(
            lambda conn: conn.execute(
                f"SELECT {_ARTIFACT_COLUMNS} FROM artifact WHERE sha256 = ?",
                (digest,),
            ).fetchone()
        )
        if existing is not None:
            await asyncio.to_thread(self._ensure_file, digest, writer)
            return _record(existing)

        # 2) Bytes land first (atomic), then the row. A crash between the
        # two leaves an orphan file: harmless, GC's territory (T13.5).
        await asyncio.to_thread(self._write_atomic, digest, writer)
        aid = new_entity_id()
        ts = now_iso()

        def op(conn: sqlite3.Connection) -> sqlite3.Row:
            # Provenance was checked before the file write; the schema FK
            # (`created_by_run_id REFERENCES run`) is the race net here —
            # a run deleted in between surfaces as IntegrityError, not a
            # silently ownerless row.
            cur = conn.execute(
                f"INSERT INTO artifact ({_ARTIFACT_COLUMNS}) VALUES"
                " (?, ?, ?, ?, ?, 'path', ?, ?, ?) ON CONFLICT(sha256) DO NOTHING",
                (aid, digest, kind, media, size, rel, rid, ts),
            )
            if cur.rowcount == 1:
                row = conn.execute(
                    f"SELECT {_ARTIFACT_COLUMNS} FROM artifact WHERE id = ?", (aid,)
                ).fetchone()
            else:  # concurrent identical put won the race — return theirs
                row = conn.execute(
                    f"SELECT {_ARTIFACT_COLUMNS} FROM artifact WHERE sha256 = ?",
                    (digest,),
                ).fetchone()
            assert row is not None
            return row

        return _record(await self._db.write(op))

    # --- get / read ----------------------------------------------------------

    async def get(
        self, principal: Principal, artifact_id: EntityId
    ) -> ArtifactRecord | None:
        """Scoped read (§8.2 via referencing rows): the artifact is yours
        when one of your rows references it. No references you have =
        invisible; foreign and missing are the same ``None``."""
        aid = as_entity_id(artifact_id)
        user_id = principal.user_id
        sql = f"""
            SELECT a.{_ARTIFACT_COLUMNS.replace(", ", ", a.")} FROM artifact a
            WHERE a.id = ? AND (
                EXISTS (SELECT 1 FROM tool_call tc JOIN run r ON r.id = tc.run_id
                        WHERE tc.artifact_id = a.id AND r.user_id = ?)
                OR EXISTS (SELECT 1 FROM message_part mp
                           JOIN message m ON m.id = mp.message_id
                           JOIN thread t ON t.id = m.thread_id
                           WHERE mp.artifact_id = a.id AND t.user_id = ?)
                OR EXISTS (SELECT 1 FROM compaction c
                           JOIN thread t ON t.id = c.thread_id
                           WHERE c.summary_artifact_id = a.id AND t.user_id = ?)
                OR (a.created_by_run_id IS NOT NULL AND EXISTS
                    (SELECT 1 FROM run r WHERE r.id = a.created_by_run_id
                     AND r.user_id = ?))
            )
        """
        row = await self._db.read(
            lambda conn: conn.execute(
                sql, (aid, user_id, user_id, user_id, user_id)
            ).fetchone()
        )
        return _record(row) if row is not None else None

    def path_for(self, record: ArtifactRecord) -> Path:
        """Absolute path of an artifact's bytes, with a containment guard:
        the stored path must resolve under the store root (defense in
        depth against a hand-corrupted DB row)."""
        candidate = (self._root.parent / record.path).resolve()
        root = self._root.resolve()
        if not candidate.is_relative_to(root):
            raise ArtifactError(f"artifact path escapes storage root: {record.id}")
        return candidate

    async def read_bytes(self, record: ArtifactRecord) -> bytes:
        """Fetch the payload for a record obtained through a scoped read.
        (The record itself carries no authority — scoping happened when
        it was looked up.)"""
        path = self.path_for(record)

        def op() -> bytes:
            try:
                return path.read_bytes()
            except FileNotFoundError:
                raise ArtifactError(
                    f"artifact bytes missing on disk: {record.id}"
                ) from None

        return await asyncio.to_thread(op)

    # --- filesystem internals --------------------------------------------------

    def _final_path(self, digest: str) -> Path:
        return self._root / digest[:2] / digest

    def _write_atomic(self, digest: str, writer: Callable[[Path], None]) -> None:
        """tmp file in the target dir + os.replace: readers never see
        partial bytes, concurrent writers of identical content are
        idempotent."""
        target = self._final_path(digest)
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".tmp-")
        os.close(fd)
        tmp = Path(tmp_name)
        try:
            writer(tmp)
            os.replace(tmp, target)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise

    def _ensure_file(self, digest: str, writer: Callable[[Path], None]) -> None:
        if not self._final_path(digest).exists():
            self._write_atomic(digest, writer)
