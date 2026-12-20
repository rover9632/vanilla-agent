"""The T14.3 HTTP surface: ``POST /threads/{id}/attachments`` + its GET twin.

Booted as the real app over the suite's OWN copy of the shipped tree (real
middleware, real repos, real DATA_DIR under tmp), with the two settings this
file's assertions are about written by the file itself — see the ``env``
fixture: an attachment cap it can size its streams against, and the image gate
held CLOSED so the degradation it proves is the gate's, not whichever posture
``config/settings.yaml`` happens to carry today. Asserting what the plan's
acceptance column names:

* 超限 — a stream past the suite's own cap answers 413 ``payload_too_large``
  and leaves **nothing** behind (no row, no file) — the count happens while
  streaming;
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
import shutil
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
import yaml
from fastapi import FastAPI
from http_app import (
    API,
    REPO_ROOT,
    Session,
    new_thread,
    strip_time_suffix,
    wait_status,
)

from app.api.attachments import _safe_basename
from app.core.env import EnvSettings
from app.core.principal import Principal
from app.db.attachments import AttachmentRepo
from app.workspace.paths import workspace_root

PNG = b"\x89PNG\r\n\x1a\n" + b"i-am-pixels" * 40
JPEG = b"\xff\xd8\xff\xe0" + b"j" * 80
GIF = b"GIF89a" + b"g" * 80
WEBP = b"RIFF\x50\x00\x00\x00WEBP" + b"w" * 64
TEXT = b"# notes\nthe model should read me with a tool\n"
ZIP_LIKE = b"PK\x03\x04" + b"\x00\x01\x02" * 30
#: The suite's OWN cap, written into its config copy below: the 413 assertions
#: read this number back from the response details, and a small cap keeps the
#: oversize-stream test cheap. It deliberately does not track the shipped
#: default — this file tests the ledger, not the deployment's budget.
MAX_FILE = 1024 * 1024


@pytest.fixture
def env(tmp_path: Path) -> EnvSettings:
    """The shipped tree with two values owned by the suite, for the reason the
    vision e2e states for its opposite switch: the assertions below speak of the
    image-gate CLOSED (``status=skipped_model_not_vision``) and of a stream past
    a known cap. Those are properties of the MECHANISM; inheriting them from
    whatever posture ``settings.yaml`` carries today turns a deployment edit into
    a red suite. The edit is YAML-level on the document the loader will actually
    read (``*.local.yaml`` replaces its base — merge.py), so the file may be
    reworded freely around it."""
    config = tmp_path / "config"
    shutil.copytree(REPO_ROOT / "config", config)
    target = config / "settings.local.yaml"
    if not target.exists():
        target = config / "settings.yaml"
    data = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    provider = data.setdefault("provider", {})
    assert isinstance(provider, dict), (
        f"provider block is not a mapping in {target.name}"
    )
    provider["image_models"] = []
    attachments = data.setdefault("attachments", {})
    attachments["max_file_bytes"] = MAX_FILE
    target.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return EnvSettings(
        repo_root=REPO_ROOT,
        data_dir=tmp_path / "data",
        config_dir=config,
        openai_api_key="test-key-not-a-secret",
        session_cookie_secure=False,
        config_allow_local=True,
        sandbox_mode="off",
    )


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


# --- T14.5: messages consume the staged ledger ----------------------------------


async def test_a_message_consumes_its_references_and_records_parts(
    user: Session, booted: tuple[FastAPI, Any], provider: Any
) -> None:
    """The acceptance arc of the plan row: upload → send → the history rows
    carry text + image/file parts in the caller's order, the second message
    is refused the taken id by name, and the provider request of the first
    run already speaks of the files (`<file path=…>`), because the part
    renders through the single history renderer."""
    tid = await new_thread(user)
    png = (await upload(user, tid, name="photo.png", body=PNG)).json()
    note = (await upload(user, tid, name="note.txt", body=TEXT)).json()

    sent = await user.post(
        f"/threads/{tid}/messages",
        json={
            "content": "compare these",
            # §7's shape: a list of {attachment_id} refs, caller order
            # (deliberately not upload order) is parts order
            "attachments": [
                {"attachment_id": note["attachment_id"]},
                {"attachment_id": png["attachment_id"]},
            ],
        },
    )
    assert sent.status_code == 202, sent.text
    run_id = sent.json()["run_id"]
    # let the scripted answer finish before the follow-up assertions (a live
    # run would make the second POST a 409-about-busy, not an attach refusal)
    await wait_status(user, run_id, "completed")

    page = await user.get(f"/threads/{tid}/messages")
    assert page.status_code == 200
    user_rows = [
        m
        for m in page.json()["messages"]
        if m["run_id"] == run_id and m["role"] == "user"
    ]
    assert len(user_rows) == 1
    parts = user_rows[0]["parts"]
    assert [p["type"] for p in parts] == ["text", "file", "image"]
    # the text part is the user's words plus the assembly's trailing clock line;
    # the attachment parts below it are untouched.
    assert strip_time_suffix(parts[0]["payload"]["text"]) == "compare these"
    assert parts[1]["payload"]["attachment_id"] == note["attachment_id"]
    assert parts[1]["payload"]["name"] == "note.txt"
    assert parts[1]["payload"]["workdir_path"].endswith("note.txt")
    assert parts[1]["artifact_id"] is None
    assert parts[2]["payload"]["media_type"] == "image/png"

    # The taken id cannot enter a second message; the reason is named.
    again = await user.post(
        f"/threads/{tid}/messages",
        json={
            "content": "again",
            "attachments": [{"attachment_id": png["attachment_id"]}],
        },
    )
    assert again.status_code == 400, again.text
    err = again.json()["error"]
    assert err["code"] == "invalid_request"
    assert err["details"]["reason"] == "attachment_consumed"

    # The live turn told the model where the files are: THIS suite's tree gates
    # no model for images (see the env fixture), so the manifest names the PNG's
    # fate and both addresses — T14.7's text floor under the modality. The
    # mirrored case (gate open → real image parts on the wire) is the e2e file's.
    request = provider.current.seen[-1]
    asked = [m for m in request.messages if m.role == "user"]
    content = asked[-1].content
    assert asked[-1].image_parts == ()
    assert "compare these" in content
    assert "<attachments count=2>" in content
    assert "note.txt" in content and "photo.png" in content
    assert "status=skipped_model_not_vision" in content


async def test_a_replayed_message_does_not_double_consume(
    user: Session,
) -> None:
    tid = await new_thread(user)
    png = (await upload(user, tid)).json()
    body = {
        "content": "once",
        "attachments": [{"attachment_id": png["attachment_id"]}],
        "client_msg_id": "cid-attach",
    }
    first = await user.post(f"/threads/{tid}/messages", json=body)
    assert first.status_code == 202
    retry = await user.post(f"/threads/{tid}/messages", json=body)
    assert retry.status_code == 202  # not 409 already_consumed!
    assert retry.json()["replayed"] is True
    assert retry.json()["run_id"] == first.json()["run_id"]


async def test_a_message_survives_without_any_attachments(user: Session) -> None:
    tid = await new_thread(user)
    sent = await user.post(f"/threads/{tid}/messages", json={"content": "plain"})
    assert sent.status_code == 202
