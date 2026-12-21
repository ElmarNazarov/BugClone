# SPDX-License-Identifier: Apache-2.0
"""Dataset helpers: negative-control starting points, witness predicates, fixture SQL hygiene."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
from orch_testkit import DATA_DIR, DEMO_DIR, REPO_ROOT, demo_trigger_holds

from bugclone_datastores import get_datastore_adapter
from bugclone_domain.models.dataset import DatasetSchema, Fixture, ScopedPredicate
from bugclone_orchestrator.datasets import (
    load_manifest_reference,
    negative_control_bases,
    referenced_rows,
    restrict_to_schema,
    strip_transaction_control,
    witness_ids,
)
from bugclone_orchestrator.workflow.reproduce import DataState, ReproduceWorkflow


def _schema() -> DatasetSchema:
    doc = json.loads((DATA_DIR / "demo-pg-introspection.json").read_text(encoding="utf-8"))
    return get_datastore_adapter("postgresql").schema_from_introspection([{"bugclone_introspection": doc}])


def _minimal(schema: DatasetSchema) -> Fixture:
    reference = load_manifest_reference(DEMO_DIR)
    assert reference.fixture is not None
    tables = restrict_to_schema(reference.fixture, schema).tables
    order = next(r for r in tables["public.orders"] if r["id"] == 1042)
    return Fixture(
        tables={
            "public.customers": [r for r in tables["public.customers"] if r["id"] == order["customer_id"]],
            "public.products": [r for r in tables["public.products"] if r["id"] == order["product_id"]],
            "public.orders": [order],
            "public.shipments": [r for r in tables["public.shipments"] if r["order_id"] == 1042],
        }
    )


@pytest.mark.req("FR-25", "T-12")
def test_negative_control_bases_drop_only_unreferenced_rows() -> None:
    schema = _schema()
    minimal = _minimal(schema)
    assert demo_trigger_holds(minimal)
    referenced = referenced_rows(schema, minimal)
    assert ("public.orders", 0) in referenced and ("public.customers", 0) in referenced
    assert not any(table == "public.shipments" for table, _ in referenced)

    bases = negative_control_bases(schema, minimal)
    assert bases[0] == minimal
    shipments = len(minimal.tables["public.shipments"])
    assert len(bases) == 1 + shipments + 1  # minimal, each shipment dropped, all shipments dropped
    for base in bases[1:]:
        assert base.tables["public.orders"] == minimal.tables["public.orders"]
        assert base.tables["public.customers"] == minimal.tables["public.customers"]
    assert any(not demo_trigger_holds(base) for base in bases[1:]), "a near copy negates the trigger"
    assert len(negative_control_bases(schema, minimal, limit=2)) == 2


@pytest.mark.req("FR-25")
def test_witness_predicates_are_the_ones_a_negative_control_falsifies() -> None:
    predicate = {"kind": "cmp", "left": {"kind": "lit", "value": 1}, "op": "eq", "right": {"kind": "lit", "value": 1}}
    preds = [
        ScopedPredicate.model_validate({"id": "trigger", "quantifier": "exists", "predicate": predicate}),
        ScopedPredicate.model_validate({"id": "rule", "quantifier": "forall", "predicate": predicate}),
        ScopedPredicate.model_validate({"id": "none", "quantifier": "exists", "negate": True, "predicate": predicate}),
        ScopedPredicate.model_validate({"id": "some", "quantifier": "forall", "negate": True, "predicate": predicate}),
    ]
    assert witness_ids(preds) == (["trigger", "some"], ["rule", "none"])


@pytest.mark.req("FR-21")
def test_transaction_control_is_stripped_from_fixture_sql() -> None:
    sql = "BEGIN;\nINSERT INTO t VALUES (1);\n  commit ;\nSTART TRANSACTION;\nEND;\n"
    assert strip_transaction_control(sql).split() == ["INSERT", "INTO", "t", "VALUES", "(1);"]


WAREHOUSE_DIR = REPO_ROOT / "examples" / "warehouse-crm"


def _engine_command() -> tuple[str, ...]:
    """The engine as the orchestrator resolves it, or skip with the concrete reason."""
    from bugclone_domain.errors import BackendUnavailableError
    from bugclone_engine.client import EngineCallError, EngineClient, resolve_engine_command

    try:
        argv = tuple(resolve_engine_command())
    except BackendUnavailableError as exc:
        pytest.skip(f"bugclone-engine is not available: {exc.message} (remediation: just build-engine)")

    async def info() -> None:
        async with EngineClient.from_command(argv, timeout_s=120) as client:
            await client.info()

    try:
        asyncio.run(info())
    except (BackendUnavailableError, EngineCallError) as exc:
        pytest.skip(f"bugclone-engine cannot be started: {exc.message}")
    return argv


def _warehouse_minimal(tables: dict[str, list[dict[str, Any]]], *, keep_confirmed: bool) -> Fixture:
    """Order 3015 with its parents and allocations (with or without the confirmed allocation 30151:
    the reducer may drop it, because the stored ``allocated_quantity`` alone keeps the failure)."""
    allocations = [r for r in tables["public.allocations"] if r["order_id"] == 3015]
    if not keep_confirmed:
        allocations = [r for r in allocations if r["id"] != 30151]
    return Fixture(
        tables={
            "public.accounts": [r for r in tables["public.accounts"] if r["id"] == "buyer-07"],
            "public.products": [r for r in tables["public.products"] if r["id"] == 31],
            "public.warehouses": [r for r in tables["public.warehouses"] if r["id"] == 4],
            "public.stock_levels": [
                r for r in tables["public.stock_levels"] if r["warehouse_id"] == 4 and r["product_id"] == 31
            ],
            "public.sales_orders": [r for r in tables["public.sales_orders"] if r["id"] == 3015],
            "public.allocations": allocations,
        }
    )


@pytest.mark.req("FR-25", "T-13")
@pytest.mark.parametrize("keep_confirmed", [True, False], ids=["minimal", "minimal-without-confirmed"])
def test_warehouse_negative_control_keeps_the_stored_allocation_consistent(keep_confirmed: bool) -> None:
    """The dataset negative control of ``warehouse-crm`` must remove the defect the API sees: after
    confirming reservation 30152 the stored ``allocated_quantity`` stays within ``order_quantity``.
    Before the consistency rule the engine dropped the confirmed allocation 30151 and kept the stored
    10 units, so the control still over-allocated (MATCHED_FAILURE, run CANDIDATE)."""
    from bugclone_engine.client import EngineClient

    argv = _engine_command()
    reference = load_manifest_reference(WAREHOUSE_DIR)
    assert reference.fixture is not None and reference.schema is not None
    predicates = [p for p in reference.trigger if p.id.startswith("allocation-")]
    assert {p.id for p in predicates} == {"allocation-overcommit-trigger", "allocation-consistency-rule"}
    data = DataState(
        schema=reference.schema,
        schema_sql=None,
        db_service="db",
        seed=reference.seed or 0,
        predicates=predicates,
        targets=[],
        sensitive_cols=[],
        forbidden=[],
        minimal=_warehouse_minimal(reference.fixture.tables, keep_confirmed=keep_confirmed),
    )

    async def generate() -> Any:
        async with EngineClient.from_command(argv, timeout_s=120) as engine:
            return await ReproduceWorkflow._generate_negative(SimpleNamespace(run_id="t"), engine, data)  # type: ignore[arg-type]

    generated = asyncio.run(generate())
    assert generated is not None, "no negative control satisfies the inverted trigger and the rule"
    tables = generated.fixture.tables
    order = next(r for r in tables["public.sales_orders"] if r["id"] == 3015)
    reservation = next(r for r in tables["public.allocations"] if r["id"] == 30152)
    assert reservation["status"] == "reserved" and order["status"] == "open"
    confirmed = sum(r["quantity"] for r in tables["public.allocations"] if r["status"] == "confirmed")
    assert order["allocated_quantity"] == confirmed  # the stored total matches the remaining rows
    assert order["allocated_quantity"] + reservation["quantity"] <= order["order_quantity"]
