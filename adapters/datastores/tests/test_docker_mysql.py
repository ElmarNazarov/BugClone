# SPDX-License-Identifier: Apache-2.0
"""MySQL 8.4 end-to-end: introspect via aiomysql, FK-check fallback with verification, AUTO_INCREMENT, reset."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import datetime
from typing import Any

import pytest
from ds_testkit import PASSWORD, Container, load_json, read_data, unique_name

from bugclone_datastores import live
from bugclone_datastores.mysql import MySQLAdapter, mysql_argv
from bugclone_domain.models.dataset import DatasetSchema, Fixture

aiomysql = pytest.importorskip("aiomysql")

pytestmark = pytest.mark.docker

TABLES = ["customers", "departments", "teams", "warehouses", "orders", "order_items", "shipments", "ping", "pong"]
ENV = {"MYSQL_PWD": PASSWORD}


async def _connect(container: Container, database: str) -> Any:
    return await aiomysql.connect(
        host="127.0.0.1",
        port=container.port,
        user="root",
        password=PASSWORD,
        db=database,
        charset="utf8mb4",
        autocommit=True,
    )


@pytest.fixture
async def my_db(mysql_container: Container) -> AsyncIterator[tuple[Container, str, Any]]:
    name = unique_name()
    mysql_container.exec("mysql", "-h", "127.0.0.1", "-uroot", "-e", f"CREATE DATABASE `{name}`", env=ENV)
    mysql_container.exec(
        "mysql", "-h", "127.0.0.1", "-uroot", "--default-character-set=utf8mb4", name,
        stdin=read_data("mysql_schema.sql"), env=ENV,
    )  # fmt: skip
    conn = await _connect(mysql_container, name)
    try:
        yield mysql_container, name, conn
    finally:
        conn.close()
        mysql_container.exec("mysql", "-h", "127.0.0.1", "-uroot", "-e", f"DROP DATABASE IF EXISTS `{name}`", env=ENV)


async def _schema(conn: Any, name: str) -> DatasetSchema:
    return MySQLAdapter(database=name).schema_from_introspection(await live.introspect_mysql(conn))


async def _scalar(conn: Any, sql: str) -> Any:
    async with conn.cursor() as cur:
        await cur.execute(sql)
        row = await cur.fetchone()
    return row[0]


async def _counts(conn: Any) -> dict[str, int]:
    return {t: await _scalar(conn, f"SELECT COUNT(*) FROM `{t}`") for t in TABLES}


def _rename(node: Any, database: str) -> Any:
    if isinstance(node, str):
        return "DB." + node[len(database) + 1 :] if node.startswith(f"{database}.") else node
    if isinstance(node, dict):
        return {k: _rename(v, database) for k, v in node.items()}
    if isinstance(node, list):
        return [_rename(v, database) for v in node]
    return node


def _structure(schema: DatasetSchema, database: str) -> list[dict[str, Any]]:
    """Schema minus CHECK text (charset introducers depend on the client), row estimates and database name."""
    tables = _rename(schema.model_dump(mode="json")["tables"], database)
    for t in tables:
        t.pop("row_estimate")
        for c in t["checks"]:
            c.pop("expression")
    return tables


@pytest.mark.req("FP-03", "FR-27")
async def test_introspection_matches_recorded_structure(my_db: tuple[Container, str, Any]) -> None:
    _, name, conn = my_db
    recorded = MySQLAdapter().schema_from_introspection(load_json("mysql_introspection.json"))
    assert _structure(await _schema(conn, name), name) == _structure(recorded, "app")


def _fixture(name: str) -> Fixture:
    return Fixture(
        tables={
            f"{name}.customers": [
                {"id": 2, "email": "b@x.test", "name": "line\nbreak \\ back", "region": "US", "referred_by": 1},
                {"id": 1, "email": "a@x.test", "name": "Ünï 🚀 O'Brien", "region": "EU", "vip": True, "credit": "9.99"},
            ],
            f"{name}.departments": [{"id": 1, "name": "D", "head_team_id": 7}],
            f"{name}.teams": [{"id": 7, "department_id": 1, "label": "T"}],
            f"{name}.ping": [{"id": 1, "pong_id": 2}],
            f"{name}.pong": [{"id": 2, "ping_id": 1}],
            f"{name}.warehouses": [{"region": "EU", "code": "W1", "name": "Main"}],
            f"{name}.orders": [
                {"id": 41, "customer_id": 1, "status": "paid", "warehouse_region": "EU", "warehouse_code": "W1",
                 "ordered": 3, "shipped": 1, "meta": '{"k": ["é"]}', "placed_at": "2024-03-01T12:00:00+02:00"},
            ],
            f"{name}.order_items": [{"order_id": 41, "line_no": 1, "sku": "ABC-1", "quantity": 2, "unit_price": "2.50"}],
            f"{name}.shipments": [{"id": 8, "order_id": 41, "line_no": 1, "qty": 2, "carrier": "dhl"}],
        }
    )  # fmt: skip


@pytest.mark.req("FP-03", "FT-02", "FR-28", "FR-32", "NFR-16")
async def test_fixture_loads_cycles_with_fk_checks_fallback_and_resets_auto_increment(
    my_db: tuple[Container, str, Any],
) -> None:
    _, name, conn = my_db
    schema = await _schema(conn, name)
    fixture = _fixture(name)
    script = MySQLAdapter(database=name).render_fixture(schema, fixture, [])
    assert "SET SESSION foreign_key_checks = 0;" in script
    await live.execute_mysql_script(conn, script)
    counts = await _counts(conn)
    assert counts == {t.split(".", 1)[1]: len(rows) for t, rows in fixture.tables.items()}
    assert await _scalar(conn, "SELECT name FROM customers WHERE id = 1") == "Ünï 🚀 O'Brien"
    assert await _scalar(conn, "SELECT name FROM customers WHERE id = 2") == "line\nbreak \\ back"
    assert await _scalar(conn, "SELECT head_team_id FROM departments") == 7
    assert await _scalar(conn, "SELECT placed_at FROM orders") == datetime(2024, 3, 1, 10, 0)
    assert await _scalar(conn, "SELECT total FROM order_items") == pytest.approx(5)
    assert await _scalar(conn, "SELECT @@SESSION.foreign_key_checks") == 1
    async with conn.cursor() as cur:
        await cur.execute("INSERT INTO customers (email, name) VALUES ('n@x.test', 'N')")
        assert cur.lastrowid == 3
        await cur.execute("INSERT INTO shipments (order_id, line_no, qty) VALUES (41, 1, 1)")
        assert cur.lastrowid == 9


@pytest.mark.req("FR-31", "FT-02", "FP-03")
@pytest.mark.parametrize(
    ("rows", "errno"),
    [
        ({"orders": [{"id": 1, "customer_id": 99, "ordered": 1}]}, 1452),
        ({"ping": [{"id": 1, "pong_id": 5}], "pong": [{"id": 2, "ping_id": 1}]}, 1452),  # no cycle: checks stay on
        (
            {"ping": [{"id": 1, "pong_id": 2}, {"id": 3, "pong_id": 9}], "pong": [{"id": 2, "ping_id": 1}]},
            3819,  # hard cycle loads with foreign_key_checks = 0; the orphan is caught by the verification step
        ),
        (
            {
                "ping": [{"id": 1, "pong_id": 2}],
                "pong": [{"id": 2, "ping_id": 1}, {"id": 2, "ping_id": 1}],
            },
            1062,  # fails while checks are off: the session setting must still be restored
        ),
        ({"customers": [{"id": 1, "email": "e", "name": "n", "region": "XX"}]}, 3819),
        ({"customers": [{"id": 1, "email": "e", "name": "n", "credit": "-1"}]}, 3819),
        ({"customers": [{"id": 1, "email": "e", "name": "a"}, {"id": 2, "email": "e", "name": "b"}]}, 1062),
    ],
)
async def test_constraint_violations_are_rejected_atomically(
    my_db: tuple[Container, str, Any], rows: dict[str, list[dict[str, Any]]], errno: int
) -> None:
    _, name, conn = my_db
    schema = await _schema(conn, name)
    fixture = Fixture(tables={f"{name}.{t}": r for t, r in rows.items()})  # type: ignore[misc]
    script = MySQLAdapter(database=name).render_fixture(schema, fixture, [])
    with pytest.raises(aiomysql.Error) as err:
        await live.execute_mysql_script(conn, script)
    assert err.value.args[0] == errno
    assert all(v == 0 for v in (await _counts(conn)).values())
    assert await _scalar(conn, "SELECT @@SESSION.foreign_key_checks") == 1


@pytest.mark.req("NFR-16", "FP-03")
async def test_reset_from_mysqldump_restores_an_empty_identical_schema(my_db: tuple[Container, str, Any]) -> None:
    container, name, conn = my_db
    adapter = MySQLAdapter(database=name)
    schema = await _schema(conn, name)
    await live.execute_mysql_script(conn, adapter.render_fixture(schema, _fixture(name), []))
    dump = container.exec(*adapter.mysqldump_schema_argv(), env=ENV)
    assert "CREATE TABLE `customers`" in dump
    container.exec(*mysql_argv(database=name), stdin=adapter.reset_sql(dump), env=ENV)
    conn2 = await _connect(container, name)
    try:
        assert all(v == 0 for v in (await _counts(conn2)).values())
        after = await _schema(conn2, name)
        assert _structure(after, name) == _structure(schema, name)
    finally:
        conn2.close()
