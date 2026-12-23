# SPDX-License-Identifier: Apache-2.0
"""FP-14 fault proxies declared by an oracle (additive, NFR-21).

An approved oracle may name the fault proxies the runner places in front of sandbox services for every
evaluation of that oracle (reproduction attempts, negative control, offline replay, fix verification).
The field is omitted from the wire while empty, so every oracle written before it keeps its hash; the
hash below was computed with the models before the field existed and must never change.
"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from bugclone_domain.models.faults import FaultProfile
from bugclone_domain.models.oracle import OracleSpec, TestPlan

PLAIN_ORACLE_HASH = "sha256:c80991c982e1fbd14169c39eacca2979567c114406252b57a20fa464b532c7a3"


def _oracle(**extra: Any) -> dict[str, Any]:
    return {
        "oracle_id": "o1",
        "requests": {"r": {"method": "GET", "service": "api", "path": "/x"}},
        "actions": [{"kind": "http", "request": "r"}],
        "expected": [{"id": "c1", "kind": "http_status", "request": "r", "equals": 200}],
        "reference_failure": {"category": "invariant_violation", "predicate": "p"},
        **extra,
    }


def _lost_ack(target: str = "inventory", **extra: Any) -> dict[str, Any]:
    return {
        "target_service": target,
        "direction": "outbound",
        "seed": 7,
        "scenarios": [
            {"kind": "retry", "fail_first_n": 1, "mode": "http_503", "methods": ["POST"], "path_prefix": "/events/"}
        ],
        **extra,
    }


@pytest.mark.req("FP-14", "NFR-21")
def test_an_oracle_without_fault_proxies_keeps_its_wire_form_and_hash() -> None:
    plain = OracleSpec.model_validate(_oracle())
    assert plain.fault_proxies == []
    assert "fault_proxies" not in plain.model_dump(mode="json")
    assert plain.spec_hash() == PLAIN_ORACLE_HASH


@pytest.mark.req("FP-14", "FT-09")
def test_an_oracle_declares_typed_fault_proxies_that_change_its_hash() -> None:
    faulted = OracleSpec.model_validate(_oracle(fault_proxies=[_lost_ack()]))
    proxy = faulted.fault_proxies[0]
    assert isinstance(proxy, FaultProfile)
    assert (proxy.target_service, proxy.direction, proxy.seed) == ("inventory", "outbound", 7)
    assert proxy.scenarios[0].kind == "retry"
    assert faulted.spec_hash() != PLAIN_ORACLE_HASH
    # the declaration travels with the approved plan (and so with the plan's launch approval)
    plan = TestPlan(plan_id="p1", case_id="c1", oracle=faulted)
    assert TestPlan.model_validate(plan.model_dump(mode="json")).oracle.fault_proxies == [proxy]


@pytest.mark.req("FP-14", "FT-09")
def test_oracle_fault_proxies_are_validated() -> None:
    with pytest.raises(ValidationError, match="one fault proxy per target service"):
        OracleSpec.model_validate(_oracle(fault_proxies=[_lost_ack(), _lost_ack(seed=8)]))
    with pytest.raises(ValidationError, match="never applies"):
        OracleSpec.model_validate(
            _oracle(fault_proxies=[_lost_ack(scenarios=[{"kind": "duplicate", "rate": 0, "only_methods": ["PUT"]}])])
        )
    with pytest.raises(ValidationError, match="at most 4 fault proxies"):
        OracleSpec.model_validate(_oracle(fault_proxies=[_lost_ack(f"svc{i}") for i in range(5)]))
    with pytest.raises(ValidationError):
        OracleSpec.model_validate(_oracle(fault_proxies=[{**_lost_ack(), "scenarios": []}]))
