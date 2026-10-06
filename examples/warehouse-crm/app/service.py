"""Warehouse CRM business operations (orders, two-step allocations, shipments, carrier events)."""

from __future__ import annotations

import re
from typing import Any

import psycopg
from psycopg.rows import DictRow

from app.auth import Permission, Principal
from app.errors import ApiError

Conn = psycopg.Connection[DictRow]

EVENT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:\-]{0,63}$")

ORDER_SQL = """
SELECT o.id, o.buyer_id, o.product_id, p.sku, p.name AS product_name, o.order_quantity,
       o.allocated_quantity, o.shipped_quantity, o.status, o.created_on
FROM sales_orders o JOIN products p ON p.id = o.product_id
WHERE o.id = %s
"""
LOCK_ORDER_SQL = "SELECT * FROM sales_orders WHERE id = %s FOR UPDATE"
LIST_COUNT_SQL = """
SELECT COUNT(*) AS n FROM sales_orders
WHERE (%(buyer)s::text IS NULL OR buyer_id = %(buyer)s::text)
  AND (%(status)s::text IS NULL OR status = %(status)s::text)
"""
LIST_SQL = """
SELECT o.id, o.buyer_id, p.sku, o.order_quantity, o.allocated_quantity, o.shipped_quantity, o.status
FROM sales_orders o JOIN products p ON p.id = o.product_id
WHERE (%(buyer)s::text IS NULL OR o.buyer_id = %(buyer)s::text)
  AND (%(status)s::text IS NULL OR o.status = %(status)s::text)
ORDER BY o.id LIMIT %(limit)s OFFSET %(offset)s
"""


def _order_visible(principal: Principal, order: dict[str, Any]) -> bool:
    if principal.has(Permission.ORDERS_READ_ALL):
        return True
    return principal.has(Permission.ORDERS_READ_OWN) and order["buyer_id"] == principal.account_id


def get_order(conn: Conn, principal: Principal, order_id: int) -> dict[str, Any]:
    order = conn.execute(ORDER_SQL, (order_id,)).fetchone()
    if order is None or not _order_visible(principal, order):
        raise ApiError(404, "ORDER_NOT_FOUND", "order not found")
    allocations = conn.execute(
        "SELECT id, warehouse_id, quantity, status FROM allocations WHERE order_id = %s ORDER BY id", (order_id,)
    ).fetchall()
    shipments = conn.execute(
        "SELECT id, warehouse_id, quantity, status FROM shipments WHERE order_id = %s ORDER BY id", (order_id,)
    ).fetchall()
    return {**order, "allocations": allocations, "shipments": shipments}


def list_orders(conn: Conn, principal: Principal, *, status: str | None, limit: int, offset: int) -> dict[str, Any]:
    if not (principal.has(Permission.ORDERS_READ_ALL) or principal.has(Permission.ORDERS_READ_OWN)):
        raise ApiError(403, "FORBIDDEN", "the account's role does not allow this operation")
    buyer = None if principal.has(Permission.ORDERS_READ_ALL) else principal.account_id
    params = {"buyer": buyer, "status": status, "limit": limit, "offset": offset}
    total = conn.execute(LIST_COUNT_SQL, params).fetchone()
    items = conn.execute(LIST_SQL, params).fetchall()
    return {"items": items, "total": int(total["n"]) if total else 0, "limit": limit, "offset": offset}


def create_order(conn: Conn, principal: Principal, *, product_id: int, quantity: int, buyer_id: str | None) -> int:
    principal.require(Permission.ORDERS_CREATE)
    if principal.role == "buyer":
        if buyer_id not in (None, principal.account_id):
            raise ApiError(403, "FORBIDDEN", "buyers can only order for themselves")
        buyer_id = principal.account_id
    elif buyer_id is None:
        raise ApiError(422, "VALIDATION_FAILED", "invalid request: body.buyer_id")
    buyer = conn.execute("SELECT role FROM accounts WHERE id = %s AND active", (buyer_id,)).fetchone()
    if buyer is None or buyer["role"] != "buyer":
        raise ApiError(404, "BUYER_NOT_FOUND", "buyer not found")
    if conn.execute("SELECT 1 FROM products WHERE id = %s", (product_id,)).fetchone() is None:
        raise ApiError(404, "PRODUCT_NOT_FOUND", "product not found")
    row = conn.execute(
        "INSERT INTO sales_orders (buyer_id, product_id, order_quantity, created_on)"
        " VALUES (%s, %s, %s, CURRENT_DATE) RETURNING id",
        (buyer_id, product_id, quantity),
    ).fetchone()
    assert row is not None
    return int(row["id"])


def cancel_order(conn: Conn, principal: Principal, order_id: int) -> None:
    principal.require(Permission.ORDERS_CREATE)
    order = conn.execute(LOCK_ORDER_SQL, (order_id,)).fetchone()
    if order is None or not (principal.role == "test_admin" or order["buyer_id"] == principal.account_id):
        raise ApiError(404, "ORDER_NOT_FOUND", "order not found")
    if order["status"] != "open":
        raise ApiError(409, "ORDER_NOT_OPEN", "order is not open")
    if order["allocated_quantity"] > 0:
        raise ApiError(409, "ORDER_ALREADY_ALLOCATED", "orders with confirmed allocations cannot be cancelled")
    for alloc in conn.execute(
        "SELECT id FROM allocations WHERE order_id = %s AND status = 'reserved' ORDER BY id", (order_id,)
    ).fetchall():
        _release(conn, alloc["id"], order["product_id"])
    conn.execute("UPDATE sales_orders SET status = 'cancelled' WHERE id = %s", (order_id,))


# ----------------------------------------------------------------------------------- allocations
def _lock_open_order(conn: Conn, order_id: int) -> dict[str, Any]:
    order = conn.execute(LOCK_ORDER_SQL, (order_id,)).fetchone()
    if order is None:
        raise ApiError(404, "ORDER_NOT_FOUND", "order not found")
    if order["status"] != "open":
        raise ApiError(409, "ORDER_NOT_OPEN", "order is not open")
    return order


def _lock_stock(conn: Conn, warehouse_id: int, product_id: int) -> dict[str, Any]:
    if conn.execute("SELECT 1 FROM warehouses WHERE id = %s", (warehouse_id,)).fetchone() is None:
        raise ApiError(404, "WAREHOUSE_NOT_FOUND", "warehouse not found")
    stock = conn.execute(
        "SELECT on_hand, reserved FROM stock_levels WHERE warehouse_id = %s AND product_id = %s FOR UPDATE",
        (warehouse_id, product_id),
    ).fetchone()
    if stock is None:
        raise ApiError(409, "INSUFFICIENT_STOCK", "the warehouse does not stock this product")
    return stock


def reserve_allocation(
    conn: Conn, principal: Principal, order_id: int, *, warehouse_id: int, quantity: int
) -> dict[str, Any]:
    """Step 1 of 2: reserve stock for an order (a soft hold that an operator confirms later)."""
    principal.require(Permission.ALLOCATIONS_WRITE)
    order = _lock_open_order(conn, order_id)
    if quantity > order["order_quantity"] - order["allocated_quantity"]:
        raise ApiError(409, "QUANTITY_EXCEEDS_ORDER", "reservation exceeds the unallocated order quantity")
    stock = _lock_stock(conn, warehouse_id, order["product_id"])
    if stock["on_hand"] - stock["reserved"] < quantity:
        raise ApiError(409, "INSUFFICIENT_STOCK", "not enough available stock in the warehouse")
    conn.execute(
        "UPDATE stock_levels SET reserved = reserved + %s WHERE warehouse_id = %s AND product_id = %s",
        (quantity, warehouse_id, order["product_id"]),
    )
    row = conn.execute(
        "INSERT INTO allocations (order_id, warehouse_id, quantity) VALUES (%s, %s, %s)"
        " RETURNING id, order_id, warehouse_id, quantity, status",
        (order_id, warehouse_id, quantity),
    ).fetchone()
    assert row is not None
    return row


def _lock_reserved_allocation(conn: Conn, allocation_id: int) -> dict[str, Any]:
    alloc = conn.execute("SELECT * FROM allocations WHERE id = %s FOR UPDATE", (allocation_id,)).fetchone()
    if alloc is None:
        raise ApiError(404, "ALLOCATION_NOT_FOUND", "allocation not found")
    if alloc["status"] != "reserved":
        raise ApiError(409, "ALLOCATION_NOT_RESERVED", "allocation is not in the reserved state")
    return alloc


def confirm_allocation(conn: Conn, principal: Principal, allocation_id: int) -> int:
    """Step 2 of 2: turn a reservation into a confirmed allocation of the order."""
    principal.require(Permission.ALLOCATIONS_WRITE)
    alloc = _lock_reserved_allocation(conn, allocation_id)
    _lock_open_order(conn, alloc["order_id"])
    conn.execute("UPDATE allocations SET status = 'confirmed' WHERE id = %s", (allocation_id,))
    conn.execute(
        "UPDATE sales_orders SET allocated_quantity = allocated_quantity + %s WHERE id = %s",
        (alloc["quantity"], alloc["order_id"]),
    )
    return int(alloc["order_id"])


def _release(conn: Conn, allocation_id: int, product_id: int) -> None:
    alloc = _lock_reserved_allocation(conn, allocation_id)
    conn.execute("UPDATE allocations SET status = 'released' WHERE id = %s", (allocation_id,))
    conn.execute(
        "UPDATE stock_levels SET reserved = GREATEST(reserved - %s, 0) WHERE warehouse_id = %s AND product_id = %s",
        (alloc["quantity"], alloc["warehouse_id"], product_id),
    )


def release_allocation(conn: Conn, principal: Principal, allocation_id: int) -> int:
    principal.require(Permission.ALLOCATIONS_WRITE)
    alloc = _lock_reserved_allocation(conn, allocation_id)
    order = conn.execute("SELECT product_id FROM sales_orders WHERE id = %s", (alloc["order_id"],)).fetchone()
    assert order is not None
    _release(conn, allocation_id, order["product_id"])
    return int(alloc["order_id"])


# ----------------------------------------------------------------------------------- shipments
def dispatch_shipment(
    conn: Conn, principal: Principal, order_id: int, *, warehouse_id: int, quantity: int
) -> dict[str, Any]:
    principal.require(Permission.SHIPMENTS_WRITE)
    order = _lock_open_order(conn, order_id)
    in_flight = conn.execute(
        "SELECT COALESCE(SUM(quantity), 0) AS q FROM shipments WHERE order_id = %s AND status = 'dispatched'",
        (order_id,),
    ).fetchone()
    shippable = order["allocated_quantity"] - order["shipped_quantity"] - (int(in_flight["q"]) if in_flight else 0)
    if quantity > shippable:
        raise ApiError(409, "QUANTITY_EXCEEDS_ALLOCATION", "shipment exceeds the allocated, unshipped quantity")
    stock = _lock_stock(conn, warehouse_id, order["product_id"])
    if stock["on_hand"] < quantity:
        raise ApiError(409, "INSUFFICIENT_STOCK", "not enough stock on hand in the warehouse")
    conn.execute(
        "UPDATE stock_levels SET on_hand = on_hand - %s, reserved = GREATEST(reserved - %s, 0)"
        " WHERE warehouse_id = %s AND product_id = %s",
        (quantity, quantity, warehouse_id, order["product_id"]),
    )
    row = conn.execute(
        "INSERT INTO shipments (order_id, warehouse_id, quantity) VALUES (%s, %s, %s)"
        " RETURNING id, order_id, warehouse_id, quantity, status",
        (order_id, warehouse_id, quantity),
    ).fetchone()
    assert row is not None
    return row


def record_shipment_confirmed(conn: Conn, principal: Principal, *, event_id: str, shipment_id: int) -> dict[str, Any]:
    """Carrier callback (mock delivery): the shipment arrived at the buyer."""
    principal.require(Permission.EVENTS_WRITE)
    if not EVENT_ID.fullmatch(event_id):
        raise ApiError(422, "VALIDATION_FAILED", "invalid request: body.event_id")
    shipment = conn.execute("SELECT * FROM shipments WHERE id = %s FOR UPDATE", (shipment_id,)).fetchone()
    if shipment is None:
        raise ApiError(404, "SHIPMENT_NOT_FOUND", "shipment not found")
    conn.execute("INSERT INTO shipment_events (event_id, shipment_id) VALUES (%s, %s)", (event_id, shipment_id))
    conn.execute("UPDATE shipments SET status = 'confirmed' WHERE id = %s", (shipment_id,))
    conn.execute(
        "UPDATE sales_orders SET shipped_quantity = shipped_quantity + %(q)s,"
        " status = CASE WHEN shipped_quantity + %(q)s >= order_quantity THEN 'fulfilled' ELSE status END"
        " WHERE id = %(order)s",
        {"q": shipment["quantity"], "order": shipment["order_id"]},
    )
    return {
        "event_id": event_id,
        "shipment_id": shipment_id,
        "order_id": int(shipment["order_id"]),
        "processed": True,
        "duplicate": False,
    }


# ----------------------------------------------------------------------------------- reference data
def warehouse_stock(conn: Conn, principal: Principal, warehouse_id: int) -> dict[str, Any]:
    principal.require(Permission.STOCK_READ)
    warehouse = conn.execute("SELECT id, code, name FROM warehouses WHERE id = %s", (warehouse_id,)).fetchone()
    if warehouse is None:
        raise ApiError(404, "WAREHOUSE_NOT_FOUND", "warehouse not found")
    items = conn.execute(
        "SELECT s.product_id, p.sku, s.on_hand, s.reserved, s.on_hand - s.reserved AS available"
        " FROM stock_levels s JOIN products p ON p.id = s.product_id"
        " WHERE s.warehouse_id = %s ORDER BY s.product_id",
        (warehouse_id,),
    ).fetchall()
    return {**warehouse, "items": items}


def list_accounts(conn: Conn, principal: Principal) -> list[dict[str, Any]]:
    principal.require(Permission.ACCOUNTS_READ)
    return conn.execute("SELECT id, role, display_name, active FROM accounts ORDER BY id").fetchall()
