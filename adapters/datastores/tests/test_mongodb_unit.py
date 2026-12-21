# SPDX-License-Identifier: Apache-2.0
"""MongoDB adapter on recorded introspection / schema-dump documents (canonical Extended JSON)."""

from __future__ import annotations

import json
from decimal import Decimal

import pytest
from ds_testkit import load_json, read_data

from bugclone_datastores import ejson
from bugclone_datastores.errors import FixtureValueError
from bugclone_datastores.mongodb import (
    MONGO_FIXTURE_FORMAT,
    MongoAdapter,
    is_inferred_reference,
    mongosh_argv,
    sample_pipeline,
)
from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.models.dataset import CmpPred, ColumnKind, DatasetSchema, Fixture, InPred, LenExpr, RegexPred
from bugclone_domain.protocols import DatastoreAdapter


@pytest.fixture(scope="module")
def mongo_schema() -> DatasetSchema:
    return MongoAdapter().schema_from_introspection(read_data("mongo_introspection.json"))


def fixture() -> Fixture:
    return Fixture(
        tables={
            "app.customers": [
                {"_id": "c1", "email": "a@example.test", "name": "Ünï 🚀 \"q\" \\", "region": "EU", "credit": "10.25"},
                {"_id": "65a000000000000000000001", "email": "b@example.test", "name": "B", "region": "US", "tier": 4},
            ],
            "app.orders": [
                {"customer_id": "c1", "number": 1, "total": "9.99", "placed_at": "2024-05-01T10:00:00.123+02:00",
                 "items": '[{"sku": "ABC-1", "qty": 1, "price": 2.5, "big": 9007199254740993}]'},
                {"customer_id": "65a000000000000000000001", "number": 1},
            ],
            "app.warehouses": [{"_id": "W1", "city": "Berlin"}],
            "app.employees": [{"_id": 1, "warehouseId": "W1", "salary": 9007199254740993}],
        }
    )  # fmt: skip


@pytest.mark.req("FP-05", "FT-03")
def test_validators_become_types_and_predicates(mongo_schema: DatasetSchema) -> None:
    assert isinstance(MongoAdapter(), DatastoreAdapter)
    customers = mongo_schema.table("app.customers")
    cols = {c.name: c for c in customers.columns}
    assert [c.name for c in customers.columns][:4] == ["_id", "email", "name", "region"]
    assert cols["_id"].type.kind is ColumnKind.OBJECT_ID and not cols["_id"].nullable
    assert (cols["email"].type.kind, cols["email"].type.length, cols["email"].nullable) == (
        ColumnKind.VARCHAR,
        200,
        False,
    )
    assert cols["region"].type.kind is ColumnKind.ENUM and cols["region"].type.enum_values == ["EU", "US", "AP"]
    assert cols["credit"].type.kind is ColumnKind.NUMERIC and cols["credit"].nullable
    assert cols["nickname"].nullable and cols["nickname"].type.kind is ColumnKind.TEXT
    assert cols["profile"].type.kind is ColumnKind.JSON
    checks = {c.name: c for c in customers.checks}
    assert isinstance(checks["jsonschema:email:pattern"].predicate, RegexPred)
    assert isinstance(checks["jsonschema:email:maxLength"].predicate, CmpPred)
    assert isinstance(checks["jsonschema:email:maxLength"].predicate.left, LenExpr)
    tier_max = checks["jsonschema:tier:maximum"].predicate
    assert isinstance(tier_max, CmpPred) and tier_max.op == "lt"  # exclusiveMaximum honoured
    assert checks["jsonschema:profile:properties"].supported is False  # nested constraints are blocked
    assert customers.uniques[0].name == "email_uq"
    assert "partial unique index: nickname_partial_uq" in customers.unsupported


@pytest.mark.req("FP-05", "FT-03")
def test_query_validators_and_unknown_operators(mongo_schema: DatasetSchema) -> None:
    checks = {c.name: c for c in mongo_schema.table("app.products").checks}
    assert checks["validator:qty:$gte"].supported
    assert isinstance(checks["validator:sku:$regex"].predicate, RegexPred)
    assert checks["validator:$expr"].supported is False
    assert "array of references not modeled: tag_ids" in mongo_schema.table("app.products").unsupported


@pytest.mark.req("FP-05")
def test_references_are_inferred_and_flagged(mongo_schema: DatasetSchema) -> None:
    orders = mongo_schema.table("app.orders")
    ref = orders.foreign_keys[0]
    assert (ref.name, ref.columns, ref.ref_table, ref.ref_columns) == (
        "inferred:orders.customer_id",
        ["customer_id"],
        "app.customers",
        ["_id"],
    )
    assert is_inferred_reference(ref) and ref.deferrable
    employees = mongo_schema.table("app.employees")
    assert [f.name for f in employees.foreign_keys] == ["inferred:employees.warehouseId"]
    assert {c.name: c for c in orders.columns}["customer_id"].nullable is False  # non-sparse unique index
    assert {c.name: c for c in orders.columns}["total"].type.kind is ColumnKind.NUMERIC  # decimal|double
    assert [u.object for u in mongo_schema.unsupported] == ["view order_totals"]


@pytest.mark.req("FP-05")
def test_hints_override_and_inference_can_be_disabled() -> None:
    hinted = MongoAdapter(
        infer_references=False, relationship_hints={"employees.manager_id": "employees", "ghost.x": "y"}
    ).schema_from_introspection(read_data("mongo_introspection.json"))
    assert hinted.table("app.orders").foreign_keys == []
    refs = hinted.table("app.employees").foreign_keys
    assert [(f.name, f.ref_table) for f in refs] == [("hint:employees.manager_id", "app.employees")]
    assert not is_inferred_reference(refs[0])
    assert any(u.object == "relationship hint ghost.x" for u in hinted.unsupported)


@pytest.mark.req("FP-05", "FR-32", "T-09")
def test_fixture_plan_is_typed_and_deterministic(mongo_schema: DatasetSchema) -> None:
    adapter = MongoAdapter()
    plan = adapter.render_fixture_plan(mongo_schema, fixture(), [])
    assert plan["format"] == MONGO_FIXTURE_FORMAT and plan["rows"] == 6
    assert plan == adapter.render_fixture_plan(mongo_schema, fixture(), [])
    docs = {step["collection"]: step["documents"] for step in plan["steps"]}
    c1 = docs["customers"][0]
    assert c1["_id"] == {"$oid": plan["object_id_map"]["c1"]}
    assert c1["credit"] == {"$numberDecimal": "10.25"}
    assert docs["customers"][1]["tier"] == {"$numberInt": "4"}
    order = docs["orders"][0]
    assert order["customer_id"] == c1["_id"]
    assert order["placed_at"] == {"$date": {"$numberLong": "1714550400123"}}
    assert order["items"][0]["price"] == {"$numberDouble": "2.5"}
    assert order["items"][0]["big"] == {"$numberLong": "9007199254740993"}
    assert "_id" in order and len(order["_id"]["$oid"]) == 24  # deterministic id for a missing _id
    assert docs["employees"][0]["salary"] == {"$numberLong": "9007199254740993"}
    script = adapter.render_fixture(mongo_schema, fixture(), [])
    assert "insertMany" in script and "EJSON.parse(" in script and "relaxed: false" in script
    embedded = json.loads(json.loads(script.split("EJSON.parse(", 1)[1].split(", { relaxed: false })", 1)[0]))
    assert embedded == plan


@pytest.mark.req("FR-31", "FP-05", "T-07")
def test_dangling_reference_and_bad_values_are_rejected(mongo_schema: DatasetSchema) -> None:
    orphan = Fixture(tables={"app.orders": [{"customer_id": "nobody", "number": 1}], "app.customers": []})
    with pytest.raises(FixtureValueError) as err:
        MongoAdapter().render_fixture_plan(mongo_schema, orphan, [])
    assert err.value.details["kind"] == "fk_violation"
    assert "nobody" not in str(err.value)
    sub_ms = Fixture(
        tables={
            "app.customers": [{"_id": "c1", "email": "a@x", "name": "n", "region": "EU"}],
            "app.orders": [{"customer_id": "c1", "number": 1, "placed_at": "2024-01-01T00:00:00.000100"}],
        }
    )
    with pytest.raises(FixtureValueError) as err:
        MongoAdapter().render_fixture_plan(mongo_schema, sub_ms, [])
    assert err.value.details["kind"] == "precision_loss"
    missing_required = Fixture(tables={"app.customers": [{"_id": "c1", "email": None, "name": "n", "region": "EU"}]})
    with pytest.raises(FixtureValueError) as err:
        MongoAdapter().render_fixture_plan(mongo_schema, missing_required, [])
    assert err.value.details["kind"] == "not_null"
    bad_key = Fixture(
        tables={
            "app.customers": [{"_id": "c1", "email": "a@x", "name": "n", "region": "EU"}],
            "app.orders": [{"customer_id": "c1", "number": 1, "items": '{"$where": 1}'}],
        }
    )
    with pytest.raises(FixtureValueError):
        MongoAdapter().render_fixture_plan(mongo_schema, bad_key, [])


@pytest.mark.req("NFR-16", "FP-05")
def test_reset_document_from_schema_dump() -> None:
    adapter = MongoAdapter(database="sandbox")
    plan = adapter.reset_document(read_data("mongo_schema_dump.json"))
    names = [c["name"] for c in plan["collections"]]
    assert plan["database"] == "app"  # informational: the plan runs on the connection's database
    assert names[-1] == "order_totals"  # views after their sources
    customers = next(c for c in plan["collections"] if c["name"] == "customers")
    assert "$jsonSchema" in customers["options"]["validator"]
    assert [i["name"] for i in customers["indexes"]] == ["email_uq", "nickname_partial_uq"]
    assert all("v" not in i for i in customers["indexes"])
    script = adapter.reset_script(read_data("mongo_schema_dump.json"))
    assert "dropDatabase()" in script and "createIndexes" in script
    with pytest.raises(ValidationFailedError):
        adapter.reset_document('{"format": "other"}')
    assert adapter.reset_sql(read_data("mongo_schema_dump.json")) == script


@pytest.mark.req("FP-05")
def test_introspection_script_and_pipeline_carry_no_values() -> None:
    script = MongoAdapter(sample_size=25).introspection_query()
    assert '"$limit":25' in script and "$objectToArray" in script and "relaxed: false" in script
    pipeline = sample_pipeline(25)
    assert pipeline[-2]["$group"]["_id"] == {"k": "$kv.k", "t": {"$type": "$kv.v"}}
    with pytest.raises(ValueError):
        MongoAdapter(sample_size=0)
    assert mongosh_argv(database="app", script_path="/tmp/x.js")[-2:] == ["--file", "/tmp/x.js"]
    with pytest.raises(ValidationFailedError):
        mongosh_argv(database="app", script_path="/tmp/../etc/passwd")


@pytest.mark.req("FR-32")
def test_ejson_helpers() -> None:
    decoded = ejson.decode({"a": {"$numberInt": "1"}, "b": {"$numberDecimal": "1.5"}, "c": [{"$numberDouble": "NaN"}]})
    assert decoded["a"] == 1 and decoded["b"] == Decimal("1.5") and decoded["c"][0] != decoded["c"][0]
    assert isinstance(ejson.decode({"$oid": "65a000000000000000000001"}), ejson.EJSONWrapper)
    assert ejson.int_value(2**31) == {"$numberLong": "2147483648"}
    with pytest.raises(OverflowError):
        ejson.int_value(2**63)
    assert ejson.double_value(float("-inf")) == {"$numberDouble": "-Infinity"}


@pytest.mark.req("FP-05")
def test_in_predicates_from_non_string_enums() -> None:
    doc = load_json("mongo_introspection.json")
    customers = next(c for c in doc["collections"] if c["name"] == "customers")
    customers["options"]["validator"]["$jsonSchema"]["properties"]["tier"]["enum"] = [
        {"$numberInt": "1"},
        {"$numberInt": "2"},
        None,
    ]
    schema_ = MongoAdapter().schema_from_introspection(json.dumps(doc))
    check = {c.name: c for c in schema_.table("app.customers").checks}["jsonschema:tier:enum"]
    assert isinstance(check.predicate, InPred) and check.predicate.values == [1, 2]
