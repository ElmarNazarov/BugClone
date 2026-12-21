# SPDX-License-Identifier: Apache-2.0
"""Unit tests for the planner's building blocks: predicates, DDL, safe SQL, OpenAPI index, conventions."""

from __future__ import annotations

from pathlib import Path

import pytest

from bugclone_analysis import OpenApiIndex, load_conventions, parse_ddl, parse_predicates
from bugclone_analysis.conventions import safe_child
from bugclone_analysis.predicates import extract_markers, parse_comparison
from bugclone_analysis.sqlgen import BindingProblem, SqlBinding, bind_sql
from bugclone_domain.compile import compile_executable_plan
from bugclone_domain.models.dataset import ScopedPredicate
from bugclone_domain.models.oracle import OracleSpec, ReferenceFailure, SqlObservation, SqlValueCheck


@pytest.mark.req("FR-09", "FR-19")
@pytest.mark.parametrize(
    ("text", "rendered"),
    [
        ("shipped <= ordered", "shipped <= ordered"),
        ("order.shipped ≤ order.ordered", "order.shipped <= order.ordered"),
        ("status == 200", "status == 200"),
        ("200 == status", "status == 200"),
        ("GET /orders/1 returns 200", "status == 200"),
        ("the endpoint should not return 500", "status != 500"),
        ("total == sum(items)", "total == sum(items)"),
        ("count(payments) <= 1", "count(payments) <= 1"),
        ("10 > allocated", "allocated < 10"),
        ("is_paid = true", "is_paid == true"),
    ],
)
def test_predicate_grammar(text, rendered):
    parsed = parse_comparison(text)
    assert parsed is not None and parsed.render() == rendered


@pytest.mark.req("FR-09")
def test_predicate_splitting_and_unparsed_clauses():
    result = parse_predicates("shipped <= ordered and status == 200; it must look nice")
    assert [c.render() for c in result.comparisons] == ["shipped <= ordered", "status == 200"]
    assert result.unparsed == ("it must look nice",)
    assert parse_predicates(None).comparisons == ()


@pytest.mark.req("FR-19")
def test_failure_markers():
    markers = extract_markers("GET /x returned 500 TOTAL_OVERFLOW; ValueError in total(); HTTP_STATUS noise")
    assert markers.http_status == 500
    assert markers.error_codes == ("TOTAL_OVERFLOW",)
    assert markers.exceptions == ("ValueError",)


SCHEMA = """
-- comment with CREATE TABLE fake (x int);
CREATE TABLE IF NOT EXISTS public.orders (
    id bigserial PRIMARY KEY,
    total numeric(12,2) NOT NULL DEFAULT 0,
    shipped integer NOT NULL,
    ordered integer NOT NULL CHECK (ordered > 0),
    note text DEFAULT 'a, b; c'
);
CREATE TABLE order_items (
    id serial,
    order_id bigint NOT NULL,
    amount numeric(12, 2),
    sku text,
    PRIMARY KEY (id),
    CONSTRAINT order_items_order_fk FOREIGN KEY (order_id) REFERENCES public.orders (id)
);
CREATE TABLE refunds (id serial PRIMARY KEY, order_id int REFERENCES orders, value numeric);
CREATE TABLE "Weird Table" ("Bad Column" int);
CREATE INDEX ix ON orders (id);
CREATE VIEW order_totals AS SELECT o.id AS order_id, sum(i.amount) AS items_total, o.total FROM orders o
  JOIN order_items i ON i.order_id = o.id GROUP BY o.id;
"""


@pytest.fixture
def schema():
    return parse_ddl(SCHEMA)


@pytest.mark.req("FR-44")
def test_ddl_parsing(schema):
    orders = schema.table("orders")
    assert orders is not None and orders.name == "public.orders" and orders.primary_key == ["id"]
    assert list(orders.columns) == ["id", "total", "shipped", "ordered", "note"]
    assert orders.columns["total"].numeric and not orders.columns["note"].numeric
    items = schema.table("order_items")
    assert items.primary_key == ["id"]
    assert [(fk.columns, fk.ref_table, fk.ref_columns) for fk in items.foreign_keys] == [
        (["order_id"], "public.orders", ["id"])
    ]
    assert schema.table("refunds").foreign_keys[0].ref_columns == ["id"]
    view = schema.table("order_totals")
    assert view.is_view and list(view.columns) == ["order_id", "items_total", "total"]
    assert schema.table("Weird Table") is not None
    assert schema.table("fake") is None
    assert schema.ignored_statements == 1  # CREATE INDEX


def _bind(text, schema):
    comparison = parse_comparison(text)
    assert comparison is not None
    return bind_sql(comparison, schema, name="obs")


def _compiles(binding: SqlBinding) -> None:
    spec = OracleSpec(
        oracle_id="unit",
        sql_observations={"obs": SqlObservation(sql=binding.sql)},
        expected=[SqlValueCheck(observation="obs", path="$[0].violations", value=0)],
        reference_failure=ReferenceFailure(category="invariant_violation", predicate="x"),
    )
    compile_executable_plan(spec)


@pytest.mark.req("FR-44", "TH-13")
def test_same_table_invariant_with_fixture_predicate(schema):
    binding = _bind("shipped <= ordered", schema)
    assert isinstance(binding, SqlBinding)
    assert binding.sql == (
        'SELECT COUNT(*) AS violations FROM "public"."orders" t WHERE NOT (t."shipped" <= t."ordered")'
    )
    predicate = ScopedPredicate.model_validate(binding.scoped_predicate)
    assert predicate.quantifier == "forall" and predicate.scope_table == "public.orders"
    _compiles(binding)


@pytest.mark.req("FR-44", "TH-13")
def test_fk_correlated_aggregate(schema):
    binding = _bind("total == sum(items)", schema)
    assert isinstance(binding, SqlBinding)
    assert binding.sql == (
        'SELECT COUNT(*) AS violations FROM "public"."orders" p WHERE p."total" IS DISTINCT FROM '
        '(SELECT COALESCE(SUM(c."amount"), 0) FROM "order_items" c WHERE c."order_id" = p."id")'
    )
    predicate = ScopedPredicate.model_validate(binding.scoped_predicate)
    assert predicate.predicate.right.kind == "agg" and predicate.predicate.right.via_fk == "order_id"
    _compiles(binding)


@pytest.mark.req("FR-44", "TH-13")
def test_literals_global_aggregates_and_joins(schema):
    literal = _bind("orders.shipped >= 0", schema)
    assert literal.sql.endswith('WHERE NOT (t."shipped" >= 0)')
    global_cmp = _bind("count(refunds) <= count(orders)", schema)
    assert global_cmp.sql == (
        'SELECT COUNT(*) AS violations FROM (SELECT (SELECT COUNT(*) FROM "refunds" a) AS lhs, '
        '(SELECT COUNT(*) FROM "public"."orders" b) AS rhs) v WHERE NOT (v.lhs <= v.rhs)'
    )
    joined = _bind("order_items.amount <= orders.total", schema)
    assert 'JOIN "public"."orders" p ON c."order_id" = p."id"' in joined.sql
    for binding in (literal, global_cmp, joined):
        _compiles(binding)


@pytest.mark.req("FR-09", "TH-13")
def test_binding_problems_become_questions(schema):
    # A base table wins over a view with the same column ...
    assert _bind("total >= 0", schema).tables == ["public.orders"]
    # ... but two base tables are a question, with the candidates listed.
    ambiguous = _bind("order_id >= 0", schema)
    assert isinstance(ambiguous, BindingProblem) and ambiguous.reason == "ambiguous column"
    assert ambiguous.candidates == ["order_items.order_id", "order_totals.order_id", "refunds.order_id"]
    unknown = _bind("refunded <= paid", schema)
    assert isinstance(unknown, BindingProblem) and "no column" in unknown.question
    text_literal = _bind("orders.note == 'x'", schema)
    assert isinstance(text_literal, BindingProblem) and text_literal.reason == "unsupported literal"
    assert parse_comparison("Bad Column >= 0") is None  # not in the closed grammar


@pytest.mark.req("TH-13")
def test_unsafe_identifiers_are_never_rendered():
    schema = parse_ddl('CREATE TABLE "a; drop table x" ("v" int, "w" int);')
    binding = bind_sql(parse_comparison("v <= w"), schema, name="obs")
    assert isinstance(binding, BindingProblem) and binding.reason == "unsafe identifier"


OPENAPI = {
    "openapi": "3.1.0",
    "paths": {
        "/a/{id}": {
            "parameters": [{"$ref": "#/components/parameters/Id"}],
            "get": {
                "operationId": "get a!",
                "responses": {"200": {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/A"}}}}},
            },
        }
    },
    "components": {
        "parameters": {"Id": {"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}},
        "schemas": {
            "Base": {"type": "object", "properties": {"id": {"type": "integer"}}},
            "A": {
                "allOf": [
                    {"$ref": "#/components/schemas/Base"},
                    {
                        "type": "object",
                        "properties": {
                            "totals": {"type": "object", "properties": {"net": {"type": "number"}}},
                            "lines": {"type": "array", "items": {"$ref": "#/components/schemas/A"}},
                            "self": {"$ref": "#/components/schemas/A"},
                        },
                    },
                ]
            },
        },
    },
}


@pytest.mark.req("FR-19")
def test_openapi_index():
    index = OpenApiIndex(OPENAPI)
    (op,) = index.operations
    assert op.operation_id == "get_a" and [p.name for p in op.params] == ["id"]
    assert index.find("GET", "/a/5") == [(op, {"id": "5"})]
    assert index.find("POST", "/a/5") == []
    fields = index.response_fields(op)
    assert fields["id"].path == "$.id" and fields["totals.net"].path == "$.totals.net"
    assert "lines" in index.array_fields(op)
    with pytest.raises(ValueError):
        OpenApiIndex({"openapi": "3.1.0"})


@pytest.mark.req("FR-19", "TH-09")
def test_conventions_are_read_safely(tmp_path: Path, data_app):
    root = tmp_path / "src"
    root.mkdir()
    (root / "bugclone.app.yaml").write_text(
        "schema: ../outside.sql\n"
        "synthetic_accounts: [alice, {id: bob}]\n"
        "oracle_commands:\n"
        "  - {command_id: ok, argv: [pytest, -q], service: tests}\n"
        "  - {command_id: bad, argv: [], service: tests}\n"
        "  - {command_id: ghost, argv: [ls], service: nowhere}\n",
        encoding="utf-8",
        newline="\n",
    )
    (tmp_path / "outside.sql").write_text("CREATE TABLE secret (x int);", encoding="utf-8")
    conv = load_conventions(root, data_app, None)
    assert conv.schema_sql is None  # traversal refused
    assert conv.accounts == ["alice", "bob"]
    assert [c.command_id for c in conv.commands] == ["ok"]
    assert any("invalid" in w for w in conv.warnings) and any("unknown service" in w for w in conv.warnings)
    assert conv.db_service == "db" and conv.api_service == "api"
    assert safe_child(root, "../outside.sql") is None and safe_child(root, "/etc/passwd") is None
