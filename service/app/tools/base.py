"""What a tool is, declared once (docs/plan.md T6.1; §4 ``app/tools/base.py``).

This module holds the *contract*, and no policy: the enabled bits, the
timeout/size clamps and the namespace rules all live in
:mod:`app.tools.registry`, because those are facts about a *config generation*
rather than about a tool. Splitting the two is what keeps a tool implementation
(T6.5–T6.7) honest: a spec says what the tool does and what it needs, and can
neither enable itself nor raise its own ceiling past what the operator
configured.

Two layers of validity, two failure shapes
------------------------------------------
* :class:`ToolSpec` refuses to exist when it is internally incoherent — a bad
  name, an empty description, an ``args_model`` whose JSON Schema cannot be
  derived. Those raise :class:`ToolSpecError` at construction, because a
  half-declared tool is a programming bug and "this spec is broken" has no
  sensible representation as a value its author would handle.
* The registry's findings — disabled here, clamped there, colliding with that
  one over there — are *collected*, per §4's collect-don't-fail-fast contract,
  and reported together (see :meth:`app.tools.registry.ToolRegistry.build`).
  The reason one spec was dropped is rarely the only reason something is wrong.

The single-truth rule for the argument contract
----------------------------------------------
§4 lists both ``input_schema`` (sent to the model) and ``args_model``
(host-side validation). Hand-writing both is two truths that drift: the model is
told ``limit`` is an integer while the host rejects ``"10"``, or a parameter gets
documented that the validator silently drops. So the authority depends on who
owns the tool:

* ``namespace == "builtin"`` — :attr:`ToolSpec.args_model` is the authority and
  the wire schema is *derived* from it by :func:`build_input_schema`. Passing an
  explicit schema to a builtin spec is refused.
* ``namespace in {"mcp", "plugin"}`` — the schema is external truth (ADR-007: it
  arrives from ``tools/list``), so it is declared verbatim and there is no
  ``args_model``: inventing a pydantic model per remote tool would be a second,
  staler copy of the server's own declaration.

Naming follows the provider wire
--------------------------------
Tool names are validated against :data:`app.agent.model.TOOL_NAME_PATTERN`
(``^[a-zA-Z0-9_-]{1,64}$``) instead of a local copy of that regex: it is the
constraint the gateway enforces with a 400, and a ``stream()`` failing mid-run is
exactly the failure this layer exists to make impossible at build time. The same
module owns the ``mcp__<server>__<tool>`` grammar (ADR-007) for the same reason —
:mod:`app.agent.context` gates those names defensively and must not import this
package to do it — and this module re-exports both.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Final, Literal, Protocol, get_args, runtime_checkable

from pydantic import BaseModel, ConfigDict, ValidationError

from app.agent.model import (
    MCP_TOOL_PREFIX,
    TOOL_NAME_PATTERN,
    ModelToolCall,
    mcp_server_of,
)
from app.config.snapshot import ConfigSnapshot
from app.core.clock import Clock
from app.core.principal import Principal
from app.workspace.paths import WorkspacePaths

__all__ = [
    "ARGS_ERROR_MAX_CHARS",
    "ARGS_ERROR_MAX_ITEMS",
    "MCP_TOOL_PREFIX",
    "TOOL_ARGS_MODEL_CONFIG",
    "TOOL_CALL_STATUSES",
    "TOOL_FAILURE_CODES",
    "ArgsCode",
    "ArgsOutcome",
    "LookupFailure",
    "PermissionTarget",
    "ToolCallStatus",
    "ToolContext",
    "ToolContractError",
    "ToolFailure",
    "ToolHandler",
    "ToolKind",
    "ToolLimits",
    "ToolNamespace",
    "ToolOutcome",
    "ToolResult",
    "ToolRunner",
    "ToolSpec",
    "ToolSpecError",
    "build_input_schema",
    "check_external_schema",
    "format_validation_error",
    "mcp_server_of",
    "truncate_text",
]


#: Tool names are the provider's constraint, not ours (see module docstring).
_TOOL_NAME_RE: Final = re.compile(TOOL_NAME_PATTERN)

#: The model reads tool *errors*, so a validation message is bounded no matter
#: how many fields were wrong (§8.5: the result text is also re-sent every turn).
ARGS_ERROR_MAX_ITEMS: Final = 8
ARGS_ERROR_MAX_CHARS: Final = 600

#: Args models: unknown keys are rejected (a parameter the model invented must
#: be named, not silently dropped), and instances stay immutable so a handler
#: cannot leak a mutation into the next call.
#:
#: Deliberately NOT ``strict`` (unlike ``app.config.schema.MODEL_CONFIG``):
#: models quote numbers (``"limit": "10"``) far more often than they pick the
#: wrong type on purpose, and refusing that would spend a whole turn on a
#: re-ask. Config values are the opposite case — a typo there is an operator bug
#: worth an error.
TOOL_ARGS_MODEL_CONFIG: Final = ConfigDict(extra="forbid", frozen=True)


class ToolContractError(ValueError):
    """Base for "the tool contract was violated", raised rather than returned.

    Not an :class:`app.core.errors.AppError`: tool failures are facts inside a
    run (they reach the model as a tool result), not HTTP responses, and the
    ``ApiErrorCode`` union T5.3 generates is derived from that registry — adding
    a class there would silently widen the public API surface. Same reasoning as
    ``ModelShapeError`` (T4.1).
    """


class ToolSpecError(ToolContractError):
    """A single declaration is internally incoherent (:class:`ToolSpec`,
    :class:`ToolResult`, :class:`ToolLimits`, :class:`ToolContext`)."""


class ToolNamespace(StrEnum):
    """Who declared the tool — the authority that gates it (§4).

    The value set is the ``tool_call.namespace`` CHECK in
    ``app/db/migrations/0001_init.sql``; a guard case pins the two together so
    neither side can drift into writing a value the schema rejects.
    """

    BUILTIN = "builtin"
    MCP = "mcp"
    PLUGIN = "plugin"


class ToolKind(StrEnum):
    """What a call *does*, for trace rendering and permission defaults (§4).

    Descriptive, not enforced: ``read`` is the kind a plan-mode run may assume
    is side-effect free, and ``tool_call.kind`` stores it as evidence. The
    ``read_only``/``destructive`` booleans are what the permission engine
    (ADR-009) reasons about, which is why both exist.
    """

    READ = "read"
    WRITE = "write"
    EXEC = "exec"
    NETWORK = "network"
    INTERACTIVE = "interactive"
    AGENT = "agent"
    META = "meta"


# ``MCP_TOOL_PREFIX`` / ``mcp_server_of`` (ADR-007's namespaced tool naming) are
# imported below and re-exported here: the grammar is a constraint on a request's
# ``tools`` array, so its home is the wire vocabulary in :mod:`app.agent.model`,
# which both this layer and :mod:`app.agent.context` may read without either
# importing the other.


PermissionTarget = Callable[[Mapping[str, Any]], "str | None"]
ToolHandler = Callable[["ToolContext", Mapping[str, Any]], Awaitable["ToolResult"]]
#: ``handler(ctx, args)`` is spelled out (rather than ``Callable[..., Any]``) so a
#: handler that forgets to be a coroutine function is caught here, not at the
#: first call in production.


@dataclass(frozen=True)
class ToolLimits:
    """The resolved knobs one call runs under (§4: tools.yaml may tighten).

    ``max_args_bytes`` of ``None`` means "no length gate": nothing stops the
    model writing a long argument except a bound the operator chose.
    Tool-specific knobs (``bash.hard_timeout_s``, ``http_fetch.allowed_domains``)
    are deliberately absent: a handler reads those from ``ctx.snapshot`` under
    their own names, which keeps this type closed instead of turning every
    future knob into a field here.
    """

    timeout_s: float
    max_result_bytes: int
    max_args_bytes: int | None = None

    def __post_init__(self) -> None:
        if self.timeout_s <= 0:
            raise ToolSpecError(f"timeout_s must be positive (got {self.timeout_s})")
        if self.max_result_bytes <= 0:
            raise ToolSpecError(
                f"max_result_bytes must be positive (got {self.max_result_bytes})"
            )
        if self.max_args_bytes is not None and self.max_args_bytes <= 0:
            raise ToolSpecError(
                f"max_args_bytes must be positive or None (got {self.max_args_bytes})"
            )


# ---------------------------------------------------------------------------
# The failure taxonomy (T6.8)
# ---------------------------------------------------------------------------

#: The three ways a *name* fails to resolve, spelled once here because two
#: consumers need the same words: :meth:`app.tools.registry.ToolRegistry.validate_args`
#: reports them as an :data:`ArgsCode`, and T6.8's failure taxonomy reports them on
#: an outcome. "The tool is disabled" is one fact, and having ``disabled_tool`` in
#: one list and ``disabled`` in the other is how a UI ends up showing two badges for
#: it.
LookupFailure = Literal["unknown_tool", "disabled_tool", "unimplemented_tool"]

#: How a call ended, using the same four words as ``tool_call.status``
#: (:mod:`app.db.tool_calls`). Not a new vocabulary on purpose: the audit row, the
#: ``tool_call.*`` event payload and the frontend card must answer "how did this
#: call end" with one set of spellings, or a trace shows a denial as a failure in
#: one view and as a denial in another. ``cancelled`` is in the set because the row
#: can hold it (M8's cancel closes a live row) even though the dispatcher
#: re-raises :class:`asyncio.CancelledError` instead of returning an outcome — the
#: loop's cancel path is what stamps it.
#:
#: A guard case pins this equal to ``app.db.tool_calls.TOOL_CALL_TERMINAL``, for the
#: same reason ``ToolKind``/``ToolNamespace`` are pinned to their CHECK columns.
ToolCallStatus = Literal["completed", "failed", "denied", "cancelled"]

#: Why a call did not produce a result the model could use. ``code`` is for the
#: trace, the log and the UI badge; ``content`` stays the model-facing sentence.
#: The split exists because those two audiences need different things: a model
#: recovers by reading an instruction, while an operator answering "which call was
#: stopped, and by what" (T13.7's audit drill) must not have to parse prose — and
#: prose changes whenever someone improves the wording.
#:
#: Grouped by the stage that owns it. The first group deliberately reuses
#: :data:`ArgsCode`'s spellings: "the name is not in the catalog" and "its
#: arguments were refused" are the same fact whether a reader found it in the
#: registry or in the outcome, and inventing ``bad_name`` here would be a second
#: word for one thing.
ToolFailure = Literal[
    # —— 声明/参数阶段（registry；``LookupFailure`` 那三个名字与 ArgsCode 同源）——
    LookupFailure,
    "args_not_json",
    "args_not_object",
    "args_too_large",
    "args_invalid",
    # —— 权限阶段（gate；M7 之前 ``denied`` 只能由测试 gate 产生）——
    "denied",
    "gate_error",
    # —— 接缝缺失（handler 需要的运行期协作者没接上；T8.3 的 ask_user）——
    "hitl_unavailable",
    # —— 派生预算（T10.2 的 ``task``：一次派生本身花得起多少）——
    "subagent_budget",
    # —— 执行阶段（dispatcher 自己的账）——
    "timeout",
    "handler_error",
    "dispatcher_error",
    "not_pending",
    "replayed_call",
    "run_invisible",
    # —— 接缝缺失（loop 合成，见 ``app.agent.loop``）——
    "not_wired",
    "missing_result",
    # —— handler 自己声明的结构性原因（``ToolResult.code``）——
    "sandbox_unavailable",
    "sandbox_capacity",
    "sandbox_daemon",
]

#: The runtime view of :data:`ToolFailure`, derived from it rather than restated: a
#: code the validator accepts but the type does not list (or the reverse) is the
#: kind of drift that only shows up when a real call takes the unlisted branch.
TOOL_FAILURE_CODES: Final[frozenset[str]] = frozenset(get_args(ToolFailure))

#: The terminal statuses, likewise derived from :data:`ToolCallStatus`.
TOOL_CALL_STATUSES: Final[frozenset[str]] = frozenset(get_args(ToolCallStatus))


@dataclass(frozen=True)
class ToolResult:
    """One handler's answer (§4).

    ``content`` is either text or a sequence of provider content parts (the
    attachment shape §7 leaves room for); ``str`` is the overwhelmingly common
    case. Applying ``limits.max_result_bytes`` is the dispatcher's job (T6.2),
    which spills the excess to an ``artifact`` row: truncating is a policy about
    the run's context budget, not a fact about the tool.

    ``artifact_id`` is ``str``, not ``UUID``: ids are TEXT in canonical form
    repo-wide (``db/_common.as_entity_id``; the same call T5.1 made for the
    ``Event`` envelope), so a UUID type would add a parse step and TS sees
    ``string`` either way.
    """

    ok: bool
    content: str | Sequence[Mapping[str, Any]]
    artifact_id: str | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)
    #: Why it failed, when the *handler* is the one who knows (T6.8's failure
    #: taxonomy). Optional and rarely set: the dispatcher classifies every stage
    #: it owns itself (bad args, timeout, denial, its own plumbing), so a handler
    #: only names a cause the pipeline cannot see — the standing example is
    #: "this deployment has no sandbox wired", which reads as a plain
    #: ``ok=False`` otherwise and would be diagnosed as a broken tool.
    #: A code given on a successful result is a contract violation, not a no-op:
    #: ``ok=True`` plus a failure reason is exactly the disagreement a trace
    #: cannot render.
    code: ToolFailure | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.ok, bool):
            raise ToolSpecError(f"ToolResult.ok must be a bool (got {self.ok!r})")
        if self.code is not None and self.code not in TOOL_FAILURE_CODES:
            raise ToolSpecError(
                f"ToolResult.code must be one of the published failure codes "
                f"(got {self.code!r})"
            )
        if self.code is not None and self.ok:
            raise ToolSpecError("ToolResult.code describes a failure; ok=True has none")
        if isinstance(self.content, str):
            if not self.content.strip():
                # A failure the model cannot read is indistinguishable from a
                # tool that did nothing, and the run pays a turn for the guess.
                raise ToolSpecError(
                    "ToolResult.content must be non-empty: every result is shown "
                    "to the model, including a failure's reason"
                )
        elif isinstance(self.content, (bytes, bytearray)) or not isinstance(
            self.content, Sequence
        ):
            raise ToolSpecError(
                "ToolResult.content must be str or a sequence of content parts"
            )
        else:
            parts = list(self.content)
            if not parts:
                raise ToolSpecError("ToolResult.content parts must not be empty")
            for part in parts:
                if not isinstance(part, Mapping):
                    raise ToolSpecError(
                        "each ToolResult content part must be a mapping"
                    )
                ptype = part.get("type")
                if not isinstance(ptype, str) or not ptype.strip():
                    raise ToolSpecError(
                        "each ToolResult content part needs a non-empty 'type'"
                    )
        if self.artifact_id is not None and not self.artifact_id.strip():
            raise ToolSpecError("ToolResult.artifact_id must be non-empty when given")
        if any(not isinstance(key, str) for key in self.metadata):
            raise ToolSpecError("ToolResult.metadata keys must be strings")

    @classmethod
    def text(cls, content: str, **metadata: Any) -> ToolResult:
        """A successful text result (the common case)."""
        return cls(ok=True, content=content, metadata=dict(metadata))

    @classmethod
    def error(
        cls, message: str, *, code: ToolFailure | None = None, **metadata: Any
    ) -> ToolResult:
        """A failed call, explained. ``ok=False`` becomes
        ``tool_call.status='failed'`` plus a ``tool_call.failed`` event (T6.2);
        the message is model-facing, so it names what to do differently.

        ``code`` is optional and only for causes the pipeline cannot see for
        itself (see :data:`ToolFailure`): a tool that refuses because the build
        has no sandbox says so here, so the UI does not render a deployment fact
        as a mysterious tool error.
        """
        return cls(ok=False, content=message, metadata=dict(metadata), code=code)

    def as_text(self) -> str:
        """Flat text for the loop's string-shaped ``ToolOutcome``.

        Non-text parts become a bracketed placeholder naming their type — the
        alternative is dropping them, which would tell the model "nothing" where
        the tool returned a file. T6.8 may instead pass parts through; this is
        the lossy-but-honest fallback.
        """
        if isinstance(self.content, str):
            return self.content
        out: list[str] = []
        for part in self.content:
            if part.get("type") == "text" and isinstance(part.get("text"), str):
                out.append(part["text"])
            else:
                out.append(f"[{part.get('type', 'part')}]")
        return "\n".join(out)


@dataclass(frozen=True)
class ToolContext:
    """Everything a handler may know about the run calling it (§4).

    Identity lives here and nowhere else in the tool layer: ``principal`` is what
    the repositories demand (§8.2's "must pass a principal" shape), and the rest
    locates the ``tool_call`` row the dispatcher is writing. ``snapshot`` is the
    *run's* generation, not the live one — invariant #6 says a tool reading
    ``http_fetch.allowed_domains`` mid-run keeps reading the set it was born
    with, after a SIGHUP too.

    ``sandbox`` is typed ``object`` on purpose: the ``Sandbox`` protocol now
    exists (``app.sandbox.base``, T6.3), but the tools-layer import guard
    forbids ``app.tools -> app.sandbox`` (a tool shelling out on its own
    would bypass the container — see ``test_tools_registry.py``), so the
    edge stays structural. Tools that run in-container (bash/search, T6.6)
    treat it as a ``Sandbox``; ``fs`` tools never touch it, reaching files
    through ``workspace`` host-side per ADR-006. Which object arrives is
    assembly's problem (T6.8).

    ``questions`` follows that precedent exactly (T8.3): it is the HITL
    channel an *interactive* tool parks on, and the tools layer may not name
    :mod:`app.hitl`, so the field is ``object`` and the consumer declares its
    own protocol and shape-checks it (:func:`app.tools.builtin.ask.questions_of`).
    The alternative — closing over the channel when the spec tuple is built —
    does not exist: :data:`app.tools.builtin.BUILTIN_TOOL_SPECS` is a module
    constant shared by every run and generation.

    ``plans`` is the same seam for T8.4's pair (:func:`app.tools.builtin.plan.plan_channel`):
    one channel object serving both directions of the mode switch, because a thread's mode
    is neither a question to answer nor a call to approve — it is the one authorization
    effect the plan tools own, and folding it into ``questions`` would make a plan approval
    a kind of answer.

    ``tool_call_id`` is the audit row the dispatcher registered for this call
    (``None`` when the registration itself was refused, which means the handler
    never runs). It is here rather than derived so an interactive tool can hang
    its interrupt off the row that owns the call — the link a resumed run reads
    back when it adopts an answer that arrived after a restart
    (:meth:`app.db.interrupts.InterruptRepo.latest_for_tool_call`).
    """

    principal: Principal
    thread_id: str
    run_id: str
    call_id: str
    workspace: WorkspacePaths
    limits: ToolLimits
    snapshot: ConfigSnapshot
    clock: Clock
    sandbox: object | None = None
    #: The interrupt-backed HITL channel, for tools whose execution *is* a wait
    #: (``ask_user`` T8.3). ``None`` = this build did not wire one; such a tool
    #: answers with ``hitl_unavailable`` rather than pretending it asked.
    questions: object | None = None
    #: T8.4's mode-switch channel (``enter_plan_mode`` / ``exit_plan_mode``). Same
    #: ``None``-means-deployment-fact reading as ``questions``: a plan tool with no channel
    #: cannot switch anything, and says so instead of reporting a switch it did not make.
    plans: object | None = None
    #: T10.2's spawn channel (``task``): the seam a run delegates through. Same
    #: ``object`` posture as ``sandbox``/``questions``/``plans`` — the protocol is
    #: declared by its consumer (:class:`app.tools.builtin.task.TaskChannel`) because
    #: the implementation needs the run-assembly machinery, and this layer may not
    #: name it. ``None`` means this dispatcher was built outside
    #: :meth:`app.agent.assembly.RunAssembler.submit`'s wiring; ``task`` then answers
    #: with a readable refusal instead of inventing a child run nobody supervises.
    subagents: object | None = None
    #: ``tool_call.id`` of this call's row, or ``None`` before/outside registration.
    tool_call_id: int | None = None

    def __post_init__(self) -> None:
        for name in ("thread_id", "run_id", "call_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ToolSpecError(f"ToolContext.{name} must be a non-empty string")
        if not isinstance(self.limits, ToolLimits):
            raise ToolSpecError("ToolContext.limits must be a ToolLimits")
        if self.tool_call_id is not None and not isinstance(self.tool_call_id, int):
            raise ToolSpecError(
                "ToolContext.tool_call_id must be an int row id or None "
                f"(got {self.tool_call_id!r})"
            )


# ---------------------------------------------------------------------------
# args_model -> wire schema
# ---------------------------------------------------------------------------


def _resolve_ref(ref: str, defs: Mapping[str, Any], stack: tuple[str, ...]) -> Any:
    """Resolve one local ``#/$defs/<name>`` reference, refusing cycles.

    A recursive argument model would inline forever. Nothing is lost: a
    recursive schema is something models reliably mis-serialise, so the honest
    answer is to flatten the tool's arguments at design time.
    """
    if not ref.startswith("#/$defs/"):
        raise ToolSpecError(
            f"unsupported $ref {ref!r}: a tool schema must be self-contained"
        )
    name = ref.removeprefix("#/$defs/")
    if name in stack:
        raise ToolSpecError(
            f"args_model schema is recursive at {name!r} — flatten the arguments"
        )
    target = defs.get(name)
    if not isinstance(target, Mapping):
        raise ToolSpecError(f"args_model schema references unknown {name!r}")
    return _normalise_node(target, defs, (*stack, name))


def _normalise_node(node: Any, defs: Mapping[str, Any], stack: tuple[str, ...]) -> Any:
    """Rebuild a schema node: refs inlined, ``title``/``$defs`` dropped."""
    if isinstance(node, list):
        return [_normalise_node(item, defs, stack) for item in node]
    if not isinstance(node, Mapping):
        return node

    ref = node.get("$ref")
    if isinstance(ref, str):
        # pydantic spells "a model-typed field with a description" two different
        # ways depending on its version: a bare ``$ref`` with sibling keywords
        # (2.14) or a one-branch ``allOf`` carrying them. Both are honored here by
        # merging the siblings over the resolved node: dropping them would delete
        # the only text the model reads about that parameter.
        resolved = _resolve_ref(ref, defs, stack)  # a Mapping, by construction
        siblings = {
            key: _normalise_node(value, defs, stack)
            for key, value in node.items()
            if key not in {"$ref", "title"}
        }
        return {**resolved, **siblings}

    all_of = node.get("allOf")
    if isinstance(all_of, list) and len(all_of) == 1:
        # pydantic's spelling for "a model-typed field with a description".
        merged = _normalise_node(all_of[0], defs, stack)
        if not isinstance(merged, Mapping):
            raise ToolSpecError("allOf must contain an object schema")
        siblings = {k: v for k, v in node.items() if k not in {"allOf", "title"}}
        return {**merged, **siblings}
    if isinstance(all_of, list):
        raise ToolSpecError("allOf with more than one branch is not supported")

    out: dict[str, Any] = {}
    for key, value in node.items():
        if key in {"title", "$defs"}:
            continue
        out[key] = _normalise_node(value, defs, stack)
    return out


def _check_object_shape(schema: dict[str, Any], *, label: str) -> None:
    """The invariants every tool's parameters must satisfy, shared by both
    derivation and declaration.

    ``required`` naming a property that is not declared is the interesting case:
    a schema like that cannot be satisfied, and a remote MCP server may well ship
    one (§8.5 — its declaration is input, not a promise). It is checked here, on
    both paths, rather than only on the derived one.
    """
    if schema.get("type") != "object":
        raise ToolSpecError(
            f"{label} must be an object schema (top-level type is "
            f"{schema.get('type')!r}) — a RootModel or a scalar argument type "
            "cannot be a tool's parameters"
        )
    schema.setdefault("properties", {})
    if not isinstance(schema["properties"], dict):
        raise ToolSpecError(f"{label} 'properties' must be an object")
    required = schema.get("required", [])
    if not isinstance(required, list) or any(not isinstance(r, str) for r in required):
        raise ToolSpecError(f"{label} 'required' must be a list of names")
    unknown = sorted(r for r in required if r not in schema["properties"])
    if unknown:
        raise ToolSpecError(f"{label} requires undeclared properties: {unknown}")


def build_input_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Derive the provider-facing JSON Schema from an ``args_model``.

    Each guarantee is a way a hand-written schema goes wrong:

    * top level is ``{"type": "object"}`` — anything else 400s the entire
      request at the gateway (``ModelTool`` enforces the same rule on the wire
      side, so a derived schema cannot reach it broken);
    * ``additionalProperties: false`` — the model must not be invited to invent
      parameters the validator would then reject with ``extra_forbidden``;
    * no ``$ref``/``$defs``/``title`` survive: the first is a portability hazard
      across gateways, the last is Python class names the model gains nothing by
      reading (and which would echo internal naming into every transcript);
    * the result round-trips through :func:`json.dumps`, so nothing downstream
      chokes on a value the serializer cannot represent.

    The result is plain nested ``dict``/``list`` (not :class:`MappingProxyType`):
    the SDK has to serialize it, and a mappingproxy is not JSON-serializable. It
    is a fresh copy, so mutating the model's own schema output cannot reach an
    already-built registry — but treat it as read-only.
    """
    if not (isinstance(model, type) and issubclass(model, BaseModel)):
        raise ToolSpecError(
            f"args_model must be a pydantic model class (got {model!r})"
        )
    try:
        raw = model.model_json_schema()
    except Exception as exc:  # pragma: no cover - pydantic cannot represent a field
        raise ToolSpecError(f"args_model schema cannot be derived: {exc}") from exc

    defs = raw.get("$defs") or {}
    # A model schema is a mapping, so normalizing one cannot yield anything else.
    schema: dict[str, Any] = _normalise_node(raw, defs, ())
    _check_object_shape(schema, label="args_model schema")
    schema["additionalProperties"] = False
    try:
        json.dumps(schema)
    except (TypeError, ValueError) as exc:
        raise ToolSpecError(
            f"args_model schema is not JSON-serializable: {exc}"
        ) from exc
    return schema


def check_external_schema(schema: Mapping[str, Any]) -> dict[str, Any]:
    """Validate a schema declared by an MCP/plugin tool (no derivation).

    The same shape checks as :func:`build_input_schema` (via
    :func:`_check_object_shape`), for the same reason: a remote server's
    declaration is untrusted input (§8.5) that lands in every request's ``tools``
    array, so "it is an object schema whose ``required`` names declared
    properties" is the floor — an unsatisfiable schema would fail every call to
    that tool with nothing in the error pointing at the real cause.
    ``additionalProperties`` is *not* forced: whether extra keys are meaningful is
    the server's business. Local ``$ref``s are resolved when the document carries
    its own ``$defs`` (the MCP wire format allows it); a reference into a document
    we do not have is refused.
    """
    if not isinstance(schema, Mapping):
        raise ToolSpecError("input_schema must be a mapping")
    try:
        copied = json.loads(json.dumps(dict(schema)))
    except (TypeError, ValueError) as exc:
        raise ToolSpecError(f"input_schema is not JSON-serializable: {exc}") from exc
    # Searched in the serialized document, not as a top-level key: a ref we
    # cannot resolve is exactly the case where it hides inside "properties".
    if "$ref" in json.dumps(copied):
        defs = copied.get("$defs")
        if not isinstance(defs, Mapping):
            raise ToolSpecError(
                "input_schema uses $ref without a self-contained $defs block"
            )
        copied = _normalise_node(copied, defs, ())
    copied.pop("$defs", None)
    _check_object_shape(copied, label="input_schema")
    return copied


# ---------------------------------------------------------------------------
# the spec
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ToolSpec:
    """One tool's declaration (§4). See the module docstring for who owns the
    argument contract: ``args_model`` for builtins, ``input_schema`` for the
    rest.

    ``timeout_s``/``max_result_bytes`` are the tool's *own ceilings*: the
    registry resolves ``min(configured, ceiling, hard cap)``, so declaring one
    can only narrow what configuration asks for, never widen it. The numbers a
    call actually runs under are :class:`ToolLimits`, from the registry.

    ``handler`` may be ``None`` — declared in config, not implemented in this
    build. That is a real state during M6, and the registry excludes such tools
    from the catalog with a warning rather than advertising a call nobody can
    serve.

    ``self_bounded`` says the handler carries its own durable deadline, so
    :meth:`app.tools.dispatcher.ToolDispatcher._invoke` must not wrap it in
    :func:`asyncio.timeout`. It exists for the tools whose execution *is* a wait whose length
    the dispatcher cannot know — the HITL pair that waits for a person (T8.3's ``ask_user``,
    T8.4's ``exit_plan_mode``, which is the only one of the plan pair that waits; entering
    plan mode asks nobody) and T10.2's ``task``, whose wait is a subagent's whole run, bounded
    by that definition's own ``timeout_s`` clamped by the parent's remaining budget
    (:mod:`app.agent.spawn`). In both cases the two clocks cannot both be right:

    * a human answer takes minutes, and :data:`app.config.schema.TOOL_TIMEOUT_S_HARD_MAX`
      (3600) over ``tools.yaml``'s 60s default would have to be raised per tool
      just to keep the call alive at all;
    * two bounds racing is worse than one loose bound — when the *outer* one wins,
      the cancellation lands inside :meth:`app.hitl.interrupts.InterruptService._wait`
      as a ``CancelledError``, whose branch settles the interrupt row and re-raises
      *without* restoring the run's status (that branch is written for a run that is
      already heading to a terminal state). The tool row would then read ``failed``
      while the run row stays ``awaiting_input`` until the next boot sweep.

    With the flag set, the durable deadline is the only one — an interrupt row's own
    ``timeout_at``, or a child run's configured budget — expiry arrives through the wait's
    clean ``TimeoutError`` path, and the sole ``CancelledError`` left is a real cancel
    (invariant #3). The cost is stated rather than hidden: a self-bounded handler that wedges
    *outside* its wait is bounded only by the run's cancel and the shutdown drain. That is why
    the flag is a code-review decision (a spec literal, never a config knob) and why
    ``tests/unit/test_tools_ask_user.py`` pins which names may carry it.

    One consequence the two uses do not share, because it is worth stating where a reader of
    the resume path will look for it: a self-bounded row that is ``running`` when the process
    dies is re-dispatched on a resume
    (:func:`app.agent.assembly._parked_wait`), which for the HITL tools means adopting an
    answer a human already gave, and for ``task`` means starting a *second* child run. That
    is the right answer rather than an accident — the first child is provably dead, reclaimed
    by the boot sweep, and a call that never gets an answer poisons every later request for
    the thread — but it does mean a delegation whose child wrote files before the restart can
    have them written again.
    """

    name: str
    description: str
    kind: ToolKind
    namespace: ToolNamespace = ToolNamespace.BUILTIN
    args_model: type[BaseModel] | None = None
    handler: ToolHandler | None = None
    read_only: bool = False
    destructive: bool = False
    concurrency_safe: bool = False
    #: See the class docstring: "the handler owns its deadline; no dispatcher
    #: timeout is applied". Default False = the ordinary, execution-budgeted tool.
    self_bounded: bool = False
    timeout_s: float | None = None
    max_result_bytes: int | None = None
    permission_target: PermissionTarget | None = None
    _schema: Mapping[str, Any] | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not _TOOL_NAME_RE.match(self.name):
            raise ToolSpecError(
                f"tool name {self.name!r} does not match {TOOL_NAME_PATTERN} "
                "(the provider's constraint: a bad name 400s the whole request)"
            )
        if not isinstance(self.kind, ToolKind):
            raise ToolSpecError(f"tool {self.name!r}: kind must be a ToolKind")
        if not isinstance(self.namespace, ToolNamespace):
            raise ToolSpecError(
                f"tool {self.name!r}: namespace must be a ToolNamespace"
            )
        if not self.description.strip():
            raise ToolSpecError(f"tool {self.name!r}: description must be non-empty")
        if self.read_only and self.destructive:
            raise ToolSpecError(
                f"tool {self.name!r} cannot be both read_only and destructive"
            )
        # No runtime isinstance gate on ``self_bounded`` (unlike ToolResult.ok): the
        # flag is only ever a literal in a spec declaration, so the check that keeps it
        # honest is ``test_tools_ask_user.py``'s roster assertion naming which tools may
        # carry it — a type-level promise, not a value a caller can smuggle in.
        for knob in ("timeout_s", "max_result_bytes"):
            value = getattr(self, knob)
            if value is not None and value <= 0:
                raise ToolSpecError(f"tool {self.name!r}: {knob} must be positive")
        if self.handler is not None and not callable(self.handler):
            raise ToolSpecError(f"tool {self.name!r}: handler must be callable or None")
        if self.permission_target is not None and not callable(self.permission_target):
            raise ToolSpecError(
                f"tool {self.name!r}: permission_target must be callable or None"
            )

        if self.namespace is ToolNamespace.BUILTIN:
            if self._schema is not None:
                raise ToolSpecError(
                    f"tool {self.name!r}: a builtin spec derives its schema from "
                    "args_model — passing one would put two truths on the wire"
                )
            if self.args_model is None:
                raise ToolSpecError(
                    f"tool {self.name!r}: a builtin spec needs an args_model "
                    "(it is the single truth for both the model and the host)"
                )
            derived: Mapping[str, Any] = build_input_schema(self.args_model)
        else:
            if self._schema is None:
                raise ToolSpecError(
                    f"tool {self.name!r}: a {self.namespace.value} tool's schema is "
                    "declared by whoever contributed it (there is no local model "
                    "to derive it from)"
                )
            if self.args_model is not None:
                raise ToolSpecError(
                    f"tool {self.name!r}: an external schema and an args_model are "
                    "two truths about the same arguments — keep the schema"
                )
            if self.namespace is ToolNamespace.MCP and mcp_server_of(self.name) is None:
                raise ToolSpecError(
                    f"tool {self.name!r}: mcp tools must be named "
                    f"{MCP_TOOL_PREFIX}<server>__<tool> (ADR-007), because the "
                    "server's enabled bit is what gates the tool"
                )
            derived = check_external_schema(self._schema)
        object.__setattr__(self, "_schema", derived)

    @property
    def input_schema(self) -> Mapping[str, Any]:
        """The wire ``function.parameters`` object (never ``None`` post-init)."""
        assert self._schema is not None  # guaranteed by __post_init__
        return self._schema

    @property
    def implemented(self) -> bool:
        """False means "declared, but this build cannot serve the call"."""
        return self.handler is not None

    def target_for(self, args: Mapping[str, Any]) -> str | None:
        """The permission target M7 matches rules against (``"git status"``,
        ``"src/a.py"``), or ``None`` for "match on the tool name alone".

        A ``permission_target`` that raises propagates: inventing a target after
        an exception would turn our bug into a permission decision.
        """
        if self.permission_target is None:
            return None
        return self.permission_target(args)

    @classmethod
    def builtin(
        cls,
        name: str,
        description: str,
        args_model: type[BaseModel],
        kind: ToolKind,
        *,
        handler: ToolHandler | None = None,
        read_only: bool = False,
        destructive: bool = False,
        concurrency_safe: bool = False,
        self_bounded: bool = False,
        timeout_s: float | None = None,
        max_result_bytes: int | None = None,
        permission_target: PermissionTarget | None = None,
    ) -> ToolSpec:
        """Declare a builtin tool: ``args_model`` is the whole argument truth."""
        return cls(
            name=name,
            description=description,
            args_model=args_model,
            kind=kind,
            namespace=ToolNamespace.BUILTIN,
            handler=handler,
            read_only=read_only,
            destructive=destructive,
            concurrency_safe=concurrency_safe,
            self_bounded=self_bounded,
            timeout_s=timeout_s,
            max_result_bytes=max_result_bytes,
            permission_target=permission_target,
        )

    @classmethod
    def external(
        cls,
        name: str,
        description: str,
        namespace: ToolNamespace,
        kind: ToolKind,
        input_schema: Mapping[str, Any],
        *,
        handler: ToolHandler | None = None,
        read_only: bool = False,
        destructive: bool = False,
        concurrency_safe: bool = False,
        self_bounded: bool = False,
        timeout_s: float | None = None,
        max_result_bytes: int | None = None,
        permission_target: PermissionTarget | None = None,
    ) -> ToolSpec:
        """Declare an MCP/plugin tool from a schema we do not own."""
        if namespace is ToolNamespace.BUILTIN:
            raise ToolSpecError(
                "a builtin tool declares an args_model — use ToolSpec.builtin()"
            )
        return cls(
            name=name,
            description=description,
            kind=kind,
            namespace=namespace,
            args_model=None,
            handler=handler,
            read_only=read_only,
            destructive=destructive,
            concurrency_safe=concurrency_safe,
            self_bounded=self_bounded,
            timeout_s=timeout_s,
            max_result_bytes=max_result_bytes,
            permission_target=permission_target,
            _schema=input_schema,
        )


# ---------------------------------------------------------------------------
# argument validation outcome
# ---------------------------------------------------------------------------

#: Why a call's arguments were refused. ``message`` is model-facing; ``errors``
#: is the bounded per-field detail for the trace row and the tool card.
ArgsCode = Literal[
    "ok",
    LookupFailure,
    "args_not_json",
    "args_not_object",
    "args_too_large",
    "args_invalid",
]


@dataclass(frozen=True)
class ToolOutcome:
    """One call, answered — the loop-facing shape of a :class:`ToolResult`
    (§4's seam, defined here rather than in :mod:`app.agent.loop` because this is
    the layer that owns the contract and the loop is one of its consumers).

    ``content`` is the result *text*: the loop applies §8.5's untrusted wrapper
    itself, so a live turn and a replayed history stay byte-identical (see
    :func:`app.agent.context.wrap_untrusted`). The parts/artifact facts a handler
    returned are flattened here on purpose — ``tool_call`` keeps the structured
    evidence (exit code, duration, artifact), the history keeps the sentence the
    model needed.

    ``artifact_id`` is set when the full output does not fit in the result budget
    (T6.2's spill): ``content`` is then a truncation that says so, and the id
    rides into ``message_part.artifact_id``, whose column :mod:`app.agent.context`
    already reads. A runner may report only an artifact it actually stored — that
    column is a foreign key.

    ``status``/``code`` (T6.8) are the exception to "structured evidence stays in
    the row": the *event* needs them a moment later, in the same turn, and the loop
    is the only writer of events. They are therefore copied from the row the
    dispatcher just finished writing rather than computed twice — one decision, two
    readers. The loop must not invent them either, so a runner that leaves
    ``status`` at its default while reporting ``ok=False`` is rejected here instead
    of quietly emitting a ``tool_call.completed`` for a failed call.
    """

    call: ModelToolCall
    content: str
    ok: bool = True
    artifact_id: str | None = None
    #: Milliseconds this call spent waiting for a **human** (T8.2's permission
    #: interrupt), as reported by the dispatcher that parked it. The loop adds it back
    #: to the run's wall-clock budget: ``run.wall_clock_s`` bounds what the *agent*
    #: takes, and an approval that needed five minutes of somebody's attention must not
    #: be the reason a run reports ``wall_clock_exceeded`` — the same principle T6.2
    #: applied to ``tool_call.duration_ms``, which measures execution and never the wait
    #: before it. Zero for every call that did not park, so a tool-less run is
    #: unaffected.
    waited_ms: int = 0
    #: T6.8: the same four words as ``tool_call.status``, so the loop can emit
    #: ``tool_call.completed``/``tool_call.failed`` and let the card say *which*
    #: kind of non-success this was (denied is not failed) without reading text.
    #: Derived from the terminal row the dispatcher just wrote — which is why
    #: ``ok`` and ``status`` must agree (checked below, not assumed).
    status: ToolCallStatus = "completed"
    #: Why it did not work, for the trace/UI badge. ``None`` only when
    #: ``status == "completed"``: a call that failed with no classification is a
    #: gap in this taxonomy, and a card that renders "failed" with no reason is
    #: the thing this field exists to prevent.
    code: ToolFailure | None = None

    def __post_init__(self) -> None:
        if self.status not in TOOL_CALL_STATUSES:
            raise ToolSpecError(
                f"ToolOutcome.status must be terminal (got {self.status!r})"
            )
        if self.code is not None and self.code not in TOOL_FAILURE_CODES:
            raise ToolSpecError(
                f"ToolOutcome.code must be a published failure code (got {self.code!r})"
            )
        if self.ok != (self.status == "completed"):
            raise ToolSpecError(
                f"ToolOutcome.ok={self.ok} contradicts status={self.status!r}"
            )
        if self.status != "completed" and self.code is None:
            raise ToolSpecError("a failed ToolOutcome must name why it failed")


@runtime_checkable
class ToolRunner(Protocol):
    """What :class:`app.agent.loop.LoopDeps` accepts as ``tools`` (§4, T6.2).

    Marked ``runtime_checkable`` (unlike ``ModelClient``, which is deliberately
    not: see T4.1's note on method-existence checks being a weak claim) because the
    dispatcher's conformance is worth asserting at assembly time — a runner that
    forgot ``run_calls`` would otherwise surface as an AttributeError mid-turn.

    Deliberately narrow, and stated as a protocol rather than imported from the
    dispatcher: the loop owes one call and one answer per call, and everything else
    about execution — permission decisions, hooks, artifacts, concurrency, per-tool
    timeouts — stays behind it, because none of it is the loop's business. A missing
    outcome is tolerated by the loop (it synthesizes a refusal) rather than trusted:
    an unanswered call would poison every later request for this thread.
    """

    async def run_calls(
        self, calls: Sequence[ModelToolCall]
    ) -> Sequence[ToolOutcome]: ...


@dataclass(frozen=True)
class ArgsOutcome:
    """Result of :meth:`app.tools.registry.ToolRegistry.validate_args`.

    A value, never an exception. The model, not the operator, is the audience
    for ``message``: wrong arguments are the most ordinary thing in a tool-use
    loop, and the run's only chance of recovering is if the refusal says what was
    wrong in terms the next turn can act on.
    """

    ok: bool
    code: ArgsCode
    args: Mapping[str, Any] = field(default_factory=dict)
    message: str = ""
    errors: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.ok != (self.code == "ok"):
            raise ToolSpecError("ArgsOutcome.ok must agree with its code")
        if not self.ok and not self.message.strip():
            raise ToolSpecError("a rejected ArgsOutcome must explain itself")


# ---------------------------------------------------------------------------
# bounded model-facing text
# ---------------------------------------------------------------------------


def truncate_text(text: str, max_bytes: int) -> tuple[str, int]:
    """Cut ``text`` to *max_bytes* of UTF-8, returning ``(kept, omitted)``.

    The one rule about model-facing text that both the dispatcher (which applies
    :attr:`ToolLimits.max_result_bytes` to whatever a handler returned, T6.2) and
    the tools that budget *themselves* (the file tools' line windows, T6.5) must
    agree on — two copies of a byte-arithmetic rule is how a marker starts
    promising a number that does not add up.

    The slice is taken on **bytes** and decoded with ``errors="ignore"``: cutting
    mid-character would put U+FFFD in front of the model and then into every later
    request for this thread, which is a corruption nobody asked for.
    """
    data = text.encode()
    if len(data) <= max_bytes:
        return text, 0
    kept = data[:max_bytes].decode("utf-8", errors="ignore")
    # ``omitted`` is measured against what is *shown*, not against the cut point:
    # a partial character dropped by the decode belongs to the omitted count, or
    # the marker would add up to less than the total and the reader could not tell
    # how much output is missing.
    return kept, len(data) - len(kept.encode())


def _format_loc(loc: Sequence[Any]) -> str:
    parts: list[str] = []
    for item in loc:
        if isinstance(item, int):
            parts.append(f"[{item}]")
        elif parts:
            parts.append(f".{item}")
        else:
            parts.append(str(item))
    return "".join(parts) or "<root>"


def format_validation_error(exc: ValidationError) -> tuple[str, ...]:
    """Model-readable, bounded lines from a ``ValidationError``.

    Only ``loc`` + ``msg`` are used. Pydantic's ``ctx`` can echo the offending
    *value*, and this text is logged, lands in ``tool_call.args_json``-adjacent
    rows and goes back in front of the model — so values stay out, the same rule
    §8.6's redactor and ``app.config.loader``'s value-free messages follow.
    Both the item count and the total length are capped: a model that got 40
    fields wrong does not get 40 lines billed to every later turn.
    """
    lines = [
        f"{_format_loc(err['loc'])}: {err['msg']}"
        for err in exc.errors(
            include_url=False, include_input=False, include_context=False
        )
    ]
    if not lines:  # pragma: no cover - pydantic always says something
        lines = [str(exc)[:ARGS_ERROR_MAX_CHARS]]
    if len(lines) > ARGS_ERROR_MAX_ITEMS:
        lines = lines[:ARGS_ERROR_MAX_ITEMS] + [
            f"(and {len(lines) - ARGS_ERROR_MAX_ITEMS} more)"
        ]
    # Measured on the joined text, because that is the string the model reads and
    # the run pays for: a per-line budget would let N lines each under their share
    # still exceed the total by N-1 newlines.
    kept: list[str] = []
    for line in lines:
        trial = [*kept, line]
        if len("\n".join(trial)) <= ARGS_ERROR_MAX_CHARS:
            kept = trial
            continue
        # Keep as much of the line as fits: the model still learns *which* field
        # was wrong, which is the actionable half of the message.
        room = ARGS_ERROR_MAX_CHARS - len("\n".join(kept)) - (1 if kept else 0)
        if room > 1:
            kept.append(line[: room - 1] + "…")
        break
    return tuple(kept)
