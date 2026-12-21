# SPDX-License-Identifier: Apache-2.0
"""PostgreSQL datastore adapter (core): catalog introspection, fixture SQL, reset SQL, dump argv."""

from __future__ import annotations

import re
from collections.abc import Sequence
from importlib import resources
from typing import Any, ClassVar

from bugclone_datastores.checks import CheckScope, build_check_constraint, parse_default_literal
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
    parse_time,
)
from bugclone_datastores.loadplan import LoadPlan, PlannerCapabilities
from bugclone_datastores.naming import pg_display_ident, qualify, quote_ident, split_table_name
from bugclone_datastores.sqlbase import SqlDatastoreAdapter
from bugclone_datastores.sqlexpr import Dialect, SqlParseError, split_check_definition, tokenize
from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.models.dataset import (
    CheckConstraint,
    Column,
    ColumnKind,
    ColumnType,
    DatasetSchema,
    Fixture,
    FixtureValue,
    ForeignKey,
    Table,
    UniqueConstraint,
    UnsupportedObject,
)
from bugclone_domain.models.platform import AdapterManifest
from bugclone_domain.version import DATASET_SCHEMA, FIXTURE_SCHEMA, TOOL_VERSION

PG_INTROSPECTION_FORMAT = "bugclone.pg-introspection.v1"
PG_INTROSPECTION_QUERY = (
    resources.files("bugclone_datastores").joinpath("sql/postgres_introspection.sql").read_text(encoding="utf-8")
)

_BASE_KINDS: dict[str, ColumnKind] = {
    "int2": ColumnKind.SMALLINT,
    "int4": ColumnKind.INTEGER,
    "int8": ColumnKind.BIGINT,
    "numeric": ColumnKind.NUMERIC,
    "float4": ColumnKind.REAL,
    "float8": ColumnKind.DOUBLE,
    "text": ColumnKind.TEXT,
    "name": ColumnKind.TEXT,
    "citext": ColumnKind.TEXT,
    "varchar": ColumnKind.VARCHAR,
    "bpchar": ColumnKind.CHAR,
    "char": ColumnKind.CHAR,
    "bool": ColumnKind.BOOLEAN,
    "date": ColumnKind.DATE,
    "time": ColumnKind.TIME,
    "timetz": ColumnKind.TIME,
    "timestamp": ColumnKind.TIMESTAMP,
    "timestamptz": ColumnKind.TIMESTAMPTZ,
    "interval": ColumnKind.INTERVAL,
    "uuid": ColumnKind.UUID,
    "json": ColumnKind.JSON,
    "jsonb": ColumnKind.JSONB,
    "bytea": ColumnKind.BYTEA,
}
_FK_ACTIONS = {"a": "NO ACTION", "r": "RESTRICT", "c": "CASCADE", "n": "SET NULL", "d": "SET DEFAULT"}
_NEXTVAL_RE = re.compile(r"nextval\('((?:[^']|'')+)'(?:::regclass)?\)")
_SAFE_CLI_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_$\-]{0,62}")

PG_MANIFEST = AdapterManifest(
    kind="datastore",
    name="postgresql",
    version=TOOL_VERSION,
    description="PostgreSQL introspection, fixture SQL rendering, sequence reset and schema reset",
    required_host=["docker"],
    supported_features=[
        "introspection.single_catalog_query",
        "primary_key",
        "foreign_key.composite",
        "foreign_key.deferrable",
        "unique_constraint",
        "unique_index",
        "check.predicate_dsl",
        "default.literal",
        "sequence",
        "identity",
        "generated_column",
        "enum",
        "domain",
        "fixture.deferred_cycles",
        "fixture.nullable_cycle_break",
        "fixture.sequence_reset",
        "reset.drop_schema",
    ],
    unsupported_features=[
        "trigger",
        "rule",
        "row_level_security",
        "exclusion_constraint",
        "partial_unique_index",
        "expression_unique_index",
        "extension",
        "foreign_table",
        "materialized_view",
        "event_trigger",
        "table_inheritance",
        "partition_bounds",
        "foreign_key.match_full",
        "unique.nulls_not_distinct",
    ],
    input_schema_ids=[FIXTURE_SCHEMA],
    output_schema_ids=[DATASET_SCHEMA],
    required_capabilities=["psql", "pg_dump"],
    tested_versions={"postgresql": "16"},
    trusted=True,
)


def _check_cli_name(value: str, what: str) -> str:
    if not _SAFE_CLI_NAME.fullmatch(value):
        raise ValidationFailedError(f"{what} contains unsupported characters", details={"kind": "invalid_identifier"})
    return value


def pg_dump_schema_argv(*, database: str, user: str = "postgres", schemas: Sequence[str] = ()) -> list[str]:
    """argv for ``pg_dump --schema-only`` inside the sandbox ``db`` container (``docker exec`` / compose exec).

    No password is included: the official image trusts local socket connections; otherwise pass
    ``PGPASSWORD`` through the exec environment, never on the command line.
    """
    argv = [
        "pg_dump",
        "--schema-only",
        "--no-owner",
        "--no-privileges",
        "--no-comments",
        "--no-publications",
        "--no-subscriptions",
        "--no-security-labels",
        "--no-tablespaces",
        f"--username={_check_cli_name(user, 'user')}",
        f"--dbname={_check_cli_name(database, 'database')}",
    ]
    argv.extend(f"--schema={_check_cli_name(s, 'schema')}" for s in schemas)
    return argv


def psql_argv(*, database: str, user: str = "postgres", command: str | None = None) -> list[str]:
    """argv for ``psql`` inside the db container.

    With ``command`` (for example :data:`PG_INTROSPECTION_QUERY`) the output is unaligned tuples only,
    i.e. exactly the JSON document. Without it, the script is read from stdin (``--file=-``) with
    ``ON_ERROR_STOP`` so the first failing statement aborts the transaction.
    """
    argv = [
        "psql",
        "--no-psqlrc",
        "--quiet",
        "--set=ON_ERROR_STOP=1",
        f"--username={_check_cli_name(user, 'user')}",
        f"--dbname={_check_cli_name(database, 'database')}",
    ]
    if command is not None:
        argv.extend(["--tuples-only", "--no-align", f"--command={command}"])
    else:
        argv.append("--file=-")
    return argv


def _parse_regclass_text(text: str) -> tuple[str | None, str]:
    """Split the identifier text inside ``nextval('...')`` into (schema, name)."""
    tokens = [t for t in tokenize(text.replace("''", "'"), Dialect.POSTGRES) if t.kind != "eof"]
    parts: list[str] = []
    for tok in tokens:
        if tok.kind == "op" and tok.value == ".":
            continue
        if tok.kind == "qident":
            parts.append(tok.value)
        elif tok.kind == "ident":
            parts.append(tok.value.lower())
        else:
            raise SqlParseError("unexpected token in regclass")
    if len(parts) == 1:
        return None, parts[0]
    if len(parts) == 2:
        return parts[0], parts[1]
    raise SqlParseError("unexpected regclass shape")


def _numeric_typmod(typmod: int) -> tuple[int | None, int | None]:
    if typmod is None or typmod < 4:
        return None, None
    raw = typmod - 4
    precision = (raw >> 16) & 0xFFFF
    scale = ((raw & 0x7FF) ^ 1024) - 1024
    return (precision or None), (scale if scale >= 0 else None)


class PostgresAdapter(SqlDatastoreAdapter):
    """Implements :class:`bugclone_domain.protocols.DatastoreAdapter` for PostgreSQL."""

    engine: ClassVar[str] = "postgresql"
    dialect: ClassVar[Dialect] = Dialect.POSTGRES
    capabilities: ClassVar[PlannerCapabilities] = PlannerCapabilities(
        deferral="per_constraint", self_row_reference_ok=True, fk_checks_toggle=False
    )
    runner_safe: ClassVar[bool] = True
    manifest: AdapterManifest = PG_MANIFEST

    # ------------------------------------------------------------------ introspection
    def introspection_query(self) -> str:
        return PG_INTROSPECTION_QUERY

    def schema_from_introspection(self, rows: list[dict[str, Any]]) -> DatasetSchema:
        doc = extract_document(rows, expected_format=PG_INTROSPECTION_FORMAT)
        enums = {(e["schema"], e["name"]): list(e.get("labels") or []) for e in as_list(doc.get("enums"))}
        domains = {(d["schema"], d["name"]): d for d in as_list(doc.get("domains"))}
        sequences = {(s["schema"], s["name"]): s for s in as_list(doc.get("sequences"))}
        owned: dict[tuple[str, str, str], dict[str, Any]] = {}
        for seq in sequences.values():
            owner = seq.get("owned_by")
            if owner:
                owned[(owner["schema"], owner["table"], owner["column"])] = seq
        unsupported: list[UnsupportedObject] = []
        tables: list[Table] = []
        for rel in as_list(doc.get("relations")):
            qname = qualify(rel["schema"], rel["name"])
            if "." in rel["schema"]:
                unsupported.append(
                    UnsupportedObject(object=f"schema {rel['schema']}", reason="schema name contains '.'")
                )
                continue
            kind = rel.get("kind")
            if kind == "f":
                unsupported.append(
                    UnsupportedObject(object=f"foreign table {qname}", reason="rows live outside the database")
                )
                continue
            if kind == "m":
                unsupported.append(
                    UnsupportedObject(
                        object=f"materialized view {qname}",
                        reason="derived rows are not refreshed by a fixture load (REFRESH MATERIALIZED VIEW)",
                    )
                )
                continue
            if rel.get("is_partition"):
                continue  # rows are routed through the partitioned parent
            tables.append(self._table(rel, enums, domains, sequences, owned))
        for ext in as_list(doc.get("extensions")):
            if ext.get("name") == "plpgsql":
                continue
            unsupported.append(
                UnsupportedObject(
                    object=f"extension {ext.get('name')} {ext.get('version')}",
                    reason="extension types, operators and functions are outside the constraint IR",
                )
            )
        for name in as_list(doc.get("event_triggers")):
            unsupported.append(UnsupportedObject(object=f"event trigger {name}", reason="runs arbitrary code on DDL"))
        tables.sort(key=lambda t: t.name)
        unsupported.sort(key=lambda u: u.object)
        return DatasetSchema(engine="postgresql", tables=tables, unsupported=unsupported)

    def _table(
        self,
        rel: dict[str, Any],
        enums: dict[tuple[str, str], list[str]],
        domains: dict[tuple[str, str], dict[str, Any]],
        sequences: dict[tuple[str, str], dict[str, Any]],
        owned: dict[tuple[str, str, str], dict[str, Any]],
    ) -> Table:
        schema_name, table_name = rel["schema"], rel["name"]
        qname = qualify(schema_name, table_name)
        notes: list[str] = []
        columns: list[Column] = []
        domain_checks: list[tuple[str, dict[str, Any]]] = []
        for raw in as_list(rel.get("columns")):
            col, domain = self._column(raw, schema_name, table_name, enums, domains, sequences, owned)
            columns.append(col)
            if domain is not None:
                domain_checks.append((col.name, domain))
        if not columns:
            raise ValidationFailedError("table has no columns", details={"kind": "schema_mismatch", "table": qname})
        by_name = {c.name: c for c in columns}
        scope = CheckScope(qname, by_name, Dialect.POSTGRES)
        primary_key: list[str] = []
        uniques: list[UniqueConstraint] = []
        fks: list[ForeignKey] = []
        checks: list[CheckConstraint] = []
        for con in as_list(rel.get("constraints")):
            ctype = con.get("type")
            name = con["name"]
            cols = list(con.get("columns") or [])
            definition = con.get("definition") or ""
            if ctype == "p":
                primary_key = cols
            elif ctype == "u":
                uniques.append(UniqueConstraint(name=name, columns=cols))
                if "NULLS NOT DISTINCT" in definition.upper():
                    notes.append(f"unique nulls not distinct: {name}")
            elif ctype == "f":
                fks.append(
                    ForeignKey(
                        name=name,
                        columns=cols,
                        ref_table=qualify(con["ref_schema"], con["ref_table"]),
                        ref_columns=list(con.get("ref_columns") or []),
                        deferrable=bool(con.get("deferrable")),
                        initially_deferred=bool(con.get("deferred")),
                        on_delete=_FK_ACTIONS.get(con.get("on_delete") or "a", "NO ACTION"),
                    )
                )
                if con.get("match") == "f":
                    notes.append(f"foreign key match full: {name}")
            elif ctype == "c":
                checks.append(self._check(name, definition, scope))
            elif ctype == "x":
                notes.append(f"exclusion constraint: {name}")
        for col_name, domain in domain_checks:
            domain_scope = CheckScope(qname, by_name, Dialect.POSTGRES, value_column=col_name)
            for dcheck in as_list(domain.get("checks")):
                checks.append(self._check(f"{col_name}:{dcheck['name']}", dcheck.get("definition") or "", domain_scope))
        constraint_names = {u.name for u in uniques}
        for idx in as_list(rel.get("indexes")):
            if not idx.get("unique") or idx.get("primary") or idx.get("constraint"):
                continue
            name = idx["name"]
            idx_cols = list(idx.get("columns") or [])
            if idx.get("predicate"):
                notes.append(f"partial unique index: {name}")
            elif idx.get("has_expressions") or not idx_cols or any(c is None for c in idx_cols):
                notes.append(f"expression unique index: {name}")
            elif name not in constraint_names:
                uniques.append(UniqueConstraint(name=name, columns=idx_cols))
                if "NULLS NOT DISTINCT" in (idx.get("definition") or "").upper():
                    notes.append(f"unique nulls not distinct: {name}")
        for trg in as_list(rel.get("triggers")):
            suffix = " (disabled)" if trg.get("enabled") == "D" else ""
            notes.append(f"trigger: {trg['name']}{suffix}")
        notes.extend(f"rule: {r}" for r in as_list(rel.get("rules")))
        if rel.get("row_security"):
            policies = ", ".join(as_list(rel.get("policies"))) or "none"
            notes.append(f"row level security: policies {policies}")
        if rel.get("kind") == "p":
            notes.append(f"partitioned by: {rel.get('partition_key') or 'unknown'}")
        parents = as_list(rel.get("inherits"))
        if parents:
            notes.append("inherits: " + ", ".join(parents))
        estimate = rel.get("row_estimate")
        return Table(
            name=qname,
            columns=columns,
            primary_key=primary_key,
            uniques=sorted(uniques, key=lambda u: u.name),
            foreign_keys=sorted(fks, key=lambda f: f.name),
            checks=sorted(checks, key=lambda c: c.name),
            row_estimate=int(estimate) if isinstance(estimate, (int, float)) and estimate >= 0 else None,
            unsupported=sorted(notes),
        )

    @staticmethod
    def _check(name: str, definition: str, scope: CheckScope) -> CheckConstraint:
        try:
            expression = split_check_definition(definition, Dialect.POSTGRES)
        except SqlParseError:
            return CheckConstraint(name=name, expression=definition, predicate=None, supported=False)
        return build_check_constraint(name, expression, scope)

    def _column(
        self,
        raw: dict[str, Any],
        schema_name: str,
        table_name: str,
        enums: dict[tuple[str, str], list[str]],
        domains: dict[tuple[str, str], dict[str, Any]],
        sequences: dict[tuple[str, str], dict[str, Any]],
        owned: dict[tuple[str, str, str], dict[str, Any]],
    ) -> tuple[Column, dict[str, Any] | None]:
        name = raw["name"]
        typtype = raw.get("type_type")
        type_schema = raw.get("type_schema") or "pg_catalog"
        domain: dict[str, Any] | None = None
        nullable = not raw.get("not_null")
        if typtype == "d":
            domain = domains.get((type_schema, raw.get("type_name") or ""))
            kind_name = raw.get("domain_base_name") or ""
            kind_typtype = raw.get("domain_base_typtype") or "b"
            kind_schema = raw.get("domain_base_schema") or "pg_catalog"
            typmod = raw.get("domain_base_typmod")
            if domain and domain.get("not_null"):
                nullable = False
        else:
            kind_name = raw.get("type_name") or ""
            kind_typtype = typtype or "b"
            kind_schema = type_schema
            typmod = raw.get("typmod")
        if raw.get("type_category") == "A":
            ctype = ColumnType(kind=ColumnKind.OTHER, db_type=raw.get("type") or kind_name)
        elif kind_typtype == "e":
            labels = enums.get((kind_schema, kind_name), [])
            ctype = ColumnType(
                kind=ColumnKind.ENUM,
                db_type=self._display_type(raw, type_schema),
                enum_values=labels or None,
            )
        elif kind_typtype == "b":
            kind = _BASE_KINDS.get(kind_name, ColumnKind.OTHER)
            length = precision = scale = None
            if kind in (ColumnKind.VARCHAR, ColumnKind.CHAR) and isinstance(typmod, int) and typmod >= 4:
                length = typmod - 4
            elif kind is ColumnKind.NUMERIC and isinstance(typmod, int):
                precision, scale = _numeric_typmod(typmod)
            ctype = ColumnType(
                kind=kind,
                db_type=self._display_type(raw, type_schema),
                length=length,
                precision=precision,
                scale=scale,
            )
        else:
            ctype = ColumnType(kind=ColumnKind.OTHER, db_type=self._display_type(raw, type_schema))
        default, default_literal, generated = self._default(raw, schema_name, table_name, sequences, owned)
        if default == "none" and domain is not None and domain.get("default"):
            found, value = parse_default_literal(domain["default"], Dialect.POSTGRES)
            if found and value is not None:
                default, default_literal = "literal", value
            elif not found:
                default, default_literal = "expression", {"expression": domain["default"]}
        column = Column(
            name=name,
            type=ctype,
            nullable=nullable,
            default=default,  # type: ignore[arg-type]
            default_literal=default_literal,
            generated=generated,
            sensitive=self.detect_sensitive and is_sensitive_name(name),
        )
        return column, domain

    @staticmethod
    def _display_type(raw: dict[str, Any], type_schema: str) -> str:
        if raw.get("type_type") in ("e", "d", "c", "r", "m") and type_schema != "pg_catalog":
            return f"{pg_display_ident(type_schema)}.{pg_display_ident(raw.get('type_name') or '')}"
        return str(raw.get("type") or raw.get("type_name") or "")

    @staticmethod
    def _default(
        raw: dict[str, Any],
        schema_name: str,
        table_name: str,
        sequences: dict[tuple[str, str], dict[str, Any]],
        owned: dict[tuple[str, str, str], dict[str, Any]],
    ) -> tuple[str, Any, bool]:
        expr = raw.get("default")
        if raw.get("generated") in ("s", "v"):
            return "generated", {"expression": expr}, True
        if raw.get("identity") in ("a", "d"):
            meta: dict[str, Any] = {"identity": "always" if raw["identity"] == "a" else "by_default"}
            seq = owned.get((schema_name, table_name, raw["name"]))
            if seq is not None:
                meta["sequence"] = qualify(seq["schema"], seq["name"])
            return "identity", meta, False
        if not expr:
            return "none", None, False
        m = _NEXTVAL_RE.fullmatch(expr.strip())
        if m:
            try:
                seq_schema, seq_name = _parse_regclass_text(m.group(1))
            except SqlParseError:
                return "expression", {"expression": expr}, False
            candidates = [seq_schema] if seq_schema else [schema_name, "public"]
            for cand in candidates:
                if cand is not None and (cand, seq_name) in sequences:
                    return "sequence", {"sequence": qualify(cand, seq_name)}, False
            matches = sorted(s for (s, n) in sequences if n == seq_name)
            if len(matches) == 1:
                return "sequence", {"sequence": qualify(matches[0], seq_name)}, False
            return "sequence", {"sequence": qualify(seq_schema or schema_name, seq_name)}, False
        found, value = parse_default_literal(expr, Dialect.POSTGRES)
        if found:
            return ("none", None, False) if value is None else ("literal", value, False)
        return "expression", {"expression": expr}, False

    # ------------------------------------------------------------------ rendering
    def table_ref(self, table_name: str) -> str:
        schema_name, table = split_table_name(table_name)
        return f"{quote_ident(schema_name, Dialect.POSTGRES)}.{quote_ident(table, Dialect.POSTGRES)}"

    def literal(self, value: FixtureValue, ctx: ValueContext) -> str:
        if value is None:
            return "NULL"
        kind = ctx.column.type.kind
        if kind in (ColumnKind.SMALLINT, ColumnKind.INTEGER, ColumnKind.BIGINT):
            return as_int_text(value, ctx)
        if kind in (ColumnKind.NUMERIC, ColumnKind.REAL, ColumnKind.DOUBLE):
            text = as_decimal_text(value, ctx, allow_special=True)
            special = {"nan": "NaN", "inf": "Infinity", "+inf": "Infinity", "infinity": "Infinity"}
            special |= {"+infinity": "Infinity", "-inf": "-Infinity", "-infinity": "-Infinity"}
            if text in special:
                return self._string(special[text], ctx)
            return text
        if kind is ColumnKind.BOOLEAN:
            return "TRUE" if as_bool(value, ctx) else "FALSE"
        if kind is ColumnKind.DATE:
            if not (isinstance(value, str) and value.strip().lower() in ("infinity", "-infinity")):
                parse_date(value, ctx)
            return self._string(str(value).strip(), ctx)
        if kind in (ColumnKind.TIMESTAMP, ColumnKind.TIMESTAMPTZ):
            if not (isinstance(value, str) and value.strip().lower() in ("infinity", "-infinity")):
                parse_datetime(value, ctx)
            return self._string(str(value).strip(), ctx)
        if kind is ColumnKind.TIME:
            parse_time(value, ctx)
            return self._string(str(value).strip(), ctx)
        if kind is ColumnKind.UUID:
            return self._string(as_uuid_text(value, ctx), ctx)
        if kind in (ColumnKind.JSON, ColumnKind.JSONB):
            return self._string(as_json_text(value, ctx), ctx)
        if kind is ColumnKind.BYTEA:
            return "'\\x" + as_bytes(value, ctx).hex() + "'"
        if kind is ColumnKind.ENUM:
            return self._string(check_enum(as_text(value, ctx), ctx), ctx)
        return self._string(as_text(value, ctx), ctx)

    @staticmethod
    def _string(text: str, ctx: ValueContext) -> str:
        if "\x00" in text:
            raise ctx.fail("PostgreSQL text cannot contain NUL characters", kind="invalid_character")
        return "'" + text.replace("'", "''") + "'"

    def _insert_modifier(self, table: Table, columns: list[str]) -> str:
        identity = {c.name for c in table.columns if c.default == "identity"}
        return " OVERRIDING SYSTEM VALUE" if identity.intersection(columns) else ""

    def _preamble(self, schema: DatasetSchema, plan: LoadPlan) -> list[str]:
        return ["SET client_encoding = 'UTF8';", "SET standard_conforming_strings = on;"]

    def _after_begin(self, schema: DatasetSchema, plan: LoadPlan) -> list[str]:
        if plan.needs_deferral:
            return [
                "-- deferrable foreign-key cycle: constraints are checked at COMMIT",
                "SET CONSTRAINTS ALL DEFERRED;",
            ]
        return []

    def _before_commit(self, schema: DatasetSchema, fixture: Fixture, plan: LoadPlan) -> list[str]:
        out: list[str] = []
        for table_name in sorted(plan.tables):
            table = schema.table(table_name)
            for col in table.columns:
                if col.default not in ("sequence", "identity"):
                    continue
                out.append(self._setval_sql(table, col))
        return out

    def _setval_sql(self, table: Table, col: Column) -> str:
        meta = col.default_literal if isinstance(col.default_literal, dict) else {}
        seq_name = meta.get("sequence")
        if isinstance(seq_name, str) and "." in seq_name:
            seq_schema, seq_rel = split_table_name(seq_name)
            seq_ref = f"{quote_ident(seq_schema, Dialect.POSTGRES)}.{quote_ident(seq_rel, Dialect.POSTGRES)}"
            seq_expr = "'" + seq_ref.replace("'", "''") + "'::pg_catalog.regclass"
        else:
            table_text = self.table_ref(table.name).replace("'", "''")
            col_text = col.name.replace("'", "''")
            seq_expr = f"pg_catalog.pg_get_serial_sequence('{table_text}', '{col_text}')::pg_catalog.regclass"
        c = quote_ident(col.name, Dialect.POSTGRES)
        # only quoted identifiers and catalog columns are interpolated; no fixture value is involved
        return (
            "SELECT pg_catalog.setval(s.seqrelid::pg_catalog.regclass, "  # noqa: S608
            "CASE WHEN v.mx IS NULL THEN s.seqstart "
            "WHEN s.seqincrement > 0 THEN GREATEST(v.mx, s.seqmin) ELSE LEAST(v.mn, s.seqmax) END, "
            "v.mx IS NOT NULL) "
            f"FROM pg_catalog.pg_sequence AS s, (SELECT max({c})::bigint AS mx, min({c})::bigint AS mn "
            f"FROM {self.table_ref(table.name)}) AS v WHERE s.seqrelid = {seq_expr};"
        )

    # ------------------------------------------------------------------ reset / dump
    def reset_sql(self, schema_sql: str, *, schemas: Sequence[str] = ("public",)) -> str:
        """``DROP SCHEMA ... CASCADE; CREATE SCHEMA ...;`` for each schema, then the approved schema SQL.

        ``schema_sql`` is the approved schema dump of the app (for example from
        :func:`pg_dump_schema_argv`); plain-format dumps may contain psql meta-commands
        (``\\restrict``), so run the result with ``psql`` (see :func:`psql_argv`).
        """
        lines = ["-- BugClone database reset (engine: postgresql)", "SET client_min_messages = warning;"]
        for name in schemas:
            q = quote_ident(name, Dialect.POSTGRES)
            lines.append(f"DROP SCHEMA IF EXISTS {q} CASCADE;")
            lines.append(f"CREATE SCHEMA {q};")
        lines.append(schema_sql.rstrip("\n"))
        return "\n".join(lines) + "\n"

    def pg_dump_schema_argv(self, *, database: str, user: str = "postgres", schemas: Sequence[str] = ()) -> list[str]:
        return pg_dump_schema_argv(database=database, user=user, schemas=schemas)

    def psql_argv(self, *, database: str, user: str = "postgres", command: str | None = None) -> list[str]:
        return psql_argv(database=database, user=user, command=command)
