"""Declarative schema for the ``config/`` tree (docs/plan.md T1.1; ADR-015, §5).

One root model per configuration file — ``settings.yaml`` -> :class:`Settings`,
``tools.yaml`` -> :class:`ToolConfig`, ``permissions.yaml`` ->
:class:`PermissionsConfig`, ``hooks.yaml`` -> :class:`HookConfig`,
``mcp.yaml`` -> :class:`MCPConfig`, ``plugins.yaml`` -> :class:`PluginsConfig`
— plus the two shared frontmatter models for
``config/skills/<slug>/SKILL.md`` (:class:`SkillFrontmatter`) and
``config/agents/<name>.md`` (:class:`AgentFrontmatter`).

This module is *pure field vocabulary*: types, enums, required keys, ranges,
and the cross-field checks a single file can answer on its own. The one
imported authority is the permission pattern grammar
(:func:`app.permissions.rules.parse_pattern`, T7.1): a malformed rule must
refuse at EVERY parse path — bootstrap, reload, config-check, tests — and
the grammar module is stdlib-only, so this direction opens no cycle.
Everything with filesystem or cross-file context belongs downstream, in plan
order:

- YAML reading, ``${env:VAR}`` expansion, path resolution against
  ``REPO_ROOT``, and collect-all-issues reporting: the loader (T1.2);
- merge precedence (settings defaults < plugin contributions < ``*.local.yaml``)
  and same-name conflicts across sources: T1.4;
- reference integrity (skill ``allowed_tools`` ∈ enabled tools, agent tool
  references, hook/plugin existence): snapshot ``validate()`` and
  config-check (T1.3/T1.6);
- directory ownership / world-writable trust boundary: T1.7.

Strictness (plan T1.1 "strict, ``extra="forbid"``"): every model forbids
unknown fields and validates in pydantic strict mode, so ``timeout_s: "60"``
is a typo to report, never a silent coercion. The deliberate exceptions:
int-for-float widening is still accepted (YAML writes ``cpus: 1``), and enums
— strict mode refuses ``str -> StrEnum`` by identity, which no YAML-sourced
config can satisfy — are re-admitted by *value* through the ``*Input``
aliases below, keeping the good ``Input should be 'a' or 'b'`` error text.

Immutability: every model is frozen. Main-loop invariant #6 (docs/plan.md §3)
says a run holds its own ConfigSnapshot; nothing may mutate loaded config in
place, so immutability starts at these leaf models.

Secrets: values that are secret at rest (``provider.api_key``, MCP server
``env``/``headers``) are ``SecretStr``, so an accidental ``repr`` of any
enclosing model shows ``**********``, never the value (§8.6). ``${env:}``
references are expanded by the loader *before* validation, so models always
see resolved values, never placeholders.

Defaults: conservative shipped starting points; the actual configured numbers
live in ``config/*.yaml`` (T1.5). Numbers whose correct value depends on the
deployment host carry the recomputation *principle* (§8.10), not a concrete
observation.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import PurePosixPath
from typing import Annotated, Final, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StringConstraints,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)

# The permission pattern grammar, validated on load (see PermissionRule).
# `app.permissions.rules` is a stdlib-only leaf by contract (a guard case in
# tests/unit/test_permissions_rules.py pins it), so this is the one upward-
# named import this vocabulary module makes — no cycle is reachable.
from app.permissions.rules import parse_pattern

# ---------------------------------------------------------------------------
# Shared model policy and scalar aliases
# ---------------------------------------------------------------------------

#: Unknown keys are errors, scalars are not coerced, instances are frozen.
#: See the module docstring for the enum and int->float carve-outs.
MODEL_CONFIG: Final = ConfigDict(extra="forbid", strict=True, frozen=True)

NonEmptyStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
#: Kebab/lower-case identifiers: skill slugs, subagent names, MCP server
#: names (embedded into ``mcp__<server>__<tool>``, so no underscore/``__``
#: can ever make that split ambiguous), plugin names.
SlugStr = Annotated[
    str,
    StringConstraints(
        pattern=r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$", min_length=1, max_length=64
    ),
]
#: Kept ``str`` (not ``HttpUrl``): the openai SDK and docker tooling take
#: opaque base URLs verbatim; scheme+shape is the checkable part (§5).
HttpUrlStr = Annotated[str, StringConstraints(pattern=r"^https?://\S+$")]
#: Bare hostname, optionally ``*.``-prefixed. Matching semantics belong to
#: T6.7; the shape is pinned here so an allowlist entry can never smuggle a
#: scheme or a path.
DomainStr = Annotated[
    str,
    StringConstraints(
        pattern=r"^(\*\.)?[a-z0-9](?:[a-z0-9-]*[a-z0-9])?"
        r"(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+$"
    ),
]
#: Docker size notation: ``2g``, ``512m``, ``1024k``, or plain bytes.
SizeSpecStr = Annotated[str, StringConstraints(pattern=r"^\d+([kmgtKMGT]b?)?$")]
PositiveInt = Annotated[int, Field(gt=0)]
PositiveFloat = Annotated[float, Field(gt=0)]
DescriptionStr = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1024)
]

_SLUG_ADAPTER: Final = TypeAdapter(SlugStr)


def is_slug(value: object) -> bool:
    """Whether ``value`` already IS one of these identifiers (asked of the type).

    Needed by whoever validates a resource's *address* — a skill's directory name
    (:func:`app.skills.frontmatter.parse_skill_file`) and an agent's filename stem
    (:func:`app.subagents.defs.parse_agent_file`) — before the field model gets a
    turn. Both places must ask *this* predicate rather than a local regex or a
    ``str.islower()`` heuristic, because the rule that decides "is ``My_Skill`` a
    name" is ``SlugStr``'s, and a second spelling of it drifts the day the pattern
    changes.

    The comparison is against the value *as given*, not the validated result:
    ``SlugStr`` strips whitespace, and a directory called ``" x "`` is a mis-named
    directory rather than a slug that needs tidying — accepting it here would only
    turn the mistake into a confusing name-mismatch further down.
    """
    try:
        return _SLUG_ADAPTER.validate_python(value) == value
    except ValidationError:
        return False


# ---------------------------------------------------------------------------
# Enums (values are the YAML vocabulary; spellings reach config files)
# ---------------------------------------------------------------------------


class PermissionMode(StrEnum):
    """ADR-009 modes. ``acceptEdits`` is camelCase on purpose — that is the
    string authors write in ``permissions.yaml``/``agents/*.md``."""

    DEFAULT = "default"
    PLAN = "plan"
    ACCEPT_EDITS = "acceptEdits"
    BYPASS = "bypass"


class PermissionEffect(StrEnum):
    """Rule effects. There is no ``always``: that would mean writing config
    at runtime, which ADR-015/ADR-009 removed. Effect precedence
    (deny > ask > allow) is engine behavior (T7.1), not schema."""

    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


class NetworkMode(StrEnum):
    """ADR-005/D8. The plain docker ``bridge`` network is *not* expressible:
    same-segment container reachability would break cross-user isolation, so
    relaxation is only ``internal`` or ``per_user_bridge`` (§8.4)."""

    NONE = "none"
    INTERNAL = "internal"
    PER_USER_BRIDGE = "per_user_bridge"


class HookEvent(StrEnum):
    """T12.1 wire names (Claude Code style, PascalCase)."""

    SESSION_START = "SessionStart"
    USER_PROMPT_SUBMIT = "UserPromptSubmit"
    PRE_TOOL_USE = "PreToolUse"
    POST_TOOL_USE = "PostToolUse"
    POST_TOOL_USE_FAILURE = "PostToolUseFailure"
    PERMISSION_REQUEST = "PermissionRequest"
    PERMISSION_DENIED = "PermissionDenied"
    SUBAGENT_START = "SubagentStart"
    SUBAGENT_STOP = "SubagentStop"
    PRE_COMPACT = "PreCompact"
    POST_COMPACT = "PostCompact"
    STOP = "Stop"


class HookKind(StrEnum):
    COMMAND = "command"
    PYTHON = "python"


class HookTimeoutAction(StrEnum):
    """``on_timeout``: what to do when a hook overruns (ADR-010). Blocking is
    the default: an unresponsive hook must not silently wave work through."""

    BLOCK = "block"
    ALLOW = "allow"


class MCPTransport(StrEnum):
    STDIO = "stdio"
    STREAMABLE_HTTP = "streamable_http"


# One *Input alias per enum, applied at the innermost annotation (field,
# dict key, list element). Never annotate a config enum with the bare class.
PermissionModeInput = Annotated[PermissionMode, Field(strict=False)]
PermissionEffectInput = Annotated[PermissionEffect, Field(strict=False)]
NetworkModeInput = Annotated[NetworkMode, Field(strict=False)]
HookEventInput = Annotated[HookEvent, Field(strict=False)]
HookKindInput = Annotated[HookKind, Field(strict=False)]
HookTimeoutActionInput = Annotated[HookTimeoutAction, Field(strict=False)]
MCPTransportInput = Annotated[MCPTransport, Field(strict=False)]


def _duplicates(values: list[str]) -> list[str]:
    """Names occurring more than once, in first-repeat order."""
    seen: set[str] = set()
    dup: list[str] = []
    for value in values:
        if value in seen and value not in dup:
            dup.append(value)
        seen.add(value)
    return dup


# ---------------------------------------------------------------------------
# settings.yaml -> Settings
# ---------------------------------------------------------------------------


class ProviderConfig(BaseModel):
    """§13-D1: exactly three required fields (base_url / api_key /
    model_name) plus generic chat-parameters. No Azure-specific branch
    (ADR-001): anything non-OpenAI-compatible fronts itself behind
    ``base_url``.

    ``temperature`` / ``top_p`` / ``max_tokens`` carry the same three-state
    meaning they have on ``ModelRequest`` (§4, T4.1): a number means *send
    that value*, ``None`` means *omit the parameter from the request*. The
    scalars are nullable so an operator can express the second one — writing
    ``temperature: null`` is the only way to serve a model that answers 400
    as soon as the field appears at all, and without it the omission path
    T4.1's DTO supports would be unreachable from config. Defaults stay at
    ``1.0`` (absent = "send the neutral value"), so an unannotated config
    behaves exactly as before; ``max_tokens`` has always been nullable."""

    model_config = MODEL_CONFIG

    base_url: HttpUrlStr
    api_key: SecretStr
    model_name: NonEmptyStr
    temperature: Annotated[float, Field(ge=0, le=2)] | None = 1.0
    top_p: Annotated[float, Field(gt=0, le=1)] | None = 1.0
    max_tokens: PositiveInt | None = None
    timeout_s: PositiveFloat = 120.0
    retries: Annotated[int, Field(ge=0, le=10)] = 2
    #: Allow-set validated against in §6 (`thread.model` must be a member).
    #: ``None`` means "just the default model" (see the validator below).
    allowed_models: list[NonEmptyStr] | None = None
    #: M14 (ADR-016): which models accept image parts. A *capability*
    #: statement, not a second allow-list — every member must already be an
    #: allowed model (validator below), and the empty default means NO model
    #: receives images. Declaring it is the whole point: a non-vision
    #: OpenAI-compatible endpoint answers 400 to image parts, and burning a
    #: real request to discover that is not configuration.
    image_models: list[NonEmptyStr] = Field(default_factory=list)

    @field_validator("api_key")
    @classmethod
    def _api_key_non_empty(cls, v: SecretStr) -> SecretStr:
        # Message never echoes the value — secret discipline (§8.6).
        if not v.get_secret_value().strip():
            raise ValueError("must be a non-empty string")
        return v

    @model_validator(mode="after")
    def _default_model_is_allowed(self) -> Self:
        if (
            self.allowed_models is not None
            and self.model_name not in self.allowed_models
        ):
            raise ValueError(
                "allowed_models must contain the default "
                f"model_name {self.model_name!r}"
            )
        return self

    @model_validator(mode="after")
    def _image_models_are_allowed_models(self) -> Self:
        # Same-file reference: the image gate must not conjure a model the
        # deployment never allowed (§6), or T14.7's rendering rule would ask
        # "is this model vision-capable?" of a name no thread can even have.
        allowed = self.effective_allowed_models
        unknown = [m for m in self.image_models if m not in allowed]
        if unknown:
            raise ValueError(
                "image_models must be a subset of allowed_models "
                f"(plus model_name); unknown: {', '.join(repr(m) for m in unknown)}"
            )
        return self

    @property
    def effective_allowed_models(self) -> tuple[str, ...]:
        """The allow-set consumers (thread creation, snapshot ``validate``)
        check against, with the ``None`` case resolved."""
        if self.allowed_models is None:
            return (self.model_name,)
        return tuple(self.allowed_models)


class LimitsConfig(BaseModel):
    """§8.10 quota backstops — the hard gates that make open registration
    survivable with one global provider key (§13-D2)."""

    model_config = MODEL_CONFIG

    # per-run
    max_turns: PositiveInt = 50
    wall_clock_s: PositiveFloat = 1800.0
    # per-user (`users` columns are seeded from these at registration, §6)
    max_concurrent_runs: PositiveInt = 1
    per_user_daily_tokens: PositiveInt = 200_000
    # account-level circuit breakers (§8.10 global gate)
    global_hourly_tokens: PositiveInt = 2_000_000


class SandboxConfig(BaseModel):
    """ADR-005 execution guardrails. Defaults are the *strictest* posture
    (D8): no network at all. Build-time source overrides (``base_image``,
    ``pip_index_url``, ``apt_mirror``) exist because deployment networks
    differ, but they only matter once something can reach them (§12)."""

    model_config = MODEL_CONFIG

    memory: SizeSpecStr = "2g"
    cpus: PositiveFloat = 1.0
    pids_limit: PositiveInt = 256
    network_mode: NetworkModeInput = NetworkMode.NONE
    #: Sizing principle (recompute per deployment, §8.10b):
    #: ``max_live_containers × memory`` ≲ 1/3 of host RAM. T1.5 revalidates
    #: the shipped value against the actual host and config-check reports
    #: overshoot.
    max_live_containers: PositiveInt = 8
    idle_ttl_s: PositiveFloat = 900.0
    # Image provenance / build inputs (consumed by T6.3; the runtime image
    # reference itself is deployment-side, `SANDBOX_IMAGE` in core/env.py).
    image_tag: NonEmptyStr | None = None
    base_image: NonEmptyStr | None = None
    pip_index_url: HttpUrlStr | None = None
    apt_mirror: HttpUrlStr | None = None
    #: Build-time curl proxy (M16, docs/sandbox.md §3). The field exists for
    #: the deploy host's *local overlay*; tracked config must never set it
    #: (deployment fact + possible userinfo credentials). Truthy-only —
    #: unlike the mirror knobs there is no meaningful empty value.
    build_proxy: NonEmptyStr | None = None


class RegistrationConfig(BaseModel):
    """§8.11 open-registration guardrails (consumed by T3.3/T3.4)."""

    model_config = MODEL_CONFIG

    open: bool = True
    #: Requests per IP per hour.
    per_ip_rate: PositiveInt = 5
    #: Successful registrations per IP per day.
    per_ip_daily: PositiveInt = 10


class LoginConfig(BaseModel):
    """§8.1 login guardrails (consumed by T3.4).

    Two buckets, deliberately separate from `registration` (§8.11) so a
    password-guessing storm cannot starve signup traffic or vice versa. The
    account bucket reads as *consecutive* failures because a successful login
    clears it (see `app.core.ratelimit.forget`); the per-address bucket is a
    plain sliding window of failures — one login from a busy NAT must not launder
    an in-progress spray back to zero.

    The numbers are a cost bound, not an "only humans" claim: a failed login
    burns one scrypt (64 MiB, §8.1), so `*_max_failed` is what caps how many the
    process pays for per key per window. Window defaults are short (15 min) —
    long enough to make guessing pointless, short enough that a misconfigured
    proxy sharing one source address is not a self-inflicted lockout farm.
    """

    model_config = MODEL_CONFIG

    #: Wrong passwords for one account before it is locked for the window.
    email_max_failed: PositiveInt = 5
    #: The account failure window (seconds).
    email_window_s: PositiveFloat = 900.0
    #: Wrong passwords from one source address before it is limited.
    ip_max_failed: PositiveInt = 10
    #: The per-address failure window (seconds).
    ip_window_s: PositiveFloat = 900.0


class PermissionsDefaults(BaseModel):
    """The ``permissions`` block inside settings.yaml: the mode VOCABULARY
    only — which modes threads may use at all (§6 `thread.permission_mode`
    must be a member of ``allowed_modes``).

    T7.1 closed the double-write: this block once carried a ``default_mode``
    too, with no consumer (the run assembly and thread creation both read
    ``permissions.yaml``'s). A second default that nothing reads is a second
    truth that eventually disagrees with the first, so the field is gone —
    ``permissions.yaml default_mode`` is the single source, and the live
    cross-file check (that default ∈ this list) is
    :meth:`app.config.snapshot.ConfigSnapshot.validate`.
    """

    model_config = MODEL_CONFIG

    #: `bypass` is NOT in the default set — same posture as D8: the strictest
    #: stance is the default, and reaching bypass is an explicit, reviewable
    #: authoring act (add it here *and* keep permissions.yaml
    #: policy.disallow_bypass=false honest). Cross-file enforcement of
    #: disallow_bypass against this list happens at merge time (T1.4/T7.2).
    allowed_modes: list[PermissionModeInput] = Field(
        default_factory=lambda: [
            PermissionMode.DEFAULT,
            PermissionMode.PLAN,
            PermissionMode.ACCEPT_EDITS,
        ]
    )


class AttachmentsConfig(BaseModel):
    """M14 (ADR-016) attachment guardrails — the first line against "disk is
    the new abuse surface under open registration" (§12): staged uploads
    burn no tokens, so bytes-per-file, files-per-message and a staged TTL are
    what stand between an anonymous signupper and a full volume. Capability
    parameters live here, not in env (T0.2 rule)."""

    model_config = MODEL_CONFIG

    #: Per-file upload ceiling, enforced before any byte lands (T14.3).
    max_file_bytes: PositiveInt = 8 * 1024 * 1024
    #: Per-message attachment ceiling (T14.5).
    max_per_message: PositiveInt = 8
    #: How many images of ONE user message enter the model's image modality,
    #: first-uploaded wins (T14.7). This bounds images, it never enables
    #: them — that switch is ``provider.image_models`` (empty = nobody), so
    #: a zero here is not expressible on purpose.
    max_images_per_message: PositiveInt = 3
    #: Seconds an unconsumed staged upload may squat in the workspace before
    #: the housekeeping sweep deletes file and row (T14.4).
    staged_ttl_s: PositiveFloat = 86_400.0


class Settings(BaseModel):
    """``settings.yaml`` root (§5). Only ``provider`` is mandatory; every
    other section documents its conservative defaults and may be omitted."""

    model_config = MODEL_CONFIG

    provider: ProviderConfig
    limits: LimitsConfig = Field(default_factory=LimitsConfig)
    attachments: AttachmentsConfig = Field(default_factory=AttachmentsConfig)
    sandbox: SandboxConfig = Field(default_factory=SandboxConfig)
    registration: RegistrationConfig = Field(default_factory=RegistrationConfig)
    login: LoginConfig = Field(default_factory=LoginConfig)
    permissions: PermissionsDefaults = Field(default_factory=PermissionsDefaults)


# ---------------------------------------------------------------------------
# tools.yaml -> ToolConfig
# ---------------------------------------------------------------------------

# Hard caps (§4 ToolSpec: tools.yaml may tighten, never loosen past these).
# Values *above* a cap validate successfully on purpose: T6.1's contract is
# to clamp them and emit a ConfigIssue warning, which requires the input to
# parse first — rejecting here would turn "clamped with warning" into
# "refused to boot". Enforced in ``app.tools.registry._clamp`` (also where a
# tool's own ceiling and the defaults cascade in); ``TOOL_RESULT_BYTES_HARD_MAX``
# additionally bounds ``max_args_bytes``, since asking the model for more bytes
# than we will read back is not a limit anybody meant.
TOOL_TIMEOUT_S_HARD_MAX: Final = 3600.0
TOOL_RESULT_BYTES_HARD_MAX: Final = 8 * 1024 * 1024


class ToolDefaults(BaseModel):
    """Baseline knobs every builtin tool inherits unless its entry overrides."""

    model_config = MODEL_CONFIG

    timeout_s: PositiveFloat = 60.0
    max_result_bytes: PositiveInt = 64 * 1024
    #: Cap on serialized tool arguments (the "参数上限" of §5). ``None`` =
    #: each tool's handler-side default.
    max_args_bytes: PositiveInt | None = None


class ToolEntry(BaseModel):
    """Per-tool override; every ``None`` falls through to ToolDefaults."""

    model_config = MODEL_CONFIG

    #: Schema default is permissive (True); *shipped policy* is set by the
    #: T1.5 config file, which disables write-class tools explicitly.
    enabled: bool = True
    timeout_s: PositiveFloat | None = None
    max_result_bytes: PositiveInt | None = None
    max_args_bytes: PositiveInt | None = None


class BashToolEntry(ToolEntry):
    """``hard_timeout_s`` is the ceiling a single exec may not exceed
    regardless of what the model asks for (§5 "bash 硬超时", enforced T6.6)."""

    model_config = MODEL_CONFIG

    hard_timeout_s: PositiveFloat = 300.0


class HttpFetchToolEntry(ToolEntry):
    """Host-side fetch (§8.4③: *not* governed by the sandbox network mode).

    ADR-017 (M15) reshaped the gate from "roster admits, everything else is
    structurally refused" to "**default ask + roster exemption**":

    * ``allowed_domains`` is the pre-approved, **card-exempt** list — a hit
      passes the permission gate without a card (projected into the rule layer
      by :func:`http_fetch_scope_rules`). It is NOT the reach of the tool any
      more; what a site may never reach is ``denied_domains`` plus the handler's
      per-hop address guard, which no list exempts.
    * ``unlisted`` decides what a domain on no list does: ``ask`` (the default)
      raises the normal approval card — the session-grant machinery then
      remembers the host per thread; ``deny`` keeps the handler refusing
      unlisted names, which is byte-for-byte the pre-M15 posture
      (``unlisted: deny`` + empty roster = old deny-all).
    * ``denied_domains`` is the hard list: highest precedence in every mode
      including ``bypass``, and it beats an operator's own hand-written allow
      rule (effect precedence ``deny > ask > allow``, ADR-009). Its reason for
      existing is the one SSRF shape the address guard cannot see: internal
      services that answer on public names.
    """

    model_config = MODEL_CONFIG

    allowed_domains: list[DomainStr] = Field(default_factory=list)
    unlisted: Literal["ask", "deny"] = "ask"
    denied_domains: list[DomainStr] = Field(default_factory=list)
    max_redirects: Annotated[int, Field(ge=0, le=20)] = 5
    max_response_bytes: PositiveInt = 1024 * 1024


def http_fetch_scope_rules(
    entry: HttpFetchToolEntry,
) -> tuple[tuple[PermissionRule, str], ...]:
    """ADR-017 (T15.2): the fetch gate's projection into the rule layer.

    Returns ``(rule, knob)`` pairs — ``knob`` is the provenance suffix
    (``allowed_domains``/``denied_domains``) the engine stamps into an
    :class:`~app.config.merge.Origin` so audit labels read
    ``config/tools.yaml:http_fetch.allowed_domains#0``. The projection is
    exact rather than convenient:

    * a wildcard entry ``*.example.com`` becomes **two** rules (the apex and
      the suffix) because the two vocabularies read the star differently —
      this list's ``*.` includes the apex (T6.7's chosen reading), the rule
      grammar's ``*.x`` is a plain ``endswith``. Projecting both keeps
      "card-exempt" and "fetchable" the same set, so a host is never carded
      then allowed (or exempted then refused) because the vocabularies
      disagree.
    * denied entries become DENY rules, which win the effect precedence in
      every mode and against every other rule — that is what makes the hard
      list hard without new engine machinery.

    Deliberately NOT folded into ``snapshot.permissions.rules``: the operator
    rule list is the model-visible and CLI-visible one (§13-D6's audience
    split; ``compose_permission_rule_lines`` renders it), and synthesized
    convenience entries are neither. Only the permission engine consumes this
    function's output.
    """
    out: list[tuple[PermissionRule, str]] = []
    for knob, domains, effect in (
        ("denied_domains", entry.denied_domains, PermissionEffect.DENY),
        ("allowed_domains", entry.allowed_domains, PermissionEffect.ALLOW),
    ):
        seen: set[str] = set()
        for domain in domains:
            shapes = (domain[2:], domain) if domain.startswith("*.") else (domain,)
            for shape in shapes:
                if shape in seen:
                    continue
                seen.add(shape)
                out.append(
                    (
                        PermissionRule(effect=effect, pattern=f"http_fetch({shape})"),
                        knob,
                    )
                )
    return tuple(out)


def _unimplemented_entry() -> ToolEntry:
    """The default for a catalog name this build has no handler for (T6.8).

    A function rather than five inline ``ToolEntry(enabled=False)`` literals because the
    reason needs stating once, and because a guard test in ``test_config_schema.py`` pins
    that every default-disabled name is *also* absent from
    ``app.tools.builtin.BUILTIN_TOOL_SPECS`` — the two lists may only diverge in the
    change that adds the handler.
    """
    return ToolEntry(enabled=False)


class ToolCatalog(BaseModel):
    """Closed registry of builtin tool names — one field each, so
    ``extra="forbid"`` doubles as typo detection: a tool name not listed here
    cannot be configured into existence, and MCP/plugin tools live in their
    own files with their own namespaces (§4 ToolSpec.namespace).

    Names are the wire contract the model sees and permission patterns
    reference; adding one here means a tool implementation in M6/M8/M9/M10.
    """

    model_config = MODEL_CONFIG

    read_file: ToolEntry = Field(default_factory=ToolEntry)
    write_file: ToolEntry = Field(default_factory=ToolEntry)
    edit_file: ToolEntry = Field(default_factory=ToolEntry)
    delete_file: ToolEntry = Field(default_factory=ToolEntry)
    move_file: ToolEntry = Field(default_factory=ToolEntry)
    list_dir: ToolEntry = Field(default_factory=ToolEntry)
    glob: ToolEntry = Field(default_factory=ToolEntry)
    grep: ToolEntry = Field(default_factory=ToolEntry)
    bash: BashToolEntry = Field(default_factory=BashToolEntry)
    http_fetch: HttpFetchToolEntry = Field(default_factory=HttpFetchToolEntry)
    # —— declared, and built as of M8 (T6.8 named the split) ——
    # These names default to **disabled**, unlike every name above, and the asymmetry is
    # the point: `ToolEntry.enabled`'s permissive default exists so a tree that says
    # nothing about a tool gets the tool, which is meaningless for a name no build
    # implements — it would report as enabled in `config-check` and `GET /capabilities`
    # while the model could never call it. The implementation milestone flips the default in
    # the same change that adds the handler, so a capability cannot switch itself on before
    # the code for it exists: `ask_user` left this list in T8.3 and the plan-mode pair in
    # T8.4, which is that rule being exercised rather than described, and
    # `test_config_schema.py` is what proves it was never done ahead of a handler. Remaining:
    # `todo_write` (M8's later item); `task` left this list with T10.2's handler below.
    ask_user: ToolEntry = Field(default_factory=ToolEntry)
    # …and the plan-mode pair left with T8.4's handlers (``app/tools/builtin/plan.py``): the
    # runtime switch needs an entry, not just a mode.
    enter_plan_mode: ToolEntry = Field(default_factory=ToolEntry)
    exit_plan_mode: ToolEntry = Field(default_factory=ToolEntry)
    # ``skill_load`` left with T9.3's handler (``app/tools/builtin/skill.py``). It is
    # only meaningful next to an index: the prompt section is rendered when the
    # catalog for the request actually carries the name, so flipping this is what
    # makes skills loadable rather than merely listed.
    skill_load: ToolEntry = Field(default_factory=ToolEntry)
    # ``task`` left the unimplemented set with T10.2's handler
    # (``app/tools/builtin/task.py`` + the derivation in ``app/agent/spawn.py``): the same
    # change that put an implementation behind the name. Enabled by default because a
    # deployment that defines subagents said so in a reviewed file; an operator who wants no
    # delegation without deleting the definitions switches this bit off, and the prompt's
    # agents section drops with it (``app.agent.context._agents_text``) rather than leaving the
    # model promised a tool it cannot call.
    task: ToolEntry = Field(default_factory=ToolEntry)
    todo_write: ToolEntry = Field(default_factory=_unimplemented_entry)


#: Derived from the catalog above — the single authoritative builtin tool
#: name set (referenced by skill/agent frontmatter validation, T9.4/T10.1).
BUILTIN_TOOL_NAMES: Final[frozenset[str]] = frozenset(ToolCatalog.model_fields)


class ToolConfig(BaseModel):
    """``tools.yaml`` root (§5)."""

    model_config = MODEL_CONFIG

    defaults: ToolDefaults = Field(default_factory=ToolDefaults)
    tools: ToolCatalog = Field(default_factory=ToolCatalog)


# ---------------------------------------------------------------------------
# permissions.yaml -> PermissionsConfig
# ---------------------------------------------------------------------------


class PermissionRule(BaseModel):
    """One allow/ask/deny rule. ``pattern`` follows the ADR-009 grammar
    (``ToolName``, ``ToolName(prefix*)``, ``ToolName(*suffix)``,
    ``mcp__srv__*``) — the spec and every rejection message live in
    :mod:`app.permissions.rules` (T7.1); the field validator below runs it,
    so a malformed rule — a typo'd deny included — refuses the whole load
    instead of silently protecting nothing."""

    model_config = MODEL_CONFIG

    effect: PermissionEffectInput
    pattern: NonEmptyStr
    #: Why the rule exists, **written for the reader of a refusal**: this text is
    #: quoted into the engine's `reason`, which reaches the model and the chat
    #: window (§13-D6). So it is user-facing copy, not an internal annotation —
    #: hostnames, incident ids and other operator-only context belong in the file's
    #: YAML comments, where nothing renders them.
    note: NonEmptyStr | None = None
    #: §5 authorable provenance hint; the loader (T1.2) may stamp
    #: ``file:index`` for PermissionResult.rule_source (§4).
    source: NonEmptyStr | None = None

    @field_validator("pattern")
    @classmethod
    def _pattern_grammar(cls, value: str) -> str:
        parse_pattern(value)  # raises PatternSyntaxError (a ValueError)
        return value


class PermissionsPolicy(BaseModel):
    """Operator-declared hard constraints. Plugins may never override this
    block, and never express ``bypass`` (§4 merge rules)."""

    model_config = MODEL_CONFIG

    disallow_bypass: bool = False


class PermissionsConfig(BaseModel):
    """``permissions.yaml`` root (§5, ADR-009)."""

    model_config = MODEL_CONFIG

    default_mode: PermissionModeInput = PermissionMode.DEFAULT
    policy: PermissionsPolicy = Field(default_factory=PermissionsPolicy)
    #: Per-mode extra rules layered on the built-in preset (T7.2).
    mode_presets: dict[PermissionModeInput, list[PermissionRule]] = Field(
        default_factory=dict
    )
    rules: list[PermissionRule] = Field(default_factory=list)

    @model_validator(mode="after")
    def _bypass_policy(self) -> Self:
        # Same-file check: settings.yaml `permissions.allowed_modes`
        # excluding bypass is the cross-file half (resolved at merge, T1.4).
        if self.policy.disallow_bypass and self.default_mode is PermissionMode.BYPASS:
            raise ValueError("default_mode 'bypass' contradicts policy.disallow_bypass")
        return self


# ---------------------------------------------------------------------------
# hooks.yaml -> HookConfig
# ---------------------------------------------------------------------------


class HookEntry(BaseModel):
    """One hook binding (ADR-010). ``matcher`` selects tool names (``*`` =
    all); semantics in T12.1. Path/permission checks on ``target`` belong to
    T1.7; existence to the loader."""

    model_config = MODEL_CONFIG

    event: HookEventInput
    matcher: NonEmptyStr = "*"
    kind: HookKindInput
    #: kind=command -> repo-relative script (argv-direct, never via shell);
    #: kind=python -> ``module:attr`` callable, trusted plugins only.
    target: NonEmptyStr
    timeout_ms: Annotated[int, Field(ge=100, le=600_000)] = 10_000
    on_timeout: HookTimeoutActionInput = HookTimeoutAction.BLOCK
    enabled: bool = True

    @model_validator(mode="after")
    def _target_shape(self) -> Self:
        if self.kind is HookKind.PYTHON and ":" not in self.target:
            raise ValueError("python hooks must target a callable as 'module:attr'")
        return self


class HookConfig(BaseModel):
    """``hooks.yaml`` root (§5). An empty list is the normal case and must
    cost zero at runtime (T12.1)."""

    model_config = MODEL_CONFIG

    hooks: list[HookEntry] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# mcp.yaml -> MCPConfig
# ---------------------------------------------------------------------------


class MCPServerConfig(BaseModel):
    """One MCP server entry (ADR-007: roster in ``mcp.yaml``; the tool
    catalog itself is memory-only). ``env``/``headers`` values are
    ``SecretStr`` — resolved ``${env:}`` contents never ride reprs into
    logs, and ``GET /mcp/status`` must not echo them or their names (§7)."""

    model_config = MODEL_CONFIG

    name: SlugStr
    transport: MCPTransportInput
    # transport=stdio
    command: NonEmptyStr | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[NonEmptyStr, SecretStr] = Field(default_factory=dict)
    # transport=streamable_http
    url: HttpUrlStr | None = None
    headers: dict[NonEmptyStr, SecretStr] = Field(default_factory=dict)
    # common
    #: Default *true*: a freshly configured server asks before it acts.
    requires_approval: bool = True
    enabled: bool = True
    #: ``None`` falls through to MCPConfig.connect_timeout_s.
    connect_timeout_s: PositiveFloat | None = None

    @model_validator(mode="after")
    def _transport_fields(self) -> Self:
        if self.transport is MCPTransport.STDIO:
            if self.command is None:
                raise ValueError("stdio servers require `command`")
            if self.url is not None or self.headers:
                raise ValueError(
                    "stdio servers must not set url/headers "
                    "(that is streamable_http's shape)"
                )
        else:
            if self.url is None:
                raise ValueError("streamable_http servers require `url`")
            if self.command is not None or self.args or self.env:
                raise ValueError(
                    "streamable_http servers must not set command/args/env "
                    "(that is stdio's shape)"
                )
        return self


class MCPConfig(BaseModel):
    """``mcp.yaml`` root (§5)."""

    model_config = MODEL_CONFIG

    servers: list[MCPServerConfig] = Field(default_factory=list)
    connect_timeout_s: PositiveFloat = 30.0

    @model_validator(mode="after")
    def _unique_names(self) -> Self:
        dup = _duplicates([s.name for s in self.servers])
        if dup:
            raise ValueError(f"duplicate MCP server name(s): {', '.join(dup)}")
        return self


# ---------------------------------------------------------------------------
# plugins.yaml -> PluginsConfig
# ---------------------------------------------------------------------------


class PluginEntry(BaseModel):
    """One plugin binding (ADR-011). ``enabled`` assembles it; only
    ``trusted`` may register in-process Python entry points — and both are
    review-gated file contents, never runtime toggles (§1.2)."""

    model_config = MODEL_CONFIG

    name: SlugStr
    #: Repo-relative directory (resolved against REPO_ROOT by the loader,
    #: which also proves existence; §5 forbids escaping config/).
    path: NonEmptyStr
    enabled: bool = True
    trusted: bool = False

    @field_validator("path")
    @classmethod
    def _repo_relative(cls, v: str) -> str:
        # Shape-only guard; traversal *resolution* is the loader's (§5).
        # POSIX spelling on purpose (Linux deploys) — a backslash is not a
        # separator here, but `C:\...`-shaped values are always mistakes.
        parts = PurePosixPath(v).parts
        if "\\" in v:
            raise ValueError("must be a POSIX repo-relative path")
        if not parts or v.startswith("/") or ".." in parts:
            raise ValueError("must be a repo-relative path without '..'")
        return v


class PluginsConfig(BaseModel):
    """``plugins.yaml`` root (§5)."""

    model_config = MODEL_CONFIG

    plugins: list[PluginEntry] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_names(self) -> Self:
        dup = _duplicates([p.name for p in self.plugins])
        if dup:
            raise ValueError(f"duplicate plugin name(s): {', '.join(dup)}")
        return self


# ---------------------------------------------------------------------------
# Shared frontmatter models (skills/ and agents/; ADR-008)
# ---------------------------------------------------------------------------


class SkillFrontmatter(BaseModel):
    """YAML frontmatter of ``config/skills/<slug>/SKILL.md`` (§5; parsing and
    slug-vs-directory checks land in T9.1). The system prompt carries only
    name/description/when_to_use — the body is loaded on demand
    (progressive disclosure, T9.3)."""

    model_config = MODEL_CONFIG

    name: SlugStr
    description: DescriptionStr
    when_to_use: (
        Annotated[
            str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2048)
        ]
        | None
    ) = None
    #: ``None`` = inherits the snapshot's enabled set; a list narrows it.
    #: Membership IS checked at validate-time since T9.4
    #: (:func:`app.config.refs.skill_reference_issues`, reached from
    #: :meth:`app.config.snapshot.ConfigSnapshot.validate`), so a skill naming a tool the
    #: roster disables refuses the boot rather than meeting the model with a denial — and
    #: nothing more: frontmatter can only *describe* a surface, never grant one (§8.5).
    allowed_tools: list[NonEmptyStr] | None = None
    model: NonEmptyStr | None = None
    version: NonEmptyStr | None = None


class AgentFrontmatter(BaseModel):
    """YAML frontmatter of ``config/agents/<name>.md`` (§5, ADR-008; parsed and
    indexed by :mod:`app.subagents.defs` / :mod:`app.subagents.index` since T10.1).
    The body is the subagent's system prompt.

    Every field is a *declaration*, and an omitted one inherits the generation's
    own value — :func:`app.subagents.index.resolve_agent` is that inheritance
    (:attr:`model` ← ``settings.provider.model_name``, :attr:`permission_mode` ←
    ``permissions.yaml default_mode``, :attr:`max_turns` / :attr:`timeout_s` ←
    ``settings.limits``). What a declaration may NOT do is exceed the generation:
    ``model`` outside ``allowed_models``, a ``permission_mode`` the deployment
    forbids, a tool name that does not resolve, and a budget past
    ``settings.limits`` are all refused by
    :func:`app.config.refs.agent_reference_issues` on the boot path (T10.1, the
    same door T9.4 built for skills) — so nothing downstream has to re-judge them.
    """

    model_config = MODEL_CONFIG

    #: Must equal the filename stem (§5's ``agents/<name>.md`` is the address a
    #: ``task`` call names); checked in :func:`app.subagents.defs.parse_agent_file`.
    name: SlugStr
    description: DescriptionStr
    #: Allowlist (``None`` = inherit) and denylist — mutually exclusive:
    #: "everything except X" and "only X together" do not compose.
    #: The two are checked at *different* strictness on purpose, and the difference
    #: is the shape of the claim: an allowlist says "this agent uses X", so naming a
    #: tool ``tools.yaml`` disables describes a subagent that cannot do the one thing
    #: it was written for (error); a denylist says "X is gone from this agent", which
    #: a disabled tool already satisfies (only the NAME has to resolve).
    tools: list[NonEmptyStr] | None = None
    exclude_tools: list[NonEmptyStr] | None = None
    model: NonEmptyStr | None = None
    #: A sub run is a run, so ``settings.limits.max_turns`` bounds it: declaring
    #: more is a budget the deployment will not pay (error, T10.1).
    max_turns: PositiveInt | None = None
    #: §8 ``allowed_modes`` membership and ``policy.disallow_bypass`` are cross-checked
    #: at snapshot build (:func:`app.config.refs.agent_reference_issues`), same as
    #: thread modes — a subagent cannot be the hole in a no-bypass deployment.
    permission_mode: PermissionModeInput | None = None
    #: The sub run's wall-clock budget; ``settings.limits.wall_clock_s`` is its ceiling
    #: for the same reason as ``max_turns``.
    timeout_s: PositiveFloat | None = None

    @model_validator(mode="after")
    def _toolset_shape(self) -> Self:
        if self.tools is not None and self.exclude_tools is not None:
            raise ValueError("set `tools` or `exclude_tools`, not both")
        return self
