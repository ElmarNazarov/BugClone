# BugClone media tools image: FFmpeg/ffprobe and Tesseract OCR (English + Russian language data) for
# the container mode of `bugclone_media` (Master §8.2, FP-09, FT-06; guide INTERFACES 4).
#
# Build (the context is intentionally empty, see media-tools.Dockerfile.dockerignore):
#   docker build -f infrastructure/docker/media-tools.Dockerfile -t bugclone/media-tools:dev .
# or:
#   uv run python -m bugclone_media image-build
#
# Use it from a host without ffmpeg/tesseract by setting BUGCLONE_MEDIA_IMAGE=bugclone/media-tools:dev.
# bugclone_media starts one short-lived container per tool call with `--network none --read-only
# --cap-drop ALL --security-opt no-new-privileges:true`, memory/CPU/PID limits, the single input file
# mounted read-only under /in and a fresh output directory mounted at /out. The image contains no
# entrypoint logic, no shell scripts of ours and no Python: the argv is always built by bugclone_media.

ARG DEBIAN_IMAGE=debian:13.8-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979

FROM ${DEBIAN_IMAGE}

LABEL org.opencontainers.image.title="bugclone-media-tools" \
      org.opencontainers.image.description="FFmpeg and Tesseract OCR (eng, rus) for BugClone evidence processing" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.version="1.0.0" \
      org.bugclone.component="media-tools"

ARG DEBIAN_FRONTEND=noninteractive

RUN apt-get update \
    && apt-get -y upgrade --no-install-recommends \
    && apt-get install -y --no-install-recommends \
        ffmpeg \
        tesseract-ocr \
        tesseract-ocr-eng \
        tesseract-ocr-rus \
    && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/* \
    && groupadd --system --gid 10001 bugclone \
    && useradd --system --uid 10001 --gid bugclone --no-create-home --home-dir /nonexistent \
        --shell /usr/sbin/nologin bugclone \
    && install -d -o bugclone -g bugclone -m 0770 /out \
    && install -d -o root -g root -m 0755 /in \
    && ffmpeg -hide_banner -version | head -n 1 \
    && tesseract --version 2>&1 | head -n 1 \
    && tesseract --list-langs 2>&1 | grep -qx eng \
    && tesseract --list-langs 2>&1 | grep -qx rus

# Tesseract and FFmpeg read no network resources; keep thread pools bounded inside the CPU limit.
ENV OMP_THREAD_LIMIT=2 \
    HOME=/tmp

WORKDIR /out
USER 10001:10001

# Containers of this image are one-shot tool runs (the tool is the --entrypoint, they never idle);
# the health check only matters if one is kept running and proves that the OCR engine starts.
HEALTHCHECK --interval=60s --timeout=10s --start-period=5s --retries=1 CMD ["tesseract", "--version"]
