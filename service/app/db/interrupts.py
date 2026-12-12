"""`interrupt` repo (docs/plan.md §6's table; the persistence half of T8.1).

One row per HITL wait (ADR-012: permission approvals, `ask_user`, plan
approvals and MCP elicitations are *one mechanism*, not four). The DDL was
frozen in 0001; this module is the first writer, and the row's facts are the
reason the table exists at all: **an interrupt is durable, the waiter is
not.** A killed process loses its futures but not the pending row, which is
what makes "resolve after restart" (invariant #4) a DB operation rather than
a memory one. What deliberately stays out of the DB is the *effect* — a
`session` grant answered by an approval lives in
:class:`app.permissions.grants.SessionGrantStore` only (§6: 事实入库、效果不入库).

Ownership has no `user_id` column of its own: it is JOIN-enforced through the
interrupt's run, the same shape `tool_call` uses (§8.2 — a foreign row reads
as absent, never as forbidden).

Statuses are one non-terminal value and three absorbing ones. The DDL's
CHECK and :data:`INTERRUPT_STATUSES` / :data:`INTERRUPT_TYPES` are pinned
equal by structure guards in ``tests/unit/test_db_migrate.py`` (the
``tool_call`` precedent), and every terminal write is a compare-and-set on
``status='pending'``: the row is a record, so "who answered first" is decided
by the database, not by whichever caller read it last.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Final

from app.core import clock
from app.core.errors import ConflictError, NotFoundError
from app.core.principal import Principal

from ._common import EntityId, as_entity_id, dumps, loads, new_entity_id, now_iso
from .runs import RUN_ACTIVE
from .sqlite import SqliteDatabase

#: The one non-terminal status: the wait is open and whoever answers first wins.
INTERRUPT_PENDING: Final = "pending"
#: Terminal and absorbing, like the run and tool-call states. ``expired`` is
#: the waiter's timeout claim; ``cancelled`` is "the run stopped caring"
#: (invariant #3: a cancellation is an intent, recorded, never relabelled).
INTERRUPT_TERMINAL: Final = frozenset({"resolved", "expired", "cancelled"})
INTERRUPT_STATUSES: Final = frozenset({INTERRUPT_PENDING}) | INTERRUPT_TERMINAL
#: The four HITL kinds sharing this table (§4); the DDL CHECK lists the same set.
INTERRUPT_TYPES: Final = frozenset(
    {"permission", "question", "plan_approval", "elicitation"}
)

#: Cap on the JSON blobs this repo stores. Both are server-shaped in today's
#: callers (a `prompt` the gate built, a `response` the resolve endpoint
#: validated), so this is a bound on *pathological* input, not a feature
#: limit: an unbounded row here is an unbounded ``event_log`` payload and an
#: unbounded trace page. 64 KiB is a deliberate head-room margin over any
#: structured prompt M8 plans to render.
INTERRUPT_JSON_MAX_CHARS: Final = 64 * 1024

_INTERRUPT_COLUMNS = (
    "id, run_id, tool_call_id, type, prompt_json, status, response_json,"
    " created_at, timeout_at, resolved_at, resolver_user_id"
)


@dataclass(frozen=True)
class InterruptRecord:
    id: str
    run_id: str
    #: NULL for an interrupt no call owns. All three kinds wired so far do write it — a
    #: permission `ask` (T8.2), `ask_user` (T8.3) and `plan_approval` (T8.4) each park one
    #: tool call — and the id is the key a resumed run adopts its answer by
    #: (`latest_for_tool_call`). T8.1's note here guessed the plan kind would be the one that
    #: legitimately has none ("it stops a run, not a call"); the landed shape refutes it: a
    #: plan approval is raised by `exit_plan_mode`, so it has a call, and *not* recording it
    #: would leave a restarted run unable to find its own answer — raising a second approval
    #: and re-parking the run for one decision. The column stays nullable because
    #: `elicitation` (T11.x) genuinely has no call.
    tool_call_id: int | None
    type: str
    prompt: dict[str, Any]
    status: str
    #: Non-NULL exactly when ``status == "resolved"`` — the row keeps *what was
    #: answered*, never who expired or cancelled it beyond the status itself.
    response: dict[str, Any] | None
    created_at: str
    timeout_at: str
    #: The moment the row went terminal, for any terminal status (see
    #: :meth:`InterruptRepo.settle`).
    resolved_at: str | None
    #: Who answered. Only ``resolved`` rows name a resolver: an expiry has no
    #: author, and a cancellation's author is the run's cancel path, whose
    #: identity is already in ``audit_log``/events (§8.9: 审批必须带身份 —
    #: the requirement is on approvals, and approvals are the named rows).
    resolver_user_id: str | None


def _record(row) -> InterruptRecord:
    return InterruptRecord(
        id=str(row["id"]),
        run_id=str(row["run_id"]),
        tool_call_id=(
            None if row["tool_call_id"] is None else int(row["tool_call_id"])
        ),
        type=str(row["type"]),
        prompt=loads(str(row["prompt_json"])),
        status=str(row["status"]),
        response=None if row["response_json"] is None else loads(row["response_json"]),
        created_at=str(row["created_at"]),
        timeout_at=str(row["timeout_at"]),
        resolved_at=None if row["resolved_at"] is None else str(row["resolved_at"]),
        resolver_user_id=(
            None if row["resolver_user_id"] is None else str(row["resolver_user_id"])
        ),
    )


def _checked_json(payload: Mapping[str, Any] | None, *, field: str) -> str:
    """Serialize *payload* and enforce :data:`INTERRUPT_JSON_MAX_CHARS`."""
    text = dumps(payload)
    if len(text) > INTERRUPT_JSON_MAX_CHARS:
        raise ValueError(
            f"interrupt {field} exceeds {INTERRUPT_JSON_MAX_CHARS} characters"
            f" ({len(text)})"
        )
    return text


def _checked_timeout(timeout_s: float) -> str:
    """The ``timeout_at`` stamp for a wait of *timeout_s* seconds, now.

    Finite-and-positive is the whole validation: ``timeout_at`` is NOT NULL in
    the DDL, and an inf/NaN deadline would be an interrupt that can never
    expire — the exact unbounded state the boot sweep exists to bound.
    """
    if not math.isfinite(timeout_s) or timeout_s <= 0:
        raise ValueError("interrupt timeout must be a positive finite number")
    return (clock.now() + timedelta(seconds=timeout_s)).isoformat()


class InterruptRepo:
    def __init__(self, db: SqliteDatabase) -> None:
        self._db = db

    async def create(
        self,
        principal: Principal,
        run_id: EntityId,
        *,
        type: str,
        prompt: Mapping[str, Any],
        timeout_s: float,
        tool_call_id: int | None = None,
    ) -> InterruptRecord:
        """Park a pending interrupt on an **active** run; returns the row.

        The run must exist, belong to *principal*, and still be active: a
        pending interrupt on a terminal run is the false state invariant #4
        exists to prevent — it would show in the pending badge forever and
        could never be answered meaningfully. Foreign/missing runs raise
        ``NotFoundError`` (§8.2), terminal ones ``ConflictError`` — an
        ask-after-finish is a caller bug, and silently succeeding would make
        the dead run look resumable.

        ``timeout_at`` is computed from the injectable clock here so every
        row's deadline is written once, at the moment the row exists; the
        waiter-side countdown (:mod:`app.hitl.interrupts`) reads the same
        number, it does not invent a second one.
        """
        if type not in INTERRUPT_TYPES:
            raise ValueError(
                f"invalid interrupt type {type!r} (want {sorted(INTERRUPT_TYPES)})"
            )
        prompt_json = _checked_json(prompt, field="prompt")
        timeout_at = _checked_timeout(timeout_s)
        rid = as_entity_id(run_id)
        user_id = principal.user_id
        iid = new_entity_id()
        active = sorted(RUN_ACTIVE)
        marks = ", ".join("?" for _ in active)

        def op(conn) -> InterruptRecord:
            run = conn.execute(
                f"SELECT id FROM run WHERE id = ? AND user_id = ?"
                f" AND status IN ({marks})",
                (rid, user_id, *active),
            ).fetchone()
            if run is None:
                # Distinguish "not yours / not there" from "yours but done":
                # the caller's error differs (a bug in the wait path vs a §8.2
                # probe of a row it cannot name), and only the second read is
                # reachable for the run's real owner.
                if (
                    conn.execute(
                        "SELECT id FROM run WHERE id = ? AND user_id = ?",
                        (rid, user_id),
                    ).fetchone()
                    is None
                ):
                    raise NotFoundError("run not found")
                raise ConflictError(
                    f"run {rid} is not active; refusing to park an interrupt"
                )
            conn.execute(
                "INSERT INTO interrupt (id, run_id, tool_call_id, type,"
                " prompt_json, status, created_at, timeout_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    iid,
                    rid,
                    tool_call_id,
                    type,
                    prompt_json,
                    INTERRUPT_PENDING,
                    now_iso(),
                    timeout_at,
                ),
            )
            after = conn.execute(
                f"SELECT {_INTERRUPT_COLUMNS} FROM interrupt WHERE id = ?",
                (iid,),
            ).fetchone()
            assert after is not None
            return _record(after)

        return await self._db.write(op)

    async def get(
        self, principal: Principal, interrupt_id: EntityId
    ) -> InterruptRecord | None:
        """The row, or ``None`` (missing *or* foreign — §8.2 makes them one)."""
        iid = as_entity_id(interrupt_id)
        user_id = principal.user_id
        cols = f"i.{_INTERRUPT_COLUMNS.replace(', ', ', i.')}"

        def op(conn) -> InterruptRecord | None:
            row = conn.execute(
                f"SELECT {cols} FROM interrupt i"
                " JOIN run r ON r.id = i.run_id"
                " WHERE i.id = ? AND r.user_id = ?",
                (iid, user_id),
            ).fetchone()
            return _record(row) if row is not None else None

        return await self._db.read(op)

    async def latest_for_tool_call(
        self, principal: Principal, tool_call_id: int
    ) -> InterruptRecord | None:
        """The newest wait recorded against one ``tool_call`` row, or ``None``.

        This is the read that makes a **cross-restart approval** deliverable
        (docs/plan.md T8.2): a resumed run re-dispatches the call that was parked, the
        gate answers ``ask`` again as if nothing had happened (its snapshot has no
        memory of the wait), and the answer of record is not a resurrected Future — it
        is this row. ``tool_call_id`` rather than ``(run_id, call_id)`` because the
        ``interrupt`` table already names the call it belongs to, and the row id is the
        one key that survives a restart.

        Newest, not "the" one: more than one wait can legitimately be recorded for the
        same call across a resume (a re-ask after a config generation change), and the
        live answer is the latest one — an older settled row is history, and history is
        what the other reads are for.

        Ownership is the run JOIN again (§8.2): a foreign caller reads ``None``, never
        "forbidden", and cannot learn that the approval exists.
        """
        tcid = int(tool_call_id)
        user_id = principal.user_id
        cols = f"i.{_INTERRUPT_COLUMNS.replace(', ', ', i.')}"

        def op(conn) -> InterruptRecord | None:
            row = conn.execute(
                f"SELECT {cols} FROM interrupt i"
                " JOIN run r ON r.id = i.run_id"
                " WHERE i.tool_call_id = ? AND r.user_id = ?"
                " ORDER BY i.created_at DESC, i.id DESC LIMIT 1",
                (tcid, user_id),
            ).fetchone()
            return _record(row) if row is not None else None

        return await self._db.read(op)

    async def oldest_pending_for_run(
        self, principal: Principal, run_id: EntityId
    ) -> InterruptRecord | None:
        """The wait this run is parked on right now, or ``None``.

        Read by :mod:`app.agent.forward` (T10.3) to answer one question about a
        **subagent**: is its task sitting on a human rather than on a provider? The
        parent's bound on waiting for a child is the child's own budget, and a person
        reading an approval card is not that budget's work — so the parent needs the
        row's deadline, which is durable, not a guess about what the child is doing.

        *Oldest* pending, not newest: a run parks on one wait at a time (its task is
        blocked inside the call that raised it), so multiple pending rows for one run
        mean a resume re-asked without the earlier row settling, and the earlier
        deadline is the one still governing — the shorter answer of two truths.

        Ownership is the run JOIN (§8.2), which is also what makes a child's wait
        readable by its parent's principal: delegation keeps the thread, so the same
        user owns both rows.
        """
        rid = as_entity_id(run_id)
        user_id = principal.user_id
        cols = f"i.{_INTERRUPT_COLUMNS.replace(', ', ', i.')}"

        def op(conn) -> InterruptRecord | None:
            row = conn.execute(
                f"SELECT {cols} FROM interrupt i"
                " JOIN run r ON r.id = i.run_id"
                " WHERE i.run_id = ? AND r.user_id = ? AND i.status = ?"
                " ORDER BY i.created_at, i.id LIMIT 1",
                (rid, user_id, INTERRUPT_PENDING),
            ).fetchone()
            return _record(row) if row is not None else None

        return await self._db.read(op)

    async def list(
        self,
        principal: Principal,
        *,
        status: str | None = None,
        limit: int = 50,
    ) -> list[InterruptRecord]:
        """The caller's interrupts, newest waits first (``created_at`` is
        UUIDv7-clock-ordered, and pending rows are what the badge counts).

        *status* is the §7 query filter (``GET /interrupts?status=pending``);
        ``None`` means every status. Ordering by ``(created_at, id)`` desc
        keeps the page stable for rows sharing a timestamp.
        """
        if status is not None and status not in INTERRUPT_STATUSES:
            raise ValueError(
                f"invalid interrupt status {status!r}"
                f" (want {sorted(INTERRUPT_STATUSES)} or None)"
            )
        if limit < 1:
            raise ValueError(f"limit must be >= 1 (got {limit})")
        user_id = principal.user_id
        cols = f"i.{_INTERRUPT_COLUMNS.replace(', ', ', i.')}"
        sql = (
            f"SELECT {cols} FROM interrupt i"
            " JOIN run r ON r.id = i.run_id"
            " WHERE r.user_id = ?"
        )
        params: list[Any] = [user_id]
        if status is not None:
            sql += " AND i.status = ?"
            params.append(status)
        sql += " ORDER BY i.created_at DESC, i.id DESC LIMIT ?"
        params.append(limit)
        return await self._db.read(
            lambda conn: [_record(r) for r in conn.execute(sql, params)]
        )

    async def settle(
        self,
        principal: Principal,
        interrupt_id: EntityId,
        *,
        status: str,
        response: Mapping[str, Any] | None = None,
    ) -> tuple[InterruptRecord, bool]:
        """Move ``pending`` -> terminal, compare-and-set; ``(row, wrote)``.

        Returns the row **as it now stands** either way: when another settle
        won the race, the caller adopts that outcome (``wrote=False``) rather
        than overwriting it — a resolved answer is a record, and both the
        first resolver and a late replay read the same facts. Idempotency of
        the plan's "重复 resolve 幂等" is therefore row-level: a second
        ``resolved`` settle of an already-resolved row returns the *first*
        response, whatever bytes the caller was about to send.

        *response* is required exactly for ``resolved`` (the answer the run
        will act on) and forbidden otherwise — ``expired``/``cancelled`` carry
        no answer, and inventing one would let a timeout claim to have been
        approved. ``resolver_user_id`` is stamped only for ``resolved`` too
        (§8.9); the other two terminal statuses have no author to name.

        Foreign/missing rows raise ``NotFoundError`` (ownership is the run
        JOIN, so one user cannot settle another's approval *or learn it
        exists*).
        """
        if status not in INTERRUPT_TERMINAL:
            raise ValueError(
                f"settle target {status!r} is not terminal"
                f" (want {sorted(INTERRUPT_TERMINAL)})"
            )
        if (status == "resolved") != (response is not None):
            raise ValueError(
                "interrupt response is required exactly for 'resolved'"
                f" (got response={response is not None})"
            )
        response_json = (
            None if response is None else _checked_json(response, field="response")
        )
        iid = as_entity_id(interrupt_id)
        user_id = principal.user_id
        ts = now_iso()

        def op(conn) -> tuple[InterruptRecord, bool]:
            row = conn.execute(
                "SELECT i.id FROM interrupt i JOIN run r ON r.id = i.run_id"
                " WHERE i.id = ? AND r.user_id = ?",
                (iid, user_id),
            ).fetchone()
            if row is None:
                raise NotFoundError("interrupt not found")
            cur = conn.execute(
                "UPDATE interrupt SET status = ?, response_json = ?,"
                " resolved_at = ?, resolver_user_id = ?"
                " WHERE id = ? AND status = ?",
                (
                    status,
                    response_json,
                    ts,
                    user_id if status == "resolved" else None,
                    iid,
                    INTERRUPT_PENDING,
                ),
            )
            after = conn.execute(
                f"SELECT {_INTERRUPT_COLUMNS} FROM interrupt WHERE id = ?",
                (iid,),
            ).fetchone()
            assert after is not None
            return _record(after), cur.rowcount == 1

        return await self._db.write(op)

    async def expire_overdue(self) -> list[InterruptRecord]:
        """CAS every ``pending`` row past its deadline to ``expired``; the
        rows expired, in ``created_at`` order.

        Process-level maintenance with no principal, exactly like
        :meth:`app.db.runs.RunRepo.reclaim_active` (the same precedent,
        :meth:`app.db.audit.AuditRepo.record`, is why the §8.2 防呆 test
        guards this method too): the boot sweep cannot know whose waits died
        with the previous process, and every *other* settle path does carry a
        principal. It exists so the T8.1 reclaim narrowing keeps its promise
        about the bad half of "never ``awaiting_input`` again": a preserved
        ``awaiting_input`` row is only *resumable-pending*, never a pendulum
        that outlived its own timeout — expiry is bounded, and once the last
        pending interrupt of a run is gone the same boot sweep reclaims the
        run as an ordinary dangling wait.

        Comparison is lexicographic over the stored ISO-8601 strings: both
        sides are written by :func:`app.core.clock.now` through
        :func:`app.db._common.now_iso`/``_checked_timeout`` in one offset
        format, so the text order *is* the time order for rows this
        application wrote. The one imprecision is admitted rather than
        papered over: ``isoformat`` omits ``.000000`` for exact seconds, and
        ``.`` sorts above ``+`` — two timestamps in the same second can
        compare in the wrong order. A deadline is therefore honored to within
        a second, which is the granularity a human-facing timeout has anyway.

        Each row is claimed one at a time with the ``status='pending'``
        predicate inside the UPDATE, so a settle that raced this sweep wins
        and its row simply is not reported here.
        """
        deadline = now_iso()

        def op(conn) -> list[InterruptRecord]:
            rows = conn.execute(
                f"SELECT {_INTERRUPT_COLUMNS} FROM interrupt"
                " WHERE status = ? AND timeout_at <= ?"
                " ORDER BY created_at, id",
                (INTERRUPT_PENDING, deadline),
            ).fetchall()
            expired: list[InterruptRecord] = []
            for row in rows:
                cur = conn.execute(
                    "UPDATE interrupt SET status = ?, resolved_at = ?"
                    " WHERE id = ? AND status = ?",
                    ("expired", deadline, str(row["id"]), INTERRUPT_PENDING),
                )
                if cur.rowcount == 1:
                    expired.append(_record(row))
            return expired

        return await self._db.write(op)

    async def cancel_pending_for_runs(self, run_ids: Sequence[EntityId]) -> list[str]:
        """CAS every ``pending`` wait of these runs to ``cancelled``; the ids cancelled.

        The companion of :meth:`app.db.runs.RunRepo.reclaim_active` for the one state that
        sweep no longer spares (T10.3): a **subagent's** parked approval. Its run is stamped
        terminal with its subtree, and a ``pending`` row beside a terminal run is a card the
        badge counts, a dialog can answer, and no waiter will ever adopt — the
        "permanently awaiting" failure M4 named, wearing an approval button. ``cancelled`` is
        the status for exactly that: the run stopped caring (§7's own words for the cancel
        path), and unlike ``expired`` it does not claim a deadline was reached.

        Process-level with no principal, for the same reason ``expire_overdue`` has none: the
        boot sweep cannot know whose waits died with the previous process, and the §8.2 防呆
        guard that covers that method names this one too. Ownership is not skipped — the rows
        are selected *by run id*, and a run id came from the sweep's own reclaimed list.

        One row at a time with ``status='pending'`` in the UPDATE, so an answer that raced the
        sweep keeps its record and simply is not reported here: a ``resolved`` wait on a dead
        run is a human decision that happened, which is a different fact from one that was
        withdrawn.
        """
        ids = tuple(dict.fromkeys(as_entity_id(rid) for rid in run_ids))
        if not ids:
            return []
        ts = now_iso()

        def op(conn) -> list[str]:
            marks = ", ".join("?" for _ in ids)
            rows = conn.execute(
                "SELECT id FROM interrupt"
                f" WHERE status = ? AND run_id IN ({marks}) ORDER BY created_at, id",
                (INTERRUPT_PENDING, *ids),
            ).fetchall()
            cancelled: list[str] = []
            for row in rows:
                cur = conn.execute(
                    "UPDATE interrupt SET status = ?, resolved_at = ?"
                    " WHERE id = ? AND status = ?",
                    ("cancelled", ts, str(row["id"]), INTERRUPT_PENDING),
                )
                if cur.rowcount == 1:
                    cancelled.append(str(row["id"]))
            return cancelled

        return await self._db.write(op)


__all__ = [
    "INTERRUPT_JSON_MAX_CHARS",
    "INTERRUPT_PENDING",
    "INTERRUPT_STATUSES",
    "INTERRUPT_TERMINAL",
    "INTERRUPT_TYPES",
    "InterruptRecord",
    "InterruptRepo",
]
