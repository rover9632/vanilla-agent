"""Thread resources (§7's ``/threads`` surface, docs/plan.md T5.2b).

Three routes, each a thin translation layer — every decision that matters lives
below it and is not restated here:

* **thread creation validates through the same resolver a run uses**
  (:func:`app.agent.assembly.build_context`), so "is this model / permission mode
  allowed by the current snapshot" has exactly one answer for the whole HTTP
  surface. Hand-checking ``settings.provider.allowed_models`` here instead would give
  ``POST /threads`` and ``POST /threads/{id}/messages`` two chances to disagree, and
  "accepted at creation, refused at first message" is the worse of the two orderings.
* **a thread pins its model.** ``thread.model`` is ``NOT NULL``, and
  :class:`app.agent.context.ContextBuilder` reads it as an override of
  ``settings.provider.model_name`` — so what gets stored is the *resolved* value, and
  changing the deployment default later does not move existing threads. That is a
  consequence of the schema, written here rather than discovered in production.
* **listing is keyset-paged on ``(updated_at, id)``** and hands back an opaque
  ``next_cursor``. Opaque because the pair is this repository's internal ordering
  detail, and a client that composes its own two-parameter cursor will assume the
  format is part of the contract. ``GET /threads/{id}/messages`` pages on ``seq`` and
  says so with ``after_seq``, because a per-thread integer sequence *is* public
  (invariant #2) and a trace panel wants to read it directly.

What is deliberately absent from the views: ``user_id`` (the caller *is* the principal;
echoing an id a client can do nothing with is how an enumeration surface accidentally
gets built), ``workspace_id`` (a sandbox fact with its own read,
§7's ``/workspaces/current``), every budget column (§8.2 — budgets are
``/usage/summary``, T13.4), and ``run.params_json`` (prompt sizes and note codes: the
shell surface's material, §7's explicit non-goal).
"""

from __future__ import annotations

import base64
import binascii
from typing import Literal

from fastapi import APIRouter, Query, Response, status
from pydantic import BaseModel

from app.agent.assembly import build_context
from app.auth.deps import AuthedPrincipal
from app.config.schema import PermissionMode
from app.config.snapshot import ConfigSnapshot, ConfigStore
from app.core.errors import InvalidRequestError, NotFoundError
from app.core.principal import Principal
from app.db.runs import Run, RunRepo
from app.db.threads import Thread, ThreadRepo
from app.permissions.thread_modes import ThreadModeStore, resolve_thread_mode

#: The list page size a caller gets when it does not ask. Deliberately small: this is
#: a sidebar, and §7's list is not where an archive gets drained.
DEFAULT_PAGE = 25
#: An over-large ``limit`` is refused rather than clamped: silently turning 5000 into
#: 100 would make the parameter lie about what it did.
MAX_PAGE = 100
#: Long enough for a chat title, short enough that a runaway client cannot store a
#: document in it. (The column is TEXT; the bound is this API's, §6 note.)
MAX_TITLE_CHARS = 200


class ThreadView(BaseModel):
    """One thread, as the API states it."""

    id: str
    title: str | None
    model: str
    permission_mode: str
    temperature: float | None
    status: Literal["open", "archived"]
    created_at: str
    updated_at: str
    last_run_id: str | None


class ActiveRunView(BaseModel):
    """The one thing a chat panel needs a run row for: is something still running, and
    which run should the stream follow (§7's ``?run_id=``)."""

    id: str
    status: str
    started_at: str
    cancel_requested: bool


class ThreadDetail(ThreadView):
    #: ``null`` when no run of this thread is in an active state — the same predicate
    #: §7's refuse-a-second-message rule uses, because a client that could not tell the
    #: difference would learn about the refusal only by triggering it.
    active_run: ActiveRunView | None
    #: What this thread is enforced under **right now** (T8.4), which is
    #: :attr:`ThreadView.permission_mode` unless a plan approval switched it.
    #:
    #: Both fields exist because they are both true and the client cannot derive one from
    #: the other: the column is the mode the user chose at creation (durable, never written
    #: by a run), the override is in this process's memory and dies on restart or reload.
    #: Showing only the column would let ``enter_plan_mode`` — which asks nothing, because
    #: it can only make the thread *stricter* — leave the UI describing a conversation whose
    #: write tools are actually refused, with no hint of how to get out. Equality is the
    #: "was it switched" test; the interrupt row and ``audit_log`` carry who did it.
    #:
    #: Detail only: the list route does not consult the store per row, and a sidebar has no
    #: use for a per-thread enforcement mode it cannot act on.
    effective_permission_mode: str


class ThreadListResponse(BaseModel):
    threads: list[ThreadView]
    #: ``null`` when this was a short page, i.e. the end of the list.
    next_cursor: str | None


class CreateThreadBody(BaseModel):
    """Every field optional: an empty body means "a thread on the deployment's
    defaults", which is what a chat UI's new-chat button sends."""

    model: str | None = None
    permission_mode: str | None = None
    temperature: float | None = None
    title: str | None = None


def thread_view(thread: Thread) -> ThreadView:
    return ThreadView(
        id=thread.id,
        title=thread.title,
        model=thread.model,
        permission_mode=thread.permission_mode,
        temperature=thread.temperature,
        status=thread.status,  # type: ignore[arg-type]
        created_at=thread.created_at,
        updated_at=thread.updated_at,
        last_run_id=thread.last_run_id,
    )


def active_run_view(run: Run | None) -> ActiveRunView | None:
    if run is None:
        return None
    return ActiveRunView(
        id=run.id,
        status=run.status,
        started_at=run.started_at,
        cancel_requested=run.cancel_requested,
    )


def _effective_mode(
    thread_modes: ThreadModeStore | None,
    snapshot: ConfigSnapshot,
    principal: Principal,
    thread: Thread,
) -> str:
    """What this thread is enforced under, as the detail route states it (T8.4).

    A row that names no :class:`PermissionMode` is echoed verbatim rather than repaired to
    a default: this endpoint reports a stored fact, and inventing ``default`` for a row
    nobody can interpret would put an assertion of ours into a field the user reads as
    policy. (A *run* refuses such a row loudly — ``PERMISSION_MODE_UNKNOWN`` in
    :func:`app.agent.context._resolve_mode` — because there the value decides enforcement.)

    The identity is the caller's, not the row's: ``threads.get`` already refused a foreign
    thread, and a mode keyed on whoever is asking is the only question worth answering.
    """
    try:
        row = PermissionMode(thread.permission_mode)
    except ValueError:
        return thread.permission_mode
    return resolve_thread_mode(
        thread_modes,
        snapshot=snapshot,
        user_id=str(principal.user_id),
        thread_id=thread.id,
        fallback=row,
    ).value


def encode_cursor(thread: Thread) -> str:
    """An opaque keyset cursor over ``(updated_at, id)``.

    Base64url rather than a bare concatenation because ``updated_at`` is an ISO string
    containing ``:`` and ``+``, and a URL-safe blob survives being pasted back into a
    query string unencoded — which is the property a client reusing a cursor actually
    needs. ``=`` padding is stripped (it is not URL-safe) and restored on decode.
    """
    raw = f"{thread.updated_at}|{thread.id}".encode()
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(cursor: str) -> tuple[str, str]:
    """The inverse, with a refusal instead of a guess.

    A malformed cursor is a client bug worth reporting as 400: falling back to "first
    page" would make a truncated URL silently restart the walk, and a client appending
    to a list would show duplicates it cannot explain.
    """
    padded = cursor + "=" * (-len(cursor) % 4)
    try:
        decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
    except (ValueError, UnicodeDecodeError, binascii.Error) as exc:
        raise InvalidRequestError(
            "cursor is not valid", details={"field": "cursor"}
        ) from exc
    updated_at, _, thread_id = decoded.partition("|")
    if not updated_at or not thread_id:
        raise InvalidRequestError("cursor is not valid", details={"field": "cursor"})
    return updated_at, thread_id


def build_router(
    threads: ThreadRepo,
    runs: RunRepo,
    store: ConfigStore,
    *,
    default_page: int = DEFAULT_PAGE,
    thread_modes: ThreadModeStore | None = None,
) -> APIRouter:
    """``/threads`` CRUD, mounted under ``/api/v1`` by :func:`app.main._build_asgi`.

    Full paths inside the router (no ``prefix=``), matching :mod:`app.api.auth`: the
    parent mount supplies ``/api/v1``, and FastAPI refuses a route whose prefix and
    path are both empty.

    ``store`` is read per request rather than captured: the allow-set belongs to the
    live snapshot, so a thread created after a ``SIGHUP`` sees the new one (§7's
    non-goal is a configuration that only takes effect on restart).

    ``thread_modes`` (T8.4) is the process's override store, and this route is its only
    reader inside :mod:`app.api` — a **read-only** handle, because the writer is the plan
    channel behind ``POST /interrupts/{iid}/resolve`` and a route that could set a mode
    would be the authorization endpoint this API has refused to have since T7.4. ``None``
    answers every detail with the row's mode, which is the honest reading of a build that
    cannot switch (and what ``test_permissions_thread_modes.py``'s guard keeps true).
    """
    router = APIRouter()

    @router.post(
        "/threads", response_model=ThreadView, status_code=status.HTTP_201_CREATED
    )
    async def create_thread(
        principal: AuthedPrincipal, body: CreateThreadBody, response: Response
    ) -> ThreadView:
        """Open a thread on the current snapshot's capabilities."""
        snapshot: ConfigSnapshot = store.current
        params = build_context(
            snapshot,
            model=body.model,
            permission_mode=body.permission_mode,
            temperature=body.temperature,
        ).params
        # Whitespace-only is not a title: storing `""` would render an empty label in a
        # sidebar and make a later rename look like a change from nothing.
        title = (body.title or "").strip() or None
        if title and len(title) > MAX_TITLE_CHARS:
            raise InvalidRequestError(
                "title is too long",
                details={"field": "title", "max": MAX_TITLE_CHARS},
            )
        thread = await threads.create(
            principal,
            model=params.model,
            permission_mode=params.permission_mode.value,
            title=title,
            # The *requested* temperature is stored, not the resolved one: §4's
            # three-state scalars mean "null = the deployment's setting", and a thread
            # that recorded the resolved number would stop following a rotated
            # settings.yaml while its model stayed pinned — two answers, one row.
            temperature=body.temperature,
        )
        response.status_code = status.HTTP_201_CREATED
        return thread_view(thread)

    @router.get("/threads", response_model=ThreadListResponse)
    async def list_threads(
        principal: AuthedPrincipal,
        limit: int = Query(
            default=default_page, ge=1, le=MAX_PAGE, description="rows per page"
        ),
        cursor: str | None = None,
        include_archived: bool = False,
    ) -> ThreadListResponse:
        """Newest activity first, keyset-paged.

        A full page always yields a cursor and a short page never does, so a client
        that walks to the end sees one empty page and stops — no ``has_more`` flag to
        interpret, and no cursor that skips the row it was derived from.
        """
        # `limit` needs no re-check here: the Query(ge=/le=) bounds below are what
        # answer an out-of-range page size (422 validation_failed). A second bound in
        # the handler would be a number to keep in sync that can never fire.
        size = limit
        before = decode_cursor(cursor) if cursor else None
        rows = await threads.list(
            principal,
            include_archived=include_archived,
            limit=size,
            before_updated_at=before[0] if before else None,
            before_id=before[1] if before else None,
        )
        return ThreadListResponse(
            threads=[thread_view(row) for row in rows],
            next_cursor=encode_cursor(rows[-1]) if len(rows) == size else None,
        )

    @router.get("/threads/{thread_id}", response_model=ThreadDetail)
    async def get_thread(
        principal: AuthedPrincipal,
        thread_id: str,
        with_active_run: bool = True,
    ) -> ThreadDetail:
        """Detail, including the run the panel should follow if there is one.

        ``with_active_run=false`` skips the second read: a client that only wants the
        thread row (after a rename, say) should not cost the run lookup, and one
        parameter is cheaper than a second endpoint for the same row.
        """
        thread = await threads.get(principal, thread_id)
        if thread is None:
            raise NotFoundError("thread not found")
        active = (
            # ``root_only`` (T10.2): "what is this thread doing right now" is a question about
            # the user's run. A live subagent is a step inside it, and pointing the panel at the
            # child's run id would bind its stream to a dialogue the user is not having.
            await runs.active_for(principal, thread.id, root_only=True)
            if with_active_run
            else None
        )
        return ThreadDetail(
            **thread_view(thread).model_dump(),
            active_run=active_run_view(active),
            # Read against the live generation, not the thread's: "what is enforced now"
            # has one clock, and an override from a snapshot this process replaced is
            # already unreachable inside the store itself (§13-D4).
            effective_permission_mode=_effective_mode(
                thread_modes, store.current, principal, thread
            ),
        )

    return router


__all__ = [
    "DEFAULT_PAGE",
    "MAX_PAGE",
    "MAX_TITLE_CHARS",
    "ActiveRunView",
    "CreateThreadBody",
    "ThreadDetail",
    "ThreadListResponse",
    "ThreadView",
    "active_run_view",
    "build_router",
    "decode_cursor",
    "encode_cursor",
    "thread_view",
]
