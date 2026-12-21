# SPDX-License-Identifier: Apache-2.0
"""The reproduction oracle of an API invariant matches the failure it was derived from (BD-17, DT-13).

An API invariant asserts documented HTTP behaviour (for example: the total of an existing invoice answers
200). Its violation is a contract violation; the oracle must declare a reference category its checks can
produce, otherwise the triage replay of the very same failure is DIFFERENT_FAILURE and the finding is never
handed off for verification. Synthetic data only.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from bugclone_discovery.handoff import derive_oracle
from bugclone_discovery.invariants import api_invariant_oracle
from bugclone_domain.enums import OracleOutcome
from bugclone_domain.models.discovery import InvariantSpec
from bugclone_oracle import DefaultOracleEvaluator
from bugclone_oracle.signature import signature_kind
from bugclone_oracle.testing import http_obs, make_receipt

REPO = Path(__file__).resolve().parents[3]
INVOICE_RULES = REPO / "benchmarks" / "suites" / "discovery-bench" / "invariants" / "demo-api.yaml"
WAREHOUSE_RULES = REPO / "examples" / "warehouse-crm" / "invariants.yaml"


def _rule(path: Path, invariant_id: str) -> InvariantSpec:
    (raw,) = [r for r in yaml.safe_load(path.read_text(encoding="utf-8")) if r["invariant_id"] == invariant_id]
    return InvariantSpec.model_validate(raw)


def _receipt(status: int) -> object:
    body = {"total": "12.50"} if status == 200 else {"error": {"code": "TOTAL_OVERFLOW"}}
    return make_receipt(
        http=[http_obs("invoice_total", status, body, path="/invoices/2077/total", operation_id="get_invoice_total")],
        reached_actions=1,
        total_actions=1,
    )


@pytest.mark.req("BD-17", "DT-13")
@pytest.mark.parametrize(
    ("path", "invariant_id"),
    [(INVOICE_RULES, "invoice-total-available-v1"), (WAREHOUSE_RULES, "buyer-cannot-allocate-v1")],
)
def test_an_api_invariant_oracle_declares_a_reference_its_checks_can_produce(path: Path, invariant_id: str) -> None:
    oracle = api_invariant_oracle(_rule(path, invariant_id))
    category = oracle.reference_failure.category
    assert signature_kind(category, [c.kind for c in oracle.expected]) == category


@pytest.mark.req("BD-17", "DT-13")
def test_the_triage_replay_of_an_api_invariant_failure_matches_it_and_a_healthy_answer_passes() -> None:
    rule = _rule(INVOICE_RULES, "invoice-total-available-v1")
    payload = {"rule_kind": "api", "invariant_id": rule.invariant_id, "api_invariant": rule.model_dump(mode="json")}
    oracle = derive_oracle(payload)
    evaluator = DefaultOracleEvaluator()
    failed = evaluator.evaluate_sync(oracle, _receipt(500), None)
    assert failed.outcome is OracleOutcome.MATCHED_FAILURE, failed.notes
    assert evaluator.evaluate_sync(oracle, _receipt(200), None).outcome is OracleOutcome.PASS
