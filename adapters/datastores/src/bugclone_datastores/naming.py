# SPDX-License-Identifier: Apache-2.0
"""Identifier quoting and IR table-name helpers shared by the SQL adapters.

IR table names are always qualified as ``<namespace>.<name>``: ``public.orders`` (PostgreSQL schema),
``app.orders`` (MySQL database), ``main.orders`` (SQLite schema), ``app.orders`` (MongoDB database).
Namespaces containing ``.`` are rejected at introspection time, so splitting on the first dot is
unambiguous.
"""

from __future__ import annotations

import re

from bugclone_datastores.sqlexpr import Dialect
from bugclone_domain.errors import ValidationFailedError

_SIMPLE_PG_IDENT = re.compile(r"[a-z_][a-z0-9_$]*")


def quote_ident(name: str, dialect: Dialect) -> str:
    """Quote one identifier for ``dialect``. Embedded quote characters are doubled; NUL is rejected."""
    if "\x00" in name or name == "":
        raise ValidationFailedError("identifier is empty or contains NUL", details={"kind": "invalid_identifier"})
    if dialect is Dialect.MYSQL:
        return "`" + name.replace("`", "``") + "`"
    return '"' + name.replace('"', '""') + '"'


def pg_display_ident(name: str) -> str:
    """PostgreSQL ``quote_ident`` semantics: quote only when needed (used for readable db_type text)."""
    if _SIMPLE_PG_IDENT.fullmatch(name) and name not in _PG_RESERVED:
        return name
    return '"' + name.replace('"', '""') + '"'


def split_table_name(name: str) -> tuple[str, str]:
    """Split an IR table name into (namespace, table)."""
    namespace, sep, table = name.partition(".")
    if not sep or not namespace or not table:
        raise ValidationFailedError(
            "table name must be qualified as <namespace>.<table>", details={"kind": "unknown_table"}
        )
    return namespace, table


def qualify(namespace: str, table: str) -> str:
    return f"{namespace}.{table}"


# A compact subset of PostgreSQL reserved key words that force quoting in quote_ident().
_PG_RESERVED = frozenset(
    {
        "all",
        "analyse",
        "analyze",
        "and",
        "any",
        "array",
        "as",
        "asc",
        "asymmetric",
        "both",
        "case",
        "cast",
        "check",
        "collate",
        "column",
        "constraint",
        "create",
        "current_catalog",
        "current_date",
        "current_role",
        "current_time",
        "current_timestamp",
        "current_user",
        "default",
        "deferrable",
        "desc",
        "distinct",
        "do",
        "else",
        "end",
        "except",
        "false",
        "fetch",
        "for",
        "foreign",
        "from",
        "grant",
        "group",
        "having",
        "in",
        "initially",
        "intersect",
        "into",
        "lateral",
        "leading",
        "limit",
        "localtime",
        "localtimestamp",
        "not",
        "null",
        "offset",
        "on",
        "only",
        "or",
        "order",
        "placing",
        "primary",
        "references",
        "returning",
        "select",
        "session_user",
        "some",
        "symmetric",
        "table",
        "then",
        "to",
        "trailing",
        "true",
        "union",
        "unique",
        "user",
        "using",
        "variadic",
        "when",
        "where",
        "window",
        "with",
    }
)
