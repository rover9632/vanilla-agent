"""``FakeSandbox``: the reference implementation of the seam (T6.3).

Hermetic by construction — no processes, no filesystem outside the test,
no clock surprises (sleeps are the *stub's* choice, not the wall clock's).
Its job is to let tool/dispatcher tests (T6.5–T6.8) assert *what argv,
cwd, env and timeout the sandbox was asked for*, which is exactly what
the docker e2e cases cannot check cheaply. The behavioral twin of
``DockerSandbox`` is asserted where it matters: ensure-is-idempotent,
exec-before-ensure fails, timeouts kill and report, calls are recorded
in order.

Stubbing model:

* built-in ``echo`` / ``true`` / ``false`` behave as the shell commands
  (stdout-joined args, exit 0, exit 1) so the common assertion shapes
  need no setup;
* :meth:`stub` registers a canned :class:`ExecResult` (or an async
  callable) for an exact argv — a callable receives the recorded call and
  may ``await`` to simulate a long run, in which case ``timeout_s``
  enforcement is real asyncio cancellation of the stub;
* unmatched argv returns exit 127 with a stderr naming the missing stub —
  the *loud* default: a test that accidentally exercises an unstubbed
  command sees "no stub", never a silent success.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field

from app.config.schema import NetworkMode
from app.sandbox.base import (
    TIMEOUT_EXIT_CODE,
    ExecResult,
    SandboxError,
    SandboxInfo,
    SandboxLimits,
    SandboxState,
    parse_size_spec,
)
from app.workspace.paths import WorkspacePaths


@dataclass(frozen=True)
class FakeExecCall:
    """One recorded :meth:`FakeSandbox.exec` — the argv contract tools owe."""

    user: str
    argv: tuple[str, ...]
    cwd: str | None
    env: Mapping[str, str]
    timeout_s: float | None


StubResponse = ExecResult | Callable[[FakeExecCall], Awaitable[ExecResult]]


@dataclass
class FakeSandbox:
    """In-memory ``Sandbox`` for tests (see the seam docstring in
    :mod:`app.sandbox.base` for the contract implemented here)."""

    limits: SandboxLimits
    #: Every exec, in call order, across all workspaces.
    calls: list[FakeExecCall] = field(default_factory=list)
    #: execs per user that actually hit creation vs reuse (assertions on
    #: ``ensure`` idempotency read this, not internal dicts).
    ensure_count: dict[str, int] = field(default_factory=dict)

    _stubs: dict[tuple[str, ...], StubResponse] = field(
        default_factory=dict, init=False, repr=False
    )
    _live: dict[str, SandboxInfo] = field(default_factory=dict, init=False, repr=False)
    _released: list[str] = field(default_factory=list, init=False, repr=False)
    #: Containers that exist, whether or not a session holds one: the
    #: docker-side distinction (ADR-005's long-lived container) is
    #: ``release`` = session leaves, ``stop`` = container dies. Only
    #: ``stop`` empties this ledger, so ``state`` still says ``running``
    #: after a release. (The capacity gate deliberately keeps counting
    #: ``_live`` — tightening it to the docker-side fleet view is not
    #: this seam's question to answer, and every existing eviction test
    #: reads the session-shaped count.)
    _containers: dict[str, SandboxInfo] = field(
        default_factory=dict, init=False, repr=False
    )
    _stopped: list[str] = field(default_factory=list, init=False, repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.limits, SandboxLimits):
            raise SandboxError("FakeSandbox.limits must be a SandboxLimits")

    # -- test-side setup ----------------------------------------------------

    def stub(self, argv: Sequence[str], response: StubResponse) -> None:
        """Register the exact-argv response (last registration wins)."""
        key = tuple(argv)
        if not key or not key[0].strip():
            raise SandboxError("stub argv must start with a program name")
        self._stubs[key] = response

    def live_users(self) -> tuple[str, ...]:
        """Users with a live (ensured, unreleased) fake container."""
        return tuple(sorted(self._live))

    def released_users(self) -> tuple[str, ...]:
        """Users whose :meth:`release` ran, in order."""
        return tuple(self._released)

    def stopped_users(self) -> tuple[str, ...]:
        """Users whose :meth:`stop` actually removed a container, in order.

        A stop against an absent workspace is a no-op and is *not*
        recorded — tests asserting idempotency count this list, not calls.
        """
        return tuple(self._stopped)

    # -- the Sandbox seam -----------------------------------------------------

    async def ensure(self, ws: WorkspacePaths) -> SandboxInfo:
        user = ws.user_id
        self.ensure_count[user] = self.ensure_count.get(user, 0) + 1
        existing = self._live.get(user)
        if existing is None and len(self._live) >= self.limits.max_live_containers:
            # The §8.10b capacity gate, mirrored so tools/dispatcher tests
            # see the same shape T6.4 will raise through
            # ``SandboxCapacityError``. Reuse of an already-live workspace
            # never trips it — the gate is on *growth*.
            raise SandboxError(
                f"sandbox capacity reached: {len(self._live)} live containers "
                f"== limits.max_live_containers ({self.limits.max_live_containers}); "
                "release an idle workspace or raise settings.sandbox.max_live_containers"
            )
        if existing is not None:
            return SandboxInfo(
                workspace_user=existing.workspace_user,
                image=existing.image,
                network_mode=existing.network_mode,
                container_ref=existing.container_ref,
                created=False,
            )
        info = SandboxInfo(
            workspace_user=user,
            image=self.limits.image,
            network_mode=self.limits.network_mode,
            container_ref=f"fake-{user}",
            created=True,
        )
        self._live[user] = info
        self._containers[user] = info
        return info

    async def exec(
        self,
        ws: WorkspacePaths,
        *,
        argv: Sequence[str],
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        timeout_s: float | None = None,
    ) -> ExecResult:
        user = ws.user_id
        if user not in self._live:
            # The contract DockerSandbox will also enforce (T6.4): exec is
            # not a lazy ensure — the caller must have passed through
            # ensure (and therefore the capacity gate) first.
            raise SandboxError(f"fake sandbox for user {user!r} was not ensured")
        if not argv or not any(str(a).strip() for a in argv):
            raise SandboxError("exec argv must not be empty")
        call = FakeExecCall(
            user=user,
            argv=tuple(str(a) for a in argv),
            cwd=cwd,
            env=dict(env or {}),
            timeout_s=timeout_s,
        )
        self.calls.append(call)

        response = self._stubs.get(call.argv)
        if response is None:
            built = _builtin_response(call)
            if built is not None:
                return built
            return ExecResult(
                exit_code=127,
                stdout="",
                stderr=f"fake sandbox: no stub for argv {list(call.argv)!r}",
            )
        if isinstance(response, ExecResult):
            return response

        if timeout_s is None:
            return await response(call)
        try:
            async with asyncio.timeout(timeout_s):
                return await response(call)
        except TimeoutError:
            # Same observation surface as T6.4's kill: timed_out + 124,
            # and the stub actually got cancelled (asyncio.timeout does
            # that on scope exit, which is the point of this path).
            return ExecResult(
                exit_code=TIMEOUT_EXIT_CODE,
                stdout="",
                stderr=f"fake sandbox: timed out after {timeout_s}s",
                timed_out=True,
            )

    async def release(self, ws: WorkspacePaths) -> None:
        user = ws.user_id
        self._live.pop(user, None)
        self._released.append(user)

    async def state(self, ws: WorkspacePaths) -> SandboxState:
        # The fake models a live-or-absent substrate: docker's
        # ``stopped`` (an exited managed container waiting on reconcile)
        # has no in-memory analogue, and nothing in the suite needs one
        # — the docker-marked cases check the running→absent round trip.
        info = self._containers.get(ws.user_id)
        if info is None:
            return SandboxState(state="absent")
        return SandboxState(state="running", container_ref=info.container_ref)

    async def stop(self, ws: WorkspacePaths) -> None:
        user = ws.user_id
        self._live.pop(user, None)
        if self._containers.pop(user, None) is not None:
            self._stopped.append(user)


def _builtin_response(call: FakeExecCall) -> ExecResult | None:
    """echo/true/false, so the shape-every-test-wants needs no stub."""
    program = call.argv[0]
    if program == "echo":
        return ExecResult(exit_code=0, stdout=" ".join(call.argv[1:]) + "\n", stderr="")
    if program == "true":
        return ExecResult(exit_code=0, stdout="", stderr="")
    if program == "false":
        return ExecResult(exit_code=1, stdout="", stderr="")
    return None


def fake_limits(
    *,
    network_mode: NetworkMode = NetworkMode.NONE,
    image: str = "vanilla-agent/sandbox:fake",
    max_live_containers: int = 8,
) -> SandboxLimits:
    """The limits fixture tests share (defaults mirror the shipped
    ``config/settings.yaml`` strict posture; only the three knobs tests
    ever vary are exposed)."""
    return SandboxLimits(
        # Same parser the config path uses, so a fake limit and a real one
        # cannot drift in what "2g" means.
        memory_bytes=parse_size_spec("2g"),
        cpus=1.0,
        pids_limit=256,
        network_mode=network_mode,
        max_live_containers=max_live_containers,
        idle_ttl_s=900.0,
        image=image,
        image_source="fake",
    )
