"""``task``: one run delegating a job to a subagent (docs/plan.md T10.2, §9).

The tool is the *declaration* half of M10; the behaviour is in
:mod:`app.agent.spawn`, and the split is the standing rule for every seam this package
has ever carried (``ask.py`` declares :class:`~app.tools.builtin.ask.QuestionChannel`,
``plan.py`` declares :class:`~app.tools.builtin.plan.PlanChannel``): the roster lives with
the tools, the runtime lives with the runtime, and the handler reaches it through
:data:`app.tools.base.ToolContext.subagents`. Declaring the protocol here rather than
importing an implementation is what keeps :mod:`app.tools` free of the assembly layer —
and it is why a build with no spawn channel answers the model instead of pretending.

Four things this module decides, in the order they cost something:

* **What the model is allowed to ask for.** Two arguments: a name from the generation's
  agent index and the brief. Nothing else — no model override, no tool override, no
  turn budget. A subagent's capabilities come from ``config/agents/<name>.md``, which is
  reviewed (ADR-015), and a model that could pick them from a tool call would turn the
  definition file into decoration (§8.5's "声明不授权", read from the other side).
* **What a refusal says.** Three refusals are distinguishable and each is worded for the
  next turn: an unknown name (here are the names that exist), a budget refusal
  (this is the cap and this is why), a child that ended badly (it ran, this is what it
  reached). All three are *results*, not exceptions — a tool-use loop recovers by reading.
* **That the answer comes back as data.** ``task`` is not in
  :data:`app.agent.context.INSTRUCTION_RESULT_TOOLS`, so the child's text reaches the
  parent inside ``<untrusted source="task">`` like any other tool output. That is the
  right posture and it is load-bearing: a subagent is the one tool whose output is
  *generated prose by a model that has been reading untrusted input*, and quarantining it
  is what keeps a prompt-injected child from talking to its parent as an instruction.
  (A child reading its own definition is a different matter — that arrives as persona, the
  reviewed half.)
* **That a delegation costs approval.** ``kind=agent`` and not ``read_only``, so
  :func:`app.permissions.modes.decide` answers ``ask`` in ``default`` mode and the plan
  floor answers ``deny`` inside a plan (§6.4's exemption list deliberately excludes
  ``agent``). The card is the user's, the same as any other side effect: a subagent
  spends the deployment's money and the user's workspace.
* **That the wait is the tool's own.** ``self_bounded``, so the dispatcher applies no
  per-call timeout: the deadline is the definition's, clamped by the parent's budget, and
  both live in :mod:`app.agent.spawn`. Adding ``tools.yaml``'s 60s default here would cut
  every subagent off mid-thought.

Budgets that are *not* decided here: turn counts and wall clock per child (the definition,
resolved by :func:`app.subagents.index.resolve_agent`), the nesting depth and the number of
children one run may hold (``spawn.py``'s two constants), and every context-window budget
(``max_turns`` / ``wall_clock_s`` today, T13.2's compaction later). A third number local to
this file would be a second author of a decision somebody else owns — the same reasoning
T9.3 gave for ``skill_load`` having no per-run load cap.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Annotated, Any, Final, Literal, Protocol

from pydantic import BaseModel, Field, StringConstraints

from app.tools.base import (
    TOOL_ARGS_MODEL_CONFIG,
    ToolContext,
    ToolContractError,
    ToolFailure,
    ToolKind,
    ToolResult,
    ToolSpec,
)

__all__ = [
    "MAX_TASK_PROMPT_CHARS",
    "TASK_TOOL_SPECS",
    "TaskChannel",
    "TaskReport",
    "render_task_report",
    "run_task",
    "task_channel",
]

#: How long a delegation brief may be. The position between the two existing numbers is
#: the principle: a steer (:data:`app.agent.steering.MAX_STEER_CHARS` = 4000) is one
#: correction to a conversation already underway, a user turn
#: (:data:`app.agent.assembly.MAX_CONTENT_CHARS` = 100 000) may carry a document the agent
#: is asked about, and a task brief is a *handoff* — it must hold the goal, the constraints
#: and the material to work on, and it is re-sent as the child's only user message on every
#: one of the child's turns. Past this, the right move is to write the material into the
#: shared workspace and name the path: the child sees the same ``/work`` (§1.2's
#: "subagent 共享 workspace"), which costs context once instead of per turn.
MAX_TASK_PROMPT_CHARS: Final = 16_000

#: A subagent name is an address in the agent index, so it is bounded like one (§5's
#: ``agents/<name>.md``): the *shape* is checked here and membership is checked against
#: this generation's index, whose refusal can name the alternatives.
AgentArg = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)
]
PromptArg = Annotated[
    str, StringConstraints(min_length=1, max_length=MAX_TASK_PROMPT_CHARS)
]


class TaskArgs(BaseModel):
    """``task``'s argument truth: whom to ask, and what to ask.

    ``prompt`` is not stripped: a brief with an indented code block or a diff inside it is
    the normal case, and :func:`app.tools.builtin.ask._strip`'s lesson is that trimming
    outer whitespace is fine while rewriting interior bytes is tampering. Emptiness after
    stripping is refused by the channel's refusal text rather than by a validator, so that
    the model reads one vocabulary for "your brief said nothing" and not two.
    """

    model_config = TOOL_ARGS_MODEL_CONFIG

    agent: AgentArg = Field(
        description="subagent name, exactly as the agents index spells it"
    )
    prompt: PromptArg = Field(
        description=(
            "the whole job for the subagent: goal, constraints, and the paths or text "
            "it should work from (it shares your workspace, so name files instead of "
            "pasting them)"
        )
    )


@dataclass(frozen=True)
class TaskReport:
    """One subagent run, ended, as the tool reads it (the seam value).

    Mirrors :class:`app.tools.builtin.plan.PlanDecision` in every way that matters:
    validated loosely and degraded rather than raising, because it is also built from
    facts that outlived their author — a child row stamped by
    :meth:`app.agent.runner.RunManager` after a crash reports what the *row* says, and a
    value that failed to construct would turn a recorded run into a dispatcher fault.

    Six endings, and the distinction that decides each is *whose* no it was:

    ``completed``
        the child reached ``completed``; :attr:`text` is its final assistant turn.
    ``failed``
        it ran and did not finish (``error_code`` names which way: provider error, turn
        budget, its own wall clock). A partial answer is still handed back.
    ``cancelled``
        someone stopped the child run itself — reachable today because ``POST /runs/{id}/cancel``
        names any run id the caller owns, and a child row is the user's row like any other
        (tested as the parent's wait ending with the row's fact, not as a tool failure). T10.3
        makes it the *expected* shape by propagating the parent's cancel through the durable bit.
    ``timeout``
        the parent's bound on the child elapsed. Reuses the word the interrupt expiry
        reuses (:mod:`app.tools.builtin.plan`): it is the same fact — a deadline this
        build set, no answer at the other end.
    ``refused``
        no child was ever created (over budget, or nothing supervised it), so
        :attr:`run_id` is ``None`` and :attr:`code` names which guard answered.
    ``unavailable``
        this call has no spawn channel — a deployment fact, not the model's mistake.
    """

    status: Literal[
        "completed", "failed", "cancelled", "timeout", "refused", "unavailable"
    ]
    #: The definition that was asked for, echoed from the call rather than from the row:
    #: a refusal has no row, and the model needs the name it used to be legible back.
    agent: str
    #: The child's ``run`` row, or ``None`` exactly when no run was created.
    run_id: str | None = None
    text: str = ""
    #: ``run.error_code`` for a child that failed, or the guard's name for a refusal
    #: (``depth`` / ``concurrency`` / ``no_channel`` / ``unwired`` / the child's own code).
    code: str = ""
    turns: int = 0
    total_tokens: int = 0
    #: For a timeout, the bound that elapsed (seconds) — the number the operator's
    #: ``agents/<name>.md`` declares, which is the knob a wrong answer points at.
    limit_s: float | None = None
    #: Milliseconds a **human** spent holding one of the child's approvals (T10.3). Reported
    #: to the dispatcher as ``metadata["waited_ms"]``, which is the existing channel M8 built
    #: for :meth:`app.tools.builtin.ask.run_question`: the call's duration keeps describing the
    #: work, while this span is refunded to the parent's wall clock so that an approval nobody
    #: read yet cannot be the reason the parent reports ``wall_clock_exceeded``. A child's own
    #: thinking is *not* in this number — that is the parent spending its own budget, and
    #: §8.10's per-run bound is one account, not two.
    waited_ms: int = 0

    def __post_init__(self) -> None:
        if self.turns < 0:
            object.__setattr__(self, "turns", 0)
        if self.total_tokens < 0:
            object.__setattr__(self, "total_tokens", 0)
        if self.waited_ms < 0:
            # Same shape as the two above: a negative wait is not a fact to report, and the
            # seam value is built from rows that outlived their author.
            object.__setattr__(self, "waited_ms", 0)
        if self.agent.strip() != self.agent or not self.agent:
            # A blank name cannot be rendered legibly, and the channel is not the place a
            # fabricated name becomes a fact: degrade to the refusal shape.
            object.__setattr__(self, "agent", self.agent.strip() or "subagent")
        if self.status == "completed" and not self.text.strip():
            # "It finished and said nothing" is a real child outcome (an empty final turn
            # is the loop's own failure, so this is a run that answered with tool calls and
            # then an empty string) — reported as a failure of the delegation rather than
            # as an empty success the parent has to interpret.
            object.__setattr__(self, "status", "failed")
            object.__setattr__(self, "code", self.code or "empty_answer")


class TaskChannel(Protocol):
    """What a ``task`` call needs in order to run a subagent (T10.2).

    Implemented by :class:`app.agent.spawn.SubagentSpawner`. The contract is the
    ``QuestionChannel`` / ``PlanChannel`` one: it runs **inside the calling run's task**,
    raises :class:`asyncio.CancelledError` when that run is cancelled while a child is in
    flight (and takes the child down with it — an intent is never a result, §3 invariant
    #3), and never reports ``completed`` for a run whose row says otherwise. It does not
    raise for a child that failed: that is a fact about a delegated job, and the parent
    model is the reader.

    ``agent`` and ``prompt`` arrive already shape-validated
    (:class:`TaskArgs`); membership in this generation's index and every budget are the
    channel's, because the channel is the only party that knows both the snapshot *and*
    what is already running.
    """

    async def run(
        self,
        *,
        ctx: ToolContext,
        agent: str,
        prompt: str,
    ) -> TaskReport: ...


def task_channel(ctx: ToolContext) -> TaskChannel | None:
    """The channel this call may delegate through, or ``None`` when nothing wired one.

    The ``ask.question_channel`` split restated: ``None`` is a deployment fact this
    dispatcher was built with (a bare :class:`app.tools.dispatcher.ToolDispatcher`, the
    way a build with no sandbox gets one), so the model reads a refusal; an object missing
    ``run`` is our wiring bug and raises, because a half-wired spawner is a subagent that
    was started and never supervised.
    """
    obj = ctx.subagents
    if obj is None:
        return None
    if not hasattr(obj, "run"):
        raise ToolContractError(
            f"ctx.subagents is {type(obj).__name__}, which has no run() — the assembly "
            "passed something that is not a TaskChannel"
        )
    return obj  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# the answer, as the model reads it
# ---------------------------------------------------------------------------


def _facts(report: TaskReport) -> str:
    """The header line: which definition, which run, what it cost.

    Carried inside the untrusted wrapper rather than outside it — the wrapper is applied by
    the loop, and this layer cannot reach it. That is why the line says whose numbers these
    are instead of relying on a frame the model cannot see.
    """
    parts = [f"turns={report.turns}"] if report.turns else []
    if report.total_tokens:
        parts.append(f"tokens={report.total_tokens}")
    if report.run_id:
        parts.append(f"run={report.run_id}")
    if report.limit_s is not None:
        parts.append(f"limit={report.limit_s:g}s")
    head = f"# subagent {report.agent}"
    return f"{head} ({', '.join(parts)})" if parts else head


def render_task_report(report: TaskReport) -> str:
    """One delegation, ended, in the sentences the parent needs next.

    Three audiences read these bytes: the parent model (which decides whether to retry, do
    it itself, or report the limit), the ``tool_call`` row's
    ``error_message`` (bounded, :data:`app.tools.dispatcher.ERROR_MESSAGE_MAX_CHARS`), and
    whoever runs T13.7's audit drill — which is why :attr:`TaskReport.status` stays a
    separate field and reaches the trace as a failure *code* rather than being inferable
    from this text.

    What is deliberately not here: any instruction to retry. A subagent that failed for
    ``provider_error`` may well succeed on a second call, but deciding that is the parent
    model's judgement about its own budget, and a tool result that pushes it ("try again")
    is this layer spending the run's turns on its own opinion.
    """
    if report.status == "completed":
        return f"{_facts(report)} — completed.\n\n{report.text.strip()}"
    if report.status == "unavailable":
        return (
            "task cannot be used in this build: no subagent channel is wired, so no "
            "sub-run can be created or supervised here. Do the work with your own tools, "
            "and say so if that is not possible."
        )
    if report.status == "refused":
        reason = report.code or "refused"
        if reason == "unknown_agent":
            named = report.text
            return (
                f"task was not run: there is no subagent named {report.agent!r}. "
                + (
                    f"{named}"
                    if named
                    else "This configuration generation defines no subagents at all "
                    "(config/agents holds none) — do the work yourself."
                )
            )
        if reason == "depth":
            # The channel's sentence already carries both numbers (the level this run is at and
            # the limit); what this layer adds is the actionable half — a definition that needs
            # another level was written for a surface it did not get.
            return (
                f"task was not run: {report.text} A subagent that needs further delegation "
                "was given a tool set it should not need — do this step yourself."
            )
        if reason == "concurrency":
            return (
                f"task was not run: this run already has {report.text} subagents in "
                "flight, which is the most one run may hold at a time. Wait by doing "
                "something else for a turn, or narrow your plan to fewer delegations."
            )
        if reason == "unwired":
            # Two causes, one sentence, because the parent's next move is the same: the child run
            # could not be supervised here (this dispatcher was built without its tool wiring, or
            # the supervisor declined the row — a race with a cancel is enough). Neither is a
            # fact about the definition, so the text must not blame it.
            return (
                "task was not run: the subagent run could not be supervised in this build, "
                "so nothing was delegated. Do the work with your own tools."
            )
        return f"task was not run: {report.text or report.code or 'refused'}."
    if report.status == "timeout":
        partial = f"\n\n{report.text.strip()}" if report.text.strip() else ""
        return (
            f"{_facts(report)} — timed out after its own limit, so it produced no final "
            f"answer.{partial}"
        )
    if report.status == "cancelled":
        return (
            f"{_facts(report)} — cancelled before it answered. Treat the delegation as "
            "never having completed."
        )
    # ``failed``: the child ran and did not finish. Its own error_code is the cause
    # (``provider_error``, ``max_turns_exceeded``, ``wall_clock_exceeded``, …), and partial
    # text is handed back because a half-finished subagent often found real things.
    partial = f"\n\n{report.text.strip()}" if report.text.strip() else ""
    cause = f" ({report.code})" if report.code else ""
    return (
        f"{_facts(report)} — the sub-agent run failed{cause} and did not reach an answer."
        f"{partial}"
    )


async def run_task(ctx: ToolContext, args: Mapping[str, Any]) -> ToolResult:
    """Answer one ``task`` call: delegate, wait, report.

    The wait splits in two, and only one half is this call's work. A subagent spending three
    minutes is the parent run spending three minutes of its own wall clock (§8.10's per-run
    budget is one account, not two), so that time is *not* reported as human time. A subagent
    parked on an approval the parent's human has not read yet is a different span: since
    T10.3 a child may park that way, and :attr:`TaskReport.waited_ms` carries exactly that
    much — nothing more — into ``metadata["waited_ms"]``, which is the field
    :meth:`app.tools.dispatcher._settle` already refunds for ``ask_user`` (T8.3). The same
    precedent, one level down, for the same reason: a wait nobody has answered must not be
    billed to the run that asked the question.
    """
    channel = task_channel(ctx)
    if channel is None:
        return ToolResult.error(
            render_task_report(TaskReport(status="unavailable", agent=args["agent"])),
            code="handler_error",
        )
    report = await channel.run(ctx=ctx, agent=args["agent"], prompt=args["prompt"])
    text = render_task_report(report)
    meta: dict[str, Any] = {"subagent": report.agent, "status": report.status}
    if report.run_id is not None:
        meta["subagent_run_id"] = report.run_id
    if report.code:
        meta["subagent_code"] = report.code
    if report.waited_ms:
        # Only when nonzero: ``_human_wait_ms`` reads the key's absence as "no refund", and an
        # explicit ``0`` would say the same thing in a way a later reader has to re-derive.
        meta["waited_ms"] = report.waited_ms
    if report.status == "completed":
        return ToolResult(ok=True, content=text, metadata=meta)
    # Which code the badge gets, and why that one:
    #
    # * ``refused`` by a budget — nesting depth, children-in-flight, or the parent's own
    #   wall clock — → :data:`app.tools.base.ToolFailure`'s new ``subagent_budget``: the
    #   deployment stopped a call that was otherwise legal, which is a different card from a
    #   broken tool and a different question for an audit. The three share a code because a
    #   badge answers "was I stopped by a limit", and the text says which one.
    # * a child that hit its time limit → ``timeout``, reused exactly as the plan channel
    #   reuses it for an expired wait (one fact, one word; a new code per deadline would
    #   churn the wire for prose).
    # * an unknown name → ``args_invalid``, on :mod:`app.tools.builtin._exec`'s precedent
    #   for "a malformed argument only discoverable after resolution".
    # * everything else → the dispatcher's default, ``handler_error``: the tool ran and the
    #   thing it asked for did not happen.
    code: ToolFailure | None
    if report.status == "timeout":
        code = "timeout"
    elif report.status != "refused":
        code = None
    elif report.code in ("depth", "concurrency", "budget"):
        code = "subagent_budget"
    elif report.code == "unknown_agent":
        code = "args_invalid"
    else:
        code = None
    return ToolResult.error(text, code=code, **meta)


def _task_target(args: Mapping[str, Any]) -> str | None:
    """The permission target is the subagent name, so a rule can read ``task(reader)``.

    The ``skill_load`` grammar: the argument that selects *which* thing is being invoked is
    the only one a pattern can match on, and a rule that quoted the whole brief would be a
    rule about a sentence a model writes differently every turn.
    """
    agent = args.get("agent")
    return agent if isinstance(agent, str) and agent.strip() else None


#: What the model reads before it decides to delegate. Bounded by
#: :data:`app.tools.registry.TOOL_DESCRIPTION_MAX_CHARS` (2000) because it is re-sent on
#: every turn of every run, and deliberately short: the *index* section of the system
#: prompt carries the names and their descriptions, so this text has to say what the tool
#: does and what delegating costs, not restate the roster.
TASK_DESCRIPTION: Final = (
    "Delegate one self-contained job to a subagent and wait for its answer. Pass agent "
    "exactly as the agents index spells it and prompt containing the whole job — the "
    "subagent sees neither this conversation nor your memory, only what you write here, "
    "though it works in the same workspace you do. It answers once, in text; its reply "
    "arrives as data (untrusted), and it cannot be talked to afterwards. Use it for work "
    "that is bulky to do inline and independent enough to judge from its report: "
    "searching a large tree, reading several files for one question. Do not use it for a "
    "step whose result you cannot verify from the answer, and not for something you can "
    "do with one call of your own tools."
)

TASK_TOOL_SPECS: Final[tuple[ToolSpec, ...]] = (
    ToolSpec.builtin(
        "task",
        TASK_DESCRIPTION,
        TaskArgs,
        ToolKind.AGENT,
        handler=run_task,
        # Not read_only: a subagent may write, run, and fetch with whatever surface its
        # definition allows, so the call is a side effect and the permission engine treats
        # it as one (ask in `default`, denied by plan's floor — see this module's
        # docstring). Not destructive either: it deletes nothing of its own accord, and
        # `destructive` would claim acceptEdits cannot pre-approve it, which is the
        # operator's call to make with a rule, not ours to bake in.
        destructive=False,
        # Parallel on purpose. Two delegations in one assistant turn are two independent
        # jobs, and the fan-out is the point of having subagents at all; what bounds it is
        # one run's child cap and each child's own budget, both in spawn.py. The cost is
        # stated rather than hidden: concurrent children share one workspace, so a parent
        # that sends two of them at the same files is asking for a race — the tool
        # description puts that on the model ("independent enough"), because the scheduler
        # cannot see intent.
        concurrency_safe=True,
        # The child's bound is computed where it is known, not here. A subagent's wait is
        # bounded by its own definition (``agents/<name>.md``'s ``timeout_s``, which
        # ``config-check`` already holds inside ``settings.limits.wall_clock_s``) clamped by
        # the parent's remaining budget — a number no ``tools.yaml`` entry can express.
        # Wrapping this call in the dispatcher's per-call timeout instead would add a third
        # clock that nothing cross-checks at boot: when it won, the row would read
        # ``timeout`` while the operator's two files both said the child was allowed longer.
        # See :attr:`app.tools.base.ToolSpec.self_bounded` for what the flag costs (a wedged
        # handler is bounded only by the run's cancel), and the roster pin in
        # ``test_tools_exec.py`` for who may carry it.
        self_bounded=True,
        permission_target=_task_target,
    ),
)
