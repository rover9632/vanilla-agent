"""Tests for app.agent.assembly (docs/plan.md T5.2a).

Two surfaces, both against real collaborators — a migrated SQLite database, the real
loop, the real supervisor, the real event hub. Only the provider is faked
(:class:`TrackedScript`), because that is the one dependency a test may not pay for.

* **model clients, held per config generation by reference count** — shared by every
  run born on one generation
  (:func:`test_concurrent_runs_on_one_generation_share_one_client`), closed exactly
  when the last holder ends, and *not* pulled out from under a run when the config is
  swapped mid-stream (:func:`test_a_reload_leaves_the_running_run_on_its_own_generation`,
  which is ADR-011's "reload 不中断在跑的 run" tested at the one place it can actually
  break — the credentials), plus the release edges a lease has to survive: a client
  with no ``aclose``, a failing ``aclose``, a double release, acquire-after-shutdown.
* **the order of writes in :meth:`RunAssembler.submit`** — a replay answers with the
  original run and writes nothing; the per-thread guard refuses *before* any row
  exists; an unrenderable history is refused *before* any row exists; the run row's
  ``model``/``config_version`` come from the same snapshot the builder and the client
  came from (so ``_require_consistent`` never fires in ordinary traffic); a lost
  ``client_msg_id`` race retires its own row; a refused ``start`` records a failure the
  client can stream instead of answering 500 with no handle to anything.

Resource release is asserted on every path that borrows (lease + recorder), because
the failure mode there is invisible inside a single test run: one client per message
until the process runs out of sockets.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
from collections.abc import AsyncIterator, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from http_app import TIME_SUFFIX_RE, strip_time_suffix

from app.agent import assembly as assembly_mod
from app.agent.assembly import (
    DUPLICATE_CLIENT_MSG,
    NOT_RESUMABLE,
    ClientLease,
    ProviderClients,
    RunAssembler,
    SubmittedRun,
    ToolRegistries,
    _resumable_calls,
)
from app.agent.context import format_time_suffix
from app.agent.model import (
    ModelMessage,
    ModelRole,
    ModelToolCall,
    ScriptedModelClient,
    ScriptedTurn,
    TextDelta,
)
from app.agent.runner import RunManager, RunSpec
from app.agent.sse import EventHub
from app.config.schema import (
    HookConfig,
    MCPConfig,
    PermissionsConfig,
    PluginsConfig,
    Settings,
    ToolConfig,
)
from app.config.snapshot import ConfigSnapshot, ConfigStore
from app.core.clock import FakeClock
from app.core.errors import (
    ConflictError,
    InvalidRequestError,
    NotFoundError,
)
from app.core.principal import Principal
from app.db.attachments import ATTACHMENT_CONSUMED, ATTACHMENT_STAGED, AttachmentRepo
from app.db.event_log import EventLogRepo
from app.db.messages import Message, MessageRepo, PartInput
from app.db.migrate import migrate_database
from app.db.runs import RunRepo
from app.db.sqlite import SqliteDatabase, SqliteUsageError, open_connection
from app.db.threads import ThreadRepo
from app.db.tool_calls import ToolCallRepo
from app.db.usage import UsageRepo

U1 = Principal("u1")
U2 = Principal("u2")
TS = "2026-01-01T00:00:00+00:00"


# ---------------------------------------------------------------------------
# doubles, harness
# ---------------------------------------------------------------------------


class TrackedScript(ScriptedModelClient):
    """The scripted provider plus the one production-only method a lease needs.

    :class:`app.agent.model.ScriptedModelClient` has no ``aclose`` (it owns nothing),
    so adding one is what makes "was this client released?" an observed fact rather
    than an inference from :meth:`ProviderClients.stats`.
    """

    def __init__(self, scripts: Sequence[Any] = ()) -> None:
        super().__init__(scripts)
        self.closes = 0

    async def aclose(self) -> None:
        self.closes += 1


class ExplodingClient(TrackedScript):
    """A client whose release raises: teardown must continue with the others."""

    async def aclose(self) -> None:
        self.closes += 1
        raise RuntimeError("pool already gone")


def make_snapshot(
    *,
    model: str = "m",
    version: int = 1,
    allowed_models: list[str] | None = None,
    max_turns: int = 5,
    max_per_message: int | None = None,
    image_models: list[str] | None = None,
    max_images_per_message: int | None = None,
) -> ConfigSnapshot:
    attachments: dict[str, int] = {}
    if max_per_message is not None:
        attachments["max_per_message"] = max_per_message
    if max_images_per_message is not None:
        attachments["max_images_per_message"] = max_images_per_message
    provider: dict[str, Any] = {
        "base_url": "https://llm.example.com/v1",
        "api_key": "sk-test-not-a-real-key",
        "model_name": model,
        "allowed_models": allowed_models,
    }
    if image_models is not None:
        provider["image_models"] = image_models
    settings = Settings.model_validate(
        {
            "provider": provider,
            "limits": {"max_turns": max_turns},
            "attachments": attachments,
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


def stuck_script(text: str = "half an answer") -> list[Any]:
    """A stream that yields one delta and then never ends: the deterministic way to
    hold a run *inside* supervision, which is the only state in which release, reload
    and concurrency questions have answers."""
    return [ScriptedTurn((TextDelta(text),), hang_after=1)]


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[SqliteDatabase]:
    path = tmp_path / "vanilla.db"
    migrate_database(path)
    conn = open_connection(path)
    try:
        conn.execute("BEGIN")
        for uid in ("u1", "u2"):
            conn.execute(
                "INSERT INTO users(id, email, pw_hash, pw_alg, max_concurrent_runs,"
                " daily_token_budget, created_at) VALUES (?, ?, 'h', 's', 1, 1000, ?)",
                (uid, f"{uid}@example.test", TS),
            )
        conn.commit()
    finally:
        conn.close()
    database = SqliteDatabase.open(path)
    try:
        yield database
    finally:
        await database.close()


class Harness:
    """A booted assembly layer: real repos, real hub, real supervisor, fake provider."""

    def __init__(
        self,
        database: SqliteDatabase,
        *,
        snapshot: ConfigSnapshot | None = None,
        scripts: Sequence[Any] = ("the answer",),
        client_class: type[TrackedScript] = TrackedScript,
        data_dir: Path | None = None,
    ) -> None:
        self.db = database
        self.clock = FakeClock()
        self.snap = snapshot or make_snapshot()
        self.store = ConfigStore(self.snap)
        #: T14.7: where attachment bytes live; only the image tests need it.
        self.data_dir = data_dir
        self.scripts: list[Any] = list(scripts)
        self.client_class = client_class
        #: Scripts queued for the *next* generation the factory builds — a reload test
        #: needs its own run to answer while the parked one stays parked.
        self._queued: list[list[Any]] = []
        #: Every client the factory built, in build order: the observation surface for
        #: "one client per generation, not one per run".
        self.built: list[TrackedScript] = []
        self.clients = ProviderClients(factory=self._build)
        self.threads = ThreadRepo(database)
        self.runs = RunRepo(database)
        self.messages = MessageRepo(database)
        self.usage = UsageRepo(database)
        # T14.5: submit validates/consumes against this ledger; the harness
        # wires it like main.py so the attachment path is production-shaped
        # even in assembly tests.
        self.attachments = AttachmentRepo(database)
        self.events = EventLogRepo(database)
        self.hub = EventHub(self.events, runs=self.runs, clock=self.clock)
        self.runner = RunManager(self.runs, events=self.hub)
        self.assembler = self._assembler(self.runner)
        self.thread_id = ""

    # —— wiring ——

    def _build(self, _config: Any) -> TrackedScript:
        scripts = self._queued.pop(0) if self._queued else self.scripts
        built = self.client_class(scripts)
        self.built.append(built)
        return built

    def queue_scripts(self, scripts: Sequence[Any]) -> None:
        self._queued.append(list(scripts))

    def _assembler(self, runner: RunManager) -> RunAssembler:
        return RunAssembler(
            self.store,
            threads=self.threads,
            runs=self.runs,
            messages=self.messages,
            usage=self.usage,
            hub=self.hub,
            runner=runner,
            clients=self.clients,
            clock=self.clock,
            attachments=self.attachments,
            data_dir=self.data_dir,
        )

    def with_message_repo(self, messages: MessageRepo) -> RunAssembler:
        """An assembler over a substituted message repository (the doubles below)."""
        self.assembler = RunAssembler(
            self.store,
            threads=self.threads,
            runs=self.runs,
            messages=messages,
            usage=self.usage,
            hub=self.hub,
            runner=self.runner,
            clients=self.clients,
            clock=self.clock,
            attachments=self.attachments,
        )
        return self.assembler

    def refusing_assembler(self) -> RunAssembler:
        """An assembler whose supervisor will not take the run (step 8's failure)."""

        class Refusing(RunManager):
            async def start(self, spec: RunSpec) -> Any:  # type: ignore[override]
                raise ConflictError("simulated: the manager refused this run")

        self.assembler = self._assembler(Refusing(self.runs, events=self.hub))
        return self.assembler

    def racing_assembler(
        self, winner_message_id: str, winner_run_id: str
    ) -> RunAssembler:
        """An assembler whose *write-side* dedupe finds a winner while the fast-path
        read missed — the interleaving two identical POSTs actually produce.

        Both pre-write reads must miss, or step 3's guard answers first and the path
        under test is never reached: the other submit's run row did not exist yet when
        this one looked. Reads are stale by construction here and writes are not, which
        is exactly why the write transaction is the arbiter.
        """

        class TooBlind(RunRepo):
            """Real repository, stale answers: delegates every write so the rows are
            genuine, but reports "no active run" the way a concurrent submit would."""

            def __init__(self, inner: RunRepo) -> None:
                self._inner = inner

            def __getattr__(self, name: str) -> Any:
                return getattr(self._inner, name)

            async def active_for(  # type: ignore[override]
                self, principal: Principal, thread_id: Any
            ) -> None:
                return None

        class RaceLost(MessageRepo):
            """Real repository for everything else (`__getattr__` hands it the wrapped
            one, so inherited methods still find its connection); the two reads that
            decide the outcome answer as a racing submit would."""

            def __init__(
                self, inner: MessageRepo, winner_message: str, winner_run: str
            ) -> None:
                self._inner = inner
                self._message = winner_message
                self._run = winner_run

            def __getattr__(self, name: str) -> Any:
                return getattr(self._inner, name)

            async def find_by_client_msg_id(
                self, principal: Principal, thread_id: Any, client_msg_id: str
            ) -> Message | None:
                return None  # the other submit had not committed when we read

            async def append(  # type: ignore[override]
                self,
                principal: Principal,
                thread_id: Any,
                *,
                role: str,
                parts: Sequence[PartInput] = (),
                run_id: Any = None,
                client_msg_id: str | None = None,
            ) -> tuple[Message, bool]:
                assert run_id is not None, "the caller must pass its own run"
                return (
                    Message(
                        id=self._message,
                        thread_id=str(thread_id),
                        seq=1,
                        role="user",
                        run_id=self._run,
                        client_msg_id=client_msg_id,
                        created_at=TS,
                    ),
                    False,
                )

        self.assembler = RunAssembler(
            self.store,
            threads=self.threads,
            runs=TooBlind(self.runs),
            messages=RaceLost(self.messages, winner_message_id, winner_run_id),
            usage=self.usage,
            hub=self.hub,
            runner=self.runner,
            clients=self.clients,
            clock=self.clock,
        )
        return self.assembler

    # —— rows and calls ——

    async def make_thread(
        self,
        *,
        principal: Principal = U1,
        model: str | None = None,
        permission_mode: str = "default",
        archived: bool = False,
    ) -> str:
        thread = await self.threads.create(
            principal,
            model=model or self.snap.settings.provider.model_name,
            permission_mode=permission_mode,
        )
        if archived:
            await self.threads.archive(principal, thread.id)
        self.thread_id = thread.id
        return thread.id

    async def submit(
        self, content: str = "do the thing", **kwargs: Any
    ) -> SubmittedRun:
        assert self.thread_id, "no thread planted"
        return await self.assembler.submit(
            U1, self.thread_id, content=content, **kwargs
        )

    async def settle(self) -> None:
        await self.assembler.settle()
        await self.clients.settle()

    async def finish(self, submitted: SubmittedRun) -> Any:
        """Await a run that ends on its own, then its cleanup.

        No cancellation: a test that reaches for this to end a parked run would be
        asserting a ``cancelled`` outcome it asked for, which is exactly the confusion
        :meth:`stop` exists to keep out of the assertions.
        """
        assert submitted.handle is not None, "nothing was started here"
        report = await submitted.handle.wait(timeout=5)
        await self.settle()
        return report

    async def stop(self, submitted: SubmittedRun) -> Any:
        """End a parked run the way §7 says a run ends early: through the supervisor."""
        assert submitted.handle is not None, "nothing was started here"
        await self.runner.cancel(U1, submitted.run_id)
        report = await submitted.handle.wait(timeout=5)
        await self.settle()
        return report

    async def stored(self, *, visibility: str | None = "ui") -> list[Any]:
        return await self.events.replay(U1, self.thread_id, visibility=visibility)

    async def run_row(self, run_id: str) -> Any:
        return await self.runs.get(U1, run_id)

    async def rows(self) -> list[Message]:
        return await self.messages.list(U1, self.thread_id)

    async def user_texts(self) -> list[str]:
        # Stored user rows carry the wall-clock suffix (`format_time_suffix`);
        # these assertions are about the user's words, so strip it exactly like
        # the web client does. The format itself is pinned in its own tests.
        return [
            strip_time_suffix(str(row.parts[0].payload.get("text", "")))
            for row in await self.rows()
            if row.role == "user"
        ]


# ---------------------------------------------------------------------------
# provider clients: one per generation, released with its last holder
# ---------------------------------------------------------------------------


async def test_concurrent_runs_on_one_generation_share_one_client(
    db: SqliteDatabase,
) -> None:
    h = Harness(db, scripts=[*stuck_script(), *stuck_script()])
    first = await h.make_thread()
    second = await h.make_thread()
    a = await h.assembler.submit(U1, first, content="one")
    b = await h.assembler.submit(U1, second, content="two")
    await asyncio.sleep(0.02)  # both tasks reach their (shared) provider

    assert a.started and b.started and a.handle is not None and b.handle is not None
    assert h.clients.stats() == {
        "generations": 1,
        "references": 2,
        "built": 1,
        "closed": 0,
    }, "two runs on one config generation must not build two HTTP pools"
    assert a.handle.live and b.handle.live and len(h.built[0].requests) == 2

    await h.runner.cancel(U1, a.run_id)
    await h.runner.cancel(U1, b.run_id)
    await a.handle.wait(timeout=5)
    await b.handle.wait(timeout=5)
    await h.settle()
    assert h.built[0].closes == 1, "the generation outlived its last run"
    assert h.clients.stats()["generations"] == 0


async def test_a_reload_leaves_the_running_run_on_its_own_generation(
    db: SqliteDatabase,
) -> None:
    """The reason the chosen mechanism is reference counting and not "keep the newest
    generation": the parked run finishes on the credentials it started with, a new run
    after the swap gets the new ones, and each client closes when its own last holder
    ends."""
    h = Harness(db, scripts=stuck_script())
    await h.make_thread()
    parked = await h.submit("parked")
    assert parked.handle is not None and parked.handle.live

    h.store.swap(make_snapshot(version=2, model="m"))
    h.queue_scripts(["fresh answer"])
    fresh_thread = await h.make_thread()
    fresh = await h.assembler.submit(U1, fresh_thread, content="after the reload")

    assert len(h.built) == 2, "a reload must not hand generation 2 the old key"
    assert h.clients.stats()["generations"] == 2
    assert (await h.run_row(parked.run_id)).config_version == 1
    assert (await h.run_row(fresh.run_id)).config_version == 2
    assert h.built[0].closes == 0, "the parked run's client was closed under it"

    await h.finish(fresh)  # generation 2's only holder ends
    assert h.built[1].closes == 1
    assert h.built[0].closes == 0, "generation 1 still has a run"
    assert h.clients.stats()["generations"] == 1

    await h.stop(parked)
    assert h.built[0].closes == 1
    assert h.clients.stats() == {
        "generations": 0,
        "references": 0,
        "built": 2,
        "closed": 2,
    }
    assert h.hub.stats()["recorded_runs"] == 0


async def test_shutdown_closes_referenced_generations_and_further_acquires_refuse(
    db: SqliteDatabase,
) -> None:
    h = Harness(db, scripts=stuck_script())
    await h.make_thread()
    submitted = await h.submit()
    assert submitted.handle is not None
    assert h.clients.stats()["references"] == 1

    # A run still in flight at shutdown: the process is leaving, so its client is
    # closed anyway — and a request racing shutdown must fail loudly rather than
    # build a client no one is left to close.
    await h.clients.aclose()
    assert h.built[0].closes == 1 and h.clients.closed
    with pytest.raises(RuntimeError, match="shutting down"):
        h.clients.acquire(h.store.current)
    await h.runner.cancel(U1, submitted.run_id)
    await submitted.handle.wait(timeout=5)


async def test_a_double_release_cannot_touch_a_rebuilt_generation() -> None:
    """`release` is idempotent, and a stale lease must be inert rather than
    decrementing the count of a *new* client built later for the same version."""
    clients = ProviderClients(factory=lambda _config: TrackedScript(["x"]))
    snapshot = make_snapshot()
    first = clients.acquire(snapshot)
    first.release()
    await clients.settle()
    second = clients.acquire(snapshot)
    first.release()  # the stale lease has nothing left to give back

    assert isinstance(second, ClientLease)
    assert clients.stats() == {
        "generations": 1,
        "references": 1,
        "built": 2,
        "closed": 1,
    }
    await clients.aclose()
    assert clients.stats()["closed"] == 2


def test_aclose_drains_closers_without_liveloading() -> None:
    """Q11's first face, pinned as a regression rather than as a story.

    The shape that wedged: :meth:`ProviderClients._retire` removes a closer from
    ``_closers`` in a *done-callback*, and a finished task's callbacks are scheduled, not
    run. When ``aclose`` was entered with a closer already done — which is the normal
    shutdown case — ``await gather(all-done tasks)`` returned without ever suspending, so
    the drain re-tested a set that nothing on that turn of the loop could empty. The
    process sat at 100% of one core inside a ready-callback, and SIGINT could not end it,
    because the callbacks that would have were the ones being starved.

    Asserted on a **thread** with its own loop and a bounded join, because that is the
    only honest way to test a livelock: an ``asyncio.wait_for`` around the same spinning
    loop cannot fire either, so a "timeout" written the obvious way would hang the suite
    instead of failing it. The main thread's timer is outside the starved loop, so the
    join returns, the assertion says which case is broken, and the daemon thread dies with
    the process if it somehow did not.
    """
    import threading

    outcome: dict[str, Any] = {}

    async def scenario() -> None:
        clients = ProviderClients(factory=lambda _config: TrackedScript())
        lease = clients.acquire(make_snapshot())
        closer = asyncio.create_task(_noop())
        lease.release()  # spawns the real closer, tracked in _closers
        await closer  # now done, with its scheduled callbacks still unrun
        # The state that mattered, stated directly instead of raced for: a tracked closer
        # whose task is complete while its removal is still a queued callback. Reaching it
        # by timing the release race is possible (that is how the suite hit it) and is not
        # what this test is about — the drain's termination is.
        for task in list(clients._closers):
            if not task.done():
                await task
        assert clients._closers and all(t.done() for t in clients._closers)
        await clients.aclose()
        outcome["closed"] = clients.stats()["closed"]
        outcome["remaining"] = len(clients._closers)

    async def _noop() -> None:
        return None

    def runner() -> None:
        try:
            asyncio.run(scenario())
        except BaseException as exc:  # noqa: BLE001 - reported to the asserting thread
            outcome["error"] = exc

    thread = threading.Thread(target=runner, daemon=True)
    thread.start()
    thread.join(timeout=15.0)
    assert not thread.is_alive(), (
        "ProviderClients.aclose did not return: the closer drain is spinning again "
        "(see docs/plan.md §13.2-Q11)"
    )
    assert "error" not in outcome, outcome["error"]
    assert outcome["remaining"] == 0
    assert outcome["closed"] >= 1


async def test_a_client_without_a_release_method_is_still_released() -> None:
    """The ModelClient protocol does not require ``aclose`` (the scripted client owns
    nothing), so the lease must not assume the coroutine exists."""
    built: list[ScriptedModelClient] = []

    def factory(_config: Any) -> ScriptedModelClient:
        client = ScriptedModelClient(["x"])
        built.append(client)
        return client

    clients = ProviderClients(factory=factory)
    lease = clients.acquire(make_snapshot())
    assert lease.client is built[0] and lease.version == 1
    lease.release()
    await clients.settle()
    assert clients.stats() == {
        "generations": 0,
        "references": 0,
        "built": 1,
        "closed": 1,
    }


async def test_a_failing_release_does_not_block_the_other_generations() -> None:
    """An ``aclose`` that raises is a logging fact, not a reason to leave the next
    pool open: a dying provider client cannot hold shutdown hostage."""
    built: list[TrackedScript] = []

    def factory(_config: Any) -> TrackedScript:
        snapshot_index = len(built)
        client = ExplodingClient(["x"]) if snapshot_index == 0 else TrackedScript(["y"])
        built.append(client)
        return client

    clients = ProviderClients(factory=factory)
    a = clients.acquire(make_snapshot(version=1))
    b = clients.acquire(make_snapshot(version=2))
    a.release()
    b.release()
    await clients.settle()
    assert built[0].closes == 1, "the exploding client was still attempted"
    assert built[1].closes == 1, "its failure did not strand the healthy one"
    assert clients.stats()["generations"] == 0


# ---------------------------------------------------------------------------
# submit(): the order of writes is the contract
# ---------------------------------------------------------------------------


async def test_a_submit_writes_the_run_row_the_message_and_the_stream(
    db: SqliteDatabase,
) -> None:
    h = Harness(db)
    await h.make_thread()
    submitted = await h.submit("first question")
    assert submitted.started and not submitted.replayed and submitted.error_code is None
    report = await h.finish(submitted)
    assert report.ok

    run = await h.run_row(submitted.run_id)
    assert run.status == "completed" and run.turn_count == 1
    # ⑥: the row's model and config_version are the ones the same snapshot resolved,
    # which is what keeps the loop's `_require_consistent` refusal unreachable.
    assert run.model == h.snap.settings.provider.model_name
    assert run.config_version == h.snap.version

    rows = await h.rows()
    assert [row.role for row in rows] == ["user", "assistant"]
    assert rows[0].run_id == submitted.run_id
    assert strip_time_suffix(str(rows[0].parts[0].payload["text"])) == "first question"
    assert rows[1].run_id == submitted.run_id

    ui = await h.stored()
    assert [row.event_type for row in ui] == [
        "run.started",
        "message.started",
        "text.delta",
        "message.completed",
        "run.finished",
    ]
    assert {row.run_id for row in ui} == {submitted.run_id}
    everything = await h.stored(visibility=None)
    assert h.hub.stats() == {
        "threads": 0,
        "subscribers": 0,
        "recorded_runs": 0,
        "published_events": len(everything),
    }
    assert len(everything) > len(ui), "run.status is internal (§4's INTERNAL_EVENTS)"


async def test_user_rows_land_with_exactly_one_wall_clock_suffix(
    db: SqliteDatabase,
) -> None:
    """The system prompt carries no clock, so every persisted user row — submit body
    and steering note alike — ends with :func:`format_time_suffix`'s one line. The
    format is a wire contract (the web client strips it for display and renders the
    instant as a bubble timestamp), so both ends pin it: the exact suffix computed from
    the harness clock, and the regex mirror ``strip_time_suffix`` shares with the
    frontend. And one write means one suffix: replay returns the stored row, it does
    not re-derive the clock or stack a second line."""
    h = Harness(db, scripts=stuck_script())
    await h.make_thread()
    submitted = await h.submit("what time is it", client_msg_id="cid")
    stored = str((await h.rows())[0].parts[0].payload["text"])
    suffix = format_time_suffix(h.clock.now().astimezone())
    assert stored == "what time is it" + suffix
    assert TIME_SUFFIX_RE.search(stored) is not None
    assert TIME_SUFFIX_RE.search("what time is it") is None

    again = await h.submit("what time is it", client_msg_id="cid")
    assert again.replayed
    assert str((await h.rows())[0].parts[0].payload["text"]) == stored

    steered = await h.assembler.steer(U1, h.thread_id, content="keep it brief")
    assert steered is not None
    note_row = (await h.rows())[-1]
    assert note_row.role == "user"
    assert str(
        note_row.parts[0].payload["text"]
    ) == "keep it brief" + format_time_suffix(h.clock.now().astimezone())
    await h.stop(submitted)


async def test_the_model_sees_the_stored_history_plus_the_new_message(
    db: SqliteDatabase,
) -> None:
    """⑤ then ⑦: the loop never re-reads history mid-run (invariant #1), so whatever
    is handed over is what gets asked. The earlier rows come from the log in ``seq``
    order and the submitted text is appended verbatim — not stripped, not truncated
    (the wall-clock suffix rides with it; the *user's words* survive byte-for-byte,
    trailing spaces included)."""
    h = Harness(db)
    await h.make_thread()
    await h.messages.append(
        U1,
        h.thread_id,
        role="assistant",
        parts=[PartInput(type="text", payload={"text": "an earlier answer"})],
    )
    await h.messages.append(
        U1,
        h.thread_id,
        role="user",
        parts=[PartInput(type="text", payload={"text": "an earlier question"})],
    )
    submitted = await h.submit("and then?  ")
    await h.finish(submitted)

    messages = h.built[0].requests[0].messages
    assert messages[0].role == "system", "§4: the system prompt leads"
    texts = [message.content for message in messages[1:]]
    assert strip_time_suffix(texts[-1]) == "and then?  "
    assert texts[:2] == ["an earlier answer", "an earlier question"]
    assert messages[-1].role == "user"


async def test_the_run_row_records_the_resolved_model_not_the_provider_default(
    db: SqliteDatabase,
) -> None:
    """⑥'s reason to read ``builder.params`` instead of ``settings.provider``: a thread
    may pick any model in the allow-set (§7), and then the two answers differ. The loop
    refuses a row that disagrees with the snapshot its builder came from
    (``_require_consistent``), so writing the provider default here would turn every
    thread-level model choice into a ``failed/internal_error`` run — a wiring bug
    reproduced on every request, and invisible on a single-model config."""
    h = Harness(db, snapshot=make_snapshot(model="m", allowed_models=["m", "m-big"]))
    await h.make_thread(model="m-big")
    submitted = await h.submit("which model?")
    report = await h.finish(submitted)
    assert report.ok, report.error_code

    run = await h.run_row(submitted.run_id)
    assert run.model == "m-big", "the row must record what the run will actually ask"
    assert run.config_version == h.snap.version
    assert h.built[0].requests[0].model == "m-big"
    started = [
        row
        for row in await h.stored(visibility=None)
        if row.event_type == "run.started"
    ]
    assert started[0].payload["model"] == "m-big"


async def test_a_repeated_client_msg_id_answers_the_same_run_and_writes_nothing(
    db: SqliteDatabase,
) -> None:
    """§7's idempotency — and the reason the replay lookup runs *before* the
    concurrency guard: the retried POST typically arrives while its own run is still
    going, and answering it with a 409 about its own run is not idempotency."""
    h = Harness(db, scripts=stuck_script())
    await h.make_thread()
    first = await h.submit("the only one", client_msg_id="cid-1")
    again = await h.submit("the only one", client_msg_id="cid-1")

    assert again.replayed and not again.started and again.handle is None
    assert again.run_id == first.run_id and again.message_id == first.message_id
    assert await h.user_texts() == ["the only one"]
    assert len(await h.runs.list_by_thread(U1, h.thread_id)) == 1
    assert h.clients.stats()["built"] == 1, "a replay must not acquire a client"
    assert h.runner.live_ids == (first.run_id,)
    await h.stop(first)


async def test_a_replay_of_a_failed_attempt_replays_the_failure(
    db: SqliteDatabase,
) -> None:
    """The key identifies one submission, not one success. Re-running on a retry would
    turn every double-click after a completed run into a second answer, so the honest
    answer is the same run — whose stream already says why it failed. Recovery is a new
    ``client_msg_id``, and the guard does not block it (the failed row is terminal)."""
    h = Harness(db)
    await h.make_thread()
    doomed = await h.refusing_assembler().submit(
        U1, h.thread_id, content="retry me", client_msg_id="cid"
    )
    assert not doomed.started and doomed.error_code == "internal_error"

    h.assembler = h._assembler(h.runner)
    again = await h.submit("retry me", client_msg_id="cid")
    assert again.replayed and again.run_id == doomed.run_id
    assert await h.user_texts() == ["retry me"]

    fresh = await h.submit("retry me", client_msg_id="cid-2")
    assert fresh.started and fresh.run_id != doomed.run_id
    await h.finish(fresh)


async def test_two_concurrent_submits_cannot_both_start_a_run(
    db: SqliteDatabase,
) -> None:
    """The guard is check-then-act, so the gate is what makes it mean anything.

    Both submits are parked at the *same* moment the race would happen — inside the
    active-run read, before either run row exists. Serialized, exactly one run starts
    and the other is told why; without the gate both would read "nothing active" and
    both would start, interleaving two conversations into one thread's history.
    """
    h = Harness(db, scripts=[*stuck_script(), *stuck_script()])
    await h.make_thread()
    release = asyncio.Event()
    calls = []

    class SlowGuard(RunRepo):
        """Delegates everything, but makes the guard read observable and slow."""

        def __init__(self, inner: RunRepo) -> None:
            self._inner = inner

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

        async def active_for(
            self, principal: Principal, thread_id: Any, *, root_only: bool = False
        ) -> Any:
            calls.append(thread_id)
            await release.wait()
            # Forwarded, not dropped: `submit` asks the all-runs question and must keep getting
            # the real answer through the double's passthrough.
            return await self._inner.active_for(
                principal, thread_id, root_only=root_only
            )

    runs = SlowGuard(h.runs)
    h.runs = runs
    # The supervisor has to be the double-wrapped one too, or `h.runner` would be a
    # manager that never saw this run and every registry assertion would read empty.
    h.runner = manager = RunManager(runs, events=h.hub)
    h.assembler = RunAssembler(
        h.store,
        threads=h.threads,
        runs=runs,
        messages=h.messages,
        usage=h.usage,
        hub=h.hub,
        runner=manager,
        clients=h.clients,
        clock=h.clock,
    )

    first = asyncio.create_task(
        h.assembler.submit(U1, h.thread_id, content="one"), name="submit-a"
    )
    second = asyncio.create_task(
        h.assembler.submit(U1, h.thread_id, content="two"), name="submit-b"
    )
    # Poll for one submit to reach the guard rather than sleeping a guess: on a loaded
    # machine a fixed sleep is a flake with a comment attached. *Which* submit wins the
    # gate is not decided by creation order — both await a thread read through the
    # executor first — so every assertion below is about the pair, not about `first`.
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 5
    while not calls and loop.time() < deadline:
        await asyncio.sleep(0.005)
    assert calls, "neither submit reached the guard"
    # The other one is queued on the gate and cannot reach the guard until the holder is
    # done — no amount of waiting changes that, which is the property under test.
    await asyncio.sleep(0.05)
    assert len(calls) == 1, (
        "both submits reached the guard while neither had written a row"
    )
    release.set()

    outcomes = await asyncio.gather(first, second, return_exceptions=True)
    winners = [o for o in outcomes if isinstance(o, SubmittedRun)]
    refused = [o for o in outcomes if isinstance(o, ConflictError)]
    assert len(winners) == 1 and len(refused) == 1, outcomes
    a = winners[0]
    assert a.started
    assert refused[0].details["run_id"] == a.run_id
    # Both submits ran, in order: the guard was read twice, the second read seeing the
    # winner's row.
    assert len(calls) == 2, calls
    assert h.runner.live_ids == (a.run_id,), "exactly one run is supervised"
    assert a.handle is not None and a.handle.live
    assert len(await h.runs.list_by_thread(U1, h.thread_id)) == 1
    assert len(h.assembler._gate) == 0, "the gate leaked an entry for this thread"
    await h.stop(a)


async def test_a_whitespace_client_msg_id_is_not_a_key(db: SqliteDatabase) -> None:
    """A key of ``" "`` is truthy and used to reach the repository's own guard, which
    raises a plain ``ValueError`` — a 500 for what is a client typo. Trimmed to "no
    key" instead: the submit proceeds, and a later retry with a real key still works.
    """
    h = Harness(db)
    await h.make_thread()
    first = await h.submit("hi", client_msg_id="   ")
    assert first.started and not first.replayed
    rows = await h.rows()
    assert rows[0].client_msg_id is None, "a blank key must not be stored as one"
    await h.finish(first)

    again = await h.submit("hi again", client_msg_id=" real ")
    assert again.started
    rows = await h.rows()
    assert [row.client_msg_id for row in rows if row.role == "user"] == [None, "real"]
    await h.finish(again)


async def test_an_oversized_message_is_refused_before_any_row(
    db: SqliteDatabase,
) -> None:
    """Stored verbatim and replayed into every later request of the thread, so one
    enormous turn would degrade that thread for its whole life. The bound is this
    layer's, not the schema's: the CLI and resume paths get the same answer."""
    h = Harness(db)
    await h.make_thread()
    with pytest.raises(InvalidRequestError) as raised:
        await h.submit("x" * (assembly_mod.MAX_CONTENT_CHARS + 1))
    assert raised.value.details == {
        "field": "content",
        "max": assembly_mod.MAX_CONTENT_CHARS,
        "given": assembly_mod.MAX_CONTENT_CHARS + 1,
    }
    assert await h.rows() == [] and h.clients.stats()["built"] == 0


async def test_a_second_message_on_a_busy_thread_is_refused_before_any_row(
    db: SqliteDatabase,
) -> None:
    h = Harness(db, scripts=stuck_script())
    await h.make_thread()
    first = await h.submit("parked")

    with pytest.raises(ConflictError) as raised:
        await h.submit("queued behind it")

    assert raised.value.http_status == 409
    assert raised.value.details["run_id"] == first.run_id
    assert "steer" in str(raised.value.details["use_instead"]), "§7's real answer"
    assert await h.user_texts() == ["parked"], "a refusal writes nothing"
    assert len(await h.runs.list_by_thread(U1, h.thread_id)) == 1
    assert h.clients.stats()["built"] == 1
    await h.stop(first)


async def test_foreign_missing_or_archived_threads_are_answered_before_any_write(
    db: SqliteDatabase,
) -> None:
    h = Harness(db)
    foreign = await h.make_thread(principal=U2)
    with pytest.raises(NotFoundError):
        await h.assembler.submit(U1, foreign, content="not mine")
    assert await h.messages.list(U2, foreign) == []

    archived = await h.make_thread(archived=True)
    with pytest.raises(ConflictError, match="archived"):
        await h.submit("too late")

    unknown = await h.threads.create(U1, model="m", permission_mode="default")
    await h.threads.archive(U1, unknown.id)
    with pytest.raises(NotFoundError):
        await h.assembler.submit(U1, "0" * 8, content="nothing")
    assert await h.messages.list(U1, archived) == []


def _stage_kwargs(aid: str, *, media: str, name: str) -> dict[str, Any]:
    return {
        "display_name": name,
        "media_type": media,
        "size": 7,
        "sha256": hashlib.sha256(name.encode()).hexdigest(),
        "workdir_path": f"attachments/x/{aid}/{name}",
        "attachment_id": aid,
    }


async def test_attachments_are_consumed_parts_written_and_the_model_is_told(
    db: SqliteDatabase,
) -> None:
    """T14.5's full arc at the assembly seam: validate → append → consume, in
    that order, with one visible consequence — the opening turn carries the
    `<file path=…>` line, so "附件可用" lands the moment the row does (the
    image-modality rules are T14.7; the text reference is already here)."""
    h = Harness(db)
    thread_id = await h.make_thread()
    png = await h.attachments.stage(
        U1, thread_id, **_stage_kwargs("aid-png", media="image/png", name="pic.png")
    )
    md = await h.attachments.stage(
        U1, thread_id, **_stage_kwargs("aid-md", media="text/markdown", name="n.md")
    )
    assert png.status == ATTACHMENT_STAGED

    submitted = await h.submit("look at these", attachments=[png.id, md.id])
    await h.finish(submitted)

    rows = await h.messages.list(U1, thread_id)
    user_rows = [r for r in rows if r.role == "user"]
    assert len(user_rows) == 1
    parts = user_rows[-1].parts
    assert [p.type for p in parts] == ["text", "image", "file"], (
        "image label follows the sniffed media_type; caller order is parts order"
    )
    assert parts[1].payload["attachment_id"] == png.id
    assert parts[1].payload["workdir_path"].endswith("pic.png")
    assert parts[1].payload["name"] == "pic.png"
    assert parts[1].artifact_id is None  # ADR-016: uploads are not artifacts

    # consumed exactly once, and the response is the ordinary 202 shape
    png_after = await h.attachments.get(U1, png.id)
    md_after = await h.attachments.get(U1, md.id)
    assert png_after is not None and png_after.status == ATTACHMENT_CONSUMED
    assert md_after is not None and md_after.status == ATTACHMENT_CONSUMED
    assert submitted.replayed is False

    asked = [m for m in h.built[0].requests[0].messages if m.role == "user"]
    # T14.7 shape: the opening turn carries the 清点段 (this harness's
    # snapshot gates no model for images, so the PNG's fate is named) — and
    # it renders from the row through the history renderer, byte-pinned.
    assert asked[-1].image_parts == ()
    # the row's text part is "look at these" + the wall-clock line; the 清点段
    # renders after it, so the byte-pin spells the suffix in place.
    assert asked[-1].content == (
        "look at these" + format_time_suffix(h.clock.now().astimezone()) + "\n"
        "<attachments count=2>\n"
        '- name="pic.png" media="image/png" bytes=7'
        ' path="attachments/x/aid-png/pic.png" status=skipped_model_not_vision\n'
        '- name="n.md" media="text/markdown" bytes=7'
        ' path="attachments/x/aid-md/n.md" status=file\n'
        "</attachments>"
    ), "the opening turn renders from the row through the history renderer"


async def test_attachment_refusals_write_nothing(
    db: SqliteDatabase,
) -> None:
    """Every refusal names its reason and leaves the thread untouched (no
    message, no run, no consumption): unknown id, foreign thread, repeated
    id, blank id, and a count past the snapshot's bound — checked against a
    generation with max_per_message=1 so the value is proven to come from the
    snapshot, not from a constant."""
    h = Harness(db, snapshot=make_snapshot(max_per_message=1))
    thread_id = await h.make_thread()
    other = await h.threads.create(U1, model="m", permission_mode="default")
    foreign = await h.attachments.stage(
        U1, other.id, **_stage_kwargs("aid-f", media="text/plain", name="f.txt")
    )
    mine = await h.attachments.stage(
        U1, thread_id, **_stage_kwargs("aid-m", media="text/plain", name="m.txt")
    )

    cases: list[tuple[list[str], str]] = [
        (["ghost"], "unknown_attachment"),
        ([foreign.id], "attachment_wrong_thread"),
        ([mine.id, mine.id], "duplicate_attachment"),
        (["  "], "invalid_attachment_ref"),
        ([mine.id, foreign.id], "too_many_attachments"),
    ]
    for ids, reason in cases:
        with pytest.raises(InvalidRequestError) as raised:
            await h.submit("with files", attachments=ids)
        assert raised.value.details["reason"] == reason, ids
        assert raised.value.details["field"] == "attachments", ids
    assert await h.user_texts() == []
    # still staged: refusals consumed nothing
    mine_after = await h.attachments.get(U1, mine.id)
    assert mine_after is not None and mine_after.status == ATTACHMENT_STAGED
    # and a message with no attachments is untouched by any of this
    ok = await h.submit("plain")
    await h.finish(ok)


async def test_a_consumed_attachment_cannot_enter_a_second_message(
    db: SqliteDatabase,
) -> None:
    """Absorbing-terminal, told to the user: the row of record is why a retry
    with the SAME id answers ``attachment_consumed`` rather than silently
    double-referencing the bytes."""
    h = Harness(db)
    thread_id = await h.make_thread()
    rec = await h.attachments.stage(
        U1, thread_id, **_stage_kwargs("aid-1", media="image/jpeg", name="a.jpg")
    )
    first = await h.submit("take a", attachments=[rec.id])
    await h.finish(first)

    with pytest.raises(InvalidRequestError) as raised:
        await h.submit("again?", attachments=[rec.id])
    assert raised.value.details["reason"] == "attachment_consumed"
    assert len(await h.user_texts()) == 1  # the refusal wrote nothing new


async def test_the_idempotent_replay_never_consumes_or_writes_parts_again(
    db: SqliteDatabase,
) -> None:
    """§7's replay contract with attachments: the second POST with the same
    key short-circuits at step 3 — no second consume, no second row. (The
    duplicate-loser race *inside* the gate is covered by the retire path
    tests; it returns before consume for the same reason: consume sits after
    append.)"""
    h = Harness(db)
    await h.make_thread()
    rec = await h.attachments.stage(
        U1, h.thread_id, **_stage_kwargs("aid-r", media="text/plain", name="r.txt")
    )
    first = await h.submit("once", attachments=[rec.id], client_msg_id="cid-1")
    await h.finish(first)
    second = await h.submit("once", attachments=[rec.id], client_msg_id="cid-1")
    assert second.replayed and second.run_id == first.run_id
    assert len(await h.user_texts()) == 1
    rec_after = await h.attachments.get(U1, rec.id)
    assert rec_after is not None and rec_after.status == ATTACHMENT_CONSUMED
    assert len(h.built[0].requests) == 1  # no provider request from a replay


async def _stage_image(
    h: Harness,
    thread_id: str,
    aid: str,
    name: str,
    data: bytes,
    *,
    media: str = "image/png",
):
    """Stage a row AND write the bytes where the endpoint would have (T14.3
    order inverted is fine here: the sweep's freshness guard is not under
    test, the render path is)."""
    rec = await h.attachments.stage(
        U1,
        thread_id,
        display_name=name,
        media_type=media,
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        workdir_path=f"attachments/{thread_id}/{aid}/{name}",
        attachment_id=aid,
    )
    assert h.data_dir is not None, "image tests must build the harness with a data_dir"
    target = h.data_dir / "workspaces" / "u1" / rec.workdir_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return rec


async def test_gated_images_reach_the_model_and_history_stays_text(
    db: SqliteDatabase, tmp_path: Path
) -> None:
    """T14.7's two rulings in one arc: the opening turn carries the bytes as
    image parts (plus the manifest, injected ones included); the NEXT run
    re-renders those very rows as text-only `<file>` references — history
    never re-mounts images, and that is structural (no decisions are handed
    to a history render), not a rule somebody remembered."""
    h = Harness(
        db,
        snapshot=make_snapshot(image_models=["m"]),
        scripts=("one", "two"),
        data_dir=tmp_path / "data",
    )
    tid = await h.make_thread()
    a = await _stage_image(h, tid, "img-a", "a.png", b"AAA")
    b = await _stage_image(h, tid, "img-b", "b.png", b"BBB")

    first = await h.submit("look", attachments=[a.id, b.id])
    await h.finish(first)
    opening = h.built[0].requests[0].messages[-1]
    assert [p.data_base64 for p in opening.image_parts] == [
        base64.b64encode(b"AAA").decode(),
        base64.b64encode(b"BBB").decode(),
    ]
    assert all(p.media_type == "image/png" for p in opening.image_parts)
    assert opening.content.count("status=injected") == 2

    second = await h.submit("and?")
    await h.finish(second)
    # the first run's lease release closed its client (T5.2a: 归零才 aclose),
    # so the second run speaks through a fresh one
    users = [m for m in h.built[-1].requests[0].messages if m.role is ModelRole.USER]
    assert len(users) == 2
    assert not users[0].image_parts  # the image-bearing row, re-rendered: text only
    assert '<file path="attachments/' in users[0].content
    assert "<attachments count=" not in users[0].content  # no manifest on history
    assert strip_time_suffix(users[1].content) == "and?"


async def test_a_non_vision_model_gets_the_manifest_only(
    db: SqliteDatabase, tmp_path: Path
) -> None:
    """The capability gate (ADR-016 ruling ②): the default deployment has an
    empty image_models list, so bytes are never read, no image parts exist,
    and the manifest — the model's only channel — says exactly why."""
    h = Harness(db, scripts=("ok",), data_dir=tmp_path / "data")
    tid = await h.make_thread()
    a = await _stage_image(h, tid, "img-x", "x.png", b"XXX")

    submitted = await h.submit("look", attachments=[a.id])
    await h.finish(submitted)
    opening = h.built[0].requests[0].messages[-1]
    assert opening.image_parts == ()
    assert "status=skipped_model_not_vision" in opening.content
    assert 'path="attachments/' in opening.content  # the address survives


async def test_the_cap_picks_by_upload_order_not_part_order(
    db: SqliteDatabase, tmp_path: Path
) -> None:
    """ADR-016 ruling ①: "最多3张最先上传" — with cap=1 the FIRST-uploaded
    image wins even when the caller lists the newer one first; the loser's
    manifest line names the cap. Placement follows part order, selection
    follows (created_at, id): two orders, two owners."""
    h = Harness(
        db,
        snapshot=make_snapshot(image_models=["m"], max_images_per_message=1),
        scripts=("ok",),
        data_dir=tmp_path / "data",
    )
    tid = await h.make_thread()
    older = await _stage_image(h, tid, "img-old", "old.png", b"OLD")
    newer = await _stage_image(h, tid, "img-new", "new.png", b"NEW")

    submitted = await h.submit("look", attachments=[newer.id, older.id])
    await h.finish(submitted)
    opening = h.built[0].requests[0].messages[-1]
    assert [p.data_base64 for p in opening.image_parts] == [
        base64.b64encode(b"OLD").decode()
    ]
    # manifest order follows the message's part order: newer first
    lines = [ln for ln in opening.content.splitlines() if ln.startswith("- ")]
    assert (
        lines[0].startswith('- name="new.png"') and "skipped_over_image_cap" in lines[0]
    )
    assert lines[1].startswith('- name="old.png"') and "status=injected" in lines[1]


async def test_a_missing_file_degrades_and_the_run_still_happens(
    db: SqliteDatabase, tmp_path: Path
) -> None:
    """An attachment must never fail a run: bytes gone (user edited their
    workspace — ADR-016's admitted mutability) degrade to a text line with
    an honest status, and the run completes normally."""
    h = Harness(
        db,
        snapshot=make_snapshot(image_models=["m"]),
        scripts=("ok",),
        data_dir=tmp_path / "data",
    )
    tid = await h.make_thread()
    rec = await h.attachments.stage(
        U1,
        tid,
        display_name="ghost.png",
        media_type="image/png",
        size=3,
        sha256="ab" * 32,
        workdir_path=f"attachments/{tid}/img-g/ghost.png",
        attachment_id="img-g",
    )
    # deliberately no file on disk
    submitted = await h.submit("look", attachments=[rec.id])
    await h.finish(submitted)
    opening = h.built[0].requests[0].messages[-1]
    assert opening.image_parts == ()
    assert "status=skipped_read_failed" in opening.content
    run_row = await h.runs.get(U1, submitted.run_id)
    assert run_row is not None and run_row.status == "completed"


async def test_an_assembler_without_the_ledger_refuses_attachments_loudly(
    db: SqliteDatabase,
) -> None:
    """``attachments=None`` is a harness without upload wiring — the refusal
    is readable and named, never a silent drop (the argument the old 422 made
    about the field, kept about the seam)."""
    h = Harness(db)
    h.assembler = RunAssembler(
        h.store,
        threads=h.threads,
        runs=h.runs,
        messages=h.messages,
        usage=h.usage,
        hub=h.hub,
        runner=h.runner,
        clients=h.clients,
        clock=h.clock,
    )
    await h.make_thread()
    with pytest.raises(InvalidRequestError) as raised:
        await h.assembler.submit(U1, h.thread_id, content="x", attachments=["a1"])
    assert raised.value.details["reason"] == "attachments_not_wired"
    assert await h.user_texts() == []


@pytest.mark.parametrize("content", ["", "   ", "\n\t"])
async def test_blank_content_is_refused_without_writing(
    db: SqliteDatabase, content: str
) -> None:
    h = Harness(db)
    await h.make_thread()
    with pytest.raises(InvalidRequestError) as raised:
        await h.submit(content)
    assert raised.value.details == {"field": "content"}
    assert await h.user_texts() == []
    assert h.clients.stats()["built"] == 0, "no client was acquired for a refusal"


async def test_a_thread_naming_an_unallowed_model_is_refused_before_rows(
    db: SqliteDatabase,
) -> None:
    """④ runs before any write, and the translation of
    :class:`app.agent.context.ContextError` (a ``ValueError`` by design — the HTTP
    registry is closed) into an envelope-shaped error lives here so ``POST /threads``
    can reuse the identical mapping."""
    h = Harness(db)
    thread = await h.threads.create(U1, model="forbidden", permission_mode="default")
    with pytest.raises(InvalidRequestError) as raised:
        await h.assembler.submit(U1, thread.id, content="hi")
    assert raised.value.http_status == 400
    assert raised.value.details["context_code"] == "model_not_allowed"
    assert await h.runs.list_by_thread(U1, thread.id) == []
    assert await h.messages.list(U1, thread.id) == []


async def test_a_start_refusal_records_the_run_instead_of_answering_500(
    db: SqliteDatabase,
) -> None:
    """⑧: the client gets a ``run_id`` it can stream, the row is a recorded failure,
    the exception is evidence that went to the log, and both borrowed resources came
    back. T4.5's rule restated — the row is the record, the exception is the proof."""
    h = Harness(db)
    await h.make_thread()
    submitted = await h.refusing_assembler().submit(U1, h.thread_id, content="doomed")

    assert submitted.started is False and submitted.replayed is False
    assert submitted.handle is None and submitted.error_code == "internal_error"
    run = await h.run_row(submitted.run_id)
    assert (run.status, run.error_code) == ("failed", "internal_error")

    stored = await h.stored()
    assert [row.event_type for row in stored] == ["run.failed", "error"]
    assert "assembly_refused" in str(stored[0].payload["notes"])
    assert stored[1].payload["message"] == "The run failed unexpectedly."

    await h.settle()
    assert h.built[0].closes == 1, "a refused start still releases its client"
    assert h.hub.stats()["recorded_runs"] == 0


async def test_a_lost_client_msg_id_race_retires_its_own_run_row(
    db: SqliteDatabase,
) -> None:
    """⑦'s write-side dedupe is the arbiter (one writer, so its transaction sees what
    the earlier read could not). The loser must not leave a ``pending`` row nobody
    supervises, and the caller must still get the winner's run — an idempotency key
    that turns a race into a 409 has bought nothing."""
    h = Harness(db)
    await h.make_thread()
    winner = await h.runs.create(
        U1,
        h.thread_id,
        model=h.snap.settings.provider.model_name,
        max_turns=3,
        config_version=h.snap.version,
    )
    submitted = await h.racing_assembler("m-winner", winner.id).submit(
        U1, h.thread_id, content="double click", client_msg_id="cid-race"
    )

    assert submitted.replayed and not submitted.started
    assert submitted.run_id == winner.id and submitted.message_id == "m-winner"
    assert h.runner.live_ids == (), "the loser is never supervised"

    rows = await h.runs.list_by_thread(U1, h.thread_id)
    losers = [row for row in rows if row.id != winner.id]
    assert len(losers) == 1, "exactly one row was created and retired by this submit"
    assert (losers[0].status, losers[0].error_code) == (
        "cancelled",
        DUPLICATE_CLIENT_MSG,
    )
    # Step 8 pointed the thread at this loser before step 9 found the winner; leaving
    # it there would make `GET /threads/{id}` disagree with the 202 the client got.
    thread = await h.threads.get(U1, h.thread_id)
    assert thread is not None and thread.last_run_id == winner.id
    assert not losers[0].cancel_requested, "a retired race row is not a user cancel"

    await h.settle()
    assert h.built[0].closes == 1
    assert h.hub.stats()["recorded_runs"] == 0


async def test_history_is_paged_and_an_overlong_thread_is_refused_not_truncated(
    db: SqliteDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bound is a refusal, not a silent cut: a context that quietly drops its
    oldest turns reads to the user as "the agent forgot", which is worse than an
    error — and compaction is T13.x's answer, not this layer's guess. ⑤'s position
    (before any write) is what makes the refusal cheap."""
    h = Harness(db)
    await h.make_thread()
    for index in range(5):
        await h.messages.append(
            U1,
            h.thread_id,
            role="user",
            parts=[PartInput(type="text", payload={"text": f"q{index}"})],
        )
    monkeypatch.setattr(assembly_mod, "HISTORY_PAGE", 2)

    submitted = await h.submit("q5")
    await h.finish(submitted)
    asked = [
        message.content
        for message in h.built[0].requests[0].messages
        if message.role == "user"
    ]
    assert [strip_time_suffix(text) for text in asked] == [
        f"q{index}" for index in range(6)
    ], "paged reads keep order and count"

    monkeypatch.setattr(assembly_mod, "MAX_HISTORY_PAGES", 1)
    with pytest.raises(InvalidRequestError) as raised:
        await h.submit("q6")
    assert raised.value.details["rows_read"] == 2
    assert "T13" in str(raised.value.details["lands_with"])
    # Nothing was written for the refusal: the guard's ordering is the point.
    assert await h.user_texts() == [f"q{index}" for index in range(6)]


async def test_an_unexpected_failure_still_retires_the_row_and_propagates(
    db: SqliteDatabase,
) -> None:
    """The outer guard: the run row exists before the message write, so any failure in
    between must not leave a ``pending`` row for the next boot to discover — and must
    not be swallowed on the way, because the caller is the one who can say what
    happened. Row recorded, resources returned, original exception intact."""
    h = Harness(db)
    await h.make_thread()

    class Broken(MessageRepo):
        def __init__(self, inner: MessageRepo) -> None:
            self._inner = inner

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

        async def append(self, *args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("the writer died mid-submit")

    with pytest.raises(RuntimeError, match="writer died"):
        await h.with_message_repo(Broken(h.messages)).submit(
            U1, h.thread_id, content="boom"
        )

    rows = await h.runs.list_by_thread(U1, h.thread_id)
    assert len(rows) == 1
    assert (rows[0].status, rows[0].error_code) == ("failed", "internal_error")
    await h.settle()
    assert h.built[0].closes == 1 and h.hub.stats()["recorded_runs"] == 0


async def test_a_retire_failure_does_not_replace_the_evidence(
    db: SqliteDatabase,
) -> None:
    """When even the retirement write fails, the caller still gets the *original*
    exception: swapping it for "could not mark the run failed" would send a client a
    500 about our bookkeeping while the real cause disappears."""

    h = Harness(db)
    await h.make_thread()

    class BlindRuns(RunRepo):
        def __init__(self, inner: RunRepo) -> None:
            self._inner = inner

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

        async def set_status(self, *args: Any, **kwargs: Any) -> Any:
            raise SqliteUsageError("write on a closed database")

    class Broken(MessageRepo):
        def __init__(self, inner: MessageRepo) -> None:
            self._inner = inner

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

        async def append(self, *args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("the writer died mid-submit")

    runs = BlindRuns(h.runs)
    h.runs = runs
    h.assembler = RunAssembler(
        h.store,
        threads=h.threads,
        runs=runs,
        messages=Broken(h.messages),
        usage=h.usage,
        hub=h.hub,
        runner=RunManager(runs, events=h.hub),
        clients=h.clients,
        clock=h.clock,
    )
    with pytest.raises(RuntimeError, match="writer died"):
        await h.assembler.submit(U1, h.thread_id, content="boom")
    rows = await h.runs.list_by_thread(U1, h.thread_id)
    assert len(rows) == 1
    # Still active: the retirement write failed, and that is survivable — the next
    # boot's reclaim is the backstop, which is exactly why swallowing the original
    # exception in favour of "could not mark the run failed" would be worse.
    assert rows[0].status == "pending"


async def test_the_run_task_callback_returns_both_borrowed_objects(
    db: SqliteDatabase,
) -> None:
    """The done-callback is the only thing that gives the client and the recorder back
    on a *successful* run (nothing else in the request path ever sees the run end), so
    its wiring is asserted directly: the cleanup task exists before settling, and the
    client is closed by settling."""
    h = Harness(db)
    await h.make_thread()
    submitted = await h.submit()
    assert submitted.handle is not None
    await submitted.handle.wait(timeout=5)
    # Nothing else in the request path ever sees a run end, so the callback is the only
    # way the lease can be back. Asserted through the count rather than the task list:
    # the drain's own completion races this assertion, the release does not.
    assert h.clients.stats()["references"] == 0, "the run task never returned the lease"
    await h.settle()
    assert h.assembler._cleanup_tasks == set() and h.built[0].closes == 1


async def test_the_cleanup_tasks_are_settled_at_shutdown(db: SqliteDatabase) -> None:
    """A run's done-callback schedules the recorder's final drain; :meth:`settle` is
    what makes that beat the DB close instead of racing it."""
    h = Harness(db, scripts=stuck_script())
    await h.make_thread()
    submitted = await h.submit()
    assert submitted.handle is not None
    await h.runner.cancel(U1, submitted.run_id)
    await submitted.handle.wait(timeout=5)

    recorded_before = await h.stored()
    await h.settle()
    assert await h.stored() == recorded_before, "settle must not invent events"
    assert h.hub.stats()["recorded_runs"] == 0
    assert h.built[0].closes == 1


def test_assembly_imports_do_not_reach_the_http_layer() -> None:
    """§3's layering, checked at the source: the assembly layer is called *by* the
    routes, so importing anything from ``app.api`` (or FastAPI) would invert it — and
    an inverted import is how a route ends up reachable from a run task."""
    import ast
    from pathlib import Path

    tree = ast.parse(Path(assembly_mod.__file__).read_text(encoding="utf-8"))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
        elif isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
    forbidden = ("app.api", "fastapi", "starlette", "httpx")
    assert sorted(m for m in imported if m.startswith(forbidden)) == []


async def test_a_replay_never_touches_the_recorder_registry(db: SqliteDatabase) -> None:
    """The hub's per-run registration is what keeps a supervisor's terminal event
    ordered after the run's own deltas; a replay that acquired one would leave an
    entry nothing ever releases."""
    h = Harness(db, scripts=stuck_script())
    await h.make_thread()
    first = await h.submit("once", client_msg_id="cid")
    await h.submit("once", client_msg_id="cid")
    assert list(h.hub._recorders) == [first.run_id]
    await h.stop(first)
    assert h.hub.stats()["recorded_runs"] == 0


def test_lease_release_is_the_only_owner_of_its_count() -> None:
    """A lease is inert after release, and :class:`ClientLease` exposes the generation
    it came from — the audit field T13.5's leak audit will want."""
    clients = ProviderClients(factory=lambda _config: TrackedScript(["x"]))
    lease = clients.acquire(make_snapshot(version=3))
    assert lease.version == 3 and not lease.released
    lease.release()
    assert lease.released
    lease.release()
    assert clients.stats()["generations"] == 0


async def test_cancelled_request_task_does_not_cancel_the_run(
    db: SqliteDatabase,
) -> None:
    """§7's 断开 ≠ 取消, at the assembly boundary: the endpoint answers 202 without
    awaiting the run, so whatever the request task does afterwards (including being
    cancelled by a disconnect) must leave the supervised run running."""
    h = Harness(db, scripts=stuck_script())
    await h.make_thread()
    submitted = await h.submit()
    assert submitted.handle is not None and submitted.handle.live

    # Simulate the request coroutine going away mid-flight.
    async def caller() -> None:
        await asyncio.sleep(30)

    task = asyncio.create_task(caller())
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert submitted.handle.live, "the run outlived the request that started it"
    await h.stop(submitted)


# ---------------------------------------------------------------------------
# resume: the four checks before a parked run is rebuilt (T8.2)
# ---------------------------------------------------------------------------


async def test_resume_refuses_a_run_that_is_not_parked(db: SqliteDatabase) -> None:
    """A run in any other state has an owner somewhere — a live task, a terminal record,
    or a ``pending`` row that never asked anything. Resuming it would be a second writer
    of one conversation (invariant #1), so the answer is a reason, not an exception."""
    h = Harness(db, scripts=stuck_script())
    await h.make_thread()
    submitted = await h.submit()
    assert submitted.started
    await asyncio.sleep(0.02)  # the task reaches _announce_running: ``pending`` is not
    #                                    the state under test here.
    # Still ``running`` (the script is parked mid-stream), never ``awaiting_input``.
    result = await h.assembler.resume(U1, submitted.run_id)
    assert not result.started and result.reason == "running", result
    report = await h.stop(submitted)
    assert report.status is not None
    again = await h.assembler.resume(U1, submitted.run_id)
    assert not again.started and again.reason == report.status.value, again


async def test_resume_refuses_a_run_supervised_here(db: SqliteDatabase) -> None:
    """The restart case is defined by the *absence* of a task. When one exists, the wake-up
    already happened through the future, and a second spec for the same row is exactly the
    collision :meth:`RunManager.start` refuses — reported as ``live`` rather than as a 409
    on a request whose answer definitely landed."""
    h = Harness(db, scripts=stuck_script())
    await h.make_thread()
    submitted = await h.submit()
    assert submitted.handle is not None
    await asyncio.sleep(0.02)
    await h.runs.set_status(U1, submitted.run_id, "awaiting_input")
    result = await h.assembler.resume(U1, submitted.run_id)
    assert not result.started and result.reason == "live", result
    await h.stop(submitted)


async def test_resume_refuses_an_archived_thread(db: SqliteDatabase) -> None:
    """A closed conversation is not continued by an approval that arrived late; the answer
    is still recorded (that write happened before this call), only the run is not."""
    h = Harness(db, scripts=stuck_script())
    run_id = await parked_run(h, archived=True)
    result = await h.assembler.resume(U1, run_id)
    assert not result.started and result.reason == "thread_archived", result


async def test_resume_refuses_a_run_that_belongs_to_another_run(
    db: SqliteDatabase,
) -> None:
    """T10.3: only a root run is rebuilt here — and the refusal is the safe half of a rule.

    Everything :meth:`RunAssembler.resume` reads to rebuild a run is the *user's* assembly:
    the thread row's model and mode, the generation's whole registry, the code's persona, the
    thread's history with subagent rows filtered out. A subagent is none of those; running its
    row through this path would spend a real provider request under an authority its own
    definition never granted, and every column of the result would still read plausibly.

    The honest recovery already exists one level up: T8.2 re-dispatches a ``self_bounded``
    ``task`` call from the parent, and the parent derives a fresh child. So the answer here is
    ``subagent`` — the wait stays durable, the answer stays recorded, nothing runs.
    """
    h = Harness(db, scripts=["should never be asked"])
    thread = await h.make_thread()
    parent = await h.runs.create(
        U1,
        thread,
        model=h.snap.settings.provider.model_name,
        max_turns=5,
        config_version=h.snap.version,
    )
    child = await h.runs.create(
        U1,
        thread,
        model=h.snap.settings.provider.model_name,
        max_turns=5,
        config_version=h.snap.version,
        parent_run_id=parent.id,
        agent_name="reader",
    )
    await h.runs.set_status(U1, child.id, "awaiting_input")

    result = await h.assembler.resume(U1, child.id)
    assert not result.started and result.reason == "subagent", result
    assert h.runner.live(child.id) is None
    # Nothing was assembled at all: no lease, so no provider client built, so no request the
    # refused child could have spent (the refusal sits before the acquire for that reason).
    assert h.built == [], "a refused resume must not acquire a provider client"
    # The parked child is still a row a later read can find; the parent is untouched.
    parked = await h.runs.get(U1, child.id)
    root = await h.runs.get(U1, parent.id)
    assert parked is not None and root is not None
    assert parked.status == "awaiting_input" and root.status == "pending"


async def test_resume_reports_unwired_tools_instead_of_starting_a_hollow_run(
    db: SqliteDatabase,
) -> None:
    """This harness assembles without the tool wiring (the way ``main`` does when a
    deployment omits it). A resumed run whose parked call cannot be dispatched would be
    re-asking a question its dispatcher cannot park — so the answer is ``tools_unwired``,
    not a turn that fails with ``not_wired``."""
    h = Harness(db, scripts=stuck_script())
    run_id = await parked_run(h)
    result = await h.assembler.resume(U1, run_id)
    assert not result.started and result.reason == "tools_unwired", result


async def test_resume_refuses_a_run_whose_model_no_longer_exists(
    db: SqliteDatabase,
) -> None:
    """The fourth check, and the only one that writes: a row naming a model the current
    generation does not resolve is retired to ``not_resumable`` rather than driven under
    capabilities its own transcript contradicts (``_require_consistent``'s model half,
    which no restart excuses)."""
    h = Harness(db, scripts=stuck_script())
    run_id = await parked_run(h)
    await h.db.write(
        lambda conn: conn.execute(
            "UPDATE run SET model = 'a-model-that-gone' WHERE id = ?", (run_id,)
        )
    )
    result = await h.assembler.resume(U1, run_id)
    assert not result.started and result.reason == "model_changed", result
    row = await h.run_row(run_id)
    assert row.status == "failed" and row.error_code == NOT_RESUMABLE, row
    # And the events say so: a client watching the stream learns the run ended, instead of
    # staring at an ``awaiting_input`` row that will never move.
    stored = await h.stored()
    failed = [e for e in stored if e.event_type == "run.failed"]
    assert failed and failed[-1].payload["error_code"] == NOT_RESUMABLE, stored[-3:]


async def parked_run(h: Harness, *, archived: bool = False) -> str:
    """A thread with an ``awaiting_input`` run and **no task here** — the state a restart
    leaves behind, built without submitting (a submitted run is live, and ``live`` is a
    different check)."""
    thread = await h.make_thread()
    run = await h.runs.create(
        U1,
        thread,
        model=h.snap.settings.provider.model_name,
        max_turns=5,
        config_version=h.snap.version,
    )
    await h.runs.set_status(U1, run.id, "awaiting_input")
    if archived:
        # After the row exists: creating a run on a closed thread is refused (T5.2b), and
        # "the thread was closed while the question was open" is the state under test.
        await h.threads.archive(U1, thread)
    return run.id


def test_resumable_calls_take_their_arguments_from_the_history() -> None:
    """The pure half of the resume: pending rows select the calls, the assistant part
    supplies their arguments.

    Verbatim matters — the user approved the string the model wrote, and re-serializing a
    stored dict could present (and then run) a slightly different call than the one that
    was answered. A pending row whose call is not in the conversation is *counted*, not
    dispatched: a stray tool message makes every later request for the thread invalid.
    """
    parked = ModelToolCall(id="p1", name="bash", arguments='{"command":"git status"}')
    history = [
        ModelMessage.user("go"),
        ModelMessage.assistant("checking", [parked]),
    ]
    calls, row_ids, unattributed = _resumable_calls(
        history,
        [
            _row(1, "p1", "pending"),
            _row(2, "p2", "completed"),
            _row(3, "gone", "pending"),
        ],
    )
    assert calls == (parked,) and row_ids == {"p1": 1} and unattributed == 1
    # Nothing pending: a run whose calls all reached a terminal state resumes as a plain
    # continuation, with the repair pass filling whatever hole is left.
    assert _resumable_calls(history, [_row(2, "p1", "denied")]) == ((), {}, 0)


def _row(row_id: int, call_id: str, status: str) -> Any:
    from app.db.tool_calls import ToolCallRecord

    return ToolCallRecord(
        id=row_id,
        run_id="r1",
        call_id=call_id,
        tool_name="bash",
        namespace="builtin",
        kind="exec",
        args={},
        status=status,
        started_at=None,
        finished_at=None,
        duration_ms=None,
        exit_code=None,
        artifact_id=None,
        permission_effect=None,
        rule_source=None,
        grant_scope=None,
        error_message=None,
    )


async def test_resume_of_a_run_that_does_not_exist_is_not_found(
    db: SqliteDatabase,
) -> None:
    """§8.2 on the continuation path: a run this caller cannot name is absent, not
    refused-with-a-reason — the difference matters because a reason would confirm that
    someone else's run id exists."""
    h = Harness(db, scripts=stuck_script())
    await h.make_thread()
    with pytest.raises(NotFoundError):
        await h.assembler.resume(U1, "11111111-1111-7111-8111-111111111111")


async def test_resume_of_a_run_whose_thread_vanished_is_not_found(
    db: SqliteDatabase,
) -> None:
    """The same answer for the row underneath it: with the thread gone there is no
    conversation to continue, and no partial write happens on the way to that conclusion."""
    h = Harness(db, scripts=stuck_script())
    run_id = await parked_run(h)
    await h.db.write(
        lambda conn: conn.execute(
            "DELETE FROM thread WHERE id = (SELECT thread_id FROM run WHERE id = ?)",
            (run_id,),
        )
    )
    with pytest.raises(NotFoundError):
        await h.assembler.resume(U1, run_id)


async def test_resume_reports_a_refusal_from_the_supervisor(db: SqliteDatabase) -> None:
    """The last failure shape: the rows are right, the manager will not take the run. The
    row is retired to a recorded failure (a ``awaiting_input`` row nobody supervises is the
    false live state invariant #4 forbids) and the caller is told, not raised at."""
    h = Harness(db, scripts=stuck_script())
    h.assembler = _wired_assembler(h, RefusingRunner(h.runs, events=h.hub))
    run_id = await parked_run(h)
    result = await h.assembler.resume(U1, run_id)
    assert not result.started and result.reason == "start_refused", result
    row = await h.run_row(run_id)
    assert row.status == "failed" and row.error_code == "internal_error", row


class RefusingRunner(RunManager):
    """A supervisor that declines to schedule, so the refusal path is the only path."""

    async def start(self, spec: RunSpec) -> Any:  # type: ignore[override]
        raise ConflictError("simulated: the manager refused this run")


def _wired_assembler(h: Harness, runner: RunManager) -> RunAssembler:
    """The same assembly with the tool wiring a resume needs (registries, call rows, a
    data directory) and a substituted supervisor — the state a deployment actually has."""
    return RunAssembler(
        h.store,
        threads=h.threads,
        runs=h.runs,
        messages=h.messages,
        usage=h.usage,
        hub=h.hub,
        runner=runner,
        clients=h.clients,
        clock=h.clock,
        registries=ToolRegistries(),
        tool_calls=ToolCallRepo(h.db),
        data_dir=h.db.path.parent,
    )


async def test_resume_with_tools_wired_continues_the_run(db: SqliteDatabase) -> None:
    """The happy path at this layer: with the tool wiring present the checks pass, the run
    is supervised again, and its row moves out of ``awaiting_input`` on its own."""
    h = Harness(db, scripts=["resumed"])
    h.assembler = _wired_assembler(h, h.runner)
    run_id = await parked_run(h)
    result = await h.assembler.resume(U1, run_id)
    assert result.started and result.handle is not None, result
    assert result.resumed_calls == 0, "no parked calls were recorded for this run"
    report = await result.handle.wait(timeout=5)
    assert report.status is not None and report.status.value == "completed", report
    await h.settle()


async def test_a_resume_that_breaks_mid_flight_records_the_row(
    db: SqliteDatabase,
) -> None:
    """The outer handler: a resume whose reads fail after the row was checked (here, the
    history read exploding) must not leave an ``awaiting_input`` row nobody supervises. The
    exception travels — it is the evidence — and the row is retired on the way out."""
    h = Harness(db, scripts=stuck_script())
    exploding_runner = h.runner

    class BrokenMessages(MessageRepo):
        """Everything real except the history read, which explodes."""

        def __init__(self, inner: MessageRepo) -> None:
            self._inner = inner

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

        async def list(self, *args: Any, **kwargs: Any) -> list[Message]:  # type: ignore[override]
            raise RuntimeError("the read pool died")

    h.assembler = RunAssembler(
        h.store,
        threads=h.threads,
        runs=h.runs,
        messages=BrokenMessages(h.messages),
        usage=h.usage,
        hub=h.hub,
        runner=exploding_runner,
        clients=h.clients,
        clock=h.clock,
        registries=ToolRegistries(),
        tool_calls=ToolCallRepo(h.db),
        data_dir=h.db.path.parent,
    )
    run_id = await parked_run(h)
    with pytest.raises(RuntimeError, match="read pool"):
        await h.assembler.resume(U1, run_id)
    row = await h.run_row(run_id)
    assert row.status == "failed" and row.error_code == "internal_error", row


async def test_resume_says_absent_when_a_row_gone_under_it(db: SqliteDatabase) -> None:
    """The two race-only guards, forced with reading doubles rather than by deleting rows
    out from under a live foreign key (which cascades and answers a different question): a
    run or thread that stops being readable between the checks is *not found*, and nothing
    is written on the way out — a resume that cannot see the conversation must not touch
    its rows."""

    class VanishingRun(RunRepo):
        def __init__(self, inner: RunRepo) -> None:
            self._inner = inner

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

        async def get(self, principal: Principal, run_id: Any) -> Any:  # type: ignore[override]
            return None

    class VanishingThread(ThreadRepo):
        def __init__(self, inner: ThreadRepo) -> None:
            self._inner = inner

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

        async def get(self, principal: Principal, thread_id: Any) -> Any:  # type: ignore[override]
            return None

    h = Harness(db, scripts=stuck_script())
    run_id = await parked_run(h)

    h.assembler = _wired_assembler(h, h.runner)
    h.assembler._runs = VanishingRun(h.runs)  # type: ignore[assignment]
    with pytest.raises(NotFoundError):
        await h.assembler.resume(U1, run_id)

    h.assembler = _wired_assembler(h, h.runner)
    h.assembler._threads = VanishingThread(h.threads)  # type: ignore[assignment]
    with pytest.raises(NotFoundError):
        await h.assembler.resume(U1, run_id)

    # Untouched: the run is still parked, because a resume that cannot read the thread
    # has no business deciding what happens to it.
    row = await h.run_row(run_id)
    assert row is not None and row.status == "awaiting_input"
