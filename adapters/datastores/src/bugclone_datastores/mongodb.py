# SPDX-License-Identifier: Apache-2.0
"""MongoDB datastore adapter: sampling-based schema inference, insertMany fixtures, schema dump/reset.

* Introspection runs one server-side aggregation per collection over a deterministic sample (the first
  ``sample_size`` documents by ``_id``) that returns only ``(field, BSON type, count)`` triples - no
  document values ever leave the server. ``$jsonSchema`` validators, when present, are authoritative.
* References are not declared in MongoDB. ``*_id`` / ``*Id`` fields whose type matches the ``_id`` of a
  collection named like the prefix become foreign keys named ``inferred:<collection>.<field>``;
  explicit hints become ``hint:<collection>.<field>``. Both are verified on fixture rendering.
* Fixtures render to canonical Extended JSON ``insertMany`` steps (a JSON plan for drivers and a mongosh
  script embedding the same plan). Non-ObjectId identifiers in ``object_id`` columns are mapped to
  deterministic ObjectIds (sha256), so references stay consistent and digests reproducible.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from bugclone_datastores import ejson
from bugclone_datastores.errors import FixtureValueError
from bugclone_datastores.introspection import as_list, extract_document, is_sensitive_name
from bugclone_datastores.literals import (
    ValueContext,
    as_bool,
    as_bytes,
    as_decimal_text,
    as_int_text,
    as_json_text,
    as_text,
    as_uuid_text,
    check_enum,
    parse_date,
    parse_datetime,
)
from bugclone_datastores.loadplan import effective_groups, validate_fixture_shape
from bugclone_datastores.naming import qualify, split_table_name
from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.models.dataset import (
    BoolPred,
    CheckConstraint,
    CmpPred,
    ColExpr,
    Column,
    ColumnKind,
    ColumnType,
    DatasetSchema,
    Fixture,
    FixtureValue,
    ForeignKey,
    InPred,
    LenExpr,
    LitExpr,
    NullPred,
    Predicate,
    RegexPred,
    Table,
    UniqueConstraint,
    UnsupportedObject,
)
from bugclone_domain.models.platform import AdapterManifest
from bugclone_domain.version import DATASET_SCHEMA, FIXTURE_SCHEMA, TOOL_VERSION

MONGO_INTROSPECTION_FORMAT = "bugclone.mongo-introspection.v1"
MONGO_SCHEMA_DUMP_FORMAT = "bugclone.mongo-schema-dump.v1"
MONGO_FIXTURE_FORMAT = "bugclone.mongo-fixture.v1"
DEFAULT_SAMPLE_SIZE = 200
MAX_SAMPLE_SIZE = 100_000
INFERRED_PREFIX = "inferred:"
HINT_PREFIX = "hint:"
_SAFE_DB = re.compile(r"[A-Za-z0-9_\-]{1,63}")
_OBJECT_ID_RE = re.compile(r"[0-9a-fA-F]{24}")
_REF_FIELD = re.compile(r"^(?P<base>[A-Za-z][A-Za-z0-9]*?)(?:_id|Id|ID)$")
_NUMERIC_BSON = frozenset({"int", "long", "double", "decimal"})
_BSON_KIND: dict[str, ColumnKind] = {
    "objectId": ColumnKind.OBJECT_ID,
    "string": ColumnKind.TEXT,
    "int": ColumnKind.INTEGER,
    "long": ColumnKind.BIGINT,
    "double": ColumnKind.DOUBLE,
    "decimal": ColumnKind.NUMERIC,
    "number": ColumnKind.NUMERIC,
    "bool": ColumnKind.BOOLEAN,
    "date": ColumnKind.TIMESTAMPTZ,
    "object": ColumnKind.JSON,
    "array": ColumnKind.JSON,
    "binData": ColumnKind.BYTEA,
}
_JSON_TYPE_TO_BSON = {
    "string": "string",
    "number": "number",
    "object": "object",
    "array": "array",
    "boolean": "bool",
    "null": "null",
}
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_PROPERTY_IGNORED = frozenset({"description", "title"})
_TOP_LEVEL_HANDLED = frozenset(
    {"bsonType", "type", "properties", "required", "additionalProperties", "description", "title"}
)
_QUERY_CMP = {"$eq": "eq", "$ne": "ne", "$gt": "gt", "$gte": "ge", "$lt": "lt", "$lte": "le"}

MONGO_MANIFEST = AdapterManifest(
    kind="datastore",
    name="mongodb",
    version=TOOL_VERSION,
    description="MongoDB sampling-based schema inference, insertMany fixtures, schema dump and reset",
    required_host=["docker"],
    supported_features=[
        "introspection.sampling",
        "validator.json_schema",
        "validator.query_operators.basic",
        "unique_index",
        "primary_key._id",
        "reference.inferred_by_convention",
        "reference.explicit_hint",
        "object_id.deterministic_mapping",
        "fixture.insert_many",
        "fixture.reference_verification",
        "reset.drop_and_recreate",
        "view.recreate_on_reset",
    ],
    unsupported_features=[
        "transactions_on_standalone",
        "nested_document_constraints",
        "array_references",
        "partial_unique_index",
        "collation_unique_index",
        "time_series_collection",
        "validator.expr",
        "change_streams",
    ],
    input_schema_ids=[FIXTURE_SCHEMA],
    output_schema_ids=[DATASET_SCHEMA],
    required_capabilities=["mongosh", "mongodb>=5.0"],
    tested_versions={"mongodb": "7.0"},
    trusted=True,
)


def _check_db(name: str) -> str:
    if not _SAFE_DB.fullmatch(name):
        raise ValidationFailedError(
            "database name contains unsupported characters", details={"kind": "invalid_identifier"}
        )
    return name


def sample_pipeline(sample_size: int) -> list[dict[str, Any]]:
    """Aggregation returning ``{_id: {k: field, t: bsonType}, n: count}`` over a deterministic sample."""
    return [
        {"$sort": {"_id": 1}},
        {"$limit": sample_size},
        {"$project": {"_id": 0, "kv": {"$objectToArray": "$$ROOT"}}},
        {"$unwind": "$kv"},
        {"$group": {"_id": {"k": "$kv.k", "t": {"$type": "$kv.v"}}, "n": {"$sum": 1}}},
        {"$sort": {"_id.k": 1, "_id.t": 1}},
    ]


def mongosh_argv(*, database: str, script_path: str, host: str = "127.0.0.1", port: int = 27017) -> list[str]:
    """argv for running a rendered script with ``mongosh`` inside the db container (no credentials)."""
    if not re.fullmatch(r"[A-Za-z0-9.\-]{1,253}", host) or not 0 < port < 65536:
        raise ValidationFailedError("invalid mongosh host or port", details={"kind": "invalid_argument"})
    if not re.fullmatch(r"/[A-Za-z0-9_./\-]{1,255}", script_path) or ".." in script_path:
        raise ValidationFailedError(
            "script path must be an absolute container path", details={"kind": "invalid_argument"}
        )
    return ["mongosh", "--quiet", "--norc", f"mongodb://{host}:{port}/{_check_db(database)}", "--file", script_path]


def is_inferred_reference(fk: ForeignKey) -> bool:
    """``True`` for references inferred from the ``*_id`` naming convention (not declared anywhere)."""
    return fk.name.startswith(INFERRED_PREFIX)


def _js_string(text: str) -> str:
    """A JavaScript string literal (JSON string syntax, ASCII-only)."""
    return json.dumps(text, ensure_ascii=True)


def _numeric_literal(value: Any) -> int | str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        value = Decimal(repr(value))
    if isinstance(value, Decimal):
        if not value.is_finite():
            return None
        if value == value.to_integral_value():
            return int(value)
        return format(value.normalize(), "f")
    return None


def _plain_scalar(value: Any) -> FixtureValue | str:
    """Scalars usable in predicate literals (strings, ints, bools, decimal text); else raises."""
    if value is None or isinstance(value, (bool, str)):
        return value
    number = _numeric_literal(value)
    if number is None:
        raise ValueError("not a plain scalar")
    return number


class _Inference:
    """Per-collection state while building a :class:`Table`."""

    def __init__(self, qname: str) -> None:
        self.qname = qname
        self.bson_types: dict[str, set[str]] = {}
        self.order: list[str] = []
        self.required: set[str] = set()
        self.not_null: set[str] = set()
        self.null_allowed: set[str] = set()
        self.enum_values: dict[str, list[str]] = {}
        self.max_length: dict[str, int] = {}
        self.checks: list[CheckConstraint] = []
        self.notes: list[str] = []

    def add_field(self, name: str) -> None:
        if name not in self.bson_types:
            self.bson_types[name] = set()
            self.order.append(name)

    def col(self, name: str) -> ColExpr:
        return ColExpr(table=self.qname, column=name)

    def check(self, name: str, expression: Any, predicate: Predicate | None) -> None:
        text = json.dumps(expression, sort_keys=True, ensure_ascii=False, default=str)
        self.checks.append(
            CheckConstraint(name=name, expression=text, predicate=predicate, supported=predicate is not None)
        )


class MongoAdapter:
    """Implements :class:`bugclone_domain.protocols.DatastoreAdapter` for MongoDB."""

    engine = "mongodb"
    manifest: AdapterManifest = MONGO_MANIFEST

    def __init__(
        self,
        *,
        database: str = "app",
        sample_size: int = DEFAULT_SAMPLE_SIZE,
        infer_references: bool = True,
        relationship_hints: Mapping[str, str] | None = None,
        batch_size: int = 500,
        detect_sensitive: bool = True,
    ) -> None:
        if not 1 <= sample_size <= MAX_SAMPLE_SIZE:
            raise ValueError(f"sample_size must be between 1 and {MAX_SAMPLE_SIZE}")
        if batch_size < 1:
            raise ValueError("batch_size must be >= 1")
        self.database = _check_db(database)
        self.sample_size = sample_size
        self.infer_references = infer_references
        self.relationship_hints = dict(relationship_hints or {})
        self.batch_size = batch_size
        self.detect_sensitive = detect_sensitive

    # ------------------------------------------------------------------ introspection
    def introspection_query(self) -> str:
        """A mongosh script printing one canonical-EJSON introspection document (no document values)."""
        pipeline = json.dumps(sample_pipeline(self.sample_size), separators=(",", ":"))
        return "\n".join(
            [
                f"// BugClone MongoDB introspection ({MONGO_INTROSPECTION_FORMAT}); read-only, no document values",
                f"const bugclonePipeline = {pipeline};",
                "const bugcloneOut = {",
                f"  format: {_js_string(MONGO_INTROSPECTION_FORMAT)},",
                "  database: db.getName(),",
                "  server_version: db.version(),",
                f"  sample_size: {self.sample_size},",
                "  collections: [],",
                "};",
                "for (const info of db.getCollectionInfos({}, { nameOnly: false })) {",
                "  if (info.name.startsWith('system.')) continue;",
                "  const entry = { name: info.name, type: info.type, options: info.options || {},",
                "    indexes: [], estimated_count: null, field_types: [] };",
                "  if (info.type === 'collection') {",
                "    const coll = db.getCollection(info.name);",
                "    entry.indexes = coll.getIndexes();",
                "    entry.estimated_count = coll.estimatedDocumentCount();",
                "    entry.field_types = coll.aggregate(bugclonePipeline).toArray();",
                "  }",
                "  bugcloneOut.collections.push(entry);",
                "}",
                "print(EJSON.stringify(bugcloneOut, { relaxed: false }));",
                "",
            ]
        )

    def schema_dump_script(self) -> str:
        """A mongosh script printing collections, options and index specs (input for :meth:`reset_script`)."""
        return "\n".join(
            [
                f"// BugClone MongoDB schema dump ({MONGO_SCHEMA_DUMP_FORMAT}); read-only",
                "const bugcloneDump = {",
                f"  format: {_js_string(MONGO_SCHEMA_DUMP_FORMAT)},",
                "  database: db.getName(),",
                "  collections: [],",
                "};",
                "for (const info of db.getCollectionInfos({}, { nameOnly: false })) {",
                "  if (info.name.startsWith('system.')) continue;",
                "  bugcloneDump.collections.push({ name: info.name, type: info.type, options: info.options || {},",
                "    indexes: info.type === 'collection' ? db.getCollection(info.name).getIndexes() : [] });",
                "}",
                "print(EJSON.stringify(bugcloneDump, { relaxed: false }));",
                "",
            ]
        )

    def schema_from_introspection(self, rows: list[dict[str, Any]]) -> DatasetSchema:
        doc = extract_document(rows, expected_format=MONGO_INTROSPECTION_FORMAT)
        database = doc.get("database")
        if not isinstance(database, str) or not database:
            raise ValidationFailedError("introspection has no database name", details={"kind": "schema"})
        collections = sorted(as_list(doc.get("collections")), key=lambda c: c["name"])
        unsupported: list[UnsupportedObject] = []
        states: dict[str, tuple[dict[str, Any], _Inference]] = {}
        for coll in collections:
            ctype = coll.get("type") or "collection"
            if ctype == "view":
                unsupported.append(
                    UnsupportedObject(object=f"view {coll['name']}", reason="views hold no data; recreated on reset")
                )
                continue
            if ctype != "collection" or "timeseries" in (coll.get("options") or {}):
                unsupported.append(
                    UnsupportedObject(object=f"{ctype} {coll['name']}", reason="time-series collections are not cloned")
                )
                continue
            state = _Inference(qualify(database, coll["name"]))
            self._infer_collection(coll, state)
            states[coll["name"]] = (coll, state)

        id_kinds = {name: _column_type("_id", st).kind for name, (_, st) in states.items()}
        tables: list[Table] = []
        for name, (coll, state) in states.items():
            uniques = self._uniques(coll, state)
            columns = self._columns(state)
            fks = self._references(database, name, columns, id_kinds, state)
            tables.append(
                Table(
                    name=state.qname,
                    columns=columns,
                    primary_key=["_id"],
                    uniques=uniques,
                    foreign_keys=fks,
                    checks=sorted(state.checks, key=lambda c: c.name),
                    row_estimate=_as_int(ejson.decode(coll.get("estimated_count"))),
                    unsupported=sorted(set(state.notes)),
                )
            )
        for hint in sorted(self.relationship_hints):
            source = hint.partition(".")[0]
            if source not in states:
                unsupported.append(UnsupportedObject(object=f"relationship hint {hint}", reason="unknown collection"))
        return DatasetSchema(engine="mongodb", tables=tables, unsupported=unsupported)

    # ...................................................... per-collection inference
    def _infer_collection(self, coll: dict[str, Any], st: _Inference) -> None:
        st.add_field("_id")
        st.required.add("_id")
        options = ejson.decode(coll.get("options") or {})
        if options.get("capped"):
            st.notes.append("capped collection")
        validator = options.get("validator")
        level = options.get("validationLevel", "strict")
        action = options.get("validationAction", "error")
        if validator and level == "off":
            st.notes.append("validator disabled (validationLevel off)")
            validator = None
        elif validator:
            if action == "warn":
                st.notes.append("validator only warns (validationAction warn)")
            if level == "moderate":
                st.notes.append("validator applies to valid documents only (validationLevel moderate)")
        if validator:
            for key, value in validator.items():
                if key == "$jsonSchema":
                    self._json_schema(value, st)
                else:
                    self._query_validator(key, value, st)
        for entry in as_list(coll.get("field_types")):
            ident = entry.get("_id") or {}
            field, bson_type = ident.get("k"), ident.get("t")
            if not isinstance(field, str) or not isinstance(bson_type, str):
                continue
            st.add_field(field)
            st.bson_types[field].add(bson_type)
            if bson_type == "array" and re.search(r"(?:_ids|Ids)$", field):
                st.notes.append(f"array of references not modeled: {field}")

    def _json_schema(self, schema: Any, st: _Inference) -> None:
        if not isinstance(schema, dict):
            st.check("jsonschema", schema, None)
            return
        for field in as_list(schema.get("required")):
            if isinstance(field, str):
                st.add_field(field)
                st.required.add(field)
        properties = schema.get("properties") or {}
        for field, prop in properties.items():
            st.add_field(field)
            self._property(field, prop, st)
        for key, value in schema.items():
            if key not in _TOP_LEVEL_HANDLED:
                st.check(f"jsonschema:{key}", {key: value}, None)

    def _property(self, field: str, prop: Any, st: _Inference) -> None:
        name = f"jsonschema:{field}"
        if not isinstance(prop, dict):
            st.check(name, prop, None)
            return
        types: set[str] = set()
        for key in ("bsonType", "type"):
            raw = prop.get(key)
            if raw is None:
                continue
            for t in raw if isinstance(raw, list) else [raw]:
                types.add(_JSON_TYPE_TO_BSON.get(t, t) if key == "type" else t)
        if "null" in types:
            st.null_allowed.add(field)
        st.bson_types[field].update(f"schema:{t}" for t in types - {"null"})
        col = st.col(field)
        exclusive_min = prop.get("exclusiveMinimum") is True
        exclusive_max = prop.get("exclusiveMaximum") is True
        for key, value in prop.items():
            if key in _PROPERTY_IGNORED or key in ("bsonType", "type", "exclusiveMinimum", "exclusiveMaximum"):
                continue
            label = f"{name}:{key}"
            if key in ("minimum", "maximum"):
                number = _numeric_literal(value)
                if number is None:
                    st.check(label, {key: value}, None)
                    continue
                op = ("gt" if exclusive_min else "ge") if key == "minimum" else ("lt" if exclusive_max else "le")
                st.check(label, {key: number}, CmpPred(left=col, op=op, right=LitExpr(value=number)))
            elif key in ("minLength", "maxLength") and isinstance(value, int) and not isinstance(value, bool):
                op = "ge" if key == "minLength" else "le"
                st.check(label, {key: value}, CmpPred(left=LenExpr(arg=col), op=op, right=LitExpr(value=value)))
                if key == "maxLength" and value >= 1:
                    st.max_length[field] = value
            elif key == "pattern" and isinstance(value, str):
                st.check(label, {key: value}, self._regex(col, value, prop.get("maxLength")))
            elif key == "enum" and isinstance(value, list) and value:
                self._enum(field, value, label, st)
            else:
                st.check(label, {key: value}, None)

    @staticmethod
    def _regex(col: ColExpr, pattern: str, max_length: Any) -> RegexPred | None:
        if len(pattern) > 128:
            return None
        try:
            re.compile(pattern)
        except re.error:
            return None
        bound = max_length if isinstance(max_length, int) and 1 <= max_length <= 4096 else 256
        return RegexPred(expr=col, pattern=pattern, max_length=bound)

    @staticmethod
    def _enum(field: str, values: list[Any], label: str, st: _Inference) -> None:
        non_null = [v for v in values if v is not None]
        if len(non_null) != len(values):
            st.null_allowed.add(field)
        if non_null and all(isinstance(v, str) for v in non_null):
            st.enum_values[field] = list(non_null)
            return
        try:
            scalars = [_plain_scalar(v) for v in non_null]
        except ValueError:
            st.check(label, {"enum": values}, None)
            return
        if not scalars or len(scalars) > 1000:
            st.check(label, {"enum": values}, None)
            return
        st.check(label, {"enum": scalars}, InPred(expr=st.col(field), values=scalars))

    def _query_validator(self, key: str, value: Any, st: _Inference) -> None:
        """Translate simple ``{field: {$op: literal}}`` validator clauses; anything else stays blocked."""
        label = f"validator:{key}"
        if key.startswith("$") or "." in key:
            st.check(label, {key: value}, None)
            return
        st.add_field(key)
        col = st.col(key)
        clauses = (
            value if isinstance(value, dict) and value and all(k.startswith("$") for k in value) else {"$eq": value}
        )
        for op, operand in clauses.items():
            clause_label = f"{label}:{op}"
            pred: Predicate | None = None
            try:
                if op in _QUERY_CMP:
                    pred = CmpPred(left=col, op=_QUERY_CMP[op], right=LitExpr(value=_plain_scalar(operand)))
                elif op in ("$in", "$nin") and isinstance(operand, list) and 0 < len(operand) <= 1000:
                    values = [_plain_scalar(v) for v in operand]
                    pred = InPred(expr=col, values=values)
                    if op == "$nin":
                        pred = BoolPred(kind="not", args=[pred])
                elif op == "$exists" and operand is True:
                    st.required.add(key)
                    pred = NullPred(kind="not_null", expr=col)
                elif op == "$regex" and isinstance(operand, str):
                    pred = self._regex(col, operand, None)
                elif op == "$type" and isinstance(operand, str):
                    st.bson_types[key].add(f"schema:{operand}")
                    continue
            except ValueError:
                pred = None
            st.check(clause_label, {key: {op: operand}}, pred)

    # ...................................................... columns, keys, references
    def _columns(self, st: _Inference) -> list[Column]:
        columns: list[Column] = []
        for field in st.order:
            ctype = _column_type(field, st)
            if field == "_id" or field in st.not_null:
                nullable = False
            elif field in st.required:
                nullable = field in st.null_allowed
            else:
                nullable = True  # MongoDB does not require the field unless a validator says so
            default = "none"
            default_literal: Any = None
            if field == "_id" and ctype.kind is ColumnKind.OBJECT_ID:
                default, default_literal = "expression", {"expression": "ObjectId()"}
            columns.append(
                Column(
                    name=field,
                    type=ctype,
                    nullable=nullable,
                    default=default,  # type: ignore[arg-type]
                    default_literal=default_literal,
                    sensitive=self.detect_sensitive and is_sensitive_name(field),
                )
            )
        return columns

    @staticmethod
    def _uniques(coll: dict[str, Any], st: _Inference) -> list[UniqueConstraint]:
        uniques: list[UniqueConstraint] = []
        known = set(st.order)
        for spec in as_list(coll.get("indexes")):
            idx = ejson.decode(spec)
            name = idx.get("name", "")
            if idx.get("expireAfterSeconds") is not None:
                st.notes.append(f"ttl index: {name}")
            if not idx.get("unique") or name == "_id_":
                continue
            keys = list((idx.get("key") or {}).keys())
            if not keys or any("." in k or k not in known for k in keys):
                st.notes.append(f"unique index on nested or unknown path: {name}")
                continue
            if idx.get("partialFilterExpression") is not None:
                st.notes.append(f"partial unique index: {name}")
                continue
            if idx.get("collation") is not None:
                st.notes.append(f"collation-aware unique index: {name}")
            if not idx.get("sparse"):
                # A non-sparse unique index treats a missing field as null and allows it only once,
                # so fixtures must always set these fields.
                st.not_null.update(keys)
            uniques.append(UniqueConstraint(name=name, columns=keys))
        return sorted(uniques, key=lambda u: u.name)

    def _references(
        self,
        database: str,
        coll_name: str,
        columns: list[Column],
        id_kinds: dict[str, ColumnKind],
        st: _Inference,
    ) -> list[ForeignKey]:
        fks: list[ForeignKey] = []
        hinted: set[str] = set()
        for source, target in sorted(self.relationship_hints.items()):
            src_coll, _, field = source.partition(".")
            if src_coll != coll_name or not field:
                continue
            tgt_coll, _, tgt_field = target.partition(".")
            if tgt_coll not in id_kinds or field not in {c.name for c in columns}:
                st.notes.append(f"relationship hint not applicable: {source}")
                continue
            hinted.add(field)
            fks.append(self._fk(HINT_PREFIX, database, coll_name, field, tgt_coll, tgt_field or "_id"))
        if not self.infer_references:
            return fks
        for col in columns:
            if col.name == "_id" or col.name in hinted:
                continue
            match = _REF_FIELD.match(col.name)
            if not match:
                continue
            target = _reference_target(match.group("base"), id_kinds)
            if target is None or id_kinds[target] is not col.type.kind or col.type.kind is ColumnKind.OTHER:
                continue
            fks.append(self._fk(INFERRED_PREFIX, database, coll_name, col.name, target, "_id"))
        return sorted(fks, key=lambda f: f.name)

    @staticmethod
    def _fk(prefix: str, database: str, coll: str, field: str, target: str, target_field: str) -> ForeignKey:
        # MongoDB enforces nothing at write time, so load order never matters: model as deferrable.
        return ForeignKey(
            name=f"{prefix}{coll}.{field}",
            columns=[field],
            ref_table=qualify(database, target),
            ref_columns=[target_field],
            deferrable=True,
            initially_deferred=True,
            on_delete="NO ACTION",
        )

    # ------------------------------------------------------------------ fixtures
    def render_fixture_plan(
        self, schema: DatasetSchema, fixture: Fixture, load_order: Sequence[Sequence[str]]
    ) -> dict[str, Any]:
        """Validated, deterministic insertMany plan (canonical EJSON documents)."""
        if schema.engine != "mongodb":
            raise ValidationFailedError(
                "schema engine does not match the adapter", details={"kind": "engine_mismatch", "engine": schema.engine}
            )
        validate_fixture_shape(schema, fixture)
        groups = effective_groups(schema, fixture, load_order)
        object_ids: dict[str, str] = {}
        documents: dict[str, list[dict[str, Any]]] = {}
        for table_name in [t for g in groups for t in g]:
            table = schema.table(table_name)
            docs = []
            for idx, row in enumerate(fixture.tables[table_name]):
                docs.append(self._document(table, row, idx, object_ids))
            documents[table_name] = docs
        self._verify_references(schema, documents)
        steps: list[dict[str, Any]] = []
        databases = set()
        for table_name, docs in documents.items():
            database, collection = split_table_name(table_name)
            databases.add(database)
            for start in range(0, len(docs), self.batch_size):
                steps.append(
                    {"op": "insertMany", "collection": collection, "documents": docs[start : start + self.batch_size]}
                )
        if len(databases) > 1:
            raise ValidationFailedError("fixture spans several databases", details={"kind": "schema"})
        return {
            "format": MONGO_FIXTURE_FORMAT,
            "database": next(iter(databases)) if databases else self.database,
            "schema_hash": schema.schema_hash(),
            "rows": sum(len(d) for d in documents.values()),
            "collections": len(documents),
            "steps": steps,
            "object_id_map": dict(sorted(object_ids.items())),
        }

    def render_fixture(self, schema: DatasetSchema, fixture: Fixture, load_order: list[list[str]]) -> str:
        """A mongosh script: one ordered ``insertMany`` per batch, with an inserted-count check."""
        plan = self.render_fixture_plan(schema, fixture, load_order)
        plan_text = json.dumps(plan, ensure_ascii=False, separators=(",", ":"))
        return "\n".join(
            [
                "// BugClone fixture load script (engine: mongodb)",
                f"// schema_hash: {plan['schema_hash']}",
                f"// rows: {plan['rows']}; collections: {plan['collections']}",
                f"const bugclonePlan = EJSON.parse({_js_string(plan_text)}, {{ relaxed: false }});",
                "const bugcloneDb = db;  // the database of the connection (the sandbox)",
                "for (const step of bugclonePlan.steps) {",
                "  const target = bugcloneDb.getCollection(step.collection);",
                "  const result = target.insertMany(step.documents, { ordered: true });",
                "  if (Object.keys(result.insertedIds).length !== step.documents.length) {",
                "    throw new Error('BugClone fixture load: incomplete insertMany into ' + step.collection);",
                "  }",
                "}",
                "print(EJSON.stringify({ bugclone_fixture_loaded: bugclonePlan.rows }, { relaxed: true }));",
                "",
            ]
        )

    def _document(
        self, table: Table, row: Mapping[str, FixtureValue], idx: int, oids: dict[str, str]
    ) -> dict[str, Any]:
        doc: dict[str, Any] = {}
        id_col = next((c for c in table.columns if c.name == "_id"), None)
        if "_id" not in row or row["_id"] is None:
            if id_col is None or id_col.type.kind is not ColumnKind.OBJECT_ID:
                raise FixtureValueError("_id is required for this collection", table=table.name, column="_id", row=idx)
            seed = f"bugclone-row\x00{table.name}\x00{idx}".encode()
            doc["_id"] = {"$oid": hashlib.sha256(seed).hexdigest()[:24]}
        for col in table.columns:
            if col.name not in row:
                continue
            value = row[col.name]
            if col.name == "_id" and value is None:
                continue
            ctx = ValueContext(table.name, col, idx)
            if value is None:
                if not col.nullable:
                    raise ctx.fail("null value for a required field", kind="not_null")
                doc[col.name] = None
                continue
            doc[col.name] = self.encode_value(value, ctx, oids)
        return doc

    def encode_value(self, value: FixtureValue, ctx: ValueContext, oids: dict[str, str]) -> Any:
        """Canonical EJSON for one non-null fixture value of the column's kind."""
        kind = ctx.column.type.kind
        try:
            if kind is ColumnKind.OBJECT_ID:
                return {"$oid": _object_id(as_text(value, ctx), oids)}
            if kind in (ColumnKind.SMALLINT, ColumnKind.INTEGER):
                number = int(as_int_text(value, ctx))
                if not ejson.INT32_MIN <= number <= ejson.INT32_MAX:
                    raise ctx.fail("integer outside the int32 range", kind="out_of_range")
                return {"$numberInt": str(number)}
            if kind is ColumnKind.BIGINT:
                number = int(as_int_text(value, ctx))
                if not ejson.INT64_MIN <= number <= ejson.INT64_MAX:
                    raise ctx.fail("integer outside the int64 range", kind="out_of_range")
                return {"$numberLong": str(number)}
            if kind is ColumnKind.NUMERIC:
                return {"$numberDecimal": _decimal128_text(as_decimal_text(value, ctx, allow_special=True))}
            if kind in (ColumnKind.DOUBLE, ColumnKind.REAL):
                return ejson.double_value(float(as_decimal_text(value, ctx, allow_special=True)))
            if kind is ColumnKind.BOOLEAN:
                return as_bool(value, ctx)
            if kind in (ColumnKind.TIMESTAMP, ColumnKind.TIMESTAMPTZ):
                moment = parse_datetime(value, ctx)
                if moment.microsecond % 1000:
                    raise ctx.fail("BSON dates have millisecond precision", kind="precision_loss")
                aware = moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
                delta = aware - _EPOCH
                millis = (delta.days * 86_400 + delta.seconds) * 1000 + delta.microseconds // 1000
                return ejson.date_value(millis)
            if kind is ColumnKind.DATE:
                day = parse_date(value, ctx)
                return ejson.date_value((day - _EPOCH.date()).days * 86_400_000)
            if kind is ColumnKind.ENUM:
                return check_enum(as_text(value, ctx), ctx)
            if kind in (ColumnKind.TEXT, ColumnKind.VARCHAR, ColumnKind.CHAR):
                return as_text(value, ctx)
            if kind in (ColumnKind.JSON, ColumnKind.JSONB):
                return _json_to_ejson(json.loads(as_json_text(value, ctx)), ctx)
            if kind is ColumnKind.BYTEA:
                return ejson.binary_value(as_bytes(value, ctx))
            if kind is ColumnKind.UUID:
                return ejson.binary_value(bytes.fromhex(as_uuid_text(value, ctx).replace("-", "")), "04")
            if kind is ColumnKind.OTHER:
                if isinstance(value, bool):
                    return value
                if isinstance(value, int):
                    return ejson.int_value(value)
                return as_text(value, ctx)
        except OverflowError as exc:
            raise ctx.fail("number outside the BSON range", kind="out_of_range") from exc
        raise ctx.fail("column kind has no MongoDB representation", kind="unsupported_type")

    @staticmethod
    def _verify_references(schema: DatasetSchema, documents: dict[str, list[dict[str, Any]]]) -> None:
        keys: dict[tuple[str, str], set[str]] = {}
        for table_name, docs in documents.items():
            for fk in schema.table(table_name).foreign_keys:
                parent_key = (fk.ref_table, fk.ref_columns[0])
                if parent_key not in keys:
                    parent_docs = documents.get(fk.ref_table, [])
                    keys[parent_key] = {
                        _canon(d[fk.ref_columns[0]]) for d in parent_docs if d.get(fk.ref_columns[0]) is not None
                    }
                field = fk.columns[0]
                for idx, doc in enumerate(docs):
                    value = doc.get(field)
                    if value is not None and _canon(value) not in keys[parent_key]:
                        raise FixtureValueError(
                            "reference points to a document that is not in the fixture",
                            table=table_name,
                            column=field,
                            row=idx,
                            kind="fk_violation",
                            extra={"reference": fk.name},
                        )

    # ------------------------------------------------------------------ reset
    def reset_document(self, schema_dump: str | Mapping[str, Any]) -> dict[str, Any]:
        """Normalize a schema dump (or an introspection document) into the reset plan used by both paths.

        The plan is applied to the database of the connection it runs on; ``database`` only records the
        source namespace."""
        doc = json.loads(schema_dump) if isinstance(schema_dump, str) else dict(schema_dump)
        if doc.get("format") not in (MONGO_SCHEMA_DUMP_FORMAT, MONGO_INTROSPECTION_FORMAT):
            raise ValidationFailedError("not a BugClone MongoDB schema dump", details={"kind": "schema_mismatch"})
        source = doc.get("database")
        plain: list[dict[str, Any]] = []
        views: list[dict[str, Any]] = []
        for coll in sorted(as_list(doc.get("collections")), key=lambda c: c["name"]):
            options = {k: v for k, v in (coll.get("options") or {}).items()}
            indexes = [
                {k: v for k, v in spec.items() if k not in ("v", "ns")}
                for spec in as_list(coll.get("indexes"))
                if spec.get("name") != "_id_"
            ]
            entry = {"name": coll["name"], "options": options, "indexes": indexes}
            (views if coll.get("type") == "view" else plain).append(entry)
        return {
            "format": MONGO_SCHEMA_DUMP_FORMAT,
            "database": source if isinstance(source, str) else self.database,
            "collections": plain + _order_views(views),
        }

    def reset_script(self, schema_dump: str | Mapping[str, Any]) -> str:
        """mongosh script: drop the sandbox database, recreate collections (validators, options), indexes, views."""
        plan = self.reset_document(schema_dump)
        text = json.dumps(plan, ensure_ascii=False, separators=(",", ":"))
        return "\n".join(
            [
                "// BugClone database reset (engine: mongodb)",
                f"const bugcloneSchema = EJSON.parse({_js_string(text)}, {{ relaxed: false }});",
                "const bugcloneDb = db;  // the database of the connection (the sandbox)",
                "bugcloneDb.dropDatabase();",
                "for (const c of bugcloneSchema.collections) {",
                "  bugcloneDb.createCollection(c.name, c.options);",
                "  if (c.indexes.length > 0) {",
                "    const r = bugcloneDb.runCommand({ createIndexes: c.name, indexes: c.indexes });",
                "    if (r.ok !== 1) throw new Error('BugClone reset: createIndexes failed for ' + c.name);",
                "  }",
                "}",
                "print(EJSON.stringify({ bugclone_reset: bugcloneSchema.collections.length }, { relaxed: true }));",
                "",
            ]
        )

    def reset_sql(self, schema_sql: str) -> str:
        """Protocol-symmetric alias of :meth:`reset_script` (the "schema SQL" is the EJSON schema dump)."""
        return self.reset_script(schema_sql)


# ---------------------------------------------------------------------------- helpers
def _column_type(field: str, st: _Inference) -> ColumnType:
    """Validator types win over sampled types; mixed numeric types widen, anything else is ``other``."""
    observed = st.bson_types.get(field, set())
    declared = {t.removeprefix("schema:") for t in observed if t.startswith("schema:")}
    types = (declared or {t for t in observed if not t.startswith("schema:")}) - {"null", "undefined"}
    if field in st.enum_values and types <= {"string"}:
        return ColumnType(kind=ColumnKind.ENUM, db_type="string", enum_values=st.enum_values[field])
    db_type = "|".join(sorted(types)) if types else "null"
    if len(types) == 1:
        kind = _BSON_KIND.get(next(iter(types)), ColumnKind.OTHER)
    elif types and types <= _NUMERIC_BSON | {"number"}:
        if types <= {"int", "long"}:
            kind = ColumnKind.BIGINT
        elif types & {"decimal", "number"}:
            kind = ColumnKind.NUMERIC
        else:
            kind = ColumnKind.DOUBLE
    elif types and types <= {"object", "array"}:
        kind = ColumnKind.JSON
    else:
        kind = ColumnKind.OTHER
    if kind is ColumnKind.TEXT and field in st.max_length:
        return ColumnType(kind=ColumnKind.VARCHAR, db_type=db_type, length=st.max_length[field])
    return ColumnType(kind=kind, db_type=db_type)


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, (float, Decimal)) and value == value:
        return int(value)
    return None


def _reference_target(base: str, collections: Mapping[str, Any]) -> str | None:
    lower = {name.lower(): name for name in collections}
    stem = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", base).lower()
    candidates = [stem, f"{stem}s", f"{stem}es"]
    if stem.endswith("y"):
        candidates.append(stem[:-1] + "ies")
    candidates += [c.replace("_", "") for c in list(candidates)]
    for candidate in candidates:
        if candidate in lower:
            return lower[candidate]
    return None


def _object_id(text: str, oids: dict[str, str]) -> str:
    stripped = text.strip()
    if _OBJECT_ID_RE.fullmatch(stripped):
        return stripped.lower()
    mapped = oids.get(text)
    if mapped is None:
        mapped = hashlib.sha256(b"bugclone-object-id\x00" + text.encode("utf-8")).hexdigest()[:24]
        oids[text] = mapped
    return mapped


def _decimal128_text(text: str) -> str:
    special = {"nan": "NaN", "infinity": "Infinity", "+infinity": "Infinity", "inf": "Infinity", "+inf": "Infinity"}
    lowered = text.lower()
    if lowered in special:
        return special[lowered]
    if lowered in ("-infinity", "-inf"):
        return "-Infinity"
    number = Decimal(text)
    if len(number.as_tuple().digits) > 34 or not -6143 <= number.adjusted() <= 6144:
        raise OverflowError("decimal outside Decimal128")
    return text


def _json_to_ejson(value: Any, ctx: ValueContext, depth: int = 0) -> Any:
    if depth > 90:
        raise ctx.fail("JSON value nests too deeply for BSON", kind="unsupported_value")
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return ejson.int_value(value)
    if isinstance(value, float):
        return ejson.double_value(value)
    if isinstance(value, list):
        return [_json_to_ejson(v, ctx, depth + 1) for v in value]
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if key.startswith("$") or "\x00" in key:
                raise ctx.fail("nested field names must not start with '$' or contain NUL", kind="unsupported_value")
            out[key] = _json_to_ejson(item, ctx, depth + 1)
        return out
    raise ctx.fail("unsupported JSON value", kind="unsupported_value")


def _canon(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _order_views(views: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Views after their sources (views may be defined on other views)."""
    by_name = {v["name"]: v for v in views}
    ordered: list[dict[str, Any]] = []
    state: dict[str, int] = defaultdict(int)

    def visit(name: str) -> None:
        if state[name] == 2:
            return
        if state[name] == 1:
            raise ValidationFailedError("cyclic view definitions", details={"kind": "schema"})
        state[name] = 1
        source = by_name[name]["options"].get("viewOn")
        if isinstance(source, str) and source in by_name:
            visit(source)
        state[name] = 2
        ordered.append(by_name[name])

    for name in sorted(by_name):
        visit(name)
    return ordered
