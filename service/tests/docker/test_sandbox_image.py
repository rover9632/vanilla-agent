"""T6.3 docker-marked acceptance: the prebaked image really works offline.

Run with ``make test-docker`` (needs a Docker daemon; the whole module
skips when one is absent — the default gate stays hermetic).

What this suite exists to prove, per plan T6.3's acceptance column:
1. build + exec echo round-trip through the image;
2. under ``--network none`` (the shipped default, D8) the *entire baked
   toolchain* runs — any step that quietly needed the network at runtime
   is a defect, by definition;
3. ``none`` really blocks: a runtime fetch fails, not hangs;
4. an unreachable apt mirror fails the *build* loudly and the translator
   names that source (plan §12) — fed with genuine docker output, not a
   fixture.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

# tests/docker -> tests -> service -> repo root (the image context lives at
# the root, alongside config/).
REPO_ROOT = Path(__file__).resolve().parents[3]
IMAGE_CONTEXT = REPO_ROOT / "sandbox" / "image"
TEST_TAG = "vanilla-agent/sandbox:t63-test"

_DOCKER_OK = (
    shutil.which("docker") is not None
    and subprocess.run(
        ["docker", "info", "-f", "{{.ServerVersion}}"],
        capture_output=True,
        check=False,
    ).returncode
    == 0
)

pytestmark = [
    pytest.mark.docker,
    pytest.mark.skipif(not _DOCKER_OK, reason="no usable Docker daemon"),
]


def run(*argv: str, timeout: int = 600) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv, capture_output=True, text=True, timeout=timeout, check=False
    )


@pytest.fixture(scope="module")
def built_image() -> str:
    if not (IMAGE_CONTEXT / "Dockerfile").is_file():
        pytest.skip("sandbox/image/Dockerfile missing")
    result = run("docker", "build", "-t", TEST_TAG, str(IMAGE_CONTEXT))
    if result.returncode != 0:
        pytest.fail(
            "sandbox image build failed:\n" + (result.stdout + result.stderr)[-4000:]
        )
    return TEST_TAG


def docker_run(
    tag: str, *cmd: str, network: str = "none"
) -> subprocess.CompletedProcess[str]:
    return run("docker", "run", "--rm", "--network", network, tag, *cmd)


class TestBuildAndExec:
    def test_exec_echo_roundtrip(self, built_image: str) -> None:
        result = docker_run(built_image, "echo", "hello-from-sandbox")
        assert result.returncode == 0
        assert result.stdout.strip() == "hello-from-sandbox"

    def test_runs_as_nonroot(self, built_image: str) -> None:
        result = docker_run(built_image, "id", "-u")
        assert result.stdout.strip() == "10001"

    def test_workdir_exists_writable(self, built_image: str) -> None:
        result = docker_run(built_image, "sh", "-c", "touch /work/probe && ls /work")
        assert result.returncode == 0
        assert "probe" in result.stdout


class TestToolchainOffline:
    """Every binary the M6 builtin tools will invoke (fs is host-side per
    ADR-006; search T6.6 needs rg/fd/find; shell T6.6 needs bash/git/jq and
    friends) must answer *under `--network none`*."""

    @pytest.mark.parametrize(
        "cmd",
        [
            ["bash", "--version"],
            ["git", "--version"],
            ["rg", "--version"],
            ["fd", "--version"],
            ["jq", "--version"],
            ["find", "--version"],
            ["grep", "--version"],
            ["tar", "--version"],
            ["python3", "--version"],
            ["python3", "-c", "import requests, httpx; print('ok')"],
        ],
    )
    def test_tool_works_without_network(self, built_image: str, cmd: list[str]) -> None:
        result = docker_run(built_image, *cmd)
        assert result.returncode == 0, f"{cmd} failed: {result.stderr}"

    def test_git_status_works_in_a_real_repo(self, built_image: str) -> None:
        result = docker_run(
            built_image,
            "bash",
            "-c",
            "cd /work && git init -q probe && cd probe && "
            "echo hi > f && git add f && git -c user.email=t@t -c user.name=t "
            "commit -qm x && git status --porcelain=v1 && echo DONE",
        )
        assert result.returncode == 0, result.stderr
        assert "DONE" in result.stdout


class TestNetworkNoneIsReal:
    def test_runtime_fetch_fails_not_hangs(self, built_image: str) -> None:
        result = docker_run(
            built_image,
            "python3",
            "-c",
            "import urllib.request; urllib.request.urlopen('http://example.com', timeout=5)",
        )
        assert result.returncode != 0
        combined = result.stdout + result.stderr
        # ENETUNREACH surfaces as OSError; the point (D8) is a fast,
        # explainable failure — T6.6 translates exactly these shapes.
        assert (
            "URLError" in combined or "OSError" in combined or "unreachable" in combined
        )

    def test_dns_also_dead(self, built_image: str) -> None:
        result = docker_run(
            built_image,
            "python3",
            "-c",
            "import socket; socket.gethostbyname('example.com')",
        )
        assert result.returncode != 0


class TestUnreachableMirrorBuildFailsLoudly:
    def test_apt_mirror_names_itself_in_the_failure(self) -> None:
        from app.config.schema import SandboxConfig
        from app.sandbox.base import SandboxLimits
        from app.sandbox.build import compose_build_plan, describe_build_failure

        cfg = SandboxConfig.model_validate(
            {
                "apt_mirror": "https://deb.debian.invalid/debian",
                "image_tag": "vanilla-agent/sandbox:t63-badmirror",
            }
        )
        plan = compose_build_plan(cfg, repo_root=REPO_ROOT)
        result = run(*plan.docker_command(), timeout=900)
        assert result.returncode != 0, (
            "build with an unreachable apt mirror unexpectedly succeeded — "
            "the mirror injection is not reaching apt"
        )
        diagnosis = describe_build_failure(
            (result.stdout or "") + "\n" + (result.stderr or ""),
            plan,
        )
        # The acceptance phrasing: the operator learns *which source* died,
        # and that the setting to fix lives in settings.sandbox.
        assert "apt mirror" in diagnosis
        assert "deb.debian.invalid" in diagnosis
        assert "settings.sandbox.apt_mirror" in diagnosis
        # And the consumed-limits view agrees on the tag, no surprises.
        assert SandboxLimits.from_config(cfg).image == plan.tag
