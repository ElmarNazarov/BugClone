# SPDX-License-Identifier: Apache-2.0
"""Failure signatures: derivation, identity and matching (FR-22, FR-25; Master §6.4)."""

from __future__ import annotations

from typing import Any

import pytest

from bugclone_domain.enums import OracleOutcome
from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.models.oracle import AssertionResult, FailureSignature, MatchPolicy, OracleSpec
from bugclone_oracle import (
    DefaultOracleEvaluator,
    declared_signature,
    derive_signature,
    matches_declared,
    reference_from_result,
    signatures_match,
)
from bugclone_oracle.signature import extract_error_code, signature_kind
from bugclone_oracle.testing import http_obs, make_receipt, make_result

EVALUATOR = DefaultOracleEvaluator()
STRICT = MatchPolicy()


def _failed(*ids: str) -> list[AssertionResult]:
    return [AssertionResult(id=i, phase="expected", passed=False) for i in ids]


@pytest.mark.req("FR-22")
def test_signature_is_deterministic_and_ignores_volatile_values(order_spec: OracleSpec, order_receipt: Any) -> None:
    first = derive_signature(order_spec, order_receipt(run_id="a"), _failed("rule-3", "rule-2"))
    second = derive_signature(
        order_spec,
        order_receipt(run_id="b", order_id="aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee", total=-3),
        _failed("rule-2", "rule-3"),
    )
    assert first == second
    assert first.signature_id() == second.signature_id()
    assert first.signature_id().startswith("sha256:")
    assert first.failed_check_ids == ["rule-2", "rule-3"]


@pytest.mark.req("FR-22")
def test_derive_signature_requires_known_failed_expected_checks(order_spec: OracleSpec, order_receipt: Any) -> None:
    with pytest.raises(ValidationFailedError):
        derive_signature(order_spec, order_receipt(), [])
    with pytest.raises(ValidationFailedError):
        derive_signature(order_spec, order_receipt(), [AssertionResult(id="pre-1", phase="precondition", passed=False)])
    with pytest.raises(ValidationFailedError):
        derive_signature(order_spec, order_receipt(), _failed("rule-99"))


@pytest.mark.req("FR-22", "T-12")
def test_http_error_signature_carries_status_and_masked_error_code() -> None:
    spec = OracleSpec.model_validate(
        {
            "oracle_id": "checkout-500",
            "requests": {"checkout": {"method": "POST", "path": "/checkout", "operation_id": "checkout"}},
            "actions": [{"kind": "http", "request": "checkout"}],
            "expected": [{"kind": "http_status", "request": "checkout", "equals": 200}],
            "reference_failure": {
                "category": "http_error",
                "predicate": "checkout fails with TOTAL_OVERFLOW",
                "http_status": 500,
                "error_code": "TOTAL_OVERFLOW",
                "operation_id": "checkout",
            },
        }
    )
    receipt = make_receipt(
        http=[http_obs("checkout", 500, {"error": {"code": "TOTAL_OVERFLOW", "trace": "x"}})],
        reached_actions=1,
        total_actions=1,
    )
    result = EVALUATOR.evaluate_sync(spec, receipt, None)
    assert result.outcome == OracleOutcome.MATCHED_FAILURE
    signature = result.observed_signature
    assert signature is not None
    assert (signature.kind, signature.http_status, signature.error_code) == ("http_error", 500, "TOTAL_OVERFLOW")

    other_code = make_receipt(
        http=[http_obs("checkout", 500, {"error": {"code": "DB_DOWN"}})], reached_actions=1, total_actions=1
    )
    different = EVALUATOR.evaluate_sync(spec, other_code, None)
    assert different.outcome == OracleOutcome.DIFFERENT_FAILURE
    assert any("error code differs" in n for n in different.notes)


@pytest.mark.req("FR-22", "T-12")
def test_a_status_code_alone_is_not_a_failure_identity() -> None:
    reference = FailureSignature(kind="http_error", http_status=500)
    observed = FailureSignature(kind="http_error", http_status=500)
    matched, reasons = signatures_match(observed, reference, STRICT)
    assert not matched
    assert any("insufficient identity" in r for r in reasons)

    spec = OracleSpec.model_validate(
        {
            "oracle_id": "status-only",
            "requests": {"a": {"path": "/a"}},
            "expected": [{"kind": "http_status", "request": "a", "equals": 200}],
            "reference_failure": {"category": "http_error", "predicate": "500", "http_status": 500},
        }
    )
    matched, reasons = matches_declared(FailureSignature(kind="http_error", http_status=500), spec)
    assert not matched and any("insufficient identity" in r for r in reasons)


@pytest.mark.req("FR-22", "FR-25")
def test_signatures_match_reports_every_difference() -> None:
    reference = FailureSignature(
        kind="invariant_violation",
        operation_id="createOrder",
        stable_markers=["NEGATIVE_TOTAL"],
        failed_check_ids=["rule-2"],
        predicate="rule-2: x",
    )
    assert signatures_match(reference, reference, STRICT) == (True, [])
    observed = FailureSignature(
        kind="http_error",
        operation_id="listOrders",
        stable_markers=[],
        failed_check_ids=["rule-1"],
        predicate="rule-1: y",
        http_status=500,
    )
    matched, reasons = signatures_match(observed, reference, STRICT)
    assert not matched
    joined = " | ".join(reasons)
    for fragment in ("kind differs", "operation differs", "failed checks differ", "predicate differs", "markers"):
        assert fragment in joined
    relaxed = MatchPolicy(require_same_operation=False, require_same_predicate=False, require_stable_markers=False)
    assert signatures_match(observed.model_copy(update={"kind": "invariant_violation"}), reference, relaxed)[1] == [
        "insufficient identity: the reference has no operation and no failed check ids to compare",
        "insufficient identity: the reference has no stable marker, error code or predicate to compare "
        "(an HTTP status alone is not a failure identity)",
    ]


@pytest.mark.req("FR-22")
def test_marker_order_and_duplicates_do_not_matter() -> None:
    a = FailureSignature(kind="exception", operation_id="op", stable_markers=["B", "A", "A"], failed_check_ids=["r"])
    b = FailureSignature(kind="exception", operation_id="op", stable_markers=["A", "B"], failed_check_ids=["r"])
    assert a.signature_id() == b.signature_id()
    assert signatures_match(a, b, STRICT)[0]


@pytest.mark.req("FR-22")
def test_declared_signature_infers_operation(order_spec_data: dict[str, Any]) -> None:
    del order_spec_data["reference_failure"]["operation_id"]
    spec = OracleSpec.model_validate(order_spec_data)
    declared = declared_signature(spec)
    assert declared.operation_id == "createOrder"
    assert declared.predicate is None
    assert declared.failed_check_ids == ["rule-2", "rule-3"]


@pytest.mark.req("FR-22", "TH-17")
def test_reference_from_result_validation(order_spec: OracleSpec, order_receipt: Any) -> None:
    matched = EVALUATOR.evaluate_sync(order_spec, order_receipt(), None)
    reference = reference_from_result(matched, run_id="run-1", provenance="baseline")
    assert reference.signature_id == reference.signature.signature_id()
    assert (reference.provenance, reference.source_run_id) == ("baseline", "run-1")
    assert reference.recorded_at.tzinfo is not None

    with pytest.raises(ValidationFailedError):
        reference_from_result(matched, run_id="run-1", provenance="llm")
    with pytest.raises(ValidationFailedError):
        reference_from_result(make_result(OracleOutcome.DIFFERENT_FAILURE), run_id="x", provenance="baseline")
    with pytest.raises(ValidationFailedError):
        reference_from_result(make_result(OracleOutcome.TIMEOUT), run_id="x", provenance="baseline")
    with pytest.raises(ValidationFailedError):
        reference_from_result(
            make_result(OracleOutcome.MATCHED_FAILURE, preconditions_pass=False), run_id="x", provenance="baseline"
        )
    with pytest.raises(ValidationFailedError):
        reference_from_result(
            make_result(OracleOutcome.MATCHED_FAILURE, is_negative_control=True), run_id="x", provenance="baseline"
        )


@pytest.mark.req("FR-22")
@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"error": {"code": "TOTAL_OVERFLOW"}}, "TOTAL_OVERFLOW"),
        ({"error_code": "not_found"}, "not_found"),
        ({"errors": [{"code": "E1001"}]}, "E1001"),
        ({"detail": "order_locked"}, "order_locked"),
        ({"detail": "A long human readable message with spaces"}, None),
        ({"error": "ERR-7c0e9a2e-1d2b-4e8a-9b55-3c1c1f0e2a11"}, "ERR-<uuid>"),
        (None, None),
        ([1, 2], None),
    ],
)
def test_extract_error_code(body: Any, code: str | None) -> None:
    assert extract_error_code(body) == code


@pytest.mark.req("FR-22")
def test_signature_kind() -> None:
    assert signature_kind("invariant_violation", ["compare", "sql_value"]) == "invariant_violation"
    assert signature_kind("invariant_violation", ["server_error"]) == "http_error"
    assert signature_kind("ui_state", ["ui_text"]) == "ui_state"
    assert signature_kind("http_error", ["command_exit"]) == "command_failure"
    assert signature_kind("exception", ["no_marker"]) == "exception"
    assert signature_kind("visual", ["compare"]) == "invariant_violation"
