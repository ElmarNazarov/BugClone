# SPDX-License-Identifier: Apache-2.0
"""Seed plans: how an approved fixture artifact is loaded into the app's database service.

The adapter never opens the fixture; it only decides the load format from the artifact's media
type and the database engine, and orders the phases (schema DDL first, then the fixture).
"""

from __future__ import annotations

from bugclone_adapter_sdk import AdapterLifecycleError
from bugclone_adapters_apps.layout import engine_of
from bugclone_domain.models.app import AppSpec
from bugclone_domain.protocols import ArtifactRef, SeedPlan

SQL_MEDIA_TYPES = frozenset({"application/sql", "application/x-sql", "text/sql", "text/x-sql"})
JSON_MEDIA_TYPES = frozenset({"application/json", "application/vnd.bugclone.fixture+json"})
NDJSON_MEDIA_TYPES = frozenset({"application/x-ndjson", "application/jsonl"})
LOADABLE_STATUSES = frozenset({"VALIDATED", "PUBLISHED"})
RELATIONAL_ENGINES = frozenset({"postgresql", "mysql"})


def build_seed_plan(app: AppSpec, fixture: ArtifactRef) -> SeedPlan:
    if app.database_service is None:
        raise AdapterLifecycleError(
            "unsupported",
            "the app has no database service to seed",
            remediation="declare the database service in bugclone.app.yaml (database.service)",
        )
    service = next((s for s in app.services if s.name == app.database_service), None)
    if service is None:
        raise AdapterLifecycleError("schema_mismatch", "database_service does not name a service of the app")
    if fixture.status.upper() not in LOADABLE_STATUSES:
        raise AdapterLifecycleError(
            "permission_denied",
            "the fixture artifact has not passed validation",
            remediation="validate and publish the fixture before seeding",
        )
    engine = engine_of(service)
    if engine is None:
        raise AdapterLifecycleError(
            "unsupported",
            "the database engine of the app could not be determined",
            remediation="set database.engine in bugclone.app.yaml",
        )
    media = fixture.media_type.split(";", 1)[0].strip().lower()
    if engine in RELATIONAL_ENGINES:
        if media in SQL_MEDIA_TYPES:
            fmt, deferred = "sql", False
        elif media in JSON_MEDIA_TYPES:
            # Fixture IR rows: the datastore adapter orders tables by foreign keys at load time.
            fmt, deferred = "fixture_json", True
        else:
            raise AdapterLifecycleError("schema_mismatch", f"fixture media type {media!r} cannot seed {engine}")
    elif engine == "mongodb":
        if media not in JSON_MEDIA_TYPES | NDJSON_MEDIA_TYPES:
            raise AdapterLifecycleError("schema_mismatch", f"fixture media type {media!r} cannot seed mongodb")
        fmt, deferred = "json_documents", True
    else:
        raise AdapterLifecycleError("unsupported", f"seeding {engine} is not supported by app adapters")
    phases: list[list[str]] = []
    if app.schema_sql_path and engine in RELATIONAL_ENGINES:
        phases.append([f"schema_sql:{app.schema_sql_path}"])
    phases.append([f"fixture:{fixture.artifact_id}"])
    return SeedPlan(
        store=app.database_service,
        format=fmt,
        statements_ref=fixture.artifact_id,
        load_order=phases,
        deferred=deferred,
    )
