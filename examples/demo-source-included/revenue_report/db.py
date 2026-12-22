"""PostgreSQL connection from the libpq connection URL that the sandbox launcher injects (DATABASE_URL)."""

from __future__ import annotations

import os

import psycopg
from psycopg.conninfo import make_conninfo
from psycopg.rows import DictRow, dict_row

URL_VARIABLE = "DATABASE_URL"


def conninfo() -> str:
    # The launcher derives the URL of the sandbox database at provision time; nothing is stored here.
    return make_conninfo(os.environ.get(URL_VARIABLE, ""), connect_timeout="5", application_name="revenue-report")


def connect() -> psycopg.Connection[DictRow]:
    return psycopg.connect(conninfo(), row_factory=dict_row)
