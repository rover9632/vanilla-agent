"""MCP elicitation end-to-end through the real stack (docs/plan.md T11.4).

The plan column: *"elicitation 走前端审批并回填；sampling 请求返回预期错误"*.
This is the only case that exercises the correlation the whole design turns on
— the elicitation arrives on the MCP session's dispatcher task while the run is
parked mid-`call_tool`, and it must surface on THAT run's frontend and its
answer must travel back to the waiting server call. The rendezvous
(:meth:`app.mcp.elicitation.Elicitations.drive`) is what makes the run task the
one that raises the interrupt (invariant #1), so the two interrupts here are
sequenced through the real `/interrupts` routes exactly as a person would hit
them.

Cases:

* a `pick` call raises the network-kind permission ask first (no annotations),
  and once allowed, the server's mid-call FORM elicitation surfaces as its own
  pending interrupt whose accept content reaches the tool — the result is
  `picked:green`;
* a `visit` call answers the URL-mode elicitation (accept with no content);
* a `sample` call proves sampling is refused with a clear sentence, not silence
  — the SDK's default callback answers and the tool reports it;
* declining an elicitation (rather than the permission) settles the wait and
  the server sees `action:decline`.

The MCP server fixture, the booted stack, and the connect step are all reused
from ``test_mcp_bridge_e2e.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from http_app import new_thread, wait_status
from test_api_tools_e2e import ScriptedTurn, call_turn, served
from test_mcp_bridge_e2e import boot_mcp, pending_interrupt, teardown


async def _approve_permission(user: Any, run_id: str) -> None:
    """Answer the network-kind permission ask so the tool call may run."""
    parked = await pending_interrupt(user)
    assert parked["run_id"] == run_id
    answered = await user.post(
        f"/interrupts/{parked['id']}/resolve",
        json={"response": {"decision": "allow"}, "scope": "once"},
    )
    assert answered.status_code == 200, answered.text


async def test_form_elicitation_surfaces_and_its_answer_reaches_the_tool(
    tmp_path: Path,
) -> None:
    app, runtime, provider, user = await boot_mcp(tmp_path, requires_approval=False)
    try:
        await served((app, runtime), user, provider)
        thread_id = await new_thread(user)
        provider.queue(
            call_turn("mcp__demo__pick", "{}", call_id="c0"),
            ScriptedTurn.text("noted"),
        )
        posted = await user.post(
            f"/threads/{thread_id}/messages", json={"content": "go"}
        )
        assert posted.status_code == 202, posted.text
        run_id = posted.json()["run_id"]

        # interrupt 1: the network-kind permission ask (pick declares no hint)
        await _approve_permission(user, run_id)

        # interrupt 2: the server's mid-call FORM elicitation
        elicit = await pending_interrupt(user)
        assert elicit["type"] == "elicitation"
        assert elicit["tool_call_id"] is None  # §6: elicitation owns no call
        prompt = elicit["prompt"]
        assert prompt["server"] == "demo" and prompt["mode"] == "form"
        assert [f["name"] for f in prompt["fields"]] == ["color"]

        answered = await user.post(
            f"/interrupts/{elicit['id']}/resolve",
            json={"response": {"action": "accept", "content": {"color": "green"}}},
        )
        assert answered.status_code == 200, answered.text
        await wait_status(user, run_id, "completed")

        events = await user.get(f"/runs/{run_id}/events", limit=200)
        previews = [
            e["payload"].get("preview") or ""
            for e in events.json()["events"]
            if e["type"] == "tool_call.completed"
        ]
        assert any("picked:green" in p for p in previews), previews
    finally:
        await teardown(app, runtime)


async def test_url_elicitation_accepts_without_content(tmp_path: Path) -> None:
    app, runtime, provider, user = await boot_mcp(tmp_path, requires_approval=False)
    try:
        h = await served((app, runtime), user, provider)
        thread_id = await new_thread(user)
        provider.queue(
            call_turn("mcp__demo__visit", "{}", call_id="c0"),
            ScriptedTurn.text("ok"),
        )
        posted = await user.post(
            f"/threads/{thread_id}/messages", json={"content": "go"}
        )
        run_id = posted.json()["run_id"]
        await _approve_permission(user, run_id)

        elicit = await pending_interrupt(user)
        assert elicit["prompt"]["mode"] == "url"
        # an accept WITH content on a URL row is refused (validation, not the CAS)
        bad = await user.post(
            f"/interrupts/{elicit['id']}/resolve",
            json={"response": {"action": "accept", "content": {"x": "1"}}},
        )
        assert bad.status_code == 400, bad.text

        answered = await user.post(
            f"/interrupts/{elicit['id']}/resolve",
            json={"response": {"action": "accept"}},
        )
        assert answered.status_code == 200, answered.text

        await wait_status(user, run_id, "completed")
        (row,) = await h.tool_rows(run_id)
        assert row.status == "completed"
    finally:
        await teardown(app, runtime)


async def test_sampling_is_refused_with_a_clear_sentence(tmp_path: Path) -> None:
    """No interrupt for sampling: the SDK default callback answers the server, and
    the tool reports that refusal — an error, never a silent hang or empty result."""
    app, runtime, provider, user = await boot_mcp(tmp_path, requires_approval=False)
    try:
        await served((app, runtime), user, provider)
        thread_id = await new_thread(user)
        provider.queue(
            call_turn("mcp__demo__sample", "{}", call_id="c0"),
            ScriptedTurn.text("fine"),
        )
        posted = await user.post(
            f"/threads/{thread_id}/messages", json={"content": "go"}
        )
        assert posted.status_code == 202, posted.text
        run_id = posted.json()["run_id"]
        # ``sample`` is network-kind → the permission ask parks it first; approving
        # lets the tool run, and the tool then reports the sampling refusal.
        await _approve_permission(user, run_id)
        await wait_status(user, run_id, "completed")
        events = await user.get(f"/runs/{run_id}/events", limit=200)
        previews = [
            e["payload"].get("preview") or ""
            for e in events.json()["events"]
            if e["type"] in ("tool_call.completed", "tool_call.failed")
        ]
        joined = " ".join(previews)
        assert "Sampling not supported" in joined, joined
        # and no elicitation interrupt was ever created for the sampling attempt
        page = await user.get("/interrupts", status="pending")
        assert page.json()["interrupts"] == []
    finally:
        await teardown(app, runtime)


async def test_declining_an_elicitation_settles_the_wait(tmp_path: Path) -> None:
    app, runtime, provider, user = await boot_mcp(tmp_path, requires_approval=False)
    try:
        await served((app, runtime), user, provider)
        thread_id = await new_thread(user)
        provider.queue(
            call_turn("mcp__demo__pick", "{}", call_id="c0"),
            ScriptedTurn.text("understood"),
        )
        posted = await user.post(
            f"/threads/{thread_id}/messages", json={"content": "go"}
        )
        run_id = posted.json()["run_id"]
        await _approve_permission(user, run_id)

        elicit = await pending_interrupt(user)
        answered = await user.post(
            f"/interrupts/{elicit['id']}/resolve",
            json={"response": {"action": "decline"}},
        )
        assert answered.status_code == 200, answered.text

        await wait_status(user, run_id, "completed")
        events = await user.get(f"/runs/{run_id}/events", limit=200)
        previews = [
            e["payload"].get("preview") or ""
            for e in events.json()["events"]
            if e["type"] == "tool_call.completed"
        ]
        assert any("action:decline" in p for p in previews), previews
    finally:
        await teardown(app, runtime)
