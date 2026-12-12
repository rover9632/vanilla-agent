"""Deriving a child run from a ``task`` call (docs/plan.md T10.2, §9).

:func:`app.agent.assembly.RunAssembler.submit` is the one place a **user's** run comes into
being; this module is the one place a **subagent's** run comes into being. The two share every
helper that decides what a run *is* — its context builder, its tool dispatcher, its lease and
recorder lifecycle — which is why this file holds policy and no machinery: the order in which
a run row, a config generation and a supervised task must appear is assembly's knowledge, and
a second copy of it here would be the second author §4 exists to prevent.

What is decided here, in the order it can go wrong:

* **Everything about the child comes from the snapshot its parent was born on.**
  :attr:`app.config.snapshot.ConfigSnapshot.agents` plus
  :func:`app.subagents.index.resolve_agent` — no second scan of ``config/agents/`` (T10.1's
  guard keeps banning the file-parsing half, :mod:`app.subagents.defs`, anywhere in this
  package), and no read of the *live* generation either: a ``SIGHUP`` landing between the
  parent's start and its delegation cannot change what the parent was told it could ask for
  (§3 invariant #6, applied one level down).
* **The child's surface is a subset of its parent's, by construction.** The narrowed
  :class:`app.tools.registry.ToolRegistry` is built from the parent registry's *bindings*,
  never from the full roster — so a definition naming a tool this generation dropped
  (disabled, unimplemented, over the per-request text budget) gets it dropped too. §8.5's "a
  declaration may narrow the surface, never widen it" is therefore not a check but a shape.
  ``tools:`` unset means inherit **minus** ``task``; ``tools: []`` means no tools at all; the
  two stay distinct because T10.1 kept them distinct (:class:`app.subagents.index.ResolvedAgent`).
* **Three budgets, three owners.** Nesting depth and children-in-flight are the two constants
  below. The child's turn count goes on its own ``run`` row, which is the one place
  :func:`app.agent.loop.run_turns` reads a turn budget from. Its wall clock is
  ``min(agent timeout_s, the parent's remaining budget)``: a child that could outlive the run
  that made it would turn ``settings.limits.wall_clock_s`` from a per-run promise into a
  per-agent one (§8.10).
* **A child answers; it does not converse.** Its history is exactly the brief — not the
  thread's rows, which is the whole economic point of a subagent — and it gets no HITL
  channel, no steering queue, and no plan-mode switch of its own. Surfacing a child's
  ``ask`` to the same user is T10.3's row: wiring one here would park the parent on a
  question no client has been shown yet, and the child's non-``read_only`` calls therefore
  land on the dispatcher's fail-closed refusal instead (§9's "没有 channel 接线的构建仍走 M7
  的终局拒绝"). The child *does* read the thread's live permission mode through the same
  :class:`app.permissions.thread_modes.ThreadModeStore` its parent uses — that store is keyed
  by ``(user, thread, generation)``, so sharing it is the only way to keep the property that
  matters here: **a child is never looser than the run that delegated to it.** A conversation
  switched into ``plan`` cannot be used to write through a subagent. Whether a child should
  also be able to *change* that mode, or hold a scope of its own, is the decision
  ``docs/plan.md`` §9 T10.3 names explicitly, and this module deliberately leaves it there.

Not here, so the next reader looks in the right place: **forwarding** the child's events into
the parent's stream (``forward.py``, T10.3 — until then those frames are durable in
``event_log`` under the child's own ``run_id``, readable through ``GET /runs/{id}/events``,
and a ``?run_id=``-bound SSE stream does not show them), and the durable-bit half of
**parent cancel → child** (a cancel arriving while no task of ours is live). The in-flight
case is handled here, because an answer nobody will read that keeps spending money is not a
defer-able leak.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Final

from app.agent.context import ContextBuilder
from app.agent.loop import INTERNAL_ERROR, LoopDeps, RunOutcome, RunTarget
from app.agent.model import ModelMessage
from app.agent.runner import RunHandle, RunManager, RunSpec
from app.agent.sse import EventHub
from app.config.snapshot import ConfigSnapshot
from app.core import clock as clock_mod
from app.core.clock import Clock
from app.core.errors import ConflictError, NotFoundError
from app.core.logging import get_logger
from app.core.principal import Principal
from app.db.messages import MessageRepo
from app.db.runs import RunRepo
from app.db.threads import ThreadRepo
from app.db.usage import UsageRepo
from app.subagents.index import ResolvedAgent, resolve_agent
from app.tools.base import ToolContext
from app.tools.builtin.task import TaskReport
from app.tools.registry import ToolRegistry

if TYPE_CHECKING:  # pragma: no cover - annotations only (PEP 563)
    # ``app.agent.assembly`` constructs this module's objects, so naming its types at runtime
    # would be an import cycle; the annotations are strings, and this is the one place the
    # direction is stated rather than implied.
    from app.agent.assembly import ProviderClients, RunAssembler

_logger = get_logger("vanilla.agent.spawn")

__all__ = [
    "MAX_CHILDREN_PER_RUN",
    "MAX_SPAWN_DEPTH",
    "TASK_TOOL_NAME",
    "SubagentSpawner",
]

#: How deep one conversation may nest delegations, counted in levels below the user's run: a
#: root run is 0, its children are 1, a grandchild is 2 and is a leaf.
#:
#: Two is the most M10 has a consumer for — T10.4's trace panel draws a parent-child tree, and
#: a third level would be paid for in tokens by a run no interface shows. Reaching level 2 is
#: already a decision by whoever wrote a definition: an inherited surface drops ``task``, so
#: only a ``config/agents/<name>.md`` naming it explicitly can nest, and the boot path already
#: refused such a file if ``tools.yaml`` disables the name
#: (:func:`app.config.refs.agent_reference_issues`). Raising the number is a reviewed code
#: change rather than a knob because depth is not a capacity an operator can reason about
#: apart from the definitions: level *n* costs the fan-out of every level above it, so the two
#: numbers below are one calculation, not two settings.
MAX_SPAWN_DEPTH: Final = 2

#: How many children one run may hold at once. Four parallel searches is the ordinary case
#: this exists to allow; a model that emits forty ``task`` calls in one turn is refused after
#: the fourth, in words that tell it to narrow the plan.
#:
#: Per *run* rather than per user or per process, deliberately: the total concurrency of runs
#: is quota, and quota already has an owner (``users.max_concurrent_runs``, applied by
#: T13.4's gate — which inherits from here the question of whether a child counts against its
#: parent's user or rides along with it, since :meth:`RunManager.live_count` counts both today
#: and a default of 1 would otherwise refuse the very first delegation). A third number here
#: that also tried to bound "what is this deployment spending" would be the usual two authors,
#: disagreeing the first time load arrived.
MAX_CHILDREN_PER_RUN: Final = 4

#: How long a timed-out child is given to record its own terminal state after
# ``SubagentSpawner`` cancels it. A fact the caller reads (:attr:`TaskReport.text`), not a
#: guarantee: if it does not settle, its row is the next boot's reclaim, exactly as it would
#: have been without the cancel.
_CANCEL_SETTLE_S: Final = 2.0

#: The tool name dropped from an inherited child surface. Restated as a literal rather than
#: imported from :mod:`app.tools.builtin.task` to keep that dependency one-directional: the
#: tool declares the seam, this module implements it.
TASK_TOOL_NAME: Final = "task"

#: How many of an index's names an unknown-name refusal lists, matching the cap
#: :data:`app.tools.builtin.skill.REFUSAL_SLUG_EXAMPLES` puts on the same shape of help.
REFUSAL_NAMES: Final = 12


def _seconds_since(stamp: str, budget_s: float, now: datetime) -> float:
    """How much of a run's wall-clock budget is left; negative once it is spent.

    Measured from the row's ``started_at``, which :meth:`app.db.runs.RunRepo.create` writes at
    creation — a moment *earlier* than the one :func:`app.agent.loop.run_turns` counts from.
    The skew is accepted in the conservative direction: a bound that expires slightly early
    refuses a delegation, while one that expires late lets a child run past the budget its
    parent is held to. An unreadable stamp yields ``0`` (nothing left), because a spawn path
    that guesses generously from a clock it cannot read is guessing with somebody else's
    money. (``app.db`` timestamps are this process's own ISO strings; the same parse rule, for
    the same reason, is :func:`app.hitl.interrupts`' countdown.)
    """
    try:
        started = datetime.fromisoformat(stamp)
    except ValueError:
        _logger.warning(
            "a run's started_at could not be read; treating its wall clock as spent"
        )
        return 0.0
    return budget_s - (now - started).total_seconds()


@dataclass(frozen=True)
class _Plan:
    """One delegation, decided: the definition, the surface, the bound, the level.

    Private and one-use because it crosses the one boundary in this file with a failure mode
    worth naming: :func:`~app.subagents.index.resolve_agent` answers what the *definition*
    asked for, and :meth:`SubagentSpawner._plan` answers what *this* run may hand over. Keeping
    the two apart — rather than mutating a ``ResolvedAgent`` on the way to the row — is what
    lets ``run.params_json`` record the decision instead of re-deriving it, and lets the two
    refusals ("no such agent", "over budget") stay distinguishable from the assembly failures
    that come after them.
    """

    resolved: ResolvedAgent
    #: The child's effective tool names, already narrowed. No ``None``: inheritance is
    #: resolved before this object exists, so "everything" is never an option here.
    tool_names: tuple[str, ...]
    #: Seconds this call will wait — ``min(timeout_s, parent's remaining budget)``.
    deadline_s: float
    #: The child's own level (root run's children are 1).
    depth: int


class SubagentSpawner:
    """The ``task`` channel of one run — :class:`app.tools.builtin.task.TaskChannel`.

    Built per run by :meth:`app.agent.assembly.RunAssembler.run_tools`, holding that run's
    snapshot, registry and identity. Two consequences of that scope are worth stating: the
    children-in-flight count is a plain integer on an object that dies with its run (no keyed
    table, no retention policy, no leak), and a *child's* dispatcher is built by the same call
    — so nesting is recursion over this class rather than a second code path, and the depth cap
    is the only thing that stops it.

    Single-threaded by construction: every mutation of :attr:`_live` happens synchronously
    between awaits on the one event loop (ADR-014), which is the same argument
    :class:`app.agent.assembly._ThreadGate` makes about its counter. The check and the
    reservation are kept in one await-free stretch for that reason; a check followed by an
    ``await`` and then an increment is a check that two concurrent calls can both pass.
    """

    def __init__(
        self,
        *,
        assembler: RunAssembler,
        runner: RunManager,
        hub: EventHub,
        runs: RunRepo,
        threads: ThreadRepo,
        messages: MessageRepo,
        usage: UsageRepo,
        clients: ProviderClients,
        principal: Principal,
        thread_id: str,
        run_id: str,
        snapshot: ConfigSnapshot,
        registry: ToolRegistry,
        clock: Clock | None = None,
    ) -> None:
        self._assembler = assembler
        self._runner = runner
        self._hub = hub
        self._runs = runs
        self._threads = threads
        self._messages = messages
        self._usage = usage
        self._clients = clients
        self._principal = principal
        self._thread_id = thread_id
        self._run_id = run_id
        self._snapshot = snapshot
        self._registry = registry
        self._clock = clock or clock_mod.get_clock()
        self._live = 0

    # —— the seam ——

    async def run(self, *, ctx: ToolContext, agent: str, prompt: str) -> TaskReport:
        """Delegate once, wait once, report. Never raises for a designed ending.

        ``ctx`` is the *parent's* call context, and this method reads nothing off it that the
        spawner does not already hold — the channel is per run, so the identity is the same
        object arrived at twice. It is passed because the seam
        (:class:`app.tools.builtin.task.TaskChannel`) is the one every HITL channel in this
        codebase uses: a handler hands over its context and the collaborator decides what to
        take from it, which is what lets a future milestone move a child to another thread
        without rewriting the tool.
        """
        # ``_plan`` took the slot as its last act — the check and the increment share one
        # await-free stretch, which is the only reason they cannot both be true for five
        # concurrent calls in one tool segment (the awaits it needs for the row chain and the
        # parent's budget all precede them). Released exactly once: immediately if no task ever
        # came to exist, otherwise when that task ends — which may be after this call gave up
        # waiting, and *should* be: a child still winding down is still holding a slot.
        plan = await self._plan(agent, prompt)
        if isinstance(plan, TaskReport):
            return plan  # a refusal; nothing was reserved
        released = False

        def release(_task: asyncio.Task[Any] | None = None) -> None:
            nonlocal released
            if released:
                return
            released = True
            self._live -= 1

        try:
            started = await self._start(plan, prompt, release)
            if isinstance(started, TaskReport):
                return started  # ``_start`` said why it made no task
            return await self._await(started, plan)
        finally:
            release()

    # —— budgets and the definition ——

    async def _plan(self, agent: str, prompt: str) -> _Plan | TaskReport:
        """Resolve the definition and every budget, or return the refusal that answered.

        The orderings are by what the model can *do* about the answer: a wrong name is cheap
        and actionable, so it is first and checked against the real index; the structural fact
        (this run may not nest) precedes the transient one (busy right now), because "narrow
        your plan" beats "come back later" when the former is true. Every read happens before
        the last two checks, and the last check and the reservation share one await-free stretch
        — that placement is not a style point, it is what makes the cap hold when a model
        spawns five children in one assistant turn (see :meth:`run`).
        """
        if not prompt.strip():
            # Shape was the args model's; *emptiness* is this path's, because the brief is the
            # child's entire context and an empty one is a run that will spend a turn asking
            # what it was for.
            return TaskReport(
                status="refused",
                agent=agent,
                code="empty_prompt",
                text=(
                    "the brief was blank — a subagent sees only what you write here, so "
                    "name the job"
                ),
            )
        entry = self._snapshot.agents.get(agent)
        if entry is None:
            return self._unknown_agent(agent)
        resolved = resolve_agent(entry, snapshot=self._snapshot)
        depth = await self._depth()
        budget = self._snapshot.settings.limits.wall_clock_s
        parent = await self._runs.get(self._principal, self._run_id)
        remaining = (
            budget
            if parent is None
            else _seconds_since(parent.started_at, budget, self._clock.now())
        )
        if depth + 1 > MAX_SPAWN_DEPTH:
            return TaskReport(
                status="refused",
                agent=agent,
                code="depth",
                text=(
                    f"a run at nesting level {depth} may not delegate again; the limit is "
                    f"{MAX_SPAWN_DEPTH} levels below the user's run"
                ),
            )
        deadline_s = min(resolved.timeout_s, max(0.0, remaining))
        if deadline_s <= 0:
            # The parent has already spent its budget: its next turn boundary ends it for
            # exactly that reason, and saying so here beats starting a child that is cancelled
            # at t=0.
            return TaskReport(
                status="refused",
                agent=agent,
                code="budget",
                text=(
                    "this run has spent its wall-clock budget, so it cannot wait for a "
                    "subagent — finish with what you have"
                ),
            )
        if self._live >= MAX_CHILDREN_PER_RUN:
            return TaskReport(
                status="refused",
                agent=agent,
                code="concurrency",
                text=str(self._live),
            )
        # The reservation, and nothing may be awaited between it and the check above: the
        # segment that spawns children runs them concurrently, so a check whose answer was
        # stale by the time the slot was taken would let five through on four seats.
        self._live += 1
        return _Plan(
            resolved=resolved,
            tool_names=self._narrow(resolved),
            deadline_s=deadline_s,
            depth=depth + 1,
        )

    def _unknown_agent(self, agent: str) -> TaskReport:
        """The refusal that names the alternatives.

        The index is already a section of the parent's prompt
        (:func:`app.agent.context._agents_text`), so this is the recovery path for the case
        where the model did not read it: a name it half-remembered, or one an earlier turn's
        generation had and this one does not.
        """
        names = list(self._snapshot.agents.names)
        if not names:
            return TaskReport(
                status="refused",
                agent=agent,
                code="unknown_agent",
                text=(
                    "This configuration generation defines no subagents at all "
                    "(config/agents holds none) — do the work yourself."
                ),
            )
        listed = ", ".join(names[:REFUSAL_NAMES])
        more = (
            f" … and {len(names) - REFUSAL_NAMES} more"
            if len(names) > REFUSAL_NAMES
            else ""
        )
        return TaskReport(
            status="refused",
            agent=agent,
            code="unknown_agent",
            text=f"Defined here: {listed}{more}. Use one of those names exactly.",
        )

    async def _depth(self) -> int:
        """How many runs are above this one (0 = the user's own run).

        Walked from the rows rather than read out of ``run.params_json``: the chain is the
        durable fact (``run.parent_run_id``), while a parameter this module seeded is a claim
        about it that the child's own loop overwrites at its terminal write. The walk is
        bounded by the limit it is enforcing, so a corrupt chain or a cycle reads as "too
        deep" — the safe answer for a budget walk — instead of spinning.
        """
        depth = 0
        current: str | None = self._run_id
        seen: set[str] = set()
        while current is not None and current not in seen:
            seen.add(current)
            run = await self._runs.get(self._principal, current)
            if run is None:
                # A row this caller cannot see is not evidence of a parent: report the level
                # we counted, and let the row-creation transaction refuse anything real.
                return depth
            current = run.parent_run_id
            if current is not None:
                depth += 1
            if depth > MAX_SPAWN_DEPTH:
                return depth
        return depth

    def _narrow(self, resolved: ResolvedAgent) -> tuple[str, ...]:
        """The child's tool names: this run's surface, edited by the definition.

        ``tools`` unset means inherit **minus** ``task`` — a subagent's job is the one this
        call was about, not another round of delegation, which is what makes
        :data:`MAX_SPAWN_DEPTH` a bound nothing normally reaches rather than a knob. An
        explicit ``tools`` list is the definition asking for its own surface, so ``task``
        survives it when named there. ``exclude_tools`` subtracts last: when two reviewed
        files disagree about one tool, the narrower answer is the one that cannot do harm, and
        making the guard win keeps ``exclude_tools`` meaningful on a definition that also
        declares a whitelist.
        """
        available = set(self._registry.names)
        kept = (
            available - {TASK_TOOL_NAME}
            if resolved.tools is None
            else available & set(resolved.tools)
        )
        return tuple(sorted(kept - set(resolved.exclude_tools)))

    # —— the child ——

    async def _start(
        self, plan: _Plan, prompt: str, release: Callable[..., None]
    ) -> RunHandle | TaskReport:
        """Build the child and hand it to the supervisor.

        The steps are :meth:`app.agent.assembly.RunAssembler.submit`'s 6–10 in the same order,
        with the user-message step replaced by the brief: a child owns no user row, because its
        prompt was authored by a *model*, and it stays durable as the parent call's
        ``tool_call.args_json`` — which is where §3's "user 行属于用户的动作" says it belongs.
        Every failure after the row exists retires that row through the assembler's own path: a
        ``pending`` run nobody supervises is exactly the lie
        :mod:`app.agent.runner` was written to clean up.
        """
        resolved = plan.resolved
        snapshot = self._snapshot
        registry = self._child_registry(plan)
        thread = await self._threads.get(self._principal, self._thread_id)
        if thread is None:
            raise NotFoundError("thread not found")
        assembler = self._assembler
        try:
            builder = assembler.child_context(
                snapshot,
                thread,
                model=resolved.model,
                permission_mode=resolved.permission_mode.value,
                persona=resolved.body,
                tools=registry.catalog(),
            )
        except Exception as exc:
            # ``build_context`` refuses a model or mode this generation will not honour, and
            # its text names the configuration (§13-D6: that text is for an operator, not for
            # a model). Reaching here means a definition survived ``config-check`` but not the
            # builder — a hand-built snapshot, or a vocabulary that moved under a reload — so
            # the cause is logged and the model gets one sentence it can act on.
            _logger.warning(
                "a subagent definition could not be assembled into a run",
                exc_info=exc,
                extra={
                    "agent": resolved.name,
                    "parent_run_id": self._run_id,
                    "error_type": type(exc).__name__,
                },
            )
            return TaskReport(
                status="refused",
                agent=resolved.name,
                code="assembly",
                text=(
                    f"the {resolved.name!r} definition cannot be run under this "
                    "configuration generation"
                ),
            )
        # Acquired before the row, exactly as ``submit`` does it: a client pool that is closed
        # (shutdown) must not leave a run row behind for the next boot to explain.
        lease = self._clients.acquire(snapshot)
        try:
            run = await self._runs.create(
                self._principal,
                self._thread_id,
                model=builder.params.model,
                # The resolved value goes in whole: the boot path already refused a definition
                # past ``settings.limits``, and clamping here would record a budget nobody
                # wrote (T10.1's hand-off note, point ④).
                max_turns=resolved.max_turns,
                config_version=snapshot.version,
                agent_name=resolved.name,
                parent_run_id=self._run_id,
                params=self._seed(plan, builder),
            )
            recorder = self._hub.recorder(
                self._principal, thread_id=self._thread_id, run_id=run.id
            )
        except BaseException:
            # An archived thread or a vanished parent refuses the row; nothing was created, so
            # only the lease has to go back.
            lease.release()
            raise
        try:
            # No delegation channel is passed in: ``run_tools`` builds one for whichever run it
            # is wiring, so the child gets its own over its own narrowed registry — nesting is
            # this class recursing through the assembly's single recipe rather than a second
            # path, and the child's own depth is what refuses the next level.
            tools = await assembler.run_tools(
                self._principal,
                self._thread_id,
                run.id,
                snapshot,
                registry,
                builder.params.permission_mode,
                # A child may not park on an approval nobody can show it (T10.2): the HITL
                # channels stay unwired, which turns its ``ask`` decisions into readable
                # terminal refusals. Surfacing them to the same user is T10.3's row.
                subagent=True,
            )
            spec = RunSpec(
                identity=RunTarget(
                    principal=self._principal,
                    thread_id=self._thread_id,
                    run_id=run.id,
                ),
                deps=LoopDeps(
                    runs=self._runs,
                    messages=self._messages,
                    usage=self._usage,
                    context=builder,
                    model=lease.client,
                    events=recorder,
                    tools=tools,
                    clock=self._clock,
                    # No steering queue (T10.2's answer to a question T10.3 may reopen): a
                    # subagent's brief is this call's argument, and a note written to a run
                    # that never reads it is the "queued forever" lie §6.4 exists to avoid —
                    # which is why ``/steer`` and the thread's ``active_run`` are pointed at
                    # root runs instead.
                    steers=None,
                ),
                history=(ModelMessage.user(prompt),),
            )
        except BaseException:
            await assembler.close_out(recorder, lease)
            await assembler.retire_run(
                self._principal,
                run,
                RunOutcome.FAILED,
                INTERNAL_ERROR,
                why="spawn failed",
            )
            raise
        try:
            handle = await self._runner.start(spec)
        except (NotFoundError, ConflictError) as exc:
            _logger.warning(
                "a subagent run could not be started",
                exc_info=exc,
                extra={"run_id": run.id, "error_type": type(exc).__name__},
            )
            await assembler.close_out(recorder, lease)
            await assembler.retire_run(
                self._principal,
                run,
                RunOutcome.FAILED,
                INTERNAL_ERROR,
                why="the supervisor refused the child run",
            )
            return TaskReport(
                status="refused",
                agent=resolved.name,
                run_id=run.id,
                code="unwired",
                text="the subagent run could not be supervised",
            )
        except BaseException:
            await assembler.close_out(recorder, lease)
            await assembler.retire_run(
                self._principal,
                run,
                RunOutcome.FAILED,
                INTERNAL_ERROR,
                why="start raised",
            )
            raise
        # Both the slot and the borrowed pieces are now released by that task's completion:
        # :meth:`RunAssembler.release_with_run` owns the lease/recorder order (recorder flushed
        # before the DB closes, lease after the last request) and this path must not invent a
        # second one, while the slot must NOT be released when this call gives up waiting — a
        # child still winding down is still holding one. ``start`` always attaches a task; the
        # guard is for the type, not for a case.
        if handle.task is not None:
            handle.task.add_done_callback(release)
        assembler.release_with_run(handle, lease, recorder)
        return handle

    async def _await(self, handle: RunHandle, plan: _Plan) -> TaskReport:
        """Wait for the bounded answer, and take the child down if the wait cannot be held.

        :meth:`app.agent.runner.RunHandle.wait` is used rather than :func:`asyncio.timeout`
        around it because it cannot cancel what it awaits: a run must not die because a reader
        gave up (§7's "断开 ≠ 取消", binding an in-process reader). So the deadline that ends a
        child is written *here* — the definition's ``timeout_s``, clamped by the parent's
        remaining budget — and not left to ``tools.yaml``'s per-call timeout, which would have
        to be raised per deployment just to let a subagent think at all.
        """
        resolved = plan.resolved
        try:
            report = await handle.wait(timeout=plan.deadline_s)
        except TimeoutError:
            text = await self._stop(handle)
            return TaskReport(
                status="timeout",
                agent=resolved.name,
                run_id=handle.run_id,
                code="spawn_timeout",
                limit_s=plan.deadline_s,
                text=text,
            )
        except asyncio.CancelledError:
            # The parent is being cancelled (or its dispatcher is timing this call out).
            # Invariant #3 forbids turning that into a result, and leaving the child running
            # would be the other half of the same mistake.
            await self._stop(handle)
            raise
        result = report.result
        status = report.status.value if report.status is not None else None
        text = result.final_text if result is not None else ""
        turns = result.turns if result is not None else 0
        tokens = result.total_tokens if result is not None else 0
        if status == "completed":
            return TaskReport(
                status="completed",
                agent=resolved.name,
                run_id=handle.run_id,
                text=text,
                turns=turns,
                total_tokens=tokens,
            )
        return TaskReport(
            status="cancelled" if status == "cancelled" else "failed",
            agent=resolved.name,
            run_id=handle.run_id,
            text=text,
            # The child's own ``run.error_code`` when it got to write one; otherwise the
            # status of record, which is what a supervisor-stamped row says about itself.
            code=(
                result.error_code
                if result and result.error_code
                else status or "failed"
            ),
            turns=turns,
            total_tokens=tokens,
        )

    async def _stop(self, handle: RunHandle) -> str:
        """Cancel a child whose answer will not be read, and take its partial text with it.

        Returns the last text the child managed to record, for a report that says "timed out"
        rather than "nothing". Worth the small wait: the loop catches
        :class:`asyncio.CancelledError`, writes its terminal state shielded, and returns
        normally with its own ``final_text`` — so the child's last completed turn is available
        through the handle a moment after the cancel, and there is no need to re-scan the
        thread's rows for a fact the supervisor already holds.
        """
        try:
            await self._runner.cancel(self._principal, handle.run_id)
        except Exception as exc:
            _logger.warning(
                "a subagent run could not be cancelled with its parent",
                exc_info=exc,
                extra={"run_id": handle.run_id, "error_type": type(exc).__name__},
            )
            return ""
        try:
            report = await handle.wait(timeout=_CANCEL_SETTLE_S)
        except (TimeoutError, RuntimeError):
            # Still winding down, or it ended with no record at all (cancelled before it
            # started, with the manager's orphan sweep pending). Both are the boot sweep's
            # problem, not a reason to hang the parent's turn any longer.
            return ""
        return report.result.final_text if report.result is not None else ""

    # —— pieces borrowed from the assembly layer ——

    def _child_registry(self, plan: _Plan) -> ToolRegistry:
        """The child's registry: the parent's bound specs, filtered, then re-built.

        Rebuilt rather than copied, so :meth:`app.tools.registry.ToolRegistry.build` stays the
        single author of limits, gating and budget findings for *both* runs. Findings are not
        re-logged here — they belong to the generation, and
        :class:`app.agent.assembly.ToolRegistries` reported them once, which is the whole
        reason that cache exists.
        """
        wanted = set(plan.tool_names)
        specs = [
            binding.spec
            for name, binding in self._registry.bindings.items()
            if name in wanted
        ]
        return ToolRegistry.build(self._snapshot, specs)

    def _seed(self, plan: _Plan, builder: ContextBuilder) -> dict[str, object]:
        """``run.params_json`` as this call creates it.

        The child's loop replaces this with its own audit at the terminal write (§6's params
        column has one writer at a time, and the loop is it), so what is recorded here is the
        *birth* decision of a child that never got to report: a reclaimed row, a run that died
        before turn one, a row read while its task is still live. The definition's hash rides
        along for the reason ``dump`` reports one — "which copy of ``agents/<name>.md`` was
        this" is a question a month later will ask, and ``config_version`` answers it only
        while the file still says the same thing.
        """
        resolved = plan.resolved
        return {
            "spawned_by": self._run_id,
            "depth": plan.depth,
            "agent": resolved.name,
            "agent_origin": resolved.origin,
            "agent_sha256": resolved.content_sha256,
            "tools": list(plan.tool_names),
            "spawn_wait_s": round(plan.deadline_s, 3),
            "agent_timeout_s": resolved.timeout_s,
            "declared_max_turns": resolved.max_turns,
            "permission_mode": builder.params.permission_mode.value,
        }
