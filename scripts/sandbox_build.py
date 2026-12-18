#!/usr/bin/env python3
"""Build the sandbox image from repo configuration (docs/plan.md T6.3).

Why a script and not a Makefile line: the build inputs (``base_image`` /
``apt_mirror`` / ``pip_index_url`` / ``image_tag``) live in
``settings.sandbox`` (ADR-015: capability decisions belong to the reviewed
config files, not to a command line someone half-remembers), and a failed
build must name *which source* was unreachable (plan §12) — both need the
config loader, which lives in ``service/``.

The image is a *build-time* artifact: the service never runs this, and the
mirror knobs say nothing about the container's runtime network
(``network_mode: none`` stays the default per D8).

Invocation: ``make sandbox-build`` (thin wrapper) or directly:
  uv run --project service python scripts/sandbox_build.py [options]
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import _ops

_ops.bootstrap()

from app.config.loader import load_config_files, load_local_overlays
from app.config.snapshot import ConfigLoadError, assemble_snapshot
from app.core.env import DEFAULT_SANDBOX_IMAGE, REPO_ROOT, config_environ
from app.sandbox.build import compose_build_plan, describe_build_failure

EXAMPLES = """examples:
  sandbox_build.py                  # settings.sandbox decides everything
  sandbox_build.py --dry-run        # show the plan + docker argv, build nothing
  sandbox_build.py --apt-mirror https://mirror.internal/debian
  sandbox_build.py --build-proxy socks5://127.0.0.1:1080   # yq fetch via proxy
  sandbox_build.py --tag vanilla-agent/sandbox:2026-12-01
  (CLI overrides beat settings.sandbox; an unset knob keeps the
   Dockerfile's baked-in default — pass an empty string to force the
   upstream source, e.g. --apt-mirror "")
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog=Path(sys.argv[0]).name,
        description="Build the prebaked sandbox image (docs/plan.md T6.3).",
        epilog=EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--tag", help="override settings.sandbox.image_tag")
    parser.add_argument(
        "--base-image", dest="base_image", help="Dockerfile ARG BASE_IMAGE"
    )
    parser.add_argument(
        "--apt-mirror", dest="apt_mirror", help="Dockerfile ARG APT_MIRROR"
    )
    parser.add_argument(
        "--pip-index-url", dest="pip_index_url", help="Dockerfile ARG PIP_INDEX_URL"
    )
    parser.add_argument(
        "--build-proxy",
        dest="build_proxy",
        help=(
            "Dockerfile ARG BUILD_PROXY — curl proxy for the build-time yq "
            "fetch, e.g. socks5://127.0.0.1:1080. Sets it for docker build "
            "only (not written anywhere); also adds --network host so a "
            "host-loopback proxy is reachable."
        ),
    )
    parser.add_argument("--repo-root", type=Path, default=None)
    parser.add_argument("--config-dir", type=Path, default=None)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print the resolved plan and the docker argv, then exit 0",
    )
    args = parser.parse_args(argv)

    repo_root = (args.repo_root or REPO_ROOT).expanduser().resolve()
    config_dir = args.config_dir or Path(
        config_environ().get("CONFIG_DIR") or repo_root / "config"
    )

    # Same assembly the service and `config dump` use: a config that would
    # not boot must not produce an image either (fail-fast over partial).
    env_map = config_environ()
    loaded = load_config_files(
        repo_root=repo_root, config_dir=config_dir, environ=env_map
    )
    overlays = load_local_overlays(
        repo_root=repo_root,
        config_dir=config_dir,
        environ=env_map,
        allow_local=(
            env_map.get("CONFIG_ALLOW_LOCAL", "").lower() in {"1", "true", "yes", "on"}
        ),
    )
    try:
        snapshot = assemble_snapshot(
            loaded,
            overlays,
            contributions=(),
            repo_root=repo_root,
            config_dir=config_dir,
            version=1,
        )
    except ConfigLoadError as exc:
        for issue in exc.issues:
            print(
                f"[{issue.level.upper():7}] {issue.source}: {issue.message}",
                file=sys.stderr,
            )
        print(
            "error: config refused assembly; fix settings before building",
            file=sys.stderr,
        )
        return 2

    # SANDBOX_IMAGE is a deployment-side fallback (core/env.py); reading it
    # from the sanctioned environ mapping keeps env.py the only env reader
    # without forcing provider credentials onto an image build.
    env_image = (env_map.get("SANDBOX_IMAGE") or "").strip() or DEFAULT_SANDBOX_IMAGE

    plan = compose_build_plan(
        snapshot.settings.sandbox,
        repo_root=repo_root,
        env_image=env_image,
        overrides={
            "tag": args.tag,
            "base_image": args.base_image,
            "apt_mirror": args.apt_mirror,
            "pip_index_url": args.pip_index_url,
            "build_proxy": args.build_proxy,
        },
    )
    print(f"tag:    {plan.tag} (from {plan.tag_source})")
    print(f"inputs: {plan.sources_note}")

    if not (plan.context_dir / "Dockerfile").is_file():
        _ops.fail(f"sandbox image context missing: {plan.context_dir}/Dockerfile")

    command = plan.docker_command()
    print(f"build:  {' '.join(command)}")
    if args.dry_run:
        print("dry-run: nothing was built")
        return 0

    docker_bin = shutil.which("docker")
    if docker_bin is None:
        _ops.fail(
            "docker CLI not found on PATH; the sandbox needs Docker Engine (ADR-005)"
        )

    # argv is composed above (no shell, no user string interpolation).
    result = subprocess.run(
        command,
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode == 0:
        print(f"built {plan.tag}")
        return 0

    combined = (result.stdout or "") + "\n" + (result.stderr or "")
    tail = "\n".join(combined.splitlines()[-40:])
    print("--- last 40 lines of docker output ---", file=sys.stderr)
    print(tail, file=sys.stderr)
    print("--- diagnosis ---", file=sys.stderr)
    print(describe_build_failure(combined, plan), file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
