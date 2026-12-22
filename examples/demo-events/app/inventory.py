# SPDX-License-Identifier: Apache-2.0
"""Inventory service (consumer): consumes ``order_placed`` events and reserves stock.

The consumer works in batches: ``POST /consumer/drain`` (called by the scheduler in production and by the
oracle in the sandbox) takes messages from the queue one by one until it is empty, applies each in its own
database transaction and acknowledges it after the commit.
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app import broker
from app.db import connect
from app.reservations import apply_order_placed

APP_NAME = "demo-events-inventory"
MAX_BATCH = 1000
app = FastAPI(title="Demo events - inventory service", version="1.0.0")


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}})


@app.get("/healthz")
def healthz() -> Any:
    try:
        with connect(APP_NAME) as conn:
            conn.execute("SELECT 1")
        with broker.channel():
            pass
    except Exception:
        return _error(503, "NOT_READY", "database or broker not reachable")
    return {"status": "ok", "database": "ok", "broker": "ok"}


@app.get("/stock/{product_id}")
def get_stock(product_id: int) -> Any:
    with connect(APP_NAME) as conn:
        row = conn.execute(
            "SELECT product_id, on_hand, reserved FROM stock_items WHERE product_id = %s", (product_id,)
        ).fetchone()
    if row is None:
        return _error(404, "STOCK_NOT_FOUND", "no stock item for this product")
    return {**dict(row), "available": row["on_hand"] - row["reserved"]}


@app.post("/consumer/drain")
def consumer_drain() -> Any:
    processed = applied = 0
    with broker.channel() as ch:
        for _ in range(MAX_BATCH):
            method, _props, body = ch.basic_get(queue=broker.QUEUE, auto_ack=False)
            if method is None:
                break
            try:
                event = json.loads(body)
                with connect(APP_NAME) as conn:
                    changed = apply_order_placed(conn, event)
            except Exception:
                ch.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
                return _error(500, "EVENT_NOT_APPLIED", "an event could not be applied")
            ch.basic_ack(delivery_tag=method.delivery_tag)
            processed += 1
            applied += int(changed)
    return {"processed": processed, "applied": applied}
