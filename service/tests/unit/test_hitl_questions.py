"""The ``question`` interrupt kind, both sides of the wait (docs/plan.md T8.3).

T8.2's permission suite, retargeted at the kind whose wait lives in a tool handler. What
this file is actually guarding, in rough order of how much it costs to get wrong:

* **the row is the authority on what was offered** —
  :func:`app.hitl.questions.checked_answer` validates an answer against the stored prompt,
  never against the request's claim (§8's self-approval discipline, applied to labels);
* **a resumed run does not ask twice** — the three-entry adoption in
  :meth:`app.hitl.questions.QuestionAsks.ask` (none / settled / still pending) is what keeps
  "answered while the process was dead" and "re-armed after a restart" from becoming two
  badges for one question;
* **a wait that ended without an answer is not an answer** — ``expired`` reports the window
  and a ``cancelled`` row propagates the cancellation instead of inventing a reply
  (invariant #3);
* **nothing is remembered** — a question mints no grant and writes no audit row, which is a
  decision (:mod:`app.hitl.questions`' docstring) and therefore asserted, not assumed;
* the shapes themselves: :class:`app.hitl.prompts.QuestionPrompt` bounds what a row may
  hold, :class:`app.hitl.prompts.QuestionAnswer` what a client may send.

The harness is the real stores over a migrated database (the ``test_hitl_permission``
pattern), with the mechanism's clock faked so the human span is a number a test picks.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from tool_helpers import make_snapshot, tools_config

from app.core.clock import FakeClock, use_clock
from app.core.errors import ConflictError, InvalidRequestError, NotFoundError
from app.core.principal import Principal
from app.db.interrupts import INTERRUPT_TYPES, InterruptRepo
from app.db.migrate import migrate_database
from app.db.runs import RunRepo
from app.db.sqlite import SqliteDatabase, open_connection
from app.db.tool_calls import ToolCallRepo
from app.hitl.answers import InterruptAnswers
from app.hitl.interrupts import InterruptService
from app.hitl.permission import PermissionApprovals
from app.hitl.prompts import (
    QuestionAnswer,
    QuestionItem,
    QuestionOption,
    QuestionPrompt,
    question_prompt,
)
from app.hitl.questions import (
    QUESTION_INTERRUPT,
    QuestionAnswerError,
    QuestionAsks,
    checked_answer,
)
from app.permissions.grants import SessionGrantStore
from app.tools.base import ToolContext, ToolLimits
from app.tools.builtin.ask import (
    AskOption,
    AskQuestion,
    AskUserArgs,
    QuestionReplies,
    QuestionReply,
)
from app.workspace.paths import WorkspacePaths

pytestmark = pytest.mark.anyio

U1 = Principal("u1")
U2 = Principal("u2")
TS = "2026-01-01T00:00:00+00:00"
RUN_ID = "r1"
THREAD_ID = "t1"

#: Two questions, one single-select and one multi-select, so every rule
#: :func:`checked_answer` enforces has a case that can distinguish it from its neighbour.
PROMPT = QuestionPrompt(
    questions=[
        QuestionItem(
            question="Which date library?",
            header="Choice",
            options=[
                QuestionOption(label="date-fns", description="tree-shakable"),
                QuestionOption(label="dayjs"),
            ],
        ),
        QuestionItem(
            question="Which surfaces need it?",
            options=[
                QuestionOption(label="api"),
                QuestionOption(label="cli"),
                QuestionOption(label="docs"),
            ],
            multi_select=True,
        ),
    ]
)


def args(*, questions: int = 2) -> AskUserArgs:
    """Validated ``ask_user`` arguments whose prompt is :data:`PROMPT` (or its first *n*)."""
    items = [
        AskQuestion(
            question=question.question,
            header=question.header,
            options=[
                AskOption(label=o.label, description=o.description)
                for o in question.options
            ],
            multi_select=question.multi_select,
        )
        for question in PROMPT.questions[:questions]
    ]
    return AskUserArgs(questions=items)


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
    """Both channels behind one answer façade, plus the knobs a case needs."""

    def __init__(self, db: SqliteDatabase, clock: FakeClock) -> None:
        self.db = db
        self.clock = clock
        self.interrupts = InterruptRepo(db)
        self.runs = RunRepo(db)
        self.tool_calls = ToolCallRepo(db)
        self.grants = SessionGrantStore()
        self.hitl = InterruptService(self.interrupts, self.runs)
        # The two channels share one mechanism object, exactly as ``app.main`` wires them:
        # a second InterruptService would be a second waiter registry (ADR-014).
        self.approvals = PermissionApprovals(
            hitl=self.hitl,
            interrupts=self.interrupts,
            runs=self.runs,
            grants=self.grants,
        )
        self.questions = QuestionAsks(
            hitl=self.hitl,
            interrupts=self.interrupts,
            runs=self.runs,
        )
        self.answers = InterruptAnswers(
            interrupts=self.interrupts,
            permission=self.approvals,
            questions=self.questions,
        )

    async def call_row(self, *, call_id: str = "c1") -> int:
        """A registered (``pending``) ``ask_user`` row — the key the wait hangs on."""
        return await self.tool_calls.start(
            U1,
            RUN_ID,
            call_id=call_id,
            tool_name="ask_user",
            namespace="builtin",
            kind="interactive",
        )

    def ctx(self) -> ToolContext:
        return ToolContext(
            principal=U1,
            thread_id=THREAD_ID,
            run_id=RUN_ID,
            call_id="c1",
            workspace=WorkspacePaths(user_id="u1", root=self.db.path.parent),
            limits=ToolLimits(timeout_s=5.0, max_result_bytes=4096),
            snapshot=make_snapshot(tools=tools_config({})),
            clock=self.clock,
            questions=self.questions,
        )

    def ask(self, tool_call_id: int | None = 7) -> Any:
        """Start the wait in a task and return the task (the row appears once it runs)."""
        return asyncio.create_task(
            self.questions.ask(ctx=self.ctx(), tool_call_id=tool_call_id, args=args())
        )

    async def pending_until(self, wanted: int = 1) -> list[Any]:
        """The pending waits, once the raising task has got that far.

        Polled rather than yielded once (:mod:`test_hitl_permission`'s reason, unchanged):
        the row is written through the database's writer thread, so a single ``sleep(0)``
        reaches the assertion before the commit does — a race in the test, not in M8.
        """
        deadline = asyncio.get_running_loop().time() + 5.0
        while True:
            rows = await self.pending()
            if len(rows) >= wanted:
                return rows
            if asyncio.get_running_loop().time() > deadline:
                raise AssertionError(
                    f"only {len(rows)} pending interrupts, wanted {wanted}"
                )
            await asyncio.sleep(0.01)

    async def rows(self) -> list[Any]:
        return await self.interrupts.list(U1)

    async def pending(self) -> list[Any]:
        return [row for row in await self.rows() if row.status == "pending"]

    async def run_status(self) -> str:
        run = await self.runs.get(U1, RUN_ID)
        assert run is not None
        return run.status

    async def audit_rows(self) -> list[str]:
        return await self.db.read(
            lambda conn: [
                str(r[0]) for r in conn.execute("SELECT action FROM audit_log")
            ]
        )


@pytest.fixture
async def h(db: SqliteDatabase) -> AsyncIterator[Harness]:
    clock = FakeClock(start=datetime(2026, 1, 1, tzinfo=UTC))
    with use_clock(clock):
        harness = Harness(db, clock)
        yield harness


def reply(index: int, *, selected: list[str] | None = None, other: str | None = None):
    """One answer entry, spelled the way a client would send it."""
    item: dict[str, Any] = {"index": index}
    if selected:
        item["selected"] = selected
    if other:
        item["other"] = other
    return item


def answered(*items: dict[str, Any]) -> dict[str, Any]:
    return {"answers": list(items)}


# ---------------------------------------------------------------------------
# the run side
# ---------------------------------------------------------------------------


async def test_an_ask_parks_the_run_on_a_question_row(h: Harness) -> None:
    """The wait is the row: pending, typed, linked to the call, run ``awaiting_input``."""
    task = h.ask(tool_call_id=await h.call_row())
    await asyncio.sleep(0)
    (row,) = await h.pending_until()
    assert row.type == QUESTION_INTERRUPT and row.tool_call_id is not None
    assert QuestionPrompt.model_validate(row.prompt) == PROMPT
    assert await h.run_status() == "awaiting_input"

    answer = await h.answers.answer(
        U1,
        row.id,
        response=answered(
            reply(0, selected=["date-fns"]), reply(1, selected=["api", "docs"])
        ),
    )
    replies = await task
    assert answer.woke_waiter and not answer.needs_resume
    assert answer.scope is None and answer.grant_pattern is None
    assert replies.status == "answered"
    assert [(r.index, r.selected, r.other) for r in replies.replies] == [
        (0, ("date-fns",), None),
        (1, ("api", "docs"), None),
    ]
    # The human's time is the row's span, which is what the dispatcher refunds to the run.
    assert replies.waited_ms >= 0
    assert await h.run_status() == "running"


async def test_answering_a_question_remembers_and_audits_nothing(h: Harness) -> None:
    """The deliberate difference from an approval (module docstring): the effect of a
    question answer is *information*, so there is no grant to mint and — since the row
    already carries ``resolver_user_id``/``resolved_at`` — no audit action that would say
    anything the row does not."""
    task = h.ask(tool_call_id=await h.call_row())
    (row,) = await h.pending_until()
    await h.answers.answer(
        U1, row.id, response=answered(reply(0, selected=["dayjs"]), reply(1))
    )
    replies = await task
    assert [(r.index, r.selected) for r in replies.replies] == [
        (0, ("dayjs",)),
        (1, ()),
    ]
    assert len(h.grants) == 0, "a question answer must not mint a session grant"
    assert await h.audit_rows() == []


async def test_a_skipped_question_is_a_decline_not_an_agreement(h: Harness) -> None:
    """Every question answered empty is a legal answer — the human chose not to say — and
    the tool must be able to tell that apart from never having asked."""
    task = h.ask(tool_call_id=await h.call_row())
    (row,) = await h.pending_until()
    await h.answers.answer(U1, row.id, response=answered(reply(0), reply(1)))
    replies = await task
    assert all(reply_.empty for reply_ in replies.replies)


async def test_an_expired_wait_is_not_an_answer(h: Harness) -> None:
    """The mechanism's own deadline firing produces ``expired`` with no replies, which the
    tool turns into a readable failure rather than an invented answer."""
    h.questions = QuestionAsks(
        hitl=h.hitl, interrupts=h.interrupts, runs=h.runs, timeout_s=0.02
    )
    h.answers = InterruptAnswers(
        interrupts=h.interrupts, permission=h.approvals, questions=h.questions
    )
    task = h.ask(tool_call_id=await h.call_row())
    replies = await task
    assert replies.status == "expired"
    assert replies.replies == ()
    assert replies.waited_ms >= 0
    (row,) = await h.rows()
    assert row.status == "expired" and row.response is None
    assert await h.run_status() == "running"


async def test_a_cancelled_row_adopts_as_a_cancellation(h: Harness) -> None:
    """An adopted ``cancelled`` wait propagates the cancellation instead of returning a
    result — a run that stopped caring about its question must not be told the human
    answered it, and must not be resumed to find out."""
    row_id = await h.call_row()
    created = await h.interrupts.create(
        U1,
        RUN_ID,
        type=QUESTION_INTERRUPT,
        prompt=PROMPT.model_dump(),
        timeout_s=60.0,
        tool_call_id=row_id,
    )
    await h.interrupts.settle(U1, created.id, status="cancelled")
    with pytest.raises(asyncio.CancelledError):
        await h.questions.ask(ctx=h.ctx(), tool_call_id=row_id, args=args())


async def test_a_resumed_run_adopts_the_answered_row_and_asks_once(h: Harness) -> None:
    """T8.3's cross-restart shape: the answer landed while no process held the question, so
    the row — not a resurrected future — is the authority, and no second row appears."""
    row_id = await h.call_row()
    created = await h.interrupts.create(
        U1,
        RUN_ID,
        type=QUESTION_INTERRUPT,
        prompt=PROMPT.model_dump(),
        timeout_s=60.0,
        tool_call_id=row_id,
    )
    await h.interrupts.settle(
        U1,
        created.id,
        status="resolved",
        response=answered(
            reply(0, selected=["date-fns"]), reply(1, other="all of them")
        ),
    )
    replies = await h.questions.ask(ctx=h.ctx(), tool_call_id=row_id, args=args())
    assert replies.status == "answered"
    assert replies.replies[0].selected == ("date-fns",)
    assert replies.replies[1].other == "all of them"
    assert len(await h.rows()) == 1, (
        "adopting an answer must not ask the question again"
    )


async def test_a_still_pending_row_is_rearmed_not_reasked(h: Harness) -> None:
    """The re-entry, from the side a restart leaves behind.

    A pending row with no waiter in this process is exactly what a resumed run finds: the
    question was raised by a task that died. The channel must **block on that row**
    (:meth:`app.hitl.interrupts.InterruptService.await_open`) rather than raise a second one
    — two rows would be two badges for one decision, and the ``settle`` CAS would have
    nothing to arbitrate between. The countdown also comes from the row's own
    ``timeout_at``, so a restart cannot lengthen a wait that was already halfway through.
    """
    row_id = await h.call_row()
    created = await h.interrupts.create(
        U1,
        RUN_ID,
        type=QUESTION_INTERRUPT,
        prompt=PROMPT.model_dump(),
        timeout_s=60.0,
        tool_call_id=row_id,
    )
    assert not h.hitl.has_waiter(created.id), (
        "the premise: a row nobody here is waiting on"
    )

    task = h.ask(row_id)
    # Polled on the waiter, not on the row: this row was already pending (that is the
    # premise), so "a row exists" says nothing about whether the re-arm has happened.
    for _ in range(500):
        if h.hitl.has_waiter(created.id):
            break
        await asyncio.sleep(0.01)
    assert h.hitl.has_waiter(created.id), (
        "re-arming registered no waiter on the open row"
    )
    await h.answers.answer(
        U1, created.id, response=answered(reply(0, selected=["dayjs"]), reply(1))
    )
    replies = await task
    assert replies.status == "answered"
    assert replies.replies[0].selected == ("dayjs",)
    assert len(await h.rows()) == 1, "re-arming a wait must not open a second one"


async def test_no_tool_call_row_still_asks(h: Harness) -> None:
    """``tool_call_id=None`` is a caller that has no audit row to hang on (a script, a
    future CLI): the question is real, and it simply records no link."""
    task = h.ask(tool_call_id=None)
    await asyncio.sleep(0)
    (row,) = await h.pending_until()
    assert row.tool_call_id is None
    await h.answers.answer(
        U1, row.id, response=answered(reply(0, selected=["date-fns"]), reply(1))
    )
    assert (await task).status == "answered"


# ---------------------------------------------------------------------------
# the answer side
# ---------------------------------------------------------------------------


async def test_a_label_the_question_never_offered_is_refused(h: Harness) -> None:
    """The row is the authority on what was offered. Accepting an invented label would put
    words in the human's mouth that no dialog showed them — the same class of error as
    accepting a client-supplied ``grant_pattern`` for an approval."""
    task = h.ask(tool_call_id=await h.call_row())
    (row,) = await h.pending_until()
    with pytest.raises(InvalidRequestError) as excinfo:
        await h.answers.answer(
            U1, row.id, response=answered(reply(0, selected=["moment"]), reply(1))
        )
    assert "was not one of question 0's options" in str(excinfo.value)
    # The refusal left the wait open: the human can still answer it correctly.
    assert [r.id for r in await h.pending()] == [row.id]
    await h.answers.answer(
        U1, row.id, response=answered(reply(0, selected=["date-fns"]), reply(1))
    )
    assert (await task).status == "answered"


async def test_a_single_select_question_takes_one_answer(h: Harness) -> None:
    task = h.ask(tool_call_id=await h.call_row())
    (row,) = await h.pending_until()
    with pytest.raises(InvalidRequestError):
        await h.answers.answer(
            U1,
            row.id,
            response=answered(
                reply(0, selected=["date-fns", "dayjs"]), reply(1, selected=["api"])
            ),
        )
    await h.answers.answer(
        U1, row.id, response=answered(reply(0, selected=["dayjs"]), reply(1))
    )
    assert (await task).status == "answered"


async def test_every_question_is_answered_or_declined_explicitly(h: Harness) -> None:
    """A missing index is not a decline: it is an answer the tool has no slot for, and a
    partial answer would silently turn "you did not ask me that" into ``(no answer)``."""
    task = h.ask(tool_call_id=await h.call_row())
    (row,) = await h.pending_until()
    for body in (
        answered(reply(0, selected=["date-fns"])),
        answered(reply(0, selected=["date-fns"]), reply(0, selected=["dayjs"])),
        answered(reply(0, selected=["date-fns"]), reply(2)),
    ):
        with pytest.raises(InvalidRequestError):
            await h.answers.answer(U1, row.id, response=body)
    await h.answers.answer(
        U1, row.id, response=answered(reply(0, selected=["date-fns"]), reply(1))
    )
    assert (await task).status == "answered"


async def test_scope_belongs_to_an_approval_not_an_answer(h: Harness) -> None:
    """``scope`` describes how long a *permission* lasts. A question has nothing to
    remember, so the field is refused by name rather than dropped — §13-D6's three-tier
    rule has no third meaning here."""
    task = h.ask(tool_call_id=await h.call_row())
    (row,) = await h.pending_until()
    with pytest.raises(InvalidRequestError) as excinfo:
        await h.answers.answer(
            U1,
            row.id,
            response=answered(reply(0, selected=["date-fns"]), reply(1)),
            scope="session",
        )
    assert excinfo.value.details["field"] == "scope"  # type: ignore[attr-defined]
    await h.answers.answer(
        U1, row.id, response=answered(reply(0, selected=["date-fns"]), reply(1))
    )
    assert (await task).status == "answered"


async def test_a_malformed_answer_is_a_400_naming_the_field(h: Harness) -> None:
    task = h.ask(tool_call_id=await h.call_row())
    (row,) = await h.pending_until()
    with pytest.raises(InvalidRequestError) as excinfo:
        await h.answers.answer(U1, row.id, response={"answer": "date-fns"})
    assert excinfo.value.details["field"] == "response"  # type: ignore[attr-defined]
    await h.answers.answer(
        U1, row.id, response=answered(reply(0, selected=["date-fns"]), reply(1))
    )
    assert (await task).status == "answered"


async def test_a_question_is_not_answered_as_an_approval(h: Harness) -> None:
    """The façade reads the **row's** type, not the payload's shape: a permission-shaped
    answer to a question row is a 400 naming the kind it hit, which is what stops the
    endpoint from honoring a document nobody wrote."""
    task = h.ask(tool_call_id=await h.call_row())
    (row,) = await h.pending_until()
    with pytest.raises(InvalidRequestError):
        await h.answers.answer(U1, row.id, response={"decision": "allow"})
    await h.answers.answer(
        U1, row.id, response=answered(reply(0, selected=["date-fns"]), reply(1))
    )
    assert (await task).status == "answered"


async def test_another_users_question_is_absent_on_the_handler_too(h: Harness) -> None:
    """§8.2 asserted twice on purpose. The façade's pre-read returning 404 and the handler's
    own returning 404 are the same *user-visible* answer (a foreign wait does not exist) but
    two different code paths, and only the second is what a future caller — a script, a CLI —
    hits if it reaches ``QuestionAsks`` directly."""
    task = h.ask(tool_call_id=await h.call_row())
    (row,) = await h.pending_until()
    with pytest.raises(NotFoundError):
        await h.questions.answer(
            U2, row.id, response=answered(reply(0, selected=["date-fns"]), reply(1))
        )
    await h.answers.answer(
        U1, row.id, response=answered(reply(0, selected=["date-fns"]), reply(1))
    )
    assert (await task).status == "answered"


async def test_a_permission_row_is_not_answered_by_the_question_handler(
    h: Harness,
) -> None:
    """The mirror of the guard above: dispatch is the façade's job, and each handler checks
    its own kind so a mis-wired caller fails loudly instead of writing an answer into a row
    whose prompt it cannot read."""
    created = await h.interrupts.create(
        U1,
        RUN_ID,
        type="permission",
        prompt={"tool": "bash", "kind": "exec", "mode": "default", "reason": "r"},
        timeout_s=60.0,
    )
    with pytest.raises(InvalidRequestError) as excinfo:
        await h.questions.answer(
            U1, created.id, response=answered(reply(0, selected=["date-fns"]))
        )
    assert excinfo.value.details["interrupt_type"] == "permission"  # type: ignore[attr-defined]
    assert excinfo.value.details["lands_with"].endswith("PermissionApprovals")  # type: ignore[attr-defined]


async def test_a_build_without_the_question_channel_refuses_by_name(
    h: Harness,
) -> None:
    """``questions=None`` on the façade is a real assembly posture (a harness that wires only
    approvals), and the answer must be a named refusal rather than a fall-through to the
    permission handler — which would mint a grant from a row that names no pattern."""
    created = await h.interrupts.create(
        U1, RUN_ID, type=QUESTION_INTERRUPT, prompt=PROMPT.model_dump(), timeout_s=60.0
    )
    bare = InterruptAnswers(interrupts=h.interrupts, permission=h.approvals)
    with pytest.raises(InvalidRequestError) as excinfo:
        await bare.answer(
            U1, created.id, response=answered(reply(0, selected=["date-fns"]))
        )
    assert excinfo.value.details["reason"] == "no QuestionAsks channel was wired"  # type: ignore[attr-defined]


def test_the_replies_value_refuses_incoherent_reports() -> None:
    """The seam type between the channel and the tool is a contract, and the three pairings
    that would make a tool say something the row does not are refused at construction."""
    with pytest.raises(ValueError):
        QuestionReplies(status="answered", replies=())
    with pytest.raises(ValueError):
        QuestionReplies(status="expired", replies=(QuestionReply(index=0),))
    with pytest.raises(ValueError):
        QuestionReplies(
            status="answered", replies=(QuestionReply(index=0),), waited_ms=-1
        )


async def test_an_unwired_channel_refuses_by_name(h: Harness) -> None:
    # This questions harness wires permission + question but NOT the elicitation
    # channel (the T11.4 handler). A row of a kind whose handler is absent is
    # refused by name with the reason, never silently answered by a stranger —
    # the same posture as a plan_approval row against a harness without plans.
    created = await h.interrupts.create(
        U1, RUN_ID, type="elicitation", prompt={"schema": {}}, timeout_s=60.0
    )
    with pytest.raises(InvalidRequestError) as excinfo:
        await h.answers.answer(U1, created.id, response={"action": "decline"})
    details = excinfo.value.details  # type: ignore[attr-defined]
    assert details["interrupt_type"] == "elicitation"
    assert details["reason"] == "no Elicitations channel was wired"


async def test_a_question_is_not_answered_by_the_approval_handler(h: Harness) -> None:
    """Defense in depth on the same fact (:class:`app.hitl.answers.InterruptAnswers` normally
    routes this correctly): a question row cannot mint a grant, because it names no
    pattern."""
    created = await h.interrupts.create(
        U1, RUN_ID, type=QUESTION_INTERRUPT, prompt=PROMPT.model_dump(), timeout_s=60.0
    )
    with pytest.raises(InvalidRequestError):
        await h.approvals.answer(U1, created.id, response={"decision": "allow"})


async def test_a_replayed_answer_is_the_first_one(h: Harness) -> None:
    """幂等, row-level: the second request reads back the answer of record and wakes nobody
    twice."""
    task = h.ask(tool_call_id=await h.call_row())
    (row,) = await h.pending_until()
    first = answered(reply(0, selected=["date-fns"]), reply(1, selected=["cli"]))
    again = answered(reply(0, selected=["dayjs"]), reply(1, selected=["docs"]))
    await h.answers.answer(U1, row.id, response=first)
    await task
    result = await h.answers.answer(U1, row.id, response=again)
    assert (
        result.interrupt.response == QuestionAnswer.model_validate(first).as_response()
    )


async def test_answering_a_wait_that_already_ended_conflicts(h: Harness) -> None:
    row_id = await h.call_row()
    created = await h.interrupts.create(
        U1,
        RUN_ID,
        type=QUESTION_INTERRUPT,
        prompt=PROMPT.model_dump(),
        timeout_s=60.0,
        tool_call_id=row_id,
    )
    await h.interrupts.settle(U1, created.id, status="expired")
    with pytest.raises(ConflictError):
        await h.answers.answer(
            U1, created.id, response=answered(reply(0, selected=["date-fns"]), reply(1))
        )


async def test_another_users_question_reads_as_absent(h: Harness) -> None:
    """§8.2 on the answer path: ownership is the run JOIN, so a foreign answerer cannot
    learn that someone's question exists."""
    task = h.ask(tool_call_id=await h.call_row())
    (row,) = await h.pending_until()
    with pytest.raises(NotFoundError):
        await h.answers.answer(U2, row.id, response=answered(reply(0), reply(1)))
    await h.answers.answer(
        U1, row.id, response=answered(reply(0, selected=["date-fns"]), reply(1))
    )
    assert (await task).status == "answered"


async def test_an_unreadable_prompt_still_accepts_the_human_decision(
    h: Harness,
) -> None:
    """The row's prompt cannot be read (a hand-inserted row, a shape from a build that no
    longer exists) — and refusing to answer such a wait would strand a run for its whole
    timeout over a bookkeeping problem. The label check degrades, the decision does not."""
    row_id = await h.call_row()
    created = await h.interrupts.create(
        U1,
        RUN_ID,
        type=QUESTION_INTERRUPT,
        prompt={"q": "not a question prompt"},
        timeout_s=60.0,
        tool_call_id=row_id,
    )
    result = await h.answers.answer(
        U1, created.id, response=answered(reply(0, selected=["anything at all"]))
    )
    assert result.interrupt.status == "resolved"
    # …and the tool's side of that row is a contract error, not a silent empty answer:
    # :func:`app.hitl.questions._replies` refuses to render a response it cannot read,
    # while this one is readable and simply unverifiable.
    replies = await h.questions.ask(
        ctx=h.ctx(), tool_call_id=row_id, args=args(questions=1)
    )
    assert replies.replies[0].selected == ("anything at all",)


async def test_a_corrupt_answer_of_record_raises_instead_of_vanishing(
    h: Harness,
) -> None:
    """A row that settled ``resolved`` with an unreadable response is a broken record.
    Reading it as "the human said nothing" would silently drop their reply, so the adoption
    path raises: the dispatcher turns that into a ``failed`` row naming the cause."""
    row_id = await h.call_row()
    created = await h.interrupts.create(
        U1,
        RUN_ID,
        type=QUESTION_INTERRUPT,
        prompt=PROMPT.model_dump(),
        timeout_s=60.0,
        tool_call_id=row_id,
    )
    await h.interrupts.settle(U1, created.id, status="resolved", response={"nope": 1})
    from app.tools.base import ToolContractError

    with pytest.raises(ToolContractError):
        await h.questions.ask(ctx=h.ctx(), tool_call_id=row_id, args=args())


# ---------------------------------------------------------------------------
# the shapes, and the pins
# ---------------------------------------------------------------------------


def test_the_question_type_is_pinned_to_the_repo_vocabulary() -> None:
    """A guard, not a demo: the row's CHECK set and this module's constant are one fact."""
    assert QUESTION_INTERRUPT in INTERRUPT_TYPES


def test_the_prompt_projection_adds_only_allow_other() -> None:
    """:func:`question_prompt` is total, and adds exactly the field the model cannot set."""
    prompt = question_prompt(args())
    assert prompt == PROMPT
    assert all(question.allow_other for question in prompt.questions)
    dumped = prompt.model_dump()
    assert all("allow_other" in q for q in dumped["questions"])


def test_the_prompt_and_answer_reject_documents_they_do_not_declare() -> None:
    for payload, model in (
        (
            {"questions": [{"question": "q", "options": [{"label": "a"}]}]},
            QuestionPrompt,
        ),
        ({"answers": [{"index": 0, "scope": "session"}]}, QuestionAnswer),
        ({"questions": []}, QuestionPrompt),
    ):
        # Named, not blind: a row shape that stops refusing these would let a one-option
        # question or a scope-carrying answer into ``prompt_json``/``response_json``.
        with pytest.raises(ValidationError):
            model.model_validate(payload)


def test_the_prompt_bounds_hold_the_row_inside_the_column_cap() -> None:
    """The worst legitimate prompt must fit in ``INTERRUPT_JSON_MAX_CHARS`` with room to
    spare — the repo raises rather than truncating, so a bound the args model missed would
    fail the call inside the handler."""
    from app.db.interrupts import INTERRUPT_JSON_MAX_CHARS

    biggest = QuestionPrompt(
        questions=[
            QuestionItem(
                question="q" * 1000,
                header="h" * 16,
                options=[
                    QuestionOption(label="l" * 60, description="d" * 200)
                    for _ in range(4)
                ],
                multi_select=True,
            )
            for _ in range(4)
        ]
    )
    assert len(biggest.model_dump_json()) < INTERRUPT_JSON_MAX_CHARS


def test_checked_answer_keeps_order_and_dedupes_labels() -> None:
    """Selection order is the human's (the card showed them as picked), and a repeated label
    is one answer, not two."""
    answer = QuestionAnswer.model_validate(
        answered(
            reply(0, selected=["date-fns"]),
            {"index": 1, "selected": ["docs", "api", "docs"], "other": "  "},
        )
    )
    checked = checked_answer(PROMPT, answer)
    assert checked.answers[1].selected == ["docs", "api"]
    assert checked.answers[1].other is None, "blank free text is no free text"
    assert checked.answers[0].index == 0


def test_checked_answer_refuses_free_text_a_prompt_never_offered() -> None:
    single = PROMPT.model_copy(
        update={
            "questions": [
                PROMPT.questions[0].model_copy(update={"allow_other": False}),
                PROMPT.questions[1],
            ]
        }
    )
    with pytest.raises(QuestionAnswerError):
        checked_answer(
            single,
            QuestionAnswer.model_validate(
                answered(reply(0, other="my own words"), reply(1))
            ),
        )


def test_a_wait_span_is_measured_from_the_row(h: Harness) -> None:
    """The refund the dispatcher bills is the row's elapsed time — which is the only clock
    that survives a restart, and the difference between a run that gets its human time back
    and one that dies of ``wall_clock_exceeded``."""
    created = h.clock.now()
    settled = created + timedelta(seconds=90)
    from app.hitl.interrupts import waited_ms_of

    assert waited_ms_of(created, settled) == 90_000
    assert waited_ms_of(settled, created) == 0


async def test_the_badge_page_lists_questions_and_approvals_together(
    h: Harness,
) -> None:
    """§7's one queue for every kind: the route reads rows, and a question is a wait like
    any other — which is why T8.5's dialog picks its renderer per row."""
    row_id = await h.call_row()
    first = h.ask(tool_call_id=row_id)
    (one,) = await h.pending_until(1)
    second = h.ask(tool_call_id=None)
    # A second question with no call row of its own is a second wait, and the badge counts
    # both: this is the shape T8.5's dialog must be able to render one at a time.
    await h.pending_until(2)
    rows = await h.answers.list(U1, status="pending")
    assert [row.type for row in rows] == [QUESTION_INTERRUPT, QUESTION_INTERRUPT]
    assert {row.id for row in rows} == {row.id for row in await h.pending()}
    assert one.id in {row.id for row in rows} and len(rows) == 2
    for row in rows:
        await h.answers.answer(
            U1, row.id, response=answered(reply(0, selected=["date-fns"]), reply(1))
        )
    await first
    await second
