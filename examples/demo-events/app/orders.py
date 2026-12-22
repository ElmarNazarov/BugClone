# SPDX-License-Identifier: Apache-2.0
"""Order service (producer): orders and the transactional outbox relay.

Orders and their ``order_placed`` events are written in one transaction (``outbox_events``). The relay
(``POST /relay/run``, called by the scheduler in production and by the oracle in the sandbox) publishes every
pending outbox row with publisher confirms and marks it published. Events carry a stable ``event_id`` and are
delivered at least once.
"""

from __future__ import annotations

import json
from typing import Any

import pika
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app import broker
from app.db import connect

APP_NAME = "demo-events-orders"
app = FastAPI(title="Demo events - order service", version="1.0.0")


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


@app.get("/orders/{order_id}")
def get_order(order_id: int) -> Any:
    with connect(APP_NAME) as conn:
        row = conn.execute("SELECT id, product_id, quantity, status FROM orders WHERE id = %s", (order_id,)).fetchone()
    if row is None:
        return _error(404, "ORDER_NOT_FOUND", "order not found")
    return dict(row)


@app.post("/relay/purge")
def relay_purge() -> Any:
    """Drop messages left in the inventory queue (a clean start for one sandbox evaluation)."""
    with broker.channel() as ch:
        frame = ch.queue_purge(queue=broker.QUEUE)
    return {"purged": int(frame.method.message_count)}


@app.post("/relay/run")
def relay_run() -> Any:
    """Publish every pending outbox event (oldest first) and mark it published."""
    published = 0
    with connect(APP_NAME) as conn, broker.channel() as ch:
        ch.confirm_delivery()
        rows = conn.execute(
            "SELECT e.id, e.event_id, e.order_id, o.product_id, o.quantity"
            " FROM outbox_events e JOIN orders o ON o.id = e.order_id"
            " WHERE e.status = 'pending' AND e.event_type = 'order_placed'"
            " ORDER BY e.id FOR UPDATE OF e"
        ).fetchall()
        for row in rows:
            body = json.dumps(
                {
                    "event_id": row["event_id"],
                    "event_type": "order_placed",
                    "order_id": row["order_id"],
                    "product_id": row["product_id"],
                    "quantity": row["quantity"],
                },
                sort_keys=True,
            ).encode()
            props = pika.BasicProperties(
                content_type="application/json", delivery_mode=2, message_id=row["event_id"], type="order_placed"
            )
            # an unroutable or nacked publish raises: the row stays pending and the request fails
            ch.basic_publish(
                exchange=broker.EXCHANGE,
                routing_key=broker.ROUTING_KEY,
                body=body,
                properties=props,
                mandatory=True,
            )
            conn.execute(
                "UPDATE outbox_events SET status = 'published', publish_attempts = publish_attempts + 1 WHERE id = %s",
                (row["id"],),
            )
            published += 1
    return {"published": published}
