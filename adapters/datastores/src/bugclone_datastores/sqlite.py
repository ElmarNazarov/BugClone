# SPDX-License-Identifier: Apache-2.0
"""SQLite datastore adapter: PRAGMA-based introspection, fixture SQL, reset SQL and file helpers.

FP-04: the source database file is never modified - it is opened read-only and copied with the
SQLite backup API (consistent and WAL-safe); fixtures are loaded into the clone with
``foreign_keys = ON`` and ``defer_foreign_keys = ON`` so any cycle loads inside one transaction
and every foreign key is still verified at COMMIT.
"""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any, ClassVar

from bugclone_datastores.checks import CheckScope, build_check_constraint, parse_default_literal
from bugclone_datastores.introspection import INTROSPECTION_ALIAS, as_list, extract_document, is_sensitive_name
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
from bugclone_datastores.naming import qualify, quote_ident, split_table_name
from bugclone_datastores.sqlbase import SqlDatastoreAdapter
from bugclone_datastores.sqlexpr import Dialect, SqlParseError, Token, matching_paren, tokenize
from bugclone_domain.errors import BackendUnavailableError, IntegrityError, ValidationFailedError
from bugclone_domain.models.dataset import (
    CheckConstraint,
    Column,
    ColumnKind,
    ColumnType,
    DatasetSchema,
    FixtureValue,
    ForeignKey,
    Table,
    UniqueConstraint,
    UnsupportedObject,
)
from bugclone_domain.models.platform import AdapterManifest
from bugclone_domain.version import DATASET_SCHEMA, FIXTURE_SCHEMA, TOOL_VERSION

SQLITE_INTROSPECTION_FORMAT = "bugclone.sqlite-introspection.v1"
SQLITE_INTROSPECTION_QUERY = (
    resources.files("bugclone_datastores").joinpath("sql/sqlite_introspection.sql").read_text(encoding="utf-8")
)
SQLITE_NAMESPACE = "main"

SQLITE_MANIFEST = AdapterManifest(
    kind="datastore",
    name="sqlite",
    version=TOOL_VERSION,
    description="SQLite introspection, fixture SQL rendering, clean file clone and reset",
    required_host=[],
    supported_features=[
        "introspection.pragma",
        "primary_key",
        "rowid_alias",
        "autoincrement",
        "foreign_key.composite",
        "foreign_key.deferred_load",
        "unique_constraint",
        "unique_index",
        "check.predicate_dsl",
        "default.literal",
        "generated_column",
        "fixture.deferred_cycles",
        "file.clone_readonly_source",
        "file.wal_checkpoint",
        "reset.drop_tables",
    ],
    unsupported_features=[
        "trigger",
        "virtual_table",
        "partial_unique_index",
        "expression_unique_index",
        "check.case_insensitive_match",
        "attached_database",
    ],
    input_schema_ids=[FIXTURE_SCHEMA],
    output_schema_ids=[DATASET_SCHEMA],
    required_capabilities=["sqlite3>=3.38"],
    tested_versions={"sqlite": sqlite3.sqlite_version},
    trusted=True,
)

_INDEX_COLUMN_EXPRESSION = -2


# ---------------------------------------------------------------------------- CREATE TABLE reader
@dataclass
class ParsedCreateTable:
    """Facts that SQLite exposes only through the original CREATE TABLE text."""

    checks: list[tuple[str | None, str, str | None]] = field(default_factory=list)  # (name, expr, column)
    fk_flags: dict[tuple[str, ...], tuple[str | None, bool, bool]] = field(default_factory=dict)
    generated: dict[str, str] = field(default_factory=dict)
    autoincrement: bool = False
    without_rowid: bool = False
    strict: bool = False
    virtual: bool = False


def _name_of(tok: Token) -> str:
    if tok.kind in ("ident", "qident", "string"):
        return tok.value
    raise SqlParseError("expected a name")


def _split_top_level(tokens: list[Token], start: int, end: int) -> list[tuple[int, int]]:
    items: list[tuple[int, int]] = []
    depth = 0
    item_start = start
    for idx in range(start, end):
        tok = tokens[idx]
        if tok.is_op("("):
            depth += 1
        elif tok.is_op(")"):
            depth -= 1
        elif tok.is_op(",") and depth == 0:
            items.append((item_start, idx))
            item_start = idx + 1
    items.append((item_start, end))
    return [(a, b) for a, b in items if a < b]


def _fk_flags(tokens: list[Token], i: int, end: int) -> tuple[bool, bool, int]:
    """Scan a REFERENCES clause tail for [NOT] DEFERRABLE [INITIALLY DEFERRED|IMMEDIATE]."""
    deferrable = False
    initially_deferred = False
    while i < end:
        tok = tokens[i]
        if tok.is_word("not") and i + 1 < end and tokens[i + 1].is_word("deferrable"):
            deferrable = False
            i += 2
            continue
        if tok.is_word("deferrable"):
            deferrable = True
            i += 1
            if i + 1 < end and tokens[i].is_word("initially"):
                initially_deferred = tokens[i + 1].is_word("deferred")
                i += 2
            continue
        if tok.is_word("on", "match", "set", "null", "default", "cascade", "restrict", "no", "action", "delete"):
            i += 1
            continue
        if tok.is_word("update"):
            i += 1
            continue
        if tok.kind in ("ident", "qident") and i > 0 and tokens[i - 1].is_word("match"):
            i += 1
            continue
        break
    return deferrable, initially_deferred and deferrable, i


def _paren_text(sql: str, tokens: list[Token], open_idx: int) -> tuple[str, int]:
    close = matching_paren(tokens, open_idx)
    return sql[tokens[open_idx].end : tokens[close].start], close


def parse_create_table(sql: str) -> ParsedCreateTable:
    """Read CHECKs, FK deferrability, generated expressions and table options from CREATE TABLE text."""
    tokens = tokenize(sql, Dialect.SQLITE)
    result = ParsedCreateTable()
    if len(tokens) > 2 and tokens[0].is_word("create") and tokens[1].is_word("virtual"):
        result.virtual = True
        return result
    open_idx = next((i for i, t in enumerate(tokens) if t.is_op("(")), None)
    if open_idx is None:
        raise SqlParseError("CREATE TABLE without column list")
    close_idx = matching_paren(tokens, open_idx)
    for tok in tokens[close_idx + 1 :]:
        if tok.is_word("rowid"):  # only reachable as WITHOUT ROWID
            result.without_rowid = True
        if tok.is_word("strict"):
            result.strict = True
    for start, end in _split_top_level(tokens, open_idx + 1, close_idx):
        _parse_item(sql, tokens, start, end, result)
    return result


def _parse_item(sql: str, tokens: list[Token], start: int, end: int, out: ParsedCreateTable) -> None:
    i = start
    name: str | None = None
    if tokens[i].is_word("constraint"):
        name = _name_of(tokens[i + 1])
        i += 2
    head = tokens[i]
    if head.is_word("check") and tokens[i + 1].is_op("("):
        text, _ = _paren_text(sql, tokens, i + 1)
        out.checks.append((name, text.strip(), None))
        return
    if head.is_word("foreign"):
        open_idx = i + 2
        close = matching_paren(tokens, open_idx)
        cols = tuple(_name_of(t).lower() for t in tokens[open_idx + 1 : close] if not t.is_op(","))
        j = close + 1
        if not tokens[j].is_word("references"):
            raise SqlParseError("FOREIGN KEY without REFERENCES")
        j += 2
        if j < end and tokens[j].is_op("("):
            j = matching_paren(tokens, j) + 1
        deferrable, initially, _ = _fk_flags(tokens, j, end)
        out.fk_flags[cols] = (name, deferrable, initially)
        return
    if head.is_word("primary", "unique"):
        return
    column = _name_of(head)
    i += 1
    pending: str | None = None
    while i < end:
        tok = tokens[i]
        if tok.is_word("constraint"):
            pending = _name_of(tokens[i + 1])
            i += 2
            continue
        if tok.is_word("check") and i + 1 < end and tokens[i + 1].is_op("("):
            text, close = _paren_text(sql, tokens, i + 1)
            out.checks.append((pending, text.strip(), column))
            pending = None
            i = close + 1
            continue
        if tok.is_word("references"):
            j = i + 2
            if j < end and tokens[j].is_op("("):
                j = matching_paren(tokens, j) + 1
            deferrable, initially, j = _fk_flags(tokens, j, end)
            out.fk_flags[(column.lower(),)] = (pending, deferrable, initially)
            pending = None
            i = j
            continue
        if tok.is_word("autoincrement"):
            out.autoincrement = True
        if tok.is_word("as") and i + 1 < end and tokens[i + 1].is_op("("):
            text, close = _paren_text(sql, tokens, i + 1)
            out.generated[column] = text.strip()
            pending = None
            i = close + 1
            continue
        if tok.is_op("("):
            i = matching_paren(tokens, i) + 1
            continue
        if tok.is_word("primary", "unique", "default", "collate", "generated", "not", "null"):
            pending = None  # a CONSTRAINT name binds to the next constraint only
        i += 1


# ---------------------------------------------------------------------------- type mapping
def column_type_for(declared: str) -> ColumnType:
    """Map a declared SQLite type to the IR (common names first, then SQLite affinity rules)."""
    text = (declared or "").strip()
    upper = text.upper()
    m = re.search(r"\(\s*(\d+)\s*(?:,\s*(\d+)\s*)?\)", text)
    first = int(m.group(1)) if m else None
    second = int(m.group(2)) if m and m.group(2) else None
    base = re.sub(r"\(.*\)", "", upper).strip()
    if not base:
        return ColumnType(kind=ColumnKind.OTHER, db_type=text)
    if "INT" in base:
        if base in ("BIGINT", "INT8", "UNSIGNED BIG INT"):
            return ColumnType(kind=ColumnKind.BIGINT, db_type=text)
        if base in ("SMALLINT", "TINYINT", "INT2"):
            return ColumnType(kind=ColumnKind.SMALLINT, db_type=text)
        return ColumnType(kind=ColumnKind.INTEGER, db_type=text)
    if base.startswith("BOOL"):
        return ColumnType(kind=ColumnKind.BOOLEAN, db_type=text)
    if base == "UUID":
        return ColumnType(kind=ColumnKind.UUID, db_type=text)
    if base == "JSONB":
        return ColumnType(kind=ColumnKind.JSONB, db_type=text)
    if base == "JSON":
        return ColumnType(kind=ColumnKind.JSON, db_type=text)
    if base in ("TIMESTAMPTZ", "TIMESTAMP WITH TIME ZONE"):
        return ColumnType(kind=ColumnKind.TIMESTAMPTZ, db_type=text)
    if base.startswith("DATETIME") or base.startswith("TIMESTAMP"):
        return ColumnType(kind=ColumnKind.TIMESTAMP, db_type=text)
    if base == "DATE":
        return ColumnType(kind=ColumnKind.DATE, db_type=text)
    if base == "TIME":
        return ColumnType(kind=ColumnKind.TIME, db_type=text)
    if any(word in base for word in ("CHAR", "CLOB", "TEXT")):
        if "VAR" in base and first:
            return ColumnType(kind=ColumnKind.VARCHAR, db_type=text, length=first)
        if base in ("CHAR", "CHARACTER", "NCHAR", "NATIVE CHARACTER") and first:
            return ColumnType(kind=ColumnKind.CHAR, db_type=text, length=first)
        return ColumnType(kind=ColumnKind.TEXT, db_type=text)
    if "BLOB" in base:
        return ColumnType(kind=ColumnKind.BYTEA, db_type=text)
    if any(word in base for word in ("REAL", "FLOA", "DOUB")):
        return ColumnType(kind=ColumnKind.DOUBLE, db_type=text)
    if base in ("NUMERIC", "DECIMAL"):
        return ColumnType(kind=ColumnKind.NUMERIC, db_type=text, precision=first, scale=second)
    return ColumnType(kind=ColumnKind.OTHER, db_type=text)


# ---------------------------------------------------------------------------- adapter
class SQLiteAdapter(SqlDatastoreAdapter):
    """Implements :class:`bugclone_domain.protocols.DatastoreAdapter` for SQLite files."""

    engine: ClassVar[str] = "sqlite"
    dialect: ClassVar[Dialect] = Dialect.SQLITE
    capabilities: ClassVar[PlannerCapabilities] = PlannerCapabilities(
        deferral="all", self_row_reference_ok=True, fk_checks_toggle=False
    )
    supports_default_keyword: ClassVar[bool] = False
    manifest: AdapterManifest = SQLITE_MANIFEST

    # ------------------------------------------------------------------ introspection
    def introspection_query(self) -> str:
        return SQLITE_INTROSPECTION_QUERY

    def schema_from_introspection(self, rows: list[dict[str, Any]]) -> DatasetSchema:
        doc = extract_document(rows, expected_format=SQLITE_INTROSPECTION_FORMAT)
        triggers: dict[str, list[str]] = defaultdict(list)
        for trg in as_list(doc.get("triggers")):
            triggers[trg["table"]].append(trg["name"])
        unsupported: list[UnsupportedObject] = []
        tables: list[Table] = []
        raw_tables = sorted(as_list(doc.get("tables")), key=lambda t: t["name"])
        pk_of: dict[str, list[str]] = {}
        for raw in raw_tables:
            cols = sorted(
                (c for c in as_list(raw.get("columns")) if int(c.get("pk") or 0) > 0), key=lambda c: int(c["pk"])
            )
            pk_of[raw["name"]] = [c["name"] for c in cols]
        for raw in raw_tables:
            sql = raw.get("sql") or ""
            notes: list[str] = []
            try:
                parsed = parse_create_table(sql)
            except (SqlParseError, IndexError):
                parsed = ParsedCreateTable()
                notes.append("create table statement not parsed: CHECK constraints and FK flags unknown")
            if parsed.virtual:
                unsupported.append(
                    UnsupportedObject(object=f"virtual table {raw['name']}", reason="module-backed storage")
                )
                continue
            tables.append(self._table(raw, parsed, notes, pk_of, triggers.get(raw["name"], [])))
        return DatasetSchema(engine="sqlite", tables=tables, unsupported=unsupported)

    def _table(
        self,
        raw: dict[str, Any],
        parsed: ParsedCreateTable,
        notes: list[str],
        pk_of: dict[str, list[str]],
        trigger_names: list[str],
    ) -> Table:
        name = raw["name"]
        qname = qualify(SQLITE_NAMESPACE, name)
        raw_cols = sorted(as_list(raw.get("columns")), key=lambda c: int(c.get("cid") or 0))
        primary_key = pk_of.get(name, [])
        rowid_alias = (
            len(primary_key) == 1
            and not parsed.without_rowid
            and any(c["name"] == primary_key[0] and (c.get("type") or "").upper() == "INTEGER" for c in raw_cols)
        )
        columns: list[Column] = []
        for c in raw_cols:
            hidden = int(c.get("hidden") or 0)
            if hidden == 1:
                continue
            col_name = c["name"]
            ctype = column_type_for(c.get("type") or "")
            nullable = not bool(c.get("notnull"))
            default = "none"
            default_literal: Any = None
            generated = False
            if hidden in (2, 3):
                default, generated = "generated", True
                default_literal = {"expression": parsed.generated.get(col_name, "")}
            elif rowid_alias and col_name == primary_key[0]:
                default = "identity"
                default_literal = {"rowid_alias": True, "autoincrement": parsed.autoincrement}
                nullable = False
            elif c.get("default") is not None:
                found, value = parse_default_literal(str(c["default"]), Dialect.SQLITE)
                if found and value is not None:
                    if ctype.kind is ColumnKind.BOOLEAN and value in (0, 1) and not isinstance(value, bool):
                        value = bool(value)
                    default, default_literal = "literal", value
                elif not found:
                    default, default_literal = "expression", {"expression": str(c["default"])}
            columns.append(
                Column(
                    name=col_name,
                    type=ctype,
                    nullable=nullable,
                    default=default,  # type: ignore[arg-type]
                    default_literal=default_literal,
                    generated=generated,
                    sensitive=self.detect_sensitive and is_sensitive_name(col_name),
                )
            )
        by_name = {c.name: c for c in columns}
        fk_parts: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for f in as_list(raw.get("foreign_keys")):
            fk_parts[int(f["id"])].append(f)
        fks: list[ForeignKey] = []
        for fk_id, parts in sorted(fk_parts.items()):
            ordered = sorted(parts, key=lambda p: int(p["seq"]))
            parent = ordered[0]["table"]
            from_cols = [p["from"] for p in ordered]
            to_cols = [p["to"] for p in ordered]
            if any(t is None for t in to_cols):
                to_cols = list(pk_of.get(parent, []))
                if len(to_cols) != len(from_cols):
                    notes.append(f"foreign key {fk_id} references {parent} without a resolvable key")
                    continue
            fk_name, _, initially = parsed.fk_flags.get(tuple(c.lower() for c in from_cols), (None, False, False))
            fks.append(
                ForeignKey(
                    name=fk_name or f"fk_{name}_{fk_id}",
                    columns=from_cols,
                    ref_table=qualify(SQLITE_NAMESPACE, parent),
                    ref_columns=[str(c) for c in to_cols],
                    # every SQLite FK can be deferred to COMMIT with PRAGMA defer_foreign_keys (the loader does)
                    deferrable=True,
                    initially_deferred=initially,
                    on_delete=ordered[0].get("on_delete") or "NO ACTION",
                )
            )
        uniques: list[UniqueConstraint] = []
        for idx in sorted(as_list(raw.get("indexes")), key=lambda i: i["name"]):
            if not idx.get("unique") or idx.get("origin") == "pk":
                continue
            idx_cols = sorted(as_list(idx.get("columns")), key=lambda x: int(x["seqno"]))
            if idx.get("partial"):
                notes.append(f"partial unique index: {idx['name']}")
            elif any(int(x.get("cid", 0)) == _INDEX_COLUMN_EXPRESSION or x.get("name") is None for x in idx_cols):
                notes.append(f"expression unique index: {idx['name']}")
            else:
                uniques.append(UniqueConstraint(name=idx["name"], columns=[x["name"] for x in idx_cols]))
        scope = CheckScope(qname, by_name, Dialect.SQLITE)
        checks: list[CheckConstraint] = []
        for pos, (check_name, expression, column) in enumerate(parsed.checks, start=1):
            label = check_name or (f"{name}_{column}_check" if column else f"{name}_check_{pos}")
            checks.append(build_check_constraint(label, expression, scope))
        notes.extend(f"trigger: {t}" for t in sorted(trigger_names))
        return Table(
            name=qname,
            columns=columns,
            primary_key=primary_key,
            uniques=uniques,
            foreign_keys=sorted(fks, key=lambda f: f.name),
            checks=sorted(checks, key=lambda c: c.name),
            unsupported=sorted(notes),
        )

    # ------------------------------------------------------------------ rendering
    def table_ref(self, table_name: str) -> str:
        namespace, table = split_table_name(table_name)
        if namespace != SQLITE_NAMESPACE:
            raise ValidationFailedError("attached SQLite databases are not supported", details={"kind": "schema"})
        return quote_ident(table, Dialect.SQLITE)

    def literal(self, value: FixtureValue, ctx: ValueContext) -> str:
        if value is None:
            return "NULL"
        kind = ctx.column.type.kind
        if kind in (ColumnKind.SMALLINT, ColumnKind.INTEGER, ColumnKind.BIGINT):
            return as_int_text(value, ctx)
        if kind in (ColumnKind.NUMERIC, ColumnKind.REAL, ColumnKind.DOUBLE):
            return as_decimal_text(value, ctx, allow_special=False)
        if kind is ColumnKind.BOOLEAN:
            return "1" if as_bool(value, ctx) else "0"
        if kind is ColumnKind.DATE:
            parse_date(value, ctx)
            return self.string(str(value).strip())
        if kind in (ColumnKind.TIMESTAMP, ColumnKind.TIMESTAMPTZ):
            parse_datetime(value, ctx)
            return self.string(str(value).strip())
        if kind is ColumnKind.TIME:
            parse_time(value, ctx)
            return self.string(str(value).strip())
        if kind is ColumnKind.UUID:
            return self.string(as_uuid_text(value, ctx))
        if kind in (ColumnKind.JSON, ColumnKind.JSONB):
            return self.string(as_json_text(value, ctx))
        if kind is ColumnKind.BYTEA:
            return "X'" + as_bytes(value, ctx).hex() + "'"
        if kind is ColumnKind.ENUM:
            return self.string(check_enum(as_text(value, ctx), ctx))
        if kind is ColumnKind.OTHER and isinstance(value, int) and not isinstance(value, bool):
            return str(value)
        return self.string(as_text(value, ctx))

    @staticmethod
    def string(text: str) -> str:
        if "\x00" in text:
            return "CAST(X'" + text.encode("utf-8").hex() + "' AS TEXT)"
        return "'" + text.replace("'", "''") + "'"

    def _preamble(self, schema: DatasetSchema, plan: LoadPlan) -> list[str]:
        return ["PRAGMA foreign_keys = ON;"]

    def _after_begin(self, schema: DatasetSchema, plan: LoadPlan) -> list[str]:
        return ["PRAGMA defer_foreign_keys = ON;"]

    # ------------------------------------------------------------------ reset
    def reset_sql(self, schema_sql: str, *, drop_tables: list[str] | tuple[str, ...] = ()) -> str:
        """Drop the given tables (IR names or bare names), then apply the approved schema SQL.

        Prefer :func:`create_database` (a brand-new file) for a clean reset; this SQL form is for
        runners that can only execute scripts against an existing file.
        """
        lines = ["-- BugClone database reset (engine: sqlite)", "PRAGMA foreign_keys = OFF;"]
        for name in drop_tables:
            bare = split_table_name(name)[1] if "." in name else name
            lines.append(f"DROP TABLE IF EXISTS {quote_ident(bare, Dialect.SQLITE)};")
        lines.append(schema_sql.rstrip("\n"))
        lines.append("PRAGMA foreign_keys = ON;")
        return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------- file helpers
def _connect(path: Path, *, read_only: bool = False) -> sqlite3.Connection:
    if read_only:
        return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, isolation_level=None)
    return sqlite3.connect(path, isolation_level=None)


def introspect_file(path: Path) -> list[dict[str, Any]]:
    """Run the introspection query against a database file opened read-only."""
    conn = _connect(path, read_only=True)
    try:
        try:
            (doc,) = conn.execute(SQLITE_INTROSPECTION_QUERY).fetchone()
        except sqlite3.OperationalError as exc:
            raise BackendUnavailableError(
                "SQLite introspection needs the JSON functions and PRAGMA table-valued functions",
                details={"sqlite_version": sqlite3.sqlite_version, "remediation": "use SQLite 3.38 or newer"},
            ) from exc
    finally:
        conn.close()
    return [{INTROSPECTION_ALIAS: doc}]


def clone_database(source: Path, dest: Path) -> Path:
    """Consistent copy of ``source`` (opened read-only, WAL contents included) into a new ``dest`` file."""
    if dest.exists():
        raise ValidationFailedError("clone destination already exists", details={"kind": "file_exists"})
    src = _connect(source, read_only=True)
    dst = _connect(dest)
    try:
        src.backup(dst)
        dst.execute("PRAGMA journal_mode = DELETE")
    finally:
        dst.close()
        src.close()
    return dest


def checkpoint(path: Path) -> None:
    """Fold the WAL into the main file of a *clone* (never call this on an immutable source)."""
    conn = _connect(path)
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()


def create_database(path: Path, schema_sql: str) -> Path:
    """Create a brand-new database file from the approved schema SQL (the clean reset path)."""
    if path.exists():
        raise ValidationFailedError("database file already exists", details={"kind": "file_exists"})
    conn = _connect(path)
    try:
        conn.executescript(schema_sql)
    finally:
        conn.close()
    return path


def apply_script(path: Path, script: str) -> None:
    """Execute a rendered fixture / reset script and verify foreign keys and file integrity afterwards."""
    conn = _connect(path)
    try:
        try:
            conn.executescript(script)
        except sqlite3.DatabaseError:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        if violations:
            raise IntegrityError(
                "foreign key violations after load", details={"violations": len(violations), "kind": "fk_orphan"}
            )
        (status,) = conn.execute("PRAGMA integrity_check").fetchone()
        if status != "ok":
            raise IntegrityError("SQLite integrity check failed", details={"kind": "integrity"})
    finally:
        conn.close()
