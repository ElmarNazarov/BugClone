# SPDX-License-Identifier: Apache-2.0
"""Store commands of a composite multi-store dataset inside the sandbox (FP-06, FT-04).

The orchestrator's load barrier reaches each store service only through the runner. These helpers build
the read-only observation commands (PostgreSQL query, mongosh script, redis-cli input) and parse their
output. Locators and fields are validated to plain names first and only ever appear as quoted identifiers
or JSON literals; observed values are the synthetic ids the consistency check compares, and they never go
into logs or exception messages.
"""

from __future__ import annotations

import json
import re

from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.models.platform import REDIS_KEY_FIELD

_SQL_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,62}")
_MONGO_COLLECTION = re.compile(r"[A-Za-z_][A-Za-z0-9_\-]{0,119}")
_MONGO_FIELD = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}(?:\.[A-Za-z_][A-Za-z0-9_]{0,63}){0,7}")
MAX_OBSERVED_KEYS = 100_000


def _locator_error(what: str) -> ValidationFailedError:
    return ValidationFailedError(f"{what} is not a plain name", details={"kind": "locator"})


def _quote_sql(name: str) -> str:
    if not _SQL_NAME.fullmatch(name):
        raise _locator_error("SQL identifier")
    return '"' + name + '"'


def pg_observe_query(locator: str, field: str) -> str:
    """``SELECT "field"::text AS v FROM "schema"."table"`` for a plain ``[schema.]table`` and column."""
    parts = locator.split(".")
    if not 1 <= len(parts) <= 2:
        raise _locator_error("table locator")
    table = ".".join(_quote_sql(p) for p in parts)
    return f"SELECT {_quote_sql(field)}::text AS v FROM {table}"  # noqa: S608 - validated quoted identifiers


def pg_observed_values(rows: object) -> list[str | None]:
    if not isinstance(rows, list):
        raise ValidationFailedError("unexpected observation output", details={"kind": "observe"})
    return [None if row.get("v") is None else str(row["v"]) for row in rows if isinstance(row, dict)]


def mongo_observe_script(collection: str, field: str) -> str:
    """mongosh script printing one JSON array: the text of ``field`` (dotted path) for every document."""
    if not _MONGO_COLLECTION.fullmatch(collection):
        raise _locator_error("collection locator")
    if not _MONGO_FIELD.fullmatch(field):
        raise _locator_error("document field")
    return "\n".join(
        [
            "// BugClone composite observation (read-only)",
            "const bcOut = [];",
            f"const bcPath = {json.dumps(field.split('.'))};",
            f"db.getCollection({json.dumps(collection)}).find({{}}, {{ {json.dumps(field)}: 1 }}).forEach((doc) => {{",
            "  let v = doc;",
            "  for (const p of bcPath) {",
            "    v = v !== null && typeof v === 'object' && !(v instanceof ObjectId) ? v[p] : undefined;",
            "  }",
            "  if (v === undefined || v === null) bcOut.push(null);",
            "  else if (v instanceof ObjectId) bcOut.push(v.toHexString());",
            "  else if (typeof v === 'boolean') bcOut.push(v ? 'true' : 'false');",
            "  else bcOut.push(String(v));",
            "});",
            "print(JSON.stringify(bcOut));",
            "",
        ]
    )


def mongo_observed_values(document: object) -> list[str | None]:
    if not isinstance(document, list) or not all(v is None or isinstance(v, str) for v in document):
        raise ValidationFailedError("unexpected observation output", details={"kind": "observe"})
    return list(document)


def redis_scan_keys(output: str) -> list[str]:
    """Keys printed by ``redis-cli --scan`` (one per line; quoted with ``--no-raw``), sorted; more than the
    bound is refused."""
    lines = [line for line in output.splitlines() if line]
    keys = sorted({_unquote(line) if len(line) >= 2 and line[0] == line[-1] == '"' else line for line in lines})
    if len(keys) > MAX_OBSERVED_KEYS:
        raise ValidationFailedError("too many redis keys to observe", details={"max_keys": MAX_OBSERVED_KEYS})
    return keys


_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "a": "\a", "b": "\b", '"': '"', "\\": "\\"}


def _unquote(text: str) -> str:
    body = text[1:-1]
    out = bytearray()
    i = 0
    while i < len(body):
        char = body[i]
        if char == "\\" and i + 1 < len(body):
            nxt = body[i + 1]
            if nxt == "x" and i + 3 < len(body):
                out.append(int(body[i + 2 : i + 4], 16))
                i += 4
                continue
            out.extend(_ESCAPES.get(nxt, nxt).encode("utf-8"))
            i += 2
            continue
        out.extend(char.encode("utf-8"))
        i += 1
    return out.decode("utf-8", errors="replace")


def parse_redis_values(output: str, expected: int) -> list[str | None]:
    """``redis-cli --no-raw`` replies to ``HGET`` lines: ``"text"``, ``(nil)`` or ``(integer) n``.

    An error reply (for example ``WRONGTYPE``) raises with its class only, never the key."""
    lines = [line for line in output.splitlines() if line.strip()]
    values: list[str | None] = []
    for line in lines:
        if line.startswith("(error)"):
            token = line.removeprefix("(error)").strip().split(" ", 1)[0]
            raise ValidationFailedError(
                "redis observation failed", details={"error_class": re.sub(r"[^A-Za-z_]", "", token).lower()[:40]}
            )
        if line == "(nil)":
            values.append(None)
        elif line.startswith("(integer) "):
            values.append(line.removeprefix("(integer) "))
        elif len(line) >= 2 and line.startswith('"') and line.endswith('"'):
            values.append(_unquote(line))
        else:
            raise ValidationFailedError("unexpected redis reply", details={"kind": "observe"})
    if len(values) != expected:
        raise ValidationFailedError("redis reply count mismatch", details={"kind": "observe"})
    return values


def is_redis_key_field(field: str) -> bool:
    return field == REDIS_KEY_FIELD


__all__ = [
    "MAX_OBSERVED_KEYS",
    "is_redis_key_field",
    "mongo_observe_script",
    "mongo_observed_values",
    "parse_redis_values",
    "pg_observe_query",
    "pg_observed_values",
    "redis_scan_keys",
]
