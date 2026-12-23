"""The service entrypoint — assembly + the ASGI object uvicorn imports (T5.2).

Scope of *this* slice (the user's "make it start and serve what exists"): boot
the process and mount every route built today — `app/api/auth.py`
(register/login/me/logout/password) and `app/api/capabilities.py`
(capabilities/mcp-status) — behind the T3 middleware chain, plus `/healthz`.
The M4 agent loop, thread/run/message routes, SSE and the frontend are still
pending and are deliberately **not** wired here; this module is the seam they
extend, not a re-do of them. `app/__main__.py`'s "wired in T5.2" pointer lands
here.

Lifespan order is the whole point of the file (§3 invariant #6, §7):

    configure_logging → load_env → ensure data dir → migrate DB →
    bootstrap ConfigStore → build services (auth + run supervisor) →
    build FastAPI (routers + middleware + healthz) →
    reclaim dangling runs (T4.5) → install SIGHUP → serve … → uninstall →
    drain reloader → (T13.5: drain runs) → close DB

Why `app` is a lazy proxy and not a module-level `FastAPI()` (the subtlety that
decides the file's shape):

- Starlette freezes its middleware stack on the first `__call__` — the
  `lifespan.startup` scope — *before* the lifespan body runs, so
  `add_middleware` raises from inside a FastAPI lifespan. Every middleware and
  service must therefore exist at build time, not at lifespan time.
- `ConfigStore.bootstrap` is `async` (config file I/O runs in worker threads),
  but a module-level `app = create_app()` has no running loop to await it
  against at import.
- A bare `app = FastAPI()` at import would also break the Makefile `dev` guard
  (`python -c "import app.main"`), which must succeed *without* loading env or
  opening the DB — importing is not booting.

`LazyApp` reconciles all three: `app` is import-cheap; the first scope —
uvicorn's `lifespan.startup` — builds the real app inside the live loop, and the
proxy then forwards **every** scope to it, so the standard lifespan handshake
(`startup`→`startup.complete`, `shutdown`→`shutdown.complete`) and its cleanup
run exactly once, on the real app.

Failure posture mirrors M2/M3: boot is fail-fast (bad env, migration error,
`ConfigLoadError`, §8.7 trust refusal all propagate out of `create_app` and
abort startup with a clear cause) — never a half-assembled server serving
anonymous data. Secrets never appear in a log line or error text here (§8.6):
the provider key stays inside the snapshot.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from fastapi import APIRouter, FastAPI
from starlette.types import Receive, Scope, Send

from app.agent.assembly import (
    ClientFactory,
    ProviderClients,
    RunAssembler,
    ToolRegistries,
)
from app.agent.runner import RunManager
from app.agent.sse import EventHub
from app.api.attachments import build_router as build_attachments_router
from app.api.auth import build_router as build_auth_router
from app.api.auth import login_policy, registration_policy
from app.api.capabilities import build_router as build_capabilities_router
from app.api.interrupts import build_router as build_interrupts_router
from app.api.messages import build_router as build_messages_router
from app.api.runs import build_router as build_runs_router
from app.api.stream import build_router as build_stream_router
from app.api.threads import build_router as build_threads_router
from app.api.workspaces import build_router as build_workspaces_router
from app.auth.csrf import CsrfMiddleware
from app.auth.deps import SessionAuthMiddleware
from app.auth.registration import RegistrationService
from app.auth.sessions import SessionService
from app.config.reload import ReloadReport, SighupReloader
from app.config.snapshot import ConfigStore
from app.core.env import EnvSettings, config_environ, load_env
from app.core.errors import install_error_handlers
from app.core.logging import RequestContextMiddleware, configure_logging
from app.core.ratelimit import RateLimiter
from app.db.artifacts import ArtifactStore
from app.db.attachments import AttachmentRepo
from app.db.audit import AuditAction, AuditRepo
from app.db.event_log import EventLogRepo
from app.db.interrupts import InterruptRepo
from app.db.messages import MessageRepo
from app.db.migrate import migrate_database
from app.db.runs import RunRepo
from app.db.sqlite import SqliteDatabase
from app.db.threads import ThreadRepo
from app.db.tool_calls import ToolCallRepo
from app.db.usage import UsageRepo
from app.hitl.answers import InterruptAnswers
from app.hitl.interrupts import InterruptService
from app.hitl.permission import PermissionApprovals
from app.hitl.plans import PlanModes
from app.hitl.questions import QuestionAsks
from app.mcp.bridge import McpToolBridge
from app.mcp.clients import MCPClients
from app.mcp.elicitation import Elicitations
from app.permissions.grants import SessionGrantStore
from app.permissions.thread_modes import ThreadModeStore
from app.sandbox.base import Sandbox, sandbox_limits
from app.sandbox.docker import DockerSandbox, ProbeReport
from app.workspace.attachments import AttachmentHousekeeper, SweepReport

if TYPE_CHECKING:  # pragma: no cover - annotations only (PEP 563)
    from collections.abc import AsyncIterator, Awaitable, Callable
    from contextlib import AbstractAsyncContextManager

log = logging.getLogger("app.main")

#: Liveness probe body — the one endpoint with no auth, no config, no DB read.
#: A load balancer must not need a session or a valid snapshot to decide the
#: process is alive (§7's exemption list includes `GET /healthz`).
HEALTHZ_BODY: dict[str, object] = {"status": "ok"}


@dataclass(frozen=True)
class Runtime:
    """The process's long-lived collaborators, built once during boot.

    A value object, not a service locator: created whole in
    :func:`build_runtime`, never mutated, so the middleware/routers that close
    over it always see a complete graph (a request can never observe a
    half-constructed service). ``reloader`` is the only field with lifecycle
    beyond construction — installing it needs the running loop, so the lifespan
    does that.
    """

    env: EnvSettings
    db: SqliteDatabase
    store: ConfigStore
    limiter: RateLimiter
    sessions: SessionService
    registration: RegistrationService
    reloader: SighupReloader
    #: The run supervisor (T4.5). Built here so boot can reconcile the rows a
    #: previous process left active, and so T5.2's run routes hand the *same*
    #: instance the tasks — one process, one registry (ADR-014). Nothing calls
    #: `start()` yet: that is the threads/messages wiring, not this milestone.
    runner: RunManager
    #: The event fan-out (T5.1): one hub per process, because it *is* the process's
    #: subscriber list (ADR-014). T5.2 builds each run's recorder from it
    #: (`LoopDeps.events`) and reads streams from it; `runner` uses it as its
    #: `RunEventBus`, so a supervisor-stamped terminal state reaches a watching
    #: client without the runner knowing a client exists.
    events: EventHub
    #: Model clients by config generation (T5.2a). Reference-counted rather than
    #: process-singleton, because the provider credentials live in the snapshot: a
    #: rotated key must apply to new runs on the next SIGHUP without a restart, and
    #: must not be swapped out from under a run that is mid-stream (ADR-011).
    clients: ProviderClients
    #: The one caller of `runner.start()`: thread lookup, idempotent replay, the
    #: per-thread concurrency guard, the run row, the user message, history, then
    #: supervision (T5.2a). The routes in T5.2b call `submit()`.
    assembler: RunAssembler
    #: Session grants remembered by this process (T7.4). On ``Runtime`` rather than
    #: only inside the assembler for the same reason ``artifacts`` is: T8.2's
    #: ``/interrupts/{iid}/resolve`` has to write to the *same* object every live run
    #: reads, and one process has one memory (ADR-014). Nothing writes it yet — that
    #: is the point of the field being here before its writer: there is no other
    #: handle on it, so no endpoint can be added by accident, and a restart clears it
    #: without a sweeper (§13-D4).
    grants: SessionGrantStore
    #: The thread-mode overrides a plan approval mints (T8.4). On ``Runtime`` for the
    #: ``grants`` reason and with the same lifetime: the resolve endpoint writes it, every
    #: live run's gate and prompt read it, and one process has one memory (ADR-014). A
    #: restart clears it, which returns each thread to the mode its row names — the
    #: fail-stricter direction, and the reason this cannot be a column.
    thread_modes: ThreadModeStore
    #: The durable half of a HITL wait (T8.1). On ``Runtime`` because its two
    #: consumers are one-per-process by construction: the boot sweep inside
    #: ``runner`` expires overdue waits, and T8.2's resolve endpoint answers
    #: them — two handles on the same rows would be two CAS histories.
    interrupts: InterruptRepo
    #: The interrupt mechanism itself: raise/resolve/expire plus the in-process
    #: waiter registry (T8.1). Built at boot, unused until T8.2 wires the
    #: gate's ``ask`` onto it and the resolve route reaches it — same
    #: field-before-its-writer posture as ``grants``, and for the same reason:
    #: the waiter futures are process memory, so a second instance would park
    #: waits that the first one cannot wake (ADR-014's one memory, one node).
    hitl: InterruptService
    #: What a permission ``ask`` means on both sides of the wait (T8.2): the channel
    #: every run's dispatcher parks on, and the only writer of a session grant in the
    #: process. One instance for both jobs because they must agree by construction —
    #: the pattern the card quotes is the pattern the resolve handler mints, and a
    #: second object would be a second answer to "what did the user approve".
    approvals: PermissionApprovals
    #: What a ``question`` interrupt means on both sides of the wait (T8.3): the channel
    #: ``ask_user`` parks on, and the handler that validates an answer against the question
    #: the row recorded. Same one-instance rule as ``approvals`` — they share
    #: :attr:`hitl`'s waiter registry, and two objects would be two memories of who is
    #: parked (ADR-014).
    questions: QuestionAsks
    #: The §7 endpoint's kind switch: which handler answers which interrupt type
    #: (T8.3). Held by the route, not by each kind, so ``/resolve`` stays one door for the
    #: four kinds ADR-012 unified.
    #: What a ``plan_approval`` means on both sides of the wait (T8.4): the channel the plan
    #: tools switch through, and the handler that applies the mode the user chose. One
    #: instance for both jobs, sharing :attr:`hitl`'s waiter registry and
    #: :attr:`thread_modes`' one memory — a plan tool and a resolve route that each held
    #: their own store would leave a thread switched in a place no run reads.
    plans: PlanModes
    answers: InterruptAnswers
    #: Content-addressed artifact storage (T2.6), handed to every run's dispatcher so an
    #: oversized tool result has somewhere to go. On ``Runtime`` rather than only inside
    #: the assembler because T12.x's hooks and T13.x's export paths need the same one
    #: instance (one process, one content-addressed store — ADR-014's reasoning).
    artifacts: ArtifactStore
    #: The MCP connection manager (T11.2): one per process because its owner
    #: tasks ARE the process's MCP connections (ADR-014). Built in
    #: :func:`build_runtime`; the plan derives from the live snapshot at
    #: ``start`` and on each accepted reload. T11.3's bridge
    #: reads ``tools``/``client``; T11.5's status route reads ``status``/
    #: ``findings`` — no other handle on it exists, which is the point.
    mcp: MCPClients
    #: The container substrate for the sandbox-backed tools (T6.8), or ``None`` when
    #: this deployment has none: ``SANDBOX_MODE=off``, or ``auto`` with a runtime that
    #: failed its probe. Typed as ``object`` because :mod:`app.tools` may not import
    #: :mod:`app.sandbox` (a guard case in ``tests/unit/test_tools_registry.py``), and
    #: this field is a pass-through to ``ToolContext.sandbox``, never a consumer here.
    #: ``None`` is a *decided* state, not a missing one — which is why the probe runs in
    #: :func:`build_runtime` and not later: ``Runtime`` is frozen, so "we asked and the
    #: answer was no" has to be settled before the value exists.
    sandbox: object | None = None
    #: The probe's outcome, kept for the log and (T13.5's health surface) for ops.
    #: ``None`` whenever ``sandbox`` is.
    sandbox_probe: ProbeReport | None = None


async def build_runtime(
    *,
    env: EnvSettings | None = None,
    environ: dict[str, str] | None = None,
    client_factory: ClientFactory | None = None,
    sandbox: object | None = None,
) -> Runtime:
    """Order-sensitive boot (see the module docstring's pipeline).

    ``env`` injects a fully-resolved :class:`EnvSettings` (tests build one
    against a temp DB/config, bypassing `load_env`'s process-env + lru cache);
    ``environ`` overrides the config `${env:}` expansion source. Production
    passes neither: env comes from :func:`load_env`, expansion from the merged
    process env + dotenv. Split from :func:`create_app` so a test can assemble
    services without the ASGI layer, and so shutdown can reach the reloader and
    DB handle.

    ``client_factory`` replaces the provider client constructor
    (:class:`app.agent.openai_client.OpenAIModelClient` by default). It exists for the
    same reason ``env`` does: the HTTP tests boot the whole stack and must not spend
    money or touch a network to drive a run. Nothing is built at boot either way —
    :class:`app.agent.assembly.ProviderClients` is lazy, so a deployment with no key
    still boots and fails on the first run instead of at startup.

    ``sandbox`` replaces the *posture decision* of :func:`_build_sandbox` with a
    caller-built seam (the M17 workspace routes' status/reset surface is tested
    against :class:`app.sandbox.fake.FakeSandbox` without a docker daemon — the
    same reasoning as ``client_factory``: the hermetic gate must not reach for a
    container runtime). Production passes nothing; when one is injected,
    ``sandbox_probe`` stays ``None`` and the docker-only lifecycle parts (the
    reload hook here, reconcile/housekeeping in the lifespan) narrow it away by
    type — an injected double opts out of substrate bookkeeping.
    """
    configure_logging()
    env = env if env is not None else load_env()
    # Shared with the config CLI and the model tests (app.core.env): the
    # process environment overrides dotenv, so an operator's exported key
    # never loses to a stale .env in the checkout.
    source = config_environ() if environ is None else environ

    # 1. Storage first: every later step is pointless if the schema cannot be
    #    applied. `data/` may not exist on a fresh checkout; migration opens the
    #    DB file, so its parent must exist. Both are synchronous (no loop needed).
    env.data_dir.mkdir(parents=True, exist_ok=True)
    migrate_database(env.database_path)
    db = SqliteDatabase.open(env.database_path)

    # 2. Config snapshot (§8.7 trust boundary enforced inside bootstrap). On any
    #    error the DB is already open, so close it before propagating — the
    #    process is aborting and must not leak the writer thread/executor.
    try:
        store = await ConfigStore.bootstrap(
            repo_root=env.repo_root,
            config_dir=env.config_dir,
            environ=source,
            allow_local=env.config_allow_local,
        )
    except BaseException:
        await db.close()
        raise

    # 3. Auth services over the shared DB + one limiter instance (§8.11: a
    #    single limiter, namespaced buckets — `register_*` and `login_*` coexist).
    limiter = RateLimiter()
    sessions = SessionService(db, ttl_s=env.session_ttl_days * 86_400, limiter=limiter)
    registration = RegistrationService(db, limiter=limiter)

    # 4. The reload audit sink writes `audit_log` from the config layer's report
    #    without `app.config` importing `app.db` (T2.6's seam): a closure here
    #    bridges the two. Anonymous event (shell-triggered SIGHUP), §8.2.
    audit = AuditRepo(db)

    async def _audit_reload(report: Any) -> None:
        await audit.record(
            AuditAction.RELOAD,
            principal=None,
            detail={
                "ok": report.ok,
                "previous_version": report.previous_version,
                "version": report.version,
                "error_count": sum(1 for i in report.issues if i.level == "error"),
            },
        )

    reloader = SighupReloader(
        store,
        repo_root=env.repo_root,
        config_dir=env.config_dir,
        environ=source,
        allow_local=env.config_allow_local,
        audit=_audit_reload,
    )

    # 5. Run supervision (T4.5) on the event hub (T5.1). Cheap to build — both
    #    registries start empty — but they have to exist *before* the lifespan,
    #    because boot is the only moment that can tell "a run is in flight" from
    #    "a run is a corpse" (§3 invariant #4). The hub is the runner's
    #    `RunEventBus` and, from T5.2's routes, each run's recorder and every
    #    SSE reader: one process, one subscriber list (ADR-014). `start()` still
    #    has no caller until T5.2's run routes, which is why these are built here
    #    and not used yet.
    event_repo = EventLogRepo(db)
    runs = RunRepo(db)
    messages = MessageRepo(db)
    # Built once here (not inline at the assembler) because T8.4's plan channel reads a thread's row to answer
    # "what mode is this conversation under", and two repos on one table is a second handle
    # with no benefit (ADR-014's one-memory argument, applied to a reader).
    threads = ThreadRepo(db)
    events = EventHub(event_repo, runs=runs)
    # Interrupts (T8.1): the repo feeds the boot sweep (expire overdue waits,
    # then keep what they protect), and the service is *the* waiter registry —
    # one process, one memory (ADR-014). The service has no production caller
    # until T8.2's gate and resolve endpoint, and it is built here anyway for
    # the ``grants`` reason: a second instance would be a split registry whose
    # waits nobody can wake, so the singleton is fixed at boot, not at the
    # first use site.
    interrupts = InterruptRepo(db)
    hitl = InterruptService(interrupts, runs, events=events)
    runner = RunManager(runs, events=events, interrupts=interrupts)
    clients = (
        ProviderClients()
        if client_factory is None
        else ProviderClients(factory=client_factory)
    )

    # 5b. Tools and their substrate (T6.8). The registry is per config generation
    # (:class:`ToolRegistries`); the sandbox is per process, because a container is
    # state a reload cannot recreate; artifacts are per process, because the store is
    # content-addressed under ``DATA_DIR``.
    artifacts = ArtifactStore(db, env.data_dir)
    tool_calls = ToolCallRepo(db)
    # Session grants (T7.4): one per process, because the whole point is that a
    # restart forgets them. Generation-scoping is inside the store — each entry
    # carries the snapshot version that minted it — so a ``SIGHUP`` needs no hook
    # here: new runs read a new version, and old approvals simply cannot match
    # (§13-D4). Deliberately NOT in the DB: a durable grant would be a rule source
    # no review ever read (ADR-015).
    grants = SessionGrantStore()
    # Thread mode overrides (T8.4): the second in-process authorization, scoped the same way
    # for the same reasons — a plan approval says "this conversation is now in <mode>", and
    # the answer's reach is this process and this config generation, nothing more. One
    # instance because there are three readers (every run's gate, every run's prompt, the
    # thread detail route) and one writer (the resolve endpoint through the plan channel);
    # a second store would be a thread whose prompt and gate disagree about its own mode.
    thread_modes = ThreadModeStore()
    # Permission HITL (T8.2): the channel every run's dispatcher parks an ``ask`` on, and
    # the only writer of a session grant in this process. Built here because it needs both
    # of the objects above; one instance for both jobs because they must agree by
    # construction — the pattern the approval card quotes is the pattern the resolve
    # handler mints, and a second object would be a second answer to "what did the user
    # approve". ``current_version`` is read lazily on purpose: the generation a *resumed*
    # run uses is whatever the store holds when the answer lands, so a reload between boot
    # and resolve cannot mint a grant under a number that answers nothing (§13-D4).
    approvals = PermissionApprovals(
        hitl=hitl,
        interrupts=interrupts,
        runs=runs,
        grants=grants,
        audits=audit,
        current_version=lambda: store.current.version,
    )
    # Question HITL (T8.3): the channel `ask_user` parks on, built here for the same reason
    # as `approvals` — it shares `hitl`'s one waiter registry, and a second instance would
    # park waits this process cannot wake. It carries no grant store and writes no audit
    # rows: an answer changes what the model knows, not what a later call may do (see
    # `app/hitl/questions.py`'s module docstring for both decisions).
    questions = QuestionAsks(hitl=hitl, interrupts=interrupts, runs=runs)
    # Plan HITL (T8.4): one object for both directions of the mode switch — the tool seam
    # (`enter_plan_mode` / `exit_plan_mode`, handed to the dispatcher through ``ctx.plans``)
    # and the handler behind `/resolve`. Same one-instance rule as `approvals` and
    # `questions`: it shares `hitl`'s waiter registry, and it is the ONLY writer of the mode
    # store above — a second instance would be a second answer to "what mode did the user
    # approve", with one of them invisible to every live run (see `app/hitl/plans.py`).
    plans = PlanModes(
        hitl=hitl,
        interrupts=interrupts,
        runs=runs,
        threads=threads,
        thread_modes=thread_modes,
        audits=audit,
        current_version=lambda: store.current.version,
    )
    # T11.4: the elicitation channel — the rendezvous between an MCP server's
    # mid-call question (session task) and the interrupt machinery's rule that
    # waits are raised INSIDE the run's task (invariant #1). Built before both
    # of its consumers: the answers router (resolve side) and the MCP manager
    # (callback side).
    elicitations = Elicitations(hitl, interrupts, runs)
    # One door for four kinds (§7): the route holds no switch, so the row's type is what
    # decides which handler answers — and a kind nobody owns is refused by name rather
    # than guessed at from the payload. All four are routed as of T11.4.
    answers = InterruptAnswers(
        interrupts=interrupts,
        permission=approvals,
        questions=questions,
        plans=plans,
        elicitations=elicitations,
    )
    # 5b'. The MCP manager is built here but touches nothing yet: constructing
    #    it spawns no tasks (those need the running loop, so the lifespan calls
    #    ``start``). The reload hook goes on NOW — ``add_after_reload`` says
    #    "before install", and install happens in the lifespan.
    mcp = MCPClients(
        store,
        repo_root=env.repo_root,
        config_dir=env.config_dir,
        elicitations=elicitations,
    )
    reloader.add_after_reload(mcp.reconcile, name="mcp")

    #    T11.3: registries ask the bridge for each generation's connected MCP
    #    tools; the bridge holds no state of its own beyond the manager.
    registries = ToolRegistries(mcp=McpToolBridge(mcp))
    if sandbox is None:
        sandbox, sandbox_probe = await _build_sandbox(env, store)
    else:
        # Injected seam (test double): the posture decision is the caller's.
        sandbox_probe = None

    # 5c. The reload hook that keeps the sandbox honest (docs/sandbox.md §5): limits
    # are read per generation elsewhere, so a ``SIGHUP`` that changes
    # ``max_live_containers``/``idle_ttl_s``/``network_mode`` has to reach this object
    # or the capacity gate and the reaper keep serving the boot-time numbers forever.
    # Narrowed by type exactly like the lifespan's reconcile: the hook speaks to the
    # docker substrate, not to an injected seam double.
    _wire_sandbox_reload(
        reloader, store, sandbox if isinstance(sandbox, DockerSandbox) else None
    )

    assembler = RunAssembler(
        store,
        threads=threads,
        runs=runs,
        messages=messages,
        usage=UsageRepo(db),
        hub=events,
        runner=runner,
        clients=clients,
        registries=registries,
        tool_calls=tool_calls,
        artifacts=artifacts,
        sandbox=sandbox,
        data_dir=env.data_dir,
        grants=grants,
        approvals=approvals,
        questions=questions,
        plans=plans,
        thread_modes=thread_modes,
        # T10.3: the same repository the resolve route answers through, handed to the
        # assembler read-only so a delegated run parked on a person is visible as that
        # (a row read) rather than as a timeout (a guess).
        interrupts=interrupts,
        # T14.5: the staged ledger the message submit validates and consumes
        # against. Same shared handle the attachment routes use (one DB,
        # stateless wrapper — the T5.2b note applies).
        attachments=AttachmentRepo(db),
    )
    return Runtime(
        env=env,
        db=db,
        store=store,
        limiter=limiter,
        sessions=sessions,
        registration=registration,
        reloader=reloader,
        runner=runner,
        events=events,
        clients=clients,
        assembler=assembler,
        mcp=mcp,
        grants=grants,
        thread_modes=thread_modes,
        interrupts=interrupts,
        hitl=hitl,
        approvals=approvals,
        questions=questions,
        plans=plans,
        answers=answers,
        artifacts=artifacts,
        sandbox=sandbox,
        sandbox_probe=sandbox_probe,
    )


async def _build_sandbox(
    env: EnvSettings, store: ConfigStore
) -> tuple[DockerSandbox | None, ProbeReport | None]:
    """Decide the container posture once, at boot (``SANDBOX_MODE``).

    Three answers, and the distinction that matters is between the last two: a
    deployment that *declared* no sandbox (``off``) is a normal configuration and logs
    INFO, while one that asked for isolation and did not get it (``auto`` with a
    failing probe) is a deployment not behaving as its operator intended and logs
    ERROR with the reason. Both leave the service serving; the file tools work either
    way, and :mod:`app.tools.builtin._exec` turns the missing seam into a sentence the
    model can read rather than a host-side fallback (§8.4's fail-closed direction —
    fewer capabilities, never fewer guarantees).

    ``required`` is ADR-005's strict reading: no substrate, no service. It raises
    rather than returning, because a boot that silently became tool-less in a
    deployment that demanded isolation is precisely the failure that prose alone
    cannot protect against.
    """
    mode = env.sandbox_mode
    if mode == "off":
        log.info(
            "sandbox disabled (SANDBOX_MODE=off): glob/grep/bash will report that "
            "no sandbox is wired; the workspace file tools are unaffected"
        )
        return None, None
    limits = sandbox_limits(store.current)
    sandbox = DockerSandbox(limits=limits)
    try:
        report = await sandbox.probe()
    except Exception as exc:
        if mode == "required":
            # A plain ``RuntimeError``, not an :class:`app.core.errors.AppError`:
            # boot failures have no HTTP envelope and no error code a client reads —
            # they are the process declining to exist, and the message is read by
            # whoever started it.
            raise RuntimeError(
                f"the container runtime is required (SANDBOX_MODE=required) but the "
                f"probe failed: {type(exc).__name__}: {exc}"
            ) from exc
        log.error(
            "sandbox probe failed; serving without a container substrate",
            exc_info=exc,
            extra={
                "network_mode": str(limits.network_mode),
                "image": limits.image,
                "hint": (
                    "glob/grep/bash will refuse readably. Fix the runtime or set "
                    "SANDBOX_MODE=off to make the state intentional."
                ),
            },
        )
        return None, None
    log.info(
        "sandbox ready: image %s (%s), network_mode=%s, max_live_containers=%d",
        report.image,
        report.network_capability,
        limits.network_mode,
        limits.max_live_containers,
    )
    return sandbox, report


def _wire_sandbox_reload(
    reloader: SighupReloader, store: ConfigStore, sandbox: DockerSandbox | None
) -> None:
    """Apply a reload's sandbox limits to the live substrate (docs/sandbox.md §5).

    Deliberately *not* a replacement object: a container holds the user's cwd, their
    environment and whatever the session installed (ADR-005's long-lived choice), and
    rebuilding the handle would orphan them until the next boot's reconcile. Updating
    ``limits`` changes what the capacity gate and the idle reaper do from the next
    call, which is what a reload of those two knobs is supposed to mean.

    A ``network_mode`` or ``image`` change cannot reach a container that already
    exists — docker decides those at create time. That is reported rather than papered
    over: the old containers keep their old substrate until the idle TTL reclaims
    them, which is the documented cost of the long-lived choice.
    """
    if sandbox is None:
        return

    async def _apply(report: ReloadReport) -> None:
        if not report.ok:
            return  # the old generation is still in force, and said so already
        limits = sandbox_limits(store.current)
        if limits == sandbox.limits:
            return
        changed = sorted(
            name
            for name in sandbox.limits.__dataclass_fields__
            if getattr(sandbox.limits, name) != getattr(limits, name)
        )
        sandbox.limits = limits
        log.warning(
            "sandbox limits changed on reload: %s",
            ", ".join(changed),
            extra={
                "config_version": report.version,
                "note": (
                    "live containers keep the network mode and image they were "
                    "created with until the idle TTL reclaims them"
                ),
            },
        )

    reloader.add_after_reload(_apply)


async def create_app(
    *,
    env: EnvSettings | None = None,
    environ: dict[str, str] | None = None,
    client_factory: ClientFactory | None = None,
    sandbox: object | None = None,
) -> FastAPI:
    """Build the fully-assembled FastAPI app. Awaiting this boots everything."""
    return _build_asgi(
        await build_runtime(
            env=env,
            environ=environ,
            client_factory=client_factory,
            sandbox=sandbox,
        )
    )


def _build_asgi(runtime: Runtime) -> FastAPI:
    """The FastAPI object: lifespan, routers, error handlers, middleware chain.

    Middleware is added here (not in a lifespan) because Starlette builds its
    stack at `lifespan.startup`, before the lifespan body runs. `add_middleware`
    inserts at the front, so the *last* added is outermost. Order (§8.3): CSRF
    first (innermost), the session gate next (so an unauthenticated non-safe
    request is a 401 from the session gate before CSRF can answer 403), and
    `RequestContextMiddleware` last (outermost — request-id binding and the
    access record wrap even a middleware-rejected request, §7's `X-Request-ID`).
    """
    app = FastAPI(title="vanilla-agent", version="0.0.0", lifespan=_lifespan(runtime))
    # Reachable for shutdown-driven callers and tests (the lifespan owns teardown
    # in production; a harness that skips the lifespan can close via this).
    app.state.runtime = runtime
    install_error_handlers(app)

    # Health probe lives outside /api/v1 (a load balancer probes it without
    # knowing the API version) and carries no dependency on the store.
    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, object]:
        return HEALTHZ_BODY

    api = APIRouter()
    api.include_router(
        build_auth_router(
            runtime.sessions,
            registration=runtime.registration,
            get_policy=lambda: registration_policy(runtime.store.current.settings),
            get_login_policy=lambda: login_policy(runtime.store.current.settings),
            secure_cookie=runtime.env.session_cookie_secure,
        )
    )
    api.include_router(build_capabilities_router(runtime.store, mcp=runtime.mcp))
    # T5.2b's routes. Repositories are rebuilt here rather than carried on `Runtime`:
    # they are stateless wrappers over the one shared `SqliteDatabase` handle, so a
    # second instance shares everything that matters (the writer thread, the read pool,
    # the WAL), and four more frozen fields would not.
    threads = ThreadRepo(runtime.db)
    messages = MessageRepo(runtime.db)
    runs = RunRepo(runtime.db)
    # ``thread_modes`` is a read-only handle (T8.4): the detail route answers "what is this
    # conversation enforced under", which the row alone no longer states. The writer stays
    # behind /interrupts/{iid}/resolve, so no route in this file can set a mode.
    api.include_router(
        build_threads_router(
            threads, runs, runtime.store, thread_modes=runtime.thread_modes
        )
    )
    api.include_router(build_messages_router(threads, messages, runtime.assembler))
    # T14.3's attachment pair. Limits are read per-request from the live
    # snapshot generation (a reload changes the upload gate for the next
    # request; ADR-011's per-generation posture) and the workspace root is
    # this process's DATA_DIR — same anchor the file tools write against
    # (ADR-006), so a staged upload is immediately tool-visible at /work.
    api.include_router(
        build_attachments_router(
            threads,
            AttachmentRepo(runtime.db),
            data_dir=runtime.env.data_dir,
            get_limits=lambda: runtime.store.current.settings.attachments,
        )
    )
    # M17's workspace pair: the §7 browse surface over the user's own
    # workspace directory (host-side bytes of ADR-006) plus the reset
    # verb. Both facts are live-read — posture from the snapshot
    # generation, substrate from the seam, which is ``None`` under
    # SANDBOX_MODE=off and a non-docker double under the M17 tests; the
    # routes degrade to an honest ``disabled``/``unknown`` view rather
    # than 500ing, because the file list needs no container at all.
    api.include_router(
        build_workspaces_router(
            data_dir=runtime.env.data_dir,
            get_sandbox=lambda: cast(Sandbox | None, runtime.sandbox),
            get_limits=lambda: runtime.store.current.settings.sandbox,
        )
    )
    api.include_router(
        build_runs_router(runs, EventLogRepo(runtime.db), runtime.runner)
    )
    api.include_router(build_stream_router(threads, runs, runtime.events))
    # T8.2's HITL pair, widened by T8.3's question kind. The route module holds no policy of
    # its own: which handler answers, what shape the answer must have, what grant (none, for
    # a question) it may mint, and the resume it triggers all live in :mod:`app.hitl.answers`
    # over :mod:`app.hitl.permission` / :mod:`app.hitl.questions`, plus
    # :meth:`RunAssembler.resume`.
    api.include_router(build_interrupts_router(runtime.answers, runtime.assembler))
    app.include_router(api, prefix="/api/v1")

    app.add_middleware(CsrfMiddleware, api_prefix="/api/v1")
    app.add_middleware(
        SessionAuthMiddleware,
        auth=runtime.sessions,
        secure_cookie=runtime.env.session_cookie_secure,
        api_prefix="/api/v1",
    )
    app.add_middleware(RequestContextMiddleware)
    return app


def _lifespan(
    runtime: Runtime,
) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    """FastAPI lifespan: install SIGHUP on the running loop, teardown on exit.

    `install()` uses `loop.add_signal_handler`, which only works on the main
    thread of a POSIX loop (uvicorn's normal case). An embedded/secondary-thread
    loop (some test harnesses) cannot take the signal — degrade to "no live
    reload" with a warning rather than refusing to serve, since reload is an
    operator convenience, not a correctness dependency.
    """

    @asynccontextmanager
    async def _impl(_app: FastAPI) -> AsyncIterator[None]:
        # Reconcile *before* serving, and let a failure abort boot: a row that
        # reads `running` while no task exists is a lie every later reader trusts
        # (the frontend, GET /runs, T13.4's concurrency gate), and the sweep is
        # the only thing that can retire it. The runner logs what it reclaimed;
        # repeating the count here would be two lines about one fact.
        await runtime.runner.reclaim_dangling()
        # Adopt the containers a previous process left behind *before* serving, for the
        # same reason the run sweep above goes first: a container the process does not
        # know about is capacity ``max_live_containers`` has no account of, and the
        # first user to start a run would pay a capacity refusal caused by a restart.
        # A failure here aborts boot (the sweep is what makes the ledger true), and a
        # deployment that cannot reach docker has no sandbox at all — ``auto`` already
        # downgraded it to ``sandbox=None`` in :func:`build_runtime`.
        sandbox: DockerSandbox | None = (
            runtime.sandbox if isinstance(runtime.sandbox, DockerSandbox) else None
        )
        if sandbox is not None:
            report = await sandbox.reconcile(boot=True)
            log.info(
                "sandbox reconciled: adopted=%d idle_stopped=%d capacity_stopped=%d "
                "networks_removed=%d",
                len(report.adopted),
                len(report.idle_stopped),
                len(report.capacity_stopped),
                len(report.networks_removed),
            )
            # Started here rather than in build_runtime: the interval is a real timer
            # that only belongs on a running loop, and a probe-only process (the config
            # CLI, a test that never serves) must not leak one.
            sandbox.start_housekeeping()
        # T14.4 (ADR-016): attachment reclaim — TTL expiry of staged uploads plus
        # orphan-directory reconciliation (the crash window between "file written"
        # and "row staged" that T14.3 cannot roll back from inside, and the
        # user-deletion cascade that erases rows but not directories). The boot
        # pass runs before the first request is served, then the loop mirrors the
        # sandbox's: TTL-derived interval, errors logged not raised. It goes here
        # rather than on Runtime for the same reason the repos do: it is a handle
        # over the one DB + the live snapshot's TTL, not process identity.
        attachments_hk = AttachmentHousekeeper(
            data_dir=runtime.env.data_dir,
            repo=AttachmentRepo(runtime.db),
            get_ttl_s=lambda: runtime.store.current.settings.attachments.staged_ttl_s,
        )
        swept = await attachments_hk.sweep()
        if swept != SweepReport():
            log.info("attachments swept at boot: %s", swept)
        attachments_hk.start_housekeeping()
        # T11.2: MCP connects AFTER the local-state sweepers and before
        # serving: ``start`` bounds each server's first attempt by its own
        # connect timeout (parallel, non-raising), so a dead roster delays
        # boot by at most one timeout and never fails it (§12's
        # "failed servers degrade to disabled").
        await runtime.mcp.start()
        try:
            runtime.reloader.install()
        except (RuntimeError, ValueError, NotImplementedError) as exc:
            log.warning("SIGHUP reload unavailable on this loop: %s", exc)
        try:
            yield
        finally:
            # Stopped first: a reaper that runs after the DB closes would read a dead
            # handle, and its only job (reconcile) needs no user data anyway. The same
            # local the boot path used, so an unreachable ``sandbox`` is one decision
            # rather than two that could disagree.
            if sandbox is not None:
                await sandbox.stop_housekeeping()
            # Same rule as the sandbox reaper above: it touches the DB and the
            # workspace tree, so it must retire before either closes.
            await attachments_hk.stop_housekeeping()
            runtime.reloader.uninstall()
            await runtime.reloader.drain()
            # Drained first: a reload still in flight would otherwise fire
            # ``reconcile`` against an entry dictionary we are emptying.
            # Graceful by design — the SDK closes each stdio child's process
            # tree on exit, so no MCP server outlives the service.
            await runtime.mcp.stop()
            # Order: settle per-run cleanup (a recorder's last flush must beat the
            # DB close), then end live streams, then release every model client.
            # T13.5's policy will insert `runner.drain()` ahead of all three; until
            # then a run interrupted by shutdown is the next boot's reclaim case.
            await runtime.assembler.settle()
            await runtime.events.close()
            await runtime.clients.aclose()
            # TODO(T13.5): `runtime.runner.drain()` before closing the DB once
            # runs are actually started here (T5.2) — the mechanism is landed,
            # the shutdown *policy* (how long to wait, what a drained run means)
            # is that milestone's decision.
            await runtime.db.close()

    return _impl


class LazyApp:
    """Import-cheap ASGI entry that builds the real app inside the live loop.

    Delegates every scope to the constructed app once built, forwarding the
    lifespan handshake unchanged so FastAPI's own startup/shutdown protocol runs
    normally.

    Single-flight via a double-checked lock: the first scope to arrive builds
    (and is the *only* caller of `factory()`); any other scope that arrives
    while that build is in flight waits on the lock, then reads the finished
    app — it never awaits the build coroutine a second time. The naive "store a
    coroutine, `await` it" version of this is a latent bug: under `--reload`
    (listener open before the worker finishes building) or a browser's parallel
    first requests, two scopes hit `await self._pending` on the *same* not-yet-
    finished coroutine and asyncio raises "cannot reuse already awaited
    coroutine". An `asyncio.Lock` (unbound until first await on 3.10+) avoids
    it: only one caller ever runs `factory()`.
    """

    def __init__(self, factory: Callable[[], Awaitable[FastAPI]]) -> None:
        self._factory = factory
        self._app: FastAPI | None = None
        self._lock = asyncio.Lock()

    async def _inner(self) -> FastAPI:
        if self._app is not None:  # fast path: already built, no lock
            return self._app
        async with self._lock:
            if self._app is None:  # double-check: only the winner builds
                self._app = await self._factory()
            return self._app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        inner = await self._inner()
        await inner(scope, receive, send)

    @property
    def built(self) -> bool:
        """Whether the real app exists (tests / graceful-shutdown callers)."""
        return self._app is not None


#: The module-level ASGI object uvicorn imports (`app.main:app`). Cheap at
#: import (no env, no DB): construction happens on the first scope, in the loop.
app = LazyApp(create_app)


__all__ = ["HEALTHZ_BODY", "LazyApp", "Runtime", "app", "build_runtime", "create_app"]
