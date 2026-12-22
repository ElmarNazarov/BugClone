# SPDX-License-Identifier: Apache-2.0
"""Inventory service: applies ``order_placed`` events and serves the stock.

Events reach the service over HTTP: the inventory dispatcher (``app/dispatcher.py``) consumes the RabbitMQ queue
and posts each event to ``POST /events/{event_id}/apply``. The handler applies the event in one database
transaction and answers after the commit; the dispatcher acknowledges the message only on a 2xx answer, so an
answer that is lost on the way back makes RabbitMQ deliver the event again (at least once).
"""

from __future__ import annotations

import re
from typing import Any

from fastapi import Body, FastAPI
from fastapi.responses import JSONResponse

from app.db import connect
from app.reservations import apply_order_placed

APP_NAME = "demo-events-inventory"
EVENT_ID = re.compile(r"^evt-[0-9]{1,9}$")
EVENT_FIELDS = ("event_id", "order_id", "product_id", "quantity")
app = FastAPI(title="Demo events - inventory service", version="1.0.0")


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}})


@app.get("/healthz")
def healthz() -> Any:
    try:
        with connect(APP_NAME) as conn:
            conn.execute("SELECT 1")
    except Exception:
        return _error(503, "NOT_READY", "database not reachable")
    return {"status": "ok", "database": "ok"}


@app.get("/stock/{product_id}")
def get_stock(product_id: int) -> Any:
    with connect(APP_NAME) as conn:
        row = conn.execute(
            "SELECT product_id, on_hand, reserved FROM stock_items WHERE product_id = %s", (product_id,)
        ).fetchone()
    if row is None:
        return _error(404, "STOCK_NOT_FOUND", "no stock item for this product")
    return {**dict(row), "available": row["on_hand"] - row["reserved"]}


@app.post("/events/{event_id}/apply")
def apply_event(event_id: str, event: dict[str, Any] = Body(...)) -> Any:
    if not EVENT_ID.match(event_id):
        return _error(400, "INVALID_EVENT_ID", "unexpected event id")
    if any(f not in event for f in EVENT_FIELDS) or event["event_id"] != event_id:
        return _error(400, "INVALID_EVENT", "the event does not match the order_placed contract")
    if event.get("event_type") != "order_placed":
        return _error(400, "UNSUPPORTED_EVENT", "only order_placed events are handled")
    with connect(APP_NAME) as conn:
        changed = apply_order_placed(conn, event)
    return {"event_id": event_id, "applied": bool(changed)}
