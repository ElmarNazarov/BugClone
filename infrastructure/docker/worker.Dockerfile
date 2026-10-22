# BugClone orchestrator worker image (`bugclone_orchestrator`, runner launcher, media parsing,
# Rust data engine).
#
# Build from the repository root (per-Dockerfile ignore file: worker.Dockerfile.dockerignore):
#   docker build -f infrastructure/docker/worker.Dockerfile -t bugclone/worker:dev .
#
# The worker talks to a Docker daemon to create sandboxes. In the local stack the daemon socket is
# mounted into this container only (trusted-local mode, ADR 0004); in team deployments DOCKER_HOST
# points to a dedicated runner host over TLS. Never mount the socket into any other service.

ARG PYTHON_IMAGE=python:3.12.12-slim-bookworm
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.11.32
ARG RUST_IMAGE=rust:1.100.1-slim-bookworm
ARG DOCKER_CLI_IMAGE=docker:29.10.2-cli

FROM ${UV_IMAGE} AS uv
FROM ${DOCKER_CLI_IMAGE} AS dockercli

# ---------------------------------------------------------------------------- Rust engine
FROM ${RUST_IMAGE} AS engine
WORKDIR /src/packages/engine-rs
COPY packages/engine-rs/ ./
RUN --mount=type=cache,target=/usr/local/cargo/registry \
    cargo build --release --locked \
    && install -D -m 0755 target/release/bugclone-engine /out/bugclone-engine

# ---------------------------------------------------------------------------- Python workspace
FROM ${PYTHON_IMAGE} AS build
COPY --from=uv /uv /uvx /usr/local/bin/
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /src
COPY . .
ARG PACKAGE=bugclone-orchestrator
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable --package "${PACKAGE}"

# ---------------------------------------------------------------------------- runtime
FROM ${PYTHON_IMAGE} AS runtime
LABEL org.opencontainers.image.title="bugclone-worker" \
      org.opencontainers.image.description="BugClone durable workflow worker" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.version="0.9.0"
# Media tooling for evidence parsing (video frames, OCR) and git for source snapshots.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates git ffmpeg tesseract-ocr tesseract-ocr-eng tesseract-ocr-rus \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 10001 bugclone \
    && useradd --system --uid 10001 --gid bugclone --home-dir /home/bugclone --create-home --shell /usr/sbin/nologin bugclone \
    && install -d -o bugclone -g bugclone -m 0750 /var/lib/bugclone
COPY --from=dockercli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=dockercli /usr/local/libexec/docker/cli-plugins/docker-compose /usr/local/libexec/docker/cli-plugins/docker-compose
COPY --from=engine /out/bugclone-engine /usr/local/bin/bugclone-engine
COPY --from=build --chown=root:root /opt/venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    BUGCLONE_HOME=/var/lib/bugclone \
    BUGCLONE_ENGINE_BIN=/usr/local/bin/bugclone-engine \
    BUGCLONE_TELEMETRY=off
WORKDIR /var/lib/bugclone
USER bugclone:bugclone
VOLUME ["/var/lib/bugclone"]
CMD ["python", "-m", "bugclone_orchestrator", "worker"]
