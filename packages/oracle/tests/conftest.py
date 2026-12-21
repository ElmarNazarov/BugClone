# SPDX-License-Identifier: Apache-2.0
"""Shared synthetic oracles and receipts (no real data: totals, ids and coupons are made up)."""

from __future__ import annotations

import copy
from collections.abc import Callable
from typing import Any

import pytest

from bugclone_domain.models.oracle import ExecutionReceipt, OracleSpec
from bugclone_oracle.testing import http_obs, make_receipt, sql_obs

ORDER_SPEC: dict[str, Any] = {
    "oracle_id": "order-total-negative",
    "description": "A 100% coupon on a cheap order makes the order total negative.",
    "requests": {
        "health": {"method": "GET", "path": "/healthz"},
        "create_order": {
            "method": "POST",
            "path": "/orders",
            "operation_id": "createOrder",
            "body": {"sku": "SKU-1", "qty": 2, "coupon": "SAVE100"},
        },
    },
    "sql_observations": {
        "negative_orders": {
            "sql": "SELECT count(*) AS n FROM orders WHERE total < %(zero)s",
            "params": {"zero": 0},
        }
    },
    "setup": [{"kind": "http", "request": "health"}],
    "preconditions": [{"kind": "http_status", "request": "health", "equals": 200}],
    "actions": [{"kind": "http", "request": "create_order", "save_as": "order"}],
    "observe": [{"kind": "sql_observe", "observation": "negative_orders"}],
    "expected": [
        {"kind": "http_status", "request": "create_order", "one_of": [200, 201]},
        {
            "kind": "compare",
            "left": {"source": "response", "ref": "create_order", "path": "$.total"},
            "operator": "ge",
            "right": {"source": "literal", "value": 0},
        },
        {"kind": "sql_value", "observation": "negative_orders", "path": "$[0]", "operator": "eq", "value": 0},
    ],
    "reference_failure": {
        "category": "invariant_violation",
        "predicate": "order total must never be negative",
        "operation_id": "createOrder",
        "failed_check_ids": ["rule-2", "rule-3"],
    },
    "negative_control": {"fixture_ref": "generated:negative"},
    "normalization": {"patterns": ["uuid", "timestamp"]},
}


@pytest.fixture
def order_spec_data() -> dict[str, Any]:
    return copy.deepcopy(ORDER_SPEC)


@pytest.fixture
def order_spec(order_spec_data: dict[str, Any]) -> OracleSpec:
    return OracleSpec.model_validate(order_spec_data)


ReceiptFactory = Callable[..., ExecutionReceipt]


@pytest.fixture
def order_receipt() -> ReceiptFactory:
    """Receipt of the order scenario; ``total`` < 0 reproduces the bug, ``negatives`` is the SQL count."""

    def build(
        *,
        total: int = -80,
        negatives: int | None = None,
        status: int = 201,
        run_id: str = "run-1",
        health: int = 200,
        order_id: str = "7c0e9a2e-1d2b-4e8a-9b55-3c1c1f0e2a11",
        body: Any = None,
        operation_id: str = "createOrder",
        **overrides: Any,
    ) -> ExecutionReceipt:
        count = negatives if negatives is not None else (1 if total < 0 else 0)
        response = body if body is not None else {"id": order_id, "total": total, "created_at": "2026-01-01T12:00:00Z"}
        fields: dict[str, Any] = {
            "run_id": run_id,
            "http": [
                http_obs("health", health, {"ok": True}, phase="setup", path="/healthz"),
                http_obs("create_order", status, response, method="POST", path="/orders", operation_id=operation_id),
            ],
            "sql": [sql_obs("negative_orders", [{"n": count}])],
            "reached_actions": 1,
            "total_actions": 1,
        }
        fields.update(overrides)
        return make_receipt(**fields)

    return build
