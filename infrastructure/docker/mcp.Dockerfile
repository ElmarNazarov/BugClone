# BugClone MCP server image (`bugclone_mcp`, Streamable HTTP transport on 7462, path /mcp).
#
# Build from the repository root (per-Dockerfile ignore file: mcp.Dockerfile.dockerignore):
#   docker build -f infrastructure/docker/mcp.Dockerfile -t bugclone/mcp:dev .
#
# The server authorizes every tool call through the BugClone API with the caller's token (ADR 0009).
# Expose it beyond localhost only behind TLS (Caddy in the team overlay, Ingress in Helm).

ARG PYTHON_IMAGE=python:3.12.16-slim-trixie@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.11.32

FROM ${UV_IMAGE} AS uv

FROM ${PYTHON_IMAGE} AS build
COPY --from=uv /uv /uvx /usr/local/bin/
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /src
COPY . .
ARG PACKAGE=bugclone-mcp
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable --package "${PACKAGE}"

FROM ${PYTHON_IMAGE} AS runtime
LABEL org.opencontainers.image.title="bugclone-mcp" \
      org.opencontainers.image.description="BugClone MCP server (Streamable HTTP)" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.version="1.0.0"
# Pending Debian security updates (NFR-26 image scan gate).
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get -y upgrade --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*
RUN groupadd --system --gid 10001 bugclone \
    && useradd --system --uid 10001 --gid bugclone --home-dir /home/bugclone --create-home --shell /usr/sbin/nologin bugclone
COPY --from=build --chown=root:root /opt/venv /opt/venv
COPY --chown=root:root infrastructure/docker/healthcheck.py /usr/local/lib/bugclone/healthcheck.py
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    BUGCLONE_TELEMETRY=off
WORKDIR /home/bugclone
USER bugclone:bugclone
EXPOSE 7462
# The MCP protocol defines no health endpoint; liveness = /mcp answers (401 without a bearer token).
HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=5 \
    CMD ["python", "/usr/local/lib/bugclone/healthcheck.py", "mcp"]
CMD ["python", "-m", "bugclone_mcp", "serve", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "7462"]
