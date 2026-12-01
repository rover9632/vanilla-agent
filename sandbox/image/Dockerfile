# vanilla-agent sandbox image (docs/plan.md T6.3, ADR-005, docs/sandbox.md).
#
# The container runs with `--network none` by default (D8): nothing can be
# installed at *runtime*, so the complete agent toolchain is baked in here.
# "Add a dependency" therefore means "edit this file + `make sandbox-build`"
# — a reviewed, configuration-level change, never something the agent does.
#
# Build-time network is a different thing from runtime network: `docker
# build` uses the daemon's network, and the ARGs below exist because
# deployments differ in which package sources they can reach (plan §12).
# Unsetting them falls back to the upstream defaults; they do NOT open the
# container's runtime network (that is settings.sandbox.network_mode).
#
# Build (inputs normally composed by scripts/sandbox_build.py from
# settings.sandbox — see docs/sandbox.md):
#   docker build -t vanilla-agent/sandbox:latest \
#     [--build-arg BASE_IMAGE=...] [--build-arg APT_MIRROR=...] \
#     [--build-arg PIP_INDEX_URL=...] sandbox/image

# Debian slim python: python3/pip are load-bearing (script tools, the
# baked requests/httpx), so a python base beats slim+apt-python churn.
ARG BASE_IMAGE=python:3.13-slim
FROM ${BASE_IMAGE}

# APT_MIRROR replaces the deb.debian.org archive root, e.g.
#   https://mirror.example.internal/debian
# by convention its sibling <mirror>-security serves debian-security.
ARG APT_MIRROR=""
# PIP_INDEX_URL is passed as --index-url, e.g.
#   https://mirror.example.internal/pypi/simple
ARG PIP_INDEX_URL=""

LABEL org.opencontainers.image.title="vanilla-agent-sandbox" \
      org.opencontainers.image.description="Prebaked agent toolchain; designed to run --network none"

ENV DEBIAN_FRONTEND=noninteractive \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# The toolchain list is a contract with docs/sandbox.md — change one,
# change the other. Keep it lean (宁缺勿滥): every package here is
# something a builtin tool or a foreseeable agent script invokes directly.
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
      bash \
      ca-certificates \
      coreutils \
      findutils \
      git \
      jq \
      fd-find \
      ripgrep \
      tar \
      gzip; \
    rm -rf /var/lib/apt/lists/*; \
    # Debian ships the fd binary as `fdfind`; the toolchain contract
    # (docs/sandbox.md, T6.6 search) speaks `fd`.
    ln -s "$(command -v fdfind)" /usr/local/bin/fd

# Pinned: reproducibility is the point of a prebaked image (the same tag
# must mean the same toolchain on every host).
RUN set -eux; \
    python -m pip install \
      ${PIP_INDEX_URL:+--index-url "${PIP_INDEX_URL}"} \
      requests==2.32.4 \
      httpx==0.28.1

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
