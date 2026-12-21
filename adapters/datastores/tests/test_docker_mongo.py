# SPDX-License-Identifier: Apache-2.0
"""MongoDB 7.0 end-to-end: mongosh and pymongo paths for introspection, reset and insertMany fixtures."""

from __future__ import annotations

import datetime as dt
import json
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from ds_testkit import Container, docker_cmd, load_json, unique_name

from bugclone_datastores import live
from bugclone_datastores.mongodb import MongoAdapter, mongosh_argv
from bugclone_domain.models.dataset import DatasetSchema, Fixture

pymongo = pytest.importorskip("pymongo")
bson = pytest.importorskip("bson")

pytestmark = pytest.mark.docker


@pytest.fixture
def mongo_client(mongo_container: Container) -> Iterator[Any]:
    client = pymongo.MongoClient(
        "127.0.0.1", mongo_container.port, directConnection=True, uuidRepresentation="standard"
    )
    created: list[str] = []
    client.bctest_created = created
    try:
        yield client
    finally:
        for name in created:
            client.drop_database(name)
        client.close()


def new_db(client: Any) -> Any:
    name = unique_name()
    client.bctest_created.append(name)
    return client[name]


def seed(db: Any) -> None:
    """The same collections as tests/data/mongo_introspection.json (recorded from a database named app)."""
    oid, dec = bson.ObjectId, bson.Decimal128
    db.create_collection(
        "customers",
        validator={
            "$jsonSchema": {
                "bsonType": "object",
                "required": ["email", "name", "region"],
                "properties": {
                    "email": {"bsonType": "string", "maxLength": 200, "pattern": "^[^@]+@[^@]+$"},
                    "name": {"bsonType": "string", "minLength": 1},
                    "region": {"enum": ["EU", "US", "AP"]},
                    "credit": {"bsonType": "decimal", "minimum": dec("0")},
                    "tier": {"bsonType": "int", "minimum": 1, "maximum": 5, "exclusiveMaximum": True},
                    "nickname": {"bsonType": ["string", "null"]},
                    "profile": {"bsonType": "object", "properties": {"x": {"bsonType": "int"}}},
                },
            }
        },
        validationAction="error",
    )
    db.customers.create_index([("email", 1)], unique=True, name="email_uq")
    db.customers.create_index(
        [("nickname", 1)],
        unique=True,
        partialFilterExpression={"nickname": {"$type": "string"}},
        name="nickname_partial_uq",
    )
    cust = [oid() for _ in range(3)]
    db.customers.insert_many(
        [
            {
                "_id": cust[i],
                "email": f"u{i}@example.test",
                "name": f"N{i}",
                "region": "EU",
                "credit": dec("1.50"),
                "tier": 2,
            }
            for i in range(3)
        ]
    )
    db.create_collection("warehouses")
    db.warehouses.insert_many([{"_id": "W1", "city": "Berlin"}, {"_id": "W2", "city": "Paris"}])
    db.create_collection("employees")
    db.employees.insert_many(
        [
            {"_id": 1, "warehouseId": "W1", "manager_id": None, "salary": 10},
            {"_id": 2, "warehouseId": "W2", "manager_id": 1, "salary": bson.Int64(20)},
        ]
    )
    db.create_collection(
        "products", validator={"qty": {"$gte": 0}, "sku": {"$regex": "^[A-Z]{3}-"}, "$expr": {"$lte": ["$qty", 1000]}}
    )
    db.products.insert_one({"sku": "ABC-1", "qty": 3, "tag_ids": [oid()]})
    db.create_collection("orders")
    db.orders.create_index([("customer_id", 1), ("number", 1)], unique=True, name="customer_number_uq")
    db.orders.insert_many(
        [
            {"customer_id": cust[0], "number": 1, "status": "new", "total": dec("9.99"), "placed_at": dt.datetime(2024, 1, 1),
             "items": [{"sku": "ABC-1", "qty": 1}], "note": None},
            {"customer_id": cust[1], "number": 1, "status": "paid", "total": 5.5, "placed_at": dt.datetime(2024, 1, 2), "items": []},
        ]
    )  # fmt: skip
    db.create_collection(
        "order_totals", viewOn="orders", pipeline=[{"$group": {"_id": "$customer_id", "n": {"$sum": 1}}}]
    )


def mongosh(container: Container, tmp_path: Path, database: str, script: str) -> tuple[int, str]:
    local = tmp_path / f"{uuid.uuid4().hex}.js"
    local.write_text(script, encoding="utf-8", newline="\n")
    remote = f"/tmp/bctest-{uuid.uuid4().hex}.js"
    docker_cmd("cp", str(local), f"{container.name}:{remote}")
    try:
        return container.exec_result(*mongosh_argv(database=database, script_path=remote))
    finally:
        container.exec_result("rm", "-f", remote)


def _rename(node: Any, database: str) -> Any:
    if isinstance(node, str):
        return "app." + node[len(database) + 1 :] if node.startswith(f"{database}.") else node
    if isinstance(node, dict):
        return {k: _rename(v, database) for k, v in node.items()}
    if isinstance(node, list):
        return [_rename(v, database) for v in node]
    return node


def as_app(schema: DatasetSchema, database: str) -> dict[str, Any]:
    return _rename(schema.model_dump(mode="json"), database)


@pytest.mark.req("FP-05", "FT-03", "T-09")
def test_mongosh_and_pymongo_introspection_agree_with_recording(
    mongo_container: Container, mongo_client: Any, tmp_path: Path
) -> None:
    db = new_db(mongo_client)
    seed(db)
    adapter = MongoAdapter()
    code, out = mongosh(mongo_container, tmp_path, db.name, adapter.introspection_query())
    assert code == 0, out[-500:]
    via_shell = adapter.schema_from_introspection(out.strip())
    via_driver = adapter.schema_from_introspection(live.introspect_mongo(db, sample_size=adapter.sample_size))
    assert via_shell.schema_hash() == via_driver.schema_hash()
    recorded = adapter.schema_from_introspection(load_json("mongo_introspection.json"))
    assert as_app(via_shell, db.name) == recorded.model_dump(mode="json")
    assert "secret" not in out and "u0@example.test" not in out  # no document values leave the server


@pytest.mark.req("FP-05", "FT-03", "NFR-16")
def test_reset_and_fixture_load_paths_are_equivalent(
    mongo_container: Container, mongo_client: Any, tmp_path: Path
) -> None:
    source = new_db(mongo_client)
    seed(source)
    adapter = MongoAdapter()
    schema = adapter.schema_from_introspection(live.introspect_mongo(source, sample_size=200))
    code, dump = mongosh(mongo_container, tmp_path, source.name, adapter.schema_dump_script())
    assert code == 0, dump[-500:]
    assert json.loads(dump)["database"] == source.name
    assert adapter.reset_document(dump) == adapter.reset_document(live.mongo_schema_dump(source))

    shell_db, driver_db = new_db(mongo_client), new_db(mongo_client)
    code, out = mongosh(mongo_container, tmp_path, shell_db.name, adapter.reset_script(dump))
    assert code == 0, out[-500:]
    assert live.apply_mongo_reset(driver_db, adapter.reset_document(dump)) == 6
    for target in (shell_db, driver_db):
        assert sorted(target.list_collection_names()) == sorted(source.list_collection_names())
        assert [i["name"] for i in target.customers.list_indexes()] == ["_id_", "email_uq", "nickname_partial_uq"]
        with pytest.raises(pymongo.errors.WriteError) as err:  # the validator came back too
            target.customers.insert_one({"email": "x@y", "name": "n", "region": "XX"})
        assert err.value.code == 121
        target.customers.delete_many({})

    fixture = Fixture(
        tables={
            f"{source.name}.customers": [
                {"_id": "c1", "email": "a@example.test", "name": "Ünï 🚀 \"q\" \\ \x00", "region": "EU", "credit": "10.25"},
                {"_id": "65a000000000000000000001", "email": "b@example.test", "name": "B", "region": "US", "tier": 4},
            ],
            f"{source.name}.orders": [
                {"customer_id": "c1", "number": 1, "total": "9.99", "placed_at": "2024-05-01T10:00:00.123+02:00",
                 "items": '[{"sku": "ABC-1", "qty": 1, "big": 9007199254740993}]'},
                {"customer_id": "65a000000000000000000001", "number": 1, "status": "paid"},
            ],
            f"{source.name}.warehouses": [{"_id": "W1", "city": "Berlin"}],
            f"{source.name}.employees": [{"_id": 1, "warehouseId": "W1", "salary": 9007199254740993}],
            f"{source.name}.products": [{"sku": "ABC-1", "qty": 3}],
        }
    )  # fmt: skip
    code, out = mongosh(mongo_container, tmp_path, shell_db.name, adapter.render_fixture(schema, fixture, []))
    assert code == 0, out[-500:]
    assert live.apply_mongo_fixture(driver_db, adapter.render_fixture_plan(schema, fixture, [])) == 7
    for name in ("customers", "orders", "warehouses", "employees", "products"):
        shell_docs = list(shell_db[name].find().sort("_id", 1))
        driver_docs = list(driver_db[name].find().sort("_id", 1))
        assert shell_docs == driver_docs, name
        assert len(shell_docs) == len(fixture.tables[f"{source.name}.{name}"])
    customer = shell_db.customers.find_one({"email": "a@example.test"})
    assert customer["name"] == 'Ünï 🚀 "q" \\ \x00'
    assert customer["credit"] == bson.Decimal128("10.25")
    order = shell_db.orders.find_one({"customer_id": customer["_id"]})
    assert order["placed_at"] == dt.datetime(2024, 5, 1, 8, 0, 0, 123000)
    assert order["items"][0]["big"] == 9007199254740993
    salary = shell_db.employees.find_one()["salary"]
    assert isinstance(salary, bson.Int64) and salary == 9007199254740993  # int64, not a lossy double
    assert shell_db.order_totals.count_documents({}) == 2  # the view works on the loaded data


@pytest.mark.req("FR-31", "FT-03", "NFR-16")
@pytest.mark.parametrize(
    ("rows", "code"),
    [
        ([{"_id": "a", "email": "dup@x", "name": "n", "region": "EU"}, {"_id": "b", "email": "dup@x", "name": "m", "region": "EU"}], 11000),
        ([{"_id": "a", "email": "a@x", "name": "", "region": "EU"}], 121),
        ([{"_id": "a", "email": "not-an-email", "name": "n", "region": "EU"}], 121),
        ([{"_id": "a", "email": "a@x", "name": "n", "region": "EU", "tier": 5}], 121),
    ],
)  # fmt: skip
def test_database_rejects_constraint_violations(
    mongo_container: Container, mongo_client: Any, tmp_path: Path, rows: list[dict[str, Any]], code: int
) -> None:
    source = new_db(mongo_client)
    seed(source)
    adapter = MongoAdapter()
    schema = adapter.schema_from_introspection(live.introspect_mongo(source, sample_size=50))
    target = new_db(mongo_client)
    reset = adapter.reset_document(live.mongo_schema_dump(source))
    live.apply_mongo_reset(target, reset)
    fixture = Fixture(tables={f"{source.name}.customers": rows})  # type: ignore[dict-item]
    with pytest.raises(pymongo.errors.BulkWriteError) as err:
        live.apply_mongo_fixture(target, adapter.render_fixture_plan(schema, fixture, []))
    assert err.value.details["writeErrors"][0]["code"] == code
    live.apply_mongo_reset(target, reset)  # no transactions on a standalone server: reset restores a clean state
    assert target.customers.count_documents({}) == 0
    shell_code, out = mongosh(mongo_container, tmp_path, target.name, adapter.render_fixture(schema, fixture, []))
    assert shell_code != 0
    assert ("E11000" if code == 11000 else "Document failed validation") in out
