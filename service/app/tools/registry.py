"""Which tools a run may call, and under what limits (docs/plan.md T6.1; §4).

:class:`ToolRegistry` is a pure function of ``(ConfigSnapshot, [ToolSpec])``,
built once per config generation and held by whoever assembles a run (T6.8's
wiring; §3's invariant #6 — a reload swaps the *next* generation's registry and
cannot tear this one). Nothing here reads files, opens a database or touches the
network, which is what makes all of M6's policy testable against fixture specs
before a single tool implementation exists.

Why the registry, and not each tool, owns these four decisions
--------------------------------------------------------------
* **``enabled``.** ``tools.yaml`` gates builtins, ``mcp.yaml`` gates a server's
  tools (ADR-007: the bridge that produced them stops existing when the operator
  disables it), and a plugin's gate belongs to whoever contributed it (T12.5).
  A tool that could answer its own gating is a tool that enables itself.
* **Clamping.** ``timeout_s``/``max_result_bytes``/``max_args_bytes`` resolve as
  ``min(tool ceiling, tools.yaml entry, tools.yaml defaults, hard cap)``. The hard
  caps (:data:`TOOL_TIMEOUT_S_HARD_MAX`, :data:`TOOL_RESULT_BYTES_HARD_MAX`) are
  code constants and the shipped ``tools.yaml`` says so out loud: an operator may
  tighten, never break through. Values above a cap *parse* fine by design
  (:mod:`app.config.schema`), so the clamp — and its warning — is this layer's
  job, and passing them through silently would make ``tools.yaml`` a lie.
* **Servability.** A spec with ``handler=None`` (config declares it, this build
  has not implemented it yet — true of every builtin until T6.5 lands) is
  excluded, so a catalog never advertises a call nobody can serve. The exclusion
  is reported, not hidden: see :attr:`ToolRegistry.unimplemented`.
* **Namespace integrity.** A tool name is the model's vocabulary, the permission
  grammar's subject (ADR-009) and ``tool_call``'s audit key all at once, so a
  collision or a prefix claimed by the wrong namespace is an error — and every
  finding is *collected* before the raise (§4's collect-don't-fail-fast
  contract): :class:`ToolRegistryError` reports the whole picture in one pass.

Ordering is part of the contract
--------------------------------
:meth:`ToolRegistry.catalog` sorts by name. ``ModelRequest`` carries these bytes
to the provider and ContextBuilder renders the tool section from them, so an
unstable order would change a run's prompt between two generations declaring the
same tools — and §4's "same snapshot renders byte-identically" would stop being
testable.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Final, Literal

from pydantic import ValidationError

from app.agent.model import ModelTool
from app.config.issue import ConfigIssue
from app.config.schema import (
    BUILTIN_TOOL_NAMES,
    TOOL_RESULT_BYTES_HARD_MAX,
    TOOL_TIMEOUT_S_HARD_MAX,
    ToolEntry,
)
from app.config.snapshot import ConfigSnapshot
from app.tools.base import (
    MCP_TOOL_PREFIX,
    ArgsCode,
    ArgsOutcome,
    ToolContractError,
    ToolLimits,
    ToolNamespace,
    ToolSpec,
    format_validation_error,
    mcp_server_of,
)

__all__ = [
    "TOOL_DESCRIPTION_MAX_CHARS",
    "TOOL_SCHEMA_MAX_CHARS",
    "LookupStatus",
    "ToolBinding",
    "ToolLimits",
    "ToolLookup",
    "ToolRegistry",
    "ToolRegistryError",
]

#: Findings about declarations rather than about a document (the ``<store>``
#: precedent in :mod:`app.config.snapshot`): the authority is code, so no config
#: path can be named.
REGISTRY_SOURCE: Final = "<tool-registry>"

#: Budget guards for text that is re-sent in *every* request of a run. A builtin
#: over either limit is a bug in its own file (error); an MCP server's tool is not
#: ours to rewrite, so it is dropped with a warning rather than billing the whole
#: session to a description nobody read.
TOOL_DESCRIPTION_MAX_CHARS: Final = 2000
TOOL_SCHEMA_MAX_CHARS: Final = 32_768

LookupStatus = Literal["ready", "disabled", "unimplemented", "unknown"]

#: ``lookup``'s negatives, translated to the codes ``validate_args`` reports.
_NOT_READY: Final[dict[str, ArgsCode]] = {
    "disabled": "disabled_tool",
    "unimplemented": "unimplemented_tool",
    "unknown": "unknown_tool",
}


class ToolRegistryError(ToolContractError):
    """Building a registry was refused.

    Carries every finding collected during the pass (errors *and* warnings), so
    one ``config-check`` run names all the problems instead of one per fix
    iteration. Not an ``AppError``: this is a build-time refusal, and if it ever
    reaches an HTTP caller it is our bug, already covered by the generic 500.
    """

    def __init__(self, issues: Sequence[ConfigIssue]) -> None:
        self.issues: tuple[ConfigIssue, ...] = tuple(issues)
        errors = [i for i in self.issues if i.level == "error"]
        super().__init__(
            "tool registry refused: "
            + "; ".join(f"{i.source}[{i.path}] {i.message}" for i in errors)
        )


@dataclass(frozen=True)
class ToolBinding:
    """A spec that survived this generation's policy, with its resolved limits."""

    spec: ToolSpec
    limits: ToolLimits


@dataclass(frozen=True)
class ToolLookup:
    """:meth:`ToolRegistry.lookup`'s answer, with a reason for the negatives.

    ``reason`` is what T6.2 turns into a tool result: "no such tool" and "this
    tool is disabled by configuration" are different instructions to the model —
    the second says stop retrying, the first says the name was wrong.
    """

    status: LookupStatus
    binding: ToolBinding | None = None
    reason: str = ""


@dataclass(frozen=True)
class ToolRegistry:
    """The callable tool set of one config generation (§4).

    The mappings are populated by :meth:`build` and never mutated afterwards (the
    object is frozen and belongs to one snapshot generation), so any await site
    may read it without a lock.
    """

    config_version: int
    #: name -> binding, for tools this build can actually serve.
    bindings: Mapping[str, ToolBinding] = field(default_factory=dict)
    #: name -> why it was not offered: a ``tools.yaml``/``mcp.yaml`` bit, or this
    #: build's text budget excluding a remote tool's own declaration.
    disabled: Mapping[str, str] = field(default_factory=dict)
    #: names declared as specs but without a handler — registered, unservable.
    unimplemented: tuple[str, ...] = ()
    #: Warnings that survived into a usable registry (clamps, exclusions).
    issues: tuple[ConfigIssue, ...] = ()

    @classmethod
    def build(cls, snapshot: ConfigSnapshot, specs: Sequence[ToolSpec]) -> ToolRegistry:
        """Resolve *specs* against *snapshot* (§4's "由 snapshot 构建").

        Raises:
            ToolRegistryError: a builtin is not in the catalog (so nothing could
                ever disable it), two specs share a name, a namespace claims
                another's prefix, or a builtin blows the per-request text budget.
        """
        return _Builder(snapshot, specs).run()

    # --- reading ----------------------------------------------------------

    def __len__(self) -> int:
        return len(self.bindings)

    def __contains__(self, name: object) -> bool:
        return name in self.bindings

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self.bindings))

    def get(self, name: str) -> ToolBinding | None:
        return self.bindings.get(name)

    def limits(self, name: str) -> ToolLimits | None:
        binding = self.bindings.get(name)
        return None if binding is None else binding.limits

    def lookup(self, name: str) -> ToolLookup:
        """Four answers, because four different model-facing messages follow."""
        binding = self.bindings.get(name)
        if binding is not None:
            return ToolLookup(status="ready", binding=binding)
        if name in self.disabled:
            return ToolLookup(status="disabled", reason=self.disabled[name])
        if name in self.unimplemented:
            return ToolLookup(
                status="unimplemented",
                reason=(
                    f"{name} is enabled in configuration but not implemented in "
                    "this build"
                ),
            )
        return ToolLookup(
            status="unknown", reason=f"there is no tool named {name!r} in this build"
        )

    def catalog(self) -> tuple[ModelTool, ...]:
        """The provider-facing projection (§4: exactly name/description/schema).

        Everything else the registry knows — namespace, kind, ``read_only``,
        limits, the args model — stays off the wire on purpose: describing the
        policy to the model is describing what it is trying to get around.
        """
        return tuple(
            ModelTool(
                name=name,
                description=self.bindings[name].spec.description,
                input_schema=self.bindings[name].spec.input_schema,
            )
            for name in sorted(self.bindings)
        )

    # --- argument validation ---------------------------------------------

    def validate_args(self, name: str, raw: str | Mapping[str, Any]) -> ArgsOutcome:
        """Turn what the model streamed into the dict a handler may assume.

        Accepts the wire form (JSON text, possibly ``""`` meaning "no arguments")
        and the stored form (a mapping, e.g. a replayed ``tool_call.args_json``).
        Nothing raises: an invalid call is an ordinary turn outcome (T6.2 records
        it as ``tool_call.failed``), the model gets one chance to correct itself,
        and the run's failure taxonomy stays in :mod:`app.agent.loop`.
        """
        found = self.lookup(name)
        if found.status != "ready":
            return ArgsOutcome(
                ok=False, code=_NOT_READY[found.status], message=found.reason
            )
        assert found.binding is not None  # narrowed by status == "ready"
        binding = found.binding

        if isinstance(raw, str):
            text = raw
            stripped = raw.strip()
            if not stripped:
                # §4/T4.1: some gateways send "" and others "{}" for the same
                # argument-free call. Both mean "no arguments"; whether that is
                # acceptable is the args_model's decision (required fields).
                data: dict[str, Any] = {}
            else:
                try:
                    parsed = json.loads(stripped)
                except ValueError as exc:
                    return ArgsOutcome(
                        ok=False,
                        code="args_not_json",
                        message=(
                            f"arguments for {name} are not valid JSON ({exc}); "
                            "send a single JSON object"
                        ),
                    )
                if not isinstance(parsed, dict):
                    return ArgsOutcome(
                        ok=False,
                        code="args_not_object",
                        message=(
                            f"arguments for {name} must be a JSON object, not "
                            f"{type(parsed).__name__}"
                        ),
                    )
                data = parsed
        else:
            # A mapping is the *stored* form (a replayed tool_call.args_json) or a
            # test's convenience. Either way it has to survive serialization: T6.2
            # writes these bytes to the audit row and the loop puts them back in
            # front of the provider, so an unrepresentable value is a malformed
            # call, not something to hand a handler and discover later.
            if not _serializable(raw):
                return ArgsOutcome(
                    ok=False,
                    code="args_not_json",
                    message=(
                        f"arguments for {name} contain a value that is not "
                        "JSON-serializable"
                    ),
                )
            data = dict(raw)
            text = json.dumps(data)

        cap = binding.limits.max_args_bytes
        if cap is not None:
            size = len(text.encode())
            if size > cap:
                return ArgsOutcome(
                    ok=False,
                    code="args_too_large",
                    message=(
                        f"arguments for {name} are {size} bytes, over this "
                        f"build's {cap}-byte limit; shorten them (write the "
                        "payload to a file and pass the path)"
                    ),
                )

        if binding.spec.args_model is None:
            # An MCP/plugin tool: the schema we do not own IS the contract, and
            # re-checking it without a validator would only guess at the
            # server's intent. Structural validity was enforced at construction.
            return ArgsOutcome(ok=True, code="ok", args=dict(data))

        try:
            model = binding.spec.args_model.model_validate(data)
        except ValidationError as exc:
            lines = format_validation_error(exc)
            return ArgsOutcome(
                ok=False,
                code="args_invalid",
                message=f"arguments for {name} are invalid:\n" + "\n".join(lines),
                errors=lines,
            )
        # A field validator that raised something other than ValueError would
        # otherwise escape into the run as an internal error: the model's bad
        # arguments are never our exception, so report and move on.
        except Exception as exc:  # noqa: BLE001 - by design, see above
            return ArgsOutcome(
                ok=False,
                code="args_invalid",
                message=f"arguments for {name} are invalid: {exc}",
                errors=(str(exc),),
            )
        # ``mode="json"``: the dict handed to the handler is byte-for-byte what
        # T6.2 records in tool_call.args_json, so the audit row and the call
        # cannot disagree about what a datetime or an enum looked like.
        return ArgsOutcome(ok=True, code="ok", args=model.model_dump(mode="json"))


def _serializable(data: Mapping[str, Any]) -> bool:
    try:
        json.dumps(dict(data))
    except (TypeError, ValueError):
        return False
    return True


# ---------------------------------------------------------------------------
# the build
# ---------------------------------------------------------------------------


def _clamp(
    *,
    label: str,
    name: str,
    configured: float,
    config_path: str,
    ceiling: float | None,
    hard_max: float,
    issues: list[ConfigIssue],
    source: str,
) -> float:
    """``min(configured, ceiling, hard_max)``, with a finding for every clamp.

    Both clamps are reported because both mean the operator's file did not get
    its way: one by our hard cap (not negotiable, so name the cap), one by the
    tool's own ceiling (a code decision they may disagree with — name that too).
    """
    value = configured
    if ceiling is not None and ceiling < value:
        issues.append(
            ConfigIssue.warning(
                source,
                config_path,
                f"{name}: {label} {value} exceeds the tool's own ceiling of "
                f"{ceiling}; the effective value is {ceiling}",
            )
        )
        value = ceiling
    if value > hard_max:
        issues.append(
            ConfigIssue.warning(
                source,
                config_path,
                f"{name}: {label} {value} exceeds this build's hard cap of "
                f"{hard_max}; the effective value is {hard_max}",
            )
        )
        value = hard_max
    return value


class _Builder:
    """One pass of :meth:`ToolRegistry.build`.

    A class rather than a long function because the pass threads four mutually
    dependent accumulators (findings, bindings, the disabled set, the
    unimplemented set) that every helper would otherwise take as arguments.
    """

    def __init__(self, snapshot: ConfigSnapshot, specs: Sequence[ToolSpec]) -> None:
        self.snapshot = snapshot
        self.specs = list(specs)
        self.issues: list[ConfigIssue] = []
        self.errors: list[ConfigIssue] = []
        self.bindings: dict[str, ToolBinding] = {}
        self.disabled: dict[str, str] = {}
        self.unimplemented: list[str] = []
        self.tools_source = snapshot.source_for("tools.yaml")
        self.mcp_source = snapshot.source_for("mcp.yaml")

    # -- accumulating -----------------------------------------------------

    def _error(self, source: str, path: str, message: str) -> None:
        self.errors.append(ConfigIssue.error(source, path, message))

    def _entry(self, name: str) -> ToolEntry | None:
        """The ``tools.yaml`` entry for a catalogued builtin name."""
        return getattr(self.snapshot.tools.tools, name, None)

    # -- policy -----------------------------------------------------------

    def _limits(self, spec: ToolSpec, entry: ToolEntry | None) -> ToolLimits:
        defaults = self.snapshot.tools.defaults
        if entry is not None and entry.timeout_s is not None:
            timeout = entry.timeout_s
            timeout_path = f"tools.{spec.name}.timeout_s"
        else:
            timeout = defaults.timeout_s
            timeout_path = "defaults.timeout_s"
        if entry is not None and entry.max_result_bytes is not None:
            size = entry.max_result_bytes
            size_path = f"tools.{spec.name}.max_result_bytes"
        else:
            size = defaults.max_result_bytes
            size_path = "defaults.max_result_bytes"
        if entry is not None and entry.max_args_bytes is not None:
            args: int | None = entry.max_args_bytes
            args_path = f"tools.{spec.name}.max_args_bytes"
        else:
            args = defaults.max_args_bytes
            args_path = "defaults.max_args_bytes"

        # An external tool's knobs come from `defaults` alone: tools.yaml is the
        # builtin catalog and cannot name a remote tool (mcp.yaml's own call
        # timeout is TODO(T11.2)).
        source = self.tools_source if entry is not None else REGISTRY_SOURCE
        timeout_v = _clamp(
            label="timeout_s",
            name=spec.name,
            configured=float(timeout),
            config_path=timeout_path,
            ceiling=spec.timeout_s,
            hard_max=TOOL_TIMEOUT_S_HARD_MAX,
            issues=self.issues,
            source=source,
        )
        if spec.self_bounded and entry is not None and entry.timeout_s is not None:
            # T8.3. A self-bounded tool's wait is bounded by its own durable deadline
            # (the interrupt row's ``timeout_at``), so the dispatcher never consults this
            # number for it — and an operator who wrote one to cap "how long the agent may
            # ask" would be config'd into a false sense of it. Reported rather than
            # silently ignored: every other way this file's value is overridden says so.
            self.issues.append(
                ConfigIssue.warning(
                    source,
                    timeout_path,
                    f"{spec.name} bounds its own wait (ToolSpec.self_bounded), so "
                    f"timeout_s {timeout} does not limit how long it can wait; the "
                    "deadline belongs to the wait (an interrupt row's timeout_at, or a "
                    "subagent's own budget)",
                )
            )
        size_v = _clamp(
            label="max_result_bytes",
            name=spec.name,
            configured=float(size),
            config_path=size_path,
            ceiling=float(spec.max_result_bytes) if spec.max_result_bytes else None,
            hard_max=float(TOOL_RESULT_BYTES_HARD_MAX),
            issues=self.issues,
            source=source,
        )
        args_v: int | None = None
        if args is not None:
            # The result cap bounds the argument cap too: a tool allowed arguments
            # larger than its own output is a typo, and asking the model for more
            # bytes than we will read back is not a limit anyone meant.
            args_v = int(
                _clamp(
                    label="max_args_bytes",
                    name=spec.name,
                    configured=float(args),
                    config_path=args_path,
                    ceiling=None,
                    hard_max=float(TOOL_RESULT_BYTES_HARD_MAX),
                    issues=self.issues,
                    source=source,
                )
            )
        return ToolLimits(
            timeout_s=timeout_v,
            max_result_bytes=int(size_v),
            max_args_bytes=args_v,
        )

    def _budget(self, spec: ToolSpec) -> str | None:
        """Per-request text budget. ``None`` = within it, else the exclusion reason.

        Two policies, split by who owns the text: a builtin's blurb and schema are
        reviewed code, so blowing the budget is an *error* someone must fix; a
        remote server's is input we cannot edit, so the tool is *dropped* with a
        warning and kept in :attr:`ToolRegistry.disabled` — the model then gets an
        accurate refusal instead of an "unknown tool" that suggests a typo.
        """
        desc_len = len(spec.description)
        schema_len = len(json.dumps(dict(spec.input_schema)))
        over_desc = desc_len > TOOL_DESCRIPTION_MAX_CHARS
        over_schema = schema_len > TOOL_SCHEMA_MAX_CHARS
        if spec.namespace is ToolNamespace.BUILTIN:
            if over_desc:
                self._error(
                    REGISTRY_SOURCE,
                    f"tools.{spec.name}.description",
                    f"builtin tool {spec.name} describes itself in {desc_len} "
                    f"characters (cap {TOOL_DESCRIPTION_MAX_CHARS}): a builtin's "
                    "blurb is reviewed code — make it shorter",
                )
                return f"builtin description over budget ({desc_len} chars)"
            if over_schema:
                self._error(
                    REGISTRY_SOURCE,
                    f"tools.{spec.name}.input_schema",
                    f"builtin tool {spec.name} declares a {schema_len}-character "
                    f"schema (cap {TOOL_SCHEMA_MAX_CHARS}): it would be re-sent on "
                    "every turn of every run",
                )
                return f"builtin schema over budget ({schema_len} bytes)"
            return None
        if over_desc or over_schema:
            self.issues.append(
                ConfigIssue.warning(
                    REGISTRY_SOURCE,
                    f"tools.{spec.name}",
                    f"{spec.namespace.value} tool {spec.name} exceeds the "
                    f"description/schema budget ({desc_len}/"
                    f"{TOOL_DESCRIPTION_MAX_CHARS} chars, {schema_len}/"
                    f"{TOOL_SCHEMA_MAX_CHARS} bytes) and is excluded from the "
                    "catalog: that text is not ours to shorten",
                )
            )
            return (
                f"excluded by this build's per-request text budget "
                f"({desc_len} description chars, {schema_len} schema bytes)"
            )
        return None

    def _gate(self, spec: ToolSpec) -> str | None:
        """Namespace + enablement policy. ``None`` = callable; else the reason."""
        if spec.namespace is ToolNamespace.BUILTIN:
            if spec.name not in BUILTIN_TOOL_NAMES:
                # ToolCatalog is closed by design (its own docstring: a name not
                # listed there cannot be configured into existence). Without a
                # field there is no enabled bit, so nothing could ever turn this
                # tool off — the gate tools.yaml promises would be a lie.
                self._error(
                    REGISTRY_SOURCE,
                    f"tools.{spec.name}",
                    f"builtin tool {spec.name} is not in the builtin catalog, so "
                    "tools.yaml can neither enable nor disable it",
                )
                return "not a catalogued builtin"
            entry = self._entry(spec.name)
            if entry is not None and not entry.enabled:
                return f"{self.tools_source} tools.{spec.name}.enabled is false"
            return None
        if spec.namespace is ToolNamespace.MCP:
            server = mcp_server_of(spec.name)
            assert server is not None  # ToolSpec refuses an unparsable mcp name
            enabled = {s.name for s in self.snapshot.mcp.servers if s.enabled}
            if server not in enabled:
                # The rule ContextBuilder also applies defensively: the bridge
                # that produced this tool stops existing once the server is off.
                return (
                    f"{self.mcp_source} server {server!r} is not enabled in this "
                    "generation"
                )
            return None
        # plugin: gated by whoever contributed it (plugins.yaml, T12.5). What is
        # enforced here is that it does not impersonate another namespace — a
        # mcp__-prefixed plugin tool would be gated by a server roster it is not
        # on, so it would survive or vanish by accident rather than by decision.
        if spec.name.startswith(MCP_TOOL_PREFIX):
            self._error(
                REGISTRY_SOURCE,
                f"tools.{spec.name}",
                "only the mcp namespace may use the mcp__ prefix (that prefix is "
                "gated by mcp.yaml, which does not know this tool)",
            )
            return "plugin tool claims the mcp__ prefix"
        return None

    # -- the pass ---------------------------------------------------------

    def run(self) -> ToolRegistry:
        self._check_collisions()
        for spec in sorted(self.specs, key=lambda s: s.name):
            gated = self._gate(spec) or self._budget(spec)
            if gated is not None:
                self.disabled[spec.name] = gated
                continue
            if spec.handler is None:
                self.unimplemented.append(spec.name)
                continue
            entry = self._entry(spec.name) if spec.name in BUILTIN_TOOL_NAMES else None
            self.bindings[spec.name] = ToolBinding(
                spec=spec, limits=self._limits(spec, entry)
            )
        self._report_unimplemented()
        if self.errors:
            raise ToolRegistryError([*self.errors, *self.issues])
        # MappingProxyType, not dict: this object is handed to a run's whole task
        # tree (and outlives the generation that built it), so one stray
        # ``registry.bindings.pop(...)`` in a future milestone would otherwise
        # empty a live run's catalog with no error and no trace.
        return ToolRegistry(
            config_version=self.snapshot.version,
            bindings=MappingProxyType(dict(sorted(self.bindings.items()))),
            disabled=MappingProxyType(dict(sorted(self.disabled.items()))),
            unimplemented=tuple(sorted(self.unimplemented)),
            issues=tuple(self.issues),
        )

    def _check_collisions(self) -> None:
        """Two specs, one name: report all of them, not just the first.

        The merge layer already refuses a duplicate MCP *server* name (T1.4), so
        in practice this catches a plugin shadowing a builtin (``bash``), two
        plugins that picked the same bare name, and — the one worth the loudest
        error — a caller wiring the same provider list twice. Keeping one silently
        would make the surviving tool's behaviour depend on list order, which is
        precisely the nondeterminism §3's invariant #6 forbids.
        """
        seen: dict[str, list[ToolNamespace]] = {}
        for spec in self.specs:
            seen.setdefault(spec.name, []).append(spec.namespace)
        for name, namespaces in sorted(seen.items()):
            if len(namespaces) > 1:
                self._error(
                    REGISTRY_SOURCE,
                    f"tools.{name}",
                    f"tool name {name} is declared {len(namespaces)} times "
                    f"(namespaces: {', '.join(sorted(n.value for n in namespaces))}); "
                    "names are the model's vocabulary and tool_call's audit key, "
                    "so one of them must be renamed",
                )

    def _report_unimplemented(self) -> None:
        """One aggregated warning per cause, never one per name.

        Sixteen separate warnings on every boot would teach an operator to ignore
        warnings. Every name is still listed — in one line, with the milestones
        that owe them. The finding matters because a tool the model was told about
        that nobody can serve costs a turn per attempt.
        """
        catalog = self.snapshot.tools.tools
        if self.unimplemented:
            self.issues.append(
                ConfigIssue.warning(
                    REGISTRY_SOURCE,
                    "tools",
                    "declared without a handler, so excluded from the catalog: "
                    + ", ".join(sorted(self.unimplemented)),
                )
            )
        # Config says yes, nobody registered an implementation at all: the same
        # practical outcome, a different owner (a builtin whose module has not
        # landed yet rather than a half-written spec).
        orphaned = sorted(
            name
            for name in BUILTIN_TOOL_NAMES
            if getattr(catalog, name).enabled
            and name not in self.bindings
            and name not in self.unimplemented
            and name not in self.disabled
        )
        if orphaned:
            self.issues.append(
                ConfigIssue.warning(
                    self.tools_source,
                    "tools",
                    "enabled with no implementation registered in this build: "
                    + ", ".join(orphaned)
                    + " — see docs/plan.md T6.5–T6.7 and M8–M10; none of them "
                    "reach a model's catalog",
                )
            )


def build_registry(snapshot: ConfigSnapshot, specs: Sequence[ToolSpec]) -> ToolRegistry:
    """Alias of :meth:`ToolRegistry.build` in the config layer's function form
    (``load_config`` precedent), for callers that prefer it."""
    return ToolRegistry.build(snapshot, specs)
