# SPDX-License-Identifier: Apache-2.0
"""CHECK constraint text -> typed predicate DSL (``bugclone_domain.models.dataset``), and back.

Only a closed, value-preserving subset is translated (comparisons, arithmetic ``+ - *``, character
length, ``IN`` / ``= ANY(ARRAY[..])``, ``BETWEEN``, ``IS [NOT] NULL``, ``IS [NOT] TRUE/FALSE``,
PostgreSQL ``~`` / ``LIKE`` (case-sensitive), MySQL ``regexp_like(x, p, 'c')``, SQLite ``GLOB``,
``AND`` / ``OR`` / ``NOT``). Everything else - function calls, case-insensitive matching, casts that
change the value domain, non-deterministic expressions - is returned as *unsupported* and the raw
text is kept, never silently dropped (§19.4: unsupported constraints stay opaque).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from bugclone_datastores.naming import quote_ident
from bugclone_datastores.sqlexpr import (
    ArrayLit,
    Between,
    Binary,
    BoolOp,
    Cast,
    ColumnRef,
    Dialect,
    Func,
    InList,
    IsBool,
    IsNull,
    Lit,
    Match,
    Node,
    Not,
    Quantified,
    SqlParseError,
    Unary,
    parse_expression,
)
from bugclone_domain.models.dataset import (
    ArithExpr,
    BoolPred,
    CheckConstraint,
    CmpPred,
    ColExpr,
    Column,
    ColumnKind,
    DateRangePred,
    Expr,
    InPred,
    LenExpr,
    LitExpr,
    NullPred,
    Predicate,
    RegexPred,
)

Family = Literal["text", "int", "num", "bool", "date", "timestamp", "time", "other"]

TEXT_KINDS = frozenset({ColumnKind.TEXT, ColumnKind.VARCHAR, ColumnKind.CHAR, ColumnKind.ENUM, ColumnKind.UUID})
INT_KINDS = frozenset({ColumnKind.SMALLINT, ColumnKind.INTEGER, ColumnKind.BIGINT})
NUM_KINDS = INT_KINDS | {ColumnKind.NUMERIC, ColumnKind.REAL, ColumnKind.DOUBLE}

_TEXT_TYPES = frozenset(
    {"text", "varchar", "character varying", "char", "character", "bpchar", "name", "citext", "nchar", "nvarchar"}
)
_INT_TYPES = frozenset(
    {"smallint", "int2", "integer", "int", "int4", "bigint", "int8", "signed", "signed integer", "tinyint", "mediumint"}
)
_NUM_TYPES = _INT_TYPES | {"numeric", "decimal", "real", "float4", "float8", "double precision", "float", "double"}
_DATE_TYPES = frozenset({"date"})
_TS_TYPES = frozenset(
    {"timestamp", "timestamp without time zone", "timestamptz", "timestamp with time zone", "datetime"}
)
_TIME_TYPES = frozenset({"time", "time without time zone", "time with time zone", "timetz"})
_BOOL_TYPES = frozenset({"boolean", "bool"})

_REGEX_META = set("\\.^$|?*+()[]{}")
MAX_PATTERN_LENGTH = 128
_DECIMAL_RE = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")


class UnsupportedExpression(Exception):
    """The expression is outside the translatable subset."""


def kind_family(kind: ColumnKind) -> Family:
    if kind in TEXT_KINDS:
        return "text"
    if kind in INT_KINDS:
        return "int"
    if kind in NUM_KINDS:
        return "num"
    if kind is ColumnKind.BOOLEAN:
        return "bool"
    if kind is ColumnKind.DATE:
        return "date"
    if kind in (ColumnKind.TIMESTAMP, ColumnKind.TIMESTAMPTZ):
        return "timestamp"
    if kind is ColumnKind.TIME:
        return "time"
    return "other"


def type_family(type_name: str) -> Family:
    base = re.sub(r"\(.*?\)", "", type_name).strip().lower()
    if base.endswith("[]"):
        return "other"
    base = base.split(".")[-1].strip('"')
    if base in _TEXT_TYPES:
        return "text"
    if base in _INT_TYPES or base in ("unsigned", "unsigned integer"):
        return "int"
    if base in _NUM_TYPES:
        return "num"
    if base in _BOOL_TYPES:
        return "bool"
    if base in _DATE_TYPES:
        return "date"
    if base in _TS_TYPES:
        return "timestamp"
    if base in _TIME_TYPES:
        return "time"
    return "other"


@dataclass(frozen=True)
class CheckScope:
    """Resolution context for one table's CHECK expressions."""

    table: str
    columns: Mapping[str, Column]
    dialect: Dialect
    value_column: str | None = None
    _lower: dict[str, str] = field(default_factory=dict, compare=False, repr=False)

    def __post_init__(self) -> None:
        for name in self.columns:
            self._lower.setdefault(name.lower(), name)

    def resolve(self, ref: ColumnRef) -> Column:
        name = ref.name
        if self.value_column is not None and len(ref.parts) == 1 and name.lower() == "value" and not ref.quoted:
            return self.columns[self.value_column]
        if len(ref.parts) > 1:
            qualifier = ref.parts[-2]
            short_table = self.table.split(".", 1)[-1]
            if qualifier.lower() != short_table.lower():
                raise UnsupportedExpression("column qualified by another table")
        if self.dialect is Dialect.POSTGRES:
            col = self.columns.get(name)
            if col is not None:
                return col
            raise UnsupportedExpression("unknown column")
        exact = self._lower.get(name.lower())
        if exact is None:
            raise UnsupportedExpression("unknown column")
        return self.columns[exact]


# ------------------------------------------------------------------------------------- SQL -> DSL
def parse_check_predicate(expression: str, scope: CheckScope) -> Predicate | None:
    """Translate CHECK expression text into a predicate, or ``None`` when unsupported."""
    try:
        node = parse_expression(expression, scope.dialect)
        return _predicate(node, scope)
    except (SqlParseError, UnsupportedExpression, RecursionError):
        return None


def build_check_constraint(name: str, expression: str, scope: CheckScope) -> CheckConstraint:
    expression = expression.strip()
    predicate = parse_check_predicate(expression, scope)
    return CheckConstraint(name=name, expression=expression, predicate=predicate, supported=predicate is not None)


_CMP_OPS: dict[str, Literal["eq", "ne", "lt", "le", "gt", "ge"]] = {
    "=": "eq",
    "==": "eq",
    "<>": "ne",
    "!=": "ne",
    "<": "lt",
    "<=": "le",
    ">": "gt",
    ">=": "ge",
}


def _predicate(node: Node, scope: CheckScope) -> Predicate:
    if isinstance(node, BoolOp):
        args: list[Predicate] = []
        for arg in node.args:
            sub = _predicate(arg, scope)
            if isinstance(sub, BoolPred) and sub.kind == node.op:
                args.extend(sub.args)
            else:
                args.append(sub)
        return BoolPred(kind=node.op, args=args)
    if isinstance(node, Not):
        return BoolPred(kind="not", args=[_predicate(node.operand, scope)])
    if isinstance(node, Binary) and node.op in _CMP_OPS:
        left, _ = _expr(node.left, scope)
        right, _ = _expr(node.right, scope)
        return CmpPred(left=left, op=_CMP_OPS[node.op], right=right)
    if isinstance(node, InList):
        expr, _ = _expr(node.expr, scope)
        values = [_literal_value(item, scope) for item in node.items]
        pred: Predicate = InPred(expr=expr, values=values)
        return BoolPred(kind="not", args=[pred]) if node.negated else pred
    if isinstance(node, Quantified):
        return _quantified(node, scope)
    if isinstance(node, Between):
        if node.symmetric:
            raise UnsupportedExpression("BETWEEN SYMMETRIC")
        expr, _ = _expr(node.expr, scope)
        low, _ = _expr(node.low, scope)
        high, _ = _expr(node.high, scope)
        rng = BoolPred(
            kind="and",
            args=[CmpPred(left=expr, op="ge", right=low), CmpPred(left=expr, op="le", right=high)],
        )
        return BoolPred(kind="not", args=[rng]) if node.negated else rng
    if isinstance(node, IsNull):
        expr, _ = _expr(node.expr, scope)
        return NullPred(kind="not_null" if node.negated else "is_null", expr=expr)
    if isinstance(node, IsBool):
        expr, family = _expr(node.expr, scope)
        if family != "bool":
            raise UnsupportedExpression("IS TRUE/FALSE on non-boolean")
        target = CmpPred(left=expr, op="eq", right=LitExpr(value=node.value))
        if not node.negated:
            # x IS TRUE  <=>  x IS NOT NULL AND x = TRUE  (NULL fails the CHECK)
            return BoolPred(kind="and", args=[NullPred(kind="not_null", expr=expr), target])
        # x IS NOT TRUE  <=>  x IS NULL OR x <> TRUE
        return BoolPred(kind="or", args=[NullPred(kind="is_null", expr=expr), BoolPred(kind="not", args=[target])])
    if isinstance(node, Match):
        return _match(node, scope)
    if isinstance(node, ColumnRef):
        expr, family = _expr(node, scope)
        if family != "bool":
            raise UnsupportedExpression("bare non-boolean column")
        return CmpPred(left=expr, op="eq", right=LitExpr(value=True))
    if isinstance(node, Func) and node.name == "regexp_like" and scope.dialect is Dialect.MYSQL:
        return _mysql_regexp_like(node, scope)
    raise UnsupportedExpression(type(node).__name__)


def _quantified(node: Quantified, scope: CheckScope) -> Predicate:
    array = node.array
    while isinstance(array, Cast):
        array = array.expr
    if isinstance(array, ArrayLit):
        items: list[Any] = [_literal_value(item, scope) for item in array.items]
    elif isinstance(array, Lit) and array.kind == "string" and isinstance(array.value, str):
        items = _pg_array_text(array.value)
    else:
        raise UnsupportedExpression("quantified comparison over non-literal array")
    if not items:
        raise UnsupportedExpression("empty array")
    expr, _ = _expr(node.expr, scope)
    if node.quantifier == "any" and node.op in ("=", "=="):
        return InPred(expr=expr, values=items)
    if node.quantifier == "all" and node.op in ("<>", "!="):
        return BoolPred(kind="not", args=[InPred(expr=expr, values=items)])
    raise UnsupportedExpression("unsupported quantified comparison")


def _pg_array_text(text: str) -> list[Any]:
    """Parse a simple one-dimensional PostgreSQL array literal ``{a,"b c"}`` of scalars."""
    text = text.strip()
    if not (text.startswith("{") and text.endswith("}")):
        raise UnsupportedExpression("not an array literal")
    body = text[1:-1]
    items: list[Any] = []
    i = 0
    n = len(body)
    while i < n:
        if body[i] == '"':
            j = i + 1
            buf: list[str] = []
            while j < n and body[j] != '"':
                if body[j] == "\\" and j + 1 < n:
                    j += 1
                buf.append(body[j])
                j += 1
            if j >= n:
                raise UnsupportedExpression("unterminated array element")
            items.append("".join(buf))
            i = j + 1
        else:
            j = body.find(",", i)
            j = n if j < 0 else j
            token = body[i:j].strip()
            if token.upper() == "NULL" or "{" in token:
                raise UnsupportedExpression("NULL or nested array element")
            items.append(token)
            i = j
        if i < n:
            if body[i] != ",":
                raise UnsupportedExpression("malformed array literal")
            i += 1
    return items


def _match(node: Match, scope: CheckScope) -> Predicate:
    expr, family = _expr(node.expr, scope)
    if family != "text":
        raise UnsupportedExpression("pattern match on non-text")
    pattern_value = _literal_value(node.pattern, scope)
    if not isinstance(pattern_value, str):
        raise UnsupportedExpression("non-literal pattern")
    if node.op == "regex" and scope.dialect is Dialect.POSTGRES:
        regex = pattern_value
    elif node.op == "like" and scope.dialect is Dialect.POSTGRES:
        escape = "\\"
        if node.escape is not None:
            esc = _literal_value(node.escape, scope)
            if not isinstance(esc, str) or len(esc) > 1:
                raise UnsupportedExpression("bad LIKE escape")
            escape = esc
        regex = like_to_regex(pattern_value, escape or None)
    elif node.op == "glob" and scope.dialect is Dialect.SQLITE:
        regex = glob_to_regex(pattern_value)
    else:
        # ILIKE / ~* / MySQL LIKE+REGEXP / SQLite LIKE are case-insensitive (collation-dependent).
        raise UnsupportedExpression("case-insensitive or dialect-specific pattern match")
    pred = _regex_pred(expr, regex, scope, node.expr)
    return BoolPred(kind="not", args=[pred]) if node.negated else pred


def _mysql_regexp_like(node: Func, scope: CheckScope) -> Predicate:
    if len(node.args) != 3:
        raise UnsupportedExpression("regexp_like without explicit case-sensitive match type")
    match_type = _literal_value(node.args[2], scope)
    if not isinstance(match_type, str) or set(match_type) != {"c"}:
        raise UnsupportedExpression("regexp_like match type is not case-sensitive")
    expr, family = _expr(node.args[0], scope)
    if family != "text":
        raise UnsupportedExpression("regexp_like on non-text")
    pattern = _literal_value(node.args[1], scope)
    if not isinstance(pattern, str):
        raise UnsupportedExpression("non-literal pattern")
    return _regex_pred(expr, pattern, scope, node.args[0])


def _regex_pred(expr: Expr, pattern: str, scope: CheckScope, source: Node) -> RegexPred:
    if len(pattern) > MAX_PATTERN_LENGTH:
        raise UnsupportedExpression("pattern too long")
    max_length = 256
    inner = source
    while isinstance(inner, Cast):
        inner = inner.expr
    if isinstance(inner, ColumnRef):
        col = scope.resolve(inner)
        if col.type.length is not None:
            max_length = max(1, min(col.type.length, 4096))
    return RegexPred(expr=expr, pattern=pattern, max_length=max_length)


def _escape_regex_char(ch: str) -> str:
    return "\\" + ch if ch in _REGEX_META else ch


def like_to_regex(pattern: str, escape: str | None = "\\") -> str:
    """Translate a case-sensitive LIKE pattern into an anchored regular expression."""
    out = ["^"]
    i = 0
    while i < len(pattern):
        ch = pattern[i]
        if escape and ch == escape:
            if i + 1 >= len(pattern):
                raise UnsupportedExpression("LIKE pattern ends with escape")
            out.append(_escape_regex_char(pattern[i + 1]))
            i += 2
            continue
        if ch == "%":
            out.append(".*")
        elif ch == "_":
            out.append(".")
        else:
            out.append(_escape_regex_char(ch))
        i += 1
    out.append("$")
    return "".join(out)


def glob_to_regex(pattern: str) -> str:
    """Translate an SQLite GLOB pattern (case-sensitive) into an anchored regular expression."""
    out = ["^"]
    i = 0
    while i < len(pattern):
        ch = pattern[i]
        if ch == "*":
            out.append(".*")
        elif ch == "?":
            out.append(".")
        elif ch == "[":
            end = pattern.find("]", i + 2)
            if end < 0:
                raise UnsupportedExpression("unterminated GLOB class")
            body = pattern[i + 1 : end]
            negate = body.startswith("^")
            if negate:
                body = body[1:]
            cls = "".join("\\" + c if c in "\\[]" else c for c in body)
            out.append("[" + ("^" if negate else "") + cls + "]")
            i = end
        else:
            out.append(_escape_regex_char(ch))
        i += 1
    out.append("$")
    return "".join(out)


def _literal_value(node: Node, scope: CheckScope) -> Any:
    expr, _ = _expr(node, scope)
    if not isinstance(expr, LitExpr):
        raise UnsupportedExpression("expected a literal")
    if expr.value is None:
        raise UnsupportedExpression("NULL in literal list")
    return expr.value


def _decimal_text(text: str) -> int | str:
    """Normalize numeric literal text: integers become int, others plain decimal strings."""
    if re.fullmatch(r"[+-]?\d+", text):
        return int(text)
    try:
        value = Decimal(text)
    except InvalidOperation as exc:
        raise UnsupportedExpression("bad numeric literal") from exc
    if not value.is_finite():
        raise UnsupportedExpression("non-finite numeric literal")
    if "e" in text.lower():
        plain = format(value, "f")
        return int(plain) if re.fullmatch(r"-?\d+", plain) else plain
    return text.lstrip("+")


def _expr(node: Node, scope: CheckScope) -> tuple[Expr, Family]:
    if isinstance(node, ColumnRef):
        col = scope.resolve(node)
        return ColExpr(table=scope.table, column=col.name), kind_family(col.type.kind)
    if isinstance(node, Lit):
        if node.kind == "int":
            return LitExpr(value=node.value), "int"
        if node.kind == "decimal":
            return LitExpr(value=_decimal_text(str(node.value))), "num"
        if node.kind == "string":
            return LitExpr(value=node.value), "text"
        if node.kind == "bool":
            return LitExpr(value=node.value), "bool"
        if node.kind == "null":
            raise UnsupportedExpression("NULL literal in comparison")
        raise UnsupportedExpression("blob literal")
    if isinstance(node, Cast):
        return _cast(node, scope)
    if isinstance(node, Unary) and node.op == "-":
        inner, family = _expr(node.operand, scope)
        if family not in ("int", "num"):
            raise UnsupportedExpression("negation of non-numeric")
        return ArithExpr(op="sub", left=LitExpr(value=0), right=inner), family
    if isinstance(node, Binary) and node.op in ("+", "-", "*"):
        left, lf = _expr(node.left, scope)
        right, rf = _expr(node.right, scope)
        if lf not in ("int", "num") or rf not in ("int", "num"):
            raise UnsupportedExpression("arithmetic on non-numeric")
        op: Literal["add", "sub", "mul"] = {"+": "add", "-": "sub", "*": "mul"}[node.op]  # type: ignore[assignment]
        return ArithExpr(op=op, left=left, right=right), ("int" if lf == rf == "int" else "num")
    if isinstance(node, Func):
        return _function(node, scope)
    raise UnsupportedExpression(type(node).__name__)


_LENGTH_FUNCTIONS: dict[Dialect, frozenset[str]] = {
    Dialect.POSTGRES: frozenset({"char_length", "character_length", "length", "pg_catalog.char_length"}),
    Dialect.MYSQL: frozenset({"char_length", "character_length"}),
    Dialect.SQLITE: frozenset({"length"}),
}


def _function(node: Func, scope: CheckScope) -> tuple[Expr, Family]:
    if node.name in _LENGTH_FUNCTIONS[scope.dialect] and len(node.args) == 1:
        arg, family = _expr(node.args[0], scope)
        if family != "text":
            raise UnsupportedExpression("length of non-text")
        return LenExpr(arg=arg), "int"
    raise UnsupportedExpression("unsupported function")


def _cast(node: Cast, scope: CheckScope) -> tuple[Expr, Family]:
    target = type_family(node.type_name)
    inner = node.expr
    if isinstance(inner, Lit):
        return _cast_literal(inner, target)
    expr, family = _expr(inner, scope)
    if isinstance(expr, LitExpr):
        return _cast_literal(Lit("string", expr.value) if isinstance(expr.value, str) else _as_lit(expr), target)
    if _cast_preserves(family, target):
        return expr, target if target != "other" else family
    if isinstance(inner, ColumnRef):
        col = scope.resolve(inner)
        if _same_type_name(col.type.db_type, node.type_name):
            return expr, family
    raise UnsupportedExpression("value-changing cast")


def _as_lit(expr: LitExpr) -> Lit:
    value = expr.value
    if isinstance(value, bool):
        return Lit("bool", value)
    if isinstance(value, int):
        return Lit("int", value)
    return Lit("decimal", str(value))


def _same_type_name(db_type: str, type_name: str) -> bool:
    def norm(t: str) -> str:
        return t.replace('"', "").strip().lower().split(".")[-1]

    return bool(db_type) and norm(db_type) == norm(type_name)


def _cast_preserves(source: Family, target: Family) -> bool:
    if source == target:
        return True
    return (source == "int" and target == "num") or (source == "text" and target == "text")


def _cast_literal(lit: Lit, target: Family) -> tuple[Expr, Family]:
    if lit.kind == "null":
        raise UnsupportedExpression("NULL literal")
    value = lit.value
    if target in ("int", "num"):
        if isinstance(value, bool):
            raise UnsupportedExpression("boolean cast to number")
        if isinstance(value, int):
            return LitExpr(value=value), target
        text = str(value).strip()
        if not _DECIMAL_RE.fullmatch(text):
            raise UnsupportedExpression("non-numeric literal cast to number")
        normalized = _decimal_text(text)
        return LitExpr(value=normalized), "int" if isinstance(normalized, int) else "num"
    if target == "bool":
        if isinstance(value, bool):
            return LitExpr(value=value), "bool"
        text = str(value).strip().lower()
        if text in ("t", "true", "y", "yes", "on", "1"):
            return LitExpr(value=True), "bool"
        if text in ("f", "false", "n", "no", "off", "0"):
            return LitExpr(value=False), "bool"
        raise UnsupportedExpression("bad boolean literal")
    if target == "text":
        if isinstance(value, bool):
            return LitExpr(value="true" if value else "false"), "text"
        return LitExpr(value=str(value)), "text"
    if lit.kind == "string":
        family: Family = target if target in ("date", "timestamp", "time") else "text"
        return LitExpr(value=value), family
    if lit.kind == "int":
        return LitExpr(value=value), "int"
    if lit.kind == "decimal":
        return LitExpr(value=_decimal_text(str(value))), "num"
    if lit.kind == "bool":
        return LitExpr(value=value), "bool"
    raise UnsupportedExpression("unsupported literal cast")


def parse_default_literal(text: str, dialect: Dialect) -> tuple[bool, Any]:
    """``(True, value)`` when a column default is a constant (optionally cast) literal.

    Values follow the fixture encoding: integers as ``int``, other numerics as plain decimal
    strings, booleans as ``bool``, everything else as text. ``DEFAULT NULL`` gives ``(True, None)``.
    """
    try:
        node = parse_expression(text, dialect)
    except (SqlParseError, RecursionError):
        return False, None
    casts: list[str] = []
    while isinstance(node, Cast):
        casts.append(node.type_name)
        node = node.expr
    if not isinstance(node, Lit) or node.kind == "blob":
        return False, None
    if node.kind == "null":
        return True, None
    try:
        if casts:
            expr, _ = _cast_literal(node, type_family(casts[0]))
            return True, expr.value
        if node.kind == "decimal":
            return True, _decimal_text(str(node.value))
    except UnsupportedExpression:
        return False, None
    return True, node.value


# ------------------------------------------------------------------------------------- DSL -> SQL
def sql_string_literal(value: str, dialect: Dialect) -> str:
    """Quote a string literal. PostgreSQL output assumes ``standard_conforming_strings = on``."""
    if "\x00" in value:
        raise ValueError("NUL cannot be rendered in an SQL string literal")
    body = value.replace("'", "''")
    if dialect is Dialect.MYSQL:
        body = body.replace("\\", "\\\\")
    return "'" + body + "'"


def _lit_sql(value: Any, dialect: Dialect) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return sql_string_literal(value, dialect)
    raise ValueError("unsupported literal type in predicate")


def expr_to_sql(expr: Expr, dialect: Dialect) -> str:
    if isinstance(expr, ColExpr):
        return quote_ident(expr.column, dialect)
    if isinstance(expr, LitExpr):
        return _lit_sql(expr.value, dialect)
    if isinstance(expr, ArithExpr):
        sym = {"add": "+", "sub": "-", "mul": "*"}[expr.op]
        return f"({expr_to_sql(expr.left, dialect)} {sym} {expr_to_sql(expr.right, dialect)})"
    if isinstance(expr, LenExpr):
        fn = "length" if dialect is Dialect.SQLITE else "char_length"
        return f"{fn}({expr_to_sql(expr.arg, dialect)})"
    raise ValueError("aggregate expressions cannot be rendered inside a CHECK constraint")


def predicate_to_sql(pred: Predicate, dialect: Dialect) -> str:
    """Render a predicate as a CHECK-compatible SQL expression (column names unqualified)."""
    if isinstance(pred, CmpPred):
        sym = {"eq": "=", "ne": "<>", "lt": "<", "le": "<=", "gt": ">", "ge": ">="}[pred.op]
        return f"({expr_to_sql(pred.left, dialect)} {sym} {expr_to_sql(pred.right, dialect)})"
    if isinstance(pred, InPred):
        values = ", ".join(_lit_sql(v, dialect) for v in pred.values)
        return f"({expr_to_sql(pred.expr, dialect)} IN ({values}))"
    if isinstance(pred, NullPred):
        suffix = "IS NULL" if pred.kind == "is_null" else "IS NOT NULL"
        return f"({expr_to_sql(pred.expr, dialect)} {suffix})"
    if isinstance(pred, RegexPred):
        target = expr_to_sql(pred.expr, dialect)
        pattern = sql_string_literal(pred.pattern, dialect)
        if dialect is Dialect.POSTGRES:
            return f"({target} ~ {pattern})"
        if dialect is Dialect.MYSQL:
            return f"regexp_like({target}, {pattern}, 'c')"
        raise ValueError("SQLite has no built-in regular expression operator")
    if isinstance(pred, DateRangePred):
        parts = []
        target = expr_to_sql(pred.expr, dialect)
        if pred.min is not None:
            parts.append(f"({target} >= {sql_string_literal(pred.min, dialect)})")
        if pred.max is not None:
            parts.append(f"({target} <= {sql_string_literal(pred.max, dialect)})")
        if not parts:
            raise ValueError("empty date range")
        return "(" + " AND ".join(parts) + ")"
    if isinstance(pred, BoolPred):
        if pred.kind == "not":
            return f"(NOT {predicate_to_sql(pred.args[0], dialect)})"
        joiner = " AND " if pred.kind == "and" else " OR "
        return "(" + joiner.join(predicate_to_sql(a, dialect) for a in pred.args) + ")"
    raise ValueError(f"predicate kind '{pred.kind}' cannot be rendered as a row-level CHECK")
