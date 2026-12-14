"""Unit tests for app.agent.openai_client (docs/plan.md T4.2).

Verification column: *recorded chunk fixtures assert the normalization*.

Everything on the response side is driven through a real ``AsyncOpenAI`` over
``httpx2.MockTransport`` — the transport the SDK itself uses — so the SDK's own
chunk construction is part of what is tested. That matters: the streaming path
neither validates nor coerces uniformly (``delta.content: 5`` arrives as the
int ``5``, while ``usage.prompt_tokens: "12"`` arrives as ``12``), so a
hand-built chunk object would assert against *guessed* behaviour instead of the
real one. Request-side helpers are pure over our own types and are tested
directly.

Groups: recorded streams end to end (with fold interop against T4.1), the
sequence contract (deferred ``Stop``, truncation, double finish reason),
provider failures (no upstream text in the envelope, retries owned by the
SDK), malformed-field reporting, request translation (the ``omit``-vs-``None``
rule and the tool projection), construction/lifecycle, and one live-call case
gated on ``VANILLA_RUN_LIVE=1``.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import httpx2
import openai
import pytest
from openai.types.chat import ChatCompletionChunk
from pydantic import SecretStr

from app.agent.model import (
    ModelImagePart,
    ModelMessage,
    ModelRequest,
    ModelShapeError,
    ModelStreamError,
    ModelTool,
    ModelToolCall,
    ReasoningDelta,
    ScriptedModelClient,
    Stop,
    StopReason,
    TextDelta,
    ToolCallDelta,
    UsageDelta,
    fold_model_stream,
)
from app.agent.openai_client import (
    OpenAIModelClient,
    _aclose,
    _chunk_events,
    request_kwargs,
    to_chat_messages,
    to_chat_tools,
)
from app.config.loader import load_config_files
from app.config.schema import ProviderConfig
from app.core.env import config_environ
from app.core.errors import AppError, ProviderError

ECHO_MARKER = "UPSTREAM-ECHO-MARKER"

FIXTURES = Path(__file__).parents[1] / "fixtures" / "chunks"
REPO_ROOT = Path(__file__).resolve().parents[3]
CONFIG_DIR = REPO_ROOT / "config"


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def config(**overrides: Any) -> ProviderConfig:
    """A provider config that never touches the process environment."""
    values: dict[str, Any] = {
        "base_url": "http://provider.test/v1",
        "api_key": SecretStr("dummy/test-key-not-a-secret"),
        "model_name": "gpt-4o-mini",
        "timeout_s": 7.0,
        "retries": 2,
    }
    values.update(overrides)
    return ProviderConfig.model_validate(values)


def req(*messages: ModelMessage, **kwargs: Any) -> ModelRequest:
    return ModelRequest(
        model="gpt-4o-mini",
        messages=messages or (ModelMessage.user("hi"),),
        **kwargs,
    )


def recorded(name: str) -> list[dict[str, Any]]:
    """One recorded wire chunk per line."""
    lines = (FIXTURES / name).read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def chunk_envelope(**overrides: Any) -> dict[str, Any]:
    """The fields every chunk carries; callers override only what they test."""
    base: dict[str, Any] = {
        "id": "chatcmpl-test",
        "object": "chat.completion.chunk",
        "created": 1700000000,
        "model": "gpt-4o-mini",
        "choices": [],
    }
    base.update(overrides)
    return base


def delta_payload(delta: dict[str, Any]) -> dict[str, Any]:
    return chunk_envelope(choices=[{"index": 0, "delta": delta, "finish_reason": None}])


def finish_payload(reason: Any) -> dict[str, Any]:
    return chunk_envelope(choices=[{"index": 0, "delta": {}, "finish_reason": reason}])


def usage_payload(usage: dict[str, Any]) -> dict[str, Any]:
    return chunk_envelope(choices=[], usage=usage)


class RecordedBody(httpx2.AsyncByteStream):
    """The SSE body upstream, chunk by chunk, optionally with gaps between
    chunks so a test has a window to cancel *inside* a stream."""

    def __init__(self, payloads: Sequence[dict[str, Any]], *, gap_s: float = 0.0):
        self._lines = [f"data: {json.dumps(p)}\n\n" for p in payloads]
        self._gap_s = gap_s
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for line in self._lines:
            if self._gap_s:
                await asyncio.sleep(self._gap_s)
            yield line.encode()
        yield b"data: [DONE]\n\n"

    async def aclose(self) -> None:
        self.closed = True


class Upstream:
    """An in-memory provider: recorded SSE bodies, request capture, and a
    ``body_cls`` hook for streams that misbehave on close."""

    def __init__(
        self,
        payloads: Sequence[dict[str, Any]] | None = None,
        *,
        status: int = 200,
        error_body: dict[str, Any] | None = None,
        raw_body: bytes | None = None,
        gap_s: float = 0.0,
        body_cls: type[RecordedBody] = RecordedBody,
    ) -> None:
        self.payloads = list(payloads or [])
        self.status = status
        self.error_body = error_body
        self.raw_body = raw_body
        self.gap_s = gap_s
        self.body_cls = body_cls
        self.requests: list[dict[str, Any]] = []
        self.calls = 0
        self.body: RecordedBody | None = None

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        self.calls += 1
        self.requests.append(json.loads(request.content))
        if self.status != 200:
            # The default body echoes the request back, which is what a real
            # 400 does — and what must not reach our envelope (§8.5).
            payload = self.error_body or {
                "error": {
                    "message": f"{ECHO_MARKER} {self.requests[-1].get('messages')}",
                    "type": "invalid_request_error",
                }
            }
            return httpx2.Response(self.status, json=payload)
        if self.raw_body is not None:
            return httpx2.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=self.raw_body,
            )
        self.body = self.body_cls(self.payloads, gap_s=self.gap_s)
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=self.body,
        )

    def client(self, **client_kwargs: Any) -> OpenAIModelClient:
        http_client = httpx2.AsyncClient(transport=httpx2.MockTransport(self.handler))
        return OpenAIModelClient(config(), http_client=http_client, **client_kwargs)


async def collect(client: OpenAIModelClient, request: ModelRequest) -> list[Any]:
    events: list[Any] = []
    async for event in await client.stream(request):
        events.append(event)
    return events


async def events_for(payloads: Sequence[dict[str, Any]]) -> list[Any]:
    """The full event list for a recorded stream (``Stop`` included)."""
    return await collect(Upstream(payloads).client(), req())


async def error_for(
    payloads: Sequence[dict[str, Any]] | None = None,
    *,
    raw_body: bytes | None = None,
) -> ProviderError:
    """Drain a stream that is expected to fail, and hand back the error."""
    upstream = Upstream(payloads, raw_body=raw_body)
    with pytest.raises(ProviderError) as caught:
        await collect(upstream.client(), req())
    return caught.value


def terminal(stop: StopReason = StopReason.STOP) -> list[dict[str, Any]]:
    """A chunk list tail that ends the turn cleanly (for malformed-field probes).

    Ordered *before* the malformed chunk: a stream that stops first would fail
    on the missing-finish-reason rule instead of reporting the bad field.
    """
    return [finish_payload(stop.value)]


# ---------------------------------------------------------------------------
# recorded streams, end to end
# ---------------------------------------------------------------------------


async def test_recorded_prose_stream_normalizes_to_seam_events() -> None:
    upstream = Upstream(recorded("prose_with_usage.jsonl"))

    events = await collect(upstream.client(), req())

    assert events == [
        TextDelta("Hello"),
        TextDelta(" world"),
        UsageDelta(input_tokens=11, output_tokens=3, cache_read_tokens=5),
        Stop(StopReason.STOP),
    ]
    assert upstream.calls == 1
    # The SDK's own noise fields (`system_fingerprint`, absent `service_tier`,
    # a `null` usage on the finish chunk) neither leak into the seam nor
    # disturb it.
    assert all(isinstance(event, (TextDelta, UsageDelta, Stop)) for event in events)


async def test_recorded_stream_folds_into_a_turn_with_usage() -> None:
    """Interop with T4.1: this client's output is the fold's input, and the
    numbers §6 stores come out of that pair alone."""
    client = Upstream(recorded("prose_with_usage.jsonl")).client()

    turn = await fold_model_stream(await client.stream(req()))

    assert turn.text == "Hello world"
    assert turn.reasoning == ""
    assert turn.tool_calls == ()
    assert turn.usage == UsageDelta(
        input_tokens=11, output_tokens=3, cache_read_tokens=5
    )
    assert turn.stop is StopReason.STOP
    assert not turn.is_empty
    assert turn.to_assistant_message() == ModelMessage.assistant("Hello world")


async def test_recorded_parallel_tool_calls_fold_into_complete_arguments() -> None:
    client = Upstream(recorded("parallel_tool_calls.jsonl")).client()

    turn = await fold_model_stream(await client.stream(req()))

    assert turn.tool_calls == (
        ModelToolCall("call_read", "read_file", '{"path": "a.py"}'),
        ModelToolCall("call_grep", "grep", '{"pattern": "x"}'),
    )
    assert turn.stop is StopReason.TOOL_CALLS


async def test_recorded_reasoning_channel_stays_out_of_the_answer() -> None:
    events = await events_for(recorded("reasoning_and_text.jsonl"))
    turn = await fold_model_stream(
        await Upstream(recorded("reasoning_and_text.jsonl")).client().stream(req())
    )

    # `content: ""` contributes nothing (T4.1 rejects empty deltas), and the
    # thinking channel never merges into the answer.
    assert events == [
        ReasoningDelta("Let me"),
        ReasoningDelta(" check."),
        TextDelta("42"),
        Stop(StopReason.STOP),
    ]
    assert turn.text == "42"
    assert turn.reasoning == "Let me check."


async def test_events_are_yielded_as_they_arrive_not_at_the_end() -> None:
    """Streaming fidelity is why ``Stop`` is deferred rather than the stream
    buffered: a client that collected first would make SSE (T5.1) deliver a
    whole turn in one go."""
    upstream = Upstream(recorded("prose_with_usage.jsonl"), gap_s=0.02)
    stream = await upstream.client().stream(req())

    assert await anext(stream) == TextDelta("Hello")
    # The rest was still in flight: only the terminal event waits for the end.
    assert len([event async for event in stream]) == 3


# ---------------------------------------------------------------------------
# the sequence contract
# ---------------------------------------------------------------------------


async def test_stop_is_last_even_though_usage_arrives_after_finish_reason() -> None:
    events = await collect(Upstream(recorded("prose_with_usage.jsonl")).client(), req())

    assert isinstance(events[-1], Stop)
    assert isinstance(events[-2], UsageDelta)


async def test_recorded_stream_without_any_finish_reason_is_truncation() -> None:
    """No fabricated ``Stop`` for a half turn: recording a truncated response as
    a completed assistant message would corrupt the history the next turn is
    built from."""
    upstream = Upstream(recorded("truncated.jsonl"))
    stream = await upstream.client().stream(req())
    seen: list[Any] = []

    with pytest.raises(ProviderError, match="without a finish reason") as caught:
        async for event in stream:
            seen.append(event)

    assert seen == [TextDelta("Half a"), TextDelta(" sentence")]
    assert all(not isinstance(event, Stop) for event in seen)
    assert caught.value.details["model"] == "gpt-4o-mini"


async def test_second_finish_reason_in_one_turn_is_a_stream_error() -> None:
    payloads = recorded("prose_with_usage.jsonl")[:2] + [
        finish_payload("stop"),
        finish_payload("length"),
    ]

    with pytest.raises(ModelStreamError, match="more than one finish_reason"):
        await collect(Upstream(payloads).client(), req())


async def test_unrecognized_finish_reason_becomes_stop_and_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """``function_call`` is the deprecated spelling: the turn did end with
    nothing pending, so STOP is the honest reading — and the unrecognized value
    still leaves a trace instead of vanishing into a silent default."""
    with caplog.at_level("WARNING"):
        events = await events_for([finish_payload("function_call")])

    assert events == [Stop(StopReason.STOP)]
    record = next(
        r for r in caplog.records if r.message == "unrecognized_finish_reason"
    )
    assert record.__dict__["model"] == "gpt-4o-mini"
    assert record.__dict__["finish_reason"] == "function_call"


async def test_secret_shaped_finish_reason_is_redacted_before_logging(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An unrecognized finish reason is an arbitrary upstream string, and
    upstream strings can carry a key shape (§8.6): the log line goes through the
    redactor rather than the raw value."""
    with caplog.at_level("WARNING"):
        await events_for([finish_payload("sk-abcdef1234567890AB")])

    record = next(
        r for r in caplog.records if r.message == "unrecognized_finish_reason"
    )
    logged = str(record.__dict__["finish_reason"])
    assert "sk-abcdef1234567890AB" not in logged
    assert "redacted" in logged


# ---------------------------------------------------------------------------
# provider failures
# ---------------------------------------------------------------------------


async def test_http_error_envelope_carries_no_upstream_text() -> None:
    upstream = Upstream(status=400)

    with pytest.raises(ProviderError) as caught:
        await collect(upstream.client(), req())

    error = caught.value
    assert error.details == {
        "model": "gpt-4o-mini",
        "error_type": "BadRequestError",
        "provider_status": 400,
    }
    # `str(exc)` of an SDK status error is literally "Error code: 400 - <upstream
    # message>", and that message echoes our prompt — so neither our message nor
    # the serialized envelope may contain it.
    assert ECHO_MARKER not in error.message
    assert ECHO_MARKER not in json.dumps(error.to_payload())
    assert isinstance(error.__cause__, openai.BadRequestError)


async def test_midstream_error_payload_carries_no_upstream_text() -> None:
    body = (
        b"data: "
        + json.dumps(delta_payload({"content": "Hi"})).encode()
        + b"\n\ndata: "
        + json.dumps({"error": {"message": ECHO_MARKER}}).encode()
        + b"\n\n"
    )
    upstream = Upstream(raw_body=body)
    stream = await upstream.client().stream(req())
    seen: list[Any] = []

    with pytest.raises(ProviderError) as caught:
        async for event in stream:
            seen.append(event)

    assert seen == [TextDelta("Hi")]
    assert caught.value.details["error_type"] == "APIError"
    assert "provider_status" not in caught.value.details
    assert ECHO_MARKER not in json.dumps(caught.value.to_payload())


async def test_malformed_json_line_becomes_a_provider_error() -> None:
    """The SDK does not guard this: a corrupt line surfaces as a stdlib
    ``JSONDecodeError``, which T4.4 must see as a provider failure rather than
    an unknown crash."""
    error = await error_for(raw_body=b'data: {"id": "c", oops\n\n')

    assert error.details["error_type"] == "JSONDecodeError"


async def test_a_400_is_not_retried_and_a_429_is() -> None:
    """Both halves of "the SDK owns retries": a 400 is our bug and must fail
    immediately, while the retryable set gets exactly ``cfg.retries`` extra
    attempts. A second retry loop here would look like 3 attempts and send 9."""
    four_hundred = Upstream(status=400)
    with pytest.raises(ProviderError):
        await collect(four_hundred.client(), req())
    assert four_hundred.calls == 1

    rate_limited = Upstream(status=429)
    with pytest.raises(ProviderError) as caught:
        await collect(rate_limited.client(), req())
    assert rate_limited.calls == 3  # one attempt + cfg.retries == 2
    assert caught.value.details["provider_status"] == 429


async def test_provider_errors_are_http_502_not_model_layer_errors() -> None:
    """``ProviderError`` is the one error type on this path that *is* an
    ``AppError``: the run-level code table (T13.5) and the §7 envelope both
    branch on it, whereas T4.1's shape/stream errors stay out of that registry."""
    error = await error_for(raw_body=b"data: not a chunk\n\ndata: [DONE]\n\n")

    assert isinstance(error, AppError)
    assert error.http_status == 502
    assert error.code == "provider_error"


# ---------------------------------------------------------------------------
# malformed field shapes (observed SDK behaviour, asserted through it)
# ---------------------------------------------------------------------------


async def test_wrong_typed_content_is_reported_not_coerced() -> None:
    """The SDK hands ``delta.content: 5`` straight through; inventing ``"5"``
    would put text in the answer that the model never wrote, and dropping it
    would silently truncate the turn."""
    for bad in (5, ["a", "b"], {"text": "x"}):
        error = await error_for([*terminal(), delta_payload({"content": bad})])
        assert error.details["field"] == "choices[].delta.content"


async def test_wrong_typed_reasoning_is_reported() -> None:
    error = await error_for([*terminal(), delta_payload({"reasoning_content": 12})])
    assert error.details["field"] == "choices[].delta.reasoning_content"


async def test_wrong_typed_tool_call_shape_is_reported() -> None:
    cases = [
        ({"tool_calls": {"no": "array"}}, "choices[].delta.tool_calls"),
        (
            {"tool_calls": [{"index": 0, "function": "grep"}]},
            "choices[].delta.tool_calls[].function",
        ),
        (
            {"tool_calls": [{"index": -1, "id": "c", "function": {}}]},
            "choices[].delta.tool_calls[].index",
        ),
    ]
    for delta, path in cases:
        error = await error_for([*terminal(), delta_payload(delta)])
        assert error.details["field"] == path


async def test_wrong_typed_finish_reason_is_reported_not_treated_as_absent() -> None:
    """A non-string reason would otherwise read as "the turn never finished",
    blaming truncation for a gateway bug."""
    error = await error_for([finish_payload(7)])
    assert error.details["field"] == "choices[].finish_reason"


async def test_non_object_payload_is_rejected_as_a_chunk() -> None:
    """``data: 5`` is handed over as that value: the loose construction does not
    force the declared type, so a scalar chunk must not be read as an empty
    choices-less usage chunk."""
    error = await error_for(raw_body=b"data: 5\n\ndata: [DONE]\n\n")
    assert error.details["field"] == "chunk"


async def test_multiple_choices_in_one_turn_is_reported() -> None:
    """We never send ``n``, so several candidates are an upstream defect — and
    picking one would make the answer depend on list order."""
    payloads = [
        chunk_envelope(
            choices=[
                {"index": 0, "delta": {"content": "A"}, "finish_reason": "stop"},
                {"index": 1, "delta": {"content": "B"}, "finish_reason": "stop"},
            ]
        )
    ]

    with pytest.raises(ProviderError, match="multiple completion choices"):
        await collect(Upstream(payloads).client(), req())


async def test_a_null_delta_or_absent_choices_contributes_nothing() -> None:
    """Two shapes the real protocol uses: a chunk whose ``delta`` is explicitly
    ``null``, and the usage-carrying chunk that has no ``choices`` key at all.
    Neither is a defect, and neither may be read as an empty assistant turn."""
    events = await events_for(
        [
            chunk_envelope(
                choices=[{"index": 0, "delta": None, "finish_reason": None}]
            ),
            {
                "id": "chatcmpl-test",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": "gpt-4o-mini",
                "usage": {
                    "prompt_tokens": 3,
                    "completion_tokens": 1,
                    "total_tokens": 4,
                },
            },
            *terminal(),
        ]
    )

    assert events == [
        UsageDelta(input_tokens=3, output_tokens=1),
        Stop(StopReason.STOP),
    ]


async def test_legacy_function_call_protocol_is_reported_not_misread() -> None:
    """A gateway on the deprecated single-``function_call`` protocol would
    otherwise stream calls we never read and end with a reason we map to STOP:
    the run would finish believing the model answered in prose. Reported, not
    guessed at."""
    error = await error_for(
        [
            *terminal(),
            delta_payload({"function_call": {"name": "grep", "arguments": "{}"}}),
        ]
    )

    assert "legacy function_call protocol" in error.message


async def test_choices_that_are_not_a_list_are_reported() -> None:
    body = f"data: {json.dumps(chunk_envelope(choices='nope'))}\n\ndata: [DONE]\n\n"
    error = await error_for(raw_body=body.encode())
    assert error.details["field"] == "choices"


async def test_null_entries_inside_containers_are_skipped() -> None:
    """A ``null`` inside ``choices`` or ``tool_calls`` is a gap to step over,
    not an element to read (and the array position of the entries after it is
    still the slot, so a call cannot land in the wrong fragment stream)."""
    events = await events_for(
        [
            chunk_envelope(choices=[None]),
            delta_payload(
                {"tool_calls": [None, {"id": "c0", "function": {"arguments": "{}"}}]}
            ),
            *terminal(StopReason.TOOL_CALLS),
        ]
    )

    assert events == [
        ToolCallDelta(index=1, call_id="c0", name=None, arguments_delta="{}"),
        Stop(StopReason.TOOL_CALLS),
    ]


def test_a_raw_mapping_chunk_reads_like_a_constructed_one() -> None:
    """The SDK normally constructs models, but a response it does not map can
    arrive as a plain mapping — and reading a dict's fields as "absent" would
    silently drop model text. Both shapes must yield the same events.

    Asserted on the reader directly: no gateway we can record sends this shape,
    and inventing one in a fixture would only document a guess.
    """
    raw = {
        "id": "x",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "m",
        "choices": [
            {
                "index": 0,
                "delta": {
                    "content": "loose",
                    "tool_calls": [
                        {"index": 0, "id": "c", "function": {"arguments": "{}"}}
                    ],
                },
                "finish_reason": None,
            }
        ],
        "usage": {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3},
    }

    events, reason = _chunk_events(raw)
    assert events == [
        TextDelta("loose"),
        ToolCallDelta(index=0, call_id="c", name=None, arguments_delta="{}"),
        UsageDelta(input_tokens=2, output_tokens=1),
    ]
    assert reason is None
    # The same payload through a constructed model, for the parity claim.
    assert _chunk_events(ChatCompletionChunk.model_construct(**raw))[0][:1] == [
        TextDelta("loose")
    ]


async def test_absent_and_null_fields_produce_no_events() -> None:
    """The chunks a real stream is full of — role-only, empty content, null or
    empty tool calls, no usage — must contribute nothing rather than no-op
    deltas."""
    events = await events_for(
        [
            delta_payload({}),
            delta_payload({"role": "assistant"}),
            delta_payload({"content": ""}),
            delta_payload({"content": None, "tool_calls": None}),
            delta_payload({"tool_calls": []}),
            chunk_envelope(choices=[]),
            *terminal(),
        ]
    )

    assert events == [Stop(StopReason.STOP)]


async def test_empty_argument_fragments_are_dropped() -> None:
    """A gateway that repeats ``{"arguments": ""}`` per chunk would otherwise
    push a no-op delta per chunk; T4.1's ``ToolCallDelta`` refuses them."""
    events = await events_for(
        [
            delta_payload(
                {"tool_calls": [{"index": 0, "function": {"arguments": ""}}]}
            ),
            delta_payload(
                {"tool_calls": [{"index": 0, "id": "c", "function": {"name": "grep"}}]}
            ),
            *terminal(StopReason.TOOL_CALLS),
        ]
    )

    assert events == [
        ToolCallDelta(index=0, call_id="c", name="grep", arguments_delta=""),
        Stop(StopReason.TOOL_CALLS),
    ]


async def test_missing_index_collapses_to_array_position() -> None:
    """Single-call gateways omit ``index``; T4.1's rule is that the client
    normalizes, not that the fold guesses."""
    events = await events_for(
        [
            delta_payload(
                {
                    "tool_calls": [
                        {"id": "c0", "function": {"name": "grep", "arguments": "{}"}}
                    ]
                }
            ),
            *terminal(StopReason.TOOL_CALLS),
        ]
    )

    assert events[0] == ToolCallDelta(
        index=0, call_id="c0", name="grep", arguments_delta="{}"
    )


async def test_string_index_is_coerced_by_the_sdk_not_by_us() -> None:
    """Observed SDK behaviour, pinned so that an upgrade which stops coercing
    shows up here as a malformed-field error instead of silently moving a call
    into a different slot."""
    events = await events_for(
        [
            delta_payload(
                {
                    "tool_calls": [
                        {"index": "0", "id": "c", "function": {"arguments": "{}"}}
                    ]
                }
            ),
            *terminal(StopReason.TOOL_CALLS),
        ]
    )

    assert isinstance(events[0], ToolCallDelta)
    assert events[0].index == 0


async def test_usage_mapping_never_invents_cache_writes() -> None:
    """Chat Completions has no cache-write counter and documents
    ``reasoning_tokens`` as a *subset* of ``completion_tokens``: both must stay
    out of the totals, or the §8.10 circuit breaker gets billed for tokens that
    do not exist upstream."""
    events = await events_for(
        [
            usage_payload(
                {
                    "prompt_tokens": 100,
                    "completion_tokens": 20,
                    "total_tokens": 120,
                    "prompt_tokens_details": {"cached_tokens": 30, "audio_tokens": 0},
                    "completion_tokens_details": {
                        "reasoning_tokens": 12,
                        "audio_tokens": 0,
                    },
                }
            ),
            *terminal(),
        ]
    )

    usage = events[0]
    assert usage == UsageDelta(input_tokens=100, output_tokens=20, cache_read_tokens=30)
    assert usage.cache_write_tokens == 0
    assert usage.total_tokens == 150  # reasoning tokens are not counted twice


async def test_usage_values_the_sdk_coerces_are_accepted() -> None:
    """Also observed behaviour: ``usage`` is parsed into a validated model, so
    ``"12"`` arrives as ``12``. We must not report that as malformed — the
    coercion is not ours to undo."""
    events = await events_for(
        [
            usage_payload(
                {"prompt_tokens": "12", "completion_tokens": 2, "total_tokens": 14}
            ),
            *terminal(),
        ]
    )

    assert events[0] == UsageDelta(input_tokens=12, output_tokens=2)


async def test_negative_usage_counts_are_reported() -> None:
    error = await error_for(
        [
            usage_payload(
                {"prompt_tokens": -3, "completion_tokens": 2, "total_tokens": -1}
            ),
            *terminal(),
        ]
    )

    assert error.details["field"] == "usage.prompt_tokens"


async def test_usage_is_forwarded_unchanged_when_a_gateway_reports_twice() -> None:
    """The client does not merge or sum usage reports (some gateways repeat
    them); choosing which one is true is T4.1's replace-on-each-event rule."""
    payloads = [
        usage_payload(
            {"prompt_tokens": 10, "completion_tokens": 1, "total_tokens": 11}
        ),
        usage_payload(
            {"prompt_tokens": 20, "completion_tokens": 2, "total_tokens": 22}
        ),
        *terminal(),
    ]

    events = await events_for(payloads)
    turn = await fold_model_stream(await Upstream(payloads).client().stream(req()))

    assert events[:2] == [
        UsageDelta(input_tokens=10, output_tokens=1),
        UsageDelta(input_tokens=20, output_tokens=2),
    ]
    assert turn.usage == UsageDelta(input_tokens=20, output_tokens=2)


# ---------------------------------------------------------------------------
# request translation
# ---------------------------------------------------------------------------


def test_optional_scalars_become_omit_not_none() -> None:
    """The SDK sends JSON ``null`` for a passed ``None`` and leaves a key out
    only for the sentinel, so this translation is what keeps T4.1's
    "``None`` = no opinion" honest."""
    kwargs = request_kwargs(req())

    assert kwargs["temperature"] is openai.omit
    assert kwargs["top_p"] is openai.omit
    assert kwargs["max_tokens"] is openai.omit
    assert kwargs["stream"] is True
    assert kwargs["stream_options"] == {"include_usage": True}
    assert (
        request_kwargs(req(), send_stream_usage=False)["stream_options"] is openai.omit
    )

    given = request_kwargs(req(temperature=0.0, top_p=1.0, max_tokens=1))
    assert (given["temperature"], given["top_p"], given["max_tokens"]) == (0.0, 1.0, 1)


async def test_wire_body_omits_unset_scalars_entirely() -> None:
    """The observable version of the same rule: what goes on the socket. A
    ``"temperature": null`` here is what makes models that reject the parameter
    fail, so "key absent" is the requirement, not "key is null"."""
    upstream = Upstream(recorded("prose_with_usage.jsonl"))

    await collect(upstream.client(), req())

    sent = upstream.requests[0]
    assert "temperature" not in sent
    assert "top_p" not in sent
    assert "max_tokens" not in sent
    # An empty tools array is rejected by the API; "no tools" must be absence.
    assert "tools" not in sent
    assert sent["stream"] is True
    assert sent["stream_options"] == {"include_usage": True}
    assert sent["messages"] == [{"role": "user", "content": "hi"}]


async def test_set_scalars_do_reach_the_wire() -> None:
    upstream = Upstream(recorded("prose_with_usage.jsonl"))

    await collect(upstream.client(), req(temperature=0.25, max_tokens=64))

    assert upstream.requests[0]["temperature"] == 0.25
    assert upstream.requests[0]["max_tokens"] == 64


async def test_usage_can_be_declined_for_stubborn_gateways() -> None:
    """Declining omits the field entirely rather than sending it false: the
    gateways that need this switch are the ones that reject unknown request
    fields, and they reject the key either way."""
    upstream = Upstream(recorded("prose_with_usage.jsonl"))

    await collect(upstream.client(send_stream_usage=False), req())

    assert "stream_options" not in upstream.requests[0]


def test_message_projection_is_the_replay_contract() -> None:
    call = ModelToolCall("c1", "grep", '{"pattern": tru')  # broken JSON, verbatim
    messages = to_chat_messages(
        req(
            ModelMessage.system("persona"),
            ModelMessage.user("question"),
            ModelMessage.assistant("", [call]),
            ModelMessage.tool_result("c1", "3 matches"),
        )
    )

    assert messages[0] == {"role": "system", "content": "persona"}
    assert messages[1] == {"role": "user", "content": "question"}
    # A call-only assistant turn sends content=None (the shape the API itself
    # returns) plus the arguments exactly as the model wrote them.
    assert messages[2] == {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": "c1",
                "type": "function",
                "function": {"name": "grep", "arguments": '{"pattern": tru'},
            }
        ],
    }
    assert messages[3] == {"role": "tool", "tool_call_id": "c1", "content": "3 matches"}


def test_image_turns_take_the_list_shape_and_text_turns_stay_strings() -> None:
    """T14.6's wire rule, both halves in one projection: a user turn WITH
    images sends the Chat Completions list-of-parts shape (data URLs, in
    order), and every text-only turn keeps the M4-pinned string shape —
    the array form exists only when an image is present."""
    png = ModelImagePart(data_base64="aGVsbG8=", media_type="image/png")
    jpeg = ModelImagePart(data_base64="d29ybGQ=", media_type="image/jpeg")
    messages = to_chat_messages(
        req(
            ModelMessage.user("compare these", [png, jpeg]),
            ModelMessage.user("plain"),
        )
    )
    assert messages[0] == {
        "role": "user",
        "content": [
            {"type": "text", "text": "compare these"},
            {
                "type": "image_url",
                "image_url": {"url": "data:image/png;base64,aGVsbG8="},
            },
            {
                "type": "image_url",
                "image_url": {"url": "data:image/jpeg;base64,d29ybGQ="},
            },
        ],
    }
    assert messages[1] == {"role": "user", "content": "plain"}


def test_an_image_only_turn_omits_the_empty_text_part() -> None:
    """Some compatible gateways reject a zero-length text part; a turn whose
    content is images alone needs no text entry at all."""
    png = ModelImagePart(data_base64="aGVsbG8=", media_type="image/png")
    messages = to_chat_messages(req(ModelMessage.user("", [png])))
    assert messages[0]["content"] == [
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,aGVsbG8="}}
    ]


async def test_an_image_request_reaches_the_wire() -> None:
    """End-to-end through the real SDK request path (the recorded-fixture
    harness): what ``to_chat_messages`` decided is what ``create()`` sends."""
    upstream = Upstream(recorded("prose_with_usage.jsonl"))
    request = req(
        ModelMessage.user("what is this", [ModelImagePart("aGVsbG8=", "image/png")])
    )

    await collect(upstream.client(), request)

    assert upstream.requests[0]["messages"][-1]["content"][1] == {
        "type": "image_url",
        "image_url": {"url": "data:image/png;base64,aGVsbG8="},
    }


async def test_tool_results_reach_the_wire_by_id() -> None:
    """The loop's second turn sends the tool outcome back; if ``tool_call_id``
    or the verbatim arguments were lost here, the provider would reject the whole
    history — which is why the seam's "arguments are text" rule has to survive
    translation unchanged."""
    upstream = Upstream(recorded("prose_with_usage.jsonl"))
    request = req(
        ModelMessage.user("hi"),
        ModelMessage.assistant("", [ModelToolCall("c1", "grep", '{"pattern": "x"}')]),
        ModelMessage.tool_result("c1", "3 matches"),
    )

    await collect(upstream.client(), request)

    assert upstream.requests[0]["messages"][1:] == [
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "grep", "arguments": '{"pattern": "x"}'},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "3 matches"},
    ]


def test_tool_projection_copies_the_schema() -> None:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {"path": {"type": "string"}},
    }
    tools = to_chat_tools(req(tools=(ModelTool("read_file", "Read a file", schema),)))
    assert isinstance(tools, list)

    assert tools == [
        {
            "type": "function",
            "function": {
                "name": "read_file",
                "description": "Read a file",
                "parameters": schema,
            },
        }
    ]
    # Copied, not aliased: the request outlives this call, and a shared mapping
    # would let a registry snapshot be mutated through the transport.
    assert tools[0]["function"]["parameters"] is not schema
    schema["type"] = "string"
    assert tools[0]["function"]["parameters"]["type"] == "object"
    # `strict` is not declared — that is the registry's call (T6.1).
    assert "strict" not in tools[0]["function"]
    assert to_chat_tools(req()) is openai.omit


async def test_tools_reach_the_wire_in_provider_shape() -> None:
    upstream = Upstream(recorded("prose_with_usage.jsonl"))

    await collect(
        upstream.client(), req(tools=(ModelTool("grep", "Search", {"type": "object"}),))
    )

    assert upstream.requests[0]["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "grep",
                "description": "Search",
                "parameters": {"type": "object"},
            },
        }
    ]


# ---------------------------------------------------------------------------
# construction and lifecycle
# ---------------------------------------------------------------------------


def test_blank_api_key_fails_at_construction() -> None:
    """Reachable only by bypassing the schema validator (which already rejects an
    empty key) — hence ``model_construct``. The point is that no client can exist
    which would fail at the first token instead."""
    cfg = ProviderConfig.model_construct(
        base_url="http://provider.test/v1",
        api_key=SecretStr("  "),
        model_name="gpt-4o-mini",
        timeout_s=120.0,
        retries=2,
    )

    with pytest.raises(ModelShapeError, match="provider.api_key is empty"):
        OpenAIModelClient(cfg)


def test_config_reaches_the_sdk_client() -> None:
    """§13-D1's three fields plus the two operational ones: nothing else about
    the provider is configurable, so this is the whole wiring surface."""
    cfg = config(timeout_s=11.0, retries=0)
    http_client = httpx2.AsyncClient(
        transport=httpx2.MockTransport(Upstream([]).handler)
    )
    client = OpenAIModelClient(cfg, http_client=http_client)

    assert str(client._client.base_url) == "http://provider.test/v1/"
    assert client._client.max_retries == 0
    assert client._client.timeout == 11.0
    assert not http_client.is_closed

    asyncio.run(client.aclose())
    assert http_client.is_closed


async def test_close_backstop_swallows_and_logs_a_failing_source(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Our ``finally`` covers a source that fails while being closed: the turn
    is already over by then (cancelled, completed, or failing), and a teardown
    accident must not replace that reason — hence log-and-swallow, with the
    class name only in the log line.

    This is asserted against a stub rather than the SDK's stream because on the
    SDK path the SDK performs the close itself, and an error from *its* iterator
    is not ours to translate (the cancellation case below pins what we do
    control: that the upstream ends up closed and the run sees
    ``CancelledError``, not a teardown error of ours).
    """

    class Exploding:
        def __init__(self) -> None:
            self.close_calls = 0

        async def aclose(self) -> None:
            self.close_calls += 1
            raise RuntimeError(f"socket already gone {ECHO_MARKER}")

    class NoCloser:
        pass

    source = Exploding()
    with caplog.at_level("WARNING"):
        await _aclose(source)
        await _aclose(NoCloser())  # absent closer: skipped, not an error

    assert source.close_calls == 1
    logs = [r for r in caplog.records if r.message == "provider_stream_close_failed"]
    assert len(logs) == 1  # only the source that has a closer gets a line
    assert logs[0].__dict__["error_type"] == "RuntimeError"
    assert ECHO_MARKER not in logs[0].getMessage()


async def test_cancellation_closes_the_upstream_and_stays_a_cancellation() -> None:
    """The other half of the same guarantee on the real path: cancelling the
    consumer leaves the upstream stream closed (T4.5 cancels runs routinely,
    and a leaked stream per cancelled run slowly exhausts the pool) and the
    exception the loop sees is ``CancelledError`` — invariant #3's "a cancelled
    run is not a failed run" starts here."""
    upstream = Upstream(recorded("prose_with_usage.jsonl"), gap_s=0.05)
    stream = await upstream.client().stream(req())

    assert await anext(stream) == TextDelta("Hello")
    assert upstream.body is not None and not upstream.body.closed

    async def rest() -> list[Any]:
        return [event async for event in stream]

    task = asyncio.create_task(rest())
    await asyncio.sleep(0)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert upstream.body.closed


# ---------------------------------------------------------------------------
# seam parity: two implementations, one contract
# ---------------------------------------------------------------------------


async def test_real_and_scripted_clients_agree_on_a_prose_turn() -> None:
    """The point of the seam: swapping the provider must not change what the
    loop sees, so recorded wire chunks and a hand-written script fold
    identically."""
    live = await fold_model_stream(
        await Upstream(recorded("prose_with_usage.jsonl")).client().stream(req())
    )
    scripted = await fold_model_stream(
        await ScriptedModelClient(
            [
                [
                    TextDelta("Hello"),
                    TextDelta(" world"),
                    UsageDelta(11, 3, 5),
                    Stop(StopReason.STOP),
                ]
            ]
        ).stream(req())
    )

    assert live.text == scripted.text == "Hello world"
    assert live.stop is scripted.stop
    assert live.usage == scripted.usage


# ---------------------------------------------------------------------------
# live call (opt-in)
# ---------------------------------------------------------------------------


@pytest.mark.live
async def test_live_single_turn() -> None:
    """``VANILLA_RUN_LIVE=1`` only — and it reads the *shipped* config tree
    (§13-D1's three fields plus ``${env:OPENAI_API_KEY}``) rather than a
    test-local key, because what this proves is that this config talks to this
    gateway through this client.

    Run: ``uv run pytest -m live``.
    """
    if os.environ.get("VANILLA_RUN_LIVE") != "1":
        pytest.skip("set VANILLA_RUN_LIVE=1 to make a real provider call")
    # `config_environ()` is the same expansion source the service boots with:
    # a key that lives only in the deployment's `.env` must work here too
    # (load_env never writes it back into os.environ).
    loaded = load_config_files(
        repo_root=REPO_ROOT, config_dir=CONFIG_DIR, environ=config_environ()
    )
    assert loaded.settings is not None
    provider = loaded.settings.provider
    if not provider.api_key.get_secret_value().strip():
        pytest.skip("OPENAI_API_KEY is unset, so the shipped config has no credential")

    client = OpenAIModelClient(provider)
    turn = await fold_model_stream(
        await client.stream(
            ModelRequest(
                model=provider.model_name,
                messages=(ModelMessage.user("Reply with exactly the word: READY"),),
                max_tokens=32,
            )
        )
    )

    assert turn.stop is StopReason.STOP
    assert "READY" in turn.text.upper()
    assert not turn.tool_calls
    await client.aclose()
