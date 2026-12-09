"""Unit/integration tests for app.agent.loop (docs/plan.md T4.4).

Verification column, item by item — all four driven by
:class:`app.agent.model.ScriptedModelClient`, so nothing here touches a
network:

* **单轮** — :func:`test_single_turn_completes`: one prose turn, one assistant
  row, the event order a client expects, terminal ``completed``;
* **多轮** — :func:`test_multi_turn_tool_calls_complete`: a tool-call turn, an
  answer turn, paired history, and the M4 unwired refusal;
* **超轮** — :func:`test_max_turns_exhaustion_fails`: the budget is the failure,
  not the provider;
* **模型错误** — :func:`test_provider_failure_maps_to_error_code` and its
  siblings: every row of the module docstring's taxonomy.

The rest pins what those four cannot: the two cancel faces (flag poll and
``task.cancel()``), wall-clock, usage accounting, history repair, the
run/snapshot consistency guard, ``seq``/cursor monotonicity through the real
``event_log`` (invariant #2), live-turn versus re-rendered-history byte identity
(§8.5 plus T4.3's read contract), and the bug path that records a terminal state
and still re-raises.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import AsyncIterator, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from app.agent.context import (
    BuiltContext,
    ContextBuilder,
    render_history,
    wrap_untrusted,
)
from app.agent.events import EventType
from app.agent.loop import (
    CALL_UNANSWERED_MESSAGE,
    CONTENT_FILTERED,
    EMPTY_RESPONSE,
    INTERNAL_ERROR,
    MAX_TURNS_EXCEEDED,
    MODEL_STREAM_ERROR,
    PROVIDER_ERROR,
    RESPONSE_TRUNCATED,
    STEERED_NOTE,
    TOOLS_UNWIRED_MESSAGE,
    WALL_CLOCK_EXCEEDED,
    CancelCheck,
    LoopDeps,
    LoopResult,
    ResumePoint,
    RunOutcome,
    RunTarget,
    SteeredAdoption,
    SteerMessage,
    ToolOutcome,
    _preview,
    _splice_tool_results,
    regroup_tool_answers,
    repair_history,
    run_turns,
)
from app.agent.model import (
    ModelClient,
    ModelMessage,
    ModelShapeError,
    ModelTool,
    ModelToolCall,
    ReasoningDelta,
    ScriptedModelClient,
    ScriptedTurn,
    Stop,
    StopReason,
    TextDelta,
    ToolCallDelta,
    UsageDelta,
    check_tool_call_integrity,
)
from app.config.schema import (
    HookConfig,
    MCPConfig,
    PermissionsConfig,
    PluginsConfig,
    Settings,
    ToolConfig,
)
from app.config.snapshot import ConfigSnapshot
from app.core.clock import FakeClock
from app.core.errors import NotFoundError, ProviderError
from app.core.principal import Principal
from app.db.artifacts import ArtifactStore
from app.db.event_log import EventInput, EventLogRepo
from app.db.messages import (
    Message,
    MessageRepo,
    PartInput,
    steer_text_part_payload,
)
from app.db.migrate import migrate_database
from app.db.runs import RUN_TERMINAL, RunRepo
from app.db.sqlite import SqliteDatabase, open_connection
from app.db.threads import ThreadRepo
from app.db.usage import UsageRepo

U1 = Principal("u1")
TS = "2026-01-01T00:00:00+00:00"
MARKER = "PROMPT-CONTENT-MARKER"


# ---------------------------------------------------------------------------
# fixtures and harness
# ---------------------------------------------------------------------------


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[SqliteDatabase]:
    path = tmp_path / "vanilla.db"
    migrate_database(path)
    conn = open_connection(path)
    try:
        conn.execute("BEGIN")
        conn.execute(
            "INSERT INTO users(id, email, pw_hash, pw_alg, max_concurrent_runs,"
            " daily_token_budget, created_at) VALUES ('u1','u1@example.test','h','s',"
            " 1,1000,?)",
            (TS,),
        )
        conn.commit()
    finally:
        conn.close()
    database = SqliteDatabase.open(path)
    try:
        yield database
    finally:
        await database.close()


def make_snapshot(
    *,
    model: str = "m",
    max_turns: int = 5,
    wall_clock_s: float = 3600.0,
    version: int = 1,
) -> ConfigSnapshot:
    """A real ``ConfigSnapshot`` (same models the loader produces), so the loop
    is tested against the object a run actually holds."""
    settings = Settings.model_validate(
        {
            "provider": {
                "base_url": "https://llm.example.com/v1",
                "api_key": "sk-test-not-a-real-key",
                "model_name": model,
            },
            "limits": {"max_turns": max_turns, "wall_clock_s": wall_clock_s},
        }
    )
    return ConfigSnapshot(
        version=version,
        loaded_at=datetime.fromisoformat(TS),
        sources=(),
        settings=settings,
        tools=ToolConfig(),
        permissions=PermissionsConfig(),
        hooks=HookConfig(),
        mcp=MCPConfig(),
        plugins=PluginsConfig(),
    )


class Recorder:
    """An :class:`app.agent.loop.EventSink` that keeps everything in memory."""

    def __init__(self, *, fail_on: EventType | None = None) -> None:
        self.events: list[tuple[EventType, dict[str, Any]]] = []
        self.fail_on = fail_on

    async def emit(
        self,
        event_type: EventType,
        payload: Mapping[str, Any],
        *,
        visibility: str = "ui",
    ) -> None:
        if event_type is self.fail_on:
            raise RuntimeError("sink exploded")
        self.events.append((event_type, dict(payload)))

    def types(self) -> list[EventType]:
        return [event_type for event_type, _ in self.events]

    def payload(self, event_type: EventType, *, index: int = 0) -> dict[str, Any]:
        matches = [p for t, p in self.events if t is event_type]
        assert matches, f"no {event_type} event in {self.types()}"
        return matches[index]


class DbEvents:
    """The other sink shape: real ``event_log`` rows — what T5.1 will wire."""

    def __init__(self, repo: EventLogRepo, run_id: str, thread_id: str) -> None:
        self.repo = repo
        self.run_id = run_id
        self.thread_id = thread_id
        self.cursors: list[int] = []
        self.seqs: list[int] = []
        self.visibilities: list[str] = []

    async def emit(
        self,
        event_type: EventType,
        payload: Mapping[str, Any],
        *,
        visibility: str = "ui",
    ) -> None:
        ref = await self.repo.append(
            U1,
            EventInput(
                run_id=self.run_id,
                thread_id=self.thread_id,
                event_type=event_type.value,
                payload=dict(payload),
                visibility=visibility,
            ),
        )
        self.cursors.append(ref.cursor)
        self.seqs.append(ref.seq)
        self.visibilities.append(visibility)


class FakeTools:
    """A wired dispatcher, for the seam T6.8 fills for real."""

    def __init__(self, *, drop_last: bool = False) -> None:
        self.calls: list[tuple[ModelToolCall, ...]] = []
        self.drop_last = drop_last

    async def run_calls(self, calls: Sequence[ModelToolCall]) -> Sequence[ToolOutcome]:
        self.calls.append(tuple(calls))
        outcomes = [
            ToolOutcome(call=call, content=f"result for {call.name}", ok=True)
            for call in calls
        ]
        if self.drop_last and outcomes:
            outcomes.pop()
        return outcomes


class Harness:
    """A wired loop: real repos on a temp DB, scripted model, fake clock."""

    def __init__(
        self,
        db: SqliteDatabase,
        scripts: Sequence[Any],
        *,
        snapshot: ConfigSnapshot | None = None,
        clock: FakeClock | None = None,
        **limits: Any,
    ) -> None:
        self.snap = snapshot or make_snapshot(**limits)  # type: ignore[arg-type]
        self.clock = clock or FakeClock()
        self.model = ScriptedModelClient(scripts)
        self.context = ContextBuilder(
            self.snap,
            tools=[ModelTool("bash", "Run a command.", {"type": "object"})],
            clock=self.clock,
        )
        self.db = db
        self.runs = RunRepo(db)
        self.messages = MessageRepo(db)
        self.usage = UsageRepo(db)
        self.recorder = Recorder()
        self.events = DbEvents(EventLogRepo(db), "r-none", "t-none")
        self.thread_id = ""
        self.run_id = ""

    async def start(
        self,
        *,
        user_text: str = "do the thing",
        model: str | None = None,
        max_turns: int | None = None,
    ) -> None:
        """Create the rows the endpoint would have created (T5.2): thread, run
        (status ``pending``), and the user message — which the loop never
        writes."""
        row_model = model or self.context.params.model
        thread = await ThreadRepo(self.db).create(
            U1, model=row_model, permission_mode="default"
        )
        self.thread_id = thread.id
        run = await self.runs.create(
            U1,
            thread.id,
            model=row_model,
            max_turns=max_turns or self.context.params.max_turns,
            config_version=self.snap.version,
        )
        self.run_id = run.id
        self.events = DbEvents(EventLogRepo(self.db), run.id, thread.id)
        await self.messages.append(
            U1,
            thread.id,
            role="user",
            parts=[PartInput(type="text", payload={"text": user_text})],
            run_id=run.id,
        )

    def deps(
        self,
        *,
        tools: FakeTools | None = None,
        cancel: CancelCheck | None = None,
        sink: Any = None,
        context: ContextBuilder | None = None,
        model: ModelClient | None = None,
        runs: RunRepo | None = None,
        steers: Any = None,
    ) -> LoopDeps:
        return LoopDeps(
            runs=runs or self.runs,
            messages=self.messages,
            usage=self.usage,
            context=context or self.context,
            model=model or self.model,
            events=sink or self.recorder,
            tools=tools,
            cancel=cancel,
            clock=self.clock,
            steers=steers,
        )

    def identity(self) -> RunTarget:
        assert self.thread_id and self.run_id
        return RunTarget(principal=U1, thread_id=self.thread_id, run_id=self.run_id)

    async def rows(self) -> list[Message]:
        return await self.messages.list(U1, self.thread_id)

    async def roles(self) -> list[str]:
        return [row.role for row in await self.rows()]

    async def current_run(self) -> Any:
        return await self.runs.get(U1, self.run_id)

    def user_message(self) -> ModelMessage:
        return ModelMessage.user("do the thing")


async def drive(
    h: Harness, history: Sequence[ModelMessage] | None = None, **deps_kwargs: Any
) -> LoopResult:
    """Run one whole run through the default sink (the majority of cases)."""
    return await run_turns(
        h.deps(**deps_kwargs),
        identity=h.identity(),
        history=[h.user_message()] if history is None else list(history),
    )


# ---------------------------------------------------------------------------
# 验收①：单轮
# ---------------------------------------------------------------------------


async def test_single_turn_completes(db: SqliteDatabase) -> None:
    h = Harness(db, ["All done."])
    await h.start()
    result = await drive(h)

    assert result.status is RunOutcome.COMPLETED
    assert result.error_code is None
    assert result.turns == 1
    assert result.final_text == "All done."
    assert len(result.message_ids) == 1
    run = await h.current_run()
    assert (run.status, run.error_code, run.turn_count) == ("completed", None, 1)
    assert run.finished_at is not None


async def test_single_turn_event_order(db: SqliteDatabase) -> None:
    """Order is a contract: a client that opens an assistant bubble on
    ``message.started`` must not be told the run finished before it closed.
    ``run.status`` is the pending->running edge, marked internal (§12's
    ui/internal split: it is a fact about the run, not transcript content)."""
    h = Harness(db, ["hi"])
    await h.start()
    await drive(h)
    assert h.recorder.types() == [
        EventType.RUN_STARTED,
        EventType.RUN_STATUS,
        EventType.MESSAGE_STARTED,
        EventType.TEXT_DELTA,
        EventType.MESSAGE_COMPLETED,
        EventType.RUN_FINISHED,
    ]
    assert h.recorder.payload(EventType.RUN_STARTED)["turn_budget"] == 5
    assert h.recorder.payload(EventType.RUN_STARTED)["tools"] == 1
    assert h.recorder.payload(EventType.MESSAGE_COMPLETED)["chars"] == 2


async def test_assistant_row_shape(db: SqliteDatabase) -> None:
    h = Harness(db, ["answer text"])
    await h.start()
    await drive(h)
    rows = await h.rows()
    assert [row.role for row in rows] == ["user", "assistant"]
    assert rows[1].run_id == h.run_id
    assert [(part.type, part.payload) for part in rows[1].parts] == [
        ("text", {"text": "answer text"})
    ]


async def test_thinking_is_stored_but_never_resent(db: SqliteDatabase) -> None:
    """§4: reasoning is display state. It is persisted so a transcript can be
    re-read, and the renderer drops it — observable only because the loop wrote
    it as its own part."""
    script = ScriptedTurn(
        (
            ReasoningDelta(f"{MARKER}-private"),
            TextDelta("public"),
            Stop(StopReason.STOP),
        )
    )
    h = Harness(db, [script])
    await h.start()
    await drive(h)
    rows = await h.rows()
    assert ("thinking", {"text": f"{MARKER}-private"}) in [
        (part.type, part.payload) for part in rows[1].parts
    ]
    rendered = render_history(rows)
    assert MARKER not in "".join(message.content for message in rendered.messages)


async def test_provider_scalars_reach_the_request(db: SqliteDatabase) -> None:
    h = Harness(db, ["ok"])
    await h.start()
    await drive(h)
    request = h.model.requests[0]
    assert request.model == "m"
    assert request.temperature == 1.0  # ProviderConfig default, resolved by T4.3
    assert [message.role.value for message in request.messages][:2] == [
        "system",
        "user",
    ]


# ---------------------------------------------------------------------------
# 验收②：多轮（工具未接线时，调用必须被成对回答）
# ---------------------------------------------------------------------------


async def test_multi_turn_tool_calls_complete(db: SqliteDatabase) -> None:
    h = Harness(db, [ScriptedTurn.tool_calls(("bash", {"command": "ls"})), "listed"])
    await h.start()
    result = await drive(h)

    assert result.status is RunOutcome.COMPLETED
    assert result.turns == 2
    assert "tools_unwired" in result.notes
    rows = await h.rows()
    assert [row.role for row in rows] == ["user", "assistant", "tool", "assistant"]
    call_part = rows[1].parts[-1]
    assert call_part.type == "tool_call"
    assert call_part.payload["name"] == "bash"
    assert call_part.payload["arguments"] == '{"command":"ls"}'  # text, verbatim (§4)
    result_part = rows[2].parts[0]
    assert (result_part.type, result_part.payload["ok"]) == ("tool_result", False)
    assert result_part.payload["call_id"] == call_part.payload["id"]
    assert result_part.payload["content"] == TOOLS_UNWIRED_MESSAGE


async def test_unwired_refusal_keeps_history_sendable(db: SqliteDatabase) -> None:
    h = Harness(db, [ScriptedTurn.tool_calls(("bash", {}), ("bash", {})), "two calls"])
    await h.start()
    result = await drive(h)
    unanswered, stray = check_tool_call_integrity(
        render_history(await h.rows()).messages
    )
    assert (unanswered, stray) == ((), ())
    assert result.turns == 2


async def test_second_turn_sees_the_first_turns_result(db: SqliteDatabase) -> None:
    """The multi-turn shape that matters: the assistant call and its answer are
    both in turn 2's request, in order, addressed correctly."""
    h = Harness(db, [ScriptedTurn.tool_calls(("bash", {"c": 1})), "done"])
    await h.start()
    await drive(h, tools=FakeTools())
    second = h.model.requests[1]
    roles = [message.role.value for message in second.messages]
    assert roles[0] == "system"
    assert roles[1:] == ["user", "assistant", "tool"]
    tool_message = next(m for m in second.messages if m.role.value == "tool")
    assert tool_message.content == wrap_untrusted("bash", "result for bash")
    assert tool_message.tool_call_id == "call_0"


async def test_live_history_matches_re_rendered_history(db: SqliteDatabase) -> None:
    """§8.5's wrapper has one owner, so a turn the loop assembled live and the
    rows it wrote re-render to identical bytes. If this broke, turn 2 would show
    the model a different conversation than a resumed run sees."""
    h = Harness(db, [ScriptedTurn.tool_calls(("bash", {"c": 1})), "done"])
    await h.start()
    await drive(h)
    rendered = render_history(await h.rows()).messages
    live = h.model.requests[1].messages
    # Compare the tool messages only: the system block is identical by
    # construction, and the user row is written by the endpoint.
    assert [m.content for m in rendered if m.role.value == "tool"] == [
        m.content for m in live if m.role.value == "tool"
    ]


async def test_wired_tool_runner_is_used(db: SqliteDatabase) -> None:
    h = Harness(db, [ScriptedTurn.tool_calls(("bash", {"c": 1})), "ok"])
    await h.start()
    tools = FakeTools()
    result = await drive(h, tools=tools)
    assert [call.name for call in tools.calls[0]] == ["bash"]
    assert "tools_unwired" not in result.notes
    rows = await h.rows()
    assert rows[2].parts[0].payload["content"] == "result for bash"
    assert rows[2].parts[0].payload["ok"] is True
    assert EventType.TOOL_CALL_COMPLETED in h.recorder.types()


async def test_missing_runner_result_is_refused_not_left_open(
    db: SqliteDatabase,
) -> None:
    """A dispatcher that answers one call and forgets the other would otherwise
    poison every later request for this thread."""
    h = Harness(db, [ScriptedTurn.tool_calls(("bash", {}), ("bash", {})), "ok"])
    await h.start()
    result = await drive(h, tools=FakeTools(drop_last=True))
    assert "tool_runner_missing_results:1" in result.notes
    unanswered, _ = check_tool_call_integrity(render_history(await h.rows()).messages)
    assert unanswered == ()


async def test_tool_args_deltas_are_forwarded_once_announced(
    db: SqliteDatabase,
) -> None:
    h = Harness(
        db, [ScriptedTurn.tool_calls(("bash", {"a": 1}), arguments_fragment=3), "ok"]
    )
    await h.start()
    await drive(h, tools=FakeTools())
    types = h.recorder.types()
    assert types.count(EventType.TOOL_CALL_STARTED) == 1  # one slot, announced once
    assert types.count(EventType.TOOL_ARGS_DELTA) >= 2
    assert EventType.TOOL_CALL_COMPLETED in types  # the runner answered


# ---------------------------------------------------------------------------
# 验收③：超轮
# ---------------------------------------------------------------------------


async def test_max_turns_exhaustion_fails(db: SqliteDatabase) -> None:
    scripts: list[Any] = [ScriptedTurn.tool_calls(("bash", {}))] * 3
    h = Harness(db, scripts, max_turns=3)
    await h.start()
    result = await drive(h, tools=FakeTools())
    assert result.status is RunOutcome.FAILED
    assert result.error_code == MAX_TURNS_EXCEEDED
    assert result.turns == 3
    run = await h.current_run()
    assert (run.status, run.turn_count, run.max_turns) == ("failed", 3, 3)
    assert h.recorder.payload(EventType.RUN_FAILED)["error_code"] == MAX_TURNS_EXCEEDED
    assert h.recorder.types()[-2:] == [EventType.RUN_FAILED, EventType.ERROR]


# ---------------------------------------------------------------------------
# 验收④：错误分类（模块 docstring 的表，逐行）
# ---------------------------------------------------------------------------


async def test_provider_failure_maps_to_error_code(db: SqliteDatabase) -> None:
    error = ProviderError(
        "provider refused", details={"provider_status": 429, "error_type": "rate_limit"}
    )
    h = Harness(db, [ScriptedTurn(error=error)])
    await h.start()
    result = await drive(h)
    assert (result.status, result.error_code) == (RunOutcome.FAILED, PROVIDER_ERROR)
    assert h.recorder.payload(EventType.RUN_FAILED)["details"] == {
        "provider_status": 429,
        "error_type": "rate_limit",
    }
    assert await h.roles() == ["user"]  # nothing was said, nothing persisted
    assert (await h.current_run()).turn_count == 0


async def test_provider_error_never_carries_upstream_text(db: SqliteDatabase) -> None:
    """§8.5/§8.6: an upstream body can echo our prompt, and ``run.failed``
    payloads are readable by other users."""
    error = ProviderError(f"upstream echoed {MARKER} back", details={"error_type": "x"})
    h = Harness(db, [ScriptedTurn(error=error)])
    await h.start()
    await drive(h)
    assert MARKER not in repr(h.recorder.events)
    assert h.recorder.payload(EventType.ERROR)["code"] == PROVIDER_ERROR


async def test_stream_error_is_its_own_row(db: SqliteDatabase) -> None:
    """A broken contract is ours to fix; an outage is someone else's. Keeping
    them apart is what makes the difference visible in a usage report."""
    h = Harness(db, ["never used"])
    await h.start()
    # The client ends its stream without a Stop; scripted turns cannot express
    # that (T4.1 refuses unterminated scripts at construction, by design).
    result = await drive(h, model=DanglingStream("partial"))
    assert result.error_code == MODEL_STREAM_ERROR
    assert await h.roles() == ["user"]
    assert (
        EventType.TEXT_DELTA in h.recorder.types()
    )  # already-received text was streamed


async def test_empty_turn_fails_without_retry(db: SqliteDatabase) -> None:
    """§4's ``is_empty``: one request, nothing said. No re-ask (T4.2's SDK
    already retried transport), and no unsendable assistant row."""
    usage = UsageDelta(input_tokens=3)
    h = Harness(db, [ScriptedTurn((usage, Stop(StopReason.STOP)))])
    await h.start()
    result = await drive(h)
    assert (result.status, result.error_code) == (RunOutcome.FAILED, EMPTY_RESPONSE)
    assert h.model.pending_turns == 0  # not re-asked
    assert await h.roles() == ["user"]
    assert (await h.current_run()).in_tok == 3  # what the provider billed is accounted


async def test_truncated_answer_is_a_failure_with_the_text_kept(
    db: SqliteDatabase,
) -> None:
    h = Harness(db, [ScriptedTurn((TextDelta("cut off"), Stop(StopReason.LENGTH)))])
    await h.start()
    result = await drive(h)
    assert (result.status, result.error_code) == (RunOutcome.FAILED, RESPONSE_TRUNCATED)
    assert result.final_text == "cut off"
    assert await h.roles() == ["user", "assistant"]


async def test_content_filter_is_reported(db: SqliteDatabase) -> None:
    h = Harness(db, [ScriptedTurn((TextDelta("no"), Stop(StopReason.CONTENT_FILTER)))])
    await h.start()
    assert (await drive(h)).error_code == CONTENT_FILTERED


async def test_unexpected_bug_is_recorded_and_reraised(db: SqliteDatabase) -> None:
    """The traceback must survive: folding a real bug into ``failed`` would make
    it look like a model outcome. The row is terminal either way."""
    h = Harness(db, ["hi"])
    await h.start()
    broken = Recorder(fail_on=EventType.TEXT_DELTA)
    with pytest.raises(RuntimeError):
        await drive(h, sink=broken)
    run = await h.current_run()
    assert (run.status, run.error_code) == ("failed", INTERNAL_ERROR)
    # The terminal write goes to the *same* broken sink and still succeeds:
    # only the delta event raises, and a failing subscriber must not be able to
    # leave the run hanging.
    assert EventType.RUN_FAILED in broken.types()


async def test_dto_shape_error_is_not_swallowed_as_provider_failure(
    db: SqliteDatabase,
) -> None:
    class ImpossibleModel:
        async def stream(self, req: Any) -> Any:
            raise ModelShapeError("constructed something impossible")

    h = Harness(db, ["x"])
    await h.start()
    with pytest.raises(ModelShapeError):
        await drive(h, model=ImpossibleModel(), history=[])
    assert (await h.current_run()).error_code == INTERNAL_ERROR


# ---------------------------------------------------------------------------
# 取消：两条面
# ---------------------------------------------------------------------------


async def test_cancel_flag_before_first_turn(db: SqliteDatabase) -> None:
    h = Harness(db, ["never asked"])
    await h.start()
    await h.runs.request_cancel(U1, h.run_id)
    result = await drive(h)
    assert result.status is RunOutcome.CANCELLED
    assert result.error_code is None
    assert h.model.pending_turns == 1  # the model was never asked
    run = await h.current_run()
    assert (run.status, run.turn_count) == ("cancelled", 0)
    assert h.recorder.types()[-2:] == [EventType.RUN_CANCELLED, EventType.ERROR]


async def test_cancel_flag_mid_run(db: SqliteDatabase) -> None:
    class FlipAfterOne:
        def __init__(self) -> None:
            self.calls = 0

        async def __call__(self) -> bool:
            self.calls += 1
            return self.calls > 1  # turn 1 runs, then the flag appears

    # Turn 1 must be one that *continues*: a prose answer ends the run and the
    # second checkpoint is never reached.
    h = Harness(db, [ScriptedTurn.tool_calls(("bash", {})), "never"])
    await h.start()
    result = await drive(h, tools=FakeTools(), cancel=FlipAfterOne())
    assert result.status is RunOutcome.CANCELLED
    assert result.turns == 1
    assert await h.roles() == ["user", "assistant", "tool"]
    assert h.model.pending_turns == 1


async def test_task_cancellation_finalizes_and_returns(db: SqliteDatabase) -> None:
    """``task.cancel()`` (T4.5's supervisor) lands inside the stream. The loop
    records ``cancelled`` and returns instead of re-raising: a deliberate cancel
    is not a crash, and re-raising invites the supervisor to stamp ``failed``
    over the truth."""
    stalling = ScriptedTurn((TextDelta("half"), Stop(StopReason.STOP)), hang_after=1)
    h = Harness(db, [stalling])
    await h.start()
    task = asyncio.create_task(
        run_turns(h.deps(), identity=h.identity(), history=[h.user_message()])
    )
    await asyncio.sleep(0.01)  # let the stream yield its one delta, then stall
    task.cancel()
    outcome = await task

    assert isinstance(outcome, LoopResult)
    assert outcome.status is RunOutcome.CANCELLED
    assert (await h.current_run()).status == "cancelled"
    # Invariant #3's other half: a cancelled turn is never persisted as if it
    # had finished, even though the partial text already reached subscribers.
    assert await h.roles() == ["user"]
    assert EventType.TEXT_DELTA in h.recorder.types()


async def test_cancellation_wins_over_no_flag_at_next_boundary(
    db: SqliteDatabase,
) -> None:
    """The flag path and the task path must agree: both end ``cancelled`` with
    no assistant row for the interrupted turn."""
    h = Harness(db, [ScriptedTurn.tool_calls(("bash", {})), "second"])
    await h.start()

    class CancelAfterFirst:
        def __init__(self) -> None:
            self.calls = 0

        async def __call__(self) -> bool:
            self.calls += 1
            return self.calls > 1

    result = await drive(h, tools=FakeTools(), cancel=CancelAfterFirst())
    assert result.status is RunOutcome.CANCELLED
    assert await h.roles() == ["user", "assistant", "tool"]


# ---------------------------------------------------------------------------
# 预算与账务
# ---------------------------------------------------------------------------


async def test_wall_clock_exceeded_at_turn_boundary(db: SqliteDatabase) -> None:
    """One clock for both halves: the scripted client's ``delay_s`` and the
    loop's wall-clock check read the same :class:`FakeClock`, so "took too long"
    is a virtual-time fact, not a sleep."""
    clock = FakeClock()
    with clock.install():
        h = Harness(
            db,
            [ScriptedTurn.tool_calls(("bash", {})), "second"],
            wall_clock_s=1.0,
            clock=clock,
        )
        h.model.delay_s = 0.6  # two events per turn => 1.2s by turn 2's checkpoint
        await h.start()
        result = await drive(h, tools=FakeTools())
    assert result.status is RunOutcome.FAILED
    assert result.error_code == WALL_CLOCK_EXCEEDED
    assert result.turns == 1
    assert h.model.pending_turns == 1  # turn 2 was never asked for


async def test_usage_is_ledgered_once_per_turn(db: SqliteDatabase) -> None:
    usage = UsageDelta(input_tokens=100, output_tokens=20, cache_read_tokens=5)
    h = Harness(db, [ScriptedTurn.text("hi", usage=usage)])
    await h.start()
    result = await drive(h)
    assert result.total_tokens == 125
    totals = await h.usage.totals(U1)
    assert (totals.in_tok, totals.out_tok, totals.cache_read_tok) == (100, 20, 5)
    assert totals.entries == 1  # one ledger row per turn, not per event
    run = await h.current_run()
    assert (run.in_tok, run.out_tok, run.cache_read_tok, run.cost_usd) == (
        100,
        20,
        5,
        0.0,
    )
    assert h.recorder.payload(EventType.USAGE)["total_tokens"] == 125


async def test_turn_without_usage_records_nothing(db: SqliteDatabase) -> None:
    """A gateway with usage off is a supported configuration (§13.2-Q8): the
    run must still complete, with zero counters rather than a crash."""
    h = Harness(db, ["no billing info"])
    await h.start()
    result = await drive(h)
    assert result.status is RunOutcome.COMPLETED
    assert result.total_tokens == 0
    assert (await h.usage.totals(U1)).entries == 0
    assert EventType.USAGE not in h.recorder.types()


# ---------------------------------------------------------------------------
# 历史修复与一致性守卫
# ---------------------------------------------------------------------------


def test_repair_history_answers_open_calls_and_drops_strays() -> None:
    history = [
        ModelMessage.user("go"),
        ModelMessage.assistant(
            "", [ModelToolCall(id="open", name="bash", arguments="{}")]
        ),
        ModelMessage.tool_result("ghost", "answers nothing"),
    ]
    repaired, notes = repair_history(history)
    assert "repaired_unanswered_calls:1" in notes
    assert "repaired_stray_results:1" in notes
    assert check_tool_call_integrity(repaired) == ((), ())
    assert repaired[-1].tool_call_id == "open"
    assert CALL_UNANSWERED_MESSAGE in repaired[-1].content
    assert repaired[0] is history[0]  # nothing else rewritten


def test_repair_history_is_a_no_op_for_clean_history() -> None:
    clean = [
        ModelMessage.user("go"),
        ModelMessage.assistant(
            "", [ModelToolCall(id="c", name="bash", arguments="{}")]
        ),
        ModelMessage.tool_result("c", "done"),
    ]
    repaired, notes = repair_history(clean)
    assert repaired == tuple(clean)
    assert notes == ()


async def test_repaired_history_is_what_the_model_sees(db: SqliteDatabase) -> None:
    h = Harness(db, ["after repair"])
    await h.start()
    broken = [
        ModelMessage.user("go"),
        ModelMessage.assistant(
            "", [ModelToolCall(id="open", name="bash", arguments="{}")]
        ),
    ]
    result = await drive(h, history=broken)
    assert result.status is RunOutcome.COMPLETED
    sent = h.model.requests[0]
    tools = [message for message in sent.messages if message.role.value == "tool"]
    assert [message.tool_call_id for message in tools] == ["open"]
    assert h.recorder.payload(EventType.RUN_STARTED)["repair"] == [
        "repaired_unanswered_calls:1"
    ]


# ---------------------------------------------------------------------------
# 验收（T8.2）：跨重启续跑 —— 先答挂起的调用，再问模型
# ---------------------------------------------------------------------------


def _parked_history(call_id: str = "p1") -> list[ModelMessage]:
    """An assistant turn that asked for one call and never got an answer — the exact shape
    a restart leaves behind (the row was written before the wait opened)."""
    return [
        ModelMessage.user("go"),
        ModelMessage.assistant(
            "let me check", [ModelToolCall(id=call_id, name="bash", arguments="{}")]
        ),
    ]


async def test_resume_answers_the_parked_call_before_the_model_is_asked(
    db: SqliteDatabase,
) -> None:
    """The loop's half of T8.2's restart: the approved call is dispatched *first*, its
    answer is spliced behind the turn that opened it, and the model's next request is
    therefore a valid conversation rather than a hole the repair invented.

    The two assertions that separate this from an ordinary run: the tool runner is called
    before the model is (order, not just presence), and the request the model sees carries
    one tool message for that call id — a synthesized answer plus the real one would be
    two, which is the provider-invalid shape this whole path exists to avoid.
    """
    h = Harness(db, ["after the approval"])
    await h.start()
    tools = FakeTools()
    result = await run_turns(
        h.deps(tools=tools),
        identity=h.identity(),
        history=_parked_history(),
        resume=ResumePoint(
            calls=(ModelToolCall(id="p1", name="bash", arguments="{}"),)
        ),
    )
    assert result.status is RunOutcome.COMPLETED
    assert [c[0].id for c in tools.calls] == ["p1"], tools.calls
    sent = h.model.requests[0]
    answers = [m for m in sent.messages if m.role.value == "tool"]
    assert [m.tool_call_id for m in answers] == ["p1"], answers
    assert "result for bash" in answers[0].content
    assert CALL_UNANSWERED_MESSAGE not in answers[0].content
    # The resume note, so the rows beside it are interpretable later.
    assert "resumed_pending_calls:1" in result.notes
    # And the message row: the tool answer belongs to the conversation, not only to the run.
    assert (await h.roles()).count("tool") == 1


async def test_resume_splices_behind_a_steered_message(db: SqliteDatabase) -> None:
    """Placement is the point, and a steer is what makes it non-trivial: §7 lets a user
    row land between an assistant turn and its answer, and appending the resumed answer at
    the tail would put a ``tool`` message after a ``user`` one — a 400 from a strict
    gateway, i.e. a thread that can never be resumed again."""
    h = Harness(db, ["ok"])
    await h.start()
    history = [
        *_parked_history(),
        ModelMessage.user("actually, hurry"),
    ]
    result = await run_turns(
        h.deps(tools=FakeTools()),
        identity=h.identity(),
        history=history,
        resume=ResumePoint(
            calls=(ModelToolCall(id="p1", name="bash", arguments="{}"),)
        ),
    )
    assert result.status is RunOutcome.COMPLETED
    sent = h.model.requests[0]
    order = [
        m.role.value
        for m in sent.messages
        if m.role.value in ("assistant", "tool", "user")
    ]
    assert order[-2:] == ["tool", "user"], order
    assert check_tool_call_integrity(sent.messages) == ((), ())


async def test_resume_credits_the_wait_to_the_wall_clock(db: SqliteDatabase) -> None:
    """A twenty-minute approval must not be the reason the run reports
    ``wall_clock_exceeded``: the dispatcher reports the wait, and the loop takes it back
    out of the elapsed budget (T6.2's ``duration_ms`` rule, one layer up)."""
    clock = FakeClock()

    class Waited(FakeTools):
        async def run_calls(
            self, calls: Sequence[ModelToolCall]
        ) -> Sequence[ToolOutcome]:
            self.calls.append(tuple(calls))
            clock.advance(1_200.0)  # twenty minutes of somebody's attention
            return [
                ToolOutcome(call=call, content="approved", ok=True, waited_ms=1_200_000)
                for call in calls
            ]

    h = Harness(db, ["done"], wall_clock_s=900.0, clock=clock)
    await h.start()
    result = await run_turns(
        h.deps(tools=Waited()),
        identity=h.identity(),
        history=_parked_history(),
        resume=ResumePoint(
            calls=(ModelToolCall(id="p1", name="bash", arguments="{}"),)
        ),
    )
    assert result.status is RunOutcome.COMPLETED, (result.status, result.error_code)


async def test_wall_clock_still_binds_a_resumed_run_without_a_wait(
    db: SqliteDatabase,
) -> None:
    """The credit is for waiting, not a reset: a resumed run that then spends its budget
    computing still ends ``wall_clock_exceeded``."""
    clock = FakeClock()

    class Slow(FakeTools):
        async def run_calls(
            self, calls: Sequence[ModelToolCall]
        ) -> Sequence[ToolOutcome]:
            self.calls.append(tuple(calls))
            clock.advance(1_200.0)
            return [
                ToolOutcome(
                    call=call, content="late", ok=False, status="failed", code="timeout"
                )
                for call in calls
            ]

    h = Harness(db, ["never asked"], wall_clock_s=60.0, clock=clock)
    await h.start()
    result = await run_turns(
        h.deps(tools=Slow()),
        identity=h.identity(),
        history=_parked_history(),
        resume=ResumePoint(
            calls=(ModelToolCall(id="p1", name="bash", arguments="{}"),)
        ),
    )
    assert (result.status, result.error_code) == (
        RunOutcome.FAILED,
        WALL_CLOCK_EXCEEDED,
    )


async def test_a_cancelled_run_does_not_dispatch_the_approved_call(
    db: SqliteDatabase,
) -> None:
    """The cancel check runs *before* the resume dispatch: a user who cancelled while the
    question was on screen must not have the call executed by the answer that arrived
    anyway. Invariant #3, with a side effect attached."""
    h = Harness(db, ["never"])
    await h.start()
    tools = FakeTools()
    result = await run_turns(
        h.deps(tools=tools, cancel=lambda: _always()),
        identity=h.identity(),
        history=_parked_history(),
        resume=ResumePoint(
            calls=(ModelToolCall(id="p1", name="bash", arguments="{}"),)
        ),
    )
    assert result.status is RunOutcome.CANCELLED
    assert tools.calls == []


async def _always() -> bool:
    return True


async def test_resume_relaxes_the_generation_check_and_notes_it(
    db: SqliteDatabase,
) -> None:
    """The one legal run/snapshot disagreement in this file, and what it costs: the
    generation number may differ (the birth snapshot died with its process), the model may
    not, and the difference lands in the run's params note instead of in a rewrite of the
    row."""
    h = Harness(db, ["resumed"])
    await h.start()
    row = await h.current_run()
    assert row is not None and row.config_version == h.snap.version
    await h.db.write(
        lambda conn: conn.execute(
            "UPDATE run SET config_version = 3 WHERE id = ?", (h.run_id,)
        )
    )
    result = await run_turns(
        h.deps(),
        identity=h.identity(),
        history=[h.user_message()],
        resume=ResumePoint(),
    )
    assert result.status is RunOutcome.COMPLETED
    assert any(note.startswith("resumed_on_config_version") for note in result.notes), (
        result.notes
    )
    # The row keeps its birth number: a run row is a record, not a re-writable field.
    after = await h.current_run()
    assert after is not None and after.config_version == 3


async def test_a_resumed_run_still_refuses_a_different_model(
    db: SqliteDatabase,
) -> None:
    """The half of the guard a restart cannot excuse."""
    h = Harness(db, ["no"])
    await h.start()
    await h.db.write(
        lambda conn: conn.execute(
            "UPDATE run SET model = 'other' WHERE id = ?", (h.run_id,)
        )
    )
    with pytest.raises(ValueError, match="model"):
        await run_turns(
            h.deps(),
            identity=h.identity(),
            history=[h.user_message()],
            resume=ResumePoint(),
        )


async def test_run_and_snapshot_must_agree(db: SqliteDatabase) -> None:
    """§3 invariant #6's enforcement point: a run row and the context serving it
    cannot claim different capabilities."""
    h = Harness(db, ["x"])
    await h.start()

    with pytest.raises(ValueError, match="model"):
        await run_turns(
            h.deps(context=ContextBuilder(make_snapshot(model="other-model"))),
            identity=h.identity(),
            history=[],
        )
    with pytest.raises(ValueError, match="config_version"):
        await run_turns(
            h.deps(context=ContextBuilder(make_snapshot(version=2))),
            identity=h.identity(),
            history=[],
        )


async def test_missing_run_raises(db: SqliteDatabase) -> None:
    h = Harness(db, ["x"])
    await h.start()
    missing = RunTarget(principal=U1, thread_id=h.thread_id, run_id="0" * 32)
    with pytest.raises(NotFoundError):
        await run_turns(h.deps(), identity=missing, history=[])


async def test_context_refusal_surfaces_as_run_failure(db: SqliteDatabase) -> None:
    """A reload that shrank ``allowed_models`` between the endpoint's check and
    the run's turn: the loop does not substitute another model, it fails the run
    with the reason it was given."""
    from app.agent.context import ContextError

    class Refusing(ContextBuilder):
        def build(self, history: Any = ()) -> BuiltContext:  # pragma: no cover
            raise ContextError("model_not_allowed", "not allowed here")

    h = Harness(db, ["x"])
    await h.start()
    result = await drive(h, context=Refusing(h.snap), history=[])
    assert (result.status, result.error_code) == (
        RunOutcome.FAILED,
        "model_not_allowed",
    )
    assert (await h.current_run()).status == "failed"


# ---------------------------------------------------------------------------
# 不变量 #2：事件序（走真实 event_log）
# ---------------------------------------------------------------------------


async def test_event_seq_and_cursor_are_monotonic(db: SqliteDatabase) -> None:
    h = Harness(db, [ScriptedTurn.tool_calls(("bash", {})), "done"])
    await h.start()
    await drive(h, sink=h.events, tools=FakeTools())
    assert h.events.seqs == list(range(1, len(h.events.seqs) + 1))  # gapless per run
    assert h.events.cursors == sorted(h.events.cursors)
    assert len(set(h.events.cursors)) == len(h.events.cursors)  # global, no reuse


async def test_run_status_is_internal_and_deltas_are_ui(db: SqliteDatabase) -> None:
    """§12's ui/internal split: a subscriber that renders only ``ui`` events
    must not see bookkeeping noise, and must see the text."""
    h = Harness(db, ["visible text"])
    await h.start()
    await drive(h, sink=h.events)
    assert "internal" in h.events.visibilities and "ui" in h.events.visibilities
    stored = await EventLogRepo(h.db).replay(U1, h.thread_id)
    ui_types = [e.event_type for e in stored if e.visibility == "ui"]
    assert EventType.RUN_STATUS.value not in ui_types
    assert EventType.TEXT_DELTA.value in ui_types


# ---------------------------------------------------------------------------
# 结构守卫
# ---------------------------------------------------------------------------


async def test_loop_never_writes_user_messages(db: SqliteDatabase) -> None:
    """Invariant #1's boundary: the user row belongs to the endpoint (it owns
    ``client_msg_id`` idempotency); the loop writes assistant and tool rows."""
    h = Harness(db, ["reply"])
    await h.start(user_text="mine")
    await run_turns(
        h.deps(), identity=h.identity(), history=[ModelMessage.user("mine")]
    )
    rows = await h.rows()
    assert [row.role for row in rows] == ["user", "assistant"]
    assert rows[0].parts[0].payload["text"] == "mine"


async def test_history_argument_is_not_mutated(db: SqliteDatabase) -> None:
    h = Harness(db, [ScriptedTurn.tool_calls(("bash", {})), "done"])
    await h.start()
    given = [ModelMessage.user("go")]
    await drive(h, history=given, tools=FakeTools())
    assert given == [ModelMessage.user("go")]


async def test_catalog_degradations_reach_the_result_once(db: SqliteDatabase) -> None:
    """``ContextBuilder`` re-reports its catalog notes on *every* turn; the run's
    notes must say each thing once, or params_json becomes a pile."""
    h = Harness(
        db,
        [
            ScriptedTurn.tool_calls(("bash", {})),
            ScriptedTurn.tool_calls(("bash", {})),
            "done",
        ],
    )
    await h.start()
    # Two tool-call turns: without dedupe the same degradation is reported once
    # per turn, and params_json becomes a pile nobody reads.
    result = await drive(h)
    assert result.notes.count("tools_unwired") == 1
    assert result.notes == tuple(dict.fromkeys(result.notes))


async def test_terminal_state_is_absorbing(db: SqliteDatabase) -> None:
    """A supervisor re-stamping the same terminal state is a no-op, so T4.5's
    crash handler cannot turn a cancelled run into a failed one."""
    h = Harness(db, ["hi"])
    await h.start()
    await drive(h)
    before = await h.current_run()
    again = await h.runs.set_status(U1, h.run_id, "completed")
    assert (again.status, again.finished_at) == (before.status, before.finished_at)
    assert before.status in RUN_TERMINAL


def test_run_outcome_values_match_the_repo_vocabulary() -> None:
    assert {outcome.value for outcome in RunOutcome} <= RUN_TERMINAL


def test_loop_never_needs_a_message_shape_it_cannot_build() -> None:
    """A guard against the classic mistake: an empty assistant turn is not
    sendable, and the loop's persistence must be the one that refuses it."""
    with pytest.raises(ModelShapeError):
        ModelMessage.assistant("")


class DanglingStream:
    """A :class:`app.agent.model.ModelClient` that ends the stream without a
    ``Stop`` — the one shape :class:`app.agent.model.ModelStreamError` exists
    for. Scripted turns cannot express it (T4.1 refuses an unterminated script
    at construction, which is the point), so the scenario needs its own client.
    """

    def __init__(self, text: str) -> None:
        self.text = text

    async def stream(self, req: Any) -> Any:
        # A coroutine returning the iterator, per §4's calling convention
        # (`stream = await client.stream(req)`) — an async-generator method
        # would not satisfy it.
        return self._events()

    async def _events(self) -> Any:
        yield TextDelta(self.text)


# ---------------------------------------------------------------------------
# 覆盖到的边角：默认 sink、AppError 分类、终态写不进时的行为
# ---------------------------------------------------------------------------


async def test_default_sink_still_persists_rows(db: SqliteDatabase) -> None:
    """Nobody watching (a CLI driver, a background backfill): events are
    optional, durability is not. The rows and the terminal state must be the
    same as with a subscriber."""
    from app.db.messages import (
        MessageRepo,  # local import: this test builds deps by hand
    )

    h = Harness(db, ["quietly"])
    await h.start()
    deps = LoopDeps(
        runs=h.runs,
        messages=h.messages,
        usage=h.usage,
        context=h.context,
        model=h.model,
        clock=h.clock,
    )
    result = await run_turns(deps, identity=h.identity(), history=[h.user_message()])
    assert result.status is RunOutcome.COMPLETED
    assert result.ok
    assert await h.roles() == ["user", "assistant"]
    assert (await h.current_run()).status == "completed"
    assert isinstance(h.messages, MessageRepo)


async def test_app_error_from_the_write_path_keeps_its_code(db: SqliteDatabase) -> None:
    """A repo refusing the write (the thread was archived mid-run) is a
    designed failure: the run takes the exception's own code rather than
    ``internal_error``, so the report says what actually stopped it."""
    from app.core.errors import ConflictError

    class RefusingSink(Recorder):
        async def emit(
            self,
            event_type: EventType,
            payload: Mapping[str, Any],
            *,
            visibility: str = "ui",
        ) -> None:
            if event_type is EventType.TEXT_DELTA:
                raise ConflictError("thread is archived")
            await super().emit(event_type, payload, visibility=visibility)

    h = Harness(db, ["interrupted write"])
    await h.start()
    sink = RefusingSink()
    result = await drive(h, sink=sink)
    assert (result.status, result.error_code) == (RunOutcome.FAILED, "conflict")
    assert (await h.current_run()).status == "failed"


async def test_every_emit_failing_still_ends_the_run_and_keeps_the_bug(
    db: SqliteDatabase,
) -> None:
    """The worst designed-for case: a subscriber that cannot accept anything,
    plus a genuine bug underneath it.

    Two properties, both worth the test: the row reaches a terminal state
    (``set_status`` is a DB write and does not depend on the sink), and the
    *original* exception is what propagates — cleanup must not replace the bug
    we need to find with a second, unrelated "could not emit" failure.
    """

    class BrokenSink:
        def __init__(self) -> None:
            self.attempts = 0

        async def emit(
            self,
            event_type: EventType,
            payload: Mapping[str, Any],
            *,
            visibility: str = "ui",
        ) -> None:
            self.attempts += 1
            raise RuntimeError("sink is down")

    h = Harness(db, ["boom"])
    await h.start()
    broken = BrokenSink()
    with pytest.raises(RuntimeError, match="sink is down"):
        await drive(h, sink=broken)
    run = await h.current_run()
    assert (run.status, run.error_code) == ("failed", INTERNAL_ERROR)
    assert broken.attempts >= 2  # the announcer and the terminal write both tried


async def test_resumed_run_keeps_its_spent_budget(db: SqliteDatabase) -> None:
    """T8 resumes an interrupted run on the *same* row, so §8.10's turn budget
    is cumulative per run, not per loop invocation: a run that already spent all
    of it may not spend it again."""
    h = Harness(db, ["should never be asked"], max_turns=3)
    await h.start()
    for _ in range(3):
        await h.runs.bump_turn(U1, h.run_id)
    result = await drive(h)
    assert (result.status, result.error_code) == (RunOutcome.FAILED, MAX_TURNS_EXCEEDED)
    assert result.turns == 3
    assert h.model.requests == ()  # the budget was already spent


# ---------------------------------------------------------------------------
# 评审后补的回归：终态不可被改写、消息必须被关闭、runner 结果必须收敛
# ---------------------------------------------------------------------------


async def test_terminal_event_failure_cannot_reclassify_a_completed_run(
    db: SqliteDatabase,
) -> None:
    """A sink that raises only on the terminal event must not be able to turn a
    finished run into a failed one. Before this was fixed, the emit sat inside
    the loop's ``except Exception`` reach: the answer was persisted, the row said
    ``completed``, and then the handler stamped ``failed/internal_error`` over it
    and emitted a *second* terminal event on the same stream."""

    class FailsOnTerminal(Recorder):
        async def emit(
            self,
            event_type: EventType,
            payload: Mapping[str, Any],
            *,
            visibility: str = "ui",
        ) -> None:
            if event_type is EventType.RUN_FINISHED:
                raise RuntimeError("subscriber went away")
            await super().emit(event_type, payload, visibility=visibility)

    h = Harness(db, ["the answer"])
    await h.start()
    sink = FailsOnTerminal()
    result = await drive(h, sink=sink)

    assert result.status is RunOutcome.COMPLETED
    run = await h.current_run()
    assert (run.status, run.error_code) == ("completed", None)
    assert await h.roles() == ["user", "assistant"]  # the answer survived
    assert EventType.RUN_FAILED not in sink.types()  # no second terminal event
    assert sink.types().count(EventType.MESSAGE_COMPLETED) == 1


async def test_open_message_is_closed_when_the_turn_fails(db: SqliteDatabase) -> None:
    """A client that opened a bubble on ``message.started`` needs a closing
    signal even when the turn dies: the text it streamed was never persisted, and
    without this the bubble hangs open forever while the transcript on reload
    shows nothing."""
    h = Harness(db, [ScriptedTurn((UsageDelta(input_tokens=1), Stop(StopReason.STOP)))])
    await h.start()
    result = await drive(h)
    assert result.error_code == EMPTY_RESPONSE
    types = h.recorder.types()
    assert types[-3:] == [
        EventType.MESSAGE_COMPLETED,
        EventType.RUN_FAILED,
        EventType.ERROR,
    ]
    aborted = h.recorder.payload(EventType.MESSAGE_COMPLETED)
    assert aborted["status"] == "aborted"
    assert "message_id" not in aborted  # nothing was persisted
    assert aborted["reason"] == EMPTY_RESPONSE


async def test_open_message_is_closed_on_cancellation(db: SqliteDatabase) -> None:
    stalling = ScriptedTurn((TextDelta("half"), Stop(StopReason.STOP)), hang_after=1)
    h = Harness(db, [stalling])
    await h.start()
    task = asyncio.create_task(
        run_turns(h.deps(), identity=h.identity(), history=[h.user_message()])
    )
    await asyncio.sleep(0.01)
    task.cancel()
    await task
    types = h.recorder.types()
    assert types[-3:] == [
        EventType.MESSAGE_COMPLETED,
        EventType.RUN_CANCELLED,
        EventType.ERROR,
    ]
    assert h.recorder.payload(EventType.MESSAGE_COMPLETED)["status"] == "aborted"


async def test_completed_turn_reports_its_message_id_once(db: SqliteDatabase) -> None:
    h = Harness(db, ["fine"])
    await h.start()
    result = await drive(h)
    completed = [p for t, p in h.recorder.events if t is EventType.MESSAGE_COMPLETED]
    assert len(completed) == 1
    assert completed[0]["message_id"] == result.message_ids[0]
    assert "status" not in completed[0]  # only aborted completions carry it


async def test_runner_outcomes_for_unknown_or_duplicate_calls_are_dropped(
    db: SqliteDatabase,
) -> None:
    """A dispatcher that answers a call nobody made (or one twice) would put a
    *stray* tool message into the live context — and then every later request for
    the thread is a provider 400. One buggy outcome must not be able to do that."""

    class Hallucinating(FakeTools):
        async def run_calls(
            self, calls: Sequence[ModelToolCall]
        ) -> Sequence[ToolOutcome]:
            good = await super().run_calls(calls)
            return [
                *good,
                ToolOutcome(
                    call=ModelToolCall(id="never-asked", name="bash", arguments="{}"),
                    content="invented",
                ),
                good[0],  # and the same call answered twice
            ]

    h = Harness(db, [ScriptedTurn.tool_calls(("bash", {})), "ok"])
    await h.start()
    result = await drive(h, tools=Hallucinating())
    assert "tool_runner_unexpected_results:2" in result.notes
    rows = await h.rows()
    assert await h.roles() == ["user", "assistant", "tool", "assistant"]
    assert rows[2].parts[0].payload["call_id"] == "call_0"
    unanswered, stray = check_tool_call_integrity(render_history(rows).messages)
    assert (unanswered, stray) == ((), ())


async def test_spilled_artifact_id_reaches_the_message_part(db: SqliteDatabase) -> None:
    """T6.2's dispatcher truncates what the model sees and stores the whole output;
    the id has to land in ``message_part.artifact_id`` so the trace UI (T10.4) and
    ``GET /workspaces/current/file`` can fetch the part nobody can re-read from the
    transcript. A column that stayed NULL for every spill would make the artifact
    row an orphan the audit trail cannot reach."""

    h = Harness(db, [ScriptedTurn.tool_calls(("bash", {})), "ok"])
    await h.start()
    # A real artifact row, because message_part.artifact_id is a foreign key: the
    # FK firing here is the point of the column, and a test that invented an id
    # would be asserting a shape the database refuses.
    stored = await ArtifactStore(db, db.path.parent).put(
        U1, b"x" * 6400, kind="tool_output", run_id=h.run_id
    )

    class Spilling(FakeTools):
        async def run_calls(
            self, calls: Sequence[ModelToolCall]
        ) -> Sequence[ToolOutcome]:
            return [
                ToolOutcome(
                    call=call,
                    content="head…[4000 bytes omitted of 6400]",
                    ok=True,
                    artifact_id=stored.id,
                )
                for call in calls
            ]

    result = await drive(h, tools=Spilling())
    assert result.status == "completed"
    rows = await h.rows()
    tool_part = rows[2].parts[0]
    assert tool_part.artifact_id == stored.id
    assert tool_part.payload["content"].startswith("head…")
    # The model-facing text is still the truncated sentence, wrapped (§8.5).
    rendered = render_history(rows).messages
    assert "bytes omitted" in rendered[2].content


async def test_truncation_mid_tool_call_is_reported_not_continued(
    db: SqliteDatabase,
) -> None:
    """`finish_reason=length` while streaming call arguments means the arguments
    are incomplete JSON. Answering them spends more turns on a call that was
    never finished; reporting truncation is the honest outcome (and the open call
    is repaired on the next run)."""
    truncated_call = ScriptedTurn(
        (
            TextDelta("let me"),
            ToolCallDelta(index=0, call_id="call_0", name="bash"),
            ToolCallDelta(index=0, arguments_delta='{"command": "ls'),
            Stop(StopReason.LENGTH),
        )
    )
    h = Harness(db, [truncated_call, "never reached"])
    await h.start()
    result = await drive(h, tools=FakeTools())
    assert (result.status, result.error_code) == (RunOutcome.FAILED, RESPONSE_TRUNCATED)
    assert h.recorder.payload(EventType.RUN_FAILED)["details"] == {
        "max_tokens": None,
        "truncated_tool_calls": 1,
    }
    assert await h.roles() == ["user", "assistant"]  # no tool row was invented
    assert h.model.pending_turns == 1
    # The next run over the same rows repairs the hole instead of 400-ing.
    repaired, notes = repair_history(render_history(await h.rows()).messages)
    assert "repaired_unanswered_calls:1" in notes
    assert check_tool_call_integrity(repaired) == ((), ())


def test_repair_inserts_answers_behind_the_call_that_needs_them() -> None:
    """A steering message can land after a cancelled run (§7), so the open call
    is not always the last message. Appending synthetic answers at the tail would
    produce a history strict gateways reject — the repair must not be the thing
    that makes the thread unresumable."""
    history = [
        ModelMessage.user("go"),
        ModelMessage.assistant(
            "", [ModelToolCall(id="c1", name="bash", arguments="{}")]
        ),
        ModelMessage.user("actually, do this instead"),
    ]
    repaired, notes = repair_history(history)
    assert notes == ("repaired_unanswered_calls:1",)
    assert [message.role.value for message in repaired] == [
        "user",
        "assistant",
        "tool",
        "user",
    ]
    assert repaired[2].tool_call_id == "c1"
    assert check_tool_call_integrity(repaired) == ((), ())


async def test_budget_comes_from_the_run_row(db: SqliteDatabase) -> None:
    """§6's ``run.max_turns`` is the grant recorded at create; a reload between
    create and the loop must not retroactively change what a live run may spend
    (invariant #6). The disagreement is reported, not refused."""
    h = Harness(db, ["hi"], max_turns=9)  # snapshot says 9
    await h.start(max_turns=2)  # the row was granted 2
    result = await drive(h)
    assert result.status is RunOutcome.COMPLETED
    assert "turn_budget_from_row:2" in result.notes
    assert h.recorder.payload(EventType.RUN_STARTED)["turn_budget"] == 2


async def test_params_json_holds_the_terminal_audit_snapshot(
    db: SqliteDatabase,
) -> None:
    """The notes and the resolved parameters have to outlive the event stream:
    after retention trimming (T13.5) the run row is all a post-mortem has."""
    h = Harness(db, [ScriptedTurn.tool_calls(("bash", {})), "done"])
    await h.start()
    result = await drive(h)
    run = await h.current_run()
    assert run.params["status"] == "completed"
    assert run.params["turns"] == result.turns
    assert "tools_unwired" in run.params["notes"]
    assert run.params["model"] == "m"
    assert run.params["config_version"] == 1
    assert run.params["estimated_input_tokens"] > 0
    assert MARKER not in repr(run.params)  # §8.6: no prompt content


async def test_dead_database_leaves_the_row_active_for_reconciliation(
    db: SqliteDatabase,
) -> None:
    """The last fallback: the terminal write itself cannot happen.

    The original exception must be what propagates (it is the failure worth
    finding), and the row stays active — exactly the state T4.5's restart
    reconciliation is defined for (invariant #4). Swallowing the real error to
    report a cleanup error would be the worse outcome, and so would stamping a
    status the DB refused.
    """

    class DeadWrites(RunRepo):
        async def set_status(self, *args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("db is down")

    h = Harness(db, ["never"])
    await h.start()
    with pytest.raises(RuntimeError, match="db is down"):
        await drive(h, runs=DeadWrites(h.db))
    assert (await h.current_run()).status == "pending"


def test_splice_keeps_an_unopened_answer_visible_at_the_tail() -> None:
    """The one branch of :func:`_splice_tool_results` that a well-behaved caller never
    reaches: an outcome whose call no assistant turn opened. Dropping it would be quieter
    and wrong — the next integrity check reports a *stray result*, which is a fact,
    instead of an answer that simply never existed."""
    call = ModelToolCall(id="ghost", name="bash", arguments="{}")
    outcome = ToolOutcome(call=call, content="answered", ok=True)
    context = [ModelMessage.user("go")]
    out = _splice_tool_results(context, [outcome])
    assert out[-1].role.value == "tool" and out[-1].tool_call_id == "ghost"
    unanswered, stray = check_tool_call_integrity(out)
    assert tuple(stray) == ("ghost",) and not unanswered, (unanswered, stray)


def test_preview_reports_nothing_as_nothing() -> None:
    """``None`` and ``""`` are two facts on a card: a tool that returned nothing versus a
    result with nothing to show. The helper is the only place that decides."""
    assert _preview("") is None
    assert _preview("x") == "x"


# ---------------------------------------------------------------------------
# T8.6：运行中引导 —— turn 边界注入
# ---------------------------------------------------------------------------


class ScriptedSteers:
    """A :class:`~app.agent.loop.SteerSource` that replays a script of batches.

    The loop's own tests should not need a thread, a run row, or a database to say "a note
    arrives between turn 1 and turn 2" — the same reason :class:`FakeTools` exists. What the
    script does fix is **consumption**: a batch is returned once, so a loop that asked twice
    for the same note would get nothing back and the test would see one injection. That is
    the property the seam promises, and it is what this double enforces rather than documents.
    """

    def __init__(self, *batches: Sequence[SteerMessage]) -> None:
        self._batches: deque[Sequence[SteerMessage]] = deque(batches)
        self.calls = 0
        self.queued: list[SteerMessage] = []

    async def take(self) -> Sequence[SteerMessage]:
        self.calls += 1
        if self._batches:
            return self._batches.popleft()
        return ()


def note(message_id: str, text: str) -> SteerMessage:
    return SteerMessage(message_id=message_id, content=text)


async def test_a_note_is_injected_at_the_next_turn_boundary(
    db: SqliteDatabase,
) -> None:
    """The acceptance criterion, at loop level: a note queued while turn 1 runs is in the
    request that carries turn 2 — not dropped, and not injected into the turn it arrived
    during (the model is mid-stream there; nothing reads the queue until the stream closes)."""
    steers = ScriptedSteers((), (note("m1", "use the v2 endpoint"),), ())
    h = Harness(db, [ScriptedTurn.tool_calls(("bash", {})), "noted"])
    await h.start()
    result = await drive(h, tools=FakeTools(), steers=steers)

    assert result.status is RunOutcome.COMPLETED
    first, second = h.model.requests[0], h.model.requests[1]
    assert [
        m.content for m in first.messages if m.content == "use the v2 endpoint"
    ] == []
    adopted = [m for m in second.messages if m.content == "use the v2 endpoint"]
    assert len(adopted) == 1, second.messages
    assert adopted[0].role.value == "user"
    # Asked twice: the boundary before turn 1 (empty) and the one before turn 2 (the note).
    assert steers.calls == 2


async def test_a_note_lands_after_the_answer_it_waited_behind(
    db: SqliteDatabase,
) -> None:
    """Placement, stated as the rule the provider enforces: a ``user`` row must not sit
    between an assistant turn and the ``tool`` answer it opened. The note was queued while
    that call was running, so at the boundary the answer is already in — and the note falls
    behind it, which is both sendable and the order the reader experienced."""
    steers = ScriptedSteers((), (note("m1", "hurry it up"),), ())
    h = Harness(db, [ScriptedTurn.tool_calls(("bash", {})), "done"])
    await h.start()
    await drive(h, tools=FakeTools(), steers=steers)

    roles = [m.role.value for m in h.model.requests[1].messages]
    assert roles == ["system", "user", "assistant", "tool", "user"], roles


async def test_two_notes_at_one_boundary_are_one_frame(db: SqliteDatabase) -> None:
    """The frame is per boundary, not per row: a person who typed two clarifications while a
    tool ran made two rows and the model reads them together. A per-row frame would make the
    client guess whether "adopted" meant one of them or the pair."""
    steers = ScriptedSteers(
        (),
        (
            note("m1", "first"),
            note("m2", "second, and drop the first"),
        ),
        (),
    )
    h = Harness(db, [ScriptedTurn.tool_calls(("bash", {})), "ok"])
    await h.start()
    await drive(h, tools=FakeTools(), steers=steers)

    frame = h.recorder.payload(EventType.MESSAGE_STEERED)
    assert frame == {
        "turn": 2,
        "message_ids": ["m1", "m2"],
        "chars": len("first") + len("second, and drop the first"),
    }
    texts = [m.content for m in h.model.requests[1].messages if m.role.value == "user"]
    assert texts == ["do the thing", "first", "second, and drop the first"], texts


async def test_steering_records_one_stable_note(db: SqliteDatabase) -> None:
    """Notes are read at every boundary, so a per-boundary note code would put five lines in
    ``run.params_json`` for one long run (``_merge_notes`` dedupes identical strings only).
    The stable code answers the operator's question — was this run steered — and the frames
    answer when."""
    steers = ScriptedSteers(
        (), (note("m1", "one"),), (note("m2", "two"),), (note("m3", "three"),)
    )
    h = Harness(
        db,
        [
            ScriptedTurn.tool_calls(("bash", {})),
            ScriptedTurn.tool_calls(("bash", {})),
            "done",
        ],
    )
    await h.start()
    result = await drive(h, tools=FakeTools(), steers=steers)

    assert result.notes.count(STEERED_NOTE) == 1
    run = await h.current_run()
    assert run.params["notes"].count(STEERED_NOTE) == 1
    # Boundaries exist only where another turn is about to be asked: three turns, three
    # checkpoints, and the empty batch at the head of the script consumed the first one.
    assert [
        f["turn"] for _, f in h.recorder.events if _ == EventType.MESSAGE_STEERED
    ] == [
        2,
        3,
    ]


async def test_an_unsteerable_run_reads_nothing(db: SqliteDatabase) -> None:
    """``steers=None`` is a deployment posture, not a missing wire: no frame, no note, and no
    cost at the boundary. A run that silently invented notes would be the worse bug; a run
    that silently *refused* them is what the assembly says it built."""
    h = Harness(db, [ScriptedTurn.tool_calls(("bash", {})), "done"])
    await h.start()
    result = await drive(h, tools=FakeTools())

    assert STEERED_NOTE not in result.notes
    assert EventType.MESSAGE_STEERED not in h.recorder.types()


async def test_a_cancelled_run_does_not_ask_the_queue(db: SqliteDatabase) -> None:
    """Order at the boundary is cancel → wall clock → steers. A run that is over has no next
    request to put a note in, so reading the queue there would both cost a read and let the
    endpoint report a note as queued into a run that will never read it."""
    steers = ScriptedSteers((note("m1", "too late"),))
    h = Harness(db, ["never"])
    await h.start()

    async def cancelled() -> bool:
        return True

    result = await run_turns(
        h.deps(cancel=cancelled, steers=steers),
        identity=h.identity(),
        history=[h.user_message()],
    )
    assert result.status is RunOutcome.CANCELLED
    assert steers.calls == 0


async def test_a_wall_clock_exit_does_not_ask_the_queue(db: SqliteDatabase) -> None:
    """Same rule as cancellation, reached by the other exit: the budget check precedes the
    steering read because both are answers to "may this run spend another request", and a run
    that may not must not be told it has work to do."""
    clock = FakeClock()

    class SlowTools(FakeTools):
        """The budget is spent inside a turn, which is the only way it is ever spent."""

        async def run_calls(
            self, calls: Sequence[ModelToolCall]
        ) -> Sequence[ToolOutcome]:
            clock.advance(20.0)
            return await super().run_calls(calls)

    # The note is queued for the *second* boundary — the one the budget closes the run at.
    steers = ScriptedSteers((), (note("m1", "still here"),))
    h = Harness(
        db,
        [ScriptedTurn.tool_calls(("bash", {})), "unreached"],
        wall_clock_s=10.0,
        clock=clock,
    )
    await h.start()

    result = await run_turns(
        h.deps(tools=SlowTools(), steers=steers),
        identity=h.identity(),
        history=[h.user_message()],
    )
    assert (result.status, result.error_code) == (
        RunOutcome.FAILED,
        WALL_CLOCK_EXCEEDED,
    )
    # One read: the boundary before turn 1, which was still inside the budget. The exiting
    # boundary never asked — and the note it did not ask about was never injected, so no
    # frame claims a read that did not happen.
    assert steers.calls == 1
    assert len(h.model.requests) == 1, "the second turn was never asked"
    assert EventType.MESSAGE_STEERED not in h.recorder.types()


async def test_a_broken_queue_fails_the_run_instead_of_losing_the_note(
    db: SqliteDatabase,
) -> None:
    """A queue that cannot answer is not a queue that is empty. The user was told the note was
    stored; reporting "no notes" would let the run complete while silently ignoring them, so
    the read error travels to the loop's own classification instead (and the run row ends
    terminal either way — invariant #4)."""

    class Broken:
        def __init__(self) -> None:
            self.calls = 0

        async def take(self) -> Sequence[SteerMessage]:
            self.calls += 1
            raise RuntimeError("queue read failed")

    broken = Broken()
    h = Harness(db, [ScriptedTurn.tool_calls(("bash", {})), "unreached"])
    await h.start()
    with pytest.raises(RuntimeError, match="queue read failed"):
        await drive(h, tools=FakeTools(), steers=broken)

    assert broken.calls == 1
    run = await h.current_run()
    assert (run.status, run.error_code) == ("failed", INTERNAL_ERROR)


# —— regroup_tool_answers: the pure placement rule ——


def test_regroup_moves_the_answer_above_an_interrupting_note() -> None:
    history = [
        ModelMessage.user("go"),
        ModelMessage.assistant(
            "", (ModelToolCall(id="c1", name="bash", arguments="{}"),)
        ),
        ModelMessage.user("actually, hurry"),
        ModelMessage.tool_result("c1", "done"),
    ]
    out, moved = regroup_tool_answers(history)
    assert moved == 1
    assert [m.role.value for m in out] == ["user", "assistant", "tool", "user"]
    assert out[2].tool_call_id == "c1"
    assert check_tool_call_integrity(out) == ((), ())


def test_regroup_is_a_noop_on_well_formed_history() -> None:
    history = [
        ModelMessage.user("go"),
        ModelMessage.assistant(
            "", (ModelToolCall(id="c1", name="bash", arguments="{}"),)
        ),
        ModelMessage.tool_result("c1", "done"),
        ModelMessage.assistant("finished"),
    ]
    out, moved = regroup_tool_answers(history)
    assert moved == 0
    assert out == tuple(history)


def test_regroup_keeps_relative_order_of_answers_and_notes() -> None:
    """Two answers and two notes interleaved: the answers keep *their* order (the model's
    call order), the notes keep theirs (what the user typed first). Sorting either by
    anything else would re-write the conversation."""
    history = [
        ModelMessage.assistant(
            "",
            (
                ModelToolCall(id="c1", name="bash", arguments="{}"),
                ModelToolCall(id="c2", name="bash", arguments="{}"),
            ),
        ),
        ModelMessage.tool_result("c1", "one"),
        ModelMessage.user("note A"),
        ModelMessage.tool_result("c2", "two"),
        ModelMessage.user("note B"),
    ]
    out, moved = regroup_tool_answers(history)
    assert [m.role.value for m in out] == [
        "assistant",
        "tool",
        "tool",
        "user",
        "user",
    ]
    assert [m.content for m in out if m.role.value == "user"] == ["note A", "note B"]
    assert moved == 1  # only note A crossed an answer


def test_regroup_leaves_an_answer_for_another_turn_alone() -> None:
    """The bound of the rule: a tool row this opener did not call is not this turn's business.
    Pulling it up would invent a pairing that never existed; the integrity check calls it
    stray, and that is the fact worth keeping visible."""
    call = (ModelToolCall(id="c1", name="bash", arguments="{}"),)
    history = [
        ModelMessage.assistant("", call),
        ModelMessage.user("note"),
        ModelMessage.tool_result("other", "not mine"),
    ]
    out, moved = regroup_tool_answers(history)
    assert moved == 0
    assert [m.role.value for m in out] == ["assistant", "user", "tool"]


def test_regroup_stops_at_the_next_assistant_turn() -> None:
    """The scan window is one turn. A note after the *next* assistant message belongs to
    that later turn, and an answer cannot be dragged across a turn boundary to meet it."""
    history = [
        ModelMessage.assistant(
            "", (ModelToolCall(id="c1", name="bash", arguments="{}"),)
        ),
        ModelMessage.assistant("later"),
        ModelMessage.tool_result("c1", "late answer"),
    ]
    out, moved = regroup_tool_answers(history)
    assert moved == 0
    assert [m.role.value for m in out] == ["assistant", "assistant", "tool"]


async def test_repair_reports_a_regrouped_history(db: SqliteDatabase) -> None:
    """The two repairs are counted separately because they describe different accidents:
    ``regrouped_tool_answers`` means the rows exist and were in the wrong order (a note
    landed mid-turn), ``repaired_unanswered_calls`` means a row is missing (a run died)."""
    history = [
        ModelMessage.user("go"),
        ModelMessage.assistant(
            "", (ModelToolCall(id="c1", name="bash", arguments="{}"),)
        ),
        ModelMessage.user("hurry"),
        ModelMessage.tool_result("c1", "done"),
    ]
    repaired, notes = repair_history(history)
    assert "regrouped_tool_answers:1" in notes, notes
    assert "repaired_unanswered_calls:1" not in notes, notes
    assert check_tool_call_integrity(repaired) == ((), ())


async def test_a_steered_history_replays_in_the_live_order(
    db: SqliteDatabase,
) -> None:
    """The invariant this whole milestone risks, tested end-to-end through one run.

    A note is written **while a tool is executing**, so the rows come out
    ``[user, assistant, note, tool]`` while the live context is
    ``[user, assistant, tool, note]``. If replay did not regroup, the thread would become
    unresumable at exactly the moment steering was used — and the guard
    "在世轮次与重放历史逐字节相同" would be false for steered runs, which is the only kind of
    run `/steer` touches.

    Nothing is faked here: a real :class:`app.agent.steering.SteerQueue` reads real rows
    written by a real repository, and the comparison is between what the model was sent and
    what a later run rebuilds from the log.
    """
    from app.agent.steering import SteerQueue

    h = Harness(db, [ScriptedTurn.tool_calls(("bash", {})), "done"])
    await h.start()
    queue = SteerQueue(h.messages, U1, h.run_id, watermark=1)

    class SteerDuringTool(FakeTools):
        """The endpoint's write, arriving inside the turn — the race, not a script of it."""

        async def run_calls(
            self, calls: Sequence[ModelToolCall]
        ) -> Sequence[ToolOutcome]:
            await h.messages.append(
                U1,
                h.thread_id,
                role="user",
                parts=[
                    PartInput(
                        type="text",
                        payload=steer_text_part_payload("and use the short form"),
                    )
                ],
                run_id=h.run_id,
            )
            return await super().run_calls(calls)

    live = await run_turns(
        h.deps(tools=SteerDuringTool(), steers=queue),
        identity=h.identity(),
        history=render_history(await h.rows()).messages,
    )
    assert live.status is RunOutcome.COMPLETED

    injected = [
        m for m in h.model.requests[1].messages if m.content == "and use the short form"
    ]
    assert len(injected) == 1, "the note reached the model exactly once"

    rows = await h.rows()
    assert [r.role for r in rows] == [
        "user",
        "assistant",
        "user",
        "tool",
        "assistant",
    ], "the note's row really did land between the call and its answer"
    rebuilt, notes = repair_history(render_history(rows).messages)
    assert "regrouped_tool_answers:1" in notes
    assert check_tool_call_integrity(rebuilt) == ((), ())
    # The request carries the assembled system prompt on top; the comparison is about the
    # conversation under it (§4's identity claim is about history, not about the prompt).
    live_turn = [m for m in h.model.requests[1].messages if m.role.value != "system"]
    # `rebuilt` is one row longer than the request it must match: the answer that turn
    # produced is in the log by now. The claim is about the prefix — the note sits where the
    # live context put it, after the answer it waited behind.
    assert [m.role.value for m in rebuilt] == [m.role.value for m in live_turn] + [
        "assistant"
    ], (rebuilt, live_turn)
    assert [m.content for m in rebuilt][: len(live_turn)] == [
        m.content for m in live_turn
    ]


async def test_a_resumed_history_reports_the_notes_it_carried(
    db: SqliteDatabase,
) -> None:
    """T8.6's awkward half: when a note is adopted by the rebuild rather than by the queue,
    the queue never sees it — and a panel left showing "queued" for a sentence the model has
    already been sent is saying something false.

    So the resuming caller names the rows it rendered (:class:`SteeredAdoption`) and the loop
    reports them at the first boundary. The two assertions that keep this honest: the frame
    exists, and the note was **not appended twice** (one user row with that text in the
    request, not two)."""
    steers = ScriptedSteers()  # nothing new; the note came in through `history`
    history = [
        ModelMessage.user("go"),
        ModelMessage.assistant(
            "", (ModelToolCall(id="p1", name="bash", arguments="{}"),)
        ),
        ModelMessage.user("keep it brief"),
    ]
    h = Harness(db, ["ok"])
    await h.start()
    # The row's own counter says one turn was already spent (which is what a resume inherits:
    # §4's "已花的轮次不许重新领一遍"), so the boundary that reports the notes is turn 2.
    await h.runs.bump_turn(U1, h.run_id)
    result = await run_turns(
        h.deps(tools=FakeTools(), steers=steers),
        identity=h.identity(),
        history=history,
        resume=ResumePoint(
            calls=(ModelToolCall(id="p1", name="bash", arguments="{}"),),
            adopted_steers=SteeredAdoption(message_ids=("n-9",), chars=13),
        ),
    )
    assert result.status is RunOutcome.COMPLETED

    frame = h.recorder.payload(EventType.MESSAGE_STEERED)
    assert frame == {"turn": 2, "message_ids": ["n-9"], "chars": 13}
    assert STEERED_NOTE in result.notes
    sent = h.model.requests[-1].messages
    assert [m.content for m in sent if m.content == "keep it brief"] == [
        "keep it brief"
    ]


async def test_a_resume_with_nothing_adopted_sends_no_frame(
    db: SqliteDatabase,
) -> None:
    """The empty case must stay silent: an adoption of no rows is "nothing was carried", and a
    frame naming nothing would mark notes as read by inference."""
    h = Harness(db, ["ok"])
    await h.start()
    await run_turns(
        h.deps(tools=FakeTools(), steers=ScriptedSteers()),
        identity=h.identity(),
        history=_parked_history(),
        resume=ResumePoint(
            calls=(ModelToolCall(id="p1", name="bash", arguments="{}"),),
            adopted_steers=SteeredAdoption(message_ids=(), chars=0),
        ),
    )
    assert EventType.MESSAGE_STEERED not in h.recorder.types()
