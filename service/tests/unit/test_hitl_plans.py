"""The ``plan_approval`` kind, both sides of the wait (docs/plan.md T8.4).

What this file guards, in rough order of what getting it wrong would cost:

* **the row is the authority on what may be chosen** — :meth:`PlanModes.answer` accepts a
  mode only from the offer set the prompt recorded, never from the request. A client that
  could name its own mode turns "approve this plan" into "grant me bypass", which is §8's
  self-approval hole reached by a new route (§13-D6);
* **the effect is applied by the answer, and re-applied on adoption** — the switch lives in
  process memory, so an approval whose waiter died has to rebuild it from the row's own
  bytes, or the model is handed a result claiming a mode nothing enforces;
* **the entering direction needs nobody and the leaving direction needs everybody** —
  :meth:`PlanModes.enter` writes no interrupt row at all (a narrowing is not a decision to
  confirm) but does audit, because an invisible-but-real change to a thread's posture is
  exactly what ``audit_log`` exists to make visible;
* **no wait ends as an approval it did not get** — a denial, an expiry, a cancellation and an
  unreadable prompt all leave the mode alone (degradation is always toward strict);
* **the shapes**: :class:`app.hitl.prompts.PlanPrompt` bounds what a row may hold,
  :class:`app.hitl.prompts.PlanAnswer` what a client may send.

Harness as in ``test_hitl_questions``: real stores over a migrated database, the mechanism's
clock faked so a human span is a number the case picks, and one
:class:`app.hitl.interrupts.InterruptService` shared by all three channels (ADR-014's one
memory — a second instance would park waits the resolve endpoint cannot wake).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from tool_helpers import make_snapshot, tools_config

from app.config.merge import Origin
from app.config.schema import (
    HookConfig,
    MCPConfig,
    PermissionMode,
    PermissionsConfig,
    PluginsConfig,
    Settings,
    ToolConfig,
)
from app.config.snapshot import ConfigSnapshot
from app.core.clock import DEFAULT_FAKE_START, FakeClock, use_clock
from app.core.errors import ConflictError, InvalidRequestError, NotFoundError
from app.core.principal import Principal
from app.db.audit import AuditAction, AuditRepo
from app.db.interrupts import INTERRUPT_TYPES, InterruptRepo
from app.db.migrate import migrate_database
from app.db.runs import RunRepo
from app.db.sqlite import SqliteDatabase, open_connection
from app.db.threads import ThreadRepo
from app.db.tool_calls import ToolCallRepo
from app.hitl.answers import InterruptAnswers
from app.hitl.interrupts import InterruptService
from app.hitl.permission import PermissionApprovals
from app.hitl.plans import (
    PLAN_INTERRUPT,
    PlanModes,
    offered_modes,
)
from app.hitl.prompts import PlanAnswer, PlanPrompt, plan_prompt
from app.hitl.questions import QuestionAsks
from app.permissions.grants import SessionGrantStore
from app.permissions.thread_modes import (
    ThreadModeStore,
    enforceable,
    resolve_thread_mode,
)
from app.tools.base import ToolContext, ToolContractError, ToolLimits
from app.tools.builtin.plan import EnterPlanArgs, ExitPlanArgs
from app.workspace.paths import WorkspacePaths

pytestmark = pytest.mark.anyio

U1 = Principal("u1")
U2 = Principal("u2")
TS = "2026-01-01T00:00:00+00:00"
RUN_ID = "r1"
THREAD_ID = "t1"
GEN = 1

PLAN_DOC = "## Plan\n\n1. split `parse()`\n2. add tests"
ARGS = ExitPlanArgs(plan=PLAN_DOC)
ENTER_ARGS = EnterPlanArgs(reason="the rewrite needs a reviewed sequence")


def snap(
    *,
    allowed: list[str] | None = None,
    version: int = GEN,
    disallow_bypass: bool = True,
) -> ConfigSnapshot:
    """A snapshot whose interesting field is ``permissions.allowed_modes`` — the offer set is
    a function of nothing else, so a case that cannot vary it cannot test it."""
    settings: dict[str, Any] = {
        "provider": {
            "base_url": "https://llm.example.com/v1",
            "api_key": "sk-test-not-a-real-key",
            "model_name": "m",
        }
    }
    if allowed is not None:
        settings["permissions"] = {"allowed_modes": allowed}
    perms = PermissionsConfig.model_validate(
        {"policy": {"disallow_bypass": disallow_bypass}}
    )
    return ConfigSnapshot(
        version=version,
        loaded_at=DEFAULT_FAKE_START,
        sources=(),
        settings=Settings.model_validate(settings),
        tools=ToolConfig(),
        permissions=perms,
        hooks=HookConfig(),
        mcp=MCPConfig(),
        plugins=PluginsConfig(),
        rule_origins=tuple(
            Origin("config/permissions.yaml", index)
            for index in range(len(perms.rules))
        ),
    )


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[SqliteDatabase]:
    database_path = tmp_path / "vanilla.db"
    migrate_database(database_path)
    conn = open_connection(database_path)
    try:
        conn.execute("BEGIN")
        for uid in ("u1", "u2"):
            conn.execute(
                "INSERT INTO users(id, email, pw_hash, pw_alg,"
                " max_concurrent_runs, daily_token_budget, created_at)"
                " VALUES (?,?,'h','s',1,1000,?)",
                (uid, f"{uid}@example.test", TS),
            )
        # ``plan``: the mode this kind exists to leave. The ``enter`` cases move it with
        # :meth:`Harness.set_thread_mode` rather than seeding a second row, so a case states
        # which state it is asserting from.
        conn.execute(
            "INSERT INTO thread(id, user_id, model, permission_mode, created_at,"
            " updated_at) VALUES ('t1','u1','m','plan',?,?)",
            (TS, TS),
        )
        conn.execute(
            "INSERT INTO run(id, thread_id, user_id, status, model, max_turns,"
            " started_at, config_version) VALUES ('r1','t1','u1','running','m',"
            " 5,?,1)",
            (TS,),
        )
        conn.commit()
    finally:
        conn.close()
    database = SqliteDatabase.open(database_path)
    try:
        yield database
    finally:
        await database.close()


class Harness:
    def __init__(self, db: SqliteDatabase, clock: FakeClock) -> None:
        self.db = db
        self.clock = clock
        self.interrupts = InterruptRepo(db)
        self.runs = RunRepo(db)
        self.threads = ThreadRepo(db)
        self.tool_calls = ToolCallRepo(db)
        self.audits = AuditRepo(db)
        self.grants = SessionGrantStore()
        self.modes = ThreadModeStore()
        self.hitl = InterruptService(self.interrupts, self.runs)
        self.approvals = PermissionApprovals(
            hitl=self.hitl,
            interrupts=self.interrupts,
            runs=self.runs,
            grants=self.grants,
            audits=self.audits,
            current_version=lambda: GEN,
        )
        self.questions = QuestionAsks(
            hitl=self.hitl, interrupts=self.interrupts, runs=self.runs
        )
        self.plans = PlanModes(
            hitl=self.hitl,
            interrupts=self.interrupts,
            runs=self.runs,
            threads=self.threads,
            thread_modes=self.modes,
            audits=self.audits,
            current_version=lambda: GEN,
            # Shorter than the mechanism's 1800 s default, and only so a case can *reach*
            # the expiry: the wait's deadline is the row's ``timeout_at``, which this value
            # writes. A test that advanced the fake clock past 1800 s would be asserting the
            # same thing, just noisier.
            timeout_s=60.0,
        )
        self.answers = InterruptAnswers(
            interrupts=self.interrupts,
            permission=self.approvals,
            questions=self.questions,
            plans=self.plans,
        )

    def ctx(
        self,
        *,
        snapshot: ConfigSnapshot | None = None,
        thread_id: str = THREAD_ID,
    ) -> ToolContext:
        return ToolContext(
            principal=U1,
            thread_id=thread_id,
            run_id=RUN_ID,
            call_id="c1",
            workspace=WorkspacePaths(user_id="u1", root=self.db.path.parent),
            limits=ToolLimits(timeout_s=5.0, max_result_bytes=4096),
            snapshot=snapshot or make_snapshot(tools=tools_config({})),
            clock=self.clock,
            plans=self.plans,
        )

    def set_thread_mode(self, mode: str) -> None:
        conn = open_connection(self.db.path)
        try:
            conn.execute(
                "UPDATE thread SET permission_mode = ? WHERE id = 't1'", (mode,)
            )
            conn.commit()
        finally:
            conn.close()

    async def call_row(self, *, call_id: str = "c1") -> int:
        return await self.tool_calls.start(
            U1,
            RUN_ID,
            call_id=call_id,
            tool_name="exit_plan_mode",
            namespace="builtin",
            kind="meta",
        )

    def enter(self) -> Any:
        return asyncio.create_task(self.plans.enter(ctx=self.ctx(), args=ENTER_ARGS))

    def request(self, tool_call_id: int | None = 7) -> Any:
        return asyncio.create_task(
            self.plans.request(ctx=self.ctx(), tool_call_id=tool_call_id, args=ARGS)
        )

    def enforced(self, *, mode_fallback: PermissionMode = PermissionMode.PLAN) -> str:
        """What a run on generation :data:`GEN` would be enforced under right now — the same
        read the gate and the prompt make, so an assertion here is an assertion about them."""
        return resolve_thread_mode(
            self.modes,
            snapshot=snap(),
            user_id="u1",
            thread_id=THREAD_ID,
            fallback=mode_fallback,
        ).value

    async def pending(self) -> list[Any]:
        return await self.interrupts.list(U1, status="pending")

    async def pending_until(self, wanted: int = 1) -> list[Any]:
        deadline = asyncio.get_running_loop().time() + 5.0
        while True:
            rows = await self.pending()
            if len(rows) >= wanted:
                return rows
            if asyncio.get_running_loop().time() > deadline:
                raise AssertionError(f"only {len(rows)} pending, wanted {wanted}")
            await asyncio.sleep(0.01)

    async def audit_actions(self) -> list[str]:
        return [str(entry.action) for entry in await self.audits.list(U1)]

    async def raise_row(
        self,
        *,
        tool_call_id: int | None = None,
        prompt: dict[str, Any] | None = None,
        timeout_s: float = 60.0,
    ) -> Any:
        return await self.interrupts.create(
            U1,
            RUN_ID,
            type=PLAN_INTERRUPT,
            prompt=(
                prompt
                if prompt is not None
                else plan_prompt(
                    tool="exit_plan_mode",
                    from_mode="plan",
                    modes=["default", "acceptEdits"],
                    plan=PLAN_DOC,
                    reason="x",
                ).model_dump()
            ),
            tool_call_id=tool_call_id,
            timeout_s=timeout_s,
        )


@pytest.fixture
async def h(db: SqliteDatabase) -> AsyncIterator[Harness]:
    clock = FakeClock()
    with use_clock(clock):
        yield Harness(db, clock)


# ---------------------------------------------------------------------------
# A. the offer set
# ---------------------------------------------------------------------------


def test_the_offer_set_is_safe_ordered_and_never_bypass() -> None:
    """Three claims in one table: only ``default``/``acceptEdits`` are ever on offer, the
    safest comes first (an answer that names no mode must not get the loosest), and the
    operator's own vocabulary is respected rather than overridden."""
    assert offered_modes(snap()) == (
        PermissionMode.DEFAULT,
        PermissionMode.ACCEPT_EDITS,
    )
    assert offered_modes(snap(allowed=["plan"])) == ()
    assert offered_modes(snap(allowed=["default", "plan"])) == (PermissionMode.DEFAULT,)
    # bypass allowed by the operator at *creation* still is not an offer: §13-D6.
    assert offered_modes(
        snap(
            allowed=["default", "plan", "acceptEdits", "bypass"], disallow_bypass=False
        )
    ) == (PermissionMode.DEFAULT, PermissionMode.ACCEPT_EDITS)


def test_the_prompt_offers_at_least_one_mode_and_bounds_the_plan() -> None:
    prompt = plan_prompt(
        tool="exit_plan_mode",
        from_mode="plan",
        modes=["default", "acceptEdits"],
        plan=PLAN_DOC,
        reason="why",
    )
    assert prompt.modes == ["default", "acceptEdits"]
    with pytest.raises(ValidationError):
        # An empty offer set cannot be written to a row: an approval with nothing to approve
        # into is the card :func:`app.hitl.prompts.permission_prompt` also refuses to build.
        plan_prompt(
            tool="exit_plan_mode",
            from_mode="plan",
            modes=[],
            plan=PLAN_DOC,
            reason="why",
        )


# ---------------------------------------------------------------------------
# B. enter_plan_mode: a narrowing that asks nobody
# ---------------------------------------------------------------------------


async def test_entering_plan_switches_and_audits_without_a_row(h: Harness) -> None:
    """No interrupt row, because there is no decision to confirm — and one audit row, because
    the effect would otherwise be entirely invisible outside this process."""
    h.set_thread_mode("default")
    decision = await h.plans.enter(ctx=h.ctx(), args=ENTER_ARGS)
    assert (decision.status, decision.mode) == ("switched", "plan")
    assert decision.waited_ms == 0
    assert await h.pending() == []
    assert h.enforced(mode_fallback=PermissionMode.DEFAULT) == "plan"
    assert await h.audit_actions() == [AuditAction.THREAD_MODE.value]


async def test_entering_plan_twice_changes_nothing(h: Harness) -> None:
    """The second call is a state question answered, not a failure: a ``failed`` row would
    tell a trace the tool broke, and the store already says ``plan``."""
    await h.plans.enter(ctx=h.ctx(), args=ENTER_ARGS)
    before = await h.audit_actions()
    decision = await h.plans.enter(ctx=h.ctx(), args=ENTER_ARGS)
    assert (decision.status, decision.code) == ("noeffect", "already_planning")
    assert await h.audit_actions() == before


async def test_entering_a_mode_the_snapshot_refuses_is_refused(h: Harness) -> None:
    h.set_thread_mode("default")
    ctx = h.ctx(snapshot=snap(allowed=["default", "acceptEdits"]))
    decision = await h.plans.enter(ctx=ctx, args=ENTER_ARGS)
    assert (decision.status, decision.code) == ("noeffect", "plan_not_offered")
    assert h.enforced(mode_fallback=PermissionMode.DEFAULT) == "default"
    assert await h.audit_actions() == []


async def test_an_unreadable_thread_is_not_a_guess(h: Harness) -> None:
    """No row, or a row outside the enum, means this module cannot say what mode is in force —
    and the wrong answer would be any of: switching anyway, reading the config default, or
    claiming success. Silence plus a code is the only honest one."""
    conn = open_connection(h.db.path)
    try:
        conn.execute("UPDATE thread SET permission_mode = 'vibes' WHERE id = 't1'")
        conn.commit()
    finally:
        conn.close()
    decision = await h.plans.enter(ctx=h.ctx(), args=ENTER_ARGS)
    assert (decision.status, decision.code) == ("noeffect", "mode_unknown")
    assert await h.audit_actions() == []


async def test_enter_works_without_an_audit_repo(h: Harness) -> None:
    """A deployment fact must not change a decision: the switch happens, only its trace is
    missing (and :meth:`PlanModes._audit_switch` says so in the log instead of raising)."""
    h.set_thread_mode("default")
    h.plans._audits = None  # the wiring case, stated as a mutation
    decision = await h.plans.enter(ctx=h.ctx(), args=ENTER_ARGS)
    assert decision.status == "switched"
    assert h.enforced(mode_fallback=PermissionMode.DEFAULT) == "plan"


# ---------------------------------------------------------------------------
# C. exit_plan_mode: the wait, and the three ways in
# ---------------------------------------------------------------------------


async def test_a_plan_approval_row_carries_the_plan_and_the_choice(h: Harness) -> None:
    rid = await h.call_row()
    task = h.request(tool_call_id=rid)
    (row,) = await h.pending_until()
    assert row.type in INTERRUPT_TYPES
    # The link, not a placeholder: a NULL here means a restarted run has nothing to read its
    # answer back from, and it would raise a second approval for one decision.
    assert row.tool_call_id == rid, "adoption keys on the call row"
    prompt = PlanPrompt.model_validate(row.prompt)
    assert (prompt.tool, prompt.from_mode) == ("exit_plan_mode", "plan")
    assert prompt.modes == ["default", "acceptEdits"]
    assert prompt.plan == PLAN_DOC
    assert "bypass" not in row.prompt["modes"]
    # The run is parked, and the mechanism owns that transition (not this module).
    run = await h.runs.get(U1, RUN_ID)
    assert run is not None and run.status == "awaiting_input"

    resolution = await h.plans.answer(
        U1, row.id, response={"decision": "allow", "mode": "acceptEdits"}
    )
    decision = await task
    assert (decision.status, decision.mode) == ("switched", "acceptEdits")
    assert resolution.scope is None and resolution.grant_pattern is None
    assert h.enforced() == "acceptEdits"
    assert resolution.woke_waiter is True and resolution.needs_resume is False


async def test_an_answer_naming_no_mode_gets_the_safest_offered_one(h: Harness) -> None:
    task = h.request(tool_call_id=await h.call_row())
    (row,) = await h.pending_until()
    await h.plans.answer(U1, row.id, response={"decision": "allow"})
    decision = await task
    assert (decision.status, decision.mode) == ("switched", "default")
    assert h.enforced() == "default"


async def test_declining_leaves_the_mode_alone_and_still_answers(h: Harness) -> None:
    """The plan §9's acceptance column names as *"拒绝→留在 plan"*, in both halves: the mode
    does not move, and the model still receives an answer (a ``switched`` claim or a silent
    no-result would each be worse than the refusal)."""
    task = h.request(tool_call_id=await h.call_row())
    (row,) = await h.pending_until()
    await h.plans.answer(U1, row.id, response={"decision": "deny"})
    decision = await task
    assert decision.status == "declined"
    assert h.enforced() == "plan"
    stored = await h.interrupts.get(U1, row.id)
    assert stored is not None and stored.response == {"decision": "deny"}
    actions = await h.audit_actions()
    assert actions == [AuditAction.DENY.value]


async def test_an_expired_wait_is_not_an_approval(h: Harness) -> None:
    """``expired`` reports the window it held (so the run's wall clock is refunded for it) and
    changes nothing — an unanswered question is not a yes with extra steps."""
    task = h.request(tool_call_id=await h.call_row())
    (row,) = await h.pending_until()
    h.clock.advance(120.0)
    await h.interrupts.settle(U1, row.id, status="expired")
    decision = await task
    assert decision.status == "expired"
    assert decision.waited_ms > 0
    assert h.enforced() == "plan"
    assert await h.audit_actions() == []


async def test_a_cancelled_run_propagates_and_writes_nothing(h: Harness) -> None:
    """Invariant #3 on the third channel: cancelling the parked task settles the row
    ``cancelled`` (shielded, so a second cancel cannot strand it) and propagates — the
    approval is never readable as a result, and the mode never moves.

    Cancellation is driven through the task rather than by settling the row by hand, because
    the waiter's future is only woken by :meth:`InterruptService.resolve`; a direct repo write
    would leave the task parked until its own deadline, which is the state under test, not a
    way out of it."""
    task = h.request(tool_call_id=await h.call_row())
    (row,) = await h.pending_until()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    settled = await h.interrupts.get(U1, row.id)
    assert settled is not None and settled.status == "cancelled"
    assert h.enforced() == "plan"
    assert await h.audit_actions() == []


async def test_a_still_pending_row_is_re_armed_not_re_asked(h: Harness) -> None:
    """The re-entry a restart leaves behind.

    A pending row with no waiter *in this process* is exactly what a resumed run finds. The
    channel must block on that row (:meth:`app.hitl.interrupts.InterruptService.await_open`)
    rather than raise a second one — two rows would be two badges for one decision, and
    ``settle``'s CAS would have nothing to arbitrate between. The countdown comes from the
    row's own ``timeout_at``, so a restart cannot lengthen a wait already halfway through.

    One waiter per interrupt is the mechanism's rule (``_waiters`` keys on the interrupt id),
    so this case re-arms a row that has none rather than parking two tasks on it: the second
    would overwrite the first's future and the first would hang forever. That is a property of
    T8.1's design, not of this kind, and it is why the case asserts on ``has_waiter``."""
    rid = await h.call_row()
    created = await h.raise_row(tool_call_id=rid)
    assert not h.hitl.has_waiter(created.id), "the premise: a row nobody here waits on"

    task = h.request(tool_call_id=rid)
    for _ in range(500):
        if h.hitl.has_waiter(created.id):
            break
        await asyncio.sleep(0.01)
    assert h.hitl.has_waiter(created.id), (
        "re-arming registered no waiter on the open row"
    )

    await h.plans.answer(
        U1, created.id, response={"decision": "allow", "mode": "acceptEdits"}
    )
    decision = await task
    assert (decision.status, decision.mode) == ("switched", "acceptEdits")
    rows = await h.interrupts.list(U1)
    assert len(rows) == 1, "re-arming a wait must not open a second one"


async def test_a_missing_call_row_still_asks(h: Harness) -> None:
    """``tool_call_id=None`` means no adoption key, not no approval: the row is still raised
    (the wait is about the thread), and the answer side is unchanged by the missing link."""
    task = h.request(tool_call_id=None)
    (row,) = await h.pending_until()
    assert row.tool_call_id is None
    await h.plans.answer(U1, row.id, response={"decision": "allow"})
    assert (await task).status == "switched"


# ---------------------------------------------------------------------------
# C2. adoption: the answer arrived while nobody was listening
# ---------------------------------------------------------------------------


async def test_an_answer_from_a_dead_process_is_re_applied_on_adoption(
    h: Harness,
) -> None:
    """The state this whole path exists for: the row says approved, the store says nothing,
    and the resuming run has to rebuild the effect from the row pair — then audit that it did,
    because the process that made the decision never got to write that line."""
    rid = await h.call_row()
    row = await h.raise_row(tool_call_id=rid)
    await h.hitl.resolve(
        U1, row.id, response={"decision": "allow", "mode": "acceptEdits"}
    )
    assert h.modes.get_mode(user_id="u1", thread_id=THREAD_ID, generation=GEN) is None
    assert await h.audit_actions() == []

    decision = await h.plans.request(ctx=h.ctx(), tool_call_id=rid, args=ARGS)
    assert (decision.status, decision.mode) == ("switched", "acceptEdits")
    assert h.enforced() == "acceptEdits"
    assert await h.audit_actions() == [AuditAction.THREAD_MODE.value]

    # Adopting the same row a second time is not a second event: the mode is already in force
    # (so the call answers "you are not planning"), and dropping the override to re-enter the
    # adoption path proves the audit line is keyed by (interrupt, generation) and not
    # re-appended per resume. Without that key, every restart of a thread that had ever
    # approved a plan would grow the audit trail by one row.
    assert (await h.plans.request(ctx=h.ctx(), tool_call_id=rid, args=ARGS)).code == (
        "not_planning"
    )
    h.modes.clear()
    again = await h.plans.request(ctx=h.ctx(), tool_call_id=rid, args=ARGS)
    assert (again.status, again.mode) == ("switched", "acceptEdits")
    assert h.enforced() == "acceptEdits"
    assert await h.audit_actions() == [AuditAction.THREAD_MODE.value]


async def test_an_adopted_mode_this_snapshot_won_enforce_changes_nothing(
    h: Harness,
) -> None:
    """A row approved under an older config can be read by a newer one. Re-validating on the
    way in is what keeps "the user approved ``bypass``" impossible rather than
    "unlikely-but-recorded"."""
    rid = await h.call_row()
    row = await h.raise_row(tool_call_id=rid)
    await h.hitl.resolve(U1, row.id, response={"decision": "allow", "mode": "bypass"})
    decision = await h.plans.request(ctx=h.ctx(), tool_call_id=rid, args=ARGS)
    assert (decision.status, decision.code) == ("noeffect", "mode_unenforceable")
    assert h.modes.get_mode(user_id="u1", thread_id=THREAD_ID, generation=GEN) is None
    assert h.enforced() == "plan"


async def test_an_adopted_approval_that_names_no_mode_says_so(h: Harness) -> None:
    """A row whose response carries ``allow`` but no mode is a record of a degraded answer
    (unreadable prompt at the time). Reporting ``switched`` would invent the effect."""
    rid = await h.call_row()
    row = await h.raise_row(tool_call_id=rid)
    await h.hitl.resolve(U1, row.id, response={"decision": "allow"})
    decision = await h.plans.request(ctx=h.ctx(), tool_call_id=rid, args=ARGS)
    assert (decision.status, decision.code) == ("noeffect", "mode_unrecorded")


async def test_a_corrupt_adopted_response_is_a_contract_error(h: Harness) -> None:
    """Bytes that parse as neither an approval nor a denial are a broken record, not a missing
    one — and the channel raises the type the dispatcher stamps on the row and re-raises,
    rather than deciding the user said no."""
    rid = await h.call_row()
    row = await h.raise_row(tool_call_id=rid)
    await h.hitl.resolve(U1, row.id, response={"decision": "maybe"})
    with pytest.raises(ToolContractError, match="unreadable plan response"):
        await h.plans.request(ctx=h.ctx(), tool_call_id=rid, args=ARGS)


async def test_a_settled_row_never_becomes_a_second_pending_row(h: Harness) -> None:
    """The failure the ordering of :meth:`PlanModes.request` prevents: ``latest_for_tool_call``
    first. Had the channel asked the mechanism for a wait on its own judgement, a row already
    answered would have been joined to a fresh pending one — and the run would park again on a
    decision that is already history."""
    rid = await h.call_row()
    row = await h.raise_row(tool_call_id=rid)
    await h.hitl.resolve(U1, row.id, response={"decision": "deny"})
    await h.plans.request(ctx=h.ctx(), tool_call_id=rid, args=ARGS)
    rows = await h.interrupts.list(U1)
    assert [r.status for r in rows] == ["resolved"]


# ---------------------------------------------------------------------------
# C3. the states in which no wait is raised
# ---------------------------------------------------------------------------


async def test_exiting_a_thread_that_is_not_planning_asks_nobody(h: Harness) -> None:
    h.set_thread_mode("default")
    decision = await h.plans.request(ctx=h.ctx(), tool_call_id=None, args=ARGS)
    assert (decision.status, decision.code) == ("noeffect", "not_planning")
    assert await h.pending() == []


async def test_exiting_with_nothing_to_offer_asks_nobody(h: Harness) -> None:
    """``allowed_modes: [plan]`` means an approval could not change anything, so the card
    would be a question with no legal answer. The row is never written."""
    ctx = h.ctx(snapshot=snap(allowed=["plan"]))
    decision = await h.plans.request(ctx=ctx, tool_call_id=7, args=ARGS)
    assert (decision.status, decision.code) == ("noeffect", "no_mode_to_offer")
    assert await h.pending() == []


async def test_the_channel_reads_the_override_before_the_row(h: Harness) -> None:
    """A thread whose row says ``default`` but which ``enter_plan_mode`` switched to ``plan``
    IS in plan mode: the exit must be offered there, or the switch is a trap the user cannot
    open from inside. Precedence is the same one the gate and the prompt use, which is the
    point of one store and one clamp.

    Launched as a task because ``request`` parks until answered — asserting on the pending row
    is the assertion here, and awaiting the call would hang the case."""
    h.set_thread_mode("default")
    await h.plans.enter(ctx=h.ctx(), args=ENTER_ARGS)
    task = h.request(tool_call_id=await h.call_row())
    (row,) = await h.pending_until()
    assert PlanPrompt.model_validate(row.prompt).from_mode == "plan"
    await h.plans.answer(U1, row.id, response={"decision": "allow", "mode": "default"})
    assert (await task).status == "switched"


# ---------------------------------------------------------------------------
# D. the answer side: what a client may and may not say
# ---------------------------------------------------------------------------


async def test_a_mode_that_was_never_offered_is_refused_by_name(h: Harness) -> None:
    """The widening attempt, answered before the row moves: the request names ``bypass``, the
    row offered ``default``/``acceptEdits``."""
    task = h.request(tool_call_id=await h.call_row())
    (row,) = await h.pending_until()
    with pytest.raises(InvalidRequestError) as excinfo:
        await h.plans.answer(
            U1, row.id, response={"decision": "allow", "mode": "bypass"}
        )
    assert excinfo.value.details["field"] == "response.mode"  # type: ignore[attr-defined]
    assert set(excinfo.value.details["offered"]) == {"default", "acceptEdits"}  # type: ignore[attr-defined]
    assert h.enforced() == "plan"
    assert (await h.pending())[0].status == "pending"

    await h.plans.answer(U1, row.id, response={"decision": "allow", "mode": "default"})
    assert (await task).status == "switched"


async def test_a_scope_on_a_plan_approval_is_refused(h: Harness) -> None:
    """``once``/``session`` describe how long an approval remembers a *pattern*. A mode switch
    has one lifetime and no pattern, so the field is refused by name rather than ignored —
    same posture as a question's (§13-D6's three tiers have nothing to say here)."""
    row = await h.raise_row(tool_call_id=None)
    with pytest.raises(InvalidRequestError) as excinfo:
        await h.plans.answer(
            U1, row.id, response={"decision": "allow"}, scope="session"
        )
    assert excinfo.value.details["field"] == "scope"  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "response",
    [
        {},
        {"decision": "yes"},
        {"approved": True},
        {"decision": "allow", "mode": "default", "extra": 1},
        {"decision": "allow", "pattern": "bash"},
    ],
)
async def test_a_malformed_answer_is_refused_before_the_row(
    h: Harness, response: dict
) -> None:
    """``extra="forbid"`` is the point of two of these: a body carrying ``pattern`` is the
    grant grammar reaching a kind that mints no grant, and accepting-and-ignoring it would
    teach a client that the field does something."""
    row = await h.raise_row(tool_call_id=None)
    with pytest.raises(InvalidRequestError) as excinfo:
        await h.plans.answer(U1, row.id, response=response)
    assert excinfo.value.details["field"] in ("response", "response.mode")  # type: ignore[attr-defined]
    stored = await h.interrupts.get(U1, row.id)
    assert stored is not None and stored.status == "pending"


async def test_another_kind_is_not_answered_here(h: Harness) -> None:
    """Defense in depth beside :class:`app.hitl.answers.InterruptAnswers`' routing: answering
    a plan row through the approval handler — or a permission row through this one — is
    refused with the module that owns it, because each kind's authority comes from its own
    row."""
    permission_row = await h.interrupts.create(
        U1,
        RUN_ID,
        type="permission",
        prompt={"tool": "bash"},
        timeout_s=60.0,
    )
    with pytest.raises(InvalidRequestError) as excinfo:
        await h.plans.answer(U1, permission_row.id, response={"decision": "allow"})
    assert excinfo.value.details["lands_with"].endswith("PermissionApprovals")  # type: ignore[attr-defined]

    plan_row = await h.raise_row(tool_call_id=None)
    with pytest.raises(InvalidRequestError):
        await h.approvals.answer(U1, plan_row.id, response={"decision": "allow"})


async def test_a_foreign_answerer_is_absent_and_a_late_one_conflicts(
    h: Harness,
) -> None:
    """§8.2 (ownership is the run JOIN, so another user's approval does not exist) and the
    absorbing rule (an ended wait has a record, not a second answer)."""
    row = await h.raise_row(tool_call_id=None)
    with pytest.raises(NotFoundError):
        await h.plans.answer(U2, row.id, response={"decision": "allow"})
    # An ended wait is absorbing: the second answer is a *replay* of the first (same bytes,
    # nothing minted twice), which :func:`test_a_replay_changes_nothing_and_reports_the_first_answer`
    # asserts. The conflict is reserved for a wait that ended WITHOUT an answer — that is the
    # state a late click has nothing to land on.
    await h.plans.answer(U1, row.id, response={"decision": "allow", "mode": "default"})
    expired = await h.raise_row(tool_call_id=None)
    await h.interrupts.settle(U1, expired.id, status="expired")
    with pytest.raises(ConflictError):
        await h.plans.answer(U1, expired.id, response={"decision": "deny"})


async def test_a_replay_changes_nothing_and_reports_the_first_answer(
    h: Harness,
) -> None:
    """Idempotency is row-level: the second request reads back the answer of record and mints
    no second effect, so a double-click cannot re-approve a thread into a mode."""
    task = h.request(tool_call_id=await h.call_row())
    (row,) = await h.pending_until()
    first = await h.plans.answer(
        U1, row.id, response={"decision": "allow", "mode": "acceptEdits"}
    )
    before = await h.audit_actions()
    second = await h.plans.answer(
        U1, row.id, response={"decision": "allow", "mode": "default"}
    )
    await task
    assert second.interrupt.response == first.interrupt.response
    # The replayed answer is the FIRST one (row-level idempotency), not the mode this second
    # request tried to send — a resolve that could overwrite is a second approval.
    assert second.interrupt.response is not None
    assert second.interrupt.response["mode"] == "acceptEdits"
    assert await h.audit_actions() == before
    assert h.enforced() == "acceptEdits"


async def test_an_unreadable_prompt_lands_the_answer_without_switching(
    h: Harness,
) -> None:
    """A row this build cannot interpret is a bookkeeping problem, not a reason to strand a
    run for the whole timeout: the yes is recorded, and the mode — which the row cannot
    name — is not invented."""
    row = await h.raise_row(prompt={"plan": "rewrite the parser"})
    resolution = await h.plans.answer(U1, row.id, response={"decision": "allow"})
    assert resolution.interrupt.status == "resolved"
    assert "mode" not in (resolution.interrupt.response or {})
    assert h.enforced() == "plan"


async def test_a_thread_with_no_run_row_cannot_be_switched(h: Harness) -> None:
    """Ownership of an interrupt *is* its run row (§8.2), so a run that vanished takes the
    answer with it: the request reads as absent, and the store — whose key would have to be
    invented from the request — is untouched. That is ``_remember``'s rule, one notch stronger
    here because a mode outlives the call that asked for it."""
    task = h.request(tool_call_id=await h.call_row())
    (row,) = await h.pending_until()
    conn = open_connection(h.db.path)
    try:
        conn.execute("DELETE FROM run WHERE id = 'r1'")
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(NotFoundError):
        await h.plans.answer(U1, row.id, response={"decision": "allow"})
    assert h.modes.get_mode(user_id="u1", thread_id=THREAD_ID, generation=GEN) is None
    assert h.enforced() == "plan"
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def test_the_resume_report_matches_the_waiter(h: Harness) -> None:
    """``delivered`` is a report, not a promise: with no task parked in this process the
    answer is durable and the run continues only if someone rebuilds it — and a *refusal*
    needs that resume just as much, because the parked call still has to answer the model."""
    row = await h.raise_row(tool_call_id=None)
    # The report is about a *parked* run: nothing resumes a run that is already running.
    await h.runs.set_status(U1, RUN_ID, "awaiting_input")
    resolution = await h.plans.answer(
        U1, row.id, response={"decision": "deny"}, scope=None
    )
    assert resolution.woke_waiter is False
    assert resolution.needs_resume is True
    assert resolution.thread_id == THREAD_ID


# ---------------------------------------------------------------------------
# F. the degradation paths, each one a refusal to guess
# ---------------------------------------------------------------------------


async def test_a_thread_with_no_row_answers_mode_unknown(h: Harness) -> None:
    """No row means no *recorded* mode, and the override is absent (the key cannot exist).
    The wrong answers are all tempting and all wrong: read the snapshot default (a different
    thread's posture), report success anyway, or raise and strand the call row. This reports a
    state the model can read and writes nothing."""
    decision = await h.plans.enter(ctx=h.ctx(thread_id="ghost-thread"), args=ENTER_ARGS)
    assert (decision.status, decision.code) == ("noeffect", "mode_unknown")
    assert await h.audit_actions() == []
    # …and the exit side answers the same way rather than raising an approval for a thread
    # it cannot locate.
    again = await h.plans.request(
        ctx=h.ctx(thread_id="ghost-thread"), tool_call_id=None, args=ARGS
    )
    assert (again.status, again.code) == ("noeffect", "mode_unknown")
    assert await h.pending() == []


async def test_an_offer_the_vocabulary_does_not_know_lands_without_switching(
    h: Harness,
) -> None:
    """A row whose offer set names a string outside :class:`PermissionMode` (hand-written, or
    from a build whose enum moved): the *decision* is recorded — a person did say yes — and no
    mode is written, because honoring an unparseable value would put a mode into the store that
    no reader can compare against."""
    row = await h.raise_row(
        prompt={
            "tool": "exit_plan_mode",
            "from_mode": "plan",
            "modes": ["loose"],
            "plan": PLAN_DOC,
            "reason": "x",
        }
    )
    resolution = await h.plans.answer(
        U1, row.id, response={"decision": "allow", "mode": "loose"}
    )
    assert resolution.interrupt.response == {"decision": "allow"}
    assert h.modes.get_mode(user_id="u1", thread_id=THREAD_ID, generation=GEN) is None
    assert h.enforced() == "plan"


async def test_an_adopted_response_naming_an_unknown_mode_reports_no_mode(
    h: Harness,
) -> None:
    """The same shape on the adoption side: the store is never written from bytes this build
    cannot interpret, and the tool result says the approval named no mode rather than claiming
    a switch."""
    rid = await h.call_row()
    row = await h.raise_row(tool_call_id=rid)
    await h.hitl.resolve(U1, row.id, response={"decision": "allow", "mode": "nonsense"})
    decision = await h.plans.request(ctx=h.ctx(), tool_call_id=rid, args=ARGS)
    assert (decision.status, decision.code) == ("noeffect", "mode_unrecorded")
    assert h.modes.get_mode(user_id="u1", thread_id=THREAD_ID, generation=GEN) is None


async def test_an_adopted_cancelled_row_propagates_and_writes_nothing(
    h: Harness,
) -> None:
    """``cancelled`` is an intent, never a result (invariant #3) — including when the row was
    already cancelled by the process that died. A resumed run must not read a withdrawn
    approval as a denial, an expiry, or a switch."""
    rid = await h.call_row()
    row = await h.raise_row(tool_call_id=rid)
    await h.interrupts.settle(U1, row.id, status="cancelled")
    with pytest.raises(asyncio.CancelledError):
        await h.plans.request(ctx=h.ctx(), tool_call_id=rid, args=ARGS)
    assert h.modes.get_mode(user_id="u1", thread_id=THREAD_ID, generation=GEN) is None
    assert h.enforced() == "plan"


async def test_a_broken_audit_repo_cannot_undo_either_write(h: Harness) -> None:
    """Two paths, one rule: the mode change is the fact and the audit row is the trace, so a
    repository that refuses to write must not turn a completed switch into a failure — the
    user's answer, or the model's unasked narrowing, already happened."""

    class BrokenAudit:
        async def record(self, *args: Any, **kwargs: Any) -> None:
            raise RuntimeError("audit is down")

    broken: Any = (
        BrokenAudit()
    )  # a duck-typed double: the field is typed AuditRepo | None
    h.plans._audits = broken  # the wiring case, stated as a mutation
    h.set_thread_mode("default")
    decision = await h.plans.enter(ctx=h.ctx(), args=ENTER_ARGS)
    assert decision.status == "switched"
    assert h.enforced(mode_fallback=PermissionMode.DEFAULT) == "plan"

    task = h.request(tool_call_id=await h.call_row())
    (row,) = await h.pending_until()
    resolution = await h.plans.answer(
        U1, row.id, response={"decision": "allow", "mode": "acceptEdits"}
    )
    assert resolution.interrupt.status == "resolved"
    assert (await task).status == "switched"


async def test_a_prompt_without_a_from_mode_still_describes_the_wait(
    h: Harness,
) -> None:
    """The row's ``from_mode`` is rendered on the card and in the result text. When a row
    predates or omits it, the fallback is the only mode an ``exit_plan_mode`` approval can
    have been raised under — a restatement of the type, not a guess about the data."""
    rid = await h.call_row()
    row = await h.raise_row(
        tool_call_id=rid,
        prompt={
            "tool": "exit_plan_mode",
            "from_mode": "plan",
            "modes": ["default"],
            "plan": PLAN_DOC,
            "reason": "x",
        },
    )
    await h.hitl.resolve(U1, row.id, response={"decision": "allow", "mode": "default"})
    decision = await h.plans.request(ctx=h.ctx(), tool_call_id=rid, args=ARGS)
    assert (decision.status, decision.from_mode) == ("switched", "plan")


async def test_a_row_that_predates_from_mode_still_delivers_its_switch(
    h: Harness,
) -> None:
    """A row whose prompt is missing the field entirely fails :class:`PlanPrompt` validation,
    so the *card* text has to fall back to the one mode an exit approval can have been raised
    under — while the switch itself still lands, because it comes from the response, not from
    a field the row never had.

    Its own case (rather than an appendix to the one above) because the previous adoption
    already moved this thread out of plan mode, and ``request`` correctly refuses to exit a
    conversation that is no longer planning — a shared harness here would assert on ordering,
    not on the fallback."""
    rid2 = await h.call_row(call_id="c2")
    nameless = await h.raise_row(
        tool_call_id=rid2,
        prompt={"plan": "an older row shape", "modes": ["acceptEdits"]},
    )
    assert nameless.prompt.get("from_mode") is None
    await h.hitl.resolve(
        U1, nameless.id, response={"decision": "allow", "mode": "acceptEdits"}
    )
    decision = await h.plans.request(ctx=h.ctx(), tool_call_id=rid2, args=ARGS)
    assert (decision.status, decision.from_mode, decision.mode) == (
        "switched",
        "plan",
        "acceptEdits",
    )


# ---------------------------------------------------------------------------
# E. routing, and the guards that keep this the only writer
# ---------------------------------------------------------------------------


async def test_the_endpoint_dispatch_routes_the_plan_kind(h: Harness) -> None:
    """One door, four kinds: the row's type picks the handler, so a plan row answered through
    :class:`app.hitl.answers.InterruptAnswers` reaches the mode store rather than being
    refused as unimplemented (which is what it was until this change)."""
    task = h.request(tool_call_id=await h.call_row())
    (row,) = await h.pending_until()
    resolution = await h.answers.answer(
        U1, row.id, response={"decision": "allow", "mode": "acceptEdits"}
    )
    assert resolution.interrupt.type == PLAN_INTERRUPT
    assert (await task).mode == "acceptEdits"


async def test_an_unrouted_plan_handler_refuses_by_name(h: Harness) -> None:
    """A harness that assembled the router without the plan channel gets a named refusal, not
    a permission-shaped guess at a plan row."""
    stripped = InterruptAnswers(
        interrupts=h.interrupts, permission=h.approvals, questions=h.questions
    )
    row = await h.raise_row(tool_call_id=None)
    with pytest.raises(InvalidRequestError) as excinfo:
        await stripped.answer(U1, row.id, response={"decision": "allow"})
    assert "no PlanModes channel was wired" in str(excinfo.value.details)  # type: ignore[attr-defined]


def test_the_interrupt_type_is_one_the_schema_allows() -> None:
    """The DDL's CHECK set and this module's constant may not drift: a row written with a
    value the migration rejects would fail at insert time in production only."""
    assert PLAN_INTERRUPT in INTERRUPT_TYPES


def test_bypass_is_unreachable_through_every_write_path() -> None:
    """The two independent refusals, both required: the offer set never names bypass, and the
    read clamp refuses it even for a hand-written row. ``enforceable`` is the shared rule, so
    a change to one cannot silently leave the other behind."""
    snapshot = snap(
        allowed=["default", "plan", "acceptEdits", "bypass"], disallow_bypass=False
    )
    assert PermissionMode.BYPASS not in offered_modes(snapshot)
    assert enforceable(snapshot, PermissionMode.BYPASS) is False
    assert enforceable(snapshot, PermissionMode.ACCEPT_EDITS) is True


def test_only_the_plan_channel_writes_the_mode_store() -> None:
    """The self-approval guard, same shape as the grant one: exactly one module in ``app/``
    may change what a thread is enforced under, and no HTTP route may hold the store.
    ``POST /interrupts/{iid}/resolve`` reaches it through this module — a route that could set
    a mode would be the authorization endpoint this API has refused since T7.4."""
    import ast
    from pathlib import Path as _Path

    app_root = _Path(__file__).resolve().parents[2] / "app"
    writers = sorted(
        str(path.relative_to(app_root.parent))
        for path in app_root.rglob("*.py")
        if "__pycache__" not in path.parts
        and ".set_mode(" in path.read_text(encoding="utf-8")
    )
    assert writers == ["app/hitl/plans.py"], writers
    api_dir = app_root / "api"
    for source in sorted(api_dir.glob("*.py")):
        text = source.read_text(encoding="utf-8")
        assert ".set_mode(" not in text, source.name
        assert "ThreadModeStore(" not in text, (
            f"{source.name} constructs its own store: a second memory of switched modes "
            "would be a thread whose prompt and gate disagree (ADR-014)"
        )
    # And the tree still parses (this test's real cost is drift, not syntax).
    ast.parse((app_root / "hitl/plans.py").read_text(encoding="utf-8"))


def test_no_http_route_writes_modes_and_the_read_handle_is_one_route() -> None:
    """The threads router is the only route module that may even *name* the store, and only
    as a read (``resolve_thread_mode``); a write from an HTTP path would bypass the interrupt
    row entirely, which is the whole point of ADR-012."""
    from pathlib import Path as _Path

    api_dir = _Path(__file__).resolve().parents[2] / "app" / "api"
    readers = sorted(
        source.name
        for source in api_dir.glob("*.py")
        if "thread_modes" in source.read_text(encoding="utf-8")
    )
    assert readers == ["threads.py"], readers


def test_a_plan_prompt_carries_no_configuration_identity() -> None:
    """§13-D6, applied to the third card: ``prompt_json`` rides to the user's dialog and into
    ``event_log`` forever, so no field may hold a file name, a line, or a rule address. The
    same guard ``test_hitl_permission.py`` runs on :class:`PermissionPrompt`."""
    names = {name.lower() for name in PlanPrompt.model_fields}
    forbidden = ("rule", "file", "path", "line", "source", "yaml", "config")
    assert not [name for name in names if any(word in name for word in forbidden)], (
        names
    )
    assert {"tool", "from_mode", "modes", "plan", "reason"} == names


def test_the_answer_shape_says_only_what_a_user_may_choose() -> None:
    """No ``pattern``, no ``scope``, no free text: a plan answer is a yes/no plus a mode from
    the offered list, and anything more is either the grant grammar reaching a kind that mints
    no grant or a text box on a confirm button (an injection channel with a UI on it)."""
    assert set(PlanAnswer.model_fields) == {"decision", "mode"}
    with pytest.raises(ValidationError):
        PlanAnswer.model_validate({"decision": "allow", "scope": "session"})


def test_the_plan_shapes_are_registered_for_the_client() -> None:
    """The gap ``test_typescript_codegen.py``'s module scan cannot see: that guard walks
    :mod:`app.api`, and the interrupt prompt/answer models live in :mod:`app.hitl.prompts`, so
    forgetting a ``Wire(...)`` entry for a new kind produces **no drift and no failure** — the
    client would simply lack the type T8.5's dialog needs to know which modes were offered.
    Asserted against the committed artifact because that is the thing a frontend imports."""
    from pathlib import Path as _Path

    generated = _Path(__file__).resolve().parents[3] / "web/src/types/generated/api.ts"
    text = generated.read_text(encoding="utf-8")
    for name in ("PlanPrompt", "PlanAnswer"):
        assert f"export interface {name} " in text, name


async def test_the_wait_is_bounded_by_the_row_not_by_a_timer(h: Harness) -> None:
    """The deadline is the interrupt row's own ``timeout_at``, and nothing else races it —
    ``exit_plan_mode`` is ``self_bounded``, so the dispatcher applies no execution timeout
    (see :attr:`app.tools.base.ToolSpec.self_bounded` for the two-clocks argument).

    Asserted on the row rather than by advancing a clock: ``asyncio.timeout`` reads the event
    loop's own clock, which a :class:`~app.core.clock.FakeClock` does not move, so a case that
    advanced virtual time and waited would be asserting on nothing and taking 30 minutes to do
    it. What the row carries is the same fact — the channel's ``timeout_s`` became the wait's
    bound — and expiry itself is covered by
    :func:`test_an_expired_wait_is_not_an_approval`."""
    from datetime import datetime

    rid = await h.call_row()
    task = h.request(tool_call_id=rid)
    (row,) = await h.pending_until()
    span = (
        datetime.fromisoformat(row.timeout_at) - datetime.fromisoformat(row.created_at)
    ).total_seconds()
    assert span == 60.0, "the row carries the channel's bound, not the 1800 s default"

    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    settled = await h.interrupts.get(U1, row.id)
    assert settled is not None and settled.status == "cancelled"
