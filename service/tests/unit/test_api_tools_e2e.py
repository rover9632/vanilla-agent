"""Tools end-to-end through the real stack (docs/plan.md T6.8's acceptance column).

The plan's row asks for one thing: *"ScriptedModelClient 发一次 `read_file` →
前端出现工具卡片与结果"*. This file is the backend half of that sentence; the frontend
half is ``web/src/components/toolcard.test.tsx``, and the two are joined by the generated
payload types (``make gen-ts``), so a frame asserted here is a frame the reducer is typed
against.

Everything else is real: config from the shipped ``config/``, the session and CSRF gates,
:class:`app.agent.runner.RunManager`, :class:`app.agent.sse.EventHub`, the SQLite writer,
:class:`app.tools.registry.ToolRegistry` built from
:data:`app.tools.builtin.BUILTIN_TOOL_SPECS`, and a
:class:`app.tools.dispatcher.ToolDispatcher` assembled by
:meth:`app.agent.assembly.RunAssembler.submit` the way a deployment gets it. Only the
provider is scripted, because paying a model to learn that it may call ``read_file`` is
not what this milestone changed.

What each case proves, in the order they appear:

* a call travels the wire from its first fragment to its result, and the durable rows
  agree with the stream — :func:`test_a_read_file_call_streams_a_card_and_returns_its_result`;
* the model is *given back* what the tool returned, wrapped as data (§8.5), or the loop
  is a conversation with amnesia — :func:`test_the_tool_result_goes_back_to_the_model_wrapped_as_data`;
* a skill can be loaded and then followed, with the procedure reaching the model as
  instruction rather than as evidence, and a companion file reachable from the listing —
  :func:`test_a_skill_is_loaded_then_followed` (T9.3's acceptance half);
* a call that did not run says *why* in a code rather than only in prose —
  :func:`test_a_disabled_tool_is_classified_not_merely_failed` and the three after it;
* a deployment without a container runtime degrades in its *answers*, not in its
  architecture — :func:`test_a_sandbox_backed_tool_reports_the_missing_substrate`;
* an oversized result stays bounded on the stream while staying whole in history —
  :func:`test_the_stream_preview_is_bounded_and_history_keeps_the_whole_result`.

``SANDBOX_MODE=off`` comes from the shared test env (``http_app.test_env``), so the
hermetic gate never shells out to docker; the container-backed tools against a real daemon
are ``tests/docker/test_tools_sandbox_e2e.py``.
"""

from __future__ import annotations

import asyncio
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi import FastAPI
from http_app import (
    API,
    REPO_ROOT,
    Session,
    boot,
    close_live_streams,
    data_of,
    frame_types,
    new_thread,
    open_client,
    open_stream,
    parse_frames,
    sign_in,
    wait_status,
)

from app.agent.model import (
    ScriptedModelClient,
    ScriptedTurn,
    Stop,
    StopReason,
    ToolCallDelta,
)
from app.config.loader import compose_permission_rule_lines
from app.config.schema import BUILTIN_TOOL_NAMES
from app.core.env import EnvSettings
from app.core.principal import Principal
from app.db.tool_calls import ToolCallRepo
from app.skills.frontmatter import SKILL_FILENAME
from app.tools.builtin import BUILTIN_TOOL_SPECS
from app.workspace.paths import ensure_workspace_root

pytestmark = pytest.mark.anyio


def _shipped_rule_label(pattern: str) -> str:
    """The ``file:line`` label the loader stamps on the shipped operator rule
    with this exact pattern (T7.3's rule_source audit shape). Derived from
    the same file the booted app loaded — when comment edits upstream move
    the rules, this expectation moves with the file instead of hardcoding a
    line number that silently rots.
    """
    text = (
        Path(__file__).resolve().parents[3] / "config" / "permissions.yaml"
    ).read_text(encoding="utf-8")
    rules = yaml.safe_load(text)["rules"]
    marks = compose_permission_rule_lines(text)
    for rule, line in zip(rules, marks.rules, strict=True):
        if rule["pattern"] == pattern:
            return f"config/permissions.yaml:{line}"
    raise AssertionError(f"no shipped rule with pattern {pattern!r}")


class Scripts:
    """A ``client_factory`` whose one client replays whatever turns a test queues.

    One instance per config generation, matching
    :class:`app.agent.assembly.ProviderClients`' laziness: :meth:`queue` may run before
    or after the client is first used, because the deque is the client's.
    """

    def __init__(self) -> None:
        self.client = ScriptedModelClient()

    def __call__(self, _config: Any) -> ScriptedModelClient:
        return self.client

    def queue(self, *turns: Any) -> None:
        self.client.queue(*turns)


@pytest.fixture
def provider() -> Scripts:
    """Overrides ``conftest.provider``: these runs need tool scripts, not prose."""
    return Scripts()


def call_turn(
    name: str,
    arguments: str,
    *,
    call_id: str = "call_0",
    chunks: int = 2,
) -> ScriptedTurn:
    """A turn that asks for one tool call, its arguments split into *chunks* pieces.

    Split on purpose: ``tool_call.args_delta`` exists because a gateway sends arguments
    in fragments, and a script that emitted the whole JSON at once would never notice a
    reducer (or an assembler) that assumed one fragment.
    """
    events: list[Any] = [ToolCallDelta(index=0, call_id=call_id, name=name)]
    size = max(1, len(arguments) // chunks + 1)
    events.extend(
        ToolCallDelta(index=0, arguments_delta=arguments[start : start + size])
        for start in range(0, len(arguments), size)
    )
    events.append(Stop(StopReason.TOOL_CALLS))
    return ScriptedTurn(tuple(events))


@dataclass
class Harness:
    """The pieces one e2e case drives, with the run helper bound to them."""

    app: FastAPI
    runtime: Any
    user: Session
    principal: Principal
    root: Path
    provider: Scripts

    async def run(self, *turns: Any) -> tuple[str, str, list[dict[str, str]]]:
        """One message, one run, every frame it produced — ``(run_id, thread_id, frames)``.

        The run id is needed to bind the stream, so the post goes first and the frames
        are read from ``event_log`` replay plus live fan-out; §7's run-bound stream
        *closes*, which is what lets this read to the end instead of timing out. (A
        thread-wide stream would never end, and a helper that polled it would spin:
        ``Stream.frames`` returns the cumulative buffer, so re-asking for "one more
        frame" returns instantly and forever. The tool frames themselves — including
        that the arguments really arrive fragmented — are what is under test here, not
        which of the two delivery paths carried them; ``test_api_stream.py`` owns that
        distinction and asserts the live path directly.)
        """
        thread_id = await new_thread(self.user)
        self.provider.queue(*turns)
        posted = await self.user.post(
            f"/threads/{thread_id}/messages", json={"content": "go"}
        )
        assert posted.status_code == 202, posted.text
        run_id = posted.json()["run_id"]
        stream = await open_stream(
            self.app,
            self.user,
            f"{API}/threads/{thread_id}/stream",
            query=f"run_id={run_id}",
        )
        assert await stream.head() == 200
        frames = parse_frames(await stream.read_all(timeout=10))
        await stream.close()
        return run_id, thread_id, frames

    async def tool_rows(self, run_id: str) -> list[Any]:
        return await ToolCallRepo(self.runtime.db).list_by_run(self.principal, run_id)


async def served(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> Harness:
    """A booted stack plus this user's real workspace, seeded with one readable file.

    The directory is created through the same layout helper the assembler uses, so the
    path under test is the one production computes; a test that invented its own
    directory would prove only that it agrees with itself.
    """
    app, runtime = booted
    # Read from the row rather than calling ``GET /auth/me``: that endpoint mints a
    # fresh CSRF cookie (§8.3), and a helper that called it would silently invalidate the
    # token the session captured at login — every later POST in the test would then fail
    # for a reason that has nothing to do with tools.
    row = await runtime.db.read(
        lambda conn: conn.execute(
            "SELECT id FROM users WHERE email = ?", (user.email,)
        ).fetchone()
    )
    assert row is not None, user.email
    user_id = str(row["id"])
    root = ensure_workspace_root(runtime.env.data_dir, user_id)
    (root / "notes").mkdir(exist_ok=True)
    (root / "notes" / "a.txt").write_text(
        "hello from the workspace\n", encoding="utf-8"
    )
    return Harness(
        app=app,
        runtime=runtime,
        user=user,
        principal=Principal(user_id),
        root=root,
        provider=provider,
    )


def payloads(frames: list[dict[str, str]], event: str) -> list[dict[str, Any]]:
    """The ``payload`` objects of every frame of type *event*.

    ``data_of`` returns the envelope (``Event``'s JSON), and the envelope is what
    :mod:`app.agent.sse` guarantees against ``event:``/``id:`` — asserted once, below,
    for every frame rather than per event type.
    """
    return [data_of(f)["payload"] for f in frames if f.get("event") == event]


async def one_call(
    h: Harness, name: str, arguments: str, *, call_id: str = "call_0"
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Run a single tool call and hand back its terminal frame payload."""
    _run_id, _thread, frames = await h.run(
        call_turn(name, arguments, call_id=call_id), ScriptedTurn.text("moved on")
    )
    failed = payloads(frames, "tool_call.failed")
    assert len(failed) == 1, frame_types(frames)
    return failed[0], frames


# ---------------------------------------------------------------------------
# The acceptance row: a call, a card, and its result
# ---------------------------------------------------------------------------


async def test_a_read_file_call_streams_a_card_and_returns_its_result(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    h = await served(booted, user, provider)
    run_id, thread_id, frames = await h.run(
        call_turn("read_file", '{"path": "notes/a.txt"}'),
        ScriptedTurn.text("The file says hello."),
    )

    started = payloads(frames, "tool_call.started")
    assert len(started) == 1, started
    # Exactly the fields the card needs, and nothing the reducer would invent.
    assert started[0] == {"index": 0, "call_id": "call_0", "name": "read_file"}

    deltas = payloads(frames, "tool_call.args_delta")
    assert "".join(d["delta"] for d in deltas) == '{"path": "notes/a.txt"}'
    assert len(deltas) > 1, "the fragments must not have collapsed into one frame"

    done = payloads(frames, "tool_call.completed")
    assert len(done) == 1, done
    outcome = done[0]
    assert outcome["status"] == "completed"
    assert outcome["code"] is None
    assert outcome["call_id"] == "call_0" and outcome["name"] == "read_file"
    assert "hello from the workspace" in outcome["preview"]
    assert outcome["chars"] == len(outcome["preview"])
    assert outcome["artifact_id"] is None, "a small result does not spill"

    types = frame_types(frames)
    assert types.index("tool_call.started") < types.index("tool_call.args_delta")
    assert types.index("tool_call.completed") < types.index("run.finished")
    assert types.count("message.started") == 2, "one bubble per assistant turn"

    # §7's envelope contract, for every frame this run produced: a client that resumes
    # with ``Last-Event-ID`` must be able to trust ``id:`` == ``cursor`` and ``event:``
    # == ``type``, or a reconnect either skips a frame or folds two into one card.
    for frame in frames:
        if "event" not in frame:
            # The stream's opening ``retry: 3000`` line carries no event and no data;
            # §7 puts it first so a reconnecting client knows its backoff before the
            # first frame. Asserted where it is, rather than skipped silently here.
            assert frame.get("retry") == "3000", frame
            continue
        body = data_of(frame)
        assert body["type"] == frame["event"], frame
        assert str(body["cursor"]) == frame["id"], frame
        assert body["run_id"] == run_id and body["v"] == 1
        assert set(body) == {
            "v",
            "seq",
            "cursor",
            "ts",
            "thread_id",
            "run_id",
            "source_run_id",
            "type",
            "payload",
        }, sorted(body)
    cursors = [data_of(f)["cursor"] for f in frames if "event" in f]
    assert cursors == sorted(cursors) and len(set(cursors)) == len(cursors)

    assert (await wait_status(user, run_id, "completed"))["status"] == "completed"

    # The audit row agrees with the stream, because both come from one ToolOutcome.
    rows = await h.tool_rows(run_id)
    assert len(rows) == 1, rows
    row = rows[0]
    assert row.status == "completed"
    assert row.tool_name == "read_file"
    assert row.namespace == "builtin" and row.kind == "read"
    assert row.duration_ms is not None and row.duration_ms >= 0
    assert row.started_at and row.finished_at
    # T7.3 wired the gate: this call WAS checked, and the audit says so. The
    # shipped config answers `read_file` with the operator allow rule, so
    # permission_effect is 'allow' (not NULL — that now means "no engine
    # looked", e.g. the dispatcher unit harnesses) and rule_source points at
    # the line an operator would edit — derived from the same loader pass the
    # snapshot used, never hardcoded, so comment edits upstream shift the
    # assertion with the file instead of breaking on them.
    assert row.permission_effect == "allow"
    assert row.rule_source == _shipped_rule_label("read_file")
    # T7.4 wired the store into the gate, but nothing can mint a grant yet:
    # the only write path is T8.2 resolve endpoint (docs/plan.md §7).
    assert row.grant_scope is None

    # The durable history carries both halves of the exchange.
    page = await user.get(f"/threads/{thread_id}/messages")
    assert page.status_code == 200, page.text
    parts = [
        (part["type"], part["payload"])
        for message in page.json()["messages"]
        for part in message["parts"]
    ]
    kinds = [kind for kind, _ in parts]
    assert "tool_call" in kinds and "tool_result" in kinds, kinds
    call = next(payload for kind, payload in parts if kind == "tool_call")
    assert call["id"] == "call_0" and call["name"] == "read_file"
    assert call["arguments"] == '{"path": "notes/a.txt"}', "the model's own JSON text"
    result = next(payload for kind, payload in parts if kind == "tool_result")
    assert result["call_id"] == "call_0" and result["ok"] is True
    assert "hello from the workspace" in result["content"]


async def test_the_tool_result_goes_back_to_the_model_wrapped_as_data(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """§8.5's quarantine, end to end rather than at the builder.

    A live turn and a re-rendered history must produce the same bytes, and the way to
    know that after T6.8 is to look at what the second request actually carried.
    """
    h = await served(booted, user, provider)
    await h.run(
        call_turn("read_file", '{"path": "notes/a.txt"}'), ScriptedTurn.text("done")
    )
    client = provider.client
    assert len(client.requests) == 2, [r.summary() for r in client.requests]
    # Turn one had to be *told* the tool exists — the catalog projection T6.8 wired in.
    # The expected offer is derived from the booted snapshot, not from a list: which names
    # are on is the `enabled` bit in config, and the projection must mirror it exactly. The
    # one name pinned by hand is `todo_write` — the builtin with no handler in this build,
    # which must stay un-offered however the roster moves (offering it would promise the
    # model a call that cannot run; see EXPECTED_DISABLED in test_shipped_config.py).
    _app, runtime = booted
    catalog = runtime.store.current.tools.tools
    enabled = {n for n in BUILTIN_TOOL_NAMES if getattr(catalog, n).enabled}
    offered = {tool.name for tool in client.requests[0].tools}
    assert offered & set(BUILTIN_TOOL_NAMES) == enabled, (
        "the projection must match the snapshot's enabled bit, name for name"
    )
    assert "todo_write" not in offered, (
        "todo_write has no handler in this build, so it must not be offered"
    )
    second = client.requests[1]
    tool_messages = [m for m in second.messages if m.role == "tool"]
    assert len(tool_messages) == 1, second.messages
    content = tool_messages[0].content or ""
    assert content.startswith("<untrusted "), content[:80]
    assert 'source="read_file"' in content, content
    assert "hello from the workspace" in content
    assert content.rstrip().endswith("</untrusted>")


async def test_a_skill_is_loaded_then_followed(tmp_path: Path) -> None:
    """T9.3's acceptance, end to end: 先 load 再执行.

    Four turns: load a skill, read one of its companion files, do the task, answer. The
    case owns its config tree (copying the shipped one and adding a skill) because the
    assertions are about text this test wrote — not about prose an operator may reword in
    a commit that has nothing to do with skills.

    What has to be true, in order:
    * request 1 carries the *index* line and none of the procedure (ADR-008's cost claim);
    * request 2 hands back the body, **unwrapped** — §8.5's exemption, since these bytes
      are the operator's own reviewed instructions rather than observed data;
    * request 3 hands back a companion file, which is what makes the listing actionable,
      and does so with the skill's own directory as its only reach;
    * request 4 shows the workspace read still *is* quarantined — the exemption did not
      loosen the rule for everything else in the same conversation;
    * and no approval was raised for any of it (``read_only`` answers before the ask path),
      so three rows completed.
    """
    config = tmp_path / "config"
    shutil.copytree(REPO_ROOT / "config", config)
    skill = config / "skills" / "point-form"
    (skill / "references").mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: point-form\ndescription: answer in bullets\n"
        "when_to_use: when the user asks for bullets\nallowed_tools: [read_file]\n---\n\n"
        "STEP-ONE: read the file.\nSTEP-TWO: answer in bullets.\n",
        encoding="utf-8",
    )
    (skill / "references" / "style.md").write_text("BULLET-STYLE\n", encoding="utf-8")
    env = EnvSettings(
        repo_root=REPO_ROOT,
        data_dir=tmp_path / "data",
        config_dir=config,
        openai_api_key="test-key-not-a-secret",
        session_cookie_secure=False,
        config_allow_local=True,
        sandbox_mode="off",
    )
    provider = Scripts()
    app, runtime = await boot(env, provider)
    client = open_client(app)
    try:
        user = await sign_in(client, "ada@example.test")
        h = await served((app, runtime), user, provider)
        run_id, _thread, frames = await h.run(
            call_turn("skill_load", '{"slug": "point-form"}', call_id="c0"),
            call_turn(
                "skill_load",
                '{"slug": "point-form", "resource": "references/style.md"}',
                call_id="c1",
            ),
            call_turn("read_file", '{"path": "notes/a.txt"}', call_id="c2"),
            ScriptedTurn.text("done"),
        )
        requests = provider.client.requests
        assert len(requests) == 4, [r.summary() for r in requests]

        def tool_contents(request: Any) -> list[str]:
            return [m.content or "" for m in request.messages if m.role == "tool"]

        system = requests[0].messages[0].content or ""
        assert "- point-form: answer in bullets" in system, system[:400]
        assert "use when: when the user asks for bullets" in system
        assert "STEP-ONE" not in system  # the index is all the prompt carries
        assert any(t.name == "skill_load" for t in requests[0].tools)

        loaded = tool_contents(requests[1])
        assert len(loaded) == 1
        assert loaded[0].startswith("# skill: point-form")
        assert "STEP-ONE: read the file." in loaded[0]
        assert "<untrusted" not in loaded[0]
        assert "- references/style.md (" in loaded[0]  # the listing came along

        resource = tool_contents(requests[2])
        assert len(resource) == 2
        assert resource[1].startswith(
            "# skill resource: point-form/references/style.md"
        )
        assert "BULLET-STYLE" in resource[1]
        assert "<untrusted" not in resource[1]

        after_task = tool_contents(requests[3])
        assert len(after_task) == 3
        assert after_task[2].startswith("<untrusted ")
        assert 'source="read_file"' in after_task[2]

        rows = await h.tool_rows(run_id)
        assert [row.tool_name for row in rows] == [
            "skill_load",
            "skill_load",
            "read_file",
        ]
        assert all(row.status == "completed" for row in rows), [
            (row.tool_name, row.status) for row in rows
        ]
        # read_only ⇒ the engine answered, so nothing parked and no card was raised
        assert all(row.permission_effect == "allow" for row in rows[:2]), [
            (row.tool_name, row.permission_effect) for row in rows
        ]
        assert "interrupt.requested" not in frame_types(frames)
    finally:
        await close_live_streams()
        await runtime.assembler.settle()
        await runtime.events.close()
        await runtime.clients.aclose()
        await runtime.db.close()
        await client.aclose()


async def test_a_shipped_skill_completes_a_task_end_to_end(tmp_path: Path) -> None:
    """T9.5's acceptance row: 端到端用 skill 完成一次任务 — with a skill the repo SHIPS.

    The case above writes its own ``point-form`` skill so it can assert text it authored;
    this one loads from the shipped tree, the other half of "示例 skills … 文档步骤可复现":
    an example that no test ever loads is a sample, not a feature. But NOTHING here names
    a shipped example by hand: the slug, body bytes, declared version and companion list
    are read back off the assembled snapshot, so rewording or adding examples breaks this
    test only when the rewrite violates a contract (one index line per skill, body
    returned unwrapped, the companion listing matches the directory) — never when prose
    moves. The pick is the first skill whose declared tools are all read-only, so the
    task completes under ``sandbox_mode: off`` with no approval: the examples stay
    demonstrable on the shipped posture, whichever of them is load-bearing.

    What has to be true, in order:
    * request 1 carries the index line for EVERY shipped skill and none of their bodies
      (ADR-008's cost claim, measured against the real bytes);
    * loading the chosen skill returns its committed body unwrapped (§8.5's exemption)
      with a companion listing that agrees with the directory — the other half of the
      listing contract;
    * following the procedure works, and what it reads stays quarantined data;
    * nothing parked: all three calls are ``read_only``, so no card was raised.
    """
    config = tmp_path / "config"
    shutil.copytree(REPO_ROOT / "config", config)
    env = EnvSettings(
        repo_root=REPO_ROOT,
        data_dir=tmp_path / "data",
        config_dir=config,
        openai_api_key="test-key-not-a-secret",
        session_cookie_secure=False,
        config_allow_local=True,
        sandbox_mode="off",
    )
    provider = Scripts()
    app, runtime = await boot(env, provider)
    client = open_client(app)
    try:
        user = await sign_in(client, "cartographer@example.test")
        h = await served((app, runtime), user, provider)
        # The pick is derived, not named: the first skill whose declared tools are all
        # read-only, so the whole arc completes on the host with no approval and no
        # container — whichever example the tree happens to ship.
        snap = runtime.store.current
        read_only = {spec.name for spec in BUILTIN_TOOL_SPECS if spec.read_only}
        picks = [
            (slug, snap.skills.get(slug))
            for slug in snap.skills.slugs
            if set(snap.skills.get(slug).doc.frontmatter.allowed_tools or ())
            <= read_only
        ]
        assert picks, "no shipped skill demonstrates an all-read-only procedure"
        slug, entry = picks[0]

        run_id, _thread, frames = await h.run(
            call_turn("skill_load", f'{{"slug": "{slug}"}}', call_id="c0"),
            call_turn("list_dir", '{"path": "."}', call_id="c1"),
            call_turn("read_file", '{"path": "notes/a.txt"}', call_id="c2"),
            ScriptedTurn.text("导览：notes/ 一个目录，一个文本文件。"),
        )
        requests = provider.client.requests
        assert len(requests) == 4, [r.summary() for r in requests]

        def tool_contents(request: Any) -> list[str]:
            return [m.content or "" for m in request.messages if m.role == "tool"]

        system = requests[0].messages[0].content or ""
        for listed in snap.skills.slugs:
            assert f"- {listed}: " in system, listed
        # …and none of the bodies: one index line each is the whole claim. Compared on the
        # real bytes rather than quoted phrases, so an example's prose may move freely —
        # only a body leaking into every prompt fails here.
        for listed in snap.skills.slugs:
            assert snap.skills.get(listed).doc.body not in system, listed
        assert any(t.name == "skill_load" for t in requests[0].tools)

        loaded = tool_contents(requests[1])
        assert len(loaded) == 1
        assert loaded[0].startswith(f"# skill: {slug} (")
        assert f"declared version {entry.doc.frontmatter.version}" in loaded[0]
        assert entry.doc.body in loaded[0], "the body comes back whole and unwrapped"
        assert "<untrusted" not in loaded[0]
        # The companion half of the listing contract, checked against the directory the
        # snapshot was assembled from: what the tool says and what the files are agree.
        skill_dir = config / "skills" / slug
        companions = sorted(
            p.relative_to(skill_dir).as_posix()
            for p in skill_dir.rglob("*")
            if p.is_file() and p.relative_to(skill_dir).as_posix() != SKILL_FILENAME
        )
        if companions:
            for rel in companions:
                assert rel in loaded[0], rel
        else:
            assert "Companion files: none." in loaded[0]

        listed = tool_contents(requests[2])
        assert len(listed) == 2
        assert "notes" in listed[1]
        assert listed[1].startswith("<untrusted ")  # a workspace read is still data

        read = tool_contents(requests[3])
        assert len(read) == 3
        assert "hello from the workspace" in read[2]
        assert read[2].startswith("<untrusted ") and 'source="read_file"' in read[2]

        rows = await h.tool_rows(run_id)
        assert [row.tool_name for row in rows] == [
            "skill_load",
            "list_dir",
            "read_file",
        ]
        assert all(row.status == "completed" for row in rows), [
            (row.tool_name, row.status) for row in rows
        ]
        assert all(row.permission_effect == "allow" for row in rows), [
            (row.tool_name, row.permission_effect) for row in rows
        ]
        assert "interrupt.requested" not in frame_types(frames)
    finally:
        await close_live_streams()
        await runtime.assembler.settle()
        await runtime.events.close()
        await runtime.clients.aclose()
        await runtime.db.close()
        await client.aclose()


# ---------------------------------------------------------------------------
# Failure classification: a code, not just a sentence
# ---------------------------------------------------------------------------


async def test_a_disabled_tool_is_classified_not_merely_failed(
    tmp_path: Path,
) -> None:
    """A tool the *deployment* declined says so differently from one that broke.

    The card must not render this as a failure of the tool: nothing went wrong, the operator
    switched it off. That distinction is why the frame carries ``status``/``code`` rather than
    one ``failed``.

    It needs its own config tree now, and the reason is worth stating: the shipped
    ``config/tools.yaml`` no longer disables any tool that has a handler (the four write-class
    tools were enabled by 947defd, and the only names still off — ``task``/``todo_write``
    (``skill_load`` joined the live set in T9.3) — are off because no build implements
    them, which the registry answers as
    ``unimplemented_tool``/``unknown_tool``, a different code for a different fact). So this
    test copies the shipped tree and switches one implemented tool off. Asserting it against
    the reviewed config would have made a passing test depend on an operator's mood, and a
    future enable/disable commit would "break" the classification rather than the config.
    """
    config = tmp_path / "config"
    shutil.copytree(REPO_ROOT / "config", config)
    document = yaml.safe_load((config / "tools.yaml").read_text(encoding="utf-8"))
    document["tools"]["write_file"]["enabled"] = False
    (config / "tools.yaml").write_text(
        yaml.safe_dump(document, sort_keys=False), encoding="utf-8"
    )
    env = EnvSettings(
        repo_root=REPO_ROOT,
        data_dir=tmp_path / "data",
        config_dir=config,
        openai_api_key="test-key-not-a-secret",
        session_cookie_secure=False,
        config_allow_local=True,
        sandbox_mode="off",
    )
    provider = Scripts()
    app, runtime = await boot(env, provider)
    client = open_client(app)
    try:
        user = await sign_in(client, "ada@example.test")
        h = await served((app, runtime), user, provider)
        outcome, _frames = await one_call(
            h, "write_file", '{"path": "notes/b.txt", "content": "x"}'
        )
        assert outcome["status"] == "failed"
        assert outcome["code"] == "disabled_tool", outcome
        assert "write_file" in outcome["preview"]
    finally:
        # The stack this test owns rather than borrowed, so it closes what it opened — the
        # same order the lifespan teardown uses (see http_app's restart-suite sibling).
        await close_live_streams()
        await runtime.assembler.settle()
        await runtime.events.close()
        await runtime.clients.aclose()
        await runtime.db.close()
        await client.aclose()


async def test_the_gate_answers_before_the_sandbox_ever_sees_bash(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """Since T7.3 the bash answer in this deployment is a PERMISSION one, not a substrate
    one — and the ORDER is the point: the gate runs after arguments validate and before
    the handler, so ``SANDBOX_MODE=off`` does not decide what an unapproved bash caller
    reads. Since T8.2 the same order is what makes the wait meaningful: default mode + no
    bash-allow rule ⇒ ``ask`` ⇒ the call parks, the handler is never reached, and the
    substrate's words appear only after a human said yes.

    That is the stronger version of the old assertion. While parked there is no
    ``tool_call.*`` outcome frame at all (so nothing the handler could have said is on the
    stream) and no ``started_at`` in the row; after the approval the handler does run, and
    in this deployment its answer is the missing container — which is exactly the ordering
    being pinned. The ``sandbox_unavailable`` handler path itself stays covered where it
    lives (``tests/unit/test_tools_exec.py``, and the docker suite); what THIS file proves
    is that production cannot reach it without passing the gate.
    """
    _app, runtime = booted
    h = await served(booted, user, provider)
    thread_id = await new_thread(user)
    provider.queue(
        call_turn("bash", '{"command": "echo hi"}', call_id="c0"),
        ScriptedTurn.text("moved on"),
    )
    posted = await user.post(f"/threads/{thread_id}/messages", json={"content": "go"})
    assert posted.status_code == 202, posted.text
    run_id = posted.json()["run_id"]

    parked = await _wait_for_pending(user)
    assert parked["run_id"] == run_id, parked
    (row,) = await h.tool_rows(run_id)
    assert row.status == "pending" and row.started_at is None, (
        "an asked call never ran — the row may not claim a start"
    )
    # Nothing was announced about the call's outcome, because nothing decided it: the
    # frames so far are the streaming turn plus interrupt.raised.
    events = await user.get(f"/runs/{run_id}/events", limit=200)
    types = [e["type"] for e in events.json()["events"]]
    assert "interrupt.raised" in types and "tool_call.failed" not in types, types

    answered = await user.post(
        f"/interrupts/{parked['id']}/resolve",
        json={"response": {"decision": "allow"}, "scope": "once"},
    )
    assert answered.status_code == 200, answered.text
    await wait_status(user, run_id, "completed")
    (row,) = await h.tool_rows(run_id)
    assert row.started_at is not None and row.permission_effect == "ask"
    assert row.grant_scope == "once"
    # The handler ran only now, and its own words are the answer.
    events = await user.get(f"/runs/{run_id}/events", limit=200)
    previews = [
        e["payload"].get("preview") or ""
        for e in events.json()["events"]
        if e["type"] == "tool_call.failed"
    ]
    assert any("sandbox" in p.lower() for p in previews), previews
    assert runtime.grants.observed_threads() == 0


async def _wait_for_pending(user: Session) -> dict[str, Any]:
    """The first pending interrupt, once the run has parked (poll, never sleep)."""
    deadline = asyncio.get_running_loop().time() + 5.0
    while True:
        page = await user.get("/interrupts", status="pending")
        assert page.status_code == 200, page.text
        rows = page.json()["interrupts"]
        if rows:
            return dict(rows[0])
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("the ask never parked")
        await asyncio.sleep(0.01)


async def test_malformed_arguments_are_the_registrys_answer(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """ "That is not JSON" and "that is not the shape this tool wants" are two answers,
    and the model recovers differently from each."""
    h = await served(booted, user, provider)
    not_json, _ = await one_call(h, "read_file", "not json at all")
    assert not_json["code"] == "args_not_json", not_json

    wrong_type, _ = await one_call(h, "read_file", '{"path": 7}')
    assert wrong_type["code"] == "args_invalid", wrong_type
    assert wrong_type["status"] == "failed"


async def test_an_invented_tool_name_is_a_third_kind_of_no(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """A hallucinated name is neither a denial nor a failure.

    And no ``tool_call`` row exists to say so — the audit key needs a namespace it does
    not have — which is precisely why the *event* has to carry the code: without it, the
    trace shows a call that was never made and nothing explains it.
    """
    h = await served(booted, user, provider)
    run_id, _thread, frames = await h.run(
        call_turn("list_all_secrets", "{}"), ScriptedTurn.text("no such tool")
    )
    outcome = payloads(frames, "tool_call.failed")[0]
    assert outcome["code"] == "unknown_tool", outcome
    assert outcome["status"] == "failed"
    assert await h.tool_rows(run_id) == []


async def test_a_tool_that_answered_badly_is_the_tools_own_failure(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """``read_file`` on a missing path ran and said no: ``handler_error``.

    The line between "we did not try" and "we tried" is the one this taxonomy exists to
    draw, and it is the difference between an operator investigating the deployment and
    one investigating the model.
    """
    h = await served(booted, user, provider)
    outcome, _ = await one_call(h, "read_file", '{"path": "notes/missing.txt"}')
    assert outcome["status"] == "failed"
    assert outcome["code"] == "handler_error", outcome
    assert "missing.txt" in outcome["preview"]


async def test_a_refused_call_is_recorded_as_denied_with_its_rule_line(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """A refused call is recorded through the FULL stack with the evidence the §6 row
    promises, and the third path (allow) is already the ``read_file`` card above.

    * ``rm -rf`` hits the shipped DENY rule: row ``denied``/``permission_effect
      = 'deny'`` and ``rule_source`` naming the rule's LINE — the line lives in the
      column, which no endpoint serves, and never in the model-readable result text
      (§13-D6, T7.6).

    A DENY is still terminal here because a deny is not a question: T8.2 parked the
    ``ask`` path onto an interrupt and left this one alone, which is the assertion worth
    reading — the upgrade had to reach no row, no code and no column that a deny uses.
    """
    h = await served(booted, user, provider)
    run_id, _thread, frames = await h.run(
        call_turn("bash", '{"command": "rm -rf /tmp/x"}', call_id="c0"),
        ScriptedTurn.text("understood"),
    )
    (denied,) = await h.tool_rows(run_id)
    assert (denied.status, denied.permission_effect) == ("denied", "deny")
    assert denied.rule_source == _shipped_rule_label("bash(rm -rf *)")
    assert denied.started_at is None
    assert "rm -rf" in (denied.error_message or "")

    # T7.6's boundary, seen through the shipped config rather than a hand-built
    # snapshot: the refusal text the model reads (and therefore the user's chat
    # window) explains the rule — pattern and note — and says nothing about
    # where the rule lives, while the column beside it still does.
    (denied_text,) = [o["preview"] for o in payloads(frames, "tool_call.failed")]
    assert "bash(rm -rf *)" in denied_text and "递归删除永不执行" in denied_text
    for identity in ("config/", "permissions.yaml"):
        assert identity not in denied_text, denied_text

    # The ASK half of this assertion changed shape in T8.2: a call that needs approval no
    # longer ends ``denied``, it sits ``pending`` with an interrupt row beside it, and the
    # flow that answers it is asserted end to end in ``test_api_hitl_e2e.py`` (including
    # that ``permission_effect='ask'`` and ``rule_source`` still name the asking rule
    # there). What this file keeps is the half that never needed M8: a DENY is terminal,
    # and deny-vs-ask stay two answerable questions in columns, not in prose.


# ---------------------------------------------------------------------------
# Budgets: the third copy stays small
# ---------------------------------------------------------------------------


async def test_the_stream_preview_is_bounded_and_history_keeps_the_whole_result(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """The event carries a head of the result; the durable row carries all of it.

    This is the cost side of deciding to put ``preview`` on the wire at all: unbounded,
    one long read would be stored in full twice per run and replayed to every
    subscriber.
    """
    from app.agent.events import TOOL_RESULT_PREVIEW_CHARS

    h = await served(booted, user, provider)
    body = "\n".join(f"line {n} of a deliberately long file" for n in range(4000))
    (h.root / "big.txt").write_text(body, encoding="utf-8")
    _run_id, thread_id, frames = await h.run(
        call_turn("read_file", '{"path": "big.txt"}'), ScriptedTurn.text("read it")
    )
    done = payloads(frames, "tool_call.completed")
    assert len(done) == 1, done
    outcome = done[0]
    assert len(outcome["preview"]) <= TOOL_RESULT_PREVIEW_CHARS
    assert outcome["chars"] >= len(outcome["preview"]), (
        "chars is the full length; a preview shorter than it must say so"
    )

    page = await user.get(f"/threads/{thread_id}/messages")
    results = [
        part["payload"]
        for message in page.json()["messages"]
        for part in message["parts"]
        if part["type"] == "tool_result"
    ]
    assert len(results) == 1
    assert len(results[0]["content"]) >= len(outcome["preview"])
