# BugClone orchestrator worker image (`bugclone_orchestrator`, runner launcher, media parsing,
# Rust data engine, discovery handlers). This is the trusted local worker of guide §5.
#
# Build from the repository root (per-Dockerfile ignore file: worker.Dockerfile.dockerignore):
#   docker build -f infrastructure/docker/worker.Dockerfile -t bugclone/worker:dev .
#
# The worker talks to a Docker daemon to create sandboxes. In the local stack the daemon socket is
# mounted into this container only (trusted-local mode, ADR 0004); in team deployments DOCKER_HOST
# points to a dedicated runner host over TLS, or (Helm, worker.runner.mode=kubernetes) kubectl creates
# one namespace per sandbox on the execution cluster. Never mount the socket into any other service.
#
# The Rust engine is compiled from packages/engine-rs and runs natively here (Linux), so the
# worker never needs the engine container mode. The runtime base is Debian trixie because the
# engine builder is (same glibc).

ARG PYTHON_IMAGE=python:3.12.16-slim-trixie@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.11.32
ARG RUST_IMAGE=rust:1.92-slim-trixie
# docker:29.10.2-cli bundles the newest released plugins (Compose v5.8.1, Buildx v0.39.1); pinned by the
# multi-arch index digest so that a rebuilt tag cannot change the binaries silently.
ARG DOCKER_CLI_IMAGE=docker:29.10.2-cli@sha256:cc8dfc3346c62e18fef4a763004e6a4a09edbe23c2796b5a531bc416fea27439

FROM ${UV_IMAGE} AS uv
FROM ${DOCKER_CLI_IMAGE} AS dockercli

# ---------------------------------------------------------------------------- Rust engine
FROM ${RUST_IMAGE} AS engine
WORKDIR /src
COPY packages/engine-rs/Cargo.toml packages/engine-rs/Cargo.lock packages/engine-rs/rustfmt.toml ./
COPY packages/engine-rs/crates ./crates
RUN --mount=type=cache,target=/usr/local/cargo/registry \
    cargo build --release --locked -p bugclone-engine \
    && install -D -m 0755 target/release/bugclone-engine /out/bugclone-engine \
    && /out/bugclone-engine --version

# ---------------------------------------------------------------------------- Python workspace
FROM ${PYTHON_IMAGE} AS build
COPY --from=uv /uv /uvx /usr/local/bin/
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /src
# The whole workspace is needed so that `uv sync --locked` can verify the lockfile; the ignore file
# keeps virtualenvs, node_modules, build outputs, tests, examples and secrets out of the context.
COPY . .
# The orchestrator plus the plug-ins it loads through the `bugclone.worker_handlers` entry points
# (discovery; the API plug-in comes with bugclone-api, a dependency of the orchestrator), and
# bugclone-dependencies, which the runner launcher imports to compile FP-14 fault profiles for the
# fault proxies of experiments and of oracles that declare them.
ARG PACKAGES="bugclone-orchestrator bugclone-discovery bugclone-dependencies"
RUN --mount=type=cache,target=/root/.cache/uv \
    set -eu; \
    args=""; \
    for p in ${PACKAGES}; do args="$args --package $p"; done; \
    uv sync --locked --no-dev --no-editable $args

# ---------------------------------------------------------------------------- runtime
FROM ${PYTHON_IMAGE} AS runtime
LABEL org.opencontainers.image.title="bugclone-worker" \
      org.opencontainers.image.description="BugClone durable workflow worker (trusted local worker)" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.version="0.9.0"
# git: `git apply --check` for review-only fix proposals; ffmpeg and tesseract: native video
# keyframes and OCR for evidence (bugclone_media runs them natively when present).
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get -y upgrade --no-install-recommends \
    && apt-get install -y --no-install-recommends \
        ca-certificates git ffmpeg tesseract-ocr tesseract-ocr-eng tesseract-ocr-rus \
    && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/* \
    && groupadd --system --gid 10001 bugclone \
    && useradd --system --uid 10001 --gid bugclone --home-dir /home/bugclone --create-home --shell /usr/sbin/nologin bugclone \
    && install -d -o bugclone -g bugclone -m 0750 /var/lib/bugclone
COPY --from=dockercli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=dockercli /usr/local/libexec/docker/cli-plugins/docker-compose /usr/local/libexec/docker/cli-plugins/docker-compose
COPY --from=dockercli /usr/local/libexec/docker/cli-plugins/docker-buildx /usr/local/libexec/docker/cli-plugins/docker-buildx
# kubectl (pinned, checksum verified at build time): the Kubernetes sandbox mode of the Helm chart
# (worker.runner.mode=kubernetes) drives KubernetesRunner through it with the worker's projected
# service account token. linux/amd64 build; another architecture needs its own URL and checksum.
ADD --checksum=sha256:ce77dd448bc306a1dee7b5913fa805b2dd1d6039340b8032b17be1b1c0c79f4d --chmod=0755 \
    https://dl.k8s.io/release/v1.36.8/bin/linux/amd64/kubectl /usr/local/bin/kubectl
COPY --from=engine /out/bugclone-engine /usr/local/bin/bugclone-engine
COPY --from=build --chown=root:root /opt/venv /opt/venv
COPY --chown=root:root infrastructure/docker/healthcheck.py /usr/local/lib/bugclone/healthcheck.py
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    BUGCLONE_HOME=/var/lib/bugclone \
    BUGCLONE_ENGINE_BIN=/usr/local/bin/bugclone-engine \
    BUGCLONE_TELEMETRY=off \
    BUGCLONE_ORCHESTRATOR_METRICS_PORT=9464 \
    BUGCLONE_ORCHESTRATOR_METRICS_HOST=127.0.0.1 \
    DOCKER_CONFIG=/tmp/.docker
WORKDIR /var/lib/bugclone
USER bugclone:bugclone
VOLUME ["/var/lib/bugclone"]
EXPOSE 9464
# Healthy = the executor loop serves its Prometheus registry (loopback by default; the observability
# overlay sets BUGCLONE_ORCHESTRATOR_METRICS_HOST=0.0.0.0 so that Prometheus can scrape it).
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=5 \
    CMD ["python", "/usr/local/lib/bugclone/healthcheck.py", "worker"]
CMD ["python", "-m", "bugclone_orchestrator", "worker"]
