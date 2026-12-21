# SPDX-License-Identifier: Apache-2.0
"""NEEDS_INPUT and HYPOTHESIS_ONLY behaviour (FR-09, FR-08, T-03): ask, never invent."""

from __future__ import annotations

import copy

import pytest

from bugclone_analysis import analyze_case, hypothesis_confidence
from bugclone_domain.enums import ConfidenceClass, FactKind
from bugclone_domain.models.common import Locator
from bugclone_domain.models.evidence import Observation


def _fields(result):
    return {m.field: m for m in result.missing_inputs}


@pytest.mark.req("FR-09", "T-10")
async def test_missing_expected_asks_for_a_predicate(make_case, order_app, demo_openapi):
    case = make_case("Order looks wrong", expected=None, observed="Shipped 18 / Ordered 15")
    result, plan = await analyze_case(case=case, observations=[], app_spec=order_app, openapi=demo_openapi["order"])
    assert plan is None and result.verdict_hint == "NEEDS_INPUT"
    question = _fields(result)["expected"]
    assert question.blocking and "predicate" in question.question
    assert result.hypotheses == []


@pytest.mark.req("FR-09", "T-10")
async def test_unparseable_expected_is_not_guessed(make_case, order_app, demo_openapi):
    case = make_case("Order looks wrong", expected="it should be correct", observed="Shipped 18 / Ordered 15")
    result, plan = await analyze_case(case=case, observations=[], app_spec=order_app, openapi=demo_openapi["order"])
    assert plan is None
    assert "not a checkable predicate" in _fields(result)["expected"].question


@pytest.mark.req("FR-09", "T-10")
async def test_missing_path_parameter_is_asked_not_invented(make_case, order_app, demo_openapi):
    case = make_case("Order shipped more than ordered", expected="shipped <= ordered", observed="shipped > ordered")
    result, plan = await analyze_case(case=case, observations=[], app_spec=order_app, openapi=demo_openapi["order"])
    assert plan is None and result.verdict_hint == "NEEDS_INPUT"
    question = _fields(result)["variables.id"]
    assert question.blocking and "does not guess" in question.question


@pytest.mark.req("FR-09", "FR-19", "T-10")
async def test_path_parameter_from_observation_data(make_case, order_app, demo_openapi):
    case = make_case("Order shipped more than ordered", expected="shipped <= ordered", observed="shipped > ordered")
    obs = Observation(
        id="obs-net-1",
        case_id=case.case_id,
        source_artifact_id="art-har",
        locator=Locator(artifact_id="art-har", kind="event", event_id="e7"),
        fact_kind=FactKind.OBSERVED,
        text_sanitized="network request",
        confidence_class=ConfidenceClass.CONFIRMED,
        data={"method": "GET", "url": "http://localhost:8000/orders/77", "status": 200},
    )
    result, plan = await analyze_case(case=case, observations=[obs], app_spec=order_app, openapi=demo_openapi["order"])
    assert plan is not None, result.missing_inputs
    assert plan.oracle.variables == {"id": 77}


@pytest.mark.req("FR-09", "FR-45", "T-10")
async def test_missing_synthetic_account_is_asked(make_case, order_app, demo_openapi):
    # warehouse operations need an actor, but this AppSpec declares no synthetic accounts.
    case = make_case(
        "Two-step allocation over-allocates an order",
        description="Allocating 6 twice for order 3.",
        expected="allocated_quantity <= order_quantity",
    )
    result, plan = await analyze_case(case=case, observations=[], app_spec=order_app, openapi=demo_openapi["warehouse"])
    assert plan is None
    question = _fields(result)["actor.create_allocation"]
    assert "no synthetic accounts" in question.question


@pytest.mark.req("FR-09", "FR-45", "T-10")
async def test_ambiguous_actor_is_asked(make_case, warehouse_app, demo_openapi):
    document = copy.deepcopy(demo_openapi["warehouse"])
    document["paths"]["/orders/{order_id}/allocations"]["post"]["x-bugclone-roles"] = [
        "warehouse_operator",
        "test_admin",
    ]
    case = make_case(
        "Two-step allocation over-allocates an order",
        description="Allocating 6 twice for order 3.",
        expected="allocated_quantity <= order_quantity",
    )
    result, plan = await analyze_case(case=case, observations=[], app_spec=warehouse_app, openapi=document)
    assert plan is None
    assert "warehouse_operator, test_admin" in _fields(result)["actor.create_allocation"].question
    # Naming the role in the report resolves it.
    named = case.model_copy(update={"description": "As warehouse operator, allocating 6 twice for order 3."})
    _, plan = await analyze_case(case=named, observations=[], app_spec=warehouse_app, openapi=document)
    assert plan is not None and plan.oracle.requests["create_allocation"].actor == "warehouse_operator"


@pytest.mark.req("FR-09", "T-10")
async def test_required_body_field_without_example_is_asked(make_case, warehouse_app, demo_openapi):
    case = make_case(
        "Re-sent confirm_shipment is processed twice",
        description="For order 3 the client re-sent confirm_shipment.",
        expected="shipped_quantity <= order_quantity",
    )
    result, plan = await analyze_case(
        case=case, observations=[], app_spec=warehouse_app, openapi=demo_openapi["warehouse"]
    )
    assert plan is None
    question = _fields(result)["request.confirm_shipment.body.shipment_id"]
    assert question.blocking and "shipment_id" in question.question


@pytest.mark.req("FR-09", "FR-19", "T-10")
async def test_ambiguous_trigger_lists_documented_candidates(make_case, order_app, demo_openapi):
    document = copy.deepcopy(demo_openapi["order"])
    document["paths"]["/orders/{id}/express-ship"] = {
        "post": {
            "operationId": "ship_express",
            "summary": "Express shipment",
            "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "integer"}}],
            "requestBody": {"content": {"application/json": {"schema": {"type": "object"}, "example": {}}}},
            "responses": {"200": {"description": "ok"}},
        }
    }
    case = make_case("Order 42 shipped more than ordered", expected="shipped <= ordered")
    result, plan = await analyze_case(case=case, observations=[], app_spec=order_app, openapi=document)
    assert plan is None
    question = _fields(result)["trigger_operation"].question
    assert "ship_order" in question and "ship_express" in question
    assert "create_order" not in question


@pytest.mark.req("FR-09", "T-10")
async def test_unknown_fields_are_not_invented(make_case, order_app, demo_openapi):
    case = make_case("Order 42 is wrong", expected="refunded <= paid")
    result, plan = await analyze_case(case=case, observations=[], app_spec=order_app, openapi=demo_openapi["order"])
    assert plan is None
    assert "refunded, paid" in _fields(result)["predicate.refunded-le-paid"].question


@pytest.mark.req("FR-08", "FR-09", "T-03")
async def test_screenshot_only_case_is_hypothesis_only(make_case):
    case = make_case("Order page shows more shipped than ordered", expected="shipped <= ordered")
    screenshot = Observation(
        id="obs-shot-1",
        case_id=case.case_id,
        source_artifact_id="art-shot",
        locator=Locator(artifact_id="art-shot", kind="bbox", page=1),
        fact_kind=FactKind.OBSERVED,
        text_sanitized="Shipped 18 / Ordered 15",
        confidence_class=ConfidenceClass.LIKELY,
        extractor="ocr",
    )
    unlocated = Observation(
        id="obs-claim",
        case_id=case.case_id,
        fact_kind=FactKind.REPORTED,
        text_sanitized="the bug happens every time",
        confidence_class=ConfidenceClass.CONFIRMED,
    )
    result, plan = await analyze_case(case=case, observations=[screenshot, unlocated])
    assert plan is None
    assert result.verdict_hint == "HYPOTHESIS_ONLY"
    assert "source" in _fields(result)
    (hypothesis,) = result.hypotheses
    assert "obs-shot-1" in hypothesis.evidence_refs
    assert hypothesis_confidence(result)[hypothesis.id] == ConfidenceClass.LIKELY
    # FR-08: a CONFIRMED claim without a locator is downgraded.
    claim = next(o for o in result.observations if o.id == "obs-claim")
    assert claim.confidence_class == ConfidenceClass.LIKELY
    assert any("downgraded" in w for w in result.warnings)
    # Case statements are REPORTED facts, never CONFIRMED.
    reported = [o for o in result.observations if o.id.startswith("case-")]
    assert reported and all(
        o.fact_kind == FactKind.REPORTED and o.confidence_class == ConfidenceClass.UNCERTAIN for o in reported
    )


@pytest.mark.req("FR-09", "T-10")
async def test_observation_from_another_case_is_ignored(make_case):
    case = make_case("x", expected="shipped <= ordered")
    foreign = Observation(id="obs-x", case_id="other", fact_kind=FactKind.OBSERVED, text_sanitized="GET /orders/9")
    result, _ = await analyze_case(case=case, observations=[foreign])
    assert all(o.id != "obs-x" for o in result.observations)
    assert any("another case" in w for w in result.warnings)
