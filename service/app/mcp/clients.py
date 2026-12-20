"""The MCP connection manager: lifecycle, in-memory catalog, backoff (T11.2, ADR-007).

One owner task per connectable server in the plan, each running a
connect → ``initialize`` → ``tools/list`` → park (idle, **sends nothing**) →
backoff → reconnect loop, where the park ends either because stop was
requested or because a *call* reported the session dead. Everything this
module caches — sessions and tool catalogs — lives **only in memory**:
ADR-007 deleted ``mcp_server``/``mcp_tool`` tables,
so a restart re-derives the whole picture from ``config/mcp.yaml`` by
reconnecting. What a restart does NOT re-derive is this module's health
history: a server that was degraded at shutdown is simply retried at boot.

Contract highlights:

- **a broken server never blocks anybody**: ``start()`` returns once every
  entry has had its FIRST attempt settle (success or failure); the handshake
  and every request of an attempt are bounded by the entry's own
  ``connect_timeout_s`` through the SDK's session read timeout (the same
  budget, enforced where a stalled pipe cannot defeat it), and failures
  settle into ``DEGRADED`` with exponential backoff (:attr:`MCPClients.backoff_base_s`
  doubling to ``backoff_cap_s``, reset on the next success). A deployment
  with a dead roster boots and serves; the status surface (T11.5) shows
  which servers are missing and why.
- **degradation is reported as config findings**: a failed server also
  appears in :meth:`MCPClients.findings` as a warning-level
  :class:`~app.config.issue.ConfigIssue` naming ``config/mcp.yaml`` —
  same vocabulary as the loader's own issues, because "this generation is
  weaker than its files claim" is a config-vs-reality fact (§12's plan for
  "failed servers degrade to disabled and write ConfigIssue/report").
- **secrets are unpacked at the transport boundary and nowhere else**:
  ``MCPServerPlan.env``/``headers`` are ``SecretStr`` (T11.1), and only
  :func:`_sdk_client` reads their values — into the child's environment or
  the httpx client. Status objects, findings and log lines carry names,
  counts and error strings, never argv/env/header contents (§7's redaction
  rule for ``GET /mcp/status`` is why the status type has no such fields at
  all).
- **``Client`` is one-shot, so reconnects build a new one** — the SDK facade
  owns transport entry/exit and the handshake (mode ``auto`` negotiates the
  2026 discovery path or legacy ``initialize``); we add only the timeout
  budget, the park, and the backoff.
- **an idle connection produces no traffic** (r3.106, replacing the interval
  ping): liveness is **demand-driven** — the call that hits a dead session
  reports it, :meth:`MCPClients.call_tool` drops the session into
  ``DEGRADED`` and wakes the owner task, and the backoff machinery reconnects
  within its base delay. Two independent reasons, both portable: the ping
  verb is *removed* as of the 2026-07-28 spec revision (it survives only
  under ``mode="legacy"``, which is a deliberate choice elsewhere in this
  module), and a fixed-interval probe against a paid remote endpoint is
  request volume unrelated to demand — with the old 15s default a rostered
  remote server cost ~5.8k requests per idle day. The accepted cost of the
  change: the FIRST call after a session died while idle fails (the model
  sees one tool error, the retry lands on the fresh session), and a
  half-open transport can stall that one call up to the entry's
  ``connect_timeout_s`` rather than being caught on a timer.
- **stop is cooperative, never a cancel**: entries hold an ``asyncio.Event``
  set by :meth:`stop`/reconcile; the owner task unwinds through its normal
  ``finally`` (closing the SDK client, which terminates a stdio child's
  process tree). Only a task that overshoots ``close_grace_s`` gets
  cancelled, and that is logged — a hung child is the deployment's problem
  to see, not this loop's to hide.
- **reload reconciles by plan equality** (:meth:`MCPClients.reconcile`, an
  ``SighupReloader`` after-hook): unchanged servers keep their live session
  and catalog (a SIGHUP that touched ``settings.yaml`` must not drop every
  MCP connection), changed/removed/disabled entries are stopped, added ones
  started. The unchanged-connection rule is the MCP analogue of invariant #6:
  a generation's connections belong to the generation that opened them, and
  only a plan that actually changed justifies re-opening them.

Not here: tool bridging, permission mapping, result normalization — that is
``bridge.py`` (T11.3), which consumes :meth:`tools` and :meth:`client`.
Elicitation callbacks (T11.4) arrive through the ``on_client_request``
hook passed to :func:`_sdk_client`.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Final, Protocol, Self

import httpx2
from mcp import Client, StdioServerParameters, types
from mcp.client.streamable_http import streamable_http_client

from app.config.issue import ConfigIssue
from app.config.schema import MCPTransport
from app.core.clock import get_clock
from app.mcp.config import MCPPlan, MCPPlanError, MCPServerPlan, build_mcp_plan

__all__ = [
    "MCPClients",
    "MCPServerHealth",
    "MCPServerStatus",
]

log: Final = logging.getLogger(__name__)


class MCPServerHealth(StrEnum):
    """Lifecycle of one rostered server, as the status surface reports it."""

    #: started, first attempt not settled yet
    CONNECTING = "connecting"
    #: live session + catalog present
    CONNECTED = "connected"
    #: last attempt failed; retries continue in the background
    DEGRADED = "degraded"
    #: roster says ``enabled: false`` — no task was ever started
    DISABLED = "disabled"


@dataclass(frozen=True)
class MCPServerStatus:
    """Redaction-safe by construction: names, health, counts — no command,
    no argv, no env or header NAMES or values, no exception objects that a
    consumer could str() into a URL (§7). ``last_error`` is a bounded,
    sanitized text prepared here, not the raw exception."""

    name: str
    health: MCPServerHealth
    tool_count: int
    attempts: int
    last_error: str | None
    connected_at: datetime | None


class _SnapshotLike(Protocol):
    """The two attributes of ``ConfigStore`` this manager reads; the real
    store satisfies it, tests hand in a stub."""

    @property
    def current(self) -> Any: ...


class ElicitationHook(Protocol):
    """The seam :mod:`app.mcp.elicitation` fulfils (T11.4).

    ``callback_for`` is the session-task side (registered on each Client);
    ``drive`` is the run-task side (the bridge's call goes through it when
    the deployment wired the channel). Structural on purpose: clients.py
    must not import the HITL graph, and the hook must not import this one.
    """

    def callback_for(self, server: str) -> Any: ...
    async def drive(
        self, server: str, run: Any, invoke: Callable[[], Awaitable[Any]]
    ) -> Any: ...


class ClientLike(Protocol):
    """The subset of ``mcp.Client`` the owner loop touches.

    ``__aexit__`` is spelled with named parameters on purpose: a
    ``*exc: Any`` star-signature demands a callable that accepts ARBITRARY
    positional counts, which the SDK's three-parameter method structurally
    is not — the protocol must describe the call site, not exceed it.
    """

    async def __aenter__(self) -> Self: ...
    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: object,
    ) -> object: ...
    async def list_tools(self) -> types.ListToolsResult: ...
    #: T11.3's consumption point: the bridge calls tools through the same
    #: object the owner loop parks on. ``raise_exceptions=False`` (the SDK
    #: default we inherit) means a tool-level failure arrives as a result
    #: with ``isError`` set, not as an exception — so an exception here is
    #: transport/session death, exactly the signal the park waits on
    #: (:meth:`MCPClients.call_tool` turns it into ``entry.fault``).
    async def call_tool(
        self, name: str, arguments: dict[str, Any] | None = None
    ) -> Any: ...


#: Factory signature the owner loop uses to obtain a not-yet-entered client.
#: Tests inject fakes; production wraps :func:`_sdk_client`.
ClientFactory = Callable[[MCPServerPlan], ClientLike]


@dataclass
class _Entry:
    """Mutable per-server bookkeeping; only the owner task and the manager's
    loop-thread methods touch it (one event loop, no locks — ADR-014)."""

    spec: MCPServerPlan
    stop: asyncio.Event
    ready: asyncio.Event  # set when the FIRST attempt settles either way
    #: a CALL reported this attempt's session dead: the park ends, the owner
    #: loop closes and reconnects (r3.106 — this is what the interval ping
    #: used to discover on a timer, at the cost of permanent background
    #: traffic). Set by :meth:`MCPClients.call_tool`, cleared by ``_own``.
    fault: asyncio.Event
    task: asyncio.Task[None] | None = None
    health: MCPServerHealth = MCPServerHealth.CONNECTING
    tools: tuple[types.Tool, ...] = ()
    client: ClientLike | None = None
    last_error: str | None = None
    attempts: int = 0
    connected_at: datetime | None = None


def _sanitize_error(exc: BaseException) -> str:
    """One-line, length-bounded failure text safe for status/findings.

    Exception messages can carry URLs or argv (the SDK's transport errors
    quote endpoints). The operator needs the *kind* of failure, and the log
    line (which this string also feeds) keeps the exception type — the
    redaction rule that matters (§7) is that this string must never contain
    the values from the plan, so any token resembling a URL query or a
    secrets-ish assignment is dropped.
    """
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        # anyio's teardown wraps the real failure in task-group layers; the
        # operator's question is "why", which lives at the first leaf.
        exc = exc.exceptions[0]
    text = f"{type(exc).__name__}: {exc}"
    if "://" in text:  # endpoint might embed credentials
        text = f"{type(exc).__name__} (endpoint details omitted)"
    return text[:300]


@asynccontextmanager
async def _http_transport(url: str, headers: Mapping[str, str]):
    """Streamable-HTTP transport owning its httpx client (per attempt).

    The SDK's ``streamable_http_client`` takes a caller-owned ``http_client``
    but does not close it — and our headers ARE the auth material, so each
    attempt builds a fresh client and closes it with the transport.
    """
    async with (
        httpx2.AsyncClient(headers=dict(headers)) as http,
        streamable_http_client(url, http_client=http) as (read_stream, write_stream),
    ):
        yield read_stream, write_stream


def _sdk_client(
    spec: MCPServerPlan,
    *,
    read_timeout_s: float,
    elicitation: Any | None = None,
) -> Client:
    """Build the SDK facade for ONE attempt (it is not re-enterable).

    ``mode="legacy"`` is a decision, not a default left standing: M11 is
    written against the classic lifecycle (ADR-007 names initialize /
    tools·list / tools·call / elicitation / sampling), and only the legacy
    handshake is bounded by ``read_timeout_seconds`` — ``auto`` negotiation
    adds an unbounded-by-our-budget discover probe in front of it. A modern
    server answers ``initialize`` regardless; the discovery-era features are
    simply not this bridge's protocol.

    This is the single place plan secrets are unpacked: ``env`` merges over
    the SDK's minimal default environment (PATH, HOME...), ``headers`` ride
    the per-attempt httpx client. The server's stdio stderr goes to our
    stderr, where the process manager collects it — routing child chatter
    into our JSON log is a T11.5-adjacent decision with its own volume
    problem; nothing decides silently here.
    """
    kwargs: dict[str, Any] = {"read_timeout_seconds": read_timeout_s, "mode": "legacy"}
    if elicitation is not None:
        # a non-default callback is what makes the SDK ADVERTISE the
        # elicitation capability at handshake — without it, capability-aware
        # servers never even ask (T11.4's half of ADR-007's lifecycle list).
        kwargs["elicitation_callback"] = elicitation
    if spec.transport is MCPTransport.STDIO:
        params = StdioServerParameters(
            command=spec.command or "",
            args=list(spec.args),
            env={k: v.get_secret_value() for k, v in spec.env.items()} or None,
            cwd=str(spec.cwd) if spec.cwd is not None else None,
        )
        return Client(params, **kwargs)
    headers = {k: v.get_secret_value() for k, v in spec.headers.items()}
    transport = _http_transport(spec.url or "", headers)
    return Client(transport, **kwargs)


class MCPClients:
    """The process's MCP connections: one manager, one owner task per server.

    ``store`` is read at :meth:`start` and on every accepted reload
    (:meth:`reconcile` — register it via ``SighupReloader.add_after_reload``
    before ``install()``, same ordering rule as the sandbox wire); the
    plan-to-SDK mapping and the retry machinery live entirely here so T11.3's
    bridge sees only ``tools(name)``/``client(name)``.
    """

    def __init__(
        self,
        store: _SnapshotLike,
        *,
        repo_root: Path,
        config_dir: Path,
        client_factory: ClientFactory | None = None,
        elicitations: ElicitationHook | None = None,
        backoff_base_s: float = 1.0,
        backoff_cap_s: float = 60.0,
        close_grace_s: float = 5.0,
    ) -> None:
        self._store = store
        self._repo_root = repo_root
        self._config_dir = config_dir
        self._elicitations = elicitations
        self._client_factory: ClientFactory = client_factory or (
            # request timeout rides the entry's own connect budget: it bounds
            # the slow case no probe can see (a transport that neither answers
            # nor errors), while a dead stdio pipe fails much sooner on EOF —
            # the connect budget is the honest size for handshake and call
            # alike, and it is the one number the operator already tuned.
            lambda spec: _sdk_client(
                spec,
                read_timeout_s=spec.connect_timeout_s,
                elicitation=(
                    None
                    if elicitations is None
                    else elicitations.callback_for(spec.name)
                ),
            )
        )
        self._backoff_base_s = backoff_base_s
        self._backoff_cap_s = backoff_cap_s
        self._close_grace_s = close_grace_s
        self._entries: dict[str, _Entry] = {}
        self._plan: MCPPlan | None = None
        self._plan_error: str | None = None
        self._started = False
        self._draining: list[asyncio.Task[None]] = []
        #: Bumped on every health transition. T11.3's registry cache keys on
        #: it: "which MCP tools exist" changed, and a per-generation registry
        #: must not answer from a stale catalog (invariant #6 says a RUN keeps
        #: its built registry; it says nothing about a NEW run reusing one).
        self._epoch = 0

    # ------------------------------------------------------------------
    # public surface
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """Build the plan from the live snapshot and settle one attempt each.

        Returns once every connectable entry's first attempt has settled
        (or its own connect timeout elapsed), so the first run of the
        process sees a real catalog or a real degradation — never a race.
        Never raises for server problems; a refused plan (T12 plugin
        sources) becomes findings, not a boot failure.
        """
        self._started = True
        self._plan_error = None
        try:
            plan = self._current_plan()
        except MCPPlanError as exc:
            self._plan = None
            self._plan_error = _sanitize_error(exc)
            log.error("MCP plan refused, no servers will connect: %s", exc)
            return
        self._plan = plan
        spawned = [self._spawn(spec) for spec in plan.connectable]
        await self._settle(spawned)

    async def stop(self) -> None:
        """Ask every entry to unwind, within ``close_grace_s`` each."""
        self._started = False
        entries = list(self._entries.values())
        for entry in entries:
            entry.stop.set()
        for entry in entries:
            if entry.task is None:
                continue
            try:
                await asyncio.wait_for(
                    asyncio.shield(entry.task), timeout=self._close_grace_s
                )
            except (TimeoutError, asyncio.CancelledError):
                log.warning(
                    "MCP owner task %s overshoot close grace; cancelling",
                    entry.spec.name,
                )
                entry.task.cancel()
                # the cancellation itself is the report; collect its result
                await asyncio.gather(entry.task, return_exceptions=True)
        self._entries = {}
        # transports of replaced entries during a reconcile that raced stop()
        for task in self._draining:
            if not task.done():
                task.cancel()
        self._draining = []
        # after stop there is no live view: an empty roster is the truth,
        # not a field of DISABLED ghosts (status() rebuilds from ``_plan``)
        self._plan = None

    async def reconcile(self, report: Any) -> None:
        """After-reload hook: re-derive the plan and diff against live entries.

        Unchanged entries (equal ``MCPServerPlan``) keep their session and
        catalog; changed/removed/disabled entries stop; new/enabled ones
        start. A refused plan keeps the current connections in force —
        the same "keep serving what you have" direction as every config door.
        """
        if not self._started or not getattr(report, "ok", True):
            return
        try:
            plan = self._current_plan()
        except MCPPlanError as exc:
            self._plan_error = _sanitize_error(exc)
            log.error("MCP plan refused on reload; keeping previous: %s", exc)
            return
        self._plan_error = None
        self._plan = plan

        replacements: list[tuple[str, MCPServerPlan]] = []  # (old_key, new_spec)
        to_stop: list[_Entry] = []
        for name, entry in list(self._entries.items()):
            spec = next((s for s in plan.servers if s.name == name), None)
            if spec is None or not spec.enabled:
                to_stop.append(entry)
            elif spec != entry.spec:
                replacements.append((name, spec))
                to_stop.append(entry)
        for entry in to_stop:
            entry.stop.set()
            self._entries.pop(entry.spec.name, None)
            self._epoch += 1
        for entry in to_stop:  # per-name stop BEFORE the replacement spawns
            if entry.task is not None:
                await self._await_quiet(entry)

        spawned: list[_Entry] = []
        for name, spec in replacements:
            spawned.append(self._spawn(spec))
        for spec in plan.connectable:
            if spec.name not in self._entries and all(
                spec.name != old for old, _ in replacements
            ):
                spawned.append(self._spawn(spec))
        await self._settle(spawned)

    def status(self) -> tuple[MCPServerStatus, ...]:
        """Plan-order view of every rostered server (disabled included)."""
        if self._plan is None:
            return ()  # a refused plan carries no parsed roster; findings() tells why
        out: list[MCPServerStatus] = []
        for spec in self._plan.servers:
            entry = self._entries.get(spec.name)
            if entry is None:
                out.append(
                    MCPServerStatus(
                        name=spec.name,
                        health=MCPServerHealth.DISABLED,
                        tool_count=0,
                        attempts=0,
                        last_error=None,
                        connected_at=None,
                    )
                )
                continue
            out.append(
                MCPServerStatus(
                    name=spec.name,
                    health=entry.health,
                    tool_count=len(entry.tools),
                    attempts=entry.attempts,
                    last_error=entry.last_error,
                    connected_at=entry.connected_at,
                )
            )
        return tuple(out)

    def tools(self, name: str) -> tuple[types.Tool, ...]:
        """The in-memory catalog of one connected server (empty otherwise)."""
        entry = self._entries.get(name)
        return entry.tools if entry is not None else ()

    async def call_tool(
        self,
        server: str,
        tool: str,
        arguments: dict[str, Any],
        *,
        run: Any = None,
    ) -> Any | None:
        """One tool call, through the elicitation rendezvous when wired.

        ``None`` means "no live session for that server right now" — the
        bridge turns it into an honest tool error. ``run`` is the caller's
        :class:`~app.mcp.elicitation.MCPCallContext`; only the rendezvous
        reads it, so it may stay ``None`` for callers that accept the
        unelicitated path.

        This is ALSO the liveness probe (r3.106): an exception is a
        transport/session failure, not a tool failure (tool failures come
        back as results), so it drops the session, marks the entry
        ``DEGRADED``, and wakes the owner task to reconnect — then the
        exception keeps propagating, because the bridge's contract is that
        the call is reported as failed rather than silently retried (see
        :meth:`_drop_session` for why retry is not safe here).
        """
        entry = self._entries.get(server)
        if (
            entry is None
            or entry.client is None
            or entry.health is not MCPServerHealth.CONNECTED
        ):
            return None
        client = entry.client
        try:
            if self._elicitations is None:
                return await client.call_tool(tool, arguments)
            return await self._elicitations.drive(
                server, run, lambda: client.call_tool(tool, arguments)
            )
        except Exception as exc:  # the re-raise is the point: no BLE001 wall
            # An exception here is transport/session death (a tool-level
            # failure is an ``isError`` result), so this is the demand-driven
            # half of liveness: record it, wake the owner task, and let the
            # caller's error propagate unchanged.
            self._drop_session(entry, client, exc)
            raise

    def client(self, name: str) -> ClientLike | None:
        """The live session facade for T11.3's bridge, or None."""
        entry = self._entries.get(name)
        if entry is None or entry.health is not MCPServerHealth.CONNECTED:
            return None
        return entry.client

    @property
    def epoch(self) -> int:
        """Monotonic count of catalog-affecting transitions (T11.3 cache key)."""
        return self._epoch

    def findings(self) -> tuple[ConfigIssue, ...]:
        """Warning-level findings for servers that are not what the files
        claim (degraded, or a refused plan). Collected, never raised;
        T11.5's status/report surface and the reload audit read these."""
        issues: list[ConfigIssue] = []
        plan = self._plan
        if self._plan_error is not None:
            issues.append(
                self._issue(
                    "",
                    f"MCP plan refused: {self._plan_error}",
                )
            )
            return tuple(issues)
        if plan is None:
            return ()
        for index, spec in enumerate(plan.servers):
            entry = self._entries.get(spec.name)
            if entry is not None and entry.health is MCPServerHealth.DEGRADED:
                issues.append(
                    self._issue(
                        f"servers[{index}]",
                        f"MCP server {spec.name!r} is degraded: "
                        f"{entry.last_error} (retries continue)",
                    )
                )
        return tuple(issues)

    # ------------------------------------------------------------------
    # internals
    # ------------------------------------------------------------------

    def _issue(self, path: str, message: str) -> ConfigIssue:
        source = "config/mcp.yaml"
        try:
            source = self._store.current.source_for("mcp.yaml")
        except (AttributeError, TypeError):  # stub stores may lack display names
            log.debug("MCP finding source fell back to config/mcp.yaml")
        return ConfigIssue.warning(source, path, message)

    def _current_plan(self) -> MCPPlan:
        mcp = self._store.current.mcp
        return build_mcp_plan(
            mcp, repo_root=self._repo_root, config_dir=self._config_dir
        )

    def _drop_session(
        self, entry: _Entry, client: ClientLike, exc: BaseException
    ) -> None:
        """Record a call-reported session death and ask for a fresh attempt.

        Guarded on identity: the exception may arrive AFTER the owner loop
        already replaced this client (a call in flight while the entry
        reconnected), and faulting the new session for the old one's failure
        would turn one dead pipe into a reconnect storm.

        No retry, on purpose: ``tools/call`` is not idempotent, and a session
        that died mid-call does not tell us whether the request reached the
        server — replaying could run a side effect twice. The caller's
        exception propagates to the bridge, which reports the failure to the
        model; the model's own retry lands on the reconnected session.
        """
        if entry.client is not client:
            return
        entry.client = None
        entry.tools = ()  # a stale catalog must not be advertised to new runs
        entry.health = MCPServerHealth.DEGRADED
        entry.last_error = _sanitize_error(exc)
        self._epoch += 1  # T11.3's cache key: this generation's tools changed
        entry.fault.set()
        log.warning(
            "MCP server %s session dropped by a failed call: %s (reconnecting)",
            entry.spec.name,
            entry.last_error,
        )

    def _spawn(self, spec: MCPServerPlan) -> _Entry:
        self._epoch += 1
        entry = _Entry(
            spec=spec,
            stop=asyncio.Event(),
            ready=asyncio.Event(),
            fault=asyncio.Event(),
        )
        self._entries[spec.name] = entry
        entry.task = asyncio.create_task(self._own(entry), name=f"mcp:{spec.name}")
        return entry

    async def _settle(self, entries: Sequence[_Entry]) -> None:
        """Wait for each entry's first attempt, bounded per entry."""
        if not entries:
            return

        async def _one(entry: _Entry) -> None:
            # + CLOSE slack: a timed-out handshake still spends seconds
            # unwinding its transport (terminate + reap) before the attempt
            # settles; waiting that out keeps start()'s status view honest,
            # and it stays bounded per server.
            budget = entry.spec.connect_timeout_s + 6.0
            try:
                await asyncio.wait_for(entry.ready.wait(), timeout=budget)
            except TimeoutError:
                log.warning(
                    "MCP server %s did not settle its first attempt within "
                    "%.1fs (continues in background)",
                    entry.spec.name,
                    budget,
                )

        await asyncio.gather(*(_one(e) for e in entries))

    async def _await_quiet(self, entry: _Entry) -> None:
        """Await a stopped entry's task within the close grace; a straggler
        is handed to ``_draining`` (stop() reaps it) rather than blocking
        the reload forever."""
        task = entry.task
        if task is None:
            return
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=self._close_grace_s)
        except (TimeoutError, asyncio.CancelledError):
            self._draining.append(task)

    async def _own(self, entry: _Entry) -> None:
        """The owner loop for one server, until ``stop`` or task death."""
        delay = self._backoff_base_s
        while not entry.stop.is_set():
            cm = self._client_factory(entry.spec)
            entered = False
            settled_ok = False
            try:
                # No asyncio.timeout wrapper around the handshake: cancelling
                # the SDK's __aenter__ from the outside interrupts its own
                # stdio teardown and can orphan the child. The session-level
                # read timeout (= the entry's connect budget, wired in
                # _sdk_client) times the SAME thing out through the SDK's
                # exception path, which unwinds the transport fully.
                await cm.__aenter__()
                entered = True
                listing = await cm.list_tools()
                entry.tools = tuple(listing.tools)
                # consumed BEFORE the session becomes callable, never after:
                # a fault is only ever about the client published in
                # ``entry.client`` (see the identity guard in
                # :meth:`_drop_session`), so clearing here means the park
                # below cannot miss one and cannot wake for nothing.
                entry.fault.clear()
                entry.client = cm
                entry.health = MCPServerHealth.CONNECTED
                self._epoch += 1
                entry.connected_at = get_clock().now()
                entry.last_error = None
                settled_ok = True
                delay = self._backoff_base_s
                log.info(
                    "MCP server %s connected: %d tool(s)",
                    entry.spec.name,
                    len(entry.tools),
                )
                entry.ready.set()
                await self._park(entry)
            except asyncio.CancelledError:
                raise
            except BaseException as exc:  # noqa: BLE001 — the retry wall
                entry.attempts += 1
                entry.last_error = _sanitize_error(exc)
                entry.health = MCPServerHealth.DEGRADED
                self._epoch += 1
                log.warning(
                    "MCP server %s attempt %d failed: %s (retry in %.1fs)",
                    entry.spec.name,
                    entry.attempts,
                    entry.last_error,
                    delay,
                )
            finally:
                if not settled_ok:
                    entry.ready.set()
                # ONLY an entered client may be exited — the SDK facade
                # rejects __aexit__ before __aenter__ (and a failed enter
                # has already unwound its own exit stack).
                if entered:
                    await _quiet_close(cm)
            if entry.stop.is_set():
                break
            if entry.fault.is_set():
                # a call already reported this attempt's session dead and the
                # entry is DEGRADED with a last_error; retry at the BASE
                # delay, not on doubled backoff — the failure we know about is
                # one dead session, not a server that refuses handshakes (the
                # wall below still doubles if the reconnect itself fails).
                entry.fault.clear()
                delay = self._backoff_base_s
            try:
                await asyncio.wait_for(entry.stop.wait(), timeout=delay)
                break
            except TimeoutError:
                pass
            delay = min(delay * 2.0, self._backoff_cap_s)

    async def _park(self, entry: _Entry) -> None:
        """Hold the session open with NO traffic until stop or a call faults.

        There is deliberately no timer here (r3.106, replaces the interval
        ping): a parked connection that nothing is using emits zero requests.
        What that gives up is idle *proactive* discovery — a session that dies
        while nobody is calling is noticed by the next caller, which reports
        it through :meth:`call_tool` → :meth:`_drop_session` → ``entry.fault``.
        Both transports surface death that way (a dead stdio child fails the
        write leg; a dead HTTP endpoint fails its request), so "killed child
        reconnects" remains true — it just becomes call-driven, and that
        caller's own call is the one that fails.
        """
        stopper = asyncio.create_task(
            entry.stop.wait(), name=f"mcp:{entry.spec.name}:stop"
        )
        faulter = asyncio.create_task(
            entry.fault.wait(), name=f"mcp:{entry.spec.name}:fault"
        )
        try:
            await asyncio.wait((stopper, faulter), return_when=asyncio.FIRST_COMPLETED)
        finally:
            for waiter in (stopper, faulter):
                if not waiter.done():
                    waiter.cancel()
            # collect the cancelled twin so no task survives this frame
            await asyncio.gather(stopper, faulter, return_exceptions=True)


async def _quiet_close(client: ClientLike) -> None:
    """Close a connected client, tolerating a transport that is already gone.

    Awaited INLINE, in the task that entered the client: the SDK facade is
    built on an anyio task group, and anyio refuses to exit a cancel scope
    from a different task than entered it — routing this through a shielded
    helper task breaks the next reconnect attempt (a lesson bought from a
    hanging test, not from reading the docs first). A stdio child that died
    is the common case; the exception this can raise is already recorded,
    so it is swallowed here and nothing else is.
    """
    try:
        await client.__aexit__(None, None, None)
    except BaseException as exc:  # noqa: BLE001 — already-recorded failure
        log.debug("MCP client close raised (expected for dead transports): %r", exc)
