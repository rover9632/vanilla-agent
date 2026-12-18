"""T6.3: build-input composition and the failure-source translation.

The translation cases use the *literal shapes* apt/pip/dockerd print (the
docker-marked suite re-runs one through a real build). The rule under
test is plan §12's: a failed build must name the source, never just the
exit code.
"""

from __future__ import annotations

from pathlib import Path

from app.config.schema import NetworkMode, SandboxConfig
from app.core.env import DEFAULT_SANDBOX_IMAGE
from app.sandbox.build import (
    ARG_APT_MIRROR,
    ARG_BASE_IMAGE,
    ARG_BUILD_PROXY,
    ARG_PIP_INDEX_URL,
    SANDBOX_IMAGE_CONTEXT,
    compose_build_plan,
    describe_build_failure,
)

REPO = Path("/repo")


def plan_for(
    cfg: SandboxConfig | None = None,
    *,
    env_image: str = DEFAULT_SANDBOX_IMAGE,
    **overrides: str | None,
):
    plan = compose_build_plan(
        cfg or SandboxConfig(),
        repo_root=REPO,
        env_image=env_image,
        overrides=overrides or None,
    )
    return plan


class TestComposePlan:
    def test_defaults_produce_no_build_args(self) -> None:
        plan = plan_for()
        assert dict(plan.build_args) == {}
        assert plan.tag == DEFAULT_SANDBOX_IMAGE
        assert plan.context_dir == REPO / SANDBOX_IMAGE_CONTEXT
        assert plan.docker_command() == [
            "docker",
            "build",
            "-t",
            DEFAULT_SANDBOX_IMAGE,
            str(REPO / SANDBOX_IMAGE_CONTEXT),
        ]

    def test_config_sources_become_build_args(self) -> None:
        cfg = SandboxConfig.model_validate(
            {
                "base_image": "registry.internal/mirror/python:3.13-slim",
                "apt_mirror": "https://mirror.internal/debian",
                "pip_index_url": "https://mirror.internal/pypi/simple",
            }
        )
        plan = plan_for(cfg)
        assert plan.build_args == {
            ARG_BASE_IMAGE: "registry.internal/mirror/python:3.13-slim",
            ARG_APT_MIRROR: "https://mirror.internal/debian",
            ARG_PIP_INDEX_URL: "https://mirror.internal/pypi/simple",
        }
        argv = plan.docker_command()
        assert "--build-arg" in argv
        assert f"{ARG_APT_MIRROR}=https://mirror.internal/debian" in argv

    def test_cli_overrides_beat_config(self) -> None:
        cfg = SandboxConfig.model_validate({"apt_mirror": "https://a.test/debian"})
        plan = plan_for(cfg, apt_mirror="https://b.test/debian")
        assert plan.build_args[ARG_APT_MIRROR] == "https://b.test/debian"

    def test_empty_override_forces_upstream(self) -> None:
        # `--apt-mirror ""` is an explicit "build against upstream",
        # distinct both from "flag not passed" (None → Dockerfile default)
        # and from a settings value. Because the Dockerfile now bakes mirror
        # defaults, omitting the knob no longer means upstream — the empty
        # build-arg has to *reach* docker so the Dockerfile's empty-branch
        # (skip apt sources rewrite / drop --index-url) actually runs.
        cfg = SandboxConfig.model_validate({"apt_mirror": "https://a.test/debian"})
        plan = plan_for(cfg, apt_mirror="")
        assert plan.build_args[ARG_APT_MIRROR] == ""
        argv = plan.docker_command()
        assert f"{ARG_APT_MIRROR}=" in argv  # emitted as an empty --build-arg
        assert "upstream (forced empty override)" in plan.sources_note

    def test_unset_knobs_defer_to_dockerfile_default(self) -> None:
        # Not passed (None) ≠ empty. Unset falls through to whatever the
        # Dockerfile baked in; only an explicit "" forces upstream.
        cfg = SandboxConfig.model_validate({"apt_mirror": "https://a.test/debian"})
        plan = plan_for(cfg)  # no override
        assert plan.build_args[ARG_APT_MIRROR] == "https://a.test/debian"
        plan2 = plan_for(SandboxConfig())  # config unset, no override
        assert ARG_APT_MIRROR not in plan2.build_args
        assert "apt mirror: Dockerfile default" in plan2.sources_note

    def test_build_proxy_is_forwarded_and_adds_host_network(self) -> None:
        # CLI-only knob; a host-loopback proxy needs --network host or the
        # build container cannot reach it.
        plan = plan_for(SandboxConfig(), build_proxy="socks5://127.0.0.1:1080")
        assert plan.build_args[ARG_BUILD_PROXY] == "socks5://127.0.0.1:1080"
        argv = plan.docker_command()
        assert "--network" in argv and "host" in argv
        assert f"{ARG_BUILD_PROXY}=socks5://127.0.0.1:1080" in argv
        assert "--network host" in plan.sources_note

    def test_build_proxy_url_is_masked_in_the_note(self) -> None:
        plan = plan_for(SandboxConfig(), build_proxy="https://u:s3cr3t@proxy:8080")
        assert "u:s3cr3t" not in plan.sources_note
        assert "https://proxy:8080" in plan.sources_note
        # but the real value still reaches the build arg
        assert plan.build_args[ARG_BUILD_PROXY] == "https://u:s3cr3t@proxy:8080"

    def test_build_proxy_can_come_from_settings_overlay(self) -> None:
        # Untracked local overlays may carry it; the compose path honors it.
        cfg = SandboxConfig.model_validate({"build_proxy": "socks5://proxy:1080"})
        plan = plan_for(cfg)
        assert plan.build_args[ARG_BUILD_PROXY] == "socks5://proxy:1080"
        assert "--network" in plan.docker_command()

    def test_empty_proxy_override_disables_settings_proxy(self) -> None:
        cfg = SandboxConfig.model_validate({"build_proxy": "socks5://proxy:1080"})
        plan = plan_for(cfg, build_proxy="")
        assert ARG_BUILD_PROXY not in plan.build_args
        assert "--network" not in plan.docker_command()

    def test_no_proxy_means_no_network_host(self) -> None:
        # The default build must NOT silently gain host networking — that
        # is only justified by an explicit proxy.
        plan = plan_for(SandboxConfig(), apt_mirror="https://a.test/debian")
        assert "--network" not in plan.docker_command()
        assert ARG_BUILD_PROXY not in plan.build_args

    def test_empty_build_proxy_is_ignored(self) -> None:
        plan = plan_for(SandboxConfig(), build_proxy="   ")
        assert ARG_BUILD_PROXY not in plan.build_args
        assert "--network" not in plan.docker_command()

    def test_empty_base_image_is_not_forwarded(self) -> None:
        # FROM cannot be empty, so an empty base-image override just falls
        # through to the Dockerfile default rather than emitting `BASE_IMAGE=`.
        plan = plan_for(SandboxConfig(), base_image="")
        assert ARG_BASE_IMAGE not in plan.build_args
        assert "--build-arg BASE_IMAGE=" not in " ".join(plan.docker_command())

    def test_tag_precedence_cli_then_config_then_env_then_default(self) -> None:
        cfg = SandboxConfig(image_tag="cfg:1")
        assert plan_for(cfg).tag == "cfg:1"
        assert plan_for(cfg, tag="cli:2").tag == "cli:2"
        assert plan_for(cfg, tag="  ").tag == "cfg:1"
        plain = plan_for(SandboxConfig(), env_image="host:3")
        assert (plain.tag, plain.tag_source) == ("host:3", "env SANDBOX_IMAGE")
        assert plan_for(SandboxConfig()).tag_source == "default"

    def test_note_names_every_source_even_unset(self) -> None:
        # Every knob is named even when unset — but "unset" now points at
        # the Dockerfile's baked default, not upstream, so all three say so.
        note = plan_for().sources_note
        assert "base image: Dockerfile default" in note
        assert "apt mirror: Dockerfile default" in note
        assert "pip index: Dockerfile default" in note


APT_FAILURE = """
Get:1 http://deb.debian.org/debian trixie InRelease [140 kB]
Err:2 https://deb.debian.invalid/debian trixie InRelease
  Something something
E: Failed to fetch https://deb.debian.invalid/debian/dists/trixie/InRelease \
  Temporary failure resolving 'deb.debian.invalid'
E: Some index files failed to download.
"""

PIP_FAILURE = """
Collecting requests==2.32.4
WARNING: Retrying (Retry(total=4, ...)) after connection broken by \
 'ConnectTimeoutError(<HTTPSConnection(host='pypi.invalid.test', port=443)>, \
 'Operation timed out')': /simple/requests/
ERROR: Could not fetch URL https://pypi.invalid.test/simple/requests/: There \
 was a problem confirming the ssl certificate.
"""

# M16 real shape: the index answers but has no distribution for the pin —
# an availability failure of the index, not a network one.
PIP_MISSING_VERSION = """
ERROR: Could not find a version that satisfies the requirement \\
 python-calamine==0.11.0 (from versions: 0.9.0, 0.9.1, 0.10.0)
ERROR: No matching distribution found for python-calamine==0.11.0
"""


# M16: the two shapes the yq download layer prints when the CDN resets
# (real build log, 2026-12-18) and when bytes drift from the pinned ledger.
YQ_CURL_FAILURE = """
#9 300.5 curl: (56) Recv failure: Connection reset by peer
ERROR: process "/bin/sh -c set -eux; arch=..." did not complete successfully: exit code: 56
"""

YQ_CURL_DNS_FAILURE = """
#9 3.21 curl: (6) Could not resolve host: github.com
ERROR: process "/bin/sh -c set -eux" did not complete successfully: exit code: 6
"""

YQ_SHA_FAILURE = """
#9 41.02 /tmp/yq: FAILED
#9 41.02 sha256sum: WARNING: 1 computed checksum did NOT match
"""

PULL_FAILURE = (
    "#1 [internal] load build definition\n"
    "ERROR: failed to solve: python:3.99-nonexistent: failed to resolve "
    "source metadata for docker.io/library/python:3.99-nonexistent: "
    "unexpected status from HEAD request to "
    "https://registry-1.docker.io/v2/library/python/manifests/3.99-nonexistent: "
    "404 Not Found\n"
)


class TestFailureTranslation:
    def test_apt_failure_names_the_mirror(self) -> None:
        message = describe_build_failure(APT_FAILURE, plan_for())
        assert "apt mirror" in message
        assert "deb.debian.invalid" in message
        assert "settings.sandbox.apt_mirror" in message

    def test_pip_failure_names_the_index(self) -> None:
        message = describe_build_failure(PIP_FAILURE, plan_for())
        assert "pip index" in message
        assert "pypi.invalid.test" in message

    def test_pip_missing_version_names_the_index(self) -> None:
        # Availability shape (M16, hit for real): index reachable, pin absent.
        # Still the index's story to tell, with the exact pin.
        message = describe_build_failure(PIP_MISSING_VERSION, plan_for())
        assert "pip index" in message
        assert "python-calamine==0.11.0" in message

    def test_pull_failure_names_the_base_image(self) -> None:
        message = describe_build_failure(PULL_FAILURE, plan_for())
        assert "base image" in message
        assert "python:3.99-nonexistent" in message

    def test_yq_curl_failure_names_the_yq_source(self) -> None:
        # M16: curl's only build use is the yq binary fetch; a CDN reset must
        # name that knob, not fall to the generic hint.
        message = describe_build_failure(YQ_CURL_FAILURE, plan_for())
        assert "yq release download" in message
        assert "YQ_DOWNLOAD_BASE" in message

    def test_yq_dns_failure_names_the_host(self) -> None:
        message = describe_build_failure(YQ_CURL_DNS_FAILURE, plan_for())
        assert "yq release download" in message
        assert "github.com" in message

    def test_yq_checksum_drift_is_recognized(self) -> None:
        # sha256sum mismatch is a *content* failure (pinned bytes vs fetched),
        # still owned by the yq knobs, not the generic fallback.
        message = describe_build_failure(YQ_SHA_FAILURE, plan_for())
        assert "yq release download" in message

    def test_unrecognized_output_still_shows_the_plan(self) -> None:
        plan = plan_for(SandboxConfig.model_validate({"network_mode": "none"}))
        message = describe_build_failure("unknown builder panic", plan)
        assert "without a recognizable source error" in message
        assert plan.tag in message

    def test_translation_never_claims_runtime_network_is_affected(self) -> None:
        # The ADR-005 distinction must survive in the operator message.
        message = describe_build_failure(APT_FAILURE, plan_for())
        assert "build-time inputs only" in message
        assert "network_mode" in message


class TestPlanShape:
    def test_plan_does_not_execute_anything(self) -> None:
        # compose/translate are pure: importing this module needs no docker,
        # and the module itself must not grow an execution path.
        import inspect

        import app.sandbox.build as build_mod

        sources = inspect.getsource(build_mod)
        assert "subprocess" not in sources
        assert "asyncio" not in sources

    def test_consumed_limits_and_plan_agree_on_image(self) -> None:
        from app.sandbox.base import SandboxLimits

        cfg = SandboxConfig(image_tag="vanilla-agent/sandbox:pin")
        limits = SandboxLimits.from_config(cfg)
        plan = plan_for(cfg)
        assert limits.image == plan.tag == "vanilla-agent/sandbox:pin"
        # The config also feeds the runtime side unchanged: the plan never
        # consults network_mode (build != run, ADR-005).
        assert cfg.network_mode == NetworkMode.NONE
