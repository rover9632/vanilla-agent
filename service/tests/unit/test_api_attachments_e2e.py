"""M14's end-to-end arc (docs/plan.md T14.9).

The acceptance line, verbatim: 建 thread → 上传 2 图 1 文 → 发消息 → 断言请求含
2 image parts + 附件清单段（3 项各标去向）→ 模型 ``read_file`` 读附件路径字节
相符 → 终态。

Everything upstream of this file is pinned slice by slice (T14.2's ledger,
T14.3's endpoint, T14.5's ordering, T14.6's wire, T14.7's renderer); what only
this test can prove is that the five agree over real HTTP: the bytes a browser
would multipart are the bytes the provider request carries, and the path the
manifest names is the path the file tool opens.

The case owns its config tree — a copy of the shipped one with the default
model switched into ``image_models`` — for the T9.3/T10.3 reason: the image
gate is a deployment configuration fact, so the test states it in its own
tree instead of inheriting whatever posture the shipped file happens to
carry. The switch names no value: it points at whatever ``model_name`` IS.
"""

from __future__ import annotations

import base64
import json
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml
from http_app import (
    API,
    REPO_ROOT,
    Session,
    boot,
    close_live_streams,
    new_thread,
    open_client,
    sign_in,
    strip_time_suffix,
    wait_status,
)
from test_api_tools_e2e import Scripts, call_turn

from app.agent.model import ScriptedTurn
from app.core.env import EnvSettings

PNG_A = b"\x89PNG\r\n\x1a\n" + b"alpha-pixels" * 20
PNG_B = b"\x89PNG\r\n\x1a\n" + b"beta-pixels" * 20
NOTES = b"the answer to life, sorted\n"


@pytest.fixture
def provider() -> Scripts:
    """Overrides ``conftest.provider``: this run needs tool scripts, not prose
    (the same override ``test_api_tools_e2e`` makes)."""
    return Scripts()


def vision_env(tmp_path: Path) -> EnvSettings:
    """The shipped tree with one functional change: the default model may see
    images. The edit is YAML-level and names no value — ``image_models`` is
    set to whatever ``model_name`` IS — so the case survives the deployment
    renaming models or rewording the file, and tests the vision gate rather
    than the shipped posture's transcription."""
    config = tmp_path / "config"
    shutil.copytree(REPO_ROOT / "config", config)
    # Local overlays REPLACE their base document (merge.py), so patch the file
    # the loader will actually read for the provider block.
    target = config / "settings.local.yaml"
    if not target.exists():
        target = config / "settings.yaml"
    data = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    provider = data.setdefault("provider", {})
    assert isinstance(provider, dict), (
        f"provider block is not a mapping in {target.name}"
    )
    model = provider.get("model_name")
    assert isinstance(model, str) and model, target
    provider["image_models"] = [model]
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


async def _upload(user: Session, thread_id: str, name: str, body: bytes) -> dict:
    response = await user.client.post(
        f"{API}/threads/{thread_id}/attachments",
        # The claim is deliberately wrong: the sniffed bytes own the label
        # (T14.3), and this arc must not pass only because a test happened
        # to tell the truth.
        files={"file": (name, body, "application/octet-stream")},
        headers={"X-CSRF-Token": user.token},
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _shutdown(runtime: Any, client: Any) -> None:
    """Close one process's collaborators, in the order the lifespan does."""
    await close_live_streams()
    await runtime.assembler.settle()
    await runtime.events.close()
    await runtime.clients.aclose()
    await runtime.db.close()
    await client.aclose()


async def test_the_full_arc_images_modality_manifest_and_tools(
    tmp_path: Path, provider: Scripts
) -> None:
    app, runtime = await boot(vision_env(tmp_path), provider)
    client = open_client(app)
    try:
        user = await sign_in(client, "ada@example.test")
        thread_id = await new_thread(user)
        a = await _upload(user, thread_id, "a.png", PNG_A)
        b = await _upload(user, thread_id, "b.png", PNG_B)
        notes = await _upload(user, thread_id, "notes.txt", NOTES)
        assert (a["media_type"], b["media_type"]) == ("image/png", "image/png")
        assert (
            notes["media_type"] == "application/octet-stream"
        )  # not claimed, not sniffed

        # Turn 1 asks for the text attachment by the manifest's own path;
        # turn 2 answers. The read is the "附件可用" half of ADR-016: the
        # model learns the address from the manifest, then proves it.
        provider.queue(
            call_turn(
                "read_file",
                json.dumps({"path": notes["workdir_path"]}),
                call_id="c-read",
            ),
            ScriptedTurn.text("the notes say: the answer to life, sorted"),
        )
        posted = await user.post(
            f"/threads/{thread_id}/messages",
            json={
                "content": "what do the notes say?",
                "attachments": [
                    {"attachment_id": a["attachment_id"]},
                    {"attachment_id": b["attachment_id"]},
                    {"attachment_id": notes["attachment_id"]},
                ],
            },
        )
        assert posted.status_code == 202, posted.text
        run_id = posted.json()["run_id"]
        await wait_status(user, run_id, "completed")

        # —— the opening request: 2 image parts, upload-ordered, exact bytes ——
        requests = provider.client.requests
        assert len(requests) == 2
        opening = requests[0].messages[-1]
        assert [part.data_base64 for part in opening.image_parts] == [
            base64.b64encode(PNG_A).decode("ascii"),
            base64.b64encode(PNG_B).decode("ascii"),
        ]
        assert all(part.media_type == "image/png" for part in opening.image_parts)

        # —— the manifest: three lines, three fates, addresses intact ——
        content = opening.content
        # user text, then the wall-clock line the assembly appends, then the
        # 清点段; strip the middle so the pin is on the user's words + manifest.
        assert strip_time_suffix(content, anywhere=True).startswith(
            "what do the notes say?\n<attachments count=3>"
        )
        lines = [ln for ln in content.splitlines() if ln.startswith("- ")]
        assert len(lines) == 3
        assert lines[0].startswith('- name="a.png"') and lines[0].endswith(
            "status=injected"
        )
        assert lines[1].startswith('- name="b.png"') and lines[1].endswith(
            "status=injected"
        )
        assert lines[2].startswith('- name="notes.txt"') and lines[2].endswith(
            "status=file"
        )
        assert f'path="{notes["workdir_path"]}"' in lines[2]

        # —— the tool actually read the workspace file: bytes match ——
        second = requests[1]
        tool_messages = [m for m in second.messages if m.role.value == "tool"]
        assert len(tool_messages) == 1
        assert NOTES.decode() in tool_messages[0].content
        # Within the run the opening message persists *as constructed*: the
        # injected images ride every turn of THIS run (the API is stateless —
        # the model keeps seeing what the user showed it). "History does not
        # re-mount" is about the NEXT run's re-render from the rows, proved
        # over real HTTP by the second submit below.
        replayed_user = [m for m in second.messages if m.role.value == "user"]
        assert replayed_user[0].image_parts == opening.image_parts

        # —— the ledger says consumed, and the row view shows all parts ——
        page = await user.get(f"/threads/{thread_id}/messages")
        rows = page.json()["messages"]
        user_rows = [r for r in rows if r["role"] == "user"]
        assert [p["type"] for p in user_rows[0]["parts"]] == [
            "text",
            "image",
            "image",
            "file",
        ]

        # —— ADR-016's history half, over HTTP: the NEXT run re-renders the
        # same rows without decisions — file-tag lines, no manifest, and the
        # images are not re-mounted (cost stays bounded no matter how many
        # pictures the thread has seen).
        provider.queue(ScriptedTurn.text("you are welcome"))
        again = await user.post(
            f"/threads/{thread_id}/messages", json={"content": "thanks"}
        )
        assert again.status_code == 202, again.text
        await wait_status(user, again.json()["run_id"], "completed")
        third = provider.client.requests[2]
        first_user = next(m for m in third.messages if m.role.value == "user")
        assert first_user.image_parts == ()
        assert "<attachments count=3>" not in first_user.content
        assert '<file path="attachments/' in first_user.content
    finally:
        await _shutdown(runtime, client)
