"""PostgreSQL adapter on a recorded catalog document (tests/data/pg_introspection.json from pg_schema.sql)."""

from __future__ import annotations

import pytest
from ds_testkit import load_json

from bugclone_datastores.errors import FixtureValueError, IntrospectionFormatError, UnsupportedConstraintError
from bugclone_datastores.graph import dependency_groups
from bugclone_datastores.postgres import PostgresAdapter, pg_dump_schema_argv, psql_argv
from bugclone_datastores.sqlexpr import Dialect, tokenize
from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.models.dataset import ColumnKind, DatasetSchema, Fixture
from bugclone_domain.protocols import DatastoreAdapter

RECORDED_HASH = "sha256:9196afffbdeb6f0acaf2e6d7a1ce34e5942076f844403ed556eaa2b7c05406ed"


@pytest.fixture(scope="module")
def pg_schema() -> DatasetSchema:
    return PostgresAdapter().schema_from_introspection([{"bugclone_introspection": load_json("pg_introspection.json")}])


def valid_fixture() -> Fixture:
    return Fixture(
        tables={
            "public.customers": [
                {"id": 1, "email": "a@example.test", "name": "Ünïcødé 🚀 O'Brien \\", "region": "EU", "credit": "0.10"},
                {"id": 2, "email": "b@example.test", "name": "B", "region": "US", "referred_by": 1, "vip": True},
            ],
            "public.warehouses": [{"region": "EU", "code": "W1", "name": "Main", "manager_id": 10}],
            "public.employees": [
                {"id": 10, "warehouse_region": "EU", "warehouse_code": "W1", "manager_id": 11},
                {"id": 11, "warehouse_region": "EU", "warehouse_code": "W1", "manager_id": None},
            ],
            "public.departments": [{"id": 1, "name": "D", "head_team_id": 5}],
            "public.teams": [{"id": 5, "department_id": 1, "label": "T"}],
            "public.orders": [
                {
                    "id": 3,
                    "customer_id": 1,
                    "status": "paid",
                    "ordered": 2,
                    "shipped": 1,
                    "meta": '{"k": [1, "é"]}',
                    "external_ref": "6F1C2A8E-3B1D-4A8E-9A55-0A7A1C2B3D4E",
                }
            ],
            "public.order_items": [
                {"order_id": 3, "line_no": 1, "sku": "ABC-1", "quantity": 2, "unit_price": "2.50", "total": "5.00"}
            ],
            "public.shipments": [{"id": 4, "order_id": 3, "line_no": 1, "qty": 1, "shipped_on": "2024-02-29"}],
        }
    )


@pytest.mark.req("FR-27")
def test_adapter_satisfies_protocol_and_query_is_one_select() -> None:
    adapter = PostgresAdapter()
    assert isinstance(adapter, DatastoreAdapter)
    query = adapter.introspection_query()
    tokens = [t for t in tokenize(query, Dialect.POSTGRES) if t.kind != "eof"]
    assert tokens[0].is_word("with")
    assert not any(t.is_op(";") for t in tokens)
    assert not any(t.is_word("insert", "update", "delete", "create", "drop", "alter") for t in tokens)


@pytest.mark.req("FR-27", "T-09")
def test_recorded_introspection_is_stable(pg_schema: DatasetSchema) -> None:
    assert pg_schema.engine == "postgresql"
    assert pg_schema.schema_hash() == RECORDED_HASH
    assert [t.name for t in pg_schema.tables] == sorted(t.name for t in pg_schema.tables)


@pytest.mark.req("FR-27", "FR-28")
def test_keys_composite_fks_cycles_and_self_references(pg_schema: DatasetSchema) -> None:
    wh = pg_schema.table("public.warehouses")
    assert wh.primary_key == ["region", "code"]
    emp = pg_schema.table("public.employees")
    fks = {f.name: f for f in emp.foreign_keys}
    composite = fks["employees_warehouse_fk"]
    assert (composite.columns, composite.ref_columns, composite.deferrable) == (
        ["warehouse_region", "warehouse_code"],
        ["region", "code"],
        True,
    )
    assert fks["employees_manager_id_fkey"].ref_table == "public.employees"
    manager_fk = wh.foreign_keys[0]
    assert (manager_fk.ref_table, manager_fk.deferrable, manager_fk.initially_deferred) == (
        "public.employees",
        True,
        True,
    )
    orders = {f.name: f for f in pg_schema.table("public.orders").foreign_keys}
    assert orders["orders_customer_id_fkey"].on_delete == "CASCADE"
    groups = dependency_groups(pg_schema)
    assert ["public.employees", "public.warehouses"] in groups
    assert ["public.ping", "public.pong"] in groups


@pytest.mark.req("FR-27")
def test_columns_identity_enum_domain_generated_and_defaults(pg_schema: DatasetSchema) -> None:
    customers = {c.name: c for c in pg_schema.table("public.customers").columns}
    assert customers["id"].default == "identity"
    assert customers["id"].default_literal == {"identity": "always", "sequence": "public.customers_id_seq"}
    assert customers["email"].type.kind is ColumnKind.TEXT
    assert customers["email"].type.db_type == "citext"
    assert customers["email"].sensitive
    assert (customers["name"].type.kind, customers["name"].type.length) == (ColumnKind.VARCHAR, 100)
    assert (customers["credit"].type.precision, customers["credit"].type.scale) == (12, 2)
    assert (customers["region"].default, customers["region"].default_literal) == ("literal", "EU")
    assert (customers["vip"].default, customers["vip"].default_literal) == ("literal", False)
    assert customers["created_at"].default == "expression"
    orders = {c.name: c for c in pg_schema.table("public.orders").columns}
    assert orders["status"].type.kind is ColumnKind.ENUM
    assert orders["status"].type.enum_values == ["new", "paid", "shipped", "cancelled"]
    assert orders["id"].default_literal["identity"] == "by_default"
    assert orders["external_ref"].type.kind is ColumnKind.UUID
    items = {c.name: c for c in pg_schema.table("public.order_items").columns}
    assert items["total"].generated and items["total"].default == "generated"
    assert items["quantity"].type.db_type == "public.positive_qty"
    assert pg_schema.table("public.employees").columns[0].default == "sequence"


@pytest.mark.req("FR-27", "FR-28", "FP-01")
def test_checks_supported_and_unsupported_are_typed(pg_schema: DatasetSchema) -> None:
    checks = {c.name: c for t in pg_schema.tables for c in t.checks}
    for name in (
        "customers_region_check",
        "orders_shipped_le_ordered",
        "order_items_sku_check",
        "quantity:positive_qty_check",
        "shipments_qty_check",
        "shipments_shipped_on_check",
    ):
        assert checks[name].supported, name
    assert checks["warehouses_code_upper"].supported is False
    assert checks["warehouses_code_upper"].predicate is None
    notes = pg_schema.table("public.orders").unsupported
    assert "partial unique index: orders_external_ref_uq" in notes
    assert "trigger: orders_touch" in notes
    assert [u.object for u in pg_schema.unsupported] == ["extension citext 1.6"]


@pytest.mark.req("FR-27")
def test_foreign_introspection_documents_are_rejected() -> None:
    with pytest.raises(IntrospectionFormatError):
        PostgresAdapter().schema_from_introspection([{"bugclone_introspection": {"format": "other"}}])
    with pytest.raises(IntrospectionFormatError):
        PostgresAdapter().schema_from_introspection([{"a": 1}, {"a": 2}])


@pytest.mark.req("FR-28", "FR-32", "NFR-16")
def test_render_fixture_script(pg_schema: DatasetSchema) -> None:
    script = PostgresAdapter().render_fixture(pg_schema, valid_fixture(), dependency_groups(pg_schema))
    assert script.startswith("-- BugClone fixture load script (engine: postgresql)")
    assert f"-- schema_hash: {RECORDED_HASH}" in script
    assert "SET standard_conforming_strings = on;" in script
    assert "\nBEGIN;\n" in script
    assert "\nCOMMIT;\n" in script
    assert "SET CONSTRAINTS ALL DEFERRED;" in script
    assert "OVERRIDING SYSTEM VALUE" in script
    assert "'Ünïcødé 🚀 O''Brien \\'" in script
    assert "'6f1c2a8e-3b1d-4a8e-9a55-0a7a1c2b3d4e'" in script
    assert '"total"' not in script  # generated column skipped
    assert 'UPDATE "public"."departments" SET "head_team_id" = 5 WHERE "id" = 1;' in script
    assert "setval" in script and "pg_sequence" in script
    assert script == PostgresAdapter().render_fixture(pg_schema, valid_fixture(), dependency_groups(pg_schema))


@pytest.mark.req("FR-32", "T-07")
@pytest.mark.parametrize(
    ("table_name", "row", "kind"),
    [
        ("public.customers", {"id": 1, "email": "e", "name": "a\x00b", "region": "EU"}, "invalid_character"),
        ("public.customers", {"id": "x1", "email": "e", "name": "n", "region": "EU"}, "type_mismatch"),
        ("public.customers", {"id": 1, "email": "e", "name": "n", "region": "EU", "credit": "1,5"}, "type_mismatch"),
        ("public.orders", {"id": 1, "customer_id": 1, "status": "lost", "ordered": 1}, "type_mismatch"),
        (
            "public.shipments",
            {"id": 1, "order_id": 1, "line_no": 1, "qty": 1, "shipped_on": "2023-02-29"},
            "type_mismatch",
        ),
        (
            "public.customers",
            {"id": 1, "email": "e", "name": "n", "region": "EU", "created_at": "2024-01-01T00:00:00.1234567"},
            "precision_loss",
        ),
    ],
)
def test_ill_typed_values_fail_without_echoing_them(
    pg_schema: DatasetSchema, table_name: str, row: dict[str, object], kind: str
) -> None:
    fixture = Fixture(tables={table_name: [row]})  # type: ignore[dict-item]
    with pytest.raises(FixtureValueError) as err:
        PostgresAdapter().render_fixture(pg_schema, fixture, [[table_name]])
    assert err.value.details["kind"] == kind
    assert err.value.details["table"] == table_name
    assert "lost" not in str(err.value) and "x1" not in str(err.value)


@pytest.mark.req("FR-28", "T-07")
def test_hard_cycle_in_fixture_is_unsupported_constraint(pg_schema: DatasetSchema) -> None:
    fixture = Fixture(tables={"public.ping": [{"id": 1, "pong_id": 1}], "public.pong": [{"id": 1, "ping_id": 1}]})
    with pytest.raises(UnsupportedConstraintError):
        PostgresAdapter().render_fixture(pg_schema, fixture, [])


@pytest.mark.req("FR-27")
def test_engine_mismatch_is_rejected(pg_schema: DatasetSchema) -> None:
    other = pg_schema.model_copy(update={"engine": "mysql"})
    with pytest.raises(ValidationFailedError):
        PostgresAdapter().render_fixture(other, Fixture(), [])


@pytest.mark.req("NFR-16")
def test_reset_sql_and_cli_argv() -> None:
    sql = PostgresAdapter().reset_sql("CREATE TABLE t (id int);\n")
    assert sql.splitlines()[1:4] == [
        "SET client_min_messages = warning;",
        'DROP SCHEMA IF EXISTS "public" CASCADE;',
        'CREATE SCHEMA "public";',
    ]
    assert sql.endswith("CREATE TABLE t (id int);\n")
    argv = pg_dump_schema_argv(database="app")
    assert argv[0] == "pg_dump" and "--schema-only" in argv and "--dbname=app" in argv
    assert psql_argv(database="app")[-1] == "--file=-"
    with pytest.raises(ValidationFailedError):
        pg_dump_schema_argv(database="app; rm -rf /")
