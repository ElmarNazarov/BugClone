# SPDX-License-Identifier: Apache-2.0
"""Seed-plan helpers: engine detection, the in-container client argv for MySQL, MongoDB and Redis
and error parsing that never echoes dataset values.

The rendering itself (FK-ordered INSERTs, identity/sequence advancement, deferred groups, MongoDB
EJSON plans and resets) belongs to ``bugclone_datastores``; it is imported lazily by the runner so
that the in-sandbox runner image never needs it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from bugclone_domain.errors import PolicyDeniedError, UnsupportedError, ValidationFailedError
from bugclone_domain.models.app import HealthcheckKind, ServiceSpec
from bugclone_runner.envs import is_postgres

ENGINE_POSTGRES = "postgresql"
ENGINE_MYSQL = "mysql"
ENGINE_MONGO = "mongodb"
ENGINE_REDIS = "redis"

FORMAT_SQL = "sql"
FORMAT_FIXTURE_JSON = "fixture_json"
FORMAT_JSON_DOCUMENTS = "json_documents"
FORMAT_REDIS_COMMANDS = "redis_commands"

_ENGINE_FORMATS = {
    ENGINE_POSTGRES: {FORMAT_SQL, FORMAT_FIXTURE_JSON},
    ENGINE_MYSQL: {FORMAT_SQL, FORMAT_FIXTURE_JSON},
    ENGINE_MONGO: {FORMAT_FIXTURE_JSON, FORMAT_JSON_DOCUMENTS},
    ENGINE_REDIS: {FORMAT_REDIS_COMMANDS, FORMAT_FIXTURE_JSON},
}

# FP-13: the commands a Redis seed may contain (the ``bugclone_dependencies.redis_adapter`` profile:
# strings, hashes, lists, sets, sorted sets and TTLs). Anything else is refused.
REDIS_SEED_COMMANDS = frozenset({"SET", "HSET", "RPUSH", "SADD", "ZADD", "PEXPIRE"})
MAX_REDIS_COMMANDS = 100_000
REDIS_RESET_COMMAND = ["FLUSHALL"]

# Constant in-container scripts: the password comes from the database container's own environment
# (the injected env file), never from the host command line. Arguments are positional ("$@").
MYSQL_ROOT_PWD_SCRIPT = 'export MYSQL_PWD="${MYSQL_ROOT_PASSWORD:-}"; exec "$@"'
MYSQL_USER_PWD_SCRIPT = 'export MYSQL_PWD="${MYSQL_PASSWORD:-}"; exec "$@"'
MONGO_AUTH_SCRIPT = (
    'exec mongosh --quiet --norc --username "$MONGO_INITDB_ROOT_USERNAME" '
    '--password "$MONGO_INITDB_ROOT_PASSWORD" --authenticationDatabase admin "$@"'
)
WRITE_FILE_SCRIPT = 'umask 077 && cat > "$1"'
# redis-cli reads REDISCLI_AUTH; the password stays in the Redis container's own environment.
REDIS_CLI_SCRIPT = (
    'if [ -n "${REDIS_PASSWORD:-}" ]; then export REDISCLI_AUTH="$REDIS_PASSWORD"; fi; exec redis-cli "$@"'
)

_MYSQL_ERROR = re.compile(r"ERROR (\d+) \(([0-9A-Z]{5})\)(?: at line (\d+))?")
_MYSQL_CLASSES = {
    "1062": "unique_violation",
    "1451": "foreign_key_violation",
    "1452": "foreign_key_violation",
    "1048": "not_null_violation",
    "3819": "check_violation",
    "1064": "syntax_error",
    "1146": "undefined_table",
    "1054": "undefined_column",
    "1406": "data_exception",
    "1366": "data_exception",
    "3024": "query_canceled",
}


@dataclass
class SeedPhases:
    """``SeedPlan.load_order`` decoded: ``schema_sql:<path>`` and ``fixture:<artifact id>`` entries."""

    schema_paths: list[str] = field(default_factory=list)
    fixture_refs: list[str] = field(default_factory=list)


def parse_load_order(load_order: list[list[str]]) -> SeedPhases:
    phases = SeedPhases()
    for group in load_order:
        for entry in group:
            kind, sep, ref = str(entry).partition(":")
            if not sep or not ref:
                raise ValidationFailedError("seed plan load_order entries must be '<kind>:<ref>'")
            if kind == "schema_sql":
                phases.schema_paths.append(ref)
            elif kind == "fixture":
                phases.fixture_refs.append(ref)
            else:
                raise ValidationFailedError(f"unsupported seed plan phase {kind!r}")
    return phases


def service_engine(svc: ServiceSpec) -> str | None:
    """Database engine of a sandbox service (health kind first, then image, then env names)."""
    kind = svc.healthcheck.kind
    image = (svc.image or "").lower()
    names = [*svc.env, *svc.env_keys]
    if kind is HealthcheckKind.PG_READY or "postgres" in image:
        return ENGINE_POSTGRES
    if kind is HealthcheckKind.MYSQL_READY or "mysql" in image:
        return ENGINE_MYSQL
    if kind is HealthcheckKind.MONGO_READY or "mongo" in image:
        return ENGINE_MONGO
    if kind is HealthcheckKind.REDIS_READY or "redis" in image or "valkey" in image:
        return ENGINE_REDIS
    if any(n.startswith("MYSQL_") for n in names):
        return ENGINE_MYSQL
    if any(n.startswith("MONGO_INITDB_") for n in names):
        return ENGINE_MONGO
    if is_postgres(svc):
        return ENGINE_POSTGRES
    return None


def check_format(engine: str, fmt: str) -> None:
    if fmt not in _ENGINE_FORMATS.get(engine, set()):
        raise ValidationFailedError(
            f"seed format {fmt!r} cannot load into {engine}",
            details={"engine": engine, "format": fmt, "supported": sorted(_ENGINE_FORMATS.get(engine, set()))},
        )


def as_text(data: bytes | str) -> str:
    if isinstance(data, bytes):
        try:
            return data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValidationFailedError("seed document is not UTF-8 text") from exc
    return data


def as_json(data: bytes | str | Mapping[str, Any]) -> Any:
    if isinstance(data, Mapping):
        return dict(data)
    try:
        return json.loads(as_text(data))
    except ValueError as exc:
        raise ValidationFailedError("seed document is not valid JSON") from exc


def parse_redis_commands(text: str) -> list[list[str]]:
    """``redis_commands`` payload: one JSON argv array per line, commands from the seed allowlist.

    Errors name the line and the rule, never a key or a value.
    """
    commands: list[list[str]] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            argv = json.loads(line)
        except ValueError as exc:
            raise ValidationFailedError(f"redis command line {number} is not JSON") from exc
        if not (isinstance(argv, list) and len(argv) >= 2 and all(isinstance(a, str) for a in argv)):
            raise ValidationFailedError(f"redis command line {number} must be a JSON array of strings with a key")
        if argv[0].upper() not in REDIS_SEED_COMMANDS:
            raise PolicyDeniedError(
                f"redis command line {number}: command is not in the seed allowlist",
                details={"allowed": sorted(REDIS_SEED_COMMANDS)},
            )
        commands.append([argv[0].upper(), *argv[1:]])
        if len(commands) > MAX_REDIS_COMMANDS:
            raise ValidationFailedError(f"redis seed exceeds {MAX_REDIS_COMMANDS} commands")
    return commands


def redis_fixture_commands(document: Any) -> list[list[str]]:
    """A ``bugclone.redis-fixture.v1`` document rendered by ``bugclone_dependencies`` (sorted, with TTLs)."""
    try:
        from bugclone_dependencies.redis_adapter import RedisFixture, render_commands
    except ImportError as exc:
        raise UnsupportedError(
            "Redis fixture documents need the bugclone-dependencies package",
            details={"remediation": "install bugclone-dependencies next to the runner or send redis_commands"},
        ) from exc
    from pydantic import ValidationError as PydanticValidationError

    try:
        fixture = RedisFixture.model_validate(document)
    except PydanticValidationError as exc:
        fields = sorted({".".join(str(p) for p in err["loc"][:2]) for err in exc.errors()})[:10]
        raise ValidationFailedError("the Redis fixture is invalid", details={"fields": fields}) from None
    return parse_redis_commands("\n".join(json.dumps(c) for c in render_commands(fixture)))


def redis_cli_line(argv: list[str]) -> str:
    """One redis-cli input line: every argument double-quoted, bytes outside printable ASCII as \\xHH."""
    parts: list[str] = []
    for arg in argv:
        out = ['"']
        for byte in arg.encode("utf-8"):
            char = chr(byte)
            if char in '"\\':
                out.append("\\" + char)
            elif 0x20 <= byte < 0x7F:
                out.append(char)
            else:
                out.append(f"\\x{byte:02x}")
        out.append('"')
        parts.append("".join(out))
    return " ".join(parts)


def redis_cli_argv(port: int) -> list[str]:
    """redis-cli inside the Redis container; ``--no-raw`` keeps one ``(error)``-prefixed line per error."""
    return ["sh", "-c", REDIS_CLI_SCRIPT, "sh", "-h", "127.0.0.1", "-p", str(port), "--no-raw"]


@dataclass(frozen=True)
class RedisLoadReport:
    replies: int
    errors: int
    first_error_line: int | None
    error_class: str | None


def parse_redis_replies(output: str, expected: int) -> RedisLoadReport:
    """Classify redis-cli replies (one line per seed command, never echoed back)."""
    lines = [line for line in output.splitlines() if line.strip()]
    first: int | None = None
    error_class: str | None = None
    errors = 0
    for index, line in enumerate(lines, start=1):
        if line.startswith("(error)"):
            errors += 1
            if first is None:
                first = index
                token = line.removeprefix("(error)").strip().split(" ", 1)[0]
                error_class = re.sub(r"[^A-Za-z_]", "", token).lower()[:40] or "error"
    if errors == 0 and len(lines) != expected:
        error_class = "reply_count_mismatch"
    return RedisLoadReport(replies=len(lines), errors=errors, first_error_line=first, error_class=error_class)


def mysql_client_argv(client_argv: list[str], user: str) -> list[str]:
    """Wrap a ``mysql`` argv so that ``MYSQL_PWD`` comes from the container environment."""
    script = MYSQL_ROOT_PWD_SCRIPT if user == "root" else MYSQL_USER_PWD_SCRIPT
    return ["sh", "-c", script, "sh", *client_argv]


def mongo_client_argv(database: str, script_path: str, *, authenticated: bool, port: int = 27017) -> list[str]:
    from bugclone_datastores import mongosh_argv

    plain = mongosh_argv(database=database, script_path=script_path, port=port)
    if not authenticated:
        return plain
    # mongosh_argv validated database, host, port and path; reuse its URI and --file arguments.
    return ["sh", "-c", MONGO_AUTH_SCRIPT, "sh", *plain[3:]]


def write_file_argv(path: str) -> list[str]:
    return ["sh", "-c", WRITE_FILE_SCRIPT, "sh", path]


def parse_mysql_error(stderr: str) -> dict[str, Any]:
    """Error number, SQLSTATE and line of a ``mysql`` client failure (the message is dropped)."""
    m = _MYSQL_ERROR.search(stderr)
    if not m:
        return {"sqlstate": None, "error_class": "mysql_failed", "line": None, "code": None}
    code, state, line = m.group(1), m.group(2), m.group(3)
    fallback = "integrity_constraint_violation" if state.startswith("23") else "sql_error"
    error_class = _MYSQL_CLASSES.get(code) or fallback
    return {"sqlstate": state, "error_class": error_class, "line": int(line) if line else None, "code": code}


def parse_mongo_error(stderr: str) -> dict[str, Any]:
    """Coarse class of a mongosh failure (server messages can quote document values: dropped)."""
    text = stderr.lower()
    if "e11000" in text:
        error_class = "unique_violation"
    elif "document failed validation" in text:
        error_class = "check_violation"
    elif "authentication failed" in text or "requires authentication" in text:
        error_class = "authentication_failed"
    elif "econnrefused" in text or ("connect" in text and "refused" in text):
        error_class = "connection_exception"
    else:
        error_class = "mongo_error"
    return {"sqlstate": None, "error_class": error_class, "line": None}


def last_json_line(stdout: str) -> Any:
    """The last line of client output that parses as JSON (mongosh/mysql print one document)."""
    for line in reversed(stdout.strip().splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            return json.loads(line)
        except ValueError:
            continue
    raise ValueError("no JSON document in client output")
