# SPDX-License-Identifier: Apache-2.0
"""MySQL 8 datastore adapter: information_schema introspection, fixture SQL, reset SQL, dump argv.

MySQL has no deferrable constraints. Cycles are loaded by (1) row ordering, (2) a nullable break
(insert NULL, ``UPDATE`` after the group) and only as the last resort (3) ``foreign_key_checks = 0``
for that group, immediately followed by explicit orphan verification inside the same transaction
(MySQL does not re-validate existing rows when checks are re-enabled, so the script does it and
fails the load on any orphan).
"""

from __future__ import annotations

import re
from collections import defaultdict
from importlib import resources
from typing import Any, ClassVar

from bugclone_datastores.checks import CheckScope, build_check_constraint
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
    to_utc_naive,
)
from bugclone_datastores.loadplan import GroupPlan, LoadPlan, PlannerCapabilities
from bugclone_datastores.naming import qualify, quote_ident, split_table_name
from bugclone_datastores.sqlbase import SqlDatastoreAdapter
from bugclone_datastores.sqlexpr import Dialect, SqlParseError, tokenize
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
)
from bugclone_domain.models.platform import AdapterManifest
from bugclone_domain.version import DATASET_SCHEMA, FIXTURE_SCHEMA, TOOL_VERSION

MYSQL_INTROSPECTION_FORMAT = "bugclone.mysql-introspection.v1"
MYSQL_INTROSPECTION_QUERY = (
    resources.files("bugclone_datastores").joinpath("sql/mysql_introspection.sql").read_text(encoding="utf-8")
)
_SAFE_NAME = re.compile(r"[A-Za-z0-9_$]{1,64}")
_SAFE_USER = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.$\-]{0,31}")
VERIFY_TABLE = "bugclone_fk_verify"

MYSQL_MANIFEST = AdapterManifest(
    kind="datastore",
    name="mysql",
    version=TOOL_VERSION,
    description="MySQL 8 introspection, fixture SQL rendering, AUTO_INCREMENT reset and schema reset",
    required_host=["docker"],
    supported_features=[
        "introspection.information_schema",
        "primary_key",
        "foreign_key.composite",
        "unique_constraint",
        "check.predicate_dsl",
        "default.literal",
        "auto_increment",
        "generated_column",
        "enum",
        "json",
        "fixture.nullable_cycle_break",
        "fixture.fk_checks_with_verification",
        "fixture.auto_increment_reset",
        "reset.recreate_database",
    ],
    unsupported_features=[
        "trigger",
        "foreign_key.deferrable",
        "expression_unique_index",
        "prefix_unique_index",
        "partitioning",
        "non_transactional_engine",
        "on_update_expression",
        "set_type",
        "spatial_types",
        "check.case_insensitive_match",
    ],
    input_schema_ids=[FIXTURE_SCHEMA],
    output_schema_ids=[DATASET_SCHEMA],
    required_capabilities=["mysql", "mysqldump"],
    tested_versions={"mysql": "8.4"},
    trusted=True,
)


def _check_name(value: str, what: str, pattern: re.Pattern[str] = _SAFE_NAME) -> str:
    if not pattern.fullmatch(value):
        raise ValidationFailedError(f"{what} contains unsupported characters", details={"kind": "invalid_identifier"})
    return value


def mysqldump_schema_argv(*, database: str, user: str = "root") -> list[str]:
    """argv for ``mysqldump`` (schema only) inside the db container. Pass the password as ``MYSQL_PWD``
    in the exec environment, never on the command line."""
    return [
        "mysqldump",
        "--no-data",
        "--routines",
        "--triggers",
        "--events",
        "--skip-comments",
        "--skip-dump-date",
        "--skip-add-locks",
        "--no-tablespaces",
        "--single-transaction",
        "--set-gtid-purged=OFF",
        "--default-character-set=utf8mb4",
        f"--user={_check_name(user, 'user', _SAFE_USER)}",
        _check_name(database, "database"),
    ]


def mysql_argv(*, database: str, user: str = "root", command: str | None = None) -> list[str]:
    """argv for the ``mysql`` client inside the db container; reads a script from stdin unless ``command``."""
    argv = [
        "mysql",
        "--batch",
        "--raw",
        "--skip-column-names",
        "--default-character-set=utf8mb4",
        f"--user={_check_name(user, 'user', _SAFE_USER)}",
        f"--database={_check_name(database, 'database')}",
    ]
    if command is not None:
        argv.append(f"--execute={command}")
    return argv


def unescape_check_clause(clause: str) -> str:
    """information_schema.CHECK_CONSTRAINTS escapes quotes once (``_utf8mb4\\'EU\\'``); undo that level."""
    if "\\'" not in clause:
        return clause
    out: list[str] = []
    i = 0
    while i < len(clause):
        if clause[i] == "\\" and i + 1 < len(clause) and clause[i + 1] in "'\\":
            out.append(clause[i + 1])
            i += 2
            continue
        out.append(clause[i])
        i += 1
    return "".join(out)


def _enum_labels(column_type: str) -> list[str] | None:
    m = re.fullmatch(r"(?is)\s*enum\s*\((.*)\)\s*", column_type)
    if not m:
        return None
    try:
        tokens = tokenize(m.group(1), Dialect.MYSQL)
    except SqlParseError:
        return None
    labels = [t.value for t in tokens if t.kind == "string"]
    return labels or None


def _int_or_none(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class MySQLAdapter(SqlDatastoreAdapter):
    """Implements :class:`bugclone_domain.protocols.DatastoreAdapter` for MySQL 8 (InnoDB)."""

    engine: ClassVar[str] = "mysql"
    dialect: ClassVar[Dialect] = Dialect.MYSQL
    capabilities: ClassVar[PlannerCapabilities] = PlannerCapabilities(
        deferral="none", self_row_reference_ok=True, fk_checks_toggle=True
    )
    manifest: AdapterManifest = MYSQL_MANIFEST

    def __init__(self, *, database: str = "app", batch_size: int = 500, detect_sensitive: bool = True) -> None:
        super().__init__(batch_size=batch_size, detect_sensitive=detect_sensitive)
        self.database = _check_name(database, "database")

    # ------------------------------------------------------------------ introspection
    def introspection_query(self) -> str:
        return MYSQL_INTROSPECTION_QUERY

    def schema_from_introspection(self, rows: list[dict[str, Any]]) -> DatasetSchema:
        doc = extract_document(rows, expected_format=MYSQL_INTROSPECTION_FORMAT)
        database = doc.get("database")
        if not isinstance(database, str) or not database or "." in database:
            raise ValidationFailedError("introspection has no usable current database", details={"kind": "schema"})
        columns_by_table: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for col in as_list(doc.get("columns")):
            columns_by_table[col["table"]].append(col)
        constraints: dict[tuple[str, str], dict[str, Any]] = {
            (c["table"], c["name"]): c for c in as_list(doc.get("constraints"))
        }
        key_cols: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for k in as_list(doc.get("key_columns")):
            key_cols[(k["table"], k["constraint"])].append(k)
        referential = {(r["table"], r["name"]): r for r in as_list(doc.get("referential"))}
        checks_by_table: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for chk in as_list(doc.get("checks")):
            checks_by_table[chk["table"]].append(chk)
        index_parts: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for part in as_list(doc.get("indexes")):
            index_parts[(part["table"], part["name"])].append(part)
        triggers: dict[str, list[str]] = defaultdict(list)
        for trg in as_list(doc.get("triggers")):
            triggers[trg["table"]].append(trg["name"])

        tables: list[Table] = []
        for raw in sorted(as_list(doc.get("tables")), key=lambda t: t["name"]):
            if raw.get("type") != "BASE TABLE":
                continue
            name = raw["name"]
            qname = qualify(database, name)
            notes: list[str] = []
            engine = (raw.get("engine") or "").upper()
            if engine and engine != "INNODB":
                notes.append(f"storage engine {engine}: foreign keys and transactions are not enforced")
            if "partitioned" in (raw.get("create_options") or "").lower():
                notes.append("partitioned table")
            cols_raw = sorted(columns_by_table.get(name, []), key=lambda c: int(c.get("position") or 0))
            columns = [self._column(c, notes) for c in cols_raw]
            if not columns:
                raise ValidationFailedError("table has no columns", details={"kind": "schema_mismatch", "table": qname})
            by_name = {c.name: c for c in columns}
            primary_key = [
                k["column"] for k in sorted(key_cols.get((name, "PRIMARY"), []), key=lambda k: int(k["position"]))
            ]
            fks: list[ForeignKey] = []
            for (tname, cname), con in constraints.items():
                if tname != name or con.get("type") != "FOREIGN KEY":
                    continue
                parts = sorted(key_cols.get((name, cname), []), key=lambda k: int(k["position"]))
                if not parts:
                    continue
                ref = referential.get((name, cname), {})
                ref_schema = parts[0].get("ref_schema") or database
                fks.append(
                    ForeignKey(
                        name=cname,
                        columns=[p["column"] for p in parts],
                        ref_table=qualify(ref_schema, parts[0]["ref_table"]),
                        ref_columns=[p["ref_column"] for p in parts],
                        deferrable=False,
                        initially_deferred=False,
                        on_delete=ref.get("delete_rule") or "NO ACTION",
                    )
                )
            uniques: list[UniqueConstraint] = []
            for (tname, iname), parts in index_parts.items():
                if tname != name or iname == "PRIMARY":
                    continue
                ordered = sorted(parts, key=lambda p: int(p.get("seq") or 0))
                if any(_int_or_none(p.get("non_unique")) != 0 for p in ordered):
                    continue
                if any(p.get("expression") or not p.get("column") for p in ordered):
                    notes.append(f"expression unique index: {iname}")
                elif any(p.get("sub_part") is not None for p in ordered):
                    notes.append(f"prefix unique index: {iname}")
                else:
                    uniques.append(UniqueConstraint(name=iname, columns=[p["column"] for p in ordered]))
            scope = CheckScope(qname, by_name, Dialect.MYSQL)
            checks: list[CheckConstraint] = []
            for chk in checks_by_table.get(name, []):
                if (chk.get("enforced") or "YES").upper() != "YES":
                    continue
                clause = unescape_check_clause(chk.get("clause") or "")
                checks.append(build_check_constraint(chk["name"], clause, scope))
            notes.extend(f"trigger: {t}" for t in sorted(triggers.get(name, [])))
            tables.append(
                Table(
                    name=qname,
                    columns=columns,
                    primary_key=primary_key,
                    uniques=sorted(uniques, key=lambda u: u.name),
                    foreign_keys=sorted(fks, key=lambda f: f.name),
                    checks=sorted(checks, key=lambda c: c.name),
                    row_estimate=_int_or_none(raw.get("rows")),
                    unsupported=sorted(notes),
                )
            )
        return DatasetSchema(engine="mysql", tables=tables, unsupported=[])

    def _column(self, raw: dict[str, Any], notes: list[str]) -> Column:
        name = raw["name"]
        data_type = (raw.get("data_type") or "").lower()
        column_type = (raw.get("column_type") or data_type).lower()
        unsigned = "unsigned" in column_type
        length = _int_or_none(raw.get("char_length"))
        precision = _int_or_none(raw.get("precision"))
        scale = _int_or_none(raw.get("scale"))
        ctype: ColumnType
        if data_type == "tinyint" and column_type.startswith("tinyint(1)"):
            ctype = ColumnType(kind=ColumnKind.BOOLEAN, db_type=column_type)
        elif data_type in ("tinyint", "smallint", "year"):
            kind = ColumnKind.INTEGER if unsigned and data_type == "smallint" else ColumnKind.SMALLINT
            ctype = ColumnType(kind=kind, db_type=column_type)
        elif data_type in ("mediumint", "int", "integer"):
            ctype = ColumnType(kind=ColumnKind.BIGINT if unsigned else ColumnKind.INTEGER, db_type=column_type)
        elif data_type == "bigint":
            if unsigned:
                ctype = ColumnType(kind=ColumnKind.NUMERIC, db_type=column_type, precision=20, scale=0)
            else:
                ctype = ColumnType(kind=ColumnKind.BIGINT, db_type=column_type)
        elif data_type in ("decimal", "numeric"):
            ctype = ColumnType(kind=ColumnKind.NUMERIC, db_type=column_type, precision=precision, scale=scale)
        elif data_type == "float":
            ctype = ColumnType(kind=ColumnKind.REAL, db_type=column_type)
        elif data_type in ("double", "real", "double precision"):
            ctype = ColumnType(kind=ColumnKind.DOUBLE, db_type=column_type)
        elif data_type == "char":
            ctype = ColumnType(kind=ColumnKind.CHAR, db_type=column_type, length=length)
        elif data_type == "varchar":
            ctype = ColumnType(kind=ColumnKind.VARCHAR, db_type=column_type, length=length)
        elif data_type in ("tinytext", "text", "mediumtext", "longtext"):
            ctype = ColumnType(kind=ColumnKind.TEXT, db_type=column_type)
        elif data_type in ("binary", "varbinary", "tinyblob", "blob", "mediumblob", "longblob"):
            ctype = ColumnType(kind=ColumnKind.BYTEA, db_type=column_type)
        elif data_type == "date":
            ctype = ColumnType(kind=ColumnKind.DATE, db_type=column_type)
        elif data_type in ("datetime", "timestamp"):
            ctype = ColumnType(kind=ColumnKind.TIMESTAMP, db_type=column_type)
        elif data_type == "time":
            ctype = ColumnType(kind=ColumnKind.TIME, db_type=column_type)
        elif data_type == "json":
            ctype = ColumnType(kind=ColumnKind.JSON, db_type=column_type)
        elif data_type == "enum":
            ctype = ColumnType(kind=ColumnKind.ENUM, db_type=column_type, enum_values=_enum_labels(column_type))
        else:
            ctype = ColumnType(kind=ColumnKind.OTHER, db_type=column_type)
        extra = (raw.get("extra") or "").lower()
        raw_default = raw.get("default")
        default = "none"
        default_literal: Any = None
        generated = False
        if "auto_increment" in extra:
            default, default_literal = "identity", {"auto_increment": True}
        elif "generated" in extra and "default_generated" not in extra:
            default, generated = "generated", True
            default_literal = {"expression": raw.get("generation_expression") or ""}
        elif "default_generated" in extra:
            default, default_literal = "expression", {"expression": raw_default}
        elif raw_default is not None:
            default, default_literal = "literal", self._default_value(raw_default, ctype)
        if "on update" in extra:
            notes.append(f"on update expression: {name}")
        return Column(
            name=name,
            type=ctype,
            nullable=(raw.get("nullable") or "YES").upper() == "YES",
            default=default,  # type: ignore[arg-type]
            default_literal=default_literal,
            generated=generated,
            sensitive=self.detect_sensitive and is_sensitive_name(name),
        )

    @staticmethod
    def _default_value(text: str, ctype: ColumnType) -> FixtureValue:
        kind = ctype.kind
        if kind in (ColumnKind.SMALLINT, ColumnKind.INTEGER, ColumnKind.BIGINT) and re.fullmatch(r"-?\d+", text):
            return int(text)
        if kind is ColumnKind.BOOLEAN and text in ("0", "1"):
            return text == "1"
        if kind is ColumnKind.NUMERIC and re.fullmatch(r"-?\d+", text) and ctype.scale == 0:
            return int(text)
        return text

    # ------------------------------------------------------------------ rendering
    def table_ref(self, table_name: str) -> str:
        _, table = split_table_name(table_name)
        return quote_ident(table, Dialect.MYSQL)

    def _ref_table(self, child: str, parent: str) -> str:
        child_ns, _ = split_table_name(child)
        parent_ns, parent_table = split_table_name(parent)
        if parent_ns == child_ns:
            return quote_ident(parent_table, Dialect.MYSQL)
        return f"{quote_ident(parent_ns, Dialect.MYSQL)}.{quote_ident(parent_table, Dialect.MYSQL)}"

    def literal(self, value: FixtureValue, ctx: ValueContext) -> str:
        if value is None:
            return "NULL"
        kind = ctx.column.type.kind
        if kind in (ColumnKind.SMALLINT, ColumnKind.INTEGER, ColumnKind.BIGINT):
            return as_int_text(value, ctx)
        if kind in (ColumnKind.NUMERIC, ColumnKind.REAL, ColumnKind.DOUBLE):
            return as_decimal_text(value, ctx, allow_special=False)
        if kind is ColumnKind.BOOLEAN:
            return "TRUE" if as_bool(value, ctx) else "FALSE"
        if kind is ColumnKind.DATE:
            return self.string(parse_date(value, ctx).isoformat())
        if kind in (ColumnKind.TIMESTAMP, ColumnKind.TIMESTAMPTZ):
            return self.string(to_utc_naive(parse_datetime(value, ctx)).isoformat(sep=" "))
        if kind is ColumnKind.TIME:
            parsed = parse_time(value, ctx)
            if parsed.tzinfo is not None:
                raise ctx.fail("MySQL TIME has no time zone")
            return self.string(parsed.isoformat())
        if kind is ColumnKind.UUID:
            return self.string(as_uuid_text(value, ctx))
        if kind in (ColumnKind.JSON, ColumnKind.JSONB):
            return self.string(as_json_text(value, ctx))
        if kind is ColumnKind.BYTEA:
            return "X'" + as_bytes(value, ctx).hex() + "'"
        if kind is ColumnKind.ENUM:
            return self.string(check_enum(as_text(value, ctx), ctx))
        return self.string(as_text(value, ctx))

    @staticmethod
    def string(text: str) -> str:
        """Plain quoted literal when safe in every sql_mode, else a hex literal with a charset introducer."""
        if "\\" in text or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
            return "_utf8mb4 X'" + text.encode("utf-8").hex() + "'"
        return "'" + text.replace("'", "''") + "'"

    def _default_values_sql(self, table: Table) -> str:
        return f"INSERT INTO {self.table_ref(table.name)} () VALUES ();"  # noqa: S608 - quoted identifier

    def _preamble(self, schema: DatasetSchema, plan: LoadPlan) -> list[str]:
        return [
            "SET NAMES utf8mb4;",
            "SET SESSION time_zone = '+00:00';",
            "SET SESSION sql_mode = IF(@@SESSION.sql_mode = '', 'NO_AUTO_VALUE_ON_ZERO', "
            "CONCAT(@@SESSION.sql_mode, ',NO_AUTO_VALUE_ON_ZERO'));",
            "SET SESSION foreign_key_checks = 1;",
        ]

    def _begin_sql(self) -> str:
        return "START TRANSACTION;"

    def _fk_checks_sql(self, enabled: bool) -> list[str]:
        return [f"SET SESSION foreign_key_checks = {1 if enabled else 0};"]

    def _verify_fks_sql(self, group: GroupPlan) -> list[str]:
        q = self.ident
        out = [
            f"CREATE TEMPORARY TABLE {q(VERIFY_TABLE)} ({q('fk')} VARCHAR(255) NOT NULL, "
            f"{q('orphans')} BIGINT NOT NULL, CONSTRAINT {q(VERIFY_TABLE + '_no_orphans')} CHECK ({q('orphans')} = 0));"
        ]
        for child, fk in group.verify_fks:
            not_null = " AND ".join(f"c.{q(col)} IS NOT NULL" for col in fk.columns)
            join = " AND ".join(f"p.{q(rc)} = c.{q(col)}" for col, rc in zip(fk.columns, fk.ref_columns, strict=True))
            # only quoted identifiers and the constraint name (quoted literal) are interpolated
            out.append(
                f"INSERT INTO {q(VERIFY_TABLE)} ({q('fk')}, {q('orphans')}) "  # noqa: S608
                f"SELECT {self.string(fk.name)}, COUNT(*) FROM {self.table_ref(child)} AS c "
                f"WHERE {not_null} AND NOT EXISTS (SELECT 1 FROM {self._ref_table(child, fk.ref_table)} AS p "
                f"WHERE {join});"
            )
        out.append(f"DROP TEMPORARY TABLE {q(VERIFY_TABLE)};")
        return out

    def _after_commit(self, schema: DatasetSchema, fixture: Fixture, plan: LoadPlan) -> list[str]:
        out: list[str] = []
        for table_name in sorted(plan.tables):
            table = schema.table(table_name)
            for col in table.columns:
                if col.default != "identity":
                    continue
                highest = 0
                for row in fixture.tables.get(table_name, []):
                    value = row.get(col.name)
                    if isinstance(value, bool) or value is None:
                        continue
                    try:
                        highest = max(highest, int(value))
                    except (TypeError, ValueError):
                        continue
                # InnoDB never lowers the counter below max(column) + 1, so this is safe and deterministic.
                out.append(f"ALTER TABLE {self.table_ref(table_name)} AUTO_INCREMENT = {highest + 1};")
        return out

    # ------------------------------------------------------------------ reset / dump
    def reset_sql(self, schema_sql: str, *, database: str | None = None) -> str:
        """Recreate the (sandbox) database, then apply the approved schema SQL (e.g. a mysqldump)."""
        db = quote_ident(_check_name(database or self.database, "database"), Dialect.MYSQL)
        lines = [
            "-- BugClone database reset (engine: mysql)",
            "SET SESSION foreign_key_checks = 0;",
            f"DROP DATABASE IF EXISTS {db};",
            f"CREATE DATABASE {db} CHARACTER SET utf8mb4;",
            f"USE {db};",
            "SET SESSION foreign_key_checks = 1;",
            schema_sql.rstrip("\n"),
        ]
        return "\n".join(lines) + "\n"

    def mysqldump_schema_argv(self, *, user: str = "root") -> list[str]:
        return mysqldump_schema_argv(database=self.database, user=user)

    def mysql_argv(self, *, user: str = "root", command: str | None = None) -> list[str]:
        return mysql_argv(database=self.database, user=user, command=command)
