"""Pure half of ``make sandbox-build`` (T6.3).

Deployment networks differ (plan §12): some hosts reach PyPI and Docker Hub
directly, some only through an apt mirror / pip index / registry mirror.
``settings.sandbox`` therefore carries optional build-input overrides
(``base_image`` / ``apt_mirror`` / ``pip_index_url``) that feed the
Dockerfile's ``ARG``s, plus a CLI-only ``build_proxy`` knob (M16: a
proxy URL is a deployment fact, not a reviewed config value), and — the
part that actually costs debugging time otherwise — a failed build must
name *which source* was unreachable instead of surfacing a bare docker
exit code.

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

#: The Dockerfile's ARG names that this layer may pass. Only these are
#: emitted; an unset knob keeps whatever the Dockerfile baked in as its
#: default (the reference deployment's mirror, or upstream if the
#: Dockerfile ships no default), so the shipped config needs no mirror
#: entries unless the deployment overrides them.
#:
#: ``BUILD_PROXY`` (M16) feeds the build-time curl only — it is a
#: deployment fact, so its value belongs to the CLI/local overlay, never
#: to tracked config. When set, ``docker_command`` also adds
#: ``--network host``: a host-loopback proxy (``socks5://127.0.0.1:…``)
#: is unreachable from the default bridge build netns, where 127.0.0.1
#: is the build container itself. Build-time only — the container's
#: runtime network stays ``settings.sandbox.network_mode`` (ADR-005).
#:
#: ``YQ_DOWNLOAD_BASE`` (the mikefarah yq binary fetch) is deliberately
#: *not* here: its default is plain GitHub, which needs no deployment-
#: specific injection; reachability problems are solved by ``BUILD_PROXY``
#: first, and a mirror of the release tree itself is the rare fallback —
#: ``docker build --build-arg YQ_DOWNLOAD_BASE=...`` covers it.
ARG_BASE_IMAGE = "BASE_IMAGE"
ARG_APT_MIRROR = "APT_MIRROR"
ARG_PIP_INDEX_URL = "PIP_INDEX_URL"
ARG_BUILD_PROXY = "BUILD_PROXY"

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
        """The argv to run (never a shell string — no quoting surprises).

        Presence, not truthiness: an empty ``APT_MIRROR=``/``PIP_INDEX_URL=``
        entry is a deliberate "force upstream" override and must reach docker.
        ``--network host`` is added only when a build proxy is set (see
        ARG_BUILD_PROXY): a host-loopback proxy is unreachable from the
        default bridge build netns.
        """
        argv = [docker_bin, "build"]
        if ARG_BUILD_PROXY in self.build_args:
            argv += ["--network", "host"]
        for name in (
            ARG_BASE_IMAGE,
            ARG_APT_MIRROR,
            ARG_PIP_INDEX_URL,
            ARG_BUILD_PROXY,
        ):
            if name in self.build_args:
                argv += ["--build-arg", f"{name}={self.build_args[name]}"]
        argv += ["-t", self.tag, str(self.context_dir)]
        return argv


def _mask_proxy(proxy: str) -> str:
    """Strip userinfo from a proxy URL for safe logging.

    ``socks5://user:pass@host:port`` -> ``socks5://host:port``; a bare
    ``host:port`` or malformed value is returned unchanged (nothing to
    mask). Never raises — logging must not be the thing that fails a
    build report.
    """
    m = re.match(r"^([a-zA-Z][\w+-]*://)([^/@]*@)?(.+)$", proxy)
    if m is None:
        return proxy
    return m.group(1) + m.group(3)


def compose_build_plan(
    cfg: SandboxConfig,
    *,
    repo_root: Path,
    env_image: str = DEFAULT_IMAGE,
    overrides: Mapping[str, str | None] | None = None,
) -> SandboxBuildPlan:
    """Resolve ``settings.sandbox`` (+ optional CLI overrides) into a plan.

    Precedence everywhere: explicit override > ``settings.sandbox`` >
    build-arg omitted > Dockerfile's baked-in default. Overrides use an
    empty string to mean "force the upstream source" — distinct from
    ``None`` ("not specified on this command line") and from settings
    being unset. That distinction *matters* because the Dockerfile ships
    mirror defaults (its ARGs are not empty): omitting a knob now lands on
    the Dockerfile's mirror, while an explicit empty override passes
    ``NAME=`` through so the Dockerfile's own empty-value branches run
    (APT sed skipped; pip drops ``--index-url``) and the build uses
    upstream archives. Only ``APT_MIRROR``/``PIP_INDEX_URL`` have a
    meaningful empty value — ``FROM ${BASE_IMAGE}`` cannot be empty, so an
    empty ``base_image`` override just falls through to the default.

    ``build_proxy`` is the exception: CLI-only (no ``settings.sandbox``
    field, since a proxy URL is a deployment fact rather than a reviewed
    capability), truthy-only, and it makes ``docker_command`` add
    ``--network host`` so a host-loopback proxy is actually reachable.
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
    # Truthy-only, and "" never reaches docker (unlike the mirror knobs —
    # there is no meaningful "force empty": empty IS the no-proxy default).
    # Settings-side the field only ever gets set in an UNTRACKED local
    # overlay; tracked config must not carry a proxy URL (deployment fact,
    # possibly with credentials).
    raw_proxy = ov.get("build_proxy")
    if raw_proxy is not None:
        # Explicit on the command line — including "", which disables an
        # overlay-provided proxy for this one build.
        build_proxy = raw_proxy.strip() or None
    else:
        build_proxy = cfg.build_proxy or None

    args: dict[str, str] = {}
    if base_image:
        args[ARG_BASE_IMAGE] = base_image
    for name, value in (
        (ARG_APT_MIRROR, apt_mirror),
        (ARG_PIP_INDEX_URL, pip_index_url),
    ):
        if value is not None:
            # "" is meaningful here: pass it as an explicit empty build-arg.
            args[name] = value
    if build_proxy:
        args[ARG_BUILD_PROXY] = build_proxy

    def label(value: str | None, empty_means_upstream: bool = False) -> str:
        if value:
            return value
        if value == "" and empty_means_upstream:
            return "upstream (forced empty override)"
        return "Dockerfile default"

    notes = [
        f"base image: {label(base_image)}",
        f"apt mirror: {label(apt_mirror, empty_means_upstream=True)}",
        f"pip index: {label(pip_index_url, empty_means_upstream=True)}",
    ]
    if build_proxy:
        # Masked: a proxy URL may carry userinfo credentials — name only the
        # scheme+host so the pre-build log is safe to paste into a report.
        notes.append(f"build proxy: {_mask_proxy(build_proxy)} (+ --network host)")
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
    # [host]:443)", ReadTimeout wording — and the AVAILABILITY shape
    # (M16, hit for real): the index answers but has no distribution for
    # the pin. Same source (the index), different fix.
    _FailurePattern(
        "pip_index_url",
        re.compile(
            r"Could not fetch URL (\S+)"
            r"|ConnectTimeoutError.*?\(to \[?([^:\]\s]+)"
            r"|ReadTimeoutError.*?request to (\S+)"
            r"|No matching distribution found for (\S+)"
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
    # M16: the yq layer is curl's only use in this build; sha256sum's
    # refusal shapes mean the fetched bytes drifted from the pinned ledger.
    _FailurePattern(
        "yq_download",
        re.compile(
            r"curl: \(\d+\) ([^\n]*)"
            r"|(sha256sum: WARNING[^\n]*)"
            r"|(/tmp/yq: FAILED)"
        ),
    ),
)

_SOURCE_LABELS = {
    "apt_mirror": "apt mirror (settings.sandbox.apt_mirror)",
    "pip_index_url": "pip index (settings.sandbox.pip_index_url)",
    "base_image": "base image (settings.sandbox.base_image / docker registry)",
    "yq_download": "yq release download (Dockerfile ARG YQ_DOWNLOAD_BASE/"
    "YQ_VERSION/YQ_SHA256_*; not settings-injected — override at "
    "`docker build --build-arg` or move the ARG default)",
}

# Only these two knobs have a meaningful empty override that forces the
# upstream source (the Dockerfile branches on `[ -n "$…" ]` / `${…:+…}`);
# `base_image` cannot be empty, so we do not suggest it there.
_UPSTREAM_FALLBACK_HINT = {
    "apt_mirror": "or force upstream with an explicit empty override "
    '(`--apt-mirror ""`)',
    "pip_index_url": "or force upstream with an explicit empty override "
    '(`--pip-index-url ""`)',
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
        hint = _UPSTREAM_FALLBACK_HINT.get(fp.source, "")
        where = f" — host {host}" if host else ""
        return (
            f"sandbox image build failed at the {label}{where}. "
            f"Offending line: {match.group(0).strip()[:200]!r}. "
            "Fix: reach that source (proxy/mirror), point the setting at "
            "one that answers" + (f", {hint}" if hint else "") + ". "
            "These are build-time inputs only — the container's "
            "runtime network stays settings.sandbox.network_mode. "
            f"(Plan for this build: {plan.sources_note}; tag: {plan.tag} "
            f"from {plan.tag_source}.)"
        )
    return (
        "sandbox image build failed without a recognizable source error; "
        "re-run showing docker output above this line. Planned sources: "
        f"{plan.sources_note}; tag: {plan.tag} ({plan.tag_source})."
    )
