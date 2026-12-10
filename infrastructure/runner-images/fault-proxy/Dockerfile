# syntax=docker/dockerfile:1.7
# BugClone FP-14 sandbox fault proxy (bugclone/fault-proxy:dev).
#
# Build context = repository root:
#   docker build -f infrastructure/runner-images/fault-proxy/Dockerfile -t bugclone/fault-proxy:dev .
# or: python -m bugclone_runner images build --image fault-proxy
#
# The image is the pinned Python interpreter plus one stdlib-only program
# (adapters/dependencies/src/bugclone_dependencies/sandbox_proxy.py): no pip installs, no packages.
# The runner starts it as an unprivileged user on a read-only root filesystem with every capability
# dropped, inside the sandbox's internal network only.

ARG PYTHON_IMAGE=python:3.12.12-slim-bookworm

FROM ${PYTHON_IMAGE}
LABEL org.opencontainers.image.title="bugclone-fault-proxy" \
      org.opencontainers.image.description="BugClone FP-14 sandbox fault proxy (stdlib only)" \
      org.opencontainers.image.licenses="Apache-2.0"
RUN groupadd --system --gid 10001 bugclone \
 && useradd --system --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent \
      --shell /usr/sbin/nologin bugclone \
 && mkdir -p /opt/bugclone
COPY --chmod=0444 adapters/dependencies/src/bugclone_dependencies/sandbox_proxy.py /opt/bugclone/fault_proxy.py
RUN python -I -c "import ast, pathlib; ast.parse(pathlib.Path('/opt/bugclone/fault_proxy.py').read_text())" \
 && python -I /opt/bugclone/fault_proxy.py --help > /dev/null
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp
USER 10001:10001
WORKDIR /tmp
ENTRYPOINT ["python", "-I", "/opt/bugclone/fault_proxy.py"]
CMD ["--help"]
