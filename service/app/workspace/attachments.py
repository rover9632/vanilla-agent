"""Attachment maintenance (docs/plan.md T14.4, ADR-016).

Two reclaim jobs, one sweep, because they are the two halves of the same
promise — *an upload without a future eventually leaves no bytes behind*:

1. **TTL expiry** (row-driven): ``AttachmentRepo.discard_expired`` claims
   staged rows older than ``attachments.staged_ttl_s`` (CAS, absorbing), and
   the sweep then deletes the file and its private directory. Row first,
   bytes second — a discarded row whose delete failed is retried by pass 2
   below, so the order never strands a file.
2. **Orphan reconciliation** (directory-driven): the workspace is scanned
   for ``attachments/<thread>/<id>/`` directories with no claimable row.
   That covers the crash windows T14.3 cannot roll back from inside (bytes
   landed, process died before the row) *and* the user-deletion cascade
   (deleting a user erases attachment rows; the workspace directory does
   not vanish by itself). A directory counts as orphaned when its id has
   **no row at all** and its newest content is older than the TTL — the
   freshness guard is what keeps a live upload (file written, row not yet
   committed, milliseconds apart) from being eaten mid-flight.

Like the sandbox housekeeping (whose loop shape this mirrors: start after
boot, sleep-first interval loop, errors logged not raised, stop cancels):
the interval is derived from the TTL, never equal to it, so overshoot is
bounded by one interval. The boot pass runs synchronously in the lifespan
before the first request is served — cheap (a directory walk over files the
same deployment just rebooted past) and it means an abandoned upload from
the *previous* process is gone before any user can be charged storage
twice.

Nothing here deletes ``consumed`` attachments: their rows are the manifest
T14.7 re-renders and their files are workspace content the user owns —
deleting either would rewrite conversation history (ADR-016's admitted
"files follow edits" rule cuts both ways).
"""

from __future__ import annotations

import asyncio
import os
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Final

from app.core import clock as clock_mod
from app.core.logging import get_logger
from app.db.attachments import (
    ATTACHMENT_CONSUMED,
    ATTACHMENT_DISCARDED,
    ATTACHMENT_STAGED,
    AttachmentRepo,
)
from app.workspace.paths import WORKSPACES_DIR_NAME

_logger = get_logger("vanilla.attachments")

#: Directory under a user's workspace root that holds every staged/uploaded
#: attachment. **Layout author**: the upload endpoint (T14.3) composes paths
#: through it and this module walks it — one spelling, no drift.
ATTACHMENTS_DIR_NAME: Final = "attachments"

#: Sweep interval bounds (``min(ttl/2, MAX)`` floored at MIN): a TTL of days
#: must not mean a once-a-day in-process timer, and a sub-second loop has no
#: work to find. Same "overshoot ≤ one interval" logic as the sandbox.
MIN_SWEEP_INTERVAL_S: Final = 60.0
MAX_SWEEP_INTERVAL_S: Final = 3600.0


def attachment_area(root: Path) -> Path:
    """One user workspace's attachment area (``<root>/attachments``)."""
    return root / ATTACHMENTS_DIR_NAME


@dataclass(frozen=True)
class SweepReport:
    """Counts for one sweep. Kept to facts the caller can log, not paths:
    an orphan's directory name embeds a user id (§8.6 says nothing host-side
    reaches a log line beyond what the logger already redacts)."""

    expired: int = 0  # staged rows CAS'd to discarded
    bytes_removed: int = 0  # files removed or proven absent (row- or orphan-driven)
    orphans_removed: int = 0  # whole directories with no claimable row
    errors: int = 0  # filesystem failures (logged, never raised)


def _newest_mtime(path: Path) -> float:
    """Directory mtime or the newest first-entry mtime, whichever later.

    A half-written directory can carry an older directory-mtime than its
    content (create dir, write file updates the *file* mostly), and the
    freshness guard must never fire early on evidence older than the bytes.
    """
    newest = path.stat().st_mtime
    try:
        for entry in path.iterdir():
            newest = max(newest, entry.stat(follow_symlinks=False).st_mtime)
    except OSError:
        return newest
    return newest


def _remove_upload(target: Path) -> bool:
    """Unlink the file and rmdir its private directory; ``False`` on any
    real failure. Absence is success (the user deleted it, or a previous
    pass raced here)."""
    try:
        os.unlink(target)
    except FileNotFoundError:
        pass
    except OSError:
        return False
    try:
        target.parent.rmdir()
    except OSError:
        # Non-empty or vanished: not an error worth claiming — either other
        # content exists (then the id has a row and this was not our call to
        # make) or the tree is already gone.
        pass
    return True


class AttachmentHousekeeper:
    """One process's attachment reclaim. Built in the lifespan (it needs the
    DB, DATA_DIR and the live snapshot's TTL — three generations of owner),
    swept once at boot and then on an interval."""

    def __init__(
        self,
        *,
        data_dir: Path,
        repo: AttachmentRepo,
        get_ttl_s: Callable[[], float],
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self._data_dir = data_dir
        self._repo = repo
        self._get_ttl_s = get_ttl_s
        # Injectable so a test can drive the loop without wall-clock waits;
        # production is plain asyncio.sleep (the sandbox note about
        # FakeClock-spinning loops applies verbatim here).
        self._sleep = sleep if sleep is not None else asyncio.sleep
        self._task: asyncio.Task[None] | None = None

    async def sweep(self) -> SweepReport:
        """One full reclaim pass. Never raises for filesystem trouble —
        a disk hiccup must not kill the loop or the boot; it reports counts
        and logs each error."""
        ttl_s = self._get_ttl_s()
        cutoff = (clock_mod.now() - timedelta(seconds=ttl_s)).isoformat()

        expired = 0
        bytes_removed = 0
        errors = 0

        # Pass 1: row-driven TTL expiry. The CAS decides *which* rows are
        # ours to delete bytes for (rowcount==1), so a consume that raced the
        # sweep keeps its file.
        for rec in await self._repo.discard_expired(cutoff):
            expired += 1
            target = (
                self._data_dir / WORKSPACES_DIR_NAME / rec.user_id / rec.workdir_path
            )
            if _remove_upload(target):
                bytes_removed += 1
            else:
                errors += 1
                _logger.warning("attachment bytes not reclaimed: %s", rec.id)

        # Pass 2: directory-driven reconciliation.
        orphans = 0
        statuses = await self._repo.statuses_by_id()
        workspaces = self._data_dir / WORKSPACES_DIR_NAME
        if workspaces.is_dir():
            for user_dir in workspaces.iterdir():
                area = attachment_area(user_dir)
                if not area.is_dir():
                    continue
                for thread_dir in area.iterdir():
                    if not thread_dir.is_dir():
                        continue
                    for id_dir in thread_dir.iterdir():
                        status = statuses.get(id_dir.name)
                        if status in (ATTACHMENT_STAGED, ATTACHMENT_CONSUMED):
                            continue  # live rows, somebody's bytes
                        if not id_dir.is_dir():
                            continue
                        if status != ATTACHMENT_DISCARDED:
                            # No row at all: only an *aged* orphan is claimed
                            # (the in-flight-upload guard). A discarded row is
                            # always claimed — it already waited its TTL.
                            try:
                                if _newest_mtime(id_dir) > _cutoff_epoch(cutoff):
                                    continue
                            except OSError:
                                continue  # vanished mid-walk
                        try:
                            shutil.rmtree(id_dir)
                            orphans += 1
                        except OSError as exc:
                            errors += 1
                            _logger.warning("attachment orphan not reclaimed: %s", exc)
                    _rmdir_if_empty(thread_dir)
                _rmdir_if_empty(area)

        return SweepReport(
            expired=expired,
            bytes_removed=bytes_removed,
            orphans_removed=orphans,
            errors=errors,
        )

    def start_housekeeping(self) -> None:
        """Begin the periodic loop (called once from the lifespan, after the
        boot sweep; idempotent like the sandbox's)."""
        if self._task is not None:
            return
        interval = max(
            MIN_SWEEP_INTERVAL_S, min(self._get_ttl_s() / 2, MAX_SWEEP_INTERVAL_S)
        )

        async def loop() -> None:
            while True:
                await self._sleep(interval)
                try:
                    await self.sweep()
                except OSError as exc:
                    _logger.warning("attachment housekeeping: %s", exc)

        self._task = asyncio.get_running_loop().create_task(loop())

    async def stop_housekeeping(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        self._task = None

    @property
    def housekeeping_running(self) -> bool:
        return self._task is not None


def _cutoff_epoch(cutoff_iso: str) -> float:
    return datetime.fromisoformat(cutoff_iso).timestamp()


def _rmdir_if_empty(path: Path) -> None:
    """Collapse a directory we just emptied. Failure (still non-empty, or
    raced away) is normal and silent: this is tidiness, never a guarantee."""
    try:
        path.rmdir()
    except OSError:
        pass


__all__ = [
    "ATTACHMENTS_DIR_NAME",
    "AttachmentHousekeeper",
    "SweepReport",
    "attachment_area",
]
