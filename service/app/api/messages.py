"""Thread-scoped message routes (§7, docs/plan.md T5.2b, widened by T8.6).

``GET  /threads/{id}/messages`` — the durable conversation.
``POST /threads/{id}/messages`` — the one write that starts a run: **202 + a
``run_id``**, never the answer itself.
``POST /threads/{id}/steer`` — the one write that does *not* start a run: a note to the run
that is already going, **202 + the row**, never an acknowledgement that the model read it.

The third route is here rather than in `threads.py` because it is a message write: it creates
a `user` row with the live run's ``run_id`` and nothing else. That is also why it answers 202
and not 200 — the row is the completed act, and reading it is the run's job at its next turn
boundary.

Two shapes are worth stating because a frontend will otherwise guess them wrong:

* **history is rows, in-flight text is the stream.** A run's assistant turn becomes a
  ``message`` row only when it completes (:func:`app.agent.loop.run_turns`: the
  cancelled turn deliberately writes no row — invariant #3, cancellation never pretends
  to be a finished Stop). So a client that refreshes mid-answer reads a history that
  ends at the last *completed* turn and must open §7's stream to see the partial text
  and its ``message.completed{status:"aborted"}``. Merging the two views server-side
  would mean the log stopping being the truth, which is what T5.1 refused to do.
* **202 without awaiting.** The endpoint returns as soon as the rows exist; supervision
  is the process's, not the request's (§7: 断开 ≠ 取消). A client that closes the
  connection has not stopped anything, and a run that outlives the request is the
  normal case, not a leak — that is also what makes HITL's long wait (M8) possible.

``attachments`` (T14.5) is an order-preserving list of staged attachment ids
(``POST /threads/{id}/attachments`` first — ADR-016's two-phase upload). The
list order is the user's stated intent about which attachment comes first;
validation, consumption and the per-message count live in
:meth:`app.agent.assembly.RunAssembler.submit`, so this route stays auth +
HTTP shapes. Refusals carry a named ``details.reason``; the old ``422
unsupported_field`` stub is gone, and the field's shape is no longer a promise
about a resource that does not exist yet.

Everything with run-startup semantics — the idempotent replay, the per-thread
concurrency guard, the snapshot resolution, resource release — is
:meth:`app.agent.assembly.RunAssembler.submit`'s, and this module deliberately holds no
copy of it: the routes below add auth, HTTP shapes, and status codes.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Query, status
from pydantic import BaseModel, ConfigDict, Field

from app.agent.assembly import RunAssembler
from app.auth.deps import AuthedPrincipal
from app.core.errors import NotFoundError
from app.db.messages import Message, MessageRepo
from app.db.threads import ThreadRepo

#: Rows per history page. Smaller than :meth:`app.db.messages.MessageRepo.list`'s own
#: default (200) on purpose: a chat panel pages far more often than a history dump does,
#: so the HTTP-facing number is its own decision, not a restatement of the repo's.
DEFAULT_PAGE = 50
MAX_PAGE = 500


class MessagePartView(BaseModel):
    """One stored part. ``payload`` is verbatim from ``message_part.body_json`` —
    which is already §8.6-redacted, because redaction happens before the row exists
    (:func:`app.agent.sse.redact_payload`), so this view has no filter to apply and a
    reader can trust that what is shown is what was stored."""

    type: Literal["text", "tool_call", "tool_result", "thinking", "image", "file"]
    payload: dict[str, Any]
    artifact_id: str | None


class MessageView(BaseModel):
    id: str
    seq: int
    role: Literal["system", "user", "assistant", "tool"]
    run_id: str | None
    #: Present only when the client supplied one (§7's idempotency key). It is echoed
    #: because a retrying caller needs to recognise the row it already created.
    client_msg_id: str | None
    created_at: str
    parts: list[MessagePartView]


class MessagePage(BaseModel):
    messages: list[MessageView]
    #: Pass as ``after_seq`` for the next page; ``null`` at the end of the thread.
    next_after_seq: int | None


class AttachmentRef(BaseModel):
    """One staged attachment a message consumes (T14.5/ADR-016).

    ``extra="forbid"`` here rather than the module's usual bare model: the
    pre-T14.5 field was a free-form ``dict`` and every generated client that
    outlives this shape will have written *something* into it — a silent extra
    key on the reference would read as "the server accepted my richer shape".
    """

    model_config = ConfigDict(extra="forbid")

    attachment_id: str = Field(min_length=1)


class PostMessageBody(BaseModel):
    content: str
    attachments: list[AttachmentRef] = Field(default_factory=list)
    #: Only the shape is checked here (present, non-empty string); the *length* bound
    #: lives in :mod:`app.agent.assembly` with the rest of the value policy, so the CLI
    #: and resume paths of later milestones get the same answer over the same code.
    client_msg_id: str | None = Field(default=None, min_length=1)


class SteerBody(BaseModel):
    """§7's `/threads/{id}/steer` body: one note to the run that is already going.

    No ``attachments`` field, on purpose: a steering note is a *correction* to the turn
    already opened, not a second opening — T14.5 kept that line even after M14 defined
    what an attachment is (§7: the shape being defined changes nothing about who may
    introduce new material mid-run). No ``run_id`` either — the caller names a **thread**,
    and the server decides which run was live when the row was written; accepting a run id
    would let a stale client queue instructions into a run it believes is live.
    """

    content: str
    client_msg_id: str | None = Field(default=None, min_length=1)


class SteerAccepted(BaseModel):
    """202's body for a steering note: the row, and which run it is waiting on.

    ``run_status`` is the field that makes the wait explainable. ``running`` means the note
    lands at the next turn boundary; ``awaiting_input`` means it lands *after* the pending
    approval is answered (the run is parked inside a tool call, and a user row must not be
    placed between a call and its answer — §4's pairing rule, and
    :func:`app.agent.loop.repair_history`'s regrouping is what keeps the stored order honest
    about it later). Neither is an error, and neither is hidden.

    ``injected`` is **not** reported here, because at this moment it is not known: the note
    is a row, and the loop's boundary is a later event. The `message.steered` frame is the
    record that says the model received it, with the turn that carried it.
    """

    run_id: str
    thread_id: str
    message_id: str
    #: The row's position in the thread, so a client can place the note in its transcript
    #: before the history read returns.
    seq: int
    run_status: str
    replayed: bool


class RunAccepted(BaseModel):
    """202's body: everything a client needs to follow the run and nothing about its
    outcome (which arrives on the stream, §7)."""

    run_id: str
    thread_id: str
    message_id: str
    #: ``True`` when this call matched an earlier ``client_msg_id``: the same run, no
    #: new rows, no new task. A caller cannot tell a network retry from a double-click,
    #: which is exactly the point of the key.
    replayed: bool


def message_view(row: Message) -> MessageView:
    return MessageView(
        id=row.id,
        seq=row.seq,
        role=row.role,  # type: ignore[arg-type]
        run_id=row.run_id,
        client_msg_id=row.client_msg_id,
        created_at=row.created_at,
        parts=[
            MessagePartView(
                type=part.type,  # type: ignore[arg-type]
                payload=dict(part.payload),
                artifact_id=part.artifact_id,
            )
            for part in row.parts
        ],
    )


def build_router(
    threads: ThreadRepo, messages: MessageRepo, assembler: RunAssembler
) -> APIRouter:
    """The ``/threads/{id}/messages`` pair plus ``/threads/{id}/steer``. Mounted under
    ``/api/v1`` by :func:`app.main._build_asgi`; every POST is CSRF-gated like any other
    non-safe method (§8.3), GET never is."""
    router = APIRouter()

    @router.get("/threads/{thread_id}/messages", response_model=MessagePage)
    async def list_messages(
        principal: AuthedPrincipal,
        thread_id: str,
        after_seq: int = Query(default=0, ge=0),
        limit: int = Query(default=DEFAULT_PAGE, ge=1, le=MAX_PAGE),
    ) -> MessagePage:
        """History in ``seq`` order, forward-paged.

        The thread is looked up first so a foreign or unknown id answers 404 rather
        than the empty-page answer an unscoped read would give: an empty history is a
        *legal* state for a thread the caller owns, and returning it for a thread they
        do not would make "no messages yet" and "not yours" the same response (§8.2
        says missing and foreign must agree with each other, not with everything else).
        """
        thread = await threads.get(principal, thread_id)
        if thread is None:
            raise NotFoundError("thread not found")
        rows = await messages.list(
            principal, thread.id, after_seq=after_seq, limit=limit
        )
        return MessagePage(
            messages=[message_view(row) for row in rows],
            next_after_seq=rows[-1].seq if len(rows) == limit and rows else None,
        )

    @router.post(
        "/threads/{thread_id}/messages",
        response_model=RunAccepted,
        status_code=status.HTTP_202_ACCEPTED,
    )
    async def post_message(
        principal: AuthedPrincipal, thread_id: str, body: PostMessageBody
    ) -> RunAccepted:
        """Store the turn and hand it to the supervisor.

        No try/except around the submit on purpose: every failure it can raise is
        already an :class:`app.core.errors.AppError` with a status of its own (404
        thread, 409 archived-or-busy, 400 empty/model-not-allowed, 422 attachments), and
        re-wrapping them here would be a second place to keep in sync with the first.
        """
        submitted = await assembler.submit(
            principal,
            thread_id,
            content=body.content,
            client_msg_id=body.client_msg_id,
            attachments=[ref.attachment_id for ref in body.attachments],
        )
        return RunAccepted(
            run_id=submitted.run_id,
            thread_id=submitted.thread_id,
            message_id=submitted.message_id,
            replayed=submitted.replayed,
        )

    @router.post(
        "/threads/{thread_id}/steer",
        response_model=SteerAccepted,
        status_code=status.HTTP_202_ACCEPTED,
    )
    async def post_steer(
        principal: AuthedPrincipal, thread_id: str, body: SteerBody
    ) -> SteerAccepted:
        """Add a note to the thread's live run (§7's steering input, T8.6).

        202 rather than 200 because what finished here is the *write*, not the effect: the
        note is a row, and the run reads rows at its turn boundaries. A caller that wanted
        to know the model had it watches `message.steered` on the stream.

        The refusals are the interesting part, and they are `RunAssembler.steer`'s, not this
        route's: 404 an unknown thread, 409 ``no_active_run`` (the run ended first — the
        caller's real next move is `POST /messages`), 409 ``steer_queue_full``, 400 empty or
        over-long content.
        """
        steered = await assembler.steer(
            principal,
            thread_id,
            content=body.content,
            client_msg_id=body.client_msg_id,
        )
        return SteerAccepted(
            run_id=steered.run_id,
            thread_id=steered.thread_id,
            message_id=steered.message_id,
            seq=steered.seq,
            run_status=steered.run_status,
            replayed=steered.replayed,
        )

    return router


__all__ = [
    "DEFAULT_PAGE",
    "MAX_PAGE",
    "MessagePage",
    "MessagePartView",
    "MessageView",
    "PostMessageBody",
    "RunAccepted",
    "SteerAccepted",
    "SteerBody",
    "build_router",
    "message_view",
]
