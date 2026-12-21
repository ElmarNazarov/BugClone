# SPDX-License-Identifier: Apache-2.0
"""render_pytest: deterministic, self-contained capsule tests/test_api.py (FR-36, FR-21; Master §11.1)."""

from __future__ import annotations

import ast
import copy
import json
import os
import shutil
import subprocess
import sys
import threading
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from bugclone_domain.errors import PolicyDeniedError, ValidationFailedError
from bugclone_domain.models.oracle import OracleSpec
from bugclone_oracle import render_pytest
from bugclone_oracle.render import _pytest_runtime as runtime
from bugclone_oracle.render.pytest_renderer import HEADER_IMPORTS, oracle_literal_data, scenario_skip_reason

from .conftest import ORDER_SPEC

ACTOR_TOKEN = "synthetic-buyer-token"


def _e2e_spec_data() -> dict[str, Any]:
    data = copy.deepcopy(ORDER_SPEC)
    data["requests"]["create_order"] = {
        "method": "POST",
        "path": "/orders",
        "operation_id": "createOrder",
        "body_ref": "order_payload",
        "actor": "buyer",
    }
    data["requests"]["get_order"] = {
        "method": "GET",
        "path": "/orders/{order_ref}",
        "operation_id": "getOrder",
        "query": {"view": "{view}"},
    }
    data["variables"] = {"order_ref": "A B/1", "view": "full & more"}
    data["actions"].append({"kind": "http", "request": "get_order"})
    data["expected"].append({"kind": "json_field", "request": "get_order", "path": "$.ref", "equals": "A B/1"})
    return data


class _Api:
    """Fake API under test: ``total`` controls the bug; records what the generated test sent."""

    def __init__(self, total: int) -> None:
        self.total = total
        self.seen: list[dict[str, Any]] = []
        api = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, code: int, body: Any) -> None:
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                api.seen.append({"method": "GET", "path": self.path, "auth": self.headers.get("Authorization")})
                if self.path == "/healthz":
                    self._send(200, {"ok": True})
                elif self.path.startswith("/orders/A%20B%2F1"):
                    self._send(200, {"ref": "A B/1", "total": api.total})
                else:
                    self._send(404, {"error": "not_found"})

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length) or b"null")
                api.seen.append(
                    {"method": "POST", "path": self.path, "auth": self.headers.get("Authorization"), "body": body}
                )
                self._send(201, {"id": "7c0e9a2e-1d2b-4e8a-9b55-3c1c1f0e2a11", "total": api.total})

            def log_message(self, format: str, *args: Any) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def __enter__(self) -> _Api:
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


@pytest.fixture
def api_factory() -> Iterator[Any]:
    servers: list[_Api] = []

    def start(total: int) -> _Api:
        server = _Api(total).__enter__()
        servers.append(server)
        return server

    yield start
    for server in servers:
        server.__exit__(None, None, None)


def _write_capsule(tmp_path: Path, source: str) -> Path:
    tests = tmp_path / "capsule" / "tests"
    payloads = tmp_path / "capsule" / "fixtures" / "payloads"
    tests.mkdir(parents=True)
    payloads.mkdir(parents=True)
    (payloads / "order_payload.json").write_text('{"sku": "SKU-1", "qty": 2, "coupon": "SAVE100"}', encoding="utf-8")
    (tmp_path / "pytest.ini").write_text("[pytest]\nasyncio_default_fixture_loop_scope = function\n", encoding="utf-8")
    path = tests / "test_api.py"
    path.write_text(source, encoding="utf-8", newline="\n")
    return path


def _run_generated(tmp_path: Path, path: Path, env: dict[str, str]) -> dict[str, str]:
    report = tmp_path / f"report-{len(list(tmp_path.glob('report-*.xml')))}.xml"
    clean_env = {k: v for k, v in os.environ.items() if not k.startswith("BUGCLONE_")}
    clean_env.update(env)
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            str(path),
            "-q",
            "-p",
            "no:cacheprovider",
            "-c",
            str(tmp_path / "pytest.ini"),
            "--rootdir",
            str(tmp_path),
            f"--junitxml={report}",
        ],
        cwd=tmp_path,
        env=clean_env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    outcomes: dict[str, str] = {}
    for case in ET.parse(report).getroot().iter("testcase"):
        state = "passed"
        for child in case:
            if child.tag in ("failure", "error", "skipped"):
                state = child.tag
        outcomes[case.get("name", "")] = state
    return outcomes


@pytest.mark.req("FR-36", "FR-21")
def test_render_is_deterministic(order_spec: OracleSpec) -> None:
    first = render_pytest(order_spec)
    reordered = OracleSpec.model_validate(dict(reversed(list(copy.deepcopy(ORDER_SPEC).items()))))
    assert render_pytest(reordered) == first
    assert render_pytest(order_spec) == first
    assert "\r" not in first
    assert first.startswith("# Generated by BugClone ")
    assert f"# Oracle spec {order_spec.spec_hash()}." in first.splitlines()[1]
    ast.parse(first)


@pytest.mark.req("FR-36")
def test_generated_module_structure(order_spec: OracleSpec) -> None:
    source = render_pytest(order_spec, api_base_env="MY_API")
    tree = ast.parse(source)
    tests = [n.name for n in tree.body if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")]
    assert tests == ["test_rule_1", "test_rule_2", "test_rule_3", "test_no_unexpected_server_errors"]
    assert "API_BASE_ENV = 'MY_API'" in source
    assert "bugclone_oracle" not in source.split('"""', 2)[2].replace("bugclone_oracle.semantics", ""), (
        "the generated module must not import BugClone packages"
    )
    data = oracle_literal_data(order_spec)
    assert (
        data["sql_observations"]["negative_orders"]["sql"] == "SELECT count(*) AS n FROM orders WHERE total < %(zero)s"
    )
    assert [c["id"] for c in data["expected"]] == ["rule-1", "rule-2", "rule-3"]
    with pytest.raises(ValueError):
        render_pytest(order_spec, api_base_env="bad env")


@pytest.mark.req("FR-36", "TH-16")
def test_render_refuses_unsafe_oracles(order_spec_data: dict[str, Any]) -> None:
    unsafe = copy.deepcopy(order_spec_data)
    unsafe["sql_observations"]["negative_orders"]["sql"] = "SELECT 1; DROP TABLE orders"
    with pytest.raises(PolicyDeniedError):
        render_pytest(OracleSpec.model_validate(unsafe))
    missing = copy.deepcopy(order_spec_data)
    missing["sql_observations"]["negative_orders"]["params"] = {}
    with pytest.raises(ValidationFailedError):
        render_pytest(OracleSpec.model_validate(missing))
    lone_percent = copy.deepcopy(order_spec_data)
    lone_percent["sql_observations"]["negative_orders"]["sql"] = (
        "SELECT count(*) FROM orders WHERE total < %(zero)s AND sku LIKE 'SKU-%'"
    )
    with pytest.raises(ValidationFailedError):
        render_pytest(OracleSpec.model_validate(lone_percent))
    positional = copy.deepcopy(order_spec_data)
    positional["sql_observations"]["negative_orders"]["sql"] = "SELECT count(*) FROM orders WHERE total < $1"
    with pytest.raises(ValidationFailedError):
        render_pytest(OracleSpec.model_validate(positional))


@pytest.mark.req("FR-36")
def test_generated_module_has_no_undefined_names(tmp_path: Path, order_spec: OracleSpec) -> None:
    ruff = shutil.which("ruff")
    if ruff is None:
        pytest.skip("ruff is not installed")
    path = tmp_path / "test_api.py"
    path.write_text(render_pytest(order_spec), encoding="utf-8", newline="\n")
    result = subprocess.run(
        [ruff, "check", "--isolated", "--no-cache", "--select", "F,E9", "--output-format", "concise", str(path)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.req("FR-36", "FR-21", "T-17")
def test_generated_tests_fail_on_the_bug_and_pass_on_the_fix(tmp_path: Path, api_factory: Any) -> None:
    spec = OracleSpec.model_validate(_e2e_spec_data())
    path = _write_capsule(tmp_path, render_pytest(spec))
    env = {"BUGCLONE_ACTOR_TOKEN_BUYER": ACTOR_TOKEN}

    buggy = api_factory(total=-80)
    outcomes = _run_generated(tmp_path, path, {**env, "BUGCLONE_API_BASE": buggy.base})
    assert outcomes == {
        "test_rule_1": "passed",
        "test_rule_2": "failure",
        "test_rule_3": "skipped",  # SQL observations need BUGCLONE_DB_DSN
        "test_rule_4": "passed",
        "test_no_unexpected_server_errors": "passed",
    }
    posted = [s for s in buggy.seen if s["method"] == "POST"]
    assert posted == [
        {
            "method": "POST",
            "path": "/orders",
            "auth": f"Bearer {ACTOR_TOKEN}",
            "body": {"sku": "SKU-1", "qty": 2, "coupon": "SAVE100"},
        }
    ]
    assert any(s["path"] == "/orders/A%20B%2F1?view=full+%26+more" for s in buggy.seen)

    fixed = api_factory(total=80)
    outcomes = _run_generated(tmp_path, path, {**env, "BUGCLONE_API_BASE": fixed.base})
    assert outcomes["test_rule_2"] == "passed"
    assert "failure" not in outcomes.values() and "error" not in outcomes.values()


@pytest.mark.req("FR-36", "NFR-22")
def test_generated_tests_report_configuration_and_infrastructure_as_errors(tmp_path: Path, api_factory: Any) -> None:
    spec = OracleSpec.model_validate(_e2e_spec_data())
    path = _write_capsule(tmp_path, render_pytest(spec))
    server = api_factory(total=-80)
    # no API base URL: configuration error, never a failure
    assert set(_run_generated(tmp_path, path, {}).values()) == {"error"}
    # missing actor credential
    assert set(_run_generated(tmp_path, path, {"BUGCLONE_API_BASE": server.base}).values()) == {"error"}
    # unreachable target (closed ephemeral port)
    closed = _Api(0)
    unreachable = closed.base
    closed.server.server_close()
    env = {"BUGCLONE_API_BASE": unreachable, "BUGCLONE_ACTOR_TOKEN_BUYER": ACTOR_TOKEN}
    assert set(_run_generated(tmp_path, path, env).values()) == {"error"}


@pytest.mark.req("FR-36", "FR-25")
def test_generated_tests_error_when_preconditions_fail(tmp_path: Path, api_factory: Any) -> None:
    data = _e2e_spec_data()
    data["preconditions"] = [{"kind": "http_status", "request": "health", "equals": 204}]
    path = _write_capsule(tmp_path, render_pytest(OracleSpec.model_validate(data)))
    server = api_factory(total=-80)
    env = {"BUGCLONE_API_BASE": server.base, "BUGCLONE_ACTOR_TOKEN_BUYER": ACTOR_TOKEN}
    assert set(_run_generated(tmp_path, path, env).values()) == {"error"}


@pytest.mark.req("FR-36", "FR-23")
def test_sandbox_only_scenarios_are_skipped(order_spec_data: dict[str, Any], tmp_path: Path) -> None:
    ui = copy.deepcopy(order_spec_data)
    ui["actions"].insert(
        0, {"kind": "ui", "steps": [{"action": "goto", "url": "/"}, {"action": "click", "target": {"testid": "buy"}}]}
    )
    spec = OracleSpec.model_validate(ui)
    assert scenario_skip_reason(spec) is not None
    path = _write_capsule(tmp_path, render_pytest(spec))
    outcomes = _run_generated(tmp_path, path, {"BUGCLONE_API_BASE": "http://127.0.0.1:9"})
    assert set(outcomes.values()) == {"skipped"}

    read_only_ui = copy.deepcopy(order_spec_data)
    read_only_ui["observe"].append({"kind": "ui", "steps": [{"action": "goto", "url": "/orders"}]})
    assert scenario_skip_reason(OracleSpec.model_validate(read_only_ui)) is None
    command = copy.deepcopy(order_spec_data)
    command["commands"] = {"seed": {"command_id": "seed", "argv": ["python", "seed.py"], "service": "api"}}
    command["setup"].append({"kind": "command", "command": "seed"})
    assert "approved commands" in (scenario_skip_reason(OracleSpec.model_validate(command)) or "")


@pytest.mark.req("FR-36")
def test_embedded_regions_only_need_the_fixed_import_header() -> None:
    """Every module-level import of the embedded sources is provided by HEADER_IMPORTS."""
    header = ast.parse(HEADER_IMPORTS)
    provided = {
        alias.asname or alias.name.split(".")[0]
        for node in header.body
        if isinstance(node, ast.Import | ast.ImportFrom)
        for alias in node.names
    }
    for module in ("semantics.py", "render/_pytest_runtime.py"):
        source = (Path(runtime.__file__).parent.parent / module).read_text(encoding="utf-8")
        for node in ast.parse(source).body:
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("bugclone_oracle"):
                continue
            if isinstance(node, ast.Import | ast.ImportFrom):
                for alias in node.names:
                    assert (alias.asname or alias.name.split(".")[0]) in provided, (module, alias.name)


class _FakeCursor:
    def __init__(self, log: list[Any]) -> None:
        self.log = log

    def __enter__(self) -> _FakeCursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, sql: str, params: Any = None) -> None:
        self.log.append(("execute", sql, params))

    def fetchmany(self, size: int) -> list[dict[str, Any]]:
        self.log.append(("fetchmany", size))
        return [{"n": i} for i in range(size)]


class _FakeConnection:
    def __init__(self, log: list[Any]) -> None:
        self.log = log
        self.read_only = False

    def __enter__(self) -> _FakeConnection:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def cursor(self, row_factory: Any = None) -> _FakeCursor:
        self.log.append(("read_only", self.read_only))
        return _FakeCursor(self.log)

    def rollback(self) -> None:
        self.log.append(("rollback",))


@pytest.mark.req("FR-21", "TH-16")
def test_runtime_sql_runs_read_only_with_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    """psycopg is not installable on this host; a fake module checks the runtime's transaction discipline."""
    log: list[Any] = []
    fake = type(sys)("psycopg")
    fake.Error = RuntimeError  # type: ignore[attr-defined]
    fake.connect = lambda dsn, autocommit: _FakeConnection(log)  # type: ignore[attr-defined]
    rows = type(sys)("psycopg.rows")
    rows.dict_row = object()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psycopg", fake)
    monkeypatch.setitem(sys.modules, "psycopg.rows", rows)
    observations = runtime.LiveObservations(sql_enabled=True)
    spec = {"sql": "SELECT n FROM t WHERE a = %(a)s", "params": {"a": 1}, "max_rows": 2}
    runtime.run_sql("postgresql://synthetic", "obs", spec, "observe", observations)
    assert log == [
        ("read_only", True),
        ("execute", "SET LOCAL statement_timeout = 10000", None),
        ("execute", "SELECT n FROM t WHERE a = %(a)s", {"a": 1}),
        ("fetchmany", 3),
        ("rollback",),
    ]
    assert observations.sql == [
        {"phase": "observe", "name": "obs", "rows": [{"n": 0}, {"n": 1}], "truncated": True, "error": None}
    ]


@pytest.mark.req("FR-21")
def test_runtime_substitution_and_payload_names(tmp_path: Path) -> None:
    assert runtime.substitute("/a/{x}/{y}", {"x": "a b", "y": True}) == "/a/a%20b/true"
    assert runtime.substitute("{x}", {"x": "a b"}, encode=False) == "a b"
    with pytest.raises(runtime.ScenarioConfigError):
        runtime.substitute("/{missing}", {})
    with pytest.raises(runtime.ScenarioConfigError):
        runtime.substitute("/{x}", {"x": {"nested": 1}})
    with pytest.raises(runtime.ScenarioConfigError):
        runtime.load_payload("../../etc/passwd", str(tmp_path / "tests" / "test_api.py"))
