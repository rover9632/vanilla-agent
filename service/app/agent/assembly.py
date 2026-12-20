"""Run assembly (docs/plan.md T5.2a) — the one place a run comes into being.

**Since T10.2 there are two entry points and one recipe.** :meth:`RunAssembler.submit`
supervises a run the *user* started; :mod:`app.agent.spawn` supervises a run a *model* started
by calling ``task``. The second does not duplicate the order below — it calls back into these
helpers (`run_tools`, `child_context`, `retire_run`, `close_out`, `release_with_run`), which is
why they are public: two copies of "create the row, then the spec, then start it, then release
what was borrowed on refusal" is how a field that decides whether a call is audited drifts. What
*majority* of this module's ordering rules apply to is still the user's entry point, and the
differences a child introduces (no user row, no HITL channel, no steering queue, a narrowed
catalog, a persona from a definition file) live in ``spawn.py`` and are stated there.

T4.4's :func:`app.agent.loop.run_turns` is a procedure, T4.5's
:class:`app.agent.runner.RunManager` owns its task, T5.1's
:class:`app.agent.sse.EventHub` owns its events and T4.3's
:class:`app.agent.context.ContextBuilder` owns its request. None of them can
start: somebody has to decide the *order* in which rows are written, read the
config generation the run will keep for its whole life, hand out a model client,
and answer the two questions §7 asks of ``POST /threads/{id}/messages`` — "is this
a duplicate?" and "may this thread take another run?". That is this module, and it
is the only caller of :meth:`RunManager.start`.

**Provider clients are held per config generation, by reference count**
(:class:`ProviderClients`). The alternative — one client for the process, as T4.2's
handoff note first wrote — makes a rotated ``api_key`` or a changed ``base_url``
ineffective until a restart, which contradicts §5's whole selling point (edit the
file, ``kill -HUP``, the change applies) and invariant #6's other half (a run holds
the snapshot it was born with *and the credentials in it*). Building one client per
run instead would pay a connection pool and a TLS handshake per message. Reference
counting is the exact answer with no policy to guess: a generation's client is built
on first use, shared by every run born on that generation, and closed the moment its
last run ends — so a reload affects new runs and cannot touch an in-flight one,
which is ADR-011's "不中断在跑的 run" as a structural property rather than a
heuristic about how many generations to keep around.

**Order of writes is the contract** (:meth:`RunAssembler.submit`), and each step
exists because a specific failure is otherwise possible:

1. *thread* — read it before anything else, so a foreign id costs no write and a
   closed thread is refused before a row exists.
2. *idempotent replay* — a message with this ``client_msg_id`` already carrying a
   run is answered with that run and **no writes at all**. This runs before the
   concurrency guard, or a legitimate retry arriving while its own run is still
   going would get a 409 instead of its answer.
3. *value policy* — content must be non-blank and within a bound, and a
   ``client_msg_id`` is trimmed and bounded too. Enforced here rather than in the
   request schema because this is the seam every caller shares (a T8 resume, an ops
   CLI, a future ``/steer``), and because the shape/value split has to hold in one
   place: a malformed *shape* is the framework's 422, a shape that is fine but this
   build refuses is a 400 from here.
4. *one conversation at a time* — a thread with an active run is refused (409). Two
   runs writing one thread's history would interleave two conversations into one
   transcript: invariant #1 is per-*run*, and §7's sanctioned way to add input to a
   live run is ``/steer`` (M8). T13.4's ``max_concurrent_runs`` is a different gate
   (per-user budget, not per-thread semantics) and does not replace this one.

   The guard is check-then-act, so it needs an arbiter: :class:`_ThreadGate` holds a
   per-thread lock across steps 4–9, which is complete on a single node (ADR-014)
   and costs nothing when submits do not overlap. The DB-level alternative — a
   partial unique index on active runs per thread — was rejected because T10.2 runs
   a *child* run alongside its parent on the same thread: "one user-submitted run at
   a time" is a rule about this entry point, not a schema truth.
5. *context* — resolve the snapshot's model/mode/scalars before writing anything, so
   a refusal here (model not allowed, mode not allowed) costs no rows.
6. *history* — every message row of the thread, paged, rendered through
   :func:`app.agent.context.render_history`, then the new user message appended. It is
   read *before* any write so a thread this build cannot render is refused without
   leaving a run row behind, and it is appended rather than re-read because the loop
   never re-reads history mid-run (invariant #1): what is handed over is exactly what
   the model will see, including the message step 8 stores.
7. *run row* — created with exactly the ``model``/``config_version`` step 5 resolved,
   because :func:`app.agent.loop.run_turns` refuses a row that disagrees with its
   builder's snapshot (``_require_consistent``). Writing them from two sources is how
   that check gets triggered by ordinary traffic.
8. *user message* — appended with ``run_id`` and ``client_msg_id``.
   :class:`app.db.messages.MessageRepo` resolves a collision inside its own write
   transaction (one writer, T2.1), so the read in step 2 is a fast path and the
   unique index is the arbiter: if ``created`` comes back ``False`` here, two identical
   submits raced, the other one won, and *this* run row is retired rather than left
   pending with no message — including putting ``thread.last_run_id`` back on the
   winner, since step 7 had already pointed it here.
9. *start* — then supervision owns the run. Steps 7–9 are this method's only writes,
   and every refusal path before them leaves the thread exactly as it was. A refusal
   here is **not** raised to the caller: the row is retired to a recorded failure with
   an ``error`` event and the response still carries a ``run_id``, so a client that
   opens the stream sees the reason instead of a 500 with no handle to anything. The
   exception itself is logged — T4.5's rule, restated: the row is the record, the
   exception is the evidence.

What is deliberately not here: no budget or quota gating (T13.4 decides before a
run row exists), no skill injection (T9.2's ``SkillIndex`` fills that seam, and
until then a run's skill section is empty), no ``/steer`` and no ``/compact``
(M8 and M13), and no HTTP — the routes that call this live in :mod:`app.api`
and translate its errors into envelopes.

Since T7.3 the permission gate IS here: every run's dispatcher is handed a
:class:`app.permissions.engine.PermissionEngine` built from the run's snapshot
and the thread's resolved mode, so the shipped rules are actually enforced —
an ``ask`` decision is terminally refused (row ``denied``,
``permission_effect='ask'``) until T8.2's interrupt channel can park it, and
``permission_effect IS NULL`` means exactly what it always did: no engine
looked at this call.

Since T7.4 that engine also carries the process's
:class:`~app.permissions.grants.SessionGrantStore`, so a remembered approval
downgrades a later ask of the same thread — but nothing in this process can
*make* one yet: the write path is T8.2's ``/interrupts/{iid}/resolve``, and T7.4
deliberately ships no rule-writing endpoint (§7's endpoint list stays closed).

Tools, since T6.8
-----------------
Two objects, one per lifetime:

* :class:`ToolRegistries` — **per config generation**. :meth:`ToolRegistry.build`
  reads the ``tools.yaml`` bits and derives each ``args_model`` into a JSON schema,
  so building it per run would (a) log the same findings once per message and (b)
  let two runs of one generation disagree if the derivation ever became
  order-sensitive. The catalog it produces is what :class:`ContextBuilder` projects
  into the prompt, so this cache is also what makes those prompt bytes a property of
  the generation rather than of the run.
* :class:`app.tools.dispatcher.ToolDispatcher` — **per run**, because it carries the
  run's identity, its snapshot and its ``tool_call`` rows. It arrives as
  ``LoopDeps.tools``, which is the seam T4.4 left open and :mod:`app.agent.loop`
  still refuses honestly when unwired.

Neither is reachable without ``app/main.py`` passing them (a caller that omits the
wiring gets a tool-less run plus one INFO line), so the degraded case is loud at boot
instead of surprising at the first ``read_file``.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Mapping,
    Sequence,
)
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Protocol

from app.agent.context import (
    IMAGE_SKIP_NOT_VISION,
    IMAGE_SKIP_OVER_CAP,
    IMAGE_SKIP_READ_FAILED,
    AgentBrief,
    ContextBuilder,
    ContextError,
    ImageDecision,
    SkillBrief,
    ThreadParams,
    format_time_suffix,
    render_history,
)
from app.agent.loop import (
    INTERNAL_ERROR,
    LoopDeps,
    ResumePoint,
    RunOutcome,
    RunTarget,
    SteeredAdoption,
)
from app.agent.model import ModelClient, ModelImagePart, ModelMessage, ModelToolCall
from app.agent.openai_client import OpenAIModelClient
from app.agent.runner import RunHandle, RunManager, RunSpec
from app.agent.spawn import SubagentSpawner
from app.agent.sse import EventHub
from app.agent.steering import (
    MAX_QUEUED_STEERS,
    MAX_STEER_CHARS,
    SteerQueue,
    steer_content,
)
from app.config.issue import ConfigIssue
from app.config.schema import PermissionMode, ProviderConfig
from app.config.snapshot import ConfigSnapshot, ConfigStore
from app.core import clock as clock_mod
from app.core.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
)
from app.core.logging import get_logger
from app.core.principal import Principal
from app.db.attachments import ATTACHMENT_STAGED, AttachmentRecord, AttachmentRepo
from app.db.interrupts import InterruptRepo
from app.db.messages import (
    Message,
    MessageRepo,
    PartInput,
    is_steer,
    steer_text_part_payload,
)
from app.db.runs import Run, RunRepo
from app.db.threads import Thread, ThreadRepo
from app.db.tool_calls import ToolCallRecord, ToolCallRepo
from app.db.usage import UsageRepo
from app.permissions.engine import PermissionEngine
from app.permissions.grants import SessionGrantStore
from app.permissions.thread_modes import (
    ThreadModeStore,
    enforceable_mode,
    resolve_thread_mode,
)
from app.tools.base import ToolSpec
from app.tools.builtin import BUILTIN_TOOL_SPECS
from app.tools.builtin.ask import QuestionChannel
from app.tools.builtin.plan import PlanChannel
from app.tools.dispatcher import (
    ApprovalChannel,
    ArtifactWriter,
    ToolDispatcher,
    ToolGate,
)
from app.tools.registry import ToolRegistry, ToolRegistryError
from app.workspace.paths import WorkspacePaths

_logger = get_logger("vanilla.agent.assembly")

#: The error code a run row gets when a duplicate ``client_msg_id`` beat it to the
#: message. Recorded (never left ``pending``) because a row nobody will ever start
#: is exactly what T4.5's boot sweep exists to clean up — and it is not an
#: ``internal_error``, which would say "our bug" about a client's double-click.
DUPLICATE_CLIENT_MSG: Final = "duplicate_client_msg_id"

#: A parked run this process cannot continue, recorded instead of re-driven
#: (:meth:`RunAssembler.resume`'s fourth check): the current generation resolves a
#: different model than the row claims, so the transcript and the capabilities would
#: disagree from the first token. ``run.error_code`` is free-form text (§6), and this is
#: the one code that means "the answer landed, the run could not" — distinct from
#: ``process_restarted``, which the boot sweep writes for a run nobody answered.
NOT_RESUMABLE: Final = "not_resumable"

#: A message is a prompt, not a document. Stored verbatim and replayed into every
#: later request of this thread, so one oversized turn would degrade the thread for its
#: whole life (until T13.x compaction, which answers "long conversation", not "one
#: enormous turn"). Sized generously: ~100k characters is already several times a
#: typical context window's worth of a single user turn.
MAX_CONTENT_CHARS: Final = 100_000

#: An idempotency key is a client-generated label, not content: bounded so a runaway
#: caller cannot grow a unique index without limit.
MAX_CLIENT_MSG_ID_CHARS: Final = 128

#: Rows per history page. :meth:`MessageRepo.list`'s default; paging rather than one
#: unbounded read, because a thread's row count is unbounded by design.
HISTORY_PAGE: Final = 200

#: Safety bound on history paging. Nothing compacts yet (T13.x), so a thread with
#: more messages than this is a request this milestone should refuse rather than a
#: context it should silently truncate.
MAX_HISTORY_PAGES: Final = 50

#: What the model client factory takes: the snapshot's provider block.
ClientFactory = Callable[[ProviderConfig], ModelClient]


# ---------------------------------------------------------------------------
# Provider clients, one per config generation
# ---------------------------------------------------------------------------


class ClientLease:
    """One run's claim on its generation's :class:`ModelClient`.

    Held by the assembler for the run's lifetime and released from the task's
    done-callback, so the client outlives the run by exactly nothing.
    :meth:`release` is idempotent on purpose: a run that ends while the process is
    shutting down can be released twice (once by the callback, once by
    :meth:`ProviderClients.aclose`) and must not decrement a second generation's
    count for it.
    """

    __slots__ = ("_clients", "_released", "_version", "client")

    def __init__(self, clients: ProviderClients, version: int, client: ModelClient):
        self._clients = clients
        self._version = version
        self.client = client
        self._released = False

    @property
    def version(self) -> int:
        """The config generation this client was built from."""
        return self._version

    @property
    def released(self) -> bool:
        return self._released

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        self._clients._release(self._version, self.client)


class ProviderClients:
    """Reference-counted :class:`ModelClient` instances, one per config generation.

    ``factory`` is injectable so tests (and any future provider) hand it something
    other than :class:`app.agent.openai_client.OpenAIModelClient` — the default, and
    the only implementation today. A client without an ``aclose`` coroutine owns
    nothing to release and is simply dropped; the protocol does not require one, and
    :class:`app.agent.model.ScriptedModelClient` deliberately has none.
    """

    def __init__(self, factory: ClientFactory = OpenAIModelClient) -> None:
        self._factory = factory
        self._generations: dict[int, _Generation] = {}
        self._retired: list[ModelClient] = []
        self._closers: set[asyncio.Task[None]] = set()
        self._closed = False
        self._built = 0
        self._closed_count = 0

    @property
    def closed(self) -> bool:
        return self._closed

    def stats(self) -> dict[str, int]:
        """Generations alive, clients built, clients closed — the numbers that make
        "a reload did not strand a client" observable instead of assumed."""
        return {
            "generations": len(self._generations),
            "references": sum(gen.refs for gen in self._generations.values()),
            "built": self._built,
            "closed": self._closed_count,
        }

    def acquire(self, snapshot: ConfigSnapshot) -> ClientLease:
        """Hand out the client for *snapshot*'s generation, building it if new."""
        if self._closed:
            raise RuntimeError(
                "provider clients are closed; the process is shutting down"
            )
        version = snapshot.version
        gen = self._generations.get(version)
        if gen is None:
            gen = _Generation(self._factory(snapshot.settings.provider))
            self._generations[version] = gen
            self._built += 1
        gen.refs += 1
        return ClientLease(self, version, gen.client)

    def _release(self, version: int, client: ModelClient) -> None:
        gen = self._generations.get(version)
        if gen is None or gen.client is not client:
            return  # already retired; nothing this lease owns
        gen.refs -= 1
        if gen.refs > 0:
            return
        self._generations.pop(version, None)
        self._retire(client)

    def _retire(self, client: ModelClient) -> None:
        """Close a client nobody refers to any more.

        Called from a task's done-callback, where awaiting is not an option, so the
        close is scheduled as a tracked task (:meth:`aclose` waits for the
        stragglers) — the same shape :mod:`app.agent.runner` uses for its orphan
        sweeps, and for the same reason: a shutdown must not race an in-flight
        release of a connection pool.
        """
        self._retired.append(client)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # pragma: no cover - releases happen on a live loop
            return
        task = loop.create_task(self._drain_retired(), name="provider-clients:close")
        self._closers.add(task)
        task.add_done_callback(self._closers.discard)

    async def _drain_retired(self) -> None:
        while self._retired:
            client = self._retired.pop(0)
            closer = getattr(client, "aclose", None)
            if closer is None:
                self._closed_count += 1
                continue
            try:
                await closer()
                self._closed_count += 1
            except Exception as exc:  # deliberately blind: teardown, see the module
                _logger.warning(
                    "a model client could not be released",
                    exc_info=exc,
                    extra={"error_type": type(exc).__name__},
                )

    async def settle(self) -> None:
        """Await the closes that a released lease scheduled.

        Shutdown uses :meth:`aclose`; this is the narrower question a test (or a
        future health surface) asks: "is everything that should be closed actually
        closed, right now, with the process still running?" Without it the only way
        to observe a per-generation close is to tear the whole thing down, which is
        a different fact.
        """
        # A finished task's done-callbacks are scheduled, not run: yield once before
        # deciding there is nothing to wait for, or a caller can "settle" a closer that
        # does not exist yet and then write to a database that has since closed.
        await asyncio.sleep(0)
        while self._closers:
            batch = list(self._closers)
            await asyncio.gather(*batch, return_exceptions=True)
            self._closers.difference_update(batch)
        await self._drain_retired()

    async def aclose(self) -> None:
        """Shutdown: close every generation (including referenced ones — the process
        is going away, and leaving a connection pool open is how a clean stop turns
        into a warning from httpx), then await the scheduled closers."""
        self._closed = True
        for gen in list(self._generations.values()):
            self._retired.append(gen.client)
        self._generations.clear()
        await self._drain_retired()
        # The same batch-then-remove shape :meth:`settle` uses, and the reason it is not
        # interchangeable with ``while self._closers: await gather(self._closers)``:
        # membership is dropped by a *done-callback*, and a callback cannot run while this
        # coroutine keeps the loop inside one ready-callback. When a closer had already
        # finished — which is the normal case at shutdown, since :meth:`_drain_retired`
        # just awaited the clients themselves — ``gather`` over all-done tasks returns
        # without suspending, so the loop re-tests a set that nothing on this turn of the
        # event loop can empty. The result is a livelock at 100% CPU that no signal
        # interrupts, because the very callbacks that would end it are the ones being
        # starved (docs/plan.md §13.2-Q11, face 1).
        while self._closers:
            batch = list(self._closers)
            await asyncio.gather(*batch, return_exceptions=True)
            self._closers.difference_update(batch)


@dataclass
class _Generation:
    """One config generation's client and how many runs hold it."""

    client: ModelClient
    refs: int = 0


# ---------------------------------------------------------------------------
# Tool registry per config generation (T6.8)
# ---------------------------------------------------------------------------

#: Generations kept. A reload makes the previous one unreachable for *new* runs, so
#: two would be enough; four leaves room for a submit that read ``store.current``
#: just before the swap and builds its dispatcher just after, and costs nothing
#: (a registry is a dict of specs, not a connection).
REGISTRY_CACHE_GENERATIONS: Final = 4


class McpSpecSource(Protocol):
    """The seam :mod:`app.mcp.bridge` fulfils for the registry build.

    A structural protocol (like ``ApprovalChannel`` et al.): ``app.agent``
    must not import ``app.mcp`` — the runtime layers meet the tool pipeline
    through assembly, not through each other. ``epoch`` moves whenever the
    set of connected servers/tools moved; ``specs`` is read at (version,
    epoch) and the pair must come from one object or the cache key can name
    a catalog the built registry does not contain.
    """

    @property
    def epoch(self) -> int: ...
    def specs(
        self, snapshot: ConfigSnapshot
    ) -> tuple[Sequence[ToolSpec], Sequence[ConfigIssue]]: ...


class ToolRegistries:
    """:class:`ToolRegistry` builds, cached per (config generation, MCP epoch).

    Not a ref count like :class:`ProviderClients`, because there is nothing to
    close: a registry is a frozen value derived from a snapshot, and a run that keeps
    one after a reload simply keeps using it (invariant #6). What the cache buys is
    two properties the per-run alternative would lose:

    * **One log per generation.** ``build`` collects findings — an enabled tool this
      build does not implement, a ``tools.yaml`` timeout clamped to a hard cap. Once
      per config change is an operator-visible fact; once per message is noise that
      teaches people to ignore it, and the finding is then invisible anyway.
    * **One catalog per generation.** The registry's ``catalog()`` is what
      :class:`ContextBuilder` projects into the system prompt, and the builder sorts
      by name for exactly this reason. Deriving it twice for the same generation would
      put two prompts' correctness on the derivation being deterministic forever.
    """

    def __init__(
        self,
        specs: Sequence[ToolSpec] = BUILTIN_TOOL_SPECS,
        mcp: McpSpecSource | None = None,
    ) -> None:
        self._specs = tuple(specs)
        self._mcp = mcp
        #: Cache key is ``(snapshot.version, mcp.epoch)``: a config generation
        #: that never saw an MCP connect/disconnect keeps exactly the
        #: once-per-generation build it always had; one that does, rebuilds for
        #: FUTURE runs while running runs keep the registry they were born
        #: with (invariant #6 — the object, not the key, is the guarantee).
        self._cache: dict[tuple[int, int], ToolRegistry] = {}
        #: Keys whose buildability/findings have already been reported, so a
        #: long-lived process logs one refusal per catalog rather than one per
        #: run.
        self._reported: set[tuple[int, int]] = set()

    def get(self, snapshot: ConfigSnapshot) -> ToolRegistry:
        """This snapshot's registry, or an empty one it can be degraded to.

        Returning no tools rather than raising is a deliberate asymmetry: a registry
        that cannot be built means our invariants and the operator's file disagree
        (names colliding, a budget the hard cap forbids) — which ``config-check``
        reports as an error at boot and on reload, so by the time a run reaches here
        the configuration was accepted. Reaching this branch anyway is a bug, and the
        choice in front of it is a 500 on every message versus a run that can still
        talk. The log line is ERROR with the version and the first finding, so the
        degraded state is not the quiet kind.
        """
        version = snapshot.version
        key = (version, self._mcp.epoch if self._mcp is not None else 0)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        mcp_issues: Sequence[ConfigIssue] = ()
        try:
            specs: list[ToolSpec] = list(self._specs)
            if self._mcp is not None:
                extra_specs, mcp_issues = self._mcp.specs(snapshot)
                specs.extend(extra_specs)
            registry = ToolRegistry.build(snapshot, specs)
        except ToolRegistryError as exc:
            if key not in self._reported:
                self._reported.add(key)
                _logger.error(
                    "the tool catalog could not be built; runs on this config "
                    "generation get no tools",
                    exc_info=exc,
                    extra={"config_version": version, "issues": len(exc.issues)},
                )
            registry = ToolRegistry(config_version=version)
        for stale in list(self._cache)[: -REGISTRY_CACHE_GENERATIONS + 1]:
            del self._cache[stale]
        self._cache[key] = registry
        if key not in self._reported:
            # Marked once per catalog whether or not it had findings, so a clean
            # build is not re-examined on every run; the findings themselves go one
            # line each because a merged line is a list nobody reads. Bridge
            # findings (a tool dropped for an unsalvageable name/schema) lead:
            # they explain WHY the registry-side view is what it is.
            self._reported.add(key)
            for issue in (*mcp_issues, *registry.issues):
                _logger.warning(
                    f"tool registry finding: {issue.message}",
                    extra={
                        "config_version": version,
                        "level": issue.level,
                        "source": issue.source,
                        "path": issue.path,
                    },
                )
        return registry


@dataclass(frozen=True)
class SubmittedRun:
    """The answer to one ``POST /threads/{id}/messages``.

    ``replayed`` means nothing was started here: either an earlier submit's run was
    found (the idempotent answer §7 promises) or a concurrent identical submit won
    the race for this ``client_msg_id`` and this run row was retired. In both cases
    ``run_id`` is the run the client should stream — the caller cannot tell a retry
    from a race by the response, which is the point of an idempotency key.

    ``started=False`` with a non-``None`` ``error_code`` means the row exists and is
    a recorded failure: :meth:`RunManager.start` refused, and the assembler retired
    the row and published an ``error`` event rather than leaving the client with a
    ``pending`` run that will never move.
    """

    run_id: str
    thread_id: str
    message_id: str
    replayed: bool = False
    started: bool = False
    error_code: str | None = None
    #: Present when this process supervises the run. A replay has none, and a route
    #: must not await it either (§7: the endpoint answers 202 and does not wait, so
    #: a client disconnect cannot abort the run).
    handle: RunHandle | None = None

    @property
    def ok(self) -> bool:
        return self.started


@dataclass(frozen=True)
class SteeredRun:
    """The answer to one :meth:`RunAssembler.steer` (T8.6).

    Three facts, and none of them is "the model read it":

    * the **row** — ``message_id``/``seq``. The note exists in the thread's history now,
      which is the only promise this endpoint can keep from outside the run's task;
    * **which run** it was aimed at, ``run_id``. The client named a thread; this is the run
      that was live when the row was written, and it is what a UI attaches the note to when
      the transcript groups by run;
    * ``run_status``, which is the part a client cannot infer usefully. A note queued while
      the run is ``awaiting_input`` will not be read until that wait ends — that is the
      documented order (§7), and saying it here is what lets the panel tell the user *when*
      their note takes effect instead of implying "now".

    ``replayed`` follows §7's meaning everywhere else: this call matched an earlier row and
    wrote nothing.
    """

    run_id: str
    thread_id: str
    message_id: str
    seq: int
    run_status: str
    replayed: bool = False


@dataclass(frozen=True)
class ResumedRun:
    """The answer to one :meth:`RunAssembler.resume`.

    ``started=False`` is never an exception: a run that cannot be continued is a fact
    about a row, and the caller (T8.2's resolve route) reports it beside an answer that
    definitely landed. ``reason`` is the machine-readable why — a run status, ``live``,
    ``subagent`` (T10.3: only a root run is rebuilt here — see :meth:`resume`),
    ``model_changed``, ``tools_unwired``, ``thread_archived``, ``start_refused``.

    ``unattributed`` counts pending ``tool_call`` rows this resume could **not** place
    back into the conversation (their assistant turn is not in the history — a row written
    by a build older than this one, or a repair that dropped the turn). They are reported
    rather than dispatched blindly: a call the model never made would answer nothing, and
    a stray tool message makes every later request for the thread invalid (§4).
    """

    run_id: str
    thread_id: str
    started: bool
    reason: str | None = None
    resumed_calls: int = 0
    unattributed: int = 0
    handle: RunHandle | None = None

    @property
    def ok(self) -> bool:
        return self.started


def _parked_wait(row: ToolCallRecord, registry: ToolRegistry | None) -> bool:
    """Whether a ``running`` row is a call parked on a human rather than one mid-execution.

    T8.3's resume case. :func:`_resumable_calls` admits ``pending`` rows because a call
    stopped for an approval never began executing — re-dispatching it is safe for every
    tool. A call whose wait *is* its work (``ask_user`` parking on a question) has already
    consumed that ``pending`` step, so its row reads ``running`` while the process that set
    it is gone, and a filter that stops at ``pending`` would drop the answer the human just
    gave: the loop would repair the history with ``CALL_UNANSWERED_MESSAGE`` and the model
    would be told nobody replied to a reply that is sitting in the database.

    The discriminator is the **tool's own declaration** (:attr:`app.tools.base.ToolSpec
    .self_bounded`), not the attached interrupt: a resolved permission interrupt rides on a
    ``bash`` row that died mid-command, and re-dispatching *that* would run the command
    twice. A self-bounded spec is the one case where "we were running" means "we were
    waiting", and the registry consulted here is the generation the resumed run is about to
    use — a tool that lost the flag between generations loses its parked wait, which is the
    same fail-closed reading as a tool that vanished from the catalog entirely.
    """
    if row.status != "running" or registry is None:
        return False
    found = registry.lookup(row.tool_name)
    return found.binding is not None and found.binding.spec.self_bounded


def _resumable_calls(
    history: Sequence[ModelMessage],
    rows: Sequence[ToolCallRecord],
    registry: ToolRegistry | None = None,
) -> tuple[tuple[ModelToolCall, ...], dict[str, int], int]:
    """The parked calls of a resumed run: ``(calls, call_id -> row id, unattributed)``.

    The **history is the source of the arguments**, not the ``tool_call`` row: the
    assistant part stores the model's own JSON text verbatim (T4.4) and that byte-for-byte
    value is what the registry validates and what the approval card quoted, so a resume
    that re-dispatched a re-serialized dict could present the user a call slightly
    different from the one they answered. The row's ``args_json`` (persisted since this
    milestone) stays the audit of what the handler was given — a record, not an input.

    Only ``pending`` rows qualify, plus the one T8.3 exception: a ``running`` row whose tool
    declares :attr:`~app.tools.base.ToolSpec.self_bounded` (:func:`_parked_wait`) was waiting
    for a person when the process died, so re-dispatching it adopts that answer instead of
    repeating an effect. A row that reached a terminal state belongs to a turn whose tool
    message is already in the history, and re-dispatching it would run a handler twice for
    one audit row — the case :meth:`ToolDispatcher._invoke`'s ``mark_running`` CAS exists to
    refuse; this function is where that refusal stops being needed.
    """
    open_calls: dict[str, ModelToolCall] = {}
    for message in history:
        for call in message.tool_calls:
            open_calls.setdefault(call.id, call)
    calls: list[ModelToolCall] = []
    row_ids: dict[str, int] = {}
    unattributed = 0
    for row in rows:
        if row.status != "pending" and not _parked_wait(row, registry):
            continue
        call = open_calls.get(row.call_id)
        if call is None:
            unattributed += 1
            continue
        calls.append(call)
        row_ids[call.id] = row.id
    return tuple(calls), row_ids, unattributed


def _adopted_steers(rows: Sequence[Message], run_id: str) -> SteeredAdoption | None:
    """The notes of this run that a rebuilt history already carries (T8.6).

    All of them, not "the ones above some cursor": a resume renders **every** row of the
    thread, so each note addressed to this run is in front of the model now, including one
    written after the run's last boundary — which is precisely the case the queue cannot
    report, because the watermark that prevents a double injection also puts those rows out of
    its reach.

    ``chars`` counts rendered content, not payload bytes, and a row that renders to nothing is
    left out entirely: the frame reports what the request contains, and an empty note
    contributes no text to it (the same rule :meth:`SteerQueue.take` applies).
    """
    message_ids: list[str] = []
    chars = 0
    for row in rows:
        if row.run_id != run_id or not is_steer(row):
            continue
        content = steer_content(row)
        if content is None:
            continue
        message_ids.append(row.id)
        chars += len(content)
    if not message_ids:
        return None
    return SteeredAdoption(message_ids=tuple(message_ids), chars=chars)


# ---------------------------------------------------------------------------
# The assembler
# ---------------------------------------------------------------------------


class _ThreadGate:
    """One lock per thread, alive only while submits for it overlap.

    The per-thread guard in :meth:`RunAssembler.submit` is check-then-act: the row read
    and the row insert are separate transactions with awaits between them, so two
    concurrent submits to one thread can both pass the check and both start a run — two
    conversations interleaving into one transcript, which invariant #1 does not cover
    because it is a per-*run* rule.

    A lock rather than a unique index, because "one run at a time" is a rule about this
    entry point and not a schema truth: T10.2 runs a child run alongside its parent on
    the same thread, and a partial unique index on active runs would forbid the
    architecture the plan already chose. On a single node (ADR-014) an in-process lock is
    complete; if the service ever forks, the guard moves to the database with it.

    Entries are dropped when the last submit for a thread leaves, so the dictionary
    tracks concurrent submits, not threads ever seen.
    """

    __slots__ = ("_locks",)

    def __init__(self) -> None:
        self._locks: dict[str, tuple[asyncio.Lock, int]] = {}

    @asynccontextmanager
    async def hold(self, thread_id: str) -> AsyncIterator[None]:
        entry = self._locks.get(thread_id)
        if entry is None:
            entry = (asyncio.Lock(), 0)
        lock, count = entry
        # No await between the read and the write, so the counter is exact on one
        # loop — and the release re-reads it rather than trusting a local, because
        # another submit may have joined while this one held the lock.
        self._locks[thread_id] = (lock, count + 1)
        try:
            async with lock:
                yield
        finally:
            current_lock, current = self._locks[thread_id]
            if current <= 1:
                self._locks.pop(thread_id, None)
            else:
                self._locks[thread_id] = (current_lock, current - 1)

    def __len__(self) -> int:
        return len(self._locks)


def skill_briefs(snapshot: ConfigSnapshot) -> tuple[SkillBrief, ...]:
    """Project the snapshot's skill index into what the prompt may see (T9.3).

    Here rather than in :mod:`app.skills` because the direction of the dependency is
    the point: :class:`app.agent.context.ContextBuilder` must stay free of I/O and of
    any import of the skills package (guards pin both), so a generation's index is
    turned into briefs by the layer that already holds the generation.

    Exactly the three fields an index line carries cross over. The body deliberately
    does not — arriving in the prompt is ``skill_load``'s decision, made per call,
    which is what keeps the section's cost at one bounded line per skill instead of
    every procedure on every turn (ADR-008).
    """
    return tuple(
        SkillBrief(
            slug=entry.doc.slug,
            description=entry.doc.frontmatter.description,
            when_to_use=entry.doc.frontmatter.when_to_use,
        )
        for entry in snapshot.skills
    )


def agent_briefs(snapshot: ConfigSnapshot) -> tuple[AgentBrief, ...]:
    """Project the snapshot's agent index into what a prompt may see (T10.2).

    The twin of :func:`skill_briefs`, in the same place for the same reason:
    :class:`app.agent.context.ContextBuilder` may not import the config-facing packages and
    does no I/O, so a generation's index is turned into briefs by the layer that already holds
    the generation. Two fields cross over — name and description — and deliberately not the
    body (that is the child's system prompt, injected at its own birth by
    :meth:`RunAssembler.child_context`), nor ``tools``/``model``/the budget (a delegation is
    not allowed to know, let alone choose, what a definition grants: the point of
    §8.5's "声明不授权" is that the definition and the engine answer that, not the caller).
    """
    return tuple(
        AgentBrief(
            name=entry.doc.name,
            description=entry.doc.frontmatter.description,
        )
        for entry in snapshot.agents
    )


def build_context(
    snapshot: ConfigSnapshot,
    *,
    model: str | None = None,
    temperature: float | None = None,
    permission_mode: str | None = None,
    tools: Sequence[Any] = (),
    skills: Sequence[Any] = (),
    agents: Sequence[Any] = (),
    persona: str | None = None,
    mode_source: Callable[[PermissionMode], PermissionMode] | None = None,
) -> ContextBuilder:
    """Resolve thread-level intent against a snapshot, in one place for the whole
    HTTP surface.

    Both ``POST /threads`` (validating what it is about to store) and
    :meth:`RunAssembler.submit` (building the run's request) need the same answer to
    "is this model/mode allowed, and what does it resolve to", and
    :class:`app.agent.context.ContextError` — deliberately a ``ValueError``, because
    :mod:`app.core.errors` is a closed HTTP registry — has to be translated to an
    envelope somewhere. Doing it twice is how the two endpoints start disagreeing
    about the same request body; doing it here means one mapping, and the refusal is
    raised before any row exists on either path.

    ``None`` on any of the three means "no opinion, use ``settings.yaml``" (§4's
    three-state scalars), which is why the return is a builder whose ``params`` are
    the resolved truth rather than the caller's inputs.

    ``mode_source`` (T8.4) rides through untouched: this function resolves what the caller
    asked for, and the source answers the different question of what is in force *per turn*.
    Keeping them separate is what lets ``params.permission_mode`` stay the promised mode
    while the rendered prompt follows a thread the user switched mid-run.

    ``agents`` (T10.2) is the subagent index for the prompt's agents section, and ``persona``
    is the text that section opens with — both exist for the spawn path, which supplies a
    definition's body and index rather than the code constant. ``persona=None`` is *not*
    "empty persona": :class:`app.agent.context.ContextBuilder` keeps the default, so the only
    caller that can pass a body is the one that read it from a snapshot.
    """
    try:
        return ContextBuilder(
            snapshot,
            tools=tools,
            skills=skills,
            agents=agents,
            persona=persona,
            thread=ThreadParams(
                model=model,
                temperature=temperature,
                permission_mode=permission_mode,
            ),
            mode_source=mode_source,
        )
    except ContextError as exc:
        raise InvalidRequestError(
            exc.message,
            details={"context_code": exc.code, **dict(exc.details or {})},
        ) from exc


class RunAssembler:
    """Turns one inbound message into a supervised run.

    Holds the process's collaborators (repos, the config store, the hub, the runner,
    the client generations) and no per-request state, so one instance serves every
    user. The snapshot is read **once per submit** and everything below it —
    builder, run row, model client — comes from that one read, which is what makes
    invariant #6 ("a run holds the snapshot it was born with") true rather than
    merely intended: a ``SIGHUP`` landing mid-submit cannot give the row one
    generation's ``config_version`` and the request another's credentials.
    """

    def __init__(
        self,
        store: ConfigStore,
        *,
        threads: ThreadRepo,
        runs: RunRepo,
        messages: MessageRepo,
        usage: UsageRepo,
        hub: EventHub,
        runner: RunManager,
        clients: ProviderClients,
        registries: ToolRegistries | None = None,
        tool_calls: ToolCallRepo | None = None,
        artifacts: ArtifactWriter | None = None,
        sandbox: object | None = None,
        data_dir: Path | None = None,
        clock: clock_mod.Clock | None = None,
        #: T7.3 seam: ``(snapshot, mode) -> gate``. ``None`` — every real run —
        #: builds the :class:`PermissionEngine` (rules enforced; ``ask`` terminally
        #: refused until T8.2). Tests that must observe the *ungated* dispatcher
        #: semantics (or substitute a scripted gate) pass this instead of editing
        #: production behavior; the factory is called once per run, so the gate
        #: shares the run's snapshot and mode exactly (invariant #6 again).
        gate_factory: (
            Callable[[ConfigSnapshot, PermissionMode], ToolGate | None] | None
        ) = None,
        #: T7.4 seam: the process's session-grant store. Injected by
        #: :func:`app.main.build_runtime` so T8.2's resolve handler writes to the
        #: same object every run reads; passed as ``None`` (tests, scripts that
        #: build an assembler directly) this one is created here, because
        #: "grants exist but nothing remembers them" is not a posture anyone
        #: would choose deliberately.
        grants: SessionGrantStore | None = None,
        #: T8.2 seam: the HITL wait an ``ask`` parks on
        #: (:class:`app.tools.dispatcher.ApprovalChannel`, implemented by
        #: :class:`app.hitl.permission.PermissionApprovals`). Injected rather than built
        #: here because its lifetime is the process's — the waiter registry is one memory
        #: (ADR-014) — and ``None`` is a real deployment posture, not a missing one: with
        #: no channel an ask keeps M7's terminal refusal, because the alternative
        #: (parking a call nobody can answer) is the dangling state invariant #4 forbids.
        approvals: ApprovalChannel | None = None,
        #: T8.3 seam: the HITL wait an *interactive tool* parks on
        #: (:class:`app.tools.builtin.ask.QuestionChannel`, implemented by
        #: :class:`app.hitl.questions.QuestionAsks`). Same process-lifetime argument as
        #: ``approvals``, different consequence: with no channel ``ask_user`` answers
        #: ``hitl_unavailable`` to the model, because a tool that invents an answer is worse
        #: than a tool that cannot run.
        questions: QuestionChannel | None = None,
        #: T8.4 seam: the process's thread-mode overrides. Injected rather than built here
        #: for the grants argument — :meth:`app.hitl.plans.PlanModes.answer` (the resolve
        #: path) has to write to the same object every live run reads, and one process has
        #: one memory (ADR-014). Unlike ``grants``, ``None`` does NOT mean "no switching":
        #: this assembler creates its own, because an assembler that could not read the
        #: override would build runs in a mode its own prompt describes differently.
        thread_modes: ThreadModeStore | None = None,
        #: T8.4 seam: the channel the plan tools switch through
        #: (:class:`app.tools.builtin.plan.PlanChannel`, implemented by
        #: :class:`app.hitl.plans.PlanModes`). ``None`` is a real deployment posture, the same
        #: reading as ``questions`` one line up: the tools answer ``hitl_unavailable`` rather
        #: than reporting a switch this process could not make.
        plans: PlanChannel | None = None,
        #: T10.3 seam: the ``interrupt`` table, read-only and for one question — *is a
        #: delegated run parked on a person, and until when?* (:func:`
        #: app.agent.forward.human_wait_bound`). It is a repository rather than a computed
        #: number because the interrupt row is the authority on its own deadline: it survives a
        #: reload unchanged, and :meth:`app.db.interrupts.InterruptRepo.expire_overdue` is what
        #: guarantees a pending row eventually stops being one. ``None`` (a harness with no HITL
        #: wiring) means no extension is provable, so a child that runs past its bound is
        #: reported as timed out rather than waited on forever.
        interrupts: InterruptRepo | None = None,
        #: T14.5 seam: the staged-attachment ledger. ``submit`` validates a
        #: message's references against it (owner/thread/staged) and consumes
        #: them *after* the message row exists. ``None`` (a harness without
        #: upload wiring) makes any non-empty ``attachments`` a readable 400,
        #: never a silent drop — the same all-or-nothing reading as every
        #: other seam here.
        attachments: AttachmentRepo | None = None,
    ) -> None:
        self._store = store
        self._threads = threads
        self._runs = runs
        self._messages = messages
        self._usage = usage
        self._hub = hub
        self._runner = runner
        self._clients = clients
        #: The four pieces a run's tools need. All-or-nothing by construction
        #: (:attr:`_tools_ready`), because "registry but no audit rows" would execute
        #: calls nobody can account for, and "no registry" is the only state in which
        #: a tool-less run is honest.
        self._registries = registries
        self._tool_calls = tool_calls
        self._artifacts = artifacts
        #: The container seam, typed ``object`` for the same reason
        #: :class:`app.tools.base.ToolContext.sandbox` is: :mod:`app.tools` may not
        #: import :mod:`app.sandbox` (a guard case pins that edge), and the assembly
        #: is a pass-through, not a consumer. ``None`` means this deployment has no
        #: runtime (``SANDBOX_MODE=off``, or a failed probe under ``auto``), which the
        #: container tools turn into a readable refusal rather than a host-side
        #: fallback.
        self._sandbox = sandbox
        self._data_dir = data_dir
        self._clock = clock
        self._gate_factory = gate_factory
        self._grants = grants if grants is not None else SessionGrantStore()
        self._approvals = approvals
        self._questions = questions
        self._plans = plans
        self._interrupts = interrupts
        self._attachments = attachments
        # Built when not injected, for the reason spelled out on the parameter: this object
        # is one of the two readers, so "no store" is not a posture — it is a run whose
        # prompt and gate could disagree with whatever the resolve endpoint wrote.
        self._thread_modes = (
            thread_modes if thread_modes is not None else ThreadModeStore()
        )
        if not self._tools_ready:
            # One INFO line, at boot, naming what is missing. The alternative — a
            # silent tool-less run — is how T6.6's hand-off note predicted this would
            # surface ("装配漏了就会表现为工具坏了"), and a log line is cheaper than that
            # debugging session.
            missing = [
                name
                for name, present in (
                    ("registries", registries is not None),
                    ("tool_calls", tool_calls is not None),
                    ("data_dir", data_dir is not None),
                )
                if not present
            ]
            _logger.info(
                "runs get no tools: the tool wiring is incomplete (%s)",
                ", ".join(missing),
                extra={"missing": missing},
            )
        #: Cleanup tasks spawned from a run's done-callback (recorder drains).
        #: Tracked so :meth:`settle` can await them at shutdown instead of letting
        #: a final flush race the DB close.
        self._cleanup_tasks: set[asyncio.Task[None]] = set()
        #: Serialises overlapping submits per thread (see :class:`_ThreadGate`).
        self._gate = _ThreadGate()

    @property
    def _tools_ready(self) -> bool:
        """Every piece needed to hand a run a dispatcher is present.

        Checked as one condition rather than at each use site: a half-wired assembly
        is a bug, and the two possible readings of a missing piece ("no tools offered"
        and "tools offered but unrecorded") must not be chosen independently in
        different methods.
        """
        return (
            self._registries is not None
            and self._tool_calls is not None
            and self._data_dir is not None
        )

    # —— the HTTP entry point ——

    async def submit(
        self,
        principal: Principal,
        thread_id: str,
        *,
        content: str,
        client_msg_id: str | None = None,
        attachments: Sequence[str] = (),
    ) -> SubmittedRun:
        """Append the user's message and start a run for it (module docstring: the
        order is the contract).

        ``attachments`` (T14.5) is an order-preserving list of staged attachment
        ids — the user's intent about which file is first, which T14.7's
        "first-uploaded ≤3 images" rule later reads through the parts. The
        ordering inside this method is the contract for them too:
        **validate → append (message + parts) → consume**, never the reverse:
        a refused validation writes no row, a duplicate-key loser returns
        before consuming (its ids expire as staged, unreferenced), and the
        only failure left after the row exists is the TTL sweep winning a
        race on an upload older than ``staged_ttl_s`` — that propagates as
        ``conflict`` with the message row kept (rows are records; the
        renderer degrades honestly, invariant: a run is the thing that must
        not lie, not a thread that must not contain a dead reference).

        Raises :class:`app.core.errors.NotFoundError` for a foreign or missing
        thread, :class:`~app.core.errors.ConflictError` for an archived thread or a
        thread with an active run (or a raced consume),
        :class:`~app.core.errors.InvalidRequestError` for empty content or a model /
        permission mode the snapshot does not allow, and for the attachment
        refusals — each names ``details.reason`` (``too_many_attachments``,
        ``unknown_attachment``, ``attachment_wrong_thread``,
        ``attachment_consumed`` / ``attachment_discarded``, ...).
        """
        # Value policy at the shared seam (not the request schema): a repeated
        # id cannot stand for two consumptions of one staged row, and a blank
        # entry is not an id.
        attachment_ids = [str(a).strip() for a in attachments]
        if any(not aid for aid in attachment_ids):
            raise InvalidRequestError(
                "attachment ids must be non-empty strings",
                details={"field": "attachments", "reason": "invalid_attachment_ref"},
            )
        if len(set(attachment_ids)) != len(attachment_ids):
            raise InvalidRequestError(
                "attachments must not repeat an id",
                details={"field": "attachments", "reason": "duplicate_attachment"},
            )
        # 1. the thread
        thread = await self._threads.get(principal, thread_id)
        if thread is None:
            raise NotFoundError("thread not found")
        if thread.status != "open":
            raise ConflictError("thread is archived")
        # 2. a key that is only whitespace is not a key: trimmed here, because a
        #    lookup with " " would be a ValueError from the repository and a 500 for
        #    what is plainly a client typo.
        client_msg_id = (client_msg_id or "").strip() or None
        if client_msg_id is not None and len(client_msg_id) > MAX_CLIENT_MSG_ID_CHARS:
            raise InvalidRequestError(
                "client_msg_id is too long",
                details={
                    "field": "client_msg_id",
                    "max": MAX_CLIENT_MSG_ID_CHARS,
                    "given": len(client_msg_id),
                },
            )
        # 3. idempotent replay — before the concurrency guard, so a retry that
        #    arrives while its own run is still in flight gets its answer back
        #    instead of a 409 about a run it is the reason for.
        if client_msg_id is not None:
            prior = await self._messages.find_by_client_msg_id(
                principal, thread.id, client_msg_id
            )
            if prior is not None and prior.run_id:
                return SubmittedRun(
                    run_id=prior.run_id,
                    thread_id=thread.id,
                    message_id=prior.id,
                    replayed=True,
                )
        # 4. value policy, owned here rather than in the request schema: this is the
        #    seam every caller shares, and a message that is stored verbatim and then
        #    replayed into every later request of this thread must be bounded
        #    (T13.x's compaction is the answer to a long conversation, not to one
        #    enormous turn).
        if not content.strip():
            raise InvalidRequestError(
                "message content must not be empty", details={"field": "content"}
            )
        if len(content) > MAX_CONTENT_CHARS:
            raise InvalidRequestError(
                "message content is too long",
                details={
                    "field": "content",
                    "max": MAX_CONTENT_CHARS,
                    "given": len(content),
                },
            )

        # 5–9. One thread, one submit at a time: the guard below is check-then-act,
        # and the gate is what makes the check still true when the check ran.
        async with self._gate.hold(thread.id):
            # 5. one conversation at a time
            active = await self._runs.active_for(principal, thread.id)
            if active is not None:
                raise ConflictError(
                    "this thread already has a run in progress",
                    details={
                        "run_id": active.id,
                        "status": active.status,
                        # Real ids, not a template: a client (or a generated SDK) that
                        # follows this hint must not have to guess the path.
                        "use_instead": (
                            f"POST /threads/{thread.id}/cancel to stop it, or POST"
                            f" /threads/{thread.id}/steer to add to it"
                        ),
                    },
                )
            # 6. one snapshot for the row, the builder, the credentials and the tools
            snapshot = self._store.current
            # Read before the builder: the registry's catalog *is* part of the prompt,
            # so the same generation has to answer both or a reload between the two
            # reads would put one generation's tool list in another generation's
            # request (invariant #6 again, one step further down the line than before).
            registry = self._registries.get(snapshot) if self._registries else None
            builder = self._context(
                snapshot,
                thread,
                tools=registry.catalog() if registry is not None else (),
            )
            # 6b. T14.5: the staged ledger answers ownership / thread / status for
            # every reference, and the snapshot's own count bound applies
            # (max_per_message is capability, so it is read from this run's
            # generation — invariant #6). Every refusal here happens *before* any
            # row exists; the one race that cannot be pre-checked (the TTL sweep
            # between this read and the consume below) is decided by the consume's
            # CAS and surfaces as a conflict with no half-write behind it.
            attachment_rows: list[AttachmentRecord] = []
            if attachment_ids:
                if self._attachments is None:
                    # A harness/CLI without upload wiring asked for an attachment:
                    # a readable refusal, never a silent drop (§7's argument about
                    # the field, inverted now that the field means something).
                    raise InvalidRequestError(
                        "attachments are not wired in this build",
                        details={
                            "field": "attachments",
                            "reason": "attachments_not_wired",
                        },
                    )
                max_attachments = snapshot.settings.attachments.max_per_message
                if len(attachment_ids) > max_attachments:
                    raise InvalidRequestError(
                        "too many attachments for one message",
                        details={
                            "field": "attachments",
                            "reason": "too_many_attachments",
                            "max": max_attachments,
                            "given": len(attachment_ids),
                        },
                    )
                for aid in attachment_ids:
                    rec = await self._attachments.get(principal, aid)
                    if rec is None:
                        raise InvalidRequestError(
                            "attachment not found",
                            details={
                                "field": "attachments",
                                "reason": "unknown_attachment",
                                "attachment_id": aid,
                            },
                        )
                    if rec.thread_id != thread.id:
                        raise InvalidRequestError(
                            "attachment belongs to another thread",
                            details={
                                "field": "attachments",
                                "reason": "attachment_wrong_thread",
                                "attachment_id": aid,
                            },
                        )
                    if rec.status != ATTACHMENT_STAGED:
                        raise InvalidRequestError(
                            f"attachment is already {rec.status}",
                            details={
                                "field": "attachments",
                                "reason": f"attachment_{rec.status}",
                                "attachment_id": aid,
                            },
                        )
                    attachment_rows.append(rec)
            # 7. the conversation so far, paged and refused at its bound *before* any
            #    write exists: an over-long history is a client-visible condition, and a
            #    run row created and then retired to explain it would be noise in the
            #    thread's run list.
            history = render_history(await self._history(principal, thread.id))
            lease = self._clients.acquire(snapshot)
            run: Run | None = None
            try:
                # 8. the run row, with the generation it was born on
                run = await self._runs.create(
                    principal,
                    thread.id,
                    model=builder.params.model,
                    max_turns=builder.params.max_turns,
                    config_version=builder.params.config_version,
                )
                # 9. the user message, carrying the run and the idempotency
                # key — and, when this turn references attachments, one
                # `image`/`file` part per reference *in the caller's order*
                # (§6's payload; the bytes stay where they are, the part is a
                # record of the reference).
                #
                # The text carries the server's wall-clock suffix (one line,
                # :func:`format_time_suffix`): the system prompt is time-free,
                # so the model learns "now" from the message that asked. It is
                # written once here, into the stored row — the live send, every
                # later replay, and the client's displayed text (which strips
                # it) all read the same bytes. The step-4 bound check ran on
                # the raw content on purpose: MAX_CONTENT_CHARS bounds what a
                # client can inject; the suffix is ours, ~45 fixed characters.
                parts: list[PartInput] = [
                    PartInput(
                        type="text",
                        payload={
                            "text": content
                            + format_time_suffix(
                                (self._clock or clock_mod.get_clock())
                                .now()
                                .astimezone()
                            )
                        },
                    )
                ]
                for rec in attachment_rows:
                    parts.append(
                        PartInput(
                            type=(
                                "image"
                                if rec.media_type.startswith("image/")
                                else "file"
                            ),
                            payload={
                                "attachment_id": rec.id,
                                "name": rec.display_name,
                                "media_type": rec.media_type,
                                "size": rec.size,
                                "workdir_path": rec.workdir_path,
                            },
                        )
                    )
                message, created = await self._messages.append(
                    principal,
                    thread.id,
                    role="user",
                    parts=parts,
                    run_id=run.id,
                    client_msg_id=client_msg_id,
                )
                if not created:
                    # Two identical submits raced and the other one won: the winner's
                    # message owns the winner's run, so this row is retired rather than
                    # left `pending` for the next boot to find. `message.run_id` can be
                    # None only if the winner died between its own steps 8 and 9, and
                    # then this row is the one that will answer — start it anyway.
                    winner = message.run_id
                    if winner is not None:
                        lease.release()
                        await self.retire_run(
                            principal,
                            run,
                            RunOutcome.CANCELLED,
                            DUPLICATE_CLIENT_MSG,
                            why="duplicate client_msg_id",
                        )
                        # Step 8 already pointed `thread.last_run_id` at this loser, and
                        # the client is about to be told about the winner: leaving the
                        # thread naming a run nobody will ever stream would make the
                        # detail view and the response disagree. Best-effort — the
                        # answer to give the caller is more important than the pointer.
                        await self._best_effort(
                            self._threads.update(
                                principal, thread.id, last_run_id=winner
                            ),
                            "thread.last_run_id repair",
                        )
                        return SubmittedRun(
                            run_id=winner,
                            thread_id=thread.id,
                            message_id=message.id,
                            replayed=True,
                        )
                # 9a. T14.5: consume *after* the referencing row exists — the
                # order is the contract. The duplicate-loser path above
                # returned without consuming (its ids were never referenced:
                # they expire as staged, T14.4), validation refused before the
                # append, and what is left is the race the ledger alone can
                # decide: the TTL sweep claiming a row older than
                # staged_ttl_s between step 6b and here. That conflict
                # propagates into the outer handler (the run retires honestly);
                # the message row stays — rows are records, and T14.7 renders
                # a gone-absent reference as a degrade note rather than
                # backdating the thread.
                if attachment_rows:
                    assert self._attachments is not None  # step 6b established it
                    await self._attachments.consume(
                        principal, [rec.id for rec in attachment_rows]
                    )
                recorder = self._hub.recorder(
                    principal, thread_id=thread.id, run_id=run.id
                )
                # 9b. the run's tool runner. Built here rather than at step 6 because
                # it is addressed to a run row that does not exist until step 8, and
                # because creating the user's workspace directory is a side effect
                # that belongs after every request-visible refusal (an over-long
                # history or an archived thread must not have created anything).
                tools = await self.run_tools(
                    principal,
                    thread.id,
                    run.id,
                    snapshot,
                    registry,
                    builder.params.permission_mode,
                )
                # 9c. T14.7: the opening turn's image decisions — computed
                # once here (this is the layer that may touch bytes and knows
                # the run's snapshot), rendered by the SAME render_history
                # the history went through, so "live turn equals its own
                # replay" stays a construction, not a discipline.
                opening = render_history(
                    [message],
                    image_decisions=await self._opening_image_decisions(
                        principal,
                        message.id,
                        attachment_rows,
                        model=builder.params.model,
                        snapshot=snapshot,
                    ),
                )
                if opening.dropped:
                    # Degradations are facts about this run's context, not
                    # failures: the manifest already told the model, the log
                    # tells the operator.
                    _logger.info(
                        "opening-turn attachment notes: %s",
                        ", ".join(opening.dropped),
                        extra={"run_id": run.id, "codes": list(opening.dropped)},
                    )
                spec = RunSpec(
                    identity=RunTarget(
                        principal=principal, thread_id=thread.id, run_id=run.id
                    ),
                    deps=LoopDeps(
                        runs=self._runs,
                        messages=self._messages,
                        usage=self._usage,
                        context=builder,
                        model=lease.client,
                        events=recorder,
                        tools=tools,
                        clock=self._clock,
                        # Seeded at the row that opened this run: every note above it is
                        # unread, and the origin row is not a note to itself.
                        steers=SteerQueue(
                            self._messages, principal, run.id, watermark=message.seq
                        ),
                    ),
                    # The rows render to what is already stored, and the message this
                    # submit wrote is appended rather than re-read: one source of truth
                    # for the conversation (the log) plus one explicit addition (9c), so
                    # the loop never needs a second read. Since T14.5 the addition
                    # renders that same row through the history renderer; since T14.7
                    # it carries the image decisions — and a later re-render of this
                    # very row (next run's history, a resume) has no decisions handed
                    # to it, which is precisely ADR-016's "history does not re-mount
                    # images" as a structural fact rather than a rule to remember.
                    history=(*history.messages, *opening.messages),
                )
                # 10. hand it to the supervisor
                try:
                    handle = await self._runner.start(spec)
                except Exception as exc:  # deliberately blind: see the module docstring
                    _logger.error(
                        "a run could not be started",
                        exc_info=exc,
                        extra={
                            "run_id": run.id,
                            "thread_id": thread.id,
                            "error_type": type(exc).__name__,
                        },
                    )
                    await self.close_out(recorder, lease)
                    await self.retire_run(
                        principal,
                        run,
                        RunOutcome.FAILED,
                        INTERNAL_ERROR,
                        why="start refused",
                    )
                    return SubmittedRun(
                        run_id=run.id,
                        thread_id=thread.id,
                        message_id=message.id,
                        started=False,
                        error_code=INTERNAL_ERROR,
                    )
                self.release_with_run(handle, lease, recorder)
                return SubmittedRun(
                    run_id=run.id,
                    thread_id=thread.id,
                    message_id=message.id,
                    started=True,
                    handle=handle,
                )
            except BaseException:
                # Anything else (the message append refused, the history read failed, a
                # DB that died): a row may already exist, and a row that exists without
                # a task is a lie a later reader trusts. Retire it, release the lease,
                # and let the original exception propagate — it is the evidence.
                lease.release()
                if run is not None:
                    await self.retire_run(
                        principal,
                        run,
                        RunOutcome.FAILED,
                        INTERNAL_ERROR,
                        why="assembly failed",
                    )
                raise

    # —— the steering entry point (T8.6) ——

    async def steer(
        self,
        principal: Principal,
        thread_id: str,
        *,
        content: str,
        client_msg_id: str | None = None,
    ) -> SteeredRun:
        """Add one note to the thread's live run (§7's `/threads/{id}/steer`).

        The whole method is a write of one `message` row, and that is the design: the note
        becomes part of the thread's history the moment it exists, so a run that dies before
        reading it loses nothing — the next run of this thread (or a resume of this one)
        renders the row from the log. There is deliberately **no queue object here**, and no
        lookup of a live handle: :class:`app.agent.steering.SteerQueue` is per-run, held by
        the task, and this entry point has no business reaching into it. What the two share is
        only the constants they name.

        Refusals, each with a reason a client can act on:

        * no active run → 409 naming ``POST /threads/{id}/messages``. This is the case a
          frontend will hit most (the run finished between keystroke and send), and the answer
          is not "your note was lost": it is "say it as a turn".
        * an active run with its queue full → 409 naming :data:`~app.agent.steering.
          MAX_QUEUED_STEERS`. Bound rather than eviction: a note dropped from the tail of a
          queue is a note the user believes was sent.
        * a reused ``client_msg_id`` that belongs to something else → 409 rather than the
          existing row, because returning *this note* as replayed would be a false report of
          a write that did not happen.
        * empty / over-long content → 400, the same value policy `submit` states (a note is
          shorter than a turn by design, and the bound says so in its details).

        Holding :class:`_ThreadGate` across the guard and the insert is what makes the first
        refusal meaningful: without it, a note can slip in between a submit's history render
        and its row append, arriving with a `seq` *below* the run's origin row — where no
        watermark will ever reach it, and where the transcript shows it as a message the agent
        ignored.
        """
        thread = await self._threads.get(principal, thread_id)
        if thread is None:
            raise NotFoundError("thread not found")
        if thread.status != "open":
            raise ConflictError("thread is archived")
        # Whitespace decides *whether* there is anything to say; it is not what gets stored.
        # `submit` has always stored the text as typed, and a note is no different: stripping
        # it here would quietly reformat a pasted indented code block, so the trimmed value is
        # used for the emptiness check and the bound is measured on the raw text (the bound is
        # about how much the model receives, not about how much of it is spaces).
        if not content.strip():
            raise InvalidRequestError(
                "steering content must not be empty", details={"field": "content"}
            )
        if len(content) > MAX_STEER_CHARS:
            raise InvalidRequestError(
                "steering content is too long",
                details={
                    "field": "content",
                    "max": MAX_STEER_CHARS,
                    "given": len(content),
                    "use_instead": "send it as a message when this run ends",
                },
            )
        client_msg_id = (client_msg_id or "").strip() or None
        if client_msg_id is not None and len(client_msg_id) > MAX_CLIENT_MSG_ID_CHARS:
            raise InvalidRequestError(
                "client_msg_id is too long",
                details={
                    "field": "client_msg_id",
                    "max": MAX_CLIENT_MSG_ID_CHARS,
                    "given": len(client_msg_id),
                },
            )
        async with self._gate.hold(thread.id):
            # ``root_only``: a note steers the conversation, and the conversation is the run the
            # user started. Attaching it to a live subagent would write a row its run never
            # reads (``steers=None``, see :meth:`app.agent.spawn.SubagentSpawner._start`) — the
            # "queued forever" display §6.4 exists to prevent.
            active = await self._runs.active_for(principal, thread.id, root_only=True)
            if active is None:
                raise ConflictError(
                    "this thread has no run in progress to steer",
                    details={
                        "reason": "no_active_run",
                        "thread_id": thread.id,
                        "use_instead": f"POST /threads/{thread.id}/messages",
                    },
                )
            if client_msg_id is not None:
                prior = await self._messages.find_by_client_msg_id(
                    principal, thread.id, client_msg_id
                )
                if prior is not None:
                    # `find_by_client_msg_id` deliberately does not load parts (a message
                    # replay needs a run id, not a body scan), and *this* answer needs the
                    # label: "same key, same note" and "same key, the run's own turn" are
                    # different replies, and the difference lives in the payload. One extra
                    # read, only on the retry path, buys that distinction.
                    if prior.run_id == active.id:
                        loaded = await self._messages.get(
                            principal, thread.id, prior.id
                        )
                        if loaded is not None and is_steer(loaded):
                            return SteeredRun(
                                run_id=active.id,
                                thread_id=thread.id,
                                message_id=loaded.id,
                                seq=loaded.seq,
                                run_status=active.status,
                                replayed=True,
                            )
                    # Reaching here means the key is spent on something that is not this
                    # run's note — the run's own turn, or a note of an earlier run. Returning
                    # *that* row as replayed would report a write that did not happen.
                    raise ConflictError(
                        "client_msg_id was already used for another message",
                        details={
                            "reason": "duplicate_client_msg_id",
                            "field": "client_msg_id",
                            "message_id": prior.id,
                        },
                    )
            queued = await self._messages.count_steers_pending(
                principal, active.id, marked_only=True
            )
            if queued >= MAX_QUEUED_STEERS:
                raise ConflictError(
                    "this run has too many notes waiting to be read",
                    details={
                        "reason": "steer_queue_full",
                        "run_id": active.id,
                        "waiting": queued,
                        "max": MAX_QUEUED_STEERS,
                    },
                )
            # The same wall-clock suffix `submit` writes (one format, both user
            # row shapes): a note reaches the model mid-run, where "now" matters
            # most, and the frontend strips it from the display either way. The
            # bound above is on the raw note — the suffix is ours.
            note_text = content + format_time_suffix(
                (self._clock or clock_mod.get_clock()).now().astimezone()
            )
            message, created = await self._messages.append(
                principal,
                thread.id,
                role="user",
                parts=[
                    PartInput(type="text", payload=steer_text_part_payload(note_text))
                ],
                run_id=active.id,
                client_msg_id=client_msg_id,
            )
            if not created:
                # Lost the race for the key against a concurrent steer that did not take the
                # gate (a resume of the same run, an older client). The row exists; this call
                # did not make it, and saying so is the whole difference between an idempotent
                # answer and a duplicate claim.
                same_note = message.run_id == active.id and is_steer(message)
                return SteeredRun(
                    run_id=active.id,
                    thread_id=thread.id,
                    message_id=message.id,
                    seq=message.seq,
                    run_status=active.status,
                    replayed=same_note,
                )
            return SteeredRun(
                run_id=active.id,
                thread_id=thread.id,
                message_id=message.id,
                seq=message.seq,
                run_status=active.status,
                replayed=False,
            )

    # —— the resume entry point (T8.2) ——

    async def resume(self, principal: Principal, run_id: str) -> ResumedRun:
        """Continue a run that is parked on an answer this process just received.

        The counterpart of :meth:`submit` for the one case M8 creates: a run row is
        ``awaiting_input``, its task died with an earlier process, and
        :meth:`app.hitl.permission.PermissionApprovals.answer` has now settled the wait
        (docs/plan.md T8.2's "重启后同一 interrupt 可 resolve，run 继续"). Nothing here
        invents a new run or a new message — the same row is supervised again, its turn
        budget continues from ``run.turn_count`` (the loop reads it from the row, §4), and
        the calls it was parked on are handed to the loop to answer *before* it asks the
        model anything (:class:`app.agent.loop.ResumePoint`).

        Five checks decide it, in this order, each refusing for a reason a caller can act
        on rather than an exception:

        1. **the row is ``awaiting_input``** — any other active state means something else
           owns this run's continuation, and a terminal row is a record (:attr:`RunReport`'s
           absorbing rule), not a resumable handle.
        2. **no task here supervises it** — :meth:`RunManager.start` would refuse the
           collision anyway, and reporting ``live`` beats raising a 409 on a request whose
           answer definitely landed.
        3. **the row is a root run** (T10.3) — a subagent is continued by the run that
           delegated it, never rebuilt here. Every parameter this method reads out of the
           thread row and the generation's whole registry is *wrong* for a child, whose
           persona, model, mode and tool surface were derived from its definition and its
           parent, and whose history is a brief rather than a conversation.
        4. **the thread is still open** — writing a turn into an archived conversation is
           not a continuation of anything.
        5. **the current snapshot resolves the model the row names** — the one half of
           invariant #6 a restart cannot paper over. A row that records a different model
           is retired to a recorded ``not_resumable`` rather than run under capabilities its
           own transcript contradicts; the generation *number* is the half that is allowed
           to differ, and the loop notes it (:func:`app.agent.loop._require_consistent`).

        Under the same per-thread lock :meth:`submit` takes, so a resume and a new message
        cannot both decide a thread has no live run.
        """
        run = await self._runs.get(principal, run_id)
        if run is None:
            raise NotFoundError("run not found")
        async with self._gate.hold(run.thread_id):
            # Re-read under the lock: the check below is check-then-act like submit's own,
            # and the race it must not lose is the one where a submit archived or cancelled
            # the thread's run while this call was waiting for the gate.
            run = await self._runs.get(principal, run_id)
            if run is None:
                raise NotFoundError("run not found")
            if run.status != "awaiting_input":
                return ResumedRun(
                    run_id, run.thread_id, started=False, reason=run.status
                )
            if self._runner.live(run_id) is not None:
                return ResumedRun(run_id, run.thread_id, started=False, reason="live")
            if run.parent_run_id is not None:
                # T10.3: **a child is resumable only by its parent, in this process.** What
                # the rest of this method assembles is a *user's* run — the thread row's
                # model and mode, the generation's whole registry, the main persona, the
                # thread's history minus subagent rows. A subagent's run is none of those:
                # its persona is a definition file, its registry is the parent's narrowed
                # surface, its history is the brief inside the parent's
                # ``tool_call.args_json``. Rebuilding it here would run a real model turn
                # under the wrong authority — the worst kind of wrong, because every column
                # of the rebuilt row would still read plausibly. The parent's own
                # re-dispatch (T8.2's rule for a
                # ``self_bounded`` row: ``running`` ``task`` calls are re-run) starts a fresh
                # child instead, which is the same recovery one level up and says so in the
                # transcript. The boot sweep is what normally gets here first
                # (:meth:`app.db.runs.RunRepo.reclaim_active` never keeps a child's wait),
                # and this branch is for the row that reaches ``awaiting_input`` with its
                # parent still live-but-unaware — a refused resume, an answer that stayed
                # durable, and a wait whose bound is the interrupt's own deadline.
                return ResumedRun(
                    run_id, run.thread_id, started=False, reason="subagent"
                )
            thread = await self._threads.get(principal, run.thread_id)
            if thread is None:
                raise NotFoundError("thread not found")
            if thread.status != "open":
                return ResumedRun(
                    run_id, run.thread_id, started=False, reason="thread_archived"
                )
            snapshot = self._store.current
            registry = (
                self._registries.get(snapshot) if self._registries is not None else None
            )
            builder = self._context(
                snapshot,
                thread,
                tools=registry.catalog() if registry is not None else (),
            )
            if builder.params.model != run.model:
                await self.retire_run(
                    principal,
                    run,
                    RunOutcome.FAILED,
                    NOT_RESUMABLE,
                    why="the current generation resolves a different model",
                )
                return ResumedRun(
                    run_id, run.thread_id, started=False, reason="model_changed"
                )
            if not self._tools_ready:
                # Checked after the model, because the two refusals are not equally
                # permanent: an unwired build leaves the row where it is (the wiring is a
                # property of this process, and the next one may have it — and the answer
                # is already durable either way), while a row naming a model that no
                # longer resolves can never be driven again anywhere. Starting a resumed
                # run with no tool runner would re-ask a question its dispatcher cannot
                # park, so it is refused rather than run into ``not_wired``.
                return ResumedRun(
                    run_id, run.thread_id, started=False, reason="tools_unwired"
                )

            assert self._tool_calls is not None  # narrowed by _tools_ready
            lease = self._clients.acquire(snapshot)
            recorder = self._hub.recorder(
                principal, thread_id=run.thread_id, run_id=run_id
            )
            try:
                rows = await self._history(principal, run.thread_id)
                history = render_history(rows)
                calls, row_ids, orphaned = _resumable_calls(
                    history.messages,
                    await self._tool_calls.list_by_run(principal, run_id),
                    registry,
                )
                tools = await self.run_tools(
                    principal,
                    run.thread_id,
                    run_id,
                    snapshot,
                    registry,
                    builder.params.permission_mode,
                    resumed_calls=row_ids,
                )
                spec = RunSpec(
                    identity=RunTarget(
                        principal=principal, thread_id=run.thread_id, run_id=run_id
                    ),
                    deps=LoopDeps(
                        runs=self._runs,
                        messages=self._messages,
                        usage=self._usage,
                        context=builder,
                        model=lease.client,
                        events=recorder,
                        tools=tools,
                        clock=self._clock,
                        # The watermark is the last row this history already contains, not 0.
                        # A note written while no task held this run is a row, so `render_
                        # history` has just put it in front of the model; starting the queue
                        # from scratch would inject the same note a second time at the first
                        # boundary and the model would read it as the user repeating herself
                        # mid-run. This is the one line where T8.6's "notes are rows" choice
                        # pays for itself: the rebuild needs no knowledge of which rows were
                        # notes.
                        steers=SteerQueue(
                            self._messages,
                            principal,
                            run_id,
                            watermark=rows[-1].seq if rows else 0,
                        ),
                    ),
                    history=history.messages,
                    resume=ResumePoint(
                        calls=calls,
                        # The notes this rebuild just rendered (their `seq` is at or below the
                        # queue's watermark, so `take()` will never report them). Naming them is
                        # what keeps the panel from showing "queued" forever for a sentence the
                        # model has already been sent — and it is a *report*: nothing here
                        # appends, the content is in `history.messages` already.
                        adopted_steers=_adopted_steers(rows, run_id),
                    ),
                )
                try:
                    handle = await self._runner.start(spec)
                except (
                    Exception
                ) as exc:  # deliberately blind: same rule as submit step 10
                    _logger.error(
                        "a resumed run could not be started",
                        exc_info=exc,
                        extra={
                            "run_id": run_id,
                            "thread_id": run.thread_id,
                            "error_type": type(exc).__name__,
                        },
                    )
                    await self.close_out(recorder, lease)
                    await self.retire_run(
                        principal,
                        run,
                        RunOutcome.FAILED,
                        INTERNAL_ERROR,
                        why="start refused",
                    )
                    return ResumedRun(
                        run_id, run.thread_id, started=False, reason="start_refused"
                    )
            except BaseException:
                # Same rule as submit's outermost handler: a row that exists without a
                # task is a lie a later reader trusts, so it is retired, the borrowed
                # pieces are returned, and the exception keeps travelling — it is the
                # evidence, and the next boot's sweep is only the backstop.
                await self.close_out(recorder, lease)
                await self.retire_run(
                    principal,
                    run,
                    RunOutcome.FAILED,
                    INTERNAL_ERROR,
                    why="resume failed",
                )
                raise
            self.release_with_run(handle, lease, recorder)
            return ResumedRun(
                run_id,
                run.thread_id,
                started=True,
                reason=None,
                resumed_calls=len(calls),
                unattributed=orphaned,
                handle=handle,
            )

    # —— pieces ——

    def subagent_channel(
        self,
        principal: Principal,
        thread_id: str,
        run_id: str,
        snapshot: ConfigSnapshot,
        registry: ToolRegistry,
    ) -> SubagentSpawner:
        """The ``task`` channel of one run (T10.2), built beside its dispatcher.

        Here rather than at :meth:`submit`, because the channel needs the two facts that only
        exist once a run is being wired — its own registry (a child's is *narrowed*, so the
        channel must hold that one for its own children) and its resolved mode — and because
        the same reason makes it unconditional: a run whose snapshot defines no subagent gets a
        channel that refuses by name, which is the answer the model should read, not a tool
        that quietly disappears from a catalog the generation already enabled.

        The object is per run and holds no state beyond the children-in-flight count, so
        nothing here needs a lock, a registry, or a cleanup step: when the run's task ends, its
        counter becomes unreachable and dies with it.
        """
        return SubagentSpawner(
            assembler=self,
            runner=self._runner,
            hub=self._hub,
            runs=self._runs,
            threads=self._threads,
            messages=self._messages,
            usage=self._usage,
            # T10.3: the parked-child question, answered from the rows rather than a timer.
            interrupts=self._interrupts,
            clients=self._clients,
            principal=principal,
            thread_id=thread_id,
            run_id=run_id,
            snapshot=snapshot,
            registry=registry,
            clock=self._clock,
        )

    async def run_tools(
        self,
        principal: Principal,
        thread_id: str,
        run_id: str,
        snapshot: ConfigSnapshot,
        registry: ToolRegistry | None,
        mode: PermissionMode,
        resumed_calls: Mapping[str, int] | None = None,
        *,
        subagent: bool = False,
    ) -> ToolDispatcher | None:
        """This run's tool runner, or ``None`` when the build has no tool wiring.

        ``subagent`` (T10.2, changed by T10.3) is a child's dispatcher, and it differs from
        a user's in exactly two wiring decisions, both about who is being asked:

        * **approvals are wired, but cannot be remembered.** A child's ``ask`` parks on a
          real interrupt row so the same user answers it in the same conversation — that is
          the surfacing T10.2 deliberately left undone. ``remembered_approvals=False``
          strips the ``session`` offer from the row, because a session grant is keyed
          ``(user, thread, generation)``: a yes given for a delegated sub-task would widen
          the parent and every later run of the thread (§9 T10.3's "子被批时悄悄改写父").
        * **``questions`` and ``plans`` stay unwired.** A child answers; it does not converse
          (:mod:`app.agent.spawn`'s principle), so ``ask_user`` keeps its readable terminal
          refusal — the child's channel to a human is its report to the parent. And the plan
          channel is the *only* sanctioned writer of the thread's mode override, so leaving
          it off is what makes "a subagent cannot change the conversation's approval posture"
          structural rather than a convention about prompts.

        It is a flag on the shared recipe rather than a second recipe because everything else
        must stay identical — same gate construction from the run's snapshot and mode, same
        workspace, same ``tool_call`` rows, same registry policy — and the two failure modes
        of duplicating that are exactly the ones this file exists to prevent (a call nobody
        can account for, and a gate that disagrees with the prompt). The delegation channel
        itself is *not* dropped: a definition that asked for ``task`` gets its own spawner,
        and that is what ``MAX_SPAWN_DEPTH`` bounds.

        **Public by design since T10.2**: it is the single recipe for "what a run's dispatcher
        is" (registry, workspace, permission gate, channels), and a child run assembled by
        :mod:`app.agent.spawn` must be wired by the same code as a user's run — two recipes
        would drift on exactly the fields that decide whether a call is audited. That is also
        why the spawn channel is built *here* rather than passed in: whichever run is being
        wired gets its own, so nesting is this recipe applied one level down rather than a
        second path that could forget a piece.

        Built per run and holding the run's snapshot: a ``SIGHUP`` between now and the
        first tool call changes nothing the model was already told, which is the whole
        point of invariant #6 applied one layer below the prompt. The permission gate
        is built from the same two inputs the run was promised (snapshot + resolved
        mode), so the engine cannot disagree with the prompt's mode sentence (T4.3's
        MODE_NOTES), plus the process's grant store (T7.4) — which outlives the run
        but is keyed by the run's snapshot generation, so a reload still cannot leak
        an approval into a generation that did not mint it. **The mode store (T8.4) is
        injected beside it and reads the same way**: ``mode`` is the birth value (already
        override-resolved by :meth:`_context`), while the gate re-reads the thread per call
        — so the two objects built here, this dispatcher's gate and the builder's
        ``mode_source``, consult one memory and cannot drift apart. The factory seam (T7.3)
        lets a test substitute an ungated or scripted gate without editing
        production behavior; a substituted gate has no store unless its factory
        builds one.

        The workspace directory is created here, on a thread, because it is the first
        moment in the request that is allowed to have a side effect (see step 9b's
        note in :meth:`submit`). ``ensure=True`` rather than a computed path: the
        container bind-mounts this directory (ADR-006), and a missing source is a
        docker error the model cannot read rather than an empty workspace.
        """
        if registry is None or not self._tools_ready:
            return None
        assert self._tool_calls is not None and self._data_dir is not None
        workspace = await asyncio.to_thread(
            WorkspacePaths.for_user, self._data_dir, principal.user_id
        )
        gate = (
            self._gate_factory(snapshot, mode)
            if self._gate_factory is not None
            else PermissionEngine(
                snapshot=snapshot,
                mode=mode,
                grants=self._grants,
                # T8.4: the same store the resolve endpoint writes, so a plan approval that
                # landed mid-run changes what the *next* call in this run is allowed to do —
                # which is the whole product ("批准后写工具解禁"), not a side effect of it.
                # A substituted gate (the test seam) has no store unless its factory builds
                # one, exactly as it has no grant store unless it asks for one.
                thread_modes=self._thread_modes,
            )
        )
        return ToolDispatcher(
            principal=principal,
            thread_id=thread_id,
            run_id=run_id,
            registry=registry,
            tool_calls=self._tool_calls,
            artifacts=self._artifacts,
            workspace=workspace,
            snapshot=snapshot,
            sandbox=self._sandbox,
            clock=self._clock,
            gate=gate,
            # T10.3: a child's ask reaches the same human, on the same thread, through the
            # same channel — but its answer is worth one call. ``questions`` and ``plans``
            # stay unwired (a child reports back instead of conversing, and the plan channel
            # is the only writer of the thread's mode override), so those two keep T10.2's
            # readable terminal refusal.
            approvals=self._approvals,
            questions=None if subagent else self._questions,
            plans=None if subagent else self._plans,
            remembered_approvals=not subagent,
            # T10.2: whichever run is wired here gets its own delegation channel, holding
            # *this* run's registry so a child's child inherits the narrowed surface rather
            # than climbing back to what its parent was refused.
            subagents=self.subagent_channel(
                principal, thread_id, run_id, snapshot, registry
            ),
            resumed_calls=resumed_calls,
        )

    def child_context(
        self,
        snapshot: ConfigSnapshot,
        thread: Thread,
        *,
        model: str,
        permission_mode: str,
        persona: str,
        tools: Sequence[Any] = (),
    ) -> ContextBuilder:
        """One subagent's builder (T10.2) — the same resolution, different authorities.

        Beside :meth:`_context` rather than a parameterisation of it, because the two answer
        the question *"what was this run promised?"* with different sources and collapsing them
        would hide which one moved: a user's run takes its model, scalars and mode from the
        **thread row**, while a child takes them from its **definition**
        (:func:`app.subagents.index.resolve_agent`) and its persona from that file's body
        instead of the code constant. What is *shared* is everything that must not be
        reinvented per entry point — the skill index projection, the thread's live-mode clamp
        (so a conversation switched into ``plan`` cannot be written through by a subagent), the
        snapshot's scalars, and the one ``ContextError`` → ``InvalidRequestError`` translation
        in :func:`build_context`.

        ``temperature`` is not a parameter: §5 gives a definition no temperature, so the
        generation's value is the child's value, and inventing a per-agent knob would be
        asking for a config field nothing writes.
        """
        return build_context(
            snapshot,
            model=model,
            temperature=None,
            permission_mode=self._birth_mode(snapshot, thread, permission_mode),
            tools=tools,
            skills=skill_briefs(snapshot),
            # The same index the parent sees, not an empty one: a definition that *did* ask for
            # ``task`` gets a catalog that carries it, and then it needs names to call — the
            # section's own gate (``app.agent.context._agents_text``) drops it for every child
            # whose narrowed catalog does not, which is the ordinary case and leaves a note.
            agents=agent_briefs(snapshot),
            persona=persona,
            mode_source=self._mode_source(snapshot, thread),
        )

    def _context(
        self,
        snapshot: ConfigSnapshot,
        thread: Thread,
        *,
        tools: Sequence[Any] = (),
    ) -> ContextBuilder:
        """The thread's parameters resolved against this snapshot — see
        :func:`build_context`, the single place that translation happens for both
        ``POST /threads`` and this path.

        ``tools`` is the run's projected catalog (T6.8: :meth:`ToolRegistry.catalog`),
        not a constructor-time list: the set of tools a generation offers is a property
        of that generation, and :class:`ContextBuilder` gates it again against the
        snapshot's allowlist because a *thread* can be older than the config.
        ``POST /threads`` passes nothing because it only asks the builder whether the
        model and mode are allowed.

        T8.4 makes this the one place a thread's mode is decided for a run, twice over: the
        **birth** value (so ``run.started``, ``params_json`` and the gate all start from it)
        and the **per-turn source** (so the prompt cannot fall behind a switch the same run
        is enforcing). Both go through the clamp in :mod:`app.permissions.thread_modes`, so
        an override that this snapshot stopped offering is invisible here *and* to the gate —
        one refusal, two readers, no way for the prompt to describe a mode nothing enforces.
        """
        return build_context(
            snapshot,
            model=thread.model,
            temperature=thread.temperature,
            permission_mode=self._birth_mode(snapshot, thread, thread.permission_mode),
            tools=tools,
            skills=skill_briefs(snapshot),
            agents=agent_briefs(snapshot),
            mode_source=self._mode_source(snapshot, thread),
        )

    def _birth_mode(
        self, snapshot: ConfigSnapshot, thread: Thread, fallback: str
    ) -> str:
        """The mode a run starts under: the thread's live override, else ``fallback``.

        One method because there are now two callers with different fallbacks — a user's run
        takes the thread row, a subagent takes what
        :func:`app.subagents.index.resolve_agent` inherited — and the *override* rule must not
        be written twice: it is the same clamp the gate and the prompt read per turn
        (:func:`app.permissions.thread_modes.enforceable_mode`), and a version drift between
        the two callers would give a child a birth mode nothing enforces.
        """
        override = enforceable_mode(
            self._thread_modes,
            snapshot=snapshot,
            # ``str`` because Principal/Thread carry UUIDs and the store's key is canonical
            # text (the grants lookup does the same). A thread's override belongs to its
            # owner alone: ``thread.user_id`` is why a foreign row cannot be switched.
            user_id=str(thread.user_id),
            thread_id=thread.id,
        )
        return fallback if override is None else override.value

    def _mode_source(
        self, snapshot: ConfigSnapshot, thread: Thread
    ) -> Callable[[PermissionMode], PermissionMode]:
        """The builder's per-turn read (T8.4). A method rather than a lambda at the call
        site because the same three identity arguments are used twice in this class, and a
        closure that got one of them wrong would switch *another thread's* mode into this
        run's prompt — a bug no type checker sees."""

        def source(birth: PermissionMode) -> PermissionMode:
            return resolve_thread_mode(
                self._thread_modes,
                snapshot=snapshot,
                user_id=str(thread.user_id),
                thread_id=thread.id,
                fallback=birth,
            )

        return source

    async def _opening_image_decisions(
        self,
        principal: Principal,
        message_id: str,
        attachment_rows: Sequence[AttachmentRecord],
        *,
        model: str,
        snapshot: ConfigSnapshot,
    ) -> dict[str, tuple[ImageDecision, ...]]:
        """Which image attachments of the opening message enter the model's
        image modality (T14.7/ADR-016) — decided here, rendered in
        :mod:`app.agent.context`.

        The assembly owns the decision because every input is an
        assembly-side fact: the run's resolved model against the snapshot
        generation it was born on (capability gate + cap, invariant #6), the
        upload order (``(created_at, id)`` — ADR-016's "最先上传", which is
        NOT the message's part order), and the bytes themselves (this is the
        only layer allowed I/O; context.py is zero-I/O by AST guard).

        Keyed by message id whenever the message carries ANY attachment — an
        empty decision tuple still flips the renderer into manifest mode,
        because a non-vision deployment still owes the model the 清点段.
        Reads are best-effort by design: unreadable, vanished or grown-past-
        cap bytes degrade to a ``read_failed`` decision and a text reference
        — an attachment never fails a run.
        """
        if not attachment_rows:
            return {}
        image_rows = [
            rec for rec in attachment_rows if rec.media_type.startswith("image/")
        ]
        if not image_rows:
            return {message_id: ()}
        gated = model in snapshot.settings.provider.image_models
        cap = snapshot.settings.attachments.max_images_per_message
        max_bytes = snapshot.settings.attachments.max_file_bytes
        # Selection order is upload order; placement in the rendered message
        # follows the part order — two orders, two owners, both pinned.
        ranked = sorted(image_rows, key=lambda rec: (rec.created_at, rec.id))
        chosen = {rec.id for rec in ranked[:cap]} if gated else frozenset()
        paths = (
            WorkspacePaths.for_user(self._data_dir, principal.user_id)
            if self._data_dir is not None
            else None
        )
        decisions: list[ImageDecision] = []
        for rec in image_rows:
            if not gated:
                decisions.append(ImageDecision(rec.id, reason=IMAGE_SKIP_NOT_VISION))
            elif rec.id not in chosen:
                decisions.append(ImageDecision(rec.id, reason=IMAGE_SKIP_OVER_CAP))
            else:
                part = self._read_image_part(paths, rec, max_bytes)
                decisions.append(
                    ImageDecision(rec.id, part=part)
                    if part is not None
                    else ImageDecision(rec.id, reason=IMAGE_SKIP_READ_FAILED)
                )
        return {message_id: tuple(decisions)}

    def _read_image_part(
        self,
        paths: WorkspacePaths | None,
        rec: AttachmentRecord,
        max_bytes: int,
    ) -> ModelImagePart | None:
        """Bytes → :class:`ModelImagePart`, or ``None`` (reason in the log).

        The size re-check against the upload-time row matters because the
        workspace is mutable (ADR-016): a file grown past the upload cap
        between staging and sending is not a file this deployment agreed to
        base64 into a provider request.
        """
        if paths is None:
            _logger.warning("attachment %s: no data_dir wired, image skipped", rec.id)
            return None
        try:
            target = paths.resolve(rec.workdir_path)
            if not target.is_file():
                raise FileNotFoundError(rec.workdir_path)
            data = target.read_bytes()
        except (OSError, ValueError) as exc:
            # ValueError covers WorkspacePathError (its base): a recorded path
            # that no longer resolves is the same fact as a missing file.
            _logger.warning("attachment %s unreadable: %s", rec.id, exc)
            return None
        if len(data) > max_bytes:
            _logger.warning(
                "attachment %s grew past the upload cap (%d > %d), image skipped",
                rec.id,
                len(data),
                max_bytes,
            )
            return None
        return ModelImagePart(
            data_base64=base64.b64encode(data).decode("ascii"),
            media_type=rec.media_type,
        )

    async def _history(self, principal: Principal, thread_id: str) -> list[Message]:
        """Every message row of the thread, paged forward.

        No window, no truncation, no summarising: context compaction is T13.x, and
        until it exists the honest behaviour at the bound is to refuse rather than
        to feed the model a silently incomplete conversation (which reads as the
        user forgetting what they said).
        """
        rows: list[Message] = []
        after_seq = 0
        for _ in range(MAX_HISTORY_PAGES):
            page = await self._messages.list(
                principal,
                thread_id,
                after_seq=after_seq,
                limit=HISTORY_PAGE,
                # T10.2: a subagent's turns are the thread's record but not the thread's
                # conversation. What the model is *told* is the history of runs the user
                # started; what ``GET /threads/{id}/messages`` returns stays whole, because a
                # row that exists and cannot be read is a fact the trace lost. The rule lives
                # here, on the one read every entry point shares (``submit``, ``resume``), so
                # there is no caller left to remember it.
                root_runs_only=True,
            )
            if not page:
                return rows
            rows.extend(page)
            after_seq = page[-1].seq
            if len(page) < HISTORY_PAGE:
                return rows
        raise InvalidRequestError(
            "thread history is too long for this build",
            details={
                "field": "messages",
                "rows_read": len(rows),
                "lands_with": "T13.x context compaction",
            },
        )

    async def retire_run(
        self,
        principal: Principal,
        run: Run,
        status: RunOutcome,
        error_code: str,
        *,
        why: str,
    ) -> None:
        """Record a terminal state for a run this process never started.

        Best-effort, and never allowed to replace the caller's exception: the row
        being recorded is the point (a ``pending`` row nobody supervises is the
        failure :mod:`app.agent.runner` exists to prevent), and if even that fails
        the next boot's reclaim is the backstop. ``why`` goes to the log only — the
        durable facts are ``error_code`` and the event's ``terminal_by``.
        """
        identity = RunTarget(
            principal=principal, thread_id=run.thread_id, run_id=run.id
        )
        try:
            report = await self._runner.retire(
                identity, status=status, error_code=error_code
            )
            if not report.recorded:
                _logger.warning(
                    "a run row could not be recorded as terminal during assembly",
                    extra={
                        "run_id": run.id,
                        "error_code": error_code,
                        "reason": why,
                    },
                )
        except Exception as exc:  # deliberately blind: see the docstring
            _logger.warning(
                "a run row could not be retired during assembly",
                exc_info=exc,
                extra={
                    "run_id": run.id,
                    "error_type": type(exc).__name__,
                    "reason": why,
                },
            )

    async def _best_effort(self, awaitable: Any, what: str) -> None:
        """Run something that must not be able to change the answer already decided.

        Same rule as the loop's ``_best_effort`` and T5.1's terminal publish: a
        bookkeeping write that fails after the outcome is settled is a log line, not a
        reason to fail the request.
        """
        try:
            await awaitable
        except Exception as exc:  # deliberately blind: the outcome is already recorded
            _logger.warning(
                "%s could not be written",
                what,
                exc_info=exc,
                extra={"error_type": type(exc).__name__},
            )

    async def close_out(self, recorder: Any, lease: ClientLease) -> None:
        """Release the lease and drain the recorder (T5.1's abandoned-run path)."""
        lease.release()
        try:
            await recorder.aclose()
        except Exception as exc:  # deliberately blind: teardown of a failed submit
            _logger.warning(
                "a recorder could not be closed during assembly",
                exc_info=exc,
                extra={"error_type": type(exc).__name__},
            )

    def release_with_run(
        self, handle: RunHandle, lease: ClientLease, recorder: Any
    ) -> None:
        """Release the client and the recorder when the run's task ends.

        A done-callback, not an await: §7 says the endpoint answers 202 without
        waiting for the run, so nothing here may extend the request. The callback
        does not touch the run's outcome (T4.5 owns that) — it only returns the
        borrowed resources, and a second callback from the runner's own sweep is
        harmless because both :meth:`ClientLease.release` and
        :meth:`app.agent.sse.RunRecorder.aclose` are idempotent.
        """

        def _done(_task: asyncio.Task[Any] | None) -> None:
            lease.release()
            close: Callable[[], Awaitable[None]] = recorder.aclose
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:  # pragma: no cover - callbacks run on a live loop
                return
            task = loop.create_task(self._safe_aclose(close), name="run-cleanup")
            self._cleanup_tasks.add(task)
            task.add_done_callback(self._cleanup_tasks.discard)

        task = handle.task
        if task is None:  # pragma: no cover - start() always attaches a task
            _done(None)
            return
        task.add_done_callback(_done)

    async def _safe_aclose(self, close: Callable[[], Awaitable[None]]) -> None:
        try:
            await close()
        except Exception as exc:  # deliberately blind: cleanup after a run ended
            _logger.warning(
                "a run's recorder could not be closed",
                exc_info=exc,
                extra={"error_type": type(exc).__name__},
            )

    async def settle(self) -> None:
        """Await the cleanup tasks a finished run spawned (shutdown calls it, so a
        recorder's final flush is not racing the DB close)."""
        await asyncio.sleep(0)  # let the run task's done-callbacks create their tasks
        while self._cleanup_tasks:
            batch = list(self._cleanup_tasks)
            await asyncio.gather(*batch, return_exceptions=True)
            self._cleanup_tasks.difference_update(batch)


__all__ = [
    "DUPLICATE_CLIENT_MSG",
    "HISTORY_PAGE",
    "MAX_CLIENT_MSG_ID_CHARS",
    "MAX_CONTENT_CHARS",
    "MAX_HISTORY_PAGES",
    "NOT_RESUMABLE",
    "ClientFactory",
    "ClientLease",
    "ProviderClients",
    "ResumedRun",
    "RunAssembler",
    "SteeredRun",
    "SubmittedRun",
    "agent_briefs",
    "build_context",
    "skill_briefs",
]
