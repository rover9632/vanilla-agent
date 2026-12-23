"""Workspace browse routes (§7, M17/T17.3–T17.6).

One per-user workspace directory (``<DATA_DIR>/workspaces/<user_id>/``,
bind-mounted at ``/work`` in the user's sandbox container — ADR-005/006)
gets a **read-only** HTTP surface: state, a lazy per-directory file list,
a preview triage, and raw bytes as downloads — plus the one destructive
verb (§7's reset). The whole design rests on two existing guarantees:

* **the path door is :mod:`app.workspace.paths`, unchanged.** Every read
  resolves through ``WorkspacePaths.resolve`` (realpath containment);
  nothing here concatenates a ``Path`` from caller input, and no response
  ever echoes a host location (§8.6 — the caller's own relative spelling
  is the only path text that comes back).
* **identity is the principal, always.** There is no ``user_id`` query
  parameter to forge; the workspace root derives from
  ``principal.user_id`` alone, so cross-user reads are structurally
  impossible rather than filtered (§8.2).

The status surface reports the sandbox from the **live seam**, not the
DB ``workspace`` row: nothing writes that row today (provisioning is
lazy in the sandbox layer), so reading it would be reading a lie. Image,
network mode, and the TTL/idle numbers are *deployment configuration* —
they come from the live config snapshot per-request (a SIGHUP moves
them for the next call, same posture as the attachments limits), while
presence comes from the substrate. A deployment that declared
``SANDBOX_MODE=off`` and one whose docker daemon went missing both
answer 200 with an honest ``sandbox`` value; neither 500s, because the
file list needs no container at all (ADR-006).

``GET /file`` deliberately has **no ``response_model``**: it streams
bytes, and the codegen completeness guard (test_typescript_codegen)
skips exactly those routes.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import os
import posixpath
import stat
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, Literal

from fastapi import APIRouter, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.auth.deps import AuthedPrincipal
from app.config.schema import NetworkMode, SandboxConfig
from app.core.errors import InvalidRequestError, NotFoundError, PayloadTooLargeError
from app.sandbox.base import Sandbox, SandboxError, resolve_sandbox_image
from app.workspace.attachments import ATTACHMENTS_DIR_NAME
from app.workspace.media import (
    OCTET_STREAM,
    SNIFF_HEAD_BYTES,
    guess_media_type,
    sniff_image_media_type,
)
from app.workspace.paths import WorkspacePathError, WorkspacePaths

log = logging.getLogger("app.api.workspaces")


class WorkspaceStateView(BaseModel):
    """The §7 status shape: substrate facts + deployment posture.

    ``sandbox`` is the union of every answer the seam can give plus the
    wiring states: ``disabled`` (no seam in this process — declared or
    downgraded), ``unknown`` (a seam exists but the substrate refused —
    the *message* stays in the service log, never in the body), and the
    container's own ``absent``/``running``/``stopped``. ``root_exists``
    is a pure read: visiting this page never provisions the directory.
    """

    sandbox: Literal["disabled", "absent", "running", "stopped", "unknown"]
    #: Config-resolved image reference (display only — which image *new*
    #: containers get; existing ones may predate a reload, docs/sandbox.md §5).
    image: str
    network_mode: str
    #: Only ever set when a container exists; a display handle, never parsed.
    container_ref: str | None = None
    idle_ttl_s: float
    max_live_containers: int
    root_exists: bool


class WorkspaceFileEntry(BaseModel):
    """One directory entry, as the door sees it.

    ``path`` is the workspace-relative posix path (the same spelling a
    later ``/preview``/``/file`` call takes); ``name`` is the single
    segment as on disk — dotfiles included, because this is the user's
    own directory and hiding files the agent names would break the
    page's purpose. ``size`` is lstat (never follow: the *link's* bytes
    are not what a symlink entry means) and ``None`` for dirs/unreadable
    ones; ``mtime`` is ISO-8601 UTC, ``None`` only if stat itself lost a
    race. The symlink's *target* is deliberately absent — a target can
    name a host location (§8.6).
    """

    name: str
    path: str
    kind: Literal["dir", "file", "symlink", "other"]
    size: int | None
    mtime: str | None


class WorkspaceFilePage(BaseModel):
    """One page of one directory (T17.4's lazy-expansion unit).

    Paging is per-directory keyset, not a recursive fold: a whole tree in
    one response is unbounded on a ``node_modules`` workspace, and eager
    recursion re-implements what lazy expansion gets for free. A full
    page yields a cursor and a short page never does — the same stop
    contract as ``GET /threads`` (the client walking to the end sees one
    empty page and quits; there is no ``has_more`` to interpret).
    """

    path: str
    entries: list[WorkspaceFileEntry]
    next_cursor: str | None


#: Listing bounds are code constants, not config (§10's rule: relaxing
#: one is a reviewed change, not a deploy knob — same posture as
#: ``tools/builtin/fs.py``'s LIST_MAX_ENTRIES).
LIST_DEFAULT_PAGE: Final = 100
LIST_MAX_PAGE: Final = 200

#: The text-preview budget. Oversized *text candidates* answer 413, never
#: a truncated lie (a user cannot distinguish "the whole file" from "half
#: of it"); images are exempt because their bytes stream via ``/file``
#: with constant server memory.
PREVIEW_TEXT_MAX_BYTES: Final = 512 * 1024

#: Reset's keep-list: the top-level ``attachments/`` directory survives
#: (ADR-016 gives the AttachmentHousekeeper sole authorship of attachment
#: lifecycle, and message history re-reads those bytes every turn —
#: wiping them here would rot downloads and replays while the rows go on
#: claiming they exist). Depth cap bounds one adversarial symlink-loop
#: shape no real workspace tree needs.
RESET_KEEP: Final = frozenset({ATTACHMENTS_DIR_NAME})
RESET_MAX_DEPTH: Final = 64


class WorkspaceResetView(BaseModel):
    """The reset report: what the sweep removed, what became of the
    container, what is deliberately kept.

    ``removed_entries`` counts successful removals only — an entry the
    agent deleted concurrently is not a failure, and one we could not
    unlink (permission weirdness on our own tree) is logged, not
    lied about. ``container`` mirrors the §7 status vocabulary minus
    ``running``/``stopped`` (post-stop those read ``absent``); a docker
    outage yields ``unknown`` **while the file sweep still ran** — the
    wipe must not depend on the substrate answering.
    """

    removed_entries: int
    container: Literal["disabled", "stopped", "absent", "unknown"]
    kept: list[str]


def _wipe_tree(path: Path, depth: int) -> int:
    """Remove everything under *path* (never the directory itself),
    recursing at most ``RESET_MAX_DEPTH``. No component traversed is a
    symlink — links are unlinked at the entry, never followed — so the
    lexical path equals the real path at every step: containment is by
    construction, the same doctrine as ``resolve_entry_within``.
    """
    removed = 0
    try:
        entries = list(os.scandir(path))
    except FileNotFoundError:
        return 0
    except OSError as exc:
        log.warning(
            "workspace wipe could not scan (errno %s)", getattr(exc, "errno", None)
        )
        return 0
    for entry in entries:
        removed += _remove_entry(entry, depth)
    return removed


def _remove_entry(entry: os.DirEntry[str], depth: int) -> int:
    try:
        if entry.is_symlink():
            # The LINK is the entry the user owns; its target — inside or
            # out — is not theirs to delete by naming the link. os.unlink
            # never follows the final component.
            os.unlink(entry.path)
            return 1
        if entry.is_dir(follow_symlinks=False):
            if depth >= RESET_MAX_DEPTH:
                # Bounded: leave the subtree (counted 0) rather than risk
                # a stack runaway on a pathological tree.
                log.warning("workspace wipe hit the depth cap")
                return 0
            inner = _wipe_tree(Path(entry.path), depth + 1)
            # rmdir only succeeds once the inner sweep emptied it; a
            # surviving protected/failed entry keeps the dir alive and
            # the OSError below records the miss.
            os.rmdir(entry.path)
            return inner + 1
        os.unlink(entry.path)
        return 1
    except FileNotFoundError:
        return 0  # raced with the agent's own delete: not a failure
    except OSError as exc:
        log.warning(
            "workspace wipe left an entry (errno %s)", getattr(exc, "errno", None)
        )
        return 0


def _wipe_dir_except(root: Path, keep: frozenset[str]) -> int:
    """Top level: skip ``keep`` names, remove the rest (recursively).
    A missing root (never provisioned) is a no-op success."""
    if not root.is_dir():
        return 0
    removed = 0
    try:
        entries = list(os.scandir(root))
    except OSError as exc:
        log.warning(
            "workspace wipe could not scan the root (errno %s)",
            getattr(exc, "errno", None),
        )
        return 0
    for entry in entries:
        if entry.name in keep:
            continue
        removed += _remove_entry(entry, 1)
    return removed


class WorkspacePreview(BaseModel):
    """Triage of one file's bytes for the browse page.

    ``kind`` is decided by evidence, not by the name: magic bytes make
    an ``image`` (same table as uploads — one author), a NUL in the head
    or a failed UTF-8 decode makes ``binary``, and everything else is
    ``text`` (returned whole or the request 413s). ``media_type`` is a
    display label — for proven text with an unlisted name it says
    ``text/plain`` (the bytes outrank the name once kind is settled);
    no label here authorizes inline rendering (``/file`` is always an
    attachment, and this route carries no HTML path at all).
    """

    path: str
    kind: Literal["text", "image", "binary"]
    media_type: str
    size: int
    mtime: str | None
    text: str | None


#: Grouping the UI reads as a file manager does — folders first, links
#: beside them, plain files after. ``other`` (fifos, sockets — tampering
#: or a crash's residue) sorts last and renders as unpreviewable.
#: Mirrors what ``fs.py``'s ``list_dir`` presents; the two stay honest
#: about the same bytes because both derive kind from lstat alone.
_KIND_ORDER: Final = {"dir": 0, "symlink": 1, "file": 2, "other": 3}


def _entry_kind(entry: os.DirEntry[str]) -> str:
    # is_symlink FIRST: a link to a directory is a symlink entry, not a
    # dir — following it is what the containment door refuses to do
    # silently, and the tree UI shows the distinction.
    if entry.is_symlink():
        return "symlink"
    if entry.is_dir(follow_symlinks=False):
        return "dir"
    if entry.is_file(follow_symlinks=False):
        return "file"
    return "other"


def _sort_key(kind: str, name: str) -> tuple[int, str, str]:
    """Groups by kind, then case-insensitive name, exact name as the
    tiebreak so the order is total (two names differing only in case
    must not page arbitrarily)."""
    return (_KIND_ORDER[kind], name.lower(), name)


def _encode_cursor(kind: str, name: str) -> str:
    # NUL-delimited, not "|": a filename may legally contain "|", and a
    # split on it would silently land the walk in the wrong place.
    raw = f"{_KIND_ORDER[kind]}\x00{name.lower()}\x00{name}".encode()
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str) -> tuple[int, str, str]:
    """Inverse, with a refusal instead of a guess (threads.py's rule: a
    silently-restarting walk shows duplicates no client can explain)."""
    padded = cursor + "=" * (-len(cursor) % 4)
    try:
        decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
    except (ValueError, UnicodeDecodeError, binascii.Error) as exc:
        raise InvalidRequestError(
            "cursor is not valid", details={"field": "cursor"}
        ) from exc
    parts = decoded.split("\x00", 2)
    if len(parts) != 3 or not parts[2]:
        raise InvalidRequestError("cursor is not valid", details={"field": "cursor"})
    try:
        order = int(parts[0])
    except ValueError as exc:
        raise InvalidRequestError(
            "cursor is not valid", details={"field": "cursor"}
        ) from exc
    if order not in _KIND_ORDER.values():
        raise InvalidRequestError("cursor is not valid", details={"field": "cursor"})
    return order, parts[1], parts[2]


def _iso_mtime(st: os.stat_result) -> str:
    return datetime.fromtimestamp(st.st_mtime, tz=UTC).isoformat()


def _read_head(resolved: Path) -> bytes:
    """Blocking read of the sniff head (called via ``asyncio.to_thread``
    — the repo's disk-in-thread shape, same as ``fs.py``/``artifacts.py``;
    ASYNC230 keeps the event loop honest)."""
    with open(resolved, "rb") as fh:
        return fh.read(SNIFF_HEAD_BYTES)


def _read_preview_payload(resolved: Path) -> tuple[bytes, bytes | None]:
    """``(head, body)`` from one thread hop. ``body`` is ``None`` when the
    head alone decides the kind (image, or NUL-bearing) — a multi-megabyte
    binary then costs 32 bytes, never a buffer. When read, ``body`` holds
    cap+1 bytes so "over budget" is decided by real bytes, not a stat a
    concurrent writer may have outdated."""
    with open(resolved, "rb") as fh:
        head = fh.read(SNIFF_HEAD_BYTES)
        if sniff_image_media_type(head) is not None or b"\x00" in head:
            return head, None
        return head, head + fh.read(PREVIEW_TEXT_MAX_BYTES - len(head) + 1)


def _file_target(ws: WorkspacePaths, raw: str) -> tuple[str, Path, os.stat_result]:
    """Door + shape gate for the routes that name exactly one FILE.

    One spelling, one containment: normalize, ``resolve`` (realpath — a
    link to an inside file reads its target, the same semantics the fs
    tool's ``read_file`` has through this door), then prove the result is
    a **regular file**. The S_ISREG check is not pedantry: without it a
    fifo or a socket under ``path`` would make ``open()`` wait for a
    writer that may never come — a hung request is a denial the 400
    refuses to be. Missing/malformed/escaping stay in the uniform-404
    family; a directory is the caller's shape mistake (400).
    """
    rel = posixpath.normpath(raw) if raw.strip() else "."
    try:
        resolved = ws.resolve(rel)
    except WorkspacePathError:
        raise NotFoundError(
            "workspace file not found", details={"field": "path"}
        ) from None
    try:
        st = resolved.lstat()
    except FileNotFoundError:
        raise NotFoundError(
            "workspace file not found", details={"field": "path"}
        ) from None
    except OSError as exc:
        log.warning(
            "workspace file stat failed (errno %s)", getattr(exc, "errno", None)
        )
        raise NotFoundError(
            "workspace file not found", details={"field": "path"}
        ) from None
    if not stat.S_ISREG(st.st_mode):
        raise InvalidRequestError(
            "path is not a regular file", details={"field": "path"}
        )
    return rel, resolved, st


def build_router(
    *,
    data_dir: Path,
    get_sandbox: Callable[[], Sandbox | None],
    get_limits: Callable[[], SandboxConfig],
) -> APIRouter:
    """The §7 workspace pair (this slice: status; files/preview/file/reset
    join as T17.4–T17.6 land). Mounted under ``/api/v1`` by ``app.main``;
    the reads are cookie-authed like every route, the POSTs ride the CSRF
    gate (§8.3). ``get_limits``/``get_sandbox`` are live-read per request —
    the attachments ``get_limits`` pattern — so a reload moves the posture
    for the next call and tests can inject a seam double."""
    router = APIRouter()

    @router.get("/workspaces/current", response_model=WorkspaceStateView)
    async def workspace_state(
        principal: AuthedPrincipal,
    ) -> WorkspaceStateView:
        cfg = get_limits()
        # ensure=False: a status read never has write effects (§8.11's
        # zero-config-write discipline, applied to the workspace tree).
        paths = WorkspacePaths.for_user(data_dir, principal.user_id, ensure=False)
        image, _source = resolve_sandbox_image(cfg.image_tag)
        view_config = {
            "image": image,
            "network_mode": NetworkMode(cfg.network_mode).value,
            "idle_ttl_s": cfg.idle_ttl_s,
            "max_live_containers": cfg.max_live_containers,
        }
        sandbox = get_sandbox()
        if sandbox is None:
            return WorkspaceStateView(
                sandbox="disabled",
                root_exists=paths.root.is_dir(),
                **view_config,
            )
        try:
            state = await sandbox.state(paths)
        except SandboxError:
            # Substrate unreachable: a degraded *view*, not a failed
            # request — docker's stderr belongs in the service log (the
            # §7 sanitization rule), and the file list below still works.
            return WorkspaceStateView(
                sandbox="unknown",
                root_exists=paths.root.is_dir(),
                **view_config,
            )
        return WorkspaceStateView(
            sandbox=state.state,
            container_ref=state.container_ref,
            root_exists=paths.root.is_dir(),
            **view_config,
        )

    @router.get("/workspaces/current/files", response_model=WorkspaceFilePage)
    async def list_files(
        principal: AuthedPrincipal,
        path: str = Query(".", description="workspace-relative directory"),
        limit: int = Query(
            LIST_DEFAULT_PAGE, ge=1, le=LIST_MAX_PAGE, description="entries per page"
        ),
        cursor: str | None = None,
    ) -> WorkspaceFilePage:
        """One directory, lazily. The door is the fs tool's own
        ``list_dir`` call — ``resolve(include_root=True)`` — so "what the
        agent lists" and "what the user sees" are one containment, not
        two reviews of similar code.

        Refusals collapse on purpose: malformed spelling, an escape, and
        a missing directory all answer the same 404 (§8.2 — a difference
        here is an oracle over what exists); naming a *file* is a shape
        mistake and says so as 400. ``path="."`` on a never-provisioned
        workspace is not an error at all: an empty page (the status
        route already told the client ``root_exists``).
        """
        ws = WorkspacePaths.for_user(data_dir, principal.user_id, ensure=False)
        # Normalize the caller's spelling once, before the door: the echo
        # field and every child path derive from the canonical form, so
        # "./notes" and "notes/" cannot fork the UI's map keys. normpath
        # cannot manufacture an escape that the raw form lacked — an
        # escaping "../.." still reads as one to resolve().
        rel = posixpath.normpath(path) if path.strip() else "."
        # Decode the cursor BEFORE any early return: a bad cursor is a
        # client bug worth reporting even on an empty directory — a 200
        # here would make a truncated URL silently restart a walk the
        # caller believes is continuing (threads.py's rule, same failure
        # shape it prevents).
        after = _decode_cursor(cursor) if cursor else None
        try:
            resolved = ws.resolve(rel, include_root=True)
        except WorkspacePathError:
            # One fixed message for all three refusal causes; even the
            # caller's spelling is omitted — the 404 envelope carries the
            # field name, not its value, so nothing here echoes a path
            # the door refused.
            raise NotFoundError(
                "workspace path not found", details={"field": "path"}
            ) from None
        if rel == "." and not resolved.exists():
            return WorkspaceFilePage(path=".", entries=[], next_cursor=None)
        try:
            # Missing joins the uniform-404 family (escape/malformed/
            # absent are indistinguishable, §8.2); naming an *existing*
            # non-directory is a shape mistake and says so as 400. Both
            # are the user's own bytes — there is no oracle to hide.
            if not resolved.exists():
                raise NotFoundError(
                    "workspace path not found", details={"field": "path"}
                )
            if not resolved.is_dir():
                raise InvalidRequestError(
                    "path is not a directory",
                    details={"field": "path"},
                )
            scanned = list(os.scandir(resolved))
        except FileNotFoundError:
            # resolve() passed, then the race lost: same 404 shape.
            raise NotFoundError(
                "workspace path not found", details={"field": "path"}
            ) from None
        except OSError as exc:
            # Ours-by-construction directories (0o700, this uid) should
            # not reach here; when they do, the errno belongs in the log,
            # never in the body (§8.6).
            log.warning(
                "workspace list failed on an os error (errno %s)",
                getattr(exc, "errno", None),
            )
            raise NotFoundError(
                "workspace path not found", details={"field": "path"}
            ) from None
        entries: list[WorkspaceFileEntry] = []
        for scanned_entry in scanned:
            kind = _entry_kind(scanned_entry)
            try:
                st = scanned_entry.stat(follow_symlinks=False)
            except OSError:
                st = None
            entries.append(
                WorkspaceFileEntry(
                    name=scanned_entry.name,
                    path=(
                        scanned_entry.name
                        if rel == "."
                        else f"{rel}/{scanned_entry.name}"
                    ),
                    kind=kind,  # type: ignore[arg-type]  # _KIND_ORDER keys == the Literal
                    size=st.st_size if st is not None and kind != "dir" else None,
                    mtime=_iso_mtime(st) if st is not None else None,
                )
            )
        entries.sort(key=lambda e: _sort_key(e.kind, e.name))
        if after is not None:
            entries = [e for e in entries if _sort_key(e.kind, e.name) > after]
        window = entries[:limit]
        # Full page -> cursor (even at an exact boundary: the walk ends
        # on one empty page — the threads.py contract, one rule to
        # learn instead of two).
        next_cursor = (
            _encode_cursor(window[-1].kind, window[-1].name)
            if len(window) == limit
            else None
        )
        return WorkspaceFilePage(path=rel, entries=window, next_cursor=next_cursor)

    @router.get("/workspaces/current/preview", response_model=WorkspacePreview)
    async def preview_file(
        principal: AuthedPrincipal,
        path: str = Query(..., description="workspace-relative file"),
    ) -> WorkspacePreview:
        """Triage one file for the pane: image (magic), binary (NUL /
        undecodable), or text (whole, or 413). The read order matters:
        sniff head → NUL check → capped full read, so a multi-megabyte
        binary with a printable head never costs a decode and an
        oversized text candidate never costs the full buffer.
        """
        ws = WorkspacePaths.for_user(data_dir, principal.user_id, ensure=False)
        rel, resolved, st = _file_target(ws, path)
        name = posixpath.basename(rel)
        try:
            head, blob = await asyncio.to_thread(_read_preview_payload, resolved)
        except FileNotFoundError:
            # resolve passed, then the race won: uniform 404.
            raise NotFoundError(
                "workspace file not found", details={"field": "path"}
            ) from None
        image = sniff_image_media_type(head)
        if image is not None:
            return WorkspacePreview(
                path=rel,
                kind="image",
                media_type=image,
                size=st.st_size,
                mtime=_iso_mtime(st),
                text=None,
            )
        if blob is None:
            # NUL in the head — the payload reader short-circuited so a
            # multi-megabyte binary costs 32 bytes, never a buffer.
            return WorkspacePreview(
                path=rel,
                kind="binary",
                media_type=guess_media_type(name),
                size=st.st_size,
                mtime=_iso_mtime(st),
                text=None,
            )
        if len(blob) > PREVIEW_TEXT_MAX_BYTES:
            raise PayloadTooLargeError(
                "file too large to preview",
                details={
                    "field": "path",
                    "max_bytes": PREVIEW_TEXT_MAX_BYTES,
                    "size": max(st.st_size, len(blob)),
                },
            )
        try:
            text = blob.decode("utf-8-sig")  # BOM stripped, strict decode
        except UnicodeDecodeError:
            return WorkspacePreview(
                path=rel,
                kind="binary",
                media_type=guess_media_type(name),
                size=st.st_size,
                mtime=_iso_mtime(st),
                text=None,
            )
        media_type = guess_media_type(name)
        if media_type == OCTET_STREAM:
            # Proven text with a name that proves nothing: say so.
            media_type = "text/plain"
        return WorkspacePreview(
            path=rel,
            kind="text",
            media_type=media_type,
            size=st.st_size,
            mtime=_iso_mtime(st),
            text=text,
        )

    @router.get("/workspaces/current/file")
    async def download_file(
        principal: AuthedPrincipal,
        path: str = Query(..., description="workspace-relative file"),
    ) -> FileResponse:
        """Raw bytes as a download. No ``response_model`` on purpose
        (streaming route; the codegen completeness guard skips exactly
        these).

        ``Content-Disposition: attachment`` is **unconditional** — for
        images and text too: the response rides the API origin with the
        session cookie present, so an ``.html``/``.svg`` rendered inline
        would be stored XSS on our own origin (§8.6's audience rule).
        ``<img src>`` consumes attachment-disposition bytes fine (the
        ``attachmentUrl()`` frontend precedent), which is what keeps this
        safe for previews without an ``inline`` mode to guard.
        """
        ws = WorkspacePaths.for_user(data_dir, principal.user_id, ensure=False)
        rel, resolved, _st = _file_target(ws, path)
        name = posixpath.basename(rel) or "file"
        try:
            head = await asyncio.to_thread(_read_head, resolved)
        except FileNotFoundError:
            raise NotFoundError(
                "workspace file not found", details={"field": "path"}
            ) from None
        media_type = sniff_image_media_type(head) or guess_media_type(name)
        return FileResponse(
            resolved,
            media_type=media_type,
            filename=name,
            content_disposition_type="attachment",
            # Same cache posture as the attachment route: mutable private
            # bytes, per-user, never shared; ETag/Last-Modified from stat
            # still allow revalidation.
            headers={
                "Cache-Control": "private, no-cache",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @router.post("/workspaces/current/reset", response_model=WorkspaceResetView)
    async def reset_workspace(principal: AuthedPrincipal) -> WorkspaceResetView:
        """§7's reset: stop the container, then wipe the workspace files
        — keeping the top-level ``attachments/`` (rows and bytes alike,
        the housekeeper's exclusive territory per ADR-016) and writing no
        DB rows. 200 always, idempotent: a second reset over an emptied
        root reports ``removed_entries=0``.

        Ordering is a decision: stop FIRST (a live container's shell
        could otherwise re-create files mid-wipe — and a run this needs
        no coordination point for: the container is gone and the idle TTL
        was never the guard), and a substrate failure never blocks the
        file sweep — ``container=unknown`` reports that honestly while
        the bytes are still swept. A concurrently-running host-side fs
        tool CAN re-create entries after the wipe; that is the documented
        limit of what this page resets (the run surface is cancel's job),
        not a race to paper over here.

        The POST rides the CSRF middleware like every unsafe method
        (§8.3); it joins the pinned write surface in
        ``test_permissions_grants.WRITE_ROUTES`` — a runtime-facts write
        with no word of grant/permission/rule in it, same reading as the
        staged-upload entry.
        """
        ws = WorkspacePaths.for_user(data_dir, principal.user_id, ensure=False)
        container: Literal["disabled", "stopped", "absent", "unknown"] = "disabled"
        sandbox = get_sandbox()
        if sandbox is not None:
            try:
                existing = await sandbox.state(ws)
                await sandbox.stop(ws)
                container = "absent" if existing.state == "absent" else "stopped"
            except SandboxError:
                # Substrate down: nothing to stop, but the sweep below
                # does not depend on docker (and the next boot's
                # reconcile adopts-or-reaps whatever comes back).
                container = "unknown"
        removed = await asyncio.to_thread(_wipe_dir_except, ws.root, RESET_KEEP)
        return WorkspaceResetView(
            removed_entries=removed, container=container, kept=sorted(RESET_KEEP)
        )

    return router
