"""The T5.2b HTTP surface: ``/threads``, ``/threads/{id}/messages``, ``/runs``.

Booted as the real app — real config snapshot (the shipped ``config/``), real
middleware chain, real repos, real assembler, real supervisor — with one thing
injected: the provider client (:func:`app.main.build_runtime`'s ``client_factory``),
so driving a run costs no money and no network. That injection is also why these
tests are not ``test_main_app``'s business: they assert the *routes*, through the
auth gate, CSRF, and the §7 status codes.

What the acceptance column asks for, and where it is:

* **POST → run → read** — :func:`test_post_message_is_202_and_the_run_actually_runs`
  (202 + run_id, then the row reaches ``completed``, the assistant row exists, and the
  run's event slice holds the whole arc), plus
  :func:`test_run_events_page_by_seq_and_split_ui_from_internal`;
* **repeated ``client_msg_id`` ⇒ same run** —
  :func:`test_a_repeated_client_msg_id_returns_the_same_run` and, for the shape a
  double-click actually takes, :func:`test_a_second_message_while_busy_is_409`;
* **the guard rails are the routes'** — 401/403 without session/CSRF, 404 for foreign
  or unknown ids (§8.2: one answer for both), 400 vs 422 for the two kinds of bad body,
  and pagination with no gaps or duplicates on all three lists.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
from fastapi import FastAPI
from http_app import (
    API,
    DEFAULT_MODEL,
    MAX_PAGE,
    ProviderFactory,
    Session,
    envelope,
    new_thread,
    strip_time_suffix,
    wait_status,
)

from app.agent.assembly import MAX_CONTENT_CHARS
from app.core.principal import Principal
from app.db.threads import ThreadRepo
from app.db.users import UserRepo

# ---------------------------------------------------------------------------
# POST /threads — the snapshot is the allow-list
# ---------------------------------------------------------------------------


async def test_create_thread_resolves_against_the_snapshot(user: Session) -> None:
    response = await user.post("/threads", json={})
    assert response.status_code == 201, response.text
    body = response.json()
    assert set(body) == {
        "id",
        "title",
        "model",
        "permission_mode",
        "temperature",
        "status",
        "created_at",
        "updated_at",
        "last_run_id",
    }, "no user_id, no workspace_id, no budgets (§8.2, module docstring)"
    assert body["model"] == DEFAULT_MODEL
    assert body["permission_mode"] == "default"
    # The *requested* temperature is stored, not the resolved one: null keeps the
    # thread following settings.yaml (§4's three-state scalars).
    assert body["temperature"] is None
    assert body["status"] == "open" and body["title"] is None
    assert body["last_run_id"] is None


async def test_create_thread_refuses_a_model_the_snapshot_does_not_allow(
    user: Session,
) -> None:
    """§7's "model/permission_mode 需在 snapshot 允许集合内", and the same refusal a
    run would get later — one resolver, so the two cannot drift (§4 build_context)."""
    response = await user.post("/threads", json={"model": "not-in-the-allow-set"})
    assert response.status_code == 400
    error = envelope(response)
    assert error["code"] == "invalid_request"
    assert error["details"]["context_code"] == "model_not_allowed"

    bad_mode = await user.post("/threads", json={"permission_mode": "bypass"})
    assert bad_mode.status_code == 400
    assert (
        envelope(bad_mode)["details"]["context_code"] == "permission_mode_not_allowed"
    )


async def test_create_thread_rejects_a_body_that_is_not_a_body(
    user: Session,
) -> None:
    """Two kinds of bad input, two codes: a malformed body is the framework's 422
    ``validation_failed``, a well-formed one this build refuses is 400/422 from us."""
    malformed = await user.post("/threads", json={"model": 123})
    assert malformed.status_code == 422
    assert envelope(malformed)["code"] == "validation_failed"

    long_title = await user.post("/threads", json={"title": "t" * 201})
    assert long_title.status_code == 400
    assert envelope(long_title)["details"] == {"field": "title", "max": 200}

    empty_title = await user.post("/threads", json={"title": "   "})
    assert empty_title.status_code == 201
    assert empty_title.json()["title"] is None, "whitespace-only is not a title"


# ---------------------------------------------------------------------------
# GET /threads — keyset paging
# ---------------------------------------------------------------------------


async def test_thread_list_pages_without_gaps_or_duplicates(user: Session) -> None:
    created = [await new_thread(user, title=f"t{i}") for i in range(5)]
    assert len(set(created)) == 5

    seen: list[str] = []
    cursor: str | None = None
    pages = 0
    while True:
        params: dict[str, Any] = {"limit": 2}
        if cursor:
            params["cursor"] = cursor
        page = await user.get("/threads", **params)
        assert page.status_code == 200, page.text
        body = page.json()
        assert set(body) == {"threads", "next_cursor"}
        seen.extend(thread["id"] for thread in body["threads"])
        cursor = body["next_cursor"]
        pages += 1
        assert pages <= 5, "the cursor walked in a circle"
        if cursor is None:
            break
    assert sorted(seen) == sorted(created), "paging lost or repeated a thread"


async def test_thread_list_hides_archived_until_asked(
    user: Session, booted: tuple[FastAPI, Any]
) -> None:
    """Archiving has no HTTP surface yet, so the row is written the way an ops CLI
    writes it: the thing under test is the list route's filter, not the repo."""
    _, runtime = booted
    kept = await new_thread(user, title="open one")
    gone = await new_thread(user, title="archived one")
    row = await UserRepo(runtime.db).get_by_email(user.email)
    assert row is not None
    await ThreadRepo(runtime.db).archive(Principal(row.id), gone)

    hidden = await user.get("/threads", include_archived=False)
    listed = [thread["id"] for thread in hidden.json()["threads"]]
    assert kept in listed and gone not in listed

    shown = await user.get("/threads", include_archived=True)
    assert gone in [thread["id"] for thread in shown.json()["threads"]]
    assert (await user.get(f"/threads/{gone}")).status_code == 200, (
        "an archived thread is still readable; only writing to it is refused"
    )


async def test_page_size_bounds_are_the_frameworks_422(user: Session) -> None:
    """One bound, one owner: `limit` is validated by the route signature, so the
    handler does not repeat it (a second check would be a number that can never fire
    and a place to drift)."""
    for bad in (0, -1, MAX_PAGE + 1):
        response = await user.get("/threads", limit=bad)
        assert response.status_code == 422, (bad, response.text)
        assert envelope(response)["code"] == "validation_failed"
    assert (await user.get("/threads", limit=MAX_PAGE)).status_code == 200


async def test_a_bad_cursor_is_400_not_a_500(user: Session) -> None:
    for bad in ("not-base64!!", "", "YWJj"):  # the last decodes to "abc", no pair
        response = await user.get("/threads", cursor=bad)
        if bad == "":
            assert response.status_code == 200, "an empty cursor means 'no cursor'"
            continue
        assert response.status_code == 400, (bad, response.text)
        assert envelope(response)["details"] == {"field": "cursor"}


async def test_thread_detail_reports_the_active_run(
    user: Session, provider: ProviderFactory
) -> None:
    thread_id = await new_thread(user)
    idle = await user.get(f"/threads/{thread_id}")
    assert idle.json()["active_run"] is None

    provider.park = True
    submitted = await user.post(
        f"/threads/{thread_id}/messages", json={"content": "start something"}
    )
    assert submitted.status_code == 202
    run_id = submitted.json()["run_id"]
    await asyncio.sleep(0.05)

    busy = await user.get(f"/threads/{thread_id}")
    active = busy.json()["active_run"]
    assert active is not None and active["id"] == run_id
    assert active["status"] in {"pending", "running"}
    assert set(active) == {"id", "status", "started_at", "cancel_requested"}

    cancelled = await user.post(f"/runs/{run_id}/cancel")
    assert cancelled.status_code == 200
    await wait_status(user, run_id, "cancelled")
    quiet = await user.get(f"/threads/{thread_id}")
    assert quiet.json()["active_run"] is None

    skipped = await user.get(f"/threads/{thread_id}", with_active_run=False)
    assert skipped.json()["active_run"] is None


# ---------------------------------------------------------------------------
# POST /threads/{id}/messages — 202, and the run actually happens
# ---------------------------------------------------------------------------


async def test_post_message_is_202_and_the_run_actually_runs(
    user: Session, provider: ProviderFactory
) -> None:
    thread_id = await new_thread(user)
    response = await user.post(
        f"/threads/{thread_id}/messages", json={"content": "hello there"}
    )
    assert response.status_code == 202, response.text
    body = response.json()
    assert set(body) == {"run_id", "thread_id", "message_id", "replayed"}
    assert body["thread_id"] == thread_id and body["replayed"] is False

    run = await wait_status(user, body["run_id"], "completed")
    assert run["turn_count"] == 1 and run["model"] == DEFAULT_MODEL
    assert run["error_code"] is None and run["cancel_requested"] is False
    assert set(run) == {
        "id",
        "thread_id",
        "status",
        "model",
        "agent_name",
        "turn_count",
        "max_turns",
        "error_code",
        "cancel_requested",
        "config_version",
        "started_at",
        "finished_at",
        "cost_usd",
        "tokens",
    }, "params_json is the shell surface's (§7), not a client view"
    assert run["finished_at"] is not None

    history = await user.get(f"/threads/{thread_id}/messages")
    roles = [row["role"] for row in history.json()["messages"]]
    assert roles == ["user", "assistant"]
    # the user's words survive verbatim in the stored row; the assembly appends the
    # wall-clock line behind them (`test_agent_assembly` pins the format).
    assert (
        strip_time_suffix(history.json()["messages"][0]["parts"][0]["payload"]["text"])
        == "hello there"
    )
    assert "hello there" in history.json()["messages"][0]["parts"][0]["payload"]["text"]

    # The provider was asked with the run's own context: system prompt first, the
    # message the user typed last (§4's shape), and one generation's client reused.
    request = provider.current.seen[-1]
    assert request.messages[0].role == "system"
    assert strip_time_suffix(request.messages[-1].content) == "hello there"
    assert len(provider.built) == 1


async def test_a_repeated_client_msg_id_returns_the_same_run(user: Session) -> None:
    thread_id = await new_thread(user)
    first = await user.post(
        f"/threads/{thread_id}/messages",
        json={"content": "once", "client_msg_id": "cid-1"},
    )
    assert first.status_code == 202
    await wait_status(user, first.json()["run_id"], "completed")

    again = await user.post(
        f"/threads/{thread_id}/messages",
        json={"content": "once", "client_msg_id": "cid-1"},
    )
    assert again.status_code == 202, (
        "§7: a repeat answers 202 with the same run, not a 409"
    )
    assert again.json()["run_id"] == first.json()["run_id"]
    assert again.json()["replayed"] is True

    history = await user.get(f"/threads/{thread_id}/messages")
    rows = history.json()["messages"]
    assert [row["role"] for row in rows] == ["user", "assistant"]
    assert rows[0]["client_msg_id"] == "cid-1"
    assert rows[1]["client_msg_id"] is None


async def test_a_second_message_while_busy_is_409(
    user: Session, provider: ProviderFactory
) -> None:
    thread_id = await new_thread(user)
    provider.park = True
    first = await user.post(f"/threads/{thread_id}/messages", json={"content": "slow"})
    assert first.status_code == 202

    second = await user.post(f"/threads/{thread_id}/messages", json={"content": "also"})
    assert second.status_code == 409, second.text
    details = envelope(second)["details"]
    assert details["run_id"] == first.json()["run_id"]
    assert "steer" in details["use_instead"], "§7's sanctioned alternative is named"
    await user.post(f"/runs/{first.json()['run_id']}/cancel")
    await wait_status(user, first.json()["run_id"], "cancelled")


async def test_a_replay_is_not_blocked_by_the_busy_guard(
    user: Session, provider: ProviderFactory
) -> None:
    """The ordering §7's idempotency actually needs: a retry that arrives while its own
    run is in flight gets its answer back, not a 409 about itself."""
    thread_id = await new_thread(user)
    provider.park = True
    first = await user.post(
        f"/threads/{thread_id}/messages",
        json={"content": "slow", "client_msg_id": "cid-busy"},
    )
    assert first.status_code == 202

    retry = await user.post(
        f"/threads/{thread_id}/messages",
        json={"content": "slow", "client_msg_id": "cid-busy"},
    )
    assert retry.status_code == 202 and retry.json()["replayed"] is True
    assert retry.json()["run_id"] == first.json()["run_id"]
    await user.post(f"/runs/{first.json()['run_id']}/cancel")


async def test_attachment_refs_are_shaped_and_named(user: Session) -> None:
    """T14.5 replaced the old 422 stub: the item shape is now one string key
    (a wrong shape is the framework's 422 ``validation_failed``, while a
    well-formed reference to a non-staged id is the endpoint's 400 with a
    named ``reason`` — the two kinds of "wrong body" keep their two codes)."""
    thread_id = await new_thread(user)
    wrong_shape = await user.post(
        f"/threads/{thread_id}/messages",
        json={"content": "look at this", "attachments": [{"artifact_id": "a1"}]},
    )
    assert wrong_shape.status_code == 422, wrong_shape.text
    assert envelope(wrong_shape)["code"] == "validation_failed"

    unknown_id = await user.post(
        f"/threads/{thread_id}/messages",
        json={"content": "look", "attachments": [{"attachment_id": "ghost"}]},
    )
    assert unknown_id.status_code == 400, unknown_id.text
    err = envelope(unknown_id)
    assert err["code"] == "invalid_request"
    assert err["details"]["reason"] == "unknown_attachment"

    empty_is_fine = await user.post(
        f"/threads/{thread_id}/messages",
        json={"content": "no files", "attachments": []},
    )
    assert empty_is_fine.status_code == 202


async def test_blank_and_missing_content_are_two_different_codes(user: Session) -> None:
    thread_id = await new_thread(user)
    missing = await user.post(f"/threads/{thread_id}/messages", json={})
    assert missing.status_code == 422
    assert envelope(missing)["code"] == "validation_failed"

    blank = await user.post(f"/threads/{thread_id}/messages", json={"content": "   "})
    assert blank.status_code == 400
    assert envelope(blank)["details"] == {"field": "content"}

    # The length bound is the assembler's, not the schema's (one owner for value
    # policy, so a CLI or a resume path gets the same answer): 400 with a named max.
    long_key = await user.post(
        f"/threads/{thread_id}/messages",
        json={"content": "hi", "client_msg_id": "x" * 129},
    )
    assert long_key.status_code == 400
    assert envelope(long_key)["details"]["field"] == "client_msg_id"

    huge = await user.post(
        f"/threads/{thread_id}/messages",
        json={"content": "x" * (MAX_CONTENT_CHARS + 1)},
    )
    assert huge.status_code == 400
    assert envelope(huge)["details"]["field"] == "content"


async def test_a_message_history_pages_forward_on_seq(user: Session) -> None:
    thread_id = await new_thread(user)
    for index in range(3):
        posted = await user.post(
            f"/threads/{thread_id}/messages", json={"content": f"turn {index}"}
        )
        await wait_status(user, posted.json()["run_id"], "completed")

    seen: list[int] = []
    after_seq = 0
    while True:
        page = await user.get(
            f"/threads/{thread_id}/messages", after_seq=after_seq, limit=2
        )
        assert page.status_code == 200, page.text
        body = page.json()
        assert set(body) == {"messages", "next_after_seq"}
        seen.extend(row["seq"] for row in body["messages"])
        if body["next_after_seq"] is None:
            break
        after_seq = body["next_after_seq"]
    assert seen == sorted(set(seen)) and len(seen) == 6  # 3 user + 3 assistant


# ---------------------------------------------------------------------------
# /runs — reads and cancel
# ---------------------------------------------------------------------------


async def test_run_events_page_by_seq_and_split_ui_from_internal(user: Session) -> None:
    thread_id = await new_thread(user)
    posted = await user.post(f"/threads/{thread_id}/messages", json={"content": "go"})
    run_id = posted.json()["run_id"]
    await wait_status(user, run_id, "completed")

    page = await user.get(f"/runs/{run_id}/events")
    assert page.status_code == 200, page.text
    body = page.json()
    assert set(body) == {"run_id", "run_status", "events", "next_after_seq"}
    assert body["run_status"] == "completed", "the trace panel needs both in one read"
    types = [event["type"] for event in body["events"]]
    assert types == [
        "run.started",
        "message.started",
        "text.delta",
        "message.completed",
        "run.finished",
    ]
    assert body["next_after_seq"] is None, "a short page means the end"
    # §4's envelope is the wire object here too: one shape for SSE and for REST.
    event = body["events"][0]
    assert set(event) == {
        "v",
        "seq",
        "cursor",
        "ts",
        "thread_id",
        "run_id",
        "source_run_id",
        "type",
        "payload",
    }
    assert [row["seq"] for row in body["events"]] == [1, 3, 4, 5, 6]

    everything = await user.get(f"/runs/{run_id}/events", include_internal=True)
    assert "run.status" in [row["type"] for row in everything.json()["events"]]

    tail = await user.get(f"/runs/{run_id}/events", after_seq=4)
    assert [row["type"] for row in tail.json()["events"]] == [
        "message.completed",
        "run.finished",
    ]

    paged = await user.get(f"/runs/{run_id}/events", limit=1)
    assert paged.json()["next_after_seq"] == 1
    again = await user.get(f"/runs/{run_id}/events", after_seq=1, limit=1)
    assert again.json()["events"][0]["seq"] == 3


async def test_cancel_is_idempotent_and_says_what_it_did(
    user: Session, provider: ProviderFactory
) -> None:
    thread_id = await new_thread(user)
    provider.park = True
    posted = await user.post(f"/threads/{thread_id}/messages", json={"content": "stop"})
    run_id = posted.json()["run_id"]

    first = await user.post(f"/runs/{run_id}/cancel")
    assert first.status_code == 200
    body = first.json()
    assert set(body) == {
        "run_id",
        "status",
        "cancel_requested",
        "requested",
        "interrupted",
        "already_terminal",
    }
    assert body["requested"] is True and body["cancel_requested"] is True
    await wait_status(user, run_id, "cancelled")

    second = await user.post(f"/runs/{run_id}/cancel")
    assert second.status_code == 200, "a repeat is not an error (§7: idempotent)"
    again = second.json()
    # The second call finds a terminal row, so it claims neither the durable bit nor
    # a cancellation to do: `already_terminal` comes from the row, which is why it
    # cannot be wrong the way a flag about "what this call interrupted" can (the
    # supervisor writes the row before its task returns).
    assert again["requested"] is False, again
    assert again["already_terminal"] is True, again
    assert again["status"] == "cancelled" and again["cancel_requested"] is True
    assert again["status"] == "cancelled"

    # The client learns the reason from the stream, and the log carries it: §7's
    # `error` signal follows the terminal event on both delivery paths.
    events = await user.get(f"/runs/{run_id}/events")
    assert [row["type"] for row in events.json()["events"]][-2:] == [
        "run.cancelled",
        "error",
    ]


async def test_an_event_row_from_the_future_is_skipped_not_fatal(
    booted: tuple[FastAPI, Any], user: Session
) -> None:
    """Rows outlive the code that reads them (retention is T13.5), so an event type this
    build never saw must cost one skipped frame and a log line — not a 500 on the whole
    page, and not a caller stranded behind the row it cannot parse."""
    _, runtime = booted
    thread_id = await new_thread(user)
    posted = await user.post(f"/threads/{thread_id}/messages", json={"content": "go"})
    run_id = posted.json()["run_id"]
    await wait_status(user, run_id, "completed")

    owner = await runtime.db.read(
        lambda conn: conn.execute(
            "SELECT user_id FROM run WHERE id = ?", (run_id,)
        ).fetchone()
    )
    from app.core.principal import Principal
    from app.db.event_log import EventInput, EventLogRepo

    principal = Principal(str(owner["user_id"]))
    repo = EventLogRepo(runtime.db)
    before = [row.seq for row in await repo.run_events(principal, run_id)]
    for kind in ("some.future.event", "usage"):
        await repo.append(
            principal,
            EventInput(
                run_id=run_id, thread_id=thread_id, event_type=kind, payload={"n": 1}
            ),
        )

    page = await user.get(f"/runs/{run_id}/events")
    assert page.status_code == 200, page.text
    body = page.json()
    types = [event["type"] for event in body["events"]]
    assert "some.future.event" not in types
    assert types[-1] == "usage", "the walk must continue past the unreadable row"
    assert body["next_after_seq"] is None  # a short page is the end of the run
    assert len(types) == len(before) + 1


async def test_cancel_reports_the_row_even_when_the_manager_says_otherwise(
    booted: tuple[FastAPI, Any], user: Session
) -> None:
    """The window where the two sources of truth differ, forced rather than raced.

    ``RunManager.cancel`` reports what *it* did; the run row reports what *is*. Between
    the supervisor's terminal write and its task returning, those disagree — and the
    response must follow the row, because a client told "already terminal" once and
    "still cancelling" next has no way to render that.

    Built on a standalone router slice (the pattern `app/api/__init__.py` documents):
    the assembled app captures its runner at build time and :class:`app.main.Runtime`
    is frozen by design, so swapping the collaborator here is the only way to make the
    manager misreport on purpose.
    """
    _, runtime = booted
    thread_id = await new_thread(user)
    posted = await user.post(f"/threads/{thread_id}/messages", json={"content": "x"})
    run_id = posted.json()["run_id"]
    await wait_status(user, run_id, "completed")

    from fastapi import FastAPI

    from app.api.runs import build_router as build_runs_router
    from app.auth.deps import require_principal
    from app.core.errors import install_error_handlers
    from app.db.event_log import EventLogRepo
    from app.db.runs import RunRepo

    class Lying:
        async def cancel(self, principal: Any, rid: str, **kw: Any) -> Any:
            from app.agent.runner import CancelOutcome

            return CancelOutcome(
                run_id=rid,
                requested=False,
                interrupted=False,
                already_terminal=False,  # the manager claims there is work left
            )

    # The owner id, straight from the row: `/auth/me` deliberately does not echo an id
    # a client cannot use for anything (§8.2), so the thread row is the source here.
    row = await runtime.db.read(
        lambda conn: conn.execute(
            "SELECT user_id FROM thread WHERE id = ?", (thread_id,)
        ).fetchone()
    )
    slice_app = FastAPI()
    install_error_handlers(slice_app)
    slice_app.include_router(
        build_runs_router(
            RunRepo(runtime.db),
            EventLogRepo(runtime.db),
            Lying(),  # type: ignore[arg-type]
        ),
        prefix=API,
    )
    from app.core.principal import Principal

    slice_app.dependency_overrides[require_principal] = lambda: Principal(
        str(row["user_id"])
    )

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=slice_app), base_url="http://testserver"
    ) as http:
        response = await http.post(f"{API}/runs/{run_id}/cancel")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["already_terminal"] is True, "the row outranks the manager's guess"
    assert body["status"] == "completed" and body["requested"] is False


async def test_foreign_and_unknown_resources_are_all_404(
    user: Session, other_user: Session
) -> None:
    """§8.2: a foreign id and a nonexistent one give the same answer, so the surface
    cannot be walked to discover whose threads exist."""
    mine = await new_thread(user)
    posted = await user.post(f"/threads/{mine}/messages", json={"content": "private"})
    run_id = posted.json()["run_id"]
    await wait_status(user, run_id, "completed")

    for path in (f"/threads/{mine}", f"/threads/{mine}/messages", f"/runs/{run_id}"):
        theirs = await other_user.get(path)
        assert theirs.status_code == 404, (path, theirs.text)
        assert envelope(theirs)["code"] == "not_found"

    assert (await other_user.post(f"/runs/{run_id}/cancel")).status_code == 404
    for path in (
        "/threads/nope",
        "/threads/nope/messages",
        "/runs/nope",
        "/runs/nope/events",
    ):
        missing = await other_user.get(path)
        assert missing.status_code == 404, path


async def test_another_users_data_never_leaks_through_events(user: Session) -> None:
    thread_id = await new_thread(user)
    posted = await user.post(f"/threads/{thread_id}/messages", json={"content": "mine"})
    run_id = posted.json()["run_id"]
    await wait_status(user, run_id, "completed")

    page = await user.get(f"/runs/{run_id}/events")
    assert {row["thread_id"] for row in page.json()["events"]} == {thread_id}
    assert {row["run_id"] for row in page.json()["events"]} == {run_id}


async def test_writes_need_a_session_and_a_csrf_token(
    anonymous: httpx.AsyncClient, user: Session
) -> None:
    """The new routes are inside the middleware chain (§7's whitelist is explicit, so
    anything not listed is gated): without a session the gate answers 401 *before* CSRF
    can answer 403 (§8.3's ordering), and with a session but no token it is the CSRF
    403. The two cases must use different clients, or the cookie jar makes "anonymous"
    a lie."""
    anon = await anonymous.post(f"{API}/threads", json={})
    assert anon.status_code == 401
    assert envelope(anon)["code"] == "unauthenticated"
    anon_read = await anonymous.get(f"{API}/threads")
    assert anon_read.status_code == 401

    no_token = await user.post("/threads", json={}, csrf=False)
    assert no_token.status_code == 403
    assert envelope(no_token)["code"] == "permission_denied"

    reads_are_not_gated = await user.get("/threads")
    assert reads_are_not_gated.status_code == 200


async def test_a_run_outlives_its_request(
    user: Session, provider: ProviderFactory
) -> None:
    """§7's 202: the endpoint returns before the run ends, so the response cannot be
    the run's outcome — and a client that disconnects has not cancelled anything."""
    thread_id = await new_thread(user)
    provider.park = True
    posted = await user.post(
        f"/threads/{thread_id}/messages", json={"content": "keep going"}
    )
    run_id = posted.json()["run_id"]

    still_live = await user.get(f"/threads/{thread_id}")
    assert still_live.json()["active_run"] is not None
    await user.post(f"/runs/{run_id}/cancel")
    await wait_status(user, run_id, "cancelled")


def test_the_openapi_schema_describes_the_new_surface(
    booted: tuple[FastAPI, Any],
) -> None:
    """T5.3 generates TypeScript from this schema, so a model FastAPI cannot describe
    (an unserialisable field, an ambiguous response model) has to fail here rather than
    in the generator — and since the SSE envelope is the same object the events route
    returns, the envelope's shape is asserted at the same time."""
    built, _ = booted
    schema = built.openapi()
    paths = schema["paths"]
    for path in (
        f"{API}/threads",
        f"{API}/threads/{{thread_id}}",
        f"{API}/threads/{{thread_id}}/messages",
        # T8.6: the write that does not start a run. Named here because §7's table and the
        # generated client both come from this schema, and a route FastAPI cannot describe is
        # exactly the failure this test exists to catch.
        f"{API}/threads/{{thread_id}}/steer",
        f"{API}/runs/{{run_id}}",
        f"{API}/runs/{{run_id}}/events",
        f"{API}/runs/{{run_id}}/cancel",
    ):
        assert path in paths, path
    assert "post" in paths[f"{API}/threads"] and "get" in paths[f"{API}/threads"]
    assert set(paths[f"{API}/threads/{{thread_id}}/steer"]["post"]["responses"]) >= {
        "202"
    }, "the steering route answers 202 like its sibling"
    components = schema["components"]["schemas"]
    assert {
        "ThreadView",
        "RunView",
        "RunAccepted",
        "CancelRunResponse",
        "SteerBody",
        "SteerAccepted",
    } <= set(components)
    event = components["Event"]["properties"]
    assert set(event) == {
        "v",
        "seq",
        "cursor",
        "ts",
        "thread_id",
        "run_id",
        "source_run_id",
        "type",
        "payload",
    }
    # §4's frozen value set, reachable from the schema as an enum: the generator's union
    # comes from here, so an empty or non-dotted list would break T5.3 silently.
    wire = components["EventType"]["enum"]
    assert "run.started" in wire and "tool_call.args_delta" in wire
    assert all("." in name or name in {"usage", "error", "heartbeat"} for name in wire)


def test_boot_builds_no_provider_client(booted: tuple[FastAPI, Any]) -> None:
    """Construction is lazy, so a deployment boots without the provider being
    reachable (or the key being valid) and fails on the first run instead — which is
    `config-check`'s job to prevent (§8.11), not the boot path's."""
    _, runtime = booted
    assert runtime.clients.stats()["built"] == 0
    assert not runtime.clients.closed
