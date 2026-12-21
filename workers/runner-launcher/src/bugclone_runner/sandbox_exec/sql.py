# SPDX-License-Identifier: Apache-2.0
"""Read-only SQL observation backends for the sandbox executor.

The psycopg backend is imported lazily: psycopg's native wheels are only installed inside the Linux
runner image (they are blocked by Application Control on the Windows dev host).
"""

from __future__ import annotations

import base64
import datetime as dt
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Protocol

from bugclone_runner.context import DatabaseEndpoint
from bugclone_runner.sqltext import to_psycopg


class SqlQueryError(Exception):
    """A query failed. ``code`` is a SQLSTATE or a coarse class; never contains row values."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass
class SqlQueryResult:
    rows: list[dict[str, Any]] = field(default_factory=list)
    truncated: bool = False


class SqlBackend(Protocol):
    async def query(
        self,
        endpoint: DatabaseEndpoint,
        sql: str,
        params: Mapping[str, Any],
        *,
        max_rows: int,
        statement_timeout_ms: int,
    ) -> SqlQueryResult: ...

    async def close(self) -> None: ...


def json_safe(value: Any) -> Any:
    """Convert database values to JSON-compatible values (numbers stay numbers)."""
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, Decimal):
        if value.is_finite() and value == value.to_integral_value():
            return int(value)
        return float(value)
    if isinstance(value, dt.datetime | dt.date | dt.time):
        return value.isoformat()
    if isinstance(value, dt.timedelta):
        return value.total_seconds()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, bytes | bytearray | memoryview):
        return "base64:" + base64.b64encode(bytes(value)).decode("ascii")
    if isinstance(value, Mapping):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return [json_safe(v) for v in value]
    return str(value)


class PsycopgBackend:
    """psycopg 3 backend: one connection per endpoint, every observation in its own READ ONLY
    transaction with a local ``statement_timeout``."""

    def __init__(self, connect_timeout_s: int = 10) -> None:
        self._connect_timeout_s = connect_timeout_s
        self._connections: dict[tuple[str, int, str, str], Any] = {}

    async def _connection(self, endpoint: DatabaseEndpoint) -> Any:
        import psycopg

        key = (endpoint.host, endpoint.port, endpoint.user, endpoint.dbname)
        conn = self._connections.get(key)
        if conn is None or conn.closed:
            conn = await psycopg.AsyncConnection.connect(
                host=endpoint.host,
                port=endpoint.port,
                user=endpoint.user,
                password=endpoint.password or "",
                dbname=endpoint.dbname,
                connect_timeout=self._connect_timeout_s,
                application_name="bugclone-sandbox-exec",
            )
            await conn.set_read_only(True)
            self._connections[key] = conn
        return conn

    async def query(
        self,
        endpoint: DatabaseEndpoint,
        sql: str,
        params: Mapping[str, Any],
        *,
        max_rows: int,
        statement_timeout_ms: int,
    ) -> SqlQueryResult:
        import psycopg
        from psycopg.rows import dict_row

        try:
            conn = await self._connection(endpoint)
        except psycopg.OperationalError as exc:
            raise SqlQueryError("connection_failed") from exc
        try:
            async with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
                await cur.execute("SET TRANSACTION READ ONLY")
                await cur.execute("SELECT set_config('statement_timeout', %s, true)", (str(statement_timeout_ms),))
                await cur.execute(to_psycopg(sql, params), dict(params) or None)
                if cur.description is None:
                    return SqlQueryResult()
                fetched = await cur.fetchmany(max_rows + 1)
        except psycopg.Error as exc:
            sqlstate = getattr(exc, "sqlstate", None)
            raise SqlQueryError(str(sqlstate) if sqlstate else type(exc).__name__) from exc
        truncated = len(fetched) > max_rows
        rows = [{str(k): json_safe(v) for k, v in row.items()} for row in fetched[:max_rows]]
        return SqlQueryResult(rows=rows, truncated=truncated)

    async def close(self) -> None:
        for conn in self._connections.values():
            try:
                await conn.close()
            except Exception:  # noqa: S110 - best-effort close of a sandbox-local connection
                pass
        self._connections.clear()
