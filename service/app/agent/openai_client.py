"""The one module that knows what an OpenAI chunk looks like (docs/plan.md
T4.2; ADR-001, §13-D1).

:class:`OpenAIModelClient` implements :class:`app.agent.model.ModelClient`
against ``AsyncOpenAI(base_url=...).chat.completions.create(stream=True)`` —
Chat Completions, not the Responses API. ADR-001's point is that the loop's
semantics stay ours: a reasoning item, an assistant-turn replay, or a
built-in web-search call is either our own implementation or out of scope,
never a transparent upstream feature that the loop would have to understand.

Everything upstream-shaped is decided here so that M4..M13 never see it. Each
choice below is one the loop would otherwise have to re-make, and several are
forced by observed SDK behaviour rather than taste:

* **Streamed chunks are constructed, not validated — and construction is
  inconsistent.** The SDK builds loosely, so any field can be absent, ``None``,
  or of the wrong type (``content: 5``, ``finish_reason: 7``, ``choices:
  "nope"`` all arrive without complaint, and a payload that is not an object at
  all arrives as that raw value), yet some nested models *are* coerced
  (``usage.prompt_tokens: "12"`` arrives as ``12``). Neither behaviour may be
  assumed, so every field is read through a type-checked accessor and
  present-but-nonsense is reported as :class:`app.core.errors.ProviderError`
  naming only the *field path*: dropping a wrong-typed ``content`` instead would
  silently delete model text from the answer, which is worse than a failed run.
  Because the coercion rules are the SDK's, the malformed-field cases are
  asserted through the SDK's own parser rather than with hand-built objects.
* **One pass per chunk.** :func:`_chunk_events` returns
  ``(events, raw_finish_reason)`` instead of emitting a ``Stop``: the walk needs
  the reason, and reading the chunk twice would let the two readings disagree.
* **The deprecated ``function_call`` protocol is refused, not ignored.** A
  gateway on it would stream calls we never read and end with a reason we map to
  ``STOP`` — the run would then finish believing the model had answered in prose.
  ``delta.refusal`` and ``delta.audio`` are the two fields deliberately dropped
  instead: v1 has no audio output and no refusal channel (§1.2 non-goals), and
  moderation cutoffs already arrive as ``finish_reason=content_filter``.
* **``None`` does not mean "omit" to this SDK.** ``temperature=None`` is sent
  as JSON ``null``; only the ``omit`` sentinel leaves the key out. So
  T4.1's "``None`` = no opinion" is translated to ``openai.omit`` here —
  and an empty ``tools`` list must be omitted rather than sent, because the
  API rejects a zero-length ``tools`` array while accepting its absence.
* **Empty deltas are dropped here.** The chunk carrying ``finish_reason``
  normally has ``delta={}``, and ``stream_options.include_usage`` appends a
  choices-less chunk; T4.1's delta DTOs reject empty text by construction, so
  "skip the no-ops" belongs at the boundary that produces them.
* **``Stop`` is emitted only after upstream has run dry.** With usage
  included, the usage chunk arrives *after* the ``finish_reason`` chunk, and
  T4.1's contract says ``Stop`` is terminal — so the reason is remembered and
  the event is yielded last. Everything else streams through untouched (a
  turn buffered to its end would make SSE useless).
* **A stream that never sends a finish reason is truncation**, reported as
  :class:`ProviderError` rather than a fabricated ``Stop(STOP)``: the
  alternative records a half turn as a completed assistant message.
  A *recognizable* reason maps through
  :meth:`app.agent.model.StopReason.from_finish_reason`; an unrecognized one
  still becomes ``Stop(STOP)`` but is logged (through the §8.6 redactor — the
  value is an arbitrary upstream string) so the oddity stays visible.
* **Retries belong to the SDK.** ``max_retries=cfg.retries``: a second retry
  loop here would double the provider's effective request rate while looking
  like one retry. Retryable means the SDK's set (connection errors,
  408/409/429/5xx); a 400 is deliberately not retried, because a malformed
  request is our bug and must fail immediately. ``timeout_s`` bounds each
  transport phase (connect/read/write/pool), **not** total wall clock — the
  run-level clock is ``limits.wall_clock_s`` in T4.4 (§8.10), and a long
  stream is legitimate as long as chunks keep arriving.
* **No upstream text in any message, detail, or log line.**
  ``str(APIStatusError)`` is literally ``"Error code: 400 - <upstream
  message>"``, and an upstream message can echo our prompt (§8.5); mid-stream
  ``{"error": ...}`` arrives as ``APIError`` whose ``str()`` *is* that message.
  The envelope therefore carries a fixed sentence plus the status number and
  the exception class name; the original rides in ``__cause__`` for the
  server-side traceback, which is the only place provider text may exist.
* **A blank key fails at construction.** ``AsyncOpenAI`` raises on
  ``api_key=""`` — with a message about its own parameter — and that would
  first happen at whatever runtime built the client. The config layer already
  rejects an empty ``provider.api_key``; this is the same rule stated once
  more, in our words, where it can name ``config/settings.yaml``.
* **Transport failures already arrive as openai errors.** The SDK's stream
  iterator wraps its own transport exceptions into ``APIConnectionError`` /
  ``APITimeoutError``, so the tuple we translate is
  ``(openai.OpenAIError, json.JSONDecodeError)`` — the second because a
  corrupt SSE line surfaces as a raw stdlib decode error. Anything else
  propagates as itself: if it is one of our bugs, T4.4's crash path
  (``RUN_FAILED`` plus traceback) is the honest report, not a 502 that blames
  the provider. Note the transport the SDK uses is ``httpx2`` (its renamed
  fork), not the ``httpx`` the web stack runs on — which is why neither is
  imported here.

Test seam: ``http_client=`` — an ``httpx2.AsyncClient`` over
``httpx2.MockTransport`` (the fork the SDK itself runs on) serves recorded SSE
bodies, so normalization is verified against the SDK's real parsing path
(chunk dicts → ``ChatCompletionChunk`` → events) while touching no socket.
Live traffic is
opt-in: ``VANILLA_RUN_LIVE=1`` selects the ``live``-marked cases in
``tests/unit/test_agent_openai_client.py``.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Mapping
from typing import Any, Final

import openai
from openai import AsyncOpenAI
from openai.types.chat import ChatCompletionChunk

from app.agent.model import (
    ModelEvent,
    ModelRequest,
    ModelShapeError,
    ModelStreamError,
    ReasoningDelta,
    Stop,
    StopReason,
    TextDelta,
    ToolCallDelta,
    UsageDelta,
)
from app.config.schema import ProviderConfig
from app.core.errors import ProviderError
from app.core.logging import get_logger, redact_secrets

_logger = get_logger("vanilla.agent.openai_client")

# Public surface: :class:`OpenAIModelClient` plus the three *request*-direction
# helpers (``request_kwargs`` / ``to_chat_messages`` / ``to_chat_tools``), which
# are pure over our own types and therefore safely assertable in isolation. The
# response-direction helpers stay private: the faithful way to hand one a chunk
# is to let the SDK parse it, so those paths are tested through
# ``httpx2.MockTransport`` with recorded wire bodies rather than with
# hand-built objects whose construction rules could drift from the SDK's.

#: How the walk reports a field whose *type* is nonsense, naming only the path
#: (never the value — an upstream field can echo prompt content, §8.6).
#: Dotted paths mirror the wire shape so a gateway bug is findable in one hop.
_MALFORMED: Final = "provider sent a malformed chat completion chunk"


def _malformed(path: str) -> ProviderError:
    return ProviderError(_MALFORMED, details={"field": path})


# ---------------------------------------------------------------------------
# Loose-field readers (every one of these exists because the SDK validates
# nothing on the streaming path)
# ---------------------------------------------------------------------------


def _field(obj: Any, name: str) -> Any:
    """Read ``name`` from a constructed model *or* a raw mapping.

    Both occur: the SDK constructs models for known fields, and anything that
    is not a documented field (``reasoning_content``) or a loosely-typed list
    element can still arrive as a plain dict.
    """
    if isinstance(obj, Mapping):
        return obj.get(name)
    return getattr(obj, name, None)


def _str_field(obj: Any, name: str, path: str) -> str | None:
    """A ``str`` field, or ``None`` when absent/null. Present-but-not-a-str is
    a malformed chunk: coercing would invent model text."""
    value = _field(obj, name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise _malformed(path)
    return value


def _int_field(obj: Any, name: str, path: str, *, minimum: int = 0) -> int | None:
    """An ``int`` field at or above *minimum*. ``bool`` is excluded on purpose:
    ``True`` is an ``int`` in Python, and ``{"prompt_tokens": true}`` must not
    become a billable 1."""
    value = _field(obj, name)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise _malformed(path)
    return value


def _detail_int(obj: Any, container: str, name: str) -> int:
    """``obj.<container>.<name>`` as a non-negative int, defaulting to 0."""
    inner = _field(obj, container)
    return _int_field(inner, name, f"{container}.{name}") or 0


def _holder(obj: Any, name: str, path: str) -> Any:
    """A field that must be a *container* (constructed model or mapping), or
    ``None``.

    Scalars are rejected rather than read as "absent": a gateway that sends
    ``"function": "grep"`` would otherwise produce a tool call that
    mysteriously has no name, and the fold's complaint would point at the
    wrong layer.
    """
    value = _field(obj, name)
    if value is None:
        return None
    if isinstance(value, (str, int, float, bool)):
        raise _malformed(path)
    return value


# ---------------------------------------------------------------------------
# Chunk -> seam events (per chunk; the caller owns the sequence contract)
# ---------------------------------------------------------------------------


def _choices_of(chunk: Any) -> list[Any]:
    # Either shape is readable: the SDK normally constructs models, but a
    # gateway response that it does not map can arrive as a plain mapping, and
    # silently reading a dict's fields as absent would drop model text. What is
    # never acceptable is a non-object payload (``data: 5`` comes back as the
    # int 5) pretending to be a chunk.
    if not isinstance(chunk, (ChatCompletionChunk, Mapping)):
        raise _malformed("chunk")
    raw = _field(chunk, "choices")
    if raw is None:
        # Legitimate: the usage-only chunk `include_usage` appends.
        return []
    if not isinstance(raw, list):
        raise _malformed("choices")
    return [choice for choice in raw if choice is not None]


def _finish_reason_of(choice: Any) -> str | None:
    return _str_field(choice, "finish_reason", "choices[].finish_reason")


def _tool_call_events(call_list: list[Any]) -> list[ModelEvent]:
    events: list[ModelEvent] = []
    for position, call in enumerate(call_list):
        if call is None:
            continue
        # T4.1: a gateway that omits `index` collapses to the array position.
        index = _int_field(
            call, "index", "choices[].delta.tool_calls[].index", minimum=0
        )
        slot = position if index is None else index
        call_id = _str_field(call, "id", "choices[].delta.tool_calls[].id")
        function = _holder(call, "function", "choices[].delta.tool_calls[].function")
        name = (
            _str_field(function, "name", "choices[].delta.tool_calls[].function.name")
            if function is not None
            else None
        )
        arguments = (
            _str_field(
                function, "arguments", "choices[].delta.tool_calls[].function.arguments"
            )
            if function is not None
            else None
        )
        if call_id is None and name is None and not arguments:
            continue  # a no-op fragment (the SDK's role-only delta)
        events.append(
            ToolCallDelta(
                index=slot,
                call_id=call_id,
                name=name,
                arguments_delta=arguments or "",
            )
        )
    return events


def _chunk_events(chunk: Any) -> tuple[list[ModelEvent], str | None]:
    """Translate one chunk into ``(events, raw_finish_reason)``.

    The reason is *returned*, not turned into a ``Stop``: the caller holds it
    until the stream is dry (usage arrives after it), which keeps the sequence
    rules in :func:`_translate_stream` and leaves this function per-chunk and
    I/O-free — the split that makes both halves reviewable on their own.
    """
    choices = _choices_of(chunk)
    if len(choices) > 1:
        # We never send `n`, so several candidates are an upstream defect, and
        # picking one would make the run's answer depend on list order.
        raise ProviderError("provider returned multiple completion choices")

    events: list[ModelEvent] = []
    for choice in choices:
        delta = _holder(choice, "delta", "choices[].delta")
        if delta is None:
            continue
        text = _str_field(delta, "content", "choices[].delta.content")
        if text:
            events.append(TextDelta(text))
        # Not an SDK field: gateways carry chain-of-thought under this key
        # (extra="allow" on the delta model), and the same reader works on a
        # dict or a constructed model.
        thinking = _str_field(
            delta, "reasoning_content", "choices[].delta.reasoning_content"
        )
        if thinking:
            events.append(ReasoningDelta(thinking))
        calls = _field(delta, "tool_calls")
        if calls is not None:
            if not isinstance(calls, list):
                raise _malformed("choices[].delta.tool_calls")
            events.extend(_tool_call_events(calls))
        elif _field(delta, "function_call") is not None:
            # The deprecated single-function protocol. Reported rather than
            # ignored: a gateway on it would otherwise stream a `function_call`
            # we never read, end with a reason we map to STOP, and the run
            # would finish believing the model had simply answered in prose.
            raise ProviderError(
                "provider used the legacy function_call protocol; only"
                " tool_calls is supported (ADR-001)"
            )
    reason: str | None = None
    for choice in choices:
        value = _finish_reason_of(choice)
        if value is not None:
            reason = value
    usage = _field(chunk, "usage")
    if usage is not None:
        events.append(_usage_event(usage))
    return events, reason


def _usage_event(usage: Any) -> UsageDelta:
    """``prompt/completion`` totals plus the prompt-side cache-read detail.

    Chat Completions reports **no cache-write counter**, so
    ``cache_write_tokens`` stays 0 rather than being inferred
    (``total - prompt - completion`` would feed the §8.10 circuit breaker a
    number that does not exist upstream, and would double-count anything the
    provider already folded into ``total_tokens``). ``reasoning_tokens`` is
    likewise not added anywhere: the API documents it as a *subset* of
    ``completion_tokens``, so summing it would bill the same tokens twice.
    """
    return UsageDelta(
        input_tokens=_int_field(usage, "prompt_tokens", "usage.prompt_tokens") or 0,
        output_tokens=_int_field(usage, "completion_tokens", "usage.completion_tokens")
        or 0,
        cache_read_tokens=_detail_int(usage, "prompt_tokens_details", "cached_tokens"),
    )


# ---------------------------------------------------------------------------
# Stream walk: sequence contract + deferred Stop
# ---------------------------------------------------------------------------


async def _translate_stream(
    source: AsyncIterator[Any], *, model: str
) -> AsyncIterator[ModelEvent]:
    """Drain an upstream chunk stream into one turn's seam events.

    Lazy by construction: events are yielded as each chunk arrives so T5.1 can
    forward them, and only ``Stop`` waits for the end (it must be terminal, and
    the usage chunk arrives after ``finish_reason``).
    """
    # None means "no finish reason seen yet"; the empty string is a *sent*
    # (if useless) reason, which is why presence is tracked by None-ness rather
    # than truthiness.
    reason_raw: str | None = None

    async for chunk in source:
        events, reason = _chunk_events(chunk)
        for event in events:
            yield event
        if reason is not None:
            if reason_raw is not None:
                # Ours is the sequence-level claim: two terminal markers in one
                # response is a broken stream, not a provider policy we should
                # pick a side of.
                raise ModelStreamError(
                    "provider sent more than one finish_reason for a single turn"
                )
            reason_raw = reason

    if reason_raw is None:
        raise ProviderError(
            "provider closed the stream without a finish reason",
            details={"model": model},
        )
    assert reason_raw is not None  # guarded by the check above
    stop_reason, recognized = StopReason.from_finish_reason(reason_raw)
    if not recognized:
        # The value is an arbitrary upstream string: redact before logging,
        # and report the model rather than the value's contents (§8.6).
        _logger.warning(
            "unrecognized_finish_reason",
            extra={
                "model": model,
                "finish_reason": redact_secrets(reason_raw),
            },
        )
    yield Stop(stop_reason)


# ---------------------------------------------------------------------------
# ModelRequest -> create() kwargs
# ---------------------------------------------------------------------------


def to_chat_messages(req: ModelRequest) -> list[dict[str, Any]]:
    """Neutral messages as Chat Completions dicts.

    An assistant turn with no text sends ``content: None`` (the shape the API
    itself returns for a call-only turn) while still carrying ``tool_calls``,
    and the tool-result role keeps ``tool_call_id`` — both are what make T4.1's
    "arguments are JSON text, results are addressed by id" rules survive the
    round trip.

    A user turn with images sends the Chat Completions **list-of-parts** shape
    (``[{type:text},{type:image_url}…]``, T14.6): the array form exists only
    when an image is present, so every text-only request on the wire is
    byte-identical to what M4 pinned — a provider that mishandles list
    content is never met by this deployment's default path. An empty text
    channel is omitted rather than sent as a zero-length text part: some
    compatible gateways reject empty text entries, and a message whose whole
    content is images does not need one.
    """
    messages: list[dict[str, Any]] = []
    for message in req.messages:
        if message.role.value == "tool":
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": message.tool_call_id,
                    "content": message.content,
                }
            )
            continue
        entry: dict[str, Any] = {
            "role": message.role.value,
            "content": message.content or None,
        }
        if message.image_parts:
            parts: list[dict[str, Any]] = []
            if message.content:
                parts.append({"type": "text", "text": message.content})
            parts.extend(
                {
                    "type": "image_url",
                    "image_url": {
                        "url": f"data:{part.media_type};base64,{part.data_base64}",
                    },
                }
                for part in message.image_parts
            )
            entry["content"] = parts
        if message.tool_calls:
            entry["tool_calls"] = [
                {
                    "id": call.id,
                    "type": "function",
                    "function": {"name": call.name, "arguments": call.arguments},
                }
                for call in message.tool_calls
            ]
        messages.append(entry)
    return messages


def to_chat_tools(req: ModelRequest) -> list[dict[str, Any]] | openai.Omit:
    """Registry schemas in the ``tools[].function`` shape, or ``omit``.

    ``input_schema`` *is* the ``parameters`` JSON Schema (T6.1 guarantees
    ``type: "object"``) and is copied rather than passed by reference, because
    the request outlives this call and a shared mapping would let a registry
    snapshot be mutated through the transport. ``strict`` is left unset:
    declaring a tool strict is the registry's decision, and a rejected
    name/description combination would otherwise surface here as an opaque 400.
    """
    if not req.tools:
        # Omitted, not `[]`: the API requires a non-empty array when the field
        # is present, so "no tools" can only be expressed by absence.
        return openai.omit
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": dict(tool.input_schema),
            },
        }
        for tool in req.tools
    ]


def request_kwargs(
    req: ModelRequest, *, send_stream_usage: bool = True
) -> dict[str, Any]:
    """The ``create()`` keyword arguments for one turn.

    ``None`` scalars become ``openai.omit``: this SDK sends JSON ``null`` for a
    passed ``None`` and leaves a key out only for the sentinel, so an
    untranslated ``None`` would ask the provider for "no temperature" in a way
    some models answer with a 400 (T4.1 reserves ``None`` for "no opinion").
    """
    return {
        "model": req.model,
        "messages": to_chat_messages(req),
        "tools": to_chat_tools(req),
        "temperature": openai.omit if req.temperature is None else req.temperature,
        "top_p": openai.omit if req.top_p is None else req.top_p,
        "max_tokens": openai.omit if req.max_tokens is None else req.max_tokens,
        "stream": True,
        # `include_usage` is what makes the §8.10 arithmetic possible at all on
        # a stream. Declining it *omits* the field rather than sending it false:
        # the escape hatch exists for gateways that reject unknown request
        # fields, and those reject the field whether its flag is true or false.
        # With usage off, a turn simply reports no usage (ModelTurn.usage stays
        # None) rather than failing.
        "stream_options": (
            {"include_usage": True} if send_stream_usage else openai.omit
        ),
    }


# ---------------------------------------------------------------------------
# The client
# ---------------------------------------------------------------------------


class OpenAIModelClient:
    """``ModelClient`` over an OpenAI-compatible Chat Completions stream.

    One instance serves concurrent runs (ADR-014's single process): it holds no
    per-stream state — the walk's state lives inside ``_translate_stream`` — and
    the SDK's own connection pool is what is shared.
    """

    def __init__(
        self,
        config: ProviderConfig,
        *,
        http_client: Any = None,
        send_stream_usage: bool = True,
    ) -> None:
        """``http_client`` is the test seam (an ``httpx2.AsyncClient`` on
        ``httpx2.MockTransport``); production passes nothing and the SDK builds
        its own client with our timeout and retry policy. It is typed ``Any``
        deliberately: naming the SDK's fork here would make ``app/**`` import a
        transitive dependency (the ADR-007 rule), and naming the web stack's
        ``httpx`` would name the wrong library.

        ``send_stream_usage`` gates the usage request. OpenAI only reports
        usage on a stream when asked, and the budget arithmetic wants it — but
        a gateway that rejects unknown request fields is a deployment reality,
        so the escape hatch exists rather than a code change (T13.6).
        """
        api_key = config.api_key.get_secret_value()
        if not api_key.strip():
            # Names the config key, never a value, and no upstream text exists
            # yet to echo (§8.6).
            raise ModelShapeError(
                "provider.api_key is empty: give it a value in"
                " config/settings.yaml via ${env:OPENAI_API_KEY}"
            )
        self._config = config
        self._send_stream_usage = send_stream_usage
        self._client = AsyncOpenAI(
            api_key=api_key,
            base_url=config.base_url,
            timeout=config.timeout_s,
            max_retries=config.retries,
            http_client=http_client,
        )

    async def stream(self, req: ModelRequest) -> AsyncIterator[ModelEvent]:
        """Issue one request and return its turn's event stream.

        Cancellation is asyncio's own: the upstream stream is closed in a
        ``finally`` on every exit path — completed turn, provider failure,
        cancelled task — so a cancelled run never leaks the connection.
        """
        kwargs = request_kwargs(req, send_stream_usage=self._send_stream_usage)
        try:
            source = await self._client.chat.completions.create(**kwargs)
        except (openai.OpenAIError, json.JSONDecodeError) as exc:
            raise _provider_error(exc, model=req.model) from exc

        async def iterate() -> AsyncIterator[ModelEvent]:
            try:
                async for event in _translate_stream(source, model=req.model):
                    yield event
            except (openai.OpenAIError, json.JSONDecodeError) as exc:
                raise _provider_error(exc, model=req.model) from exc
            finally:
                # A backstop. The SDK closes its own response when the
                # iterator ends *or* unwinds, so on that path this call finds
                # the stream already closed; what it covers is a source that
                # never closes itself (and it is tested as such, because a
                # close error raised *inside* the SDK's iterator belongs to
                # the SDK and reaches the consumer as-is).
                await _aclose(source)

        return iterate()

    async def aclose(self) -> None:
        """Release the pooled HTTP client (lifespan shutdown, T5.2)."""
        await self._client.close()


async def _aclose(source: Any) -> None:
    """Best-effort upstream close; a close failure is never the real error.

    Reaching this code means the turn is already over — completed, failing or
    cancelled — and that reason must not be replaced by a teardown accident,
    so anything raised here is swallowed after one log line carrying the
    exception's class name only (its message can name a URL or echo content,
    §8.6). A source without ``aclose`` is skipped: this is resource hygiene,
    not a type check.
    """
    closer = getattr(source, "aclose", None)
    if closer is None:
        return
    try:
        await closer()
    except Exception as exc:  # noqa: BLE001 - see docstring
        _logger.warning(
            "provider_stream_close_failed", extra={"error_type": type(exc).__name__}
        )


def _provider_error(exc: Exception, *, model: str) -> ProviderError:
    """Translate an upstream/transport failure into the §7 envelope source.

    Only the status *number* and the exception's *class name* travel:
    ``str(exc)`` of an ``APIStatusError`` embeds the upstream message (which
    can echo our prompt, §8.5) and an ``APIConnectionError``'s names the
    request URL. The
    original stays in ``__cause__`` for the server-side traceback log.
    """
    details: dict[str, Any] = {"model": model, "error_type": type(exc).__name__}
    status = getattr(exc, "status_code", None)
    if status is None:
        status = getattr(getattr(exc, "response", None), "status_code", None)
    if isinstance(status, int):
        details["provider_status"] = status
    return ProviderError("model provider request failed", details=details)
