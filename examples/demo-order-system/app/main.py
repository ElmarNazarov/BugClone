"""Demo Order System HTTP API + server-rendered UI (FastAPI)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Literal
from urllib.parse import parse_qs

import psycopg
from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app import orders as svc
from app import ui
from app.db import connect
from app.orders import ApiError

app = FastAPI(
    title="Demo Order System",
    version="1.0.0",
    description="Fictional order and shipment service used to demonstrate BugClone. All data is synthetic.",
)


# ----------------------------------------------------------------------------------- schemas
class ErrorBody(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    error: ErrorBody


class Health(BaseModel):
    status: Literal["ok"]
    database: Literal["ok"]


class Shipment(BaseModel):
    id: int
    quantity: int
    shipped_at: datetime


class Order(BaseModel):
    id: int
    customer_id: int
    customer_name: str
    product_id: int
    sku: str
    product_name: str
    ordered: int = Field(description="Ordered quantity")
    shipped: int = Field(description="Total quantity shipped so far")
    remaining: int
    status: Literal["open", "fulfilled", "cancelled"]
    placed_at: date
    shipments: list[Shipment]


class OrderSummary(BaseModel):
    id: int
    customer_id: int
    sku: str
    ordered: int
    shipped: int
    status: Literal["open", "fulfilled", "cancelled"]


class OrderList(BaseModel):
    items: list[OrderSummary]
    total: int
    limit: int
    offset: int


class CreateOrder(BaseModel):
    customer_id: int = Field(gt=0)
    product_id: int = Field(gt=0)
    quantity: int = Field(gt=0, le=1000)


class ShipRequest(BaseModel):
    quantity: int = Field(gt=0, le=1000)


class ShipResult(BaseModel):
    shipment_id: int
    order: Order


class Customer(BaseModel):
    id: int
    name: str
    region: str
    created_at: date
    order_count: int


ERRORS = {404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}, 422: {"model": ErrorResponse}}


# ----------------------------------------------------------------------------------- error handling
@app.exception_handler(ApiError)
async def _api_error(_: Request, exc: ApiError) -> JSONResponse:
    return JSONResponse({"error": {"code": exc.code, "message": exc.message}}, status_code=exc.status)


@app.exception_handler(RequestValidationError)
async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
    fields = sorted({".".join(str(p) for p in e.get("loc", ())) for e in exc.errors()})
    message = "invalid request: " + ", ".join(fields)
    return JSONResponse({"error": {"code": "VALIDATION_FAILED", "message": message}}, status_code=422)


@app.exception_handler(psycopg.OperationalError)
async def _db_unavailable(_: Request, __: psycopg.OperationalError) -> JSONResponse:
    return JSONResponse({"error": {"code": "DATABASE_UNAVAILABLE", "message": "database unavailable"}}, 503)


# ----------------------------------------------------------------------------------- JSON API
@app.get("/healthz", operation_id="health", response_model=Health, responses={503: {"model": ErrorResponse}})
def health() -> dict[str, str]:
    with connect() as conn:
        conn.execute("SELECT 1")
    return {"status": "ok", "database": "ok"}


@app.get("/orders", operation_id="list_orders", response_model=OrderList)
def list_orders(
    status: Literal["open", "fulfilled", "cancelled"] | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict:
    with connect() as conn:
        return svc.list_orders(conn, status=status, limit=limit, offset=offset)


@app.post("/orders", operation_id="create_order", response_model=Order, status_code=201, responses=ERRORS)
def create_order(body: CreateOrder) -> dict:
    with connect() as conn:
        order_id = svc.create_order(
            conn, customer_id=body.customer_id, product_id=body.product_id, quantity=body.quantity
        )
        return svc.get_order(conn, order_id)


@app.get("/orders/{order_id}", operation_id="get_order", response_model=Order, responses=ERRORS)
def get_order(order_id: int) -> dict:
    with connect() as conn:
        return svc.get_order(conn, order_id)


@app.post(
    "/orders/{order_id}/ship",
    operation_id="ship_order",
    response_model=ShipResult,
    status_code=201,
    responses=ERRORS,
)
def ship_order(order_id: int, body: ShipRequest) -> dict:
    with connect() as conn:
        shipment_id = svc.ship_order(conn, order_id, body.quantity)
        return {"shipment_id": shipment_id, "order": svc.get_order(conn, order_id)}


@app.get("/customers/{customer_id}", operation_id="get_customer", response_model=Customer, responses=ERRORS)
def get_customer(customer_id: int) -> dict:
    with connect() as conn:
        return svc.get_customer(conn, customer_id)


# ----------------------------------------------------------------------------------- HTML UI
def _render_order(order_id: int, error: str | None, shipped_ok: bool) -> tuple[str, int]:
    with connect() as conn:
        try:
            order = svc.get_order(conn, order_id)
        except ApiError:
            return ui.not_found_page(), 404
    return ui.order_page(order, error=error, shipped_ok=shipped_ok), 200


@app.get("/ui/orders", include_in_schema=False, response_class=HTMLResponse)
def ui_orders(offset: int = Query(default=0, ge=0)) -> HTMLResponse:
    with connect() as conn:
        listing = svc.list_orders(conn, status=None, limit=100, offset=offset)
    return HTMLResponse(ui.orders_page(listing))


@app.get("/ui/orders/{order_id}", include_in_schema=False, response_class=HTMLResponse)
def ui_order(order_id: int, error: str | None = None, shipped: int | None = None) -> HTMLResponse:
    html, status = _render_order(order_id, error, shipped == 1)
    return HTMLResponse(html, status_code=status)


def _ship_from_form(order_id: int, quantity: int) -> str | None:
    try:
        with connect() as conn:
            svc.ship_order(conn, order_id, quantity)
    except ApiError as exc:
        return exc.code
    return None


@app.post("/ui/orders/{order_id}/ship", include_in_schema=False)
async def ui_ship(order_id: int, request: Request) -> RedirectResponse:
    raw = (await request.body())[:1024].decode("utf-8", "replace")
    values = parse_qs(raw, max_num_fields=5).get("quantity", [""])
    try:
        quantity = int(values[0])
    except ValueError:
        quantity = 0
    if not 1 <= quantity <= 1000:
        return RedirectResponse(f"/ui/orders/{order_id}?error=INVALID_QUANTITY", status_code=303)
    code = await run_in_threadpool(_ship_from_form, order_id, quantity)
    target = f"/ui/orders/{order_id}?error={code}" if code else f"/ui/orders/{order_id}?shipped=1"
    return RedirectResponse(target, status_code=303)
