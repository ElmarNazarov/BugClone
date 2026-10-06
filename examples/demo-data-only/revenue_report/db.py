"""PostgreSQL connection from discrete environment variables (password injected at runtime)."""

from __future__ import annotations

import os

import psycopg
from psycopg.conninfo import make_conninfo
from psycopg.rows import DictRow, dict_row


def conninfo() -> str:
    params: dict[str, str] = {
        "host": os.environ.get("DB_HOST", "db"),
        "port": os.environ.get("DB_PORT", "5432"),
        "dbname": os.environ.get("DB_NAME", "sales"),
        "user": os.environ.get("DB_USER", "sales"),
        "connect_timeout": "5",
        "application_name": "revenue-report",
    }
    password = os.environ.get("POSTGRES_PASSWORD")
    if password:
        params["password"] = password
    return make_conninfo(**params)


def connect() -> psycopg.Connection[DictRow]:
    return psycopg.connect(conninfo(), row_factory=dict_row)
