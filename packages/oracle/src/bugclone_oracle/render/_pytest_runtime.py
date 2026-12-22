# SPDX-License-Identifier: Apache-2.0
"""Runtime of generated capsule pytest files (the EMBED region is copied verbatim into them).

The generated module runs the compiled oracle scenario once (module-scoped fixture) against a live
API with ``httpx`` and - only when ``BUGCLONE_DB_DSN`` is set - PostgreSQL with ``psycopg`` 3 in a
read-only transaction, then asserts each expected check with the shared
:mod:`bugclone_oracle.semantics` functions, so a capsule test and the BugClone evaluator agree.

Error classes keep configuration problems, unreachable targets and unmet preconditions apart from
rule violations: those raise inside the fixture (pytest reports ERROR), a violated rule FAILs its
test, and checks that need the BugClone sandbox (UI, approved commands, service logs) are SKIPPED
with the reason.

Outside the EMBED region this module imports the semantics names so it can be type-checked and
unit-tested in place; in a generated file the semantics region precedes this one.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from datetime import time as dt_time
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest

from bugclone_oracle.semantics import (
    PHASE_RANK,
    SCOPE_PHASES,
    CheckResult,
    EvalContext,
    Scope,
    canonical,
    evaluate_check,
    server_error_checks,
)

# --- BEGIN EMBED: bugclone_oracle.pytest_runtime ---
ENV_DB_DSN = "BUGCLONE_DB_DSN"
ENV_PAYLOAD_DIR = "BUGCLONE_PAYLOAD_DIR"
ENV_ACTOR_TOKEN_PREFIX = "BUGCLONE_ACTOR_TOKEN_"
MAX_TEXT_EXCERPT = 4096
_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
_PAYLOAD_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.\-]{0,127}$")


class ScenarioConfigError(RuntimeError):
    """The generated test is not configured (environment, payload files, actor credentials)."""


class ScenarioInfraError(RuntimeError):
    """The target could not be exercised (connection refused, timeout, SQL failure)."""


class PreconditionFailed(RuntimeError):
    """The scenario did not reach the state the oracle requires; expected checks are meaningless."""


@dataclass
class LiveObservations:
    http: list[dict[str, Any]] = field(default_factory=list)
    sql: list[dict[str, Any]] = field(default_factory=list)
    variables: dict[str, Any] = field(default_factory=dict)
    sql_enabled: bool = False


class LiveLookup:
    """``semantics.Lookup`` over the observations recorded by :func:`run_scenario`."""

    def __init__(self, observations: LiveObservations) -> None:
        self._obs = observations

    @staticmethod
    def _scoped(items: list[dict[str, Any]], scope: Scope) -> list[dict[str, Any]]:
        phases = SCOPE_PHASES[scope]
        indexed = [(PHASE_RANK[item["phase"]], i, item) for i, item in enumerate(items) if item["phase"] in phases]
        return [item for _, _, item in sorted(indexed, key=lambda entry: (entry[0], entry[1]))]

    def http(self, request: str, scope: Scope) -> Mapping[str, Any] | None:
        matching = [o for o in self._scoped(self._obs.http, scope) if o["request"] == request]
        return matching[-1] if matching else None

    def http_all(self, scope: Scope) -> list[Mapping[str, Any]]:
        return list(self._scoped(self._obs.http, scope))

    def sql(self, name: str, scope: Scope) -> Mapping[str, Any] | None:
        matching = [o for o in self._scoped(self._obs.sql, scope) if o["name"] == name]
        return matching[-1] if matching else None

    def command(self, name: str, scope: Scope) -> Mapping[str, Any] | None:
        return None

    def ui_for_selector(self, selector: Mapping[str, Any], scope: Scope) -> list[Mapping[str, Any]]:
        return []

    def ui_ref(self, ref: str, scope: Scope) -> Mapping[str, Any] | None:
        return None

    def logs(self, service: str | None) -> Mapping[str, str] | None:
        return None

    def variable(self, name: str) -> tuple[bool, Any]:
        if name in self._obs.variables:
            return True, self._obs.variables[name]
        return False, None

    def unsupported_reason(self, source: str) -> str | None:
        if source == "ui":
            return "UI checks are asserted by the Playwright spec (tests/test_ui.spec.ts)"
        if source == "command":
            return "approved command oracles run only inside the BugClone sandbox (bugclone replay)"
        if source == "logs":
            return "service logs are only collected by bugclone replay"
        if source == "sql" and not self._obs.sql_enabled:
            return f"set {ENV_DB_DSN} to evaluate SQL observations"
        return None


def eval_context(oracle: Mapping[str, Any]) -> EvalContext:
    normalization = oracle.get("normalization") or {}
    return EvalContext(
        patterns=tuple(normalization.get("patterns") or ()),
        dynamic_fields=tuple(normalization.get("dynamic_fields") or ()),
    )


def substitute(template: str, variables: Mapping[str, Any], *, encode: bool = True) -> str:
    """Replace ``{var}`` placeholders with scalar variable values (URL-encoded for path segments)."""

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in variables:
            raise ScenarioConfigError(f"variable {name!r} is not defined")
        value = variables[name]
        if isinstance(value, bool):
            text = "true" if value else "false"
        elif isinstance(value, int | float | str):
            text = str(value)
        else:
            raise ScenarioConfigError(f"variable {name!r} is not a scalar")
        return urllib.parse.quote(text, safe="") if encode else text

    return _PLACEHOLDER.sub(replace, template)


def load_payload(body_ref: str, test_file: str) -> Any:
    """Load ``<body_ref>.json`` from ``BUGCLONE_PAYLOAD_DIR`` (default: ``<capsule>/fixtures/payloads``)."""
    if not _PAYLOAD_NAME.match(body_ref):
        raise ScenarioConfigError("body_ref must be a plain file name")
    default_dir = Path(test_file).resolve().parent.parent / "fixtures" / "payloads"
    base = Path(os.environ.get(ENV_PAYLOAD_DIR) or default_dir)
    path = base / f"{body_ref}.json"
    if not path.is_file():
        raise ScenarioConfigError(f"payload {body_ref!r} not found in {base}")
    return json.loads(path.read_text(encoding="utf-8"))


def _actor_headers(actor: str | None) -> dict[str, str]:
    if not actor:
        return {}
    env = ENV_ACTOR_TOKEN_PREFIX + re.sub(r"[^A-Za-z0-9]", "_", actor).upper()
    token = os.environ.get(env, "")
    if not token:
        raise ScenarioConfigError(f"set {env} to the token of synthetic actor {actor!r}")
    return {"Authorization": f"Bearer {token}"}


def _jsonable(value: Any) -> Any:
    if isinstance(value, datetime | date | dt_time):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, bytes | bytearray | memoryview):
        return bytes(value).hex()
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_jsonable(v) for v in value]
    if value is None or isinstance(value, bool | int | float | str | Decimal):
        return value
    return str(value)


def run_http(
    client: httpx.Client,
    name: str,
    spec: Mapping[str, Any],
    phase: str,
    observations: LiveObservations,
    test_file: str,
) -> dict[str, Any]:
    path = substitute(str(spec["path"]), observations.variables)
    query = {k: substitute(str(v), observations.variables, encode=False) for k, v in (spec.get("query") or {}).items()}
    headers = dict(spec.get("headers") or {})
    headers.update(_actor_headers(spec.get("actor")))
    body = spec.get("body")
    if body is None and spec.get("body_ref"):
        body = load_payload(str(spec["body_ref"]), test_file)
    record: dict[str, Any] = {
        "phase": phase,
        "request": name,
        "method": spec.get("method", "GET"),
        "path": spec["path"],
        "operation_id": spec.get("operation_id"),
        "status": None,
        "headers": {},
        "json_body": None,
        "text_excerpt": None,
        "duration_ms": 0,
        "error": None,
    }
    started = time.monotonic()
    try:
        response = client.request(
            str(spec.get("method", "GET")),
            path,
            params=query,
            headers=headers,
            json=body,
            timeout=float(spec.get("timeout_ms", 10_000)) / 1000.0,
        )
    except httpx.TimeoutException as exc:
        record["error"] = "timeout"
        observations.http.append(record)
        raise ScenarioInfraError(f"request {name!r} timed out") from exc
    except httpx.HTTPError as exc:
        record["error"] = type(exc).__name__
        observations.http.append(record)
        raise ScenarioInfraError(f"request {name!r} failed: {type(exc).__name__}") from exc
    record["duration_ms"] = int((time.monotonic() - started) * 1000)
    record["status"] = response.status_code
    record["text_excerpt"] = response.text[:MAX_TEXT_EXCERPT]
    if response.content:
        try:
            record["json_body"] = response.json()
        except ValueError:
            record["json_body"] = None
    observations.http.append(record)
    return record


def run_sql(dsn: str, name: str, spec: Mapping[str, Any], phase: str, observations: LiveObservations) -> None:
    """Run one validated SELECT in a READ ONLY transaction with a statement timeout."""
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise ScenarioConfigError(f"psycopg 3 is required when {ENV_DB_DSN} is set") from exc
    max_rows = int(spec.get("max_rows", 200))
    params = dict(spec.get("params") or {})
    try:
        with psycopg.connect(dsn, autocommit=False) as conn:
            conn.read_only = True
            with conn.cursor(row_factory=dict_row) as cursor:
                cursor.execute("SET LOCAL statement_timeout = 10000")
                cursor.execute(str(spec["sql"]), params or None)
                rows = cursor.fetchmany(max_rows + 1)
            conn.rollback()
    except psycopg.Error as exc:
        raise ScenarioInfraError(f"SQL observation {name!r} failed: {type(exc).__name__}") from exc
    observations.sql.append(
        {
            "phase": phase,
            "name": name,
            "rows": [_jsonable(dict(row)) for row in rows[:max_rows]],
            "truncated": len(rows) > max_rows,
            "error": None,
        }
    )


def _check_scope(oracle: Mapping[str, Any], observations: LiveObservations, scope: Scope) -> list[CheckResult]:
    checks = list(oracle["preconditions" if scope == "precondition" else "expected"])
    lookup = LiveLookup(observations)
    ctx = eval_context(oracle)
    return [
        *(evaluate_check(check, lookup, scope, ctx) for check in checks),
        *server_error_checks(checks, lookup, scope),
    ]


def check_preconditions(oracle: Mapping[str, Any], observations: LiveObservations) -> None:
    for result in _check_scope(oracle, observations, "precondition"):
        if result.status == "unsupported":
            pytest.skip(f"precondition {result.check_id} cannot be evaluated here: {result.message}")
        if result.status == "unresolved":
            raise PreconditionFailed(f"precondition {result.check_id} could not be evaluated: {result.message}")
        if result.status == "failed":
            raise PreconditionFailed(
                f"precondition {result.check_id} failed: {result.expected} (actual {canonical(result.actual)})"
            )


def run_scenario(
    oracle: Mapping[str, Any], *, api_base_env: str, skip_reason: str | None, test_file: str
) -> LiveObservations:
    """Execute setup -> preconditions -> actions -> observe once and return the observations."""
    if skip_reason:
        pytest.skip(skip_reason)
    base = os.environ.get(api_base_env, "").strip()
    if not base:
        raise ScenarioConfigError(f"set {api_base_env} to the base URL of the API under test")
    dsn = os.environ.get(ENV_DB_DSN, "").strip()
    observations = LiveObservations(variables=dict(oracle.get("variables") or {}), sql_enabled=bool(dsn))
    # One connection per request: a target that closes a kept-alive connection after answering (uvicorn
    # does so after an unhandled exception's 500) must not turn the next request into an infrastructure
    # error on the reused, already-closed connection. Nothing is retried, so no request is sent twice.
    with httpx.Client(
        base_url=base.rstrip("/"), follow_redirects=False, limits=httpx.Limits(max_keepalive_connections=0)
    ) as client:
        for phase in ("setup", "actions", "observe"):
            for action in oracle["phases"][phase]:
                kind = action["kind"]
                if kind == "http":
                    record = run_http(
                        client, action["request"], oracle["requests"][action["request"]], phase, observations, test_file
                    )
                    if action.get("save_as"):
                        observations.variables[action["save_as"]] = record["json_body"]
                elif kind == "sql_observe" and dsn:
                    name = action["observation"]
                    run_sql(dsn, name, oracle["sql_observations"][name], phase, observations)
                elif kind == "wait":
                    time.sleep(float(action["ms"]) / 1000.0)
            if phase == "setup":
                check_preconditions(oracle, observations)
    return observations


def _report(result: CheckResult) -> None:
    if result.status == "passed":
        return
    if result.status == "unsupported":
        pytest.skip(result.message)
    if result.status == "unresolved":
        pytest.fail(f"{result.check_id} could not be evaluated: {result.message}", pytrace=False)
    pytest.fail(
        f"{result.check_id} violated: expected {result.expected}; actual {canonical(result.actual)}", pytrace=False
    )


def assert_expected(oracle: Mapping[str, Any], observations: LiveObservations, check_id: str) -> None:
    checks = [c for c in oracle["expected"] if c["id"] == check_id]
    if not checks:
        raise ScenarioConfigError(f"unknown check {check_id!r}")
    _report(evaluate_check(checks[0], LiveLookup(observations), "expected", eval_context(oracle)))


def assert_no_server_errors(oracle: Mapping[str, Any], observations: LiveObservations) -> None:
    failures = server_error_checks(list(oracle["expected"]), LiveLookup(observations), "expected")
    if failures:
        pytest.fail("; ".join(result.message for result in failures), pytrace=False)


# --- END EMBED: bugclone_oracle.pytest_runtime ---
