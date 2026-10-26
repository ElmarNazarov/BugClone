"""Optional live-driver helpers (asyncpg, aiomysql, pymongo), imported lazily.

The adapters themselves are pure: they emit queries/scripts and parse results. These helpers run them
through a caller-owned connection for local tooling and the Docker tests. A missing driver yields a
typed :class:`~bugclone_domain.errors.BackendUnavailableError` (or a ``blocked`` capability report)
with remediation text, never a fake success.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
from collections.abc import Mapping
from typing import Any

from bugclone_datastores.introspection import INTROSPECTION_ALIAS
from bugclone_datastores.mongodb import (
    MONGO_INTROSPECTION_FORMAT,
    MONGO_SCHEMA_DUMP_FORMAT,
    sample_pipeline,
)
from bugclone_datastores.mysql import MYSQL_INTROSPECTION_QUERY
from bugclone_datastores.postgres import PG_INTROSPECTION_QUERY
from bugclone_datastores.sqlexpr import Dialect, SqlParseError, tokenize
from bugclone_domain.enums import SupportLevel
from bugclone_domain.errors import BackendUnavailableError, IntegrityError, ValidationFailedError
from bugclone_domain.models.platform import CapabilityReport

_DRIVERS = {
    "asyncpg": ("postgresql", "asyncpg"),
    "aiomysql": ("mysql", "aiomysql"),
    "pymongo": ("mongodb", "pymongo"),
}
_REMEDIATION = "install the optional drivers: uv pip install 'bugclone-datastores[live]'"


def driver_capabilities() -> list[CapabilityReport]:
    """One report per optional driver: ``supported`` when importable, else ``blocked`` with remediation."""
    reports = []
    for component, (engine, module) in sorted(_DRIVERS.items()):
        if importlib.util.find_spec(module) is None:
            reports.append(
                CapabilityReport(
                    component=f"datastores.driver.{component}",
                    level=SupportLevel.BLOCKED,
                    detail=f"{module} is not installed; live {engine} helpers are unavailable",
                    remediation=_REMEDIATION,
                )
            )
            continue
        version = getattr(importlib.import_module(module), "__version__", None)
        reports.append(
            CapabilityReport(
                component=f"datastores.driver.{component}",
                level=SupportLevel.SUPPORTED,
                detail=f"live {engine} helpers available",
                version=str(version) if version is not None else None,
            )
        )
    return reports


def _require(module: str) -> Any:
    try:
        return importlib.import_module(module)
    except ImportError as exc:
        raise BackendUnavailableError(
            f"optional driver {module} is not installed", details={"driver": module, "remediation": _REMEDIATION}
        ) from exc


def split_sql_script(script: str, dialect: Dialect) -> list[str]:
    """Split a script into statements on top-level ``;`` (string- and comment-aware)."""
    try:
        tokens = tokenize(script, dialect)
    except SqlParseError as exc:
        raise ValidationFailedError("script cannot be tokenized", details={"kind": "invalid_script"}) from exc
    statements: list[str] = []
    start = 0
    has_code = False
    for tok in tokens:
        if tok.kind == "eof":
            break
        if tok.is_op(";"):
            if has_code:
                statements.append(script[start : tok.start].strip())
            start = tok.end
            has_code = False
        else:
            has_code = True
    if has_code:
        statements.append(script[start:].strip())
    return statements


# ---------------------------------------------------------------------------- PostgreSQL (asyncpg)
async def introspect_postgres(conn: Any) -> list[dict[str, Any]]:
    """Run the catalog query on an asyncpg connection; returns rows for ``schema_from_introspection``."""
    value = await conn.fetchval(PG_INTROSPECTION_QUERY)
    return [{INTROSPECTION_ALIAS: value}]


async def execute_postgres_script(conn: Any, script: str) -> None:
    """Execute a rendered fixture script (simple-query protocol, one implicit transaction per statement
    list; the script carries its own BEGIN/COMMIT). Scripts containing psql meta-commands (pg_dump output
    with ``\\restrict``) must go through ``psql`` (see ``psql_argv``)."""
    if any(line.lstrip().startswith("\\") for line in script.splitlines()):
        raise ValidationFailedError(
            "script contains psql meta-commands; run it with psql", details={"kind": "invalid_script"}
        )
    try:
        await conn.execute(script)
    except Exception:
        # A failed multi-statement script leaves its explicit transaction open in the aborted state.
        if conn.is_in_transaction():
            await conn.execute("ROLLBACK")
        raise


# ---------------------------------------------------------------------------- MySQL (aiomysql)
async def introspect_mysql(conn: Any) -> list[dict[str, Any]]:
    async with conn.cursor() as cur:
        await cur.execute(MYSQL_INTROSPECTION_QUERY)
        row = await cur.fetchone()
    return [{INTROSPECTION_ALIAS: row[0]}]


async def execute_mysql_script(conn: Any, script: str) -> int:
    """Execute a rendered MySQL script statement by statement; rolls back on error. Returns statements run.

    Scripts using ``DELIMITER`` (mysqldump with routines/triggers) must go through the ``mysql`` client.
    """
    if any(line.strip().upper().startswith("DELIMITER") for line in script.splitlines()):
        raise ValidationFailedError(
            "script uses DELIMITER; run it with the mysql client", details={"kind": "invalid_script"}
        )
    statements = split_sql_script(script, Dialect.MYSQL)
    async with conn.cursor() as cur:
        try:
            for statement in statements:
                await cur.execute(statement)
        except Exception:
            await conn.rollback()
            # a failure inside a foreign_key_checks = 0 section must not leak that setting to the caller
            await cur.execute("SET SESSION foreign_key_checks = 1")
            raise
    return len(statements)


# ---------------------------------------------------------------------------- MongoDB (pymongo)
def _json_util() -> Any:
    _require("pymongo")
    return importlib.import_module("bson.json_util")


def _collection_infos(db: Any) -> list[dict[str, Any]]:
    return sorted(
        (info for info in db.list_collections() if not info["name"].startswith("system.")),
        key=lambda info: info["name"],
    )


def introspect_mongo(db: Any, *, sample_size: int) -> list[dict[str, Any]]:
    """pymongo equivalent of ``MongoAdapter.introspection_query()`` (same pipeline, same document)."""
    json_util = _json_util()
    pipeline = sample_pipeline(sample_size)
    collections = []
    for info in _collection_infos(db):
        entry: dict[str, Any] = {
            "name": info["name"],
            "type": info.get("type", "collection"),
            "options": info.get("options", {}),
            "indexes": [],
            "estimated_count": None,
            "field_types": [],
        }
        if entry["type"] == "collection":
            coll = db[info["name"]]
            entry["indexes"] = list(coll.list_indexes())
            entry["estimated_count"] = coll.estimated_document_count()
            entry["field_types"] = list(coll.aggregate(pipeline))
        collections.append(entry)
    doc = {
        "format": MONGO_INTROSPECTION_FORMAT,
        "database": db.name,
        "server_version": db.client.server_info().get("version"),
        "sample_size": sample_size,
        "collections": collections,
    }
    return [{INTROSPECTION_ALIAS: json_util.dumps(doc, json_options=json_util.CANONICAL_JSON_OPTIONS)}]


def mongo_schema_dump(db: Any) -> str:
    """pymongo equivalent of ``MongoAdapter.schema_dump_script()`` output."""
    json_util = _json_util()
    collections = []
    for info in _collection_infos(db):
        kind = info.get("type", "collection")
        indexes = list(db[info["name"]].list_indexes()) if kind == "collection" else []
        collections.append({"name": info["name"], "type": kind, "options": info.get("options", {}), "indexes": indexes})
    doc = {"format": MONGO_SCHEMA_DUMP_FORMAT, "database": db.name, "collections": collections}
    return str(json_util.dumps(doc, json_options=json_util.CANONICAL_JSON_OPTIONS))


def apply_mongo_reset(client: Any, reset_document: Mapping[str, Any]) -> int:
    """Apply ``MongoAdapter.reset_document(...)``: drop the database, recreate collections and indexes."""
    json_util = _json_util()
    plan = json_util.loads(json.dumps(reset_document), json_options=json_util.CANONICAL_JSON_OPTIONS)
    db = client[plan["database"]]
    client.drop_database(plan["database"])
    for coll in plan["collections"]:
        db.command({"create": coll["name"], **coll["options"]})
        if coll["indexes"]:
            db.command({"createIndexes": coll["name"], "indexes": coll["indexes"]})
    return len(plan["collections"])


def apply_mongo_fixture(client: Any, plan: Mapping[str, Any]) -> int:
    """Apply ``MongoAdapter.render_fixture_plan(...)`` with ordered insertMany; returns inserted documents."""
    json_util = _json_util()
    db = client[plan["database"]]
    inserted = 0
    for step in plan["steps"]:
        documents = json_util.loads(json.dumps(step["documents"]), json_options=json_util.CANONICAL_JSON_OPTIONS)
        if not documents:
            continue
        result = db[step["collection"]].insert_many(documents, ordered=True)
        if len(result.inserted_ids) != len(documents):
            raise IntegrityError("insertMany inserted fewer documents than planned", details={"kind": "partial_load"})
        inserted += len(result.inserted_ids)
    return inserted
