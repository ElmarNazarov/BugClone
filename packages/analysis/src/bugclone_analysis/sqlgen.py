# SPDX-License-Identifier: Apache-2.0
"""Read-only SQL observations for data predicates (sum/count/column comparisons).

Every identifier comes from the parsed schema (never from report text) and is validated and quoted;
operators come from a closed map; only numeric/boolean literals are inlined. The generated text is
always one ``SELECT COUNT(*) AS violations ...`` statement that the oracle's SQL guard re-validates
before execution against the disposable sandbox database.
"""

# ruff: noqa: S608 - identifiers are schema-derived, validated and quoted; operators come from a closed map
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from bugclone_analysis.ddl import ColumnInfo, ForeignKeyInfo, SchemaInfo, TableInfo
from bugclone_analysis.predicates import (
    OP_SYMBOL,
    Aggregate,
    CmpOp,
    Comparison,
    FieldRef,
    LiteralValue,
    StatusRef,
    stem,
)

_SAFE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]{0,62}$")
_PREFERRED_AMOUNT_COLUMNS = ("amount", "line_total", "total", "subtotal", "value", "price", "quantity")


class UnsafeIdentifierError(ValueError):
    pass


def quote_ident(name: str) -> str:
    parts = name.split(".")
    for part in parts:
        if not _SAFE_IDENT_RE.match(part):
            raise UnsafeIdentifierError("identifier is not safe to render")
    return ".".join(f'"{p}"' for p in parts)


def _predicate_id(name: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "-", name.lower()).strip("-_")[:60]
    return slug if slug and slug[0].isalnum() else f"p-{slug}"[:60]


def _violation(left: str, op: CmpOp, right: str) -> str:
    if op == "eq":
        return f"{left} IS DISTINCT FROM {right}"
    if op == "ne":
        return f"{left} IS NOT DISTINCT FROM {right}"
    return f"NOT ({left} {OP_SYMBOL[op]} {right})"


@dataclass(slots=True)
class SqlBinding:
    name: str
    sql: str
    tables: list[str]
    description: str
    scoped_predicate: dict[str, Any] | None = None


@dataclass(slots=True)
class BindingProblem:
    field: str
    question: str
    reason: str
    candidates: list[str] = field(default_factory=list)


@dataclass(slots=True)
class _Col:
    table: TableInfo
    column: ColumnInfo


@dataclass(slots=True)
class _AggSource:
    table: TableInfo
    column: ColumnInfo | None


def _table_variants(hint: str) -> list[str]:
    h = hint.lower()
    variants = [h, f"{h}s", f"{h}es"]
    if h.endswith("ies"):
        variants.append(h[:-3] + "y")
    if h.endswith("s"):
        variants.append(h[:-1])
    if h.endswith("y"):
        variants.append(h[:-1] + "ies")
    return variants


def find_table(schema: SchemaInfo, hint: str) -> TableInfo | None:
    for variant in _table_variants(hint):
        table = schema.table(variant)
        if table is not None:
            return table
    return None


def resolve_column(ref: FieldRef, schema: SchemaInfo, prefer: list[TableInfo]) -> _Col | BindingProblem:
    column = ref.name.lower()
    if len(ref.parts) >= 2:
        table = find_table(schema, ref.parts[-2])
        if table is not None and column in table.columns:
            return _Col(table, table.columns[column])
    candidates = schema.tables_with_column(column)
    if not candidates:
        return BindingProblem(
            field=f"predicate.{ref.render()}",
            question=f"The schema has no column '{ref.render()}'. Which table.column does it refer to?",
            reason="identifier not found in schema",
        )
    if len(candidates) > 1:
        preferred = [t for t in candidates if any(t.name == p.name for p in prefer)]
        base_tables = [t for t in candidates if not t.is_view]
        if len(preferred) == 1:
            candidates = preferred
        elif len(base_tables) == 1:
            candidates = base_tables
    if len(candidates) > 1:
        names = sorted(f"{t.name}.{column}" for t in candidates)
        return BindingProblem(
            field=f"predicate.{ref.render()}",
            question=f"'{ref.render()}' exists in several tables ({', '.join(names)}). Which one is meant?",
            reason="ambiguous column",
            candidates=names,
        )
    return _Col(candidates[0], candidates[0].columns[column])


def _fk_columns(table: TableInfo) -> set[str]:
    return {c for fk in table.foreign_keys for c in fk.columns}


def resolve_aggregate(agg: Aggregate, schema: SchemaInfo, parent: TableInfo | None) -> _AggSource | BindingProblem:
    parts = agg.arg.parts
    table: TableInfo | None = None
    column: ColumnInfo | None = None
    if len(parts) >= 2:
        table = find_table(schema, parts[-2])
        if table is not None:
            column = table.columns.get(parts[-1].lower())
            if column is None:
                return BindingProblem(
                    field=f"predicate.{agg.render()}",
                    question=f"Table {table.name} has no column '{parts[-1]}'. Which column should be aggregated?",
                    reason="identifier not found in schema",
                    candidates=sorted(table.columns),
                )
    else:
        name = parts[0].lower()
        table = find_table(schema, name)
        if table is None and parent is not None:
            related = [child for child, _ in schema.children_of(parent) if stem(name) in stem(child.short_name)]
            if len(related) == 1:
                table = related[0]
        if table is None:
            suffixed = [t for t in schema.tables.values() if t.short_name.endswith(f"_{name}")]
            if len(suffixed) == 1:
                table = suffixed[0]
        if table is None:
            holders = schema.tables_with_column(name)
            if len(holders) == 1:
                table = holders[0]
                column = table.columns[name]
    if table is None:
        return BindingProblem(
            field=f"predicate.{agg.render()}",
            question=f"Which table does '{agg.arg.render()}' in '{agg.render()}' refer to?",
            reason="aggregate source not found in schema",
            candidates=sorted(t.name for t in schema.tables.values()),
        )
    if agg.fn == "count" or column is not None:
        return _AggSource(table, column)
    excluded = set(table.primary_key) | _fk_columns(table)
    numeric = [c for c in table.columns.values() if c.numeric and c.name not in excluded and c.name != "id"]
    if len(numeric) == 1:
        return _AggSource(table, numeric[0])
    preferred = [c for name in _PREFERRED_AMOUNT_COLUMNS for c in numeric if c.name == name]
    if preferred and len([c for c in numeric if c.name in _PREFERRED_AMOUNT_COLUMNS]) == 1:
        return _AggSource(table, preferred[0])
    return BindingProblem(
        field=f"predicate.{agg.render()}",
        question=(
            f"Which column of {table.name} should {agg.fn}() use? Write it as {agg.fn}({table.short_name}.<column>)."
        ),
        reason="aggregate column is ambiguous",
        candidates=sorted(f"{table.short_name}.{c.name}" for c in numeric),
    )


def _fk_between(child: TableInfo, parent: TableInfo, schema: SchemaInfo) -> ForeignKeyInfo | None:
    for fk in child.foreign_keys:
        ref = schema.table(fk.ref_table)
        if ref is not None and ref.name == parent.name and fk.ref_columns and len(fk.ref_columns) == len(fk.columns):
            return fk
    return None


def _agg_expr(source: _AggSource, fn: str, alias: str, where: str = "") -> str:
    table = quote_ident(source.table.name)
    if fn == "count":
        inner = "COUNT(*)"
    else:
        assert source.column is not None
        inner = f"{fn.upper()}({alias}.{quote_ident(source.column.name)})"
        if fn == "sum":
            inner = f"COALESCE({inner}, 0)"
    return f"(SELECT {inner} FROM {table} {alias}{where})"


def _literal(value: LiteralValue) -> str | None:
    if isinstance(value.value, bool):
        return "TRUE" if value.value else "FALSE"
    if isinstance(value.value, int | float):
        return repr(value.value)
    return None


def bind_sql(cmp: Comparison, schema: SchemaInfo, *, name: str) -> SqlBinding | BindingProblem:
    """Bind a data predicate to the schema and render a violation-count query."""
    if cmp.is_status:
        return BindingProblem(
            "predicate.status", "HTTP status predicates need an API operation.", "not a data predicate"
        )
    left, op, right = cmp.left, cmp.op, cmp.right
    if isinstance(left, LiteralValue) and not isinstance(right, LiteralValue):
        left, right, op = right, left, {"lt": "gt", "gt": "lt", "le": "ge", "ge": "le"}.get(op, op)  # type: ignore[assignment]
    description = f"rows violating '{cmp.render()}' (0 expected)"
    try:
        return _bind(left, op, right, schema, name=name, description=description)  # type: ignore[arg-type]
    except UnsafeIdentifierError:
        return BindingProblem(
            field="predicate",
            question="The schema uses identifiers BugClone cannot render safely; provide an approved SQL oracle.",
            reason="unsafe identifier",
        )


def _bind(
    left: FieldRef | Aggregate | LiteralValue | StatusRef,
    op: CmpOp,
    right: FieldRef | Aggregate | LiteralValue | StatusRef,
    schema: SchemaInfo,
    *,
    name: str,
    description: str,
) -> SqlBinding | BindingProblem:
    # ---- column <op> column
    if isinstance(left, FieldRef) and isinstance(right, FieldRef):
        lcol = resolve_column(left, schema, [])
        if isinstance(lcol, BindingProblem):
            return lcol
        rcol = resolve_column(right, schema, [lcol.table])
        if isinstance(rcol, BindingProblem):
            return rcol
        if lcol.table.name == rcol.table.name:
            t = lcol.table
            sql = f"SELECT COUNT(*) AS violations FROM {quote_ident(t.name)} t WHERE " + _violation(
                f"t.{quote_ident(lcol.column.name)}", op, f"t.{quote_ident(rcol.column.name)}"
            )
            predicate = {
                "id": _predicate_id(name),
                "scope_table": t.name,
                "quantifier": "forall",
                "predicate": {
                    "kind": "cmp",
                    "left": {"kind": "col", "table": t.name, "column": lcol.column.name},
                    "op": op,
                    "right": {"kind": "col", "table": t.name, "column": rcol.column.name},
                },
                "description": "pre-state invariant from the case expectation",
            }
            return SqlBinding(name, sql, [t.name], description, predicate)
        for child, parent, ccol, pcol, swap in (
            (lcol.table, rcol.table, lcol, rcol, False),
            (rcol.table, lcol.table, rcol, lcol, True),
        ):
            fk = _fk_between(child, parent, schema)
            if fk is None:
                continue
            join = " AND ".join(
                f"c.{quote_ident(a)} = p.{quote_ident(b)}" for a, b in zip(fk.columns, fk.ref_columns, strict=True)
            )
            c_expr = f"c.{quote_ident(ccol.column.name)}"
            p_expr = f"p.{quote_ident(pcol.column.name)}"
            lhs, rhs = (p_expr, c_expr) if swap else (c_expr, p_expr)
            sql = (
                f"SELECT COUNT(*) AS violations FROM {quote_ident(child.name)} c "
                f"JOIN {quote_ident(parent.name)} p ON {join} WHERE " + _violation(lhs, op, rhs)
            )
            return SqlBinding(name, sql, [parent.name, child.name], description)
        return BindingProblem(
            field="predicate",
            question=(
                f"'{left.render()}' ({lcol.table.name}) and '{right.render()}' ({rcol.table.name}) are not "
                "related by a foreign key. How should rows be matched?"
            ),
            reason="no relationship between tables",
        )
    # ---- column <op> literal
    if isinstance(left, FieldRef) and isinstance(right, LiteralValue):
        col = resolve_column(left, schema, [])
        if isinstance(col, BindingProblem):
            return col
        literal = _literal(right)
        if literal is None:
            return BindingProblem(
                field="predicate",
                question="Only numeric or boolean literals can be checked in SQL; restate the expected value.",
                reason="unsupported literal",
            )
        sql = f"SELECT COUNT(*) AS violations FROM {quote_ident(col.table.name)} t WHERE " + _violation(
            f"t.{quote_ident(col.column.name)}", op, literal
        )
        return SqlBinding(name, sql, [col.table.name], description)
    # ---- column <op> aggregate over a child table (per parent row)
    if (isinstance(left, FieldRef) and isinstance(right, Aggregate)) or (
        isinstance(left, Aggregate) and isinstance(right, FieldRef)
    ):
        field_ref = left if isinstance(left, FieldRef) else right
        agg = right if isinstance(right, Aggregate) else left
        assert isinstance(field_ref, FieldRef) and isinstance(agg, Aggregate)
        col = resolve_column(field_ref, schema, [])
        if isinstance(col, BindingProblem):
            return col
        source = resolve_aggregate(agg, schema, col.table)
        if isinstance(source, BindingProblem):
            return source
        fk = _fk_between(source.table, col.table, schema)
        if fk is None and col.table.is_view:
            # A report view row compared with the aggregate over the source table. When the view exposes the
            # source's grouping FK column (customer_revenue.customer_id ~ orders.customer_id) rows are
            # correlated on it; otherwise every view row is compared with the global aggregate.
            shared = next(
                (
                    f.columns[0]
                    for f in source.table.foreign_keys
                    if len(f.columns) == 1 and f.columns[0] in col.table.columns
                ),
                None,
            )
            where = f" WHERE c.{quote_ident(shared)} = p.{quote_ident(shared)}" if shared else ""
            agg_sql = _agg_expr(source, agg.fn, "c", where)
            col_sql = f"p.{quote_ident(col.column.name)}"
            lhs, rhs = (col_sql, agg_sql) if isinstance(left, FieldRef) else (agg_sql, col_sql)
            sql = f"SELECT COUNT(*) AS violations FROM {quote_ident(col.table.name)} p WHERE " + _violation(
                lhs, op, rhs
            )
            return SqlBinding(name, sql, [source.table.name, col.table.name], description)
        if fk is None:
            return BindingProblem(
                field="predicate",
                question=(
                    f"{source.table.name} is not linked to {col.table.name} by a foreign key; how are "
                    f"'{agg.render()}' rows related to each {col.table.short_name}?"
                ),
                reason="aggregate source not related",
            )
        where = " WHERE " + " AND ".join(
            f"c.{quote_ident(a)} = p.{quote_ident(b)}" for a, b in zip(fk.columns, fk.ref_columns, strict=True)
        )
        agg_sql = _agg_expr(source, agg.fn, "c", where)
        col_sql = f"p.{quote_ident(col.column.name)}"
        lhs, rhs = (col_sql, agg_sql) if isinstance(left, FieldRef) else (agg_sql, col_sql)
        sql = f"SELECT COUNT(*) AS violations FROM {quote_ident(col.table.name)} p WHERE " + _violation(lhs, op, rhs)
        predicate: dict[str, Any] | None = None
        if agg.fn in ("sum", "count", "min", "max") and len(fk.columns) == 1:
            col_expr = {"kind": "col", "table": col.table.name, "column": col.column.name}
            agg_expr = {
                "kind": "agg",
                "fn": agg.fn,
                "table": source.table.name,
                "column": source.column.name if source.column is not None else None,
                "via_fk": fk.columns[0],
            }
            first, second = (col_expr, agg_expr) if isinstance(left, FieldRef) else (agg_expr, col_expr)
            predicate = {
                "id": _predicate_id(name),
                "scope_table": col.table.name,
                "quantifier": "forall",
                "predicate": {"kind": "cmp", "left": first, "op": op, "right": second},
                "description": "pre-state invariant from the case expectation",
            }
        return SqlBinding(name, sql, [col.table.name, source.table.name], description, predicate)
    # ---- aggregate <op> aggregate | literal (global scalar)
    if isinstance(left, Aggregate) and isinstance(right, Aggregate | LiteralValue):
        lsource = resolve_aggregate(left, schema, None)
        if isinstance(lsource, BindingProblem):
            return lsource
        tables = [lsource.table.name]
        lhs = _agg_expr(lsource, left.fn, "a")
        if isinstance(right, Aggregate):
            rsource = resolve_aggregate(right, schema, None)
            if isinstance(rsource, BindingProblem):
                return rsource
            tables.append(rsource.table.name)
            rhs = _agg_expr(rsource, right.fn, "b")
        else:
            literal = _literal(right)
            if literal is None:
                return BindingProblem("predicate", "Restate the expected value as a number.", "unsupported literal")
            rhs = literal
        sql = f"SELECT COUNT(*) AS violations FROM (SELECT {lhs} AS lhs, {rhs} AS rhs) v WHERE " + _violation(
            "v.lhs", op, "v.rhs"
        )
        return SqlBinding(name, sql, tables, description)
    return BindingProblem(
        field="predicate",
        question="This predicate cannot be checked against the database; restate it as column/aggregate comparisons.",
        reason="unsupported predicate shape",
    )
