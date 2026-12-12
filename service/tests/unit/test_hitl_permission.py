"""Unit/integration tests for the permission HITL policy (docs/plan.md T8.2).

The plan's verification column for T8.2 names four things; the HTTP-level ones (the
end-to-end approval and the restart) live in ``test_api_hitl_e2e.py``. What this file owns
is the *policy* half, case by case:

* ``ask`` → ``type=permission`` interrupt → once/session/拒绝 —
  :func:`test_an_ask_raises_a_permission_wait_and_returns_the_answer`,
  :func:`test_a_session_answer_is_minted_for_the_stored_pattern_only`,
  :func:`test_a_denial_refuses_without_remembering_anything`;
* **the pattern is never the client's** (the self-approval hole) —
  :func:`test_session_scope_without_a_stored_pattern_is_refused` and
  :func:`test_a_client_supplied_pattern_cannot_widen_the_approval`;
* 拒绝回灌为模型可读的错误, with the rule's note and pattern but **no configuration
  identity** (§13-D6) — :func:`test_the_refusal_text_explains_and_names_nothing`;
* 崩溃恢复 — :func:`test_a_settled_wait_is_adopted_not_re_asked` and
  :func:`test_a_pending_wait_is_re_armed_rather_than_duplicated` (the two rows a resumed
  run can find, read from the record instead of from a resurrected future).

The mechanism itself (CAS, expiry, cancellation, events) is
:mod:`tests.unit.test_hitl_interrupts`' subject; here the interrupt service is the real
one over a real migrated DB, and the only substituted pieces are the config generation and
the bus, because a policy test should not need an SSE hub to prove which pattern a grant
carries.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from tool_helpers import builtin_spec, make_snapshot, tools_config

from app.core.clock import FakeClock, use_clock
from app.core.errors import ConflictError, InvalidRequestError, NotFoundError
from app.core.principal import Principal
from app.db.audit import AuditAction, AuditRepo
from app.db.interrupts import INTERRUPT_TYPES, InterruptRepo
from app.db.migrate import migrate_database
from app.db.runs import RunRepo
from app.db.sqlite import SqliteDatabase, open_connection
from app.db.tool_calls import ToolCallRepo
from app.hitl.interrupts import InterruptService, Resolution, waited_ms_of
from app.hitl.permission import PermissionApprovals
from app.hitl.prompts import (
    PROMPT_TARGET_MAX_CHARS,
    PermissionAnswer,
    PermissionPrompt,
    display_target,
    permission_prompt,
)
from app.permissions.grants import SessionGrantStore
from app.tools.base import ToolContext, ToolKind, ToolLimits
from app.tools.dispatcher import GateDecision, PermissionAsk
from app.workspace.paths import WorkspacePaths

pytestmark = pytest.mark.anyio

U1 = Principal("u1")
U2 = Principal("u2")
TS = "2026-01-01T00:00:00+00:00"
RUN_ID = "r1"
THREAD_ID = "t1"
#: The generation the resume path mints under, distinct from the run's own ``1`` so the
#: two branches of §13-D4's rule are distinguishable by assertion.
LIVE_VERSION = 7

BASH_ASK = (
    "a configuration rule requires approval (pattern 'bash(git *)'; note: 先确认)"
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
        conn.execute(
            "INSERT INTO thread(id, user_id, model, permission_mode,"
            " created_at, updated_at) VALUES ('t1','u1','m','default',?,?)",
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
    """The policy object with its real stores, plus the knobs a case needs."""

    def __init__(self, db: SqliteDatabase, clock: FakeClock) -> None:
        self.db = db
        self.clock = clock
        self.interrupts = InterruptRepo(db)
        self.runs = RunRepo(db)
        self.tool_calls = ToolCallRepo(db)
        self.grants = SessionGrantStore()
        self.audits = AuditRepo(db)
        self.hitl = InterruptService(self.interrupts, self.runs)
        self.approvals = PermissionApprovals(
            hitl=self.hitl,
            interrupts=self.interrupts,
            runs=self.runs,
            grants=self.grants,
            audits=self.audits,
            current_version=lambda: LIVE_VERSION,
        )

    async def call_row(self, *, call_id: str = "c1", tool: str = "bash") -> int:
        """A registered (``pending``) call row — the key an approval hangs on."""
        return await self.tool_calls.start(
            U1,
            RUN_ID,
            call_id=call_id,
            tool_name=tool,
            namespace="builtin",
            kind="exec",
        )

    def ctx(self) -> ToolContext:
        return ToolContext(
            principal=U1,
            thread_id=THREAD_ID,
            run_id=RUN_ID,
            call_id="c1",
            workspace=WorkspacePaths(user_id="u1", root=self.db.path.parent),
            limits=ToolLimits(timeout_s=5.0, max_result_bytes=1024),
            snapshot=make_snapshot(tools=tools_config({})),
            clock=self.clock,
        )

    async def rows(self) -> list[Any]:
        return await self.interrupts.list(U1)

    async def audit_actions(self) -> list[str]:
        return await self.db.read(
            lambda conn: [
                str(r[0])
                for r in conn.execute("SELECT action FROM audit_log ORDER BY id")
            ]
        )


def ask(**overrides: Any) -> PermissionAsk:
    """The engine's question for ``bash(git *)``, as T8.2 hands it over the seam."""
    fields: dict[str, Any] = {
        "tool": "bash",
        "kind": "exec",
        "target": "git status",
        "mode": "default",
        "reason": BASH_ASK,
        "grant_pattern": "bash(git *)",
        "suggested_grant": "session",
    }
    fields.update(overrides)
    return PermissionAsk(**fields)


def decision(ask_prompt: PermissionAsk | None = None) -> GateDecision:
    return GateDecision(
        effect="ask",
        reason=(ask_prompt or ask()).reason,
        rule_source="config/permissions.yaml:19",
        ask=ask_prompt if ask_prompt is not None else ask(),
    )


@pytest.fixture
async def h(db: SqliteDatabase) -> Harness:
    clock = FakeClock(start=datetime(2026, 1, 1, tzinfo=UTC))
    with use_clock(clock):
        return Harness(db, clock)


# ---------------------------------------------------------------------------
# the run side
# ---------------------------------------------------------------------------


async def test_an_ask_raises_a_permission_wait_and_returns_the_answer(
    h: Harness,
) -> None:
    """The whole round trip on the row, the run status and the events — and the answer's
    ``scope`` reaching the dispatcher, which is what ``tool_call.grant_scope`` records."""
    row_id = await h.call_row()
    task = asyncio.create_task(
        h.approvals.await_approval(
            ctx=h.ctx(), spec=_bash_spec(), decision=decision(), tool_call_id=row_id
        )
    )
    (wait,) = await _one_row(h)
    assert wait.status == "pending" and wait.type == "permission"
    assert wait.tool_call_id == row_id, "the adoption key must be the call's own row"
    assert (
        wait.prompt["tool"] == "bash" and wait.prompt["grant_pattern"] == "bash(git *)"
    )
    assert await _run_status(h) == "awaiting_input"

    resolved = await h.hitl.resolve(
        U1,
        wait.id,
        response=PermissionAnswer(decision="allow", scope="once").as_response(),
    )
    assert resolved.status == "resolved"
    approval = await task
    assert approval.approved and approval.scope == "once"
    # The wait's duration is the row's own span (created_at → resolved_at), which is what
    # makes T8.2's wall-clock credit survive a restart: a task-local timer would report 0
    # for exactly the case that spent the most time.
    assert approval.waited_ms == waited_ms_of(resolved.created_at, resolved.resolved_at)
    assert approval.waited_ms >= 0
    assert await _run_status(h) == "running"


async def test_a_subagents_approval_is_written_with_no_session_offer(
    h: Harness,
) -> None:
    """T10.3: a delegated run's ask reaches the same human, and is worth one call.

    ``remember=False`` is the whole difference, and it is applied **on the row**: no
    ``grant_pattern``, ``scopes == ["once"]``. That matters more than hiding a button in a
    dialog, because a session grant is keyed ``(user, thread, generation)`` — remembering a
    call some sub-agent made would widen the run that delegated it and every later run of the
    thread, which is §9's "子被批时悄悄改写父" stated as a security property.
    """
    row_id = await h.call_row()
    task = asyncio.create_task(
        h.approvals.await_approval(
            ctx=h.ctx(),
            spec=_bash_spec(),
            decision=decision(),
            tool_call_id=row_id,
            remember=False,
        )
    )
    (wait,) = await _one_row(h)
    assert wait.prompt["tool"] == "bash", (
        "the question is still the question that was asked"
    )
    assert wait.prompt["grant_pattern"] is None
    assert wait.prompt["scopes"] == ["once"]
    # The engine did suggest a session grant; the row is the one that dropped it.
    asked = decision().ask
    assert asked is not None
    assert asked.grant_pattern == "bash(git *)"
    assert asked.suggested_grant == "session"

    await h.hitl.resolve(
        U1,
        wait.id,
        response=PermissionAnswer(decision="allow", scope="once").as_response(),
    )
    approval = await task
    assert approval.approved and approval.scope == "once"
    assert len(h.grants) == 0


async def test_a_session_answer_on_a_subagents_wait_is_refused(h: Harness) -> None:
    """The backstop, and the answer it leaves behind.

    :meth:`PermissionApprovals.answer` refuses a ``session`` scope whose prompt recorded no
    pattern — a rule that predates T10.3, now load-bearing for delegations. Two things must be
    true about the refusal: the wait survives it (a human who clicked the wrong button can
    still answer, rather than having their question quietly dropped), and nothing is minted.
    """
    row_id = await h.call_row()
    task = asyncio.create_task(
        h.approvals.await_approval(
            ctx=h.ctx(),
            spec=_bash_spec(),
            decision=decision(),
            tool_call_id=row_id,
            remember=False,
        )
    )
    (wait,) = await _one_row(h)
    with pytest.raises(InvalidRequestError) as raised:
        await h.approvals.answer(
            U1, wait.id, response={"decision": "allow"}, scope="session"
        )
    assert raised.value.details["use_instead"] == "scope='once'"
    still = await h.interrupts.get(U1, wait.id)
    assert still is not None and still.status == "pending", (
        "a refused answer must not settle the wait it refused"
    )
    assert len(h.grants) == 0

    await h.hitl.resolve(
        U1,
        wait.id,
        response=PermissionAnswer(decision="allow", scope="once").as_response(),
    )
    assert (await task).approved


async def test_the_wait_span_comes_from_the_row(h: Harness) -> None:
    """``waited_ms`` is the row's elapsed time, not the calling task's.

    The distinction only matters after a restart — and it is the difference between a run
    that gets its human time back and one that dies of ``wall_clock_exceeded`` because the
    answer arrived while no process existed.
    """
    created = h.clock.now()
    settled = created + timedelta(seconds=42)
    assert waited_ms_of(created, settled) == 42_000
    assert waited_ms_of(created, None) == 0
    assert waited_ms_of(settled, created) == 0, (
        "a clock that moved back never adds budget"
    )


async def test_a_settled_wait_is_adopted_not_re_asked(h: Harness) -> None:
    """The crash-recovery read: a resolved interrupt beside the call is the answer, and no
    second wait is opened for it (one row, one event, one question)."""
    row_id = await h.call_row()
    existing = await h.interrupts.create(
        U1,
        RUN_ID,
        type="permission",
        prompt=permission_prompt(ask()).model_dump(),
        timeout_s=60.0,
        tool_call_id=row_id,
    )
    await h.interrupts.settle(
        U1,
        existing.id,
        status="resolved",
        response={"decision": "allow", "scope": "once"},
    )
    approval = await h.approvals.await_approval(
        ctx=h.ctx(), spec=_bash_spec(), decision=decision(), tool_call_id=row_id
    )
    assert approval.approved and approval.scope == "once"
    assert len(await h.rows()) == 1, "a resumed run must not double-ask"


async def test_a_denied_adoption_refuses_with_the_rule_sentence(h: Harness) -> None:
    """A refusal adopted after a restart reads the same as a live refusal: the model gets
    the mechanism and the note, and nothing widens."""
    row_id = await h.call_row()
    existing = await h.interrupts.create(
        U1,
        RUN_ID,
        type="permission",
        prompt=permission_prompt(ask()).model_dump(),
        timeout_s=60.0,
        tool_call_id=row_id,
    )
    await h.interrupts.settle(
        U1, existing.id, status="resolved", response={"decision": "deny"}
    )
    approval = await h.approvals.await_approval(
        ctx=h.ctx(), spec=_bash_spec(), decision=decision(), tool_call_id=row_id
    )
    assert not approval.approved
    assert "declined" in approval.reason and BASH_ASK in approval.reason
    assert "nothing was remembered" in approval.reason


async def test_a_pending_wait_is_re_armed_rather_than_duplicated(h: Harness) -> None:
    """Two asks in one batch, one restart: the unanswered row is *waited on again* — the
    badge must stay one card, and the CAS needs one row to arbitrate."""
    await h.call_row()
    other_id = await h.call_row(call_id="c2")
    existing = await h.interrupts.create(
        U1,
        RUN_ID,
        type="permission",
        prompt=permission_prompt(ask(target="git push")).model_dump(),
        timeout_s=60.0,
        tool_call_id=other_id,
    )
    task = asyncio.create_task(
        h.approvals.await_approval(
            ctx=h.ctx(), spec=_bash_spec(), decision=decision(), tool_call_id=other_id
        )
    )
    rows = await _rows_until(h, 1)
    assert len(rows) == 1, "a second row for one question is two answers"
    await h.hitl.resolve(
        U1, existing.id, response={"decision": "allow", "scope": "once"}
    )
    approval = await task
    assert approval.approved
    assert len(await h.rows()) == 1


async def test_an_expired_wait_is_a_refusal_not_a_timeout_crash(h: Harness) -> None:
    """The wait's own deadline lands the row as ``expired`` and the call is refused with
    words that say nobody answered (§8: an expiry is not an approval)."""
    row_id = await h.call_row()
    approvals = PermissionApprovals(
        hitl=h.hitl,
        interrupts=h.interrupts,
        runs=h.runs,
        grants=h.grants,
        audits=h.audits,
        timeout_s=0.01,
    )
    approval = await approvals.await_approval(
        ctx=h.ctx(), spec=_bash_spec(), decision=decision(), tool_call_id=row_id
    )
    assert not approval.approved and "timed out" in approval.reason
    (wait,) = await h.rows()
    assert wait.status == "expired" and wait.response is None


async def test_an_ask_with_no_prompt_is_a_contract_error(h: Harness) -> None:
    """GateDecision forbids the pairing, so reaching the channel without a prompt means a
    wiring bug — and a bug must surface, not become an empty card nobody reads."""
    row_id = await h.call_row()
    broken = GateDecision(effect="allow", reason="mislabeled")
    with pytest.raises(Exception) as excinfo:
        await h.approvals.await_approval(
            ctx=h.ctx(), spec=_bash_spec(), decision=broken, tool_call_id=row_id
        )
    assert excinfo.type.__name__ in {"ToolContractError", "AttributeError"}


# ---------------------------------------------------------------------------
# the answer side
# ---------------------------------------------------------------------------


async def test_a_session_answer_is_minted_for_the_stored_pattern_only(
    h: Harness,
) -> None:
    """The grant's pattern comes from the row, and its generation from the asking run
    (§13-D4) — a live waiter runs under the snapshot it was born with."""
    row_id = await h.call_row()
    task = asyncio.create_task(
        h.approvals.await_approval(
            ctx=h.ctx(), spec=_bash_spec(), decision=decision(), tool_call_id=row_id
        )
    )
    (wait,) = await _one_row(h)
    result: Resolution = await h.approvals.answer(
        U1, wait.id, response={"decision": "allow"}, scope="session"
    )
    assert result.woke_waiter and not result.needs_resume
    assert result.scope == "session" and result.grant_pattern == "bash(git *)"
    assert result.interrupt.response == {"decision": "allow", "scope": "session"}
    assert h.grants.observed_threads() == 1
    matched = h.grants.match(
        user_id="u1",
        thread_id=THREAD_ID,
        tool_name="bash",
        target="git commit",
        generation=1,
    )
    assert matched is not None and matched.pattern == "bash(git *)", (
        "generation 1 = the run's"
    )
    approval = await task
    assert approval.approved and approval.scope == "session"
    assert await h.audit_actions() == [
        AuditAction.APPROVE.value,
        AuditAction.SESSION_GRANT.value,
    ]


async def test_a_resume_mints_under_the_generation_that_will_answer(
    h: Harness,
) -> None:
    """§13-D4's second branch, and the only place ``current_version`` matters: nobody is
    parked here, so the run about to be rebuilt will read the live generation — minting
    under the row's birth number instead would produce a grant nothing can match."""
    await h.runs.set_status(U1, RUN_ID, "awaiting_input")
    row_id = await h.call_row()
    created = await h.interrupts.create(
        U1,
        RUN_ID,
        type="permission",
        prompt=permission_prompt(ask()).model_dump(),
        timeout_s=60.0,
        tool_call_id=row_id,
    )
    result = await h.approvals.answer(
        U1, created.id, response={"decision": "allow"}, scope="session"
    )
    assert not result.woke_waiter and result.needs_resume
    assert (
        h.grants.match(
            user_id="u1",
            thread_id=THREAD_ID,
            tool_name="bash",
            target="git status",
            generation=LIVE_VERSION,
        )
        is not None
    )
    assert (
        h.grants.match(
            user_id="u1",
            thread_id=THREAD_ID,
            tool_name="bash",
            target="git status",
            generation=1,
        )
        is None
    ), "the birth generation is gone; a grant keyed to it would answer nothing"


async def test_a_refusal_never_mints_and_always_audits(h: Harness) -> None:
    result = await _ask_and_answer(h, decision="deny")
    assert result.scope is None and result.grant_pattern is None
    assert h.grants.observed_threads() == 0
    assert await h.audit_actions() == [AuditAction.DENY.value]


async def test_session_scope_without_a_stored_pattern_is_refused(h: Harness) -> None:
    """The widening attempt, refused before the row is written: an offer the engine did not
    make cannot be honored by a client that asks anyway."""
    result = await _ask_and_answer(
        h, decision="allow", scope="session", prompt=ask(grant_pattern=None)
    )
    assert isinstance(result, InvalidRequestError), result
    assert result.details["use_instead"] == "scope='once'"  # type: ignore[attr-defined]
    (wait,) = await h.rows()
    assert wait.status == "pending", "a refused request changed nothing"
    assert h.grants.observed_threads() == 0


async def test_a_client_supplied_pattern_cannot_widen_the_approval(h: Harness) -> None:
    """§8's risk row, tested as an attack: the request body carries a pattern (and a
    scope-shaped lie), and neither reaches the store — only the row's own does."""
    result = await _ask_and_answer(
        h,
        decision="allow",
        scope="session",
        response_extra={"pattern": "bash", "decision": "allow"},
    )
    assert isinstance(result, InvalidRequestError), result
    (wait,) = await h.rows()
    assert wait.status == "pending"


async def test_a_denial_cannot_carry_a_scope(h: Harness) -> None:
    result = await _ask_and_answer(h, decision="deny", scope="session")
    assert isinstance(result, InvalidRequestError), result


async def test_an_answer_that_disagrees_with_itself_is_refused(h: Harness) -> None:
    """``response.scope`` and the §7 ``scope`` field are two spellings of one intent; a
    request that spells them differently is not resolved by whichever is read first."""
    result = await _ask_and_answer(
        h, decision="allow", scope="once", response_extra={"scope": "session"}
    )
    assert isinstance(result, InvalidRequestError), result


async def test_a_malformed_response_is_an_invalid_request_not_a_500(h: Harness) -> None:
    result = await _ask_and_answer(h, raw_response={"answer": "yes please"})
    assert isinstance(result, InvalidRequestError), result
    assert result.details["field"] == "response"  # type: ignore[attr-defined]


async def test_a_question_interrupt_is_not_resolved_here(h: Harness) -> None:
    """The guard T8.3 had to keep rather than delete.

    One endpoint now serves two kinds, so :class:`app.hitl.answers.InterruptAnswers` is
    what routes an answer — and this direct call deliberately bypasses it. The refusal is
    still load-bearing: minting a session grant from a row that names no ``grant_pattern``
    is §8's self-approval hole, so the permission handler checks its own type instead of
    trusting its caller. Since T8.3 the sentence points at the module that *does* answer a
    question, not at a milestone that will.
    """
    created = await h.interrupts.create(
        U1, RUN_ID, type="question", prompt={"q": "?"}, timeout_s=60.0
    )
    with pytest.raises(InvalidRequestError) as excinfo:
        await h.approvals.answer(U1, created.id, response={"answer": "a"})
    assert excinfo.value.details["lands_with"].endswith("QuestionAsks")  # type: ignore[attr-defined]
    assert excinfo.value.details["interrupt_type"] == "question"  # type: ignore[attr-defined]


async def test_an_unimplemented_kind_still_names_its_milestone(h: Harness) -> None:
    """The other half of the same table: a kind no module owns yet is refused with *when*
    it lands, because "not yet" and "not ever" are different instructions to a caller.

    ``plan_approval`` left this list in T8.4 — it is answered for real over in
    ``test_hitl_plans.py`` — so the case now rides ``elicitation``, which is MCP's client
    side (T11.x) and genuinely has no handler in this service."""
    created = await h.interrupts.create(
        U1, RUN_ID, type="elicitation", prompt={"schema": {}}, timeout_s=60.0
    )
    with pytest.raises(InvalidRequestError) as excinfo:
        await h.approvals.answer(U1, created.id, response={"decision": "allow"})
    assert excinfo.value.details["lands_with"] == "T11.x"  # type: ignore[attr-defined]


async def test_a_foreign_or_answered_wait_answers_as_absent_or_conflict(
    h: Harness,
) -> None:
    """§8.2 on the approval path (a foreign row is *absent*), and §T8.1's absorbing rule
    (an answered wait has a record, not a second answer)."""
    row_id = await h.call_row()
    created = await h.interrupts.create(
        U1,
        RUN_ID,
        type="permission",
        prompt=permission_prompt(ask()).model_dump(),
        timeout_s=60.0,
        tool_call_id=row_id,
    )
    with pytest.raises(NotFoundError):
        await h.approvals.answer(U2, created.id, response={"decision": "allow"})
    # An answered wait is a record: a second request reads the first answer back (see
    # test_a_replay_mints_nothing_and_audits_nothing), while a wait that ended *without*
    # an answer refuses to be answered — an expiry has nothing to wake.
    await h.interrupts.settle(U1, created.id, status="expired")
    with pytest.raises(ConflictError):
        await h.approvals.answer(U1, created.id, response={"decision": "allow"})


async def test_a_replay_mints_nothing_and_audits_nothing(h: Harness) -> None:
    """A double-click is one approval: the second request reports the recorded answer,
    appends no audit row, and does not re-mint — while still telling the caller whether a
    resume is owed (which is how an answered-then-crashed run gets continued by retry)."""
    await h.runs.set_status(U1, RUN_ID, "awaiting_input")
    row_id = await h.call_row()
    created = await h.interrupts.create(
        U1,
        RUN_ID,
        type="permission",
        prompt=permission_prompt(ask()).model_dump(),
        timeout_s=60.0,
        tool_call_id=row_id,
    )
    first = await h.approvals.answer(
        U1, created.id, response={"decision": "allow"}, scope="session"
    )
    second = await h.approvals.answer(
        U1, created.id, response={"decision": "allow"}, scope="session"
    )
    assert first.interrupt.resolved_at == second.interrupt.resolved_at
    assert second.needs_resume and not second.woke_waiter
    assert await h.audit_actions() == [
        AuditAction.APPROVE.value,
        AuditAction.SESSION_GRANT.value,
    ], "a replay is not a second approval"


async def test_an_audit_failure_does_not_lose_the_answer(h: Harness) -> None:
    """The row is the record; a broken audit sink is a log line. Refusing the click would
    tell the user their approval was lost when it plainly was not."""

    class Exploding(AuditRepo):
        async def record(self, *_a: Any, **_k: Any) -> int:
            raise RuntimeError("audit unavailable")

    approvals = PermissionApprovals(
        hitl=h.hitl,
        interrupts=h.interrupts,
        runs=h.runs,
        grants=h.grants,
        audits=Exploding(h.db),
        current_version=lambda: LIVE_VERSION,
    )
    row_id = await h.call_row()
    created = await h.interrupts.create(
        U1,
        RUN_ID,
        type="permission",
        prompt=permission_prompt(ask()).model_dump(),
        timeout_s=60.0,
        tool_call_id=row_id,
    )
    result = await approvals.answer(
        U1, created.id, response={"decision": "allow"}, scope="session"
    )
    assert result.interrupt.status == "resolved"
    assert h.grants.observed_threads() == 1


# ---------------------------------------------------------------------------
# the prompt vocabulary, and the guards that keep it honest
# ---------------------------------------------------------------------------


def test_the_prompt_offers_session_only_when_the_engine_said_so() -> None:
    """``grant_pattern`` alone is not an offer: a pattern that cannot answer the next
    identical call would earn the user a second prompt for the same string."""
    both = permission_prompt(ask())
    assert both.scopes == ["once", "session"]
    once = permission_prompt(ask(grant_pattern=None, suggested_grant="once"))
    assert once.scopes == ["once"] and once.grant_pattern is None


def test_a_long_target_is_summarised_not_silently_cut() -> None:
    """§13-D6's sibling rule: the card may be short, but it must say it is short, and the
    pattern grammar still ran on the full string."""
    long_target = "git log " + "x" * (PROMPT_TARGET_MAX_CHARS + 500)
    prompt = permission_prompt(ask(target=long_target))
    assert prompt.target is not None
    assert prompt.target.endswith("more characters; the whole call is in the trace]")
    assert len(prompt.target) < len(long_target)
    assert display_target(None) is None
    assert display_target("short") == "short"


def test_an_answer_records_exactly_what_it_means() -> None:
    """The response is the durable scope: a denial carries nothing that could be read as a
    remembered grant, and an approval without a scope is ``once`` by definition."""
    assert PermissionAnswer(decision="deny", scope="session").as_response() == {
        "decision": "deny"
    }
    assert PermissionAnswer(decision="allow").as_response() == {
        "decision": "allow",
        "scope": "once",
    }


def test_the_vocabulary_this_module_restates_matches_the_repo() -> None:
    """``PERMISSION_INTERRUPT`` is a restatement (this package may not import ``app.db``
    constants into a wire model), so it is pinned rather than trusted — the same
    discipline as the event-payload literals in ``test_db_interrupts``."""
    assert "permission" in INTERRUPT_TYPES
    from app.hitl.permission import PERMISSION_INTERRUPT

    assert PERMISSION_INTERRUPT == "permission"
    assert set(PermissionPrompt.model_fields) == {
        "tool",
        "kind",
        "target",
        "mode",
        "reason",
        "grant_pattern",
        "scopes",
    }
    assert set(PermissionAnswer.model_fields) == {"decision", "scope"}


def test_the_prompt_carries_no_configuration_identity() -> None:
    """§13-D6, at the type level: the seam has no field that could hold a file name or a
    line number, so a leak needs a new field — which is a diff someone reviews."""
    import dataclasses

    assert {f.name for f in dataclasses.fields(PermissionAsk)} == {
        "tool",
        "kind",
        "target",
        "mode",
        "reason",
        "grant_pattern",
        "suggested_grant",
    }
    assert (
        set(PermissionPrompt.model_fields) & {"rule_source", "file", "path", "line"}
        == set()
    )


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _bash_spec() -> Any:
    return builtin_spec(
        "bash", description="shell", kind=ToolKind.EXEC, handler=None, destructive=True
    )


async def _one_row(h: Harness) -> list[Any]:
    """The first (and here only) wait, once the raising task has got that far.

    Polled rather than yielded once: the row is written through the database's writer
    thread, so a single ``sleep(0)`` reaches the assertion before the commit does — a race
    in the test, not in M8."""
    return await _rows_until(h, 1)


async def _rows_until(h: Harness, wanted: int) -> list[Any]:
    deadline = asyncio.get_running_loop().time() + 5.0
    while True:
        rows = await h.rows()
        if len(rows) >= wanted:
            return rows
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"only {len(rows)} interrupt rows, wanted {wanted}")
        await asyncio.sleep(0.01)


async def _run_status(h: Harness) -> str:
    row = await h.runs.get(U1, RUN_ID)
    assert row is not None
    return row.status


async def _ask_and_answer(
    h: Harness,
    *,
    decision: str = "allow",
    scope: str | None = None,
    prompt: PermissionAsk | None = None,
    response_extra: Mapping[str, Any] | None = None,
    raw_response: Mapping[str, Any] | None = None,
) -> Any:
    """Open a wait the way the run side would, then answer it — returning either the
    :class:`Resolution` or the exception the request raised, because most cases here are
    about the refusal."""
    row_id = await h.call_row()
    created = await h.interrupts.create(
        U1,
        RUN_ID,
        type="permission",
        prompt=permission_prompt(prompt or ask()).model_dump(),
        timeout_s=60.0,
        tool_call_id=row_id,
    )
    response: dict[str, Any] = dict(raw_response or {"decision": decision})
    response.update(dict(response_extra or {}))
    try:
        return await h.approvals.answer(
            U1,
            created.id,
            response=response,
            scope=scope,  # type: ignore[arg-type]
        )
    except (InvalidRequestError, ConflictError, NotFoundError) as exc:
        return exc


# ---------------------------------------------------------------------------
# the branches a happy path cannot reach
# ---------------------------------------------------------------------------


async def test_an_adopted_cancellation_is_never_read_as_an_approval(h: Harness) -> None:
    """A wait that ended because the run stopped caring is a refusal with words that say
    so. Reaching this branch means a cancel raced the resume, and the only safe reading of
    a cancelled row is "nobody said yes"."""
    row_id = await h.call_row()
    created = await h.interrupts.create(
        U1,
        RUN_ID,
        type="permission",
        prompt=permission_prompt(ask()).model_dump(),
        timeout_s=60.0,
        tool_call_id=row_id,
    )
    await h.interrupts.settle(U1, created.id, status="cancelled")
    approval = await h.approvals.await_approval(
        ctx=h.ctx(), spec=_bash_spec(), decision=decision(), tool_call_id=row_id
    )
    assert not approval.approved and "cancelled" in approval.reason


async def test_an_unreadable_prompt_degrades_the_offer_not_the_answer(
    h: Harness,
) -> None:
    """A row whose prompt this build cannot parse is still a real question the user
    answered — so it settles; what degrades is the *scope*, because a session answer needs
    a pattern from the prompt and there is none to read."""
    row_id = await h.call_row()
    created = await h.interrupts.create(
        U1,
        RUN_ID,
        type="permission",
        prompt={"question": "not a permission prompt"},
        timeout_s=60.0,
        tool_call_id=row_id,
    )
    with pytest.raises(InvalidRequestError) as refused:
        await h.approvals.answer(
            U1, created.id, response={"decision": "allow"}, scope="session"
        )
    assert refused.value.details["use_instead"] == "scope='once'"
    once = await h.approvals.answer(U1, created.id, response={"decision": "allow"})
    assert once.scope == "once" and once.grant_pattern is None


async def test_a_corrupt_answer_is_a_contract_error_not_a_silent_denial(
    h: Harness,
) -> None:
    """A row that settled ``resolved`` with an unreadable response is a broken record:
    reading it as "denied" would silently drop somebody's yes, so the channel refuses."""
    row_id = await h.call_row()
    created = await h.interrupts.create(
        U1,
        RUN_ID,
        type="permission",
        prompt=permission_prompt(ask()).model_dump(),
        timeout_s=60.0,
        tool_call_id=row_id,
    )
    # A resolved row needs a response, so corrupt it after settling.
    await h.interrupts.settle(
        U1, created.id, status="resolved", response={"decision": "allow"}
    )
    await h.db.write(
        lambda conn: conn.execute(
            "UPDATE interrupt SET response_json = ? WHERE id = ?",
            ('{"decision": "maybe"}', created.id),
        )
    )
    from app.tools.base import ToolContractError

    with pytest.raises(ToolContractError):
        await h.approvals.await_approval(
            ctx=h.ctx(), spec=_bash_spec(), decision=decision(), tool_call_id=row_id
        )


async def test_a_grant_needs_the_run_it_belongs_to(h: Harness) -> None:
    """The race-only guard, called directly because no reachable request can produce it:
    an interrupt's ownership *is* its run row, so the run can only be gone if it was
    deleted between the two reads — and a grant keyed to a thread nobody owns is the
    widening this module exists to prevent, so it is refused as absent (§8.2)."""
    from app.hitl.permission import (
        NotFoundError as _NotFound,  # same class, named locally
    )

    with pytest.raises(_NotFound):
        h.approvals._remember(U1, run=None, pattern="bash(git *)", woke_waiter=False)


async def test_session_scope_needs_a_store_and_a_run(h: Harness) -> None:
    """Two guards on the only write this module makes: no store means nothing can be
    remembered (refused by name, never silently downgraded), and no run row means no
    thread to scope a grant to."""
    row_id = await h.call_row()
    created = await h.interrupts.create(
        U1,
        RUN_ID,
        type="permission",
        prompt=permission_prompt(ask()).model_dump(),
        timeout_s=60.0,
        tool_call_id=row_id,
    )
    without_store = PermissionApprovals(
        hitl=h.hitl, interrupts=h.interrupts, runs=h.runs, grants=None
    )
    with pytest.raises(InvalidRequestError):
        await without_store.answer(
            U1, created.id, response={"decision": "allow"}, scope="session"
        )

    # And the run row gone: ownership of a wait rides the run JOIN, so the interrupt is no
    # longer this caller's to answer.
    await h.db.write(lambda conn: conn.execute("DELETE FROM run WHERE id = 'r1'"))
    with pytest.raises(NotFoundError):
        await h.approvals.answer(
            U1, created.id, response={"decision": "allow"}, scope="session"
        )


async def test_a_pattern_without_an_offer_is_not_answerable_into_a_grant(
    h: Harness,
) -> None:
    """The second lock, forced with a row production would never write: the prompt records
    a pattern but showed only ``once``. Answering ``session`` there would remember a scope
    the user was never offered, which is the same widening as a client-supplied pattern —
    reached from the other side."""
    row_id = await h.call_row()
    created = await h.interrupts.create(
        U1,
        RUN_ID,
        type="permission",
        prompt={**permission_prompt(ask()).model_dump(), "scopes": ["once"]},
        timeout_s=60.0,
        tool_call_id=row_id,
    )
    with pytest.raises(InvalidRequestError) as refused:
        await h.approvals.answer(
            U1, created.id, response={"decision": "allow"}, scope="session"
        )
    assert refused.value.details["use_instead"] == "scope='once'"
    assert h.grants.observed_threads() == 0
    once = await h.approvals.answer(U1, created.id, response={"decision": "allow"})
    assert once.scope == "once" and once.grant_pattern is None


__all__ = []
