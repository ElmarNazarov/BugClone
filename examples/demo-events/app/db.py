# SPDX-License-Identifier: Apache-2.0
"""PostgreSQL access (psycopg 3).

Connection settings come from discrete environment variables. The database credential is injected at
runtime (``POSTGRES_PASSWORD``, the same synthetic value the database container uses) and never logged.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg.conninfo import make_conninfo
from psycopg.rows import DictRow, dict_row


def conninfo(application: str) -> str:
    params: dict[str, str] = {
        "host": os.environ.get("DB_HOST", "db"),
        "port": os.environ.get("DB_PORT", "5432"),
        "dbname": os.environ.get("DB_NAME", "events"),
        "user": os.environ.get("DB_USER", "events"),
        "connect_timeout": "5",
        "application_name": application,
    }
    if os.environ.get("POSTGRES_PASSWORD"):
        params["password"] = os.environ["POSTGRES_PASSWORD"]
    return make_conninfo(**params)


@contextmanager
def connect(application: str) -> Iterator[psycopg.Connection[DictRow]]:
    """One short transaction: committed on success, rolled back on any exception."""
    with psycopg.connect(conninfo(application), row_factory=dict_row) as conn:
        yield conn
