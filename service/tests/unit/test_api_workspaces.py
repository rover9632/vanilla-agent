"""M17/T17.3–T17.4: ``GET /workspaces/current`` + ``…/files`` over the real stack.

Booted the way ``http_app`` boots everything (real middleware, real
principal resolution), with the seam *injected* — the standard hermetic
env keeps ``sandbox_mode=off`` precisely so no test reaches for a daemon,
so the running/absent cases come through ``build_runtime(sandbox=…)``
and the degraded case through a double whose ``state`` raises.

What the §7 line promises and these cases pin:

* off mode is an honest ``disabled`` view, not an error;
* the seam's answer maps through verbatim (absent → running + ref);
* a substrate failure is a degraded *view* (200 ``unknown``) — docker's
  own words stay in the service log (§7's sanitization rule);
* every read is a pure read: no workspace directory appears;
* config facts ride the live snapshot and are present with the right
  types — values belong to ops, so none are pinned here (§10's rule);
* (T17.4) listing pages a directory by keyset, dotfiles are visible,
  symlink targets are not, and escape/missing/bad-spelling all answer
  the *same* 404 — while no host path ever rides the body (the leak
  probe is ``tmp_path`` itself, since the whole tree lives under it).
"""

from __future__ import annotations

import base64
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI
from http_app import (
    API,
    ProviderFactory,
    Session,
    close_live_streams,
    hermetic_environ,
    new_thread,
    open_client,
    sign_in,
)

from app.api.workspaces import RESET_MAX_DEPTH
from app.main import create_app
from app.sandbox.base import SandboxDaemonError
from app.sandbox.fake import FakeSandbox, fake_limits
from app.workspace.paths import WorkspacePaths


async def _user_id(user: Session) -> str:
    me = await user.get("/auth/me")
    assert me.status_code == 200, me.text
    # `/auth/me` is a CSRF issuance point (§8.3): it rotates the cookie,
    # so re-read the jar or every later write fails double-submit for the
    # wrong reason (the attachments suite's `who()` does the same).
    rotated = user.client.cookies.get("vanilla_csrf")
    if rotated:
        user.token = rotated
    user_id: str = me.json()["user"]["user_id"]
    return user_id


@asynccontextmanager
async def booted_with(
    env: Any, provider: ProviderFactory, sandbox: object | None = None
) -> AsyncIterator[FastAPI]:
    """Same teardown order as the shared ``booted`` fixture (streams first)."""
    app = await create_app(
        env=env,
        environ=hermetic_environ(),
        client_factory=provider,
        sandbox=sandbox,
    )
    try:
        yield app
    finally:
        await close_live_streams()
        runtime = app.state.runtime
        await runtime.assembler.settle()
        await runtime.events.close()
        await runtime.clients.aclose()
        await runtime.db.close()


class TestOffMode:
    async def test_disabled_view_and_zero_write_effects(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        async with booted_with(env, provider) as app:
            user = await sign_in(open_client(app), "off@example.test")
            response = await user.get("/workspaces/current")
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["sandbox"] == "disabled"
            assert body["container_ref"] is None
            assert body["root_exists"] is False
            # A status read provisions nothing: not even the parent dir.
            assert not (env.data_dir / "workspaces").exists()
            # Config facts: types only, values belong to the shipped tree.
            assert isinstance(body["image"], str) and body["image"]
            assert body["network_mode"] in {"none", "internal", "per_user_bridge"}
            assert body["idle_ttl_s"] > 0
            assert body["max_live_containers"] >= 1
            await user.client.aclose()

    async def test_anonymous_is_401(self, env: Any, provider: ProviderFactory) -> None:
        async with booted_with(env, provider) as app:
            client = open_client(app)
            response = await client.get(f"{API}/workspaces/current")
            assert response.status_code == 401
            await client.aclose()


class TestSeamStates:
    async def test_absent_then_running_with_the_ref(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        fake = FakeSandbox(limits=fake_limits())
        async with booted_with(env, provider, sandbox=fake) as app:
            user = await sign_in(open_client(app), "live@example.test")
            first = (await user.get("/workspaces/current")).json()
            assert first["sandbox"] == "absent"
            assert first["container_ref"] is None

            user_id = await _user_id(user)
            ws = WorkspacePaths.for_user(env.data_dir, user_id)
            await fake.ensure(ws)

            second = (await user.get("/workspaces/current")).json()
            assert second["sandbox"] == "running"
            assert second["container_ref"] == f"fake-{user_id}"
            # The ensure above created the root; the *read* only reports it.
            assert second["root_exists"] is True
            await user.client.aclose()

    async def test_release_is_not_death_for_the_view(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        fake = FakeSandbox(limits=fake_limits())
        async with booted_with(env, provider, sandbox=fake) as app:
            user = await sign_in(open_client(app), "rel@example.test")
            user_id = await _user_id(user)
            ws = WorkspacePaths.for_user(env.data_dir, user_id)
            await fake.ensure(ws)
            await fake.release(ws)
            body = (await user.get("/workspaces/current")).json()
            assert body["sandbox"] == "running"
            await user.client.aclose()

    async def test_substrate_failure_degrades_to_unknown(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        class _Broken:
            async def state(self, ws: WorkspacePaths) -> Any:
                raise SandboxDaemonError("docker said: /secret/host/path is down")

            async def ensure(self, ws: WorkspacePaths) -> Any:
                raise NotImplementedError

            async def exec(self, *a: Any, **k: Any) -> Any:
                raise NotImplementedError

            async def release(self, ws: WorkspacePaths) -> None:
                raise NotImplementedError

            async def stop(self, ws: WorkspacePaths) -> None:
                raise NotImplementedError

        async with booted_with(env, provider, sandbox=_Broken()) as app:
            user = await sign_in(open_client(app), "down@example.test")
            response = await user.get("/workspaces/current")
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["sandbox"] == "unknown"
            assert body["container_ref"] is None
            # §7's sanitization line: docker's words never ride the response.
            assert "secret" not in response.text


def seed(
    env: Any,
    user_id: str,
    *,
    files: dict[str, bytes] | None = None,
    dirs: tuple[str, ...] = (),
    links: dict[str, str] | None = None,
) -> WorkspacePaths:
    """Materialize a workspace the way tools would (atomic writes) plus
    the shapes only hand-seeding can make (empty dirs, symlinks)."""
    ws = WorkspacePaths.for_user(env.data_dir, user_id)  # ensure=True
    for d in dirs:
        (ws.root / d).mkdir(parents=True, exist_ok=True)
    for name, data in (files or {}).items():
        ws.atomic_write_bytes(name, data)
    for name, target in (links or {}).items():
        os.symlink(target, ws.root / name)
    return ws


def _names(page: dict[str, Any]) -> list[str]:
    return [e["name"] for e in page["entries"]]


async def get_files(user: Session, **params: Any) -> httpx.Response:
    """``Session.get`` reserves the name ``path`` for the URL itself, but
    this route's query parameter is literally ``path`` — raw client."""
    return await user.client.get(f"{API}/workspaces/current/files", params=params)


class TestListFiles:
    async def test_never_provisioned_root_is_an_empty_page(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        async with booted_with(env, provider) as app:
            user = await sign_in(open_client(app), "empty@example.test")
            response = await get_files(user)
            assert response.status_code == 200, response.text
            body = response.json()
            assert body == {"path": ".", "entries": [], "next_cursor": None}
            assert not (env.data_dir / "workspaces").exists()
            await user.client.aclose()

    async def test_ordering_kinds_sizes_and_no_leaks(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        async with booted_with(env, provider) as app:
            user = await sign_in(open_client(app), "ord@example.test")
            user_id = await _user_id(user)
            outside = env.data_dir.parent / "outside-target.bin"
            outside.write_bytes(b"not-yours")
            seed(
                env,
                user_id,
                files={"alpha.txt": b"hello", "Notes.md": b"# n", ".hidden": b"h"},
                dirs=("Zeta", "attachments"),
                links={"link_out": str(outside)},
            )
            response = await get_files(user)
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["path"] == "."
            # dirs (case-insensitive: attachments < Zeta) → symlinks →
            # files (".hidden" < alpha.txt < Notes.md).
            assert _names(body) == [
                "attachments",
                "Zeta",
                "link_out",
                ".hidden",
                "alpha.txt",
                "Notes.md",
            ]
            by_name = {e["name"]: e for e in body["entries"]}
            assert by_name["attachments"]["kind"] == "dir"
            assert by_name["attachments"]["size"] is None  # dirs: no size claim
            assert by_name["alpha.txt"]["size"] == 5
            assert by_name["alpha.txt"]["path"] == "alpha.txt"
            # lstat, not target: the link's own byte count is the target
            # string's length, and the target itself never appears.
            link = by_name["link_out"]
            assert link["kind"] == "symlink"
            assert link["size"] == len(str(outside))
            assert str(outside) not in response.text
            assert str(env.data_dir) not in response.text  # §8.6 leak probe
            # mtime is ISO-8601 UTC on every stat-able entry.
            assert body["entries"][0]["mtime"].endswith("+00:00")
            await user.client.aclose()

    async def test_child_paths_are_the_canonical_spelling(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        async with booted_with(env, provider) as app:
            user = await sign_in(open_client(app), "kid@example.test")
            user_id = await _user_id(user)
            seed(env, user_id, files={"notes/todo.md": b"- x"})
            # The caller's sloppy spelling normalizes in the echo AND the
            # child paths, so the UI's map keys cannot fork.
            response = await get_files(user, path="./notes/")
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["path"] == "notes"
            assert body["entries"][0]["path"] == "notes/todo.md"
            await user.client.aclose()

    async def test_keyset_walk_pages_exactly_once(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        async with booted_with(env, provider) as app:
            user = await sign_in(open_client(app), "walk@example.test")
            user_id = await _user_id(user)
            seed(env, user_id, files={f"f{i}.txt": b"x" for i in range(1, 6)})
            # Case-fold twins: total order must not skip or repeat them
            # across a 1-entry page boundary.
            seed(env, user_id, files={"AB.md": b"a", "Ab.md": b"b"})
            walked: list[str] = []
            cursor: str | None = None
            for _ in range(20):  # loop guard: a bad cursor contract loops forever
                params: dict[str, Any] = {"path": ".", "limit": 2}
                if cursor:
                    params["cursor"] = cursor
                page = (await get_files(user, **params)).json()
                walked.extend(_names(page))
                cursor = page["next_cursor"]
                if cursor is None:
                    break
            else:
                raise AssertionError("walk never ended")
            assert walked == [
                "AB.md",
                "Ab.md",
                "f1.txt",
                "f2.txt",
                "f3.txt",
                "f4.txt",
                "f5.txt",
            ]
            assert len(set(walked)) == len(walked) == 7
            await user.client.aclose()

    async def test_exact_boundary_walk_ends_on_one_empty_page(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        async with booted_with(env, provider) as app:
            user = await sign_in(open_client(app), "edge@example.test")
            user_id = await _user_id(user)
            seed(env, user_id, files={f"a{i}": b"x" for i in range(5)})
            first = (await get_files(user, limit=5)).json()
            assert len(first["entries"]) == 5
            assert first["next_cursor"] is not None  # full page always cursors
            second = (
                await get_files(user, limit=5, cursor=first["next_cursor"])
            ).json()
            assert second["entries"] == [] and second["next_cursor"] is None
            await user.client.aclose()

    async def test_limit_bounds_refuse_not_clamp(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        async with booted_with(env, provider) as app:
            user = await sign_in(open_client(app), "cap@example.test")
            for bad in (0, 300):
                response = await get_files(user, limit=bad)
                assert response.status_code == 422, response.text
                assert response.json()["error"]["code"] == "validation_failed"
            await user.client.aclose()

    async def test_bad_cursor_is_a_named_400(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        async with booted_with(env, provider) as app:
            user = await sign_in(open_client(app), "cur@example.test")
            wrong_shape = base64.urlsafe_b64encode(b"only-once").decode().rstrip("=")
            for bad in ("!!!not base64!!!", wrong_shape):
                response = await get_files(user, cursor=bad)
                assert response.status_code == 400, response.text
                body = response.json()
                assert body["error"]["code"] == "invalid_request"
                assert body["error"]["details"]["field"] == "cursor"
            await user.client.aclose()

    async def test_escape_missing_and_malformed_share_one_404(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        async with booted_with(env, provider) as app:
            user = await sign_in(open_client(app), "esc@example.test")
            user_id = await _user_id(user)
            outside = env.data_dir.parent / "outside-dir"
            outside.mkdir()
            seed(
                env,
                user_id,
                files={"a.txt": b"x"},
                links={"out": str(outside), "in": "a.txt"},
            )
            shapes = []
            for bad in (
                "../etc",  # traversal
                "/etc/passwd",  # absolute
                "a\x00b",  # NUL
                "nope/missing",  # plain missing
                "out",  # symlink whose realpath leaves the root
            ):
                response = await get_files(user, path=bad)
                assert response.status_code == 404, (bad, response.text)
                body = response.json()
                assert body["error"]["code"] == "not_found"
                assert body["error"]["details"]["field"] == "path"
                shapes.append(body["error"]["message"])
            assert len(set(shapes)) == 1  # indistinguishable causes (§8.2)
            assert str(outside) not in " ".join(shapes)
            await user.client.aclose()

    async def test_naming_a_file_is_a_400_shape_mistake(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        async with booted_with(env, provider) as app:
            user = await sign_in(open_client(app), "shape@example.test")
            user_id = await _user_id(user)
            seed(env, user_id, files={"a.txt": b"x"}, links={"in": "a.txt"})
            for spelled in ("a.txt", "in"):  # plain file, and a link to one
                response = await get_files(user, path=spelled)
                assert response.status_code == 400, (spelled, response.text)
                body = response.json()
                assert body["error"]["code"] == "invalid_request"
                assert body["error"]["details"]["field"] == "path"
            await user.client.aclose()


async def get_preview(user: Session, **params: Any) -> httpx.Response:
    return await user.client.get(f"{API}/workspaces/current/preview", params=params)


async def get_file(user: Session, **params: Any) -> httpx.Response:
    return await user.client.get(f"{API}/workspaces/current/file", params=params)


PNG = b"\x89PNG\r\n\x1a\n" + b"i" * 100


class TestPreview:
    async def test_text_carries_whole_content(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        async with booted_with(env, provider) as app:
            user = await sign_in(open_client(app), "t1@example.test")
            user_id = await _user_id(user)
            seed(env, user_id, files={"notes.md": b"# Hi\n"})
            response = await get_preview(user, path="notes.md")
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["path"] == "notes.md"
            assert body["kind"] == "text"
            assert body["media_type"] == "text/markdown"
            assert body["text"] == "# Hi\n"
            assert body["size"] == 5
            assert body["mtime"].endswith("+00:00")
            await user.client.aclose()

    async def test_bom_stripped_and_unlisted_name_says_text_plain(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        async with booted_with(env, provider) as app:
            user = await sign_in(open_client(app), "t2@example.test")
            user_id = await _user_id(user)
            seed(env, user_id, files={"README": b"\xef\xbb\xbfhello"})
            body = (await get_preview(user, path="README")).json()
            # Bytes outrank the name once kind is settled: proven text
            # with an unlisted extension says text/plain, not octet.
            assert body["kind"] == "text"
            assert body["text"] == "hello"
            assert body["media_type"] == "text/plain"
            await user.client.aclose()

    async def test_image_by_magic_regardless_of_size_or_name(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        async with booted_with(env, provider) as app:
            user = await sign_in(open_client(app), "t3@example.test")
            user_id = await _user_id(user)
            big = b"\x89PNG\r\n\x1a\n" + b"\x00" * (600 * 1024)
            seed(env, user_id, files={"photo.bin": PNG, "big.png": big})
            small = (await get_preview(user, path="photo.bin")).json()
            assert small["kind"] == "image" and small["media_type"] == "image/png"
            assert small["text"] is None
            # Oversized image: exempt from the text cap — its bytes stream
            # via /file with constant server memory.
            big_body = (await get_preview(user, path="big.png")).json()
            assert big_body["kind"] == "image"
            assert big_body["size"] == len(big)
            await user.client.aclose()

    async def test_binary_via_nul_and_via_undecodable(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        async with booted_with(env, provider) as app:
            user = await sign_in(open_client(app), "t4@example.test")
            user_id = await _user_id(user)
            seed(
                env,
                user_id,
                files={
                    "nul.bin": b"\x00\xff\xfe",
                    "gbk.txt": "中文".encode("gbk"),  # no NUL, invalid UTF-8
                },
            )
            for name in ("nul.bin", "gbk.txt"):
                body = (await get_preview(user, path=name)).json()
                assert body["kind"] == "binary", name
                assert body["text"] is None
            await user.client.aclose()

    async def test_oversize_text_is_413_with_the_budget_named(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        async with booted_with(env, provider) as app:
            user = await sign_in(open_client(app), "t5@example.test")
            user_id = await _user_id(user)
            big = "a" * (600 * 1024)
            seed(env, user_id, files={"big.md": big.encode()})
            response = await get_preview(user, path="big.md")
            assert response.status_code == 413, response.text
            error = response.json()["error"]
            assert error["code"] == "payload_too_large"
            assert error["details"]["max_bytes"] == 512 * 1024
            assert error["details"]["size"] == len(big)
            await user.client.aclose()

    async def test_shape_and_escape_refusals_match_the_404_family(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        async with booted_with(env, provider) as app:
            user = await sign_in(open_client(app), "t6@example.test")
            user_id = await _user_id(user)
            outside = env.data_dir.parent / "out.bin"
            outside.write_bytes(b"x")
            seed(
                env,
                user_id,
                files={"a.txt": b"x"},
                dirs=("notes",),
                links={"out": str(outside)},
            )
            os.mkfifo(str(env.data_dir / "workspaces" / user_id / "pipe"))
            for bad, expected in (
                ("notes", 400),  # a directory
                ("pipe", 400),  # a fifo: refused, never opened (hang = denial)
                ("gone.txt", 404),
                ("../out.bin", 404),
                ("/etc/passwd", 404),
                ("out", 404),  # symlink whose realpath leaves
                (".", 404),  # the root is not a file
                ("", 404),
            ):
                response = await get_preview(user, path=bad)
                assert response.status_code == expected, (bad, response.text)
                code = response.json()["error"]["code"]
                assert code == ("invalid_request" if expected == 400 else "not_found")
                assert str(outside) not in response.text
            await user.client.aclose()

    async def test_symlink_to_inside_reads_target_and_echoes_caller_path(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        async with booted_with(env, provider) as app:
            user = await sign_in(open_client(app), "t7@example.test")
            user_id = await _user_id(user)
            seed(env, user_id, files={"a.txt": b"x"}, links={"in": "a.txt"})
            body = (await get_preview(user, path="in")).json()
            # Read-through semantics identical to the fs tool's read_file
            # (resolve flattens); the echo is the CALLER's canonical path,
            # never the resolved target (§8.6).
            assert body["text"] == "x"
            assert body["path"] == "in"
            assert str(env.data_dir) not in str(body)
            await user.client.aclose()


class TestDownloadFile:
    async def test_html_is_an_attachment_with_the_security_headers(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        async with booted_with(env, provider) as app:
            user = await sign_in(open_client(app), "d1@example.test")
            user_id = await _user_id(user)
            payload = b"<script>alert(1)</script>"
            seed(env, user_id, files={"page.html": payload})
            response = await get_file(user, path="page.html")
            assert response.status_code == 200, response.text
            assert response.content == payload
            cd = response.headers["content-disposition"]
            assert cd.startswith("attachment")
            assert "page.html" in cd
            assert response.headers["x-content-type-options"] == "nosniff"
            assert response.headers["cache-control"] == "private, no-cache"
            assert response.headers["content-type"].startswith("text/html")
            assert str(env.data_dir) not in response.text
            await user.client.aclose()

    async def test_magic_beats_the_extension(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        async with booted_with(env, provider) as app:
            user = await sign_in(open_client(app), "d2@example.test")
            user_id = await _user_id(user)
            seed(env, user_id, files={"photo.bin": PNG})
            response = await get_file(user, path="photo.bin")
            assert response.status_code == 200
            assert response.content == PNG
            assert response.headers["content-type"].startswith("image/png")
            await user.client.aclose()

    async def test_unicode_filename_rides_rfc5987(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        async with booted_with(env, provider) as app:
            user = await sign_in(open_client(app), "d3@example.test")
            user_id = await _user_id(user)
            seed(env, user_id, files={"诗.md": "诗".encode()})
            response = await get_file(user, path="诗.md")
            assert response.status_code == 200
            assert response.content == "诗".encode()
            cd = response.headers["content-disposition"]
            assert "filename*=utf-8''%E8%AF%97.md" in cd
            await user.client.aclose()

    async def test_refusals_share_the_preview_doors(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        async with booted_with(env, provider) as app:
            user = await sign_in(open_client(app), "d4@example.test")
            user_id = await _user_id(user)
            seed(env, user_id, files={"a.txt": b"x"}, dirs=("notes",))
            for bad, expected in (("notes", 400), ("gone", 404), ("../a", 404)):
                response = await get_file(user, path=bad)
                assert response.status_code == expected, (bad, response.text)
            await user.client.aclose()


class TestReset:
    async def test_wipes_keeps_attachments_survives_rows_and_is_idempotent(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        async with booted_with(env, provider) as app:
            user = await sign_in(open_client(app), "rst@example.test")
            user_id = await _user_id(user)
            thread_id = await new_thread(user)
            png = b"\x89PNG\r\n\x1a\n" + b"pic" * 10
            up = await user.client.post(
                f"{API}/threads/{thread_id}/attachments",
                files={"file": ("pic.png", png, "image/png")},
                headers={"X-CSRF-Token": user.token},
            )
            assert up.status_code == 201, up.text
            aid = up.json()["attachment_id"]
            seed(env, user_id, files={"pwgen.py": b"print(1)", ".dot": b"d"})
            (WorkspacePaths.for_user(env.data_dir, user_id).root / "deep/nest").mkdir(
                parents=True, exist_ok=True
            )

            response = await user.post("/workspaces/current/reset")
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["kept"] == ["attachments"]
            assert body["container"] == "disabled"  # no seam in the off env
            assert body["removed_entries"] >= 4  # 2 files + .dot + 2 dirs

            listing = (await get_files(user, path=".")).json()
            assert _names(listing) == ["attachments"]  # only the keep survives
            # ADR-016: the housekeeper's bytes and rows both outlive reset.
            fetched = await user.get(f"/threads/{thread_id}/attachments/{aid}")
            assert fetched.status_code == 200
            assert fetched.content == png

            again = (await user.post("/workspaces/current/reset")).json()
            assert again["removed_entries"] == 0  # idempotent over empty root
            await user.client.aclose()

    async def test_symlink_out_target_is_untouched(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        async with booted_with(env, provider) as app:
            user = await sign_in(open_client(app), "sym@example.test")
            user_id = await _user_id(user)
            victim = env.data_dir.parent / "innocent.bin"
            victim.write_bytes(b"do-not-touch")
            seed(env, user_id, files={"a.txt": b"x"}, links={"out": str(victim)})
            body = (await user.post("/workspaces/current/reset")).json()
            assert body["removed_entries"] == 2  # a.txt AND the link entry
            assert victim.read_bytes() == b"do-not-touch"
            assert not (
                WorkspacePaths.for_user(env.data_dir, user_id).root / "out"
            ).exists()
            await user.client.aclose()

    async def test_depth_cap_refuses_to_run_away(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        async with booted_with(env, provider) as app:
            user = await sign_in(open_client(app), "deep@example.test")
            user_id = await _user_id(user)
            ws = seed(env, user_id, files={})
            deep = ws.root
            for _ in range(RESET_MAX_DEPTH + 3):
                deep = deep / "d"
            deep.mkdir(parents=True)
            (deep / "bottom.txt").write_bytes(b"b")
            body = (await user.post("/workspaces/current/reset")).json()
            # Over the cap the sweep STOPS (removes nothing above the wall
            # either — partial demolition of an unknown shape is worse than
            # an honest refusal). The tree survives intact.
            assert body["removed_entries"] == 0
            assert (deep / "bottom.txt").read_bytes() == b"b"
            await user.client.aclose()

    async def test_container_reports_stop_truth(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        fake = FakeSandbox(limits=fake_limits())
        async with booted_with(env, provider, sandbox=fake) as app:
            user = await sign_in(open_client(app), "ctr@example.test")
            user_id = await _user_id(user)
            # Absent container -> "absent", no phantom "stopped" claim.
            first = (await user.post("/workspaces/current/reset")).json()
            assert first["container"] == "absent"
            assert fake.stopped_users() == ()

            seed(env, user_id, files={"keep-me-out.txt": b"x"})
            await fake.ensure(WorkspacePaths.for_user(env.data_dir, user_id))
            second = (await user.post("/workspaces/current/reset")).json()
            assert second["container"] == "stopped"
            assert second["removed_entries"] == 1
            assert fake.stopped_users() == (user_id,)
            assert (await user.get("/workspaces/current")).json()["sandbox"] == (
                "absent"
            )
            await user.client.aclose()

    async def test_substrate_failure_still_wipes(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        class _Down:
            stopped = False

            async def state(self, ws: WorkspacePaths) -> Any:
                raise SandboxDaemonError("down")

            async def stop(self, ws: WorkspacePaths) -> None:
                _Down.stopped = True  # must never be reached after state() fails

        async with booted_with(env, provider, sandbox=_Down()) as app:
            user = await sign_in(open_client(app), "sub@example.test")
            user_id = await _user_id(user)
            seed(env, user_id, files={"x.txt": b"x"})
            body = (await user.post("/workspaces/current/reset")).json()
            assert body["container"] == "unknown"
            assert body["removed_entries"] == 1  # docker's outage is no excuse
            assert _Down.stopped is False
            await user.client.aclose()

    async def test_requires_csrf_and_never_provisions(
        self, env: Any, provider: ProviderFactory
    ) -> None:
        async with booted_with(env, provider) as app:
            user = await sign_in(open_client(app), "sec@example.test")
            refused = await user.post("/workspaces/current/reset", csrf=False)
            assert refused.status_code == 403, refused.text
            ok = await user.post("/workspaces/current/reset")
            assert ok.status_code == 200
            assert ok.json()["removed_entries"] == 0
            # A reset over an unprovisioned root creates nothing either.
            assert not (env.data_dir / "workspaces").exists()
            await user.client.aclose()
