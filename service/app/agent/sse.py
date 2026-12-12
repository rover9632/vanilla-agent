"""SSE fan-out (docs/plan.md T5.1) — the read side of ADR-002's truth stream.

Three objects, one rule. :class:`RunRecorder` is the loop's
:class:`app.agent.loop.EventSink` for one run (write side), :class:`EventHub` is
the supervisor's :class:`app.agent.runner.RunEventBus` *and* the thread-level
fan-out (delivery side), and the encoder at the bottom of this module turns an
:class:`app.agent.events.Event` into the bytes §7 promises. The rule that makes
them one design instead of three features:

**``event_log`` is the source of every frame; the hub carries wakeups, not
events.** A writer commits, then signals "there are new rows on thread *T*"; a
reader's own cursor decides what to read next (§7's ``Last-Event-ID`` semantics,
reused as the live path). Four consequences, each worth the restructure:

* **live ⊆ durable, structurally.** A frame cannot exist before its row is
  committed, so anything a connected client sees is already replayable. There is
  no second copy of the truth to keep in step, and the reconnect test
  (断线→重连→无缺失, 对比 ``event_log``) is a comparison against the only copy.
* **one delivery path, so "流上与重放必须一致" stops being a property you have to
  remember.** :meth:`EventHub.events` serves a brand-new connection, a
  reconnecting one, and a live one with the same loop: an ordering bug is a bug in
  all three at once, which is the cheaper invariant to hold than three promises.
* **there is no slow-client drop policy to configure, because nothing is buffered
  per client.** T5.1's brief asked for a policy that "不阻塞 run"; the honest
  version of that is a writer that physically cannot wait on a reader. Signalling
  an :class:`asyncio.Event` does not block, cannot overflow, and cannot lose data —
  a lagging browser reads more rows at its next wake-up, a stalled one holds
  nothing but its own connection. Bounded memory comes from ``limit`` (rows per
  read), not from a queue that silently discards frames whose payloads were the
  user's answer.
* **fan-out cost is per flush, not per event.** Deltas batch (see below), so a
  token storm wakes subscribers at the batch cadence rather than once per token.

**Deltas batch; boundaries flush.** T2.3's ``每 N 个或 200ms`` exists so a run does
not pay one transaction per token, but a run's *shape* — ``message.started``,
``tool_call.*``, every terminal state — must be durable the instant it is written,
for two reasons that are the same reason: a client reconnecting mid-answer must not
be served a stream where ``run.cancelled`` precedes the text it cancelled, and a
process that dies holding a buffer of deltas must not strand them.
:class:`RunRecorder` therefore flushes on anything that is not a delta and releases
itself when a terminal event passes through it, and :class:`EventHub` routes a
supervisor-written terminal event **through the run's recorder when one exists** —
which is how ":mod:`app.agent.runner` must not guess whether a message was open,
and must not read the event tail" stays true: the layer that *does* see every event
of the run in order is the one that closes the ordering, and it does it by writing
in order.

**Redaction happens here, once, before the append** (§8.6;
:func:`app.core.logging.redact_secrets` is the shared pattern set). Because the
live path *is* the log path, redacting before the write is what makes the wire
redacted — an implementation that pushed the in-memory payload would leak exactly
what the DB was careful not to store.

**What is deliberately not here**

* **No bubble closing.** A terminal ``run.*`` event with no matching
  ``message.completed`` means the open bubble was aborted — that rule belongs to
  the reducer (§4's runner note; T5.4's :file:`lib/reduce.ts` implements it),
  because it is a *reading* of the stream, not a fact in it. What this module
  guarantees, and what :mod:`tests.unit.test_agent_sse` pins with a reference fold,
  is the precondition that makes the rule sound: on both the live and the replay
  path the terminal event arrives, in log order, exactly once.
* **No HTTP.** §7's route (``GET /threads/{id}/stream``, the ``Last-Event-ID``
  header, the ``run_id``/``after`` query parameters, :data:`SSE_HEADERS` on the
  response) is T5.2's; this module hands it an async iterator of complete frames.
  Keeping FastAPI out of the file is what makes the replay tests need no server.
* **No cross-process fan-out** (ADR-014: one node). A second process would need the
  wake-up to come from the DB instead of memory — the read path here is already
  written for that, so only the wake-up would change.
* **No retention, no subscriber cap, no tuned backpressure.** T13.5's stability pass
  owns those; :meth:`EventHub.stats` and :attr:`RunRecorder.pending` are the
  counting they need.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from datetime import datetime
from types import MappingProxyType
from typing import Any, Final

from app.agent.events import Event, EventType
from app.agent.forward import joins_stream, owns_stream
from app.core import clock as clock_mod
from app.core.logging import get_logger, redact_secrets
from app.core.principal import Principal
from app.db.event_log import (
    DEFAULT_REPLAY_LIMIT,
    BatchPolicy,
    EventBatcher,
    EventInput,
    EventLogRepo,
    EventRef,
    StoredEvent,
)
from app.db.runs import RUN_TERMINAL, RunRepo

_logger = get_logger("vanilla.agent.sse")

# ---------------------------------------------------------------------------
# Defaults (§7's numbers, plus the mechanism values T13.5 may promote to settings)
# ---------------------------------------------------------------------------

#: §7's ``15s : ping``. Wall-clock rather than :mod:`app.core.clock`: a keep-alive
#: is about the connection's idle timer, which a FakeClock cannot represent honestly.
DEFAULT_HEARTBEAT_S: Final = 15.0

#: Rows one subscriber reads per wake-up. Bounds a lagged client's memory; a full
#: page means "read again immediately", so it never caps delivery.
DEFAULT_READ_LIMIT: Final = DEFAULT_REPLAY_LIMIT

#: The ``retry:`` frame — §7's reconnect advice, useful both to a browser's
#: ``EventSource`` and to T5.4's hand-rolled parser.
DEFAULT_RETRY_MS: Final = 3000

#: T2.3's batching triggers (count, age), reused verbatim: the §12 tradeoff
#: "many deltas, one writer transaction" is a repository decision, not this layer's.
DEFAULT_BATCH_POLICY: Final = BatchPolicy()

#: §7's response headers, in one place so the SSE contract lives with the encoder
#: and T5.2's route cannot forget them. ``Content-Type`` goes to
#: ``StreamingResponse(media_type=SSE_MEDIA_TYPE)``, not in here.
#:
#: ``no-transform`` is not decoration, it is load-bearing (found by T5.4's browser
#: run): an intermediary that gzip-compresses a stream buffers it, and a browser
#: *always* offers ``Accept-Encoding: gzip`` — so without this directive a proxy in
#: front of the service silently turns a live stream into one blob delivered at the
#: end of the run. ``curl`` shows no symptom because it offers no encoding, which is
#: exactly why this class of breakage needs a real browser to catch.
#: ``X-Accel-Buffering: no`` is nginx's equivalent switch.
SSE_HEADERS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "Cache-Control": "no-cache, no-transform",
        "X-Accel-Buffering": "no",
    }
)

SSE_MEDIA_TYPE: Final = "text/event-stream"

#: The comment frame that means "this connection is alive" and nothing else.
PING_FRAME: Final = ": ping\n\n"

#: Terminal states: the last *status* events a run will ever produce (§4's
#: lifecycle). Not the last *frames*: see :data:`STREAM_END_EVENTS` for why a
#: failed/cancelled run has one more row coming.
TERMINAL_EVENTS: Final = frozenset(
    {EventType.RUN_FINISHED, EventType.RUN_FAILED, EventType.RUN_CANCELLED}
)

#: The frame after which a run-bound stream may close on its own. Only
#: ``run.finished``: both producers of a failure or cancellation
#: (:func:`app.agent.loop.run_turns` and
#: :meth:`app.agent.runner.RunManager._publish_terminal`) emit §7's ``error``
#: signal *after* the terminal event, and a client that watches only ``error``
#: must not have its stream cut one frame short of the reason. The end is
#: therefore derived from the producers' documented order, not from a timer —
#: the one case that leaves a stream open is a run whose ``error`` row could not
#: be written, which is also a run whose record is already broken.
STREAM_END_EVENTS: Final = frozenset({EventType.RUN_FINISHED})

#: The only events allowed to wait for a batch flush. Everything else is a boundary
#: in the run's shape and must be durable the instant it exists — see the module
#: docstring's "Deltas batch; boundaries flush".
DELTA_EVENTS: Final = frozenset(
    {EventType.TEXT_DELTA, EventType.THINKING_DELTA, EventType.TOOL_ARGS_DELTA}
)

#: ``event_log.visibility`` (§6's CHECK). :data:`ALL_VISIBILITY` is the diagnostics
#: read — the trace inspector's ``GET /runs/{id}/events`` wants internal rows too.
UI_VISIBILITY: Final = "ui"
INTERNAL_VISIBILITY: Final = "internal"
ALL_VISIBILITY: Final = None


# ---------------------------------------------------------------------------
# §8.6 redaction, applied to the payload's leaves
# ---------------------------------------------------------------------------


def redact_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Run every string in *payload* through the shared secret patterns.

    Structured rather than serialize-redact-reparse: a payload is a document the
    client renders, and a regex over its JSON text would also mangle content that
    merely *looks* like a secret inside a sentence the model dictated, while
    missing nothing worth missing. Walking leaves keeps the shape exact and makes
    the actual rule visible: keys are ours, values may be the world's.

    Values JSON cannot represent are coerced (``bytes`` decoded, anything else
    ``str``) rather than raising: a payload holding a ``UUID`` is a caller's
    convenience, and turning it into a failed *run* — after the terminal row was
    written — would be the worse bug. Raw bytes are decoded rather than base64'd,
    because base64 of a tool's binary output is precisely the blob §8.6 does not
    want shipped on a stream; the caller owes an ``artifact`` reference instead.
    """
    return {str(key): _redact_value(value) for key, value in payload.items()}


def _redact_value(value: Any) -> Any:
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, bytes | bytearray | memoryview):
        return redact_secrets(bytes(value).decode("utf-8", "replace"))
    if isinstance(value, Mapping):
        return {str(key): _redact_value(item) for key, item in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return [_redact_value(item) for item in value]
    if value is None or isinstance(value, bool | int | float):
        return value
    return redact_secrets(str(value))


# ---------------------------------------------------------------------------
# Envelope conversion: the one place ``app.db`` rows meet ``app.agent`` events
# ---------------------------------------------------------------------------


def to_event(row: StoredEvent) -> Event:
    """A stored row as its envelope.

    Raises :class:`ValueError` for a row whose ``type`` is outside
    :class:`EventType` or whose ``ts`` does not parse — the strict form, for callers
    that want the corruption. :func:`_to_event` is what a stream uses.
    """
    try:
        event_type = EventType(row.event_type)
        stamp = datetime.fromisoformat(row.ts)
    except ValueError as exc:
        raise ValueError(f"event row {row.cursor} is unreadable: {exc}") from exc
    return Event(
        seq=row.seq,
        cursor=row.cursor,
        ts=stamp,
        thread_id=row.thread_id,
        run_id=row.run_id,
        source_run_id=row.source_run_id,
        type=event_type,
        payload=dict(row.payload),
    )


def _to_event(row: StoredEvent) -> Event | None:
    """Stream-side conversion: one unreadable row must not end every client.

    Rows outlive code (retention is T13.5), so a newer build can write a type this
    process has never heard of. Skipping the frame and *advancing the cursor* is the
    only non-crashing choice: the row stays in the log for the trace inspector to
    find, and the log line names the cursor, so the gap is attributable rather than
    mysterious.
    """
    try:
        return to_event(row)
    except ValueError as exc:
        _logger.warning(
            "event row skipped: %s",
            exc,
            extra={
                "cursor": row.cursor,
                "run_id": row.run_id,
                "event_type": row.event_type,
            },
        )
        return None


# ---------------------------------------------------------------------------
# SSE encoding
# ---------------------------------------------------------------------------


def encode_event(event: Event) -> str:
    """One ``id``/``event``/``data`` triple (§7), ready to write to a socket.

    The field order is §7's documented order, and ``data`` is the whole
    :class:`~app.agent.events.Event` — a client that ignores ``event:`` still finds
    ``type`` inside. ``data:`` is repeated per line as the spec requires: JSON
    escapes newlines, so the split is defensive rather than decorative, but a payload
    that ever carried a raw newline must not be able to forge a frame boundary.
    """
    data = event.model_dump_json()
    lines = "\n".join(f"data: {line}" for line in data.split("\n"))
    return f"id: {event.cursor}\nevent: {event.type.value}\n{lines}\n\n"


def encode_comment(text: str) -> str:
    """A ``:`` comment frame. Whitespace is flattened, because a newline inside a
    comment would end the frame and turn the remainder into an unparsable event."""
    flattened = " ".join(text.split())
    return f": {flattened}\n\n" if flattened else PING_FRAME


def encode_retry(delay_ms: int) -> str:
    """``retry:`` — how long a client should wait before reconnecting."""
    if delay_ms < 0:
        raise ValueError(f"retry delay must be >= 0 (got {delay_ms})")
    return f"retry: {int(delay_ms)}\n\n"


def _check_read_args(heartbeat_s: float, limit: int) -> None:
    """Stream guards, raised before the first frame: each of these turns a wiring
    mistake into a hang (a zero timeout never fires) or an unbounded read."""
    if heartbeat_s <= 0:
        raise ValueError(f"heartbeat_s must be > 0 (got {heartbeat_s})")
    if limit < 1:
        raise ValueError(f"limit must be >= 1 (got {limit})")


@dataclass(frozen=True)
class Heartbeat:
    """A tick that produced no event.

    :meth:`EventHub.events` skips it, :meth:`EventHub.stream` writes
    :data:`PING_FRAME`. Deliberately not an :class:`~app.agent.events.Event`: it has
    no cursor because it is not a fact and was never in ``event_log`` (§7's ``: ping``
    comment). §4's ``heartbeat`` event type stays reserved for a *durable* liveness
    fact, should one ever be worth a row.
    """


# ---------------------------------------------------------------------------
# The wakeup handle
# ---------------------------------------------------------------------------


class Subscription:
    """One reader's registration on a thread's stream. Carries no events.

    Trivial on purpose: a flag has no depth, so there is no queue-full path, no drop
    counter, and no way for a stalled reader to slow a writer — which is the property
    T5.1's "慢客户端丢弃策略（不阻塞 run）" was really asking for. :meth:`close` is
    idempotent, and every stream loop calls it in a ``finally``, so a client disconnect
    cannot leave a registration behind — with one timing nuance worth knowing before
    asserting on it: when the cancellation lands *inside* the generator the release runs
    inline, and when it lands in the consumer's own await the abandoned async generator
    is closed by asyncio's finaliser hook, i.e. scheduled rather than immediate.
    """

    __slots__ = ("_flag", "_hub", "_open", "thread_id")

    def __init__(self, hub: EventHub, thread_id: str) -> None:
        self.thread_id = thread_id
        self._hub = hub
        self._flag = asyncio.Event()
        self._open = True

    @property
    def open(self) -> bool:
        return self._open

    @property
    def signalled(self) -> bool:
        """True once a writer has spoken since the last :meth:`clear` or :meth:`wait`."""
        return self._flag.is_set()

    def signal(self) -> None:
        """Wake this reader. Never blocks, never fails under load."""
        if self._open:
            self._flag.set()

    def clear(self) -> None:
        """Arm the next round. Call it *before* the read it protects: a commit that
        lands during the read shows up in that read, and one that lands after it
        leaves the flag set for the following wait — which is the lost-wakeup bug this
        ordering exists to avoid.
        """
        self._flag.clear()

    async def wait(self, timeout: float) -> bool:
        """Wait for a signal; ``False`` means the timeout fired (a heartbeat)."""
        if self._flag.is_set():
            self._flag.clear()
            return True
        try:
            await asyncio.wait_for(self._flag.wait(), timeout=timeout)
        except TimeoutError:
            return False
        self._flag.clear()
        return True

    def expire(self) -> None:
        """Close without touching the hub's registry (a dead hub has none worth
        releasing): the flag is set so a concurrent :meth:`wait` returns and the
        reader then observes :attr:`open` and ends its stream."""
        self._open = False
        self._flag.set()

    def close(self) -> None:
        if not self._open:
            return
        self.expire()
        self._hub._release_subscription(self)


# ---------------------------------------------------------------------------
# Write side: one run's recorder
# ---------------------------------------------------------------------------


class RunRecorder:
    """:class:`app.agent.loop.EventSink` for exactly one run — invariant #1's
    write-side half: the run's task is the only thing appending to its run.

    Each emit is redacted, timestamped from the injected clock, and then either
    buffered (a delta) or made durable and signalled (a boundary). Awaiting
    :meth:`emit` is what makes ordering observable to the loop. A *write* failure
    propagates on purpose: if the truth stream cannot be written, the run's record is
    incomplete, and that is a failure rather than an answer nobody can replay. A
    *signal* cannot fail.

    ``ts`` is stamped here rather than left to the repository so that the frame a live
    client received and the row it replays after reconnecting are identical, and so a
    :class:`app.core.clock.FakeClock` orders events the way a test says.
    """

    __slots__ = (
        "_batcher",
        "_clock",
        "_hub",
        "_released",
        "_written",
        "principal",
        "run_id",
        "source_run_id",
        "thread_id",
    )

    def __init__(
        self,
        hub: EventHub,
        principal: Principal,
        *,
        thread_id: str,
        run_id: str,
        source_run_id: str | None = None,
        policy: BatchPolicy = DEFAULT_BATCH_POLICY,
        clock: clock_mod.Clock | None = None,
    ) -> None:
        if not run_id or not thread_id:
            raise ValueError("RunRecorder needs a run id and a thread id")
        self._hub = hub
        self._batcher = EventBatcher(hub.repo, principal, policy=policy)
        self.principal = principal
        self.thread_id = thread_id
        self.run_id = run_id
        #: Subagent forwarding (T10.3) sets this once, for every event a recorder
        #: writes: a child run's events汇入 the parent stream carrying the child id.
        self.source_run_id = source_run_id
        self._clock = clock
        self._released = False
        self._written = 0

    # —— bookkeeping ——

    @property
    def pending(self) -> int:
        """Buffered deltas not yet durable — what a reconnect would miss."""
        return self._batcher.pending

    @property
    def written(self) -> int:
        """Events this recorder made durable."""
        return self._written

    @property
    def released(self) -> bool:
        """True once the hub stopped routing this run's terminal event here."""
        return self._released

    def _time(self) -> clock_mod.Clock:
        return self._clock or clock_mod.get_clock()

    # —— the loop's seam ——

    async def emit(
        self,
        event_type: EventType,
        payload: Mapping[str, Any],
        *,
        visibility: str = UI_VISIBILITY,
    ) -> None:
        """:class:`app.agent.loop.EventSink`, satisfied. Returns nothing: the loop has
        no business knowing cursors (invariant #2)."""
        await self.append(event_type, payload, visibility=visibility)

    async def append(
        self,
        event_type: EventType | str,
        payload: Mapping[str, Any],
        *,
        visibility: str = UI_VISIBILITY,
        source_run_id: str | None = None,
    ) -> EventRef | None:
        """Order one event for this run, then wake the thread's readers.

        Returns the coordinates, or ``None`` when the event is buffered rather than
        written (a delta below both batch triggers): the cursor does not exist yet,
        and inventing one would be the exact thing invariant #2 forbids. A caller that
        needs the cursor — a test, T5.2's ``Location``-style response — flushes first.

        ``source_run_id=None`` means "the recorder's own" (see the constructor), which
        is enough for every producer in M5; T10.3's forwarding sets it per recorder
        rather than per event, because a forwarded subagent event keeps the child id
        for its whole run.
        """
        event = EventType(event_type)
        try:
            refs = await self._write(event, payload, visibility, source_run_id)
        finally:
            if event in TERMINAL_EVENTS:
                # Whether or not the write succeeded: past a terminal event the hub
                # owes this run no ordering service, and a registration that survives
                # a failed terminal write is a leak with a plausible-looking name.
                self._hub._release_recorder(self)
        return refs[-1] if refs else None

    async def _write(
        self,
        event: EventType,
        payload: Mapping[str, Any],
        visibility: str,
        source_run_id: str | None,
    ) -> tuple[EventRef, ...]:
        record = EventInput(
            run_id=self.run_id,
            thread_id=self.thread_id,
            event_type=str(event.value),
            payload=redact_payload(payload),
            source_run_id=source_run_id or self.source_run_id,
            visibility=visibility,
            ts=self._time().now().isoformat(),
        )
        if event in DELTA_EVENTS:
            refs = await self._batcher.append(record)
            if not refs:
                # The count trigger did not fire; the age trigger may have.
                refs = await self._batcher.flush_if_due()
        else:
            # `EventBatcher.append` may flush the whole buffer on its count trigger,
            # and then the explicit flush below comes back empty — those returned refs
            # are the rows we just made durable. Taking only the second return value
            # would write the batch and never wake a reader: exactly the stall (until a
            # heartbeat re-polls) that "boundaries flush" promises not to cause.
            refs = await self._batcher.append(record) + await self._batcher.flush()
        if refs:
            self._written += len(refs)
            self._hub.notify(self.thread_id, durable=len(refs))
        return refs

    async def flush(self) -> tuple[EventRef, ...]:
        """Force buffered deltas out. A no-op with an empty buffer."""
        refs = await self._batcher.flush()
        if refs:
            self._written += len(refs)
            self._hub.notify(self.thread_id, durable=len(refs))
        return refs

    async def aclose(self) -> None:
        """Flush, then release this run's registration.

        Buffered deltas are flushed first: a recorder that stops existing must not be
        the reason a client's answer has a hole in it. T5.2's error path — a run that
        is abandoned before the loop ever writes a terminal event — is who needs this,
        since the hub's own release only happens on a terminal event.
        """
        try:
            await self.flush()
        finally:
            self._hub._release_recorder(self)


# ---------------------------------------------------------------------------
# The hub
# ---------------------------------------------------------------------------


class EventHub:
    """Thread-level fan-out, one per process (ADR-014's single node; ADR-002's
    stream; §7's multi-subscriber hub).

    Built once in :func:`app.main.build_runtime` and wired into
    :class:`app.agent.runner.RunManager` as its :class:`~app.agent.runner.RunEventBus`
    — the seam T4.5 left for this milestone, so a supervisor-written terminal state
    now lands in ``event_log`` *and* reaches the client watching it, with no change to
    the runner. T5.2 hands each run a :class:`RunRecorder` (:meth:`recorder`) as
    ``LoopDeps.events``.

    Nothing here outlives a run except a dictionary entry that a terminal event,
    :meth:`RunRecorder.aclose` or :meth:`close` removes. The hub holds no payloads, no
    history, and no belief about what any client has seen — ``event_log`` holds all
    four, which is why a restart between a write and a read costs a reconnect rather
    than a gap.
    """

    def __init__(
        self,
        events: EventLogRepo,
        *,
        runs: RunRepo | None = None,
        policy: BatchPolicy = DEFAULT_BATCH_POLICY,
        clock: clock_mod.Clock | None = None,
    ) -> None:
        """``runs`` is optional but load-bearing when given: a stream bound to one run
        uses it to notice the run was already terminal before the connection, without
        which a page refreshed after the answer would hold a stream open that nothing
        will ever write to. ``None`` means "stream until the client leaves" — enough
        for tests, and honest about what it cannot answer.
        """
        self._events = events
        self._runs = runs
        self._policy = policy
        self._clock = clock
        self._subscriptions: dict[str, set[Subscription]] = {}
        self._recorders: dict[str, RunRecorder] = {}
        self._published = 0
        self._closed = False

    # —— what the rest of the codebase reaches for ——

    @property
    def repo(self) -> EventLogRepo:
        """Exposed for :class:`RunRecorder`'s batcher (and for a harness that wants the
        durable side of the same stream)."""
        return self._events

    @property
    def closed(self) -> bool:
        return self._closed

    def stats(self) -> dict[str, int]:
        """The counters T13.5's stability pass needs and an operator greps for: live
        registrations, subscribers, events made durable through this hub."""
        return {
            "threads": len(self._subscriptions),
            "subscribers": sum(len(subs) for subs in self._subscriptions.values()),
            "recorded_runs": len(self._recorders),
            "published_events": self._published,
        }

    def recorder(
        self,
        principal: Principal,
        *,
        thread_id: str,
        run_id: str,
        source_run_id: str | None = None,
    ) -> RunRecorder:
        """The recorder for one run — created once, reused after.

        Idempotent per run, because two recorders on one run would be two independent
        batch buffers writing one ``seq`` series, making the order inside a run depend
        on flush timing — the fact invariant #2 says the log owns. A second call naming
        a *different* owner or thread is a wiring bug and raises rather than quietly
        sharing state.
        """
        existing = self._recorders.get(run_id)
        if existing is not None:
            if (
                existing.principal.user_id != principal.user_id
                or existing.thread_id != thread_id
            ):
                raise ValueError(
                    f"run {run_id} already has a recorder for another owner"
                )
            return existing
        created = RunRecorder(
            self,
            principal,
            thread_id=thread_id,
            run_id=run_id,
            source_run_id=source_run_id,
            policy=self._policy,
            clock=self._clock,
        )
        self._recorders[run_id] = created
        return created

    def recorder_for(self, run_id: str) -> RunRecorder | None:
        """The live recorder for a run, if this process has one."""
        return self._recorders.get(run_id)

    # —— wake-ups ——

    def subscribe(self, thread_id: str) -> Subscription:
        """Register a reader. A closed hub hands out an already-expired subscription,
        so a late reader ends its own stream instead of hanging forever."""
        sub = Subscription(self, thread_id)
        if self._closed:
            sub.expire()
            return sub
        self._subscriptions.setdefault(thread_id, set()).add(sub)
        return sub

    def notify(self, thread_id: str, *, durable: int = 0) -> int:
        """Tell *thread_id*'s readers that new rows exist, and count them.

        Fire-and-forget by construction: no reader can hold this open, and none can
        make it wait. Returns how many were woken (a number that matters to
        :meth:`stats`, not to correctness).
        """
        self._published += durable
        if self._closed:
            return 0
        subs = self._subscriptions.get(thread_id)
        if not subs:
            return 0
        for sub in tuple(subs):
            sub.signal()
        return len(subs)

    def _release_subscription(self, sub: Subscription) -> None:
        subs = self._subscriptions.get(sub.thread_id)
        if subs is None:
            return
        subs.discard(sub)
        # An empty set is removed, or the hub keeps one entry per thread the process
        # ever served — a leak that looks like a cache.
        if not subs:
            self._subscriptions.pop(sub.thread_id, None)

    def _release_recorder(self, recorder: RunRecorder) -> None:
        recorder._released = True
        if self._recorders.get(recorder.run_id) is recorder:
            self._recorders.pop(recorder.run_id, None)

    # —— the supervisor's bus (``app.agent.runner.RunEventBus``) ——

    async def emit(
        self,
        *,
        principal: Principal,
        run_id: str,
        thread_id: str,
        event_type: EventType,
        payload: Mapping[str, Any],
        visibility: str = UI_VISIBILITY,
    ) -> None:
        """The protocol face :class:`app.agent.runner.RunManager` calls. Returns
        nothing because the supervisor orders nothing — it reports."""
        await self.append(
            principal,
            run_id=run_id,
            thread_id=thread_id,
            event_type=event_type,
            payload=payload,
            visibility=visibility,
        )

    async def append(
        self,
        principal: Principal,
        *,
        run_id: str,
        thread_id: str,
        event_type: EventType | str,
        payload: Mapping[str, Any],
        visibility: str = UI_VISIBILITY,
        source_run_id: str | None = None,
    ) -> EventRef | None:
        """Append an event addressed from outside the run.

        Routed through that run's :class:`RunRecorder` when one exists *and agrees on
        owner and thread*, so its buffered deltas are written ahead of this event (the
        ordering fact claimed in the module docstring); otherwise through a single-shot
        recorder — which is the boot-reclaim case (the recorder died with the previous
        process) and also a caller naming some other thread for a run this process is
        recording. The mismatch is not raised from here: §8.2 says a foreign principal
        must read as absent, and the repository's own run/thread ownership check is what
        stands between a wrong thread id and two thread ids on one run's rows.
        ``NotFoundError`` propagates, and the supervisor treats a failed publish as
        best-effort.
        """
        event = EventType(event_type)
        recorder = self._recorders.get(run_id)
        if (
            recorder is not None
            and recorder.principal.user_id == principal.user_id
            and recorder.thread_id == thread_id
        ):
            return await recorder.append(
                event, payload, visibility=visibility, source_run_id=source_run_id
            )
        # Same writer, addressed from outside: an unregistered one-event recorder, so an
        # externally published row cannot drift from the loop's own record assembly (one
        # redaction point, one clock, one batching policy, one release rule). The trailing
        # flush is not belt-and-braces — a recorder about to stop existing must never be
        # the reason a row went unwritten, and a non-terminal event published this way
        # would otherwise be buffered and dropped with the object.
        transient = RunRecorder(
            self,
            principal,
            thread_id=thread_id,
            run_id=run_id,
            source_run_id=source_run_id,
            policy=self._policy,
            clock=self._clock,
        )
        ref = await transient.append(event, payload, visibility=visibility)
        refs = await transient.flush()
        return refs[-1] if refs else ref

    # —— read side ——

    async def events(
        self,
        principal: Principal,
        thread_id: str,
        *,
        after_cursor: int = 0,
        run_id: str | None = None,
        visibility: str | None = UI_VISIBILITY,
        heartbeat_s: float = DEFAULT_HEARTBEAT_S,
        end_at_terminal: bool = True,
        limit: int = DEFAULT_READ_LIMIT,
    ) -> AsyncIterator[Event]:
        """Envelopes for one thread (or one run): gapless, duplicate-free, in cursor
        order, heartbeats skipped.

        A **run-bound** stream is that run's own frames plus the frames of any run it
        delegated to (T10.3, :func:`app.agent.forward.joins_stream`): a child's rows are
        durable under the child's own ``run_id`` and carry ``source_run_id`` = the parent, so
        joining them here is a predicate, not a copy. Its lifecycle, though, is decided only by
        its own frames — a child finishing inside a still-running ``task`` call must not close
        the parent's stream.

        §7's connection semantics, in one loop: start at ``Last-Event-ID`` (or
        ``?after=``), close the gap from the log, then follow live. Because both halves
        are the same loop, a reconnect cannot miss a row that was already delivered
        live, and a live client cannot receive a row that is not in the log.

        ``end_at_terminal`` closes a **run-bound** stream (``run_id`` given) once that
        run's last frame has been delivered — ``run.finished``, or the ``error`` that
        follows a failure/cancellation (:data:`STREAM_END_EVENTS`). A thread-wide stream
        (``run_id=None``) has no last frame of its own and stays open until the reader
        goes away; ``False`` keeps a run-bound stream open past its final frame, which is
        what a client that wants to follow the *thread*'s next run needs.
        """
        async for item in self._items(
            principal,
            thread_id,
            after_cursor=after_cursor,
            run_id=run_id,
            visibility=visibility,
            heartbeat_s=heartbeat_s,
            end_at_terminal=end_at_terminal,
            limit=limit,
        ):
            if isinstance(item, Event):
                yield item

    async def stream(
        self,
        principal: Principal,
        thread_id: str,
        *,
        after_cursor: int = 0,
        run_id: str | None = None,
        visibility: str | None = UI_VISIBILITY,
        heartbeat_s: float = DEFAULT_HEARTBEAT_S,
        end_at_terminal: bool = True,
        limit: int = DEFAULT_READ_LIMIT,
        retry_ms: int | None = DEFAULT_RETRY_MS,
    ) -> AsyncIterator[str]:
        """SSE frames for one thread or run: ``retry:``, then event frames, then
        :data:`PING_FRAME` whenever a wait expired.

        This is what T5.2's route hands to ``StreamingResponse(media_type=
        SSE_MEDIA_TYPE, headers=dict(SSE_HEADERS))``. Every yielded string is a
        complete frame including its blank-line terminator, so nothing upstream has to
        know the format.
        """
        # Validated before anything is put on the wire: a bad heartbeat or limit is a
        # programming error, and a 200 response carrying one ``retry:`` frame and then
        # dying is how that error would reach a client — which would read it as a
        # disconnect, reconnect, and repeat forever.
        _check_read_args(heartbeat_s, limit)
        if retry_ms is not None:
            yield encode_retry(retry_ms)
        async for item in self._items(
            principal,
            thread_id,
            after_cursor=after_cursor,
            run_id=run_id,
            visibility=visibility,
            heartbeat_s=heartbeat_s,
            end_at_terminal=end_at_terminal,
            limit=limit,
        ):
            yield PING_FRAME if isinstance(item, Heartbeat) else encode_event(item)

    async def close(self) -> None:
        """Flush what the live recorders still hold, then end every stream.

        The flush is the point, not the bookkeeping: this is the last moment the database
        is guaranteed reachable, and a buffered paragraph of the answer left in memory is
        precisely the stranding this module exists to prevent. It is best-effort — a write
        that fails during teardown is a reporting gap in a log line, not a reason to hang
        the process that is trying to exit.

        Readers then see their stream *end* rather than hang past teardown, which a
        browser treats as a reconnect — after a restart the correct outcome, with the rows
        now in the log to replay. Callers: :func:`app.main` closes the hub before the DB;
        T13.5's shutdown policy puts :meth:`app.agent.runner.RunManager.drain` ahead of
        this, and until it does a run interrupted by shutdown is still the next boot's
        reclaim case — only now its partial record has a tail.
        """
        self._closed = True
        for recorder in list(self._recorders.values()):
            try:
                await recorder.flush()
            except Exception as exc:  # deliberately blind: teardown must not be blocked
                _logger.warning(
                    "buffered events could not be flushed at shutdown",
                    exc_info=exc,
                    extra={
                        "run_id": recorder.run_id,
                        "error_type": type(exc).__name__,
                    },
                )
        self._recorders.clear()
        for subs in list(self._subscriptions.values()):
            for sub in tuple(subs):
                sub.expire()
        self._subscriptions.clear()

    # —— internals ——

    async def _items(
        self,
        principal: Principal,
        thread_id: str,
        *,
        after_cursor: int,
        run_id: str | None,
        visibility: str | None,
        heartbeat_s: float,
        end_at_terminal: bool,
        limit: int,
    ) -> AsyncIterator[Event | Heartbeat]:
        _check_read_args(heartbeat_s, limit)
        sub = self.subscribe(thread_id)
        cursor = max(0, int(after_cursor))
        # A failed/cancelled run's terminal event is not its last frame (§7's
        # `error` follows), so closing on the terminal event would cut the reason
        # off the wire. Tracked here rather than guessed from a timer.
        seen_terminal = False
        bound = run_id is not None
        try:
            while sub.open:
                sub.clear()
                rows = await self._events.replay(
                    principal,
                    thread_id,
                    after_cursor=cursor,
                    limit=limit,
                    visibility=visibility,
                )
                for row in rows:
                    cursor = row.cursor
                    event = _to_event(row)
                    if event is None:
                        continue  # unreadable row: logged, cursor already advanced
                    if bound and not joins_stream(event, run_id):
                        continue
                    yield event
                    if not end_at_terminal or not bound:
                        continue
                    # Only the bound run's *own* frames decide its lifecycle (T10.3): a
                    # delegated run reaches its own terminal state inside a tool call that is
                    # still running, and treating that as the parent's last frame would close
                    # a stream whose answer is one sentence long and still being written.
                    if not owns_stream(event, run_id):
                        continue
                    if event.type in STREAM_END_EVENTS:
                        return  # `run.finished`: nothing follows it (§4's order)
                    if event.type is EventType.ERROR and seen_terminal:
                        return  # the last frame of a failed/cancelled run
                    if event.type in TERMINAL_EVENTS:
                        seen_terminal = True
                if len(rows) >= limit:
                    continue  # a full page means more rows are already waiting
                # A wakeup that arrived during this round means there are durable rows
                # this replay did not see, so the next round must read them — checking
                # this *before* the "is anyone still writing?" question below is the fix
                # for Q11's third face: a terminal event can commit, signal this
                # subscription and release its recorder in the window between the replay
                # snapshot and that check, and ending there would drop frames that were
                # already durable. Their flag being set is the proof; the row is not.
                if sub.signalled:
                    continue
                # Only while no terminal frame has been seen: afterwards the row reads
                # terminal precisely because frames may still be following it.
                if not seen_terminal and await self._finished_quietly(
                    principal, run_id
                ):
                    return
                if not await sub.wait(heartbeat_s):
                    yield Heartbeat()
        finally:
            sub.close()

    async def _finished_quietly(self, principal: Principal, run_id: str | None) -> bool:
        """Caught up, with no writer that could still be in flight for that run?

        The run row alone is *too early* evidence. Both terminal writers stamp the row
        before appending their frames — :func:`app.agent.loop.run_turns` does it on
        purpose, so a client that re-reads ``GET /runs/{id}`` after seeing the frame finds
        a consistent row instead of a stream that says one thing and an API another — so a
        connection opened inside that window sees a terminal row and no terminal frames.
        Ending there would cut that client off one frame short of the reason. The recorder
        registry is the other half of the answer, and it is a fact this layer owns: a run
        still has a recorder exactly while its own writer is alive, and a writer that
        stamps a terminal state releases it (see :meth:`RunRecorder.append`).

        Called on every caught-up round, so at most one extra read per heartbeat, and only
        for a run-bound stream: a thread-wide one has no terminal state to wait for. An
        unreadable row (foreign or deleted) is the same answer as an empty replay — end, do
        not inquire (§8.2, missing and foreign must not be distinguishable).
        """
        if self._runs is None or run_id is None:
            return False
        if self._recorders.get(run_id) is not None:
            return False  # a writer here may still be between the row and its frames
        run = await self._runs.get(principal, run_id)
        return run is None or run.status in RUN_TERMINAL


__all__ = [
    "ALL_VISIBILITY",
    "DEFAULT_BATCH_POLICY",
    "DEFAULT_HEARTBEAT_S",
    "DEFAULT_READ_LIMIT",
    "DEFAULT_RETRY_MS",
    "DELTA_EVENTS",
    "INTERNAL_VISIBILITY",
    "PING_FRAME",
    "SSE_HEADERS",
    "SSE_MEDIA_TYPE",
    "STREAM_END_EVENTS",
    "TERMINAL_EVENTS",
    "UI_VISIBILITY",
    "EventHub",
    "Heartbeat",
    "RunRecorder",
    "Subscription",
    "encode_comment",
    "encode_event",
    "encode_retry",
    "redact_payload",
    "to_event",
]
