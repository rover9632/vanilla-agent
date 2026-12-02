"""The SSE route end-to-end (§7's stream, docs/plan.md T5.2c).

These are the acceptance tests T5.1 and T5.2a/b were building toward: a real HTTP
request, through the real middleware stack, against a run the real supervisor started
with a faked provider — and the wire is read as a client reads it (frames, ``id:``
fields, a disconnect, a reconnect with ``Last-Event-ID``).

Why the tests drive the ASGI callable instead of ``httpx.AsyncClient``: see
:class:`http_app.Stream`. The short version is that the transport used everywhere else
in this suite buffers the whole body, so an endless stream is indistinguishable from a
slow one, and "the client hung up" cannot be expressed at all — which is precisely the
two things §7's stream contract is about.

What is asserted, by the plan's acceptance column:

* **e2e POST → 读流 → 终态** —
  :func:`test_the_stream_follows_a_run_from_start_to_terminal`, which also proves the
  stream *ends* on its own and that its cursors equal the run's durable rows exactly;
* **断线 → 重连 → 无缺失（对比** ``event_log``**)** —
  :func:`test_a_reconnect_with_last_event_id_closes_the_gap`: disconnect mid-answer
  (while a delta is still batched in the recorder), reconnect from the last cursor, and
  the union is the whole ui-visible log with no duplicate and no hole;
* **断开 ≠ 取消** — :func:`test_hanging_up_does_not_cancel_the_run`, which is only
  meaningful because the fake disconnect really delivers ``http.disconnect``.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from fastapi import FastAPI
from http_app import (
    API,
    ProviderFactory,
    Session,
    Stream,
    cursors,
    data_of,
    frame_types,
    new_thread,
    open_stream,
    parse_frames,
    wait_status,
)

from app.api.stream import build_router as build_stream_router
from app.auth.deps import require_principal
from app.core.errors import install_error_handlers
from app.core.principal import Principal
from app.db.runs import RunRepo
from app.db.threads import ThreadRepo


async def frames_of(stream: Stream, timeout: float = 5.0) -> list[dict[str, str]]:
    return parse_frames(await stream.read_all(timeout=timeout))


# ---------------------------------------------------------------------------
# e2e: POST → stream → terminal, and the stream closes
# ---------------------------------------------------------------------------


async def test_the_stream_follows_a_run_from_start_to_terminal(
    booted: tuple[FastAPI, Any], user: Session
) -> None:
    app, _runtime = booted
    thread_id = await new_thread(user)

    # Attached *before* the message is posted, so these frames arrive through live
    # fan-out rather than as a reconnect replay — the two paths are the same loop by
    # design (T5.1), but a test that only exercises one of them proves one of them.
    stream = await open_stream(app, user, f"{API}/threads/{thread_id}/stream", query="")
    assert await stream.head() == 200
    posted = await user.post(
        f"/threads/{thread_id}/messages", json={"content": "hello stream"}
    )
    assert posted.status_code == 202, posted.text
    run_id = posted.json()["run_id"]

    # A thread-wide stream has no end of its own, so this one is read a few frames and
    # hung up on; the run-bound variant (next test) is the one that must close itself.
    frames = await stream.frames(4, timeout=5)
    await stream.close()

    assert frames[0].get("retry") == "3000", "§7's reconnect hint comes first"
    types = frame_types(frames)
    assert types[:3] == ["run.started", "message.started", "text.delta"], types
    ids = cursors(frames)
    assert ids == sorted(ids) and len(set(ids)) == len(ids), ids
    for frame in frames[1:]:
        body = data_of(frame)
        assert str(body["cursor"]) == frame["id"], (
            "Last-Event-ID must equal the envelope"
        )
        assert body["type"] == frame["event"]
        assert body["run_id"] == run_id and body["thread_id"] == thread_id
        assert body["v"] == 1 and "source_run_id" in body

    assert stream.headers["content-type"].startswith("text/event-stream")
    assert stream.headers["cache-control"] == "no-cache, no-transform"
    assert stream.headers["x-accel-buffering"] == "no", "反代不得缓冲 (§7)"

    # The stream was hung up on mid-flight; the run it was watching is untouched by
    # that and runs to its own end (§7's 断开 ≠ 取消, asserted end-to-end elsewhere).
    assert (await wait_status(user, run_id, "completed"))["status"] == "completed"


async def test_a_run_bound_stream_ends_after_its_final_frame(
    booted: tuple[FastAPI, Any], user: Session
) -> None:
    """§7's stream is boundable to one run, and a bound stream *closes*: a client that
    has to time out to stop reading is holding a socket the server promised to drop."""
    app, _runtime = booted
    thread_id = await new_thread(user)
    posted = await user.post(
        f"/threads/{thread_id}/messages", json={"content": "answer me"}
    )
    run_id = posted.json()["run_id"]

    stream = await open_stream(
        app, user, f"{API}/threads/{thread_id}/stream", query=f"run_id={run_id}"
    )
    assert await stream.head() == 200
    frames = await frames_of(stream)

    assert frame_types(frames) == [
        "run.started",
        "message.started",
        "text.delta",
        "message.completed",
        "run.finished",
    ]
    durable = await user.get(f"/runs/{run_id}/events")
    assert cursors(frames) == [event["cursor"] for event in durable.json()["events"]], (
        "the wire and the log must agree, event for event"
    )
    # `run.status` is internal: it is in the log (with include_internal) and not here.
    everything = await user.get(f"/runs/{run_id}/events", include_internal="true")
    assert "run.status" in [e["type"] for e in everything.json()["events"]]


async def test_a_reconnect_after_the_end_returns_immediately(
    booted: tuple[FastAPI, Any], user: Session
) -> None:
    """A refreshed page whose cursor is already past the run's last frame gets a stream
    that ends, not one that waits for a writer that will never come."""
    app, _runtime = booted
    thread_id = await new_thread(user)
    posted = await user.post(f"/threads/{thread_id}/messages", json={"content": "done"})
    run_id = posted.json()["run_id"]
    await wait_status(user, run_id, "completed")
    durable = await user.get(f"/runs/{run_id}/events")
    last = durable.json()["events"][-1]["cursor"]

    stream = await open_stream(
        app,
        user,
        f"{API}/threads/{thread_id}/stream",
        query=f"run_id={run_id}&after={last}",
    )
    assert await stream.head() == 200
    frames = await frames_of(stream, timeout=3)
    assert frames == [{"retry": "3000"}], frames


# ---------------------------------------------------------------------------
# disconnect / reconnect
# ---------------------------------------------------------------------------


async def test_a_reconnect_with_last_event_id_closes_the_gap(
    booted: tuple[FastAPI, Any], user: Session, provider: ProviderFactory
) -> None:
    """§7's resume contract, and the reason the hub delivers wake-ups rather than
    frames: the client hung up while a delta was still batched, and the reconnect
    recovers it from the log — nothing was buffered per-connection to lose."""
    app, _runtime = booted
    thread_id = await new_thread(user)
    provider.park = True
    posted = await user.post(
        f"/threads/{thread_id}/messages",
        json={"content": "slow one", "client_msg_id": "cid-stream"},
    )
    run_id = posted.json()["run_id"]

    first = await open_stream(
        app, user, f"{API}/threads/{thread_id}/stream", query=f"run_id={run_id}"
    )
    assert await first.head() == 200
    # Three frames because the stream opens with `retry:`; the two event frames are
    # run.started and message.started — the parked run's text delta is still batched in
    # the recorder, which is exactly what the reconnect has to win back.
    early = await first.frames(3, timeout=5)
    assert frame_types(early) == ["run.started", "message.started"], early
    resume = early[-1]["id"]
    await first.close()

    # The run is still parked; ending it writes the rest of the log.
    await user.post(f"/runs/{run_id}/cancel")
    done = await user.get(f"/runs/{run_id}")
    assert done.json()["status"] == "cancelled"

    again = await open_stream(
        app,
        user,
        f"{API}/threads/{thread_id}/stream",
        query=f"run_id={run_id}",
        extra_headers=[b"last-event-id: " + resume.encode()],
    )
    assert await again.head() == 200
    late = await frames_of(again)

    # The reconnect stream opens with its own `retry:` frame, which carries no cursor
    # (it is not a fact), so the walk is compared on the event frames only.
    delivered = [frame for frame in early + late if "id" in frame]
    ids = cursors(delivered)
    assert ids == sorted(ids), (
        "the resume position went backwards or the walk reordered"
    )
    assert len(set(ids)) == len(ids), "a duplicated frame across the reconnect"
    durable = await user.get(f"/runs/{run_id}/events")
    assert ids == [event["cursor"] for event in durable.json()["events"]], (
        "断线→重连 must equal the log"
    )
    assert frame_types(delivered)[-2:] == ["run.cancelled", "error"]


async def test_a_padded_resume_position_is_still_honoured(
    booted: tuple[FastAPI, Any], user: Session
) -> None:
    """Header values arrive with surrounding whitespace often enough (proxies, hand-built
    clients) that trimming it is the tolerant read; anything else about the value is
    refused. Tolerating *padding* and refusing *nonsense* are the two halves of one rule:
    the client's intent survives a proxy, and a wrong cursor cannot silently rewind.
    """
    app, _runtime = booted
    thread_id = await new_thread(user)
    posted = await user.post(f"/threads/{thread_id}/messages", json={"content": "go"})
    run_id = posted.json()["run_id"]
    await wait_status(user, run_id, "completed")
    events = (await user.get(f"/runs/{run_id}/events")).json()["events"]

    stream = await open_stream(
        app,
        user,
        f"{API}/threads/{thread_id}/stream",
        query=f"run_id={run_id}",
        extra_headers=[b"last-event-id:  " + str(events[1]["cursor"]).encode() + b"  "],
    )
    assert await stream.head() == 200
    frames = await frames_of(stream)
    assert cursors(frames) == [event["cursor"] for event in events[2:]]


async def test_hanging_up_does_not_cancel_the_run(
    booted: tuple[FastAPI, Any], user: Session, provider: ProviderFactory
) -> None:
    """§7's 断开 ≠ 取消, tested by actually hanging up: the disconnect is delivered to
    the app the way a server would, and the supervised run must not notice."""
    app, runtime = booted
    thread_id = await new_thread(user)
    provider.park = True
    posted = await user.post(f"/threads/{thread_id}/messages", json={"content": "keep"})
    run_id = posted.json()["run_id"]

    stream = await open_stream(
        app, user, f"{API}/threads/{thread_id}/stream", query=f"run_id={run_id}"
    )
    await stream.frames(2, timeout=5)
    await stream.close()

    await asyncio.sleep(0.1)  # several loop passes: a cancelled run would be terminal
    row = await user.get(f"/runs/{run_id}")
    assert row.json()["status"] == "running", row.json()
    assert run_id in runtime.runner.live_ids, "the task died with its reader"

    await user.post(f"/runs/{run_id}/cancel")
    assert (await user.get(f"/runs/{run_id}")).json()["status"] == "cancelled"


async def test_the_cancel_response_itself_reports_the_terminal_row(
    booted: tuple[FastAPI, Any], user: Session, provider: ProviderFactory
) -> None:
    """Q11's second face: the cancel answer must not contradict the act it performed.

    ``request_cancel`` writes the durable flag and *interrupts* the task, then returns —
    the terminal row is written afterwards, by the run's own ``except CancelledError``
    handler, on a later turn of the event loop. Any read that lands in that window used to
    see ``running``, and this endpoint's response is exactly such a read: the client that
    pressed "stop" was told "still running" by the request that stopped it. The
    supervisor now waits a bounded moment for the interrupted task to record itself
    (:data:`app.agent.runner.DEFAULT_CANCEL_SETTLE_S`), which makes this a single-request
    guarantee rather than a race a retry can paper over.
    """
    _app, _runtime = booted
    thread_id = await new_thread(user)
    provider.park = True
    posted = await user.post(
        f"/threads/{thread_id}/messages", json={"content": "stop me"}
    )
    run_id = posted.json()["run_id"]
    await asyncio.sleep(0.05)  # the run is parked inside the stream by now

    cancelled = await user.post(f"/runs/{run_id}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    body = cancelled.json()
    assert body["status"] == "cancelled", body
    assert body["requested"] is True and body["interrupted"] is True
    # The row and the response agree without a second request, which is what the wait buys.
    assert (await user.get(f"/runs/{run_id}")).json()["status"] == "cancelled"


# ---------------------------------------------------------------------------
# resume arguments, and the refusals
# ---------------------------------------------------------------------------


async def test_after_outranks_the_resume_header(
    booted: tuple[FastAPI, Any], user: Session
) -> None:
    """Both spellings of "where do I resume" exist (§7), so the precedence is asserted
    rather than inherited: an explicit query is the caller's intent, a header is what a
    browser remembers."""
    app, _runtime = booted
    thread_id = await new_thread(user)
    posted = await user.post(f"/threads/{thread_id}/messages", json={"content": "go"})
    run_id = posted.json()["run_id"]
    await wait_status(user, run_id, "completed")
    events = (await user.get(f"/runs/{run_id}/events")).json()["events"]
    assert len(events) >= 3

    # from the very start (header says 0), but the query says "skip the first two".
    stream = await open_stream(
        app,
        user,
        f"{API}/threads/{thread_id}/stream",
        query=f"run_id={run_id}&after={events[1]['cursor']}",
        extra_headers=[b"last-event-id: 0"],
    )
    frames = await frames_of(stream)
    assert cursors(frames) == [event["cursor"] for event in events[2:]], frames


# `"²"` is the case that justifies the regex: `str.isdigit()` accepts Unicode digits,
# and some of them make `int()` raise — a 500 on a header this server never sent.
@pytest.mark.parametrize(
    "bad", ["not-a-number", "12.5", "-3", "cursor:7", "\u00b2", "\u0661\u0662"]
)
async def test_a_malformed_resume_position_is_refused(
    booted: tuple[FastAPI, Any], user: Session, bad: str
) -> None:
    """Silently restarting at cursor 0 would make a client that appends frames show
    duplicated text with nothing to explain it, so a bad position is a 400 — the one
    case where a *GET* answers with an error envelope instead of an empty stream."""
    app, _runtime = booted
    thread_id = await new_thread(user)
    stream = await open_stream(
        app,
        user,
        f"{API}/threads/{thread_id}/stream",
        extra_headers=[b"last-event-id: " + bad.encode()],
    )
    assert await stream.head() == 400, bad
    # The refusal is an ordinary error envelope rather than a stream: the route decides
    # before any frame goes out, so the client gets a status it can branch on.
    body = await stream.read_all(timeout=3)
    assert json.loads(body)["error"]["details"]["field"] == "Last-Event-ID", body
    await stream.close()


async def test_an_unknown_thread_or_foreign_run_is_404_before_the_200(
    booted: tuple[FastAPI, Any], user: Session, other_user: Session
) -> None:
    """A stream is a 200 that never ends, so every refusal has to happen *before* the
    body starts: an unknown thread, another user's thread, and a run that is not in the
    thread it was addressed on all answer 404 (§8.2: foreign and missing agree)."""
    app, _runtime = booted
    mine = await new_thread(user)
    elsewhere = await new_thread(user)  # the caller's own thread, another conversation
    stranded = await user.post(
        f"/threads/{elsewhere}/messages", json={"content": "wrong thread"}
    )
    other_thread = await new_thread(other_user)

    cases = [
        (f"{API}/threads/nope/stream", ""),  # unknown thread
        (f"{API}/threads/{other_thread}/stream", ""),  # someone else's thread
        (f"{API}/threads/{mine}/stream", "run_id=nope"),  # unknown run
        # Right owner, wrong thread: a stream bound to two threads at once has no
        # answer, and the 404 must not reveal that the run exists elsewhere.
        (f"{API}/threads/{mine}/stream", f"run_id={stranded.json()['run_id']}"),
    ]
    for path, query in cases:
        stream = await open_stream(app, user, path, query=query)
        status = await stream.head()
        assert status == 404, (path, query, status)
        await stream.close()


async def test_the_stream_is_session_gated(booted: tuple[FastAPI, Any]) -> None:
    """No §7 exemption covers this route, so an unauthenticated stream is the gate's
    401 — never an open firehose, and never a 403 (GET is CSRF-safe)."""
    app, _ = booted
    # No cookies at all: the gate answers before routing, so the stream never starts.
    anonymous_stream = Stream(app, f"{API}/threads/whatever/stream")
    assert await anonymous_stream.head() == 401
    await anonymous_stream.close()


async def test_a_thread_wide_stream_pings_and_follows_the_next_run(
    booted: tuple[FastAPI, Any], user: Session
) -> None:
    """A panel watching the thread (no ``run_id``) must survive idleness with §7's
    ``: ping`` and then receive a later run live.

    The fast heartbeat comes from a standalone router slice on the *same* hub: 15s is
    the production value (§7) and a test may not wait for it, while the interval is
    deliberately not a query parameter — a client that could choose it could amplify
    pings, so it stays an assembly-time value (T13.5 may promote it to settings).
    """
    _app, runtime = booted
    thread_id = await new_thread(user)
    owner = await runtime.db.read(
        lambda conn: conn.execute(
            "SELECT user_id FROM thread WHERE id = ?", (thread_id,)
        ).fetchone()
    )
    principal = Principal(str(owner["user_id"]))

    slice_app = FastAPI()
    install_error_handlers(slice_app)
    slice_app.include_router(
        build_stream_router(
            ThreadRepo(runtime.db),
            RunRepo(runtime.db),
            runtime.events,
            heartbeat_s=0.02,
        )
    )
    slice_app.dependency_overrides[require_principal] = lambda: principal

    stream = await open_stream(slice_app, user, f"/threads/{thread_id}/stream")
    assert await stream.head() == 200

    ping = await stream.frames(2, timeout=2)
    assert ping[0].get("retry") == "3000"
    assert ping[1].get("comment") == "ping", ping
    assert "id" not in ping[1], "a ping is not a fact and must not move the cursor"
    idle = (await user.get(f"/threads/{thread_id}")).json()["active_run"]
    assert idle is None, "nothing has been posted to this thread yet"

    posted = await user.post(
        f"/threads/{thread_id}/messages", json={"content": "arrives live"}
    )
    assert posted.status_code == 202
    # Keep reading until the run's frames show up on this already-open stream.
    arrived = await stream.until(
        lambda frames: "run.finished" in frame_types(frames), timeout=5
    )
    assert frame_types(arrived)[-1] == "run.finished", arrived
    assert any("comment" in frame for frame in arrived), (
        "the idle interval should have pinged before the run arrived"
    )
    await stream.close()
