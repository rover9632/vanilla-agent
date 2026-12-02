"""Unit tests for ``app.tools.registry`` (docs/plan.md T6.1).

The plan's verification column names three things — *"禁用工具不进 catalog; 超限配置被
钳制并 warning; 非法 schema 报错"* — and they are groups A, B and C below. The rest
covers what the registry owes the next milestones: ``validate_args`` as the only
place a model's bad JSON becomes an honest sentence (T6.2/T6.8), the determinism
that keeps a prompt byte-stable across generations, and the layering edge that
first tool implementation would otherwise open.

Fixtures come from :mod:`tool_helpers`; snapshots are assembled through the real
pydantic config models, so a ``tools.yaml`` mistake is caught the way production
catches it.
"""

from __future__ import annotations

import ast
import datetime as dt
import json
from enum import StrEnum
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, create_model, field_validator
from tool_helpers import (
    NoArgs,
    ReadFileArgs,
    builtin_spec,
    external_spec,
    make_snapshot,
    mcp_server,
    tools_config,
)

from app.config.schema import (
    TOOL_RESULT_BYTES_HARD_MAX,
    TOOL_TIMEOUT_S_HARD_MAX,
)
from app.tools.base import (
    TOOL_ARGS_MODEL_CONFIG,
    ToolKind,
    ToolLimits,
    ToolNamespace,
    ToolSpec,
    ToolSpecError,
    build_input_schema,
)
from app.tools.registry import (
    REGISTRY_SOURCE,
    TOOL_DESCRIPTION_MAX_CHARS,
    TOOL_SCHEMA_MAX_CHARS,
    ToolBinding,
    ToolRegistry,
    ToolRegistryError,
    build_registry,
)

TOOLS_DIR = Path(__file__).resolve().parents[2] / "app" / "tools"

#: Placeholder limits for cases that assemble a registry directly.
LIMITS = ToolLimits(timeout_s=1.0, max_result_bytes=1024)

#: The write-class tools the shipped ``config/tools.yaml`` disables (T1.5).
DISABLED_WRITE_TOOLS = {
    "write_file": {"enabled": False},
    "edit_file": {"enabled": False},
    "delete_file": {"enabled": False},
    "move_file": {"enabled": False},
}


def build(
    specs: list[ToolSpec],
    *,
    tools: dict[str, Any] | None = None,
    defaults: dict[str, Any] | None = None,
    mcp_servers: list[Any] | None = None,
    version: int = 1,
) -> ToolRegistry:
    payload: dict[str, Any] = {
        "defaults": defaults or {},
        "tools": {**DISABLED_WRITE_TOOLS, **(tools or {})},
    }
    snapshot = make_snapshot(
        tools=tools_config(payload),
        mcp_servers=mcp_servers,
        version=version,
    )
    return ToolRegistry.build(snapshot, specs)


def limits_of(registry: ToolRegistry, name: str) -> ToolLimits:
    """The binding's limits, asserted present. ``limits()`` answers ``None`` for a
    tool that is not offered (that is the API T6.2 branches on); here we are
    asserting numbers, so the absence is a test-fixture error, not a case."""
    found = registry.limits(name)
    assert found is not None, f"{name} has no binding in this registry"
    return found


def warnings_on(registry: ToolRegistry, *, path: str | None = None) -> list[str]:
    return [
        i.message
        for i in registry.issues
        if i.level == "warning" and (path is None or i.path == path)
    ]


# ---------------------------------------------------------------------------
# A. enabled bits: what may be advertised at all
# ---------------------------------------------------------------------------


def test_disabled_builtin_never_reaches_the_catalog() -> None:
    """§4's whole point for the ``enabled`` bit: a registry that forgot the check
    hands a model a tool the operator turned off, and the model then spends turns
    calling something that must not exist."""
    registry = build(
        [
            builtin_spec("read_file"),
            builtin_spec("bash", kind=ToolKind.EXEC),
        ],
        tools={"bash": {"enabled": False}},
    )
    names = [tool.name for tool in registry.catalog()]
    assert names == ["read_file"]
    assert "bash" not in registry
    assert len(registry) == 1
    assert registry.names == ("read_file",)


def test_disabled_builtin_reports_who_disabled_it() -> None:
    """ "no such tool" and "disabled by configuration" are different instructions
    to the model: the second says stop retrying. The reason string also names the
    file, which is what makes an operator's "why can't it do X" answerable."""
    registry = build(
        [builtin_spec("bash", kind=ToolKind.EXEC)], tools={"bash": {"enabled": False}}
    )
    found = registry.lookup("bash")
    assert found.status == "disabled"
    assert found.binding is None
    assert "config/tools.yaml" in found.reason
    assert "tools.bash.enabled is false" in found.reason
    outcome = registry.validate_args("bash", '{"command": "ls"}')
    assert not outcome.ok and outcome.code == "disabled_tool"
    assert outcome.message == found.reason


def test_mcp_tool_follows_its_server_bit_not_tools_yaml() -> None:
    """ADR-007: the bridge that produced the tool stops existing when the server is
    disabled, so the server's bit *is* the tool's gate — and ``tools.yaml`` cannot
    name a remote tool anyway."""
    specs = [external_spec("mcp__docs__search"), external_spec("mcp__other__x")]
    on = build(specs, mcp_servers=[mcp_server("docs"), mcp_server("other")])
    assert [t.name for t in on.catalog()] == ["mcp__docs__search", "mcp__other__x"]

    off = build(
        specs, mcp_servers=[mcp_server("docs", enabled=False), mcp_server("other")]
    )
    assert [t.name for t in off.catalog()] == ["mcp__other__x"]
    reason = off.lookup("mcp__docs__search").reason
    assert "config/mcp.yaml" in reason and "docs" in reason

    absent = build(specs, mcp_servers=[mcp_server("other")])
    assert absent.lookup("mcp__docs__search").status == "disabled"


def test_plugin_tool_is_not_gated_by_the_builtin_catalog() -> None:
    """A plugin's gate belongs to whoever contributed it (plugins.yaml, T12.5);
    re-deciding it here would mean this layer knows a plugin grammar it must not
    depend on — same posture as ContextBuilder's filter."""
    registry = build([external_spec("deploy_app", namespace=ToolNamespace.PLUGIN)])
    assert [t.name for t in registry.catalog()] == ["deploy_app"]


def test_enabled_but_unregistered_is_reported_once_for_all_names() -> None:
    """With no builtin implementations yet (T6.5–T6.7 own them) this is the state
    of every boot. One aggregated warning instead of twelve: a wall of warnings
    teaches an operator to ignore the ones that matter, and the names — which are
    the actionable part — are all still listed."""
    registry = build([])
    catalog = [i for i in registry.issues if i.path == "tools"]
    assert len(catalog) == 1
    message = catalog[0].message
    assert "read_file" in message and "grep" in message and "bash" in message
    assert "write_file" not in message  # disabled in config: not an orphan
    assert catalog[0].source == "config/tools.yaml"
    assert registry.catalog() == ()
    assert registry.unimplemented == ()


def test_declared_without_a_handler_is_kept_out_and_named() -> None:
    """The half-landed tool (spec exists, implementation does not) must not be
    advertised: a call to it would cost a turn and return nothing the model can
    act on."""
    registry = build([builtin_spec("read_file", handler=None)])
    assert registry.catalog() == ()
    assert registry.unimplemented == ("read_file",)
    assert registry.lookup("read_file").status == "unimplemented"
    assert any("read_file" in m for m in warnings_on(registry, path="tools"))
    # Reported once, not twice: the orphan warning is about names with no spec at
    # all, and read_file has one (it just has no handler yet).
    orphan = next(
        i for i in registry.issues if "no implementation registered" in i.message
    )
    assert "read_file" not in orphan.message
    outcome = registry.validate_args("read_file", "{}")
    assert outcome.code == "unimplemented_tool"


def test_unknown_tool_lookup_names_the_absence() -> None:
    registry = build([builtin_spec("read_file")])
    found = registry.lookup("nope")
    assert found.status == "unknown" and "nope" in found.reason
    assert registry.validate_args("nope", "{}").code == "unknown_tool"


# ---------------------------------------------------------------------------
# B. clamping: tools.yaml may tighten, never break through
# ---------------------------------------------------------------------------


def test_hard_caps_cannot_be_broken_through() -> None:
    """The shipped ``config/tools.yaml`` header states the rule; this is where it is
    enforced. Values above a cap *parse* on purpose (:mod:`app.config.schema`), so
    a registry that passed them through would make the file's promise a lie — and a
    10-hour tool timeout is a run nobody can cancel inside."""
    registry = build(
        [builtin_spec("read_file")],
        tools={
            "read_file": {
                "timeout_s": TOOL_TIMEOUT_S_HARD_MAX * 5,
                "max_result_bytes": TOOL_RESULT_BYTES_HARD_MAX * 3,
            }
        },
    )
    limits = limits_of(registry, "read_file")
    assert limits is not None
    assert limits.timeout_s == TOOL_TIMEOUT_S_HARD_MAX
    assert limits.max_result_bytes == TOOL_RESULT_BYTES_HARD_MAX
    clamps = [m for m in warnings_on(registry) if "hard cap" in m]
    assert len(clamps) == 2, clamps
    assert any("timeout_s" in m for m in clamps)
    assert any("max_result_bytes" in m for m in clamps)


def test_clamp_warning_points_at_the_config_location() -> None:
    """An operator reads findings, not code: source + dotted path have to be
    enough to go edit the right line."""
    registry = build(
        [builtin_spec("bash", kind=ToolKind.EXEC)],
        tools={"bash": {"timeout_s": 999999.0}},
    )
    issue = next(i for i in registry.issues if "timeout_s" in i.message)
    assert issue.source == "config/tools.yaml"
    assert issue.path == "tools.bash.timeout_s"
    assert "999999.0" in issue.message and str(TOOL_TIMEOUT_S_HARD_MAX) in issue.message


def test_a_tools_yaml_entry_beats_the_defaults() -> None:
    registry = build(
        [builtin_spec("grep")],
        defaults={"timeout_s": 30.0, "max_result_bytes": 1024},
        tools={"grep": {"timeout_s": 5.0, "max_result_bytes": 4096}},
    )
    limits = limits_of(registry, "grep")
    assert (limits.timeout_s, limits.max_result_bytes) == (5.0, 4096)
    assert not warnings_on(registry, path="tools.grep.timeout_s")


def test_defaults_apply_when_an_entry_sets_nothing() -> None:
    registry = build([builtin_spec("grep")], defaults={"timeout_s": 30.0})
    assert limits_of(registry, "grep").timeout_s == 30.0


def test_the_tools_own_ceiling_beats_configuration() -> None:
    """A tool that cannot use more than 5 seconds (its handler would be killed by
    the sandbox anyway) must not be talked into a longer timeout by a config file —
    and the operator is told, because their file did not get its way."""
    registry = build(
        [builtin_spec("read_file", timeout_s=5.0, max_result_bytes=1024)],
        tools={"read_file": {"timeout_s": 600.0, "max_result_bytes": 1_000_000}},
    )
    limits = limits_of(registry, "read_file")
    assert (limits.timeout_s, limits.max_result_bytes) == (5.0, 1024)
    ceiling = [m for m in warnings_on(registry) if "own ceiling" in m]
    assert len(ceiling) == 2


def test_args_cap_gates_the_call_and_none_means_no_gate() -> None:
    registry = build(
        [builtin_spec("read_file")], tools={"read_file": {"max_args_bytes": 40}}
    )
    huge = json.dumps({"path": "x" * 200})
    outcome = registry.validate_args("read_file", huge)
    assert not outcome.ok and outcome.code == "args_too_large"
    # Both numbers are named — what the model sent and what we allow — because
    # "too large" alone gives it nothing to aim at on the retry.
    assert f"{len(huge.encode())} bytes" in outcome.message
    assert "40-byte limit" in outcome.message
    # Comfortably under: no complaint.
    assert registry.validate_args("read_file", '{"path": "a.py"}').ok

    unbounded = build([builtin_spec("read_file")])
    assert limits_of(unbounded, "read_file").max_args_bytes is None
    assert unbounded.validate_args("read_file", huge).ok


def test_args_cap_is_bounded_by_the_result_cap() -> None:
    """Asking the model for more argument bytes than we are willing to read back is
    not a limit anybody meant; the clamp says so."""
    registry = build(
        [builtin_spec("read_file")],
        tools={"read_file": {"max_args_bytes": TOOL_RESULT_BYTES_HARD_MAX * 2}},
    )
    assert limits_of(registry, "read_file").max_args_bytes == TOOL_RESULT_BYTES_HARD_MAX
    assert any("max_args_bytes" in m for m in warnings_on(registry))


def test_external_tools_inherit_the_defaults_only() -> None:
    """``tools.yaml`` cannot name a remote tool, so an MCP tool gets the global
    baseline; its own file's call timeout is TODO(T11.2)."""
    registry = build(
        [external_spec("mcp__docs__search")],
        defaults={"timeout_s": 17.0, "max_result_bytes": 2048},
        mcp_servers=[mcp_server("docs")],
    )
    limits = limits_of(registry, "mcp__docs__search")
    assert (limits.timeout_s, limits.max_result_bytes) == (17.0, 2048)


def test_within_limits_builds_without_findings() -> None:
    """The silent-majority case, checked explicitly: if every ordinary build
    carried warnings, nobody would read the ones that mean something."""
    registry = build(
        [builtin_spec("read_file")], tools={"read_file": {"timeout_s": 30.0}}
    )
    assert [i for i in registry.issues if i.path.startswith("tools.read_file")] == []


# ---------------------------------------------------------------------------
# C. refusals: a registry that would lie
# ---------------------------------------------------------------------------


def test_uncatalogued_builtin_name_is_refused() -> None:
    """``ToolCatalog`` is closed by design, so a name with no field has no enabled
    bit: it could never be turned off. Accepting it would make "capabilities are in
    the config files" (ADR-015) false for exactly one tool."""
    with pytest.raises(
        ToolRegistryError, match="neither enable nor disable it"
    ) as info:
        build([builtin_spec("rm_rf")])
    issue = next(i for i in info.value.issues if i.level == "error")
    assert issue.source == REGISTRY_SOURCE and issue.path == "tools.rm_rf"


def test_duplicate_names_are_refused_naming_every_namespace() -> None:
    """Names are the model's vocabulary and ``tool_call``'s audit key; keeping one
    silently would make the surviving behaviour depend on list order — the precise
    nondeterminism §3's invariant #6 forbids."""
    with pytest.raises(ToolRegistryError, match="declared 2 times") as info:
        build(
            [
                builtin_spec("read_file"),
                external_spec(
                    "read_file",
                    namespace=ToolNamespace.PLUGIN,
                ),
            ]
        )
    issue = next(i for i in info.value.issues if i.level == "error")
    assert "builtin" in issue.message and "plugin" in issue.message


def test_all_collisions_are_reported_in_one_pass() -> None:
    """Collect-don't-fail-fast (§4): one ``config-check`` run names every problem,
    not one per fix iteration."""
    with pytest.raises(ToolRegistryError) as info:
        build(
            [
                builtin_spec("read_file"),
                builtin_spec("read_file", description="second declaration"),
                builtin_spec("grep"),
                builtin_spec("grep", description="also second"),
            ]
        )
    errors = [i for i in info.value.issues if i.level == "error"]
    assert sorted(i.path for i in errors) == ["tools.grep", "tools.read_file"]


def test_error_carries_the_warnings_it_collected_too() -> None:
    """A refused build must still report the clamps the operator needs to see: the
    registry never installs, so nothing else would surface them."""
    with pytest.raises(ToolRegistryError) as info:
        build(
            [
                builtin_spec("rm_rf"),
                builtin_spec("bash", kind=ToolKind.EXEC),
            ],
            tools={"bash": {"timeout_s": TOOL_TIMEOUT_S_HARD_MAX * 2}},
        )
    assert any(i.level == "error" for i in info.value.issues)
    assert any(
        i.level == "warning" and "hard cap" in i.message for i in info.value.issues
    )


def test_plugin_may_not_impersonate_the_mcp_namespace() -> None:
    """A ``mcp__``-prefixed plugin tool would be gated by a server roster it is not
    on — so it would survive or vanish by accident rather than by decision."""
    with pytest.raises(ToolRegistryError, match="only the mcp namespace"):
        build([external_spec("mcp__fake__tool", namespace=ToolNamespace.PLUGIN)])


def test_mcp_name_shape_is_refused_before_the_registry_sees_it() -> None:
    """Construction is where an ungatable name dies: without a server half there is
    no enabled bit to consult."""
    with pytest.raises(ToolSpecError, match="mcp tools must be named"):
        ToolSpec.external(
            "mcp__docs", "d", ToolNamespace.MCP, ToolKind.READ, {"type": "object"}
        )


def test_builtin_description_over_budget_is_an_error() -> None:
    """A builtin's blurb is reviewed code: it gets shortened, not truncated, and
    never billed to every request of every run until someone fixes it."""
    with pytest.raises(ToolRegistryError, match="describes itself in"):
        build(
            [
                builtin_spec(
                    "read_file", description="x" * (TOOL_DESCRIPTION_MAX_CHARS + 1)
                )
            ]
        )


def test_builtin_schema_over_budget_is_an_error() -> None:
    """A 40 KB argument schema is a silent tax on every turn of every run; the
    finding names the tool whose file to fix."""
    wide = create_model(
        "Wide",
        __base__=type("Base", (BaseModel,), {"__config__": TOOL_ARGS_MODEL_CONFIG}),
        **{f"parameter_number_{i}": (int, 0) for i in range(1500)},  # type: ignore[arg-type]
    )
    schema_len = len(json.dumps(build_input_schema(wide)))
    assert schema_len > TOOL_SCHEMA_MAX_CHARS  # the fixture really is oversized
    with pytest.raises(ToolRegistryError, match="character"):
        build([builtin_spec("read_file", args_model=wide)])


def test_external_over_budget_is_dropped_with_a_warning() -> None:
    """Not ours to rewrite: an MCP server that ships a 50 KB description loses that
    tool, loudly, rather than every run of ours paying for it."""
    registry = build(
        [
            external_spec(
                "mcp__docs__search", description="y" * (TOOL_DESCRIPTION_MAX_CHARS + 5)
            )
        ],
        mcp_servers=[mcp_server("docs")],
    )
    assert registry.catalog() == ()
    dropped = [m for m in warnings_on(registry) if "excluded from the catalog" in m]
    assert len(dropped) == 1 and "mcp__docs__search" in dropped[0]
    assert registry.lookup("mcp__docs__search").status == "disabled"


# ---------------------------------------------------------------------------
# D. validate_args: the model's bytes become a handler's dict
# ---------------------------------------------------------------------------


def test_valid_arguments_are_returned_as_a_dict() -> None:
    registry = build([builtin_spec("read_file")])
    outcome = registry.validate_args("read_file", '{"path": "a.py", "limit": 3}')
    assert outcome.ok and outcome.code == "ok"
    assert outcome.args == {"path": "a.py", "offset": 0, "limit": 3}


def test_quoted_numbers_are_coerced_and_invention_is_named() -> None:
    """Lax on quoting (a model writing ``"limit": "3"`` means 3), strict on unknown
    keys (a parameter nobody declared must be reported, not dropped)."""
    registry = build([builtin_spec("read_file")])
    assert (
        registry.validate_args("read_file", '{"path": "a", "limit": "3"}').args["limit"]
        == 3
    )
    bad = registry.validate_args("read_file", '{"path": "a", "limitt": 3}')
    assert not bad.ok and bad.code == "args_invalid"
    assert "limitt" in bad.message and "extra" in bad.message.lower()


def test_empty_argument_string_means_no_arguments() -> None:
    """§4/T4.1: some gateways send ``""`` and others ``"{}"`` for the same
    argument-free call. Both reach the args_model, which decides whether that is
    acceptable — the transport does not get to have an opinion."""
    registry = build(
        [
            builtin_spec("list_dir", args_model=NoArgs),
            builtin_spec("read_file"),
        ]
    )
    assert registry.validate_args("list_dir", "").ok
    assert registry.validate_args("list_dir", "   ").ok
    assert registry.validate_args("list_dir", "{}").ok
    missing = registry.validate_args("read_file", "")
    assert not missing.ok and missing.code == "args_invalid"
    assert "path" in missing.message


def test_malformed_argument_payloads_are_classified() -> None:
    registry = build([builtin_spec("read_file")])
    assert registry.validate_args("read_file", "{not json").code == "args_not_json"
    assert registry.validate_args("read_file", "[1,2]").code == "args_not_object"
    assert registry.validate_args("read_file", '"a string"').code == "args_not_object"
    assert registry.validate_args("read_file", "null").code == "args_not_object"


def test_stored_mapping_form_is_accepted() -> None:
    """T6.2/T8 replay read ``tool_call.args_json`` back as a mapping; the same
    validation must apply to a row as to a stream, or a repaired run skips the
    checks that produced the row."""
    registry = build([builtin_spec("read_file")])
    assert registry.validate_args("read_file", {"path": "a.py"}).args["path"] == "a.py"
    assert registry.validate_args("read_file", {"nope": 1}).code == "args_invalid"


def test_arguments_that_cannot_be_serialized_are_refused() -> None:
    """The mapping form can carry what JSON cannot. T6.2 writes these bytes to
    ``tool_call.args_json`` and the loop re-sends them to the provider, so a value
    that cannot be serialized is a malformed call — refused here rather than
    discovered at the audit row, mid-run."""
    registry = build([builtin_spec("read_file")])
    outcome = registry.validate_args("read_file", {"path": object()})
    assert not outcome.ok and outcome.code == "args_not_json"
    assert "not JSON-serializable" in outcome.message
    # Also for a remote tool, which has no local model to reject it instead.
    external = build(
        [external_spec("mcp__docs__search")], mcp_servers=[mcp_server("docs")]
    )
    assert (
        external.validate_args("mcp__docs__search", {"q": object()}).code
        == "args_not_json"
    )


def test_validated_args_are_the_json_shaped_dump() -> None:
    """The dict the handler sees must be byte-identical to what T6.2 records in
    ``tool_call.args_json``, or the audit row and the call disagree about what an
    enum or a datetime looked like."""

    class Mode(StrEnum):
        FULL = "full"
        SAFE = "safe"

    class Args(BaseModel):
        model_config = TOOL_ARGS_MODEL_CONFIG
        when: dt.datetime
        mode: Mode
        nested: ReadFileArgs

    registry = build([builtin_spec("bash", kind=ToolKind.EXEC, args_model=Args)])
    outcome = registry.validate_args(
        "bash",
        json.dumps(
            {
                "when": "2026-11-30T10:00:00",
                "mode": "safe",
                "nested": {"path": "a"},
            }
        ),
    )
    assert outcome.ok
    assert outcome.args["when"] == "2026-11-30T10:00:00"
    assert outcome.args["mode"] == "safe"
    assert json.dumps(outcome.args)  # serializable, so the audit row cannot fail
    assert outcome.args["nested"]["offset"] == 0


def test_external_tools_validate_without_a_local_model() -> None:
    """No ``args_model`` for a remote tool (its schema is the contract), so the
    arguments pass through unvalidated rather than being guessed at by a validator
    we do not have."""
    registry = build(
        [external_spec("mcp__docs__search")], mcp_servers=[mcp_server("docs")]
    )
    outcome = registry.validate_args("mcp__docs__search", '{"q": "x", "extra": 1}')
    assert outcome.ok and outcome.args == {"q": "x", "extra": 1}
    # Nonsense JSON is still nonsense.
    assert registry.validate_args("mcp__docs__search", "nope{").code == "args_not_json"


def test_a_raising_field_validator_still_produces_a_result() -> None:
    """A custom validator that raises the wrong exception type must not escape into
    the run as an internal error: bad arguments are never our exception, and a
    model that gets one should still be told what was wrong."""

    class Odd(BaseModel):
        model_config = TOOL_ARGS_MODEL_CONFIG
        path: str

        @field_validator("path")
        @classmethod
        def _boom(cls, value: str) -> str:
            raise RuntimeError("bug in the validator")

    registry = build([builtin_spec("read_file", args_model=Odd)])
    outcome = registry.validate_args("read_file", '{"path": "a"}')
    assert not outcome.ok and outcome.code == "args_invalid"
    assert "bug in the validator" in outcome.message


def test_rejection_messages_are_bounded_and_readable() -> None:
    """The message goes into the model's context and is re-sent every later turn
    (§8.5), so it is capped — and it must still name the field."""
    registry = build([builtin_spec("read_file")])
    payload = {"path": 5, "offset": -1, "limit": "abc"}
    outcome = registry.validate_args("read_file", json.dumps(payload))
    assert outcome.code == "args_invalid"
    assert outcome.errors and all(":" in line for line in outcome.errors)
    assert len(outcome.message) < 1500
    assert outcome.args == {}  # a rejected call never hands the handler half a dict


# ---------------------------------------------------------------------------
# E. the registry as a value
# ---------------------------------------------------------------------------


def test_catalog_projects_only_the_wire_fields() -> None:
    """§4: name, description, schema and nothing else — the policy a tool is
    subject to (kind, read_only, namespace, limits) must not be described to the
    model that is trying to get around it."""
    registry = build([builtin_spec("read_file", read_only=True, concurrency_safe=True)])
    tool = registry.catalog()[0]
    assert {k for k in vars(tool)} == {"name", "description", "input_schema"}
    assert tool.name == "read_file" and tool.input_schema["type"] == "object"


def test_catalog_is_sorted_and_independent_of_provider_order() -> None:
    """Prompt bytes must not churn between two generations declaring the same
    tools: an arbitrary order would make §4's "same snapshot renders
    byte-identically" untestable and break prompt caching for nothing."""
    specs = [
        builtin_spec("grep"),
        builtin_spec("read_file"),
        builtin_spec("list_dir"),
    ]
    forward = build(list(specs))
    reverse = build(list(reversed(specs)))
    assert [t.name for t in forward.catalog()] == ["grep", "list_dir", "read_file"]
    assert [t.name for t in reverse.catalog()] == [t.name for t in forward.catalog()]
    assert json.dumps(
        [vars(t) for t in reverse.catalog()], sort_keys=True, default=str
    ) == (json.dumps([vars(t) for t in forward.catalog()], sort_keys=True, default=str))


def test_catalog_sorts_the_bindings_not_the_dict_order() -> None:
    """The build inserts in sorted order, so :meth:`catalog`'s own sort looks
    redundant. It is not: a registry is a plain value that can be constructed or
    filtered elsewhere, and the prompt bytes a run produces must not depend on how
    a dict happened to be built."""
    bindings = {
        "read_file": ToolBinding(spec=builtin_spec("read_file"), limits=LIMITS),
        "grep": ToolBinding(
            spec=builtin_spec("grep", args_model=NoArgs), limits=LIMITS
        ),
    }
    registry = ToolRegistry(config_version=1, bindings=bindings)
    assert list(bindings) == ["read_file", "grep"]
    assert [t.name for t in registry.catalog()] == ["grep", "read_file"]


def test_registry_belongs_to_one_generation() -> None:
    """Invariant #6: a reload builds a *new* registry; a run holding the old one
    keeps its old numbers. Nothing may reach back and retighten a live run."""
    loose = build(
        [builtin_spec("read_file")], tools={"read_file": {"timeout_s": 10.0}}, version=1
    )
    tight = build(
        [builtin_spec("read_file")],
        tools={"read_file": {"timeout_s": 2.0, "max_result_bytes": 64}},
        version=2,
    )
    assert loose.config_version == 1 and tight.config_version == 2
    assert limits_of(loose, "read_file").timeout_s == 10.0
    assert limits_of(tight, "read_file").timeout_s == 2.0
    assert limits_of(tight, "read_file").max_result_bytes == 64
    # and the first is untouched by the second build
    assert limits_of(loose, "read_file").timeout_s == 10.0


def test_bindings_are_read_only_views() -> None:
    """The object is handed to a run's whole task tree; a stray ``registry.bindings
    .clear()`` from a future milestone would silently empty a live run's catalog."""
    registry = build([builtin_spec("read_file")])
    with pytest.raises(TypeError):
        registry.bindings["x"] = None  # type: ignore[index]


def test_build_registry_is_the_same_entry_point() -> None:
    snapshot = make_snapshot(tools=tools_config({"tools": dict(DISABLED_WRITE_TOOLS)}))
    one = build_registry(snapshot, [builtin_spec("read_file")])
    two = ToolRegistry.build(snapshot, [builtin_spec("read_file")])
    assert one.names == two.names == ("read_file",)


def test_get_and_len_agree_with_bindings() -> None:
    registry = build(
        [builtin_spec("read_file"), builtin_spec("grep", args_model=NoArgs)]
    )
    assert set(registry.bindings) == set(registry.names)
    binding = registry.get("read_file")
    assert binding is not None and binding.spec.args_model is ReadFileArgs
    assert registry.get("absent") is None and registry.limits("absent") is None
    assert len(registry) == 2


# ---------------------------------------------------------------------------
# F. layering guard: the edge the first tool implementation would open
# ---------------------------------------------------------------------------

#: Banned across the whole package: the layers that *consume* the tool layer.
#: If the registry or dispatcher imported them, the cycle would be broken by
#: whichever milestone noticed first, and the tool layer would stop being testable
#: without a booted app. Same posture as ``test_agent_context.py``'s guard, which
#: forbids the reverse edge (context may not pre-empt the registry's authority).
#:
#: ``app.tools.base`` re-exports ``MCP_TOOL_PREFIX``/``mcp_server_of`` by
#: *importing* them from ``app.agent.model`` — that is the one intended edge, so
#: ``app.agent.model`` is deliberately absent from this list.
_BANNED_IMPORT_PREFIXES = (
    "app.agent.loop",
    "app.agent.context",
    "app.agent.runner",
    "app.agent.sse",
    "app.agent.assembly",
    "app.api",
    "app.sandbox",
    "app.hitl",
    "app.permissions",
    "app.hooks",
    "fastapi",
)

#: Banned in the *pure* modules only. ``base``/``registry`` are the config-shaped
#: layers: they must stay computable with no database and no event loop, which is
#: what lets config-check and T6.1's unit cases assert on a snapshot alone.
#: ``dispatcher.py`` is exempt by definition — T6.2's own task text is "`tool_call`
#: 行写入", so persistence is its job.
_PURE_MODULES = ("__init__.py", "base.py", "registry.py")
_PURE_BANNED = _BANNED_IMPORT_PREFIXES + ("app.db",)

#: ``subprocess``/``socket``/``platform`` are banned package-wide because T6.3/T6.4
#: own execution and the sandbox: a tool layer that shells out on its own would
#: bypass the container entirely — the one mistake worth paying for here.
_BANNED_STDLIB = {"subprocess", "socket", "platform"}


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    return imported


@pytest.mark.parametrize(
    "path", sorted(p.relative_to(TOOLS_DIR) for p in TOOLS_DIR.rglob("*.py"))
)
def test_tool_layer_does_not_reach_back_into_the_runtime(path: Path) -> None:
    """Every module of the package, subpackages included — T6.5 opened the first of
    them, and an implementation is exactly where a `subprocess` import would creep
    in (a tool that shells out on its own bypasses the container entirely)."""
    imported = _imports(TOOLS_DIR / path)
    offenders = [m for m in imported if m.startswith(_BANNED_IMPORT_PREFIXES)]
    assert not offenders, f"app/tools/{path} imports the runtime it serves: {offenders}"
    assert not imported & _BANNED_STDLIB, (
        f"app/tools/{path}: {imported & _BANNED_STDLIB}"
    )


@pytest.mark.parametrize("filename", _PURE_MODULES)
def test_pure_layers_stay_pure(filename: str) -> None:
    """No repositories in the two layers whose entire value is being a pure
    function of a snapshot — and no ``sqlite3``/``os`` either, since a DB import is
    how "pure" quietly stops being true."""
    imported = _imports(TOOLS_DIR / filename)
    offenders = [m for m in imported if m.startswith(_PURE_BANNED)]
    assert not offenders, f"app/tools/{filename} is not pure: {offenders}"
    assert not imported & {"sqlite3", "os", "httpx"}, (
        f"app/tools/{filename} reached for an effect: "
        f"{imported & {'sqlite3', 'os', 'httpx'}}"
    )
