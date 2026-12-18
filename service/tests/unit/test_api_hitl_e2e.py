"""Permission HITL through the real stack (docs/plan.md T8.2's acceptance column).

The plan's row asks for two things — *"e2e"* and *"重启测试：进程重启后同一 interrupt 可
resolve，run 继续"* — and this file is both. Everything is production: the shipped
``config/permissions.yaml`` (so the ``ask`` rule under test is the one a deployment
serves), the session and CSRF gates, :class:`app.agent.runner.RunManager`,
:class:`app.agent.sse.EventHub`, :class:`app.hitl.permission.PermissionApprovals` as the
boot wires it, and the real SQLite writer. Only the provider is scripted, because paying
a model to learn it may call ``bash`` is not what this milestone changed.

What each case proves, in order:

* the whole live loop — park, announce, answer, continue:
  :func:`test_an_ask_parks_the_run_and_an_approval_resumes_it`;
* that ``session`` means *remembered*, with the pattern the engine named:
  :func:`test_a_session_approval_silences_the_next_call_and_remembers_that_pattern`;
* that a refusal is an answer the model can act on, and that it widens nothing:
  :func:`test_a_denied_approval_refuses_the_call_in_words_the_model_can_read` and
  :func:`test_session_scope_the_engine_could_not_express_is_refused`;
* the audience boundary (§13-D6), asserted on bytes rather than on trust:
  :func:`test_the_prompt_names_the_rule_and_never_the_configuration`;
* idempotency, ownership, and the other interrupt kinds:
  :func:`test_a_replayed_resolve_is_the_same_answer`,
  :func:`test_a_foreign_interrupt_reads_as_absent`,
  :func:`test_a_question_interrupt_is_not_resolvable_here_yet`;
* the queue a badge counts: :func:`test_the_pending_page_is_the_badge`;
* cancel while parked: :func:`test_cancelling_a_parked_run_settles_both_rows`;
* and the restart, twice over — the answer lands against a dead waiter and the run
  rebuilds and **executes the approved call**:
  :func:`test_a_parked_run_survives_a_restart_and_still_continues`.
"""

from __future__ import annotations

import asyncio
import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from http_app import (
    API,
    DEFAULT_MODEL,
    REPO_ROOT,
    Session,
    boot,
    close_live_streams,
    data_of,
    open_client,
    open_stream,
    parse_frames,
    sign_in,
    wait_status,
)
from test_api_tools_e2e import Scripts, call_turn, payloads

from app.agent.model import ScriptedTurn
from app.core.env import EnvSettings
from app.core.principal import Principal
from app.db.tool_calls import ToolCallRepo
from app.hitl.prompts import PermissionPrompt, PlanPrompt, QuestionPrompt

pytestmark = pytest.mark.anyio

#: The shipped ask rule's own note (``config/permissions.yaml``). Quoted here because the
#: assertions below are about *this* rule reaching *this* card — if the note moves, the
#: test should notice, not silently compare against a string of its own invention.
GIT_NOTE = "git 会改动仓库状态"


@dataclass(frozen=True)
class Parked:
    """One run parked on one approval, plus the question it is parked on."""

    thread_id: str
    run_id: str
    interrupt_id: str
    tool_call_id: int | None
    prompt: PermissionPrompt


@pytest.fixture
def provider() -> Scripts:
    """Overrides ``conftest.provider``: these runs are tool calls, not prose."""
    return Scripts()


#: What the model says once the approval is dealt with. Default rather than required
#: because a parked run needs a second turn after the tool answers, and forgetting one
#: surfaces as ``ScriptExhaustedError`` — a failure that says nothing about M8.
_FOLLOW_UP = ScriptedTurn.text("done")


async def park(
    app: FastAPI,
    user: Session,
    provider: Scripts,
    *,
    command: str = "git status",
    follow_up: Any = _FOLLOW_UP,
) -> Parked:
    """Send one bash call and wait until it is parked on an approval.

    Polls ``GET /interrupts?status=pending`` rather than sleeping: the park happens on
    the run's task, so a test that read the queue too early would see an empty page for a
    reason that has nothing to do with M8. The frame list is read afterwards from the run
    bound to the thread — an awaiting run's stream is still open, which is exactly why
    ``Harness.run`` in the tools e2e file cannot be reused here.
    """
    thread_id = await _new_thread(user)
    turns: list[Any] = [
        call_turn("bash", json.dumps({"command": command}), call_id="c0")
    ]
    if follow_up is not None:
        turns.append(follow_up)
    provider.queue(*turns)
    posted = await user.post(f"/threads/{thread_id}/messages", json={"content": "go"})
    assert posted.status_code == 202, posted.text
    run_id = posted.json()["run_id"]

    interrupts = await _pending(user)
    deadline = 200
    while not interrupts and deadline:
        await _yield()
        interrupts = await _pending(user)
        deadline -= 1
    assert interrupts, f"nothing was asked for run {run_id}"
    row = next(i for i in interrupts if i["run_id"] == run_id)
    return Parked(
        thread_id=thread_id,
        run_id=run_id,
        interrupt_id=row["id"],
        tool_call_id=row["tool_call_id"],
        prompt=PermissionPrompt.model_validate(row["prompt"]),
    )


async def _new_thread(user: Session) -> str:
    response = await user.post("/threads", json={})
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


async def _pending(user: Session) -> list[dict[str, Any]]:
    response = await user.get("/interrupts", status="pending")
    assert response.status_code == 200, response.text
    return list(response.json()["interrupts"])


async def _yield() -> None:
    await asyncio.sleep(0.01)


async def resolve(
    user: Session,
    interrupt_id: str,
    *,
    decision: str = "allow",
    scope: str | None = None,
) -> dict[str, Any]:
    """``POST /interrupts/{iid}/resolve`` with §7's ``{response, scope?}`` body."""
    body: dict[str, Any] = {"response": {"decision": decision}}
    if scope is not None:
        body["scope"] = scope
    response = await user.post(f"/interrupts/{interrupt_id}/resolve", json=body)
    assert response.status_code == 200, response.text
    return dict(response.json())


async def principal_of(runtime: Any, user: Session) -> Principal:
    """The session's principal, read from the row (no ``GET /auth/me``: that route mints a
    fresh CSRF cookie and would invalidate the token every later POST uses)."""
    row = await runtime.db.read(
        lambda conn: conn.execute(
            "SELECT id FROM users WHERE email = ?", (user.email,)
        ).fetchone()
    )
    assert row is not None
    return Principal(str(row["id"]))


async def rows_of(runtime: Any, user: Session, run_id: str) -> list[Any]:
    return await ToolCallRepo(runtime.db).list_by_run(
        await principal_of(runtime, user), run_id
    )


# ---------------------------------------------------------------------------
# the live loop
# ---------------------------------------------------------------------------


async def test_an_ask_parks_the_run_and_an_approval_resumes_it(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """T8.2's headline path, end to end: the call stops in ``pending``, the question is
    announced, the answer wakes the waiter **in this process**, and the handler runs after.

    The three assertions that make this more than a happy-path smoke:

    * ``delivered == "waiter"`` — the resume path was not taken, so the run continued
      because a future woke, not because a task was rebuilt;
    * ``grant_scope == 'once'`` beside ``permission_effect == 'ask'`` — two columns, two
      facts (§9's rule that the upgrade changes no column semantics);
    * ``started_at`` was NULL while parked and is set after — ``pending`` and ``running``
      really are the two states T6.2 created them to be.
    """
    app, runtime = booted
    parked = await park(app, user, provider, follow_up=ScriptedTurn.text("done"))
    assert parked.prompt.tool == "bash"
    assert parked.prompt.kind == "exec"
    assert parked.prompt.grant_pattern == "bash(git *)"
    assert "git" in (parked.prompt.target or "")

    (row,) = await rows_of(runtime, user, parked.run_id)
    assert (row.status, row.permission_effect) == ("pending", None), (
        "a parked call has not been answered yet, so it may not claim an effect"
    )
    assert row.started_at is None, "the handler has not run"
    run = await user.get(f"/runs/{parked.run_id}")
    assert run.json()["status"] == "awaiting_input", run.json()

    answer = await resolve(user, parked.interrupt_id, scope="once")
    assert answer["delivered"] == "waiter", answer
    await wait_status(user, parked.run_id, "completed")

    (row,) = await rows_of(runtime, user, parked.run_id)
    assert row.status in {"completed", "failed"} and row.started_at is not None
    assert row.permission_effect == "ask" and row.grant_scope == "once"
    # The grant store stayed empty: "once" answers this call and nothing else (§8.9).
    assert runtime.grants.observed_threads() == 0


async def test_a_session_approval_silences_the_next_call_and_remembers_that_pattern(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """``session`` is the only effect this endpoint may produce, and it is worth exactly
    one pattern: the next call of the same thread must not ask again, and the row it
    produces says ``grant_scope='session'`` while ``rule_source`` still names the rule
    that asked (who asked / who let it through — §6's two columns)."""
    app, runtime = booted
    uid = await principal_of(runtime, user)
    parked = await park(app, user, provider)
    answer = await resolve(user, parked.interrupt_id, scope="session")
    assert answer["delivered"] == "waiter"
    assert answer["interrupt"]["response"] == {"decision": "allow", "scope": "session"}
    # The first run reaches its own end first: §7's per-thread rule (one conversation at a
    # time) is not something an approval wait suspends, and a test that posted over it
    # would be testing a 409.
    await wait_status(user, parked.run_id, "completed")
    assert runtime.grants.observed_threads() == 1

    # Second run, same thread: the grant answers the ask, so nothing is parked.
    thread = parked.thread_id
    provider.queue(
        call_turn("bash", '{"command": "git log"}', call_id="c1"),
        ScriptedTurn.text("both ran"),
    )
    posted = await user.post(
        f"/threads/{thread}/messages", json={"content": "again", "client_msg_id": "x2"}
    )
    assert posted.status_code == 202, posted.text
    run_id = posted.json()["run_id"]
    await wait_status(user, run_id, "completed")
    rows = await ToolCallRepo(runtime.db).list_by_run(uid, run_id)
    # The grant downgrades ask -> allow (that is T7.4's rule), while grant_scope
    # records that a remembered approval is why — two columns, two facts, and no
    # column that says "the rule did not ask".
    assert [(r.status, r.permission_effect, r.grant_scope) for r in rows] == [
        ("failed", "allow", "session")
    ], rows[0].error_message
    assert not await _pending(user)


async def test_a_denied_approval_refuses_the_call_in_words_the_model_can_read(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """A refusal is an outcome, not a crash: the row ends ``denied`` with
    ``permission_effect='ask'``, the model reads who said no and the rule's own note, and
    no grant is remembered (§8's self-approval row, read from the other side)."""
    app, runtime = booted
    parked = await park(app, user, provider, follow_up=ScriptedTurn.text("ok then"))
    answer = await resolve(user, parked.interrupt_id, decision="deny")
    assert answer["interrupt"]["response"] == {"decision": "deny"}
    await wait_status(user, parked.run_id, "completed")

    (row,) = await rows_of(runtime, user, parked.run_id)
    assert row.status == "denied" and row.permission_effect == "ask"
    assert row.grant_scope is None and row.started_at is None
    assert "declined" in (row.error_message or "")
    assert GIT_NOTE in (row.error_message or ""), (
        "the rule's explanation reaches the model"
    )
    assert runtime.grants.observed_threads() == 0


async def test_session_scope_the_engine_could_not_express_is_refused(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """The widening attempt, answered by construction rather than by policy prose.

    A chained command has two permission candidates, so no single pattern covers the call
    (:func:`app.permissions.grants.grantable_pattern` returns ``None``) and the engine
    offers ``once`` only. A client that asks for ``session`` anyway is refused — the
    alternative is minting a pattern nobody showed the user, which is §8's self-approval
    hole wearing a scope field.
    """
    app, runtime = booted
    parked = await park(app, user, provider, command="git status; echo hi")
    assert "session" not in parked.prompt.scopes, parked.prompt.scopes
    body: dict[str, Any] = {"response": {"decision": "allow"}, "scope": "session"}
    response = await user.post(f"/interrupts/{parked.interrupt_id}/resolve", json=body)
    assert response.status_code == 400, response.text
    assert envelope_code(response) == "invalid_request"
    assert runtime.grants.observed_threads() == 0
    # Still parked: a refused request changed nothing, which is the point of validating
    # before the CAS rather than after it.
    assert [i["id"] for i in await _pending(user)] == [parked.interrupt_id]
    await resolve(user, parked.interrupt_id, scope="once")
    await wait_status(user, parked.run_id, "completed")


async def test_the_prompt_names_the_rule_and_never_the_configuration(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """§13-D6, on the bytes a user's browser will hold and ``event_log`` will keep
    forever: pattern and note yes, file name / line / YAML no."""
    app, _runtime = booted
    parked = await park(app, user, provider)
    blob = json.dumps(parked.prompt.model_dump(), ensure_ascii=False)
    for identity in ("config/", "permissions.yaml", ".yaml", "rule_source", ":1"):
        assert identity not in blob, blob
    assert "bash(git *)" in blob and GIT_NOTE in blob

    # The same fact on the stream: the interrupt.raised frame carries the prompt, so the
    # dialog needs no follow-up read — and it inherits the same boundary.
    frames = await _frames(user, parked.thread_id, parked.run_id)
    raised = payloads(frames, "interrupt.raised")
    assert raised and raised[0]["type"] == "permission"
    assert "permissions.yaml" not in json.dumps(raised[0]["prompt"], ensure_ascii=False)


async def _frames(user: Session, thread_id: str, run_id: str) -> list[dict[str, str]]:
    """The run's own event page, read over HTTP (no stream to hang a parked run on)."""
    response = await user.get(f"/runs/{run_id}/events", limit=200)
    assert response.status_code == 200, response.text
    # ``payloads``/``data_of`` read ``data`` as the SSE wire does: a JSON document, not a
    # dict. Re-encoding is what keeps this list a stand-in for frames a client parsed.
    return [
        {"event": event["type"], "data": json.dumps(event, ensure_ascii=False)}
        for event in response.json()["events"]
    ]


def envelope_code(response: Any) -> str:
    body = response.json()
    assert set(body) == {"error"}, body
    return str(body["error"]["code"])


# ---------------------------------------------------------------------------
# idempotency, ownership, other kinds
# ---------------------------------------------------------------------------


async def test_a_replayed_resolve_is_the_same_answer(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """A double-click is not a second approval: the row's first answer is what both
    requests report, and the replay wakes or resumes nothing (T8.1's row-level 幂等, now
    behind an endpoint that could have quietly re-run the call)."""
    app, _runtime = booted
    parked = await park(app, user, provider, follow_up=ScriptedTurn.text("fine"))
    first = await resolve(user, parked.interrupt_id, scope="once")
    await wait_status(user, parked.run_id, "completed")
    second = await resolve(user, parked.interrupt_id, scope="session")
    assert second["interrupt"]["response"] == first["interrupt"]["response"], (
        "a replay cannot change what was answered"
    )
    assert second["delivered"] == "recorded", second
    assert second["interrupt"]["status"] == "resolved"


async def test_a_foreign_interrupt_reads_as_absent(
    booted: tuple[FastAPI, Any], user: Session, other_user: Session, provider: Scripts
) -> None:
    """§8.2 on the approval path: another account cannot answer — or learn the existence
    of — someone's pending permission. Ownership is the run JOIN, so this is a 404."""
    app, _runtime = booted
    parked = await park(app, user, provider)
    response = await other_user.post(
        f"/interrupts/{parked.interrupt_id}/resolve",
        json={"response": {"decision": "allow"}},
    )
    assert response.status_code == 404, response.text
    assert envelope_code(response) == "not_found"
    # And the queue stays private to its owner.
    assert not await _pending(other_user)
    assert [i["id"] for i in await _pending(user)] == [parked.interrupt_id]
    await resolve(user, parked.interrupt_id)
    await wait_status(user, parked.run_id, "completed")


async def test_anonymous_resolve_is_refused_by_the_gate(
    booted: tuple[FastAPI, Any], anonymous: Any, user: Session, provider: Scripts
) -> None:
    """No route here is on §7's exemption list, so an approval without a session is a 401
    before it is anything else — §8.9's "审批必须带身份" enforced by the stack."""
    app, _runtime = booted
    parked = await park(app, user, provider)
    response = await anonymous.post(
        f"{API}/interrupts/{parked.interrupt_id}/resolve",
        json={"response": {"decision": "allow"}},
    )
    assert response.status_code == 401, response.text


async def test_elicitation_is_now_routed_and_validated_by_its_prompt(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """``elicitation`` left the "unrouted kind" list in T11.4: the booted app wires
    :class:`app.mcp.elicitation.Elicitations`, so a row of this kind is *answered* — the
    400 that used to name a milestone is gone. What remains true is the discipline the old
    test really guarded: the row's kind and stored prompt decide, never the request's
    self-description. A malformed answer for a well-formed prompt, and a well-formed answer
    for an unreadable prompt, are both refused; a valid answer lands (200, recorded — no
    waiter is parked here because no live MCP call owns the row).
    """
    app, runtime = booted
    parked = await park(app, user, provider)
    principal = await principal_of(runtime, user)
    good = await runtime.interrupts.create(
        principal,
        parked.run_id,
        type="elicitation",
        prompt={
            "server": "demo",
            "mode": "form",
            "message": "choose",
            "fields": [
                {
                    "name": "color",
                    "label": "Color",
                    "type": "string",
                    "required": True,
                    "options": [],
                    "minimum": None,
                    "maximum": None,
                }
            ],
            "url": None,
            "elicitation_id": None,
        },
        timeout_s=60.0,
    )
    # a body that is not an elicitation answer at all: refused, not ignored
    bad = await user.post(
        f"/interrupts/{good.id}/resolve", json={"response": {"approved": True}}
    )
    assert bad.status_code == 400, bad.text
    # accept with no required value: refused by the STORED prompt
    incomplete = await user.post(
        f"/interrupts/{good.id}/resolve",
        json={"response": {"action": "accept", "content": {}}},
    )
    assert incomplete.status_code == 400, incomplete.text
    # a valid accept: lands (200). Nothing was parked on this hand-made row, so the
    # run is untouched — the milestone/permission wait is resolved separately below.
    ok = await user.post(
        f"/interrupts/{good.id}/resolve",
        json={"response": {"action": "accept", "content": {"color": "green"}}},
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["delivered"] in {"waiter", "recorded"}, ok.json()

    # an unreadable prompt row is refused rather than guessed at
    broken = await runtime.interrupts.create(
        principal,
        parked.run_id,
        type="elicitation",
        prompt={"schema": {}},
        timeout_s=60.0,
    )
    refused = await user.post(
        f"/interrupts/{broken.id}/resolve", json={"response": {"action": "decline"}}
    )
    assert refused.status_code in (400, 422), refused.text

    await resolve(user, parked.interrupt_id)
    await wait_status(user, parked.run_id, "completed")


# ---------------------------------------------------------------------------
# the queue, and cancel
# ---------------------------------------------------------------------------


async def test_the_pending_page_is_the_badge(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """``GET /interrupts`` answers the two questions a badge has: how many are open, and
    what each one is. Statuses are the repo's filter, not a client-side one, and the
    answer's full fact set (``resolver_user_id``, ``tool_call_id``) is on the row so a
    dialog can attribute an answer instead of only rendering a question."""
    app, _runtime = booted
    parked = await park(app, user, provider)
    page = await user.get("/interrupts")
    assert page.status_code == 200, page.text
    body = page.json()
    assert body["truncated"] is False
    (row,) = body["interrupts"]
    assert row["id"] == parked.interrupt_id and row["type"] == "permission"
    assert row["status"] == "pending" and row["response"] is None
    assert row["tool_call_id"] is not None
    assert row["timeout_at"] > row["created_at"]
    assert await _pending(user) == [row]
    await resolve(user, parked.interrupt_id)
    await wait_status(user, parked.run_id, "completed")
    assert not await _pending(user)
    resolved = await user.get("/interrupts", status="resolved")
    assert [i["id"] for i in resolved.json()["interrupts"]] == [parked.interrupt_id]


async def test_cancelling_a_parked_run_settles_both_rows(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """A cancel during the wait is an intent, never a result (invariant #3): the
    interrupt goes ``cancelled`` with no answer and no resolver, the call's row goes
    ``cancelled`` rather than sitting ``pending`` for a question that stopped existing,
    and the run ends ``cancelled`` — not ``failed``, and not completed."""
    app, runtime = booted
    parked = await park(app, user, provider)
    cancelled = await user.post(f"/runs/{parked.run_id}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    body = await user.get(f"/runs/{parked.run_id}")
    assert body.json()["status"] == "cancelled", body.json()

    (row,) = await rows_of(runtime, user, parked.run_id)
    assert row.status == "cancelled"
    stored = await runtime.interrupts.get(
        await principal_of(runtime, user), parked.interrupt_id
    )
    assert stored is not None and stored.status == "cancelled"
    assert stored.response is None and stored.resolver_user_id is None
    # A cancelled wait is not an answer: resolving it now is a conflict, not a revive.
    response = await user.post(
        f"/interrupts/{parked.interrupt_id}/resolve",
        json={"response": {"decision": "allow"}},
    )
    assert response.status_code == 409, response.text


# ---------------------------------------------------------------------------
# the restart (T8.2's acceptance half)
# ---------------------------------------------------------------------------


async def test_a_parked_run_survives_a_restart_and_still_continues(
    env: Any, provider: Scripts
) -> None:
    """The row is the wait; the future is not (ADR-014, invariant #4).

    Boot process A, park a run on an approval, then shut A down completely and boot B on
    the same data directory — the state a crash leaves behind. Four things must all be
    true, and each one fails without a different piece of this milestone:

    * B's boot sweep **keeps** the ``awaiting_input`` row (T8.1's narrowing) instead of
      writing it off;
    * the interrupt is still pending and answerable over B's HTTP surface;
    * resolving it rebuilds the run (:meth:`RunAssembler.resume`) — ``delivered`` says
      ``resumed``, because no future in B was ever parked on it;
    * and the **approved call actually runs**: the resume re-dispatches the parked
      ``tool_call``, the gate's ask finds the settled interrupt by row id and adopts it,
      so the user's yes is honored rather than lost.

    A second run on the same thread proves nothing about that — only the same ``run_id``
    continuing does.
    """
    app_a, runtime_a = await boot(env, provider)
    client = open_client(app_a)
    try:
        user = await sign_in(client, "ada@example.test")
        parked = await park(app_a, user, provider)
        uid = await principal_of(runtime_a, user)
    finally:
        await _shutdown(runtime_a, client)

    app_b, runtime_b = await boot(env, provider)
    client_b = open_client(app_b)
    try:
        user_b = await _login(client_b, "ada@example.test")
        # The wait survived: B sees the same pending row (its boot sweep expired nothing,
        # because the timeout is far in the future).
        rows = await _pending(user_b)
        assert [r["id"] for r in rows] == [parked.interrupt_id], rows
        run = await user_b.get(f"/runs/{parked.run_id}")
        assert run.json()["status"] == "awaiting_input", run.json()

        provider.client.queue(ScriptedTurn.text("continued after restart"))
        answer = await resolve(user_b, parked.interrupt_id, scope="once")
        assert answer["delivered"] == "resumed", answer
        assert answer["resumed_calls"] == 1, answer
        await wait_status(user_b, parked.run_id, "completed")

        (row,) = await ToolCallRepo(runtime_b.db).list_by_run(uid, parked.run_id)
        assert row.status in {"completed", "failed"} and row.started_at is not None, (
            "the approved call ran: an approval that only moved a status column is a lie"
        )
        assert row.permission_effect == "ask" and row.grant_scope == "once"
        assert not await _pending(user_b)
    finally:
        await _shutdown(runtime_b, client_b)


async def test_a_restart_then_a_cancel_is_not_resumed(
    env: Any, provider: Scripts
) -> None:
    """The resume's first check, from the dead-waiter side: an answer that lands for a
    run the user already cancelled must not start it again. The cancel is durable
    (``cancel_requested``), so the loop refuses at its first boundary and the approved
    call never runs — the answer is still recorded, which is the honest outcome for a run
    whose owner stopped caring."""
    app_a, runtime_a = await boot(env, provider)
    client = open_client(app_a)
    try:
        user = await sign_in(client, "ada@example.test")
        parked = await park(app_a, user, provider)
        uid = await principal_of(runtime_a, user)
        cancelled = await user.post(f"/runs/{parked.run_id}/cancel")
        assert cancelled.status_code == 200, cancelled.text
    finally:
        await _shutdown(runtime_a, client)

    app_b, runtime_b = await boot(env, provider)
    client_b = open_client(app_b)
    try:
        user_b = await _login(client_b, "ada@example.test")
        run = await user_b.get(f"/runs/{parked.run_id}")
        # Either the row already reached its terminal cancelled state, or the cancel bit
        # is set and B's boot sweep owns it; in both cases nothing is parked any more.
        assert run.json()["status"] in {"cancelled", "failed"}, run.json()
        (row,) = await ToolCallRepo(runtime_b.db).list_by_run(uid, parked.run_id)
        assert row.status == "cancelled"
    finally:
        await _shutdown(runtime_b, client_b)


# ---------------------------------------------------------------------------
# teardown helpers (a restart test owns two processes, so the fixtures do not)
# ---------------------------------------------------------------------------


async def _login(client: Any, email: str) -> Session:
    """Sign in an account that already exists — the restart case, where process B must
    not register (the row is the durable one, and a 409 is not a test failure)."""
    from http_app import PW

    response = await client.post(
        f"{API}/auth/login", json={"email": email, "password": PW}
    )
    assert response.status_code == 200, response.text
    token = client.cookies["vanilla_csrf"]
    assert token
    return Session(client, email, token)


async def _shutdown(runtime: Any, client: Any) -> None:
    """Close one process's collaborators, in the order the lifespan does."""
    await close_live_streams()
    await runtime.assembler.settle()
    await runtime.events.close()
    await runtime.clients.aclose()
    await runtime.db.close()
    await client.aclose()


async def test_a_resume_that_cannot_start_is_reported_not_hidden(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """The route's last branch: the answer landed, nothing in this process was parked on
    it, and the resume declined. Forced with the standalone-slice pattern (``Runtime`` is
    frozen, so an assembler that *refuses* has to be injected) over the state a crash
    leaves behind — an ``awaiting_input`` run with a pending wait and no task.

    A response that claimed ``resumed`` here would be a lie about a task nobody started,
    and one that stayed silent would leave the dialog guessing why nothing moved."""
    _app, runtime = booted
    uid = await principal_of(runtime, user)
    thread_id = await _new_thread(user)
    # The crashed-wait state, written directly: a run row parked on a question, with no
    # task in this process. A submitted run cannot be used — its terminal state is
    # absorbing, so ``awaiting_input`` cannot be re-entered after it completes.
    from app.db.runs import RunRepo
    from app.hitl.prompts import permission_prompt as _pp
    from app.tools.dispatcher import PermissionAsk

    run = await RunRepo(runtime.db).create(
        uid, thread_id, model=DEFAULT_MODEL, max_turns=5, config_version=1
    )
    run_id = run.id
    await RunRepo(runtime.db).set_status(uid, run_id, "awaiting_input")
    created = await runtime.interrupts.create(
        uid,
        run_id,
        type="permission",
        prompt=_pp(
            PermissionAsk(
                tool="bash",
                kind="exec",
                target="git status",
                mode="default",
                reason="a rule requires approval",
                grant_pattern="bash(git *)",
                suggested_grant="session",
            )
        ).model_dump(),
        timeout_s=600.0,
    )
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from app.api.interrupts import build_router as build_interrupts_router
    from app.auth.deps import require_principal
    from app.core.errors import install_error_handlers

    class Refusing:
        async def resume(self, principal: Principal, rid: str) -> Any:
            from app.agent.assembly import ResumedRun

            return ResumedRun(rid, thread_id, started=False, reason="model_changed")

    slice_app = FastAPI()
    install_error_handlers(slice_app)
    slice_app.include_router(
        build_interrupts_router(runtime.approvals, Refusing()),  # type: ignore[arg-type]
        prefix=API,
    )
    slice_app.dependency_overrides[require_principal] = lambda: uid

    async with AsyncClient(
        transport=ASGITransport(app=slice_app), base_url="http://testserver"
    ) as http:
        response = await http.post(
            f"{API}/interrupts/{created.id}/resolve",
            json={"response": {"decision": "allow"}},
        )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["delivered"] == "recorded" and body["resume_reason"] == "model_changed"
    assert body["resumed_calls"] == 0, body
    # The answer is real regardless of the failed continuation: the row settled.
    page = await user.get("/interrupts", status="resolved")
    assert [i["id"] for i in page.json()["interrupts"]] == [created.id]


async def test_a_durable_cancel_bit_ends_a_resumed_run_without_replaying(
    env: Any, provider: Scripts
) -> None:
    """The bypass path's interaction with the resume, pinned rather than argued.

    A cancel written **without** the manager (an ops script flipping
    ``run.cancel_requested``, which is a legal write) cannot interrupt a parked future —
    that gap is T8.1's, recorded in plan §9. What matters for T8.2 is what happens when the
    answer then arrives and the resume starts the run again: the loop's first boundary
    check sees the durable bit and ends the run ``cancelled`` **before** dispatching the
    approved call, so a cancelled user is never executed for.

    The ``tool_call`` row stays ``pending``, and that is the honest record of a call that
    was registered, asked about, answered, and never run — closing it is the durable-bit
    hook's job (T13.5), not this one's, and inventing a terminal status here would be the
    lie "the tool decided this".
    """
    app_a, runtime_a = await boot(env, provider)
    client = open_client(app_a)
    try:
        user = await sign_in(client, "ada@example.test")
        parked = await park(app_a, user, provider)
        uid = await principal_of(runtime_a, user)
        from app.db.runs import RunRepo

        await RunRepo(runtime_a.db).request_cancel(uid, parked.run_id)
    finally:
        await _shutdown(runtime_a, client)

    app_b, runtime_b = await boot(env, provider)
    client_b = open_client(app_b)
    try:
        user_b = await _login(client_b, "ada@example.test")
        provider.client.queue(ScriptedTurn.text("must not be asked"))
        answer = await resolve(user_b, parked.interrupt_id, scope="once")
        assert answer["delivered"] == "resumed", answer
        await wait_status(user_b, parked.run_id, "cancelled")
        (row,) = await rows_of(runtime_b, user_b, parked.run_id)
        assert row.status == "pending" and row.started_at is None, (
            "the approved call was never replayed for a cancelled run"
        )
    finally:
        await _shutdown(runtime_b, client_b)


# ---------------------------------------------------------------------------
# the question kind (T8.3): a tool whose execution is a human answer
# ---------------------------------------------------------------------------

#: ``ask_user``'s arguments as the model would send them: one single-select and one
#: multi-select question, so the answer the model reads back distinguishes the two.
ASK_ARGS = json.dumps(
    {
        "questions": [
            {
                "question": "Which date library should the fix use?",
                "header": "Choice",
                "options": [
                    {"label": "date-fns", "description": "tree-shakable"},
                    {"label": "dayjs"},
                ],
            },
            {
                "question": "Which surfaces need the fix?",
                "options": [
                    {"label": "api"},
                    {"label": "cli"},
                    {"label": "docs"},
                ],
                "multi_select": True,
            },
        ]
    }
)

#: The human's answer, in §7's ``response`` shape for this kind.
ASK_ANSWER = {
    "answers": [
        {"index": 0, "selected": ["date-fns"]},
        {"index": 1, "selected": ["api", "docs"]},
    ]
}


@dataclass(frozen=True)
class Asked:
    """One run parked on a question, plus the call it is parked on."""

    thread_id: str
    run_id: str
    interrupt_id: str
    tool_call_id: int | None
    prompt: QuestionPrompt


async def ask_parked(
    app: FastAPI,
    user: Session,
    provider: Scripts,
    *,
    follow_up: Any = _FOLLOW_UP,
) -> Asked:
    """Send one ``ask_user`` call and wait until it is parked on the question.

    The shipped config is what makes this an e2e case rather than a unit one: ``ask_user``
    is enabled by ``tools.yaml`` (T8.3's flip), the permission engine allows it because it is
    ``read_only`` (**no approval on top of a question** — the assertion that the two HITL
    kinds do not stack), and the answer travels the real resolve route.
    """
    thread_id = await _new_thread(user)
    turns: list[Any] = [call_turn("ask_user", ASK_ARGS, call_id="q0")]
    if follow_up is not None:
        turns.append(follow_up)
    provider.queue(*turns)
    posted = await user.post(
        f"/threads/{thread_id}/messages", json={"content": "ask me"}
    )
    assert posted.status_code == 202, posted.text
    run_id = posted.json()["run_id"]

    interrupts = await _pending(user)
    deadline = 200
    while not interrupts and deadline:
        await _yield()
        interrupts = await _pending(user)
        deadline -= 1
    assert interrupts, f"nothing was asked for run {run_id}"
    row = next(i for i in interrupts if i["run_id"] == run_id)
    assert row["type"] == "question", row
    return Asked(
        thread_id=thread_id,
        run_id=run_id,
        interrupt_id=row["id"],
        tool_call_id=row["tool_call_id"],
        prompt=QuestionPrompt.model_validate(row["prompt"]),
    )


def answered_text(provider: Scripts) -> str:
    """Everything the provider was sent on its most recent request.

    Reading the outgoing request rather than the tool result row is the point: the claim
    under test is that **the model was told what the human said**, which is a fact about the
    next prompt's bytes and about nothing else. ``requests`` is
    :class:`app.agent.model.ScriptedModelClient`'s own assertion surface — no fixture
    double, so what is inspected is what the loop really built.
    """
    request = provider.client.requests[-1]
    return "\n".join(message.content for message in request.messages)


async def ask_resolve(
    user: Session, interrupt_id: str, *, answer: dict[str, Any] = ASK_ANSWER
) -> dict[str, Any]:
    """``POST /interrupts/{iid}/resolve`` with a question's answer."""
    response = await user.post(
        f"/interrupts/{interrupt_id}/resolve", json={"response": answer}
    )
    assert response.status_code == 200, response.text
    return dict(response.json())


async def test_an_ask_user_call_parks_the_run_and_the_answer_reaches_the_model(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """T8.3's headline path, end to end: the call runs *while* it waits, the question is
    announced, the answer wakes the waiter in this process, and the human's words are in the
    next request the provider is sent.

    The assertions that make this more than a happy-path smoke:

    * the call's row is ``running`` while parked — the documented difference from an approval
      wait, which sits in ``pending`` because nothing has begun (§9 T8.3: asking *is* this
      tool's execution);
    * ``permission_effect='allow'`` with ``grant_scope`` NULL — one dialog per decision, and
      nothing remembered, because an answer is information rather than a permission;
    * the relay names the kind of each answer (``chose``) instead of leaving the model to
      guess whether a label was offered or invented.
    """
    app, runtime = booted
    asked = await ask_parked(app, user, provider, follow_up=None)
    assert asked.prompt.questions[0].question.startswith("Which date library")
    assert asked.prompt.questions[1].multi_select is True
    assert all(q.allow_other for q in asked.prompt.questions)
    assert asked.tool_call_id is not None

    (row,) = await rows_of(runtime, user, asked.run_id)
    # The call's own row is the T8.3 difference from an approval wait: ``running``, not
    # ``pending``, because asking *is* this tool's execution — and ``permission_effect`` is
    # still NULL for the same reason it is on every in-flight row: the evidence is written
    # with the terminal state, not before it (§6).
    assert row.status == "running" and row.started_at is not None
    assert (row.permission_effect, row.grant_scope) == (None, None)
    assert (await user.get(f"/runs/{asked.run_id}")).json()["status"] == (
        "awaiting_input"
    )

    provider.queue(ScriptedTurn.text("thanks, proceeding with date-fns"))
    answer = await ask_resolve(user, asked.interrupt_id)
    assert answer["delivered"] == "waiter", answer
    await wait_status(user, asked.run_id, "completed")

    text = answered_text(provider)
    assert "chose: date-fns" in text and "chose: api; docs" in text
    assert "Which surfaces need the fix?" in text, (
        "the question keeps its answer's referent"
    )
    (row,) = await rows_of(runtime, user, asked.run_id)
    assert row.status == "completed" and row.permission_effect == "allow"
    assert not await _pending(user)


async def test_a_question_answer_is_checked_against_the_row_not_the_request(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """The answer's labels must be ones the stored question offered (§8's discipline applied
    to a preference), and a refusal leaves the wait open — a 400 that also destroyed the
    question would turn a typo into a lost approval window."""
    app, _runtime = booted
    asked = await ask_parked(app, user, provider)
    bad = {"answers": [{"index": 0, "selected": ["moment"]}, {"index": 1}]}
    response = await user.post(
        f"/interrupts/{asked.interrupt_id}/resolve", json={"response": bad}
    )
    assert response.status_code == 400, response.text
    assert "was not one of question 0's options" in response.text
    assert [r["id"] for r in await _pending(user)] == [asked.interrupt_id]

    scoped = await user.post(
        f"/interrupts/{asked.interrupt_id}/resolve",
        json={"response": ASK_ANSWER, "scope": "session"},
    )
    assert scoped.status_code == 400, scoped.text
    assert scoped.json()["error"]["details"]["field"] == "scope"

    await ask_resolve(user, asked.interrupt_id)
    await wait_status(user, asked.run_id, "completed")


async def test_a_question_parked_run_survives_a_restart_and_still_answers_the_model(
    env: Any, provider: Scripts
) -> None:
    """The case :func:`app.agent.assembly._resumable_calls` used to drop.

    A call parked on a question has already left ``pending`` — the process died with the row
    ``running`` and the answer arriving afterwards, which is exactly the shape T8.2's
    pending-only resume filter was written to refuse (re-running a half-finished ``bash`` is
    a second side effect). The tool's own ``self_bounded`` declaration is what tells the two
    apart, so this test is the assertion that the widening works *and* that the answer is not
    lost: without it the resume would complete the run with a history saying "nobody
    answered" beside an answer sitting in the database.
    """
    app_a, runtime_a = await boot(env, provider)
    client = open_client(app_a)
    try:
        user = await sign_in(client, "ada@example.test")
        asked = await ask_parked(app_a, user, provider, follow_up=None)
    finally:
        await _shutdown(runtime_a, client)

    app_b, runtime_b = await boot(env, provider)
    client_b = open_client(app_b)
    try:
        user_b = await _login(client_b, "ada@example.test")
        rows = await _pending(user_b)
        assert [r["id"] for r in rows] == [asked.interrupt_id], rows
        assert (await user_b.get(f"/runs/{asked.run_id}")).json()["status"] == (
            "awaiting_input"
        )

        provider.client.queue(ScriptedTurn.text("answered after the restart"))
        answer = await ask_resolve(user_b, asked.interrupt_id)
        # No future in B was parked on this row, so the run had to be rebuilt — and rebuilt
        # *with* the parked call, which is what ``resumed_calls`` reports.
        assert answer["delivered"] == "resumed", answer
        assert answer["resumed_calls"] == 1, answer
        await wait_status(user_b, asked.run_id, "completed")

        text = answered_text(provider)
        assert "chose: date-fns" in text, (
            "the answer must reach the model, not just the row"
        )
        assert not await _pending(user_b)
    finally:
        await _shutdown(runtime_b, client_b)


async def test_cancelling_a_run_parked_on_a_question_settles_both_rows(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """Invariant #3 on the interactive path: the question is withdrawn with its run (no
    zombie badge over a dead conversation), the call's row says ``cancelled`` rather than
    staying ``running`` forever, and an answer that arrives afterwards is a conflict — the
    run already stopped caring."""
    app, runtime = booted
    asked = await ask_parked(app, user, provider, follow_up=None)
    cancelled = await user.post(f"/runs/{asked.run_id}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    await wait_status(user, asked.run_id, "cancelled")

    (row,) = await rows_of(runtime, user, asked.run_id)
    assert row.status == "cancelled", row
    stored = await runtime.interrupts.get(
        await principal_of(runtime, user), asked.interrupt_id
    )
    assert stored is not None and stored.status == "cancelled"
    assert stored.response is None and stored.resolver_user_id is None
    response = await user.post(
        f"/interrupts/{asked.interrupt_id}/resolve", json={"response": ASK_ANSWER}
    )
    assert response.status_code == 409, response.text
    assert not await _pending(user)


async def test_ask_user_is_offered_by_the_shipped_config_and_needs_no_approval(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """The two config halves T8.3 had to move together: the tool is implemented **and**
    enabled, so ``GET /capabilities`` may name it — and the permission engine's ``read_only``
    answer is what keeps a question from becoming an approval about a question."""
    app, _runtime = booted
    capabilities = await user.get("/capabilities")
    assert capabilities.status_code == 200, capabilities.text
    tools = capabilities.json()["tools"]
    row = next((t for t in tools if t["name"] == "ask_user"), None)
    assert row is not None, [t["name"] for t in tools]
    assert row["requires_approval"] is False, row

    asked = await ask_parked(app, user, provider, follow_up=None)
    # One wait, not two: no permission row appeared beside the question, and the badge page
    # carries the question's prompt for the dialog to render (T8.5's read).
    (pending,) = await _pending(user)
    assert pending["type"] == "question" and pending["id"] == asked.interrupt_id
    assert pending["prompt"]["questions"][0]["options"][0]["label"] == "date-fns"
    provider.queue(ScriptedTurn.text("thanks"))
    await ask_resolve(user, asked.interrupt_id)
    await wait_status(user, asked.run_id, "completed")


# ---------------------------------------------------------------------------
# the plan kind (T8.4): a thread leaving plan mode is a permission change
# ---------------------------------------------------------------------------

PLAN_DOC = "## Plan\n\n1. split `parse()`\n2. add tests\n\nNothing else changes."
PLAN_EXIT_ARGS = json.dumps({"plan": PLAN_DOC})
PLAN_ENTER_ARGS = json.dumps({"reason": "the rewrite needs a reviewed sequence first"})
#: The answer that carries a *choice*: not the loosest thing on offer, because a plan
#: approval is the only place a user can move a thread out of plan mode at all.
PLAN_ANSWER = {"decision": "allow", "mode": "acceptEdits"}
#: A command the shipped `ask` rule names, so after the plan floor is lifted it stops being
#: refused and starts being *asked* — the difference between "denied" and "parked" is the
#: whole content of plan §9's acceptance line.
GIT_ARGS = json.dumps({"command": "git status"})


@dataclass(frozen=True)
class Planned:
    """One run parked on a plan approval, plus the call it is parked on."""

    thread_id: str
    run_id: str
    interrupt_id: str
    tool_call_id: int | None
    prompt: PlanPrompt


async def _new_plan_thread(user: Session) -> str:
    """A thread born in ``plan``: the mode T8.4 exists to make escapable."""
    response = await user.post("/threads", json={"permission_mode": "plan"})
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


async def _parked(user: Session, run_id: str, kind: str) -> dict[str, Any]:
    """The pending interrupt of one run, once the run has actually parked on it.

    Generous on purpose: a whole provider turn plus the gate and the row writes have to land
    between the POST and this read, and under a loaded test run two seconds is not a bound a
    parking assertion should be judged by (the deadline bounds the *test*, not the behavior).
    """
    rows: list[dict[str, Any]] = []
    deadline = 1000
    while not rows and deadline:
        await _yield()
        rows = [r for r in await _pending(user) if r["run_id"] == run_id]
        deadline -= 1
    assert rows, f"nothing was asked for run {run_id}"
    assert rows[0]["type"] == kind, rows
    return rows[0]


async def plan_parked(
    app: FastAPI,
    user: Session,
    provider: Scripts,
    *,
    thread_id: str | None = None,
    first: Any = None,
    follow_up: Any = _FOLLOW_UP,
    last: Any = None,
) -> Planned:
    """Send one ``exit_plan_mode`` call in a planning thread and wait for the card.

    ``first`` prepends another tool call to the same run (the cases that need a write to be
    refused *before* the plan is approved, and asked about after it), and ``last`` appends the
    final turn the loop will ask for once every parked call has been answered — a script with
    one turn short of that ends the run in ``ScriptExhaustedError``, which reads as a failure
    of the milestone rather than of the test.
    """
    thread_id = thread_id or await _new_plan_thread(user)
    turns: list[Any] = []
    if first is not None:
        turns.append(first)
    turns.append(call_turn("exit_plan_mode", PLAN_EXIT_ARGS, call_id="p0"))
    if follow_up is not None:
        turns.append(follow_up)
    if last is not None:
        turns.append(last)
    provider.queue(*turns)
    posted = await user.post(
        f"/threads/{thread_id}/messages", json={"content": "plan this first"}
    )
    assert posted.status_code == 202, posted.text
    run_id = posted.json()["run_id"]
    row = await _parked(user, run_id, "plan_approval")
    return Planned(
        thread_id=thread_id,
        run_id=run_id,
        interrupt_id=row["id"],
        tool_call_id=row["tool_call_id"],
        prompt=PlanPrompt.model_validate(row["prompt"]),
    )


async def plan_resolve(
    user: Session, interrupt_id: str, *, response: dict[str, Any] = PLAN_ANSWER
) -> dict[str, Any]:
    body = await user.post(
        f"/interrupts/{interrupt_id}/resolve", json={"response": response}
    )
    assert body.status_code == 200, body.text
    return dict(body.json())


def system_prompt_of(provider: Scripts, index: int = -1) -> str:
    """The system message of one request the provider was actually sent.

    Read from the provider's own record because the claim is about the *prompt*, not the
    tool result: a mode switch that only changed the result text would leave the model
    reading "You are planning, not implementing" on every later turn while the engine was
    already letting writes through — the exact disagreement ``modes.py``'s contract forbids.
    """
    return provider.client.requests[index].messages[0].content


async def test_a_plan_mode_run_refuses_writes_until_the_plan_is_approved(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """plan §9's acceptance line, both halves in one run: the floor refuses first, an
    approval moves the thread, and the same call is *asked* afterwards instead of refused.

    ``bash(git status)`` is the probe rather than a write tool because the shipped config
    keeps the four write tools disabled (T1.5) — with this command the three states are
    distinguishable: refused by the floor, parked on a permission approval, and allowed by a
    remembered scope. Nothing about the probe is special to the plan kind.
    """
    _app, runtime = booted
    planned = await plan_parked(
        _app,
        user,
        provider,
        first=call_turn("bash", GIT_ARGS, call_id="b0"),
        follow_up=call_turn("bash", GIT_ARGS, call_id="b1"),
        last=ScriptedTurn.text("implemented"),
    )
    # The offer set is the server's, and the plan the model wrote is the one on the card.
    assert planned.prompt.tool == "exit_plan_mode"
    assert planned.prompt.from_mode == "plan"
    assert planned.prompt.modes == ["default", "acceptEdits"]
    assert planned.prompt.plan == PLAN_DOC
    assert "bypass" not in planned.prompt.modes
    # No configuration identity reaches a card (§13-D6): no file name, no line, no rule
    # address, and no pointer at the operator surface — the card says what stopped the call,
    # never where the rule lives. ``model_dump_json`` rather than ``json.dumps``: the model is
    # not JSON-serializable by itself, and this assertion is about the wire bytes.
    wire = planned.prompt.model_dump_json()
    for fragment in ("permissions.yaml", "config/", ":22", "#0", "rule_source"):
        assert fragment not in wire, fragment

    rows = await rows_of(runtime, user, planned.run_id)
    refused = next(row for row in rows if row.call_id == "b0")
    assert (refused.status, refused.permission_effect) == ("denied", "deny"), refused
    assert "plan mode refuses" in (refused.error_message or "")
    assert planned.tool_call_id is not None
    parked = next(row for row in rows if row.call_id == "p0")
    assert parked.status == "running", "waiting is this tool's execution (T8.3's shape)"

    resolution = await plan_resolve(user, planned.interrupt_id)
    assert resolution["delivered"] == "waiter", resolution
    assert (await user.get(f"/threads/{planned.thread_id}")).json()[
        "effective_permission_mode"
    ] == "acceptEdits"

    # The same command is now an ordinary ask, not a floor denial — the acceptance line's
    # "写工具解禁" asserted as a change in what the gate does, not in what it says. Waiting for
    # THIS card (rather than reading the request log immediately) is also what makes the prompt
    # assertion below deterministic: a parked card is proof that a new request was assembled,
    # so ``requests[-1]`` is that request and not the one that asked for the plan. Reading the
    # log before the run had its next turn is a race that passes on an idle box and fails under
    # load, which is the worst kind of green.
    (second,) = await _pending_until_kind(user, planned.run_id, "permission")

    # The switch is visible to the model before it makes its next call: the prompt's
    # permissions section moved, and the card agrees with the engine about the mode.
    prompt = system_prompt_of(provider)
    assert "Permission mode: acceptEdits" in prompt, prompt[:400]
    assert "planning, not implementing" not in prompt
    approval = PermissionPrompt.model_validate(second["prompt"])
    assert approval.mode == "acceptEdits", "the card names the mode that decided it"
    await resolve(user, second["id"], decision="allow", scope="once")
    await wait_status(user, planned.run_id, "completed")

    after = await rows_of(runtime, user, planned.run_id)
    asked = next(row for row in after if row.call_id == "b1")
    # The claim is about the *gate*, so the assertion is on the permission evidence rather than
    # on the execution: this build has no sandbox wired, and a container tool answers with its
    # own readable refusal (``sandbox_unavailable``) after the approval it was given. What
    # changed between the two ``bash(git status)`` calls in this run is who stopped it — the
    # plan floor, then a human — and that is exactly the pair of columns below.
    assert asked.status != "denied", asked
    assert (asked.permission_effect, asked.grant_scope) == ("ask", "once"), asked
    assert "plan mode refuses" not in (asked.error_message or ""), asked
    exited = next(row for row in after if row.call_id == "p0")
    # The gate allowed it (read_only + meta), and no scope was remembered for it: a mode
    # switch is not a grant, so ``grant_scope`` stays NULL and the audit trail is the
    # ``thread_mode`` row rather than a pattern nobody would understand (plan §6's tool_call
    # column semantics).
    assert (exited.status, exited.permission_effect) == ("completed", "allow")
    assert exited.grant_scope is None


async def _pending_until_kind(
    user: Session, run_id: str, kind: str
) -> list[dict[str, Any]]:
    deadline = 1000  # see :func:`_parked`: the poll bounds the test, not the mechanism
    while deadline:
        await _yield()
        rows = [
            r
            for r in await _pending(user)
            if r["run_id"] == run_id and r["type"] == kind
        ]
        if rows:
            return rows
        deadline -= 1
    raise AssertionError(f"no {kind} wait appeared for run {run_id}")


async def test_a_declined_plan_leaves_the_thread_planning(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """*"拒绝→留在 plan"*, and that the refusal is an answer the model receives: the run
    completes with a readable sentence rather than stalling on a question that is over."""
    app, runtime = booted
    planned = await plan_parked(
        app,
        user,
        provider,
        follow_up=call_turn("bash", GIT_ARGS, call_id="b1"),
        last=ScriptedTurn.text("still planning"),
    )
    resolution = await plan_resolve(
        user, planned.interrupt_id, response={"decision": "deny"}
    )
    assert resolution["delivered"] == "waiter", resolution
    await wait_status(user, planned.run_id, "completed")

    text = answered_text(provider)
    assert "stays in plan mode" in text
    assert "acceptEdits" not in text
    # …and enforcement agrees with the sentence: the next write-class call is still refused
    # by the floor, and the thread detail still reports plan.
    rows = await rows_of(runtime, user, planned.run_id)
    still = next(row for row in rows if row.call_id == "b1")
    assert (still.status, still.permission_effect) == ("denied", "deny"), still
    assert (await user.get(f"/threads/{planned.thread_id}")).json()[
        "effective_permission_mode"
    ] == "plan"


async def test_a_plan_answer_may_only_pick_an_offered_mode(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """The widening attempt, answered before the row moves: ``bypass`` is not on offer (and
    could not be honored even if a client named it), a mode nobody offered is refused by name,
    and a ``scope`` on a plan approval is a field this kind has no use for. Each refusal leaves
    the wait open, so a typo cannot cost the approval window."""
    app, _runtime = booted
    planned = await plan_parked(app, user, provider)
    for response, field in (
        ({"decision": "allow", "mode": "bypass"}, "response.mode"),
        ({"decision": "allow", "mode": "plan"}, "response.mode"),
        ({"decision": "yes"}, "response"),
        ({"decision": "allow", "pattern": "bash"}, "response"),
    ):
        refused = await user.post(
            f"/interrupts/{planned.interrupt_id}/resolve", json={"response": response}
        )
        assert refused.status_code == 400, (response, refused.text)
        assert refused.json()["error"]["details"]["field"] == field, response

    scoped = await user.post(
        f"/interrupts/{planned.interrupt_id}/resolve",
        json={"response": PLAN_ANSWER, "scope": "session"},
    )
    assert scoped.status_code == 400, scoped.text
    assert scoped.json()["error"]["details"]["field"] == "scope"

    assert [r["id"] for r in await _pending(user)] == [planned.interrupt_id]
    await plan_resolve(user, planned.interrupt_id)
    await wait_status(user, planned.run_id, "completed")


async def test_enter_plan_mode_asks_nobody_and_still_switches(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """The narrowing direction needs no card (nothing is unlocked), and still must not be
    invisible: the run completes without a wait, the thread detail reports ``plan``, and the
    next turn's prompt says so — otherwise a model would keep trying writes the gate refuses.
    """
    _app, runtime = booted
    thread_id = await _new_thread(user)
    provider.queue(
        call_turn("enter_plan_mode", PLAN_ENTER_ARGS, call_id="e0"),
        call_turn("bash", GIT_ARGS, call_id="b0"),
        ScriptedTurn.text("planning now"),
    )
    posted = await user.post(
        f"/threads/{thread_id}/messages", json={"content": "plan first please"}
    )
    assert posted.status_code == 202, posted.text
    run_id = posted.json()["run_id"]
    await wait_status(user, run_id, "completed")
    assert not await _pending(user), "a narrowing asks nobody"

    detail = (await user.get(f"/threads/{thread_id}")).json()
    assert detail["permission_mode"] == "default", (
        "the column is never rewritten by a run"
    )
    assert detail["effective_permission_mode"] == "plan"

    prompt = system_prompt_of(provider)
    assert "Permission mode: plan" in prompt, prompt[:400]
    rows = await rows_of(runtime, user, run_id)
    by_call = {row.call_id: row for row in rows}
    assert by_call["e0"].status == "completed"
    assert by_call["b0"].status == "denied", (
        "the switch took effect inside the same run"
    )
    assert "plan mode refuses" in (by_call["b0"].error_message or "")


async def test_a_plan_approval_survives_a_restart_and_is_re_applied(
    env: Any, provider: Scripts
) -> None:
    """The cross-restart half, for the kind whose effect is memory: the row is answered while
    no waiter lives in the new process, the run is rebuilt (``delivered="resumed"``), and the
    switch is re-applied **from the row** — so the resumed run's prompt and gate both say
    ``acceptEdits`` even though the process that took the answer is gone."""
    app_a, runtime_a = await boot(env, provider)
    client = open_client(app_a)
    try:
        user = await sign_in(client, "ada@example.test")
        planned = await plan_parked(app_a, user, provider, follow_up=None)
    finally:
        await _shutdown(runtime_a, client)

    app_b, runtime_b = await boot(env, provider)
    client_b = open_client(app_b)
    try:
        user_b = await _login(client_b, "ada@example.test")
        assert [r["id"] for r in await _pending(user_b)] == [planned.interrupt_id]
        assert (await user_b.get(f"/runs/{planned.run_id}")).json()["status"] == (
            "awaiting_input"
        )
        # No override exists in B yet: it is process memory, and A is gone.
        assert (await user_b.get(f"/threads/{planned.thread_id}")).json()[
            "effective_permission_mode"
        ] == "plan"

        provider.client.queue(ScriptedTurn.text("implementing after the restart"))
        answer = await plan_resolve(user_b, planned.interrupt_id)
        assert answer["delivered"] == "resumed", answer
        assert answer["resumed_calls"] == 1, answer
        await wait_status(user_b, planned.run_id, "completed")

        assert (await user_b.get(f"/threads/{planned.thread_id}")).json()[
            "effective_permission_mode"
        ] == "acceptEdits"
        text = answered_text(provider)
        assert "acceptEdits" in text, (
            "the resumed run tells the model what was approved"
        )
    finally:
        await _shutdown(runtime_b, client_b)


__all__ = []


# ---------------------------------------------------------------------------
# T10.2: a delegation is one approval, then a run of its own
# ---------------------------------------------------------------------------


async def test_a_delegation_asks_once_and_the_child_answers_the_parent(
    booted: tuple[FastAPI, Any], user: Session, provider: Scripts
) -> None:
    """§9 T10.2's acceptance row, on the shipped config and one shipped definition.

    Three things are proved at once, and each is a different layer's promise:

    * **a delegation costs approval** — ``kind=agent`` and not ``read_only``, so the engine
      asks; the card names ``task(<name>)`` because the permission target is the definition,
      not the brief (an argument that changes every turn cannot be a rule's subject);
    * **the child is a real run of its own** — its row carries ``parent_run_id``/``agent_name``
      and it answers on the *definition's* prompt, with the *narrowed* tool set;
    * **its answer reaches the parent as data** — the parent's next request carries one tool
      result, wrapped ``<untrusted source="task">``: a subagent is the one tool whose output is
      model prose written after reading untrusted input, so laundering it into an instruction
      would be the cheapest pivot in the system (§8.5).

    Which definition, and what it claims, is read back off the snapshot rather than quoted:
    the pick is a shipped definition that narrows by ``exclude_tools`` (the inheritance shape),
    and the assertions follow its own frontmatter — excluded names gone, its own budget if it
    declares one, and no name the parent was not offered. Renaming or rewording the examples
    moves this test with them; only a definition that stops demonstrating narrowing fails it.
    """
    _app, runtime = booted
    snap = runtime.store.current
    narrowing = [
        snap.agents.get(name)
        for name in snap.agents.names
        if snap.agents.get(name).doc.frontmatter.exclude_tools
    ]
    assert narrowing, (
        "the shipped tree carries no definition that demonstrates narrowing "
        "by exclusion — the delegation shape this case proves has no example"
    )
    defn = narrowing[0]
    fm = defn.doc.frontmatter
    agent = defn.doc.name
    thread_id = await _new_thread(user)
    provider.queue(
        call_turn(
            "task",
            json.dumps({"agent": agent, "prompt": "where is the entrypoint?"}),
            call_id="c0",
        ),
        ScriptedTurn.text("subagent: src/main.py:1"),
        ScriptedTurn.text("then I will read it"),
    )
    posted = await user.post(f"/threads/{thread_id}/messages", json={"content": "go"})
    assert posted.status_code == 202, posted.text
    run_id = posted.json()["run_id"]

    interrupts = await _pending(user)
    deadline = 200
    while not interrupts and deadline:
        await _yield()
        interrupts = await _pending(user)
        deadline -= 1
    assert interrupts, "a task call parked on no approval"
    (ask,) = [i for i in interrupts if i["run_id"] == run_id]
    prompt = PermissionPrompt.model_validate(ask["prompt"])
    assert prompt.tool == "task" and prompt.kind == "agent"
    assert prompt.target == agent, "the card shows which definition is being invoked"

    resolved = await resolve(user, ask["id"], decision="allow", scope="once")
    assert resolved["delivered"] == "waiter", resolved
    parent = await wait_status(user, run_id, "completed")
    assert parent["status"] == "completed"

    (child,) = await runtime.db.read(
        lambda conn: [
            dict(r)
            for r in conn.execute(
                "SELECT id, parent_run_id, agent_name, status, max_turns,"
                " config_version FROM run WHERE parent_run_id = ?",
                (run_id,),
            )
        ]
    )
    assert child["agent_name"] == agent
    assert child["status"] == "completed"
    # The definition's own budget when it declares one, the deployment default otherwise —
    # both read from the snapshot, neither quoted here.
    assert child["max_turns"] == (
        fm.max_turns if fm.max_turns is not None else snap.settings.limits.max_turns
    )
    assert child["config_version"] == parent["config_version"]

    rows = await rows_of(runtime, user, run_id)
    assert [(r.tool_name, r.status, r.grant_scope) for r in rows] == [
        ("task", "completed", "once")
    ]
    assert rows[0].permission_effect == "ask", "who asked / what it was worth (§6)"

    requests = provider.client.requests
    parents = [
        r for r in requests if "You are vanilla-agent" in (r.messages[0].content or "")
    ]
    children = [r for r in requests if r not in parents]
    assert len(parents) == 2 and len(children) == 1, requests

    # The parent was told the subagents exist — and only because its catalog carries ``task``.
    assert "Subagents available" in (parents[0].messages[0].content or "")
    assert agent in (parents[0].messages[0].content or "")

    child_request = children[0]
    # The definition's own prose is the child's system prompt — compared as first-line
    # containment so the example can be reworded freely, but not replaced by boilerplate.
    body_head = defn.doc.body.strip().splitlines()[0]
    assert body_head in (child_request.messages[0].content or ""), (
        "the definition's body is the child's system prompt"
    )
    assert [m.role for m in child_request.messages] == ["system", "user"]
    assert child_request.messages[1].content == "where is the entrypoint?"
    names = {tool.name for tool in child_request.tools}
    assert names, "the child keeps a working surface"
    assert not (names & set(fm.exclude_tools or ())), (
        "the definition's exclusions are its own, not decorative"
    )
    if fm.tools is not None:
        assert names <= set(fm.tools), "an allowlist definition is bounded by its list"
    assert "task" not in names, "an inherited surface drops task (§9)"
    parent_names = {tool.name for tool in parents[0].tools}
    assert names <= parent_names, "a child is never wider than the run that delegated"
    assert "Subagents available" not in (child_request.messages[0].content or "")

    tool_messages = [m for m in parents[1].messages if m.role == "tool"]
    assert len(tool_messages) == 1
    content = tool_messages[0].content or ""
    assert content.startswith('<untrusted source="task"'), content[:60]
    assert "subagent: src/main.py:1" in content
    assert content.rstrip().endswith("</untrusted>")

    # The thread's pointer stayed on the user's run, and the subagent's dialogue is readable
    # under its own id (T10.3 forwards it into the parent's stream; T10.4 draws the tree).
    detail = await user.get(f"/threads/{thread_id}")
    assert detail.json()["last_run_id"] == run_id
    events = await user.get(f"/runs/{child['id']}/events")
    assert events.status_code == 200, events.text
    assert events.json()["run_status"] == "completed"
    assert [e["type"] for e in events.json()["events"]][:2] == [
        "run.started",
        "message.started",
    ]


# ---------------------------------------------------------------------------
# T10.3: one connection carries the delegation, and the delegation asks on it
# ---------------------------------------------------------------------------


FIXER_AGENT = """---
name: fixer
description: a subagent that edits a file, so a delegation can need its own approval
tools: [read_file, write_file]
max_turns: 4
timeout_s: 120
---

You are a fixing subagent. Read the file, write the change, report what you changed.
"""


async def _pending_other_than(user: Session, run_id: str) -> list[dict[str, Any]]:
    """Pending waits whose run is not *run_id* — i.e. a delegated run's question.

    Polled, not slept: the child reaches its approval after two provider hops, and a fixed
    delay would make the suite time-dependent rather than wrong-on-a-real-regression.
    """
    for _ in range(1000):
        await _yield()
        rows = [r for r in await _pending(user) if r["run_id"] != run_id]
        if rows:
            return rows
    raise AssertionError("no delegated run ever parked on an approval")


async def test_a_delegation_streams_and_asks_on_its_parents_connection(
    tmp_path: Path,
) -> None:
    """§9 T10.3's acceptance row, over the real HTTP stack: 同一 SSE 里看到子流并在父级弹窗审批.

    The case owns its config tree (a copy of the shipped one plus ``fixer``) for the reason the
    skill suite gives: the shipped ``reader`` is read-only *and* declares ``plan``, so it can
    never need an approval of its own — and that is a fact about the sample file, not about the
    mechanism. What must be proved together, on one connection:

    * the parent's run-bound stream carries the child's frames, each stamped with
      ``source_run_id`` = the parent (the join is real, not a second read of the log);
    * the parent's stream also carries the child's ``interrupt.raised`` — the frame whose only
      job is to nudge the queue re-read, which is how a subagent's question reaches the dialog
      the user already has open;
    * answering it goes through the same ``POST /interrupts/{id}/resolve`` as any other;
    * a ``session`` answer on that card is refused (§9's "子被批时悄悄改写父"), while the
      ``once`` answer lands and both runs finish;
    * and the stream closes on the parent's own ``run.finished``, not on the child's.
    """
    config = tmp_path / "config"
    shutil.copytree(REPO_ROOT / "config", config)
    (config / "agents" / "fixer.md").write_text(FIXER_AGENT, encoding="utf-8")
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
        thread_id = await _new_thread(user)
        provider.queue(
            call_turn(
                "task",
                json.dumps({"agent": "fixer", "prompt": "patch notes/a.txt"}),
                call_id="c0",
            ),
            call_turn(
                "write_file",
                json.dumps({"path": "notes/a.txt", "content": "patched"}),
                call_id="k0",
            ),
            ScriptedTurn.text("child: the file is patched"),
            ScriptedTurn.text("parent: delegation reported"),
        )
        posted = await user.post(
            f"/threads/{thread_id}/messages", json={"content": "go"}
        )
        assert posted.status_code == 202, posted.text
        run_id = posted.json()["run_id"]

        stream = await open_stream(
            app,
            user,
            f"{API}/threads/{thread_id}/stream",
            query=f"run_id={run_id}",
        )
        assert await stream.head() == 200

        # The shipped posture charges a delegation an approval of its own (§9's ``task`` card).
        (parent_ask,) = await _pending_until_kind(user, run_id, "permission")
        assert PermissionPrompt.model_validate(parent_ask["prompt"]).target == "fixer"
        await resolve(user, parent_ask["id"], decision="allow", scope="once")

        child_ask = (await _pending_other_than(user, run_id))[0]
        child_id = child_ask["run_id"]
        assert child_id != run_id, "the child parks on its own wait, not its parent's"
        prompt = PermissionPrompt.model_validate(child_ask["prompt"])
        assert prompt.tool == "write_file"
        # The card the user sees has no "remember" tier, because the row records no pattern.
        assert prompt.scopes == ["once"] and prompt.grant_pattern is None

        # The child's stream, on the parent's connection. The predicate waits on the child's
        # ``interrupt.raised`` frame rather than on any answer of its own, because that answer
        # is what this very card is holding up — a test that waited for the child's prose before
        # approving it would be deadlocking on the mechanism it means to observe, and the frame
        # is also the one the frontend acts on: it is what nudges the queue re-read that shows
        # the dialog. (``Stream.until`` accumulates into the same buffer, so the later
        # ``read_all`` still sees every frame.)
        frames = await stream.until(
            lambda fs: any(
                f.get("event") == "interrupt.raised"
                and data_of(f)["run_id"] == child_id
                for f in fs
            )
        )
        # Only frames carrying a ``data:`` object are envelopes: ``retry:`` and ``: ping``
        # share the connection (§7) and have no run to attribute.
        envelopes = [d for d in map(data_of, frames) if d.get("run_id")]
        child_frames = [e for e in envelopes if e["run_id"] == child_id]
        assert child_frames, frames
        assert {e["source_run_id"] for e in child_frames} == {run_id}
        assert any(
            e["type"] == "interrupt.raised" and e["run_id"] == child_id
            for e in envelopes
        ), [e["type"] for e in envelopes]
        started = [e for e in envelopes if e["type"] == "subagent.started"]
        assert [e["payload"]["run_id"] for e in started] == [child_id]
        # The boundary frames are the parent's own rows: one writer per ``seq`` series.
        assert all(
            e["run_id"] == run_id and e["source_run_id"] is None for e in started
        )

        # Widening is refused at the endpoint, with the answer still open afterwards.
        refused = await user.post(
            f"/interrupts/{child_ask['id']}/resolve",
            json={"response": {"decision": "allow"}, "scope": "session"},
        )
        assert refused.status_code == 400, refused.text
        assert refused.json()["error"]["code"] == "invalid_request", refused.json()

        await resolve(user, child_ask["id"], decision="allow", scope="once")
        await wait_status(user, child_id, "completed")
        text = await stream.read_all(timeout=10)
        done = [d for d in map(data_of, parse_frames(text)) if d.get("run_id")]
        # After the answer the child's own content reaches the same connection — the part of
        # "同一 SSE 里看到子流" a waiting card cannot show on its own.
        said = [
            e for e in done if e["type"] == "text.delta" and e["run_id"] == child_id
        ]
        assert said and all(e["source_run_id"] == run_id for e in said)
        finished = [e for e in done if e["type"] == "subagent.finished"]
        assert [e["payload"]["status"] for e in finished] == ["completed"]
        assert done[-1]["type"] == "run.finished" and done[-1]["run_id"] == run_id, (
            done[-1]
        )

        # What the answer was worth, recorded on the child's own call row: one call, and no
        # remembered pattern anywhere in the thread.
        (child_row,) = await rows_of(runtime, user, child_id)
        assert (child_row.tool_name, child_row.status, child_row.grant_scope) == (
            "write_file",
            "completed",
            "once",
        )
        assert child_row.permission_effect == "ask"
        parent_rows = await rows_of(runtime, user, run_id)
        assert [(r.tool_name, r.status) for r in parent_rows] == [("task", "completed")]
    finally:
        await close_live_streams()
        await runtime.assembler.settle()
        await runtime.events.close()
        await runtime.clients.aclose()
        await runtime.db.close()
        await client.aclose()
