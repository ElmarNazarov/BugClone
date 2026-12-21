# SPDX-License-Identifier: Apache-2.0
"""MySQL adapter on a recorded information_schema document (tests/data/mysql_introspection.json)."""

from __future__ import annotations

import pytest
from ds_testkit import load_json

from bugclone_datastores.errors import FixtureValueError
from bugclone_datastores.mysql import MySQLAdapter, mysql_argv, unescape_check_clause
from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.models.dataset import ColumnKind, DatasetSchema, Fixture
from bugclone_domain.protocols import DatastoreAdapter

RECORDED_HASH = "sha256:f661667e2b428ebde9f89f7c19f9d3648d28fac558fd0101ccd5b9bc16cf9289"


@pytest.fixture(scope="module")
def my_schema() -> DatasetSchema:
    return MySQLAdapter().schema_from_introspection([{"bugclone_introspection": load_json("mysql_introspection.json")}])


@pytest.mark.req("FP-03", "T-09")
def test_recorded_introspection(my_schema: DatasetSchema) -> None:
    assert isinstance(MySQLAdapter(), DatastoreAdapter)
    assert my_schema.engine == "mysql"
    assert my_schema.schema_hash() == RECORDED_HASH
    customers = {c.name: c for c in my_schema.table("app.customers").columns}
    assert customers["id"].default == "identity"
    assert customers["vip"].type.kind is ColumnKind.BOOLEAN
    assert customers["vip"].default_literal is False
    assert (customers["credit"].type.precision, customers["credit"].type.scale) == (12, 2)
    assert customers["created_at"].default == "expression"
    assert customers["email"].sensitive
    orders = {c.name: c for c in my_schema.table("app.orders").columns}
    assert orders["status"].type.enum_values == ["new", "paid", "shipped", "cancelled"]
    assert orders["meta"].type.kind is ColumnKind.JSON
    items = {c.name: c for c in my_schema.table("app.order_items").columns}
    assert items["total"].generated


@pytest.mark.req("FP-03", "FR-28")
def test_keys_checks_and_notes(my_schema: DatasetSchema) -> None:
    assert my_schema.table("app.warehouses").primary_key == ["region", "code"]
    orders_fks = {f.name: f for f in my_schema.table("app.orders").foreign_keys}
    assert orders_fks["orders_wh_fk"].columns == ["warehouse_region", "warehouse_code"]
    assert orders_fks["orders_customer_fk"].on_delete == "CASCADE"
    assert my_schema.table("app.customers").foreign_keys[0].ref_table == "app.customers"
    assert all(not f.deferrable for t in my_schema.tables for f in t.foreign_keys)
    checks = {c.name: c for t in my_schema.tables for c in t.checks}
    assert checks["customers_region_chk"].supported
    assert checks["order_items_sku_chk"].supported
    assert checks["order_items_qty_chk"].supported
    assert checks["warehouses_code_upper"].supported is False
    assert my_schema.table("app.orders").unsupported == ["trigger: orders_touch"]


@pytest.mark.req("FP-03")
def test_check_clause_unescaping() -> None:
    assert (
        unescape_check_clause("(`r` in (_latin1\\'EU\\',_latin1\\'U\\\\S\\'))")
        == "(`r` in (_latin1'EU',_latin1'U\\S'))"
    )
    assert unescape_check_clause("(`a` > 0)") == "(`a` > 0)"


@pytest.mark.req("FP-03", "FT-02", "FR-28", "FR-32")
def test_render_uses_fk_checks_only_for_hard_cycles_and_verifies(my_schema: DatasetSchema) -> None:
    fixture = Fixture(
        tables={
            "app.customers": [
                {"id": 2, "email": "b@x.test", "name": "tab\there", "region": "US", "referred_by": 1},
                {"id": 1, "email": "a@x.test", "name": "O'Brien 🚀", "region": "EU", "vip": True},
            ],
            "app.departments": [{"id": 1, "name": "D", "head_team_id": 7}],
            "app.teams": [{"id": 7, "department_id": 1, "label": "T"}],
            "app.ping": [{"id": 1, "pong_id": 1}],
            "app.pong": [{"id": 1, "ping_id": 1}],
            "app.orders": [{"id": 9, "customer_id": 1, "ordered": 1, "placed_at": "2024-01-01T12:00:00+02:00"}],
        }
    )
    script = MySQLAdapter().render_fixture(my_schema, fixture, [])
    lines = script.splitlines()
    assert lines[lines.index("START TRANSACTION;") - 1] == "SET SESSION foreign_key_checks = 1;"
    off, on = lines.index("SET SESSION foreign_key_checks = 0;"), lines.index("SET SESSION foreign_key_checks = 1;", 10)
    assert "`ping`" in "\n".join(lines[off:on]) and "`customers`" not in "\n".join(lines[off:on])
    assert any("bugclone_fk_verify" in line and "'ping_pong_fk'" in line for line in lines)
    assert "UPDATE `departments` SET `head_team_id` = 7 WHERE `id` = 1;" in lines
    assert "_utf8mb4 X'" + b"tab\there".hex() + "'" in script  # control characters go hex
    assert "'O''Brien 🚀'" in script
    assert "'2024-01-01 10:00:00'" in script  # converted to UTC
    assert script.index("(1, 'a@x.test'") < script.index("(2, 'b@x.test'")
    assert "ALTER TABLE `customers` AUTO_INCREMENT = 3;" in lines
    assert "ALTER TABLE `orders` AUTO_INCREMENT = 10;" in lines
    assert lines.index("COMMIT;") < lines.index("ALTER TABLE `customers` AUTO_INCREMENT = 3;")


@pytest.mark.req("FR-32", "T-07")
def test_mysql_rejects_out_of_contract_values(my_schema: DatasetSchema) -> None:
    fixture = Fixture(tables={"app.orders": [{"id": 1, "customer_id": 1, "ordered": 1, "status": "unknown"}]})
    with pytest.raises(FixtureValueError):
        MySQLAdapter().render_fixture(my_schema, fixture, [])


@pytest.mark.req("NFR-16")
def test_reset_and_cli_argv() -> None:
    adapter = MySQLAdapter(database="sandbox")
    sql = adapter.reset_sql("CREATE TABLE t (id INT);")
    assert "DROP DATABASE IF EXISTS `sandbox`;" in sql
    assert "CREATE DATABASE `sandbox` CHARACTER SET utf8mb4;" in sql
    assert sql.index("USE `sandbox`;") < sql.index("CREATE TABLE t")
    dump = adapter.mysqldump_schema_argv()
    assert dump[0] == "mysqldump" and "--no-data" in dump and dump[-1] == "sandbox"
    assert not any("password" in a.lower() for a in dump)
    assert mysql_argv(database="sandbox", command="SELECT 1")[-1] == "--execute=SELECT 1"
    with pytest.raises(ValidationFailedError):
        MySQLAdapter(database="bad name")
