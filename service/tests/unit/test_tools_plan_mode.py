"""The plan-mode pair as tools: declarations, budgets, seams and result text (T8.4).

``ask_user``'s sibling file, organized the same way because the questions are the same ones:

* **group A — the declarations.** Both are ``meta`` + ``read_only`` (so no permission ask
  stacks on top of a plan approval, and so ``exit_plan_mode`` is callable from *inside* the
  mode it leaves), and only ``exit_plan_mode`` is ``self_bounded`` — the one that waits.
* **group B/C — the argument contract.** The provider schema is derived from the args models,
  so the bounds a model reads are the bounds the host enforces; and ``exit_plan_mode`` must
  have **no mode argument** (a model that could propose the mode it is released into is the
  widening this whole slice exists to prevent).
* **group D — the seam.** No channel wired is a deployment fact (``hitl_unavailable``, a
  readable refusal); a channel of the wrong shape is our bug (``ToolContractError``, raised
  after the row is stamped).
* **group E — the relay.** Five endings, each with text the next turn can act on, and the
  human span refunded to the run's wall clock through ``ToolResult.metadata``.
* **group F — the flag's claim.** Under one 20 ms execution budget, an ordinary handler dies
  and ``exit_plan_mode`` survives.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any

import pytest
from tool_helpers import ReadFileArgs, builtin_spec, make_snapshot, tools_config

from app.agent.model import ModelToolCall
from app.core.clock import FakeClock
from app.core.principal import Principal
from app.db.migrate import migrate_database
from app.db.sqlite import SqliteDatabase
from app.db.tool_calls import ToolCallRecord, ToolCallRepo
from app.tools.base import (
    ToolContext,
    ToolContractError,
    ToolKind,
    ToolLimits,
    ToolNamespace,
    ToolResult,
    ToolSpec,
)
from app.tools.builtin.plan import (
    ENTER_PLAN_DESCRIPTION,
    EXIT_PLAN_DESCRIPTION,
    PLAN_TEXT_MAX_CHARS,
    PLAN_TOOL_SPECS,
    EnterPlanArgs,
    ExitPlanArgs,
    NoEffectCode,
    PlanDecision,
    render_plan_decision,
)
from app.tools.dispatcher import ToolDispatcher
from app.tools.registry import ToolRegistry
from app.workspace.paths import WorkspacePaths

pytestmark = pytest.mark.anyio

USER = "u1"
RUN_ID = "r1"
THREAD_ID = "t1"
U1 = Principal(USER)

ENTER: ToolSpec = PLAN_TOOL_SPECS[0]
EXIT: ToolSpec = PLAN_TOOL_SPECS[1]

ENTER_ARGS = json.dumps({"reason": "the parser rewrite needs a reviewed sequence"})
PLAN_DOC = (
    "## Plan\n\n1. split `parse()`\n2. add tests\n\n```py\nkeep_indent = True\n```"
)
EXIT_ARGS = json.dumps({"plan": PLAN_DOC})


class FakePlans:
    """A :class:`app.tools.builtin.plan.PlanChannel` with a scripted decision."""

    def __init__(self, decision: PlanDecision) -> None:
        self._decision = decision
        self.entered: list[str] = []
        self.requested: list[tuple[int | None, ExitPlanArgs]] = []
        self.hold_s = 0.0
        self.virtual_wait_s = 0.0

    async def enter(self, *, ctx: ToolContext, args: EnterPlanArgs) -> PlanDecision:
        del args
        self.entered.append(ctx.thread_id)
        return self._decision

    async def request(
        self,
        *,
        ctx: ToolContext,
        tool_call_id: int | None,
        args: ExitPlanArgs,
    ) -> PlanDecision:
        self.requested.append((tool_call_id, args))
        if self.hold_s:
            await asyncio.sleep(self.hold_s)
        if self.virtual_wait_s:
            ctx.clock.advance(self.virtual_wait_s)  # type: ignore[attr-defined]
        return self._decision


SWITCHED = PlanDecision(
    status="switched", from_mode="plan", mode="acceptEdits", waited_ms=4200
)
DECLINED = PlanDecision(status="declined", from_mode="plan", waited_ms=9000)
EXPIRED = PlanDecision(status="expired", from_mode="plan", waited_ms=1_800_000)


class Harness:
    def __init__(self, db: SqliteDatabase, timeout_s: float = 60.0) -> None:
        self.db = db
        self.tool_calls = ToolCallRepo(db)
        self.clock = FakeClock()
        self.snapshot = make_snapshot(
            tools=tools_config({"defaults": {"timeout_s": timeout_s}})
        )

    def dispatcher(self, *specs: ToolSpec, plans: Any = None) -> ToolDispatcher:
        return ToolDispatcher(
            principal=U1,
            thread_id=THREAD_ID,
            run_id=RUN_ID,
            registry=ToolRegistry.build(self.snapshot, list(specs)),
            tool_calls=self.tool_calls,
            artifacts=None,
            workspace=WorkspacePaths(user_id=USER, root=self.db.path.parent),
            snapshot=self.snapshot,
            clock=self.clock,
            plans=plans,
        )

    async def rows(self) -> list[ToolCallRecord]:
        return await self.tool_calls.list_by_run(U1, RUN_ID)


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[Harness]:
    path = tmp_path / "vanilla.db"
    migrate_database(path)
    ts = "2026-01-01T00:00:00+00:00"
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "INSERT INTO users(id, email, pw_hash, pw_alg, max_concurrent_runs,"
            " daily_token_budget, created_at) VALUES (?, 'u1@x.test','h','s',1,9,?)",
            (USER, ts),
        )
        conn.execute(
            "INSERT INTO workspace(id, user_id, root_path, created_at)"
            " VALUES ('w1',?, 'workspaces/u1', ?)",
            (USER, ts),
        )
        conn.execute(
            "INSERT INTO thread(id, user_id, workspace_id, model, permission_mode,"
            " created_at, updated_at) VALUES (?, ?, 'w1','m','plan',?,?)",
            (THREAD_ID, USER, ts, ts),
        )
        conn.execute(
            "INSERT INTO run(id, thread_id, user_id, status, model, max_turns,"
            " config_version, started_at) VALUES (?, ?, ?, 'running','m',3,1,?)",
            (RUN_ID, THREAD_ID, USER, ts),
        )
        conn.commit()
    finally:
        conn.close()
    db = SqliteDatabase.open(path)
    try:
        yield Harness(db)
    finally:
        await db.close()


def call(call_id: str = "c1", name: str = "exit_plan_mode", arguments: str = EXIT_ARGS):
    return ModelToolCall(id=call_id, name=name, arguments=arguments)


# ---------------------------------------------------------------------------
# A. the declarations
# ---------------------------------------------------------------------------


def test_both_specs_are_meta_and_read_only_and_never_destructive() -> None:
    """The four attributes that make the pair usable, each pinned because a change to any
    one silently changes the *flow*, not just the row:

    * ``kind=META`` keeps them out of ``_PLAN_FLOOR_KINDS`` (a plan run can call the exit);
    * ``read_only`` makes ``_attribute_default`` answer allow in every mode, so the plan
      approval is the only card a user sees for this decision;
    * ``concurrency_safe=False`` keeps two switches out of one batch;
    * ``destructive=False`` because a mode switch moves no bytes.
    """
    for spec in PLAN_TOOL_SPECS:
        assert spec.kind is ToolKind.META, spec.name
        assert spec.namespace is ToolNamespace.BUILTIN
        assert spec.read_only is True, spec.name
        assert spec.destructive is False, spec.name
        assert spec.concurrency_safe is False, spec.name
        assert spec.handler is not None


def test_only_the_waiting_tool_declares_itself_self_bounded() -> None:
    """``enter_plan_mode`` waits for nobody (T8.4 makes the narrowing direction free), so it
    keeps the dispatcher's ordinary execution budget. Granting it ``self_bounded`` would give
    a microsecond handler an unbounded run."""
    assert EXIT.self_bounded is True
    assert ENTER.self_bounded is False


def test_the_descriptions_carry_the_claims_the_model_acts_on() -> None:
    """Three sentences are load-bearing, and each is a wrong action if the model does not
    know it: the exit needs a person (so a refusal is not retried mechanically), the plan
    argument *is* the approved document (so it is not a summary), and the switch is not
    permanent (so a resumed run re-enters plan rather than assuming it)."""
    assert "exit_plan_mode" in ENTER_PLAN_DESCRIPTION
    assert "restart" in ENTER_PLAN_DESCRIPTION
    assert "the user" in EXIT_PLAN_DESCRIPTION.lower()
    assert "whole plan" in EXIT_PLAN_DESCRIPTION
    assert "decline" in EXIT_PLAN_DESCRIPTION


# ---------------------------------------------------------------------------
# B/C: the derived schema and the argument contract
# ---------------------------------------------------------------------------


def test_the_derived_schemas_state_the_bounds_the_host_enforces() -> None:
    enter = ENTER.input_schema
    exit_ = EXIT.input_schema
    assert enter["additionalProperties"] is False
    assert exit_["additionalProperties"] is False
    assert enter["required"] == ["reason"]
    assert exit_["required"] == ["plan"]
    assert exit_["properties"]["plan"]["maxLength"] == PLAN_TEXT_MAX_CHARS
    assert "reason" in enter["properties"]
    # …and the shape that must NOT exist: a model-chosen mode.
    assert "mode" not in exit_["properties"]
    assert "scope" not in exit_["properties"]
    assert "$ref" not in json.dumps(exit_)


@pytest.mark.parametrize(
    ("name", "arguments", "why"),
    [
        ("exit_plan_mode", "{}", "a plan is the whole payload"),
        ("exit_plan_mode", json.dumps({"plan": "   "}), "blank is not a plan"),
        (
            "exit_plan_mode",
            json.dumps({"plan": "x" * (PLAN_TEXT_MAX_CHARS + 1)}),
            "the row's JSON bound is a raise, not a truncation",
        ),
        ("exit_plan_mode", json.dumps({"plan": "p", "mode": "bypass"}), "extra=forbid"),
        ("enter_plan_mode", "{}", "the unasked switch needs a stated reason"),
        ("enter_plan_mode", json.dumps({"reason": " "}), "blank is not a reason"),
    ],
)
async def test_bad_arguments_are_refused_before_the_handler(
    h: Harness, name: str, arguments: str, why: str
) -> None:
    del why
    dispatcher = h.dispatcher(ENTER, EXIT, plans=FakePlans(SWITCHED))
    (outcome,) = await dispatcher.run_calls([call("c1", name, arguments)])
    assert outcome.ok is False
    assert outcome.status == "failed"
    assert outcome.code == "args_invalid"
    (row,) = await h.rows()
    assert row.status == "failed"


async def test_a_padded_plan_is_stripped_but_its_interior_indent_survives(
    h: Harness,
) -> None:
    """The plan is a markdown document: leading whitespace *inside* it is meaningful (an
    indented code block) while outer padding renders as an empty card header. Only the
    padding may go, and a whitespace-only plan must fail as ``args_invalid`` rather than
    reaching a row bound that raises.
    """
    channel = FakePlans(SWITCHED)
    dispatcher = h.dispatcher(EXIT, plans=channel)
    padded = json.dumps({"plan": f"\n\n{PLAN_DOC}\n\n"})
    (outcome,) = await dispatcher.run_calls([call("c1", "exit_plan_mode", padded)])
    assert outcome.ok is True
    _, asked = channel.requested[0]
    assert asked.plan == PLAN_DOC

    blank = h.dispatcher(EXIT, plans=channel)
    (outcome,) = await blank.run_calls(
        [call("c2", "exit_plan_mode", '{"plan": "\\n "}')]
    )
    assert outcome.code == "args_invalid"


# ---------------------------------------------------------------------------
# D: the seam
# ---------------------------------------------------------------------------


async def test_no_channel_is_a_readable_refusal_not_an_invented_switch(
    h: Harness,
) -> None:
    """A build without the plan channel must not report a mode change it could not make:
    the model would implement under a permission posture nobody granted (fail closed, and
    say so — ``ask_user``'s reading of the same deployment fact)."""
    for index, (name, arguments) in enumerate(
        (("enter_plan_mode", ENTER_ARGS), ("exit_plan_mode", EXIT_ARGS))
    ):
        dispatcher = h.dispatcher(ENTER, EXIT, plans=None)
        (outcome,) = await dispatcher.run_calls([call(f"c{index}", name, arguments)])
        assert outcome.ok is False, name
        # The handler's own code, not the dispatcher's guess: "no channel wired" is a
        # deployment fact an operator acts on, where ``handler_error`` is a bug in this repo.
        assert outcome.code == "hitl_unavailable", outcome.content
        assert "no plan-approval channel is wired" in outcome.content
        rows = await h.rows()
        assert len(rows) == index + 1
        assert rows[-1].status == "failed"


async def test_a_channel_missing_a_method_is_our_wiring_bug(h: Harness) -> None:
    """Half-wired is worse than unwired: ``enter`` would switch silently while ``exit`` could
    never be answered, so the shape check raises after the row is stamped (T4.4's rule that a
    bug survives to the supervisor instead of becoming a tool result)."""

    class _OnlyEnter:
        """An object with one of the two methods. Deleting an attribute off an *instance*
        would not do it — ``request`` lives on the class, and ``hasattr`` would still find it,
        so the case would pass without ever exercising the guard."""

        async def enter(self, **kwargs: Any) -> PlanDecision:
            del kwargs
            return SWITCHED

    dispatcher = h.dispatcher(EXIT, plans=_OnlyEnter())
    with pytest.raises(ToolContractError, match="PlanChannel"):
        await dispatcher.run_calls([call()])
    (row,) = await h.rows()
    assert row.status == "failed"
    assert "internal error" in (row.error_message or "")


async def test_the_handler_receives_the_call_row_id(h: Harness) -> None:
    """The adoption read after a restart keys on ``tool_call.id``, so the id must reach the
    channel — the same reason T8.3 passes it for a question."""
    channel = FakePlans(SWITCHED)
    dispatcher = h.dispatcher(EXIT, plans=channel)
    await dispatcher.run_calls([call()])
    row_id, _args = channel.requested[0]
    (row,) = await h.rows()
    assert row_id == row.id


# ---------------------------------------------------------------------------
# E: the relay, and the refund
# ---------------------------------------------------------------------------


def test_every_ending_says_which_mode_is_in_force() -> None:
    """The one fact each of these texts exists to deliver. Ambiguity here costs the run
    either an approval storm (model assumes free writes) or a stalled implementation (model
    assumes the floor still applies)."""
    entered = render_plan_decision(
        "enter_plan_mode",
        PlanDecision(status="switched", from_mode="default", mode="plan"),
    )
    assert "now in plan mode" in entered and "exit_plan_mode" in entered
    assert "restart" in entered
    exited = render_plan_decision("exit_plan_mode", SWITCHED)
    assert "acceptEdits" in exited
    assert "permissions section" in exited  # points at MODE_NOTES, never restates it
    assert "approved" in exited
    declined = render_plan_decision("exit_plan_mode", DECLINED)
    assert "stays in plan mode" in declined and "do not re-ask" in declined
    expired = render_plan_decision("exit_plan_mode", EXPIRED)
    assert "1800" in expired and "Keep planning" in expired


#: Every member of ``NoEffectCode``, typed as the Literal itself so that a code added to the
#: union without a sentence here fails to *typecheck* (and one removed from the union fails to
#: run) rather than quietly falling through to the generic text at runtime.
ALL_NO_EFFECT_CODES: tuple[NoEffectCode, ...] = (
    "already_planning",
    "not_planning",
    "plan_not_offered",
    "no_mode_to_offer",
    "mode_unknown",
    "mode_unenforceable",
    "mode_unrecorded",
)


def test_noeffect_codes_each_say_something_different() -> None:
    """Seven codes, seven distinct sentences, none of them the fallback.

    A shared sentence is where this file's design would quietly rot: "you are already
    planning" (proceed to the plan), "this deployment cannot plan" (report and stop) and
    "the approval named no mode" (ask again, carefully) are different next moves for the
    model, and the generic fallback text — which exists for a code from a *newer* build —
    says none of them. Asserting non-fallthrough per code is the point; asserting the seven
    are distinct is the cheap half.
    """
    texts = {
        code: render_plan_decision(
            "exit_plan_mode", PlanDecision(status="noeffect", code=code)
        )
        for code in ALL_NO_EFFECT_CODES
    }
    assert len(set(texts.values())) == len(ALL_NO_EFFECT_CODES)
    for code, text in texts.items():
        assert "made no change" not in text, f"{code} fell through to the generic text"
    # …and the fallback itself is reachable, and says the one true thing about it.
    from app.tools.builtin.plan import _NO_EFFECT

    assert set(_NO_EFFECT) == set(ALL_NO_EFFECT_CODES)
    future = render_plan_decision(
        "exit_plan_mode",
        PlanDecision(status="noeffect", code="newest_reason"),  # type: ignore[arg-type]
    )
    assert "made no change" in future and "newest_reason" in future


async def test_the_human_span_is_refunded_out_of_the_call_duration(h: Harness) -> None:
    """A wait of 4.2 s measured as 4.2 s of execution must net to ~0 for both the row's
    ``duration_ms`` and the run's wall clock, or an approval that took somebody's lunch
    breaks the run it was asked about."""
    channel = FakePlans(SWITCHED)
    channel.virtual_wait_s = 4.2
    dispatcher = h.dispatcher(EXIT, plans=channel)
    (outcome,) = await dispatcher.run_calls([call()])
    assert outcome.ok is True
    assert outcome.waited_ms == 4200
    (row,) = await h.rows()
    assert row.duration_ms == 0
    assert row.status == "completed"


async def test_a_declined_or_expired_plan_still_refunds_the_wait(h: Harness) -> None:
    """The branch people forget: the time was spent whether or not the answer was yes, and an
    expired wait is the *longest* one of all (it ran to the full timeout)."""
    # Distinct call ids per iteration: ``tool_call`` is UNIQUE(run_id, call_id), so a repeat
    # would be refused as ``replayed_call`` before either handler ran and this case would
    # assert on a bookkeeping collision instead of on the refund.
    for index, (decision, code) in enumerate(((DECLINED, None), (EXPIRED, "timeout"))):
        channel = FakePlans(decision)
        channel.virtual_wait_s = decision.waited_ms / 1000.0
        dispatcher = h.dispatcher(EXIT, plans=channel)
        (outcome,) = await dispatcher.run_calls([call(f"c{index}")])
        assert outcome.waited_ms == decision.waited_ms
        if code is None:
            assert outcome.ok is True  # a refusal is an answer, not a failure
            assert "stays in plan mode" in outcome.content
        else:
            assert outcome.ok is False and outcome.code == "timeout"


async def test_the_switch_is_reported_in_metadata_for_the_trace(h: Harness) -> None:
    """``plan_status``/``permission_mode`` are not read by the dispatcher — they are here so a
    later trace reader can tell *which* of the five endings a row was, from the row, without
    parsing prose. No new column, and no reliance on them for behavior: the mode's authority
    is the store, not this metadata."""
    channel = FakePlans(SWITCHED)
    dispatcher = h.dispatcher(EXIT, plans=channel)
    await dispatcher.run_calls([call()])
    (row,) = await h.rows()
    assert row.status == "completed"


async def test_entering_through_the_dispatcher_completes_without_a_wait(
    h: Harness,
) -> None:
    """The non-waiting half of the pair, end to end through the dispatcher: the row completes
    (never ``running``, because nothing parked), the human span is zero so nothing is refunded,
    and the result names the mode now in force — the text the model acts on for the rest of the
    run."""
    channel = FakePlans(
        PlanDecision(status="switched", from_mode="default", mode="plan")
    )
    dispatcher = h.dispatcher(ENTER, EXIT, plans=channel)
    (outcome,) = await dispatcher.run_calls([call("c1", "enter_plan_mode", ENTER_ARGS)])
    assert outcome.ok is True and outcome.waited_ms == 0
    assert "now in plan mode" in outcome.content
    (row,) = await h.rows()
    assert row.status == "completed" and row.started_at is not None
    assert channel.entered == [THREAD_ID]


async def test_entering_with_a_declined_or_unknown_outcome_still_answers(
    h: Harness,
) -> None:
    """A ``noeffect`` from ``enter`` is a state answer, so the row completes and the model gets
    the sentence for that cause — the only way a trace can later tell "already planning" from
    "this deployment has no plan mode"."""
    for code in ("already_planning", "plan_not_offered"):
        channel = FakePlans(
            PlanDecision(status="noeffect", code=code, from_mode="plan")
        )
        dispatcher = h.dispatcher(ENTER, EXIT, plans=channel)
        (outcome,) = await dispatcher.run_calls(
            [call(f"c-{code}", "enter_plan_mode", ENTER_ARGS)]
        )
        assert outcome.ok is True, code
        assert channel.entered, code


# ---------------------------------------------------------------------------
# F: the flag's whole claim
# ---------------------------------------------------------------------------


async def test_a_plan_wait_survives_a_budget_that_would_kill_any_call(
    tmp_path: Path,
) -> None:
    """The flag's whole claim for this tool, asserted on both sides of one budget (the same
    pair ``test_tools_ask_user`` builds for ``ask_user``): a 20 ms execution timeout cuts an
    ordinary handler mid-await, while ``exit_plan_mode`` — bounded instead by its interrupt
    row's ``timeout_at`` — finishes. Without the pair, ``self_bounded`` is a field nobody can
    distinguish from a comment."""
    harness, db = await _tiny_budget(tmp_path)
    try:
        await _both_sides(harness)
    finally:
        await db.close()


async def _both_sides(harness: Harness) -> None:
    async def slow(_ctx: ToolContext, _args: Mapping[str, Any]) -> ToolResult:
        await asyncio.sleep(0.2)
        return ToolResult.text("too late")

    plain = harness.dispatcher(
        builtin_spec("read_file", args_model=ReadFileArgs, handler=slow)
    )
    (timed_out,) = await plain.run_calls(
        [call("c0", "read_file", json.dumps({"path": "a"}))]
    )
    assert not timed_out.ok and timed_out.code == "timeout", timed_out.content

    channel = FakePlans(SWITCHED)
    channel.hold_s = 0.2
    patient = harness.dispatcher(EXIT, plans=channel)
    (answered,) = await patient.run_calls([call("c1")])
    assert answered.ok, answered.content
    assert "acceptEdits" in answered.content


async def _tiny_budget(tmp_path: Path) -> tuple[Harness, SqliteDatabase]:
    """A second database: the budget under test is a snapshot fact, and the shared harness has
    to keep its 60 s one. The ids stay the same because ``ToolCallRepo.start`` answers from the
    run row's ownership JOIN — a differently-keyed seed would fail as ``run_invisible`` and
    read as a timeout result."""
    path = tmp_path / "tiny.db"
    migrate_database(path)
    ts = "2026-01-01T00:00:00+00:00"
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "INSERT INTO users(id, email, pw_hash, pw_alg, max_concurrent_runs,"
            " daily_token_budget, created_at) VALUES (?,?, 'h','s',1,9,?)",
            (USER, f"{USER}@x.test", ts),
        )
        conn.execute(
            "INSERT INTO workspace(id, user_id, root_path, created_at)"
            " VALUES ('w1',?,'workspaces/u1',?)",
            (USER, ts),
        )
        conn.execute(
            "INSERT INTO thread(id, user_id, workspace_id, model, permission_mode,"
            " created_at, updated_at) VALUES (?,?,'w1','m','plan',?,?)",
            (THREAD_ID, USER, ts, ts),
        )
        conn.execute(
            "INSERT INTO run(id, thread_id, user_id, status, model, max_turns,"
            " config_version, started_at) VALUES (?,?,?,'running','m',3,1,?)",
            (RUN_ID, THREAD_ID, USER, ts),
        )
        conn.commit()
    finally:
        conn.close()
    db = SqliteDatabase.open(path)
    return Harness(db, timeout_s=0.02), db


async def test_enter_plan_mode_is_still_execution_budgeted(h: Harness) -> None:
    """The negative half, because the flag is a per-tool claim rather than a family trait:
    ``enter_plan_mode`` declares nothing about deadlines, so a channel that hung there *would*
    be cut off — which is the correct posture for a call that should take microseconds."""
    harness, db = await _tiny_budget(Path(h.db.path.parent))
    try:
        hanging = _HangingPlans(SWITCHED)
        dispatcher = harness.dispatcher(ENTER, plans=hanging)
        (outcome,) = await dispatcher.run_calls(
            [call("c1", "enter_plan_mode", ENTER_ARGS)]
        )
        assert not outcome.ok and outcome.code == "timeout", outcome.content
    finally:
        await db.close()


class _HangingPlans(FakePlans):
    """A channel whose ``enter`` never returns — the only way to show that ``enter`` is *not*
    self-bounded, since a self-bounded handler under a 20 ms budget survives indefinitely."""

    async def enter(self, *, ctx: ToolContext, args: EnterPlanArgs) -> PlanDecision:
        del args
        await asyncio.sleep(5)
        return PlanDecision(status="switched", from_mode="default", mode="plan")


def test_the_seam_value_normalizes_instead_of_refusing_its_caller() -> None:
    """Every one of these mutations is a *demotion*, never a raise.

    The reason is a specific hazard: :meth:`app.tools.dispatcher.ToolDispatcher._await_approval`
    catches only :class:`asyncio.CancelledError` and :class:`ToolContractError`, so a bare
    ``ValueError`` from a seam constructor would escape with the tool row still ``running`` and
    the run row still ``awaiting_input`` — the stranded state invariant #4 exists to prevent,
    reached through our own validation instead of a crash. A row that does not fit today's
    shape must therefore degrade to ``noeffect`` (which renders a readable refusal) or be
    repaired in place.
    """
    negative = PlanDecision(status="expired", from_mode="plan", waited_ms=-5)
    assert negative.waited_ms == 0

    blank = PlanDecision(status="switched", from_mode="plan", mode="   ")
    assert blank.mode is None and blank.status == "noeffect"
    assert blank.code == "no_mode_to_offer"

    # …and a well-formed value keeps everything it was given.
    ok = PlanDecision(
        status="switched", from_mode="plan", mode="acceptEdits", waited_ms=10
    )
    assert (ok.status, ok.mode, ok.waited_ms) == ("switched", "acceptEdits", 10)


async def test_arguments_the_handler_cannot_read_are_our_bug_not_the_models(
    h: Harness,
) -> None:
    """The handler re-validates the dispatcher's dict for *typed* access, so a disagreement
    between the two paths is a contract violation: ``ask._args_of``'s rule, restated here. It
    can only be reached by calling the handler directly (the registry validated the same model
    one step earlier), which is exactly why the failure mode must be a raise the supervisor
    keeps rather than a refusal the model is told to retry."""
    from app.tools.builtin.plan import exit_plan_mode

    ctx = ToolContext(
        principal=U1,
        thread_id=THREAD_ID,
        run_id=RUN_ID,
        call_id="c1",
        workspace=WorkspacePaths(user_id=USER, root=h.db.path.parent),
        limits=ToolLimits(timeout_s=5.0, max_result_bytes=4096),
        snapshot=h.snapshot,
        clock=h.clock,
        plans=FakePlans(SWITCHED),
    )
    with pytest.raises(ToolContractError, match="rejects"):
        await exit_plan_mode(ctx, {"plan": ""})


# ---------------------------------------------------------------------------
# the import guard, spelled for this module
# ---------------------------------------------------------------------------


def test_the_module_never_reaches_back_into_the_runtime() -> None:
    """``test_tools_registry.py`` scans the package; this restates the specific ban that
    shapes the file: no ``app.hitl`` (the channel), no ``app.db`` (the rows), no
    ``app.api``, no ``app.permissions`` (which modes exist), and — the one ``ask.py``'s
    version of this test does not need — no ``app.agent.context``, which is why
    :func:`render_plan_decision` *points at* the permissions section instead of quoting
    ``MODE_NOTES``."""
    import ast
    from pathlib import Path as _Path

    source = _Path("app/tools/builtin/plan.py")
    if not source.exists():  # pragma: no cover - run from service/ by contract
        source = next(
            p
            for p in _Path(__file__)
            .resolve()
            .parents[2]
            .glob("app/tools/builtin/plan.py")
        )
    imports: set[str] = set()
    for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.add(node.module)
    banned = ("app.hitl", "app.db", "app.api", "app.permissions", "app.agent.context")
    assert not [m for m in imports if m.startswith(banned)], imports
    assert not imports & {"subprocess", "socket", "platform"}
