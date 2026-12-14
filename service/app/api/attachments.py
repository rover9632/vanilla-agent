"""Thread-scoped attachment routes (§7, docs/plan.md T14.3, ADR-016).

``POST /threads/{id}/attachments`` — one multipart file, staged into the
caller's **workspace** under ``attachments/<thread>/<attachment-id>/<safe-name>``.
The upload is two-phase on purpose: staging returns an id that `POST
/messages` later consumes (T14.5), so a retry of the *message* never re-sends
bytes, and an abandoned upload dies with its TTL instead of dying inside a
message body.

``GET /threads/{id}/attachments/{aid}`` — the bytes back, for the frontend's
thumbnails and downloads. Same-scoped, owner-only, served
``Content-Disposition: attachment``: the stored ``media_type`` is a claim a
browser must never get to render inline (the sniffed set is exactly the four
raster formats that may reach the model's image modality, and anything else
stays a file).

Why these hold, in code shape rather than discipline:

* **bounded before buffered.** The stream is copied to disk chunk by chunk
  with a byte counter, so the size limit is a property of the I/O loop, not
  of a later check on an already-allocated ``bytes`` — an 8 MiB limit that
  buffers a 8 GiB upload first is not a limit (§12: staged floods must not
  convert disk pressure into *memory* pressure).
* **file first, row second, roll back to nothing on any failure.** A row
  naming missing bytes lies to the sweeper and the renderer alike; an
  orphaned file with no row is reclaimed by the T14.4 directory
  reconciliation. The asymmetric failure directions choose the recoverable
  one, and every error path here unlinks what it wrote.
* **the path never contains a user string.** The directory is minted
  identity (UUIDv7, pre-called so the row and the bytes share one address);
  the filename is a sanitized basename, kept only because a file tool asked
  to open ``notes.md`` and not ``019b....``. Display name keeps the original
  for humans (control chars out, capped) and is *data*, never an address.
* **media_type is decided by magic bytes, not by the client.** The four
  sniffed rasters are the only way an attachment becomes ``image/*`` (the
  label T14.7 trusts for image parts); a self-report outside a small
  conservative allow-list lands as ``application/octet-stream``.
* **ownership is two reads, one shape.** Foreign thread, foreign attachment,
  and a mismatched (thread, attachment) pair all answer the same 404 —
  §8.2's indistinguishability, and the pair rule means an id leak cannot
  turn a thread id into a file read.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Final

from fastapi import APIRouter, File, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.auth.deps import AuthedPrincipal
from app.config.schema import AttachmentsConfig
from app.core.errors import InvalidRequestError, NotFoundError, PayloadTooLargeError
from app.core.ids import new_id
from app.db.attachments import AttachmentRecord, AttachmentRepo
from app.db.threads import ThreadRepo
from app.workspace.attachments import ATTACHMENTS_DIR_NAME
from app.workspace.paths import WorkspacePathError, WorkspacePaths, user_id_segment

#: Stream chunk for the copy loop. 64 KiB is boring on purpose: it bounds
#: per-iteration memory, is a multiple of common block sizes, and keeps the
#: size check granular (overrun is at most one chunk past the limit before
#: the refusal fires).
UPLOAD_CHUNK_BYTES: Final = 64 * 1024

#: Magic-bytes prefixes recognized as *images* — exactly the formats the
#: Chat Completions image modality is asked to carry (T14.6's data URLs) and
#: the only bytes allowed the ``image/*`` label. SVG is deliberately absent:
#: it is text with script capacity, gets no modality, and lands as its claim
#: or octet-stream like any non-sniffed type.
_IMAGE_SNIFFS: Final = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)

#: Bytes read up front for sniffing (12 covers the longest signature above
#: and RIFF+WEBP; more costs nothing and lets the text check see NULs).
_SNIFF_HEAD_BYTES: Final = 32

#: A client self-report is trusted only inside this shape — bare ``text/*``
#: (proved NUL-free) and three structured document types, nothing else.
#: Every other claim collapses to octet-stream: an honest default beats
#: inheriting a browser-sniffable lie.
_TRUSTED_CLAIMS: Final = frozenset(
    {"application/json", "application/pdf", "application/xml"}
)
_FALLBACK_MEDIA_TYPE: Final = "application/octet-stream"

#: Sanitized-basename rules (see :func:`_safe_basename`). Length caps mirror
#: what the workspace file tools already read happily; the leading-dot strip
#: makes a hidden file and ``..`` unnameable by construction.
_SAFE_NAME_RE: Final = re.compile(r"[^A-Za-z0-9._-]")
MAX_SAFE_NAME_CHARS: Final = 120
MAX_DISPLAY_NAME_CHARS_EXPORT: Final = 255  # mirrors app.db.attachments


class AttachmentView(BaseModel):
    """One staged attachment. ``workdir_path`` is workspace-relative — the
    same string the model's file manifest will carry (T14.7), so "the path
    the user sees" and "the path the tool opens" have one author."""

    attachment_id: str
    thread_id: str
    display_name: str
    media_type: str
    size: int
    workdir_path: str


def _view(rec: AttachmentRecord) -> AttachmentView:
    return AttachmentView(
        attachment_id=rec.id,
        thread_id=rec.thread_id,
        display_name=rec.display_name,
        media_type=rec.media_type,
        size=rec.size,
        workdir_path=rec.workdir_path,
    )


def _sniff(head: bytes) -> str | None:
    for signature, media in _IMAGE_SNIFFS:
        if head.startswith(signature):
            return media
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return None


def _media_type(head: bytes, claimed: str | None) -> str:
    sniffed = _sniff(head)
    if sniffed is not None:
        return sniffed
    if claimed:
        claim = claimed.split(";", 1)[0].strip().lower()
        if claim.startswith("text/") and b"\x00" not in head:
            return claim
        if claim in _TRUSTED_CLAIMS:
            return claim
    return _FALLBACK_MEDIA_TYPE


def _safe_basename(raw: str) -> str:
    """A name usable as one path segment, no matter what was claimed.

    Backslashes are separators here too (a Windows client sends whole paths
    as filenames); every non-``[A-Za-z0-9._-]`` byte becomes ``_``; leading
    dots are stripped so ``..``, hidden files and empty names die at once.
    The result is a *label inside a directory no one else can name* — the
    attachment id is the address — so over-sanitizing costs nothing.
    """
    base = raw.replace("\\", "/").rsplit("/", 1)[-1]
    base = _SAFE_NAME_RE.sub("_", base).lstrip(".")
    base = base[:MAX_SAFE_NAME_CHARS]
    return base or "file"


def _display_name(raw: str | None) -> str:
    """Human-facing name: original text minus control characters, capped.

    It lives in ``attachment.display_name`` and the model's manifest line,
    both of which render it escaped/quotted downstream; keeping it near-raw
    is what lets a user recognize their own file. Not used for paths.
    """
    text = (raw or "").replace("\x00", "")
    text = "".join(ch for ch in text if ch.isprintable()).strip()
    return (text or "unnamed")[:MAX_DISPLAY_NAME_CHARS_EXPORT]


def build_router(
    threads: ThreadRepo,
    attachments: AttachmentRepo,
    *,
    data_dir: Path,
    get_limits: Callable[[], AttachmentsConfig],
) -> APIRouter:
    """The §7 attachment pair. Mounted under ``/api/v1`` by ``app.main``;
    the POST rides the same CSRF gate as every non-safe method (§8.3)."""
    router = APIRouter()

    @router.post(
        "/threads/{thread_id}/attachments",
        response_model=AttachmentView,
        status_code=status.HTTP_201_CREATED,
    )
    async def stage_attachment(
        principal: AuthedPrincipal,
        thread_id: str,
        file: UploadFile = File(...),  # noqa: B008  — FastAPI's DI idiom
    ) -> AttachmentView:
        """Store one file into the caller's workspace and record it staged.

        Refusals: 404 unknown/foreign thread; 413 ``payload_too_large`` over
        ``attachments.max_file_bytes`` (counted while streaming, file
        removed); 400 ``invalid_request`` for an empty body. Every failure
        path leaves neither a row nor bytes behind.
        """
        thread = await threads.get(principal, thread_id)
        if thread is None:
            raise NotFoundError("thread not found")
        limits = get_limits()
        # Both path components are minted/normalized here, not trusted: the
        # thread id passed the DB's own id shape when it was created, and
        # user_id_segment re-proves it as *this* call's path segment.
        aid = str(new_id())
        safe_name = _safe_basename(file.filename or "file")
        relative = (
            f"{ATTACHMENTS_DIR_NAME}/{user_id_segment(thread.id)}/{aid}/{safe_name}"
        )
        paths = WorkspacePaths.for_user(data_dir, principal.user_id)

        digest = hashlib.sha256()
        total = 0
        head = b""
        fd = paths.open_for_write(relative)
        written = paths.lexical(relative)
        try:
            while True:
                chunk = await file.read(UPLOAD_CHUNK_BYTES)
                if not chunk:
                    break
                total += len(chunk)
                if total > limits.max_file_bytes:
                    raise PayloadTooLargeError(
                        "attachment exceeds the upload size limit",
                        details={
                            "field": "file",
                            "max_bytes": limits.max_file_bytes,
                            "given_bytes": total,
                        },
                    )
                if len(head) < _SNIFF_HEAD_BYTES:
                    head = (head + chunk)[:_SNIFF_HEAD_BYTES]
                digest.update(chunk)
                os.write(fd, chunk)
        except BaseException:
            os.close(fd)
            _discard(written)
            raise
        else:
            os.close(fd)

        if total == 0:
            _discard(written)
            raise InvalidRequestError("attachment is empty", details={"field": "file"})

        try:
            rec = await attachments.stage(
                principal,
                thread.id,
                display_name=_display_name(file.filename),
                media_type=_media_type(head, file.content_type),
                size=total,
                sha256=digest.hexdigest(),
                workdir_path=relative,
                attachment_id=aid,
            )
        except BaseException:
            # The row is the only thing that makes these bytes findable —
            # nothing recorded means nothing may stay.
            _discard(written)
            raise
        return _view(rec)

    @router.get("/threads/{thread_id}/attachments/{attachment_id}")
    async def read_attachment(
        principal: AuthedPrincipal, thread_id: str, attachment_id: str
    ) -> FileResponse:
        """The bytes, to their owner only. 404 is one shape: no thread, no
        row, foreign row, mismatched pair, and bytes the user since deleted
        all answer the same envelope (§8.2, and ADR-016's admitted
        mutability — the row follows the file)."""
        thread = await threads.get(principal, thread_id)
        if thread is None:
            raise NotFoundError("attachment not found")
        rec = await attachments.get(principal, attachment_id)
        if rec is None or rec.thread_id != thread.id:
            raise NotFoundError("attachment not found")
        paths = WorkspacePaths.for_user(data_dir, principal.user_id)
        try:
            target = paths.resolve(rec.workdir_path)
        except WorkspacePathError:
            raise NotFoundError("attachment not found") from None
        if not target.is_file():
            raise NotFoundError("attachment not found")
        return FileResponse(
            target,
            media_type=rec.media_type,
            filename=rec.display_name,
            content_disposition_type="attachment",
            # The bytes are a mutable private file (workspace semantics,
            # ADR-016): cacheable per-user, never shared, never assumed
            # stable — ETag/Last-Modified from stat still allow revalidation.
            headers={"Cache-Control": "private, no-cache"},
        )

    return router


def _discard(path: Path) -> None:
    """Best-effort removal of a half-written upload (file, then its private
    directory). Failures are swallowed: the caller is already propagating
    the real error, and a stray entry says so to the T14.4 reconciler."""
    try:
        os.unlink(path)
    except OSError:
        return
    try:
        os.rmdir(path.parent)
    except OSError:
        pass


__all__ = [
    "UPLOAD_CHUNK_BYTES",
    "AttachmentView",
    "build_router",
]
