# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import contextlib
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest

from bugclone_dependencies.event_oracle import EventOracleSpec, ViolationKey, evaluate_events
from bugclone_dependencies.events import EventPlanRunner
from bugclone_dependencies.websocket import WebSocketEventTransport
from bugclone_domain.enums import OracleOutcome
from bugclone_domain.models.platform import EventPlan


@contextlib.asynccontextmanager
async def status_feed(mode: str) -> AsyncIterator[str]:
    """Fictional order status feed over WebSocket.

    ``ok``: emits paid then shipped; ``missing``: never emits shipped; ``reordered``: shipped before paid.
    """
    from websockets.asyncio.server import ServerConnection, serve

    async def handler(ws: ServerConnection) -> None:
        async for raw in ws:
            msg = json.loads(raw)
            if msg.get("channel") != "orders.commands":
                continue
            order = msg["payload"]["order_id"]
            updates = [("paid", 1), ("shipped", 2)]
            if mode == "missing":
                updates = updates[:1]
            elif mode == "reordered":
                updates = list(reversed(updates))
            for status, n in updates:
                await ws.send(
                    json.dumps(
                        {
                            "channel": "orders.status",
                            "key": order,
                            "correlation_token": msg["correlation_token"],
                            "message_id": f"{order}-{n}",
                            "payload": {"order_id": order, "status": status},
                        }
                    )
                )
            await ws.send("not-json heartbeat")

    async with serve(handler, "127.0.0.1", 0) as server:
        port = next(iter(server.sockets)).getsockname()[1]
        yield f"ws://127.0.0.1:{port}/feed"


def feed_plan() -> EventPlan:
    return EventPlan.model_validate(
        {
            "plan_id": "ws-order-status",
            "dependency_id": "status-feed",
            "steps": [
                {
                    "step_id": "pay",
                    "action": "publish",
                    "channel": "orders.commands",
                    "key": "o-7",
                    "correlation_token": "corr-7",
                    "payload": {"order_id": "o-7", "command": "pay_and_ship"},
                },
                {
                    "step_id": "see-paid",
                    "action": "expect",
                    "channel": "orders.status",
                    "key": "o-7",
                    "payload": {"status": "paid"},
                    "timeout_ms": 1500,
                },
                {
                    "step_id": "see-shipped",
                    "action": "expect",
                    "channel": "orders.status",
                    "key": "o-7",
                    "payload": {"status": "shipped"},
                    "timeout_ms": 1500,
                },
            ],
            "expected_partial_order": [["see-paid", "see-shipped"]],
            "budget_ms": 20_000,
        }
    )


async def run(mode: str, target: list[ViolationKey]) -> Any:
    async with status_feed(mode) as url:
        plan = feed_plan()
        record = await EventPlanRunner(WebSocketEventTransport(url), settle_ms=150).run(plan)
        return record, evaluate_events(plan, record, EventOracleSpec.from_plan(plan, target_violations=target))


MISSING = [ViolationKey(kind="missing", step_id="see-shipped")]


@pytest.mark.req("FP-11", "FT-10")
async def test_websocket_missing_message_matches_declared_failure() -> None:
    record, result = await run("missing", MISSING)
    assert record.infra_errors == []
    assert result.outcome == OracleOutcome.MATCHED_FAILURE
    assert [v.kind for v in result.violations] == ["missing"]


@pytest.mark.req("FP-11", "FT-10")
async def test_websocket_ordered_feed_is_negative_control() -> None:
    record, result = await run("ok", MISSING)
    assert result.outcome == OracleOutcome.PASS
    delivered = [e for e in record.events if e.direction == "delivered"]
    assert [e.payload["status"] for e in delivered] == ["paid", "shipped"]
    assert {e.correlation_token for e in delivered} == {"corr-7"}


@pytest.mark.req("FP-11", "FT-10")
async def test_websocket_reordered_feed_is_a_different_failure_for_missing_target() -> None:
    _, result = await run("reordered", MISSING)
    assert result.outcome == OracleOutcome.DIFFERENT_FAILURE
    assert [v.kind for v in result.violations] == ["order"]


@pytest.mark.req("FP-11")
async def test_websocket_transport_rejects_non_ws_urls_and_reports_connect_failure() -> None:
    with pytest.raises(ValueError):
        WebSocketEventTransport("http://127.0.0.1:1/")
    record = await EventPlanRunner(WebSocketEventTransport("ws://127.0.0.1:1/", open_timeout_s=1)).run(feed_plan())
    assert record.infra_errors and record.infra_errors[0].startswith("transport open failed")
    assert evaluate_events(feed_plan(), record).outcome == OracleOutcome.INFRA_ERROR
