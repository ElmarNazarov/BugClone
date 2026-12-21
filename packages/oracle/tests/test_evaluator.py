# SPDX-License-Identifier: Apache-2.0
"""DefaultOracleEvaluator: outcomes per Master §6.5/§7.1/§7.6 (FR-21, FR-22, FR-24, T-11, T-12)."""

from __future__ import annotations

from typing import Any

import pytest

from bugclone_domain.enums import OracleOutcome
from bugclone_domain.models.oracle import OracleSpec
from bugclone_domain.protocols import OracleEvaluator
from bugclone_oracle import (
    INFRA_OUTCOMES,
    DefaultOracleEvaluator,
    classify_error,
    reference_from_result,
)
from bugclone_oracle.testing import command_obs, http_obs, make_receipt, sql_obs, ui_obs

EVALUATOR = DefaultOracleEvaluator()


def _spec(data: dict[str, Any], **changes: Any) -> OracleSpec:
    return OracleSpec.model_validate({**data, **changes})


@pytest.mark.req("FR-21", "FR-24")
def test_evaluator_implements_the_domain_protocol() -> None:
    assert isinstance(EVALUATOR, OracleEvaluator)


@pytest.mark.req("FR-21", "FR-22", "T-13")
def test_matched_failure_against_declared_reference(order_spec: OracleSpec, order_receipt: Any) -> None:
    result = EVALUATOR.evaluate_sync(order_spec, order_receipt(), None, run_index=2)
    assert result.outcome == OracleOutcome.MATCHED_FAILURE
    assert result.preconditions_pass and result.infrastructure_ok
    assert result.run_index == 2 and result.run_id == "run-1"
    assert result.reference_signature_id is None
    assert [(a.id, a.phase, a.passed) for a in result.assertions] == [
        ("pre-1", "precondition", True),
        ("rule-1", "expected", True),
        ("rule-2", "expected", False),
        ("rule-3", "expected", False),
    ]
    violated = {a.id: a for a in result.assertions}
    assert violated["rule-2"].actual == {"left": -80, "right": 0}
    assert violated["rule-2"].message == "violated: response.create_order.$.total ge 0"
    assert violated["rule-3"].actual == 1
    signature = result.observed_signature
    assert signature is not None
    assert signature.kind == "invariant_violation"
    assert signature.operation_id == "createOrder"
    assert signature.failed_check_ids == ["rule-2", "rule-3"]
    assert signature.predicate == "rule-2: response.create_order.$.total ge 0 AND rule-3: sql(negative_orders)$[0] eq 0"
    assert result.duration_ms == 250
    assert "failure signature matches the declared reference failure" in result.notes


@pytest.mark.req("FR-21", "FR-22")
def test_matched_failure_against_baseline_reference(order_spec: OracleSpec, order_receipt: Any) -> None:
    baseline = EVALUATOR.evaluate_sync(order_spec, order_receipt(run_id="base"), None)
    reference = reference_from_result(baseline, run_id="base", provenance="baseline")
    replay = EVALUATOR.evaluate_sync(
        order_spec, order_receipt(run_id="r2", order_id="11111111-2222-4333-8444-555555555555", total=-5), reference
    )
    assert replay.outcome == OracleOutcome.MATCHED_FAILURE
    assert replay.reference_signature_id == reference.signature_id
    assert replay.observed_signature is not None
    assert replay.observed_signature.signature_id() == reference.signature_id


@pytest.mark.req("FR-21", "FR-26")
def test_pass_when_the_bug_is_absent(order_spec: OracleSpec, order_receipt: Any) -> None:
    result = EVALUATOR.evaluate_sync(order_spec, order_receipt(total=80), None, is_negative_control=True)
    assert result.outcome == OracleOutcome.PASS
    assert result.is_negative_control
    assert result.observed_signature is None
    assert all(a.passed for a in result.assertions)


@pytest.mark.req("FR-21", "FR-25", "T-12", "G-03")
def test_t12_server_error_on_a_different_endpoint_is_a_different_failure(order_spec_data: dict[str, Any]) -> None:
    order_spec_data["requests"]["recommendations"] = {"method": "GET", "path": "/recommendations"}
    order_spec_data["actions"].append({"kind": "http", "request": "recommendations"})
    spec = OracleSpec.model_validate(order_spec_data)
    receipt = make_receipt(
        http=[
            http_obs("health", 200, {"ok": True}, phase="setup"),
            http_obs("create_order", 201, {"id": "x", "total": 80}, operation_id="createOrder"),
            http_obs("recommendations", 500, {"error": {"code": "RECS_DOWN"}}, path="/recommendations"),
        ],
        sql=[sql_obs("negative_orders", [{"n": 0}])],
        reached_actions=2,
        total_actions=2,
    )
    result = EVALUATOR.evaluate_sync(spec, receipt, None)
    assert result.outcome == OracleOutcome.DIFFERENT_FAILURE
    signature = result.observed_signature
    assert signature is not None
    assert signature.kind == "http_error"
    assert signature.operation_id == "GET /recommendations"
    assert signature.failed_check_ids == ["server-error:recommendations"]
    assert (signature.http_status, signature.error_code) == (500, "RECS_DOWN")
    assert any(n.startswith("kind differs") for n in result.notes)
    assert any(n.startswith("operation differs") for n in result.notes)


@pytest.mark.req("FR-21", "FR-25", "T-12")
def test_t12_server_error_on_the_same_endpoint_with_a_different_symptom(
    order_spec: OracleSpec, order_receipt: Any
) -> None:
    receipt = order_receipt(status=500, body={"error": {"code": "DB_UNAVAILABLE"}}, negatives=0)
    result = EVALUATOR.evaluate_sync(order_spec, receipt, None)
    assert result.outcome == OracleOutcome.DIFFERENT_FAILURE
    assert result.observed_signature is not None
    assert result.observed_signature.failed_check_ids == ["rule-1"]
    assert any("rule-2 unresolved" in n for n in result.notes)
    assert all(a.id != "rule-2" for a in result.assertions), "unresolved checks are not reported as violations"


@pytest.mark.req("FR-21", "NFR-22", "T-11", "G-03")
@pytest.mark.parametrize(
    ("receipt_kwargs", "outcome"),
    [
        ({"infra": {"timed_out": True}}, OracleOutcome.TIMEOUT),
        ({"infra": {"cancelled": True, "timed_out": True}}, OracleOutcome.CANCELLED),
        ({"infra": {"policy_denied": True}}, OracleOutcome.POLICY_DENIED),
        ({"infra": {"runner_ok": False}}, OracleOutcome.INFRA_ERROR),
        ({"infra": {"target_healthy": False}}, OracleOutcome.INFRA_ERROR),
        ({"infra": {"errors": ["docker: no space left on device"]}}, OracleOutcome.INFRA_ERROR),
        ({"http_error": "connection_refused"}, OracleOutcome.INFRA_ERROR),
        ({"http_error": "timeout"}, OracleOutcome.TIMEOUT),
        ({"http_error": "policy_denied"}, OracleOutcome.POLICY_DENIED),
        ({"sql_error": "canceling statement due to statement timeout"}, OracleOutcome.TIMEOUT),
        ({"sql_error": "connection lost"}, OracleOutcome.INFRA_ERROR),
    ],
)
def test_infrastructure_outcomes_never_match(
    order_spec: OracleSpec, order_receipt: Any, receipt_kwargs: dict[str, Any], outcome: OracleOutcome
) -> None:
    overrides: dict[str, Any] = {}
    if "infra" in receipt_kwargs:
        overrides["infra"] = receipt_kwargs["infra"]
    if "http_error" in receipt_kwargs:
        overrides["http"] = [
            http_obs("health", 200, {}, phase="setup"),
            http_obs("create_order", None, None, error=receipt_kwargs["http_error"]),
        ]
    if "sql_error" in receipt_kwargs:
        overrides["sql"] = [sql_obs("negative_orders", [], error=receipt_kwargs["sql_error"])]
    result = EVALUATOR.evaluate_sync(order_spec, order_receipt(**overrides), None)
    assert result.outcome == outcome
    assert outcome in INFRA_OUTCOMES
    assert not result.infrastructure_ok
    assert result.observed_signature is None
    assert result.assertions == []
    assert result.notes


COMMAND_SPEC: dict[str, Any] = {
    "oracle_id": "unit-total",
    "commands": {
        "unit": {"command_id": "unit-total", "argv": ["pytest", "-q", "tests/test_total.py"], "service": "api"},
    },
    "actions": [{"kind": "command", "command": "unit"}],
    "expected": [{"kind": "command_exit", "command": "unit", "equals": 0}],
    "reference_failure": {
        "category": "command_failure",
        "predicate": "test_total asserts a non-negative total",
        "stable_markers": ["AssertionError: total -80 < 0"],
        "failed_check_ids": ["rule-1"],
        "operation_id": "command:unit",
    },
}


@pytest.mark.req("FR-21", "NFR-22", "T-11")
def test_t11_command_failing_on_an_unrelated_timeout_is_timeout_never_a_match() -> None:
    spec = OracleSpec.model_validate(COMMAND_SPEC)
    receipt = make_receipt(
        commands=[
            command_obs(
                "unit",
                1,
                phase="actions",
                stderr="E   httpx.ConnectTimeout: timed out while connecting to db:5432",
            )
        ],
        reached_actions=1,
        total_actions=1,
    )
    result = EVALUATOR.evaluate_sync(spec, receipt, None)
    assert result.outcome == OracleOutcome.TIMEOUT
    assert not result.infrastructure_ok
    assert result.observed_signature is None


@pytest.mark.req("FR-21", "T-11")
def test_command_failure_with_the_reference_marker_matches() -> None:
    spec = OracleSpec.model_validate(COMMAND_SPEC)
    receipt = make_receipt(
        commands=[command_obs("unit", 1, phase="actions", stdout="E   AssertionError: total -80 < 0\n1 failed")],
        reached_actions=1,
        total_actions=1,
    )
    result = EVALUATOR.evaluate_sync(spec, receipt, None)
    assert result.outcome == OracleOutcome.MATCHED_FAILURE
    assert result.observed_signature is not None
    assert result.observed_signature.stable_markers == ["AssertionError: total -80 < 0"]
    assert result.observed_signature.operation_id == "command:unit"

    other = make_receipt(
        commands=[command_obs("unit", 1, phase="actions", stdout="E   KeyError: 'sku'")],
        reached_actions=1,
        total_actions=1,
    )
    assert EVALUATOR.evaluate_sync(spec, other, None).outcome == OracleOutcome.DIFFERENT_FAILURE


@pytest.mark.req("FR-21", "T-11")
def test_timeout_symptom_declared_by_the_reference_is_evidence_not_infra() -> None:
    data = {
        **COMMAND_SPEC,
        "reference_failure": {**COMMAND_SPEC["reference_failure"], "stable_markers": ["ReadTimeout"]},
    }
    spec = OracleSpec.model_validate(data)
    receipt = make_receipt(
        commands=[command_obs("unit", 1, phase="actions", stderr="httpx.ReadTimeout: read timed out")],
        reached_actions=1,
        total_actions=1,
    )
    assert EVALUATOR.evaluate_sync(spec, receipt, None).outcome == OracleOutcome.MATCHED_FAILURE


@pytest.mark.req("FR-21", "FR-25")
def test_failed_preconditions_are_inconclusive(order_spec: OracleSpec, order_receipt: Any) -> None:
    result = EVALUATOR.evaluate_sync(order_spec, order_receipt(health=503), None)
    assert result.outcome == OracleOutcome.INCONCLUSIVE
    assert not result.preconditions_pass
    assert result.observed_signature is None
    assert [(a.id, a.passed) for a in result.assertions] == [("pre-1", False)]
    assert any("preconditions not satisfied: pre-1" in n for n in result.notes)


@pytest.mark.req("FR-21", "FR-25")
def test_preconditions_not_required_by_policy(order_spec_data: dict[str, Any], order_receipt: Any) -> None:
    spec = _spec(order_spec_data, match={"require_preconditions": False})
    result = EVALUATOR.evaluate_sync(spec, order_receipt(health=503), None)
    assert result.outcome == OracleOutcome.MATCHED_FAILURE
    assert not result.preconditions_pass


@pytest.mark.req("FR-21")
def test_setup_server_error_fails_preconditions(order_spec_data: dict[str, Any], order_receipt: Any) -> None:
    order_spec_data["preconditions"] = []
    spec = OracleSpec.model_validate(order_spec_data)
    # the compiler adds no implicit precondition, so only the implicit 5xx rule guards the setup phase
    result = EVALUATOR.evaluate_sync(spec, order_receipt(health=502), None)
    assert result.outcome == OracleOutcome.INCONCLUSIVE
    assert any("server-error:health" in n for n in result.notes)


@pytest.mark.req("FR-21", "FR-25")
def test_unreached_actions_and_failed_ui_steps_are_inconclusive(order_spec: OracleSpec, order_receipt: Any) -> None:
    result = EVALUATOR.evaluate_sync(order_spec, order_receipt(reached_actions=0), None)
    assert result.outcome == OracleOutcome.INCONCLUSIVE
    assert any("reached 0/1 actions" in n for n in result.notes)


@pytest.mark.req("FR-21", "TH-16")
def test_oracle_with_unsafe_sql_is_policy_denied(order_spec_data: dict[str, Any], order_receipt: Any) -> None:
    order_spec_data["sql_observations"]["negative_orders"]["sql"] = "DELETE FROM orders WHERE total < %(zero)s"
    result = EVALUATOR.evaluate_sync(OracleSpec.model_validate(order_spec_data), order_receipt(), None)
    assert result.outcome == OracleOutcome.POLICY_DENIED
    assert result.assertions == []
    assert any("SQL guard" in n for n in result.notes)


@pytest.mark.req("FR-21", "NFR-22")
def test_oracle_with_unsafe_regex_is_inconclusive(order_spec_data: dict[str, Any], order_receipt: Any) -> None:
    order_spec_data["expected"].append(
        {
            "kind": "compare",
            "left": {"source": "response", "ref": "create_order", "path": "$.id"},
            "operator": "matches",
            "right": {"source": "literal", "value": "(a+)+$"},
        }
    )
    result = EVALUATOR.evaluate_sync(OracleSpec.model_validate(order_spec_data), order_receipt(), None)
    assert result.outcome == OracleOutcome.INCONCLUSIVE
    assert any("oracle spec is invalid" in n for n in result.notes)


@pytest.mark.req("FR-22", "TH-12")
def test_tampered_reference_is_rejected(order_spec: OracleSpec, order_receipt: Any) -> None:
    baseline = EVALUATOR.evaluate_sync(order_spec, order_receipt(), None)
    reference = reference_from_result(baseline, run_id="run-1", provenance="baseline")
    forged = reference.model_copy(update={"signature": reference.signature.model_copy(update={"kind": "exception"})})
    result = EVALUATOR.evaluate_sync(order_spec, order_receipt(), forged)
    assert result.outcome == OracleOutcome.INCONCLUSIVE
    assert any("reference rejected" in n for n in result.notes)


@pytest.mark.req("FR-21")
async def test_async_evaluate_matches_sync(order_spec: OracleSpec, order_receipt: Any) -> None:
    receipt = order_receipt()
    assert await EVALUATOR.evaluate(order_spec, receipt, None) == EVALUATOR.evaluate_sync(order_spec, receipt, None)


@pytest.mark.req("FR-21", "NFR-20")
def test_receipt_notes_and_evidence(order_spec: OracleSpec, order_receipt: Any) -> None:
    receipt = order_receipt(
        infra={"blocked_egress_attempts": 2}, truncated=True, evidence_refs=["ev-1", "ev-2", "ev-1"]
    )
    result = EVALUATOR.evaluate_sync(order_spec, receipt, None)
    assert result.outcome == OracleOutcome.MATCHED_FAILURE
    assert result.evidence_refs == ["ev-1", "ev-2"]
    assert any("blocked egress" in n for n in result.notes)
    assert any("truncated" in n for n in result.notes)


@pytest.mark.req("FR-21")
@pytest.mark.parametrize(
    ("error", "outcome"),
    [
        ("timeout", OracleOutcome.TIMEOUT),
        ("read timed out", OracleOutcome.TIMEOUT),
        ("policy_denied", OracleOutcome.POLICY_DENIED),
        ("cancelled", OracleOutcome.CANCELLED),
        ("connection_refused", OracleOutcome.INFRA_ERROR),
        ("dns", OracleOutcome.INFRA_ERROR),
    ],
)
def test_classify_error(error: str, outcome: OracleOutcome) -> None:
    assert classify_error(error) == outcome


# ------------------------------------------------------------------------------ every check kind
KINDS_SPEC: dict[str, Any] = {
    "oracle_id": "all-kinds",
    "requests": {
        "get_order": {"method": "GET", "path": "/orders/{order_id}", "operation_id": "getOrder"},
        "list_orders": {"method": "GET", "path": "/orders", "operation_id": "listOrders"},
    },
    "sql_observations": {
        "order_row": {"sql": "SELECT id, total, status FROM orders WHERE id = %(id)s", "params": {"id": 1}}
    },
    "commands": {
        "report": {"command_id": "report", "argv": ["python", "report.py"], "service": "api", "expects_json": True}
    },
    "variables": {"order_id": 1, "expected_total": 80},
    "actions": [
        {"kind": "http", "request": "get_order", "save_as": "order"},
        {"kind": "http", "request": "list_orders"},
        {
            "kind": "ui",
            "steps": [
                {"action": "goto", "url": "/orders/1"},
                {"action": "expect_text", "target": {"testid": "total"}},
                {"action": "expect_visible", "target": {"role": "alert"}},
            ],
        },
    ],
    "observe": [{"kind": "sql_observe", "observation": "order_row"}, {"kind": "command", "command": "report"}],
    "expected": [],
    "reference_failure": {"category": "invariant_violation", "predicate": "p", "operation_id": "getOrder"},
    "normalization": {"patterns": ["uuid", "timestamp"], "dynamic_fields": ["$.updated_at"]},
}


def _kinds_receipt(**overrides: Any) -> Any:
    fields: dict[str, Any] = {
        "http": [
            http_obs(
                "get_order",
                200,
                {
                    "id": 1,
                    "total": 80,
                    "status": "paid",
                    "ref": "9b2f3c4d-1111-4222-8333-444455556666",
                    "updated_at": "2026-01-01T00:00:00Z",
                    "items": [{"sku": "A", "qty": 2}],
                },
                operation_id="getOrder",
            ),
            http_obs("list_orders", 200, None, text="plain text listing"),
        ],
        "ui": [
            ui_obs(2, 0, "goto"),
            ui_obs(2, 1, "expect_text", text="$80.00"),
            ui_obs(2, 2, "expect_visible", visible=False),
        ],
        "sql": [sql_obs("order_row", [{"id": 1, "total": 80, "status": "paid"}])],
        "commands": [command_obs("report", 0, json_body={"orders": 1, "negative": 0})],
        "logs": {"api": "INFO started\nINFO GET /orders/1 200"},
        "variables": {"order": {"id": 1, "total": 80}},
        "reached_actions": 3,
        "total_actions": 3,
    }
    fields.update(overrides)
    return make_receipt(**fields)


def _single(check: dict[str, Any], receipt: Any = None) -> tuple[str, Any]:
    spec = OracleSpec.model_validate({**KINDS_SPEC, "expected": [check]})
    result = EVALUATOR.evaluate_sync(spec, receipt if receipt is not None else _kinds_receipt(), None)
    expected = [a for a in result.assertions if a.phase == "expected"]
    if result.outcome in (OracleOutcome.PASS, OracleOutcome.INCONCLUSIVE) and not expected:
        return ("unresolved" if result.outcome == OracleOutcome.INCONCLUSIVE else "passed"), None
    assert len(expected) == 1, result
    return ("passed" if expected[0].passed else "failed"), expected[0].actual


def _ref(source: str, ref: str | None = None, path: str | None = None, value: Any = None) -> dict[str, Any]:
    return {"source": source, "ref": ref, "path": path, "value": value}


@pytest.mark.req("FR-21", "FR-22", "FR-23")
@pytest.mark.parametrize(
    ("check", "status", "actual"),
    [
        ({"kind": "http_status", "request": "get_order"}, "passed", 200),
        ({"kind": "http_status", "request": "get_order", "equals": 404}, "failed", 200),
        ({"kind": "http_status", "request": "get_order", "one_of": [200, 204]}, "passed", 200),
        ({"kind": "json_field", "request": "get_order", "path": "$.status", "equals": "paid"}, "passed", "paid"),
        ({"kind": "json_field", "request": "get_order", "path": "$.status", "equals": "open"}, "failed", "paid"),
        ({"kind": "json_field", "request": "get_order", "path": "$.coupon", "exists": False}, "passed", "<absent>"),
        ({"kind": "json_field", "request": "get_order", "path": "$.coupon", "exists": True}, "failed", "<absent>"),
        (
            {"kind": "json_field", "request": "get_order", "path": "$.items[0]", "equals": {"sku": "A", "qty": 2.0}},
            "passed",
            {"sku": "A", "qty": 2},
        ),
        ({"kind": "json_field", "request": "list_orders", "path": "$.x", "exists": True}, "failed", "<absent>"),
        (
            {
                "kind": "compare",
                "left": _ref("var", "expected_total"),
                "operator": "eq",
                "right": _ref("response", "get_order", "$.total"),
            },
            "passed",
            {"left": 80, "right": 80},
        ),
        (
            {
                "kind": "compare",
                "left": _ref("var", "order", "$.total"),
                "operator": "eq",
                "right": _ref("sql", "order_row", "$[0].total"),
            },
            "passed",
            {"left": 80, "right": 80},
        ),
        (
            {
                "kind": "compare",
                "left": _ref("status", "get_order"),
                "operator": "lt",
                "right": _ref("literal", value=300),
            },
            "passed",
            {"left": 200, "right": 300},
        ),
        (
            {
                "kind": "compare",
                "left": _ref("command", "report", "$.negative"),
                "operator": "eq",
                "right": _ref("literal", value=0),
            },
            "passed",
            {"left": 0, "right": 0},
        ),
        (
            {
                "kind": "compare",
                "left": _ref("response", "list_orders"),
                "operator": "contains",
                "right": _ref("literal", value="listing"),
            },
            "passed",
            {"left": "plain text listing", "right": "listing"},
        ),
        (
            {
                "kind": "compare",
                "left": _ref("ui", "total"),
                "operator": "matches",
                "right": _ref("literal", value=r"^\$[0-9]+\.[0-9]{2}$"),
            },
            "passed",
            {"left": "$80.00", "right": r"^\$[0-9]+\.[0-9]{2}$"},
        ),
        (
            {
                "kind": "compare",
                "left": _ref("ui", "2:2", "$.visible"),
                "operator": "eq",
                "right": _ref("literal", value=False),
            },
            "passed",
            {"left": False, "right": False},
        ),
        (
            {
                "kind": "compare",
                "left": _ref("response", "get_order"),
                "operator": "eq",
                "right": _ref(
                    "literal",
                    value={
                        "id": 1,
                        "total": 80,
                        "status": "paid",
                        "ref": "00000000-0000-4000-8000-000000000000",
                        "updated_at": "x",
                        "items": [{"sku": "A", "qty": 2}],
                    },
                ),
            },
            "passed",
            None,
        ),
        (
            {"kind": "sql_value", "observation": "order_row", "path": "$[0].total", "operator": "ge", "value": 0},
            "passed",
            80,
        ),
        (
            {
                "kind": "sql_value",
                "observation": "order_row",
                "path": "$[0]",
                "operator": "eq",
                "value": {"id": 1, "total": 80, "status": "paid"},
            },
            "passed",
            {"id": 1, "total": 80, "status": "paid"},
        ),
        (
            {"kind": "sql_value", "observation": "order_row", "path": "$[1]", "operator": "eq", "value": 0},
            "unresolved",
            None,
        ),
        ({"kind": "command_exit", "command": "report", "equals": 0}, "passed", 0),
        ({"kind": "command_json", "command": "report", "path": "$.orders", "operator": "gt", "value": 0}, "passed", 1),
        ({"kind": "no_marker", "marker": "Traceback", "source": "logs"}, "passed", "absent"),
        ({"kind": "no_marker", "marker": "GET /orders/1", "source": "logs", "service": "api"}, "failed", "present"),
        ({"kind": "no_marker", "marker": "Traceback", "source": "logs", "service": "worker"}, "unresolved", None),
        ({"kind": "no_marker", "marker": "paid", "source": "response", "request": "get_order"}, "failed", "present"),
        ({"kind": "no_marker", "marker": "listing", "source": "response"}, "failed", "present"),
        ({"kind": "ui_visible", "target": {"role": "alert"}, "visible": False}, "passed", False),
        ({"kind": "ui_visible", "target": {"role": "alert"}}, "failed", False),
        ({"kind": "ui_visible", "target": {"testid": "missing"}}, "unresolved", None),
        ({"kind": "ui_text", "target": {"testid": "total"}, "equals": "$80.00"}, "passed", "$80.00"),
        ({"kind": "ui_text", "target": {"testid": "total"}, "contains": "NaN"}, "failed", "$80.00"),
        ({"kind": "ui_text", "target": {"testid": "total"}, "regex": r"^\$[0-9]+\.[0-9]{2}$"}, "passed", "$80.00"),
    ],
)
def test_every_check_kind(check: dict[str, Any], status: str, actual: Any) -> None:
    got_status, got_actual = _single(check)
    assert got_status == status
    if actual is not None:
        assert got_actual == actual


@pytest.mark.req("FR-21", "FR-22")
def test_normalization_masks_volatile_values_and_dynamic_fields() -> None:
    check = {
        "kind": "json_field",
        "request": "get_order",
        "path": "$",
        "equals": {
            "id": 1,
            "total": 80,
            "status": "paid",
            "ref": "00000000-0000-4000-8000-000000000000",
            "updated_at": "1999-01-01T00:00:00Z",
            "items": [{"sku": "A", "qty": 2}],
        },
    }
    spec = OracleSpec.model_validate({**KINDS_SPEC, "expected": [check]})
    result = EVALUATOR.evaluate_sync(spec, _kinds_receipt(), None)
    assert result.outcome == OracleOutcome.PASS
    assert result.normalization_applied == ["dynamic_field:$.updated_at", "pattern:timestamp", "pattern:uuid"]


@pytest.mark.req("FR-21")
def test_unresolved_expected_check_never_yields_pass() -> None:
    spec = OracleSpec.model_validate(
        {**KINDS_SPEC, "expected": [{"kind": "no_marker", "marker": "x", "source": "logs", "service": "worker"}]}
    )
    result = EVALUATOR.evaluate_sync(spec, _kinds_receipt(), None)
    assert result.outcome == OracleOutcome.INCONCLUSIVE
    assert result.assertions == []
    assert any("rule-1 unresolved" in n for n in result.notes)


@pytest.mark.req("FR-21", "FR-23")
def test_failed_ui_step_and_browser_failure() -> None:
    spec = OracleSpec.model_validate(
        {**KINDS_SPEC, "expected": [{"kind": "ui_text", "target": {"testid": "total"}, "equals": "$80.00"}]}
    )
    failed_step = _kinds_receipt(
        ui=[ui_obs(2, 0, "goto"), ui_obs(2, 1, "expect_text", ok=False, error="locator not found")]
    )
    result = EVALUATOR.evaluate_sync(spec, failed_step, None)
    assert result.outcome == OracleOutcome.INCONCLUSIVE
    assert any("did not reach the target state" in n for n in result.notes)

    crashed = _kinds_receipt(ui=[ui_obs(2, 0, "goto", ok=False, error="Target closed: browser has crashed")])
    assert EVALUATOR.evaluate_sync(spec, crashed, None).outcome == OracleOutcome.INFRA_ERROR
    no_browser = _kinds_receipt(infra={"browser_available": False})
    assert EVALUATOR.evaluate_sync(spec, no_browser, None).outcome == OracleOutcome.INFRA_ERROR
