"""The interrupt wait mechanism (docs/plan.md T8.1, ADR-012, §4's sketch).

One raised interrupt is three facts plus one suspension, and the split is the
whole design:

* the **row** (``interrupt`` table, :mod:`app.db.interrupts`) is the durable
  truth — what was asked, how it ended, who answered;
* the **events** (``interrupt.raised`` / ``interrupt.resolved``) are the live
  announcement of those facts, published through the same run-addressed bus
  the supervisor uses (:class:`app.agent.runner.RunEventBus`), so a watching
  client opens and closes its dialog without polling;
* the **future** is only this process's memory of who is waiting — a
  convenience for the waiter, never the authority. Resolve therefore works
  with the waiter absent: the DB CAS lands first, and resuming a run across a
  restart (T8.2) reads the row, not a resurrected future.

The wait is entered and left **by the run's own task** (invariant #1):
``raise_interrupt`` runs inside the run (T8.2's gate calls it mid-dispatch),
so this layer may move the run row ``running`` ⇄ ``awaiting_input`` — the
single writer is doing it to itself, which is exactly why *resolve* (an
outside call, from T8.2's endpoint) never touches the run status, only the
interrupt row. A waiter that woke restores its own status; a waiter that was
cancelled does not, because the run is already heading to a terminal state
and its author writes the last word there.

Three ways a wait ends, all decided by one CAS race against
:meth:`app.db.interrupts.InterruptRepo.settle` — whoever's UPDATE matches
``status='pending'`` first owns the answer of record, and the loser adopts it
rather than overwriting:

* **resolved** — an authenticated user answered (校验用户: ownership is the
  run JOIN, so a foreign answer reads as absent; a replay reads back the
  *first* answer — 幂等 is row-level, not "the endpoint tolerates retries");
* **expired** — the waiter's own deadline fired;
* **cancelled** — the waiter's task was cancelled (run cancel), so the ask
  dies with the run that made it instead of lingering in the badge.

Timeout is deliberately *not* a background timer: ``timeout_at`` in the row
bounds the waiter's own ``asyncio.timeout``, and waits whose waiter died with
the process are expired by the boot sweep (:class:`app.agent.runner.RunManager`
drives the repo's overdue sweep before reclaiming) — one clock discipline, no
sweeper task to leak.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.agent.events import (
    EventType,
    InterruptRaisedPayload,
    InterruptResolvedPayload,
)
from app.agent.runner import RunEventBus
from app.core import clock
from app.core.errors import ConflictError, NotFoundError
from app.core.principal import Principal
from app.db.interrupts import INTERRUPT_PENDING, InterruptRecord, InterruptRepo
from app.db.runs import RunRepo

if TYPE_CHECKING:  # pragma: no cover - annotations only (PEP 563)
    from app.hitl.prompts import PermissionScope

log = logging.getLogger("app.hitl.interrupts")

#: How long a wait stays open when the caller states no opinion, in seconds.
#: Half an hour is the scale of *human* attention — minutes is "go check your
#: email", days is a zombie badge — and the number is a mechanism default, not
#: a policy: T8.2's gate and T8.3's tool may pass their own ``timeout_s`` per
#: interrupt, and promoting this to a settings field is a later decision with
#: a config-check cost attached (§4's seam list says where those grow).
DEFAULT_INTERRUPT_TIMEOUT_S: Final = 1800.0

#: A wait's state as the wire sees it: the repo's vocabulary, restated as a
#: :class:`~typing.Literal` for the pydantic model below.
InterruptStatus = Literal["pending", "resolved", "expired", "cancelled"]


def _seconds_until(stamp: str) -> float:
    """Seconds from now until an ``interrupt.timeout_at`` value, negative if past.

    Parsing rather than the repo's lexicographic comparison (the sweep that ages overdue
    rows explains in its own docstring why text order is time order *there*): this one
    needs a number, because it becomes the countdown for a live ``asyncio.timeout``, and
    the ±1 s coarseness that docstring admits is invisible at a wait's scale either way. A
    malformed stamp is treated as overdue — a row this module cannot read must not become
    a wait that never ends.
    """
    try:
        deadline = datetime.fromisoformat(stamp)
    except ValueError:
        log.warning(
            "interrupt timeout_at %r is unparseable; treating it as overdue", stamp
        )
        return -1.0
    return (deadline - clock.now()).total_seconds()


class Interrupt(BaseModel):
    """§4's contract object: one interrupt row in its read shape.

    Frozen and ``extra="forbid"``, the same posture as the event envelopes:
    this is what T8.2's resolve endpoint answers with and what T8.5's dialog
    consumes, so the field set is the interface, not the storage. The
    deliberate deviations from §4's sketch: ids stay canonical strings (what
    :mod:`app.db` stores and every other wire model carries) rather than
    ``UUID``, and the row's full fact set (``tool_call_id``, ``response``,
    ``resolved_at``, ``resolver_user_id``) is here — a dialog must be able to
    attribute an answer, not just render a question.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    run_id: str
    tool_call_id: int | None = None
    type: Literal["permission", "question", "plan_approval", "elicitation"]
    prompt: dict[str, Any] = Field(default_factory=dict)
    status: InterruptStatus
    response: dict[str, Any] | None = None
    created_at: datetime
    timeout_at: datetime
    resolved_at: datetime | None = None
    resolver_user_id: str | None = None

    @classmethod
    def from_record(cls, record: InterruptRecord) -> Interrupt:
        """The row as the contract object. Timestamps are ISO strings in the
        DB (TEXT columns, app-clock written) and datetimes here, because this
        model's home is the wire, not the schema."""
        return cls(
            id=record.id,
            run_id=record.run_id,
            tool_call_id=record.tool_call_id,
            type=record.type,  # type: ignore[arg-type]  # repo validates on write
            prompt=record.prompt,
            status=record.status,  # type: ignore[arg-type]  # repo validates on write
            response=record.response,
            created_at=datetime.fromisoformat(record.created_at),
            timeout_at=datetime.fromisoformat(record.timeout_at),
            resolved_at=(
                None
                if record.resolved_at is None
                else datetime.fromisoformat(record.resolved_at)
            ),
            resolver_user_id=record.resolver_user_id,
        )


@dataclass(frozen=True)
class Resolution:
    """What one resolve request did — the report every interrupt kind returns.

    Living here rather than in :mod:`app.hitl.permission` is a T8.3 move, not a tidy-up:
    the §7 endpoint serves four kinds with one response body, so the object describing
    "the answer landed, and here is what happened to the run" cannot belong to one kind's
    policy module without the next kind importing a permission concept it does not have
    (a question's answer has no scope and mints no grant — both fields are simply ``None``,
    which is the truth rather than a stretch).

    ``needs_resume`` is the restart case told honestly: the answer is durable and no task
    in this process is parked on it, so the run only continues if someone rebuilds it
    (:meth:`app.agent.assembly.RunAssembler.resume`). It is a *report*, not a promise —
    the caller decides whether to ask for that, and a resume a concurrency guard refuses
    is reported rather than hidden.
    """

    interrupt: Interrupt
    run_id: str
    #: The run's thread, or ``None`` when the run row could not be read (deleted between
    #: the ask and the answer). The answer still lands — §6: the row is a record — but
    #: then there is no thread to scope an effect to, and this is where that shows up.
    thread_id: str | None
    #: What the answer was worth: ``once``/``session`` for an approval, ``None`` for a
    #: refusal and for every non-permission kind. Not the ``tool_call.grant_scope``
    #: vocabulary, which also carries a ``none`` value for a call never approved at all.
    scope: PermissionScope | None
    #: Whether a future in this process was woken — the live path. ``False`` plus a
    #: durable answer is the restart path (:attr:`needs_resume`).
    woke_waiter: bool
    needs_resume: bool
    #: The pattern a ``session`` answer was remembered under. Never client-supplied, and
    #: always ``None`` for a kind that remembers nothing.
    grant_pattern: str | None = None


def waited_ms_of(created_at: datetime, resolved_at: datetime | None) -> int:
    """How long a wait actually held a run, from the row's own stamps.

    Read from the record rather than from a monotonic clock because the row is the one
    thing that survives a restart: a resumed run adopting an answer gets the *whole*
    human span credited back to its wall-clock budget, including the part that elapsed
    while no process existed. Both HITL channels need this (T8.2's approval, T8.3's
    question), which is why it lives beside the mechanism instead of in either policy
    module. A negative span (a clock moving backwards) yields ``0`` — time this layer
    cannot account for must never be *added* to a run's budget.
    """
    if resolved_at is None:
        return 0
    return max(0, int((resolved_at - created_at).total_seconds() * 1000))


class InterruptService:
    """Raise / resolve / expire one HITL wait, keeping the run row honest.

    Constructor dependencies mirror :class:`app.agent.runner.RunManager`:
    repos for the durable half, an optional bus for the announcement half.
    ``events=None`` (tests, future CLI callers) keeps the mechanism fully
    working — the row is the contract; events are who-watches bookkeeping.
    """

    def __init__(
        self,
        interrupts: InterruptRepo,
        runs: RunRepo,
        *,
        events: RunEventBus | None = None,
    ) -> None:
        self._interrupts = interrupts
        self._runs = runs
        self._events = events
        #: interrupt id → the future its waiter blocks on. Process memory in
        #: the strict ADR-014 sense: one process, one registry; entries are
        #: popped the moment a wait ends on any path (the failed-raise
        #: rollback included), so no finished wait lingers here.
        self._waiters: dict[str, asyncio.Future[InterruptRecord]] = {}

    @property
    def pending_waiters(self) -> int:
        """Waits currently blocked in this process (test/diagnostic surface)."""
        return len(self._waiters)

    # —— raise ——

    async def raise_interrupt(
        self,
        principal: Principal,
        *,
        run_id: str,
        thread_id: str,
        type: str,
        prompt: Mapping[str, Any],
        tool_call_id: int | None = None,
        timeout_s: float | None = None,
    ) -> Interrupt:
        """Open a wait, announce it, block until it ends, and return the row
        as it ended (``status`` and ``response`` carry the answer).

        Caller contract: this runs **inside the run's task** (the task whose
        row moves to ``awaiting_input``). Calling it from elsewhere would make
        two writers of one run row — invariant #1's forbidden case, not a
        style preference.

        Order is row → status → announcement → wait, with rollback on the two
        seams before the wait: a status that could not be stamped leaves no
        row behind, and an ask that could not be announced is cancelled rather
        than silently waited — an invisible wait still runs to ``expired`` and
        pins its thread for the whole timeout, which is the failure mode the
        row's existence was meant to prevent. Past a *successful* announcement
        every later step is someone else's problem: resolve can always land
        against the row, and the boot sweep bounds waits nobody serves.
        """
        timeout = DEFAULT_INTERRUPT_TIMEOUT_S if timeout_s is None else float(timeout_s)
        record = await self._interrupts.create(
            principal,
            run_id,
            type=type,
            prompt=prompt,
            timeout_s=timeout,
            tool_call_id=tool_call_id,
        )
        return await self._wait(
            principal, record, run_id=run_id, thread_id=thread_id, timeout=timeout
        )

    async def await_open(
        self,
        principal: Principal,
        interrupt_id: str,
        *,
        run_id: str,
        thread_id: str,
    ) -> Interrupt:
        """Block on a wait that already exists, without announcing it again.

        T8.2's cross-restart path. A run resumed after a process death re-dispatches
        the call it was parked on, and a call whose question is *still* pending has to
        park again rather than be asked twice: a second row for one question would be
        two badges for one decision, and two answers that the row's CAS cannot arbitrate.

        Differences from :meth:`raise_interrupt`, each for a fact that is already
        durable: no row is written (the wait exists), no ``interrupt.raised`` is
        published (the announcement happened when it opened — a reconnecting client
        reads it from ``event_log`` or from ``GET /interrupts?status=pending``, which is
        exactly why T8.1's boot sweep expires overdue rows *without* events), and the
        deadline is the row's ``timeout_at`` rather than a fresh interval, so a restart
        cannot extend a wait that was already halfway through.

        A row that is already terminal is returned, not waited on — that is the answer
        of record the resuming run needed, and the caller (:class:`app.hitl.permission.
        PermissionApprovals`) reads it either way.
        """
        record = await self._interrupts.get(principal, interrupt_id)
        if record is None:
            raise NotFoundError("interrupt not found")
        if record.status != INTERRUPT_PENDING:
            return Interrupt.from_record(record)
        remaining = _seconds_until(record.timeout_at)
        if remaining <= 0:
            # The deadline passed while nobody was watching. Settle it here rather than
            # parking a wait that is already overdue: the boot sweep is the bound for
            # rows no waiter ever returns to, and a run that just resumed is not one.
            final, wrote = await self._interrupts.settle(
                principal, record.id, status="expired"
            )
            if wrote:
                await self._publish_resolved(
                    principal, run_id, thread_id, final, status="expired"
                )
            return Interrupt.from_record(final)
        return await self._wait(
            principal,
            record,
            run_id=run_id,
            thread_id=thread_id,
            timeout=remaining,
            announce=False,
        )

    def has_waiter(self, interrupt_id: str) -> bool:
        """Whether a task **in this process** is parked on this wait.

        The one question a resolver needs and cannot derive from the row: ``pending``
        says nobody answered, not whether anybody is here to be woken. ``False`` is the
        restart case (T8.2's ``/resolve`` resumes the run instead of waking it) and
        never an error — the future is this process's memory, never the authority
        (module docstring).
        """
        return interrupt_id in self._waiters

    async def _wait(
        self,
        principal: Principal,
        record: InterruptRecord,
        *,
        run_id: str,
        thread_id: str,
        timeout: float,
        announce: bool = True,
    ) -> Interrupt:
        """The shared wait body: status → announcement → await → settle → restore.

        Both entries want exactly this, and the ordering rules in this module's
        docstring are the reason it is one block: the rollback seams are where a
        half-opened wait becomes visible, so they must not be reimplemented twice.
        """
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[InterruptRecord] = loop.create_future()
        self._waiters[record.id] = fut
        try:
            try:
                await self._runs.set_status(principal, run_id, "awaiting_input")
            except BaseException:
                # The wait never opened (terminal race, vanished row, a bug):
                # retire the row this call just wrote, then let it propagate.
                self._waiters.pop(record.id, None)
                await self._settle_quietly(principal, record.id)
                raise
            if announce and self._events is not None:
                try:
                    await self._events.emit(
                        principal=principal,
                        run_id=run_id,
                        thread_id=thread_id,
                        event_type=EventType.INTERRUPT_RAISED,
                        payload=InterruptRaisedPayload(
                            interrupt_id=record.id,
                            type=record.type,  # type: ignore[arg-type]
                            prompt=record.prompt,
                        ).model_dump(),
                    )
                except Exception as exc:
                    # ``exc.__class__``, not ``type(exc)``: ``type`` is a parameter of
                    # raise_interrupt, and shadowing the builtin is why this reads oddly.
                    log.warning(
                        "interrupt %s raised but could not be announced: %s",
                        record.id,
                        exc.__class__.__name__,
                        extra={"interrupt_id": record.id, "run_id": run_id},
                    )
                    self._waiters.pop(record.id, None)
                    await self._settle_quietly(principal, record.id)
                    await self._restore_running(principal, run_id)
                    raise
            try:
                async with asyncio.timeout(timeout):
                    final = await fut
            except TimeoutError:
                # The waiter is the only one who observes its own deadline,
                # but it is not the only one who may settle first: a resolve
                # that raced the timeout wins the CAS, and this adopts its
                # answer rather than expiring over the top of it.
                final, wrote = await self._interrupts.settle(
                    principal, record.id, status="expired"
                )
                if wrote:
                    await self._publish_resolved(
                        principal, run_id, thread_id, final, status="expired"
                    )
            except asyncio.CancelledError:
                # The settle is shielded so a second cancel cannot strand the
                # row pending — a live badge for a dead run's question is the
                # false state this package exists to prevent. The
                # announcement then rides a detached best-effort attempt (a
                # re-delivered cancel must not be *blocked* on it), and the
                # cancellation re-raises: interrupt is intent, never result
                # (invariant #3).
                final, wrote = await asyncio.shield(
                    self._interrupts.settle(principal, record.id, status="cancelled")
                )
                if wrote:
                    with suppress(asyncio.CancelledError, Exception):
                        await asyncio.shield(
                            self._publish_resolved(
                                principal, run_id, thread_id, final, status="cancelled"
                            )
                        )
                raise
            await self._restore_running(principal, run_id)
            return Interrupt.from_record(final)
        finally:
            self._waiters.pop(record.id, None)

    # —— resolve ——

    async def resolve(
        self,
        principal: Principal,
        interrupt_id: str,
        *,
        response: Mapping[str, Any],
    ) -> Interrupt:
        """Answer a pending interrupt; wake its waiter if one lives here.

        The answer lands in the row first (CAS), then the future, then the
        event — in that order, because each later step is a convenience that
        may fail after the fact is durable. A replay against a resolved row
        returns the recorded answer without waking or re-publishing anything
        (幂等: the first write won; the row is the record). A resolve racing
        an expiry or cancellation finds a terminal row and raises
        ``ConflictError`` — the wait is over, and the run already consumed
        "nobody answered", so a late answer has nothing to wake.

        Ownership is the repo's run JOIN: a foreign principal gets
        ``NotFoundError`` (§8.2 — the existence of someone's approval is not
        public information), and the answerer stamped in ``resolver_user_id``
        is necessarily the run's own user, which is §8.9's
        "审批必须带身份" made structural: this method has no way to record an
        anonymous answer.
        """
        record, wrote = await self._interrupts.settle(
            principal, interrupt_id, status="resolved", response=response
        )
        if not wrote:
            if record.status == "resolved":
                return Interrupt.from_record(record)
            raise ConflictError(
                f"interrupt is already {record.status}; the wait ended"
                " without this answer"
            )
        fut = self._waiters.pop(record.id, None)
        if fut is not None and not fut.done():
            fut.set_result(record)
        # The interrupt row names the run, not the thread; one extra read on
        # the write path (never on the wait path) to address the event.
        run = await self._runs.get(principal, record.run_id)
        if run is not None:
            await self._publish_resolved(
                principal, record.run_id, run.thread_id, record, status="resolved"
            )
        return Interrupt.from_record(record)

    # —— internals ——

    async def _settle_quietly(
        self, principal: Principal, interrupt_id: str, *, status: str = "cancelled"
    ) -> None:
        """Best-effort terminal claim for the rollback paths (pre-wait
        failures only — past a successful announcement there is nothing to
        roll back, the wait is real)."""
        try:
            await self._interrupts.settle(principal, interrupt_id, status=status)
        except Exception as exc:  # noqa: BLE001 - rollback is best-effort
            log.error(
                "interrupt %s could not be retired after a failed raise: %s",
                interrupt_id,
                type(exc).__name__,
                extra={"interrupt_id": interrupt_id},
            )

    async def _restore_running(self, principal: Principal, run_id: str) -> None:
        """Undo this layer's ``awaiting_input`` — unless the run ended.

        ``ConflictError`` means a terminal write won while we were parked: the
        run is over, its terminal author owns the row (absorbing rule), and we
        walk away without touching it.
        """
        try:
            await self._runs.set_status(principal, run_id, "running")
        except ConflictError:
            return

    async def _publish_resolved(
        self,
        principal: Principal,
        run_id: str,
        thread_id: str,
        record: InterruptRecord,
        *,
        status: Literal["resolved", "expired", "cancelled"],
    ) -> None:
        """Announce the wait's end, swallowing announcement failures.

        Best-effort by the supervisor's rule: the settle already made the fact
        durable, and a broken bus must not turn an answered approval back into
        an error. ``response`` rides only for ``resolved`` — mirroring the row,
        so a replay of this event and a ``GET /interrupts`` read cannot
        disagree about what was answered.
        """
        if self._events is None:
            return
        try:
            await self._events.emit(
                principal=principal,
                run_id=run_id,
                thread_id=thread_id,
                event_type=EventType.INTERRUPT_RESOLVED,
                payload=InterruptResolvedPayload(
                    interrupt_id=record.id,
                    status=status,
                    response=record.response if status == "resolved" else None,
                ).model_dump(),
            )
        except Exception as exc:  # noqa: BLE001 - reporting cannot reopen a fact
            log.warning(
                "interrupt.resolved could not be published for %s: %s",
                record.id,
                type(exc).__name__,
                extra={"interrupt_id": record.id, "run_id": run_id},
            )


__all__ = [
    "DEFAULT_INTERRUPT_TIMEOUT_S",
    "Interrupt",
    "InterruptService",
    "InterruptStatus",
    "Resolution",
    "waited_ms_of",
]
