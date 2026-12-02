"""Host-side path safety for per-user workspaces (docs/plan.md T3.5, §8.4/ADR-006).

The whole job of this module is one invariant: **a resolved path a user names
never refers to bytes outside that user's workspace directory.** Everything
else here exists to make that a property of the code rather than of caller
discipline, because the file tools (T6.5) operate the bind-mounted directory on
the host (ADR-006) and run in the service process — a path that escapes here is
a cross-user or host read/write, not merely a wrong answer.

Layout (§11): ``<DATA_DIR>/workspaces/<user_id>/``. The directory is created
``0o700`` (owner-only): the host account that runs the service is the only one
that touches these bytes, and the per-user *sub*directory mode is what stops a
future process running as a different uid from reading a neighbour's workspace.
The isolation between users, though, is the path scoping below, not Unix modes
(the service is one OS user — §8.4's residual-risks note says so plainly).

Two layers of defense, and they are deliberately *not* the same check:

1. **realpath containment** (:func:`resolve_within`). The candidate is resolved
   through every symlink that currently exists and must land inside the
   resolved root. This rejects ``../..`` traversal *and* a symlink pointing
   outside — both are just "the real location escaped the root", so neither a
   lexical ``..`` nor an ``ln -s /etc`` gets special-cased. A ``..`` that stays
   inside (``a/../b``) is *allowed*: the containment is about the resolved
   result, not about which tokens appear (the chosen policy — relying on the
   real topology rather than a token blacklist that a moving directory could
   defeat in the other direction).
2. **Never follow the final component on write.** Containment is a check; the
   kernel is the guarantee at the moment of the operation. Two spellings, one
   policy: :meth:`WorkspacePaths.open_for_write` opens the **lexical** name with
   ``O_NOFOLLOW`` (``ELOOP`` → refused), and
   :meth:`WorkspacePaths.atomic_write_bytes` writes a fresh ``O_EXCL`` temp file
   and ``os.replace``s it into place — a rename never follows the target, so the
   bytes of a linked file can be reached by neither path. Both close the gap
   between the check and the write (TOCTOU: an attacker who can create a link
   inside the workspace between our realpath and our operation), and both refuse
   to write *through* even an inside-pointing symlink. That strictness is the
   point of "O_NOFOLLOW 写入": a write target that is a link is refused, not
   followed.

Three path notions, because three different operations need proving:

- :func:`resolve_within` — **target** containment (realpath through every link
  that exists). What a read is allowed to see, and what a write may not
  silently redirect.
- :func:`resolve_entry_within` — **directory-entry** containment (the parent is
  proven inside, the final component is not followed). Rename and remove act on
  the entry, so a link whose target is elsewhere is still theirs to move: not
  following it is what keeps the operation inside.
- :meth:`WorkspacePaths.atomic_write_bytes` — containment, then a link check,
  then ``tmp + os.replace`` so a crash cannot leave half a file.

What is **not** here, on purpose:

- *encoding, offsets/limits, diffs, line numbers* — that is the file tool
  (T6.5), which reads and writes through the three primitives above and never
  opens a path it did not get from them.
- *the `workspace` DB row and container lifecycle* — §6 / T6.4. ``root_path`` is
  stored DATA_DIR-relative there; this module is the only place that turns
  ``(data_dir, user_id)`` into an actual directory and proves containment.
- *HTTP vocabulary* — the failures here are ``ValueError`` subclasses (like
  :mod:`app.auth.passwords`), mapped by whatever layer speaks HTTP. There is no
  ``/workspaces`` route in T3.5.
"""

from __future__ import annotations

import errno
import os
import re
import stat
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Final

#: The directory under ``DATA_DIR`` that holds every user's workspace (§11).
WORKSPACES_DIR_NAME: Final = "workspaces"

#: Per-user workspace directory mode: owner read/write/execute only (§8.4).
WORKSPACE_DIR_MODE: Final = 0o700

#: File mode for writes inside a workspace: owner read/write only.
WORKSPACE_FILE_MODE: Final = 0o600

#: Name prefix of the temp file :meth:`WorkspacePaths.atomic_write_bytes` lands
#: its bytes in before renaming them into place. Dot-prefixed and unguessable
#: (``O_EXCL`` + random suffix): a planted file of the same name must fail the
#: create rather than be opened, and a crash between write and rename leaves an
#: entry that reads as ours instead of one that looks like user data.
TMP_FILE_PREFIX: Final = ".vanilla-tmp-"

#: A user id becomes a single path segment, so it must not contain a separator,
#: a NUL, or be a dot-segment. Real ids are monotonic UUIDs (lowercase hex +
#: dashes, `app/core/ids.py`), which this admits; the rule is a guard against a
#: hand-built or corrupt id, not the identity check (the DB is the authority on
#: which user_id exists).
_SEGMENT_RE: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


# --- domain errors (ValueError, never AppError — see module docstring) --------


class WorkspacePathError(ValueError):
    """Base for a workspace path that cannot be honored.

    Messages name the rule and never echo the resolved absolute location: an
    error string can reach a response body or a log, and a host path is
    deployment layout (§8.6). The offending *relative* input is safe to echo
    (the caller supplied it), so subclasses carry it, not the resolved path.
    """

    def __init__(self, message: str, *, relative: str | None = None) -> None:
        super().__init__(message)
        self.relative = relative


class InvalidPathError(WorkspacePathError):
    """The input is not a workspace-relative path at all: empty, an absolute
    path, or one containing a NUL. A 4xx-class client mistake, not a traversal."""


class PathEscapeError(WorkspacePathError):
    """The path resolves outside the workspace.

    Raised by realpath containment for *both* causes — a ``../..`` walk and a
    symlink whose target is outside — because the rejection is the same fact
    ("the real bytes live elsewhere"), so there is no reason to let callers
    distinguish them. §8.4 / the T3.5 acceptance gate ("``../../etc/passwd`` 被
    拒、symlink 逃逸被拒") are this one class from two inputs.
    """


class UnsafeWriteError(WorkspacePathError):
    """A write target's final component is an existing symlink.

    Distinct from :class:`PathEscapeError` because the link may point *inside*
    the workspace and still be refused: ``O_NOFOLLOW`` exists to stop writes
    following *any* link, which is the race-safe half of the boundary (an escape
    check at time T cannot bind the location at time T+1; not following a link
    does).
    """


# --- the per-user directory ---------------------------------------------------


def user_id_segment(user_id: str | uuid.UUID) -> str:
    """Validate and return *user_id* as a safe single path segment.

    Rejects separators, dot-segments, and NUL so a malformed id cannot escape
    ``workspaces/`` by becoming ``../../`` itself; a UUID instance is accepted
    and stringified (matching :class:`app.core.principal.Principal`, which
    normalizes the same way). Raises :class:`InvalidPathError` (the id is
    caller/DB-supplied, so this is a structural problem, not a traversal).
    """
    if isinstance(user_id, uuid.UUID):
        user_id = str(user_id)
    if not isinstance(user_id, str) or not user_id:
        raise InvalidPathError("user id must be a non-empty string")
    if "\x00" in user_id or "/" in user_id or "\\" in user_id:
        raise InvalidPathError("user id must be a single path segment")
    if user_id in (".", "..") or not _SEGMENT_RE.fullmatch(user_id):
        raise InvalidPathError("user id is not a safe path segment")
    return user_id


def workspaces_dir(data_dir: Path) -> Path:
    """``<data_dir>/workspaces`` — the parent of every user's directory (§11)."""
    return data_dir / WORKSPACES_DIR_NAME


def workspace_root(data_dir: Path, user_id: str) -> Path:
    """The per-user root, **not** created (pure computation).

    The result is ``data_dir/workspaces/<segment>``; callers that need the
    directory to exist use :meth:`WorkspacePaths.for_user` with ``ensure=True``
    or :func:`ensure_workspace_root`.
    """
    return workspaces_dir(data_dir) / user_id_segment(user_id)


def ensure_workspace_root(data_dir: Path, user_id: str) -> Path:
    """Create the per-user root (``0o700``) and return it.

    ``mkdir`` mode is masked by umask, so the mode is re-applied with ``chmod``
    to make ``0o700`` deterministic across deployment umasks — the directory
    bits are a real control (a sibling uid must not traverse in), not cosmetics.
    """
    root = workspace_root(data_dir, user_id)
    root.mkdir(parents=True, mode=WORKSPACE_DIR_MODE, exist_ok=True)
    try:
        os.chmod(root, WORKSPACE_DIR_MODE)
    except OSError:
        # exist_ok semantics: a pre-existing dir we cannot chmod is the other
        # process's problem to surface via the next operation, not here.
        pass
    return root


# --- containment --------------------------------------------------------------


def _reject_bad_relative(relative: str) -> None:
    """Structural input checks common to read and write (cheap, before any FS).

    The service runs as a host process on Linux (§8.4), so `os.path.isabs`
    (leading separator on POSIX) is the complete absolute test; a Windows drive
    path would be a legal-but-odd *relative* filename here, which containment
    then handles normally. There is no platform fork to under-cover.

    Each carries the input: the caller's own string is safe to echo (it came from
    them), and "which of my three paths was rejected" is the question a tool result
    has to answer.
    """
    if not relative or not relative.strip(os.sep):
        raise InvalidPathError(
            "path must be a non-empty workspace-relative path", relative=relative
        )
    if "\x00" in relative:
        raise InvalidPathError("path must not contain a NUL byte", relative=relative)
    if os.path.isabs(relative):
        raise InvalidPathError(
            "path must be workspace-relative, not absolute", relative=relative
        )


def _norm_join(base: str, relative: str) -> str:
    """Join *relative* onto the resolved *base*, stripping leading separators.

    `os.path.isabs` already refused a rooted path, so the `lstrip` only trims a
    stray trailing/leading separator on a relative value — it never turns an
    absolute path relative. Both :func:`resolve_within` and the write open build
    the candidate the same way, so the containment check and the actual open
    always refer to the same lexical location.
    """
    return os.path.join(base, relative.strip(os.sep).lstrip(os.sep))


def _is_within(base: str, candidate: str) -> bool:
    """Is *candidate* equal to or inside *base* (both already realpath strings)?

    Separator-boundary aware so ``/root`` does not "contain" ``/rootball``.
    """
    return candidate == base or candidate.startswith(base + os.sep)


def _unlink_quietly(path: str) -> None:
    """Best-effort removal of a temp file we created and did not get to rename.

    Failure is not worth an exception: the caller is already propagating the real
    one, and a stray ``.vanilla-tmp-*`` entry says so to whoever lists the
    directory.
    """
    try:
        os.unlink(path)
    except OSError:
        pass


def resolve_within(root: Path, relative: str, *, include_root: bool = False) -> Path:
    """Resolve *relative* under *root* and prove the real path stays inside.

    Returns the resolved absolute :class:`~pathlib.Path` (symlinks flattened).
    Raises :class:`InvalidPathError` for a non-relative/empty/NUL input and
    :class:`PathEscapeError` when the resolved location leaves the root — the
    single check behind traversal, symlink-to-outside, and the allowed-but-
    contained ``..`` cases. ``root`` itself is not a valid target (it is a
    directory, the caller wants a path inside it) unless *include_root* says the
    operation is one where the workspace root is exactly what is being named —
    listing it (T6.5's ``list_dir``), not reading it.
    """
    _reject_bad_relative(relative)
    root_real = os.path.realpath(root)
    lexical = _norm_join(root_real, relative)
    resolved = os.path.realpath(lexical)
    if resolved == root_real:
        # `.`/`a/..` collapse onto the root itself: not an escape, but the root
        # is a directory, never a file a tool reads/writes.
        if include_root:
            return Path(root_real)
        raise InvalidPathError(
            "path must name a location inside the workspace, not the workspace itself",
            relative=relative,
        )
    if not _is_within(root_real, resolved):
        raise PathEscapeError("path escapes the workspace", relative=relative)
    return Path(resolved)


def resolve_entry_within(root: Path, relative: str) -> Path:
    """The **lexical** path of a directory entry, proven to be inside *root*.

    For rename and remove, the object of the operation is the entry, not the
    bytes behind it: ``os.remove``/``os.rename`` never follow a final symlink, so
    applying :func:`resolve_within` here would be wrong twice over — it would
    refuse a safe operation (deleting a link that points at ``/etc`` deletes
    nothing outside) and its error would describe bytes nobody touched. What has
    to be inside is the entry's **parent**: a link used as an intermediate
    directory really does relocate the entry elsewhere, so containment is checked
    on ``realpath(parent)`` while the final component stays unfollowed.

    Raises :class:`InvalidPathError` for a malformed input or one that names the
    workspace itself (``.``, ``a/..`` — there is no entry to act on) and
    :class:`PathEscapeError` when the parent resolves outside. The result is the
    path to hand to ``os.lstat``/``os.remove``/``os.rename`` — deliberately not
    realpath'd, since flattening the final component is the thing this function
    exists to avoid.
    """
    _reject_bad_relative(relative)
    root_real = os.path.realpath(root)
    lexical = _norm_join(root_real, relative)
    if os.path.basename(lexical) in (".", ".."):
        raise InvalidPathError(
            "path must name an entry inside the workspace, not the workspace itself",
            relative=relative,
        )
    parent_real = os.path.realpath(os.path.dirname(lexical))
    if not _is_within(root_real, parent_real):
        raise PathEscapeError("path escapes the workspace", relative=relative)
    return Path(lexical)


# --- the per-user handle ------------------------------------------------------


@dataclass(frozen=True)
class WorkspacePaths:
    """One user's workspace directory plus its path operations.

    Built from ``data_dir`` and a ``user_id`` (via :meth:`for_user`), or
    directly from an already-decided ``root``. It carries no DB state and is
    safe to construct per request (the only cost is a ``realpath`` of the root).
    """

    user_id: str
    root: Path

    @classmethod
    def for_user(
        cls, data_dir: Path, user_id: str, *, ensure: bool = True
    ) -> WorkspacePaths:
        root = (
            ensure_workspace_root(data_dir, user_id)
            if ensure
            else workspace_root(data_dir, user_id)
        )
        return cls(user_id=user_id_segment(user_id), root=root)

    def resolve(self, relative: str, *, include_root: bool = False) -> Path:
        """Contained read-resolution (see :func:`resolve_within`)."""
        return resolve_within(self.root, relative, include_root=include_root)

    def lexical(self, relative: str) -> Path:
        """Contained **entry** resolution for rename/remove (see
        :func:`resolve_entry_within`).

        The returned path is under the workspace but not realpath'd, which is the
        point: the caller is about to act on the directory entry, and resolving
        the final component would turn "remove this link" into "remove what it
        points at".
        """
        return resolve_entry_within(self.root, relative)

    def atomic_write_bytes(self, relative: str, data: bytes) -> Path:
        """Write *data* so the target is either the old file or the new one.

        Same two guarantees as :meth:`write_bytes`, plus durability of shape:
        containment and the link refusal happen first, then the bytes land in a
        fresh ``O_EXCL`` temp file in the **target's own directory** (so the
        rename is intra-filesystem and therefore atomic), then
        ``os.replace`` moves it in. A crash mid-write leaves the previous file
        intact instead of a half-written one — the promise the file tools make to
        a model that just asked to overwrite something.

        No ``fsync``: what this buys is atomicity against a *process* death, not
        against a host crash (the bytes are in the page cache the moment the
        write returns). Durable ordering belongs to the SQLite WAL, not here.
        """
        resolved = resolve_within(self.root, relative)
        lexical = _norm_join(os.path.realpath(self.root), relative)
        parent = os.path.dirname(lexical)
        if not os.path.isdir(parent):
            os.makedirs(parent, mode=WORKSPACE_DIR_MODE, exist_ok=True)
        try:
            existing = os.lstat(lexical)
        except FileNotFoundError:
            existing = None
        if existing is not None and stat.S_ISLNK(existing.st_mode):
            # Refused rather than followed *and* refused rather than replaced:
            # renaming over a link would destroy an entry the caller did not name
            # (and whose target they may not be able to see), which is a different
            # action from "write this file".
            raise UnsafeWriteError("write target is a symlink", relative=relative)
        tmp = os.path.join(parent, TMP_FILE_PREFIX + os.urandom(6).hex())
        try:
            fd = os.open(
                tmp,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC,
                WORKSPACE_FILE_MODE,
            )
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            os.replace(tmp, lexical)
        except BaseException:
            # Includes CancelledError/KeyboardInterrupt: a temp file left behind
            # by a cancelled run is a stray entry in a directory the user lists.
            _unlink_quietly(tmp)
            raise
        return resolved

    def open_for_write(self, relative: str) -> int:
        """Open *relative* for writing, refusing to follow a final symlink.

        Returns a raw fd (``os.write``/``os.close``); the caller owns closing.
        Truncates an existing regular file and creates a missing one (0o600).
        See :meth:`_open_for_write` for the two-layer guarantee.
        """
        fd, _ = self._open_for_write(relative)
        return fd

    def _open_for_write(self, relative: str) -> tuple[int, Path]:
        """Containment + ``O_NOFOLLOW`` open, returning ``(fd, resolved)``.

        Two guarantees, in this order:
          1. containment (:func:`resolve_within`, via realpath) — an escaping
             ``..`` or a link to outside raises :class:`PathEscapeError` *before*
             anything is written; it also yields the real parent dir to create;
          2. ``O_NOFOLLOW`` on the **lexical** path (what the caller named, not
             the realpath'd one). This is the whole point: realpath would already
             have flattened a final symlink, so opening the *resolved* location
             would silently write *through* it. Opening the lexical name with
             O_NOFOLLOW lets the kernel refuse at open time if that last
             component is a link — the race-safe guarantee a time-T check cannot
             give (a check does not bind time T+1; not following the link does),
             and it raises :class:`UnsafeWriteError` even for a link that points
             *inside*. Intermediate directories are created (owner-only) so
             ``notes/a.txt`` needs no separate mkdir.
        """
        resolved = resolve_within(self.root, relative)
        parent = os.path.dirname(str(resolved))
        if not os.path.isdir(parent):
            os.makedirs(parent, mode=WORKSPACE_DIR_MODE, exist_ok=True)
        lexical = _norm_join(os.path.realpath(self.root), relative)
        try:
            fd = os.open(
                lexical,
                os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC,
                WORKSPACE_FILE_MODE,
            )
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise UnsafeWriteError(
                    "write target is a symlink", relative=relative
                ) from None
            raise
        return fd, resolved

    def write_bytes(self, relative: str, data: bytes) -> Path:
        """Contained + O_NOFOLLOW write of *data*; returns the resolved path.

        In-place and truncating: a death between the ``open`` and the last
        ``os.write`` leaves a partial file. The file tools use
        :meth:`atomic_write_bytes` for exactly that reason; this stays the
        primitive for a caller that has already staged its bytes elsewhere.

        The single resolve inside :meth:`_open_for_write` is reused for the
        return value — no second realpath that could disagree with what the
        ``open`` actually touched.
        """
        fd, resolved = self._open_for_write(relative)
        try:
            os.write(fd, data)
        finally:
            os.close(fd)
        return resolved
