# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import pytest

from bugclone_domain.compile import compile_executable_plan
from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.models.oracle import HttpAction, OracleSpec

BASE = {
    "oracle_id": "overshipment",
    "requests": {
        "get_order": {"method": "GET", "path": "/orders/{order_id}", "operation_id": "get_order"},
        "ship_order": {
            "method": "POST",
            "path": "/orders/{order_id}/ship",
            "operation_id": "ship_order",
            "body": {"quantity": 3},
        },
    },
    "variables": {"order_id": 1},
    "preconditions": [{"kind": "http_status", "request": "get_order", "equals": 200}],
    "actions": [{"kind": "http", "request": "ship_order"}],
    "expected": [
        {
            "kind": "compare",
            "left": "response.get_order.shipped",
            "operator": "le",
            "right": "response.get_order.ordered",
        },
        {"kind": "http_status", "request": "ship_order", "one_of": [200, 201, 409, 422]},
    ],
    "reference_failure": {
        "category": "invariant_violation",
        "predicate": "shipped > ordered",
        "stable_markers": ["order_shipment_total"],
    },
}


@pytest.mark.req("FR-19", "FR-21")
def test_compile_derives_phases_and_ids() -> None:
    spec, plan = compile_executable_plan(OracleSpec.model_validate(BASE))
    assert [c.id for c in spec.preconditions] == ["pre-1"]
    assert [c.id for c in spec.expected] == ["rule-1", "rule-2"]
    assert [a.request for a in plan.setup if isinstance(a, HttpAction)] == ["get_order"]
    assert [a.request for a in plan.actions if isinstance(a, HttpAction)] == ["ship_order"]
    # get_order re-observed after the action; ship_order is not re-executed
    assert [a.request for a in plan.observe if isinstance(a, HttpAction)] == ["get_order"]
    assert plan.plan_hash == compile_executable_plan(OracleSpec.model_validate(BASE))[1].plan_hash
    assert plan.has_ui is False


@pytest.mark.req("FR-19", "TH-01")
def test_compile_rejects_unknown_references() -> None:
    bad = dict(BASE, actions=[{"kind": "http", "request": "delete_everything"}])
    with pytest.raises(ValidationFailedError):
        compile_executable_plan(OracleSpec.model_validate(bad))
    bad2 = dict(BASE, expected=[{"kind": "sql_value", "observation": "nope", "value": 1}])
    with pytest.raises(ValidationFailedError):
        compile_executable_plan(OracleSpec.model_validate(bad2))
