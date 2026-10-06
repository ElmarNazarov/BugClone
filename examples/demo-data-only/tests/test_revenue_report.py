"""pytest command oracle: the revenue report must agree with an independent aggregation."""

from __future__ import annotations

import psycopg
from psycopg.rows import DictRow
from revenue_report.report import check, expected_revenue, revenue_by_customer

Conn = psycopg.Connection[DictRow]


def test_revenue_matches_paid_orders(conn: Conn) -> None:
    result = check(conn)
    assert result["mismatch_count"] == 0, (
        f"REVENUE_MISMATCH: {result['mismatch_count']} customers, first: {result['mismatches'][:3]}"
    )


def test_paid_order_counts_are_not_inflated(conn: Conn) -> None:
    expected = expected_revenue(conn)
    for row in revenue_by_customer(conn):
        assert row["paid_orders"] == expected[row["customer_id"]]["paid_orders"], (
            f"REVENUE_MISMATCH: customer {row['customer_id']} order count"
        )


def test_every_paying_customer_is_reported(conn: Conn) -> None:
    reported = {r["customer_id"] for r in revenue_by_customer(conn)}
    assert set(expected_revenue(conn)) <= reported
