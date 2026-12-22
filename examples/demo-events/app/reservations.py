# SPDX-License-Identifier: Apache-2.0
"""Stock reservation for an ``order_placed`` event (inventory service).

The event contract says events are delivered at least once and carry a stable ``event_id``.
"""

from __future__ import annotations

import secrets
from typing import Any

import psycopg
from psycopg.rows import DictRow


def apply_order_placed(conn: psycopg.Connection[DictRow], event: dict[str, Any]) -> bool:
    """Reserve the ordered quantity; returns whether the event changed the stock."""
    conn.execute(
        "INSERT INTO stock_reservations (id, event_id, order_id, product_id, quantity) VALUES (%s, %s, %s, %s, %s)",
        (
            "rsv-" + secrets.token_hex(8),
            event["event_id"],
            event["order_id"],
            event["product_id"],
            event["quantity"],
        ),
    )
    conn.execute(
        "UPDATE stock_items SET reserved = reserved + %s WHERE product_id = %s",
        (event["quantity"], event["product_id"]),
    )
    return True
