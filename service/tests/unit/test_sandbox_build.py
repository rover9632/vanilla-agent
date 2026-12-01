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

    def test_empty_override_forces_upstream_default(self) -> None:
        # `--apt-mirror ""` is an explicit "no mirror", distinct from
        # "the flag was not passed" (None).
        cfg = SandboxConfig.model_validate({"apt_mirror": "https://a.test/debian"})
        plan = plan_for(cfg, apt_mirror="")
        assert ARG_APT_MIRROR not in plan.build_args
        assert "distro default" in plan.sources_note

    def test_tag_precedence_cli_then_config_then_env_then_default(self) -> None:
        cfg = SandboxConfig(image_tag="cfg:1")
        assert plan_for(cfg).tag == "cfg:1"
        assert plan_for(cfg, tag="cli:2").tag == "cli:2"
        assert plan_for(cfg, tag="  ").tag == "cfg:1"
        plain = plan_for(SandboxConfig(), env_image="host:3")
        assert (plain.tag, plain.tag_source) == ("host:3", "env SANDBOX_IMAGE")
        assert plan_for(SandboxConfig()).tag_source == "default"

    def test_note_names_every_source_even_unset(self) -> None:
        note = plan_for().sources_note
        assert "Dockerfile default" in note
        assert "distro default" in note
        assert "PyPI default" in note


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

    def test_pull_failure_names_the_base_image(self) -> None:
        message = describe_build_failure(PULL_FAILURE, plan_for())
        assert "base image" in message
        assert "python:3.99-nonexistent" in message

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
