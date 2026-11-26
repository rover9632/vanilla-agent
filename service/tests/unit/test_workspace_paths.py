"""Per-user workspace path safety (docs/plan.md T3.5).

The plan's three gates are literal here: ``../../etc/passwd`` refused, a path
inside the workspace works, and a symlink escape is refused — plus the
``O_NOFOLLOW`` write guarantee and the directory-mode control that makes
"workspace 只 bind mount 该用户目录" (§8.4) mean something on the host.

These tests drive the filesystem for real (tmp_path), because the property
under review is about how the kernel resolves links — a mock would test the
wrong thing.
"""

from __future__ import annotations

import os
import stat
import uuid
from pathlib import Path

import pytest

from app.core.principal import Principal
from app.workspace.paths import (
    WORKSPACE_DIR_MODE,
    WORKSPACE_FILE_MODE,
    WORKSPACES_DIR_NAME,
    InvalidPathError,
    PathEscapeError,
    UnsafeWriteError,
    WorkspacePaths,
    ensure_workspace_root,
    user_id_segment,
    workspace_root,
    workspaces_dir,
)

USER = "019b76da-a800-7769-a83c-2065d5230043"  # a real monotonic-UUID id shape
OTHER = "019b0000-0000-7000-8000-000000000000"


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    d = tmp_path / "data"
    d.mkdir()
    return d


@pytest.fixture
def ws(data_dir: Path) -> WorkspacePaths:
    return WorkspacePaths.for_user(data_dir, USER)


# --- user id segment ----------------------------------------------------------


def test_uuid_id_is_accepted_and_a_uuid_instance_normalized() -> None:
    assert user_id_segment(USER) == USER
    assert user_id_segment(uuid.UUID(USER)) == USER


@pytest.mark.parametrize(
    "bad",
    ["", "a/b", "a\\b", "..", ".", "\x00x", "/abs", "x" * 200, "_lead", "-dash", "s p"],
    ids=[
        "empty",
        "slash",
        "backslash",
        "dotdot",
        "dot",
        "nul",
        "leading-slash",
        "too-long",
        "lead-underscore",
        "lead-dash",
        "space",
    ],
)
def test_user_id_segment_rejects_unsafe(bad: str) -> None:
    with pytest.raises(InvalidPathError):
        user_id_segment(bad)


def test_workspace_root_is_the_section_11_layout(data_dir: Path) -> None:
    assert workspaces_dir(data_dir) == data_dir / WORKSPACES_DIR_NAME
    assert workspace_root(data_dir, USER) == data_dir / WORKSPACES_DIR_NAME / USER
    # workspace_root is pure: it must not create anything.
    assert not workspace_root(data_dir, USER).exists()


def test_ensure_creates_owner_only_directory(data_dir: Path) -> None:
    root = ensure_workspace_root(data_dir, USER)
    assert root.is_dir()
    # chmod re-applied past umask ⇒ exactly the owner-only mode, deterministically.
    mode = stat.S_IMODE(os.stat(root).st_mode)
    assert mode == WORKSPACE_DIR_MODE
    # idempotent: a second ensure returns the same path and does not raise.
    assert ensure_workspace_root(data_dir, USER) == root


def test_for_user_principal_shape(data_dir: Path) -> None:
    ws = WorkspacePaths.for_user(data_dir, Principal(USER).user_id)
    assert ws.user_id == USER
    assert ws.root == data_dir / WORKSPACES_DIR_NAME / USER


# --- containment: the plan's two refusal gates --------------------------------


def test_traversal_is_refused(ws: WorkspacePaths) -> None:
    with pytest.raises(PathEscapeError):
        ws.resolve("../../etc/passwd")


def test_absolute_input_is_invalid_not_traversal(ws: WorkspacePaths) -> None:
    # A rooted path is the wrong *kind* of input, not a walk out of the root.
    with pytest.raises(InvalidPathError):
        ws.resolve("/etc/passwd")


def test_symlink_to_outside_is_refused(ws: WorkspacePaths, tmp_path: Path) -> None:
    outside = tmp_path / "secret.txt"
    outside.write_text("host bytes")
    (ws.root / "escape").symlink_to(outside)
    with pytest.raises(PathEscapeError):
        ws.resolve("escape")
    # ... and even following it "into" a deeper name resolves outside → refused.
    with pytest.raises(PathEscapeError):
        ws.resolve("escape/../secret.txt")


def test_cross_user_workspace_is_unreachable(
    ws: WorkspacePaths, data_dir: Path
) -> None:
    other_root = ensure_workspace_root(data_dir, OTHER)
    (other_root / "victim.txt").write_text("not yours")
    # From USER's root, walk up to workspaces/ then into OTHER — escapes USER's
    # root, so it is refused by the same containment rule.
    with pytest.raises(PathEscapeError):
        ws.resolve(f"../{OTHER}/victim.txt")


def test_dotdot_that_stays_inside_is_allowed(ws: WorkspacePaths) -> None:
    """The chosen policy: containment is about the *resolved* location, not the
    tokens. ``a/../b`` lands inside, so it is fine; only a walk that actually
    leaves is refused."""
    (ws.root / "a").mkdir()
    target = ws.resolve("a/../notes.txt")
    assert target == (ws.root / "notes.txt").resolve()


# --- containment: happy paths -------------------------------------------------


def test_nested_path_resolves_inside(ws: WorkspacePaths) -> None:
    resolved = ws.resolve("projects/deep/file.py")
    assert str(resolved).startswith(str(ws.root.resolve()))
    assert resolved.name == "file.py"


def test_symlink_to_inside_target_is_allowed(ws: WorkspacePaths) -> None:
    real = ws.root / "real.txt"
    real.write_text("ok")
    (ws.root / "link.txt").symlink_to(real)
    assert ws.resolve("link.txt") == real.resolve()


@pytest.mark.parametrize(
    "bad", ["", "/", "a\x00b"], ids=["empty", "separator-only", "nul"]
)
def test_structurally_bad_relative_is_invalid(ws: WorkspacePaths, bad: str) -> None:
    with pytest.raises(InvalidPathError):
        ws.resolve(bad)


def test_workspace_root_itself_is_not_a_file_target(ws: WorkspacePaths) -> None:
    with pytest.raises(InvalidPathError):
        ws.resolve(".")
    with pytest.raises(InvalidPathError):
        ws.resolve("a/..")


# --- write: the O_NOFOLLOW guarantee ------------------------------------------


def test_write_bytes_creates_and_roundtrips(ws: WorkspacePaths) -> None:
    path = ws.write_bytes("hello.txt", b"hi there")
    assert path.read_bytes() == b"hi there"
    assert path == (ws.root / "hello.txt").resolve()
    mode = stat.S_IMODE(os.stat(path).st_mode)
    assert mode == WORKSPACE_FILE_MODE


def test_write_creates_intermediate_dirs(ws: WorkspacePaths) -> None:
    path = ws.write_bytes("notes/sub/a.txt", b"data")
    assert path.is_file()
    assert path.read_bytes() == b"data"


def test_open_for_write_truncates_existing(ws: WorkspacePaths) -> None:
    ws.write_bytes("x.txt", b"0123456789")
    fd = ws.open_for_write("x.txt")
    try:
        os.write(fd, b"ab")
    finally:
        os.close(fd)
    assert (ws.root / "x.txt").read_bytes() == b"ab"


def test_write_through_a_final_symlink_is_refused(ws: WorkspacePaths) -> None:
    """The O_NOFOLLOW half of the boundary, distinguished from PathEscapeError:
    the link points *inside* (so containment is satisfied) yet writing "through"
    it is refused — the kernel will not follow a link on a write."""
    real = ws.root / "real.txt"
    real.write_text("original")
    (ws.root / "link.txt").symlink_to(real)
    with pytest.raises(UnsafeWriteError):
        ws.write_bytes("link.txt", b"overwrite")
    # the real file was not touched through the link
    assert real.read_text() == "original"


def test_write_to_escaping_link_is_escape_error(
    ws: WorkspacePaths, tmp_path: Path
) -> None:
    """Containment runs *before* the O_NOFOLLOW open, so an outside-pointing
    link is a PathEscapeError (we never even get to open)."""
    outside = tmp_path / "victim.txt"
    outside.write_text("host")
    (ws.root / "evil.txt").symlink_to(outside)
    with pytest.raises(PathEscapeError):
        ws.write_bytes("evil.txt", b"boom")
    assert outside.read_text() == "host"


def test_new_file_with_symlink_named_dir_is_contained(ws: WorkspacePaths) -> None:
    """An intermediate directory symlink pointing inside is fine: the new file
    lands in the real (inside) directory, and O_NOFOLLOW only guards the final
    component."""
    sub = ws.root / "realdir"
    sub.mkdir()
    (ws.root / "dirlink").symlink_to(sub, target_is_directory=True)
    path = ws.write_bytes("dirlink/new.txt", b"ok")
    assert (sub / "new.txt").read_bytes() == b"ok"
    assert path == (sub / "new.txt").resolve()


# --- for_user(ensure=False) does not touch the FS -----------------------------


def test_for_user_without_ensure_does_not_create(data_dir: Path) -> None:
    ws = WorkspacePaths.for_user(data_dir, USER, ensure=False)
    assert not ws.root.exists()
    # resolving still works (it only needs to reason about the path), but a
    # write would fail at mkdir with the parent missing — by design.
    assert ws.resolve("a.txt").name == "a.txt"


def test_ensure_tolerates_a_chmod_failure(data_dir: Path, monkeypatch) -> None:
    """A pre-existing owner-only dir we cannot re-chmod is the *other*
    process's problem to surface later, not a reason to fail the ensure
    contract (the directory is already there)."""

    def boom(*_args: object, **_kw: object) -> None:
        raise OSError("Operation not permitted")

    root = ensure_workspace_root(data_dir, USER)  # create first (real chmod)
    monkeypatch.setattr(os, "chmod", boom)
    assert ensure_workspace_root(data_dir, USER) == root


def test_write_propagates_a_non_eloop_open_error(
    ws: WorkspacePaths, monkeypatch
) -> None:
    """Only `ELOOP` becomes :class:`UnsafeWriteError`; any other `OSError`
    (permission, ENOSPC, …) propagates unchanged so the tool layer sees the
    real failure rather than a forged symlink message."""
    import errno as _errno

    real_open = os.open

    def open_wrapper(*args: object, **kw: object) -> int:
        if str(args[0]).endswith("boom.txt"):
            raise OSError(_errno.EACCES, "denied")
        return real_open(*args, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "open", open_wrapper)
    with pytest.raises(OSError) as exc:
        ws.open_for_write("boom.txt")
    assert exc.value.errno == _errno.EACCES
