# syntax=docker/dockerfile:1.7
# BugClone sandbox runner image (bugclone/runner:dev).
#
# Build context = repository root:
#   docker build -f infrastructure/runner-images/runner/Dockerfile -t bugclone/runner:dev .
# or: python -m bugclone_runner images build
#
# Runs the in-sandbox plan executor (`python -m bugclone_runner.sandbox_exec`) and the health probe
# (`python -m bugclone_runner.probe`) as an unprivileged user on a read-only root filesystem.

ARG PYTHON_IMAGE=python:3.12.16-slim-trixie@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14

FROM ${PYTHON_IMAGE} AS build
ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONDONTWRITEBYTECODE=1
WORKDIR /src
COPY infrastructure/runner-images/runner/constraints.txt /src/constraints.txt
COPY packages/domain/pyproject.toml /src/packages/domain/pyproject.toml
COPY packages/domain/src /src/packages/domain/src
COPY workers/runner-launcher/pyproject.toml /src/workers/runner-launcher/pyproject.toml
COPY workers/runner-launcher/src /src/workers/runner-launcher/src
RUN python -m venv /opt/build-venv \
 && /opt/build-venv/bin/pip install --constraint /src/constraints.txt hatchling \
 && /opt/build-venv/bin/pip wheel --no-deps --no-build-isolation --wheel-dir /src/wheels \
      /src/packages/domain /src/workers/runner-launcher \
 && python -m venv /opt/venv \
 && /opt/venv/bin/pip install --constraint /src/constraints.txt \
      /src/wheels/bugclone_domain-*.whl "$(echo /src/wheels/bugclone_runner-*.whl)[sandbox]" \
 && /opt/venv/bin/python -m compileall -q /opt/venv/lib \
 && /opt/venv/bin/python -c "import bugclone_runner.sandbox_exec, bugclone_runner.probe, psycopg, httpx"

FROM ${PYTHON_IMAGE}
LABEL org.opencontainers.image.title="bugclone-runner" \
      org.opencontainers.image.description="BugClone in-sandbox plan executor" \
      org.opencontainers.image.licenses="Apache-2.0"
# Pending Debian security updates (NFR-26 image scan gate).
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get -y upgrade --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*
RUN groupadd --system --gid 10001 bugclone \
 && useradd --system --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent \
      --shell /usr/sbin/nologin bugclone \
 && mkdir -p /in /out \
 && chown 10001:10001 /in /out \
 && chmod 0750 /in /out
COPY --from=build /opt/venv /opt/venv
ENV PATH=/opt/venv/bin:/usr/local/bin:/usr/bin:/bin \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp
USER 10001:10001
WORKDIR /tmp
ENTRYPOINT ["python", "-m", "bugclone_runner.sandbox_exec"]
CMD ["--plan", "/in/plan.json", "--context", "/in/context.json", "--out", "/out/receipt.json"]
