# SPDX-License-Identifier: Apache-2.0
"""Built-in app adapters (AdapterProtocol v1, kind ``app``).

Every adapter answers the same three questions for an approved, already-snapshotted source:
``inspect`` (what services make up the app), ``health_spec`` (how readiness is probed) and
``seed_plan`` (how a validated fixture is loaded). A ``bugclone.app.yaml`` manifest is always
authoritative; without one each adapter applies its framework conventions to static files only.
"""

from __future__ import annotations

import asyncio
import re
from typing import ClassVar

from bugclone_adapter_sdk import (
    APP_MANIFEST_FILENAMES,
    AdapterBase,
    AdapterLifecycleError,
    AppManifest,
    app_spec_from_manifest,
    find_app_manifest,
    load_app_manifest,
)
from bugclone_adapter_sdk.secrets import is_secret_name
from bugclone_adapters_apps.auth import with_auth
from bugclone_adapters_apps.compose import find_compose, parse_compose
from bugclone_adapters_apps.layout import POSTGRES_IMAGE, Layout, http_health, tcp_health
from bugclone_adapters_apps.seed import build_seed_plan
from bugclone_adapters_apps.snapshot import SnapshotReader, is_link
from bugclone_adapters_apps.sources import (
    OPENAPI_FILES,
    SCHEMA_FILES,
    dockerfile_port,
    env_names,
    find_route,
    node_dependencies,
    python_dependencies,
    source_files,
)
from bugclone_domain.models.app import AppSourceLock, AppSpec, HealthcheckKind, HealthSpec, ServiceRole, ServiceSpec
from bugclone_domain.models.platform import AdapterManifest
from bugclone_domain.protocols import ArtifactRef, SeedPlan, SourceRefInput

ADAPTER_VERSION = "1.0.0"
COMMON_FEATURES = ["bugclone.app.yaml", "read_only_inspection", "seed_plan", "health_spec"]
COMMON_UNSUPPORTED = ["code_execution_during_inspection", "env_file_values", "bind_mounts", "build_args"]
PY_POSTGRES_DRIVERS = frozenset({"psycopg", "psycopg-binary", "psycopg2", "psycopg2-binary", "asyncpg", "pg8000"})
NODE_POSTGRES_DRIVERS = frozenset({"pg", "postgres", "pg-promise", "slonik", "@vercel/postgres"})
DB_ENV_WIRING = {
    "DB_HOST": "db",
    "PGHOST": "db",
    "POSTGRES_HOST": "db",
    "DATABASE_HOST": "db",
    "DB_PORT": "5432",
    "PGPORT": "5432",
    "POSTGRES_PORT": "5432",
    "DATABASE_PORT": "5432",
    "DB_NAME": "app",
    "PGDATABASE": "app",
    "POSTGRES_DB": "app",
    "DATABASE_NAME": "app",
    "DB_USER": "app",
    "PGUSER": "app",
    "POSTGRES_USER": "app",
    "DATABASE_USER": "app",
}

_FASTAPI_ROUTE = re.compile(r"""@\s*\w+\.(?:get|head|api_route)\(\s*["'](/[^"']*)["']""")
_EXPRESS_ROUTE = re.compile(r"""\.(?:get|all|head)\(\s*["'`](/[^"'`]*)["'`]""")
_NEST_ROUTE = re.compile(r"""@(?:Controller|Get)\(\s*["'`]/?([^"'`]*)["'`]""")
_DJANGO_ROUTE = re.compile(r"""\bpath\(\s*["']/?([^"']*)["']""")


class BaseAppAdapter(AdapterBase):
    """Shared inspection pipeline; subclasses provide the framework conventions."""

    adapter_name: ClassVar[str]
    summary: ClassVar[str]
    features: ClassVar[list[str]] = []

    def __init__(self) -> None:
        self.manifest = AdapterManifest(
            kind="app",
            name=self.adapter_name,
            version=ADAPTER_VERSION,
            required_host=[],
            supported_features=[*COMMON_FEATURES, *self.features],
            unsupported_features=list(COMMON_UNSUPPORTED),
            required_capabilities=[],
            license_spdx="Apache-2.0",
            trusted=True,
        )

    def __repr__(self) -> str:
        return f"{type(self).__name__}()"

    # ------------------------------------------------------------------------------ AppAdapter
    async def inspect(self, approved_source: SourceRefInput) -> AppSpec:
        return await asyncio.to_thread(self.inspect_sync, approved_source)

    async def health_spec(self, app: AppSpec) -> HealthSpec:
        service = _probe_target(app)
        health = service.healthcheck
        if health.port is None and service.internal_port is not None and health.kind != HealthcheckKind.COMMAND:
            health = health.model_copy(update={"port": service.internal_port})
        return health

    async def seed_plan(self, app: AppSpec, fixture: ArtifactRef) -> SeedPlan:
        return build_seed_plan(app, fixture)

    # ------------------------------------------------------------------------------ pipeline
    def inspect_sync(self, source: SourceRefInput) -> AppSpec:
        reader = SnapshotReader(source)
        lock = AppSourceLock(commit=source.commit, snapshot_sha256=source.snapshot_sha256)
        if any(is_link(reader.root / name) for name in APP_MANIFEST_FILENAMES):
            raise AdapterLifecycleError("permission_denied", "symlinked bugclone.app.yaml is not accepted")
        manifest_path = find_app_manifest(reader.root)
        if manifest_path is not None:
            manifest = load_app_manifest(manifest_path)
            _check_manifest_paths(reader, manifest)
            spec = app_spec_from_manifest(
                manifest,
                source=lock,
                adapter_name=self.manifest.name,
                adapter_version=self.manifest.version,
                extra_notes=["services from bugclone.app.yaml", *reader.notes],
            )
            return with_auth(reader, manifest, spec)
        compose_rel = find_compose(reader)
        if compose_rel is not None:
            layout = parse_compose(reader, compose_rel)
            self.enrich(reader, layout)
        else:
            layout = self.conventional(reader)
        _discover_documents(reader, layout)
        layout.resolve_roles()
        return AppSpec(
            source=lock,
            adapter=self.manifest.name,
            adapter_version=self.manifest.version,
            services=layout.services,
            env_keys=sorted({k for s in layout.services for k in s.env_keys}),
            database_service=layout.database_service,
            api_service=layout.api_service,
            ui_service=layout.ui_service,
            openapi_path=layout.openapi_path,
            schema_sql_path=layout.schema_sql_path,
            notes=[*layout.notes, *reader.notes],
        )

    def conventional(self, reader: SnapshotReader) -> Layout:
        """Layout from framework conventions when there is neither manifest nor Compose file."""
        raise AdapterLifecycleError(
            "unsupported",
            f"{self.adapter_name} needs a bugclone.app.yaml or a Compose file",
            remediation="add a bugclone.app.yaml describing the services",
        )

    def enrich(self, reader: SnapshotReader, layout: Layout) -> None:
        """Refine a Compose-derived layout with framework knowledge (health route, port)."""
        return None


# ---------------------------------------------------------------------------------- helpers
def _probe_target(app: AppSpec) -> ServiceSpec:
    by_name = {s.name: s for s in app.services}
    for name in (app.api_service, app.ui_service):
        if name and name in by_name:
            return by_name[name]
    for roles in ((ServiceRole.BACKEND, ServiceRole.FRONTEND), (ServiceRole.WORKER,)):
        for service in app.services:
            if service.role in roles:
                return service
    if app.database_service and app.database_service in by_name:
        return by_name[app.database_service]
    return app.services[0]


def _check_manifest_paths(reader: SnapshotReader, manifest: AppManifest) -> None:
    missing = sorted({rel for rel in manifest.referenced_paths() if reader.path(rel) is None})
    if missing:
        raise AdapterLifecycleError(
            "schema_mismatch",
            "bugclone.app.yaml references paths missing from the snapshot: " + ", ".join(missing[:10]),
            remediation="commit the referenced files or fix the paths in bugclone.app.yaml",
        )


def _discover_documents(reader: SnapshotReader, layout: Layout) -> None:
    if layout.openapi_path is None:
        layout.openapi_path = reader.first_file(OPENAPI_FILES)
    if layout.schema_sql_path is None:
        layout.schema_sql_path = reader.first_file(SCHEMA_FILES)
    if layout.schema_sql_path is None and layout.first(ServiceRole.TARGET_DATABASE) is not None:
        layout.note("no schema DDL file found; the schema must come from migrations or the dataset schema")


def _require_dockerfile(reader: SnapshotReader, framework: str) -> None:
    if not reader.is_file("Dockerfile"):
        raise AdapterLifecycleError(
            "unsupported",
            f"{framework} source has no Dockerfile at its root",
            remediation="add a Dockerfile (pinned base image, non-root user) or a bugclone.app.yaml",
        )


def _postgres_service() -> ServiceSpec:
    return ServiceSpec(
        name="db",
        role=ServiceRole.TARGET_DATABASE,
        image=POSTGRES_IMAGE,
        internal_port=5432,
        healthcheck=HealthSpec(kind=HealthcheckKind.PG_READY, port=5432),
        env={"POSTGRES_DB": "app", "POSTGRES_USER": "app"},
        env_keys=["POSTGRES_PASSWORD"],
    )


def _app_env(names: list[str], *, port: int, with_db: bool, layout: Layout) -> tuple[dict[str, str], list[str]]:
    literals: dict[str, str] = {}
    keys: set[str] = set()
    optional: list[str] = []
    for name in names:
        if with_db and name in DB_ENV_WIRING:
            literals[name] = DB_ENV_WIRING[name]
        elif name == "PORT":
            literals[name] = str(port)
        elif is_secret_name(name):
            keys.add(name)
        else:
            optional.append(name)
    if with_db:
        keys.add("POSTGRES_PASSWORD")
    if "DATABASE_URL" in keys:
        layout.note("DATABASE_URL is runtime-injected: the launcher must derive it from the db service")
    if optional:
        layout.note("optional environment variables read by the app (left unset): " + ", ".join(optional))
    return literals, sorted(keys)


def _framework_layout(
    reader: SnapshotReader,
    *,
    framework: str,
    service_name: str,
    language: str,
    default_port: int,
    health_path: str | None,
    fallback_health: str | None,
    with_db: bool,
) -> Layout:
    _require_dockerfile(reader, framework)
    layout = Layout()
    port = dockerfile_port(reader)
    if port is None:
        port = default_port
        layout.note(f"{service_name}: port {default_port} assumed ({framework} default; no EXPOSE found)")
    suffixes = (".py",) if language == "python" else (".js", ".mjs", ".cjs", ".ts")
    names = env_names(reader, source_files(reader, suffixes), language=language)
    env, env_keys = _app_env(names, port=port, with_db=with_db, layout=layout)
    if health_path is not None:
        health = http_health(health_path, port)
    elif fallback_health is not None:
        health = http_health(fallback_health, port)
        layout.note(f"{service_name}: no health route found; probing {fallback_health}")
    else:
        health = tcp_health(port)
        layout.note(f"{service_name}: no health route found; probing the TCP port")
    if with_db:
        layout.services.append(_postgres_service())
    else:
        layout.note(f"no PostgreSQL driver dependency found; no database service for {framework}")
    layout.services.append(
        ServiceSpec(
            name=service_name,
            role=ServiceRole.BACKEND,
            build_context_ref=".",
            dockerfile="Dockerfile",
            internal_port=port,
            healthcheck=health,
            env=env,
            env_keys=env_keys,
            depends_on=["db"] if with_db else [],
        )
    )
    layout.note(f"services inferred from {framework} conventions (no bugclone.app.yaml)")
    return layout


def _enrich_health(layout: Layout, health_path: str | None, default_port: int) -> None:
    api = layout.service(layout.api_service)
    if api is None or api.build_context_ref is None or api.name in layout.explicit_health:
        return
    port = api.internal_port or default_port
    health = http_health(health_path, port) if health_path else tcp_health(port)
    layout.replace(api.model_copy(update={"internal_port": port, "healthcheck": health}))


# ---------------------------------------------------------------------------------- adapters
class ComposeGenericAdapter(BaseAppAdapter):
    adapter_name = "compose-generic"
    summary = "Any app described by a Compose file (services, ports, healthchecks, volumes)"
    features: ClassVar[list[str]] = ["compose"]

    def conventional(self, reader: SnapshotReader) -> Layout:
        raise AdapterLifecycleError(
            "unsupported",
            "no Compose file (compose.yaml / docker-compose.yml) in the snapshot",
            remediation="add a Compose file or a bugclone.app.yaml",
        )


class FastApiPostgresAdapter(BaseAppAdapter):
    adapter_name = "fastapi-postgres"
    summary = "FastAPI application with PostgreSQL"
    features: ClassVar[list[str]] = ["compose", "fastapi", "postgresql", "openapi_served"]

    def _health_path(self, reader: SnapshotReader) -> str | None:
        return find_route(reader, source_files(reader, (".py",)), _FASTAPI_ROUTE)

    def conventional(self, reader: SnapshotReader) -> Layout:
        layout = _framework_layout(
            reader,
            framework="FastAPI",
            service_name="api",
            language="python",
            default_port=8000,
            health_path=self._health_path(reader),
            fallback_health="/openapi.json",
            with_db=bool(python_dependencies(reader) & PY_POSTGRES_DRIVERS),
        )
        layout.note("openapi served at /openapi.json (FastAPI default)")
        return layout

    def enrich(self, reader: SnapshotReader, layout: Layout) -> None:
        _enrich_health(layout, self._health_path(reader) or "/openapi.json", 8000)


class NodeExpressPostgresAdapter(BaseAppAdapter):
    adapter_name = "node-express-postgres"
    summary = "Node.js Express application with PostgreSQL"
    features: ClassVar[list[str]] = ["compose", "express", "postgresql"]

    def _health_path(self, reader: SnapshotReader) -> str | None:
        return find_route(reader, source_files(reader, (".js", ".mjs", ".cjs", ".ts")), _EXPRESS_ROUTE)

    def conventional(self, reader: SnapshotReader) -> Layout:
        return _framework_layout(
            reader,
            framework="Express",
            service_name="api",
            language="node",
            default_port=3000,
            health_path=self._health_path(reader),
            fallback_health=None,
            with_db=bool(node_dependencies(reader) & NODE_POSTGRES_DRIVERS),
        )

    def enrich(self, reader: SnapshotReader, layout: Layout) -> None:
        _enrich_health(layout, self._health_path(reader), 3000)


class NestJsAdapter(BaseAppAdapter):
    adapter_name = "nestjs"
    summary = "NestJS application (optionally with PostgreSQL)"
    features: ClassVar[list[str]] = ["compose", "nestjs", "postgresql"]

    def _health_path(self, reader: SnapshotReader) -> str | None:
        path = find_route(reader, source_files(reader, (".ts", ".js")), _NEST_ROUTE, prefix="/")
        if path is None and "@nestjs/terminus" in node_dependencies(reader):
            reader.note("@nestjs/terminus present; assuming the conventional /health endpoint")
            return "/health"
        return path

    def conventional(self, reader: SnapshotReader) -> Layout:
        deps = node_dependencies(reader)
        layout = _framework_layout(
            reader,
            framework="NestJS",
            service_name="api",
            language="node",
            default_port=3000,
            health_path=self._health_path(reader),
            fallback_health=None,
            with_db=bool(deps & NODE_POSTGRES_DRIVERS),
        )
        if "@nestjs/swagger" in deps:
            layout.note("@nestjs/swagger present; the OpenAPI path is configured in code")
        return layout

    def enrich(self, reader: SnapshotReader, layout: Layout) -> None:
        _enrich_health(layout, self._health_path(reader), 3000)


class DjangoAdapter(BaseAppAdapter):
    adapter_name = "django"
    summary = "Django application (PostgreSQL when configured)"
    features: ClassVar[list[str]] = ["compose", "django", "postgresql"]

    def _health_path(self, reader: SnapshotReader) -> str | None:
        urls = [f for f in source_files(reader, (".py",)) if f.rsplit("/", 1)[-1] == "urls.py"]
        return find_route(reader, urls, _DJANGO_ROUTE, prefix="/")

    def _uses_postgres(self, reader: SnapshotReader) -> bool:
        if python_dependencies(reader) & PY_POSTGRES_DRIVERS:
            return True
        settings = [f for f in source_files(reader, (".py",)) if "settings" in f.rsplit("/", 1)[-1]]
        return any("django.db.backends.postgresql" in (reader.read_text(f) or "") for f in settings)

    def conventional(self, reader: SnapshotReader) -> Layout:
        if not reader.is_file("manage.py"):
            reader.note("manage.py not found at the source root")
        return _framework_layout(
            reader,
            framework="Django",
            service_name="web",
            language="python",
            default_port=8000,
            health_path=self._health_path(reader),
            fallback_health=None,
            with_db=self._uses_postgres(reader),
        )

    def enrich(self, reader: SnapshotReader, layout: Layout) -> None:
        _enrich_health(layout, self._health_path(reader), 8000)


class GenericHttpAdapter(BaseAppAdapter):
    adapter_name = "generic-http"
    summary = "Any containerized HTTP service (Dockerfile or Compose), probed on its TCP port"
    features: ClassVar[list[str]] = ["compose", "dockerfile"]

    def conventional(self, reader: SnapshotReader) -> Layout:
        _require_dockerfile(reader, "generic HTTP")
        layout = Layout()
        port = dockerfile_port(reader)
        if port is None:
            port = 8080
            layout.note("app: port 8080 assumed (no EXPOSE found)")
        layout.services.append(
            ServiceSpec(
                name="app",
                role=ServiceRole.BACKEND,
                build_context_ref=".",
                dockerfile="Dockerfile",
                internal_port=port,
                healthcheck=tcp_health(port),
            )
        )
        layout.note("single service built from the root Dockerfile; readiness probed on the TCP port")
        return layout


BUILTIN_ADAPTERS: tuple[type[BaseAppAdapter], ...] = (
    ComposeGenericAdapter,
    FastApiPostgresAdapter,
    NodeExpressPostgresAdapter,
    DjangoAdapter,
    NestJsAdapter,
    GenericHttpAdapter,
)
