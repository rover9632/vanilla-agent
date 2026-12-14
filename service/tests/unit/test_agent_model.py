"""Unit tests for app.agent.model (docs/plan.md T4.1).

Verification column, item by item:

* **script replay order** — turn n answers call n, events arrive in script
  order, requests are recorded in order, running out is loud, ``queue()``
  extends mid-test, and the delay goes through the injectable clock;
* **Stop semantics** — Stop must be terminal and must be present, at three
  layers: scripted-construction validation, fold-time enforcement, and the
  error/cancellation path (a stream that dies or gets cancelled produces no
  turn).

The rest of the file covers what those two items cannot pin on their own:
delta assembly (the fold's real work — parallel calls, contradiction
detection, arguments kept as raw text), DTO invariants, request-integrity
detection, the ``finish_reason`` mapping T4.2 will use, and the error
vocabulary staying out of the HTTP registry.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence

import pytest

from app.agent.model import (
    ModelClient,
    ModelEvent,
    ModelImagePart,
    ModelMessage,
    ModelRequest,
    ModelRole,
    ModelShapeError,
    ModelStreamError,
    ModelTool,
    ModelToolCall,
    ModelTurn,
    ReasoningDelta,
    ScriptedModelClient,
    ScriptedTurn,
    ScriptExhaustedError,
    Stop,
    StopReason,
    TextDelta,
    ToolCallDelta,
    TurnFolder,
    UsageDelta,
    check_tool_call_integrity,
    fold_model_events,
    fold_model_stream,
)
from app.core.clock import FakeClock
from app.core.errors import AppError, ProviderError

# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

CONTENT_MARKER = "PROMPT-CONTENT-MARKER"


def request(
    *messages: ModelMessage,
    tools: Sequence[ModelTool] = (),
    temperature: float | None = None,
) -> ModelRequest:
    """The smallest sendable request (one user turn)."""
    return ModelRequest(
        model="test-model",
        messages=messages or (ModelMessage.user("hi"),),
        tools=tuple(tools),
        temperature=temperature,
    )


def tool(name: str = "read_file") -> ModelTool:
    return ModelTool(
        name=name,
        description="Read a file",
        input_schema={"type": "object", "properties": {"path": {"type": "string"}}},
    )


async def collect(stream: AsyncIterator[ModelEvent]) -> list[ModelEvent]:
    return [event async for event in stream]


async def drive(client: ModelClient, turns: int) -> list[ModelTurn]:
    """Consume *turns* through the protocol type — the shape T4.4's loop will
    call, so the calling convention is exercised here rather than assumed."""
    out: list[ModelTurn] = []
    for index in range(turns):
        stream = await client.stream(request(ModelMessage.user(f"q{index}")))
        out.append(await fold_model_stream(stream))
    return out


# ---------------------------------------------------------------------------
# protocol conformance
# ---------------------------------------------------------------------------


def test_scripted_client_conforms_to_modelclient() -> None:
    """The static check: Pyright rejects this assignment if the protocol and
    the scripted client ever drift. There is no ``runtime_checkable`` version
    of this — probing a method that returns an ``AsyncIterator`` would consume
    it — so the annotated assignment *is* the gate."""
    client: ModelClient = ScriptedModelClient(["hello"])
    assert isinstance(client, ScriptedModelClient)


def test_model_errors_are_not_http_errors() -> None:
    """T3.1's precedent, re-pinned for M4: the ``app.core.errors`` registry is
    closed, so a model-layer failure must not be an ``AppError`` subclass (the
    loop classifies it into a run error code; the HTTP mapping stays in one
    module)."""
    for cls in (ModelShapeError, ModelStreamError, ScriptExhaustedError):
        assert not issubclass(cls, AppError)
    assert issubclass(ModelShapeError, ValueError)  # our construction is wrong
    assert issubclass(ModelStreamError, RuntimeError)  # the stream broke
    assert issubclass(ScriptExhaustedError, RuntimeError)  # the script ran dry


# ---------------------------------------------------------------------------
# script replay order
# ---------------------------------------------------------------------------


async def test_events_arrive_in_script_order() -> None:
    events: list[ModelEvent] = [
        ReasoningDelta("thinking"),
        TextDelta("Hel"),
        TextDelta("lo"),
        UsageDelta(input_tokens=10, output_tokens=2),
        Stop(StopReason.STOP),
    ]
    client = ScriptedModelClient([events])

    assert await collect(await client.stream(request())) == events


async def test_turn_n_answers_call_n() -> None:
    client = ScriptedModelClient(["first answer", "second answer"])
    first = await collect(await client.stream(request(ModelMessage.user("q1"))))
    second = await collect(await client.stream(request(ModelMessage.user("q2"))))

    assert first[0] == TextDelta("first answer")
    assert second[0] == TextDelta("second answer")


async def test_requests_are_recorded_in_order() -> None:
    client = ScriptedModelClient(["a", "b"])

    turns = await drive(client, 2)

    assert [turn.text for turn in turns] == ["a", "b"]
    assert [req.messages[0].content for req in client.requests] == ["q0", "q1"]


async def test_request_is_recorded_at_the_call_not_at_the_iteration() -> None:
    """The documented convention: issuing the request advances the script, so
    a caller that awaits ``stream()`` and never iterates still consumed a turn.
    The alternative (lazy consumption) would let an abandoned stream be
    silently re-answered."""
    client = ScriptedModelClient(["a", "b"])
    assert client.pending_turns == 2

    await client.stream(request())

    assert client.pending_turns == 1
    assert len(client.requests) == 1


async def test_running_out_of_script_is_an_error_not_the_end_of_a_run() -> None:
    client = ScriptedModelClient(["only one"])
    await collect(await client.stream(request()))

    with pytest.raises(ScriptExhaustedError, match="script of 1 turn"):
        await client.stream(request())


async def test_queue_extends_the_script_mid_test() -> None:
    client = ScriptedModelClient(["a"])
    await collect(await client.stream(request()))
    client.queue("b")

    events = await collect(await client.stream(request()))

    assert events[0] == TextDelta("b")
    assert client.pending_turns == 0


def test_shorthands_are_validated_like_explicit_scripts() -> None:
    """The convenience forms cannot smuggle a contract-violating stream."""
    with pytest.raises(ModelShapeError, match="neither with a Stop"):
        ScriptedModelClient([[TextDelta("x")]])
    with pytest.raises(ModelShapeError, match="neither with a Stop"):
        ScriptedModelClient([[]])  # an empty script answers nothing
    with pytest.raises(ModelShapeError, match="not a script"):
        ScriptedModelClient([TextDelta("x")])  # type: ignore[list-item]

    client = ScriptedModelClient([[TextDelta("x"), Stop(StopReason.STOP)]])
    assert client.pending_turns == 1


async def test_delay_goes_through_the_injected_clock() -> None:
    """``delay_s`` is virtual time: a stream of four events at 0.5s each
    advances the fake clock by 2.0s and costs no real sleeping, which is what
    lets T5.1's heartbeat tests place a slow stream against a timeout. The
    delay is applied before *every* event, ``Stop`` included — a uniform
    cadence is what "slow provider" means in a test."""
    fake = FakeClock()
    client = ScriptedModelClient([ScriptedTurn.text("a", "b", "c")], delay_s=0.5)

    with fake.install():
        events = await collect(await client.stream(request()))

    assert len(events) == 4  # three deltas + Stop
    assert fake.monotonic() == pytest.approx(2.0)


# ---------------------------------------------------------------------------
# Stop semantics
# ---------------------------------------------------------------------------


def test_fold_requires_a_stop() -> None:
    with pytest.raises(ModelStreamError, match="without a Stop"):
        fold_model_events([TextDelta("partial")])
    with pytest.raises(ModelStreamError, match="0 event"):
        fold_model_events([])


def test_fold_rejects_any_event_after_stop() -> None:
    with pytest.raises(ModelStreamError, match="after Stop"):
        fold_model_events([TextDelta("a"), Stop(StopReason.STOP), TextDelta("b")])


def test_fold_rejects_two_stops() -> None:
    with pytest.raises(ModelStreamError, match="after Stop"):
        fold_model_events([Stop(StopReason.STOP), Stop(StopReason.TOOL_CALLS)])


def test_a_script_must_terminate_unless_it_is_interrupted() -> None:
    """Construction catches it, so a malformed script fails at the authoring
    site instead of mid-run as a mysterious ``ModelStreamError``. Omitting the
    Stop is legal only with an interruption — and the shorthand
    ``error=...`` alone normalizes to "fail before yielding anything"."""
    with pytest.raises(ModelShapeError, match="neither with a Stop"):
        ScriptedTurn(events=(TextDelta("x"),))
    with pytest.raises(ModelShapeError, match="not the last event"):
        ScriptedTurn(events=(TextDelta("x"), Stop(StopReason.STOP), TextDelta("y")))
    with pytest.raises(ModelShapeError, match="2 Stop events"):
        ScriptedTurn(events=(Stop(StopReason.STOP), Stop(StopReason.STOP)))

    assert ScriptedTurn(events=(TextDelta("x"),), hang_after=1).fail_after is None
    assert ScriptedTurn(error=ProviderError("boom")).fail_after == 0


def test_script_cut_points_are_range_checked() -> None:
    with pytest.raises(ModelShapeError, match="outside 0..1"):
        ScriptedTurn(events=(TextDelta("x"),), hang_after=5)
    with pytest.raises(ModelShapeError, match="outside 0..1"):
        ScriptedTurn(events=(TextDelta("x"),), error=ProviderError("e"), fail_after=9)
    with pytest.raises(ModelShapeError, match="both error and hang_after"):
        ScriptedTurn(
            events=(TextDelta("x"),),
            error=ProviderError("e"),
            fail_after=1,
            hang_after=1,
        )


async def test_the_cut_point_decides_what_the_consumer_saw() -> None:
    """``fail_after=0`` means "the connection died" and ``fail_after=1`` means
    "it died after handing us one fragment" — T4.4's error classification has
    to distinguish those two, so both paths are pinned."""
    died_immediately = ScriptedModelClient([ScriptedTurn(error=ProviderError("conn"))])
    with pytest.raises(ProviderError, match="conn"):
        await collect(await died_immediately.stream(request()))

    died_midway = ScriptedModelClient(
        [
            ScriptedTurn(
                events=(TextDelta("start"),),
                error=ProviderError("truncated"),
                fail_after=1,
            )
        ]
    )
    stream = await died_midway.stream(request())
    assert await anext(stream) == TextDelta("start")
    with pytest.raises(ProviderError, match="truncated"):
        await anext(stream)


async def test_cut_before_the_end_interrupts_mid_stream() -> None:
    """A cut point *inside* the event list (the socket dies during generation)
    is a different branch from failing at the tail, so both are exercised: and
    once the stream has failed it is closed — re-raising on every later read
    would let a consumer loop forever on a dead turn."""
    client = ScriptedModelClient(
        [
            ScriptedTurn(
                events=(TextDelta("a"), TextDelta("b"), Stop(StopReason.STOP)),
                error=ProviderError("reset"),
                fail_after=1,
            )
        ]
    )
    stream = await client.stream(request())

    assert await anext(stream) == TextDelta("a")
    with pytest.raises(ProviderError, match="reset"):
        await anext(stream)
    with pytest.raises(StopAsyncIteration):
        await anext(stream)


async def test_hang_before_the_end_never_delivers_the_stop() -> None:
    """Stalling mid-script leaves the turn open: that is the state a cancel
    test needs, and it is why ``hang_after`` is checked at each position rather
    than only at the end."""
    client = ScriptedModelClient(
        [ScriptedTurn(events=(TextDelta("a"), Stop(StopReason.STOP)), hang_after=1)]
    )
    stream = await client.stream(request())
    assert await anext(stream) == TextDelta("a")

    async def next_event() -> ModelEvent:
        return await anext(stream)

    stalled = asyncio.create_task(next_event())
    await asyncio.sleep(0)
    assert not stalled.done()
    stalled.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stalled


async def test_a_folded_stream_that_died_produces_no_turn() -> None:
    client = ScriptedModelClient(
        [
            ScriptedTurn(
                events=(TextDelta("half"),),
                error=ProviderError("socket closed"),
                fail_after=1,
            )
        ]
    )

    with pytest.raises(ProviderError):
        await fold_model_stream(await client.stream(request()))


async def test_cancellation_lands_inside_the_stream_and_yields_no_turn() -> None:
    """Invariant #3's model-layer half: cancelling the task raises
    ``CancelledError`` out of the fold — never a ``Stop``, never a
    ``ModelTurn`` — because the scripted client awaits between events."""
    client = ScriptedModelClient([ScriptedTurn.text(*(["x"] * 40))], delay_s=0.01)

    async def drain() -> ModelTurn:
        return await fold_model_stream(await client.stream(request()))

    task = asyncio.create_task(drain())
    await asyncio.sleep(0.05)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task


async def test_hang_turn_stalls_until_the_caller_cancels() -> None:
    """The scripted client must be able to refuse to finish — otherwise
    T4.5's supervisor could never test "cancel a run that is waiting on the
    provider", and a client that always finished promptly would make that
    scenario untestable rather than passing."""
    client = ScriptedModelClient(
        [ScriptedTurn(events=(TextDelta("partial"),), hang_after=1)]
    )
    stream = await client.stream(request())
    assert await anext(stream) == TextDelta("partial")

    async def next_event() -> ModelEvent:
        return await anext(stream)

    stalled = asyncio.create_task(next_event())
    await asyncio.sleep(0)
    assert not stalled.done()
    stalled.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stalled


# ---------------------------------------------------------------------------
# delta assembly (the fold's real work)
# ---------------------------------------------------------------------------


def test_text_and_reasoning_fold_into_separate_channels() -> None:
    turn = fold_model_events(
        [
            ReasoningDelta("why: "),
            TextDelta("He"),
            ReasoningDelta("thinked"),
            TextDelta("llo"),
            Stop(StopReason.STOP),
        ]
    )

    assert turn.text == "Hello"
    assert turn.reasoning == "why: thinked"
    assert turn.stop is StopReason.STOP


def test_parallel_tool_calls_interleaved_by_index() -> None:
    turn = fold_model_events(
        [
            ToolCallDelta(index=0, call_id="call_0", name="read_file"),
            ToolCallDelta(index=1, call_id="call_1", name="grep"),
            ToolCallDelta(index=0, arguments_delta='{"path"'),
            ToolCallDelta(index=1, arguments_delta='{"pattern":'),
            ToolCallDelta(index=0, arguments_delta=': "a.py"}'),
            ToolCallDelta(index=1, arguments_delta=' "x"}'),
            Stop(StopReason.TOOL_CALLS),
        ]
    )

    assert turn.tool_calls == (
        ModelToolCall(id="call_0", name="read_file", arguments='{"path": "a.py"}'),
        ModelToolCall(id="call_1", name="grep", arguments='{"pattern": "x"}'),
    )
    assert turn.stop is StopReason.TOOL_CALLS


def test_call_order_is_first_appearance_not_index_order() -> None:
    """A gateway that opens slot 1 before slot 0 is assembled in the order the
    stream introduced them: the id/name pairing is what the dispatcher needs,
    and inventing provider ordering here would be a lie."""
    turn = fold_model_events(
        [
            ToolCallDelta(index=1, call_id="b", name="grep", arguments_delta="{}"),
            ToolCallDelta(index=0, call_id="a", name="read_file", arguments_delta="{}"),
            Stop(StopReason.TOOL_CALLS),
        ]
    )

    assert [call.id for call in turn.tool_calls] == ["b", "a"]


def test_repeated_identical_headers_are_tolerated() -> None:
    turn = fold_model_events(
        [
            ToolCallDelta(index=0, call_id="call_0", name="grep"),
            ToolCallDelta(index=0, call_id="call_0", name="grep", arguments_delta="{}"),
            Stop(StopReason.TOOL_CALLS),
        ]
    )

    assert turn.tool_calls == (ModelToolCall("call_0", "grep", "{}"),)


def test_contradicting_headers_are_a_stream_error() -> None:
    for second, expected in (
        (ToolCallDelta(index=0, name="other", arguments_delta="{}"), "name"),
        (ToolCallDelta(index=0, call_id="call_9", arguments_delta="{}"), "call_id"),
    ):
        with pytest.raises(ModelStreamError, match=f"contradicts itself: {expected}"):
            fold_model_events(
                [
                    ToolCallDelta(index=0, call_id="call_0", name="grep"),
                    second,
                    Stop(StopReason.TOOL_CALLS),
                ]
            )


def test_incomplete_tool_calls_are_reported_by_slot() -> None:
    with pytest.raises(ModelStreamError, match="never carried a call id"):
        fold_model_events(
            [ToolCallDelta(index=0, name="grep"), Stop(StopReason.TOOL_CALLS)]
        )
    with pytest.raises(ModelStreamError, match="never carried a tool name"):
        fold_model_events(
            [ToolCallDelta(index=2, call_id="call_2"), Stop(StopReason.TOOL_CALLS)]
        )
    with pytest.raises(ModelStreamError, match="reused by slots"):
        fold_model_events(
            [
                ToolCallDelta(index=0, call_id="same", name="grep"),
                ToolCallDelta(index=1, call_id="same", name="read_file"),
                Stop(StopReason.TOOL_CALLS),
            ]
        )


def test_arguments_stay_raw_text_including_broken_json() -> None:
    """ "the model wrote invalid JSON" must survive to T6.1's ``args_model``,
    which is why this seam never parses it."""
    broken = '{"path": tru'
    turn = fold_model_events(
        [
            ToolCallDelta(index=0, call_id="c", name="write_file"),
            ToolCallDelta(index=0, arguments_delta=broken),
            Stop(StopReason.TOOL_CALLS),
        ]
    )

    assert turn.tool_calls[0].arguments == broken
    with pytest.raises(json.JSONDecodeError):
        json.loads(turn.tool_calls[0].arguments)


def test_usage_reports_replace_rather_than_add() -> None:
    turn = fold_model_events(
        [
            UsageDelta(input_tokens=100, output_tokens=5),
            TextDelta("hi"),
            UsageDelta(input_tokens=120, output_tokens=9, cache_read_tokens=40),
            Stop(StopReason.STOP),
        ]
    )

    usage = turn.usage
    assert usage is not None
    assert usage == UsageDelta(input_tokens=120, output_tokens=9, cache_read_tokens=40)
    assert usage.total_tokens == 169


def test_a_turn_may_report_no_usage_at_all() -> None:
    """Providers are not obliged to send usage with a stream (T4.2 asks for
    it, but §8.10's gates must tolerate its absence), so ``usage`` is optional
    rather than zeroed — zero and unknown are different facts."""
    assert fold_model_events([TextDelta("hi"), Stop(StopReason.STOP)]).usage is None


# ---------------------------------------------------------------------------
# ModelTurn -> history
# ---------------------------------------------------------------------------


def test_turn_becomes_the_assistant_history_entry() -> None:
    turn = fold_model_events([TextDelta("done"), Stop(StopReason.STOP)])
    message = turn.to_assistant_message()

    assert message == ModelMessage.assistant("done")
    assert message.tool_calls == ()


def test_call_only_turn_is_sendable() -> None:
    turn = fold_model_events(
        [
            ToolCallDelta(index=0, call_id="c", name="grep", arguments_delta="{}"),
            Stop(StopReason.TOOL_CALLS),
        ]
    )

    assert not turn.is_empty
    assert turn.to_assistant_message().content == ""


def test_empty_turn_is_a_decision_not_an_accident() -> None:
    turn = fold_model_events([Stop(StopReason.STOP)])

    assert turn.is_empty
    with pytest.raises(ModelShapeError, match="handle ModelTurn.is_empty"):
        turn.to_assistant_message()


# ---------------------------------------------------------------------------
# DTO invariants
# ---------------------------------------------------------------------------


def test_message_shapes() -> None:
    call = ModelToolCall("c1", "grep", "{}")

    assert ModelMessage.system("s").role is ModelRole.SYSTEM
    assert ModelMessage.tool_result("c1", "output") == ModelMessage(
        role=ModelRole.TOOL, content="output", tool_call_id="c1"
    )
    with pytest.raises(ModelShapeError, match="content or tool_calls"):
        ModelMessage.assistant("")
    with pytest.raises(ModelShapeError, match="cannot carry tool_calls"):
        ModelMessage(ModelRole.USER, content="hi", tool_calls=(call,))
    with pytest.raises(ModelShapeError, match="requires a tool_call_id"):
        ModelMessage(ModelRole.TOOL, content="output")
    with pytest.raises(ModelShapeError, match="requires content"):
        ModelMessage.tool_result("c1", "")
    with pytest.raises(ModelShapeError, match="tool message cannot carry"):
        ModelMessage(
            ModelRole.TOOL, content="out", tool_call_id="c1", tool_calls=(call,)
        )
    with pytest.raises(ModelShapeError, match="duplicate ids"):
        ModelMessage.assistant("x", [call, call])
    with pytest.raises(ModelShapeError, match="assistant message cannot carry"):
        ModelMessage(ModelRole.ASSISTANT, content="x", tool_call_id="c1")
    with pytest.raises(ModelShapeError, match="system message cannot carry"):
        ModelMessage(ModelRole.SYSTEM, content="s", tool_call_id="c1")


def test_image_part_shape_and_role_rules() -> None:
    """T14.6: the narrow half of the multimodal gap. A part is base64 bytes +
    the sniffed ``image/*`` label, both shape-checked where the value lives
    (the transport embeds them in a data URL verbatim); and images ride USER
    turns only — an assistant cannot produce bytes it did not produce, and a
    tool result arrives as text."""
    png = ModelImagePart(data_base64="aGVsbG8=", media_type="image/png")
    assert ModelMessage.user("look", [png]).image_parts == (png,)
    assert ModelMessage.user("plain").image_parts == ()

    for bad_b64 in ("", "not base64!", "aGVsbG8===", "ab\ncd", "aGVsbG8=\n"):
        with pytest.raises(ModelShapeError, match="base64"):
            ModelImagePart(bad_b64, "image/png")
    for bad_type in ("png", "text/plain", "image/", 'image/png;quote="', "IMAGE/PNG"):
        with pytest.raises(ModelShapeError, match="image/"):
            ModelImagePart("aGVsbG8=", bad_type)

    with pytest.raises(ModelShapeError, match="cannot carry image parts"):
        ModelMessage(ModelRole.SYSTEM, content="s", image_parts=(png,))
    with pytest.raises(ModelShapeError, match="cannot carry image parts"):
        ModelMessage(ModelRole.ASSISTANT, content="x", image_parts=(png,))
    with pytest.raises(ModelShapeError, match="cannot carry image parts"):
        ModelMessage(ModelRole.TOOL, content="o", tool_call_id="c1", image_parts=(png,))


def test_model_tool_is_the_provider_projection() -> None:
    assert tool().name == "read_file"
    # Names the provider would reject wholesale, taking every run with them.
    for bad in ("", "has space", "a" * 65, "dot.in.name"):
        with pytest.raises(ModelShapeError, match="does not match"):
            tool(bad)
    with pytest.raises(ModelShapeError, match="description must be non-empty"):
        ModelTool(name="grep", description="  ", input_schema={"type": "object"})
    # A non-object schema is how a registry bug would 400 every request.
    for schema in ({}, {"type": "string"}, {"properties": {}}):
        with pytest.raises(ModelShapeError, match="type='object'"):
            ModelTool(name="grep", description="Search", input_schema=schema)
    # MCP namespaces must keep working (ADR-007's `mcp__<server>__<tool>`).
    assert tool("mcp__files__read").name == "mcp__files__read"


def test_request_validation() -> None:
    hi = (ModelMessage.user("hi"),)
    with pytest.raises(ModelShapeError, match="non-empty string"):
        ModelRequest(model=" ", messages=hi)
    with pytest.raises(ModelShapeError, match="messages must be non-empty"):
        ModelRequest(model="m", messages=())
    with pytest.raises(ModelShapeError, match="duplicate tool names"):
        ModelRequest(model="m", messages=hi, tools=(tool(), tool()))
    with pytest.raises(ModelShapeError, match="outside 0.0..2.0"):
        ModelRequest(model="m", messages=hi, temperature=2.5)
    with pytest.raises(ModelShapeError, match=r"top_p .* outside \(0\.0, 1\.0\]"):
        ModelRequest(model="m", messages=hi, top_p=0.0)
    with pytest.raises(ModelShapeError, match="max_tokens must be >= 1"):
        ModelRequest(model="m", messages=hi, max_tokens=0)

    # The boundary values are in range: 0 and 2 are legal temperatures.
    assert ModelRequest(model="m", messages=hi, temperature=0.0).temperature == 0.0
    assert ModelRequest(model="m", messages=hi, top_p=1.0).top_p == 1.0


def test_optional_scalars_are_omitted_not_defaulted() -> None:
    """``None`` means "do not send the parameter" — pinned because a future
    "helpful" default of 1.0 would only surface as a 400 from a model that
    refuses ``temperature``, against a real gateway."""
    req = request()

    assert (req.temperature, req.top_p, req.max_tokens) == (None, None, None)


def test_summary_describes_the_request_without_quoting_it() -> None:
    req = request(
        ModelMessage.system(f"persona {CONTENT_MARKER}"),
        ModelMessage.user(f"question {CONTENT_MARKER}"),
        ModelMessage.assistant(
            "", [ModelToolCall("c1", "read_file", f'{{"p":"{CONTENT_MARKER}"}}')]
        ),
        tools=(tool(),),
        temperature=0.5,
    )

    summary = json.dumps(req.summary())

    assert CONTENT_MARKER not in summary
    assert json.loads(summary) == {
        "model": "test-model",
        "messages": 3,
        "roles": ["assistant", "system", "user"],
        "tools": 1,
        "temperature": 0.5,
        "top_p": None,
        "max_tokens": None,
    }


# ---------------------------------------------------------------------------
# history integrity (checkable, deliberately not enforced at construction)
# ---------------------------------------------------------------------------


def test_integrity_detects_unanswered_and_stray_calls() -> None:
    call = ModelToolCall("c1", "grep", "{}")

    answered = [
        ModelMessage.user("q"),
        ModelMessage.assistant("", [call]),
        ModelMessage.tool_result("c1", "3 matches"),
    ]
    assert check_tool_call_integrity(answered) == ((), ())

    cancelled = [
        ModelMessage.assistant("", [call]),
        ModelMessage.user("actually stop"),
    ]
    assert check_tool_call_integrity(cancelled) == (("c1",), ())

    orphan_result = [ModelMessage.tool_result("c1", "answer with no call")]
    assert check_tool_call_integrity(orphan_result) == ((), ("c1",))

    twice = [
        ModelMessage.assistant("", [call]),
        ModelMessage.tool_result("c1", "first"),
        ModelMessage.tool_result("c1", "replay"),
    ]
    assert check_tool_call_integrity(twice) == ((), ("c1",))

    re_opened = [
        ModelMessage.assistant("", [call]),
        ModelMessage.tool_result("c1", "first"),
        ModelMessage.assistant("", [call]),
    ]
    assert check_tool_call_integrity(re_opened) == ((), ("c1",))


def test_a_broken_history_is_still_constructible() -> None:
    """The point of *checking* rather than refusing: a cancelled run's history
    must be buildable so the loop can inspect and repair it."""
    req = request(
        ModelMessage.assistant("", [ModelToolCall("c1", "grep", "{}")]),
        ModelMessage.user("stop"),
    )

    assert check_tool_call_integrity(req.messages)[0] == ("c1",)


# ---------------------------------------------------------------------------
# finish_reason vocabulary (T4.2's table)
# ---------------------------------------------------------------------------


def test_finish_reason_vocabulary() -> None:
    for raw, expected in (
        ("stop", StopReason.STOP),
        ("tool_calls", StopReason.TOOL_CALLS),
        ("length", StopReason.LENGTH),
        ("content_filter", StopReason.CONTENT_FILTER),
    ):
        assert StopReason.from_finish_reason(raw) == (expected, True)

    # Unknown or absent strings become STOP *and* stay reportable: a gateway
    # closing without a finish reason must not be recorded as a clean turn
    # with no trace of the oddity.
    assert StopReason.from_finish_reason("grace_stop") == (StopReason.STOP, False)
    assert StopReason.from_finish_reason("") == (StopReason.STOP, False)
    assert StopReason.from_finish_reason(None) == (StopReason.STOP, False)


# ---------------------------------------------------------------------------
# scripted builders produce contract-conforming streams
# ---------------------------------------------------------------------------


async def test_text_builder_replays_and_folds() -> None:
    client = ScriptedModelClient([ScriptedTurn.text("hello ", "world")])

    turn = await fold_model_stream(await client.stream(request()))

    assert turn == ModelTurn(text="hello world", stop=StopReason.STOP)


def test_tool_call_builder_streams_in_provider_shape() -> None:
    script = ScriptedTurn.tool_calls(
        ("read_file", {"path": "a.py"}),
        ("grep", '{"pattern": "x"}'),
        arguments_fragment=5,
    )
    turn = fold_model_events(script.events)

    assert [call.name for call in turn.tool_calls] == ["read_file", "grep"]
    # mapping arguments are compact JSON; string arguments are verbatim
    assert turn.tool_calls[0].arguments == '{"path":"a.py"}'
    assert turn.tool_calls[1].arguments == '{"pattern": "x"}'
    assert turn.stop is StopReason.TOOL_CALLS
    fragments = [
        event.arguments_delta
        for event in script.events
        if isinstance(event, ToolCallDelta) and event.arguments_delta
    ]
    assert fragments and max(len(f) for f in fragments) <= 5
    ids = [
        event.call_id
        for event in script.events
        if isinstance(event, ToolCallDelta) and event.call_id
    ]
    assert ids == ["call_0", "call_1"]


def test_tool_call_builder_handles_a_no_argument_call() -> None:
    """A call with no arguments must not emit an empty fragment (the DTO
    rejects one) — and a verbatim empty argument string still reaches T6.1 as
    ``""``, which is what the provider actually sent."""
    turn = fold_model_events(ScriptedTurn.tool_calls(("list_dir", {})).events)
    empty = fold_model_events(ScriptedTurn.tool_calls(("whoami", "")).events)

    assert turn.tool_calls[0].arguments == "{}"
    assert empty.tool_calls[0].arguments == ""
    assert ScriptedTurn.tool_calls(("whoami", "")).events[0] == ToolCallDelta(
        index=0, call_id="call_0", name="whoami"
    )


def test_builders_place_usage_before_the_stop() -> None:
    """The only position the contract allows for a terminal-ish event's
    companion: after ``Stop`` it would be a stream error."""
    usage = UsageDelta(input_tokens=7, output_tokens=3)

    prose = ScriptedTurn.text("a", usage=usage)
    calls = ScriptedTurn.tool_calls(("grep", {"pattern": "x"}), usage=usage)

    assert prose.events[-1] == Stop(StopReason.STOP)
    assert calls.events[-1] == Stop(StopReason.TOOL_CALLS)
    assert fold_model_events(prose.events).usage is usage
    assert fold_model_events(calls.events).usage is usage


def test_argument_fragment_size_is_validated() -> None:
    """``arguments_fragment=0`` is nonsense, not a synonym for "unset" —
    silently falling back to one fragment would make the parameter's own test
    (the fold's concatenation) vacuous."""
    with pytest.raises(ModelShapeError, match="fragment size must be >= 1"):
        ScriptedTurn.tool_calls(("grep", {"a": 1}), arguments_fragment=0)
    with pytest.raises(ModelShapeError, match="fragment size must be >= 1"):
        ScriptedTurn.tool_calls(("grep", {"a": 1}), arguments_fragment=-3)


def test_negative_delay_is_rejected() -> None:
    with pytest.raises(ModelShapeError, match="cannot be negative"):
        ScriptedModelClient([], delay_s=-0.1)


def test_events_that_carry_nothing_are_rejected() -> None:
    """Every provider sends an empty final chunk; dropping it is T4.2's job, so
    these DTOs never let a no-op fragment into the loop or onto the wire."""
    for factory in (
        lambda: TextDelta(""),
        lambda: ReasoningDelta(""),
        lambda: ToolCallDelta(index=0),
        lambda: ToolCallDelta(index=-1, name="grep"),
        lambda: UsageDelta(input_tokens=-1),
        lambda: ModelToolCall("", "grep", "{}"),
        lambda: ModelToolCall("c", "", "{}"),
    ):
        with pytest.raises(ModelShapeError):
            factory()


def test_folder_rejects_a_non_event_instead_of_reading_reason_off_it() -> None:
    """`ModelEvent` is a closed union, so a conforming client cannot reach this —
    and a non-conforming one must get a stream error rather than an
    ``AttributeError`` (which the loop would classify as *our* bug) or a turn
    silently ended by a bogus ``.reason``. Public since T4.4."""
    folder = TurnFolder()
    with pytest.raises(ModelStreamError, match="not a ModelEvent"):
        folder.feed({"reason": "stop"})  # type: ignore[arg-type]
    with pytest.raises(ModelStreamError):
        TurnFolder().feed(None)  # type: ignore[arg-type]
    # A conforming Stop still ends the turn, and the message names no content.
    ok = TurnFolder()
    ok.feed(Stop(StopReason.STOP))
    assert ok.finish().stop is StopReason.STOP
