"""Unit tests for ``app.tools.base`` (docs/plan.md T6.1).

Three groups, matching the module's three jobs:

* the *derivation* — an ``args_model`` becomes the wire schema and nothing else
  can (§4's two-truths problem: the model must never be told one shape while the
  host enforces another);
* the *self-consistency* of a single declaration — every rejection is a way a
  tool would otherwise fail later, in a place where it costs a run;
* the *value shapes* handlers pass around (:class:`ToolResult`,
  :class:`ToolLimits`, :class:`ToolContext`, :class:`ArgsOutcome`).

Cross-spec policy (enabled bits, clamping, collisions) is
``test_tools_registry.py``. The guards that tie these enums to the stored schema
live here because the enums are declared here.
"""

from __future__ import annotations

import dataclasses
import json
import re
from importlib import import_module
from pathlib import Path
from typing import Any, get_args

import pytest
from pydantic import (
    BaseModel,
    Field,
    RootModel,
    ValidationError,
    create_model,
    model_validator,
)
from tool_helpers import NoArgs, ReadFileArgs, ok_handler

from app.agent import model as agent_model
from app.core.clock import FakeClock
from app.core.errors import AppError
from app.core.principal import Principal
from app.tools.base import (
    ARGS_ERROR_MAX_CHARS,
    ARGS_ERROR_MAX_ITEMS,
    MCP_TOOL_PREFIX,
    TOOL_ARGS_MODEL_CONFIG,
    TOOL_CALL_STATUSES,
    TOOL_FAILURE_CODES,
    ArgsCode,
    ArgsOutcome,
    LookupFailure,
    ToolCallStatus,
    ToolContext,
    ToolContractError,
    ToolFailure,
    ToolKind,
    ToolLimits,
    ToolNamespace,
    ToolOutcome,
    ToolResult,
    ToolSpec,
    ToolSpecError,
    build_input_schema,
    check_external_schema,
    format_validation_error,
    mcp_server_of,
    truncate_text,
)
from app.workspace.paths import WorkspacePaths

MIGRATION_DDL = (
    Path(__file__).resolve().parents[2] / "app" / "db" / "migrations" / "0001_init.sql"
)

_OBJECT: dict[str, Any] = {
    "type": "object",
    "properties": {"q": {"type": "string"}},
}


# ---------------------------------------------------------------------------
# enum <-> stored-schema guards
# ---------------------------------------------------------------------------


def _tool_call_check(column: str) -> set[str]:
    ddl = MIGRATION_DDL.read_text(encoding="utf-8")
    table = re.search(r"CREATE TABLE tool_call \((.*?)\n\)", ddl, re.DOTALL)
    assert table, "the tool_call table is not parseable — schema drift by hand"
    check = re.search(
        rf"{column}\s+TEXT[^,]*CHECK \([^)]*IN \(([^)]*)\)\)", table.group(1)
    )
    assert check, f"tool_call.{column} has no CHECK to compare against"
    return set(re.findall(r"'([a-z_]+)'", check.group(1)))


def test_namespace_values_equal_the_ddl_check() -> None:
    """T6.2 writes ``tool_call.namespace`` straight from this enum. A value only
    the code knows about is an IntegrityError inside a live run — discovered by a
    user, not by CI; a value only the DDL knows about is dead weight."""
    assert _tool_call_check("namespace") == {n.value for n in ToolNamespace}


def test_kind_values_equal_the_ddl_check() -> None:
    """Same for ``tool_call.kind`` (nullable, so the NULL branch sits outside the
    captured value list)."""
    assert _tool_call_check("kind") == {k.value for k in ToolKind}


def test_mcp_grammar_is_shared_with_the_wire_layer() -> None:
    """ContextBuilder gates ``mcp__*`` names defensively and must not import
    ``app.tools`` to do it, so both read :mod:`app.agent.model`. Re-exporting is
    only safe while it stays *the same function* — otherwise the two layers would
    parse tool names differently and only one of them gates the catalog."""
    assert MCP_TOOL_PREFIX is agent_model.MCP_TOOL_PREFIX
    assert mcp_server_of is agent_model.mcp_server_of
    assert mcp_server_of("mcp__srv__read") == "srv"
    assert mcp_server_of("mcp__srv__mcp__tool") == "srv"
    assert mcp_server_of("mcp__srv") is None
    assert mcp_server_of("mcp____") is None
    assert mcp_server_of("read_file") is None


# ---------------------------------------------------------------------------
# args_model -> wire schema
# ---------------------------------------------------------------------------


def test_schema_is_derived_from_the_args_model() -> None:
    schema = ToolSpec.builtin("read_file", "read a file", ReadFileArgs, ToolKind.READ)
    params = schema.input_schema
    assert params["type"] == "object"
    assert params["additionalProperties"] is False
    assert set(params["properties"]) == {"path", "offset", "limit"}
    assert params["required"] == ["path"]
    # The field description survives (it is the only documentation the model
    # gets), and so does a numeric bound — both make a wrong call self-correcting.
    assert params["properties"]["path"]["description"] == "workspace-relative path"
    assert params["properties"]["offset"]["minimum"] == 0


def test_args_model_is_the_only_declaration() -> None:
    """A model with no fields still needs a schema: ``{"type": "object"}`` is what
    tells the provider "call me with ``{}``", and omitting it is how gateways
    invent their own parameters."""
    schema = build_input_schema(NoArgs)
    assert schema == {"type": "object", "properties": {}, "additionalProperties": False}


def test_derived_schema_has_no_refs_defs_or_titles() -> None:
    class Child(BaseModel):
        model_config = TOOL_ARGS_MODEL_CONFIG
        path: str

    class Parent(BaseModel):
        model_config = TOOL_ARGS_MODEL_CONFIG
        header: Child
        headers: list[Child] = Field(default_factory=list)

    text = json.dumps(build_input_schema(Parent))
    assert "$ref" not in text and "$defs" not in text and "title" not in text
    # Inlining must reach inside arrays, or the ref survives to the gateway.
    assert (
        json.loads(text)["properties"]["headers"]["items"]["properties"]["path"]["type"]
        == "string"
    )


def test_model_typed_field_keeps_its_description() -> None:
    """pydantic spells "a model-typed field with a description" as a ``$ref``
    carrying siblings (2.14) or a one-branch ``allOf`` (older); dropping either
    would delete the only text the model reads about that parameter."""

    class Wrapper(BaseModel):
        model_config = TOOL_ARGS_MODEL_CONFIG
        header: ReadFileArgs = Field(description="the file to read")

    header = build_input_schema(Wrapper)["properties"]["header"]
    assert header["description"] == "the file to read"
    assert header["properties"]["path"]["type"] == "string"


def test_recursive_args_model_is_refused() -> None:
    """Inlining a cycle would not terminate — and a recursive argument structure
    is something models mis-serialise anyway, so the honest answer is "flatten the
    tool's arguments", not a schema nobody can send."""

    class Node(BaseModel):
        model_config = TOOL_ARGS_MODEL_CONFIG
        name: str
        child: Node | None = None

    Node.model_rebuild()
    with pytest.raises(ToolSpecError, match="recursive"):
        build_input_schema(Node)


@pytest.mark.parametrize(
    ("model", "match"),
    [
        (RootModel[int], "object schema"),
        (int, "pydantic model class"),
        (RootModel[list[str]], "object schema"),
    ],
)
def test_non_object_or_non_model_args_are_refused(model: Any, match: str) -> None:
    with pytest.raises(ToolSpecError, match=match):
        build_input_schema(model)


def test_schema_requires_only_declared_properties() -> None:
    """Unsatisfiable on both paths — and on the external one it is a real server
    bug we can actually receive, where the failure would otherwise show up as
    "every call to this tool errors" with nothing naming the cause."""
    with pytest.raises(ToolSpecError, match="undeclared"):
        check_external_schema({"type": "object", "properties": {}, "required": ["a"]})
    with pytest.raises(ToolSpecError, match="'required' must be"):
        check_external_schema({"type": "object", "required": {"a": 1}})
    with pytest.raises(ToolSpecError, match="'properties' must be an object"):
        check_external_schema({"type": "object", "properties": [1, 2]})


def test_args_model_config_rejects_invention_and_allows_quoted_numbers() -> None:
    """``extra="forbid"`` because a parameter the model invented must be named,
    not silently dropped; lax numbers because ``"limit": "10"`` is a quoted
    number, not a different intent."""

    class Args(BaseModel):
        model_config = TOOL_ARGS_MODEL_CONFIG
        limit: int | None = None

    assert Args.model_validate({"limit": "10"}).limit == 10
    with pytest.raises(ValidationError, match="extra_forbidden"):
        Args.model_validate({"lim": 10})
    with pytest.raises(ValidationError, match="integer"):
        Args.model_validate({"limit": "ten"})


def test_forbidding_extra_keys_does_not_depend_on_the_model() -> None:
    """pydantic reports ``additionalProperties: true`` for a model that allows
    extras — and this line is what overrides it. The point is that a tool author
    who forgets ``extra="forbid"`` still cannot put an *inviting* schema on the
    wire: the model would be told to invent parameters, the validator would accept
    them, and the tool would silently ignore them."""
    from pydantic import ConfigDict

    class Loose(BaseModel):
        model_config = ConfigDict(extra="allow")
        path: str

    assert Loose.model_json_schema()["additionalProperties"] is True
    assert build_input_schema(Loose)["additionalProperties"] is False


def test_unserializable_schema_annotation_is_refused() -> None:
    """A schema hook can put anything in the document, and non-serializable values
    would fail inside ``stream()`` — on the first request of every run that loaded
    the tool, which is the worst possible place to discover it. Named at
    construction, with the tool's own schema cited."""

    class Odd(BaseModel):
        model_config = TOOL_ARGS_MODEL_CONFIG
        path: str

        @classmethod
        def __get_pydantic_json_schema__(cls, core_schema: Any, handler: Any) -> Any:
            out = handler(core_schema)
            out["examples"] = [{1, 2}]
            return out

    with pytest.raises(ToolSpecError, match="JSON-serializable"):
        build_input_schema(Odd)


def test_derived_schema_is_a_copy_not_shared_state() -> None:
    """The registry hands one mapping to every request of a generation; if it were
    the model's own schema output, a caller mutating it would change the wire
    format for the whole process."""
    schema = build_input_schema(ReadFileArgs)
    schema["properties"]["path"]["type"] = "integer"
    assert build_input_schema(ReadFileArgs)["properties"]["path"]["type"] == "string"


# ---------------------------------------------------------------------------
# external schemas (mcp / plugin)
# ---------------------------------------------------------------------------


def test_external_tool_declares_its_schema_verbatim() -> None:
    spec = ToolSpec.external(
        "mcp__docs__search", "search docs", ToolNamespace.MCP, ToolKind.READ, _OBJECT
    )
    assert spec.input_schema["type"] == "object"
    assert spec.args_model is None
    assert not spec.implemented


def test_external_schema_must_be_an_object() -> None:
    with pytest.raises(ToolSpecError, match="object schema"):
        check_external_schema({"type": "string"})
    with pytest.raises(ToolSpecError, match="object schema"):
        ToolSpec.external(
            "mcp__docs__search",
            "s",
            ToolNamespace.MCP,
            ToolKind.READ,
            {"type": "array"},
        )


def test_external_schema_refuses_foreign_refs() -> None:
    """A ``$ref`` into a document we do not have would be sent to the gateway and
    resolved by nobody."""
    with pytest.raises(ToolSpecError, match="self-contained"):
        check_external_schema({"type": "object", "properties": {"a": {"$ref": "x#/a"}}})


def test_external_schema_resolves_self_contained_refs() -> None:
    """The MCP wire format lets a schema carry its own ``$defs``; refusing the
    tool for that would be pedantic."""
    doc = {
        "type": "object",
        "$defs": {"Q": {"type": "string", "title": "Q"}},
        "properties": {"q": {"$ref": "#/$defs/Q"}},
    }
    out = check_external_schema(doc)
    assert out["properties"]["q"]["type"] == "string"
    assert "$defs" not in out and "title" not in json.dumps(out)


def test_older_pydantic_allof_spelling_is_still_inlined() -> None:
    """pydantic's older spelling for a described model field is a one-branch
    ``allOf``; a hand-written or server-shipped schema may use it too, and both
    spellings must keep the description."""
    out = check_external_schema(
        {
            "type": "object",
            "$defs": {"P": {"type": "string", "title": "P"}},
            "properties": {
                "p": {"allOf": [{"$ref": "#/$defs/P"}], "description": "the query"}
            },
        }
    )
    assert out["properties"]["p"] == {"type": "string", "description": "the query"}


def test_unusable_composition_is_refused() -> None:
    """Merging more than one branch has no agreed meaning for tool parameters, so
    it is refused rather than guessed at: a silently-merged schema would validate
    something the server never declared."""
    with pytest.raises(ToolSpecError, match="more than one branch"):
        check_external_schema(
            {
                "type": "object",
                "$defs": {"P": {"type": "string"}},
                "properties": {
                    "p": {"allOf": [{"$ref": "#/$defs/P"}, {"type": "null"}]}
                },
            }
        )


def test_malformed_allof_is_caught_while_resolving_refs() -> None:
    """The ``allOf`` branch is only walked when the document also carries a
    ``$ref`` (that is what triggers normalization) — which is exactly the shape a
    hand-edited server schema has, and a branch containing a bare string would
    otherwise be sent to the gateway as if it meant something."""
    with pytest.raises(ToolSpecError, match="must contain an object schema"):
        check_external_schema(
            {
                "type": "object",
                "$defs": {"P": {"type": "string"}},
                "properties": {
                    "p": {"$ref": "#/$defs/P"},
                    "q": {"allOf": ["not a schema"]},
                },
            }
        )


def test_ref_free_schema_passes_through_verbatim() -> None:
    """No ``$ref`` means nothing to resolve, so composition keywords the server
    chose (``anyOf``, ``oneOf``, ``allOf``) are forwarded as declared — we are not
    re-authoring a remote tool's contract, only refusing what cannot be sent.
    Pinning this, because it is the difference between "validate the floor" and
    "silently rewrite somebody else's schema"."""
    doc = {
        "type": "object",
        "properties": {
            "mode": {
                "anyOf": [{"type": "string"}, {"type": "null"}],
                "description": "how",
            }
        },
    }
    out = check_external_schema(doc)
    assert out == doc


def test_ref_resolution_refuses_everything_it_cannot_reach() -> None:
    """Each case is a schema that would be sent to the gateway and resolved by
    nobody: a foreign document, an unknown name, or a definition that is not a
    schema at all."""
    ref = {"type": "object", "properties": {"p": {"$ref": "#/$defs/Target"}}}
    # A pointer with no local definitions block at all: nothing can resolve it.
    with pytest.raises(ToolSpecError, match="self-contained"):
        check_external_schema(ref)
    # $defs present but not naming the target (or naming it as a non-schema).
    with pytest.raises(ToolSpecError, match="references unknown"):
        check_external_schema({**ref, "$defs": {"Other": {"type": "string"}}})
    with pytest.raises(ToolSpecError, match="references unknown"):
        check_external_schema({**ref, "$defs": {"Target": "not a schema"}})
    # A pointer into somebody else's document, even alongside a local $defs.
    with pytest.raises(ToolSpecError, match="unsupported"):
        check_external_schema(
            {
                "type": "object",
                "$defs": {"Target": {"type": "string"}},
                "properties": {"p": {"$ref": "https://example.com/s#/Target"}},
            }
        )


def test_external_schema_must_be_serializable() -> None:
    class Odd:
        pass

    with pytest.raises(ToolSpecError, match="JSON-serializable"):
        check_external_schema({"type": "object", "properties": {"x": Odd()}})


def test_external_schema_does_not_force_additional_properties() -> None:
    """Whether extra keys are meaningful is the server's business; forcing
    ``false`` on a remote tool would reject calls the server accepts."""
    out = check_external_schema({"type": "object"})
    assert "additionalProperties" not in out


def test_external_schema_must_be_a_mapping() -> None:
    with pytest.raises(ToolSpecError, match="mapping"):
        check_external_schema(["type"])  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# ToolSpec self-consistency
# ---------------------------------------------------------------------------


def _builtin(**overrides: Any) -> ToolSpec:
    kwargs: dict[str, Any] = {
        "name": "read_file",
        "description": "read a workspace file",
        "args_model": ReadFileArgs,
        "kind": ToolKind.READ,
        "handler": ok_handler,
    }
    kwargs.update(overrides)
    return ToolSpec.builtin(**kwargs)


@pytest.mark.parametrize(
    "name", ["", "read file", "read.file", "a" * 65, "read/file", "工具"]
)
def test_bad_wire_names_are_refused(name: str) -> None:
    """The provider 400s the *whole request* on a bad function name, killing every
    run that loaded the tool — not just the call. Refusing the spec is cheaper
    than that, and names the tool."""
    with pytest.raises(ToolSpecError, match="does not match"):
        _builtin(name=name)


def test_builtin_may_not_pass_a_schema() -> None:
    with pytest.raises(ToolSpecError, match="two truths"):
        ToolSpec(
            name="read_file",
            description="d",
            kind=ToolKind.READ,
            namespace=ToolNamespace.BUILTIN,
            args_model=ReadFileArgs,
            _schema=_OBJECT,
        )


def test_builtin_needs_an_args_model() -> None:
    with pytest.raises(ToolSpecError, match="args_model"):
        ToolSpec(
            name="read_file",
            description="d",
            kind=ToolKind.READ,
            namespace=ToolNamespace.BUILTIN,
        )


def test_external_must_not_claim_an_args_model() -> None:
    with pytest.raises(ToolSpecError, match="two truths"):
        ToolSpec(
            name="mcp__docs__search",
            description="d",
            kind=ToolKind.READ,
            namespace=ToolNamespace.MCP,
            args_model=ReadFileArgs,
            _schema=_OBJECT,
        )


def test_external_needs_a_schema() -> None:
    with pytest.raises(ToolSpecError, match="declared by whoever contributed it"):
        ToolSpec(
            name="mcp__docs__search",
            description="d",
            kind=ToolKind.READ,
            namespace=ToolNamespace.MCP,
        )


@pytest.mark.parametrize("name", ["mcp__docs", "search", "mcp____tool", "docs__search"])
def test_mcp_names_must_split_into_server_and_tool(name: str) -> None:
    """ADR-007's naming is what makes the *server's* enabled bit the tool's gate;
    a name that cannot be split cannot be gated."""
    with pytest.raises(ToolSpecError, match="mcp tools must be named"):
        ToolSpec.external(name, "d", ToolNamespace.MCP, ToolKind.READ, _OBJECT)


def test_plugin_tools_need_no_prefix() -> None:
    """The plugin grammar is T12.5's to define; what T6.1 fixes is only that a
    plugin may not impersonate the mcp namespace (checked in the registry)."""
    plugin = ToolSpec.external(
        "my_tool",
        "d",
        ToolNamespace.PLUGIN,
        ToolKind.WRITE,
        _OBJECT,
        handler=ok_handler,
    )
    assert plugin.namespace is ToolNamespace.PLUGIN
    assert plugin.implemented


def test_toolspec_external_rejects_builtin_namespace() -> None:
    with pytest.raises(ToolSpecError, match="ToolSpec.builtin"):
        ToolSpec.external(
            "read_file", "d", ToolNamespace.BUILTIN, ToolKind.READ, _OBJECT
        )


def test_description_must_be_present() -> None:
    """An empty description is a tool whose purpose the model guesses — and
    ``ModelTool`` refuses it at the wire boundary anyway, where it would kill the
    request instead of the spec."""
    with pytest.raises(ToolSpecError, match="description"):
        _builtin(description="   ")


def test_read_only_and_destructive_are_mutually_exclusive() -> None:
    """ADR-009 derives a tool's default approval posture from these two flags;
    both set means the engine would be asked to resolve a contradiction."""
    with pytest.raises(ToolSpecError, match="both"):
        _builtin(read_only=True, destructive=True)


@pytest.mark.parametrize("knob", ["timeout_s", "max_result_bytes"])
def test_declared_ceilings_must_be_positive(knob: str) -> None:
    with pytest.raises(ToolSpecError, match=knob):
        _builtin(**{knob: 0})


def test_handler_and_permission_target_must_be_callable() -> None:
    with pytest.raises(ToolSpecError, match="handler"):
        _builtin(handler="not callable")  # type: ignore[arg-type]
    with pytest.raises(ToolSpecError, match="permission_target"):
        _builtin(permission_target="bash")  # type: ignore[arg-type]


def test_kind_and_namespace_must_be_members() -> None:
    """Accepting bare strings would let a non-member reach ``tool_call`` as text
    the CHECK rejects — at insert time, inside a run."""
    with pytest.raises(ToolSpecError, match="ToolKind"):
        ToolSpec(
            name="read_file",
            description="d",
            kind="read",  # type: ignore[arg-type]
            args_model=ReadFileArgs,
        )
    with pytest.raises(ToolSpecError, match="ToolNamespace"):
        ToolSpec(
            name="read_file",
            description="d",
            kind=ToolKind.READ,
            namespace="builtin",  # type: ignore[arg-type]
            args_model=ReadFileArgs,
        )


def test_implemented_flag_tracks_the_handler() -> None:
    assert not _builtin(handler=None).implemented
    assert _builtin().implemented


def test_permission_target_defaults_to_none_and_is_called_with_args() -> None:
    assert _builtin().target_for({"path": "a"}) is None
    spec = _builtin(permission_target=lambda args: f"target:{args['path']}")
    assert spec.target_for({"path": "a.py"}) == "target:a.py"


def test_permission_target_exception_propagates() -> None:
    """Guessing a target after our own exception would turn a bug into a
    permission decision — which is exactly the thing M7 must not inherit."""

    def boom(_args: Any) -> str:
        raise RuntimeError("bug")

    with pytest.raises(RuntimeError, match="bug"):
        _builtin(permission_target=boom).target_for({})


# ---------------------------------------------------------------------------
# ToolResult / ToolLimits / ToolContext / ArgsOutcome
# ---------------------------------------------------------------------------


def test_result_helpers() -> None:
    ok = ToolResult.text("hello", exit_code=0)
    assert ok.ok and ok.as_text() == "hello" and ok.metadata["exit_code"] == 0
    bad = ToolResult.error("no such file", path="x")
    assert not bad.ok and bad.as_text() == "no such file"
    assert bad.metadata == {"path": "x"}


def test_result_content_must_say_something() -> None:
    """A result with nothing in it is indistinguishable from a tool that did
    nothing, and the model spends a turn guessing which happened."""
    with pytest.raises(ToolSpecError, match="non-empty"):
        ToolResult(ok=True, content="   ")
    with pytest.raises(ToolSpecError, match="non-empty"):
        ToolResult(ok=False, content="")


def test_result_content_parts_are_provider_shaped() -> None:
    assert ToolResult(ok=True, content=[{"type": "text", "text": "a"}]).as_text() == "a"
    with pytest.raises(ToolSpecError, match="'type'"):
        ToolResult(ok=True, content=[{"text": "no type"}])
    with pytest.raises(ToolSpecError, match="mapping"):
        ToolResult(ok=True, content=["plain string part"])  # type: ignore[arg-type]
    with pytest.raises(ToolSpecError, match="must not be empty"):
        ToolResult(ok=True, content=[])
    with pytest.raises(ToolSpecError, match="str or a sequence"):
        ToolResult(ok=True, content=7)  # type: ignore[arg-type]
    with pytest.raises(ToolSpecError, match="str or a sequence"):
        ToolResult(ok=True, content=b"bytes")  # type: ignore[arg-type]


def test_as_text_keeps_non_text_parts_visible() -> None:
    """Dropping them would tell the model "nothing" where the tool returned a
    file, which is how a run ends up re-asking for something it already has."""
    result = ToolResult(
        ok=True,
        content=[
            {"type": "text", "text": "see below"},
            {"type": "image_url", "image_url": {"url": "x"}},
            {"type": "file"},
        ],
    )
    text = result.as_text()
    assert "see below" in text and "[image_url]" in text and "[file]" in text


def test_result_artifact_and_metadata_shapes() -> None:
    with pytest.raises(ToolSpecError, match="artifact_id"):
        ToolResult(ok=True, content="x", artifact_id="  ")
    with pytest.raises(ToolSpecError, match="metadata"):
        ToolResult(ok=True, content="x", metadata={1: "v"})  # type: ignore[dict-item]
    with pytest.raises(ToolSpecError, match="ok must be a bool"):
        ToolResult(ok="yes", content="x")  # type: ignore[arg-type]


def test_limits_must_be_positive() -> None:
    limits = ToolLimits(timeout_s=1.0, max_result_bytes=1)
    assert limits.max_args_bytes is None
    with pytest.raises(ToolSpecError, match="timeout_s"):
        ToolLimits(timeout_s=0, max_result_bytes=10)
    with pytest.raises(ToolSpecError, match="max_result_bytes"):
        ToolLimits(timeout_s=1.0, max_result_bytes=0)
    with pytest.raises(ToolSpecError, match="max_args_bytes"):
        ToolLimits(timeout_s=1.0, max_result_bytes=10, max_args_bytes=0)


def _ctx(**overrides: Any) -> ToolContext:
    from tool_helpers import make_snapshot

    kwargs: dict[str, Any] = {
        "principal": Principal("u1"),
        "thread_id": "t1",
        "run_id": "r1",
        "call_id": "c1",
        "workspace": WorkspacePaths(user_id="u1", root=Path("/tmp")),
        "limits": ToolLimits(timeout_s=1.0, max_result_bytes=10),
        "snapshot": make_snapshot(),
        "clock": FakeClock(),
    }
    kwargs.update(overrides)
    return ToolContext(**kwargs)


def test_context_needs_full_identity() -> None:
    """Handlers pass ``principal`` to every repository call (§8.2) and the
    ``tool_call`` row T6.2 writes is keyed by all three ids: a blank one is an
    audit trail that points nowhere."""
    for blank in ("thread_id", "run_id", "call_id"):
        with pytest.raises(ToolSpecError, match=blank):
            _ctx(**{blank: "  "})
    with pytest.raises(ToolSpecError, match="ToolLimits"):
        _ctx(limits=None)  # type: ignore[arg-type]


def test_context_carries_the_hitl_seam_optionally_and_typed() -> None:
    """T8.3's two additions, and the reason each is allowed to be absent.

    ``questions`` is a deployment posture (a build with no HITL channel answers
    ``hitl_unavailable`` rather than pretending it asked), so it defaults to ``None``;
    ``tool_call_id`` is the ``tool_call`` row id an interactive tool hangs its interrupt on,
    and a non-int there would silently break the adoption read a resumed run depends on
    (``latest_for_tool_call`` keys on it) — so it is checked, not trusted.
    """
    assert _ctx().questions is None and _ctx().tool_call_id is None
    marker = object()
    assert _ctx(questions=marker).questions is marker
    assert _ctx(tool_call_id=7).tool_call_id == 7
    with pytest.raises(ToolSpecError, match="tool_call_id"):
        _ctx(tool_call_id="7")  # type: ignore[arg-type]


def test_context_carries_the_plan_seam_as_a_peer_of_questions() -> None:
    """T8.4's channel field, deliberately shaped like T8.3's: ``None`` is a deployment fact
    the tool reports as ``hitl_unavailable``, and any object at all is acceptable here
    because the tools layer may not name a HITL type — the consumer shape-checks it
    (:func:`app.tools.builtin.plan.plan_channel`), exactly as ``ask`` does.

    Asserted as *no validation* on purpose. If this field ever grew a type check, the check
    would need the class, and the class would need the import this package's guard forbids.
    """
    marker = object()
    assert _ctx().plans is None
    assert _ctx(plans=marker).plans is marker
    # Not shared with the question seam: one channel object handed to both would make a
    # plan approval a kind of answer, and the two differ in what they unlock.
    assert _ctx(questions=marker).plans is None


def test_context_is_frozen() -> None:
    with pytest.raises(dataclasses.FrozenInstanceError):
        _ctx().run_id = "other"  # type: ignore[misc]


def test_args_outcome_must_agree_with_its_code() -> None:
    ArgsOutcome(ok=True, code="ok", args={"a": 1})
    with pytest.raises(ToolSpecError, match="agree"):
        ArgsOutcome(ok=True, code="args_invalid")
    with pytest.raises(ToolSpecError, match="explain"):
        ArgsOutcome(ok=False, code="args_invalid")


def test_contract_errors_are_not_app_errors() -> None:
    """``core.errors`` is a closed registry: T5.3 derives the public
    ``ApiErrorCode`` union from its subclasses, so a tool-layer error must not
    join it — a bad tool call is a turn outcome, not an HTTP response (and adding
    one here would silently widen the API surface)."""
    assert issubclass(ToolSpecError, ValueError)
    assert not issubclass(ToolContractError, AppError)


# ---------------------------------------------------------------------------
# validation-error formatting
# ---------------------------------------------------------------------------


def _lines(model: type[BaseModel], payload: Any) -> tuple[str, ...]:
    with pytest.raises(ValidationError) as info:
        model.model_validate(payload)
    return format_validation_error(info.value)


def test_validation_lines_name_fields_not_values() -> None:
    """This text is logged, stored near the audit row and re-sent to the model, so
    values stay out — the same rule §8.6's redactor and the config loader follow.
    ``include_input``/``include_context`` are what would echo them."""
    lines = _lines(ReadFileArgs, {"path": "secret/path", "offset": -5})
    assert any(line.startswith("offset:") for line in lines)
    assert "secret/path" not in "\n".join(lines)


def test_validation_lines_are_bounded_in_count() -> None:
    class Many(BaseModel):
        model_config = TOOL_ARGS_MODEL_CONFIG
        a1: int
        a2: int
        a3: int
        a4: int
        a5: int
        a6: int
        a7: int
        a8: int
        a9: int
        a10: int

    lines = _lines(Many, {})
    assert len(lines) == ARGS_ERROR_MAX_ITEMS + 1
    assert lines[-1] == "(and 2 more)"
    assert all(not line.startswith("a10:") for line in lines)


def test_validation_lines_are_bounded_in_length() -> None:
    """A model that produced a monster argument error must not pay for it in
    every later turn of the run (§8.5: tool results are re-sent)."""
    forbid_extra = type("Base", (BaseModel,), {"__config__": TOOL_ARGS_MODEL_CONFIG})
    weird = create_model(
        "Weird",
        __base__=forbid_extra,
        **{f"f{i}_{'x' * 120}": (int, ...) for i in range(10)},  # type: ignore[arg-type]
    )
    text = "\n".join(_lines(weird, {}))
    assert len(text) <= ARGS_ERROR_MAX_CHARS
    assert text.endswith("…")


def test_nested_locations_render_with_indexes() -> None:
    class Child(BaseModel):
        model_config = TOOL_ARGS_MODEL_CONFIG
        path: str

    class Parent(BaseModel):
        model_config = TOOL_ARGS_MODEL_CONFIG
        header: Child
        headers: list[Child] = Field(default_factory=list)

    lines = _lines(Parent, {"header": {}, "headers": [{}]})
    assert any(line.startswith("header.path:") for line in lines)
    assert any(line.startswith("headers[0].path:") for line in lines)


def test_root_location_when_no_field_is_named() -> None:
    """A model-level validator has an empty ``loc``; rendering that as an empty
    prefix would produce a line like ``": a and b ...``", which the model cannot
    attribute to anything."""

    class Paired(BaseModel):
        model_config = TOOL_ARGS_MODEL_CONFIG
        a: int
        b: int

        @model_validator(mode="after")
        def _check(self) -> Paired:
            raise ValueError("a and b must not both be zero")

    lines = _lines(Paired, {"a": 0, "b": 0})
    assert lines[0].startswith("<root>:")
    assert "both be zero" in lines[0]


# --- the shared byte-budget rule (used by the dispatcher and the file tools) ---


def test_truncate_text_lives_with_the_contract_not_with_one_consumer() -> None:
    """T6.5 gave the file tools the same rule (a line window cut at the result
    budget), so the helper moved here and :mod:`app.tools.dispatcher` re-exports it.
    Two copies of a byte-arithmetic rule is how a truncation marker starts
    promising a number that does not add up."""
    from app.tools import dispatcher

    assert dispatcher.truncate_text is truncate_text
    assert dispatcher.__all__ is not None and "truncate_text" in dispatcher.__all__


# --- the failure taxonomy (T6.8) ------------------------------------------------


def _call(name: str = "read_file", cid: str = "call_1") -> agent_model.ModelToolCall:
    return agent_model.ModelToolCall(id=cid, name=name, arguments="{}")


def test_outcome_status_vocabulary_is_the_row_vocabulary() -> None:
    """``tool_call.status`` and the event's ``status`` are one set of words.

    The audit row, the SSE frame and the frontend card each answer "how did this
    call end", and the moment two of them keep their own list, a denial is a
    failure in one view and a denial in another. Same guard shape as
    ``ToolKind``/``ToolNamespace`` against their CHECK columns.
    """
    from app.db.tool_calls import TOOL_CALL_TERMINAL

    assert TOOL_CALL_STATUSES == set(TOOL_CALL_TERMINAL)
    assert set(get_args(ToolCallStatus)) == TOOL_CALL_STATUSES


def test_failure_codes_are_shared_with_the_argument_codes_where_they_mean_the_same() -> (
    None
):
    """ "The tool is disabled" is one fact, so it has one spelling.

    ``ArgsCode`` and :data:`ToolFailure` overlap on purpose (nested literals, one
    definition of the three lookup names): a UI that sees ``disabled_tool`` from the
    registry and ``disabled`` from an outcome would need a translation table nobody
    maintains.
    """
    assert set(LookupFailure.__args__) <= TOOL_FAILURE_CODES  # type: ignore[attr-defined]
    assert set(LookupFailure.__args__) <= set(ArgsCode.__args__)  # type: ignore[attr-defined]
    arg_failure_codes = set(ArgsCode.__args__) - {"ok"}  # type: ignore[attr-defined]
    assert arg_failure_codes <= TOOL_FAILURE_CODES
    # …and the derivation stayed one-directional: the success marker is not a
    # failure code, so no branch can report ``ok`` as a reason.
    assert "ok" not in TOOL_FAILURE_CODES
    assert set(get_args(ToolFailure)) == TOOL_FAILURE_CODES


#: Which module is allowed to emit which code. Writing this out is the maintenance
#: moment: adding a value to :data:`ToolFailure` without naming its producer fails
#: here, so a code cannot enter the vocabulary (and a UI badge cannot be designed for
#: it) while nothing can actually report it. The registry owns the seven
#: name/argument-stage codes because ``validate_args`` is the only caller of
#: :data:`LookupFailure`; ``args_invalid`` has two owners because the container tools
#: also refuse a malformed argument they can only discover after resolution.
CODE_PRODUCERS: dict[str, tuple[str, ...]] = {
    "unknown_tool": ("app.tools.registry",),
    "disabled_tool": ("app.tools.registry",),
    "unimplemented_tool": ("app.tools.registry",),
    "args_not_json": ("app.tools.registry",),
    "args_not_object": ("app.tools.registry",),
    "args_too_large": ("app.tools.registry",),
    "args_invalid": ("app.tools.registry", "app.tools.builtin._exec"),
    "denied": ("app.tools.dispatcher",),
    "gate_error": ("app.tools.dispatcher",),
    "timeout": ("app.tools.dispatcher",),
    "handler_error": ("app.tools.dispatcher",),
    "dispatcher_error": ("app.tools.dispatcher",),
    "not_pending": ("app.tools.dispatcher",),
    "replayed_call": ("app.tools.dispatcher",),
    "run_invisible": ("app.tools.dispatcher",),
    "not_wired": ("app.agent.loop",),
    "missing_result": ("app.agent.loop",),
    "sandbox_unavailable": ("app.tools.builtin._exec",),
    "sandbox_capacity": ("app.tools.builtin._exec",),
    "sandbox_daemon": ("app.tools.builtin._exec",),
    # The T8.3 sibling of ``sandbox_unavailable``: a deployment fact the pipeline cannot
    # see for itself (no HITL channel wired), named by the tool that needed it. T8.4's plan
    # pair joins it for the same reason and with the same reading — "this build cannot change
    # or approve a permission mode", not "this tool is broken".
    "hitl_unavailable": ("app.tools.builtin.ask", "app.tools.builtin.plan"),
    # T10.2's ``task``: a delegation the deployment refused (nesting depth, or this run's
    # children-in-flight cap) is a stopped call, not a broken tool — the distinction T13.7's
    # audit drill asks for, and the reason ``handler_error`` would have been a lie here. The
    # sibling refusals from the same tool deliberately do NOT mint new codes: an unknown name
    # reuses ``args_invalid`` (``_exec``'s precedent for "only discoverable after resolution")
    # and a timed-out child reuses ``timeout`` (``plan.py``'s precedent for an expired wait).
    "subagent_budget": ("app.tools.builtin.task",),
}


def test_every_failure_code_has_a_named_producer() -> None:
    """Both directions: no code without a producer, no producer outside the set."""
    import inspect

    modules = {m for group in CODE_PRODUCERS.values() for m in group}
    sources = {name: inspect.getsource(import_module(name)) for name in modules}
    assert set(CODE_PRODUCERS) == TOOL_FAILURE_CODES
    for code, owners in CODE_PRODUCERS.items():
        assert any(f'"{code}"' in sources[m] for m in owners), (
            f"{code} is not emitted by any of {owners}"
        )


@pytest.mark.parametrize(
    ("ok", "status", "code"),
    [
        # The disagreement this field exists to prevent: a completed frame for a
        # call the runner reported as failed.
        (False, "completed", "timeout"),
        (True, "failed", None),
        (True, "denied", None),
        # A failure with no reason is exactly the card that says "failed" and
        # nothing else.
        (False, "failed", None),
        (False, "denied", None),
        (False, "cancelled", None),
        # Not a published code (typo guard: the Literal and the runtime set are one
        # definition, so both views must refuse it).
        (False, "failed", "tool_broke"),
        # Active, not terminal: `pending`/`running` are row states, never outcomes.
        (False, "running", "timeout"),
    ],
)
def test_outcome_rejects_inconsistent_classifications(
    ok: bool, status: str, code: str | None
) -> None:
    with pytest.raises(ToolSpecError):
        ToolOutcome(
            call=_call(),
            content="x",
            ok=ok,  # type: ignore[arg-type]
            # The whole point of the case is an invalid combination, so both arguments
            # arrive typed as the wider ``str`` from the parametrize table.
            status=status,  # type: ignore[arg-type]
            code=code,  # type: ignore[arg-type]
        )


def test_outcome_accepts_each_consistent_shape() -> None:
    for ok, status, code in (
        (True, "completed", None),
        (False, "failed", "timeout"),
        (False, "denied", "denied"),
        (False, "cancelled", "not_pending"),
    ):
        outcome = ToolOutcome(
            call=_call(),
            content="x",
            ok=ok,  # type: ignore[arg-type]
            status=status,  # type: ignore[arg-type]
            code=code,  # type: ignore[arg-type]
        )
        assert outcome.status == status and outcome.code == code


def test_result_code_describes_only_a_failure() -> None:
    """A handler may name *why* it refused, but not while reporting success — and
    not with a word outside the published set."""
    with pytest.raises(ToolSpecError):
        ToolResult(ok=True, content="fine", code="timeout")
    with pytest.raises(ToolSpecError):
        # "mystery" is outside the published set on purpose, which is why the call has to
        # be typed as a plain str for the checker to let the case exist at all.
        bad: Any = "mystery"
        ToolResult(ok=False, content="no", code=bad)
    assert ToolResult.error("no sandbox", code="sandbox_unavailable").code == (
        "sandbox_unavailable"
    )
    assert ToolResult.error("plain").code is None


def test_error_helper_keeps_metadata_separate_from_code() -> None:
    """``ToolResult.error(msg, **metadata)`` is the existing spelling for exit codes
    and friends; ``code`` is keyword-only so a metadata key called ``code`` cannot
    silently become a classification (and vice versa)."""
    result = ToolResult.error("denied", code="denied", exit_code=126)
    assert result.code == "denied"
    assert result.metadata == {"exit_code": 126}
