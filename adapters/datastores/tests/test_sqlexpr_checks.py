# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import re

import pytest
from ds_testkit import col
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from bugclone_datastores.checks import (
    CheckScope,
    build_check_constraint,
    glob_to_regex,
    like_to_regex,
    parse_check_predicate,
    parse_default_literal,
    predicate_to_sql,
    sql_string_literal,
)
from bugclone_datastores.sqlexpr import (
    BoolOp,
    Dialect,
    InList,
    Match,
    SqlParseError,
    parse_expression,
    split_check_definition,
    tokenize,
)
from bugclone_domain.models.dataset import (
    BoolPred,
    CmpPred,
    ColExpr,
    ColumnKind,
    InPred,
    LenExpr,
    LitExpr,
    NullPred,
    Predicate,
    RegexPred,
)

TABLE = "public.items"
COLUMNS = {
    "qty": col("qty"),
    "price": col("price", ColumnKind.NUMERIC),
    "status": col("status", ColumnKind.TEXT),
    "sku": col("sku", ColumnKind.TEXT),
    "flag": col("flag", ColumnKind.BOOLEAN),
    "shipped_on": col("shipped_on", ColumnKind.DATE),
    "Weird Name": col("Weird Name"),
}


def scope(dialect: Dialect, value_column: str | None = None) -> CheckScope:
    return CheckScope(TABLE, COLUMNS, dialect, value_column)


def c(name: str) -> ColExpr:
    return ColExpr(table=TABLE, column=name)


# ---------------------------------------------------------------------------- tokenizer / parser
@pytest.mark.req("FR-27")
def test_tokenizer_handles_dialect_strings_and_identifiers() -> None:
    pg = tokenize("E'a\\'b' || $tag$x;y$tag$ || \"Weird Name\"", Dialect.POSTGRES)
    assert [(t.kind, t.value) for t in pg if t.kind in ("string", "qident")] == [
        ("string", "a'b"),
        ("string", "x;y"),
        ("qident", "Weird Name"),
    ]
    my = tokenize("`a``b` = 'it\\'s' AND x = _utf8mb4'q'", Dialect.MYSQL)
    assert [(t.kind, t.value) for t in my if t.kind in ("string", "qident")] == [
        ("qident", "a`b"),
        ("string", "it's"),
        ("string", "q"),
    ]
    lite = tokenize("[col name] GLOB 'A*' -- trailing comment", Dialect.SQLITE)
    assert lite[0].value == "col name"


@pytest.mark.req("FR-27")
def test_tokenizer_rejects_unterminated_string() -> None:
    with pytest.raises(SqlParseError):
        tokenize("'open", Dialect.POSTGRES)


@pytest.mark.req("FR-27")
def test_parser_builds_boolean_structure() -> None:
    node = parse_expression("a::text ~ '^x' AND b IN (1, 2)", Dialect.POSTGRES)
    assert isinstance(node, BoolOp)
    assert node.op == "and"
    assert isinstance(node.args[0], Match)
    assert node.args[0].op == "regex"
    assert isinstance(node.args[1], InList)


@pytest.mark.req("FR-27")
def test_split_check_definition_drops_not_valid() -> None:
    assert split_check_definition("CHECK ((qty > 0)) NOT VALID", Dialect.POSTGRES) == "(qty > 0)"


# ---------------------------------------------------------------------------- CHECK -> DSL
@pytest.mark.req("FR-27", "FR-28")
@pytest.mark.parametrize(
    ("dialect", "expression", "expected"),
    [
        (Dialect.POSTGRES, "(qty > 0)", CmpPred(left=c("qty"), op="gt", right=LitExpr(value=0))),
        (Dialect.POSTGRES, "price >= 0.50", CmpPred(left=c("price"), op="ge", right=LitExpr(value="0.50"))),
        (
            Dialect.POSTGRES,
            "status = ANY (ARRAY['new'::text, 'paid'::text])",
            InPred(expr=c("status"), values=["new", "paid"]),
        ),
        (
            Dialect.MYSQL,
            "(`status` in (_utf8mb4'new',_utf8mb4'paid'))",
            InPred(expr=c("status"), values=["new", "paid"]),
        ),
        (
            Dialect.SQLITE,
            "qty BETWEEN 1 AND 10",
            BoolPred(
                kind="and",
                args=[
                    CmpPred(left=c("qty"), op="ge", right=LitExpr(value=1)),
                    CmpPred(left=c("qty"), op="le", right=LitExpr(value=10)),
                ],
            ),
        ),
        (
            Dialect.POSTGRES,
            "char_length(sku) <= 12",
            CmpPred(left=LenExpr(arg=c("sku")), op="le", right=LitExpr(value=12)),
        ),
        (Dialect.POSTGRES, "sku IS NOT NULL", NullPred(kind="not_null", expr=c("sku"))),
        (Dialect.POSTGRES, "sku ~ '^[A-Z]{3}$'", RegexPred(expr=c("sku"), pattern="^[A-Z]{3}$")),
        (Dialect.POSTGRES, "sku LIKE 'AB%'", RegexPred(expr=c("sku"), pattern="^AB.*$")),
        (Dialect.SQLITE, "sku GLOB 'A?[0-9]*'", RegexPred(expr=c("sku"), pattern="^A.[0-9].*$")),
        (
            Dialect.MYSQL,
            "regexp_like(`sku`,_utf8mb4'^[A-Z]+$',_utf8mb4'c')",
            RegexPred(expr=c("sku"), pattern="^[A-Z]+$"),
        ),
        (Dialect.MYSQL, "QTY > 1", CmpPred(left=c("qty"), op="gt", right=LitExpr(value=1))),
    ],
)
def test_check_translation(dialect: Dialect, expression: str, expected: Predicate) -> None:
    assert parse_check_predicate(expression, scope(dialect)) == expected


@pytest.mark.req("FR-28", "FP-01")
@pytest.mark.parametrize(
    ("dialect", "expression"),
    [
        (Dialect.POSTGRES, "upper(sku) = sku"),  # function outside the DSL
        (Dialect.POSTGRES, "QTY > 1"),  # PostgreSQL folds case: "qty" exists, "QTY" quoted would not
        (Dialect.POSTGRES, "other.qty > 1"),  # another table
        (Dialect.POSTGRES, "sku ILIKE 'a%'"),  # case-insensitive match is not representable
        (Dialect.SQLITE, "sku LIKE 'a%'"),  # SQLite LIKE is case-insensitive for ASCII
        (Dialect.MYSQL, "sku REGEXP '^a'"),  # collation-dependent case sensitivity
        (Dialect.POSTGRES, "qty > (SELECT 1)"),  # sub-query
    ],
)
def test_untranslatable_checks_are_kept_as_unsupported(dialect: Dialect, expression: str) -> None:
    if expression == "QTY > 1":
        expression = '"QTY" > 1'
    constraint = build_check_constraint("chk", expression, scope(dialect))
    assert constraint.predicate is None
    assert constraint.supported is False
    assert constraint.expression == expression


@pytest.mark.req("FR-27")
def test_domain_check_uses_value_placeholder() -> None:
    pred = parse_check_predicate("VALUE > 0", scope(Dialect.POSTGRES, value_column="qty"))
    assert pred == CmpPred(left=c("qty"), op="gt", right=LitExpr(value=0))


@pytest.mark.req("FR-27")
@pytest.mark.parametrize(
    ("dialect", "text", "expected"),
    [
        (Dialect.POSTGRES, "'EU'::bpchar", (True, "EU")),
        (Dialect.POSTGRES, "0", (True, 0)),
        (Dialect.POSTGRES, "'12.50'::numeric", (True, "12.50")),
        (Dialect.POSTGRES, "now()", (False, None)),
        (Dialect.SQLITE, "'it''s'", (True, "it's")),
        (Dialect.SQLITE, "CURRENT_TIMESTAMP", (False, None)),
    ],
)
def test_default_literals(dialect: Dialect, text: str, expected: tuple[bool, object]) -> None:
    assert parse_default_literal(text, dialect) == expected


@pytest.mark.req("FR-32")
def test_pattern_translations_escape_regex_metacharacters() -> None:
    assert like_to_regex("a.b%_\\%") == "^a\\.b.*.%$"
    # SQLite negates a GLOB class with "^" ("!" is a literal member), and the translation agrees.
    assert re.fullmatch(glob_to_regex("x[^0-9]*"), "xa123")
    assert not re.fullmatch(glob_to_regex("x[^0-9]*"), "x1")
    assert re.fullmatch(glob_to_regex("x[!0-9]*"), "x!")
    assert not re.fullmatch(glob_to_regex("x[!0-9]*"), "xa")


@pytest.mark.req("FR-32")
def test_string_literals_are_quoted_per_dialect() -> None:
    assert sql_string_literal("it's", Dialect.POSTGRES) == "'it''s'"
    assert sql_string_literal("a\\b", Dialect.MYSQL) == "'a\\\\b'"
    with pytest.raises(ValueError, match="NUL"):
        sql_string_literal("a\x00b", Dialect.POSTGRES)


# ---------------------------------------------------------------------------- property: DSL -> SQL -> DSL
_INT_COLS = st.sampled_from(["qty"])
_TEXT_COLS = st.sampled_from(["status", "sku"])
_SAFE_TEXT = st.text(
    alphabet=st.characters(blacklist_categories=("Cs", "Cc"), blacklist_characters="\x00"), max_size=12
)
_OPS = st.sampled_from(["eq", "ne", "lt", "le", "gt", "ge"])


def _leaf() -> st.SearchStrategy[Predicate]:
    cmp_int = st.builds(
        lambda name, op, v: CmpPred(left=c(name), op=op, right=LitExpr(value=v)),
        _INT_COLS,
        _OPS,
        st.integers(min_value=-(10**12), max_value=10**12),
    )
    cmp_text = st.builds(
        lambda name, op, v: CmpPred(left=c(name), op=op, right=LitExpr(value=v)), _TEXT_COLS, _OPS, _SAFE_TEXT
    )
    in_text = st.builds(
        lambda name, vs: InPred(expr=c(name), values=vs), _TEXT_COLS, st.lists(_SAFE_TEXT, min_size=1, max_size=4)
    )
    nulls = st.builds(
        lambda name, k: NullPred(kind=k, expr=c(name)), _TEXT_COLS, st.sampled_from(["is_null", "not_null"])
    )
    length = st.builds(
        lambda op, v: CmpPred(left=LenExpr(arg=c("sku")), op=op, right=LitExpr(value=v)),
        _OPS,
        st.integers(min_value=0, max_value=4096),
    )
    return st.one_of(cmp_int, cmp_text, in_text, nulls, length)


_PREDICATES = st.recursive(
    _leaf(),
    lambda inner: st.one_of(
        st.builds(lambda a: BoolPred(kind="not", args=[a]), inner),
        st.builds(lambda args: BoolPred(kind="and", args=args), st.lists(inner, min_size=2, max_size=3)),
        st.builds(lambda args: BoolPred(kind="or", args=args), st.lists(inner, min_size=2, max_size=3)),
    ),
    max_leaves=6,
)


def flatten(pred: Predicate) -> Predicate:
    """Nested AND/OR of the same kind are flattened by the parser (semantically identical)."""
    if isinstance(pred, BoolPred):
        args: list[Predicate] = []
        for arg in (flatten(a) for a in pred.args):
            if pred.kind != "not" and isinstance(arg, BoolPred) and arg.kind == pred.kind:
                args.extend(arg.args)
            else:
                args.append(arg)
        return BoolPred(kind=pred.kind, args=args)
    return pred


@pytest.mark.req("FR-27", "T-09")
@pytest.mark.parametrize("dialect", [Dialect.POSTGRES, Dialect.MYSQL, Dialect.SQLITE])
@settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(pred=_PREDICATES)
def test_predicate_sql_round_trip(dialect: Dialect, pred: Predicate) -> None:
    sql = predicate_to_sql(pred, dialect)
    assert parse_check_predicate(sql, scope(dialect)) == flatten(pred)
