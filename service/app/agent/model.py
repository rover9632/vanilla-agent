"""The model seam (docs/plan.md T4.1; §4 ``app/agent/model.py``).

Everything between the agent loop and a model provider, and nothing else:
the request DTOs the ContextBuilder (T4.3) produces, the event stream a
client emits, the fold that turns one stream back into one assistant turn,
the :class:`ModelClient` protocol both sides code against, and
:class:`ScriptedModelClient` — the in-memory client that makes the loop,
SSE, permissions and HITL testable without a provider (§10: *"Scripted-
ModelClient 让 loop 完全离线可测"*).

Why the seam is neutral rather than ``openai`` types
----------------------------------------------------
ADR-001 keeps the provider SDK in exactly one module (T4.2's
``app/agent/openai_client.py``). That is only enforceable if the vocabulary
on this side of it is ours: if ``ChatCompletionChunk`` reached the loop,
"framework-free" would mean "we wrote the framework ourselves, in OpenAI's
shape", and swapping or wrapping a gateway would be a rewrite of the loop.
The neutrality is also what lets the loop be driven by a script.

The stream contract
-------------------
One :meth:`ModelClient.stream` call is **one assistant turn** — one provider
request, not a whole conversation. A conforming stream terminates in exactly
one of two ways:

1. zero or more content events (:class:`TextDelta` / :class:`ReasoningDelta`
   / :class:`ToolCallDelta`) and any number of :class:`UsageDelta`, then one
   :class:`Stop` as the *final* event, then the iterator ends; or
2. an exception — :class:`app.core.errors.ProviderError` for an upstream
   failure, :class:`asyncio.CancelledError` for cancellation (invariant #3:
   cancellation lands at an await boundary and is therefore *never* a
   ``Stop``), :class:`ModelStreamError` if the transport saw this contract
   itself being violated.

No event may follow ``Stop``, and a stream that ends without one is an error,
not a completed turn: a truncated response must never be persisted as if the
model had finished. Both rules are *enforced* by the fold rather than only
documented, because "did the turn actually end" is the difference between a
resumable run and a corrupt one.

Calling convention: ``stream = await client.stream(req)`` and then
``async for event in stream``. The request is issued by the await, so
transport failures (auth, timeout, 4xx/5xx) surface at the call site instead
of hiding until the first ``__anext__``, and the client owns upstream-stream
cleanup inside itself — the loop never has to remember to close anything.

Decisions worth knowing before you change this file
---------------------------------------------------
* **Tool-call arguments travel as JSON *text*** (:attr:`ModelToolCall.arguments`,
  :attr:`ToolCallDelta.arguments_delta`), never as a parsed dict. The provider
  streams them in fragments; "the model wrote invalid JSON" is a failure the
  loop classifies (T4.4) rather than one that belongs in a transport, and an
  assistant turn has to be replayed to the provider byte-for-byte.
* **``UsageDelta`` carries absolute per-request totals, not increments.** Chat
  Completions reports usage once, at the end, for the request that just
  finished — so the fold *replaces* on each usage event and the run-level
  totals (§6 ``run.in_tok`` ...) are the sum across turns, which is the loop's
  arithmetic, not this module's.
* **Empty optional scalars mean "omit the parameter"** (``temperature=None``).
  Some current models 400 when ``temperature`` is sent at all, so defaulting
  it to ``1.0`` here would be a bug that only appears against a real gateway;
  ``None`` is the honest "no opinion", and ContextBuilder (T4.3) resolves
  thread override vs ``settings.provider`` into it.
* **Per-message shape is enforced, history integrity is only checkable.**
  :class:`ModelRequest` refuses an impossible message (an assistant turn with
  neither text nor calls), but deliberately does not refuse a history with an
  unanswered tool call — that is exactly what a cancelled run's history looks
  like, and the loop must be able to construct it in order to inspect and
  repair it. :func:`check_tool_call_integrity` is the machine-checkable form.
* **No identity, no persistence, no events.** A client that learned about
  ``user_id`` or wrote to ``event_log`` would be a second writer (invariant
  #1) and would put §8.2's predicate discipline in the wrong layer.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections import deque
from collections.abc import AsyncIterator, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Final, Protocol

from app.core import clock as clock_mod

# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class ModelShapeError(ValueError):
    """A DTO that could not exist was constructed: an assistant message with
    no content and no tool calls, a tool message without an id, a scripted
    turn that contradicts itself (``error`` *and* ``hang_after``).

    Always a programming error in *our* process, never provider output, so it
    is a ``ValueError`` and not an ``AppError``: the HTTP error registry
    (:mod:`app.core.errors`) is closed on purpose — subclasses declared in
    other modules would make that pinned registry depend on which test file
    happened to be imported (the same reasoning that retired ``AppError``
    inheritance for ``app.auth.passwords`` in T3.1).
    """


class ModelStreamError(RuntimeError):
    """A stream violated the contract in this module's docstring: an event
    after ``Stop``, a stream that ended without one, tool-call fragments
    whose id/name contradicted the first fragment.

    Raised by the fold, so a broken turn can never be mistaken for a finished
    one. Prompt content is never embedded in the message (§8.6) — the position
    and the offending index are enough to debug from.
    """


class ScriptExhaustedError(RuntimeError):
    """:class:`ScriptedModelClient` was asked for more turns than were
    scripted. A test-authoring bug, reported loudly: silently ending a run
    because the script ran dry would look like "the model stopped talking".
    """


# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------


class ModelRole(StrEnum):
    """The four roles Chat Completions accepts (ADR-001 pins that API).

    ``TOOL`` is a *result* message addressed to one tool call by id, which is
    what makes an unanswered tool call a request-integrity problem rather
    than a type-system one.
    """

    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"


class StopReason(StrEnum):
    """Terminal reasons, spelled exactly as the provider spells
    ``finish_reason`` — deliberate, so T4.2 is a table lookup rather than an
    invention, and so a run's terminal reason reads the same in the DB, on the
    event stream and in the upstream logs.

    The loop's behavior derives from this, it is not a parallel vocabulary:
    ``TOOL_CALLS`` is the *only* reason that keeps a run going, ``LENGTH``
    means the text is truncated (an outcome to report, not a success), and
    ``CONTENT_FILTER`` is a provider-side refusal the user has to see.

    An unrecognized upstream string maps to :attr:`STOP` (see
    :meth:`from_finish_reason`) — "the turn ended with nothing pending" is the
    least misleading reading of a vocabulary we do not know.
    """

    STOP = "stop"
    TOOL_CALLS = "tool_calls"
    LENGTH = "length"
    CONTENT_FILTER = "content_filter"

    @classmethod
    def from_finish_reason(cls, raw: str | None) -> tuple[StopReason, bool]:
        """Map a provider ``finish_reason`` to ``(reason, recognized)``.

        ``recognized`` is part of the return rather than a log line, because
        the caller (T4.2) is the only place that knows which model and stream
        produced the unknown string; the seam stays silent and the client
        decides whether that is a warning or a bug report. ``None`` — a gateway
        that closes the stream without ever sending a finish reason — maps to
        ``STOP`` but is *not* recognized, so the anomaly is reportable without
        turning it into an enum member we cannot validate.
        """
        if raw is not None:
            try:
                return cls(raw), True
            except ValueError:
                pass
        return cls.STOP, False


# ---------------------------------------------------------------------------
# Request DTOs
# ---------------------------------------------------------------------------

#: Names a provider will accept. Mirrors the OpenAI-compatible function-name
#: grammar, which our own namespaces already satisfy: ``mcp__<server>__<tool>``
#: (ADR-007) is lowercase plus underscore, plugin tools are slugs. Checking it
#: here costs nothing and turns a whole-request 400 — which would kill every
#: run that happened to load the tool — into a trace at registry build time.
TOOL_NAME_PATTERN: Final = r"^[a-zA-Z0-9_-]{1,64}$"
_TOOL_NAME_RE: Final = re.compile(TOOL_NAME_PATTERN)

#: ADR-007's namespaced tool name, kept next to the pattern it must satisfy:
#: both are constraints on what may appear in a request's ``tools`` array, so
#: they belong to the wire vocabulary (:mod:`app.agent.model`) rather than to
#: either consumer. :mod:`app.agent.context` gates ``mcp__<server>__*`` names on
#: the server's enabled bit (defensively), and :mod:`app.tools.registry` builds
#: the catalog that bit is about — neither may import the other (ContextBuilder
#: must not pre-empt the tool layer's authority; see the AST guard in
#: ``tests/unit/test_agent_context.py``), so the grammar lives here.
MCP_TOOL_PREFIX: Final = "mcp__"


def mcp_server_of(name: str) -> str | None:
    """The server half of an ``mcp__<server>__<tool>`` name, or ``None``.

    Server names are ``SlugStr`` (no underscore — :mod:`app.config.schema`), so
    the first ``__`` after the prefix cannot be ambiguous with the tool half.
    """
    if not name.startswith(MCP_TOOL_PREFIX):
        return None
    rest = name[len(MCP_TOOL_PREFIX) :]
    server, sep, tool = rest.partition("__")
    return server if sep and server and tool else None


@dataclass(frozen=True)
class ModelToolCall:
    """A completed tool call as the model produced it.

    :attr:`arguments` is raw JSON text, possibly ``""``: a call with no
    arguments arrives as ``""`` from some gateways and ``"{}"`` from others,
    and which one the model wrote is not ours to normalize — host-side
    argument validation (T6.1's ``args_model``) decides whether it is usable.
    """

    id: str
    name: str
    arguments: str

    def __post_init__(self) -> None:
        if not self.id:
            raise ModelShapeError("tool call id must be non-empty")
        if not self.name:
            raise ModelShapeError(f"tool call {self.id!r}: name must be non-empty")


#: A bare base64 payload: the alphabet, with at most the two `=` of padding.
#: Checked here because :mod:`app.agent.openai_client` embeds this string in
#: a ``data:`` URL — the shape guarantee belongs next to the value, not in
#: the transport that string-interpolates it.
_BASE64_RE: Final = re.compile(r"[A-Za-z0-9+/]+={0,2}")
#: ``image/<subtype>`` with a plain subtype — no parameters (``;``-shapes), no
#: emptiness. The transport writes it into the URL verbatim, so a media type
#: containing a quote, a space or a slash-suffix would forge URL structure.
_IMAGE_TYPE_RE: Final = re.compile(r"image/[A-Za-z0-9][A-Za-z0-9._+-]*")


@dataclass(frozen=True)
class ModelImagePart:
    """One raster image a user turn shows the model (T14.6/ADR-016).

    The "no multimodal content" gap at the bottom of this file closes here,
    **narrowly**: images ride user turns only, as base64 payloads + their
    sniffed media type (T14.3's magic-bytes label is the only source that can
    produce one). The transport renders a data URL; the estimate treats each
    part as a fixed cost (:data:`app.agent.context.IMAGE_TOKEN_COST`) because
    vision tokens follow provider tile math, never our character count — and
    counting base64 as chars would make the estimate a function of an
    encoding the model never sees.
    """

    data_base64: str
    media_type: str

    def __post_init__(self) -> None:
        if not _BASE64_RE.fullmatch(self.data_base64):
            raise ModelShapeError("image data_base64 is not a bare base64 payload")
        if not _IMAGE_TYPE_RE.fullmatch(self.media_type):
            raise ModelShapeError(
                f"image media_type {self.media_type!r} is not image/<subtype>"
            )


@dataclass(frozen=True)
class ModelMessage:
    """One message in the provider's view of the conversation.

    Text plus (user turns only) image parts — see :class:`ModelImagePart` and
    the "deliberate gaps" note at the bottom of this file. The four
    constructors are the shape-safe path; the direct one is kept public
    because the DB read side (T4.3 rendering ``message_part`` rows) needs to
    rebuild arbitrary roles from stored fields.
    """

    role: ModelRole
    content: str = ""
    tool_calls: tuple[ModelToolCall, ...] = ()
    tool_call_id: str | None = None
    image_parts: tuple[ModelImagePart, ...] = ()

    # -- construction shorthands -------------------------------------------

    @classmethod
    def system(cls, text: str) -> ModelMessage:
        return cls(ModelRole.SYSTEM, content=text)

    @classmethod
    def user(cls, text: str, images: Sequence[ModelImagePart] = ()) -> ModelMessage:
        return cls(ModelRole.USER, content=text, image_parts=tuple(images))

    @classmethod
    def assistant(
        cls, text: str = "", tool_calls: Sequence[ModelToolCall] = ()
    ) -> ModelMessage:
        return cls(ModelRole.ASSISTANT, content=text, tool_calls=tuple(tool_calls))

    @classmethod
    def tool_result(cls, tool_call_id: str, content: str) -> ModelMessage:
        """A tool outcome, addressed to the call it answers."""
        return cls(ModelRole.TOOL, content=content, tool_call_id=tool_call_id)

    # -- invariants ---------------------------------------------------------

    def __post_init__(self) -> None:
        if self.role is not ModelRole.USER and self.image_parts:
            # Only a user turn can show an image: system text is ours, an
            # assistant turn is what the model produced, and a tool result
            # arrives as text (MCP image results normalize into text too,
            # T11.3) — accepting images on any of them would teach the
            # renderer to trust a second source for bytes.
            raise ModelShapeError(f"{self.role} message cannot carry image parts")
        if self.role in (ModelRole.SYSTEM, ModelRole.USER):
            if self.tool_calls:
                raise ModelShapeError(f"{self.role} message cannot carry tool_calls")
            if self.tool_call_id is not None:
                raise ModelShapeError(f"{self.role} message cannot carry tool_call_id")
        elif self.role is ModelRole.ASSISTANT:
            if self.tool_call_id is not None:
                raise ModelShapeError(
                    "assistant message cannot carry tool_call_id: only the tool"
                    " result is addressed"
                )
            # An assistant turn with neither text nor calls is not something
            # the provider can be shown: it wastes a history slot and makes
            # the next turn's continuation meaningless. A model that produced
            # one is `ModelTurn.is_empty`, which the loop handles *before*
            # building a message; `to_assistant_message()` re-checks so a
            # handler that forgot cannot send an impossible history.
            if not self.content and not self.tool_calls:
                raise ModelShapeError(
                    "assistant message must have content or tool_calls"
                )
            ids = [call.id for call in self.tool_calls]
            if len(set(ids)) != len(ids):
                raise ModelShapeError(f"assistant message has duplicate ids: {ids}")
        else:  # TOOL
            if not self.tool_call_id:
                raise ModelShapeError("tool message requires a tool_call_id")
            if not self.content:
                raise ModelShapeError(
                    f"tool message for {self.tool_call_id!r} requires content:"
                    " a result-free tool message leaves the call unanswered"
                )
            if self.tool_calls:
                raise ModelShapeError("tool message cannot carry tool_calls")


@dataclass(frozen=True)
class ModelTool:
    """The provider-facing projection of a ``ToolSpec`` (§4, T6.1).

    Exactly the three fields a Chat Completions ``tools[].function`` takes.
    Everything else the registry knows — ``namespace``, ``kind``,
    ``read_only``, ``timeout_s``, the host-side ``args_model`` — stays out,
    because none of it is the model's business: putting it on the wire would
    hand the model a description of the policy it is subject to.

    No ``from_tool_spec`` helper: importing ``app.tools`` from here would invert
    the dependency (this module is a leaf, and T6.1's registry imports *it*), so
    the projection is the one line in ``ToolRegistry.catalog`` — which this class's
    own ``__post_init__`` then checks (name grammar, non-empty description, an
    ``object``-type schema), turning a registry bug into an error at build time
    instead of a 400 from the gateway mid-run.
    """

    name: str
    description: str
    input_schema: Mapping[str, Any]

    def __post_init__(self) -> None:
        if not _TOOL_NAME_RE.match(self.name):
            raise ModelShapeError(
                f"tool name {self.name!r} does not match {TOOL_NAME_PATTERN}"
            )
        if not self.description.strip():
            raise ModelShapeError(f"tool {self.name!r}: description must be non-empty")
        # Function parameters must be a JSON-Schema *object* schema; a missing
        # or non-`object` type is how a registry bug (or a hand-rolled spec)
        # would 400 the whole request.
        schema_type = self.input_schema.get("type")
        if schema_type != "object":
            raise ModelShapeError(
                f"tool {self.name!r}: input_schema must declare type='object',"
                f" got {schema_type!r}"
            )


@dataclass(frozen=True)
class ModelRequest:
    """One provider request: the full context for one assistant turn.

    The optional scalars are ``None`` to mean *omit*, and their ranges match
    :class:`app.config.schema.ProviderConfig` so a thread-level override that
    leaked past the API's own validation still cannot reach the provider with
    a value the config layer would have rejected. Which models are *allowed*
    is deliberately not checked here — that is a snapshot question (§6
    ``thread.model`` ∈ ``allowed_models``), owned by T4.3/T5.2, and repeating
    it would mean passing a snapshot into a DTO that a unit test must be able
    to construct.
    """

    model: str
    messages: tuple[ModelMessage, ...]
    tools: tuple[ModelTool, ...] = ()
    temperature: float | None = None
    top_p: float | None = None
    max_tokens: int | None = None

    def __post_init__(self) -> None:
        if not self.model.strip():
            raise ModelShapeError("model must be a non-empty string")
        if not self.messages:
            raise ModelShapeError(
                "messages must be non-empty: a request with no history is"
                " rejected by the provider and cannot be debugged from the 400"
            )
        names = [tool.name for tool in self.tools]
        if len(set(names)) != len(names):
            raise ModelShapeError(f"duplicate tool names in request: {names}")
        if self.temperature is not None and not 0.0 <= self.temperature <= 2.0:
            raise ModelShapeError(f"temperature {self.temperature!r} outside 0.0..2.0")
        if self.top_p is not None and not 0.0 < self.top_p <= 1.0:
            raise ModelShapeError(f"top_p {self.top_p!r} outside (0.0, 1.0]")
        if self.max_tokens is not None and self.max_tokens < 1:
            raise ModelShapeError(f"max_tokens must be >= 1, got {self.max_tokens!r}")

    def summary(self) -> dict[str, Any]:
        """A log- and DB-safe description of this request.

        No message content, no tool names or descriptions (§8.6 — this is what
        belongs in a log line or ``run.params_json``). It answers "what shape
        did we send" for a post-mortem: model, whether the optional scalars
        were sent at all, and how big the context was.
        """
        return {
            "model": self.model,
            "messages": len(self.messages),
            "roles": sorted({message.role.value for message in self.messages}),
            "tools": len(self.tools),
            "temperature": self.temperature,
            "top_p": self.top_p,
            "max_tokens": self.max_tokens,
        }


def check_tool_call_integrity(
    messages: Sequence[ModelMessage],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return ``(unanswered, stray)`` tool-call ids for a history.

    A provider requires every assistant ``tool_calls`` entry to be answered by
    a later ``tool`` message with the same id, and rejects a ``tool`` message
    that answers something not currently open (unknown id, or an id already
    answered — the replayed-thread case). :class:`ModelRequest` does *not*
    enforce that pairing at construction, on purpose: a cancelled run's
    history is exactly the broken-pairing case, and the loop must be able to
    build the object in order to look at it and repair it (append synthetic
    "cancelled" results, or drop the trailing assistant turn).

    Both lists are in first-occurrence order, and an id appears once per
    problem, so the result is safe to put in an error message or a log line.
    """
    open_ids: dict[str, None] = {}  # insertion-ordered set of pending calls
    answered: set[str] = set()
    stray: list[str] = []
    for message in messages:
        if message.role is ModelRole.ASSISTANT:
            for call in message.tool_calls:
                # Re-opening an id that was already answered is itself a
                # provider error; fold it into "stray" via the answered set so
                # one id never shows up in both lists for the same occurrence.
                if call.id in answered:
                    stray.append(call.id)
                else:
                    open_ids[call.id] = None
        elif message.role is ModelRole.TOOL:
            call_id = message.tool_call_id
            if call_id is not None and call_id in open_ids:
                del open_ids[call_id]
                answered.add(call_id)
            elif call_id is not None:
                stray.append(call_id)
    return tuple(open_ids), tuple(dict.fromkeys(stray))


# ---------------------------------------------------------------------------
# Stream events
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TextDelta:
    """One fragment of assistant prose. Concatenation order is arrival order.

    Non-empty by construction: the provider's trailing empty chunks (the
    ``finish_reason`` chunk carries an empty delta, and
    ``stream_options.include_usage`` adds a choices-less one) are T4.2's job to
    drop, so the loop never has to filter a no-op event out of a text run and
    the SSE layer never forwards an empty ``text.delta`` payload.
    """

    text: str

    def __post_init__(self) -> None:
        if not self.text:
            raise ModelShapeError(
                "TextDelta.text must be non-empty (drop empty chunks in the client)"
            )


@dataclass(frozen=True)
class ReasoningDelta:
    """One fragment of the model's reasoning/thinking channel.

    Its own channel, never merged into text: it is displayable (T5.4's
    ``thinking.delta``) but is not the assistant's answer, and it is *not*
    resent to the provider in a later turn. OpenAI-compatible gateways expose
    it under differing keys (``reasoning_content`` and friends), which is
    exactly the provider-shape detail T4.2 exists to hide (§10).
    """

    text: str

    def __post_init__(self) -> None:
        if not self.text:
            raise ModelShapeError(
                "ReasoningDelta.text must be non-empty (drop empty chunks in the"
                " client)"
            )


@dataclass(frozen=True)
class ToolCallDelta:
    """A fragment of one call in the assistant's pending call list.

    ``index`` is the slot position, and is what makes parallel calls
    reconstructible: Chat Completions interleaves fragments of several calls in
    one stream and tags each delta with its slot. The first fragment for an
    index normally carries ``call_id`` + ``name`` and no argument text; later
    fragments carry ``arguments_delta`` only. Repeating ``call_id``/``name`` on
    a later fragment is tolerated *only* when identical (some gateways re-send
    the header on every delta); a contradiction is a stream error, caught by
    the fold.

    A gateway that omits ``index`` must be normalized to ``0`` by the client
    (T4.2), not here: one call site translating a provider quirk beats the
    loop learning about it.
    """

    index: int
    call_id: str | None = None
    name: str | None = None
    arguments_delta: str = ""

    def __post_init__(self) -> None:
        if self.index < 0:
            raise ModelShapeError(f"ToolCallDelta.index must be >= 0, got {self.index}")
        if not (self.call_id or self.name or self.arguments_delta):
            raise ModelShapeError(
                f"ToolCallDelta(index={self.index}) is empty: a fragment must"
                " carry an id, a name, or argument text"
            )


@dataclass(frozen=True)
class UsageDelta:
    """Absolute token totals for this request (§6 ``usage`` columns).

    Not an increment, despite the event name inherited from §4's contract list:
    the provider reports usage once for the request that just ran, so a stream
    reporting it twice means "the second one is the truth" — the fold replaces,
    and the loop sums *across turns*. The four fields are exactly the ``usage``
    table's columns, so the ledger row is a copy rather than a translation.
    Mind the asymmetry §6 as written leaves the loop to live with: ``run``
    carries only ``in_tok``/``out_tok``/``cache_read_tok``, so a per-run rollup
    drops cache *writes* — the budget answer is the ``usage`` ledger, not the
    run row. ``cache_write_tokens`` is here because §8.10 counts every token
    paid for; Chat Completions reports no such field, so T4.2 leaves it ``0``
    unless a gateway supplies one.
    """

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    def __post_init__(self) -> None:
        negative = [
            name
            for name, value in (
                ("input_tokens", self.input_tokens),
                ("output_tokens", self.output_tokens),
                ("cache_read_tokens", self.cache_read_tokens),
                ("cache_write_tokens", self.cache_write_tokens),
            )
            if value < 0
        ]
        if negative:
            raise ModelShapeError(f"usage counts cannot be negative: {negative}")

    @property
    def total_tokens(self) -> int:
        """What §8.10's budgets are counted against — deliberately the same
        expression as :attr:`app.db.usage.UsageTotals.total_tokens`."""
        return (
            self.input_tokens
            + self.output_tokens
            + self.cache_read_tokens
            + self.cache_write_tokens
        )


@dataclass(frozen=True)
class Stop:
    """The terminal event: must be present, and must be last (module
    docstring, "the stream contract")."""

    reason: StopReason


#: The union a client yields. A plain assignment rather than a ``TypeAlias``
#: declaration so it is also a runtime value: ``isinstance(event, ModelEvent)``
#: works, which tests use.
ModelEvent = TextDelta | ReasoningDelta | ToolCallDelta | UsageDelta | Stop


# ---------------------------------------------------------------------------
# The protocol
# ---------------------------------------------------------------------------


class ModelClient(Protocol):
    """The only model surface the loop sees.

    Structural, and deliberately *not* ``runtime_checkable``: a method
    returning an ``AsyncIterator`` cannot be probed by ``isinstance`` without
    consuming it, so conformance is Pyright's job. The check that actually
    runs in CI is the annotated assignment in
    ``tests/unit/test_agent_model.py``.

    Implementations must hold no per-stream state that is unsafe to share: the
    real client (T4.2) is one ``AsyncOpenAI`` instance serving concurrent
    runs, so anything it caches has to be request-scoped.
    :class:`ScriptedModelClient` is the deliberate exception — its turn queue is
    shared, mutable state meant to drive exactly one loop in one test.
    """

    async def stream(self, req: ModelRequest) -> AsyncIterator[ModelEvent]:
        """Issue one request and return its event stream for one assistant
        turn. See the module docstring for the termination contract; raising
        is how failure travels."""
        ...  # pragma: no cover - protocol declaration


# ---------------------------------------------------------------------------
# Folding events back into a turn
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ModelTurn:
    """The assembled result of one stream: what the loop persists as the
    assistant message, and what the tool dispatcher (T6.8) is handed.

    Produced only by :func:`fold_model_events` / :func:`fold_model_stream`,
    which is what guarantees a terminated turn: a stream that never sent
    ``Stop`` raises instead of producing a value with a missing reason.
    """

    text: str = ""
    reasoning: str = ""
    tool_calls: tuple[ModelToolCall, ...] = ()
    usage: UsageDelta | None = None
    stop: StopReason = StopReason.STOP

    @property
    def is_empty(self) -> bool:
        """No text and no calls: the model answered nothing.

        Possible in practice (a gateway that closes early; a model that emits
        only whitespace) and not sendable, which is why
        :meth:`to_assistant_message` refuses it. The loop branches on this
        *before* building a message: retry, fail the run with a readable code,
        or record the turn as a no-op.
        """
        return not self.text and not self.tool_calls

    def to_assistant_message(self) -> ModelMessage:
        """The history entry this turn contributes (text plus any calls).

        Reasoning is not carried: it is display state, not model state, and
        resending it is not part of the Chat Completions contract (ADR-001).
        Raises :class:`ModelShapeError` when :attr:`is_empty`.
        """
        if self.is_empty:
            raise ModelShapeError(
                "cannot append an empty assistant turn"
                f" (stop={self.stop.value!r}): handle ModelTurn.is_empty in the"
                " loop"
            )
        return ModelMessage.assistant(self.text, self.tool_calls)


@dataclass
class _CallSlot:
    """Accumulation state for one parallel tool call (private to
    :class:`TurnFolder`)."""

    index: int
    first_seen: int
    call_id: str | None = None
    name: str | None = None
    fragments: list[str] = field(default_factory=list)


class TurnFolder:
    """The single implementation of the fold, shared by every caller.

    Public on purpose (T4.4): the loop must forward deltas to the stream *as
    they arrive* **and** obtain the assembled turn, so it needs to feed events
    one at a time rather than hand a finished sequence to
    :func:`fold_model_events`. Either alternative is worse — buffering the whole
    turn to fold it after the fact makes the SSE layer wait for text it has
    already received, and re-implementing assembly in the loop would give delta
    concatenation a second owner, which is exactly the drift §4's split exists
    to prevent.

    Usage: ``folder = TurnFolder()``, then ``folder.feed(event)`` per event
    (raises :class:`ModelStreamError` on a contract violation, so a broken
    stream is discovered at the event that broke it), then ``folder.finish()``
    once — ``finish`` raises if no ``Stop`` was ever fed, so no partial stream
    can be mistaken for a completed turn.
    """

    def __init__(self) -> None:
        self._text: list[str] = []
        self._reasoning: list[str] = []
        self._calls: dict[int, _CallSlot] = {}
        self._order: list[int] = []
        self._usage: UsageDelta | None = None
        self._stop: StopReason | None = None
        self._count = 0
        # Event *type name* only: exception text may quote what kind of event
        # arrived, never what it said (§8.6).
        self._last_kind = "nothing"

    def feed(self, event: ModelEvent) -> None:
        position = self._count
        self._count += 1
        self._last_kind = type(event).__name__
        if self._stop is not None:
            raise ModelStreamError(
                f"{type(event).__name__} after Stop({self._stop.value!r}) at"
                f" position {position}: Stop must be the final event"
            )
        if isinstance(event, TextDelta):
            self._text.append(event.text)
        elif isinstance(event, ReasoningDelta):
            self._reasoning.append(event.text)
        elif isinstance(event, ToolCallDelta):
            self._feed_call(event, position)
        elif isinstance(event, UsageDelta):
            # Replace, never add: these are per-request totals (UsageDelta).
            self._usage = event
        elif isinstance(event, Stop):
            self._stop = event.reason
        else:
            # `ModelEvent` is a closed union, so this is unreachable for a
            # conforming client — and reachable the moment one is not (a raw
            # dict from a hand-rolled client, a variant added without updating
            # the union). Reading `.reason` off whatever arrived would end the
            # turn with a nonsense stop reason, or raise AttributeError and get
            # classified as *our* bug; a stream-contract violation is what it is.
            raise ModelStreamError(
                f"event at position {position} is not a ModelEvent:"
                f" {type(event).__name__}"
            )

    def _feed_call(self, event: ToolCallDelta, position: int) -> None:
        slot = self._calls.get(event.index)
        if slot is None:
            slot = _CallSlot(index=event.index, first_seen=position)
            self._calls[event.index] = slot
            self._order.append(event.index)
        for attr, value in (("call_id", event.call_id), ("name", event.name)):
            if value is None:
                continue
            current = getattr(slot, attr)
            if current is not None and current != value:
                raise ModelStreamError(
                    f"tool call slot {event.index} contradicts itself: {attr}"
                    f" changed from {current!r} to {value!r} at position"
                    f" {position}"
                )
            setattr(slot, attr, value)
        slot.fragments.append(event.arguments_delta)

    def finish(self) -> ModelTurn:
        if self._stop is None:
            raise ModelStreamError(
                f"stream ended without a Stop event ({self._count} event(s),"
                f" last was {self._last_kind}): a turn that did not terminate"
                " cannot be recorded as finished"
            )
        calls: list[ModelToolCall] = []
        seen_ids: dict[str, int] = {}
        for index in self._order:
            slot = self._calls[index]
            if not slot.call_id:
                raise ModelStreamError(
                    f"tool call slot {index} (first seen at position"
                    f" {slot.first_seen}) never carried a call id: a result"
                    " could not be addressed back to it"
                )
            if not slot.name:
                raise ModelStreamError(
                    f"tool call slot {index} (id {slot.call_id!r}) never carried"
                    " a tool name"
                )
            if slot.call_id in seen_ids:
                raise ModelStreamError(
                    f"tool call id {slot.call_id!r} reused by slots"
                    f" {index} and {seen_ids[slot.call_id]}: parallel calls must"
                    " be distinguishable"
                )
            seen_ids[slot.call_id] = index
            calls.append(
                ModelToolCall(
                    id=slot.call_id,
                    name=slot.name,
                    arguments="".join(slot.fragments),
                )
            )
        return ModelTurn(
            text="".join(self._text),
            reasoning="".join(self._reasoning),
            tool_calls=tuple(calls),
            usage=self._usage,
            stop=self._stop,
        )


def fold_model_events(events: Iterable[ModelEvent]) -> ModelTurn:
    """Fold a materialized event sequence into one turn.

    The synchronous half of the seam: scripted paths and unit tests use it, and
    keeping "delta assembly" in one reviewed function is what stops it from
    being reimplemented (and diverging) inside the loop and inside T4.2.
    """
    folder = TurnFolder()
    for event in events:
        folder.feed(event)
    return folder.finish()


async def fold_model_stream(events: AsyncIterator[ModelEvent]) -> ModelTurn:
    """Fold a live stream into one turn, awaiting each event.

    Cancellation propagates as itself: a cancelled task raises
    :class:`asyncio.CancelledError` out of the ``async for`` and produces no
    turn (invariant #3 — the caller must not mistake a cancelled turn for a
    completed one).
    """
    folder = TurnFolder()
    async for event in events:
        folder.feed(event)
    return folder.finish()


# ---------------------------------------------------------------------------
# Scripted client
# ---------------------------------------------------------------------------


def _split(text: str, size: int) -> list[str]:
    """Slice *text* into pieces of at most *size* characters (never empty)."""
    if size < 1:
        raise ModelShapeError(f"fragment size must be >= 1, got {size}")
    return [text[i : i + size] for i in range(0, len(text), size)]


@dataclass(frozen=True)
class ScriptedTurn:
    """One scripted assistant turn: the events to emit, plus how it ends.

    Three mutually coherent shapes:

    * a plain script — ``events`` ending in :class:`Stop`, the normal case;
    * a stream that dies — ``error`` plus ``fail_after`` = how many events are
      yielded before the exception. ``fail_after=0`` (the default when only
      ``error`` is given) means "raise instead of yielding anything", which is
      how a connection failure reads;
    * a stream that stalls — ``hang_after`` yields that many events and then
      awaits forever, so it is the *caller's* cancellation that ends it. That
      is the scenario invariant #3 and T4.5's supervisor need tested (a client
      that always finished promptly could never prove a cancelled run reaches a
      terminal state), and it is why a scripted client must be able to refuse
      to finish.

    The script is validated at construction against the stream contract: a
    ``Stop`` anywhere but last, an unterminated plain script, ``error`` and
    ``hang_after`` together, or an out-of-range cut point raises
    :class:`ModelShapeError` instead of producing a confusing failure later.
    Events past a cut point are simply never reached, which lets a script read
    as the full turn with one interruption in it.
    """

    events: tuple[ModelEvent, ...] = ()
    error: BaseException | None = None
    fail_after: int | None = None
    hang_after: int | None = None

    def __post_init__(self) -> None:
        stops = [i for i, event in enumerate(self.events) if isinstance(event, Stop)]
        if len(stops) > 1:
            raise ModelShapeError(f"script has {len(stops)} Stop events: {stops}")
        if stops and stops[0] != len(self.events) - 1:
            raise ModelShapeError(
                f"Stop at position {stops[0]} is not the last event (script has"
                f" {len(self.events)}): Stop must be terminal"
            )
        if self.error is not None and self.hang_after is not None:
            raise ModelShapeError(
                "script sets both error and hang_after: choose how it ends"
            )
        if self.error is not None and self.fail_after is None:
            # Normalize the shorthand (`error` alone = fail before anything is
            # yielded) into the field, so `stream()` reads one value and the
            # bounds check below covers both spellings.
            object.__setattr__(self, "fail_after", 0)
        if self.fail_after is not None and not 0 <= self.fail_after <= len(self.events):
            raise ModelShapeError(
                f"fail_after={self.fail_after} outside 0..{len(self.events)}"
                " (script length)"
            )
        if self.hang_after is not None and not 0 <= self.hang_after <= len(self.events):
            raise ModelShapeError(
                f"hang_after={self.hang_after} outside 0..{len(self.events)}"
                " (script length)"
            )
        if self.error is None and self.hang_after is None and not stops:
            raise ModelShapeError(
                "script ends neither with a Stop event nor with an error/hang"
                " cut point, so it would emit a stream that violates the"
                " contract in app.agent.model's docstring"
            )

    # -- builders -----------------------------------------------------------

    @staticmethod
    def text(*chunks: str, usage: UsageDelta | None = None) -> ScriptedTurn:
        """A prose turn: each *chunk* becomes a :class:`TextDelta`, then
        optional usage, then ``Stop(STOP)``."""
        events: list[ModelEvent] = [TextDelta(chunk) for chunk in chunks]
        if usage is not None:
            events.append(usage)
        events.append(Stop(StopReason.STOP))
        return ScriptedTurn(tuple(events))

    @staticmethod
    def tool_calls(
        *calls: tuple[str, Any],
        arguments_fragment: int | None = None,
        usage: UsageDelta | None = None,
    ) -> ScriptedTurn:
        """A tool-call turn, in the shape a provider really streams.

        Each call is ``(tool_name, arguments)``, where *arguments* is a mapping
        (serialized to compact JSON) or a raw string (used verbatim — that is
        how you script a model writing broken JSON). Call ids are
        ``call_<index>``, deterministic so tests can pin them.
        ``arguments_fragment`` slices the argument text into that many
        characters per delta, which is the only way to exercise the fold's
        concatenation without a socket.
        """
        events: list[ModelEvent] = []
        for index, (name, arguments) in enumerate(calls):
            if isinstance(arguments, str):
                text = arguments
            else:
                text = json.dumps(arguments, ensure_ascii=False, separators=(",", ":"))
            events.append(
                ToolCallDelta(index=index, call_id=f"call_{index}", name=name)
            )
            if not text:
                pieces: list[str] = []  # a no-argument call sends no fragments
            elif arguments_fragment is not None:
                # `is not None` rather than truthiness: a fragment size of 0 is
                # nonsense that `_split` reports, not a synonym for "unset".
                pieces = _split(text, arguments_fragment)
            else:
                pieces = [text]
            events.extend(
                ToolCallDelta(index=index, arguments_delta=piece) for piece in pieces
            )
        if usage is not None:
            events.append(usage)
        events.append(Stop(StopReason.TOOL_CALLS))
        return ScriptedTurn(tuple(events))


#: What :class:`ScriptedModelClient` accepts besides a
#: :class:`ScriptedTurn`: a bare string means "one prose turn with this text",
#: and an event sequence is an explicit script (validated exactly like a
#: ScriptedTurn's, so the shorthand cannot smuggle a malformed stream).
Script = ScriptedTurn | str | Sequence[ModelEvent]


def _coerce(script: Script) -> ScriptedTurn:
    if isinstance(script, ScriptedTurn):
        return script
    if isinstance(script, str):
        return ScriptedTurn.text(script)
    if isinstance(script, ModelEvent):
        raise ModelShapeError(
            f"{type(script).__name__} is a single event, not a script: pass a"
            " sequence of events or a ScriptedTurn"
        )
    return ScriptedTurn(tuple(script))


class ScriptedModelClient:
    """A :class:`ModelClient` that replays a script — the offline provider.

    Turn *n* answers call *n*, in order, and running out of scripts is an
    error rather than a silent stop: a run that ended because the script was
    short must not look like a model that decided to stop talking.

    The turn is taken by the ``await stream(...)`` call (which is also when the
    request is recorded in :attr:`requests`); its events are produced as the
    returned iterator is consumed. So the script advances when the request
    happens, not when someone gets around to reading the answer.

    :attr:`delay_s` is awaited before each event through the injectable clock
    (:mod:`app.core.clock`), so a test can drive a "slow" stream under
    :class:`app.core.clock.FakeClock` without real sleeping. ``0.0`` still
    yields to the event loop once per event, which is what makes cancelling a
    task mid-stream land inside the stream rather than before it starts.
    """

    def __init__(self, scripts: Sequence[Script] = (), *, delay_s: float = 0.0) -> None:
        if delay_s < 0:
            raise ModelShapeError(f"delay_s cannot be negative: {delay_s}")
        self._turns: deque[ScriptedTurn] = deque(_coerce(script) for script in scripts)
        self._scripted_total = len(self._turns)
        self.delay_s = delay_s
        self._requests: list[ModelRequest] = []
        # Never set: `hang_after` stalls here until the task is cancelled.
        # 3.12's `asyncio.Event` binds no loop until first use, so building a
        # client outside a running loop is fine.
        self._hang = asyncio.Event()

    # -- test surface -------------------------------------------------------

    @property
    def requests(self) -> tuple[ModelRequest, ...]:
        """Every request that was issued, in order — the hook T4.3's tests use
        to assert what ContextBuilder assembled, and T4.4's to count turns."""
        return tuple(self._requests)

    @property
    def pending_turns(self) -> int:
        """Scripted turns not yet taken."""
        return len(self._turns)

    def queue(self, *scripts: Script) -> None:
        """Append turns mid-test: a loop that needs one more round after an
        interrupt resolves, or a cancel-then-resume scenario."""
        self._turns.extend(_coerce(script) for script in scripts)
        self._scripted_total += len(scripts)

    # -- ModelClient --------------------------------------------------------

    async def stream(self, req: ModelRequest) -> AsyncIterator[ModelEvent]:
        if not self._turns:
            raise ScriptExhaustedError(
                f"no scripted turns left: request #{len(self._requests) + 1}"
                f" against a script of {self._scripted_total} turn(s)"
                f" (model={req.model!r}, messages={len(req.messages)},"
                f" tools={len(req.tools)})"
            )
        self._requests.append(req)
        return self._replay(self._turns.popleft())

    async def _replay(self, turn: ScriptedTurn) -> AsyncIterator[ModelEvent]:
        events = turn.events
        for position, event in enumerate(events):
            if turn.fail_after == position:
                # Validated pair: `fail_after` is only set with an error
                # (ScriptedTurn normalizes `error` alone to fail_after=0).
                assert turn.error is not None
                raise turn.error
            if turn.hang_after == position:
                await self._hang.wait()
            if self.delay_s:
                await clock_mod.sleep(self.delay_s)
            else:
                await asyncio.sleep(0)
            yield event
        if turn.fail_after == len(events):
            assert turn.error is not None  # same validated pair as above
            raise turn.error
        if turn.hang_after == len(events):
            await self._hang.wait()


# ---------------------------------------------------------------------------
# Deliberate gaps (each is a decision, not an oversight)
# ---------------------------------------------------------------------------
#
# * **Streaming only.** No ``complete()`` beside ``stream()``: the loop's one
#   output path is the event stream (ADR-002), and a non-streaming branch would
#   be a second, differently-tested way to produce a turn. A provider that
#   cannot stream is a client concern, not a protocol one.
# * **No token counting.** Estimation lives in ContextBuilder (T4.3, chars/4)
#   and calibration in T13.1 against reported usage. A ``count_tokens`` on this
#   protocol would invite trusting an estimate over the provider's own numbers.
# * **No ``tool_choice`` / ``parallel_tool_calls`` / ``response_format``.**
#   Nothing in v1 needs to force or forbid tool use, and each is a
#   provider-shaped parameter the loop should not branch on. When plan mode
#   (T8.4) needs "no tools", it sends an empty ``tools`` tuple — expressible
#   today.
# * **Images on user turns only (T14.6/ADR-016).** ``ModelMessage.content``
#   stays a string; :attr:`ModelMessage.image_parts` carries the raster half,
#   and the classmethod's shape check refuses it on every other role. Attachments
#   that do not qualify (non-images, over-cap, non-vision models) still reach the
#   model as TEXT — ContextBuilder renders a ``<file path=…/>`` reference and the
#   agent reads the bytes with the file tools (ADR-006). Deliberately *not* done:
#   audio/video/document parts, images on assistant turns (an assistant cannot
#   produce bytes it did not produce), and provider-URL images — a data URL from
#   bytes we already hold is the only shape the OpenAI-compatible surface shares.
# * **No per-request identity.** Nothing here knows a user, a thread or a run.
#   Usage attribution, the §8.10 budget gates and event writing belong to the
#   loop, the only single writer (invariant #1).
# * **No cancellation parameter.** Cancelling is asyncio's own: the task is
#   cancelled and the exception arrives at the next await in the stream
#   (invariant #3). A ``signal`` argument would be a second, weaker mechanism.
