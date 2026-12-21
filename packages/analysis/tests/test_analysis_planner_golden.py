# SPDX-License-Identifier: Apache-2.0
"""Golden planner tests for the four demo applications (guide §8)."""

from __future__ import annotations

import json

import pytest

from bugclone_analysis import analyze_case, hypothesis_confidence
from bugclone_domain.compile import compile_executable_plan
from bugclone_domain.enums import ConfidenceClass
from bugclone_domain.models.oracle import (
    CommandAction,
    CommandExitCheck,
    CompareCheck,
    HttpAction,
    HttpStatusCheck,
    NoMarkerCheck,
    SqlValueCheck,
)


def _checks(plan, kind):
    return [c for c in plan.oracle.expected if isinstance(c, kind)]


@pytest.mark.req("FR-19", "FR-20", "T-17")
async def test_order_system_overshipment_plan(make_case, order_app, order_source, demo_openapi):
    case = make_case(
        "Order shipped more than ordered",
        description="Shipping order 42 in two steps (10, then 8) is accepted; /ui/orders/42 shows Shipped 18 / Ordered 15.",
        expected="shipped <= ordered",
        observed="Shipped 18 / Ordered 15",
    )
    result, plan = await analyze_case(
        case=case,
        observations=[],
        app_spec=order_app,
        openapi=demo_openapi["order"],
        source_dir=order_source,
        commit=None,
        caller=None,
        budget=None,
    )
    assert result.verdict_hint == "PLAN_READY", result.missing_inputs
    assert plan is not None and result.proposed_plan_id == plan.plan_id
    oracle = plan.oracle
    assert set(oracle.requests) == {"get_order", "ship_order"}
    ship = oracle.requests["ship_order"]
    assert (ship.method, ship.path, ship.service, ship.body) == ("POST", "/orders/{id}/ship", "api", {"quantity": 10})
    assert oracle.variables == {"id": 42}
    # Two-step shipment is reproduced by repeating the trigger.
    assert [a.request for a in oracle.actions if isinstance(a, HttpAction)] == ["ship_order", "ship_order"]
    (invariant,) = _checks(plan, CompareCheck)
    assert invariant.id == "inv-shipped-le-ordered"
    assert (invariant.left.ref, invariant.left.path, invariant.operator) == ("get_order", "$.shipped", "le")
    assert (invariant.right.ref, invariant.right.path) == ("get_order", "$.ordered")
    (trigger_status,) = _checks(plan, HttpStatusCheck)
    assert trigger_status.request == "ship_order" and set(trigger_status.one_of or []) == {200, 409, 422}
    assert [c.request for c in oracle.preconditions] == ["get_order"]
    ref = oracle.reference_failure
    assert ref.category == "invariant_violation" and ref.predicate == "shipped > ordered"
    assert ref.operation_id == "ship_order" and "inv-shipped-le-ordered" in ref.failed_check_ids
    assert oracle.negative_control is not None and oracle.negative_control.fixture_ref == "generated:negative"
    assert "$.created_at" in oracle.normalization.dynamic_fields
    # The oracle is valid and compiles; get_order is re-observed after the actions.
    _, executable = compile_executable_plan(oracle)
    assert [a.request for a in executable.observe if isinstance(a, HttpAction)] == ["get_order"]
    assert plan.provenance.planner == "deterministic"
    # Deterministic: same inputs -> same plan id.
    _, again = await analyze_case(
        case=case, observations=[], app_spec=order_app, openapi=demo_openapi["order"], source_dir=order_source
    )
    assert again is not None and again.plan_id == plan.plan_id
    # Code anchors point at the FastAPI route of the trigger (file:line@commit, verified).
    assert any(r.path == "app/main.py" and r.verified and r.symbol == "ship_order" for r in result.code_refs)
    assert hypothesis_confidence(result)[result.hypotheses[0].id] == ConfidenceClass.UNCERTAIN


@pytest.mark.req("FR-19", "T-17")
async def test_demo_api_status_and_error_marker_plan(make_case, api_app, api_source, demo_openapi):
    case = make_case(
        "Invoice total fails with HTTP 500",
        expected="GET /invoices/{id}/total returns 200",
        observed="GET /invoices/7/total returned 500 TOTAL_OVERFLOW when a line has NULL discount",
        category="api",
    )
    result, plan = await analyze_case(
        case=case, observations=[], app_spec=api_app, openapi=demo_openapi["api"], source_dir=api_source
    )
    assert result.verdict_hint == "PLAN_READY", result.missing_inputs
    assert plan is not None
    oracle = plan.oracle
    assert oracle.variables == {"id": 7}
    status = [c for c in _checks(plan, HttpStatusCheck) if c.request == "get_invoice_total"]
    assert len(status) == 1 and status[0].equals == 200
    (marker,) = _checks(plan, NoMarkerCheck)
    assert (marker.marker, marker.source, marker.request) == ("TOTAL_OVERFLOW", "response", "get_invoice_total")
    assert [c.request for c in oracle.preconditions] == ["get_invoice"]  # the invoice exists
    assert [a.request for a in oracle.actions] == ["get_invoice_total"]
    ref = oracle.reference_failure
    assert (ref.category, ref.http_status, ref.error_code) == ("http_error", 500, "TOTAL_OVERFLOW")
    assert ref.predicate == "status == 500" and "TOTAL_OVERFLOW" in ref.stable_markers
    compile_executable_plan(oracle)
    assert hypothesis_confidence(result)[result.hypotheses[0].id] == ConfidenceClass.LIKELY
    # Express route + the error-code literal are anchored in the source.
    paths = {(r.path, r.excerpt) for r in result.code_refs}
    assert any(p == "src/app.js" and "TOTAL_OVERFLOW" in (e or "") for p, e in paths)
    assert any(p == "src/app.js" and "/invoices/:id/total" in (e or "") for p, e in paths)


@pytest.mark.req("FR-19", "FR-44", "T-17")
async def test_data_only_sql_aggregate_plan(make_case, data_app, data_source):
    case = make_case(
        "Customer revenue report double counts orders",
        expected="customer_revenue.revenue == sum(orders.amount)",
        observed="Orders with two payments are counted twice in customer_revenue",
        category="data",
    )
    result, plan = await analyze_case(case=case, observations=[], app_spec=data_app, source_dir=data_source)
    assert result.verdict_hint == "PLAN_READY", result.missing_inputs
    assert plan is not None
    oracle = plan.oracle
    assert oracle.requests == {} and len(oracle.sql_observations) == 1
    ((name, observation),) = oracle.sql_observations.items()
    assert observation.service == "db" and observation.max_rows == 1
    assert observation.sql == (
        'SELECT COUNT(*) AS violations FROM "customer_revenue" p WHERE p."revenue" IS DISTINCT FROM '
        '(SELECT COALESCE(SUM(c."amount"), 0) FROM "orders" c WHERE c."customer_id" = p."customer_id")'
    )
    (check,) = _checks(plan, SqlValueCheck)
    assert (check.observation, check.path, check.operator, check.value) == (name, "$[0].violations", "eq", 0)
    assert plan.fixture_strategy.root_tables == ["orders", "customer_revenue"]
    assert oracle.reference_failure.predicate == "customer_revenue.revenue != sum(orders.amount)"
    compile_executable_plan(oracle)


@pytest.mark.req("FR-19", "FR-44", "T-17")
async def test_data_only_approved_command_oracle(make_case, data_app, data_source):
    case = make_case(
        "Revenue report regression",
        expected="tests/test_report.py passes",
        observed="test_revenue_counts_each_order_once fails on the report query",
        category="data",
    )
    result, plan = await analyze_case(case=case, observations=[], app_spec=data_app, source_dir=data_source)
    assert result.verdict_hint == "PLAN_READY", result.missing_inputs
    assert plan is not None
    oracle = plan.oracle
    assert list(oracle.commands) == ["report-tests"]
    assert oracle.commands["report-tests"].argv == ["pytest", "-q", "tests/test_report.py"]
    assert [a.command for a in oracle.actions if isinstance(a, CommandAction)] == ["report-tests"]
    (check,) = _checks(plan, CommandExitCheck)
    assert (check.command, check.equals) == ("report-tests", 0)
    ref = oracle.reference_failure
    assert ref.category == "command_failure" and ref.stable_markers == ["test_revenue_counts_each_order_once"]
    compile_executable_plan(oracle)


@pytest.mark.req("FR-19", "FR-45", "T-17")
async def test_warehouse_two_step_allocation_plan(make_case, warehouse_app, demo_openapi):
    case = make_case(
        "Two-step allocation over-allocates an order",
        description="Allocating 6 and then 6 again for order 3 (order_quantity 10) succeeds.",
        expected="allocated_quantity <= order_quantity",
        observed="allocated_quantity is 12 while order_quantity is 10",
    )
    result, plan = await analyze_case(
        case=case, observations=[], app_spec=warehouse_app, openapi=demo_openapi["warehouse"]
    )
    assert result.verdict_hint == "PLAN_READY", result.missing_inputs
    assert plan is not None
    oracle = plan.oracle
    alloc = oracle.requests["create_allocation"]
    assert alloc.actor == "warehouse_operator" and alloc.body == {"quantity": 6}
    assert oracle.requests["get_order"].actor == "warehouse_operator"  # reuses the trigger's role
    assert oracle.variables == {"order_id": 3}
    assert [a.request for a in oracle.actions] == ["create_allocation", "create_allocation"]
    (invariant,) = _checks(plan, CompareCheck)
    assert (invariant.left.path, invariant.operator, invariant.right.path) == (
        "$.allocated_quantity",
        "le",
        "$.order_quantity",
    )
    assert "create_order" not in oracle.requests and "confirm_shipment" not in oracle.requests
    assert "$.updated_at" in oracle.normalization.dynamic_fields
    # No credential headers are ever written into the plan; actors are injected at run time.
    assert all(not spec.headers for spec in oracle.requests.values())
    compile_executable_plan(oracle)


@pytest.mark.req("FR-19", "FR-45", "T-17")
async def test_warehouse_resent_confirm_shipment_plan(make_case, warehouse_app, demo_openapi):
    case = make_case(
        "Re-sent confirm_shipment is processed twice",
        description='For order 3 the client re-sent confirm_shipment with shipment_id: "SH-1" after a timeout.',
        expected="shipped_quantity <= order_quantity",
        observed="shipped_quantity is 20 for order_quantity 10",
    )
    result, plan = await analyze_case(
        case=case, observations=[], app_spec=warehouse_app, openapi=demo_openapi["warehouse"]
    )
    assert result.verdict_hint == "PLAN_READY", result.missing_inputs
    assert plan is not None
    oracle = plan.oracle
    confirm = oracle.requests["confirm_shipment"]
    assert confirm.body == {"shipment_id": "SH-1"} and confirm.actor == "warehouse_operator"
    assert [a.request for a in oracle.actions] == ["confirm_shipment", "confirm_shipment"]
    assert json.loads(plan.model_dump_json())["oracle"]["reference_failure"]["operation_id"] == "confirm_shipment"
    compile_executable_plan(oracle)
