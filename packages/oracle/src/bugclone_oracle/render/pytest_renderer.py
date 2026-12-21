# SPDX-License-Identifier: Apache-2.0
"""Render a self-contained pytest module for a capsule (``tests/test_api.py``, Master §11.1).

The generated file embeds the compiled oracle (setup/actions/observe phases with stable check ids,
SQL normalized by the SQL guard) as a Python literal, the shared check semantics and the scenario
runtime, so it needs only ``pytest`` and ``httpx`` (``psycopg`` 3 when SQL observations are enabled).
Output is deterministic: the same spec always renders byte-identical text.
"""

from __future__ import annotations

import pprint
import re
from typing import Any, Final

from bugclone_domain.models.oracle import CommandAction, EventAction, OracleSpec, UiAction
from bugclone_domain.version import TOOL_VERSION
from bugclone_oracle.compiler import compile_oracle, validate_oracle_sql
from bugclone_oracle.render._embed import embedded_source
from bugclone_oracle.semantics import describe_check

HEADER_IMPORTS: Final = """from __future__ import annotations

import json
import os
import re
import time
import urllib.parse
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from datetime import time as dt_time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal, Protocol
from uuid import UUID

import httpx
import pytest
"""

READ_ONLY_UI_STEPS: Final[frozenset[str]] = frozenset(
    {"goto", "expect_visible", "expect_text", "screenshot", "wait_for"}
)
_ENV_NAME = re.compile(r"^[A-Z_][A-Z0-9_]{0,63}$")
_UNSAFE_COMMENT = re.compile(r"[\x00-\x1f\x7f\x85\u2028\u2029]")


def _comment(text: str) -> str:
    return _UNSAFE_COMMENT.sub(" ", text)


def _test_name(check_id: str, used: set[str]) -> str:
    base = "test_" + (re.sub(r"[^0-9A-Za-z]+", "_", check_id).strip("_").lower() or "check")
    name, counter = base, 2
    while name in used:
        name = f"{base}_{counter}"
        counter += 1
    used.add(name)
    return name


def scenario_skip_reason(spec: OracleSpec) -> str | None:
    """Why the scenario cannot run outside the BugClone sandbox (``None`` when it can)."""
    _, plan = compile_oracle(spec)
    for phase, actions in plan.phases():
        for action in actions:
            if isinstance(action, EventAction):
                return "the scenario publishes events; only bugclone replay can execute it"
            if phase == "observe":
                continue
            if isinstance(action, CommandAction):
                return "the scenario runs approved commands; only bugclone replay can execute it"
            if isinstance(action, UiAction) and any(step.action not in READ_ONLY_UI_STEPS for step in action.steps):
                return "the scenario contains interactive UI steps; run tests/test_ui.spec.ts or bugclone replay"
    return None


def oracle_literal_data(spec: OracleSpec) -> dict[str, Any]:
    """The compiled oracle as plain JSON data (what the generated module embeds as ``ORACLE``)."""
    compiled, plan = compile_oracle(spec)
    normalized_sql = validate_oracle_sql(compiled)
    return {
        "oracle_id": compiled.oracle_id,
        "variables": compiled.variables,
        "requests": {name: compiled.requests[name].model_dump(mode="json") for name in sorted(compiled.requests)},
        "sql_observations": {
            name: {**compiled.sql_observations[name].model_dump(mode="json"), "sql": normalized_sql[name]}
            for name in sorted(compiled.sql_observations)
        },
        "phases": {phase: [action.model_dump(mode="json") for action in actions] for phase, actions in plan.phases()},
        "preconditions": [check.model_dump(mode="json") for check in compiled.preconditions],
        "expected": [check.model_dump(mode="json") for check in compiled.expected],
        "normalization": compiled.normalization.model_dump(mode="json"),
    }


def render_pytest(spec: OracleSpec, *, api_base_env: str = "BUGCLONE_API_BASE") -> str:
    """Render ``tests/test_api.py`` for a capsule. Raises ``ValidationFailedError``/``PolicyDeniedError``."""
    if not _ENV_NAME.match(api_base_env):
        raise ValueError("api_base_env must be an upper-case environment variable name")
    data = oracle_literal_data(spec)
    skip_reason = scenario_skip_reason(spec)
    semantics = embedded_source("bugclone_oracle", "semantics.py", "bugclone_oracle.semantics")
    runtime = embedded_source("bugclone_oracle.render", "_pytest_runtime.py", "bugclone_oracle.pytest_runtime")
    used: set[str] = {"test_no_unexpected_server_errors"}
    tests: list[str] = []
    for check in data["expected"]:
        check_id = str(check["id"])
        tests.append(
            f"def {_test_name(check_id, used)}(scenario: LiveObservations) -> None:\n"
            f"    # {_comment(check_id)}: {_comment(describe_check(check))}\n"
            f"    assert_expected(ORACLE, scenario, {check_id!r})\n"
        )
    tests.append(
        "def test_no_unexpected_server_errors(scenario: LiveObservations) -> None:\n"
        "    # actions/observe requests not governed by an http_status check must not answer 5xx\n"
        "    assert_no_server_errors(ORACLE, scenario)\n"
    )
    literal = pprint.pformat(data, indent=1, width=110, sort_dicts=True)
    oracle_id = data["oracle_id"]
    return "\n".join(
        [
            f"# Generated by BugClone {TOOL_VERSION} (bugclone-oracle) from oracle {oracle_id!r}.",
            f"# Oracle spec {spec.spec_hash()}. Regenerate it instead of editing it by hand.",
            f'"""Failure oracle "{oracle_id}" as a self-contained pytest module.',
            "",
            "The tests assert the correct behaviour declared by the approved oracle: they FAIL while the",
            "defect is present and PASS once it is fixed. Missing configuration, an unreachable target and",
            "unmet preconditions are reported as ERRORs, never as failures; checks that need the BugClone",
            "sandbox (UI, approved commands, service logs) are SKIPPED with the reason.",
            "",
            "Environment:",
            f"  {api_base_env}  base URL of the API service under test (required)",
            "  BUGCLONE_DB_DSN  PostgreSQL DSN for SQL observations (optional; needs psycopg 3)",
            "  BUGCLONE_ACTOR_TOKEN_<ACTOR>  bearer token of a synthetic actor (requests with an actor)",
            "  BUGCLONE_PAYLOAD_DIR  directory of <body_ref>.json payloads (default: ../fixtures/payloads)",
            "",
            "Requires pytest and httpx. Run: pytest tests/test_api.py",
            '"""',
            "",
            HEADER_IMPORTS,
            "# ---------------------------------------------------------------- oracle semantics",
            semantics,
            "",
            "# ---------------------------------------------------------------- scenario runtime",
            runtime,
            "",
            f"API_BASE_ENV = {api_base_env!r}",
            f"SCENARIO_SKIP_REASON: str | None = {skip_reason!r}",
            f"ORACLE: dict[str, Any] = {literal}",
            "",
            "",
            '@pytest.fixture(scope="module")',
            "def scenario() -> LiveObservations:",
            "    return run_scenario(",
            "        ORACLE, api_base_env=API_BASE_ENV, skip_reason=SCENARIO_SKIP_REASON, test_file=__file__",
            "    )",
            "",
            "",
            "\n\n".join(tests),
        ]
    )
