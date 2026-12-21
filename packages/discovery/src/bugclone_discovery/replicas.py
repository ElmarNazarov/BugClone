# SPDX-License-Identifier: Apache-2.0
"""In-process replica of the ``examples/warehouse-crm`` demo with its two planted defects.

The replica follows ``examples/warehouse-crm/app/service.py`` rule for rule (roles, visibility,
two-step allocation, dispatch, carrier events, error codes) on a SQLite store built from the demo's
dataset schema and fixture. ``overcommit`` and ``duplicate_events`` toggle the planted defects so the
engine and the bench can be exercised without Docker and false positives can be measured on the
fixed application. Synthetic data only; nothing here talks to a network or a real database.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from bugclone_discovery.appmodel import LoadedApp
from bugclone_discovery.testing import ApiError, SqliteStore
from bugclone_domain.models.oracle import HttpRequestSpec

PERMISSIONS = {
    "buyer": {"orders:create", "orders:read_own"},
    "warehouse_operator": {
        "orders:read_all",
        "allocations:write",
        "shipments:write",
        "events:write",
        "stock:read",
    },
    "test_admin": {
        "orders:create",
        "orders:read_own",
        "orders:read_all",
        "allocations:write",
        "shipments:write",
        "events:write",
        "stock:read",
        "accounts:read",
    },
}
EVENT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:\-]{0,63}$")


def _validation(field_name: str) -> ApiError:
    return ApiError(422, "VALIDATION_FAILED", f"invalid request: {field_name}")


def _int_field(body: Any, name: str, *, low: int = 1, high: int | None = None, required: bool = True) -> int | None:
    if not isinstance(body, dict):
        raise _validation("body")
    if name not in body or body[name] is None:
        if required:
            raise _validation(f"body.{name}")
        return None
    value = body[name]
    if isinstance(value, bool) or not isinstance(value, int) or value < low or (high is not None and value > high):
        raise _validation(f"body.{name}")
    return value


def _path_int(text: str, name: str) -> int:
    if not re.fullmatch(r"-?\d{1,18}", text):
        raise _validation(f"path.{name}")
    return int(text)


@dataclass
class Principal:
    account_id: str
    role: str
    display_name: str

    def has(self, permission: str) -> bool:
        return permission in PERMISSIONS.get(self.role, set())

    def require(self, permission: str) -> None:
        if not self.has(permission):
            raise ApiError(403, "FORBIDDEN", "the account's role does not allow this operation")


@dataclass
class WarehouseReplica:
    loaded: LoadedApp
    overcommit: bool = True
    duplicate_events: bool = True
    crash_on: set[str] = field(default_factory=set)
    store: SqliteStore = field(init=False)

    def __post_init__(self) -> None:
        assert self.loaded.dataset_schema is not None
        self.store = SqliteStore(self.loaded.dataset_schema, self.loaded.fixture)

    def reset(self) -> None:
        self.store.reset()

    # ------------------------------------------------------------------ routing
    def handle(self, request: HttpRequestSpec) -> tuple[int, Any]:
        method, path, body = request.method, request.path, request.body
        if method == "GET" and path == "/healthz":
            return 200, {"status": "ok", "database": "ok"}
        caller = self._auth(request.actor)
        routes: list[tuple[str, str, Any]] = [
            ("GET", r"/me", self._me),
            ("GET", r"/orders", self._list_orders),
            ("POST", r"/orders", self._create_order),
            ("GET", r"/orders/([^/]+)", self._get_order_route),
            ("POST", r"/orders/([^/]+)/cancel", self._cancel_order),
            ("POST", r"/orders/([^/]+)/allocations", self._reserve),
            ("POST", r"/allocations/([^/]+)/confirm", self._confirm),
            ("POST", r"/allocations/([^/]+)/release", self._release_route),
            ("POST", r"/orders/([^/]+)/shipments", self._dispatch),
            ("POST", r"/events/shipment-confirmed", self._event),
            ("GET", r"/warehouses/([^/]+)/stock", self._stock),
            ("GET", r"/accounts", self._accounts),
        ]
        for verb, pattern, handler in routes:
            match = re.fullmatch(pattern, path)
            if verb == method and match:
                if handler.__name__.lstrip("_") in self.crash_on:
                    raise RuntimeError("simulated crash")
                return handler(caller, *match.groups(), body=body, query=request.query)
        raise ApiError(404, "NOT_FOUND", "not found")

    def _auth(self, actor: str | None) -> Principal:
        if not actor:
            raise ApiError(401, "UNAUTHENTICATED", "a bearer token is required")
        row = self.store.one("SELECT id, role, display_name, active FROM accounts WHERE id = ?", (actor,))
        if row is None or not row["active"]:
            raise ApiError(401, "UNAUTHENTICATED", "the token is unknown or expired")
        return Principal(row["id"], row["role"], row["display_name"])

    # ------------------------------------------------------------------ handlers
    def _me(self, caller: Principal, **_: Any) -> tuple[int, Any]:
        return 200, {
            "account_id": caller.account_id,
            "role": caller.role,
            "display_name": caller.display_name,
            "permissions": sorted(PERMISSIONS[caller.role]),
        }

    def _order(self, caller: Principal, order_id: int) -> dict[str, Any]:
        order = self.store.one(
            "SELECT o.id, o.buyer_id, o.product_id, p.sku, p.name AS product_name, o.order_quantity,"
            " o.allocated_quantity, o.shipped_quantity, o.status, o.created_on"
            " FROM sales_orders o JOIN products p ON p.id = o.product_id WHERE o.id = ?",
            (order_id,),
        )
        visible = order is not None and (
            caller.has("orders:read_all") or (caller.has("orders:read_own") and order["buyer_id"] == caller.account_id)
        )
        if not visible or order is None:
            raise ApiError(404, "ORDER_NOT_FOUND", "order not found")
        order["allocations"] = self.store.all(
            "SELECT id, warehouse_id, quantity, status FROM allocations WHERE order_id = ? ORDER BY id", (order_id,)
        )
        order["shipments"] = self.store.all(
            "SELECT id, warehouse_id, quantity, status FROM shipments WHERE order_id = ? ORDER BY id", (order_id,)
        )
        return order

    def _get_order_route(self, caller: Principal, order_id: str, **_: Any) -> tuple[int, Any]:
        return 200, self._order(caller, _path_int(order_id, "order_id"))

    def _list_orders(self, caller: Principal, *, query: dict[str, str], **_: Any) -> tuple[int, Any]:
        if not (caller.has("orders:read_all") or caller.has("orders:read_own")):
            raise ApiError(403, "FORBIDDEN", "the account's role does not allow this operation")
        status = query.get("status")
        if status is not None and status not in ("open", "fulfilled", "cancelled"):
            raise _validation("query.status")
        limit = _path_int(query.get("limit", "50"), "limit")
        offset = _path_int(query.get("offset", "0"), "offset")
        if not 1 <= limit <= 200 or offset < 0:
            raise _validation("query.limit")
        buyer = None if caller.has("orders:read_all") else caller.account_id
        params = (buyer, buyer, status, status)
        total = self.store.one(
            "SELECT COUNT(*) AS n FROM sales_orders o"
            " WHERE (? IS NULL OR o.buyer_id = ?) AND (? IS NULL OR o.status = ?)",
            params,
        )
        items = self.store.all(
            "SELECT o.id, o.buyer_id, p.sku, o.order_quantity, o.allocated_quantity, o.shipped_quantity, o.status"
            " FROM sales_orders o JOIN products p ON p.id = o.product_id"
            " WHERE (? IS NULL OR o.buyer_id = ?) AND (? IS NULL OR o.status = ?) ORDER BY o.id LIMIT ? OFFSET ?",
            (*params, limit, offset),
        )
        return 200, {"items": items, "total": int(total["n"]) if total else 0, "limit": limit, "offset": offset}

    def _create_order(self, caller: Principal, *, body: Any, **_: Any) -> tuple[int, Any]:
        product_id = _int_field(body, "product_id")
        quantity = _int_field(body, "quantity", high=1000)
        buyer_id = body.get("buyer_id")
        if buyer_id is not None and not isinstance(buyer_id, str):
            raise _validation("body.buyer_id")
        caller.require("orders:create")
        if caller.role == "buyer":
            if buyer_id not in (None, caller.account_id):
                raise ApiError(403, "FORBIDDEN", "buyers can only order for themselves")
            buyer_id = caller.account_id
        elif buyer_id is None:
            raise _validation("body.buyer_id")
        buyer = self.store.one("SELECT role FROM accounts WHERE id = ? AND active", (buyer_id,))
        if buyer is None or buyer["role"] != "buyer":
            raise ApiError(404, "BUYER_NOT_FOUND", "buyer not found")
        if self.store.one("SELECT 1 AS x FROM products WHERE id = ?", (product_id,)) is None:
            raise ApiError(404, "PRODUCT_NOT_FOUND", "product not found")
        cursor = self.store.execute(
            "INSERT INTO sales_orders (buyer_id, product_id, order_quantity, allocated_quantity, shipped_quantity,"
            " status, created_on) VALUES (?, ?, ?, 0, 0, 'open', '2026-04-20')",
            (buyer_id, product_id, quantity),
        )
        return 201, self._order(caller, int(cursor.lastrowid or 0))

    def _open_order(self, order_id: int) -> dict[str, Any]:
        order = self.store.one("SELECT * FROM sales_orders WHERE id = ?", (order_id,))
        if order is None:
            raise ApiError(404, "ORDER_NOT_FOUND", "order not found")
        if order["status"] != "open":
            raise ApiError(409, "ORDER_NOT_OPEN", "order is not open")
        return order

    def _cancel_order(self, caller: Principal, order_id: str, **_: Any) -> tuple[int, Any]:
        oid = _path_int(order_id, "order_id")
        caller.require("orders:create")
        order = self.store.one("SELECT * FROM sales_orders WHERE id = ?", (oid,))
        if order is None or not (caller.role == "test_admin" or order["buyer_id"] == caller.account_id):
            raise ApiError(404, "ORDER_NOT_FOUND", "order not found")
        if order["status"] != "open":
            raise ApiError(409, "ORDER_NOT_OPEN", "order is not open")
        if order["allocated_quantity"] > 0:
            raise ApiError(409, "ORDER_ALREADY_ALLOCATED", "orders with confirmed allocations cannot be cancelled")
        for alloc in self.store.all("SELECT id FROM allocations WHERE order_id = ? AND status = 'reserved'", (oid,)):
            self._release(alloc["id"], order["product_id"])
        self.store.execute("UPDATE sales_orders SET status = 'cancelled' WHERE id = ?", (oid,))
        return 200, self._order(caller, oid)

    def _stock_row(self, warehouse_id: int, product_id: int) -> dict[str, Any]:
        if self.store.one("SELECT 1 AS x FROM warehouses WHERE id = ?", (warehouse_id,)) is None:
            raise ApiError(404, "WAREHOUSE_NOT_FOUND", "warehouse not found")
        stock = self.store.one(
            "SELECT on_hand, reserved FROM stock_levels WHERE warehouse_id = ? AND product_id = ?",
            (warehouse_id, product_id),
        )
        if stock is None:
            raise ApiError(409, "INSUFFICIENT_STOCK", "the warehouse does not stock this product")
        return stock

    def _reserve(self, caller: Principal, order_id: str, *, body: Any, **_: Any) -> tuple[int, Any]:
        oid = _path_int(order_id, "order_id")
        warehouse_id = _int_field(body, "warehouse_id")
        quantity = _int_field(body, "quantity", high=1000)
        assert warehouse_id is not None and quantity is not None
        caller.require("allocations:write")
        order = self._open_order(oid)
        committed = order["allocated_quantity"]
        if quantity > order["order_quantity"] - committed:
            raise ApiError(409, "QUANTITY_EXCEEDS_ORDER", "reservation exceeds the unallocated order quantity")
        stock = self._stock_row(warehouse_id, order["product_id"])
        if stock["on_hand"] - stock["reserved"] < quantity:
            raise ApiError(409, "INSUFFICIENT_STOCK", "not enough available stock in the warehouse")
        self.store.execute(
            "UPDATE stock_levels SET reserved = reserved + ? WHERE warehouse_id = ? AND product_id = ?",
            (quantity, warehouse_id, order["product_id"]),
        )
        cursor = self.store.execute(
            "INSERT INTO allocations (order_id, warehouse_id, quantity, status) VALUES (?, ?, ?, 'reserved')",
            (oid, warehouse_id, quantity),
        )
        return 201, {
            "id": int(cursor.lastrowid or 0),
            "order_id": oid,
            "warehouse_id": warehouse_id,
            "quantity": quantity,
            "status": "reserved",
        }

    def _reserved_allocation(self, allocation_id: int) -> dict[str, Any]:
        alloc = self.store.one("SELECT * FROM allocations WHERE id = ?", (allocation_id,))
        if alloc is None:
            raise ApiError(404, "ALLOCATION_NOT_FOUND", "allocation not found")
        if alloc["status"] != "reserved":
            raise ApiError(409, "ALLOCATION_NOT_RESERVED", "allocation is not in the reserved state")
        return alloc

    def _confirm(self, caller: Principal, allocation_id: str, **_: Any) -> tuple[int, Any]:
        aid = _path_int(allocation_id, "allocation_id")
        caller.require("allocations:write")
        alloc = self._reserved_allocation(aid)
        order = self._open_order(alloc["order_id"])
        if not self.overcommit and order["allocated_quantity"] + alloc["quantity"] > order["order_quantity"]:
            # patches/fix-allocation-overcommit.patch: re-check under the order lock at confirmation
            raise ApiError(409, "ALLOCATION_EXCEEDS_ORDER", "confirming would allocate more than the order quantity")
        self.store.execute("UPDATE allocations SET status = 'confirmed' WHERE id = ?", (aid,))
        self.store.execute(
            "UPDATE sales_orders SET allocated_quantity = allocated_quantity + ? WHERE id = ?",
            (alloc["quantity"], alloc["order_id"]),
        )
        return 200, self._order(caller, int(alloc["order_id"]))

    def _release(self, allocation_id: int, product_id: int) -> None:
        alloc = self._reserved_allocation(allocation_id)
        self.store.execute("UPDATE allocations SET status = 'released' WHERE id = ?", (allocation_id,))
        self.store.execute(
            "UPDATE stock_levels SET reserved = MAX(reserved - ?, 0) WHERE warehouse_id = ? AND product_id = ?",
            (alloc["quantity"], alloc["warehouse_id"], product_id),
        )

    def _release_route(self, caller: Principal, allocation_id: str, **_: Any) -> tuple[int, Any]:
        aid = _path_int(allocation_id, "allocation_id")
        caller.require("allocations:write")
        alloc = self._reserved_allocation(aid)
        order = self.store.one("SELECT product_id FROM sales_orders WHERE id = ?", (alloc["order_id"],))
        assert order is not None
        self._release(aid, order["product_id"])
        return 200, self._order(caller, int(alloc["order_id"]))

    def _dispatch(self, caller: Principal, order_id: str, *, body: Any, **_: Any) -> tuple[int, Any]:
        oid = _path_int(order_id, "order_id")
        warehouse_id = _int_field(body, "warehouse_id")
        quantity = _int_field(body, "quantity", high=1000)
        assert warehouse_id is not None and quantity is not None
        caller.require("shipments:write")
        order = self._open_order(oid)
        in_flight = self.store.one(
            "SELECT COALESCE(SUM(quantity), 0) AS q FROM shipments WHERE order_id = ? AND status = 'dispatched'",
            (oid,),
        )
        shippable = order["allocated_quantity"] - order["shipped_quantity"] - (int(in_flight["q"]) if in_flight else 0)
        if quantity > shippable:
            raise ApiError(409, "QUANTITY_EXCEEDS_ALLOCATION", "shipment exceeds the allocated, unshipped quantity")
        stock = self._stock_row(warehouse_id, order["product_id"])
        if stock["on_hand"] < quantity:
            raise ApiError(409, "INSUFFICIENT_STOCK", "not enough stock on hand in the warehouse")
        self.store.execute(
            "UPDATE stock_levels SET on_hand = on_hand - ?, reserved = MAX(reserved - ?, 0)"
            " WHERE warehouse_id = ? AND product_id = ?",
            (quantity, quantity, warehouse_id, order["product_id"]),
        )
        cursor = self.store.execute(
            "INSERT INTO shipments (order_id, warehouse_id, quantity, status) VALUES (?, ?, ?, 'dispatched')",
            (oid, warehouse_id, quantity),
        )
        return 201, {
            "id": int(cursor.lastrowid or 0),
            "order_id": oid,
            "warehouse_id": warehouse_id,
            "quantity": quantity,
            "status": "dispatched",
        }

    def _event(self, caller: Principal, *, body: Any, **_: Any) -> tuple[int, Any]:
        if not isinstance(body, dict) or not isinstance(body.get("event_id"), str):
            raise _validation("body.event_id")
        event_id = body["event_id"]
        if not 1 <= len(event_id) <= 64:
            raise _validation("body.event_id")
        shipment_id = _int_field(body, "shipment_id")
        caller.require("events:write")
        if not EVENT_ID.fullmatch(event_id):
            raise _validation("body.event_id")
        shipment = self.store.one("SELECT * FROM shipments WHERE id = ?", (shipment_id,))
        if shipment is None:
            raise ApiError(404, "SHIPMENT_NOT_FOUND", "shipment not found")
        if not self.duplicate_events:
            seen = self.store.one("SELECT 1 AS x FROM shipment_events WHERE event_id = ?", (event_id,))
            if seen is not None or shipment["status"] == "confirmed":
                return 200, {
                    "event_id": event_id,
                    "shipment_id": shipment_id,
                    "order_id": int(shipment["order_id"]),
                    "processed": False,
                    "duplicate": True,
                }
        self.store.execute(
            "INSERT INTO shipment_events (event_id, shipment_id, kind, received_at)"
            " VALUES (?, ?, 'shipment_confirmed', '2026-04-20T00:00:00Z')",
            (event_id, shipment_id),
        )
        self.store.execute("UPDATE shipments SET status = 'confirmed' WHERE id = ?", (shipment_id,))
        q = shipment["quantity"]
        self.store.execute(
            "UPDATE sales_orders SET shipped_quantity = shipped_quantity + ?,"
            " status = CASE WHEN shipped_quantity + ? >= order_quantity THEN 'fulfilled' ELSE status END"
            " WHERE id = ?",
            (q, q, shipment["order_id"]),
        )
        return 200, {
            "event_id": event_id,
            "shipment_id": shipment_id,
            "order_id": int(shipment["order_id"]),
            "processed": True,
            "duplicate": False,
        }

    def _stock(self, caller: Principal, warehouse_id: str, **_: Any) -> tuple[int, Any]:
        wid = _path_int(warehouse_id, "warehouse_id")
        caller.require("stock:read")
        warehouse = self.store.one("SELECT id, code, name FROM warehouses WHERE id = ?", (wid,))
        if warehouse is None:
            raise ApiError(404, "WAREHOUSE_NOT_FOUND", "warehouse not found")
        warehouse["items"] = self.store.all(
            "SELECT s.product_id, p.sku, s.on_hand, s.reserved, s.on_hand - s.reserved AS available"
            " FROM stock_levels s JOIN products p ON p.id = s.product_id WHERE s.warehouse_id = ?"
            " ORDER BY s.product_id",
            (wid,),
        )
        return 200, warehouse

    def _accounts(self, caller: Principal, **_: Any) -> tuple[int, Any]:
        caller.require("accounts:read")
        rows = self.store.all("SELECT id, role, display_name, active FROM accounts ORDER BY id")
        return 200, [{**r, "active": bool(r["active"])} for r in rows]


# ====================================================================================== demo order system
@dataclass
class OrderSystemReplica:
    """In-process replica of ``examples/demo-order-system`` (JSON API, no authentication).

    Follows ``examples/demo-order-system/app/orders.py``: an order closes once fully shipped, and the
    planted defect (``overshipment``) checks a shipment only against the ordered quantity, not against what
    was already shipped (``patches/fix-overshipment.patch`` checks the remaining quantity)."""

    loaded: LoadedApp
    overshipment: bool = True
    store: SqliteStore = field(init=False)

    def __post_init__(self) -> None:
        assert self.loaded.dataset_schema is not None
        self.store = SqliteStore(self.loaded.dataset_schema, self.loaded.fixture)

    def reset(self) -> None:
        self.store.reset()

    def handle(self, request: HttpRequestSpec) -> tuple[int, Any]:
        method, path, body = request.method, request.path, request.body
        if method == "GET" and path == "/healthz":
            return 200, {"status": "ok", "database": "ok"}
        routes: list[tuple[str, str, Any]] = [
            ("GET", r"/orders", self._list_orders),
            ("POST", r"/orders", self._create_order),
            ("GET", r"/orders/([^/]+)", self._get_order_route),
            ("POST", r"/orders/([^/]+)/ship", self._ship),
            ("GET", r"/customers/([^/]+)", self._customer),
        ]
        for verb, pattern, handler in routes:
            match = re.fullmatch(pattern, path)
            if verb == method and match:
                return handler(*match.groups(), body=body, query=request.query)
        raise ApiError(404, "NOT_FOUND", "not found")

    def _order(self, order_id: int) -> dict[str, Any]:
        row = self.store.one(
            "SELECT o.id, o.customer_id, c.name AS customer_name, o.product_id, p.sku, p.name AS product_name,"
            " o.ordered_quantity, o.status, o.placed_at,"
            " COALESCE((SELECT SUM(s.quantity) FROM shipments s WHERE s.order_id = o.id), 0) AS shipped"
            " FROM orders o JOIN customers c ON c.id = o.customer_id JOIN products p ON p.id = o.product_id"
            " WHERE o.id = ?",
            (order_id,),
        )
        if row is None:
            raise ApiError(404, "ORDER_NOT_FOUND", "order not found")
        shipments = self.store.all(
            "SELECT id, quantity, shipped_at FROM shipments WHERE order_id = ? ORDER BY id", (order_id,)
        )
        ordered, shipped = int(row["ordered_quantity"]), int(row["shipped"])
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
            "shipments": shipments,
        }

    def _get_order_route(self, order_id: str, **_: Any) -> tuple[int, Any]:
        return 200, self._order(_path_int(order_id, "order_id"))

    def _list_orders(self, *, query: dict[str, str], **_: Any) -> tuple[int, Any]:
        status = query.get("status")
        limit = int(query.get("limit") or 50)
        offset = int(query.get("offset") or 0)
        total = self.store.one("SELECT COUNT(*) AS n FROM orders o WHERE (? IS NULL OR o.status = ?)", (status, status))
        rows = self.store.all(
            "SELECT o.id, o.customer_id, p.sku, o.ordered_quantity AS ordered, o.status,"
            " COALESCE((SELECT SUM(s.quantity) FROM shipments s WHERE s.order_id = o.id), 0) AS shipped"
            " FROM orders o JOIN products p ON p.id = o.product_id WHERE (? IS NULL OR o.status = ?)"
            " ORDER BY o.id LIMIT ? OFFSET ?",
            (status, status, limit, offset),
        )
        return 200, {"items": rows, "total": int(total["n"]) if total else 0, "limit": limit, "offset": offset}

    def _create_order(self, *, body: Any, **_: Any) -> tuple[int, Any]:
        customer_id = _int_field(body, "customer_id")
        product_id = _int_field(body, "product_id")
        quantity = _int_field(body, "quantity", high=1000)
        if self.store.one("SELECT 1 AS x FROM customers WHERE id = ?", (customer_id,)) is None:
            raise ApiError(422, "UNKNOWN_CUSTOMER", "customer does not exist")
        if self.store.one("SELECT 1 AS x FROM products WHERE id = ?", (product_id,)) is None:
            raise ApiError(422, "UNKNOWN_PRODUCT", "product does not exist")
        cursor = self.store.execute(
            "INSERT INTO orders (customer_id, product_id, ordered_quantity, status, placed_at)"
            " VALUES (?, ?, ?, 'open', '2026-04-20')",
            (customer_id, product_id, quantity),
        )
        return 201, self._order(int(cursor.lastrowid or 0))

    def _ship(self, order_id: str, *, body: Any, **_: Any) -> tuple[int, Any]:
        oid = _path_int(order_id, "order_id")
        quantity = _int_field(body, "quantity", high=1000)
        assert quantity is not None
        order = self.store.one("SELECT id, ordered_quantity, status FROM orders WHERE id = ?", (oid,))
        if order is None:
            raise ApiError(404, "ORDER_NOT_FOUND", "order not found")
        if order["status"] != "open":
            raise ApiError(409, "ORDER_NOT_OPEN", "only open orders can be shipped")
        shipped_before = int(
            self.store.one("SELECT COALESCE(SUM(quantity), 0) AS q FROM shipments WHERE order_id = ?", (oid,))["q"]  # type: ignore[index]
        )
        limit = order["ordered_quantity"] if self.overshipment else order["ordered_quantity"] - shipped_before
        if quantity > limit:
            code = "QUANTITY_EXCEEDS_ORDER" if self.overshipment else "QUANTITY_EXCEEDS_REMAINING"
            raise ApiError(409, code, "shipment quantity exceeds the allowed quantity")
        cursor = self.store.execute(
            "INSERT INTO shipments (order_id, quantity, shipped_at) VALUES (?, ?, '2026-04-20T10:00:00Z')",
            (oid, quantity),
        )
        if shipped_before + quantity >= order["ordered_quantity"]:
            self.store.execute("UPDATE orders SET status = 'fulfilled' WHERE id = ?", (oid,))
        return 201, {"shipment_id": int(cursor.lastrowid or 0), "order": self._order(oid)}

    def _customer(self, customer_id: str, **_: Any) -> tuple[int, Any]:
        cid = _path_int(customer_id, "customer_id")
        row = self.store.one(
            "SELECT c.id, c.name, c.region, c.created_at,"
            " (SELECT COUNT(*) FROM orders o WHERE o.customer_id = c.id) AS order_count"
            " FROM customers c WHERE c.id = ?",
            (cid,),
        )
        if row is None:
            raise ApiError(404, "CUSTOMER_NOT_FOUND", "customer not found")
        return 200, row
