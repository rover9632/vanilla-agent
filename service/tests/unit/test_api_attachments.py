"""The T14.3 HTTP surface: ``POST /threads/{id}/attachments`` + its GET twin.

Booted as the real app (shipped snapshot, real middleware, real repos, real
DATA_DIR under tmp), asserting what the plan's acceptance column names:

* 超限 — a >8 MiB stream answers 413 ``payload_too_large`` and leaves
  **nothing** behind (no row, no file) — the count happens while streaming;
* 嗅探对 / 自报误导 — magic bytes own the ``image/*`` label, a lying claim
  lands as octet-stream, a truthful text claim survives;
* 跨用户 — foreign thread, foreign attachment, mismatched pair: one 404
  shape (§8.2), never "forbidden, and here is why";
* 恶意文件名 — traversal/Windows paths/hidden names collapse to a safe
  basename inside an id-minted directory; the original survives only as
  ``display_name`` data;
* GET 字节与落盘一致 — round-trip equality, plus the honest 404 when the
  user has since deleted the workspace file (ADR-016's admitted mutability).
"""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID

from fastapi import FastAPI
from http_app import API, Session, new_thread

from app.api.attachments import _safe_basename
from app.core.principal import Principal
from app.db.attachments import AttachmentRepo
from app.workspace.paths import workspace_root

PNG = b"\x89PNG\r\n\x1a\n" + b"i-am-pixels" * 40
JPEG = b"\xff\xd8\xff\xe0" + b"j" * 80
GIF = b"GIF89a" + b"g" * 80
WEBP = b"RIFF\x50\x00\x00\x00WEBP" + b"w" * 64
TEXT = b"# notes\nthe model should read me with a tool\n"
ZIP_LIKE = b"PK\x03\x04" + b"\x00\x01\x02" * 30
MAX_FILE = 8 * 1024 * 1024  # settings.attachments.max_file_bytes (shipped)


async def upload(
    user: Session,
    thread_id: str,
    *,
    name: str = "pic.png",
    body: bytes = PNG,
    content_type: str | None = "application/octet-stream",
    csrf: bool = True,
) -> Any:
    headers = {"X-CSRF-Token": user.token} if csrf else {}
    files = (
        {"file": (name, body, content_type)} if content_type else {"file": (name, body)}
    )
    return await user.client.post(
        f"{API}/threads/{thread_id}/attachments", files=files, headers=headers
    )


async def who(user: Session) -> Principal:
    me = await user.client.get(f"{API}/auth/me")
    assert me.status_code == 200
    # `/auth/me` is a CSRF issuance point (§8.3): it refreshes the cookie, so
    # the token held since sign-in goes stale. Re-read the jar here or every
    # later write in the test fails the double-submit for the wrong reason.
    rotated = user.client.cookies.get("vanilla_csrf")
    if rotated:
        user.token = rotated
    return Principal(me.json()["user"]["user_id"])


def repos(booted: tuple[FastAPI, Any]) -> tuple[AttachmentRepo, Any]:
    _, runtime = booted
    return AttachmentRepo(runtime.db), runtime


async def test_a_staged_upload_answers_201_and_the_bytes_round_trip(
    user: Session, booted: tuple[FastAPI, Any]
) -> None:
    tid = await new_thread(user)
    repo, _ = repos(booted)
    # The claim LIES (text/plain over PNG bytes) and sniffing wins: the
    # image/* label is the only gate T14.7 trusts for the modality.
    response = await upload(
        user, tid, name="pic.png", body=PNG, content_type="text/plain"
    )
    assert response.status_code == 201, response.text
    view = response.json()
    assert set(view) == {
        "attachment_id",
        "thread_id",
        "display_name",
        "media_type",
        "size",
        "workdir_path",
    }
    assert UUID(view["attachment_id"])  # canonical id, minted before the write
    assert view["media_type"] == "image/png"
    assert view["size"] == len(PNG)
    assert view["thread_id"] == tid
    assert view["workdir_path"].startswith(
        f"attachments/{tid}/{view['attachment_id']}/"
    )
    assert view["workdir_path"].endswith("/pic.png")

    got = await user.client.get(
        f"{API}/threads/{tid}/attachments/{view['attachment_id']}"
    )
    assert got.status_code == 200, got.text
    assert got.content == PNG
    assert got.headers["content-type"] == "image/png"
    # Rendered never, downloaded always; cached per-user at most (mutable file).
    assert "attachment" in got.headers["content-disposition"]
    assert "pic.png" in got.headers["content-disposition"]
    assert got.headers["cache-control"] == "private, no-cache"

    # The row is the same fact the view reported, sha included (audit value,
    # ADR-016) — read through the repo with the caller's principal.
    rec = await repo.get(await who(user), view["attachment_id"])
    assert rec is not None and rec.status == "staged"
    assert rec.size == len(PNG)
    assert len(rec.sha256) == 64 and int(rec.sha256, 16) >= 0


async def test_the_four_raster_signatures_are_the_image_set(
    user: Session,
) -> None:
    tid = await new_thread(user)
    for body, want in (
        (PNG, "image/png"),
        (JPEG, "image/jpeg"),
        (GIF, "image/gif"),
        (WEBP, "image/webp"),
    ):
        response = await upload(user, tid, name="x", body=body, content_type=None)
        assert response.status_code == 201, response.text
        assert response.json()["media_type"] == want


async def test_client_claims_are_a_small_allow_list_not_a_license(
    user: Session,
) -> None:
    tid = await new_thread(user)
    # truthful text claim survives
    r = await upload(
        user, tid, name="notes.md", body=TEXT, content_type="text/markdown"
    )
    assert r.json()["media_type"] == "text/markdown"
    # structured documents survive
    r = await upload(
        user, tid, name="report", body=b"%PDF-1.7\n...", content_type="application/pdf"
    )
    assert r.json()["media_type"] == "application/pdf"
    # a binary blob claiming text does NOT: NUL in head vetoes the claim
    r = await upload(user, tid, name="blob", body=ZIP_LIKE, content_type="text/plain")
    assert r.json()["media_type"] == "application/octet-stream"
    # an outside-whitelist claim (even a real media type) falls back — SVG has
    # script capacity and gets no image/* label from bytes that are not a raster
    r = await upload(user, tid, name="pic.svg", body=TEXT, content_type="image/svg+xml")
    assert r.json()["media_type"] == "application/octet-stream"


async def test_malicious_file_names_never_become_paths(
    user: Session, booted: tuple[FastAPI, Any]
) -> None:
    tid = await new_thread(user)
    principal = await who(user)
    _, runtime = booted
    # The load-bearing guarantee is the PATH: the tail is always a sanitized
    # basename and no component is `..`/a separator — regardless of how the
    # multipart parser chose to pre-reduce `filename`. display_name is DATA
    # (rendered quoted/escaped downstream), so it is only checked to be
    # non-empty and free of NUL/control; its exact shape (whether the parser
    # passed the raw path through or took a basename) is not a contract.
    for raw, safe_tail in (
        ("../../etc/passwd", "passwd"),  # forward-slash traversal
        ("C:\\evil\\name.png", "name.png"),  # backslash traversal
        ("we/ird..name", "ird..name"),  # split first; interior dots survive
        (".hidden", "hidden"),  # leading dot stripped for the address
        ("..", "file"),  # the traversal token itself is unnameable
    ):
        response = await upload(user, tid, name=raw, body=PNG)
        assert response.status_code == 201, response.text
        view = response.json()
        assert view["workdir_path"].split("/")[-1] == safe_tail, raw
        # The invariant, stated directly: no component is a traversal token
        # and the tail is a single [A-Za-z0-9._-] segment.
        components = view["workdir_path"].split("/")
        assert all(c not in ("", ".", "..") for c in components), raw
        assert re.fullmatch(r"[A-Za-z0-9._-]+", safe_tail), raw
        assert view["display_name"].strip() and "\x00" not in view["display_name"]
        target = workspace_root(runtime.env.data_dir, principal.user_id).joinpath(
            view["workdir_path"]
        )
        assert target.is_file() and target.read_bytes() == PNG

    # A plain name is preserved verbatim as data (so users recognize it); the
    # dotfile case proves display and address diverge on purpose.
    dotfile = (await upload(user, tid, name=".env", body=PNG)).json()
    assert dotfile["display_name"] == ".env"
    assert dotfile["workdir_path"].split("/")[-1] == "env"

    # A truly-empty filename cannot ride httpx's multipart (empty filename
    # turns the part into a plain field, 422 at the framework). The branch is
    # still ours, so it is pinned on the function itself.
    assert _safe_basename("") == "file"


async def test_an_oversize_stream_is_413_and_leaves_nothing(
    user: Session, booted: tuple[FastAPI, Any]
) -> None:
    tid = await new_thread(user)
    repo, runtime = repos(booted)
    principal = await who(user)
    over = MAX_FILE + 64 * 1024 + 16
    response = await upload(
        user, tid, name="huge.png", body=b"\x89PNG\r\n\x1a\n" + b"x" * (over - 8)
    )
    assert response.status_code == 413, response.text
    body = response.json()["error"]
    assert body["code"] == "payload_too_large"
    assert body["details"]["max_bytes"] == MAX_FILE
    assert body["details"]["given_bytes"] > MAX_FILE
    # nothing recorded…
    assert await repo.list_for_thread(principal, tid) == []
    # …and nothing left in the thread's attachment area.
    area = workspace_root(runtime.env.data_dir, principal.user_id) / "attachments" / tid
    assert not area.exists() or list(area.rglob("*")) == []


async def test_an_empty_upload_is_400(
    user: Session, booted: tuple[FastAPI, Any]
) -> None:
    tid = await new_thread(user)
    repo, _ = repos(booted)
    response = await upload(user, tid, name="empty.png", body=b"")
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "invalid_request"
    assert await repo.list_for_thread(await who(user), tid) == []


async def test_ownership_is_one_404_shape(
    user: Session, other_user: Session, booted: tuple[FastAPI, Any]
) -> None:
    tid = await new_thread(user)
    other_tid = await new_thread(other_user)
    view = (await upload(user, tid)).json()

    # u2 cannot stage into u1's thread.
    assert (await upload(other_user, tid)).status_code == 404
    # u2 cannot read u1's bytes — not even through u2's own thread id…
    r = await other_user.client.get(
        f"{API}/threads/{other_tid}/attachments/{view['attachment_id']}"
    )
    assert r.status_code == 404
    # …nor through the real one.
    r = await other_user.client.get(
        f"{API}/threads/{tid}/attachments/{view['attachment_id']}"
    )
    assert r.status_code == 404
    # an owner asking with the WRONG thread gets the same envelope (§8.2:
    # missing and foreign agree)
    r = await user.client.get(
        f"{API}/threads/{other_tid}/attachments/{view['attachment_id']}"
    )
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "not_found"
    # and a syntactically-fine unknown attachment id answers identically
    r = await user.client.get(f"{API}/threads/{tid}/attachments/{'0' * 36}")
    assert r.status_code == 404


async def test_deleted_bytes_answer_404_like_a_stranger(
    user: Session, booted: tuple[FastAPI, Any]
) -> None:
    tid = await new_thread(user)
    view = (await upload(user, tid)).json()
    _, runtime = booted
    principal = await who(user)
    target = workspace_root(runtime.env.data_dir, principal.user_id).joinpath(
        view["workdir_path"]
    )
    target.unlink()  # the user (or the model, via bash) edited the workspace
    r = await user.client.get(
        f"{API}/threads/{tid}/attachments/{view['attachment_id']}"
    )
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "not_found"  # same shape, no leak


async def test_identical_bytes_stage_as_two_rows(
    user: Session,
) -> None:
    """No content-addressed dedup here (ADR-016): two uploads are two
    staged facts even when their bytes match."""
    tid = await new_thread(user)
    a = (await upload(user, tid)).json()
    b = (await upload(user, tid)).json()
    assert a["attachment_id"] != b["attachment_id"]
    assert a["workdir_path"] != b["workdir_path"]


async def test_the_post_rides_the_csrf_gate(user: Session) -> None:
    tid = await new_thread(user)
    response = await upload(user, tid, csrf=False)
    assert response.status_code == 403
