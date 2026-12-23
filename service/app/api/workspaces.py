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

import base64
import binascii
import logging
import os
import posixpath
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel

from app.auth.deps import AuthedPrincipal
from app.config.schema import NetworkMode, SandboxConfig
from app.core.errors import InvalidRequestError, NotFoundError
from app.sandbox.base import Sandbox, SandboxError, resolve_sandbox_image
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
                    mtime=(
                        datetime.fromtimestamp(st.st_mtime, tz=UTC).isoformat()
                        if st is not None
                        else None
                    ),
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

    return router
