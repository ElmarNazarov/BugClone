# SPDX-License-Identifier: Apache-2.0
"""Minimal PostgreSQL lexer used to inspect SQL text without executing it.

It separates *code* from string literals, quoted identifiers, dollar-quoted bodies and comments so
that safety checks (psql meta-commands, transaction control, ``COPY ... PROGRAM``) and named-parameter
conversion only look at code. Pure Python; runs on the host and inside the runner image.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from typing import Any

_DOLLAR_TAG = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)?\$")
_NAMED_PARAM = re.compile(r"(?<![:\w]):([A-Za-z_][A-Za-z0-9_]*)")
_TX_CONTROL = re.compile(
    r"^(BEGIN|START\s+TRANSACTION|COMMIT|ROLLBACK|END|ABORT|PREPARE\s+TRANSACTION)\b", re.IGNORECASE
)
_COPY = re.compile(r"COPY\b", re.IGNORECASE)
_PROGRAM = re.compile(r"\bPROGRAM\b", re.IGNORECASE)


class SqlTextError(ValueError):
    """SQL text rejected by a static safety check (message never contains the SQL itself)."""


def iter_segments(sql: str) -> Iterator[tuple[str, bool]]:
    """Yield ``(text, is_code)`` chunks covering ``sql`` exactly."""
    i = 0
    n = len(sql)
    start = 0
    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""
        if ch == "-" and nxt == "-":
            if start < i:
                yield sql[start:i], True
            end = sql.find("\n", i)
            end = n if end < 0 else end
            yield sql[i:end], False
            i = start = end
            continue
        if ch == "/" and nxt == "*":
            if start < i:
                yield sql[start:i], True
            depth = 0
            j = i
            while j < n:
                if sql.startswith("/*", j):
                    depth += 1
                    j += 2
                elif sql.startswith("*/", j):
                    depth -= 1
                    j += 2
                    if depth == 0:
                        break
                else:
                    j += 1
            yield sql[i:j], False
            i = start = j
            continue
        if ch == "'":
            if start < i:
                yield sql[start:i], True
            escape = i > 0 and sql[i - 1] in "eE" and (i < 2 or not (sql[i - 2].isalnum() or sql[i - 2] == "_"))
            j = i + 1
            while j < n:
                c = sql[j]
                if escape and c == "\\":
                    j += 2
                    continue
                if c == "'":
                    if j + 1 < n and sql[j + 1] == "'":
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            yield sql[i:j], False
            i = start = j
            continue
        if ch == '"':
            if start < i:
                yield sql[start:i], True
            j = i + 1
            while j < n:
                if sql[j] == '"':
                    if j + 1 < n and sql[j + 1] == '"':
                        j += 2
                        continue
                    j += 1
                    break
                j += 1
            yield sql[i:j], False
            i = start = j
            continue
        if ch == "$" and (i == 0 or not (sql[i - 1].isalnum() or sql[i - 1] == "_")):
            m = _DOLLAR_TAG.match(sql, i)
            if m:
                if start < i:
                    yield sql[start:i], True
                tag = m.group(0)
                end = sql.find(tag, m.end())
                end = n if end < 0 else end + len(tag)
                yield sql[i:end], False
                i = start = end
                continue
        i += 1
    if start < n:
        yield sql[start:], True


def code_only(sql: str) -> str:
    """The SQL with literals, quoted identifiers, dollar bodies and comments replaced by a space."""
    return "".join(text if is_code else " " for text, is_code in iter_segments(sql))


def statements(sql: str) -> list[str]:
    """Top-level statements (code only), stripped, empty ones removed."""
    return [s.strip() for s in code_only(sql).split(";") if s.strip()]


def check_script(sql: str, *, allow_transaction_control: bool = False) -> None:
    """Reject psql meta-commands, ``COPY ... PROGRAM`` and (optionally) transaction control.

    Scripts are fed to ``psql`` on stdin, where a backslash outside quotes starts a meta-command
    (``\\!`` runs a shell). Raises :class:`SqlTextError`.
    """
    code = code_only(sql)
    if "\\" in code:
        raise SqlTextError("psql meta-commands are not allowed in SQL scripts")
    for stmt in (s.strip() for s in code.split(";")):
        if not stmt:
            continue
        if _COPY.match(stmt) and _PROGRAM.search(stmt):
            raise SqlTextError("COPY ... PROGRAM is not allowed")
        if not allow_transaction_control and _TX_CONTROL.match(stmt):
            raise SqlTextError("transaction control statements are managed by the runner")


def has_transaction_control(sql: str) -> bool:
    """Whether the script manages its own transaction (``BEGIN`` / ``COMMIT`` ... outside literals)."""
    return any(_TX_CONTROL.match(stmt) for stmt in statements(sql))


def to_psycopg(sql: str, params: Mapping[str, Any]) -> str:
    """Convert ``:name`` placeholders to psycopg ``%(name)s`` and escape literal ``%``.

    SQL already written in ``%(name)s`` style is returned unchanged. Without params the SQL is
    returned unchanged (psycopg then performs no ``%`` processing).
    """
    if not params:
        return sql
    if "%(" in code_only(sql):
        return sql
    out: list[str] = []
    for text, is_code in iter_segments(sql):
        escaped = text.replace("%", "%%")
        if is_code:
            escaped = _NAMED_PARAM.sub(
                lambda m: f"%({m.group(1)})s" if m.group(1) in params else m.group(0),
                escaped,
            )
        out.append(escaped)
    return "".join(out)


def single_statement(sql: str) -> str:
    """Return ``sql`` without statement terminators; raise unless it is exactly one statement."""
    if len(statements(sql)) != 1:
        raise SqlTextError("exactly one SQL statement is required")
    return "".join(text if not is_code else text.replace(";", " ") for text, is_code in iter_segments(sql))
