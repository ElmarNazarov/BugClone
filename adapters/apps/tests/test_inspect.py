# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from bugclone_adapter_sdk import AdapterLifecycleError
from bugclone_adapters_apps import get_app_adapter
from bugclone_domain.models.app import AppSpec, HealthcheckKind, ServiceRole

DJANGO_FILES = {
    "manage.py": "import os\nos.environ.setdefault('DJANGO_SETTINGS_MODULE', 'shop.settings')\n",
    "requirements.txt": "Django==5.2\npsycopg[binary]==3.3.10\n",
    "Dockerfile": "FROM python:3.12.12-slim-bookworm\nEXPOSE 8000\nUSER 10001\n",
    "shop/settings.py": "import os\nDATABASES = {'default': {'ENGINE': 'django.db.backends.postgresql',"
    " 'HOST': os.environ.get('DB_HOST'), 'PASSWORD': os.environ.get('POSTGRES_PASSWORD')}}\n"
    "SECRET_KEY = os.environ['DJANGO_SECRET_KEY']\n",
    "shop/urls.py": "from django.urls import path\nurlpatterns = [path('healthz/', health), path('admin/', admin)]\n",
}
NEST_FILES = {
    "package.json": json.dumps(
        {"dependencies": {"@nestjs/core": "^11.0.0", "@nestjs/terminus": "^11.0.0", "pg": "^8.13.0"}}
    ),
    "Dockerfile": 'FROM node:24.19.0-alpine3.24\nUSER node\nCMD ["node", "dist/main.js"]\n',
    "src/health.controller.ts": "@Controller('health')\nexport class HealthController {}\n",
    "src/main.ts": "await app.listen(process.env.PORT ?? 3000);\nconst url = process.env['DATABASE_URL'];\n",
}


async def inspect(name: str, root: Path, source_for, **kw) -> AppSpec:
    return await get_app_adapter(name).inspect(source_for(root, **kw))


def dump(spec: AppSpec) -> str:
    return json.dumps(spec.model_dump(mode="json"))


# ------------------------------------------------------------------------------- manifests
@pytest.mark.req("FR-10", "FP-02")
async def test_order_system_manifest(examples_dir: Path, source_for) -> None:
    spec = await inspect(
        "fastapi-postgres", examples_dir / "demo-order-system", source_for, commit="c0ffee", snapshot_sha256="ab" * 32
    )
    assert spec.adapter == "fastapi-postgres"
    assert spec.source.commit == "c0ffee"
    assert [s.name for s in spec.services] == ["db", "api"]
    assert (spec.database_service, spec.api_service, spec.ui_service) == ("db", "api", "api")
    assert spec.schema_sql_path == "schema.sql"
    assert spec.openapi_path == "openapi.json"
    api = spec.services[1]
    assert api.build_context_ref == "." and api.internal_port == 8000
    assert api.healthcheck.kind == HealthcheckKind.HTTP_READY and api.healthcheck.path == "/healthz"
    assert api.env_keys == ["POSTGRES_PASSWORD"]
    assert spec.env_keys == ["POSTGRES_PASSWORD"]


@pytest.mark.req("FR-10", "BD-04")
async def test_warehouse_manifest_carries_roles_and_accounts(examples_dir: Path, source_for) -> None:
    spec = await inspect("fastapi-postgres", examples_dir / "warehouse-crm", source_for)
    assert spec.synthetic_accounts == ["buyer-01", "buyer-02", "operator-01", "operator-02", "test-admin-01"]
    assert "synthetic actors (issuer service 'api'): bearer tokens minted at seed time, declared in AppSpec.auth" in (
        spec.notes
    )
    assert not any(n.startswith("auth:") for n in spec.notes)
    assert "wct_" not in dump(spec)


@pytest.mark.req("FR-10", "BD-04", "NFR-03")
async def test_warehouse_manifest_yields_the_typed_auth_declaration(examples_dir: Path, source_for) -> None:
    spec = await inspect("fastapi-postgres", examples_dir / "warehouse-crm", source_for)
    auth = spec.auth
    assert auth is not None and auth.scheme == "bearer" and auth.header == "Authorization"
    assert auth.issue_command is not None and auth.issue_command.service == "api"
    assert auth.issue_command.argv[:3] == ["python", "-m", "app.issue_tokens"]
    assert auth.accounts == spec.synthetic_accounts
    assert auth.token_table == "api_tokens"
    again = await inspect("fastapi-postgres", examples_dir / "warehouse-crm", source_for)
    assert dump(again) == dump(spec)


@pytest.mark.req("FR-10")
async def test_apps_without_bearer_auth_have_no_auth_declaration(examples_dir: Path, source_for) -> None:
    for name in ("demo-order-system", "demo-api", "demo-data-only"):
        spec = await inspect("fastapi-postgres", examples_dir / name, source_for)
        assert spec.auth is None, name


AUTH_MANIFEST = """schema_version: bugclone.app-manifest.v1
name: tokens-demo
adapter: fastapi-postgres
services:
  - name: db
    role: target_database
    image: postgres:17.5-alpine
    internal_port: 5432
  - name: api
    role: backend
    build: {{context: ., dockerfile: Dockerfile}}
    internal_port: 8000
    depends_on: [db]
database: {{service: db, engine: postgresql, schema: schema.sql}}
roles: [user]
synthetic_accounts:
  - {{id: user-01, role: user}}
  - {{id: user-02, role: user, credential: none}}
auth:
  scheme: bearer
  issue_command:
    service: api
    argv: [{argv}]
"""


@pytest.mark.req("FR-10", "NFR-03")
async def test_token_table_is_the_single_schema_table_the_issue_command_writes(make_snapshot, source_for) -> None:
    root = make_snapshot(
        {
            "bugclone.app.yaml": AUTH_MANIFEST.format(argv="python, -m, svc.mint"),
            "Dockerfile": "FROM python:3.12.12-slim-bookworm\n",
            "schema.sql": "CREATE TABLE public.users (id text PRIMARY KEY);\n"
            'CREATE TABLE IF NOT EXISTS public."session_tokens" (digest text PRIMARY KEY);\n',
            "svc/mint.py": "conn.execute('INSERT INTO session_tokens (digest) VALUES (%s)', (d,))\n"
            "conn.execute('insert into audit_log (event) values (%s)', ('mint',))\n",
        }
    )
    spec = await inspect("fastapi-postgres", root, source_for)
    assert spec.auth is not None
    assert spec.auth.token_table == "session_tokens"
    assert spec.auth.accounts == ["user-01"]


@pytest.mark.req("FR-10", "NFR-03")
async def test_ambiguous_or_unreadable_token_table_stays_unset_with_a_note(make_snapshot, source_for) -> None:
    two_tables = make_snapshot(
        {
            "bugclone.app.yaml": AUTH_MANIFEST.format(argv="python, tools/mint.py"),
            "Dockerfile": "FROM python:3.12.12-slim-bookworm\n",
            "schema.sql": "CREATE TABLE a_tokens (x int);\nCREATE TABLE b_tokens (x int);\n",
            "tools/mint.py": "INSERT INTO a_tokens VALUES (1)\nINSERT INTO b_tokens VALUES (2)\n",
        }
    )
    spec = await inspect("fastapi-postgres", two_tables, source_for)
    assert spec.auth is not None and spec.auth.token_table is None
    assert any(n.startswith("auth token table not inferred") for n in spec.notes)
    escaping = make_snapshot(
        {
            "bugclone.app.yaml": AUTH_MANIFEST.format(argv="python, ../outside.py"),
            "Dockerfile": "FROM python:3.12.12-slim-bookworm\n",
            "schema.sql": "CREATE TABLE a_tokens (x int);\n",
        }
    )
    spec = await inspect("fastapi-postgres", escaping, source_for)
    assert spec.auth is not None and spec.auth.token_table is None


@pytest.mark.req("FR-10", "FR-14")
async def test_data_only_manifest_health_uses_worker_command(examples_dir: Path, source_for) -> None:
    adapter = get_app_adapter("compose-generic")
    spec = await adapter.inspect(source_for(examples_dir / "demo-data-only"))
    assert spec.api_service is None and spec.database_service == "db"
    health = await adapter.health_spec(spec)
    assert health.kind == HealthcheckKind.COMMAND
    assert health.argv == ["python", "-m", "revenue_report", "ping"]


@pytest.mark.req("FR-10")
async def test_manifest_with_missing_reference_is_rejected(make_snapshot, source_for) -> None:
    root = make_snapshot(
        {
            "Dockerfile": "FROM busybox:1.37\n",
            "bugclone.app.yaml": "name: x\nadapter: generic-http\nservices:\n  - name: app\n    role: backend\n"
            "    build: {context: .}\n    internal_port: 8080\nopenapi: docs/missing.json\n",
        }
    )
    with pytest.raises(AdapterLifecycleError) as exc:
        await inspect("generic-http", root, source_for)
    assert exc.value.lifecycle_code == "schema_mismatch"
    assert "docs/missing.json" in str(exc.value)


@pytest.mark.req("FR-10")
async def test_manifest_for_another_adapter_is_noted(examples_dir: Path, source_for) -> None:
    spec = await inspect("generic-http", examples_dir / "demo-api", source_for)
    assert spec.adapter == "generic-http"
    assert "manifest declares adapter 'node-express-postgres'" in spec.notes


@pytest.mark.req("TH-06")
async def test_symlinked_manifest_is_denied(make_snapshot, source_for, tmp_path: Path) -> None:
    outside = tmp_path / "elsewhere.yaml"
    outside.write_text("name: x\n", encoding="utf-8")
    root = make_snapshot({"Dockerfile": "FROM busybox:1.37\n"})
    try:
        os.symlink(outside, root / "bugclone.app.yaml")
    except OSError:
        pytest.skip("creating symbolic links needs a privilege this host does not grant")
    with pytest.raises(AdapterLifecycleError) as exc:
        await inspect("generic-http", root, source_for)
    assert exc.value.lifecycle_code == "permission_denied"


# ------------------------------------------------------------------------------- heuristics
@pytest.mark.req("FR-10", "FR-11", "FP-02")
async def test_fastapi_demo_from_compose_without_manifest(demo_copy, source_for) -> None:
    spec = await inspect("fastapi-postgres", demo_copy("demo-order-system", keep_manifest=False), source_for)
    names = {s.name: s for s in spec.services}
    assert set(names) == {"api", "db"}
    assert names["db"].role == ServiceRole.TARGET_DATABASE
    assert names["db"].healthcheck.kind == HealthcheckKind.PG_READY
    assert names["db"].volumes == []
    assert "POSTGRES_PASSWORD" in names["db"].env_keys and "POSTGRES_PASSWORD" not in names["db"].env
    api = names["api"]
    assert api.role == ServiceRole.BACKEND and api.internal_port == 8000
    assert (api.healthcheck.kind, api.healthcheck.path) == (HealthcheckKind.HTTP_READY, "/healthz")
    assert api.depends_on == ["db"]
    assert spec.schema_sql_path == "schema.sql" and spec.openapi_path == "openapi.json"
    assert any("bind mount dropped" in n for n in spec.notes)
    assert any("ignored" in n and "security_opt" in n for n in spec.notes)


@pytest.mark.req("FR-10", "FP-02")
async def test_fastapi_conventions_without_compose(demo_copy, source_for) -> None:
    root = demo_copy("demo-order-system", keep_manifest=False)
    (root / "compose.yaml").unlink()
    spec = await inspect("fastapi-postgres", root, source_for)
    db, api = spec.services
    assert db.name == "db" and db.image == "postgres:17.5-alpine"
    assert api.name == "api" and api.internal_port == 8000 and api.healthcheck.path == "/healthz"
    assert api.env == {"DB_HOST": "db", "DB_NAME": "app", "DB_PORT": "5432", "DB_USER": "app"}
    assert api.env_keys == ["POSTGRES_PASSWORD"]
    assert "openapi served at /openapi.json (FastAPI default)" in spec.notes


@pytest.mark.req("FR-10", "FP-02")
async def test_express_conventions_without_compose(demo_copy, source_for) -> None:
    root = demo_copy("demo-api", keep_manifest=False)
    (root / "compose.yaml").unlink()
    spec = await inspect("node-express-postgres", root, source_for)
    api = next(s for s in spec.services if s.name == "api")
    assert api.internal_port == 3000
    assert (api.healthcheck.kind, api.healthcheck.path) == (HealthcheckKind.HTTP_READY, "/healthz")
    assert api.env["PORT"] == "3000" and api.env["DB_HOST"] == "db"
    assert spec.database_service == "db"


@pytest.mark.req("FR-10", "FP-02")
async def test_django_conventions(make_snapshot, source_for) -> None:
    spec = await inspect("django", make_snapshot(DJANGO_FILES), source_for)
    web = next(s for s in spec.services if s.name == "web")
    assert (web.healthcheck.kind, web.healthcheck.path, web.internal_port) == (
        HealthcheckKind.HTTP_READY,
        "/healthz",
        8000,
    )
    assert web.env == {"DB_HOST": "db"}
    assert web.env_keys == ["DJANGO_SECRET_KEY", "POSTGRES_PASSWORD"]
    assert spec.database_service == "db"


@pytest.mark.req("FR-10", "FP-02")
async def test_django_without_postgres_has_no_database(make_snapshot, source_for) -> None:
    files = {**DJANGO_FILES, "requirements.txt": "Django==5.2\n", "shop/settings.py": "DATABASES = {}\n"}
    spec = await inspect("django", make_snapshot(files), source_for)
    assert spec.database_service is None
    assert any("no PostgreSQL driver" in n for n in spec.notes)


@pytest.mark.req("FR-10", "FP-02")
async def test_nestjs_conventions(make_snapshot, source_for) -> None:
    spec = await inspect("nestjs", make_snapshot(NEST_FILES), source_for)
    api = next(s for s in spec.services if s.name == "api")
    assert (api.healthcheck.path, api.internal_port) == ("/health", 3000)
    assert api.env == {"PORT": "3000"}
    assert api.env_keys == ["DATABASE_URL", "POSTGRES_PASSWORD"]
    assert any("port 3000 assumed" in n for n in spec.notes)
    assert any("DATABASE_URL is runtime-injected" in n for n in spec.notes)


@pytest.mark.req("FR-10")
async def test_generic_http_from_dockerfile(make_snapshot, source_for) -> None:
    spec = await inspect("generic-http", make_snapshot({"Dockerfile": "FROM busybox:1.37\nEXPOSE 9000\n"}), source_for)
    (app,) = spec.services
    assert (app.name, app.internal_port, app.healthcheck.kind) == ("app", 9000, HealthcheckKind.TCP_READY)
    assert spec.database_service is None


@pytest.mark.req("FR-10", "FT-01")
@pytest.mark.parametrize("adapter", ["fastapi-postgres", "node-express-postgres", "django", "nestjs", "generic-http"])
async def test_framework_without_dockerfile_is_unsupported(make_snapshot, source_for, adapter: str) -> None:
    root = make_snapshot({"requirements.txt": "fastapi\n", "package.json": "{}"})
    with pytest.raises(AdapterLifecycleError) as exc:
        await inspect(adapter, root, source_for)
    assert exc.value.lifecycle_code == "unsupported"
    assert exc.value.remediation


@pytest.mark.req("FR-10", "FT-01")
async def test_compose_generic_requires_compose(make_snapshot, source_for) -> None:
    with pytest.raises(AdapterLifecycleError) as exc:
        await inspect("compose-generic", make_snapshot({"Dockerfile": "FROM busybox:1.37\n"}), source_for)
    assert exc.value.lifecycle_code == "unsupported"


@pytest.mark.req("FR-10")
async def test_inspect_is_deterministic(demo_copy, source_for) -> None:
    root = demo_copy("demo-api", keep_manifest=False)
    first = await inspect("node-express-postgres", root, source_for)
    second = await inspect("node-express-postgres", root, source_for)
    assert dump(first) == dump(second)
