"""Order and shipment business logic (shared by the JSON API and the HTML UI)."""

from __future__ import annotations

from typing import Any

import psycopg
from psycopg.rows import DictRow


class ApiError(Exception):
    """Business error rendered as ``{"error": {"code": ..., "message": ...}}``."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


Conn = psycopg.Connection[DictRow]

ORDER_SQL = """
SELECT o.id, o.customer_id, c.name AS customer_name, o.product_id, p.sku, p.name AS product_name,
       o.ordered_quantity, o.status, o.placed_at,
       COALESCE((SELECT SUM(s.quantity) FROM shipments s WHERE s.order_id = o.id), 0) AS shipped
FROM orders o
JOIN customers c ON c.id = o.customer_id
JOIN products p ON p.id = o.product_id
WHERE o.id = %(order_id)s
"""


def get_order(conn: Conn, order_id: int) -> dict[str, Any]:
    row = conn.execute(ORDER_SQL, {"order_id": order_id}).fetchone()
    if row is None:
        raise ApiError(404, "ORDER_NOT_FOUND", "order not found")
    shipments = conn.execute(
        "SELECT id, quantity, shipped_at FROM shipments WHERE order_id = %(order_id)s ORDER BY id",
        {"order_id": order_id},
    ).fetchall()
    ordered = int(row["ordered_quantity"])
    shipped = int(row["shipped"])
    return {
        "id": row["id"],
        "customer_id": row["customer_id"],
        "customer_name": row["customer_name"],
        "product_id": row["product_id"],
        "sku": row["sku"],
        "product_name": row["product_name"],
        "ordered": ordered,
        "shipped": shipped,
        "remaining": ordered - shipped,
        "status": row["status"],
        "placed_at": row["placed_at"],
        "shipments": [dict(s) for s in shipments],
    }


LIST_COUNT_SQL = "SELECT COUNT(*) AS n FROM orders o WHERE (%(status)s::text IS NULL OR o.status = %(status)s::text)"

LIST_SQL = """
SELECT o.id, o.customer_id, p.sku, o.ordered_quantity AS ordered, o.status,
       COALESCE((SELECT SUM(s.quantity) FROM shipments s WHERE s.order_id = o.id), 0) AS shipped
FROM orders o JOIN products p ON p.id = o.product_id
WHERE (%(status)s::text IS NULL OR o.status = %(status)s::text)
ORDER BY o.id LIMIT %(limit)s OFFSET %(offset)s
"""


def list_orders(conn: Conn, *, status: str | None, limit: int, offset: int) -> dict[str, Any]:
    params = {"status": status, "limit": limit, "offset": offset}
    total = conn.execute(LIST_COUNT_SQL, params).fetchone()
    rows = conn.execute(LIST_SQL, params).fetchall()
    return {
        "items": [{**dict(r), "shipped": int(r["shipped"])} for r in rows],
        "total": int(total["n"]) if total else 0,
        "limit": limit,
        "offset": offset,
    }


def create_order(conn: Conn, *, customer_id: int, product_id: int, quantity: int) -> int:
    if conn.execute("SELECT 1 FROM customers WHERE id = %s", (customer_id,)).fetchone() is None:
        raise ApiError(422, "UNKNOWN_CUSTOMER", "customer does not exist")
    if conn.execute("SELECT 1 FROM products WHERE id = %s", (product_id,)).fetchone() is None:
        raise ApiError(422, "UNKNOWN_PRODUCT", "product does not exist")
    row = conn.execute(
        "INSERT INTO orders (customer_id, product_id, ordered_quantity, status, placed_at) "
        "VALUES (%s, %s, %s, 'open', CURRENT_DATE) RETURNING id",
        (customer_id, product_id, quantity),
    ).fetchone()
    assert row is not None
    return int(row["id"])


def ship_order(conn: Conn, order_id: int, quantity: int) -> int:
    """Record a shipment for an open order and close the order once it is fully shipped."""
    order = conn.execute(
        "SELECT id, ordered_quantity, status FROM orders WHERE id = %s FOR UPDATE", (order_id,)
    ).fetchone()
    if order is None:
        raise ApiError(404, "ORDER_NOT_FOUND", "order not found")
    if order["status"] != "open":
        raise ApiError(409, "ORDER_NOT_OPEN", "only open orders can be shipped")
    # A shipment may not be larger than the order itself.
    if quantity > order["ordered_quantity"]:
        raise ApiError(409, "QUANTITY_EXCEEDS_ORDER", "shipment quantity exceeds the ordered quantity")
    created = conn.execute(
        "INSERT INTO shipments (order_id, quantity) VALUES (%s, %s) RETURNING id", (order_id, quantity)
    ).fetchone()
    assert created is not None
    shipped = conn.execute(
        "SELECT COALESCE(SUM(quantity), 0) AS shipped FROM shipments WHERE order_id = %s", (order_id,)
    ).fetchone()
    if shipped is not None and int(shipped["shipped"]) >= order["ordered_quantity"]:
        conn.execute("UPDATE orders SET status = 'fulfilled' WHERE id = %s", (order_id,))
    return int(created["id"])


def get_customer(conn: Conn, customer_id: int) -> dict[str, Any]:
    row = conn.execute(
        "SELECT c.id, c.name, c.region, c.created_at, "
        "(SELECT COUNT(*) FROM orders o WHERE o.customer_id = c.id) AS order_count "
        "FROM customers c WHERE c.id = %s",
        (customer_id,),
    ).fetchone()
    if row is None:
        raise ApiError(404, "CUSTOMER_NOT_FOUND", "customer not found")
    return {**dict(row), "order_count": int(row["order_count"])}
