"""Shared HTTP-test harness for the API modules (not a test file).

Lives here rather than in ``conftest.py`` because the doubles and helpers are useful
to a test module that wants none of the fixtures, and because ``conftest.py`` should
hold only what pytest has to discover.

The point of the whole file: **the tests run against the real app.** Config is the
shipped ``config/`` snapshot, the session gate and CSRF middleware are the production
ones, and the run is supervised by the real :class:`app.agent.runner.RunManager` on the
real :class:`app.agent.sse.EventHub`. The single injected collaborator is the provider
client (:func:`app.main.build_runtime`'s ``client_factory``), because that is the one
dependency a test may not pay money or network for. ``Runtime`` is frozen by design, so
a test that needs a collaborator to *misreport* builds a standalone router slice
instead of patching the graph.
"""

from __future__ import annotations

import asyncio
import json
import re
from contextlib import suppress
from typing import Any

import httpx
import yaml
from fastapi import FastAPI
from hermetic_env import hermetic_environ

from app.agent.assembly import ClientFactory
from app.agent.model import ScriptedModelClient, ScriptedTurn, TextDelta
from app.core.env import REPO_ROOT, EnvSettings
from app.main import create_app

PW = "a-long-enough-signup-passphrase"


#: Mirrors :func:`app.agent.context.format_time_suffix` — the wall-clock line the
#: assembly writes onto every user row. Tests that assert on the *user's* words
#: strip it (that is exactly what the web client does; a test comparing stored
#: text to what the user typed should read like the user, not like the clock);
#: ``test_agent_assembly`` pins the format itself against the real function.
TIME_SUFFIX_RE = re.compile(
    r"\n\[Current time: \d{4}-\d{2}-\d{2} \d{2}:\d{2} "
    r"\(UTC(?:[+-]\d{2}:\d{2})?\) [A-Za-z]+\]$"
)

#: Same line, not anchored: the T14.7 清点段 renders *after* the row's text, so
#: in an image-bearing opening turn the clock line sits mid-message.
_TIME_SUFFIX_INLINE_RE = re.compile(TIME_SUFFIX_RE.pattern[:-1])


def strip_time_suffix(text: str, *, anywhere: bool = False) -> str:
    """The stored text minus its time line. `anywhere=True` removes the line at
    any position (mid-message, before the attachment manifest) rather than only
    as the trailing line the frontend strips."""
    if anywhere:
        return _TIME_SUFFIX_INLINE_RE.sub("", text, count=1)
    return TIME_SUFFIX_RE.sub("", text)


def _shipped_default_model() -> str:
    """The deployment default model name, READ rather than restated.

    The suite's claim is "the API follows the configured default" — who that
    default is belongs to ``config/``, so a deployment moving ``model_name``
    moves the tests with it instead of turning a routine config edit into a
    test edit. The local overlay is applied the way the loader defines it —
    replacement, the last existing file wins (``config_allow_local=True`` in
    :func:`test_env`).
    """
    provider: dict[str, Any] = {}
    for name in ("settings.yaml", "settings.local.yaml"):
        path = REPO_ROOT / "config" / name
        if path.exists():
            block = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get(
                "provider"
            )
            provider = block if isinstance(block, dict) else {}
    model = provider.get("model_name")
    assert isinstance(model, str) and model, "no provider.model_name in the config tree"
    return model


DEFAULT_MODEL = _shipped_default_model()
API = "/api/v1"
MAX_PAGE = 100  # app.api.threads.MAX_PAGE, restated so the bound is named in tests


class Answers(ScriptedModelClient):
    """A provider that answers every call, for as many runs as the test needs.

    :class:`app.agent.model.ScriptedModelClient` is script-once by design ("running out
    of scripts is an error, not a silent stop"), which is right for a loop test and
    wrong here: one client serves a whole config generation, so a second run born on it
    must find a turn waiting.
    """

    def __init__(self, factory: ProviderFactory) -> None:
        super().__init__()
        self.closes = 0
        #: Read from the factory rather than captured, so a test can flip ``park``
        #: before the *next* request on an already-built client.
        self._factory = factory
        #: Every request the model saw — how a test asserts what the run was told
        #: without reaching into the loop.
        self.seen: list[Any] = []

    def _script(self) -> Any:
        if self._factory.park:
            return ScriptedTurn((TextDelta("half an answer"),), hang_after=1)
        return "the answer"

    async def stream(self, req: Any) -> Any:
        self.queue(self._script())
        self.seen.append(req)
        return await super().stream(req)

    async def aclose(self) -> None:
        self.closes += 1


class ProviderFactory:
    """The ``client_factory`` seam as a knob: ``park=True`` makes the next run stall
    inside the model stream, the only deterministic way to hold a run open from outside
    the supervisor."""

    def __init__(self) -> None:
        self.park = False
        self.built: list[Answers] = []

    def __call__(self, _config: Any) -> Answers:
        client = Answers(self)
        self.built.append(client)
        return client

    @property
    def current(self) -> Answers:
        assert self.built, "no run has been submitted yet"
        return self.built[-1]


def test_env(tmp_path: Any) -> EnvSettings:
    """A temp data dir over the **shipped** config, so the snapshot under test is the
    one a deployment serves (§8.7 trust violations demoted the way a dev checkout
    needs)."""
    return EnvSettings(
        repo_root=REPO_ROOT,
        data_dir=tmp_path / "data",
        config_dir=REPO_ROOT / "config",
        openai_api_key="test-key-not-a-secret",
        session_cookie_secure=False,
        config_allow_local=True,
        # The hermetic gate must not reach for a container runtime, so boot never
        # probes docker: the workspace file tools (the ones these tests drive) are
        # host-side by design (ADR-006), and a machine with no daemon has to produce
        # the same result as one with a daemon that is merely busy. The sandbox-backed
        # tools get their own suite under ``make test-docker``.
        sandbox_mode="off",
    )


async def boot(env: EnvSettings, provider: ClientFactory) -> tuple[FastAPI, Any]:
    """The assembled app plus its runtime (the caller closes the DB).

    ``provider`` is typed as the seam the assembler actually accepts
    (:data:`app.agent.assembly.ClientFactory`), not as :class:`ProviderFactory`: the tool
    and HITL suites queue their own scripted turns and pass their own factory double, and
    the harness must not be the place that decides which shape a provider may take.
    """
    app = await create_app(
        env=env,
        environ=hermetic_environ(),
        client_factory=provider,
    )
    return app, app.state.runtime


def open_client(app: FastAPI) -> httpx.AsyncClient:
    """A client with its own cookie jar.

    One :class:`httpx.AsyncClient` holds one set of cookies, so signing a second user in
    on the same instance silently replaces the first one's session *and* CSRF token —
    which turns a cross-user test into a CSRF test (a real 403, for the wrong reason).
    """
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    )


class Session:
    """A registered, logged-in user whose writes carry the CSRF token (§8.3)."""

    def __init__(self, client: httpx.AsyncClient, email: str, token: str) -> None:
        self.client = client
        self.email = email
        self.token = token

    async def get(self, path: str, **params: Any) -> httpx.Response:
        return await self.client.get(f"{API}{path}", params=params)

    async def post(
        self, path: str, json: Any = None, *, csrf: bool = True
    ) -> httpx.Response:
        headers = {"X-CSRF-Token": self.token} if csrf else {}
        return await self.client.post(f"{API}{path}", json=json, headers=headers)

    def stream(self, path: str, **params: Any) -> Any:
        """A streaming GET. The CSRF gate never applies (§7: safe method), and the
        resume header is passed explicitly by the tests that need it."""
        return self.client.stream("GET", f"{API}{path}", params=params)

    async def close(self) -> None:
        await self.client.aclose()

    def __repr__(self) -> str:  # pragma: no cover - assertion output only
        return f"<Session {self.email}>"


async def sign_in(client: httpx.AsyncClient, email: str) -> Session:
    """Register + login, returning the session with its CSRF token (§8.3: the token is
    minted by the login response and by ``GET /auth/me``; this takes the former)."""
    registered = await client.post(
        f"{API}/auth/register", json={"email": email, "password": PW}
    )
    assert registered.status_code == 201, registered.text
    login = await client.post(
        f"{API}/auth/login", json={"email": email, "password": PW}
    )
    assert login.status_code == 200, login.text
    token = client.cookies["vanilla_csrf"]
    assert token
    return Session(client, email, token)


async def new_thread(user: Session, **body: Any) -> str:
    response = await user.post("/threads", json=body)
    assert response.status_code == 201, response.text
    thread_id = response.json()["id"]
    assert isinstance(thread_id, str)
    return thread_id


async def wait_status(
    user: Session, run_id: str, wanted: str, *, timeout: float = 5.0
) -> dict[str, Any]:
    """Poll the run row until it settles: a run is a background task, so a test that
    reads its outcome without waiting is asserting against a race."""
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        response = await user.get(f"/runs/{run_id}")
        assert response.status_code == 200, response.text
        body = response.json()
        if body["status"] in {"completed", "failed", "cancelled"}:
            assert body["status"] == wanted, body
            return body
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"run stayed {body['status']!r}, wanted {wanted!r}")
        await asyncio.sleep(0.01)


def envelope(response: httpx.Response) -> dict[str, Any]:
    body = response.json()
    assert set(body) == {"error"}, body
    return body["error"]  # type: ignore[no-any-return]


def parse_frames(raw: str) -> list[dict[str, str]]:
    """Minimal SSE reader: the frames a client would see, in order.

    Written here (not in a test) because both the stream tests and any future client
    smoke need the same three-line parse — and parsing the wire is the assertion that
    makes "we emit §7's format" checkable instead of merely claimed.
    """
    frames: list[dict[str, str]] = []
    for block in raw.split("\n\n"):
        if not block.strip():
            continue
        fields: dict[str, str] = {}
        for line in block.split("\n"):
            if line.startswith(":"):
                fields.setdefault("comment", "")
                fields["comment"] = line[1:].strip()
            elif ": " in line:
                key, _, value = line.partition(": ")
                fields[key] = value
            elif line.endswith(":"):
                fields[line[:-1]] = ""
        frames.append(fields)
    return frames


def cursors(frames: list[dict[str, str]]) -> list[int]:
    """The ``id:`` fields, as integers (frames without one — ``retry:``, ``: ping`` —
    are skipped, which is exactly the property being tested)."""
    return [int(f["id"]) for f in frames if "id" in f]


# ---------------------------------------------------------------------------
# streaming client
# ---------------------------------------------------------------------------

_END = object()

#: Streams that were opened and never closed. A test that fails before its
#: :meth:`Stream.close` leaves an ASGI call awaiting its disconnect forever, and the app
#: fixture's teardown then waits on a request that will never finish — a hung suite
#: instead of a failed test (this cost real debugging time; the registry is the fix).
LIVE_STREAMS: list[Stream] = []


async def close_live_streams() -> None:
    for stream in LIVE_STREAMS:
        await stream.close()


class Stream:
    """An in-process ASGI client for a streaming response.

    ``httpx.ASGITransport`` is unusable here for one specific reason: its
    ``handle_async_request`` awaits the whole application call before it returns a
    ``Response``, so a body that never ends is indistinguishable from a slow one — every
    ``client.stream()`` on a long-lived SSE route hangs. Driving the ASGI callable
    directly keeps the *entire* production path (middleware stack, routing,
    ``StreamingResponse``, and the hub generator under it) and only drops TCP framing,
    which is not what these tests are about.

    It also makes **disconnect** something a test can mean: :meth:`close` delivers
    ``http.disconnect`` the way a server would, which is the only way to assert §7's
    "断开 ≠ 取消" instead of arguing that it must hold.
    """

    def __init__(
        self,
        app: Any,
        path: str,
        *,
        query: str = "",
        headers: list[tuple[bytes, bytes]] | None = None,
    ) -> None:
        self._app = app
        self.status: int | None = None
        self.headers: dict[str, str] = {}
        self._queue: asyncio.Queue[Any] = asyncio.Queue()
        self._gone = asyncio.Event()
        self._buffer = ""
        self._task = asyncio.create_task(
            self._app(
                self._scope(path, query, headers or []), self._receive, self._send
            ),
            name="asgi-stream",
        )
        LIVE_STREAMS.append(self)

    @staticmethod
    def _scope(
        path: str, query: str, extra: list[tuple[bytes, bytes]]
    ) -> dict[str, Any]:
        return {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode("ascii"),
            "query_string": query.encode("ascii"),
            "root_path": "",
            "headers": [(b"host", b"testserver"), *extra],
            "client": ("testclient", 123),
            "server": ("testserver", 80),
        }

    async def _receive(self) -> dict[str, Any]:
        await self._gone.wait()
        return {"type": "http.disconnect"}

    async def _send(self, message: dict[str, Any]) -> None:
        kind = message["type"]
        if kind == "http.response.start":
            self.status = int(message["status"])
            self.headers = {
                key.decode("latin-1").lower(): value.decode("latin-1")
                for key, value in message.get("headers", [])
            }
        elif kind == "http.response.body":
            body = message.get("body", b"")
            if body:
                self._queue.put_nowait(body.decode("utf-8"))
            # ASGI says `more_body` defaults to False, and a non-streaming response
            # (an error envelope, say) sends its body in one message and never says
            # so explicitly. Treating a missing key as "more coming" would leave a
            # reader waiting for a chunk that will never arrive.
            if not message.get("more_body", False):
                self._queue.put_nowait(_END)

    async def head(self, timeout: float = 5.0) -> int:
        """The status code, once the response has started."""
        deadline = asyncio.get_running_loop().time() + timeout
        while self.status is None:
            if asyncio.get_running_loop().time() > deadline:
                raise AssertionError("response never started")
            await asyncio.sleep(0.005)
        return self.status

    async def wait_started(self, timeout: float = 5.0) -> None:
        await self.head(timeout=timeout)

    async def chunk(self, timeout: float = 2.0) -> str:
        """The next body chunk. ``StreamEnd`` is raised by :meth:`read_all`; a bare
        ``TimeoutError`` here means "no more frames right now", which is a fact several
        tests assert."""
        return await asyncio.wait_for(self._queue.get(), timeout=timeout)

    async def frames(self, count: int, timeout: float = 3.0) -> list[dict[str, str]]:
        """Read until *count* complete frames have been parsed."""
        deadline = asyncio.get_running_loop().time() + timeout
        while len(parse_frames(self._buffer)) < count:
            if asyncio.get_running_loop().time() > deadline:
                raise AssertionError(
                    f"only {len(parse_frames(self._buffer))} of {count} frames: "
                    f"{self._buffer[:200]!r}"
                )
            try:
                item = await self.chunk(
                    timeout=max(0.05, deadline - asyncio.get_running_loop().time())
                )
            except TimeoutError:
                continue
            if item is _END:
                break
            self._buffer += item
        return parse_frames(self._buffer)

    async def until(
        self, predicate: Any, *, timeout: float = 5.0, poll: float = 0.05
    ) -> list[dict[str, str]]:
        """Keep pulling frames until ``predicate(frames)`` is true.

        A stream has no natural end, so a test that wants "the run's frames arrived on a
        connection opened before the run existed" has to poll the wire rather than await
        a response — and say so explicitly, instead of sleeping a guessed duration.
        """
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            frames = parse_frames(self._buffer)
            if predicate(frames):
                return frames
            if asyncio.get_running_loop().time() > deadline:
                raise AssertionError(
                    f"stream never satisfied the predicate: {self._buffer[:200]!r}"
                )
            try:
                item = await self.chunk(timeout=poll)
            except TimeoutError:
                continue
            if item is _END:
                return parse_frames(self._buffer)
            self._buffer += item

    async def read_all(self, timeout: float = 5.0) -> str:
        """Everything until the server ends the stream on its own.

        The assertion a stream route most needs: §7's run-bound stream *closes*, so a
        test that has to cancel it to finish is reporting a bug.
        """
        while True:
            item = await asyncio.wait_for(self._queue.get(), timeout=timeout)
            if item is _END:
                return self._buffer
            self._buffer += item

    async def close(self) -> None:
        """Hang up: deliver ``http.disconnect`` and reap the request task."""
        if self in LIVE_STREAMS:
            LIVE_STREAMS.remove(self)
        self._gone.set()
        with suppress(asyncio.CancelledError, Exception):
            await asyncio.wait_for(self._task, timeout=5)

    @property
    def pending_text(self) -> str:
        return self._buffer


async def open_stream(
    app: Any,
    user: Session,
    path: str,
    *,
    query: str = "",
    extra_headers: list[bytes] | None = None,
) -> Stream:
    """A stream request carrying this session's cookies (§7's SSE is session-gated)."""
    cookies = "; ".join(
        f"{name}={value}" for name, value in user.client.cookies.items()
    )
    headers: list[tuple[bytes, bytes]] = [(b"cookie", cookies.encode("latin-1"))]
    for raw in extra_headers or []:
        name, _, value = raw.partition(b":")
        headers.append((name.strip(), value.strip()))
    return Stream(app, path, query=query, headers=headers)


def frame_types(frames: list[dict[str, str]]) -> list[str]:
    return [f["event"] for f in frames if "event" in f]


def data_of(frame: dict[str, str]) -> dict[str, Any]:
    return json.loads(frame["data"]) if "data" in frame else {}
