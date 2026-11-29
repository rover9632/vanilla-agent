"""Run resources (§7's ``/runs`` surface, docs/plan.md T5.2b).

``GET  /runs/{id}``          — the row as a client may see it.
``GET  /runs/{id}/events``   — the run's slice of the truth stream, paged by ``seq``.
``POST /runs/{id}/cancel``   — §7's idempotent cancel, through
:meth:`app.agent.runner.RunManager.cancel`.

Three deliberate positions:

* **the events page carries the run's status.** A trace panel asking "am I done
  reading?" needs the row and the log together; making it re-fetch ``GET /runs/{id}``
  to answer would be two round-trips for one question, and the two would be allowed to
  disagree between calls. The status here is the *same* read the 404 check already did.
* **the page is run-local, not cursor-local.** §7's stream is thread-scoped by cursor
  (a reconnect follows the thread); the inspector is run-scoped by ``seq`` (it follows
  one attempt). :meth:`app.db.event_log.EventLogRepo.run_events` is that read, and T2.3
  deferred it to this route rather than inventing it early.
* **cancel is idempotent at the supervisor, not here.** The route does not read-modify
  the bit; :meth:`RunManager.cancel` writes the durable flag first (so a run with no
  task still gets the fact recorded), then interrupts a live task, and answers what
  happened — including the two different meanings of "nothing happened" (already asked
  vs already terminal), which is why the response carries both flags.

``params_json`` is not in :class:`RunView`: it is the loop's audit snapshot (prompt
sizes, note codes, resolved scalars) and belongs to the shell surface (§7's non-goal:
users get "what can I do", operators get "how was this assembled").
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel

from app.agent.events import Event
from app.agent.runner import CancelOutcome, RunManager
from app.agent.sse import ALL_VISIBILITY, UI_VISIBILITY, to_event
from app.auth.deps import AuthedPrincipal
from app.core.errors import NotFoundError
from app.core.logging import get_logger
from app.db.event_log import EventLogRepo
from app.db.runs import RUN_TERMINAL, Run, RunRepo

DEFAULT_PAGE = 100
MAX_PAGE = 500

_logger = get_logger("vanilla.api.runs")


class TokenTotals(BaseModel):
    """The run's ledger columns. ``cache_write`` is deliberately absent: §6's ``run``
    row does not carry it (the full split lives in the ``usage`` ledger, which is what
    §8.10's budget gate counts)."""

    in_tok: int
    out_tok: int
    cache_read_tok: int


class RunView(BaseModel):
    id: str
    thread_id: str
    status: Literal[
        "pending", "running", "awaiting_input", "completed", "failed", "cancelled"
    ]
    model: str
    agent_name: str | None
    turn_count: int
    max_turns: int
    error_code: str | None
    cancel_requested: bool
    config_version: int
    started_at: str
    finished_at: str | None
    cost_usd: float
    tokens: TokenTotals


class RunEventsPage(BaseModel):
    run_id: str
    #: The run's status at read time — see the module docstring's first position.
    run_status: str
    events: list[Event]
    #: Pass as ``after_seq`` for the next page; ``null`` at the end of the run.
    next_after_seq: int | None


class CancelRunResponse(BaseModel):
    run_id: str
    status: str
    cancel_requested: bool
    #: The durable bit was written by this call (a second call reports ``False``).
    requested: bool
    #: A task in this process was interrupted *by this call*. ``False`` with
    #: ``requested=True`` means the flag is set and the run will stop at its next turn
    #: boundary — a difference worth showing ("stopping…" vs "cancelling…").
    #:
    #: This describes the call, not the run: the supervisor writes the terminal row
    #: before its task returns, so a repeat cancel can still find a task to interrupt
    #: while ``status`` already reads terminal. A client that wants the run's state
    #: reads ``status``; these two flags say what *this* request did.
    interrupted: bool
    #: The run was already terminal when this call read the row, so there was nothing
    #: left to cancel — whatever the two flags above say about this call.
    already_terminal: bool


def run_view(row: Run) -> RunView:
    return RunView(
        id=row.id,
        thread_id=row.thread_id,
        status=row.status,  # type: ignore[arg-type]
        model=row.model,
        agent_name=row.agent_name,
        turn_count=row.turn_count,
        max_turns=row.max_turns,
        error_code=row.error_code,
        cancel_requested=row.cancel_requested,
        config_version=row.config_version,
        started_at=row.started_at,
        finished_at=row.finished_at,
        cost_usd=row.cost_usd,
        tokens=TokenTotals(
            in_tok=row.in_tok,
            out_tok=row.out_tok,
            cache_read_tok=row.cache_read_tok,
        ),
    )


def build_router(runs: RunRepo, events: EventLogRepo, runner: RunManager) -> APIRouter:
    """``/runs`` reads and cancel, mounted under ``/api/v1``.

    Every route starts from :meth:`RunRepo.get`, which is the ownership predicate: a
    foreign run is *not found*, not *forbidden*, so this surface cannot be used to
    discover which run ids exist for other accounts (§8.2).
    """
    router = APIRouter()

    async def _row(principal: AuthedPrincipal, run_id: str) -> Run:
        row = await runs.get(principal, run_id)
        if row is None:
            raise NotFoundError("run not found")
        return row

    @router.get("/runs/{run_id}", response_model=RunView)
    async def get_run(principal: AuthedPrincipal, run_id: str) -> RunView:
        return run_view(await _row(principal, run_id))

    @router.get("/runs/{run_id}/events", response_model=RunEventsPage)
    async def get_run_events(
        principal: AuthedPrincipal,
        run_id: str,
        after_seq: int = Query(default=0, ge=0),
        limit: int = Query(default=DEFAULT_PAGE, ge=1, le=MAX_PAGE),
        include_internal: bool = False,
    ) -> RunEventsPage:
        """One run's events in ``seq`` order.

        ``include_internal`` adds the diagnostics rows (``run.status``) that §7's ui
        stream omits. It is a *view* switch, not an authorization one: internal rows
        are this run's own assembly notes, and the caller has already proven the run is
        theirs by getting this far.
        """
        row = await _row(principal, run_id)
        rows = await events.run_events(
            principal,
            run_id,
            after_seq=after_seq,
            limit=limit,
            visibility=ALL_VISIBILITY if include_internal else UI_VISIBILITY,
        )
        envelopes: list[Event] = []
        for stored in rows:
            try:
                envelopes.append(to_event(stored))
            except ValueError as exc:
                # Same policy as the stream (:func:`app.agent.sse._to_event`): rows
                # outlive code, so an unreadable one is skipped and logged rather than
                # turning the whole page into a 500. ``next_after_seq`` comes from the
                # raw rows, so skipping cannot strand the caller behind the bad row.
                _logger.warning(
                    "event row skipped: %s",
                    exc,
                    extra={"cursor": stored.cursor, "run_id": run_id},
                )
        return RunEventsPage(
            run_id=run_id,
            run_status=row.status,
            events=envelopes,
            next_after_seq=rows[-1].seq if len(rows) == limit else None,
        )

    @router.post("/runs/{run_id}/cancel", response_model=CancelRunResponse)
    async def cancel_run(principal: AuthedPrincipal, run_id: str) -> CancelRunResponse:
        """Set the cancel flag, and interrupt a live task if there is one.

        200 on every shape of success — including "already cancelled" and "already
        finished" — because §7 promises idempotency and a 409 would force every caller
        to treat a benign repeat as an error. What actually happened is in the body,
        re-read from the row so the response cannot disagree with the record.
        """
        outcome: CancelOutcome = await runner.cancel(principal, run_id)
        row = await _row(principal, run_id)
        return CancelRunResponse(
            run_id=run_id,
            status=row.status,
            cancel_requested=row.cancel_requested,
            requested=outcome.requested,
            interrupted=outcome.interrupted,
            # From the row, not from the manager: the supervisor writes the terminal
            # state *before* its task returns, so a cancel arriving in that window
            # finds nothing left to cancel even though `RunManager` just tried. The
            # row is the record (§4: 行是记录), and the two flags above honestly
            # describe what this call did.
            already_terminal=row.status in RUN_TERMINAL,
        )

    return router


__all__ = [
    "DEFAULT_PAGE",
    "MAX_PAGE",
    "CancelRunResponse",
    "RunEventsPage",
    "RunView",
    "TokenTotals",
    "build_router",
    "run_view",
]
