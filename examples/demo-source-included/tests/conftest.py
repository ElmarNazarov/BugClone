from __future__ import annotations

from collections.abc import Iterator

import psycopg
import pytest
from psycopg.rows import DictRow
from revenue_report.db import connect


@pytest.fixture
def conn() -> Iterator[psycopg.Connection[DictRow]]:
    # No skip on connection errors: an unreachable database must fail the oracle, never pass it.
    with connect() as connection:
        yield connection
