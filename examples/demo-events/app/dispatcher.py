# SPDX-License-Identifier: Apache-2.0
"""Inventory dispatcher: delivers the queued ``order_placed`` events to the inventory service.

``POST /consumer/drain`` (called by the scheduler in production and by the oracle in the sandbox) takes messages
from the queue one by one until it is empty and posts each event to the inventory service
(``POST /events/{event_id}/apply``). A message is acknowledged after a 2xx answer. Any other answer, or no answer,
returns it to the queue (``basic_nack`` with requeue), and RabbitMQ delivers it again: delivery is at least once,
so the inventory service must apply an event id once however often it arrives.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app import broker

MAX_DELIVERIES = 1000
EVENT_ID = re.compile(r"^evt-[0-9]{1,9}$")
HTTP_TIMEOUT_S = 10
app = FastAPI(title="Demo events - inventory dispatcher", version="1.0.0")


def _error(status: int, code: str, message: str, **extra: Any) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}, **extra})


def _inventory_url(event_id: str) -> str:
    host = os.environ.get("INVENTORY_HOST", "inventory")
    port = int(os.environ.get("INVENTORY_PORT", "8000"))
    return f"http://{host}:{port}/events/{event_id}/apply"


def deliver(event_id: str, body: bytes) -> bool:
    """Post one event to the inventory service; ``True`` only for a 2xx answer."""
    request = urllib.request.Request(  # noqa: S310 - fixed http URL of the sandbox service
        _inventory_url(event_id), data=body, method="POST", headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_S) as response:  # noqa: S310
            return 200 <= int(response.status) < 300
    except (urllib.error.URLError, OSError, ValueError):
        return False


@app.get("/healthz")
def healthz() -> Any:
    try:
        with broker.channel():
            pass
    except Exception:
        return _error(503, "NOT_READY", "broker not reachable")
    return {"status": "ok", "broker": "ok"}


@app.post("/consumer/drain")
def consumer_drain() -> Any:
    delivered = redelivered = returned = 0
    with broker.channel() as ch:
        for _ in range(MAX_DELIVERIES):
            method, _props, body = ch.basic_get(queue=broker.QUEUE, auto_ack=False)
            if method is None:
                return {"delivered": delivered, "redelivered": redelivered, "returned": returned}
            if method.redelivered:
                redelivered += 1
            try:
                event_id = str(json.loads(body)["event_id"])
            except (ValueError, KeyError, TypeError):
                event_id = ""
            if not EVENT_ID.match(event_id):
                # a message outside the contract is dropped, never retried forever
                ch.basic_reject(delivery_tag=method.delivery_tag, requeue=False)
                continue
            if deliver(event_id, body):
                ch.basic_ack(delivery_tag=method.delivery_tag)
                delivered += 1
            else:
                ch.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
                returned += 1
    return _error(
        502,
        "DELIVERY_LIMIT",
        "the queue did not drain",
        delivered=delivered,
        redelivered=redelivered,
        returned=returned,
    )
