# SPDX-License-Identifier: Apache-2.0
"""Application model for discovery (BD-02/BD-03): typed operations, resources and roles built from the
approved OpenAPI document, the app manifest (AppSpec, roles, synthetic accounts) and the reference
fixture. Nothing from the application is executed here; files are read with size and path limits.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from bugclone_adapter_sdk.app_manifest import AppManifest, app_spec_from_manifest, find_app_manifest, load_app_manifest
from bugclone_adapter_sdk.safe_yaml import load_yaml_document
from bugclone_discovery.schema import SchemaResolver
from bugclone_domain.canonical import content_hash
from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.models.app import AppSourceLock, AppSpec
from bugclone_domain.models.dataset import DatasetSchema, Fixture
from bugclone_domain.models.discovery import Capability, InvariantSpec
from bugclone_domain.models.oracle import HttpRequestSpec

HTTP_METHODS = ("get", "post", "put", "patch", "delete")
MAX_OPENAPI_BYTES = 5 * 1024 * 1024
MAX_FIXTURE_BYTES = 32 * 1024 * 1024
MAX_SQL_BYTES = 32 * 1024 * 1024
MAX_IDS_PER_TYPE = 500
MAX_ROWS_PER_TABLE = 2000
DESTRUCTIVE_VERBS = frozenset(
    {"cancel", "delete", "remove", "release", "revoke", "close", "reject", "archive", "void", "disable", "destroy"}
)
KEY_FIELD = re.compile(r"(^|_)(event|idempotency|request|message|dedup|delivery)_?(id|key)$")
_CAMEL = re.compile(r"(?<!^)(?=[A-Z])")
_STRIP_PREFIX = ("New", "Create", "Update")
_STRIP_SUFFIX = ("Summary", "Out", "Response", "Result", "Detail", "Details", "Item", "Read")
_TX_CONTROL = re.compile(r"^\s*(BEGIN|COMMIT|START\s+TRANSACTION|END)\s*;\s*$", re.IGNORECASE | re.MULTILINE)


_IRREGULAR = {"statuses": "status", "people": "person", "children": "child", "indices": "index", "analyses": "analysis"}


def singular(word: str) -> str:
    word = word.strip().lower().replace("-", "_")
    if word in _IRREGULAR:
        return _IRREGULAR[word]
    if word.endswith("ies") and len(word) > 3:
        return word[:-3] + "y"
    if word.endswith(("sses", "xes", "ches", "shes", "zzes")):
        return word[:-2]
    if word.endswith("s") and not word.endswith("ss") and len(word) > 1:
        return word[:-1]
    return word


def snake(name: str) -> str:
    return _CAMEL.sub("_", name).lower().replace("-", "_")


def type_from_ref(ref_name: str | None) -> str | None:
    if not ref_name:
        return None
    name = ref_name
    for prefix in _STRIP_PREFIX:
        if name.startswith(prefix) and len(name) > len(prefix) and name[len(prefix)].isupper():
            name = name[len(prefix) :]
    for suffix in _STRIP_SUFFIX:
        if name.endswith(suffix) and len(name) > len(suffix):
            name = name[: -len(suffix)]
    return snake(name)


def resource_of_field(name: str) -> str | None:
    """``order_id`` -> ``order``; ``id`` and non-id fields -> None."""
    lowered = name.lower()
    if lowered.endswith("_id") and len(lowered) > 3:
        return lowered[:-3]
    if lowered.endswith("id") and len(lowered) > 2 and name[-2] == "I":
        return snake(name[:-2])
    return None


@dataclass(frozen=True)
class Param:
    name: str
    location: str
    schema: dict[str, Any]
    required: bool
    resource: str | None


@dataclass(frozen=True)
class Operation:
    """One typed REST operation from the approved contract (a capability of kind rest_operation)."""

    operation_id: str
    method: str
    path: str
    params: tuple[Param, ...]
    body_schema: dict[str, Any] | None
    body_required: bool
    responses: Mapping[str, dict[str, Any] | None]
    secured: bool
    produces: str | None
    returns: str | None
    list_of: str | None
    body_resources: Mapping[str, str]
    required_body: tuple[str, ...]
    keyed_fields: tuple[str, ...]
    tags: tuple[str, ...] = ()

    @property
    def handle(self) -> str:
        return f"rest:{self.operation_id}"

    @property
    def mutating(self) -> bool:
        return self.method in ("POST", "PUT", "PATCH", "DELETE")

    @property
    def destructive(self) -> bool:
        words = set(re.split(r"[_\-/{}]+", f"{self.operation_id}/{self.path}".lower()))
        return self.method == "DELETE" or bool(words & DESTRUCTIVE_VERBS)

    @property
    def path_params(self) -> tuple[Param, ...]:
        return tuple(p for p in self.params if p.location == "path")

    @property
    def query_params(self) -> tuple[Param, ...]:
        return tuple(p for p in self.params if p.location == "query")

    def consumes(self) -> tuple[str, ...]:
        types = [p.resource for p in self.path_params if p.resource]
        types += [
            self.body_resources[f]
            for f in self.required_body
            if f in self.body_resources and f not in self.keyed_fields
        ]
        return tuple(dict.fromkeys(t for t in types if t))

    def declared(self, status: int) -> bool:
        keys = set(self.responses)
        return str(status) in keys or f"{str(status)[0]}XX" in {k.upper() for k in keys} or "default" in keys

    def success_codes(self) -> list[int]:
        return sorted(int(k) for k in self.responses if k.isdigit() and 200 <= int(k) < 300)

    def response_schema(self, status: int) -> dict[str, Any] | None:
        return self.responses.get(str(status))


@dataclass(frozen=True)
class Account:
    id: str
    role: str


@dataclass
class TableInfo:
    name: str
    primary_key: list[str]
    numeric_columns: list[str]
    id_columns: dict[str, str]
    foreign_keys: dict[str, str]


@dataclass
class AppModel:
    """State/action model of the application under discovery."""

    name: str
    operations: dict[str, Operation]
    resolver: SchemaResolver
    roles: list[str]
    accounts: list[Account]
    auth_scheme: str = "none"
    tables: dict[str, TableInfo] = field(default_factory=dict)
    fixture_ids: dict[str, list[Any]] = field(default_factory=dict)
    fixture_rows: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    ui_routes: list[str] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)
    openapi_hash: str = ""

    def operation(self, operation_id: str) -> Operation:
        try:
            return self.operations[operation_id]
        except KeyError:
            raise ValidationFailedError("unknown operation", details={"operation_id": operation_id}) from None

    def resource_types(self) -> set[str]:
        types: set[str] = set()
        for op in self.operations.values():
            types.update(op.consumes())
            for t in (op.produces, op.returns, op.list_of):
                if t:
                    types.add(t)
        return types

    def get_by_id(self, rtype: str) -> Operation | None:
        """``GET /things/{thing_id}`` for a resource type, when the contract has one."""
        for op in self.operations.values():
            if op.method != "GET" or not op.path_params:
                continue
            last = op.path.rstrip("/").rsplit("/", 1)[-1]
            if last.startswith("{") and op.path_params[-1].resource == rtype and len(op.consumes()) == 1:
                return op
        return None

    def role_accounts(self, role: str) -> list[Account]:
        return [a for a in self.accounts if a.role == role]

    def capabilities(self) -> list[Capability]:
        caps: list[Capability] = []
        for op in sorted(self.operations.values(), key=lambda o: o.operation_id):
            caps.append(
                Capability(
                    handle=op.handle,
                    kind="rest_operation",
                    operation_id=op.operation_id,
                    request=HttpRequestSpec(method=op.method, path=op.path, operation_id=op.operation_id),  # type: ignore[arg-type]
                    role_applicability=list(self.roles) if op.secured else [],
                    produces=[op.produces] if op.produces else [],
                    consumes=list(op.consumes()),
                    observed=False,
                    input_schema=op.body_schema,
                )
            )
        caps.extend(Capability(handle=f"ui:{route}", kind="ui_route", route=route) for route in self.ui_routes)
        return caps


# ---------------------------------------------------------------------------------- OpenAPI parsing
def _media_schema(node: Any, resolver: SchemaResolver) -> dict[str, Any] | None:
    content = resolver.resolve(node).get("content") if isinstance(node, Mapping) else None
    if not isinstance(content, Mapping):
        return None
    for media, entry in content.items():
        if "json" in str(media) and isinstance(entry, Mapping) and isinstance(entry.get("schema"), Mapping):
            return dict(entry["schema"])
    return None


def _operation_id(method: str, path: str, raw: Any) -> str:
    if isinstance(raw, str) and re.fullmatch(r"[A-Za-z0-9_.\-]{1,120}", raw):
        return raw
    slug = re.sub(r"[^A-Za-z0-9]+", "_", f"{method}_{path}").strip("_").lower()
    return slug[:120] or method


def _has_id(resolver: SchemaResolver, schema: Any) -> bool:
    return "id" in resolver.properties(schema)


def _list_type(resolver: SchemaResolver, schema: Any) -> str | None:
    resolved, _ = resolver.split_nullable(schema)
    if resolved.get("type") == "array" and isinstance(resolved.get("items"), Mapping):
        if _has_id(resolver, resolved["items"]):
            return type_from_ref(resolver.ref_name(resolved["items"]))
        return None
    items = resolver.properties(resolved).get("items")
    if isinstance(items, Mapping):
        inner, _ = resolver.split_nullable(items)
        if (
            inner.get("type") == "array"
            and isinstance(inner.get("items"), Mapping)
            and _has_id(resolver, inner["items"])
        ):
            return type_from_ref(resolver.ref_name(inner["items"]))
    return None


def parse_operations(document: Mapping[str, Any]) -> tuple[dict[str, Operation], SchemaResolver, list[str]]:
    resolver = SchemaResolver(document)
    paths = document.get("paths")
    if not isinstance(paths, Mapping) or not paths:
        raise ValidationFailedError("the OpenAPI document declares no paths")
    global_security = document.get("security")
    operations: dict[str, Operation] = {}
    unresolved: list[str] = []
    for raw_path, item in paths.items():
        path = str(raw_path)
        if not isinstance(item, Mapping) or not path.startswith("/"):
            unresolved.append(f"path {path[:100]}: not a service-relative path item")
            continue
        shared = [resolver.resolve(p) for p in item.get("parameters") or [] if isinstance(p, Mapping)]
        for method in HTTP_METHODS:
            op = item.get(method)
            if not isinstance(op, Mapping):
                continue
            op_id = _operation_id(method, path, op.get("operationId"))
            if op_id in operations:
                unresolved.append(f"{op_id}: duplicate operationId ignored")
                continue
            params: list[Param] = []
            raw_params = shared + [resolver.resolve(p) for p in op.get("parameters") or [] if isinstance(p, Mapping)]
            for p in raw_params:
                name, loc = str(p.get("name") or ""), str(p.get("in") or "")
                if not name or loc not in ("path", "query", "header", "cookie"):
                    continue
                if loc in ("header", "cookie"):
                    if p.get("required"):
                        unresolved.append(f"{op_id}: required {loc} parameter {name} is not generated")
                    continue
                schema = dict(p.get("schema") or {})
                params.append(
                    Param(name, loc, schema, bool(p.get("required")) or loc == "path", resource_of_field(name))
                )
            body_node = op.get("requestBody")
            body_schema = _media_schema(body_node, resolver) if body_node else None
            body_required = bool(resolver.resolve(body_node).get("required")) if body_node else False
            responses: dict[str, dict[str, Any] | None] = {}
            for code, resp in (op.get("responses") or {}).items():
                responses[str(code)] = _media_schema(resp, resolver)
            security = op.get("security", global_security)
            secured = bool(security) and any(bool(s) for s in security if isinstance(s, Mapping))
            props = resolver.properties(body_schema) if body_schema else {}
            body_required_fields = (
                tuple(str(f) for f in (resolver.split_nullable(body_schema)[0].get("required") or []))
                if body_schema
                else ()
            )
            body_resources = {k: r for k in props if (r := resource_of_field(k))}
            keyed = tuple(k for k in props if KEY_FIELD.search(k.lower()))
            success = sorted(int(c) for c in responses if c.isdigit() and 200 <= int(c) < 300)
            segments = [s for s in path.strip("/").split("/") if s]
            last_static = segments[-1] if segments and not segments[-1].startswith("{") else None
            before = segments[-2] if len(segments) > 1 else None
            produces: str | None = None
            success_schema = responses.get(str(success[0])) if success else None
            if (
                method == "post"
                and last_static
                and (before is None or before.startswith("{"))
                and (201 in success or type_from_ref(resolver.ref_name(success_schema)) == singular(last_static))
                and success_schema is not None
                and _has_id(resolver, success_schema)
            ):
                produces = singular(last_static)
            returns: str | None = None
            if success_schema is not None and _has_id(resolver, success_schema):
                returns = produces or type_from_ref(resolver.ref_name(success_schema))
                if returns is None and method == "get" and params and segments and segments[-1].startswith("{"):
                    returns = params[-1].resource
            list_of = _list_type(resolver, success_schema) if success_schema is not None else None
            tags = tuple(str(t) for t in op.get("tags") or [] if isinstance(t, str))
            operations[op_id] = Operation(
                operation_id=op_id,
                method=method.upper(),
                path=path,
                params=tuple(params),
                body_schema=body_schema,
                body_required=body_required,
                responses=responses,
                secured=secured,
                produces=produces,
                returns=returns,
                list_of=list_of,
                body_resources=body_resources,
                required_body=body_required_fields,
                keyed_fields=keyed,
                tags=tags,
            )
    return operations, resolver, unresolved


# ---------------------------------------------------------------------------------- fixture knowledge
def _table_types(table: str, known: set[str]) -> list[str]:
    short = singular(table.rsplit(".", 1)[-1])
    types = [short]
    types += [t for t in sorted(known) if t != short and (short.endswith("_" + t) or short.endswith(t))]
    return types


_NUMERIC_KINDS = ("int", "numeric", "decimal", "real", "double", "float", "serial")


def _is_numeric(kind: str) -> bool:
    return any(k in kind.lower() for k in _NUMERIC_KINDS)


def harvest_fixture(
    schema: DatasetSchema, fixture: Fixture, known_types: set[str]
) -> tuple[dict[str, TableInfo], dict[str, list[Any]], dict[str, list[dict[str, Any]]]]:
    tables: dict[str, TableInfo] = {}
    ids: dict[str, list[Any]] = {}
    rows_out: dict[str, list[dict[str, Any]]] = {}
    for table in schema.tables:
        fks = {fk.columns[0]: fk.ref_table for fk in table.foreign_keys if len(fk.columns) == 1}
        id_columns = {c.name: r for c in table.columns if (r := resource_of_field(c.name))}
        numeric = [
            c.name
            for c in table.columns
            if _is_numeric(str(c.type.kind)) and c.name not in table.primary_key and c.name not in id_columns
        ]
        tables[table.name] = TableInfo(table.name, list(table.primary_key), numeric, id_columns, fks)
        rows = fixture.tables.get(table.name, [])
        keep = set(table.primary_key) | set(id_columns) | set(numeric) | {"status", "role", "state", "active"}
        rows_out[table.name] = [{k: v for k, v in r.items() if k in keep} for r in rows[:MAX_ROWS_PER_TABLE]]
        if len(table.primary_key) == 1:
            pk = table.primary_key[0]
            values = [r[pk] for r in rows if r.get(pk) is not None][:MAX_IDS_PER_TYPE]
            for rtype in _table_types(table.name, known_types):
                bucket = ids.setdefault(rtype, [])
                bucket.extend(v for v in values if v not in bucket)
    return tables, ids, rows_out


def build_app_model(
    openapi: Mapping[str, Any],
    *,
    name: str = "app",
    roles: Iterable[str] = (),
    accounts: Iterable[Account] = (),
    auth_scheme: str = "none",
    dataset_schema: DatasetSchema | None = None,
    fixture: Fixture | None = None,
    ui_routes: Iterable[str] = (),
) -> AppModel:
    operations, resolver, unresolved = parse_operations(openapi)
    model = AppModel(
        name=name,
        operations=operations,
        resolver=resolver,
        roles=sorted(dict.fromkeys(roles)),
        accounts=list(accounts),
        auth_scheme=auth_scheme,
        ui_routes=sorted(dict.fromkeys(ui_routes)),
        unresolved=unresolved,
        openapi_hash=content_hash(dict(openapi)),
    )
    if dataset_schema is not None and fixture is not None:
        model.tables, model.fixture_ids, model.fixture_rows = harvest_fixture(
            dataset_schema, fixture, model.resource_types()
        )
    elif dataset_schema is not None:
        model.tables, _, _ = harvest_fixture(dataset_schema, Fixture(), model.resource_types())
        model.unresolved.append("reference fixture unavailable: resource ids come only from exploration")
    else:
        model.unresolved.append("dataset schema unavailable: store observation and state summaries are disabled")
    for op in operations.values():
        for p in op.path_params:
            if p.resource is None:
                model.unresolved.append(f"{op.operation_id}: path parameter {p.name} has no resource type")
    if model.auth_scheme != "none" and not model.accounts:
        model.unresolved.append("authenticated API without synthetic accounts: secured operations cannot be explored")
    return model


# ---------------------------------------------------------------------------------- loading from a snapshot
def _confined(root: Path, rel: str) -> Path:
    pure = PurePosixPath(rel)
    if pure.is_absolute() or ".." in pure.parts:
        raise ValidationFailedError("manifest path escapes the snapshot", details={"path": rel[:200]})
    path = root.joinpath(*pure.parts)
    if path.is_symlink():
        raise ValidationFailedError("symlinked files are not read", details={"path": rel[:200]})
    return path


def _read_text(root: Path, rel: str, limit: int) -> str:
    path = _confined(root, rel)
    if not path.is_file():
        raise ValidationFailedError("file referenced by the manifest is missing", details={"path": rel[:200]})
    if path.stat().st_size > limit:
        raise ValidationFailedError("file referenced by the manifest is too large", details={"path": rel[:200]})
    return path.read_text(encoding="utf-8")


def strip_transaction_control(sql: str) -> str:
    """Remove top-level BEGIN/COMMIT lines; the runner wraps fixture loads in its own transaction."""
    return _TX_CONTROL.sub("", sql)


@dataclass
class LoadedApp:
    """Everything discovery needs about one application snapshot."""

    root: Path
    manifest: AppManifest
    app_spec: AppSpec
    model: AppModel
    schema_sql: str | None
    fixture_sql: str | None
    dataset_schema: DatasetSchema | None
    fixture: Fixture | None
    declared_invariants: list[InvariantSpec]
    notes: list[str] = field(default_factory=list)

    @property
    def revision(self) -> str:
        return self.app_spec.source.commit or self.app_spec.source.snapshot_sha256 or self.model.openapi_hash


def load_declared_invariants(text: str) -> list[InvariantSpec]:
    data = load_yaml_document(text, source="invariants.yaml")
    if data is None:
        return []
    items = data if isinstance(data, list) else data.get("invariants") if isinstance(data, Mapping) else None
    if not isinstance(items, list):
        raise ValidationFailedError("invariants file must be a list of InvariantSpec objects")
    return [InvariantSpec.model_validate(item) for item in items]


def without_token_table(
    schema: DatasetSchema, fixture: Fixture | None, table: str
) -> tuple[DatasetSchema, Fixture | None]:
    """Drop the auth token table (``AuthSpec.token_table``): its rows are seed-time secrets that the
    app model, generated states, reductions and findings never carry."""
    names = {table}
    if "." not in table and schema.engine == "postgresql":
        names.add(f"public.{table}")
    tables = [
        t.model_copy(update={"foreign_keys": [fk for fk in t.foreign_keys if fk.ref_table not in names]})
        for t in schema.tables
        if t.name not in names
    ]
    trimmed = schema.model_copy(update={"tables": tables}) if len(tables) != len(schema.tables) else schema
    if fixture is not None and names & set(fixture.tables):
        fixture = fixture.model_copy(update={"tables": {k: v for k, v in fixture.tables.items() if k not in names}})
    return trimmed, fixture


def load_app(root: Path, *, source: AppSourceLock | None = None) -> LoadedApp:
    """Load manifest, OpenAPI, schema, fixture and declared invariants from an approved snapshot."""
    root = Path(root)
    manifest_path = find_app_manifest(root)
    if manifest_path is None:
        raise ValidationFailedError(
            "no bugclone.app.yaml in the source snapshot",
            details={"remediation": "add an app manifest with an OpenAPI document to enable API discovery"},
        )
    manifest = load_app_manifest(manifest_path)
    if not manifest.openapi:
        raise ValidationFailedError(
            "the app manifest declares no OpenAPI document",
            details={"remediation": "commit the OpenAPI document and reference it as 'openapi' in the manifest"},
        )
    openapi = (
        json.loads(_read_text(root, manifest.openapi, MAX_OPENAPI_BYTES))
        if manifest.openapi.endswith(".json")
        else load_yaml_document(_read_text(root, manifest.openapi, MAX_OPENAPI_BYTES), source=manifest.openapi)
    )
    if not isinstance(openapi, Mapping):
        raise ValidationFailedError("the OpenAPI document is not an object")
    notes: list[str] = []
    dataset_schema: DatasetSchema | None = None
    fixture: Fixture | None = None
    fixture_sql: str | None = None
    if manifest.reference is not None:
        dataset_schema = DatasetSchema.model_validate_json(
            _read_text(root, manifest.reference.dataset_schema, MAX_FIXTURE_BYTES)
        )
        fixture = Fixture.model_validate_json(_read_text(root, manifest.reference.fixture, MAX_FIXTURE_BYTES))
        if manifest.reference.seed_sql:
            fixture_sql = strip_transaction_control(_read_text(root, manifest.reference.seed_sql, MAX_SQL_BYTES))
        else:
            notes.append("reference.seed_sql missing: episodes start from the empty schema")
    schema_sql = None
    if manifest.database is not None and manifest.database.schema_sql:
        schema_sql = _read_text(root, manifest.database.schema_sql, MAX_SQL_BYTES)
    declared: list[InvariantSpec] = []
    if manifest.invariants:
        declared = load_declared_invariants(_read_text(root, manifest.invariants, MAX_OPENAPI_BYTES))
    app_spec = app_spec_from_manifest(manifest, source=source or AppSourceLock(), adapter_name=manifest.adapter)
    token_table = getattr(getattr(app_spec, "auth", None), "token_table", None)
    if token_table and dataset_schema is not None:
        dataset_schema, fixture = without_token_table(dataset_schema, fixture, str(token_table))
    model = build_app_model(
        openapi,
        name=manifest.name,
        roles=manifest.roles,
        accounts=[Account(a.id, a.role) for a in manifest.synthetic_accounts if a.credential != "none"],
        auth_scheme=manifest.auth.scheme,
        dataset_schema=dataset_schema,
        fixture=fixture,
    )
    if manifest.ui_service:
        notes.append("UI service declared: UI crawl runs only through a browser-capable runner profile")
    return LoadedApp(
        root=root,
        manifest=manifest,
        app_spec=app_spec,
        model=model,
        schema_sql=schema_sql,
        fixture_sql=fixture_sql,
        dataset_schema=dataset_schema,
        fixture=fixture,
        declared_invariants=declared,
        notes=notes + model.unresolved,
    )
