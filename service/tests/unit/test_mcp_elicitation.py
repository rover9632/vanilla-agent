"""Unit tests for app.mcp.elicitation (docs/plan.md T11.4).

Verification per the plan column: server→client elicitation maps onto a real
interrupt row through the real ``InterruptService`` (row, ownership, events,
CAS — the whole M8 mechanism, not a stub of it), and the answer returns to
the waiting callback as an SDK-shaped ``ElicitResult``; sampling stays the
SDK's default refusal (asserted where it is authored: the capability is not
advertised and the default callback's message is a sentence). On top: the
invariant-#1 shape (the wait is raised by the RUN task — here, the task
calling ``drive``), per-server serialization (the accepted trade-off),
un-presentable requests answered with ``ErrorData`` instead of a card,
answer validation against the STORED prompt, cancellation releasing every
parked callback with ``cancel``, and the flattening bounds (message, fields,
options, url scheme — a remote schema is input, not a promise).

The DB harness mirrors ``test_hitl_questions.py``: seeded users/thread/run,
one InterruptService shared by every channel (ADR-014's one registry).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import suppress
from pathlib import Path
from typing import Any, cast

import pytest
from mcp import types as mcp_types

from app.core.errors import InvalidRequestError, NotFoundError
from app.core.principal import Principal
from app.db.interrupts import InterruptRepo
from app.db.migrate import migrate_database
from app.db.runs import RunRepo
from app.db.sqlite import SqliteDatabase, open_connection
from app.hitl.answers import InterruptAnswers
from app.hitl.interrupts import InterruptService
from app.hitl.permission import PermissionApprovals
from app.hitl.prompts import elicit_prompt
from app.mcp.elicitation import Elicitations, MCPCallContext
from app.permissions.grants import SessionGrantStore

U1 = Principal("u1")
U2 = Principal("u2")
TS = "2026-01-01T00:00:00+00:00"
RUN_ID = "r1"


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[SqliteDatabase]:
    database_path = tmp_path / "vanilla.db"
    migrate_database(database_path)
    conn = open_connection(database_path)
    try:
        conn.execute("BEGIN")
        for uid in ("u1", "u2"):
            conn.execute(
                "INSERT INTO users(id, email, pw_hash, pw_alg,"
                " max_concurrent_runs, daily_token_budget, created_at)"
                " VALUES (?,?,'h','s',1,1000,?)",
                (uid, f"{uid}@example.test", TS),
            )
        conn.execute(
            "INSERT INTO thread(id, user_id, model, permission_mode,"
            " created_at, updated_at) VALUES ('t1','u1','m','default',?,?)",
            (TS, TS),
        )
        conn.execute(
            "INSERT INTO run(id, thread_id, user_id, status, model, max_turns,"
            " started_at, config_version) VALUES ('r1','t1','u1','running','m',"
            " 5,?,1)",
            (TS,),
        )
        conn.commit()
    finally:
        conn.close()
    database = SqliteDatabase.open(database_path)
    try:
        yield database
    finally:
        await database.close()


class Harness:
    def __init__(self, db: SqliteDatabase) -> None:
        self.interrupts = InterruptRepo(db)
        self.runs = RunRepo(db)
        self.hitl = InterruptService(self.interrupts, self.runs)
        self.elicitations = Elicitations(self.hitl, self.interrupts, self.runs)
        # the answers façade carries elicitation routing too — same object
        # graph as main wires (one InterruptService, ADR-014)
        self.grants = SessionGrantStore()
        self.approvals = PermissionApprovals(
            hitl=self.hitl,
            interrupts=self.interrupts,
            runs=self.runs,
            grants=self.grants,
        )
        self.answers = InterruptAnswers(
            interrupts=self.interrupts,
            permission=self.approvals,
            elicitations=self.elicitations,
        )
        self.run_ctx = MCPCallContext(principal=U1, thread_id="t1", run_id=RUN_ID)

    async def wait_pending(self, count: int = 1) -> list[Any]:
        deadline = asyncio.get_running_loop().time() + 5.0
        while asyncio.get_running_loop().time() < deadline:
            rows = await self.interrupts.list(U1, status="pending")
            if len(rows) >= count:
                return rows
            await asyncio.sleep(0.01)
        raise AssertionError(f"expected {count} pending interrupt(s)")


@pytest.fixture
def h(db: SqliteDatabase) -> Harness:
    return Harness(db)


def form_params(
    message: str = "choose a color",
    schema: dict[str, Any] | None = None,
) -> mcp_types.ElicitRequestFormParams:
    return mcp_types.ElicitRequestFormParams(
        mode="form",
        message=message,
        requested_schema=schema
        or {
            "type": "object",
            "properties": {
                "color": {"type": "string", "title": "Color"},
            },
            "required": ["color"],
        },
    )


def url_params(
    url: str = "https://example.test/approve",
) -> mcp_types.ElicitRequestURLParams:
    return mcp_types.ElicitRequestURLParams(
        mode="url", message="approve this", url=url, elicitation_id="e1"
    )


async def _drive_with_arriving_elicitation(
    h: Harness, params: Any
) -> tuple[asyncio.Task[Any], asyncio.Future[Any]]:
    """drive() running an invoke that waits for the callback's future."""
    callback = h.elicitations.callback_for("demo")
    arrived: asyncio.Future[Any] = asyncio.get_running_loop().create_future()

    async def invoke() -> Any:
        # the session task stands in: same loop, different task from drive()
        session_task = asyncio.create_task(cast(Any, callback(None, params)))
        result_of_call = await session_task
        arrived.set_result(result_of_call)
        return "tool-completed"

    drive = asyncio.create_task(h.elicitations.drive("demo", h.run_ctx, invoke))
    return drive, arrived


# ---------------------------------------------------------------------------
# the round trip
# ---------------------------------------------------------------------------


async def test_form_elicitation_parks_an_interrupt_and_returns_the_answer(
    h: Harness,
) -> None:
    drive, arrived = await _drive_with_arriving_elicitation(h, form_params())
    (row,) = await h.wait_pending()
    assert row.type == "elicitation"
    assert row.tool_call_id is None  # §6: elicitation genuinely has no call
    prompt = row.prompt
    assert prompt["server"] == "demo" and prompt["mode"] == "form"
    assert [f["name"] for f in prompt["fields"]] == ["color"]
    assert prompt["fields"][0]["required"] is True

    resolution = await h.answers.answer(
        U1, row.id, response={"action": "accept", "content": {"color": "green"}}
    )
    assert resolution.woke_waiter is True
    assert resolution.scope is None  # an elicitation remembers nothing

    out = await asyncio.wait_for(drive, timeout=5)
    assert out == "tool-completed"
    elicit_result = await asyncio.wait_for(arrived, timeout=1)
    assert elicit_result.action == "accept"
    assert elicit_result.content == {"color": "green"}


async def test_decline_round_trips_as_decline(h: Harness) -> None:
    drive, arrived = await _drive_with_arriving_elicitation(h, form_params())
    (row,) = await h.wait_pending()
    await h.answers.answer(U1, row.id, response={"action": "decline"})
    await asyncio.wait_for(drive, timeout=5)
    result = await asyncio.wait_for(arrived, timeout=1)
    assert result.action == "decline" and result.content is None


async def test_url_mode_answers_carry_no_content(h: Harness) -> None:
    drive, arrived = await _drive_with_arriving_elicitation(h, url_params())
    (row,) = await h.wait_pending()
    assert row.prompt["mode"] == "url"
    with pytest.raises(InvalidRequestError):
        await h.answers.answer(
            U1, row.id, response={"action": "accept", "content": {"x": "1"}}
        )
    await h.answers.answer(U1, row.id, response={"action": "accept"})
    await asyncio.wait_for(drive, timeout=5)
    result = await asyncio.wait_for(arrived, timeout=1)
    assert result.action == "accept" and result.content is None


# ---------------------------------------------------------------------------
# validation against the STORED prompt
# ---------------------------------------------------------------------------


async def test_answers_are_validated_against_the_row_not_the_request(
    h: Harness,
) -> None:
    drive, _arrived = await _drive_with_arriving_elicitation(
        h,
        form_params(
            schema={
                "type": "object",
                "properties": {
                    "color": {
                        "type": "string",
                        "enum": ["red", "green"],
                    },
                    "count": {"type": "integer", "minimum": 1, "maximum": 3},
                    "tags": {"type": "array", "items": {"enum": ["a", "b"]}},
                },
                "required": ["color"],
            }
        ),
    )
    (row,) = await h.wait_pending()
    cases: list[dict[str, Any]] = [
        {"action": "accept", "content": {}},  # required missing
        {"action": "accept", "content": {"color": "blue"}},  # enum
        {"action": "accept", "content": {"color": "red", "ghost": "x"}},  # unknown
        {"action": "accept", "content": {"color": "red", "count": 9}},  # bound
        {"action": "accept", "content": {"color": "red", "count": 2.5}},  # int
        {"action": "accept", "content": {"color": "red", "tags": ["z"]}},  # typed enum
        {"action": "sideways"},  # not an action
    ]
    for bad in cases:
        with pytest.raises(InvalidRequestError):
            await h.answers.answer(U1, row.id, response=bad)
        # the row survives a refusal: a 400 is advice, not a verdict
        got = await h.interrupts.get(U1, row.id)
        assert got is not None and got.status == "pending"

    await h.answers.answer(
        U1,
        row.id,
        response={
            "action": "accept",
            "content": {"color": "green", "count": 2, "tags": ["a"]},
        },
    )
    await asyncio.wait_for(drive, timeout=5)


async def test_bool_is_not_an_int_and_scope_is_not_an_elicitation_field(
    h: Harness,
) -> None:
    drive, _ = await _drive_with_arriving_elicitation(
        h,
        form_params(
            schema={
                "type": "object",
                "properties": {"n": {"type": "integer"}},
                "required": ["n"],
            }
        ),
    )
    (row,) = await h.wait_pending()
    with pytest.raises(InvalidRequestError):
        await h.answers.answer(
            U1, row.id, response={"action": "accept", "content": {"n": True}}
        )
    with pytest.raises(InvalidRequestError):
        await h.answers.answer(U1, row.id, response={"action": "decline"}, scope="once")
    await h.answers.answer(U1, row.id, response={"action": "cancel"})
    await asyncio.wait_for(drive, timeout=5)


async def test_wrong_kind_and_absent_row_answer_like_the_other_channels(
    h: Harness,
) -> None:
    # a permission-shaped body to an elicitation row is the row's kind speaking: 400
    # (and unknown ids are 404, not "no handler")
    drive, _ = await _drive_with_arriving_elicitation(h, form_params())
    (row,) = await h.wait_pending()
    with pytest.raises(InvalidRequestError):
        await h.approvals.answer(
            U1, row.id, response={"decision": "allow"}, scope="once"
        )
    with pytest.raises(NotFoundError):
        await h.answers.answer(U1, "no-such-id", response={"action": "decline"})
    await h.answers.answer(U1, row.id, response={"action": "decline"})
    await asyncio.wait_for(drive, timeout=5)
    # a replay returns the answer of record (idempotent by row, §7) — it neither
    # raises nor wakes twice; the 409 case (a wait that ended as expired or
    # cancelled) is owned by test_hitl_interrupts.py and behaves identically for
    # this kind because it is the same mechanism.
    replay = await h.answers.answer(U1, row.id, response={"action": "decline"})
    assert replay.interrupt.status == "resolved"
    assert replay.woke_waiter is False


async def test_foreign_principal_cannot_see_the_wait(h: Harness) -> None:
    drive, _ = await _drive_with_arriving_elicitation(h, form_params())
    (row,) = await h.wait_pending()
    with pytest.raises(NotFoundError):
        await h.answers.answer(U2, row.id, response={"action": "decline"})
    await h.answers.answer(U1, row.id, response={"action": "decline"})
    await asyncio.wait_for(drive, timeout=5)


# ---------------------------------------------------------------------------
# the slot contract
# ---------------------------------------------------------------------------


async def test_callback_without_an_active_call_is_refused_in_words(h: Harness) -> None:
    callback = h.elicitations.callback_for("demo")
    out = await callback(None, form_params())
    assert isinstance(out, mcp_types.ErrorData)
    assert "no active tool call" in out.message
    # nothing was minted: no row, no wait
    assert await h.interrupts.list(U1, status="pending") == []


async def test_unpresentable_request_gets_error_data_not_a_card(h: Harness) -> None:
    weird = url_params(url="javascript:alert(1)")
    drive, arrived = await _drive_with_arriving_elicitation(h, weird)
    result = await asyncio.wait_for(arrived, timeout=5)
    assert isinstance(result, mcp_types.ErrorData)
    assert await h.interrupts.list(U1, status="pending") == []
    out = await asyncio.wait_for(drive, timeout=5)
    assert out == "tool-completed"


async def test_drive_cancellation_settles_parked_callbacks(h: Harness) -> None:
    callback = h.elicitations.callback_for("demo")
    returned: asyncio.Future[Any] = asyncio.get_running_loop().create_future()

    async def session_side() -> None:
        # the receive-loop stand-in: awaits until drive unwinds
        out = await callback(None, form_params())
        returned.set_result(out)

    async def never_returns() -> str:  # the call itself is stuck mid-flight
        await asyncio.sleep(30)
        return "unreachable"

    drive = asyncio.create_task(h.elicitations.drive("demo", h.run_ctx, never_returns))
    # the slot must exist before the callback arrives, or the callback legitimately
    # answers ErrorData ("no active call") and the race tests nothing
    deadline = asyncio.get_running_loop().time() + 5.0
    while "demo" not in h.elicitations._slots:
        if asyncio.get_running_loop().time() > deadline:
            pytest.fail("drive never installed the slot")
        await asyncio.sleep(0.01)
    session = asyncio.create_task(session_side())
    # the row — not the queue — is the sync point: the getter drains the queue long
    # before _park parks, and polling the queue would spin until the test's own timeout
    await h.wait_pending()
    drive.cancel()
    with pytest.raises(asyncio.CancelledError):
        await drive
    result = await asyncio.wait_for(returned, timeout=5)
    assert result.action == "cancel"  # the callback never outlives the call
    with suppress(Exception):
        await session
    assert "demo" not in h.elicitations._slots


async def test_per_server_lock_serializes_calls(h: Harness) -> None:
    order: list[str] = []

    async def slow_call(tag: str) -> Any:
        order.append(f"start:{tag}")
        await asyncio.sleep(0.05)
        order.append(f"end:{tag}")
        return tag

    a = asyncio.create_task(
        h.elicitations.drive("demo", h.run_ctx, lambda: slow_call("a"))
    )
    b = asyncio.create_task(
        h.elicitations.drive("demo", h.run_ctx, lambda: slow_call("b"))
    )
    assert await asyncio.wait_for(a, timeout=5) == "a"
    assert await asyncio.wait_for(b, timeout=5) == "b"
    assert order == ["start:a", "end:a", "start:b", "end:b"]


# ---------------------------------------------------------------------------
# flattening (prompts.py surface, MCP-shaped inputs)
# ---------------------------------------------------------------------------


def test_flatten_bounds_and_shapes() -> None:
    p = elicit_prompt(
        "srv",
        form_params(
            message="m" * 5000,
            schema={
                "type": "object",
                "properties": {
                    "bigger": {
                        "type": "array",
                        "items": {"type": "string", "enum": ["p", "q"]},
                    },
                    "weird": {"type": "object"},
                    **{f"f{i}": {"type": "string"} for i in range(30)},
                },
                "required": ["bigger", "f0"],
            },
        ),
    )
    assert p is not None
    assert len(p.message) == 1024  # bounded, not echoed whole
    assert len(p.fields) == 16  # bounded, first-seen kept
    bigger = next(f for f in p.fields if f.name == "bigger")
    assert bigger.type == "enum-multi" and bigger.options == ["p", "q"]
    weird = next(f for f in p.fields if f.name == "weird")
    assert weird.type == "opaque"

    assert elicit_prompt("srv", url_params("http://ok.example/x")) is not None
    assert elicit_prompt("srv", url_params("ftp://no.example/x")) is None
    assert elicit_prompt("srv", form_params(message="   ")) is None


# ---------------------------------------------------------------------------
# sampling: the SDK default stays, and it is a sentence
# ---------------------------------------------------------------------------


def test_sampling_refusal_is_the_sdks_default_message() -> None:
    import inspect

    from mcp.client.session import _default_sampling_callback

    src = inspect.getsource(_default_sampling_callback)
    assert "Sampling not supported" in src
