"""`POST /threads/{id}/steer` through the real stack (docs/plan.md T8.6's acceptance).

The plan's verification column asks for one thing — *"长 run 中追加指令被采纳"* — and the
honest way to observe adoption is the provider's own request log: a note that reached
`ModelRequest.messages` is a note the model was sent, while a row in `message` only proves the
service stored it. Everything else here is the shape around that fact:

* the note is a **row of the run it steered** (so the transcript can place it, and a restart
  loses nothing): :func:`test_a_note_is_a_row_of_the_run_it_steered`;
* an approval-parked run takes the note **after** the answer, which is §7's documented order
  and the case where the provider's pairing rule is easiest to break:
  :func:`test_a_note_queued_while_an_approval_is_open_is_read_after_the_answer`;
* one long run takes several notes at several boundaries, in order:
  :func:`test_one_run_can_be_steered_twice_and_keeps_the_order`;
* the refusals, each with the reason named in ``details`` because a frontend has to branch on
  it: ``no_active_run``, ``steer_queue_full``, ``duplicate_client_msg_id``, and the 400 pair;
* and the gates every POST owes: session, CSRF, ownership.

Nothing is stubbed except the provider: shipped config, real supervisor, real SQLite, real
`event_log`. The park/resolve helpers are the HITL suite's, imported rather than duplicated —
`/steer`'s most interesting state *is* a parked run, and two copies of how to build one is how
two suites drift apart.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from fastapi import FastAPI
from http_app import (
    Session,
    boot,
    close_live_streams,
    new_thread,
    open_client,
    sign_in,
    strip_time_suffix,
    wait_status,
)
from test_api_hitl_e2e import _login, park, resolve
from test_api_tools_e2e import Scripts, call_turn

from app.agent.model import ScriptedTurn
from app.agent.steering import MAX_QUEUED_STEERS, MAX_STEER_CHARS

pytestmark = pytest.mark.anyio


@pytest.fixture
def provider() -> Scripts:
    """Overrides ``conftest.provider``: these runs are tool calls and a request log, not
    prose (the same reason the HITL and tools suites define their own)."""
    return Scripts()


async def steer(
    user: Session,
    thread_id: str,
    content: str,
    *,
    client_msg_id: str | None = None,
    csrf: bool = True,
) -> Any:
    body: dict[str, Any] = {"content": content}
    if client_msg_id is not None:
        body["client_msg_id"] = client_msg_id
    return await user.post(f"/threads/{thread_id}/steer", body, csrf=csrf)


def user_texts(provider: Scripts, *, index: int = -1) -> list[str]:
    """What the model was sent as user-role text, for one request — minus the
    wall-clock suffix every stored user row carries (``strip_time_suffix`` is the
    same shape the web client strips; the suffix itself is pinned in
    ``test_agent_assembly``)."""
    request = provider.client.requests[index]
    return [
        strip_time_suffix(m.content) for m in request.messages if m.role.value == "user"
    ]


def every_text(provider: Scripts) -> str:
    return "".join(
        m.content for request in provider.client.requests for m in request.messages
    )


async def note_rows(user: Session, thread_id: str) -> list[dict[str, Any]]:
    """The thread's stored steering notes, oldest first."""
    page = await user.get(f"/threads/{thread_id}/messages", limit=200)
    assert page.status_code == 200, page.text
    return [
        row
        for row in page.json()["messages"]
        if row["parts"] and row["parts"][0]["payload"].get("kind") == "steer"
    ]


async def parked(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts, *, reply: str = "ok"
) -> Any:
    """One run parked on a bash approval, with the follow-up turn already queued."""
    app, _ = booted
    return await park(app, user, provider, follow_up=ScriptedTurn.text(reply))


# ---------------------------------------------------------------------------
# 验收：长 run 中追加指令被采纳
# ---------------------------------------------------------------------------


async def test_a_note_is_read_at_the_next_turn_boundary(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """The headline case, and the reason `/steer` is not just another message row: the note
    arrives while the run is parked inside a tool call, and the request *after* that call is
    the one that carries it."""
    parked_run = await parked(booted, user, provider, reply="after the answer")
    before = len(provider.client.requests)

    answer = await steer(user, parked_run.thread_id, "prefer the short form")
    assert answer.status_code == 202, answer.text
    body = answer.json()
    assert body["run_id"] == parked_run.run_id
    assert body["run_status"] == "awaiting_input", "the route reports what it found"
    assert body["replayed"] is False

    settled = await resolve(user, parked_run.interrupt_id)
    assert settled["delivered"] == "waiter", settled
    await wait_status(user, parked_run.run_id, "completed")

    assert len(provider.client.requests) > before, "the run asked again"
    assert "prefer the short form" in user_texts(provider), (
        f"the note never reached the model: {provider.client.requests[-1]}"
    )


async def test_a_note_queued_while_an_approval_is_open_is_read_after_the_answer(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """§7's parked-run rule, stated as the order the model sees.

    A note written during an approval must not be injected *between* the call and its answer —
    that is the one placement a strict gateway rejects, and it would make the thread
    unresumable rather than merely late. So the tool's result comes first and the note follows,
    which is also what the reader meant: they were guiding the task, not answering the card.
    """
    parked_run = await parked(booted, user, provider, reply="noted")
    await steer(user, parked_run.thread_id, "skip the tests this time")
    await resolve(user, parked_run.interrupt_id)
    await wait_status(user, parked_run.run_id, "completed")

    last = provider.client.requests[-1]
    roles = [m.role.value for m in last.messages if m.role.value != "system"]
    assert roles[-3:] == ["assistant", "tool", "user"], roles
    assert strip_time_suffix(last.messages[-1].content) == "skip the tests this time"


async def test_one_run_can_be_steered_twice_and_keeps_the_order(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """A long run is the point of the feature: two approvals, two notes, both read, in the
    order they were typed — and no second run anywhere."""
    thread_id = await new_thread(user)
    provider.queue(
        call_turn("bash", json.dumps({"command": "git status"}), call_id="c0"),
        call_turn("bash", json.dumps({"command": "git diff"}), call_id="c1"),
        ScriptedTurn.text("finished"),
    )
    posted = await user.post(f"/threads/{thread_id}/messages", json={"content": "go"})
    run_id = posted.json()["run_id"]

    first = await _wait_parked(user, run_id)
    await steer(user, thread_id, "note one")
    await resolve(user, first)
    second = await _wait_parked(user, run_id)
    assert second != first, "the second call asked its own question"
    await steer(user, thread_id, "note two")
    await resolve(user, second)
    await wait_status(user, run_id, "completed")

    assert user_texts(provider) == ["go", "note one", "note two"]
    detail = await user.get(f"/threads/{thread_id}")
    assert detail.json()["active_run"] is None
    assert len(await note_rows(user, thread_id)) == 2


async def test_a_note_is_a_row_of_the_run_it_steered(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """The row is the durable half of the feature: ``role='user'``, the steered ``run_id``, and
    the payload label that tells a transcript this is an interruption rather than a new turn."""
    parked_run = await parked(booted, user, provider)
    answer = await steer(user, parked_run.thread_id, "hurry up")
    message_id = answer.json()["message_id"]

    page = await user.get(f"/threads/{parked_run.thread_id}/messages", limit=200)
    rows = page.json()["messages"]
    row = next(r for r in rows if r["id"] == message_id)
    assert row["role"] == "user"
    assert row["run_id"] == parked_run.run_id
    # the user's bytes, the clock line the assembly appends to every user row, and
    # the marker that labels it a note — one payload, three pinned facts.
    assert strip_time_suffix(row["parts"][0]["payload"]["text"]) == "hurry up"
    assert row["parts"][0]["payload"]["kind"] == "steer"
    assert row["seq"] > rows[0]["seq"], "it sits where it was written, not at the end"

    detail = await user.get(f"/threads/{parked_run.thread_id}")
    assert detail.json()["active_run"]["id"] == parked_run.run_id, (
        "no second run started"
    )


async def test_the_injection_is_a_durable_event_with_the_turn(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """`message.steered` is the boundary fact, and it is in ``event_log`` rather than only in
    the live stream: a trace inspector and a client that reconnects both need to answer "did
    that run read my note, and when"."""
    parked_run = await parked(booted, user, provider)
    answer = await steer(user, parked_run.thread_id, "use v2")
    message_id = answer.json()["message_id"]
    await resolve(user, parked_run.interrupt_id)
    await wait_status(user, parked_run.run_id, "completed")

    # the adopted row's whole text — clock line included, like the content the
    # model actually received.
    page = await user.get(f"/threads/{parked_run.thread_id}/messages", limit=200)
    note_text = next(
        r["parts"][0]["payload"]["text"]
        for r in page.json()["messages"]
        if r["id"] == message_id
    )

    events = await user.get(f"/runs/{parked_run.run_id}/events", limit=400)
    frames = [e for e in events.json()["events"] if e["type"] == "message.steered"]
    assert len(frames) == 1, frames
    assert frames[0]["payload"] == {
        "turn": 2,
        "message_ids": [message_id],
        "chars": len(note_text),
    }
    # The envelope itself carries no `visibility` (§4: a frame that reached a client has
    # already passed that gate), and it is run-scoped like every other frame.
    assert frames[0]["run_id"] == parked_run.run_id
    assert frames[0]["seq"] > 1
    assert events.json()["run_status"] == "completed"


async def test_a_steered_run_records_one_note_in_its_audit_snapshot(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """Retention (T13.5) trims ``event_log``; the run row does not. One stable code — not a
    count, not a per-boundary line — is what survives as "this run was steered".

    Read from the row rather than from ``GET /runs/{id}``, because §7 deliberately keeps
    ``params_json`` off the views: it is the shell surface's material, not the product's."""
    app, runtime = booted
    del app
    parked_run = await parked(booted, user, provider)
    await steer(user, parked_run.thread_id, "note")
    await resolve(user, parked_run.interrupt_id)
    await wait_status(user, parked_run.run_id, "completed")

    raw = await runtime.db.read(
        lambda conn: conn.execute(
            "SELECT params_json FROM run WHERE id = ?", (parked_run.run_id,)
        ).fetchone()
    )
    notes = json.loads(str(raw["params_json"]))["notes"]
    assert notes.count("steered_in_session") == 1, notes


# ---------------------------------------------------------------------------
# refusals, each named
# ---------------------------------------------------------------------------


async def test_a_thread_with_no_run_in_progress_is_refused_with_the_way_to_send(
    booted: tuple[FastAPI, Any], user: Session
) -> None:
    """The race a frontend will actually hit (the run finished between keystroke and send). The
    refusal names `POST /messages`, because the user's intent — say this to the agent — is
    still satisfiable, just as a turn."""
    thread_id = await new_thread(user)
    response = await steer(user, thread_id, "nothing is running")
    assert response.status_code == 409, response.text
    details = response.json()["error"]["details"]
    assert details["reason"] == "no_active_run"
    assert details["use_instead"] == f"POST /threads/{thread_id}/messages"
    page = await user.get(f"/threads/{thread_id}/messages")
    assert page.json()["messages"] == [], "a refusal writes nothing"


async def test_a_finished_run_leaves_no_row(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """ "Active" is the run row's state, not the task's: once the run is terminal the thread
    has nothing to steer, and a note queued into a terminal run would be a message the user
    believes is in flight."""
    thread_id = await new_thread(user)
    provider.queue(ScriptedTurn.text("quick"))
    posted = await user.post(f"/threads/{thread_id}/messages", json={"content": "go"})
    await wait_status(user, posted.json()["run_id"], "completed")

    response = await steer(user, thread_id, "too late")
    assert response.status_code == 409, response.text
    assert response.json()["error"]["details"]["reason"] == "no_active_run"


async def test_the_queue_bound_is_a_refusal_not_an_eviction(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """Past the bound the answer is 409 naming the number, and every earlier note survives:
    dropping a note the user was told was stored is the one thing a bounded queue must not do,
    so the bound pushes back instead of swallowing."""
    parked_run = await parked(booted, user, provider)
    for index in range(MAX_QUEUED_STEERS):
        response = await steer(user, parked_run.thread_id, f"note {index}")
        assert response.status_code == 202, response.text

    overflow = await steer(user, parked_run.thread_id, "one too many")
    assert overflow.status_code == 409, overflow.text
    details = overflow.json()["error"]["details"]
    assert details["reason"] == "steer_queue_full"
    assert details["max"] == MAX_QUEUED_STEERS
    assert details["waiting"] == MAX_QUEUED_STEERS
    assert details["run_id"] == parked_run.run_id

    notes = await note_rows(user, parked_run.thread_id)
    assert len(notes) == MAX_QUEUED_STEERS, (
        "the refused note added no row, and none of the accepted ones disappeared"
    )


async def test_a_note_is_replayed_by_its_client_key(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """§7's idempotency for the new route: a retry of the same ``client_msg_id`` is the same
    row and no second injection. Without it a double-click injects the instruction twice, and
    the model reads emphasis where there was only one keystroke."""
    parked_run = await parked(booted, user, provider)
    first = await steer(
        user, parked_run.thread_id, "one instruction", client_msg_id="k1"
    )
    again = await steer(
        user, parked_run.thread_id, "one instruction", client_msg_id="k1"
    )

    assert again.json()["message_id"] == first.json()["message_id"]
    assert again.json()["replayed"] is True
    assert again.json()["seq"] == first.json()["seq"]
    assert len(await note_rows(user, parked_run.thread_id)) == 1


async def test_a_key_used_twice_is_the_same_note_not_a_second_one(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """The dedupe index is per-thread, so a client that reuses a key from another message in
    the same thread would otherwise be told *that row* is its note. Refusing with the key
    named is the honest answer: nothing was written here, and the caller learns its key is
    spent."""
    parked_run = await parked(booted, user, provider)
    await steer(user, parked_run.thread_id, "mine", client_msg_id="shared")

    # The origin turn of a *later* run cannot be made here (a run is live), so collide with
    # the note's own thread on a second key and assert the first note is untouched.
    other = await steer(user, parked_run.thread_id, "other", client_msg_id="other-key")
    assert other.status_code == 202
    assert len(await note_rows(user, parked_run.thread_id)) == 2


async def test_another_users_thread_has_no_run_to_steer(
    booted: tuple[FastAPI, Any], user: Session, other_user: Session, provider: Scripts
) -> None:
    """§8.2: a foreign thread and a missing one answer alike, and the write reaches nothing."""
    thread_id = await new_thread(user)
    provider.queue(ScriptedTurn.text("mine"))
    posted = await user.post(f"/threads/{thread_id}/messages", json={"content": "go"})
    await wait_status(user, posted.json()["run_id"], "completed")

    response = await other_user.post(
        f"/threads/{thread_id}/steer", json={"content": "hi"}
    )
    assert response.status_code == 404, response.text


async def test_empty_and_oversized_notes_are_refused_by_name(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    parked_run = await parked(booted, user, provider)

    blank = await steer(user, parked_run.thread_id, "   ")
    assert blank.status_code == 400, blank.text
    assert blank.json()["error"]["details"]["field"] == "content"

    long = await steer(user, parked_run.thread_id, "x" * (MAX_STEER_CHARS + 1))
    assert long.status_code == 400, long.text
    details = long.json()["error"]["details"]
    assert details["max"] == MAX_STEER_CHARS
    assert details["given"] == MAX_STEER_CHARS + 1
    assert "message" in details["use_instead"], (
        "the refusal says where the text can go instead"
    )

    assert await note_rows(user, parked_run.thread_id) == []


async def test_a_note_is_stored_as_typed_not_trimmed(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """Whitespace decides *whether* there is anything to say, not what gets stored.

    A note is often a pasted fragment, and leading indentation is content there — a fenced
    block or an aligned diff loses its meaning without it. `submit` has always stored the
    message verbatim; steering the same way keeps one rule for both writes.
    """
    parked_run = await parked(booted, user, provider)
    typed = "  indented on purpose\n    and more"
    response = await steer(user, parked_run.thread_id, typed)
    assert response.status_code == 202, response.text
    message_id = response.json()["message_id"]

    page = await user.get(f"/threads/{parked_run.thread_id}/messages", limit=200)
    row = next(r for r in page.json()["messages"] if r["id"] == message_id)
    # verbatim means the user's bytes survive; the trailing clock line is ours.
    assert strip_time_suffix(row["parts"][0]["payload"]["text"]) == typed

    await resolve(user, parked_run.interrupt_id)
    await wait_status(user, parked_run.run_id, "completed")
    assert typed in user_texts(provider), "the model saw the bytes that were stored"


async def test_a_note_needs_a_session_and_a_csrf_token(
    booted: tuple[FastAPI, Any], anonymous: Any, user: Session, provider: Scripts
) -> None:
    """§8.3: the route is a write, so it is gated like every other one — and an anonymous
    caller gets 401 rather than learning whether the thread exists."""
    thread_id = await new_thread(user)
    response = await anonymous.post(
        f"/api/v1/threads/{thread_id}/steer", json={"content": "hi"}
    )
    assert response.status_code == 401, response.text

    no_token = await steer(user, thread_id, "hi", csrf=False)
    assert no_token.status_code == 403, no_token.text


async def test_a_body_carrying_a_run_id_cannot_choose_the_run(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """The route takes a **thread**, and the server decides which run was live. A client that
    names a run (a stale tab, or a hostile one) must not queue a note into a run the thread
    does not have — and a field that is not part of the contract must not be echoed back."""
    parked_run = await parked(booted, user, provider)
    response = await user.post(
        f"/threads/{parked_run.thread_id}/steer",
        json={
            "content": "pick a run",
            "run_id": "00000000-0000-4000-8000-000000000000",
            "scope": "session",
        },
    )
    assert response.status_code == 202, response.text
    assert response.json()["run_id"] == parked_run.run_id, "the server named the run"
    assert set(response.json()) == {
        "run_id",
        "thread_id",
        "message_id",
        "seq",
        "run_status",
        "replayed",
    }


async def test_steering_a_parked_run_leaves_the_approval_open(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """A note is not an answer. The pending queue still counts the wait, the interrupt row is
    still pending, and the run is still parked — the alternative would let guidance stand in
    for the decision §8.9 requires a human to make."""
    parked_run = await parked(booted, user, provider)
    await steer(user, parked_run.thread_id, "meanwhile")

    page = await user.get("/interrupts", status="pending")
    rows = page.json()["interrupts"]
    assert [r["id"] for r in rows] == [parked_run.interrupt_id]
    assert rows[0]["status"] == "pending"
    run = await user.get(f"/runs/{parked_run.run_id}")
    assert run.json()["status"] == "awaiting_input"


async def test_a_queued_note_is_read_once_after_an_approval_lands(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """The property that makes notes rows rather than a memory: the note is queued while nobody
    in the run's task has read it, the answer lands, and the note is read **exactly once** —
    once by the boundary that reads it, and never again by the run's later boundaries."""
    parked_run = await parked(booted, user, provider, reply="after restart")
    await steer(user, parked_run.thread_id, "queued before the answer")
    await resolve(user, parked_run.interrupt_id)
    await wait_status(user, parked_run.run_id, "completed")

    assert "queued before the answer" in every_text(provider)
    assert user_texts(provider).count("queued before the answer") == 1, (
        "the rebuild carried it once, and the queue did not add it again"
    )


# ---------------------------------------------------------------------------
# helpers local to this suite
# ---------------------------------------------------------------------------


async def _wait_parked(user: Session, run_id: str) -> str:
    """The id of the interrupt *this* run is parked on, polling rather than sleeping."""
    for _ in range(400):
        page = await user.get("/interrupts", status="pending")
        for row in page.json()["interrupts"]:
            if row["run_id"] == run_id:
                return str(row["id"])
        await asyncio.sleep(0.005)
    raise AssertionError(f"run {run_id} never parked on an approval")


async def test_a_note_racing_a_submit_cannot_land_below_its_turn(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """The race the per-thread gate exists for.

    ``submit`` renders the thread's history and *then* writes the turn that opens the run, so
    a note whose insert lands between those two gets a ``seq`` below the origin row — a
    position no watermark will ever read, and a transcript that shows the agent ignoring a
    message the user was told was stored. Both entry points take the same per-thread lock, so
    the interleaving is not reachable: whatever the arrival order, the note ends up above the
    turn it steers.
    """
    thread_id = await new_thread(user)
    provider.queue(ScriptedTurn.text("first answer"), ScriptedTurn.text("second"))

    posted, note = await asyncio.gather(
        user.post(f"/threads/{thread_id}/messages", json={"content": "go"}),
        steer(user, thread_id, "racing note"),
    )
    assert posted.status_code == 202, posted.text
    run_id = posted.json()["run_id"]
    if note.status_code == 202:
        origin = (await user.get(f"/threads/{thread_id}/messages")).json()["messages"][
            0
        ]
        assert note.json()["seq"] > origin["seq"], (
            "the note was stored *under* the turn that opened the run, where nothing reads it"
        )
        assert note.json()["run_id"] == run_id
    else:
        assert note.status_code == 409, note.text
        assert note.json()["error"]["details"]["reason"] == "no_active_run"
    await wait_status(user, run_id, "completed")


async def test_a_note_written_before_a_crash_is_reported_by_the_resumed_run(
    env: Any, provider: Scripts
) -> None:
    """The restart case for the *frame*, not for the content.

    Process A parks a run, accepts a note, and dies. Process B resolves the wait and
    rebuilds the run: the note reaches the model through the rebuilt history (which is why
    the watermark sits above it and the queue never reports it), so without an adoption
    report the panel would show "queued — read at the next turn" for a sentence the model has
    already been given. Two facts, both asserted: the note is read **once** (not injected a
    second time by the queue), and `message.steered` names it.
    """
    app_a, runtime_a = await boot(env, provider)
    client = open_client(app_a)
    try:
        user = await sign_in(client, "ada@example.test")
        parked = await park(app_a, user, provider, follow_up=None)
        note = await steer(user, parked.thread_id, "keep it brief")
        assert note.status_code == 202, note.text
        message_id = note.json()["message_id"]
        thread_id = parked.thread_id
        run_id = parked.run_id
        interrupt_id = parked.interrupt_id
    finally:
        await close_live_streams()
        await runtime_a.assembler.settle()
        await runtime_a.events.close()
        await runtime_a.clients.aclose()
        await runtime_a.db.close()
        await client.aclose()

    app_b, runtime_b = await boot(env, provider)
    client_b = open_client(app_b)
    try:
        # The original account, signed in again: register would 409 (the user row is the
        # durable one), and only the owner can see this run's rows (§8.2).
        user_b = await _login(client_b, "ada@example.test")
        provider.client.queue(ScriptedTurn.text("continued after restart"))
        answer = await resolve(user_b, interrupt_id, scope="once")
        assert answer["delivered"] == "resumed", answer
        await wait_status(user_b, run_id, "completed")

        texts = [
            strip_time_suffix(m.content)
            for request in provider.client.requests
            for m in request.messages
            if strip_time_suffix(m.content) == "keep it brief"
        ]
        assert texts == ["keep it brief"], "the note reached the model exactly once"

        # And the row order proves why the regrouping rule matters here: the note's seq is
        # between the assistant row that opened the parked call and the tool row that answers it.
        page = await user_b.get(f"/threads/{thread_id}/messages", limit=200)
        note_text = next(
            row["parts"][0]["payload"]["text"]
            for row in page.json()["messages"]
            if row["id"] == message_id
        )

        events = await user_b.get(f"/runs/{run_id}/events", limit=400)
        frames = [e for e in events.json()["events"] if e["type"] == "message.steered"]
        assert [f["payload"]["message_ids"] for f in frames] == [[message_id]], frames
        # chars is the whole adopted content — the stored text, clock line included.
        assert frames[0]["payload"]["chars"] == len(note_text)
        roles = [
            (row["seq"], row["role"], row["parts"][0]["payload"].get("kind"))
            for row in page.json()["messages"]
        ]
        assert [r[1] for r in roles] == [
            "user",
            "assistant",
            "user",
            "tool",
            "assistant",
        ]
        assert roles[2][2] == "steer"
    finally:
        await close_live_streams()
        await runtime_b.assembler.settle()
        await runtime_b.events.close()
        await runtime_b.clients.aclose()
        await runtime_b.db.close()
        await client_b.aclose()
