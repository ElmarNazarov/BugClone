# BugClone control-plane API image (FastAPI, `bugclone_api`).
#
# Build from the repository root (per-Dockerfile ignore file: api.Dockerfile.dockerignore):
#   docker build -f infrastructure/docker/api.Dockerfile -t bugclone/api:dev .
#
# Runs as an unprivileged user, listens on 7460 and stores local state in /var/lib/bugclone.
# Base images are pinned by tag and digest (Master §5.3); the runtime stage applies the pending
# Debian security updates so that the image scan gate (NFR-26) sees patched OS packages.
#
# The same image runs the one-shot `migrate` service of the compose stack
# (`python -m bugclone_api bootstrap`: migrations, signing key, bootstrap token in the home volume)
# and ships /usr/local/lib/bugclone/operator_token.py, which mints a personal operator token over
# loopback so that the bootstrap token never leaves the container (scripts/dev/stack.py).

ARG PYTHON_IMAGE=python:3.12.16-slim-trixie@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.11.32

FROM ${UV_IMAGE} AS uv

# ---------------------------------------------------------------------------- build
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
ARG PACKAGE=bugclone-api
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable --package "${PACKAGE}"

# ---------------------------------------------------------------------------- runtime
FROM ${PYTHON_IMAGE} AS runtime
LABEL org.opencontainers.image.title="bugclone-api" \
      org.opencontainers.image.description="BugClone control-plane API" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.version="1.0.0"
# git is required to snapshot registered sources with `git archive` (no repository code is executed).
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get -y upgrade --no-install-recommends \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/* \
    && groupadd --system --gid 10001 bugclone \
    && useradd --system --uid 10001 --gid bugclone --home-dir /home/bugclone --create-home --shell /usr/sbin/nologin bugclone \
    && install -d -o bugclone -g bugclone -m 0750 /var/lib/bugclone
COPY --from=build --chown=root:root /opt/venv /opt/venv
COPY --chown=root:root migrations /app/migrations
COPY --chown=root:root infrastructure/docker/healthcheck.py infrastructure/docker/operator_token.py /usr/local/lib/bugclone/
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    BUGCLONE_HOME=/var/lib/bugclone \
    BUGCLONE_TELEMETRY=off
WORKDIR /app
USER bugclone:bugclone
EXPOSE 7460
VOLUME ["/var/lib/bugclone"]
HEALTHCHECK --interval=15s --timeout=5s --start-period=20s --retries=5 \
    CMD ["python", "/usr/local/lib/bugclone/healthcheck.py", "api"]
CMD ["uvicorn", "bugclone_api.main:app", "--host", "0.0.0.0", "--port", "7460", "--proxy-headers", "--no-server-header"]
