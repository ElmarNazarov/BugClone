# SPDX-License-Identifier: Apache-2.0
"""Dataset helpers: negative-control starting points, witness predicates, fixture SQL hygiene."""

from __future__ import annotations

import json

import pytest
from orch_testkit import DATA_DIR, DEMO_DIR, demo_trigger_holds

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
