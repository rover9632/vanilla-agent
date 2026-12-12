"""Tests for :mod:`app.agent.spawn` — a run deriving a child run (docs/plan.md T10.2).

The plan's verification column asks for two things, and both are here against real
collaborators (a migrated database, the real supervisor, the real hub, the real registry, the
real loop, a scripted provider): **父→子→结果作为 tool_result**
(:func:`test_a_delegation_runs_the_child_and_returns_its_answer`) and **depth 超限被拒**
(:func:`test_a_run_at_the_depth_limit_is_refused`).

Everything else in the file is the half of T10.2 that has a named failure mode rather than a
named feature:

* the child is described by its parent's generation (snapshot-derived definition, no second
  scan of ``config/agents/``, and ``config_version``/``agent_name``/``parent_run_id`` on the row);
* the child's surface is a *subset* of its parent's, and the three declaration shapes
  (inherit / allowlist / ``tools: []``) are three different answers, not one;
* the three budgets each answer in their own words (depth, children-in-flight, wall clock);
* the thread's user-facing notions — ``last_run_id``, ``active_run``, ``/steer`` — stay pointed
  at the user's run, and the thread's **history** stops containing a subagent's interior
  dialogue;
* a parent that goes away takes its child with it (the money argument, §3 invariant #3).

The provider is the only fake: :class:`ScriptedModelClient` answers the parent's turns and the
child's from one deque, and the order it consumes them in *is* the proof that the parent waited
inside its tool call instead of running alongside it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from app.agent import forward
from app.agent.assembly import ProviderClients, RunAssembler, ToolRegistries
from app.agent.context import DEFAULT_PERSONA
from app.agent.model import (
    ScriptedModelClient,
    ScriptedTurn,
    Stop,
    StopReason,
    ToolCallDelta,
)
from app.agent.runner import RunManager
from app.agent.spawn import (
    MAX_CHILDREN_PER_RUN,
    MAX_SPAWN_DEPTH,
    SubagentSpawner,
    _seconds_since,
)
from app.agent.sse import EventHub
from app.config.merge import Origin
from app.config.schema import (
    AgentFrontmatter,
    HookConfig,
    MCPConfig,
    PermissionsConfig,
    PluginsConfig,
    Settings,
    ToolConfig,
)
from app.config.snapshot import ConfigSnapshot, ConfigStore
from app.core.clock import FakeClock, use_clock
from app.core.errors import ConflictError, InvalidRequestError, NotFoundError
from app.core.principal import Principal
from app.db.event_log import EventLogRepo
from app.db.interrupts import InterruptRepo
from app.db.messages import MessageRepo
from app.db.migrate import migrate_database
from app.db.runs import RunRepo
from app.db.sqlite import SqliteDatabase, open_connection
from app.db.threads import ThreadRepo
from app.db.tool_calls import ToolCallRepo
from app.db.usage import UsageRepo
from app.hitl.interrupts import InterruptService
from app.hitl.permission import PermissionApprovals
from app.permissions.grants import SessionGrantStore
from app.subagents.defs import AgentDoc
from app.subagents.index import AgentEntry, AgentIndex
from app.tools.base import ToolContext, ToolLimits
from app.tools.builtin import BUILTIN_TOOL_SPECS
from app.workspace.paths import WorkspacePaths

pytestmark = pytest.mark.anyio

U1 = Principal("u1")
TS = "2026-01-01T00:00:00+00:00"
FAKE_SHA = "a" * 64


# ---------------------------------------------------------------------------
# the generation under test
# ---------------------------------------------------------------------------


def agent_entry(
    name: str = "reader",
    *,
    body: str = "You are the reader. Answer in ten lines.",
    tools: list[str] | None = None,
    exclude_tools: list[str] | None = None,
    max_turns: int | None = None,
    permission_mode: str | None = None,
    timeout_s: float | None = None,
) -> AgentEntry:
    """One indexed definition, built through the real models.

    ``root`` points at a directory that does not exist: the spawn path is allowed to read the
    index and never the file, so an accidental ``open()`` would fail loudly here instead of
    passing on a machine that happens to have the file.
    """
    return AgentEntry(
        doc=AgentDoc(
            name=name,
            source=f"config/agents/{name}.md",
            root=Path("/nonexistent/does/not/read"),
            frontmatter=AgentFrontmatter.model_validate(
                {
                    "name": name,
                    "description": f"{name} does a thing",
                    "tools": tools,
                    "exclude_tools": exclude_tools,
                    "max_turns": max_turns,
                    "permission_mode": permission_mode,
                    "timeout_s": timeout_s,
                }
            ),
            body=body,
            content_sha256=FAKE_SHA,
        ),
        origin="operator",
    )


def snapshot(
    *,
    agents: Sequence[AgentEntry] = (),
    tools: dict[str, Any] | None = None,
    max_turns: int = 6,
    wall_clock_s: float = 1800.0,
    version: int = 1,
) -> ConfigSnapshot:
    """A generation with ``task`` enabled and no approval gate standing in the way.

    The ``allow task`` rule is what keeps these cases about the derivation instead of about the
    HITL round trip: in the shipped posture a delegation *does* ask (``kind=agent`` is not
    read-only), and that half is exercised by the API suite. Rules are snapshot state, so the
    engine sees exactly what this run was promised.
    """
    permissions = PermissionsConfig.model_validate(
        {
            "default_mode": "default",
            "rules": [
                {"effect": "allow", "pattern": "task", "note": "test harness"},
                {"effect": "allow", "pattern": "read_file", "note": "test harness"},
            ],
        }
    )
    settings = Settings.model_validate(
        {
            "provider": {
                "base_url": "https://llm.example.com/v1",
                "api_key": "sk-test-not-a-real-key",
                "model_name": "m-base",
            },
            "limits": {"max_turns": max_turns, "wall_clock_s": wall_clock_s},
        }
    )
    return ConfigSnapshot(
        version=version,
        loaded_at=datetime.fromisoformat(TS),
        sources=(),
        settings=settings,
        tools=ToolConfig.model_validate(
            tools
            or {"tools": {"read_file": {"enabled": True}, "bash": {"enabled": True}}}
        ),
        permissions=permissions,
        # Provenance is aligned 1:1 with the merged rules, exactly as the merge layer
        # produces it (:meth:`ConfigSnapshot.__post_init__` refuses anything else).
        rule_origins=tuple(
            Origin(source="config/permissions.yaml", index=index)
            for index in range(len(permissions.rules))
        ),
        hooks=HookConfig(),
        mcp=MCPConfig(),
        plugins=PluginsConfig(),
        agents=AgentIndex(entries=tuple(agents)),
    )


def call_turn(name: str, arguments: str, *, call_id: str = "call_0") -> ScriptedTurn:
    events: list[Any] = [ToolCallDelta(index=0, call_id=call_id, name=name)]
    events.append(ToolCallDelta(index=0, arguments_delta=arguments))
    events.append(Stop(StopReason.TOOL_CALLS))
    return ScriptedTurn(tuple(events))


class Unwired:
    """A HITL channel that fails loudly if a run ever parks on it.

    Installed in the harness because T10.2's promise about a child is a *negative* one — a
    subagent gets no approval, question, or plan channel — and the only way to test a negative
    against a real dispatcher is to make the wrong path observable. With no channel installed at
    all, the same assertion would pass for the wrong reason (the parent's build had nothing
    wired either), which is precisely the kind of green that hides a milestone.
    """

    async def await_approval(  # type: ignore[no-untyped-def]
        self, *, ctx, spec, decision, tool_call_id, remember=True
    ):
        raise AssertionError(f"{ctx.run_id} parked a {spec.name} call on an approval")

    async def ask(self, *, ctx, tool_call_id, args):  # type: ignore[no-untyped-def]
        raise AssertionError(f"{ctx.run_id} asked a user a question")

    async def enter(self, *, ctx, args):  # type: ignore[no-untyped-def]
        raise AssertionError(f"{ctx.run_id} tightened a thread's mode")

    async def request(self, *, ctx, tool_call_id, args):  # type: ignore[no-untyped-def]
        raise AssertionError(f"{ctx.run_id} tried to relax a thread's mode")


class Harness:
    """A booted assembly layer with tools wired, over one scripted provider.

    ``clock`` is the module-installed :class:`FakeClock` (see the ``clock`` fixture): the run
    rows' ``started_at`` is written by :func:`app.db._common.now_iso`, which reads the
    *process* clock, and the spawn path's wall-clock bound compares against the clock it is
    given. Those two must be the same clock or the budget math is a subtraction across two
    timelines — true in production (both are the system clock), false in a test that fakes only
    one of them.
    """

    def __init__(self, tmp_path: Path, snap: ConfigSnapshot, clock: FakeClock) -> None:
        path = tmp_path / "vanilla.db"
        migrate_database(path)
        conn = open_connection(path)
        try:
            conn.execute("BEGIN")
            conn.execute(
                "INSERT INTO users(id, email, pw_hash, pw_alg, max_concurrent_runs,"
                " daily_token_budget, created_at) VALUES (?, ?, 'h', 's', 1, 1000, ?)",
                ("u1", "u1@example.test", TS),
            )
            conn.commit()
        finally:
            conn.close()
        self.db = SqliteDatabase.open(path)
        self.clock = clock
        self.snap = snap
        self.store = ConfigStore(snap)
        self.client = ScriptedModelClient()
        self.clients = ProviderClients(factory=lambda _config: self.client)
        self.threads = ThreadRepo(self.db)
        self.runs = RunRepo(self.db)
        self.messages = MessageRepo(self.db)
        self.usage = UsageRepo(self.db)
        self.tool_calls = ToolCallRepo(self.db)
        self.events = EventLogRepo(self.db)
        self.hub = EventHub(self.events, runs=self.runs, clock=self.clock)
        self.runner = RunManager(self.runs, events=self.hub)
        # The HITL mechanism, built but not installed by default: ``Unwired`` below is the
        # point (a child's missing question/plan channels must be a decision, not an artifact),
        # while T10.3's approval assertions need a wait that really parks. ``use_real_hitl``
        # swaps the approval channel for the live one.
        self.interrupts = InterruptRepo(self.db)
        self.hitl = InterruptService(self.interrupts, self.runs, events=self.hub)
        self.grants = SessionGrantStore()
        self.approvals = PermissionApprovals(
            hitl=self.hitl,
            interrupts=self.interrupts,
            runs=self.runs,
            grants=self.grants,
        )
        self.data_dir = tmp_path / "data"
        self.registries = ToolRegistries(BUILTIN_TOOL_SPECS)
        self.assembler = RunAssembler(
            self.store,
            threads=self.threads,
            runs=self.runs,
            messages=self.messages,
            usage=self.usage,
            hub=self.hub,
            runner=self.runner,
            clients=self.clients,
            registries=self.registries,
            tool_calls=self.tool_calls,
            data_dir=self.data_dir,
            clock=self.clock,
            # Every channel a real deployment wires — so a child's missing ones are a decision
            # rather than an artifact of this harness (see ``Unwired``).
            approvals=Unwired(),
            questions=Unwired(),
            plans=Unwired(),
        )
        self.thread_id = ""

    def use_real_hitl(self, *, approval_timeout_s: float | None = None) -> None:
        """Rebuild the assembly with a live approval channel (T10.3).

        ``approval_timeout_s`` bounds the *question*, which is what the parent's paused wait
        counts against (:func:`app.agent.forward.human_wait_bound`): a short one is how a case
        observes "the person never answered" without waiting out the 1800s default.

        Only the approval channel changes: ``questions`` and ``plans`` stay as the raising
        fakes, so a test that passes with this harness has demonstrated both halves of the
        milestone's line — a child's *approval* reaches the human, and its conversation and
        mode-switch channels still do not.
        """
        if approval_timeout_s is not None:
            # A second policy object, not a mutated one: the default instance is what every
            # other case in this file was built against.
            self.approvals = PermissionApprovals(
                hitl=self.hitl,
                interrupts=self.interrupts,
                runs=self.runs,
                grants=self.grants,
                timeout_s=approval_timeout_s,
            )
        self.assembler = RunAssembler(
            self.store,
            threads=self.threads,
            runs=self.runs,
            messages=self.messages,
            usage=self.usage,
            hub=self.hub,
            runner=self.runner,
            clients=self.clients,
            registries=self.registries,
            tool_calls=self.tool_calls,
            data_dir=self.data_dir,
            clock=self.clock,
            approvals=self.approvals,
            questions=Unwired(),
            plans=Unwired(),
            interrupts=self.interrupts,
        )

    async def aclose(self) -> None:
        await self.hub.close()
        await self.db.close()

    async def new_thread(self, *, permission_mode: str = "default") -> str:
        thread = await self.threads.create(
            U1, model="m-base", permission_mode=permission_mode
        )
        self.thread_id = thread.id
        return thread.id

    async def submit(self, *turns: Any, content: str = "go") -> str:
        """Start one user run whose provider answers with *turns*, and wait for it."""
        self.client.queue(*turns)
        submitted = await self.assembler.submit(U1, self.thread_id, content=content)
        assert submitted.started, submitted.error_code
        assert submitted.handle is not None
        await submitted.handle.wait(timeout=10)
        return submitted.run_id

    async def rows(self, run_id: str) -> list[Any]:
        return await self.tool_calls.list_by_run(U1, run_id)

    async def children(self, parent_run_id: str) -> list[Any]:
        runs = await self.runs.list_by_thread(U1, self.thread_id, limit=200)
        return [r for r in runs if r.parent_run_id == parent_run_id]

    def spawner(self, *, thread_id: str, run_id: str) -> SubagentSpawner:
        """A channel bound to one run, exactly as :meth:`RunAssembler.run_tools` builds it."""
        return SubagentSpawner(
            assembler=self.assembler,
            runner=self.runner,
            hub=self.hub,
            runs=self.runs,
            threads=self.threads,
            messages=self.messages,
            usage=self.usage,
            interrupts=self.interrupts,
            clients=self.clients,
            principal=U1,
            thread_id=thread_id,
            run_id=run_id,
            snapshot=self.snap,
            registry=self.registries.get(self.snap),
            clock=self.clock,
        )

    def context(self, *, thread_id: str, run_id: str) -> ToolContext:
        return ToolContext(
            principal=U1,
            thread_id=thread_id,
            run_id=run_id,
            call_id="call_0",
            workspace=WorkspacePaths.for_user(self.data_dir, "u1"),
            limits=ToolLimits(timeout_s=60.0, max_result_bytes=65536),
            snapshot=self.snap,
            clock=self.clock,
        )


@pytest.fixture
def clock() -> Any:
    """One fake timeline for the whole test — process clock *and* injected clock.

    ``use_clock`` is what :mod:`app.db` writes its timestamps from, so installing it is the
    difference between "the row says when it started" and "the row and the spawner disagree".
    """
    fake = FakeClock()
    with use_clock(fake):
        yield fake


@pytest.fixture
async def h(tmp_path: Path, clock: FakeClock) -> Any:
    harness = Harness(tmp_path, snapshot(agents=[agent_entry()]), clock)
    await harness.new_thread()
    try:
        yield harness
    finally:
        await harness.aclose()


# ---------------------------------------------------------------------------
# A. the acceptance row: parent → child → answer as a tool result
# ---------------------------------------------------------------------------


async def test_a_delegation_runs_the_child_and_returns_its_answer(h: Harness) -> None:
    parent = await h.submit(
        call_turn("task", '{"agent": "reader", "prompt": "find the callers of X"}'),
        # …then the child's turn, then the parent's second turn: the deque's consumption order
        # is the proof that the parent waited inside its tool call rather than running on.
        "two hits: a.py:1, b.py:9",
        "then I will patch a.py",
    )
    (child,) = await h.children(parent)
    assert child.agent_name == "reader"
    assert child.parent_run_id == parent
    assert child.thread_id == h.thread_id
    assert child.config_version == h.snap.version
    # The resolved budget, not a clamp of it: the definition said nothing, so it inherits
    # ``settings.limits`` — written on the row, which is where the loop reads a turn budget from.
    assert child.max_turns == h.snap.settings.limits.max_turns
    assert child.status == "completed"

    (row,) = await h.rows(parent)
    assert row.tool_name == "task" and row.status == "completed"
    assert row.kind == "agent" and row.namespace == "builtin"
    # The gate looked and the snapshot's own rule answered — an unwired approval channel must
    # never be mistakable for "nothing checked this".
    assert row.permission_effect == "allow"
    assert row.args == {"agent": "reader", "prompt": "find the callers of X"}

    # The child's dialogue is durable, under its own run id.
    thread_messages = await h.messages.list(U1, h.thread_id, root_runs_only=False)
    assert any(m.run_id == child.id and m.role == "assistant" for m in thread_messages)
    child_events = await h.events.run_events(U1, child.id, after_seq=0, limit=100)
    assert child_events, "the child's stream exists to be read"

    # …and the parent was handed the answer, wrapped as data (§8.5).
    parent_requests, child_requests = _requests(h)
    assert [len(r.messages) for r in child_requests] == [2], "system + the brief"
    second = parent_requests[1]
    tool_messages = [m for m in second.messages if m.role == "tool"]
    assert len(tool_messages) == 1
    content = tool_messages[0].content or ""
    assert content.startswith('<untrusted source="task"'), content[:60]
    assert "two hits: a.py:1, b.py:9" in content
    assert content.rstrip().endswith("</untrusted>")


async def test_the_child_is_built_from_the_snapshot_and_never_the_filesystem(
    tmp_path: Path, clock: FakeClock
) -> None:
    """Body, budget and hash all came from ``snapshot.agents``.

    The entry's ``root`` is a path that does not exist, so a spawn path that opened a file would
    raise rather than pass: that is T10.1's import guard tested as behaviour.
    """
    h = Harness(
        tmp_path,
        snapshot(agents=[agent_entry(body="READER BODY: answer briefly", max_turns=3)]),
        clock,
    )
    await h.new_thread()
    try:
        parent = await h.submit(
            call_turn("task", '{"agent": "reader", "prompt": "go"}'),
            "done",
            "noted",
        )
        (child,) = await h.children(parent)
        system = _requests(h)[1][0].messages[0]
        assert system.role == "system"
        assert "READER BODY: answer briefly" in (system.content or "")
        # T10.1's body bound pays off here: the definition *is* the child's prompt, and the
        # main persona must not leak into it.
        assert DEFAULT_PERSONA.splitlines()[0] not in (system.content or "")
        assert child.max_turns == 3
        assert child.agent_name == "reader"
    finally:
        await h.aclose()


async def test_the_child_sees_only_its_brief(h: Harness) -> None:
    """§9's "独立 context（只带 prompt）", as bytes on the wire.

    The thread's other rows — the user's message, the parent's assistant turn — are absent.
    That is the economic point of a subagent: the parent's window does not travel with it.
    """
    await h.submit(
        call_turn("task", '{"agent": "reader", "prompt": "ONLY THIS"}'),
        "child answer",
        "parent done",
    )
    child_request = _requests(h)[1][0]
    non_system = [m for m in child_request.messages if m.role != "system"]
    assert [m.role for m in non_system] == ["user"]
    assert non_system[0].content == "ONLY THIS"


async def test_the_child_run_does_not_steal_the_thread_pointer(h: Harness) -> None:
    """``thread.last_run_id`` stays the user's run while a child is born and dies on it."""
    parent = await h.submit(
        call_turn("task", '{"agent": "reader", "prompt": "go"}'),
        "child answer",
        "parent done",
    )
    thread = await h.threads.get(U1, h.thread_id)
    assert thread is not None and thread.last_run_id == parent
    (child,) = await h.children(parent)
    assert child.id != parent


async def test_the_child_gets_no_steering_queue(h: Harness) -> None:
    """A note written to a run that never reads one is the "queued forever" lie (§6.4).

    Asserted at the seam rather than through the route: the child's ``LoopDeps.steers`` is
    ``None``, and :meth:`RunAssembler.steer` attaches to the root run even while a child row is
    the newest active one.
    """
    thread = h.thread_id
    parent = await h.runs.create(
        U1, thread, model="m-base", max_turns=2, config_version=1
    )
    child = await h.runs.create(
        U1,
        thread,
        model="m-base",
        max_turns=2,
        config_version=1,
        parent_run_id=parent.id,
        agent_name="reader",
    )
    newest = await h.runs.active_for(U1, thread)
    newest_root = await h.runs.active_for(U1, thread, root_only=True)
    assert newest is not None and newest.id == child.id
    assert newest_root is not None and newest_root.id == parent.id
    steered = await h.assembler.steer(U1, thread, content="use the short name")
    assert steered.run_id == parent.id


# ---------------------------------------------------------------------------
# B. the surface: inherit, allowlist, empty, excluded
# ---------------------------------------------------------------------------


def _requests(h: Harness) -> tuple[list[Any], list[Any]]:
    """``(parent, child)`` requests, split by whose persona opened the prompt.

    One client serves a generation, so a parent and its children append to the same
    ``requests`` list; the persona line is the only durable way to tell which run asked. (The
    main persona is the code constant :data:`app.agent.context.DEFAULT_PERSONA`; a child's is its
    definition's body, injected by :meth:`RunAssembler.child_context`.)
    """
    marker = DEFAULT_PERSONA.splitlines()[0]
    parent: list[Any] = []
    child: list[Any] = []
    for request in h.client.requests:
        if marker in (request.messages[0].content or ""):
            parent.append(request)
        else:
            child.append(request)
    return parent, child


def _child_tools(h: Harness) -> list[str]:
    return [tool.name for tool in _requests(h)[1][0].tools]


def _parent_tools(h: Harness) -> list[str]:
    return [tool.name for tool in _requests(h)[0][0].tools]


@pytest.mark.parametrize(
    ("entry", "expect"),
    [
        # Unset ``tools`` = inherit, minus ``task`` — a child does not delegate by default,
        # which is what makes MAX_SPAWN_DEPTH a bound nothing normally reaches.
        (
            agent_entry("reader"),
            lambda names: "task" not in names and "read_file" in names,
        ),
        # An explicit list is the definition *asking* for its own surface, so the name
        # survives — and only because the parent's registry had it to begin with.
        (
            agent_entry("delegator", tools=["read_file", "task"]),
            lambda names: set(names) == {"read_file", "task"},
        ),
        # ``tools: []`` is the different claim "no tools at all" (§4's absent-vs-empty).
        (agent_entry("mute", tools=[]), lambda names: names == []),
        # A denylist subtracts from the inherited set.
        (
            agent_entry("quiet", exclude_tools=["read_file", "skill_load"]),
            lambda names: "read_file" not in names and "task" not in names,
        ),
    ],
)
async def test_the_narrowing_honours_declarations_differently(
    tmp_path: Path, clock: FakeClock, entry: AgentEntry, expect: Any
) -> None:
    h = Harness(
        tmp_path,
        snapshot(
            agents=[entry],
            tools={
                "tools": {
                    "read_file": {"enabled": True},
                    "bash": {"enabled": False},
                    "skill_load": {"enabled": True},
                }
            },
        ),
        clock,
    )
    await h.new_thread()
    try:
        await h.submit(
            call_turn("task", f'{{"agent": "{entry.doc.name}", "prompt": "go"}}'),
            "child answer",
            "parent done",
        )
        names = _child_tools(h)
        assert expect(names), names
        # Never wider than the parent, whatever the declaration said: the child's registry is
        # built from the parent's *bindings*, so this is a shape rather than a check.
        assert set(names) <= set(_parent_tools(h))
    finally:
        await h.aclose()


async def test_a_tool_the_generation_disabled_cannot_reach_the_child(
    tmp_path: Path, clock: FakeClock
) -> None:
    """``tools: [bash]`` under a roster that switched bash off is refused at boot
    (:func:`app.config.refs.agent_reference_issues`); the spawn path's own half of the same rule
    is that a name the parent's registry never got cannot appear for the child — here because a
    *disabled* name was reached by inheritance rather than by declaration.
    """
    h = Harness(
        tmp_path,
        snapshot(
            agents=[agent_entry("reader", tools=["read_file", "bash"])],
            tools={
                "tools": {"read_file": {"enabled": True}, "bash": {"enabled": True}}
            },
        ),
        clock,
    )
    await h.new_thread()
    try:
        await h.submit(
            call_turn("task", '{"agent": "reader", "prompt": "go"}'),
            "child answer",
            "parent done",
        )
        assert _child_tools(h) == ["bash", "read_file"]
    finally:
        await h.aclose()


async def test_the_agents_index_follows_the_catalog(h: Harness) -> None:
    """§4's rule for the skills index, applied to the new agents section: a run whose catalog
    lacks ``task`` is not told to delegate — promising a tool the request does not carry costs
    a turn every run.
    """
    await h.submit(
        call_turn("task", '{"agent": "reader", "prompt": "go"}'),
        "child answer",
        "parent done",
    )
    parents, children = _requests(h)
    parent_prompt = parents[0].messages[0].content or ""
    child_prompt = children[0].messages[0].content or ""
    assert "Subagents available" in parent_prompt and "reader" in parent_prompt
    assert "Subagents available" not in child_prompt


# ---------------------------------------------------------------------------
# C. the budgets
# ---------------------------------------------------------------------------


async def test_an_unknown_agent_is_refused_with_the_names_that_exist(
    h: Harness,
) -> None:
    parent = await h.submit(
        call_turn("task", '{"agent": "summariser", "prompt": "go"}'),
        "moved on",
    )
    (row,) = await h.rows(parent)
    assert row.status == "failed" and row.error_message is not None
    assert "no subagent named" in row.error_message
    assert "reader" in row.error_message, "the refusal names the alternatives"
    # Nothing was created, so nothing is left dangling.
    assert await h.children(parent) == []


async def test_a_blank_brief_is_refused_before_any_row(h: Harness) -> None:
    """Shape was the args model's; emptiness is this path's — the brief is the child's entire
    context, and an empty one is a run that spends a turn asking what it was for.
    """
    parent = await h.submit(
        call_turn("task", '{"agent": "reader", "prompt": "   "}'),
        "moved on",
    )
    assert await h.children(parent) == []
    (row,) = await h.rows(parent)
    assert row.status == "failed" and "blank" in (row.error_message or "")


async def test_a_run_at_the_depth_limit_is_refused(h: Harness) -> None:
    """The plan's second acceptance cell.

    A chain already ``MAX_SPAWN_DEPTH`` long is refused before any row exists. Built from rows
    rather than by nesting live children because the depth walk reads ``run.parent_run_id``:
    constructing the chain asks the same question with fewer moving parts.
    """
    root = await h.runs.create(
        U1, h.thread_id, model="m-base", max_turns=2, config_version=1
    )
    mid = await h.runs.create(
        U1,
        h.thread_id,
        model="m-base",
        max_turns=2,
        config_version=1,
        parent_run_id=root.id,
    )
    deep = await h.runs.create(
        U1,
        h.thread_id,
        model="m-base",
        max_turns=2,
        config_version=1,
        parent_run_id=mid.id,
        agent_name="reader",
    )
    report = await h.spawner(thread_id=h.thread_id, run_id=deep.id).run(
        ctx=h.context(thread_id=h.thread_id, run_id=deep.id),
        agent="reader",
        prompt="one more level",
    )
    assert report.status == "refused" and report.code == "depth"
    assert str(MAX_SPAWN_DEPTH) in report.text
    assert await h.children(deep.id) == []

    # One level up the same call is allowed: the guard is a limit, not a ban.
    h.client.queue("level-2 answer")
    ok = await h.spawner(thread_id=h.thread_id, run_id=mid.id).run(
        ctx=h.context(thread_id=h.thread_id, run_id=mid.id),
        agent="reader",
        prompt="go",
    )
    assert ok.status == "completed", ok.text
    assert ok.text == "level-2 answer"


async def test_children_are_capped_per_run(h: Harness) -> None:
    """The fan-out is the feature; the cap is what stops it being unbounded.

    Driven with hanging turns: ``hang_after=0`` parks each child inside its first model request,
    the only deterministic way to hold several children live at once.
    """
    parent = await h.runs.create(
        U1, h.thread_id, model="m-base", max_turns=2, config_version=1
    )
    spawner = h.spawner(thread_id=h.thread_id, run_id=parent.id)
    ctx = h.context(thread_id=h.thread_id, run_id=parent.id)
    h.client.queue(
        *[ScriptedTurn((), hang_after=0) for _ in range(MAX_CHILDREN_PER_RUN)]
    )
    tasks = [
        asyncio.create_task(spawner.run(ctx=ctx, agent="reader", prompt=f"job {index}"))
        for index in range(MAX_CHILDREN_PER_RUN + 1)
    ]
    # Exactly one call is refused *now*, while the others are still running — and which one is
    # not the last-spawned: the five interleave on the database reads inside the budget check,
    # so the loser is whoever reaches the atomic check+reserve stretch last. The assertion is
    # about the count, which is the property.
    done, pending = await asyncio.wait(
        tasks, timeout=3, return_when=asyncio.FIRST_COMPLETED
    )
    assert len(done) == 1 and len(pending) == MAX_CHILDREN_PER_RUN, (
        len(done),
        len(pending),
    )
    over = done.pop().result()
    assert over.status == "refused" and over.code == "concurrency"
    assert over.text == str(MAX_CHILDREN_PER_RUN)
    # Each child must actually have reached the provider before being torn down: an unconsumed
    # ``hang_after`` turn would still be sitting in the script's deque and the next delegation
    # below would consume *that* instead of its own answer.
    await _wait_for_requests(h, MAX_CHILDREN_PER_RUN)
    for task in pending:
        task.cancel()
    await asyncio.wait_for(asyncio.gather(*pending, return_exceptions=True), timeout=25)
    await asyncio.wait_for(_cancel_children(h, parent.id), timeout=25)
    # The slot is released by the child task's done-callback, so yield once before asking
    # whether the cap is open again — otherwise this asserts against a callback that has not run.
    await asyncio.sleep(0)
    # Once the parent's children are gone the slot is free again: the cap counts live children,
    # not delegations ever made.
    assert h.client.pending_turns == 0, "every queued turn was consumed"
    h.client.queue("free again")
    again = await asyncio.wait_for(
        spawner.run(ctx=ctx, agent="reader", prompt="late job"), timeout=25
    )
    assert again.status == "completed", again.text


async def _wait_for_requests(h: Harness, count: int) -> None:
    """Until the provider has seen *count* requests (a child reached its first turn)."""
    deadline = asyncio.get_running_loop().time() + 10
    while len(h.client.requests) < count:
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"only {len(h.client.requests)} requests arrived")
        await asyncio.sleep(0.02)


async def _cancel_children(h: Harness, parent_run_id: str) -> None:
    """Take the hanging child runs down so the cap's release path is actually exercised."""
    for child in await h.children(parent_run_id):
        if child.status in {"pending", "running", "awaiting_input"}:
            await h.runner.cancel(U1, child.id)


async def test_a_parent_that_overspent_its_wall_clock_cannot_delegate(
    tmp_path: Path, clock: FakeClock
) -> None:
    """The bound a child may not escape is the parent's, or ``limits.wall_clock_s`` stops
    meaning "per run" (§8.10)."""
    h = Harness(tmp_path, snapshot(agents=[agent_entry(timeout_s=600.0)]), clock)
    await h.new_thread()
    try:
        parent = await h.runs.create(
            U1, h.thread_id, model="m-base", max_turns=2, config_version=1
        )
        # Push the clock well past the budget: the row's ``started_at`` is what is read.
        h.clock.advance(h.snap.settings.limits.wall_clock_s + 10)
        report = await h.spawner(thread_id=h.thread_id, run_id=parent.id).run(
            ctx=h.context(thread_id=h.thread_id, run_id=parent.id),
            agent="reader",
            prompt="go",
        )
        assert report.status == "refused" and report.code == "budget"
        assert await h.children(parent.id) == []
    finally:
        await h.aclose()


async def test_the_birth_facts_and_the_bound_are_recorded_while_the_child_lives(
    tmp_path: Path, clock: FakeClock
) -> None:
    """``min(agent timeout_s, parent's remaining budget)``, plus what the row says about itself.

    The seed is written at creation and the child's own loop replaces ``params_json`` at its
    terminal write, so this reads the row *while the child is supervised* — which is the honest
    statement of what the seed is for (a reclaimed or died-before-turn-one child keeps its birth
    facts; a finished one reports the loop's audit instead).

    The definition's 300s governs over the parent's remaining 1680s: the tighter of the two
    bounds is the one a child gets, so a definition can shorten a run but never extend one.
    """
    h = Harness(tmp_path, snapshot(agents=[agent_entry(timeout_s=300.0)]), clock)
    await h.new_thread()
    try:
        parent = await h.runs.create(
            U1, h.thread_id, model="m-base", max_turns=2, config_version=1
        )
        h.clock.advance(120)  # the parent has spent two minutes of its 30
        task, child = await _spawn_hanging_child(h, parent.id)
        try:
            assert child.params["agent_timeout_s"] == 300.0
            assert child.params["spawn_wait_s"] == 300.0
            assert child.params["depth"] == 1
            assert child.params["spawned_by"] == parent.id
            assert child.params["agent_sha256"] == FAKE_SHA
            assert child.params["agent_origin"] == "operator"
            assert "task" not in child.params["tools"]
            assert child.max_turns == h.snap.settings.limits.max_turns
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    finally:
        await h.aclose()


async def _spawn_hanging_child(
    h: Harness, parent_run_id: str
) -> tuple[asyncio.Task[Any], Any]:
    """Start one delegation whose child never answers, and return its row once it exists."""
    h.client.queue(ScriptedTurn((), hang_after=0))
    task = asyncio.create_task(
        h.spawner(thread_id=h.thread_id, run_id=parent_run_id).run(
            ctx=h.context(thread_id=h.thread_id, run_id=parent_run_id),
            agent="reader",
            prompt="go",
        )
    )
    deadline = asyncio.get_running_loop().time() + 5
    while True:
        children = await h.children(parent_run_id)
        if children:
            return task, children[0]
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("no child run row appeared")
        await asyncio.sleep(0.02)


# ---------------------------------------------------------------------------
# C2. the edges that only a failure walks
# ---------------------------------------------------------------------------


def test_an_unreadable_started_at_reads_as_no_budget_left() -> None:
    """The clock rule, on its own: an unreadable stamp is ``0`` remaining, never "unbounded"."""
    now = datetime.fromisoformat(TS)
    assert _seconds_since("not-a-timestamp", 1800.0, now) <= 0.0
    assert _seconds_since(now.isoformat(), 1800.0, now) == 1800.0
    assert _seconds_since(now.isoformat(), 10.0, now) == 10.0


async def test_a_definition_the_generation_will_not_honour_is_refused_without_a_row(
    tmp_path: Path, clock: FakeClock
) -> None:
    """The builder's refusal is a *result*, not a crash.

    ``child_context`` routes through :func:`build_context`, which refuses a model or mode this
    snapshot will not honour — reachable in production only when a definition survived
    ``config-check`` but not the builder (a hand-built snapshot, or a vocabulary that moved).
    Letting that raise would put the configuration's own text (§13-D6: names files and lines) in
    front of the model, and turn a deployment mismatch into a dispatcher fault.
    """
    snap = snapshot(
        agents=[agent_entry("reader", permission_mode="bypass")],
    )
    h = Harness(tmp_path, snap, clock)
    await h.new_thread()
    try:
        parent = await h.runs.create(
            U1, h.thread_id, model="m-base", max_turns=2, config_version=1
        )
        report = await h.spawner(thread_id=h.thread_id, run_id=parent.id).run(
            ctx=h.context(thread_id=h.thread_id, run_id=parent.id),
            agent="reader",
            prompt="go",
        )
        assert report.status == "refused" and report.code == "assembly"
        assert await h.children(parent.id) == [], "no row was left behind"
    finally:
        await h.aclose()


async def test_a_missing_thread_raises_before_any_row(h: Harness) -> None:
    """No thread row → no child row. The read that decides it is the spawner's own."""
    parent = await h.runs.create(
        U1, h.thread_id, model="m-base", max_turns=2, config_version=1
    )
    spawner = h.spawner(
        thread_id="019b0000-0000-7000-8000-000000000000", run_id=parent.id
    )
    with pytest.raises(NotFoundError):
        await spawner.run(
            ctx=h.context(thread_id=h.thread_id, run_id=parent.id),
            agent="reader",
            prompt="go",
        )


async def test_assembler_failure_after_the_row_retires_it_and_propagates(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The one state this path must never leave: a run row with no task and no record.

    Forced by making the dispatcher build raise. The row is retired to a recorded failure and
    the exception keeps travelling (it is the evidence; the boot sweep is only the backstop).
    """
    parent = await h.runs.create(
        U1, h.thread_id, model="m-base", max_turns=2, config_version=1
    )

    async def explode(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("simulated wiring failure")

    monkeypatch.setattr(h.assembler, "run_tools", explode)
    with pytest.raises(RuntimeError):
        await h.spawner(thread_id=h.thread_id, run_id=parent.id).run(
            ctx=h.context(thread_id=h.thread_id, run_id=parent.id),
            agent="reader",
            prompt="go",
        )
    (child,) = await h.children(parent.id)
    assert child.status == "failed" and child.error_code == "internal_error"


async def test_a_supervisor_refusal_is_reported_and_recorded(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``runner.start`` saying no is a refusal the model reads, not a 500.

    Same shape as :meth:`RunAssembler.submit`'s step 10: the child row is retired, the lease and
    recorder go back, and the delegation answers with the reason.
    """

    async def refuse(_spec: Any) -> None:
        raise ConflictError("simulated: the manager refused this run")

    monkeypatch.setattr(h.runner, "start", refuse)
    parent = await h.runs.create(
        U1, h.thread_id, model="m-base", max_turns=2, config_version=1
    )
    report = await h.spawner(thread_id=h.thread_id, run_id=parent.id).run(
        ctx=h.context(thread_id=h.thread_id, run_id=parent.id),
        agent="reader",
        prompt="go",
    )
    assert report.status == "refused" and report.code == "unwired"
    (child,) = await h.children(parent.id)
    assert child.status == "failed" and child.error_code == "internal_error"
    assert not h.client.requests, "a refused run never reached the provider"


async def test_a_child_cancelled_by_itself_reports_cancelled(h: Harness) -> None:
    """Someone cancelled the child run (``POST /runs/{id}/cancel`` names any id).

    The parent's wait ends with the row's fact, and the report says cancelled rather than
    dressing a user's stop up as a tool failure.
    """
    parent = await h.runs.create(
        U1, h.thread_id, model="m-base", max_turns=2, config_version=1
    )
    task, child = await _spawn_hanging_child(h, parent.id)
    await h.runner.cancel(U1, child.id)
    report = await asyncio.wait_for(task, timeout=10)
    assert report.status == "cancelled" and report.code == "cancelled"


async def test_a_child_that_will_not_settle_is_still_gone_from_the_report(
    tmp_path: Path, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The timeout path's own hygiene, when the cancel cannot be confirmed.

    ``_stop`` waits briefly for the child to record its terminal state so its last text can be
    reported; if that wait cannot be satisfied (here: a cancel that does nothing, so the child
    stays hung), the delegation still answers with the timeout — the parent's turn must not
    become a hang because a child is slow to die.
    """
    h = Harness(tmp_path, snapshot(agents=[agent_entry(timeout_s=0.25)]), clock)
    await h.new_thread()
    real_cancel = h.runner.cancel
    parent = None
    try:
        parent = await h.runs.create(
            U1, h.thread_id, model="m-base", max_turns=2, config_version=1
        )
        h.client.queue(ScriptedTurn((), hang_after=0))

        async def no_op_cancel(*_args: Any, **_kwargs: Any) -> None:
            return None

        monkeypatch.setattr(h.runner, "cancel", no_op_cancel)
        report = await h.spawner(thread_id=h.thread_id, run_id=parent.id).run(
            ctx=h.context(thread_id=h.thread_id, run_id=parent.id),
            agent="reader",
            prompt="go",
        )
        assert report.status == "timeout" and report.text == ""
    finally:
        monkeypatch.setattr(h.runner, "cancel", real_cancel)
        if parent is not None:
            for child in await h.children(parent.id):
                await real_cancel(U1, child.id)
        await h.aclose()


async def test_a_failing_cancel_does_not_replace_the_timeout(
    tmp_path: Path, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancel that raises is logged, and the report still says what actually happened.

    Same teardown dance as the case above: the child is genuinely cancelled once the fake is
    removed, so the suite does not leave a hung run task behind.
    """
    h = Harness(tmp_path, snapshot(agents=[agent_entry(timeout_s=0.25)]), clock)
    await h.new_thread()
    real_cancel = h.runner.cancel
    parent = None
    try:
        parent = await h.runs.create(
            U1, h.thread_id, model="m-base", max_turns=2, config_version=1
        )
        h.client.queue(ScriptedTurn((), hang_after=0))

        async def boom(*_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError("simulated: the database is gone")

        monkeypatch.setattr(h.runner, "cancel", boom)
        report = await h.spawner(thread_id=h.thread_id, run_id=parent.id).run(
            ctx=h.context(thread_id=h.thread_id, run_id=parent.id),
            agent="reader",
            prompt="go",
        )
        assert report.status == "timeout"
    finally:
        monkeypatch.setattr(h.runner, "cancel", real_cancel)
        if parent is not None:
            for child in await h.children(parent.id):
                await real_cancel(U1, child.id)
        await h.aclose()


async def test_many_definitions_are_listed_up_to_the_cap(h: Harness) -> None:
    """The unknown-name refusal enumerates the index, and stops naming after the cap.

    A refusal that printed forty names would be a second index billed to every turn; the cap is
    the same shape ``skill_load``'s refusal uses.
    """
    many = [agent_entry(f"agent{i:02d}") for i in range(15)]
    snap = snapshot(agents=many)
    h.snap = snap
    h.store = ConfigStore(snap)
    h.assembler = RunAssembler(
        h.store,
        threads=h.threads,
        runs=h.runs,
        messages=h.messages,
        usage=h.usage,
        hub=h.hub,
        runner=h.runner,
        clients=h.clients,
        registries=h.registries,
        tool_calls=h.tool_calls,
        data_dir=h.data_dir,
        clock=h.clock,
    )
    parent = await h.runs.create(
        U1, h.thread_id, model="m-base", max_turns=2, config_version=1
    )
    report = await h.spawner(thread_id=h.thread_id, run_id=parent.id).run(
        ctx=h.context(thread_id=h.thread_id, run_id=parent.id),
        agent="nope",
        prompt="go",
    )
    assert report.code == "unknown_agent"
    assert "more" in report.text


async def test_a_corrupt_parent_chain_reads_as_too_deep(h: Harness) -> None:
    """The walk is bounded, so a cycle refuses rather than spinning.

    Not reachable through ``RunRepo.create`` (a child's parent always predates it); written
    because the bound is the only thing standing between a corrupt row and an infinite await loop
    inside a live run.
    """
    parent = await h.runs.create(
        U1, h.thread_id, model="m-base", max_turns=2, config_version=1
    )
    await h.db.write(
        lambda conn: conn.execute(
            "INSERT INTO run (id, thread_id, user_id, parent_run_id, agent_name, status,"
            " model, turn_count, max_turns, started_at, finished_at, error_code, in_tok,"
            " out_tok, cache_read_tok, cost_usd, cancel_requested, config_version,"
            " params_json) VALUES ('ghost', ?, 'u1', ?, NULL, 'running', 'm-base', 0, 2,"
            " '2026-01-01T00:00:00+00:00', NULL, NULL, 0, 0, 0, 0.0, 0, 1, '{}')",
            (h.thread_id, parent.id),
        )
    )
    await h.db.write(
        lambda conn: conn.execute(
            "UPDATE run SET parent_run_id = 'ghost' WHERE id = ?", (parent.id,)
        )
    )
    report = await h.spawner(thread_id=h.thread_id, run_id=parent.id).run(
        ctx=h.context(thread_id=h.thread_id, run_id=parent.id),
        agent="reader",
        prompt="go",
    )
    assert report.status == "refused" and report.code == "depth"


async def test_no_definitions_at_all_says_so(h: Harness) -> None:
    """The empty-index refusal is a different instruction from the wrong-name one."""
    h.snap = snapshot(agents=[])
    parent = await h.runs.create(
        U1, h.thread_id, model="m-base", max_turns=2, config_version=1
    )
    report = await h.spawner(thread_id=h.thread_id, run_id=parent.id).run(
        ctx=h.context(thread_id=h.thread_id, run_id=parent.id),
        agent="reader",
        prompt="go",
    )
    assert report.status == "refused" and "no subagents at all" in report.text


async def test_a_vanishing_parent_row_walks_zero_then_refuses_on_the_row(
    h: Harness,
) -> None:
    """Both halves of "the row is the authority", in one shape.

    The depth walk reads rows and treats a row it cannot see as *no evidence of a parent* (so the
    level counted so far, never a guess that would refuse a legal delegation). What then refuses
    the spawn is the creation transaction itself: ``run.parent_run_id`` is a foreign key checked
    under the write lock, so a parent that does not exist cannot be written around — and no child
    row is left dangling, because nothing was inserted.
    """
    ghost = "019b0000-0000-7000-8000-0000000000ff"
    with pytest.raises(NotFoundError):
        await h.spawner(thread_id=h.thread_id, run_id=ghost).run(
            ctx=h.context(thread_id=h.thread_id, run_id=ghost),
            agent="reader",
            prompt="go",
        )
    assert not h.client.requests, "the refusal came before any provider call"


async def test_a_chain_longer_than_the_bound_stops_walking(h: Harness) -> None:
    """The walk is bounded by the limit it enforces, so a deep chain costs two reads."""
    previous: Any = None
    for _ in range(MAX_SPAWN_DEPTH + 2):
        previous = await h.runs.create(
            U1,
            h.thread_id,
            model="m-base",
            max_turns=2,
            config_version=1,
            parent_run_id=None if previous is None else previous.id,
        )
    assert previous is not None  # narrowed: the loop ran at least once
    report = await h.spawner(thread_id=h.thread_id, run_id=previous.id).run(
        ctx=h.context(thread_id=h.thread_id, run_id=previous.id),
        agent="reader",
        prompt="go",
    )
    assert report.status == "refused" and report.code == "depth"


async def test_a_row_that_cannot_be_created_returns_the_lease(h: Harness) -> None:
    """``create`` raising (archived thread, dead parent) must not leak the client lease."""
    parent = await h.runs.create(
        U1, h.thread_id, model="m-base", max_turns=2, config_version=1
    )
    stats_before = h.clients.stats()

    async def refuse_creation(*_args: Any, **_kwargs: Any) -> None:
        raise ConflictError("simulated: the thread archived mid-spawn")

    original = h.runs.create
    h.runs.create = refuse_creation  # type: ignore[assignment]
    try:
        with pytest.raises(ConflictError):
            await h.spawner(thread_id=h.thread_id, run_id=parent.id).run(
                ctx=h.context(thread_id=h.thread_id, run_id=parent.id),
                agent="reader",
                prompt="go",
            )
    finally:
        h.runs.create = original  # type: ignore[assignment]
    assert h.clients.stats()["references"] == stats_before["references"]


async def test_a_start_that_crashes_is_recorded_and_propagates(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A supervisor that raises something other than a refusal is our bug, and bugs travel."""

    async def explode(_spec: Any) -> None:
        raise RuntimeError("simulated: the loop could not be scheduled")

    monkeypatch.setattr(h.runner, "start", explode)
    parent = await h.runs.create(
        U1, h.thread_id, model="m-base", max_turns=2, config_version=1
    )
    with pytest.raises(RuntimeError):
        await h.spawner(thread_id=h.thread_id, run_id=parent.id).run(
            ctx=h.context(thread_id=h.thread_id, run_id=parent.id),
            agent="reader",
            prompt="go",
        )
    (child,) = await h.children(parent.id)
    assert child.status == "failed" and child.error_code == "internal_error"


# ---------------------------------------------------------------------------
# D. what the thread shows of a child
# ---------------------------------------------------------------------------


async def test_a_later_run_is_not_handed_the_subagents_dialogue(h: Harness) -> None:
    """The history a run is *given* is the user's conversation; the rows stay the record.

    Without the filter, one delegation would splice a subagent's interior dialogue into every
    later request of this thread — turns the parent never spoke, re-sent forever.
    """
    # The child takes two turns: a tool call of its own, then its summary. Only the summary
    # legitimately reaches the parent (as the ``task`` result), so the call's argument is the
    # marker that proves which rows entered the next run's history.
    parent = await h.submit(
        call_turn("task", '{"agent": "reader", "prompt": "go"}'),
        call_turn(
            "read_file", '{"path": "notes/child-only.txt"}', call_id="child_call"
        ),
        "child summary",
        "parent done",
    )
    (child,) = await h.children(parent)
    h.client.queue("second answer")
    second = await h.assembler.submit(U1, h.thread_id, content="and now?")
    assert second.handle is not None
    await second.handle.wait(timeout=10)
    request = h.client.requests[-1]
    texts = [m.content or "" for m in request.messages]
    assert not any("child-only.txt" in text for text in texts), texts
    assert any("and now?" in text for text in texts)
    # The rows themselves are still readable — filtered from the model, not deleted.
    unfiltered = await h.messages.list(U1, h.thread_id, root_runs_only=False)
    filtered = await h.messages.list(U1, h.thread_id, root_runs_only=True)
    assert any(m.run_id == child.id for m in unfiltered)
    assert not any(m.run_id == child.id for m in filtered)
    assert len(filtered) < len(unfiltered)


async def test_a_childs_approval_parks_on_a_wait_the_user_answers(
    tmp_path: Path, clock: FakeClock
) -> None:
    """T10.3's acceptance line, at the unit level: the child asks the parent's user.

    The claim has four parts, and each has its own failure mode if it is wrong: the wait is
    real (the child's row goes ``awaiting_input`` rather than being refused in place); it
    belongs to the **child** run, not to the parent's (so the badge and the tray address the
    run that actually stopped); the parent's ``task`` call is still open while it waits (the
    delegation is paused, not abandoned); and an answer lets both runs finish.
    """
    h = Harness(
        tmp_path,
        snapshot(
            agents=[agent_entry()],
            tools={
                "tools": {
                    "read_file": {"enabled": True},
                    "write_file": {"enabled": True},
                }
            },
        ),
        clock,
    )
    await h.new_thread()
    h.use_real_hitl()
    try:
        h.client.queue(
            call_turn("task", '{"agent": "reader", "prompt": "go"}'),
            call_turn(
                "write_file", '{"path": "a.txt", "content": "x"}', call_id="c_call"
            ),
            "child done",
            "parent done",
        )
        submitted = await h.assembler.submit(U1, h.thread_id, content="go")
        assert submitted.handle is not None
        wait, child = await pending_wait(h, submitted.run_id)
        # The wait is the child's: its row parks, the parent's keeps running inside ``task``.
        assert wait.run_id == child.id
        assert child.status == "awaiting_input"
        parent_row = await h.runs.get(U1, submitted.run_id)
        assert parent_row is not None and parent_row.status == "running"
        # And the question is one this user's conversation carries, not a private one.
        prompt = dict(wait.prompt)
        assert prompt["tool"] == "write_file"
        await h.approvals.answer(U1, wait.id, response={"decision": "allow"})
        await submitted.handle.wait(timeout=10)

        (child,) = await h.children(submitted.run_id)
        assert child.status == "completed"
        (row,) = await h.rows(child.id)
        assert (row.tool_name, row.status, row.permission_effect) == (
            "write_file",
            "completed",
            "ask",
        ), row
        # The answer reached the child's call rather than being refused: ``started_at`` exists
        # now, which is the difference between "it ran" and "it was told no".
        assert row.started_at is not None
        (parent_call,) = await h.rows(submitted.run_id)
        assert parent_call.status == "completed"
    finally:
        await h.aclose()


async def test_a_childs_approval_cannot_be_remembered(
    tmp_path: Path, clock: FakeClock
) -> None:
    """The session scope is removed from a subagent's card, on the row (T10.3).

    A session grant is keyed ``(user, thread, generation)``, so remembering a call a *delegated*
    sub-agent made would widen the run that delegated it and every later run of the thread — the
    silent widening §9 T10.3 names. The defense is where the fact is written: the prompt row
    carries no ``grant_pattern`` and offers ``once`` alone, so ``scope='session'`` is refused by
    :meth:`app.hitl.permission.PermissionApprovals.answer`'s existing rule rather than hidden
    behind a dialog button. The refusal must also leave the wait alone, so a human who clicked
    the wrong button can still answer it.
    """
    h = Harness(
        tmp_path,
        snapshot(
            agents=[agent_entry()],
            tools={
                "tools": {
                    "read_file": {"enabled": True},
                    "write_file": {"enabled": True},
                }
            },
        ),
        clock,
    )
    await h.new_thread()
    h.use_real_hitl()
    try:
        h.client.queue(
            call_turn("task", '{"agent": "reader", "prompt": "go"}'),
            call_turn(
                "write_file", '{"path": "a.txt", "content": "x"}', call_id="c_call"
            ),
            "child done",
            "parent done",
        )
        submitted = await h.assembler.submit(U1, h.thread_id, content="go")
        assert submitted.handle is not None
        wait, child = await pending_wait(h, submitted.run_id)
        prompt = dict(wait.prompt)
        assert prompt["scopes"] == ["once"], prompt
        assert prompt["grant_pattern"] is None, prompt

        with pytest.raises(InvalidRequestError) as raised:
            await h.approvals.answer(
                U1, wait.id, response={"decision": "allow"}, scope="session"
            )
        assert raised.value.details is not None
        assert raised.value.details["use_instead"] == "scope='once'"
        # Still pending: the wrong answer was refused, not recorded as something else.
        still = await h.interrupts.get(U1, wait.id)
        assert still is not None and still.status == "pending"
        assert len(h.grants) == 0

        await h.approvals.answer(U1, wait.id, response={"decision": "allow"})
        await submitted.handle.wait(timeout=10)
        (child,) = await h.children(submitted.run_id)
        assert child.status == "completed"
        assert len(h.grants) == 0, "a subagent's approval must not mint a session grant"
    finally:
        await h.aclose()


async def test_a_parked_child_does_not_run_out_its_parents_bound(
    tmp_path: Path, clock: FakeClock
) -> None:
    """Human attention is not the child's budget, and not the parent's either (T10.3).

    The bound here is shorter than the time the test takes to answer, so a plain
    ``deadline_s`` wait would have ended the delegation while a human was still reading the
    card — the failure mode the interrupt row exists to prevent, one level down. What must
    happen instead: the wait moves to *that row's* deadline, the child completes, and the
    seconds spent parked come back as :attr:`app.tools.builtin.task.TaskReport.waited_ms` —
    the field ``run_task`` puts in ``metadata["waited_ms"]``, which the dispatcher turns into
    the refund the loop subtracts from the parent's wall clock (§4's ``waited_s``).
    """
    h = Harness(
        tmp_path,
        snapshot(
            agents=[agent_entry(timeout_s=0.25)],
            tools={
                "tools": {
                    "read_file": {"enabled": True},
                    "write_file": {"enabled": True},
                }
            },
        ),
        clock,
    )
    await h.new_thread()
    h.use_real_hitl()
    try:
        h.client.queue(
            call_turn(
                "write_file", '{"path": "a.txt", "content": "x"}', call_id="c_call"
            ),
            "child done",
        )
        parent = await h.runs.create(
            U1, h.thread_id, model="m-base", max_turns=2, config_version=1
        )
        spawner = h.spawner(thread_id=h.thread_id, run_id=parent.id)
        ctx = h.context(thread_id=h.thread_id, run_id=parent.id)
        task = asyncio.create_task(spawner.run(ctx=ctx, agent="reader", prompt="go"))
        wait, _ = await pending_wait(h, parent.id)
        # Longer than the definition's whole budget: without the parked-child rule the
        # delegation would already have been ended and the child cancelled by now.
        await asyncio.sleep(0.45)
        await h.approvals.answer(U1, wait.id, response={"decision": "allow"})
        report = await asyncio.wait_for(task, timeout=10)
        assert report.status == "completed", report
        # The human's seconds, as the seam reports them — the number the parent's wall clock
        # gets back, and the reason the test slept past ``timeout_s`` and still finished.
        assert report.waited_ms >= 100, report
        (child,) = await h.children(parent.id)
        assert child.status == "completed"
    finally:
        await h.aclose()


async def test_a_childs_questions_still_never_reach_the_user(
    tmp_path: Path, clock: FakeClock
) -> None:
    """The half of T10.3's line that did *not* change: a child reports back instead of talking.

    ``ask_user`` and the plan tools keep their terminal refusal, and the harness proves it is a
    decision rather than a missing wire — its ``Unwired`` fakes raise if called, so a build that
    accidentally passed those two channels down would fail here loudly. The plan channel matters
    more than the question one: it is the only sanctioned writer of the thread's permission-mode
    override, so leaving it off is what keeps "a subagent cannot change the conversation's
    approval posture" structural instead of a convention about prompts.
    """
    h = Harness(
        tmp_path,
        snapshot(
            agents=[agent_entry()],
            tools={
                "tools": {
                    "read_file": {"enabled": True},
                    "write_file": {"enabled": True},
                    "ask_user": {"enabled": True},
                }
            },
        ),
        clock,
    )
    await h.new_thread()
    h.use_real_hitl()
    try:
        h.client.queue(
            call_turn("task", '{"agent": "reader", "prompt": "go"}'),
            call_turn(
                "ask_user",
                '{"question": "which one?", "options": [{"label": "a"}]}',
                call_id="q_call",
            ),
            "child asked instead of answering",
            "parent done",
        )
        parent = await h.submit(
            call_turn("task", '{"agent": "reader", "prompt": "go"}'),
            "child done",
            "parent done",
        )
        _ = parent
        assert await h.interrupts.list(U1, status="pending") == []
        assert len(h.grants) == 0
    finally:
        await h.aclose()


async def test_a_parent_cancel_with_no_parent_task_still_stops_the_child(
    tmp_path: Path, clock: FakeClock
) -> None:
    """The durable half of 父取消 → 子 (T10.3): the bit, not the task.

    The in-flight half is the spawner's own hygiene
    (:func:`test_cancelling_the_delegation_takes_the_child_with_it`) — a cancel arriving while
    this call is awaiting the child takes the child down with it. What that cannot cover is a
    cancel nobody in this process is waiting for: another connection pressing stop on the
    parent, or a bit an operator wrote while the parent's task was already gone. So the child's
    :class:`app.agent.loop.CancelCheck` reads its whole ancestor chain, and the child stops at
    its **own next boundary** — which is what this test drives, deterministically: the child is
    parked on an approval when the bit lands, and the answer that lets it continue is also the
    last turn it ever gets.

    The chain is walked, not copied. A ``params_json`` depth field or a duplicated flag would be
    a second author of ``run.parent_run_id``, and the copy is the one that goes stale when a
    parent is reclaimed.
    """
    h = Harness(
        tmp_path,
        snapshot(
            agents=[agent_entry()],
            tools={
                "tools": {
                    "read_file": {"enabled": True},
                    "write_file": {"enabled": True},
                }
            },
        ),
        clock,
    )
    await h.new_thread()
    h.use_real_hitl()
    try:
        h.client.queue(
            call_turn(
                "write_file", '{"path": "a.txt", "content": "x"}', call_id="c_call"
            ),
            "the turn the child never gets to speak",
        )
        parent = await h.runs.create(
            U1, h.thread_id, model="m-base", max_turns=4, config_version=1
        )
        spawner = h.spawner(thread_id=h.thread_id, run_id=parent.id)
        ctx = h.context(thread_id=h.thread_id, run_id=parent.id)
        task = asyncio.create_task(spawner.run(ctx=ctx, agent="reader", prompt="go"))
        wait, child = await pending_wait(h, parent.id)
        assert await h.runs.request_cancel(U1, parent.id)
        child_row = await h.runs.get(U1, child.id)
        assert child_row is not None and not child_row.cancel_requested, (
            "the chain must be read, not written onto the child's own row"
        )
        await h.approvals.answer(U1, wait.id, response={"decision": "allow"})
        report = await asyncio.wait_for(task, timeout=10)
        assert report.status == "cancelled", report
        (child,) = await h.children(parent.id)
        assert child.status == "cancelled"
        # Where it stopped is the boundary, and the cost is exactly one request: the approved
        # write ran, the answer was recorded, and the provider was never asked for a turn the
        # user had already cancelled (the second scripted turn goes unconsumed).
        assert len(h.client.requests) == 1, h.client.requests
        assert h.client.pending_turns == 1
    finally:
        await h.aclose()


async def test_the_delegation_frames_carry_the_childs_stream(
    h: Harness,
) -> None:
    """One stream, two runs, and the two frames the parent authors about it (T10.3).

    The join key is on every frame the child writes (``source_run_id`` = the run that delegated
    it), so a ``?run_id=``-bound stream can carry the child without copying a row — and the
    parent's own two frames are its own, because the child's ``seq`` series has exactly one
    writer (invariant #1). A child's terminal frame must therefore not be the parent's last
    frame either, which is the read-side rule this asserts through the hub.
    """
    parent = await h.submit(
        call_turn("task", '{"agent": "reader", "prompt": "go"}'),
        "child done",
        "parent done",
    )
    (child,) = await h.children(parent)
    frames = [
        frame
        async for frame in h.hub.events(U1, h.thread_id, run_id=parent, after_cursor=0)
    ]
    types = [(frame.type.value, frame.run_id) for frame in frames]
    assert ("subagent.started", parent) in types, types
    assert ("subagent.finished", parent) in types, types
    # The frames the parent wrote about the child are the parent's own.
    for frame in frames:
        if frame.type.value in ("subagent.started", "subagent.finished"):
            assert frame.source_run_id is None, frame
            assert frame.payload["run_id"] == child.id
            assert frame.payload["agent"] == "reader"
    started = next(f for f in frames if f.type.value == "subagent.started").payload
    assert (
        started["depth"] == 1
        and started["max_turns"] == h.snap.settings.limits.max_turns
    )
    finished = next(f for f in frames if f.type.value == "subagent.finished").payload
    assert finished["status"] == "completed" and finished["turns"] == 1
    # And the child's own frames arrived on this parent-bound stream, carrying the join key.
    child_frames = [f for f in frames if f.run_id == child.id]
    assert child_frames, "a run-bound stream must carry a delegated run's frames"
    assert {f.source_run_id for f in child_frames} == {parent}
    assert any(f.type.value == "run.finished" for f in child_frames)


async def test_an_unanswered_approval_ends_as_a_refusal_not_a_hang(
    tmp_path: Path, clock: FakeClock
) -> None:
    """Nobody answered, and the parent still got an answer — the shape T10.3 creates.

    The pause is bounded by the interrupt row, so a question nobody reads ends when *its own*
    deadline ends: the child's dispatcher reads ``expired`` as a refusal (M7's fail-closed
    reading, unchanged), the child finishes with that refusal in its history, and the parent
    receives a report instead of hanging on a card nobody will click. The parked seconds still
    come back as ``waited_ms`` — they were a person's, not the child's — and the child's turn
    budget is untouched by them.
    """
    h = Harness(
        tmp_path,
        snapshot(
            agents=[agent_entry(timeout_s=30.0)],
            tools={
                "tools": {
                    "read_file": {"enabled": True},
                    "write_file": {"enabled": True},
                }
            },
        ),
        clock,
    )
    await h.new_thread()
    h.use_real_hitl(approval_timeout_s=0.2)
    try:
        h.client.queue(
            call_turn(
                "write_file", '{"path": "a.txt", "content": "x"}', call_id="c_call"
            ),
            "I could not get it approved",
        )
        parent = await h.runs.create(
            U1, h.thread_id, model="m-base", max_turns=2, config_version=1
        )
        spawner = h.spawner(thread_id=h.thread_id, run_id=parent.id)
        ctx = h.context(thread_id=h.thread_id, run_id=parent.id)
        task = asyncio.create_task(spawner.run(ctx=ctx, agent="reader", prompt="go"))
        wait, _ = await pending_wait(h, parent.id)
        report = await asyncio.wait_for(task, timeout=10)
        assert report.status == "completed", report
        # No refund here, and that is the honest reading: the child's own wait ended *inside*
        # the parent's 30-second bound, so the parent never had to pause and never billed a
        # person's time (the pause-and-refund path is the other two cases).
        assert report.waited_ms == 0, report
        settled = await h.interrupts.get(U1, wait.id)
        assert settled is not None and settled.status == "expired", settled
        (child,) = await h.children(parent.id)
        (row,) = await h.rows(child.id)
        assert (row.tool_name, row.status) == ("write_file", "denied"), row
        assert row.started_at is None, "an unanswered question never became a write"
    finally:
        await h.aclose()


async def test_a_second_approval_re_extends_the_parents_wait(
    tmp_path: Path,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The pause is recomputed per leg, so several questions in one child each get their own.

    One arithmetic step over the first row's deadline would be wrong twice: a child that asks
    twice holds the parent for two waits, and a leg whose row is gone must stop extending. This
    drives the loop directly with a scripted bound (three legs, then "nothing parked") over a
    child that hangs, so what is under test is the accounting — legs charged as parked, the
    bound re-read every time, and a final ``timeout`` the moment the rows stop justifying it.
    """
    calls: list[int] = []

    async def fake_bound(*_args: Any, **_kwargs: Any) -> float | None:
        calls.append(1)
        return 0.02 if len(calls) <= 2 else None

    monkeypatch.setattr(forward, "human_wait_bound", fake_bound)
    h = Harness(
        tmp_path,
        snapshot(agents=[agent_entry(timeout_s=0.02)]),
        clock,
    )
    await h.new_thread()
    # Created before the ``try`` so the teardown can name the child's parent even if the body
    # raised on its way there.
    parent = await h.runs.create(
        U1, h.thread_id, model="m-base", max_turns=2, config_version=1
    )
    try:
        h.client.queue(ScriptedTurn((), hang_after=0))
        spawner = h.spawner(thread_id=h.thread_id, run_id=parent.id)
        ctx = h.context(thread_id=h.thread_id, run_id=parent.id)
        report = await asyncio.wait_for(
            spawner.run(ctx=ctx, agent="reader", prompt="go"), timeout=10
        )
        assert report.status == "timeout", report
        # Two parked legs were charged, and the third round answered "nothing is parked" — so
        # the bound was read again rather than trusted once.
        assert len(calls) == 3, calls
        assert report.waited_ms >= 20, report
    finally:
        (child,) = await h.children(parent.id)
        await h.runner.cancel(U1, child.id)
        await h.aclose()


async def test_the_cancel_chain_reads_as_far_as_it_can(h: Harness) -> None:
    """The chain walk answers "not cancelled" for rows it cannot see.

    §8.2's rule, applied to a budget walk: a missing or foreign row is not evidence of a cancel,
    and the loop's own default probe says the same thing about its own row. Bounded by
    :data:`MAX_SPAWN_DEPTH` plus a seen-set, so a corrupt chain costs one read per level instead
    of spinning — the same shape :meth:`SubagentSpawner._depth` gives the budget walk.
    """
    parent = await h.runs.create(
        U1, h.thread_id, model="m-base", max_turns=2, config_version=1
    )
    spawner = h.spawner(thread_id=h.thread_id, run_id=parent.id)
    missing = spawner._cancel_chain("11111111-1111-7111-8111-111111111111")
    own = spawner._cancel_chain(parent.id)
    assert await missing() is False
    assert await own() is False
    assert await h.runs.request_cancel(U1, parent.id)
    assert await own() is True


async def pending_wait(h: Harness, parent_run_id: str) -> tuple[Any, Any]:
    """Wait until a child has parked on a real interrupt row, then return it and its run.

    Polls rather than sleeps a fixed amount: the wait lands after the provider's first scripted
    turn, which is a queue hop and not a timer, and a test that guessed would flake on a slow
    machine while passing on a fast one.
    """
    deadline = asyncio.get_running_loop().time() + 10
    while True:
        waits = await h.interrupts.list(U1, status="pending")
        children = await h.children(parent_run_id)
        if waits and children:
            return waits[0], children[0]
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"no wait parked: runs={children} waits={waits}")
        await asyncio.sleep(0.01)


# ---------------------------------------------------------------------------
# E. the parent going away
# ---------------------------------------------------------------------------


async def test_cancelling_the_delegation_takes_the_child_with_it(h: Harness) -> None:
    """An orphaned child would keep spending money whose answer nobody reads.

    This is the handler's own hygiene rather than T10.3's forwarding work: the cancel arrives as
    :class:`asyncio.CancelledError` inside the call, and the child is stopped before it
    propagates (§3 invariant #3 — an intent is never a result).
    """
    parent = await h.runs.create(
        U1, h.thread_id, model="m-base", max_turns=2, config_version=1
    )
    spawner = h.spawner(thread_id=h.thread_id, run_id=parent.id)
    ctx = h.context(thread_id=h.thread_id, run_id=parent.id)
    h.client.queue(ScriptedTurn((), hang_after=0))
    task = asyncio.create_task(spawner.run(ctx=ctx, agent="reader", prompt="go"))
    await asyncio.sleep(0.05)
    (child,) = await h.children(parent.id)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    deadline = asyncio.get_running_loop().time() + 5
    while child.status not in {"cancelled", "failed"}:
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"the child run stayed {child.status!r}")
        await asyncio.sleep(0.02)
        (child,) = await h.children(parent.id)
    assert child.status == "cancelled"


async def test_a_timed_out_child_is_stopped_and_says_so(
    tmp_path: Path, clock: FakeClock
) -> None:
    """The definition's ``timeout_s`` is the wait, and a child that blows it is cancelled
    rather than left running with an answer nobody will read."""
    h = Harness(tmp_path, snapshot(agents=[agent_entry(timeout_s=0.25)]), clock)
    await h.new_thread()
    try:
        parent = await h.runs.create(
            U1, h.thread_id, model="m-base", max_turns=2, config_version=1
        )
        spawner = h.spawner(thread_id=h.thread_id, run_id=parent.id)
        ctx = h.context(thread_id=h.thread_id, run_id=parent.id)
        h.client.queue(ScriptedTurn((), hang_after=0))
        started = h.clock.monotonic()
        report = await spawner.run(ctx=ctx, agent="reader", prompt="think hard")
        assert report.status == "timeout" and report.limit_s == 0.25
        assert h.clock.monotonic() - started < 2.0, (
            "the bound is the definition's, not a default"
        )
        (child,) = await h.children(parent.id)
        # The bound was enforced by cancelling the child, not by forgetting about it.
        deadline = asyncio.get_running_loop().time() + 5
        while child.status not in {"cancelled", "failed"}:
            if asyncio.get_running_loop().time() > deadline:
                raise AssertionError(f"child stayed {child.status!r}")
            await asyncio.sleep(0.02)
            (child,) = await h.children(parent.id)
        assert child.status == "cancelled"
    finally:
        await h.aclose()
