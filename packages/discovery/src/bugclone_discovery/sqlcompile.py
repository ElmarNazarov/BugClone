# SPDX-License-Identifier: Apache-2.0
"""Compile typed store predicates (ScopedPredicate DSL) into read-only violation-count SELECTs.

Every statement produced here is a single SELECT over quoted identifiers with literal values rendered
from the typed AST (never from free text) and is re-validated by ``bugclone_oracle.validate_select``.
The result row is always ``{"violations": <int>}`` so callers compare counts, never row values.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

from bugclone_domain.errors import UnsupportedError
from bugclone_domain.models.dataset import (
    AggExpr,
    ArithExpr,
    BoolPred,
    CmpPred,
    ColExpr,
    DatasetSchema,
    DateRangePred,
    InPred,
    LenExpr,
    LitExpr,
    NullPred,
    RegexPred,
    ScopedPredicate,
    TransitionPred,
    UniquePred,
)
from bugclone_oracle import validate_select

MAX_SQL_LEN = 4000
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
_CMP = {"eq": "=", "ne": "<>", "lt": "<", "le": "<=", "gt": ">", "ge": ">="}
_ARITH = {"add": "+", "sub": "-", "mul": "*"}


def quote_ident(name: str) -> str:
    if not _IDENT.match(name):
        raise UnsupportedError("identifier is not a plain SQL name", details={"identifier": name[:64]})
    return f'"{name}"'


def quote_table(name: str) -> str:
    parts = name.split(".")
    if not 1 <= len(parts) <= 2:
        raise UnsupportedError("table name must be 'schema.table' or 'table'", details={"table": name[:128]})
    return ".".join(quote_ident(p) for p in parts)


def literal(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float | Decimal):
        text = format(value, "f") if isinstance(value, Decimal) else repr(value)
        if not re.fullmatch(r"-?\d+(\.\d+)?", text):
            raise UnsupportedError("non-finite numeric literal")
        return text
    if isinstance(value, str):
        if len(value) > 200 or "\x00" in value:
            raise UnsupportedError("string literal too long for a store probe")
        return "'" + value.replace("'", "''") + "'"
    raise UnsupportedError("unsupported literal type", details={"type": type(value).__name__})


class _Compiler:
    def __init__(self, scope_table: str, schema: DatasetSchema | None) -> None:
        self.scope = scope_table
        self.schema = schema

    def expr(self, node: Any) -> str:
        if isinstance(node, ColExpr):
            if node.table != self.scope:
                raise UnsupportedError(
                    "store probes compare columns of the scope table only",
                    details={"table": node.table[:128], "scope": self.scope[:128]},
                )
            return f"s.{quote_ident(node.column)}"
        if isinstance(node, LitExpr):
            return literal(node.value)
        if isinstance(node, ArithExpr):
            return f"({self.expr(node.left)} {_ARITH[node.op]} {self.expr(node.right)})"
        if isinstance(node, LenExpr):
            return f"length({self.expr(node.arg)})"
        if isinstance(node, AggExpr):
            return self._aggregate(node)
        raise UnsupportedError("unsupported expression in store predicate")

    def _aggregate(self, node: AggExpr) -> str:
        if self.schema is None:
            raise UnsupportedError("aggregate predicates need the dataset schema")
        try:
            child = self.schema.table(node.table)
        except Exception:
            raise UnsupportedError("aggregate table not in the dataset schema") from None
        fk = next((f for f in child.foreign_keys if f.name == node.via_fk), None)
        if fk is None or fk.ref_table != self.scope or len(fk.columns) != len(fk.ref_columns):
            raise UnsupportedError("aggregate foreign key does not reference the scope table")
        join = " AND ".join(
            f"c.{quote_ident(col)} = s.{quote_ident(ref)}" for col, ref in zip(fk.columns, fk.ref_columns, strict=True)
        )
        target = "*" if node.fn == "count" or node.column is None else f"c.{quote_ident(node.column)}"
        inner = f"{node.fn}({target})"
        if node.fn in ("sum", "count"):
            inner = f"coalesce({inner}, 0)"
        return f"(SELECT {inner} FROM {quote_table(node.table)} c WHERE {join})"  # noqa: S608 - quoted identifiers, typed literals, validate_select gate

    def pred(self, node: Any) -> str:
        if isinstance(node, CmpPred):
            return f"({self.expr(node.left)} {_CMP[node.op]} {self.expr(node.right)})"
        if isinstance(node, InPred):
            values = ", ".join(literal(v) for v in node.values)
            return f"({self.expr(node.expr)} IN ({values}))"
        if isinstance(node, NullPred):
            suffix = "IS NULL" if node.kind == "is_null" else "IS NOT NULL"
            return f"({self.expr(node.expr)} {suffix})"
        if isinstance(node, RegexPred):
            return f"({self.expr(node.expr)} ~ {literal(node.pattern)})"
        if isinstance(node, DateRangePred):
            parts = []
            if node.min is not None:
                parts.append(f"{self.expr(node.expr)} >= {literal(node.min)}")
            if node.max is not None:
                parts.append(f"{self.expr(node.expr)} <= {literal(node.max)}")
            return "(" + (" AND ".join(parts) or "TRUE") + ")"
        if isinstance(node, BoolPred):
            if node.kind == "not":
                return f"(NOT {self.pred(node.args[0])})"
            joiner = " AND " if node.kind == "and" else " OR "
            return "(" + joiner.join(self.pred(a) for a in node.args) + ")"
        if isinstance(node, UniquePred):
            raise UnsupportedError("unique predicates are only supported at the top level")
        if isinstance(node, TransitionPred):
            raise UnsupportedError("transition predicates need event history, not a store snapshot")
        raise UnsupportedError("unsupported predicate kind")


def _first_table(node: Any) -> str | None:
    if isinstance(node, ColExpr):
        return node.table
    if isinstance(node, UniquePred | TransitionPred):
        return node.table
    for attr in ("left", "right", "expr", "arg"):
        child = getattr(node, attr, None)
        if child is not None and (found := _first_table(child)):
            return found
    for child in getattr(node, "args", []) or []:
        if found := _first_table(child):
            return found
    return None


def violation_query(scoped: ScopedPredicate, schema: DatasetSchema | None = None) -> str:
    """``SELECT ... AS violations`` counting rows that break the rule (0 means the rule holds)."""
    node = scoped.predicate
    if isinstance(node, UniquePred):
        if scoped.negate:
            raise UnsupportedError("negated unique predicates are not store invariants")
        cols = ", ".join(quote_ident(c) for c in node.columns)
        not_null = " AND ".join(f"{quote_ident(c)} IS NOT NULL" for c in node.columns)
        sql = (
            f"SELECT count(*) AS violations FROM (SELECT {cols} FROM {quote_table(node.table)} "  # noqa: S608 - quoted identifiers, typed literals, validate_select gate
            f"WHERE {not_null} GROUP BY {cols} HAVING count(*) > 1) d"
        )
        return validate_select(sql)
    scope = scoped.scope_table or _first_table(node)
    if not scope:
        raise UnsupportedError("store predicate has no scope table")
    body = _Compiler(scope, schema).pred(node)
    table = quote_table(scope)
    if scoped.quantifier == "forall":
        condition = f"coalesce({body}, FALSE)" if scoped.negate else f"NOT coalesce({body}, TRUE)"
        sql = f"SELECT count(*) AS violations FROM {table} s WHERE {condition}"  # noqa: S608 - quoted identifiers, typed literals, validate_select gate
    else:
        condition = f"NOT coalesce({body}, TRUE)" if scoped.negate else f"coalesce({body}, FALSE)"
        sql = f"SELECT CASE WHEN count(*) = 0 THEN 1 ELSE 0 END AS violations FROM {table} s WHERE {condition}"  # noqa: S608 - quoted identifiers, typed literals, validate_select gate
    if len(sql) > MAX_SQL_LEN:
        raise UnsupportedError("store predicate compiles to an overlong query")
    return validate_select(sql)


def snapshot_query(tables: Mapping[str, Sequence[str]]) -> tuple[str, dict[str, str]] | None:
    """One read-only SELECT summarising store state: row count and numeric sums per table.

    Returns the SQL and a mapping ``column alias -> "table:count"|"table.column:sum"``; aliases keep the
    statement short and identifier-safe. Returns None when there is nothing to summarise.
    """
    parts: list[str] = []
    labels: dict[str, str] = {}
    length = len("SELECT ")
    for table in sorted(tables):
        candidates = [(f"(SELECT count(*) FROM {quote_table(table)})", f"{table}:count")]  # noqa: S608 - quoted identifiers, typed literals, validate_select gate
        candidates += [
            (f"(SELECT coalesce(sum({quote_ident(col)}), 0) FROM {quote_table(table)})", f"{table}.{col}:sum")  # noqa: S608 - quoted identifiers, typed literals, validate_select gate
            for col in sorted(tables[table])
        ]
        for expression, label in candidates:
            alias = f"v{len(parts)}"
            piece = f"{expression} AS {alias}"
            if length + len(piece) + 2 > MAX_SQL_LEN:
                break
            parts.append(piece)
            labels[alias] = label
            length += len(piece) + 2
    if not parts:
        return None
    return validate_select("SELECT " + ", ".join(parts)), labels
