"""Unit tests for ``app.tools.builtin.task`` — the declaration and the answer text (T10.2).

Split the way M8/M9 split their tool suites: this file owns the **contract of the tool**
(args shape, spec flags, the seam's failure taxonomy, and what the model is handed back), and
``test_agent_spawn.py`` owns the **behaviour of the derivation** (rows, budgets, narrowing,
cancellation). The two are joined by :class:`app.tools.builtin.task.TaskChannel`, and testing
the halves separately is what lets the seam value be exercised for every ending without
booting a database for each one.

Why the shape assertions are here at all: a builtin's spec is the model's instruction sheet
and the permission engine's input at once, so a flag flipped by accident (``read_only`` on a
delegation, say) is a security change that reads as a typo in a diff. The pins below are the
"this was decided" half of that.
"""

from __future__ import annotations

from pathlib import Path as LibPath
from typing import Any

import pytest
from pydantic import ValidationError
from tool_helpers import make_snapshot, tools_config

from app.core.clock import FakeClock
from app.core.principal import Principal
from app.tools.base import (
    TOOL_FAILURE_CODES,
    ToolContext,
    ToolContractError,
    ToolLimits,
    ToolResult,
)
from app.tools.builtin.task import (
    MAX_TASK_PROMPT_CHARS,
    TASK_TOOL_SPECS,
    TaskArgs,
    TaskChannel,
    TaskReport,
    render_task_report,
    run_task,
    task_channel,
)
from app.tools.registry import ToolRegistry
from app.workspace.paths import WorkspacePaths

pytestmark = pytest.mark.anyio

TASK = TASK_TOOL_SPECS[0]


class FakeChannel:
    """A channel that hands back one prepared report, and remembers what it was asked."""

    def __init__(self, report: TaskReport) -> None:
        self.report = report
        self.calls: list[dict[str, Any]] = []

    async def run(self, *, ctx: ToolContext, agent: str, prompt: str) -> TaskReport:
        self.calls.append({"agent": agent, "prompt": prompt, "ctx": ctx})
        return self.report


class NoRunMethod:
    """Half-wired: the assembly passed something that is not a channel at all."""


def context(channel: object | None = None) -> ToolContext:
    return ToolContext(
        principal=Principal("u1"),
        thread_id="t1",
        run_id="r1",
        call_id="c1",
        # A real WorkspacePaths (its own guard rejects a hand-written string), unused here
        # beyond satisfying the type: ``task`` never touches the workspace itself.
        workspace=WorkspacePaths(user_id="u1", root=LibPath("/tmp/vanilla-test-ws")),
        limits=ToolLimits(timeout_s=60.0, max_result_bytes=65536),
        snapshot=make_snapshot(),
        clock=FakeClock(),
        subagents=channel,
    )


# ---------------------------------------------------------------------------
# A. the declaration
# ---------------------------------------------------------------------------


def test_spec_shape_is_the_delegation_decision() -> None:
    assert TASK.name == "task"
    assert TASK.namespace.value == "builtin"
    # ``agent`` is the kind the permission table reasons about: not in plan's exemption list
    # (``_PLAN_OK_KINDS``), so a plan-mode run cannot delegate its way out of the floor.
    assert TASK.kind.value == "agent"
    # A subagent spends money and may write, so it is not read_only — which is what makes the
    # engine ask a person in default mode rather than wave the call through.
    assert TASK.read_only is False
    # …and not ``destructive`` either: it deletes nothing of its own accord, and claiming that
    # would keep ``acceptEdits`` from ever pre-approving a rule the operator wrote for it.
    assert TASK.destructive is False
    assert TASK.concurrency_safe is True, "fan-out is the point of a subagent"
    assert TASK.self_bounded is True, (
        "the child's own budget bounds the wait, not tools.yaml"
    )
    assert TASK.handler is not None


def test_description_and_schema_fit_the_per_request_budget() -> None:
    """Both are re-sent on every turn of every run that has the tool."""
    from app.tools.registry import TOOL_DESCRIPTION_MAX_CHARS

    assert len(TASK.description) < TOOL_DESCRIPTION_MAX_CHARS
    assert "task" in str(TASK.input_schema)
    assert TASK.input_schema["additionalProperties"] is False
    assert set(TASK.input_schema["properties"]) == {"agent", "prompt"}
    assert sorted(TASK.input_schema["required"]) == ["agent", "prompt"]


def test_permission_target_is_the_agent_name() -> None:
    """So a rule can read ``task(reader)`` — the ``skill_load`` grammar.

    The brief is never the target: it is a sentence a model writes differently every turn, and
    a pattern that quoted it would be a rule nobody could write down.
    """
    assert TASK.target_for({"agent": "reader", "prompt": "x"}) == "reader"
    assert TASK.target_for({"agent": "  ", "prompt": "x"}) is None
    assert TASK.target_for({}) is None


# ---------------------------------------------------------------------------
# B. the arguments
# ---------------------------------------------------------------------------


def test_args_model_rejects_shapes_the_channel_cannot_use() -> None:
    assert TaskArgs(agent="reader", prompt="do it").model_dump()["agent"] == "reader"
    # stripped on the way in, because a name with padding is the same address
    assert TaskArgs(agent="  reader ", prompt="do it").agent == "reader"
    for kwargs in (
        {"agent": "", "prompt": "do it"},
        {"agent": "reader", "prompt": ""},
        {"agent": "reader", "prompt": "x" * (MAX_TASK_PROMPT_CHARS + 1)},
        {"agent": "reader", "prompt": "x", "model": "gpt"},  # extra="forbid"
    ):
        with pytest.raises(ValidationError):
            TaskArgs(**kwargs)


def test_registry_validates_the_args_end_to_end() -> None:
    """The wire schema and the validator agree, which is the single-truth rule (T6.1)."""
    snapshot = make_snapshot(tools=tools_config({"tools": {"task": {"enabled": True}}}))
    registry = ToolRegistry.build(snapshot, [TASK])
    ok = registry.validate_args("task", '{"agent": "reader", "prompt": "look"}')
    assert ok.ok, ok.message
    bad = registry.validate_args("task", '{"agent": "reader"}')
    assert not bad.ok and bad.code == "args_invalid"
    # A name the generation disables is a refusal the model reads as "not available", and it
    # arrives from the registry rather than from the handler — T10.2's ``enabled`` bit is real.
    off = ToolRegistry.build(
        make_snapshot(tools=tools_config({"tools": {"task": {"enabled": False}}})),
        [TASK],
    )
    refused = off.validate_args("task", '{"agent": "reader", "prompt": "look"}')
    assert not refused.ok and refused.code == "disabled_tool"


# ---------------------------------------------------------------------------
# C. the seam value degrades rather than raising
# ---------------------------------------------------------------------------


def test_report_degrades_instead_of_raising() -> None:
    """The channel also builds reports from *rows* (a child whose supervisor stamped it), and a
    value that failed to construct would escape into the dispatcher as a fault. The
    :class:`app.tools.builtin.plan.PlanDecision` precedent, restated for this seam.
    """
    blank = TaskReport(status="completed", agent="reader", text="   ")
    assert blank.status == "failed" and blank.code == "empty_answer"
    negatives = TaskReport(status="failed", agent="reader", turns=-3, total_tokens=-1)
    assert negatives.turns == 0 and negatives.total_tokens == 0
    unnamed = TaskReport(status="refused", agent="   ", text="x")
    assert unnamed.agent == "subagent"


def test_channel_shape_check_separates_deployment_from_bug() -> None:
    assert (
        task_channel(context(None)) is None
    )  # a deployment fact: reported, not raised
    with pytest.raises(ToolContractError) as raised:
        task_channel(context(NoRunMethod()))
    assert "not a TaskChannel" in str(raised.value)


# ---------------------------------------------------------------------------
# D. every ending reaches the model in words, and the badge in a code
# ---------------------------------------------------------------------------


async def test_unwired_channel_answers_without_inventing_a_child() -> None:
    result = await run_task(context(None), {"agent": "reader", "prompt": "look"})
    assert result.ok is False
    assert "no subagent channel" in result.content
    # The default classification is deliberate: nothing here is a budget refusal, and the
    # taxonomy stays at 22 codes rather than growing one per unwired seam.
    assert result.code == "handler_error"


@pytest.mark.parametrize(
    ("status", "code", "expected_code"),
    [
        ("refused", "depth", "subagent_budget"),
        ("refused", "concurrency", "subagent_budget"),
        ("refused", "unknown_agent", "args_invalid"),
        ("refused", "budget", "subagent_budget"),
        ("refused", "assembly", None),
        # The supervisor refused the child run: our plumbing, not a budget the deployment set
        # and not the model's mistake, so it stays on the default ``handler_error`` badge.
        ("refused", "unwired", None),
        ("refused", "empty_prompt", None),
        ("failed", "provider_error", None),
        ("cancelled", "cancelled", None),
        ("timeout", "spawn_timeout", "timeout"),
        ("unavailable", "no_channel", None),
    ],
)
async def test_failure_codes_map_onto_the_published_taxonomy(
    status: Any, code: str, expected_code: str | None
) -> None:
    """The mapping is the trace's only non-textual answer to "what stopped this", so it is
    asserted cell by cell. ``None`` means the dispatcher's default (``handler_error``) is the
    honest word; a new code is minted only for the class the pipeline genuinely cannot see —
    the budget refusals — and ``timeout``/``args_invalid`` are reused on ``plan.py``'s and
    ``_exec.py``'s precedent respectively.
    """
    channel = FakeChannel(
        TaskReport(status=status, agent="reader", code=code, text="detail")
    )
    result = await run_task(context(channel), {"agent": "reader", "prompt": "look"})
    assert result.ok is (status == "completed")
    assert result.code == expected_code
    if result.code is not None:
        assert result.code in TOOL_FAILURE_CODES


async def test_a_refusal_never_carries_a_run_id_to_the_model() -> None:
    """``run_id`` is metadata, and metadata the trace cannot resolve to a row is a dead link."""
    channel = FakeChannel(
        TaskReport(status="refused", agent="reader", code="depth", text="x")
    )
    result = await run_task(context(channel), {"agent": "reader", "prompt": "look"})
    assert "subagent_run_id" not in result.metadata


async def test_completed_report_returns_the_child_answer_and_its_facts() -> None:
    channel = FakeChannel(
        TaskReport(
            status="completed",
            agent="reader",
            run_id="child-9",
            text="  two hits: a.py:1, b.py:4  ",
            turns=4,
            total_tokens=1200,
        )
    )
    result = await run_task(context(channel), {"agent": "reader", "prompt": "look"})
    assert result.ok is True
    # ``as_text()`` rather than ``content``: the field is ``str | content parts`` by contract,
    # and this tool answers in text, which is what the projection normalises to.
    text = result.as_text()
    assert text.startswith("# subagent reader")
    assert "turns=4" in text and "tokens=1200" in text
    assert "run=child-9" in text
    assert text.rstrip().endswith("a.py:1, b.py:4")
    assert result.metadata["subagent_run_id"] == "child-9"
    assert result.metadata["status"] == "completed"
    # The channel got exactly what the model passed, and the run's identity.
    (call,) = channel.calls
    assert call["agent"] == "reader" and call["prompt"] == "look"


async def test_a_reported_human_wait_reaches_the_dispatcher_metadata() -> None:
    """T10.3: the child's approval time is the parent's *refund*, not its cost.

    ``metadata["waited_ms"]`` is the field :meth:`app.tools.dispatcher._settle` already reads
    for ``ask_user`` (T8.3): it takes the span out of ``duration_ms`` and hands it back as
    :attr:`app.tools.base.ToolOutcome.waited_ms`, which the loop subtracts from the wall clock.
    A subagent parked on an approval is that same span, one level down — without the refund the
    person's reading speed becomes the parent's ``wall_clock_exceeded``.
    """
    channel = FakeChannel(
        TaskReport(
            status="completed",
            agent="reader",
            run_id="child-9",
            text="answer",
            turns=2,
            total_tokens=100,
            waited_ms=42_000,
        )
    )
    result = await run_task(context(channel), {"agent": "reader", "prompt": "look"})
    assert result.ok and result.metadata["waited_ms"] == 42_000


async def test_no_human_time_means_no_refund_key() -> None:
    """The absence is the meaning: ``_human_wait_ms`` reads a missing key as "nothing to give
    back", and an explicit zero would make every delegation's metadata claim a field it has
    nothing to say about."""
    channel = FakeChannel(TaskReport(status="completed", agent="reader", text="answer"))
    result = await run_task(context(channel), {"agent": "reader", "prompt": "look"})
    assert result.ok and "waited_ms" not in result.metadata
    # And a negative number from a report built out of rows degrades rather than refunding
    # budget that was never spent.
    assert (
        TaskReport(status="completed", agent="reader", text="a", waited_ms=-1).waited_ms
        == 0
    )


async def test_the_channel_is_handed_the_call_context() -> None:
    """The seam runs inside the run's task (the HITL channels' contract), so the context that
    reaches it is the live one — identity, snapshot, clock.
    """
    channel = FakeChannel(TaskReport(status="completed", agent="reader", text="ok"))
    ctx = context(channel)
    await run_task(ctx, {"agent": "reader", "prompt": "look"})
    assert channel.calls[0]["ctx"] is ctx


# ---------------------------------------------------------------------------
# E. the renderings, one per case that a model has to act on
# ---------------------------------------------------------------------------


def test_render_unknown_agent_names_the_alternatives() -> None:
    text = render_task_report(
        TaskReport(
            status="refused",
            agent="summaris",
            code="unknown_agent",
            text="Defined here: reader. Use one of those names exactly.",
        )
    )
    assert "no subagent named 'summaris'" in text
    assert "reader" in text


def test_render_budget_refusals_say_which_knob_it_was() -> None:
    depth = render_task_report(
        TaskReport(
            status="refused",
            agent="reader",
            code="depth",
            text="a run at nesting level 2 may not delegate again; the limit is 2 levels "
            "below the user's run",
        )
    )
    assert "nesting level 2" in depth and "2 levels below the user" in depth
    busy = render_task_report(
        TaskReport(status="refused", agent="reader", code="concurrency", text="4")
    )
    assert "4 subagents in flight" in busy
    assert "narrow" in busy


def test_render_failure_hands_back_the_partial_answer() -> None:
    """A subagent that found things before it died is not the same fact as one that never got
    anywhere, and the parent's only clue is the text."""
    text = render_task_report(
        TaskReport(
            status="failed",
            agent="reader",
            run_id="child-1",
            code="max_turns_exceeded",
            text="grep hit a.py:12 but I ran out of turns",
            turns=10,
        )
    )
    assert "failed (max_turns_exceeded)" in text
    assert "a.py:12" in text
    assert "turns=10" in text
    timeout = render_task_report(
        TaskReport(status="timeout", agent="reader", limit_s=300.0, run_id="c")
    )
    assert "timed out" in timeout and "limit=300s" in timeout
    cancelled = render_task_report(
        TaskReport(status="cancelled", agent="reader", run_id="c")
    )
    assert "never having completed" in cancelled


def test_the_first_line_is_the_frontend_nesting_contract() -> None:
    """`web/src/lib/transcript.ts` places a child run's rows under its parent's `task`
    card by reading ONLY this line: `# subagent <name> (…, run=<child_id>)`.

    Not a style preference — the message rows are the durable lineage source (event rows
    are subject to T13.5's retention trim), and the child's report below the header is
    untrusted model prose the parser must never reach. Every status that produced a child
    run must therefore carry the header and its `run=` on line one; the no-child paths
    (refused/unavailable) must NOT carry one, or the frontend would nest rows that do not
    exist. Renaming the sentence after the dash is free; moving or rewording the header is
    a wire change with this test as its door.
    """
    with_run = [
        TaskReport(status="completed", agent="worker", run_id="r-1", text="done"),
        TaskReport(status="failed", agent="worker", run_id="r-2", code="boom"),
        TaskReport(status="timeout", agent="worker", run_id="r-3"),
        TaskReport(status="cancelled", agent="worker", run_id="r-4"),
    ]
    for report in with_run:
        first = render_task_report(report).split("\n", 1)[0]
        assert first.startswith("# subagent worker ("), first
        assert f"run={report.run_id}" in first, first

    without_run = [
        TaskReport(status="refused", agent="worker", code="depth"),
        TaskReport(status="unavailable", agent="worker"),
    ]
    for report in without_run:
        first = render_task_report(report).split("\n", 1)[0]
        assert not first.startswith("# subagent"), first
        assert "run=" not in first, first


def test_render_supervisor_refusal_does_not_blame_the_definition() -> None:
    """A run the supervisor refused is neither a budget nor a bad name, and its sentence must
    not send the model to fix either one."""
    text = render_task_report(
        TaskReport(
            status="refused",
            agent="reader",
            code="unwired",
            text="the subagent run could not be supervised",
        )
    )
    assert text == (
        "task was not run: the subagent run could not be supervised in this build, "
        "so nothing was delegated. Do the work with your own tools."
    )


def test_render_unavailable_tells_the_model_to_do_it_alone() -> None:
    text = render_task_report(TaskReport(status="unavailable", agent="reader"))
    assert "Do the work with your own tools" in text


def test_no_rendering_invents_a_retry_instruction() -> None:
    """The refusal texts name what to change; they never tell the model to call again —
    spending the run's turns on the tool's opinion is not this layer's call.
    """
    for report in (
        TaskReport(status="refused", agent="reader", code="concurrency", text="4"),
        TaskReport(status="failed", agent="reader", code="provider_error"),
        TaskReport(status="timeout", agent="reader"),
    ):
        assert "try again" not in render_task_report(report).lower()


def test_tool_module_exports_the_channel_protocol() -> None:
    # ``app.tools.dispatcher`` re-exports TaskChannel; the protocol must stay structural
    # (no import of the runtime), which is what keeps the tools layer guard-clean.
    assert hasattr(TaskChannel, "run")
    from app.tools.dispatcher import TaskChannel as ReExported

    assert ReExported is TaskChannel


def test_result_built_by_the_module_is_a_valid_tool_result() -> None:
    """Belt for the contract :class:`ToolResult` enforces: a refusal the dispatcher would
    reject at construction would surface as a run failure instead of a tool result.
    """
    for report in (
        TaskReport(status="completed", agent="reader", text="x"),
        TaskReport(status="failed", agent="reader", text="y"),
    ):
        result = ToolResult(
            ok=report.status == "completed",
            content=render_task_report(report),
            code=None if report.status == "completed" else "handler_error",
        )
        assert result.as_text().strip()
