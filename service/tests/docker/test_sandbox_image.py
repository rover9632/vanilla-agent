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

import os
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


def _build_argv() -> list[str]:
    argv = ["docker", "build", "-t", TEST_TAG, str(IMAGE_CONTEXT)]
    # The yq fetch hits GitHub, which some build networks cannot reach
    # directly. An operator on such a machine exports SANDBOX_BUILD_PROXY
    # (e.g. socks5://127.0.0.1:1080) to route that one layer through a
    # proxy; unset (CI, GitHub-reachable hosts) keeps a plain build. Not a
    # test input to vary — it is the same deployment-fact knob the build
    # script exposes, read here only so the suite can run at all.
    proxy = (os.environ.get("SANDBOX_BUILD_PROXY") or "").strip()
    if proxy:
        # after the `build` subcommand — `docker --network build` is a
        # global-flag parse error.
        argv[2:2] = ["--network", "host", "--build-arg", f"BUILD_PROXY={proxy}"]
    return argv


@pytest.fixture(scope="module")
def built_image() -> str:
    if not (IMAGE_CONTEXT / "Dockerfile").is_file():
        pytest.skip("sandbox/image/Dockerfile missing")
    # The M16-expanded image is a multi-hundred-MB build (apt + ~30 pinned
    # wheels + the yq binary fetch); 10 min is no longer a safe ceiling.
    result = run(*_build_argv(), timeout=3600)
    if result.returncode != 0:
        hint = ""
        if "curl:" in (result.stdout + result.stderr):
            hint = (
                "\n(hint: the yq fetch needs GitHub; on a proxy-only build "
                "network set SANDBOX_BUILD_PROXY=<socks5/http url>.)"
            )
        pytest.fail(
            "sandbox image build failed:\n"
            + (result.stdout + result.stderr)[-4000:]
            + hint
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
    friends) must answer *under `--network none`*.

    M16 expanded the baked toolchain (docs/sandbox.md §2): CLI presence
    probes cover the new apt tools, import smokes cover the pip groups,
    and a few functional probes cover the paths most likely to hide an
    runtime-lib gap (opencv's libglib, matplotlib's Agg backend, the
    Excel/parquet round-trips, CJK glyph rendering)."""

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
            # -- M16: new CLI surface --
            ["curl", "--version"],
            ["wget", "--version"],
            ["xz", "--version"],
            ["sqlite3", "--version"],
            ["file", "--version"],
            ["tree", "--version"],
            ["less", "--version"],
            ["patch", "--version"],
            ["ps", "--version"],
            ["pandoc", "--version"],
            ["ffmpeg", "-version"],
            # poppler prints its version to stderr and exits 1 — probe the
            # text, not the code.
            ["sh", "-c", "pdftotext -v 2>&1 | grep -qi 'pdftotext version'"],
            ["python3", "-c", "import requests, httpx; print('ok')"],
            # -- M16: pip groups (import is the contract; heavy init is not) --
            [
                "python3",
                "-c",
                "import numpy, pandas, scipy, pyarrow, duckdb; print('ok')",
            ],
            [
                "python3",
                "-c",
                "import PIL, cv2, skimage, imageio; print('ok')",
            ],
            [
                "python3",
                "-c",
                (
                    # pymupdf (not the deprecated `fitz` alias), PyMuPDF 2.x API.
                    "import pymupdf, pypdf, reportlab, docx, pptx, openpyxl, "
                    "xlsxwriter, python_calamine; print('ok')"
                ),
            ],
            ["python3", "-c", "import bs4, lxml.html, trafilatura; print('ok')"],
            ["python3", "-c", "import orjson, yaml, jsonschema; print('ok')"],
            ["python3", "-c", "import matplotlib, plotly, tabulate; print('ok')"],
            ["python3", "-c", "import rich, tqdm, dateutil, pytest; print('ok')"],
        ],
    )
    def test_tool_works_without_network(self, built_image: str, cmd: list[str]) -> None:
        result = docker_run(built_image, *cmd)
        assert result.returncode == 0, f"{cmd} failed: {result.stderr}"

    def test_yq_is_the_go_dialect(self, built_image: str) -> None:
        # Debian's apt `yq` is the kislyuk jq-wrapper; the contract (docs/
        # sandbox.md §2) is the mikefarah Go binary. The URL in the version
        # banner is the distinguishing fingerprint.
        result = docker_run(built_image, "yq", "--version")
        assert result.returncode == 0, result.stderr
        assert "mikefarah" in result.stdout, result.stdout

    def test_zip_roundtrip_offline(self, built_image: str) -> None:
        result = docker_run(
            built_image,
            "sh",
            "-c",
            "cd /work && echo hi > z.txt && zip -q z.zip z.txt && "
            "rm z.txt && unzip -qo z.zip && cat z.txt",
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "hi"

    def test_excel_roundtrip_with_chinese_offline(self, built_image: str) -> None:
        # openpyxl write → calamine read: exercises the two Excel engines
        # meeting on the same bytes, with a non-ASCII cell.
        result = docker_run(
            built_image,
            "python3",
            "-c",
            "import openpyxl, python_calamine as pc; "
            "wb = openpyxl.Workbook(); wb.active['A1'] = '中文值'; "
            "wb.save('/work/t.xlsx'); "
            "rows = pc.CalamineWorkbook.from_path('/work/t.xlsx')"
            ".get_sheet_by_index(0).to_python(); "
            "assert rows and rows[0][0] == '中文值'; print('ok')",
        )
        assert result.returncode == 0, result.stderr
        assert "ok" in result.stdout

    def test_parquet_duckdb_roundtrip_offline(self, built_image: str) -> None:
        result = docker_run(
            built_image,
            "python3",
            "-c",
            "import pandas as pd, duckdb; "
            "pd.DataFrame({'a': [1, 2, 3]}).to_parquet('/work/t.parquet'); "
            "n = duckdb.sql(\"select count(*) from '/work/t.parquet'\").fetchall()[0][0]; "
            "assert n == 3; print('ok')",
        )
        assert result.returncode == 0, result.stderr
        assert "ok" in result.stdout

    def test_pdf_write_then_read_offline(self, built_image: str) -> None:
        result = docker_run(
            built_image,
            "python3",
            "-c",
            "from reportlab.pdfgen import canvas; "
            "c = canvas.Canvas('/work/t.pdf'); c.drawString(72, 720, 'probe'); "
            "c.save(); import pymupdf; "
            "doc = pymupdf.open('/work/t.pdf'); "
            "assert 'probe' in doc[0].get_text(); print('ok')",
        )
        assert result.returncode == 0, result.stderr
        assert "ok" in result.stdout

    def test_matplotlib_agg_and_cjk_glyph_render_offline(
        self, built_image: str
    ) -> None:
        # Two runtime-lib traps in one: matplotlib needs a working Agg
        # backend; drawing 中 requires fonts-noto-cjk to actually resolve
        # (a missing font renders tofu without raising, so assert pixels).
        result = docker_run(
            built_image,
            "python3",
            "-c",
            "import matplotlib; matplotlib.use('Agg'); "
            "import matplotlib.pyplot as plt, glob; "
            "from matplotlib.font_manager import FontProperties; "
            "f = glob.glob('/usr/share/fonts/**/NotoSansCJK*', recursive=True); "
            "assert f, 'fonts-noto-cjk missing'; "
            "fig, ax = plt.subplots(); ax.text(0.5, 0.5, '中文测试', "
            "fontproperties=FontProperties(fname=f[0]), ha='center'); "
            "fig.savefig('/work/p.png'); "
            "from PIL import Image; im = Image.open('/work/p.png').convert('L'); "
            "assert sum(1 for px in im.getdata() if px < 200) > 50, 'no ink'; "
            "print('ok')",
        )
        assert result.returncode == 0, result.stderr
        assert "ok" in result.stdout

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
