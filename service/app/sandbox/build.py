"""Pure half of ``make sandbox-build`` (T6.3).

Deployment networks differ (plan §12): some hosts reach PyPI and Docker Hub
directly, some only through an apt mirror / pip index / registry mirror.
``settings.sandbox`` therefore carries optional build-input overrides
(``base_image`` / ``apt_mirror`` / ``pip_index_url``) that feed the
Dockerfile's ``ARG``s, and — the part that actually costs debugging time
otherwise — a failed build must name *which source* was unreachable
instead of surfacing a bare docker exit code.

This module composes and explains; it never executes. The process call
lives in ``scripts/sandbox_build.py`` (operator CLI, same rule as every
other docker touch: the service itself never shells out to build — the
image is a reviewed artifact, built by an operator or CI, never at agent
runtime).

Build-time vs run-time network is a distinction this file guards (ADR-005):
``docker build`` uses the *daemon's* network; ``network_mode: none`` only
constrains the container at run time. Unsetting mirrors does not "turn off
the network" and setting them does not open the sandbox.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from app.config.schema import SandboxConfig
from app.sandbox.base import DEFAULT_IMAGE, resolve_sandbox_image

#: The Dockerfile's ARG names. Only these may be passed — an unset knob
#: keeps the Dockerfile default (upstream sources), so the shipped config
#: needs no mirror entries unless the deployment demands them.
ARG_BASE_IMAGE = "BASE_IMAGE"
ARG_APT_MIRROR = "APT_MIRROR"
ARG_PIP_INDEX_URL = "PIP_INDEX_URL"

#: Where the sandbox image context lives, relative to the repo root.
SANDBOX_IMAGE_CONTEXT = "sandbox/image"


@dataclass(frozen=True)
class SandboxBuildPlan:
    """Everything one ``docker build`` invocation needs, decided once."""

    tag: str
    #: Source that decided the tag (for logs; mirrors ``SandboxLimits``).
    tag_source: str
    context_dir: Path
    build_args: Mapping[str, str]
    #: Human-readable one-liner naming the sources this plan will use,
    #: printed *before* the build so a slow failure is already explained.
    sources_note: str

    def docker_command(self, docker_bin: str = "docker") -> list[str]:
        """The argv to run (never a shell string — no quoting surprises)."""
        argv = [docker_bin, "build"]
        for name in (ARG_BASE_IMAGE, ARG_APT_MIRROR, ARG_PIP_INDEX_URL):
            value = self.build_args.get(name)
            if value:
                argv += ["--build-arg", f"{name}={value}"]
        argv += ["-t", self.tag, str(self.context_dir)]
        return argv


def compose_build_plan(
    cfg: SandboxConfig,
    *,
    repo_root: Path,
    env_image: str = DEFAULT_IMAGE,
    overrides: Mapping[str, str | None] | None = None,
) -> SandboxBuildPlan:
    """Resolve ``settings.sandbox`` (+ optional CLI overrides) into a plan.

    Precedence everywhere: explicit override > ``settings.sandbox`` >
    Dockerfile default (empty build-arg, i.e. omit). Overrides use an
    empty string to mean "force upstream default", distinct from ``None``
    ("not specified on this command line").
    """
    ov = overrides or {}

    def pick(name: str, config_value: str | None) -> str | None:
        raw = ov.get(name)
        if raw is not None:
            return raw.strip()
        return config_value.strip() if config_value else None

    tag_override = ov.get("tag")
    if tag_override is not None and tag_override.strip():
        tag, tag_source = tag_override.strip(), "sandbox-build --tag"
    else:
        tag, tag_source = resolve_sandbox_image(cfg.image_tag, env_image)

    base_image = pick(ARG_BASE_IMAGE.lower(), cfg.base_image)
    apt_mirror = pick(ARG_APT_MIRROR.lower(), cfg.apt_mirror)
    pip_index_url = pick(ARG_PIP_INDEX_URL.lower(), cfg.pip_index_url)

    args: dict[str, str] = {}
    for name, value in (
        (ARG_BASE_IMAGE, base_image),
        (ARG_APT_MIRROR, apt_mirror),
        (ARG_PIP_INDEX_URL, pip_index_url),
    ):
        if value:
            args[name] = value

    notes = [
        f"base image: {base_image or 'Dockerfile default'}",
        f"apt mirror: {apt_mirror or 'distro default'}",
        f"pip index: {pip_index_url or 'PyPI default'}",
    ]
    return SandboxBuildPlan(
        tag=tag,
        tag_source=tag_source,
        context_dir=repo_root / SANDBOX_IMAGE_CONTEXT,
        build_args=args,
        sources_note="; ".join(notes),
    )


# --------------------------------------------------------------------------
# Failure translation: "which source was unreachable", from build output
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class _FailurePattern:
    #: Which build input this line implicates; "" = generic docker failure.
    source: str
    pattern: re.Pattern[str]


# Ordered most-specific first. These are the shapes apt / pip / the
# registry daemon actually print (stable across distro and pip versions);
# anything unmatched falls through to the generic hint. Patterns are
# deliberately *unanchored*: buildkit prefixes every log line with
# "#5 1.234 ", so no line-start assumption survives real output.
_PATTERNS: tuple[_FailurePattern, ...] = (
    # apt: "E: Failed to fetch <url>", "Err:1 <url> <suite> ...",
    # "Temporary failure resolving 'host'"
    _FailurePattern(
        "apt_mirror",
        re.compile(
            r"Failed to fetch (\S+)"
            r"|Temporary failure resolving '?([\w.-]+)"
            r"|Err:\s*\S+\s+(https?://\S+)"
        ),
    ),
    # pip: "Could not fetch URL <url>", "ConnectTimeoutError ... (to
    # [host]:443)", ReadTimeout wording.
    _FailurePattern(
        "pip_index_url",
        re.compile(
            r"Could not fetch URL (\S+)"
            r"|ConnectTimeoutError.*?\(to \[?([^:\]\s]+)"
            r"|ReadTimeoutError.*?request to (\S+)"
        ),
    ),
    # docker pull / metadata resolution for the *base image*
    _FailurePattern(
        "base_image",
        re.compile(
            r"failed to resolve source metadata for (\S+)"
            r"|pull access denied for (\S+)"
            r"|Error response from daemon: [^\n]*(?:dial tcp|TLS handshake timeout)"
            r"|net/http: [^\n]*(?:dial tcp|TLS handshake timeout)"
        ),
    ),
)

_SOURCE_LABELS = {
    "apt_mirror": "apt mirror (settings.sandbox.apt_mirror)",
    "pip_index_url": "pip index (settings.sandbox.pip_index_url)",
    "base_image": "base image (settings.sandbox.base_image / docker registry)",
}

_FINGERPRINT = re.compile(r"https?://([^/\s'\"]+)")
# A bare hostname when no URL survived the line cut (apt's "resolving
# 'host'" wording), domain-suffix required so suite names like "trixie"
# are not mistaken for servers.
_HOSTNAME = re.compile(r"\b[\w][\w-]*(?:\.[\w-]+)*\.[A-Za-z]{2,}\b")


def describe_build_failure(build_output: str, plan: SandboxBuildPlan) -> str:
    """Turn captured (combined stdout+stderr) docker build output into a
    diagnosis that names the failing source, or a generic hint if the
    output matches none of the known network shapes."""
    for fp in _PATTERNS:
        match = fp.pattern.search(build_output)
        if match is None:
            continue
        host = ""
        raw = next((g for g in match.groups() if g), "")
        if url := _FINGERPRINT.search(raw):
            host = url.group(1)
        elif name := _HOSTNAME.search(raw):
            host = name.group(0)
        label = _SOURCE_LABELS[fp.source]
        where = f" — host {host}" if host else ""
        return (
            f"sandbox image build failed at the {label}{where}. "
            f"Offending line: {match.group(0).strip()[:200]!r}. "
            "Fix: reach that source (proxy/mirror), point the setting at "
            "one that answers, or unset it to fall back to the upstream "
            "default. These are build-time inputs only — the container's "
            "runtime network stays settings.sandbox.network_mode. "
            f"(Plan for this build: {plan.sources_note}; tag: {plan.tag} "
            f"from {plan.tag_source}.)"
        )
    return (
        "sandbox image build failed without a recognizable source error; "
        "re-run showing docker output above this line. Planned sources: "
        f"{plan.sources_note}; tag: {plan.tag} ({plan.tag_source})."
    )
