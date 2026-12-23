# Demo events services (the order service, the inventory service and its dispatcher share this image).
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
COPY app ./app

USER 10001:10001
EXPOSE 8000
CMD ["uvicorn", "app.orders:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header"]
