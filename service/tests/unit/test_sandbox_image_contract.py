"""M16 contract guard: sandbox image files ↔ docs/sandbox.md §2.

docs/sandbox.md declares itself the image toolchain *contract*. Three files
state the same truth (Dockerfile apt list, requirements.txt pins, the §2
tables); this test is what stops them from drifting apart. Hermetic on
purpose — it parses files, so it runs inside plain `make test`, on machines
with no Docker daemon, and it must fail there too (a missing image cannot
excuse an undocumented capability change).

Rules:
- every apt package token in the Dockerfile's install list appears in
  docs/sandbox.md wrapped in backticks (backticks kill substring
  false-positives like "less" inside "regardless");
- every `name==version` pin in requirements.txt appears verbatim;
- the baked yq version appears verbatim.
"""

from __future__ import annotations

import re

from app.core.env import REPO_ROOT

DOCKERFILE = REPO_ROOT / "sandbox" / "image" / "Dockerfile"
REQUIREMENTS = REPO_ROOT / "sandbox" / "image" / "requirements.txt"
SANDBOX_DOC = REPO_ROOT / "docs" / "sandbox.md"


def _apt_packages() -> list[str]:
    lines = DOCKERFILE.read_text(encoding="utf-8").splitlines()
    try:
        start = next(i for i, ln in enumerate(lines) if "apt-get install" in ln)
    except (
        StopIteration
    ):  # pragma: no cover - a Dockerfile without apt is a different bug
        raise AssertionError("no `apt-get install` found in sandbox/image/Dockerfile")
    pkgs: list[str] = []
    for ln in lines[start + 1 :]:
        stripped = ln.strip()
        if not stripped or stripped.startswith("#"):
            continue  # comment-only lines are stripped by the Dockerfile parser
        m = re.match(r"([a-z0-9][a-z0-9._+-]*)\s*(?:;\s*\\|\\)$", stripped)
        if m:
            pkgs.append(m.group(1))
        if stripped.endswith(";") or not stripped.endswith("\\"):
            break  # last package line terminates the continuation
    assert pkgs, "apt package list parsed empty — did the Dockerfile shape change?"
    return pkgs


def _pip_pins() -> list[str]:
    pins: list[str] = []
    for ln in REQUIREMENTS.read_text(encoding="utf-8").splitlines():
        m = re.match(r"([A-Za-z0-9._-]+)==([^#\s]+)", ln.strip())
        if m:
            pins.append(f"{m.group(1)}=={m.group(2)}")
    assert pins, "requirements.txt has no pins"
    return pins


def _yq_version() -> str:
    text = DOCKERFILE.read_text(encoding="utf-8")
    m = re.search(r"^ARG YQ_VERSION=(\S+)$", text, re.MULTILINE)
    assert m, "no pinned `ARG YQ_VERSION` in sandbox/image/Dockerfile"
    return m.group(1)


class TestToolchainContractSync:
    def setup_method(self) -> None:
        self.doc = SANDBOX_DOC.read_text(encoding="utf-8")

    def test_every_apt_package_is_documented(self) -> None:
        for pkg in _apt_packages():
            assert f"`{pkg}`" in self.doc, (
                f"sandbox/image/Dockerfile installs apt package '{pkg}' but "
                "docs/sandbox.md §2 does not list it (backticked) — the "
                "toolchain contract has two authors now; fix one of them"
            )

    def test_every_pip_pin_is_documented_verbatim(self) -> None:
        for pin in _pip_pins():
            assert pin in self.doc, (
                f"requirements.txt pins '{pin}' but docs/sandbox.md §2 does "
                "not carry the same name==version"
            )

    def test_yq_pinned_version_is_documented(self) -> None:
        assert _yq_version() in self.doc
