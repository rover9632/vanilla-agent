# vanilla-agent sandbox image (docs/plan.md T6.3, ADR-005, docs/sandbox.md).
#
# The container runs with `--network none` by default (D8): nothing can be
# installed at *runtime*, so the complete agent toolchain is baked in here.
# "Add a dependency" therefore means "edit this file (or requirements.txt) +
# `make sandbox-build`" — a reviewed, configuration-level change, never
# something the agent does.
#
# Build-time network is a different thing from runtime network: `docker
# build` uses the daemon's network, and the ARGs below exist because
# deployments differ in which package sources they can reach (plan §12).
# The mirror ARGs ship the reference deployment's defaults so a bare
# `docker build` is complete; pass an EMPTY build-arg (`APT_MIRROR=`,
# `PIP_INDEX_URL=`) to build against upstream archives/index instead. They
# do NOT open the container's runtime network (that is
# settings.sandbox.network_mode).
#
# 2026-12 toolchain expansion (docs/plan.md M16): the image now carries a
# full data/document/media stack (curl/wget, Office/PDF, numpy/pandas/opencv,
# ffmpeg, pandoc…). The original 宁缺勿滥 baseline deliberately excluded these;
# that reversal was a reviewed decision, recorded in docs/sandbox.md §2.
# The contract lives there: this file + requirements.txt + the §2 table move
# together, and tests/unit/test_sandbox_image_contract.py fails on drift.
#
# Build (inputs normally composed by scripts/sandbox_build.py from
# settings.sandbox — see docs/sandbox.md):
#   docker build -t vanilla-agent/sandbox:latest \
#     [--build-arg BASE_IMAGE=...] [--build-arg APT_MIRROR=...] \
#     [--build-arg PIP_INDEX_URL=...] [--build-arg YQ_DOWNLOAD_BASE=...] \
#     [--build-arg BUILD_PROXY=...] [--network host] \
#     sandbox/image
#   (`make sandbox-build BUILD_PROXY=...` composes the proxy + network flag.)

# Debian slim python: python3/pip are load-bearing (script tools, the baked
# HTTP/data libraries), so a python base beats slim+apt-python churn.
ARG BASE_IMAGE=python:3.13-slim
FROM ${BASE_IMAGE}

# APT_MIRROR replaces the deb.debian.org archive root; by convention its
# sibling <mirror>-security serves debian-security. The baked default is
# the reference deployment's mirror so a bare build is complete — other
# deployments override with their own URL, or with "" to build against
# upstream deb.debian.org.
ARG APT_MIRROR="https://mirrors.aliyun.com/debian"
# PIP_INDEX_URL is passed as --index-url (same override/"" rule).
ARG PIP_INDEX_URL="https://mirrors.aliyun.com/pypi/simple/"

LABEL org.opencontainers.image.title="vanilla-agent-sandbox" \
      org.opencontainers.image.description="Prebaked agent toolchain; designed to run --network none"

ENV DEBIAN_FRONTEND=noninteractive \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# The toolchain list is a contract with docs/sandbox.md — change one,
# change the other. Python packages live in requirements.txt (same contract).
RUN set -eux; \
    if [ -n "${APT_MIRROR}" ]; then \
      case "${APT_MIRROR}" in \
        http://*|https://*) : ;; \
        *) echo "APT_MIRROR must be an http(s):// URL" >&2; exit 1 ;; \
      esac; \
      M="${APT_MIRROR%/}"; \
      # "&" and "\" are sed-substitution specials; a mirror root should not
      # contain them, but a silent corruption is worse than a loud escape.
      M_ESC=$(printf '%s' "$M" | sed 's/[&\\]/\\&/g'); \
      for f in /etc/apt/sources.list.d/debian.sources /etc/apt/sources.list; do \
        [ -f "$f" ] || continue; \
        sed -i -E \
          -e "s|https?://deb\.debian\.org/debian-security|${M_ESC}-security|g" \
          -e "s|https?://security\.debian\.org/debian-security|${M_ESC}-security|g" \
          -e "s|https?://deb\.debian\.org/debian-backports|${M_ESC}-backports|g" \
          -e "s|https?://deb\.debian\.org/debian\>|${M_ESC}|g" \
          "$f"; \
      done; \
    fi; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
      # -- contract anchors (pre-2026 baseline) --
      bash \
      ca-certificates \
      coreutils \
      findutils \
      git \
      jq \
      fd-find \
      ripgrep \
      tar \
      gzip \
      # -- file & text handling (small) --
      xz-utils \
      zip \
      unzip \
      file \
      tree \
      less \
      patch \
      procps \
      sqlite3 \
      # -- HTTP clients: curl for transfer/调试, wget 脚本兼容 (small).
      #    Only reachable if the network profile is relaxed; egress policy
      #    for the agent proper stays on the http_fetch gate (ADR-017). --
      curl \
      wget \
      # -- runtime lib for pip opencv-python-headless (import cv2 fails
      #    without libglib-2.0.so.0). Small. NOTE: trixie renamed this
      #    package with the 64-bit time_t transition; a bookworm-based
      #    BASE_IMAGE override needs the plain `libglib2.0-0` name. --
      libglib2.0-0t64 \
      # -- document/media converters. big: pandoc pulls the Haskell
      #    runtime (~100 MB installed), poppler-utils is small. --
      poppler-utils \
      pandoc \
      # -- media: ffmpeg is the single biggest apt item here
      #    (~250–350 MB with deps). Keep only for real
      #    audio/video processing tasks. --
      ffmpeg \
      # -- CJK fonts: matplotlib/Pillow/ffmpeg drawtext render Chinese
      #    text; without these the output is tofu boxes.
      #    big (~90–150 MB). --
      fonts-noto-cjk; \
    rm -rf /var/lib/apt/lists/*; \
    # Debian ships the fd binary as `fdfind`; the toolchain contract
    # (docs/sandbox.md, T6.6 search) speaks `fd`.
    ln -s "$(command -v fdfind)" /usr/local/bin/fd

# BUILD_PROXY: optional HTTP/SOCKS proxy for the build-time `curl` below
# (curl --proxy). Default empty = direct connection, no proxy. Values are
# a *deployment fact* — pass via CLI (`--build-arg BUILD_PROXY=...` /
# `sandbox_build.py --build-proxy`) or the deploy host's local overlay,
# never commit one. Note: when the proxy lives on the *host loopback*
# (127.0.0.1), the build must run with `--network host` — inside the
# default bridge build netns, 127.0.0.1 is the build container itself.
# `app/sandbox/build.py` adds that flag automatically when build_proxy
# is set. Build-time only; the container's runtime network is still
# settings.sandbox.network_mode.
ARG BUILD_PROXY=""

# yq: the *common* one is mikefarah's Go yq (query syntax `yq '.foo' f.yaml`).
# Debian's `yq` package is the unrelated kislyuk jq-wrapper — do not install
# it here or agents will hit a dialect mismatch. Pinned version + checksum,
# verified against the release's published `checksums` (SHA-256 column of
# its multi-hash ledger, keybase-style).
ARG YQ_VERSION=v4.55.1
# Override for deployments whose build network cannot reach GitHub;
# the path layout below must be preserved.
ARG YQ_DOWNLOAD_BASE=https://github.com/mikefarah/yq/releases/download
ARG YQ_SHA256_AMD64=6e92be74575f4a03255b0aff9f7fcba37071a26c955387d4f62ca21ed4e190e9
ARG YQ_SHA256_ARM64=69d0349df0e6b6bcedc7261d4672c09169505fbbbce277e4a20dcec8ee7580e9
RUN set -eux; \
    arch="$(dpkg --print-architecture)"; \
    case "$arch" in \
      amd64) sha="${YQ_SHA256_AMD64}" ;; \
      arm64) sha="${YQ_SHA256_ARM64}" ;; \
      *) echo "yq: unsupported build architecture '$arch'" >&2; exit 1 ;; \
    esac; \
    # GitHub release CDN intermittently stalls/resets on flaky build
    # networks (observed: curl exit 56 mid-transfer, silent hangs). Retry
    # with resume (-C -) and cut losses on stalls: <5 KB/s for 120 s aborts
    # into the next retry. The hash check below is the real gate — retries
    # only fight the transport, never the integrity.
    curl -fsSL --retry 8 --retry-all-errors --retry-delay 5 \
      --connect-timeout 20 --speed-limit 5000 --speed-time 120 \
      ${BUILD_PROXY:+--proxy "${BUILD_PROXY}"} \
      -C - -o /tmp/yq "${YQ_DOWNLOAD_BASE}/${YQ_VERSION}/yq_linux_${arch}"; \
    echo "${sha}  /tmp/yq" | sha256sum --check; \
    install -m 0755 /tmp/yq /usr/local/bin/yq; \
    rm -f /tmp/yq; \
    yq --version

# Pinned: reproducibility is the point of a prebaked image (the same tag
# must mean the same toolchain on every host). requirements.txt carries the
# full data/document/image/visualization stack with size/license notes.
COPY requirements.txt /tmp/requirements.txt
RUN set -eux; \
    python -m pip install \
      ${PIP_INDEX_URL:+--index-url "${PIP_INDEX_URL}"} \
      -r /tmp/requirements.txt; \
    rm -f /tmp/requirements.txt

# Non-root execution user; T6.4's `--user` flag is the primary mechanism,
# this is defense in depth (and gives git/bash a real HOME).
RUN set -eux; \
    useradd --uid 10001 --create-home --shell /bin/bash agent; \
    mkdir -p /work; \
    chown agent:agent /work
# The workspace is bind-mounted from the host under a different uid; inside
# a --network-none, cap-dropped container the sandbox boundary — not git's
# ownership heuristic — is the trust boundary.
RUN git config --system --add safe.directory '*'

ENV HOME=/home/agent
WORKDIR /work
USER agent

CMD ["bash"]
