# Revenue report tool container (runs the approved pytest/command oracle against the sandbox DB).
# Pinned base image, hash-locked dependencies, non-root runtime user.
FROM python:3.12.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /srv
COPY requirements.txt ./
RUN pip install --require-hashes --no-deps -r requirements.txt \
    && useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin app
COPY pytest.ini ./
COPY revenue_report ./revenue_report
COPY tests ./tests

USER 10001:10001
HEALTHCHECK --interval=5s --timeout=5s --start-period=5s --retries=20 \
    CMD ["python", "-m", "revenue_report", "ping"]
CMD ["python", "-m", "revenue_report", "wait"]
