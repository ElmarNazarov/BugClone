# SPDX-License-Identifier: Apache-2.0
"""Pinning: a value reference to a response path that is absent (typically the error body of a non-2xx
response) leaves the check unresolved; it is never a violation and never lets a run PASS or match
(Master §6.5, §7.1 INCONCLUSIVE; FR-21, FR-22, NFR-22, T-12). Synthetic data only."""

from __future__ import annotations

from typing import Any

import pytest

from bugclone_domain.enums import OracleOutcome
from bugclone_domain.models.oracle import OracleSpec
from bugclone_oracle import DefaultOracleEvaluator
from bugclone_oracle.testing import http_obs, make_receipt, sql_obs

EVALUATOR = DefaultOracleEvaluator()
TOTAL_GE_0 = {
    "kind": "compare",
    "left": {"source": "response", "ref": "create_order", "path": "$.total"},
    "operator": "ge",
    "right": {"source": "literal", "value": 0},
}
NO_NEGATIVES = {"kind": "sql_value", "observation": "negative_orders", "path": "$[0]", "operator": "eq", "value": 0}


def _spec(order_spec_data: dict[str, Any], expected: list[dict[str, Any]], failed: list[str]) -> OracleSpec:
    order_spec_data["expected"] = expected
    order_spec_data["reference_failure"]["failed_check_ids"] = failed
    return OracleSpec.model_validate(order_spec_data)


def _receipt(status: int, body: Any, negatives: int) -> Any:
    return make_receipt(
        http=[
            http_obs("health", 200, {"ok": True}, phase="setup", path="/healthz"),
            http_obs("create_order", status, body, method="POST", path="/orders", operation_id="createOrder"),
        ],
        sql=[sql_obs("negative_orders", [{"n": negatives}])],
        reached_actions=1,
        total_actions=1,
    )


def _rejected(status: int) -> dict[str, Any]:
    return {"error": {"code": "COUPON_REJECTED", "status": status}}


@pytest.mark.req("FR-21", "NFR-22", "T-12")
@pytest.mark.parametrize("status", [400, 404, 409, 422])
def test_missing_path_on_a_rejection_is_unresolved_and_never_passes(
    order_spec_data: dict[str, Any], status: int
) -> None:
    spec = _spec(order_spec_data, [TOTAL_GE_0, NO_NEGATIVES], ["rule-1"])
    result = EVALUATOR.evaluate_sync(spec, _receipt(status, _rejected(status), negatives=0), None)
    assert result.outcome is OracleOutcome.INCONCLUSIVE, "an unanswerable rule is not a pass"
    assert [(a.id, a.passed) for a in result.assertions if a.phase == "expected"] == [("rule-2", True)]
    assert any(n.startswith("expected check rule-1 unresolved") and "$.total not found" in n for n in result.notes)
    assert result.observed_signature is None


@pytest.mark.req("FR-21", "FR-22", "NFR-22")
def test_a_matching_failure_with_an_unresolved_check_is_inconclusive_not_matched(
    order_spec_data: dict[str, Any],
) -> None:
    spec = _spec(order_spec_data, [TOTAL_GE_0, NO_NEGATIVES], ["rule-2"])
    result = EVALUATOR.evaluate_sync(spec, _receipt(409, _rejected(409), negatives=1), None)
    assert result.outcome is OracleOutcome.INCONCLUSIVE
    assert result.observed_signature is not None and result.observed_signature.failed_check_ids == ["rule-2"]
    assert "failure signature matches the declared reference failure but some expected checks are unresolved" in (
        result.notes
    )
    assert all(a.id != "rule-1" for a in result.assertions), "the unresolved check is not reported as violated"


@pytest.mark.req("FR-21", "FR-25", "T-12")
def test_server_error_with_a_missing_path_is_a_failure_through_the_implicit_check(
    order_spec_data: dict[str, Any],
) -> None:
    spec = _spec(order_spec_data, [TOTAL_GE_0, NO_NEGATIVES], ["rule-1"])
    result = EVALUATOR.evaluate_sync(spec, _receipt(500, {"error": {"code": "DB_UNAVAILABLE"}}, negatives=0), None)
    assert result.outcome is OracleOutcome.DIFFERENT_FAILURE
    assert result.observed_signature is not None
    assert result.observed_signature.failed_check_ids == ["server-error:create_order"]
    assert any("rule-1 unresolved" in n for n in result.notes)


@pytest.mark.req("FR-21", "FR-23")
def test_an_explicit_existence_check_turns_absence_into_a_violation(order_spec_data: dict[str, Any]) -> None:
    exists = {"kind": "json_field", "request": "create_order", "path": "$.total", "exists": True}
    spec = _spec(order_spec_data, [exists, TOTAL_GE_0], ["rule-1"])
    result = EVALUATOR.evaluate_sync(spec, _receipt(422, _rejected(422), negatives=0), None)
    assert [(a.id, a.passed, a.actual) for a in result.assertions if a.phase == "expected"] == [
        ("rule-1", False, "<absent>")
    ]
    assert result.outcome is OracleOutcome.INCONCLUSIVE, "rule-2 is still unresolved"
    assert result.observed_signature is not None and result.observed_signature.failed_check_ids == ["rule-1"]
