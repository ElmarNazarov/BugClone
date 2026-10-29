# syntax=docker/dockerfile:1
# BugClone HTTP virtualizer + fault proxy image (bugclone/http-virtualizer:0.9.0).
#
# Build from the repository root (the build context needs packages/domain and adapters/dependencies):
#   docker build -f adapters/dependencies/images/http-virtualizer/Dockerfile -t bugclone/http-virtualizer:0.9.0 .
#
# Stub server (default entrypoint): rules come from BUGCLONE_STUB_RULES (JSON) or a file copied into the
# container before start (e.g. `docker cp stubs.json <ctr>:/etc/bugclone/stubs.json` with
# BUGCLONE_STUB_RULES_FILE=/etc/bugclone/stubs.json) - never from a bind mount of a host path.
# Fault proxy: override the entrypoint, e.g.
#   --entrypoint python <image> -m bugclone_dependencies.fault_proxy --mode tcp --listen 0.0.0.0:6380 --upstream redis:6379
# The image runs as an unprivileged user and works with a read-only root filesystem.

FROM python:3.12-slim-bookworm AS build
ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /src
COPY packages/domain /src/packages/domain
COPY adapters/dependencies /src/adapters/dependencies
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install /src/packages/domain /src/adapters/dependencies

FROM python:3.12-slim-bookworm
LABEL org.opencontainers.image.title="bugclone-http-virtualizer" \
      org.opencontainers.image.version="0.9.0" \
      org.opencontainers.image.licenses="Apache-2.0"
COPY --from=build /opt/venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    BUGCLONE_STUB_HOST=0.0.0.0 \
    BUGCLONE_STUB_PORT=8080
RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin bugclone \
    && mkdir -p /etc/bugclone
USER 10001
EXPOSE 8080
HEALTHCHECK --interval=5s --timeout=3s --retries=10 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/__bugclone/health', timeout=2)"]
ENTRYPOINT ["python", "-m", "bugclone_dependencies.http_stub"]
