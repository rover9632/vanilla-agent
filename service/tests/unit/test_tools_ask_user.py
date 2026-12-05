"""``ask_user`` as a tool: its declaration, its budget, and its answer relay (T8.3).

The plan's acceptance column names two things — *"payload schema"* and *"答案回灌格式"* —
and groups A and B below are exactly those, driven through the real registry so the schema
assertions are about the bytes a provider would receive rather than about the Python model.
The rest covers what only this tool exercises in the pipeline:

* **``self_bounded``** (group C) — the flag's whole claim is that the dispatcher's execution
  timeout does not cut a human wait short, so both halves are asserted: this tool survives a
  20 ms budget, an ordinary tool still dies inside it;
* **the seam** (group D) — the handler must receive the call's row id (the key a resumed run
  reads its answer back from) and must refuse, loudly and readably, when no channel is wired;
* **the refund** (group E) — the human's span is reported by the channel and billed *out* of
  the call's duration, which is the difference between a run that continues after an answer
  and one that dies of ``wall_clock_exceeded`` for want of a fast reader.

Rows and status transitions run against a real migrated SQLite, per
``test_tools_dispatcher``'s reasoning: a fake repo would assert the shape of our own lies.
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
from app.tools.builtin.ask import (
    ASK_TOOL_SPECS,
    AskOption,
    AskQuestion,
    AskUserArgs,
    QuestionReplies,
    QuestionReply,
    ask_user,
    render_answers,
)
from app.tools.dispatcher import ToolDispatcher
from app.tools.registry import TOOL_DESCRIPTION_MAX_CHARS, ToolRegistry
from app.workspace.paths import WorkspacePaths

pytestmark = pytest.mark.anyio

USER = "u1"
RUN_ID = "r1"
THREAD_ID = "t1"
U1 = Principal(USER)

ASK: ToolSpec = ASK_TOOL_SPECS[0]

ARGS = json.dumps(
    {
        "questions": [
            {
                "question": "Which date library?",
                "header": "Choice",
                "options": [
                    {"label": "date-fns", "description": "tree-shakable"},
                    {"label": "dayjs"},
                ],
            },
            {
                "question": "Which surfaces?",
                "options": [
                    {"label": "api"},
                    {"label": "cli"},
                    {"label": "docs"},
                ],
                "multi_select": True,
            },
        ]
    }
)


class FakeAsks:
    """A :class:`app.tools.builtin.ask.QuestionChannel` with a scripted answer."""

    def __init__(self, replies: QuestionReplies) -> None:
        self._replies = replies
        self.calls: list[tuple[int | None, AskUserArgs]] = []
        #: Set by a case that wants the wait to *be* slow (the timeout cases).
        self.hold_s = 0.0
        self.virtual_wait_s = 0.0

    async def ask(
        self,
        *,
        ctx: ToolContext,
        tool_call_id: int | None,
        args: AskUserArgs,
    ) -> QuestionReplies:
        self.calls.append((tool_call_id, args))
        if self.hold_s:
            await asyncio.sleep(self.hold_s)
        if self.virtual_wait_s:
            # Virtual time is what the dispatcher measures the call by, so a case that
            # wants ``duration_ms`` to reflect a real wait says so on the clock.
            ctx.clock.advance(self.virtual_wait_s)  # type: ignore[attr-defined]
        return self._replies


ANSWERED = QuestionReplies(
    status="answered",
    replies=(
        QuestionReply(index=0, selected=("date-fns",)),
        QuestionReply(index=1, selected=("api", "docs")),
    ),
    waited_ms=1200,
)


class Harness:
    """The dispatcher, a registry over chosen specs, and a clock a test steers."""

    def __init__(self, db: SqliteDatabase, timeout_s: float = 60.0) -> None:
        self.db = db
        self.tool_calls = ToolCallRepo(db)
        self.clock = FakeClock()
        self.snapshot = make_snapshot(
            tools=tools_config({"defaults": {"timeout_s": timeout_s}})
        )

    def dispatcher(self, *specs: ToolSpec, questions: Any = None) -> ToolDispatcher:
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
            questions=questions,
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
            " created_at, updated_at) VALUES (?, ?, 'w1','m','default',?,?)",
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


def call(
    call_id: str = "c1", name: str = "ask_user", arguments: str = ARGS
) -> ModelToolCall:
    return ModelToolCall(id=call_id, name=name, arguments=arguments)


def question(text: str, *labels: str, **kwargs: Any) -> dict[str, Any]:
    return {
        "question": text,
        "options": [{"label": label} for label in labels],
        **kwargs,
    }


# ---------------------------------------------------------------------------
# A. the declaration and the wire schema (the plan's "payload schema")
# ---------------------------------------------------------------------------


def test_the_ask_spec_is_a_wait_not_a_side_effect() -> None:
    """The four attributes that make ``ask_user`` reach its own wait instead of a dialog
    about a dialog, or a parallel second question."""
    assert ASK.name == "ask_user"
    assert ASK.kind is ToolKind.INTERACTIVE
    # read_only ⇒ the engine allows it in every mode (``modes._attribute_default``), so the
    # only wait this call takes is the one it asks for.
    assert ASK.read_only is True and ASK.destructive is False
    # Serial: two live questions for one run would be one badge for two decisions.
    assert ASK.concurrency_safe is False
    assert ASK.self_bounded is True
    assert ASK.namespace is ToolNamespace.BUILTIN
    assert ASK.implemented and ASK.permission_target is None


def test_the_derived_schema_is_the_provider_shape_and_fits_the_budget() -> None:
    """§4's single truth: the model's arguments *are* the wire schema, derived."""
    schema = ASK.input_schema
    assert schema["type"] == "object" and schema["additionalProperties"] is False
    assert set(schema["required"]) == {"questions"}
    text = json.dumps(schema)
    assert "$ref" not in text and "$defs" not in text and '"title"' not in text
    assert len(ASK.description) <= TOOL_DESCRIPTION_MAX_CHARS
    questions = schema["properties"]["questions"]
    assert questions["type"] == "array"
    assert questions["minItems"] == 1 and questions["maxItems"] == 4
    item = questions["items"]
    assert set(item["required"]) == {"question", "options"}
    assert set(item["properties"]) == {
        "question",
        "header",
        "options",
        "multi_select",
    }
    # The bounds the row depends on are advertised to the model, not just enforced later.
    # (An optional field's constraint lives in its ``anyOf`` — pydantic's spelling for
    # ``constr | None``, the same shape ``fs.py``'s optional ``limit`` already sends.)
    assert _max_length(item["properties"]["question"]) == 1000
    assert _max_length(item["properties"]["header"]) == 16
    option = item["properties"]["options"]
    assert option["minItems"] == 2 and option["maxItems"] == 4
    assert _max_length(option["items"]["properties"]["label"]) == 60


def _max_length(node: Mapping[str, Any]) -> Any:
    """The ``maxLength`` a schema node promises, through an optional's ``anyOf``."""
    if "maxLength" in node:
        return node["maxLength"]
    for branch in node.get("anyOf", ()):
        found = _max_length(branch)
        if found is not None:
            return found
    return None


async def test_the_registry_offers_ask_user_and_validates_its_arguments(
    h: Harness,
) -> None:
    registry = ToolRegistry.build(h.snapshot, list(ASK_TOOL_SPECS))
    assert registry.names == ("ask_user",)
    outcome = registry.validate_args("ask_user", ARGS)
    assert outcome.ok, outcome.message
    asked = AskUserArgs.model_validate(dict(outcome.args))
    assert [q.question for q in asked.questions] == [
        "Which date library?",
        "Which surfaces?",
    ]
    assert asked.questions[1].multi_select is True


@pytest.mark.parametrize(
    ("payload", "why"),
    [
        ({"questions": []}, "a call with no question cannot be answered"),
        (
            {"questions": [question("q", "a", "b") for _ in range(5)]},
            "more than four is a form",
        ),
        (
            {"questions": [question("q", "only-one")]},
            "one option is a yes/no in a costume",
        ),
        (
            {"questions": [question("q", "a", "b", "c", "d", "e")]},
            "five options is a menu",
        ),
        (
            {
                "questions": [
                    {"question": "   ", "options": [{"label": "a"}, {"label": "b"}]}
                ]
            },
            "blank",
        ),
        (
            {
                "questions": [
                    {"question": "q", "options": [{"label": " "}, {"label": "b"}]}
                ]
            },
            "blank label",
        ),
        (
            {"questions": [question("q", "same", "same")]},
            "duplicate labels make the answer ambiguous",
        ),
        ({"questions": [question("q" * 1001, "a", "b")]}, "over-long question"),
        ({"questions": [question("q", "a", "b", header="h" * 40)]}, "over-long header"),
        (
            {
                "questions": [
                    {
                        "question": "q",
                        "options": [
                            {"label": "a"},
                            {"label": "b", "description": "d" * 300},
                        ],
                    }
                ]
            },
            "over-long option description",
        ),
        ({"questions": [question("q", "a", "b"), {"nonsense": 1}]}, "extra forbidden"),
    ],
)
async def test_a_bad_question_is_an_argument_failure_not_a_call(
    h: Harness, payload: dict[str, Any], why: str
) -> None:
    """Every bound is a refusal the model can read (``args_invalid``), so the shape of an
    unanswerable question never reaches a row, an event, or a human's screen. ``why`` is the
    reason the bound exists at all — a case that passes for the wrong reason proves nothing.
    """
    registry = ToolRegistry.build(h.snapshot, list(ASK_TOOL_SPECS))
    outcome = registry.validate_args("ask_user", json.dumps(payload))
    assert not outcome.ok, why
    assert outcome.code == "args_invalid", why
    assert outcome.args == {}, "a rejected call never hands the handler a half dict"


def test_the_args_model_normalises_what_it_accepts() -> None:
    """Stripping is the model's job to be sloppy about and ours to be strict about: the row
    quotes these strings to a human."""
    asked = AskUserArgs.model_validate(
        {
            "questions": [
                {
                    "question": "  padded?  ",
                    "header": "  ",
                    "options": [
                        {"label": " a ", "description": "  "},
                        {"label": "b"},
                    ],
                }
            ]
        }
    )
    item = asked.questions[0]
    assert item.question == "padded?"
    assert item.header is None, "a blank chip is no chip"
    assert item.options[0].label == "a"
    assert item.options[0].description is None


# ---------------------------------------------------------------------------
# B. the relay format (the plan's "答案回灌格式")
# ---------------------------------------------------------------------------


def asked_two() -> AskUserArgs:
    return AskUserArgs.model_validate(json.loads(ARGS))


def test_the_relay_quotes_the_question_and_names_the_kind_of_answer() -> None:
    """Three claims, each a wrong answer if dropped: the question is quoted (this block is
    re-sent for the rest of the thread, so an index alone loses its referent), ``chose`` vs
    ``wrote`` distinguishes an offered option from the human's own words, and the order is
    the order the questions were asked."""
    assert render_answers(asked_two(), ANSWERED.replies) == (
        "the user answered:\n"
        "[1] Which date library?\n"
        "    chose: date-fns\n"
        "[2] Which surfaces?\n"
        "    chose: api; docs"
    )


def test_a_skipped_question_is_said_out_loud() -> None:
    """Silence rendered as nothing reads to a model as consent."""
    text = render_answers(
        asked_two(),
        (QuestionReply(index=0), QuestionReply(index=1, selected=("cli",))),
    )
    assert "[1] Which date library?\n    (no answer)" in text
    assert "chose: cli" in text


def test_free_text_is_relayed_verbatim_but_stays_on_one_line() -> None:
    """The human's words are the payload (:class:`app.hitl.prompts.QuestionAnswerItem`), so
    nothing is dropped — but the block's *shape* is its meaning, and a raw newline would let
    the next line masquerade as another question's entry."""
    text = render_answers(
        asked_two(),
        (
            QuestionReply(index=0, other="neither\nuse the stdlib"),
            QuestionReply(index=1, selected=("api",), other="and ping me"),
        ),
    )
    assert "wrote: neither\\nuse the stdlib" in text
    assert "chose: api\n    wrote: and ping me" in text
    assert len(text.splitlines()) == 6, text


def test_a_multi_select_answer_is_not_split_on_commas() -> None:
    """Option labels are model-written free text: ``"; "`` keeps ``"yes, please"`` one
    choice instead of two."""
    args = AskUserArgs(
        questions=[
            AskQuestion(
                question="Ok?",
                options=[
                    AskOption(label="yes, please"),
                    AskOption(label="no, thanks"),
                ],
                multi_select=True,
            )
        ]
    )
    text = render_answers(
        args, (QuestionReply(index=0, selected=("yes, please", "no, thanks")),)
    )
    assert "chose: yes, please; no, thanks" in text


# ---------------------------------------------------------------------------
# C. self_bounded: the wait outlives the execution budget
# ---------------------------------------------------------------------------


async def test_a_human_wait_survives_a_budget_that_would_kill_any_call(
    tmp_path: Path,
) -> None:
    """The flag's whole claim, asserted on both sides of the same budget.

    A 20 ms execution timeout is what ``tools.yaml``'s 60 s default becomes when a test needs
    it to fire: an ordinary handler is cut off mid-await, while ``ask_user`` — whose deadline
    is the interrupt row's own ``timeout_at`` — finishes. Without this pair the flag is a
    field nobody can tell apart from documentation.
    """
    harness, db = await _tiny_budget(tmp_path)
    try:
        await _both_sides(harness)
    finally:
        await db.close()


async def _both_sides(harness: Harness) -> None:
    async def slow(_ctx: ToolContext, _args: Any) -> ToolResult:
        await asyncio.sleep(0.2)
        return ToolResult.text("too late")

    plain = harness.dispatcher(
        builtin_spec("read_file", args_model=ReadFileArgs, handler=slow)
    )
    (timed_out,) = await plain.run_calls(
        [call("c0", "read_file", json.dumps({"path": "a"}))]
    )
    assert not timed_out.ok and timed_out.code == "timeout", timed_out.content

    channel = FakeAsks(ANSWERED)
    channel.hold_s = 0.2
    patient = harness.dispatcher(ASK, questions=channel)
    (answered,) = await patient.run_calls([call("c1")])
    assert answered.ok, answered.content
    assert "chose: date-fns" in answered.content


async def _tiny_budget(tmp_path: Path) -> tuple[Harness, SqliteDatabase]:
    """A second database, because the budget under test is a *snapshot* fact and the
    default harness has to keep its 60s one (a case that edited the shared snapshot would
    change what every other assertion in this file means)."""
    path = tmp_path / "tiny.db"
    migrate_database(path)
    ts = "2026-01-01T00:00:00+00:00"
    conn = sqlite3.connect(path)
    try:
        # The same ids the harness always uses: ``ToolCallRepo.start`` answers from the run
        # row's ownership JOIN, so a differently-keyed seed is a ``run_invisible`` refusal
        # masquerading as a timeout test.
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
            " created_at, updated_at) VALUES (?,?,'w1','m','default',?,?)",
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


# ---------------------------------------------------------------------------
# D. the seam: what the handler is handed, and what it does without it
# ---------------------------------------------------------------------------


async def test_the_channel_receives_the_call_row_it_must_be_able_to_read_back(
    h: Harness,
) -> None:
    """``tool_call_id`` is the link a resumed run adopts its answer by (T8.2's
    ``latest_for_tool_call``), so the handler must be given the row id and the typed args —
    not the call's string id, which no interrupt row stores."""
    channel = FakeAsks(ANSWERED)
    dispatcher = h.dispatcher(ASK, questions=channel)
    (outcome,) = await dispatcher.run_calls([call("c9")])
    assert outcome.ok
    (row,) = await h.rows()
    assert channel.calls == [(row.id, AskUserArgs.model_validate(json.loads(ARGS)))]
    assert channel.calls[0][0] == row.id


async def test_an_unwired_channel_refuses_instead_of_inventing_an_answer(
    h: Harness,
) -> None:
    """The deployment fact (:class:`app.tools.builtin._exec`'s ``sandbox_of`` precedent): a
    run with no HITL channel must not report an answer the human never gave. ``ok=False``
    with a name the trace can badge, and the row closes as ``failed`` rather than stranding."""
    dispatcher = h.dispatcher(ASK, questions=None)
    (outcome,) = await dispatcher.run_calls([call("c1")])
    assert not outcome.ok and outcome.code == "hitl_unavailable"
    assert "no human-in-the-loop channel is wired" in outcome.content
    (row,) = await h.rows()
    assert row.status == "failed" and row.started_at is not None


async def test_a_channel_that_is_not_one_is_our_bug_not_a_tool_failure(
    h: Harness,
) -> None:
    """An object with no ``ask`` is a wiring mistake: the contract error must survive to the
    log (T4.4's rule) after the row is closed, because a bug that becomes a tool result is a
    bug nobody hears about."""
    dispatcher = h.dispatcher(ASK, questions=object())
    with pytest.raises(ToolContractError):
        await dispatcher.run_calls([call("c1")])
    (row,) = await h.rows()
    assert row.status == "failed" and "internal error" in (row.error_message or "")


async def test_args_the_handler_cannot_read_are_a_contract_error(h: Harness) -> None:
    """§4's single truth, tested from the other side: the registry validated with this very
    model, so a handler that cannot re-read the dict it was handed means the two paths
    disagree — that is our bug (raised, traceable), never a plausible-looking question the
    model never asked."""
    with pytest.raises(ToolContractError):
        await ask_user(
            _ctx(h, FakeAsks(ANSWERED)),
            {"questions": [{"question": "q", "options": []}]},
        )


def _ctx(h: Harness, channel: Any) -> ToolContext:
    return ToolContext(
        principal=U1,
        thread_id=THREAD_ID,
        run_id=RUN_ID,
        call_id="c1",
        workspace=WorkspacePaths(user_id=USER, root=h.db.path.parent),
        limits=ToolLimits(timeout_s=60.0, max_result_bytes=4096),
        snapshot=h.snapshot,
        clock=h.clock,
        questions=channel,
        tool_call_id=42,
    )


# ---------------------------------------------------------------------------
# E. what the wait costs the run
# ---------------------------------------------------------------------------


async def test_the_human_span_is_refunded_and_not_billed_to_the_call(
    h: Harness,
) -> None:
    """``duration_ms`` measures execution and never the wait (:class:`Approval`'s rule), and
    the wait has to reach :attr:`ToolOutcome.waited_ms` or the run pays for a person's
    reading time out of its own wall-clock budget."""
    channel = FakeAsks(
        QuestionReplies(
            status="answered",
            replies=(
                QuestionReply(index=0, selected=("date-fns",)),
                QuestionReply(index=1, selected=("api",)),
            ),
            waited_ms=30_000,
        )
    )
    channel.virtual_wait_s = 30.0
    dispatcher = h.dispatcher(ASK, questions=channel)
    (outcome,) = await dispatcher.run_calls([call("c1")])
    assert outcome.ok
    assert outcome.waited_ms == 30_000
    (row,) = await h.rows()
    assert row.duration_ms == 0, (
        "the whole span was a wait, so the call itself executed for none of it"
    )


async def test_an_expired_wait_fails_the_call_with_an_instruction(h: Harness) -> None:
    """Nobody answered is a fact the model can act on — and the actionable half is *"do not
    re-ask"*, because retrying the same call parks the run on the same empty dialog."""
    channel = FakeAsks(QuestionReplies(status="expired", waited_ms=1_800_000))
    dispatcher = h.dispatcher(ASK, questions=channel)
    (outcome,) = await dispatcher.run_calls([call("c1")])
    assert not outcome.ok and outcome.code == "timeout"
    assert "did not answer" in outcome.content and "Do not re-ask" in outcome.content
    assert outcome.waited_ms == 1_800_000
    (row,) = await h.rows()
    assert row.status == "failed"


async def test_a_cancelled_wait_is_an_intent_not_a_result(h: Harness) -> None:
    """Invariant #3 through the interactive path: the cancellation propagates out of the
    dispatcher and the row says ``cancelled`` — a question the run stopped caring about must
    not come back as a tool result."""

    class Cancelling:
        async def ask(self, **_kwargs: Any) -> QuestionReplies:
            raise asyncio.CancelledError

    dispatcher = h.dispatcher(ASK, questions=Cancelling())
    with pytest.raises(asyncio.CancelledError):
        await dispatcher.run_calls([call("c1")])
    (row,) = await h.rows()
    assert row.status == "cancelled"


def test_the_module_never_reaches_back_into_the_runtime() -> None:
    """The guard in ``test_tools_registry.py`` scans every module of the package, and this
    file's existence is the case that guard was written for: a tool that imported the HITL
    layer would be a tool that could answer its own question."""
    import ast
    from pathlib import Path as _Path

    source = _Path("app/tools/builtin/ask.py")
    if not source.exists():  # pragma: no cover - run from service/ by contract
        source = next(
            p
            for p in _Path(__file__)
            .resolve()
            .parents[2]
            .glob("app/tools/builtin/ask.py")
        )
    imports: set[str] = set()
    for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.add(node.module)
    assert not [m for m in imports if m.startswith(("app.hitl", "app.db", "app.api"))]
    assert not imports & {"subprocess", "socket", "platform"}
