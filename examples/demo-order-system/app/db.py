"""PostgreSQL access (psycopg 3).

Connection settings come from discrete environment variables. The password is never logged; it
is injected at runtime (``POSTGRES_PASSWORD``, the same synthetic value the database container uses).
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg.conninfo import make_conninfo
from psycopg.rows import DictRow, dict_row


def conninfo() -> str:
    params: dict[str, str] = {
        "host": os.environ.get("DB_HOST", "db"),
        "port": os.environ.get("DB_PORT", "5432"),
        "dbname": os.environ.get("DB_NAME", "orders"),
        "user": os.environ.get("DB_USER", "orders"),
        "connect_timeout": "5",
        "application_name": "demo-order-system",
    }
    password = os.environ.get("POSTGRES_PASSWORD")
    if password:
        params["password"] = password
    return make_conninfo(**params)


@contextmanager
def connect() -> Iterator[psycopg.Connection[DictRow]]:
    """One short transaction: committed on success, rolled back on any exception."""
    with psycopg.connect(conninfo(), row_factory=dict_row) as conn:
        yield conn
