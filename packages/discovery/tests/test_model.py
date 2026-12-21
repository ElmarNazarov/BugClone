# SPDX-License-Identifier: Apache-2.0
"""Application model, schema values, store predicate compiler and state abstraction (BD-02/03/08/09/10, DT-05/11)."""

from __future__ import annotations

import random
from typing import Any

import pytest

from bugclone_discovery.appmodel import LoadedApp, build_app_model, singular, strip_transaction_control
from bugclone_discovery.schema import boundary_values, number_range, typical_value
from bugclone_discovery.sqlcompile import snapshot_query, violation_query
from bugclone_discovery.state import INITIAL_STATE, abstract_value, state_signature
from bugclone_discovery.testing import SqliteStore
from bugclone_domain.errors import PolicyDeniedError, ValidationFailedError


@pytest.mark.req("BD-02", "BD-03", "DT-04")
def test_warehouse_model_exposes_operations_roles_and_resource_chaining(warehouse_app: LoadedApp) -> None:
    model = warehouse_app.model
    assert len(model.operations) == 13
    assert model.roles == ["buyer", "test_admin", "warehouse_operator"]
    assert {a.id for a in model.accounts} == {"buyer-01", "buyer-02", "operator-01", "operator-02", "test-admin-01"}
    assert model.auth_scheme == "bearer"
    reserve = model.operations["reserve_allocation"]
    assert reserve.handle == "rest:reserve_allocation"
    assert reserve.mutating and reserve.secured
    assert reserve.produces == "allocation"
    assert set(reserve.consumes()) == {"order", "warehouse"}
    confirm = model.operations["confirm_allocation"]
    assert confirm.consumes() == ("allocation",)
    event = model.operations["shipment_confirmed_event"]
    assert event.keyed_fields == ("event_id",)
    assert event.consumes() == ("shipment",)
    assert not model.operations["health"].secured
    assert "public.sales_orders" in model.tables
    assert warehouse_app.revision.startswith("sha256:")
    assert {i.invariant_id for i in warehouse_app.declared_invariants} == {
        "allocation-lte-order-v1",
        "shipped-lte-order-v1",
        "shipment-idempotency-v1",
        "buyer-cannot-allocate-v1",
    }


@pytest.mark.req("BD-02")
def test_resource_names_singularize_irregular_plurals() -> None:
    assert singular("warehouses") == "warehouse"
    assert singular("orders") == "order"
    assert singular("addresses") == "address"
    assert singular("categories") == "category"
    assert singular("statuses") == "status"


@pytest.mark.req("BD-02")
def test_unresolved_and_untyped_operations_are_reported_unknown() -> None:
    openapi: dict[str, Any] = {
        "openapi": "3.1.0",
        "info": {"title": "t", "version": "1"},
        "paths": {
            "/things": {"get": {"responses": {"200": {"description": "ok"}}}},
            "/things/{thing_id}": {
                "get": {
                    "operationId": "get_thing",
                    "parameters": [{"name": "thing_id", "in": "path", "required": True, "schema": {"type": "integer"}}],
                    "responses": {"200": {"description": "ok"}},
                }
            },
        },
    }
    model = build_app_model(openapi, name="things")
    assert "get_thing" in model.operations
    assert model.unresolved, "an operation without operationId must be reported, not guessed"


@pytest.mark.req("BD-24")
def test_fixture_transaction_control_is_stripped() -> None:
    sql = "BEGIN;\nINSERT INTO t VALUES (1);\nCOMMIT;\n"
    assert strip_transaction_control(sql).strip() == "INSERT INTO t VALUES (1);"


# ------------------------------------------------------------------------------------------ schema values
@pytest.mark.req("BD-08", "BD-09", "DT-05")
def test_typical_values_validate_and_boundaries_are_labelled(warehouse_app: LoadedApp) -> None:
    model = warehouse_app.model
    resolver = model.resolver
    for op in model.operations.values():
        if op.body_schema is None:
            continue
        for seed in range(5):
            value = typical_value(resolver, op.body_schema, random.Random(seed))
            assert resolver.validate(value, op.body_schema) == [], (op.operation_id, value)
    reserve = model.operations["reserve_allocation"]
    quantity = resolver.properties(reserve.body_schema)["quantity"]
    low, high = number_range(resolver.resolve(quantity))
    assert 1 <= low < high
    cases = {label: (value, valid) for value, valid, label in boundary_values(resolver, quantity)}
    assert cases["min"] == (low, True)
    assert cases["below_min"][1] is False
    assert cases["wrong_type"][1] is False
    for value, valid in cases.values():
        assert (resolver.validate(value, quantity) == []) == valid, (value, valid)


@pytest.mark.req("BD-09")
def test_boundary_values_cover_strings_enums_and_nullables() -> None:
    from bugclone_discovery.schema import SchemaResolver

    resolver = SchemaResolver({})
    text = {"type": "string", "minLength": 1, "maxLength": 8}
    labels = {label: valid for _, valid, label in boundary_values(resolver, text)}
    assert labels["empty"] is False
    assert labels["max_length"] is True
    assert labels["above_max_length"] is False
    enum = {"type": "string", "enum": ["open", "closed"]}
    enum_cases = {label: (value, valid) for value, valid, label in boundary_values(resolver, enum)}
    assert enum_cases["not_in_enum"][1] is False
    nullable = {"anyOf": [{"type": "integer", "minimum": 0}, {"type": "null"}]}
    null_cases = {label: (value, valid) for value, valid, label in boundary_values(resolver, nullable)}
    assert null_cases["null"] == (None, True)


# ------------------------------------------------------------------------------------------ store SQL
def _probe(warehouse_app: LoadedApp, invariant_id: str) -> str:
    spec = next(i for i in warehouse_app.declared_invariants if i.invariant_id == invariant_id)
    return violation_query(spec.store_predicates[0], warehouse_app.dataset_schema)


@pytest.mark.req("BD-10", "DT-06")
def test_store_invariants_compile_to_read_only_counts(warehouse_app: LoadedApp) -> None:
    assert warehouse_app.dataset_schema is not None
    store = SqliteStore(warehouse_app.dataset_schema, warehouse_app.fixture)
    try:
        for invariant_id in ("allocation-lte-order-v1", "shipped-lte-order-v1", "shipment-idempotency-v1"):
            rows, truncated = store.observe(_probe(warehouse_app, invariant_id))
            assert rows == [{"violations": 0}], invariant_id
            assert truncated is False
        store.execute("UPDATE sales_orders SET allocated_quantity = order_quantity + 3 WHERE id = 3015")
        rows, _ = store.observe(_probe(warehouse_app, "allocation-lte-order-v1"))
        assert rows == [{"violations": 1}]
        event = store.one("SELECT event_id, shipment_id FROM shipment_events LIMIT 1")
        assert event is not None
        store.execute(
            "INSERT INTO shipment_events (event_id, shipment_id, kind, received_at)"
            " VALUES (?, ?, 'shipment_confirmed', '2026-04-20T00:00:00Z')",
            (event["event_id"], event["shipment_id"]),
        )
        rows, _ = store.observe(_probe(warehouse_app, "shipment-idempotency-v1"))
        assert rows == [{"violations": 1}]
        snapshot = snapshot_query({"public.sales_orders": ["allocated_quantity", "shipped_quantity"]})
        assert snapshot is not None
        sql, labels = snapshot
        rows, _ = store.observe(sql)
        assert set(labels.values()) == {
            "public.sales_orders:count",
            "public.sales_orders.allocated_quantity:sum",
            "public.sales_orders.shipped_quantity:sum",
        }
        assert len(rows[0]) == 3
    finally:
        store.close()


@pytest.mark.req("BD-24", "DT-02")
@pytest.mark.security
def test_store_observation_path_rejects_writes(warehouse_app: LoadedApp) -> None:
    assert warehouse_app.dataset_schema is not None
    store = SqliteStore(warehouse_app.dataset_schema, warehouse_app.fixture)
    try:
        with pytest.raises((PolicyDeniedError, ValidationFailedError)):
            store.observe("DELETE FROM sales_orders")
        with pytest.raises((PolicyDeniedError, ValidationFailedError)):
            store.observe("SELECT 1; DROP TABLE sales_orders")
    finally:
        store.close()


# ------------------------------------------------------------------------------------------ state abstraction
@pytest.mark.req("BD-03", "DT-11")
def test_state_signature_ignores_volatile_ids_and_timestamps() -> None:
    first = state_signature(
        role="warehouse_operator",
        route="rest:get_order",
        resources={
            "order": {
                "id": 3015,
                "status": "open",
                "created_at": "2026-04-20T10:00:00Z",
                "request_id": "0b6f5a52-58b0-4c56-9b3f-8f6e2c7cf2a1",
                "order_quantity": 15,
                "allocated_quantity": 10,
            }
        },
    )
    second = state_signature(
        role="warehouse_operator",
        route="rest:get_order",
        resources={
            "order": {
                "id": 3016,
                "status": "open",
                "created_at": "2026-04-21T11:30:00Z",
                "request_id": "9a1d1f9e-3a8d-4d77-8f2e-0d7a5c4a7b11",
                "order_quantity": 20,
                "allocated_quantity": 4,
            }
        },
    )
    assert first.state_hash == second.state_hash
    over = state_signature(
        role="warehouse_operator",
        route="rest:get_order",
        resources={"order": {"id": 3015, "status": "open", "order_quantity": 15, "allocated_quantity": 18}},
    )
    assert over.state_hash != first.state_hash
    assert over.app_state["order"]["relations"]["allocated_quantity~order_quantity"] == "gt"
    assert INITIAL_STATE.state_hash == state_signature(role=None, route="initial", resources={}).state_hash
    assert abstract_value({"note": "free text with spaces"}) == {}
