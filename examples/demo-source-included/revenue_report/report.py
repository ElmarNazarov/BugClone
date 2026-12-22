"""Revenue per customer report and an independent consistency check (the pytest/command oracle)."""

from __future__ import annotations

from typing import Any

import psycopg
from psycopg.rows import DictRow

Conn = psycopg.Connection[DictRow]

# Revenue of a customer = total of its paid orders that have at least one recorded payment.
REVENUE_BY_CUSTOMER_SQL = """
SELECT c.id AS customer_id,
       c.name AS customer_name,
       COUNT(o.id) AS paid_orders,
       SUM(o.total_cents) AS revenue_cents
FROM customers c
JOIN orders o ON o.customer_id = c.id AND o.status = 'paid'
JOIN payments p ON p.order_id = o.id
GROUP BY c.id, c.name
ORDER BY c.id
"""

PAID_ORDERS_SQL = """
SELECT o.id, o.customer_id, o.total_cents
FROM orders o
WHERE o.status = 'paid' AND o.id IN (SELECT order_id FROM payments)
ORDER BY o.id
"""


def revenue_by_customer(conn: Conn) -> list[dict[str, Any]]:
    rows = conn.execute(REVENUE_BY_CUSTOMER_SQL).fetchall()
    return [
        {
            "customer_id": int(r["customer_id"]),
            "customer_name": r["customer_name"],
            "paid_orders": int(r["paid_orders"]),
            "revenue_cents": int(r["revenue_cents"]),
        }
        for r in rows
    ]


def expected_revenue(conn: Conn) -> dict[int, dict[str, int]]:
    """Independent per-customer aggregation of paid orders, computed in Python."""
    expected: dict[int, dict[str, int]] = {}
    for row in conn.execute(PAID_ORDERS_SQL).fetchall():
        entry = expected.setdefault(int(row["customer_id"]), {"paid_orders": 0, "revenue_cents": 0})
        entry["paid_orders"] += 1
        entry["revenue_cents"] += int(row["total_cents"])
    return expected


def check(conn: Conn) -> dict[str, Any]:
    """Compare the report with the independent aggregation. Output holds ids and amounts only."""
    reported = {r["customer_id"]: r for r in revenue_by_customer(conn)}
    expected = expected_revenue(conn)
    mismatches = []
    for customer_id in sorted(set(reported) | set(expected)):
        exp = expected.get(customer_id, {"paid_orders": 0, "revenue_cents": 0})
        rep = reported.get(customer_id, {"paid_orders": 0, "revenue_cents": 0})
        if exp["revenue_cents"] != rep["revenue_cents"] or exp["paid_orders"] != rep["paid_orders"]:
            mismatches.append(
                {
                    "customer_id": customer_id,
                    "expected_cents": exp["revenue_cents"],
                    "reported_cents": rep["revenue_cents"],
                    "expected_orders": exp["paid_orders"],
                    "reported_orders": rep["paid_orders"],
                }
            )
    return {
        "code": "REVENUE_MISMATCH" if mismatches else "OK",
        "customers_checked": len(set(reported) | set(expected)),
        "mismatch_count": len(mismatches),
        "mismatches": mismatches[:50],
    }
