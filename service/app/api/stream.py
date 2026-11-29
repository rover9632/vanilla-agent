"""The SSE route (§7's ``GET /threads/{id}/stream``, docs/plan.md T5.2c).

One route, and it is deliberately thin: :meth:`app.agent.sse.EventHub.stream` already
yields complete frames (``retry:``, event frames, ``: ping``), already closes a
run-bound stream after that run's final frame, and already ends a stream for a run
that finished before the connection opened. What this module adds is the §7 contract
around it — the auth-gated lookup, the resume position, and the response headers.

Three positions worth stating:

* **the 404 happens before the 200.** A stream is a 200 response that never ends, so
  an unknown thread or a foreign run cannot be reported once the body has started:
  the thread and (when given) the run are read first, and a miss is an
  :class:`app.core.errors.NotFoundError` on the normal error path. Returning
  ``200 + immediately closed`` would be indistinguishable from "this thread has no
  events yet", which is a legal state a client must be able to tell apart (§8.2's
  missing-and-foreign confluence applies to *whose* resource it is, not to whether
  one exists).
* **``?after=`` outranks ``Last-Event-ID``.** The header is what a browser's
  ``EventSource`` resends automatically; the query parameter is what a caller sets on
  purpose (a fresh panel pointed at the start of a run, a replay from a checkpoint).
  When both are present the explicit one wins, and the rule is written down rather
  than left to whichever code reads first.
* **``heartbeat_s`` is not a query parameter.** The interval is the server's keep-alive
  policy (§7's 15s); accepting it from the client would turn a reconnect loop into a
  ping amplifier. A deployment that wants a different interval changes
  :data:`app.agent.sse.DEFAULT_HEARTBEAT_S`, which is a reviewed value, not a per-
  request one.

The stream is ui-visible only: §4's internal rows (``run.status``) are diagnostics and
belong to ``GET /runs/{id}/events``, which says so with ``include_internal``. And the
route never touches a run — opening, closing, or cancelling it (§7's 断开 ≠ 取消,
invariant #1): disconnecting is asyncio cancelling this response's generator, and
:meth:`app.agent.sse.EventHub.stream`'s teardown releases the subscription, nothing
more.
"""

from __future__ import annotations

import re

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse

from app.agent.sse import (
    DEFAULT_HEARTBEAT_S,
    DEFAULT_READ_LIMIT,
    SSE_HEADERS,
    SSE_MEDIA_TYPE,
    UI_VISIBILITY,
    EventHub,
)
from app.auth.deps import AuthedPrincipal
from app.core.errors import InvalidRequestError, NotFoundError
from app.db.runs import RunRepo
from app.db.threads import ThreadRepo

#: ASCII digits only. ``str.isdigit()`` also accepts Unicode digits, and some of them
#: (``"²"``) pass that check but make ``int()`` raise — which would turn a bad header
#: into a 500 rather than a 400. The cursor is a value this server produced, so anything
#: else is malformed by definition.
_CURSOR_RE = re.compile(r"[0-9]+")


def resolve_cursor(request: Request, after: int | None) -> int:
    """Where to resume: ``?after=`` first, then ``Last-Event-ID``, then the beginning.

    A malformed ``Last-Event-ID`` is refused rather than ignored. Ignoring it would
    silently restart the stream at cursor 0, and a client that appends frames would
    show duplicated text with no explanation — the header only ever carries a value
    this server produced, so anything else is a bug worth a 400 (§4's ``cursor`` is
    ``event_log.id``, a positive integer by construction).
    """
    if after is not None:
        return after
    raw = request.headers.get("last-event-id")
    if raw is None or not raw.strip():
        return 0
    text = raw.strip()
    if not _CURSOR_RE.fullmatch(text):
        raise InvalidRequestError(
            "Last-Event-ID is not a cursor",
            details={"field": "Last-Event-ID", "given": text[:32]},
        )
    return int(text)


def build_router(
    threads: ThreadRepo,
    runs: RunRepo,
    hub: EventHub,
    *,
    heartbeat_s: float = DEFAULT_HEARTBEAT_S,
    read_limit: int = DEFAULT_READ_LIMIT,
) -> APIRouter:
    """``/threads/{id}/stream``. ``heartbeat_s``/``read_limit`` are deployment values
    passed in at assembly, so a test (or T13.5's tuning pass) can change them without
    touching the route body."""
    router = APIRouter()

    @router.get("/threads/{thread_id}/stream")
    async def stream_thread(
        request: Request,
        principal: AuthedPrincipal,
        thread_id: str,
        run_id: str | None = None,
        after: int | None = Query(default=None, ge=0),
    ) -> StreamingResponse:
        """Follow a thread's events, or one run's, from a resume point.

        With ``run_id`` the stream is that run's and ends after its final frame
        (``run.finished``, or the ``error`` that follows a failure/cancellation);
        without it the stream is the whole thread's and stays open until the client
        leaves — which is the shape §7 needs for a panel that keeps listening for the
        next run, and for HITL's long wait (M8).
        """
        thread = await threads.get(principal, thread_id)
        if thread is None:
            raise NotFoundError("thread not found")
        if run_id is not None:
            run = await runs.get(principal, run_id)
            # A run that is not in this thread is the same answer as a run that does
            # not exist: the caller cannot use the difference to learn which run ids
            # belong to someone else (§8.2), and a stream bound to two threads would
            # be unresolvable anyway.
            if run is None or run.thread_id != thread.id:
                raise NotFoundError("run not found")
        cursor = resolve_cursor(request, after)
        return StreamingResponse(
            hub.stream(
                principal,
                thread.id,
                after_cursor=cursor,
                run_id=run_id,
                visibility=UI_VISIBILITY,
                heartbeat_s=heartbeat_s,
                limit=read_limit,
            ),
            media_type=SSE_MEDIA_TYPE,
            headers=dict(SSE_HEADERS),
        )

    return router


__all__ = ["build_router", "resolve_cursor"]
