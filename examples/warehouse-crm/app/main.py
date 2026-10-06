"""Warehouse CRM HTTP API (FastAPI). Bearer-token auth with roles buyer / warehouse_operator / test_admin."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from typing import Annotated, Literal

import psycopg
from fastapi import Depends, FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from psycopg.rows import DictRow
from pydantic import BaseModel, Field

from app import service as svc
from app.auth import Principal, authenticate
from app.db import connect
from app.errors import ApiError

app = FastAPI(
    title="Warehouse CRM",
    version="1.0.0",
    description=(
        "Fictional warehouse CRM (orders, two-step stock allocation, shipments, carrier events) used to "
        "demonstrate BugClone autonomous discovery. All data and accounts are synthetic."
    ),
)

Status = Literal["open", "fulfilled", "cancelled"]


# ----------------------------------------------------------------------------------- schemas
class ErrorBody(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    error: ErrorBody


class Health(BaseModel):
    status: Literal["ok"]
    database: Literal["ok"]


class Me(BaseModel):
    account_id: str
    role: Literal["buyer", "warehouse_operator", "test_admin"]
    display_name: str
    permissions: list[str]


class Allocation(BaseModel):
    id: int
    warehouse_id: int
    quantity: int
    status: Literal["reserved", "confirmed", "released"]


class Shipment(BaseModel):
    id: int
    warehouse_id: int
    quantity: int
    status: Literal["dispatched", "confirmed"]


class Order(BaseModel):
    id: int
    buyer_id: str
    product_id: int
    sku: str
    product_name: str
    order_quantity: int
    allocated_quantity: int = Field(description="Sum of confirmed allocations")
    shipped_quantity: int = Field(description="Quantity confirmed as delivered by the carrier")
    status: Status
    created_on: date
    allocations: list[Allocation]
    shipments: list[Shipment]


class OrderSummary(BaseModel):
    id: int
    buyer_id: str
    sku: str
    order_quantity: int
    allocated_quantity: int
    shipped_quantity: int
    status: Status


class OrderList(BaseModel):
    items: list[OrderSummary]
    total: int
    limit: int
    offset: int


class CreateOrder(BaseModel):
    product_id: int = Field(gt=0)
    quantity: int = Field(gt=0, le=1000)
    buyer_id: str | None = Field(default=None, description="Required for test_admin, implied for buyers")


class ReserveRequest(BaseModel):
    warehouse_id: int = Field(gt=0)
    quantity: int = Field(gt=0, le=1000)


class NewAllocation(BaseModel):
    id: int
    order_id: int
    warehouse_id: int
    quantity: int
    status: Literal["reserved"]


class DispatchRequest(BaseModel):
    warehouse_id: int = Field(gt=0)
    quantity: int = Field(gt=0, le=1000)


class NewShipment(BaseModel):
    id: int
    order_id: int
    warehouse_id: int
    quantity: int
    status: Literal["dispatched"]


class ShipmentConfirmedEvent(BaseModel):
    event_id: str = Field(min_length=1, max_length=64, description="Carrier event id (retries reuse it)")
    shipment_id: int = Field(gt=0)


class EventResult(BaseModel):
    event_id: str
    shipment_id: int
    order_id: int
    processed: bool
    duplicate: bool


class StockItem(BaseModel):
    product_id: int
    sku: str
    on_hand: int
    reserved: int
    available: int


class WarehouseStock(BaseModel):
    id: int
    code: str
    name: str
    items: list[StockItem]


class Account(BaseModel):
    id: str
    role: str
    display_name: str
    active: bool


AUTH_ERRORS: dict[int | str, dict[str, type]] = {
    401: {"model": ErrorResponse},
    403: {"model": ErrorResponse},
    404: {"model": ErrorResponse},
    409: {"model": ErrorResponse},
    422: {"model": ErrorResponse},
}


# ----------------------------------------------------------------------------------- auth
Conn = psycopg.Connection[DictRow]

bearer = HTTPBearer(
    auto_error=False,
    scheme_name="testToken",
    description="Synthetic test token minted at seed time by `python -m app.issue_tokens`",
)
Credentials = Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]


@contextmanager
def session(credentials: HTTPAuthorizationCredentials | None) -> Iterator[tuple[Conn, Principal]]:
    """One transaction per request, committed before the response is sent (rolled back on errors)."""
    with connect() as conn:
        yield conn, authenticate(conn, credentials.credentials if credentials else None)


# ----------------------------------------------------------------------------------- error handling
@app.exception_handler(ApiError)
async def _api_error(_: Request, exc: ApiError) -> JSONResponse:
    headers = {"WWW-Authenticate": "Bearer"} if exc.status == 401 else None
    return JSONResponse({"error": {"code": exc.code, "message": exc.message}}, status_code=exc.status, headers=headers)


@app.exception_handler(RequestValidationError)
async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
    fields = sorted({".".join(str(p) for p in e.get("loc", ())) for e in exc.errors()})
    return JSONResponse(
        {"error": {"code": "VALIDATION_FAILED", "message": "invalid request: " + ", ".join(fields)}}, 422
    )


@app.exception_handler(psycopg.OperationalError)
async def _db_unavailable(_: Request, __: psycopg.OperationalError) -> JSONResponse:
    return JSONResponse({"error": {"code": "DATABASE_UNAVAILABLE", "message": "database unavailable"}}, 503)


# ----------------------------------------------------------------------------------- routes
@app.get("/healthz", operation_id="health", response_model=Health, responses={503: {"model": ErrorResponse}})
def health() -> dict[str, str]:
    with connect() as conn:
        conn.execute("SELECT 1")
    return {"status": "ok", "database": "ok"}


@app.get("/me", operation_id="get_me", response_model=Me, responses=AUTH_ERRORS)
def get_me(credentials: Credentials) -> dict[str, object]:
    with session(credentials) as (_, caller):
        return {
            "account_id": caller.account_id,
            "role": caller.role,
            "display_name": caller.display_name,
            "permissions": sorted(p.value for p in caller.permissions),
        }


@app.get("/orders", operation_id="list_orders", response_model=OrderList, responses=AUTH_ERRORS)
def list_orders(
    credentials: Credentials,
    status: Status | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, object]:
    with session(credentials) as (conn, caller):
        return svc.list_orders(conn, caller, status=status, limit=limit, offset=offset)


@app.post("/orders", operation_id="create_order", response_model=Order, status_code=201, responses=AUTH_ERRORS)
def create_order(credentials: Credentials, body: CreateOrder) -> dict[str, object]:
    with session(credentials) as (conn, caller):
        order_id = svc.create_order(
            conn, caller, product_id=body.product_id, quantity=body.quantity, buyer_id=body.buyer_id
        )
        return svc.get_order(conn, caller, order_id)


@app.get("/orders/{order_id}", operation_id="get_order", response_model=Order, responses=AUTH_ERRORS)
def get_order(credentials: Credentials, order_id: int) -> dict[str, object]:
    with session(credentials) as (conn, caller):
        return svc.get_order(conn, caller, order_id)


@app.post("/orders/{order_id}/cancel", operation_id="cancel_order", response_model=Order, responses=AUTH_ERRORS)
def cancel_order(credentials: Credentials, order_id: int) -> dict[str, object]:
    with session(credentials) as (conn, caller):
        svc.cancel_order(conn, caller, order_id)
        return svc.get_order(conn, caller, order_id)


@app.post(
    "/orders/{order_id}/allocations",
    operation_id="reserve_allocation",
    response_model=NewAllocation,
    status_code=201,
    responses=AUTH_ERRORS,
)
def reserve_allocation(credentials: Credentials, order_id: int, body: ReserveRequest) -> dict[str, object]:
    with session(credentials) as (conn, caller):
        return svc.reserve_allocation(conn, caller, order_id, warehouse_id=body.warehouse_id, quantity=body.quantity)


@app.post(
    "/allocations/{allocation_id}/confirm",
    operation_id="confirm_allocation",
    response_model=Order,
    responses=AUTH_ERRORS,
)
def confirm_allocation(credentials: Credentials, allocation_id: int) -> dict[str, object]:
    with session(credentials) as (conn, caller):
        order_id = svc.confirm_allocation(conn, caller, allocation_id)
        return svc.get_order(conn, caller, order_id)


@app.post(
    "/allocations/{allocation_id}/release",
    operation_id="release_allocation",
    response_model=Order,
    responses=AUTH_ERRORS,
)
def release_allocation(credentials: Credentials, allocation_id: int) -> dict[str, object]:
    with session(credentials) as (conn, caller):
        order_id = svc.release_allocation(conn, caller, allocation_id)
        return svc.get_order(conn, caller, order_id)


@app.post(
    "/orders/{order_id}/shipments",
    operation_id="dispatch_shipment",
    response_model=NewShipment,
    status_code=201,
    responses=AUTH_ERRORS,
)
def dispatch_shipment(credentials: Credentials, order_id: int, body: DispatchRequest) -> dict[str, object]:
    with session(credentials) as (conn, caller):
        return svc.dispatch_shipment(conn, caller, order_id, warehouse_id=body.warehouse_id, quantity=body.quantity)


@app.post(
    "/events/shipment-confirmed",
    operation_id="shipment_confirmed_event",
    response_model=EventResult,
    responses=AUTH_ERRORS,
)
def shipment_confirmed_event(credentials: Credentials, body: ShipmentConfirmedEvent) -> dict[str, object]:
    with session(credentials) as (conn, caller):
        return svc.record_shipment_confirmed(conn, caller, event_id=body.event_id, shipment_id=body.shipment_id)


@app.get(
    "/warehouses/{warehouse_id}/stock",
    operation_id="get_warehouse_stock",
    response_model=WarehouseStock,
    responses=AUTH_ERRORS,
)
def get_warehouse_stock(credentials: Credentials, warehouse_id: int) -> dict[str, object]:
    with session(credentials) as (conn, caller):
        return svc.warehouse_stock(conn, caller, warehouse_id)


@app.get("/accounts", operation_id="list_accounts", response_model=list[Account], responses=AUTH_ERRORS)
def list_accounts(credentials: Credentials) -> list[dict[str, object]]:
    with session(credentials) as (conn, caller):
        return svc.list_accounts(conn, caller)
