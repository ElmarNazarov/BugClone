# SPDX-License-Identifier: Apache-2.0
"""RabbitMQ topology and connections (pika, AMQP 0-9-1).

The order service publishes ``order_placed`` events to the durable direct exchange ``orders``; the queue
``inventory.order-placed`` of the inventory dispatcher is bound to it. Both services declare the same topology
idempotently. The broker credential is injected at runtime (``RABBITMQ_DEFAULT_PASS``) and never logged.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager

import pika
from pika.adapters.blocking_connection import BlockingChannel

EXCHANGE = "orders"
ROUTING_KEY = "order.placed"
QUEUE = "inventory.order-placed"


def parameters() -> pika.ConnectionParameters:
    credentials = pika.PlainCredentials(
        os.environ.get("BROKER_USER", "events"), os.environ.get("RABBITMQ_DEFAULT_PASS", "")
    )
    return pika.ConnectionParameters(
        host=os.environ.get("BROKER_HOST", "broker"),
        port=int(os.environ.get("BROKER_PORT", "5672")),
        credentials=credentials,
        connection_attempts=1,
        socket_timeout=5,
        blocked_connection_timeout=10,
        heartbeat=30,
    )


def declare(channel: BlockingChannel) -> None:
    channel.exchange_declare(exchange=EXCHANGE, exchange_type="direct", durable=True)
    channel.queue_declare(queue=QUEUE, durable=True)
    channel.queue_bind(queue=QUEUE, exchange=EXCHANGE, routing_key=ROUTING_KEY)


@contextmanager
def channel() -> Iterator[BlockingChannel]:
    """A channel on a fresh connection with the topology declared; closed afterwards."""
    connection = pika.BlockingConnection(parameters())
    try:
        ch = connection.channel()
        declare(ch)
        yield ch
    finally:
        if connection.is_open:
            connection.close()
