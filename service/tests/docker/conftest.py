"""Shared plumbing for the docker-marked suites (T6.3/T6.4).

One session-scoped image build (the T6.3 tag) and one daemon gate: a
machine without a usable Docker daemon skips the whole directory instead
of failing it — the default `make test` never reaches here at all
(`-m 'not live and not docker'`), this only governs `make test-docker`.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

# tests/docker -> tests -> service -> repo root (the image context lives
# at the root, alongside config/).
REPO_ROOT = Path(__file__).resolve().parents[3]
IMAGE_CONTEXT = REPO_ROOT / "sandbox" / "image"
TEST_TAG = "vanilla-agent/sandbox:t63-test"

DOCKER_OK = (
    shutil.which("docker") is not None
    and subprocess.run(
        ["docker", "info", "-f", "{{.ServerVersion}}"],
        capture_output=True,
        check=False,
    ).returncode
    == 0
)


def raw_docker(*args: str, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    """Synchronous docker CLI for fixtures/helpers (the code under test
    uses its own async runner; tests keep theirs separate on purpose)."""
    return subprocess.run(
        ["docker", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


@pytest.fixture(scope="session", autouse=True)
def _require_docker() -> None:
    if not DOCKER_OK:
        pytest.skip("no usable Docker daemon (make test-docker needs one)")


@pytest.fixture(scope="session")
def built_image() -> str:
    if not (IMAGE_CONTEXT / "Dockerfile").is_file():
        pytest.skip("sandbox/image/Dockerfile missing")
    probe = raw_docker("image", "inspect", TEST_TAG)
    if probe.returncode != 0:
        build = raw_docker("build", "-t", TEST_TAG, str(IMAGE_CONTEXT), timeout=900)
        if build.returncode != 0:
            pytest.fail(
                "sandbox image build failed:\n" + (build.stdout + build.stderr)[-4000:]
            )
    return TEST_TAG
