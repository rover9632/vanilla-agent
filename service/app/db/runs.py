"""`run` repo (docs/plan.md T2.4).

Run lifecycle persistence per §6/§7 and invariant #4: an
``awaiting_input`` run is resumable purely from its DB row (+ `interrupt`
+ `event_log`), so the status *storage* lives here even though the loop
(T4.4 ``agent/loop.py``) owns the transitions themselves.

**The state machine is final (T4.4).** Six states, in two sets:
``RUN_ACTIVE`` (``pending``/``running``/``awaiting_input``) and
``RUN_TERMINAL`` (``completed``/``failed``/``cancelled``). There is no
``cancelling`` state — cancellation is the ``cancel_requested`` bit, which
carries strictly more information than a merged state would (it keeps
*which* active state the run was winding down from), and a crashed
``cancelling`` run would need exactly the same reconciliation as a crashed
``running`` one (T4.5). Terminal states are absorbing and the repo enforces it:
``set_status`` re-entering the same terminal state is a no-op, and moving a
terminal run to a *different* status (including back to an active one) raises
``ConflictError`` — so the loop's terminal write really is the last word on the
row, and a supervisor's crash handler cannot overwrite it by accident.

``RUN_ACTIVE``/``RUN_TERMINAL`` are the authority for what may be written
(``create``/``set_status`` raise ``ValueError`` for anything else), and a
guard test in ``tests/unit/test_db_migrate.py`` parses the schema's status
CHECK and asserts the two sets are equal, so the DDL and these frozensets
cannot drift apart in either direction.

``reclaim_active`` is the one method with no principal argument: the boot
sweep that turns the rows a killed process left ``running`` into recorded
failures cannot know whose they are. It is maintenance, not an API surface
(§8.2's 防呆 still holds for every user-reachable read).

`create` also sets ``thread.last_run_id`` + bumps ``updated_at`` inside
the same transaction (the thread's activity order stays truthful without
callers remembering to touch it) — with one exception since T10.2: a row created
with a ``parent_run_id`` bumps ``updated_at`` but does **not** take the pointer.
"This thread's run" means the user's run; a subagent is a step inside it, not a
turn of it, and it is reachable through its own ``run.parent_run_id``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.core.errors import ConflictError, NotFoundError
from app.core.principal import Principal

from ._common import EntityId, as_entity_id, dumps, loads, new_entity_id, now_iso
from .sqlite import SqliteDatabase

RUN_ACTIVE = frozenset({"pending", "running", "awaiting_input"})
RUN_TERMINAL = frozenset({"completed", "failed", "cancelled"})
RUN_STATUSES = RUN_ACTIVE | RUN_TERMINAL

_RUN_COLUMNS = (
    "id, thread_id, user_id, parent_run_id, agent_name, status, model,"
    " turn_count, max_turns, started_at, finished_at, error_code, in_tok,"
    " out_tok, cache_read_tok, cost_usd, cancel_requested, config_version,"
    " params_json"
)


@dataclass(frozen=True)
class Run:
    id: str
    thread_id: str
    user_id: str
    parent_run_id: str | None
    agent_name: str | None
    status: str
    model: str
    turn_count: int
    max_turns: int
    started_at: str
    finished_at: str | None
    error_code: str | None
    in_tok: int
    out_tok: int
    cache_read_tok: int
    cost_usd: float
    cancel_requested: bool
    config_version: int
    params: dict[str, Any]


def _run(row) -> Run:
    return Run(
        id=str(row["id"]),
        thread_id=str(row["thread_id"]),
        user_id=str(row["user_id"]),
        parent_run_id=(
            None if row["parent_run_id"] is None else str(row["parent_run_id"])
        ),
        agent_name=None if row["agent_name"] is None else str(row["agent_name"]),
        status=str(row["status"]),
        model=str(row["model"]),
        turn_count=int(row["turn_count"]),
        max_turns=int(row["max_turns"]),
        started_at=str(row["started_at"]),
        finished_at=None if row["finished_at"] is None else str(row["finished_at"]),
        error_code=None if row["error_code"] is None else str(row["error_code"]),
        in_tok=int(row["in_tok"]),
        out_tok=int(row["out_tok"]),
        cache_read_tok=int(row["cache_read_tok"]),
        cost_usd=float(row["cost_usd"]),
        cancel_requested=bool(row["cancel_requested"]),
        config_version=int(row["config_version"]),
        params=loads(str(row["params_json"])),
    )


class RunRepo:
    def __init__(self, db: SqliteDatabase) -> None:
        self._db = db

    async def create(
        self,
        principal: Principal,
        thread_id: EntityId,
        *,
        model: str,
        max_turns: int,
        config_version: int,
        agent_name: str | None = None,
        parent_run_id: EntityId | None = None,
        params: Mapping[str, Any] | None = None,
        status: str = "pending",
    ) -> Run:
        """Start a run record on an open thread (raises NotFoundError for
        foreign/missing thread, ConflictError for archived)."""
        if status not in RUN_STATUSES:
            raise ValueError(f"unknown run status {status!r}")
        if max_turns < 1:
            raise ValueError(f"max_turns must be >= 1 (got {max_turns})")
        tid = as_entity_id(thread_id)
        prid = None if parent_run_id is None else as_entity_id(parent_run_id)
        user_id = principal.user_id
        rid = new_entity_id()
        ts = now_iso()

        def op(conn) -> Run:
            thread = conn.execute(
                "SELECT status FROM thread WHERE id = ? AND user_id = ?",
                (tid, user_id),
            ).fetchone()
            if thread is None:
                raise NotFoundError("thread not found")
            if str(thread["status"]) != "open":
                raise ConflictError("thread is archived")
            if prid is not None:
                parent = conn.execute(
                    "SELECT id FROM run WHERE id = ? AND user_id = ?",
                    (prid, user_id),
                ).fetchone()
                if parent is None:
                    raise NotFoundError("parent run not found")
            conn.execute(
                f"INSERT INTO run ({_RUN_COLUMNS}) VALUES"
                " (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, NULL, NULL, 0, 0, 0, 0.0, 0, ?, ?)",
                (
                    rid,
                    tid,
                    user_id,
                    prid,
                    agent_name,
                    status,
                    model,
                    max_turns,
                    ts,
                    config_version,
                    dumps(params),
                ),
            )
            if prid is None:
                conn.execute(
                    "UPDATE thread SET last_run_id = ?, updated_at = ?"
                    " WHERE id = ? AND user_id = ?",
                    (rid, ts, tid, user_id),
                )
            else:
                # A subagent run (T10.2) is activity on the thread but not *the thread's
                # latest turn*: ``last_run_id`` is what a detail view and a reconnecting client
                # read as "the run of this conversation", and pointing it at a child would make
                # the user's own run unreachable by that pointer for as long as the delegation
                # ran — while the child is already findable through ``run.parent_run_id`` and
                # ``GET /runs/{id}``. ``updated_at`` is still bumped: the thread list's order
                # genuinely changed.
                conn.execute(
                    "UPDATE thread SET updated_at = ? WHERE id = ? AND user_id = ?",
                    (ts, tid, user_id),
                )
            row = conn.execute(
                f"SELECT {_RUN_COLUMNS} FROM run WHERE id = ?", (rid,)
            ).fetchone()
            assert row is not None
            return _run(row)

        return await self._db.write(op)

    async def get(self, principal: Principal, run_id: EntityId) -> Run | None:
        rid = as_entity_id(run_id)
        user_id = principal.user_id

        def op(conn) -> Run | None:
            row = conn.execute(
                f"SELECT {_RUN_COLUMNS} FROM run WHERE id = ? AND user_id = ?",
                (rid, user_id),
            ).fetchone()
            return _run(row) if row is not None else None

        return await self._db.read(op)

    async def active_for(
        self, principal: Principal, thread_id: EntityId, *, root_only: bool = False
    ) -> Run | None:
        """The thread's newest still-active run (§7's one-conversation-per-thread
        rule, asked by T5.2a before starting another).

        ``root_only`` (T10.2) narrows the answer to runs the user started — those with no
        ``parent_run_id`` — for the callers whose question is *"which conversation is this
        thread having?"*: ``POST /threads/{id}/steer`` and the detail view's ``active_run``. A
        live subagent shares its parent's thread by design, so without the filter the newest
        active row would be the child: a user's note would be attached to a run that reads no
        queue (:meth:`app.agent.spawn.SubagentSpawner._start` hands it ``steers=None``) and
        would then sit in the transcript reading "queued" forever, while a panel binding its
        stream would follow a subagent's dialogue instead of the user's.
        :meth:`app.agent.assembly.RunAssembler.submit` deliberately keeps ``root_only=False``:
        its question is "may this thread take another run at all", and a thread with a live
        child answers no either way — a child is still a writer on this thread's history.

        Why the row is the right authority, even though invariant #4 warns that a
        ``running`` row is not proof of a live task: the question is not "is a task
        running" but "may this thread take another run", and a row left active by a
        dead process answers that the same way a live one does — no second run may
        start on top of it. The dangling case cannot outlive boot: the lifespan runs
        :meth:`app.agent.runner.RunManager.reclaim_dangling` *before* serving, so any
        row an earlier process left active is terminal by the time a request could
        read it.

        The same ``RUN_ACTIVE`` set the reclaim uses is the predicate here, so the
        two cannot drift into disagreeing about what "still going" means.
        """
        tid = as_entity_id(thread_id)
        user_id = principal.user_id
        marks = ", ".join("?" for _ in RUN_ACTIVE)
        statuses = sorted(RUN_ACTIVE)
        # ``parent_run_id IS NULL`` is the whole root filter: NULL-ness is exactly the fact the
        # column stores, so there is no third state to write around.
        roots = " AND parent_run_id IS NULL" if root_only else ""

        def op(conn) -> Run | None:
            row = conn.execute(
                f"SELECT {_RUN_COLUMNS} FROM run"
                f" WHERE thread_id = ? AND user_id = ? AND status IN ({marks}){roots}"
                # `id` is UUIDv7, so it orders by creation time: the tie-break makes
                # "the newest active run" deterministic when two rows share a
                # `started_at` (the clock is millisecond-granular), which matters only
                # for the id reported in the 409's details — any active row already
                # answers the question asked.
                " ORDER BY started_at DESC, id DESC LIMIT 1",
                (tid, user_id, *statuses),
            ).fetchone()
            return _run(row) if row is not None else None

        return await self._db.read(op)

    async def list_by_thread(
        self, principal: Principal, thread_id: EntityId, *, limit: int = 50
    ) -> list[Run]:
        tid = as_entity_id(thread_id)
        user_id = principal.user_id
        if limit < 1:
            raise ValueError(f"limit must be >= 1 (got {limit})")
        return await self._db.read(
            lambda conn: [
                _run(r)
                for r in conn.execute(
                    f"SELECT {_RUN_COLUMNS} FROM run"
                    " WHERE thread_id = ? AND user_id = ?"
                    " ORDER BY started_at DESC LIMIT ?",
                    (tid, user_id, limit),
                )
            ]
        )

    async def set_status(
        self,
        principal: Principal,
        run_id: EntityId,
        status: str,
        *,
        error_code: str | None = None,
    ) -> Run:
        """Move the run to *status*; terminal states stamp ``finished_at``.

        **Terminal is absorbing.** Re-entering the *same* terminal state is
        idempotent (a recorder retry must not error), but moving a terminal run
        anywhere else raises :class:`ConflictError` — including back to an active
        state. Without that guard the row is not a record: a crash handler that
        stamps ``failed`` would silently overwrite a run that already reported
        ``completed``, and a bug could resurrect one to ``running`` (both
        reproduced before this guard existed). Callers that legitimately race a
        terminal write (T4.5's supervisor) must read the status first or catch
        the conflict; the loop's own best-effort terminal writes swallow it.

        Raises NotFoundError for foreign/missing runs, ValueError for a status
        outside RUN_STATUSES.
        """
        if status not in RUN_STATUSES:
            raise ValueError(f"unknown run status {status!r}")
        rid = as_entity_id(run_id)
        user_id = principal.user_id
        ts = now_iso()

        def op(conn) -> Run:
            row = conn.execute(
                f"SELECT {_RUN_COLUMNS} FROM run WHERE id = ? AND user_id = ?",
                (rid, user_id),
            ).fetchone()
            if row is None:
                raise NotFoundError("run not found")
            current = _run(row)
            if current.status in RUN_TERMINAL:
                if current.status == status:
                    return current
                raise ConflictError(
                    f"run is already terminal ({current.status}); refusing to"
                    f" move it to {status}"
                )
            conn.execute(
                "UPDATE run SET status = ?, error_code = ?, finished_at = ?"
                " WHERE id = ? AND user_id = ?",
                (
                    status,
                    error_code,
                    ts if status in RUN_TERMINAL else None,
                    rid,
                    user_id,
                ),
            )
            after = conn.execute(
                f"SELECT {_RUN_COLUMNS} FROM run WHERE id = ? AND user_id = ?",
                (rid, user_id),
            ).fetchone()
            assert after is not None
            return _run(after)

        return await self._db.write(op)

    async def set_params(
        self, principal: Principal, run_id: EntityId, params: Mapping[str, Any]
    ) -> Run:
        """Overwrite ``run.params_json`` with the run's audit snapshot.

        Two writers, by design: the endpoint that created the run records the
        request it built (so a run that died before its first turn is still
        explainable), and the loop overwrites it at the terminal write with the
        full picture — what was actually sent, the resolved parameters, the
        context sizes, and every degradation note. This is a *snapshot*, not an
        append-only ledger: the ordered truth is ``event_log``.

        The payload is JSON-encoded here so the schema's ``json_valid`` CHECK
        cannot be tripped by a caller passing something unserializable by
        accident (that raises from ``dumps`` before the write).
        """
        rid = as_entity_id(run_id)
        user_id = principal.user_id
        body = dumps(params)

        def op(conn) -> Run:
            cur = conn.execute(
                "UPDATE run SET params_json = ? WHERE id = ? AND user_id = ?",
                (body, rid, user_id),
            )
            if cur.rowcount != 1:
                raise NotFoundError("run not found")
            row = conn.execute(
                f"SELECT {_RUN_COLUMNS} FROM run WHERE id = ?", (rid,)
            ).fetchone()
            assert row is not None
            return _run(row)

        return await self._db.write(op)

    async def request_cancel(self, principal: Principal, run_id: EntityId) -> bool:
        """§7 cancel, idempotent: sets ``cancel_requested`` while the run
        is still active. Returns True if the flag newly flipped, False if
        it was already set or the run is terminal (both are successes for
        the endpoint). Raises NotFoundError for foreign/missing runs."""
        rid = as_entity_id(run_id)
        user_id = principal.user_id

        def op(conn) -> bool:
            row = conn.execute(
                "SELECT status, cancel_requested FROM run WHERE id = ? AND user_id = ?",
                (rid, user_id),
            ).fetchone()
            if row is None:
                raise NotFoundError("run not found")
            if (
                str(row["status"]) not in RUN_ACTIVE
                or int(row["cancel_requested"]) == 1
            ):
                return False
            cur = conn.execute(
                "UPDATE run SET cancel_requested = 1"
                " WHERE id = ? AND user_id = ? AND cancel_requested = 0",
                (rid, user_id),
            )
            return cur.rowcount == 1

        return await self._db.write(op)

    async def reclaim_active(
        self, *, error_code: str, exclude: Sequence[str] = ()
    ) -> tuple[list[Run], list[Run]]:
        """Stamp every reclaimable active run ``failed``, report the kept
        waits — returns ``(reclaimed, kept)``.

        Process-level maintenance, not an HTTP surface (the precedent is
        :meth:`app.db.audit.AuditRepo.record`'s ``principal=None``): the boot
        reconciliation T4.5 performs cannot know whose runs the previous process
        left dangling, and there is no cross-user read predicate to pass. It is
        deliberately reachable from nothing in ``app/api`` — a caller that can
        name a user keeps using ``get``/``set_status``, which carry §8.2's
        防呆. Invariant #4's other half is why this exists at all: a row left
        ``running`` by a killed process is a *false* state that every later
        reader (``GET /runs``, the frontend, T13.4's concurrency gate) would
        otherwise trust forever.

        **The T8.1 narrowing.** M4 stamped all three active states because it
        had no way to tell a resumable wait from an abandoned one; with the
        ``interrupt`` table landed, it can. An ``awaiting_input`` row with at
        least one ``pending`` interrupt is now *kept* — that pair is exactly
        what invariant #4 promises survives a restart (durable row + durable
        ask, resolvable) — and everything else is stamped as before, including
        an ``awaiting_input`` row whose asks all expired or were answered.
        **T10.3 narrows that keep to root runs**: the predicate also requires
        ``parent_run_id IS NULL``, because a subagent's wait has nothing to
        return to — no conversation of its own, and no rebuild path (its persona,
        surface and brief are derived from a parent task a restart deleted). A
        parked child is therefore reclaimed with its subtree, and the caller
        settles its open waits
        (:meth:`app.db.interrupts.InterruptRepo.cancel_pending_for_runs`). The
        predicate reads the ``interrupt`` table via EXISTS inside the same
        writer transaction, so a settle racing the sweep cannot be torn
        between the SELECT and the UPDATE: whichever way the statuses moved,
        the compare-and-set UPDATE re-checks and each row lands in exactly one
        result list. Callers pair this with
        :meth:`app.db.interrupts.InterruptRepo.expire_overdue` — expire first,
        then sweep — or overdue waits would masquerade as kept forever.

        One writer transaction, and the ``UPDATE`` carries the same
        ``status IN RUN_ACTIVE`` predicate as the ``SELECT``: the sweep is
        compare-and-set, so a row that reached a terminal state concurrently is
        neither rewritten nor returned. Terminal rows are never touched —
        rewriting one is exactly what the absorbing rule forbids.

        *error_code* is required and non-empty (a ``failed`` row with no reason
        is ungreppable); it names the *cause of death*, since nothing here can
        tell whether the process was killed, crashed or is still coming back.
        *exclude* names runs this process is supervising — a live task owns its
        row (invariant #1) and is not a dangling fact. It spares both lists: a
        run being asked live right now is neither a false state nor a lost
        wait.
        """
        if not error_code.strip():
            raise ValueError("reclaim_active requires a non-empty error_code")
        excluded = tuple(dict.fromkeys(as_entity_id(rid) for rid in exclude))
        active = sorted(RUN_ACTIVE)
        placeholders = ", ".join("?" for _ in active)
        # The kept-vs-reclaimable split is one boolean the SELECT computes and
        # the loop routes on; the reclaimable half's UPDATE re-checks the active
        # set, so a row that went terminal between SELECT and UPDATE lands in
        # neither list (the CAS matches nothing).
        # A **child's** wait is never a kept wait (T10.3). Invariant #4's promise is to the
        # conversation, and a subagent has none of its own: its run is a step inside its
        # parent's turn, its context is derived from a parent task that a restart deleted,
        # and nothing in the system can drive it onward (:meth:`RunAssembler.resume` refuses
        # non-root rows, and the parent re-dispatches a fresh ``task`` call instead). Keeping
        # such a row would be the permanently-awaiting state M4 named as worse than
        # ``failed`` — a live question owned by a dead conversation, counted by the badge and
        # answerable into the void. So a parked child is reclaimed with its subtree, and the
        # caller settles its open waits
        # (:meth:`app.db.interrupts.InterruptRepo.cancel_pending_for_runs`).
        pending_exists = (
            "EXISTS (SELECT 1 FROM interrupt i"
            " WHERE i.run_id = run.id AND i.status = 'pending')"
            " AND run.parent_run_id IS NULL"
        )
        where = f"status IN ({placeholders})"
        params: list[Any] = [*active]
        if excluded:
            where += f" AND id NOT IN ({', '.join('?' for _ in excluded)})"
            params.extend(excluded)
        ts = now_iso()

        def op(conn) -> tuple[list[Run], list[Run]]:
            rows = conn.execute(
                f"SELECT {_RUN_COLUMNS},"
                f" CASE WHEN {pending_exists} THEN 1 ELSE 0 END AS has_pending"
                f" FROM run WHERE {where} ORDER BY started_at, id",
                params,
            ).fetchall()
            reclaimed: list[Run] = []
            kept: list[Run] = []
            for row in rows:
                if row["has_pending"]:
                    # Invariant #4's promised state: write nothing. The row
                    # keeps ``awaiting_input`` and its pending ask stays
                    # answerable — the caller reports the keep so the boot log
                    # answers "why is this one still active".
                    kept.append(_run(row))
                    continue
                stamped = conn.execute(
                    "UPDATE run SET status = ?, error_code = ?, finished_at = ?"
                    " WHERE id = ? AND status IN ("
                    + ", ".join("?" for _ in active)
                    + ")",
                    ["failed", error_code, ts, str(row["id"]), *active],
                )
                if stamped.rowcount == 1:
                    reclaimed.append(_run(row))
            return reclaimed, kept

        return await self._db.write(op)

    async def bump_turn(self, principal: Principal, run_id: EntityId) -> Run:
        """turn_count += 1 (loop bookkeeping, invariant #3's checkpoint
        side effect)."""
        rid = as_entity_id(run_id)
        user_id = principal.user_id

        def op(conn) -> Run:
            cur = conn.execute(
                "UPDATE run SET turn_count = turn_count + 1"
                " WHERE id = ? AND user_id = ?",
                (rid, user_id),
            )
            if cur.rowcount != 1:
                raise NotFoundError("run not found")
            row = conn.execute(
                f"SELECT {_RUN_COLUMNS} FROM run WHERE id = ?", (rid,)
            ).fetchone()
            assert row is not None
            return _run(row)

        return await self._db.write(op)

    async def add_usage(
        self,
        principal: Principal,
        run_id: EntityId,
        *,
        in_tok: int = 0,
        out_tok: int = 0,
        cache_read_tok: int = 0,
        cost_usd: float = 0.0,
    ) -> Run:
        """Accumulate the run-row counters (the denormalized view §6; the
        per-event ledger is the `usage` table)."""
        if min(in_tok, out_tok, cache_read_tok) < 0 or cost_usd < 0:
            raise ValueError("usage deltas must be non-negative")
        rid = as_entity_id(run_id)
        user_id = principal.user_id

        def op(conn) -> Run:
            cur = conn.execute(
                "UPDATE run SET in_tok = in_tok + ?, out_tok = out_tok + ?,"
                " cache_read_tok = cache_read_tok + ?, cost_usd = cost_usd + ?"
                " WHERE id = ? AND user_id = ?",
                (in_tok, out_tok, cache_read_tok, cost_usd, rid, user_id),
            )
            if cur.rowcount != 1:
                raise NotFoundError("run not found")
            row = conn.execute(
                f"SELECT {_RUN_COLUMNS} FROM run WHERE id = ?", (rid,)
            ).fetchone()
            assert row is not None
            return _run(row)

        return await self._db.write(op)
