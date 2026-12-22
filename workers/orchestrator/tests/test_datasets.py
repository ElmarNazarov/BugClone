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
from bugclone_domain.models.dataset import DatasetSchema, Fixture, RowRef, ScopedPredicate
from bugclone_engine import reference as engine_reference
from bugclone_orchestrator.datasets import (
    account_roots,
    child_foreign_keys,
    count_targets,
    derive_roots,
    load_manifest_reference,
    named_key_value,
    negative_control_bases,
    pin_witness,
    reduction_roots,
    referenced_rows,
    rekey_row,
    restrict_to_schema,
    strip_transaction_control,
    token_accounts,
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


WAREHOUSE_ACCOUNTS = ["buyer-01", "buyer-02", "operator-01", "operator-02", "test-admin-01"]
WAREHOUSE_ROOT_TABLES = ["public.sales_orders", "public.shipments"]


def _issuer(accounts: list[str], *, issues: bool = True) -> SimpleNamespace:
    """The parts of a runner ``AuthDeclaration`` the reduction reads."""
    return SimpleNamespace(issues_tokens=issues, accounts=accounts)


@pytest.mark.req("FR-29", "T-08")
def test_roots_match_a_variable_named_after_the_last_word_of_the_table() -> None:
    """``order_id = 3015`` names ``public.sales_orders#3015`` (the warehouse oracle). Before, only
    ``sales_order_id`` matched: the reduction had no roots and no closure-first candidate."""
    reference = load_manifest_reference(WAREHOUSE_DIR)
    assert reference.fixture is not None and reference.schema is not None
    schema, fixture = reference.schema, reference.fixture
    expected = [RowRef(table="public.sales_orders", key=[3015])]
    assert derive_roots(schema, fixture, ["public.sales_orders"], {"order_id": 3015}) == expected
    assert derive_roots(schema, fixture, ["public.sales_orders"], {"sales_order_id": 3015}) == expected
    assert derive_roots(schema, fixture, ["public.sales_orders"], {"sale_id": 3015}) == []
    assert derive_roots(schema, fixture, ["public.sales_orders"], {"order_id": 99999}) == []


@pytest.mark.req("FR-29", "T-08")
def test_token_accounts_come_only_from_an_issuing_declaration() -> None:
    assert token_accounts(_issuer(WAREHOUSE_ACCOUNTS)) == WAREHOUSE_ACCOUNTS
    assert token_accounts(_issuer(WAREHOUSE_ACCOUNTS, issues=False)) == []
    assert token_accounts(_issuer([])) == []  # "every valid account": nothing is required
    assert token_accounts(None) == []


@pytest.mark.req("FR-29", "T-08")
def test_account_roots_match_single_column_text_keys_only() -> None:
    reference = load_manifest_reference(WAREHOUSE_DIR)
    assert reference.fixture is not None and reference.schema is not None
    roots = account_roots(reference.schema, reference.fixture, [*WAREHOUSE_ACCOUNTS, "nobody-99", "3015"])
    assert roots == [RowRef(table="public.accounts", key=[a]) for a in WAREHOUSE_ACCOUNTS]
    assert account_roots(reference.schema, reference.fixture, []) == []


@pytest.mark.req("FR-29", "T-08")
def test_warehouse_closure_first_candidate_keeps_the_token_accounts() -> None:
    """Regression (warehouse-allocation-overcommit): the evaluator mints tokens for the five synthetic
    accounts after every fixture load and the issue command refuses a dataset without them. The
    closure-first candidate of order 3015 lacked them (invalid), so the reduction started from all
    942 rows and the candidate budget ran out at about 200. With the accounts as roots the
    closure-first candidate is a loadable test state of 11 rows (benchmark bound 6..14)."""
    reference = load_manifest_reference(WAREHOUSE_DIR)
    schema, fixture = reference.schema, reference.fixture
    assert fixture is not None and schema is not None
    variables = {"order_id": 3015, "allocation_id": 30152}
    plain = reduction_roots(schema, fixture, WAREHOUSE_ROOT_TABLES, variables, [])
    assert plain == [RowRef(table="public.sales_orders", key=[3015])]
    roots = reduction_roots(schema, fixture, WAREHOUSE_ROOT_TABLES, variables, WAREHOUSE_ACCOUNTS)
    assert roots == [*plain, *(RowRef(table="public.accounts", key=[a]) for a in WAREHOUSE_ACCOUNTS)]
    closure = engine_reference.closure(schema, fixture, roots, child_foreign_keys(schema, WAREHOUSE_ROOT_TABLES))
    tables = closure.fixture.tables
    assert {r["id"] for r in tables["public.accounts"]} == {*WAREHOUSE_ACCOUNTS, "buyer-07"}
    assert {r["id"] for r in tables["public.allocations"]} == {30151, 30152}
    assert [r["id"] for r in tables["public.sales_orders"]] == [3015]
    assert closure.row_count == 11


@pytest.mark.req("FR-29", "T-08")
def test_token_accounts_alone_are_no_reduction_roots() -> None:
    """Without a row named by the oracle there is no closure-first candidate to complete."""
    reference = load_manifest_reference(WAREHOUSE_DIR)
    assert reference.fixture is not None and reference.schema is not None
    roots = reduction_roots(reference.schema, reference.fixture, WAREHOUSE_ROOT_TABLES, {}, WAREHOUSE_ACCOUNTS)
    assert roots == []


@pytest.mark.req("FR-30", "T-09")
def test_the_oracle_variable_names_the_key_of_a_synthetic_witness_row() -> None:
    """Regression (BugCloneBench synthetic share): the generator invents its own keys (order 1), while
    the oracle exercises the row it names (``order_id: 1042``); the key value comes from the oracle."""
    schema = _schema()
    assert named_key_value(schema, "public.orders", {"order_id": 1042}) == 1042
    assert named_key_value(schema, "public.orders", {"order_id": "1042"}) == 1042
    assert named_key_value(schema, "public.orders", {"id": 7}) == 7
    assert named_key_value(schema, "public.orders", {}) is None
    assert named_key_value(schema, "public.orders", {"order_id": 1042, "id": 1100}) is None
    assert named_key_value(schema, "public.customers", {"order_id": 1042}) is None
    assert named_key_value(schema, "public.orders", {"order_id": True}) is None
    assert named_key_value(schema, "public.unknown", {"order_id": 1042}) is None


@pytest.mark.req("FR-30", "T-09")
def test_a_synthetic_row_is_rekeyed_with_every_reference_to_it() -> None:
    schema = _schema()
    fixture = Fixture(
        tables={
            "public.customers": [{"id": 1, "name": "Synthetic name 1", "contact_email": "a@example.test"}],
            "public.orders": [{"id": 1, "customer_id": 1, "product_id": 1, "ordered_quantity": 676}],
            "public.shipments": [{"id": 1, "order_id": 1, "quantity": 671}],
        }
    )
    rekeyed = rekey_row(schema, fixture, "public.orders", 1, 1042)
    assert rekeyed is not None
    assert [r["id"] for r in rekeyed.tables["public.orders"]] == [1042]
    assert [r["order_id"] for r in rekeyed.tables["public.shipments"]] == [1042]
    # other tables keep their own keys, and the input is not modified
    assert rekeyed.tables["public.customers"] == fixture.tables["public.customers"]
    assert rekeyed.tables["public.orders"][0]["customer_id"] == 1
    assert fixture.tables["public.orders"][0]["id"] == 1
    # the wanted key is taken by another row: no silent merge
    taken = Fixture(tables={"public.orders": [{"id": 1}, {"id": 1042}]})
    assert rekey_row(schema, taken, "public.orders", 1, 1042) is None
    assert rekey_row(schema, fixture, "public.orders", 99, 1042) is None


@pytest.mark.req("FR-30", "T-09")
def test_a_pinned_witness_requires_the_trigger_on_the_named_row() -> None:
    reference = load_manifest_reference(DEMO_DIR)
    trigger = reference.trigger[0]
    pinned = pin_witness(trigger, "id", 1042)
    assert pinned.id != trigger.id and pinned.scope_table == trigger.scope_table
    assert pinned.quantifier == "exists" and not pinned.negate
    doc = pinned.model_dump(mode="json")["predicate"]
    assert doc["kind"] == "and"
    assert doc["args"][0] == {
        "kind": "cmp",
        "left": {"kind": "col", "table": "public.orders", "column": "id"},
        "op": "eq",
        "right": {"kind": "lit", "value": 1042},
    }
    assert doc["args"][1] == trigger.model_dump(mode="json")["predicate"]


def _revenue() -> tuple[DatasetSchema, list[ScopedPredicate]]:
    root = REPO_ROOT / "examples" / "demo-data-only" / "reference"
    schema = DatasetSchema.model_validate_json((root / "dataset-schema.json").read_text(encoding="utf-8"))
    trigger = json.loads((root / "trigger.json").read_text(encoding="utf-8"))
    return schema, [ScopedPredicate.model_validate(p) for p in trigger]


@pytest.mark.req("FR-30", "T-09")
def test_a_witness_that_counts_child_rows_asks_for_that_many_rows() -> None:
    """The revenue trigger needs a paid order settled by more than one payment: at least two
    payment rows. A count under "or"/"not" or in a rule asks for nothing."""
    _, predicates = _revenue()
    targets = count_targets(predicates)
    assert [(t.table, t.min_rows) for t in targets] == [("public.payments", 2)]
    rule = predicates[0].model_copy(update={"quantifier": "forall"})
    assert count_targets([rule]) == []
    negated = predicates[0].model_copy(update={"negate": True})
    assert count_targets([negated]) == []
    either = predicates[0].model_dump(mode="json")
    either["predicate"] = {"kind": "or", "args": [either["predicate"]]}
    assert count_targets([ScopedPredicate.model_validate(either)]) == []


@pytest.mark.req("FR-30", "T-09")
def test_the_engine_synthesizes_the_revenue_trigger_with_the_counted_rows() -> None:
    """Regression (BugCloneBench revenue cases verified only on reference rows): the targeted
    solver kept the single planned payment and left count(payments) > 1 unsatisfied; with the
    row target the trigger holds on freshly generated rows."""
    from bugclone_domain.models.engine import CandidateGenerateInput
    from bugclone_engine.client import EngineClient

    argv = _engine_command()
    schema, predicates = _revenue()

    async def generate() -> Any:
        async with EngineClient.from_command(argv, timeout_s=120) as client:
            request = CandidateGenerateInput(
                schema=schema,
                predicates=predicates,
                targets=count_targets(predicates),
                seed=20260417,
                strategy="targeted",
                max_rows=200,
            )
            return await client.generate(request)

    result = asyncio.run(generate())
    assert not result.violations and not result.unsatisfied, (result.violations, result.unsatisfied)
    assert len(result.fixture.tables["public.payments"]) >= 2
