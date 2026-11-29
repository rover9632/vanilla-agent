"""Thread-scoped message routes (§7, docs/plan.md T5.2b).

``GET  /threads/{id}/messages`` — the durable conversation.
``POST /threads/{id}/messages`` — the one write that starts a run: **202 + a
``run_id``**, never the answer itself.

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

``attachments`` is accepted in the body and refused when non-empty
(:class:`app.core.errors.UnsupportedFieldError`, 422 ``unsupported_field``) until M6
defines what an attachment *is*; its item shape is deliberately ``dict`` because
promising one now would be a contract about a resource that does not exist yet. The
field is present so T5.3's generated client type has it from the first release.

Everything with run-startup semantics — the idempotent replay, the per-thread
concurrency guard, the snapshot resolution, resource release — is
:meth:`app.agent.assembly.RunAssembler.submit`'s, and this module deliberately holds no
copy of it: the routes below add auth, HTTP shapes, and status codes.
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Query, status
from pydantic import BaseModel, Field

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


class PostMessageBody(BaseModel):
    content: str
    attachments: list[dict[str, Any]] = Field(default_factory=list)
    #: Only the shape is checked here (present, non-empty string); the *length* bound
    #: lives in :mod:`app.agent.assembly` with the rest of the value policy, so the CLI
    #: and resume paths of later milestones get the same answer over the same code.
    client_msg_id: str | None = Field(default=None, min_length=1)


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
    """The ``/threads/{id}/messages`` pair. Mounted under ``/api/v1`` by
    :func:`app.main._build_asgi`; POST is CSRF-gated like every non-safe method
    (§8.3), GET never is."""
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
            attachments=body.attachments,
        )
        return RunAccepted(
            run_id=submitted.run_id,
            thread_id=submitted.thread_id,
            message_id=submitted.message_id,
            replayed=submitted.replayed,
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
    "build_router",
    "message_view",
]
