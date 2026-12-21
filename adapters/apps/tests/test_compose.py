# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json

import pytest

from bugclone_adapter_sdk import AdapterLifecycleError
from bugclone_adapters_apps import SnapshotReader, get_app_adapter, parse_compose
from bugclone_adapters_apps.compose import parse_duration
from bugclone_domain.models.app import HealthcheckKind, ServiceRole

RICH_COMPOSE = """
name: shop
services:
  Store_DB:
    image: postgres:17.5-alpine
    environment:
      POSTGRES_USER: shop
      POSTGRES_PASSWORD: compose-literal-password-value
    volumes:
      - pgdata:/var/lib/postgresql/data
      - ./schema.sql:/docker-entrypoint-initdb.d/schema.sql:ro
      - /var/run/docker.sock:/var/run/docker.sock
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U shop"]
      interval: 1m30s
      retries: 5
  api:
    build:
      context: ./api
      dockerfile: Dockerfile
    ports:
      - "127.0.0.1:18080:8000"
    environment:
      - LOG_LEVEL=info
      - API_TOKEN=ghp_abcdefghijklmnopqrstuvwxyz0123456789
      - UPSTREAM_URL=${UPSTREAM_URL}
      - FEATURE_FLAG
      - lower_case=1
      - lower_token=${HOST_TOKEN}
    env_file: .env
    privileged: true
    network_mode: host
    cap_add: [SYS_ADMIN]
    depends_on:
      Store_DB:
        condition: service_healthy
    healthcheck:
      test: ["CMD", "curl", "-fsS", "http://localhost:8000/ready"]
    command: uvicorn main:app --host 0.0.0.0
    tmpfs: /tmp
  worker:
    image: ${WORKER_IMAGE:-example/worker:2.1}
    command: ["python", "-m", "worker"]
    depends_on: [api, missing]
    volumes:
      - type: tmpfs
        target: /scratch
  cache:
    image: redis:7.4-alpine
    expose: ["6379"]
  web:
    image: nginx:latest
    ports: ["8080:80"]
"""


def compose_layout(make_snapshot, source_for, text: str, extra: dict[str, str] | None = None):
    root = make_snapshot({"compose.yaml": text, "api/Dockerfile": "FROM busybox:1.37\n", **(extra or {})})
    return parse_compose(SnapshotReader(source_for(root)), "compose.yaml")


@pytest.mark.req("FR-10", "FR-11", "TH-02", "TH-13")
def test_rich_compose_is_translated_safely(make_snapshot, source_for) -> None:
    layout = compose_layout(make_snapshot, source_for, RICH_COMPOSE)
    by_name = {s.name: s for s in layout.services}
    assert sorted(by_name) == ["api", "cache", "store-db", "web", "worker"]

    db = by_name["store-db"]
    assert db.role == ServiceRole.TARGET_DATABASE and db.internal_port == 5432
    assert db.healthcheck.kind == HealthcheckKind.PG_READY
    assert (db.healthcheck.interval_s, db.healthcheck.retries) == (60.0, 5)
    assert db.env == {"POSTGRES_USER": "shop"} and db.env_keys == ["POSTGRES_PASSWORD"]
    assert [(v.name, v.mount_path, v.kind) for v in db.volumes] == [
        ("store-db-pgdata", "/var/lib/postgresql/data", "ephemeral")
    ]

    api = by_name["api"]
    assert (api.role, api.build_context_ref, api.dockerfile, api.image) == (
        ServiceRole.BACKEND,
        "api",
        "Dockerfile",
        None,
    )
    assert api.internal_port == 8000
    assert (api.healthcheck.kind, api.healthcheck.path, api.healthcheck.port) == (
        HealthcheckKind.HTTP_READY,
        "/ready",
        8000,
    )
    assert api.env == {"LOG_LEVEL": "info", "lower_case": "1"}
    assert api.env_keys == ["API_TOKEN", "FEATURE_FLAG", "UPSTREAM_URL"]
    assert api.command == ["uvicorn", "main:app", "--host", "0.0.0.0"]
    assert api.depends_on == ["store-db"]

    worker = by_name["worker"]
    assert worker.role == ServiceRole.WORKER and worker.image == "example/worker:2.1"
    assert worker.depends_on == ["api"]
    assert [(v.mount_path, v.kind) for v in worker.volumes] == [("/scratch", "tmpfs")]
    assert (
        by_name["cache"].role == ServiceRole.CACHE and by_name["cache"].healthcheck.kind == HealthcheckKind.REDIS_READY
    )
    assert by_name["web"].role == ServiceRole.FRONTEND

    assert (layout.database_service, layout.api_service, layout.ui_service) == ("store-db", "api", "web")
    notes = " | ".join(layout.notes)
    assert "bind mount dropped" in notes
    assert "env_file ignored" in notes
    assert "'privileged' ignored" in notes and "'network_mode' ignored" in notes and "'cap_add' ignored" in notes
    assert "web: image is not pinned" in notes
    assert "environment entries dropped" in notes

    text = json.dumps([s.model_dump(mode="json") for s in layout.services]) + notes
    assert "compose-literal-password-value" not in text
    assert "ghp_" not in text
    assert "docker.sock" not in text


@pytest.mark.req("FR-11")
@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("services: [a, b]\n", "schema_mismatch"),
        ("services: {}\n", "schema_mismatch"),
        ("- a\n", "schema_mismatch"),
        ("services:\n  api: {}\n", "schema_mismatch"),
        ("services:\n  api:\n    build:\n      context: .\n      args: {TOKEN: x}\n", "schema_mismatch"),
        ("services:\n  api:\n    build: https://example.invalid/repo.git\n", "unsupported"),
        ("services:\n  api:\n    build: ../outside\n", "permission_denied"),
        ("services:\n  api:\n    build: ./nowhere\n", "schema_mismatch"),
        ("services:\n  api:\n    image: ${IMAGE}\n", "schema_mismatch"),
        ("services:\n  api:\n    image: x/y:1\n    extends: base\n", "schema_mismatch"),
        ("services:\n  1api:\n    image: x/y:1\n", "schema_mismatch"),
        ("services:\n  a_b:\n    image: x/y:1\n  a-b:\n    image: x/y:1\n", "schema_mismatch"),
        ("services:\n  api: {image: [unclosed\n", "corrupt_artifact"),
    ],
)
def test_invalid_compose_files_raise_typed_errors(make_snapshot, source_for, text: str, code: str) -> None:
    with pytest.raises(AdapterLifecycleError) as exc:
        compose_layout(make_snapshot, source_for, text)
    assert exc.value.lifecycle_code == code


@pytest.mark.req("TH-06")
def test_compose_alias_bomb_is_rejected(make_snapshot, source_for) -> None:
    lines = ["a0: &a0 [x, x, x, x, x, x, x, x, x, x]"]
    lines += [f"a{i}: &a{i} [{', '.join(f'*a{i - 1}' for _ in range(10))}]" for i in range(1, 9)]
    with pytest.raises(AdapterLifecycleError) as exc:
        compose_layout(make_snapshot, source_for, "\n".join(lines) + "\nservices: *a8\n")
    assert exc.value.lifecycle_code == "corrupt_artifact"


@pytest.mark.req("FR-14")
@pytest.mark.parametrize(
    ("value", "expected"), [("1m30s", 90.0), ("500ms", 0.5), ("2h", 7200.0), (10, 10.0), ("soon", 3.0), (None, 3.0)]
)
def test_parse_duration(value: object, expected: float) -> None:
    assert parse_duration(value, 3.0) == expected


@pytest.mark.req("FR-14")
def test_shell_healthcheck_falls_back_to_declarative_probe(make_snapshot, source_for) -> None:
    text = "services:\n  api:\n    image: x/api:1.0\n    ports: ['9000']\n    healthcheck:\n      test: ['CMD-SHELL', './check.sh || exit 1']\n"
    layout = compose_layout(make_snapshot, source_for, text)
    (api,) = layout.services
    assert (api.healthcheck.kind, api.healthcheck.port) == (HealthcheckKind.HTTP_READY, 9000)
    assert any("shell healthcheck not imported" in n for n in layout.notes)


@pytest.mark.req("FR-10", "FR-14")
async def test_framework_adapter_enriches_compose_backend(make_snapshot, source_for) -> None:
    root = make_snapshot(
        {
            "compose.yaml": "services:\n  api:\n    build: .\n  db:\n    image: postgres:17.5-alpine\n",
            "Dockerfile": "FROM python:3.12.12-slim-bookworm\n",
            "app/main.py": "@app.get('/livez')\ndef live():\n    return {}\n",
        }
    )
    spec = await get_app_adapter("fastapi-postgres").inspect(source_for(root))
    api = next(s for s in spec.services if s.name == "api")
    assert (api.healthcheck.kind, api.healthcheck.path, api.internal_port) == (
        HealthcheckKind.HTTP_READY,
        "/livez",
        8000,
    )
    assert spec.database_service == "db"
    assert any("no schema DDL file found" in n for n in spec.notes)
