# SPDX-License-Identifier: Apache-2.0
"""Minimal, read-only SQL DDL reader (PostgreSQL-flavoured) for planning.

It extracts tables, views, columns, primary keys and foreign keys from ``schema.sql`` so that the
planner can bind predicate identifiers to *existing* columns. It never executes SQL. Unsupported
statements are ignored; the authoritative introspection lives in ``bugclone_datastores``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_IDENT = r'(?:"[^"]+"|[A-Za-z_][A-Za-z0-9_$]*)'
_QNAME = rf"{_IDENT}(?:\s*\.\s*{_IDENT})?"
_CREATE_TABLE_RE = re.compile(
    rf"^\s*CREATE\s+(?:(?:GLOBAL|LOCAL)\s+)?(?:UNLOGGED\s+|TEMP(?:ORARY)?\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?"
    rf"(?P<name>{_QNAME})\s*\(",
    re.IGNORECASE | re.DOTALL,
)
_CREATE_VIEW_RE = re.compile(
    rf"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?(?:TEMP(?:ORARY)?\s+)?(?:MATERIALIZED\s+)?VIEW\s+(?:IF\s+NOT\s+EXISTS\s+)?"
    rf"(?P<name>{_QNAME})(?:\s*\((?P<cols>[^)]*)\))?\s+AS\s+(?P<body>.*)$",
    re.IGNORECASE | re.DOTALL,
)
_ALTER_FK_RE = re.compile(
    rf"^\s*ALTER\s+TABLE\s+(?:ONLY\s+)?(?:IF\s+EXISTS\s+)?(?P<name>{_QNAME})\s+ADD\s+(?:CONSTRAINT\s+{_IDENT}\s+)?"
    rf"FOREIGN\s+KEY\s*\((?P<cols>[^)]*)\)\s*REFERENCES\s+(?P<ref>{_QNAME})\s*(?:\((?P<refcols>[^)]*)\))?",
    re.IGNORECASE | re.DOTALL,
)
_ALTER_PK_RE = re.compile(
    rf"^\s*ALTER\s+TABLE\s+(?:ONLY\s+)?(?:IF\s+EXISTS\s+)?(?P<name>{_QNAME})\s+ADD\s+(?:CONSTRAINT\s+{_IDENT}\s+)?"
    rf"PRIMARY\s+KEY\s*\((?P<cols>[^)]*)\)",
    re.IGNORECASE | re.DOTALL,
)
_NUMERIC_TYPES = (
    "int",
    "serial",
    "numeric",
    "decimal",
    "real",
    "double",
    "float",
    "money",
    "smallint",
    "bigint",
)
_COLUMN_KEYWORDS = frozenset(
    {"not", "null", "default", "primary", "references", "unique", "check", "constraint", "generated", "collate"}
)
_CONSTRAINT_STARTS = ("constraint", "primary", "foreign", "unique", "check", "exclude", "like")


def _unquote(name: str) -> str:
    name = name.strip()
    if name.startswith('"') and name.endswith('"'):
        return name[1:-1]
    return name.lower()


def _qualified(raw: str) -> str:
    parts = [_unquote(p) for p in re.split(r"\s*\.\s*(?=(?:\"|[A-Za-z_]))", raw.strip())]
    return ".".join(parts)


def _split_top_level(body: str, sep: str = ",") -> list[str]:
    parts: list[str] = []
    depth = 0
    current: list[str] = []
    quote: str | None = None
    for ch in body:
        if quote:
            current.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == sep and depth == 0:
            parts.append("".join(current).strip())
            current = []
            continue
        current.append(ch)
    if "".join(current).strip():
        parts.append("".join(current).strip())
    return parts


def _strip_comments(sql: str) -> str:
    out: list[str] = []
    i = 0
    quote: str | None = None
    while i < len(sql):
        ch = sql[i]
        if quote:
            out.append(ch)
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            out.append(ch)
            i += 1
        elif sql.startswith("--", i):
            end = sql.find("\n", i)
            i = len(sql) if end < 0 else end
        elif sql.startswith("/*", i):
            end = sql.find("*/", i + 2)
            i = len(sql) if end < 0 else end + 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _matching_paren(text: str, open_index: int) -> int:
    depth = 0
    quote: str | None = None
    for i in range(open_index, len(text)):
        ch = text[i]
        if quote:
            if ch == quote:
                quote = None
            continue
        if ch in ("'", '"'):
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
    return -1


def _ident_list(raw: str) -> list[str]:
    return [_unquote(c) for c in raw.split(",") if c.strip()]


@dataclass(slots=True)
class ColumnInfo:
    name: str
    type: str

    @property
    def numeric(self) -> bool:
        lowered = self.type.lower()
        return any(lowered.startswith(t) or f" {t}" in lowered for t in _NUMERIC_TYPES)


@dataclass(slots=True)
class ForeignKeyInfo:
    columns: list[str]
    ref_table: str
    ref_columns: list[str]


@dataclass(slots=True)
class TableInfo:
    name: str  # possibly schema-qualified, lower-case unless quoted
    columns: dict[str, ColumnInfo] = field(default_factory=dict)
    primary_key: list[str] = field(default_factory=list)
    foreign_keys: list[ForeignKeyInfo] = field(default_factory=list)
    is_view: bool = False

    @property
    def short_name(self) -> str:
        return self.name.split(".")[-1]


@dataclass(slots=True)
class SchemaInfo:
    tables: dict[str, TableInfo] = field(default_factory=dict)
    ignored_statements: int = 0

    def table(self, name: str) -> TableInfo | None:
        if name in self.tables:
            return self.tables[name]
        key = name.lower()
        if key in self.tables:
            return self.tables[key]
        matches = [t for t in self.tables.values() if t.short_name == key]
        return matches[0] if len(matches) == 1 else None

    def tables_with_column(self, column: str) -> list[TableInfo]:
        return [t for t in self.tables.values() if column.lower() in t.columns]

    def children_of(self, parent: TableInfo) -> list[tuple[TableInfo, ForeignKeyInfo]]:
        out: list[tuple[TableInfo, ForeignKeyInfo]] = []
        for table in self.tables.values():
            for fk in table.foreign_keys:
                ref = self.table(fk.ref_table)
                if ref is not None and ref.name == parent.name:
                    out.append((table, fk))
        return out

    def summary(self, limit: int = 40) -> list[dict[str, object]]:
        return [
            {
                "table": t.name,
                "view": t.is_view,
                "columns": sorted(t.columns)[:40],
                "foreign_keys": [f"{','.join(fk.columns)}->{fk.ref_table}" for fk in t.foreign_keys][:10],
            }
            for t in list(self.tables.values())[:limit]
        ]


def parse_ddl(sql: str) -> SchemaInfo:
    info = SchemaInfo()
    for statement in _split_top_level(_strip_comments(sql), ";"):
        if not statement:
            continue
        table_match = _CREATE_TABLE_RE.match(statement)
        if table_match:
            _parse_table(info, statement, table_match)
            continue
        view_match = _CREATE_VIEW_RE.match(statement)
        if view_match:
            _parse_view(info, view_match)
            continue
        fk_match = _ALTER_FK_RE.match(statement)
        if fk_match:
            table = info.table(_qualified(fk_match.group("name")))
            if table is not None:
                ref = _qualified(fk_match.group("ref"))
                ref_table = info.table(ref)
                ref_cols = _ident_list(fk_match.group("refcols") or "") or (ref_table.primary_key if ref_table else [])
                table.foreign_keys.append(ForeignKeyInfo(_ident_list(fk_match.group("cols")), ref, ref_cols))
            continue
        pk_match = _ALTER_PK_RE.match(statement)
        if pk_match:
            table = info.table(_qualified(pk_match.group("name")))
            if table is not None:
                table.primary_key = _ident_list(pk_match.group("cols"))
            continue
        info.ignored_statements += 1
    # Resolve FK target columns that defaulted to an unknown primary key.
    for table in info.tables.values():
        for fk in table.foreign_keys:
            if not fk.ref_columns:
                ref = info.table(fk.ref_table)
                if ref is not None:
                    fk.ref_columns = list(ref.primary_key)
    return info


def _parse_table(info: SchemaInfo, statement: str, match: re.Match[str]) -> None:
    name = _qualified(match.group("name"))
    open_index = match.end() - 1
    close_index = _matching_paren(statement, open_index)
    if close_index < 0:
        info.ignored_statements += 1
        return
    table = TableInfo(name=name)
    for item in _split_top_level(statement[open_index + 1 : close_index]):
        lowered = item.lower()
        if lowered.startswith(_CONSTRAINT_STARTS):
            pk = re.search(r"primary\s+key\s*\(([^)]*)\)", item, re.IGNORECASE)
            if pk:
                table.primary_key = _ident_list(pk.group(1))
            fk = re.search(
                rf"foreign\s+key\s*\(([^)]*)\)\s*references\s+({_QNAME})\s*(?:\(([^)]*)\))?", item, re.IGNORECASE
            )
            if fk:
                table.foreign_keys.append(
                    ForeignKeyInfo(_ident_list(fk.group(1)), _qualified(fk.group(2)), _ident_list(fk.group(3) or ""))
                )
            continue
        col_match = re.match(rf"({_IDENT})\s+(.*)$", item, re.DOTALL)
        if not col_match:
            continue
        col_name = _unquote(col_match.group(1))
        rest = col_match.group(2)
        type_tokens: list[str] = []
        for token in rest.split():
            if token.lower() in _COLUMN_KEYWORDS:
                break
            type_tokens.append(token)
        col_type = " ".join(type_tokens).lower()
        table.columns[col_name] = ColumnInfo(name=col_name, type=col_type)
        if re.search(r"\bprimary\s+key\b", rest, re.IGNORECASE):
            table.primary_key = [col_name]
        ref = re.search(rf"\breferences\s+({_QNAME})\s*(?:\(([^)]*)\))?", rest, re.IGNORECASE)
        if ref:
            table.foreign_keys.append(
                ForeignKeyInfo([col_name], _qualified(ref.group(1)), _ident_list(ref.group(2) or ""))
            )
    info.tables[name] = table


def _parse_view(info: SchemaInfo, match: re.Match[str]) -> None:
    name = _qualified(match.group("name"))
    view = TableInfo(name=name, is_view=True)
    explicit = _ident_list(match.group("cols") or "")
    if explicit:
        for col in explicit:
            view.columns[col] = ColumnInfo(name=col, type="unknown")
        info.tables[name] = view
        return
    body = match.group("body")
    select = re.search(r"\bselect\b(?:\s+distinct\b)?", body, re.IGNORECASE)
    if not select:
        info.ignored_statements += 1
        return
    rest = body[select.end() :]
    # Find the top-level FROM.
    depth = 0
    end = len(rest)
    for found in re.finditer(r"\(|\)|\bfrom\b", rest, re.IGNORECASE):
        token = found.group(0).lower()
        if token == "(":
            depth += 1
        elif token == ")":
            depth -= 1
        elif depth == 0:
            end = found.start()
            break
    for expr in _split_top_level(rest[:end]):
        alias = re.search(rf"\bas\s+({_IDENT})\s*$", expr, re.IGNORECASE)
        if alias:
            col = _unquote(alias.group(1))
        else:
            simple = re.match(rf"^(?:{_IDENT}\s*\.\s*)?({_IDENT})$", expr.strip())
            if not simple:
                continue
            col = _unquote(simple.group(1))
        view.columns[col] = ColumnInfo(name=col, type=_guess_expr_type(expr))
    info.tables[name] = view


def _guess_expr_type(expr: str) -> str:
    lowered = expr.lower()
    if re.search(r"\b(sum|count|avg|min|max)\s*\(", lowered) or "::numeric" in lowered or "::int" in lowered:
        return "numeric"
    return "unknown"
