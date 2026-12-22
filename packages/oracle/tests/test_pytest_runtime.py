# SPDX-License-Identifier: Apache-2.0
"""Runtime embedded in generated capsule tests: HTTP/SQL execution, error classes and check reporting (FR-21, FR-36).

The runtime is exercised in place with an in-process ``httpx.MockTransport`` and a fake ``psycopg``
module (one test uses a loopback socket server to reproduce a connection the target closes), so every outcome (ERROR for configuration/infrastructure, SKIP for sandbox-only
checks, FAIL for violated rules) is asserted without a live target. All data is synthetic.
"""

from __future__ import annotations

import copy
import json
import socket
import sys
import threading
import time as clock
from collections.abc import Callable
from datetime import UTC, date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest

from bugclone_domain.models.oracle import OracleSpec
from bugclone_oracle.render import _pytest_runtime as runtime
from bugclone_oracle.render.pytest_renderer import oracle_literal_data

from .conftest import ORDER_SPEC

API_ENV = "BUGCLONE_TEST_API_BASE"
ORDER_ID = "7c0e9a2e-1d2b-4e8a-9b55-3c1c1f0e2a11"
Handler = Callable[[httpx.Request], httpx.Response]


def _oracle() -> dict[str, Any]:
    return oracle_literal_data(OracleSpec.model_validate(copy.deepcopy(ORDER_SPEC)))


def _order_api(*, total: int = -80, health: int = 200, seen: list[httpx.Request] | None = None) -> Handler:
    def handle(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if request.url.path == "/healthz":
            return httpx.Response(health, json={"ok": health == 200})
        if request.url.path == "/orders" and request.method == "POST":
            return httpx.Response(201, json={"id": ORDER_ID, "total": total})
        return httpx.Response(404, json={"error": "not_found"})

    return handle


def _client(handler: Handler) -> httpx.Client:
    return httpx.Client(base_url="http://api.test", transport=httpx.MockTransport(handler))


@pytest.fixture
def mock_api(monkeypatch: pytest.MonkeyPatch) -> Callable[[Handler], None]:
    """Route the ``httpx.Client`` that ``run_scenario`` opens through a MockTransport."""
    real_client = httpx.Client

    def install(handler: Handler) -> None:
        def factory(**kwargs: Any) -> httpx.Client:
            return real_client(transport=httpx.MockTransport(handler), **kwargs)

        monkeypatch.setattr(runtime.httpx, "Client", factory)
        monkeypatch.setenv(API_ENV, "http://api.test/")

    return install


class _Cursor:
    def __init__(self, rows: list[dict[str, Any]], log: list[Any]) -> None:
        self.rows = rows
        self.log = log

    def __enter__(self) -> _Cursor:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def execute(self, sql: str, params: Any = None) -> None:
        self.log.append(("execute", sql, params))

    def fetchmany(self, size: int) -> list[dict[str, Any]]:
        return self.rows[:size]


class _Connection:
    def __init__(self, rows: list[dict[str, Any]], log: list[Any]) -> None:
        self.rows = rows
        self.log = log
        self.read_only = False

    def __enter__(self) -> _Connection:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def cursor(self, row_factory: Any = None) -> _Cursor:
        self.log.append(("read_only", self.read_only))
        return _Cursor(self.rows, self.log)

    def rollback(self) -> None:
        self.log.append(("rollback",))


class _PsycopgError(Exception):
    pass


def _install_psycopg(monkeypatch: pytest.MonkeyPatch, rows: list[dict[str, Any]], *, fail: bool = False) -> list[Any]:
    log: list[Any] = []

    def connect(dsn: str, autocommit: bool) -> _Connection:
        log.append(("connect", dsn, autocommit))
        if fail:
            raise _PsycopgError("synthetic connection refused")
        return _Connection(rows, log)

    fake = type(sys)("psycopg")
    fake.Error = _PsycopgError  # type: ignore[attr-defined]
    fake.connect = connect  # type: ignore[attr-defined]
    rows_module = type(sys)("psycopg.rows")
    rows_module.dict_row = object()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psycopg", fake)
    monkeypatch.setitem(sys.modules, "psycopg.rows", rows_module)
    return log


# --------------------------------------------------------------------------------------------- run_http


@pytest.mark.req("FR-21", "FR-36")
def test_run_http_records_json_response_with_actor_payload_and_query(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    payloads = tmp_path / "payloads"
    payloads.mkdir()
    (payloads / "order_payload.json").write_text(json.dumps({"sku": "SKU-9", "qty": 1}), encoding="utf-8")
    monkeypatch.setenv(runtime.ENV_PAYLOAD_DIR, str(payloads))
    monkeypatch.setenv("BUGCLONE_ACTOR_TOKEN_QA_BUYER", "synthetic-token")
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(201, json={"id": ORDER_ID, "total": 5})

    spec = {
        "method": "POST",
        "path": "/orders/{ref}",
        "operation_id": "createOrder",
        "query": {"view": "{view}"},
        "headers": {"X-Trace": "synthetic"},
        "body_ref": "order_payload",
        "actor": "qa-buyer",
        "timeout_ms": 2500,
    }
    observations = runtime.LiveObservations(variables={"ref": "A B/1", "view": "full & more"})
    with _client(handle) as client:
        record = runtime.run_http(client, "create", spec, "actions", observations, str(tmp_path / "t.py"))

    assert observations.http == [record]
    assert record["status"] == 201
    assert record["json_body"] == {"id": ORDER_ID, "total": 5}
    assert record["path"] == "/orders/{ref}"
    assert record["operation_id"] == "createOrder"
    assert record["error"] is None
    (request,) = seen
    assert request.url.raw_path.decode().startswith("/orders/A%20B%2F1?")
    assert request.url.params["view"] == "full & more"
    assert request.headers["Authorization"] == "Bearer synthetic-token"
    assert request.headers["X-Trace"] == "synthetic"
    assert json.loads(request.content) == {"sku": "SKU-9", "qty": 1}


@pytest.mark.req("FR-21")
def test_run_http_keeps_text_excerpt_for_non_json_and_empty_bodies(tmp_path: Path) -> None:
    long_text = "x" * (runtime.MAX_TEXT_EXCERPT + 100)

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/text":
            return httpx.Response(500, text=long_text)
        return httpx.Response(204)

    observations = runtime.LiveObservations()
    with _client(handle) as client:
        text = runtime.run_http(client, "t", {"path": "/text"}, "actions", observations, str(tmp_path / "t.py"))
        empty = runtime.run_http(client, "e", {"path": "/empty"}, "actions", observations, str(tmp_path / "t.py"))

    assert text["status"] == 500
    assert text["method"] == "GET"
    assert text["json_body"] is None
    assert text["text_excerpt"] == long_text[: runtime.MAX_TEXT_EXCERPT]
    assert empty["status"] == 204
    assert empty["json_body"] is None
    assert empty["text_excerpt"] == ""


@pytest.mark.req("FR-21")
def test_run_http_timeout_is_an_infrastructure_error(tmp_path: Path) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("synthetic timeout", request=request)

    observations = runtime.LiveObservations()
    with _client(handle) as client, pytest.raises(runtime.ScenarioInfraError, match="timed out"):
        runtime.run_http(client, "slow", {"path": "/slow"}, "actions", observations, str(tmp_path / "t.py"))
    assert [(o["request"], o["status"], o["error"]) for o in observations.http] == [("slow", None, "timeout")]


@pytest.mark.req("FR-21")
def test_run_http_transport_error_is_an_infrastructure_error(tmp_path: Path) -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("synthetic refused", request=request)

    observations = runtime.LiveObservations()
    with _client(handle) as client, pytest.raises(runtime.ScenarioInfraError, match="ConnectError"):
        runtime.run_http(client, "down", {"path": "/"}, "setup", observations, str(tmp_path / "t.py"))
    assert observations.http[0]["error"] == "ConnectError"
    assert observations.http[0]["phase"] == "setup"


# ------------------------------------------------------------------------------------ inputs and helpers


@pytest.mark.req("FR-21")
def test_load_payload_uses_capsule_fixtures_by_default(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv(runtime.ENV_PAYLOAD_DIR, raising=False)
    fixtures = tmp_path / "fixtures" / "payloads"
    fixtures.mkdir(parents=True)
    (fixtures / "p-1.json").write_text('{"qty": 3}', encoding="utf-8")
    test_file = str(tmp_path / "tests" / "test_api.py")

    assert runtime.load_payload("p-1", test_file) == {"qty": 3}
    with pytest.raises(runtime.ScenarioConfigError, match="not found"):
        runtime.load_payload("missing", test_file)
    for bad in ("", "../x", "a/b", ".hidden", "x" * 200):
        with pytest.raises(runtime.ScenarioConfigError, match="plain file name"):
            runtime.load_payload(bad, test_file)


@pytest.mark.req("FR-21")
def test_actor_headers_require_a_token_per_synthetic_actor(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BUGCLONE_ACTOR_TOKEN_SUPPORT_AGENT_2", raising=False)
    assert runtime._actor_headers(None) == {}
    assert runtime._actor_headers("") == {}
    with pytest.raises(runtime.ScenarioConfigError, match="BUGCLONE_ACTOR_TOKEN_SUPPORT_AGENT_2"):
        runtime._actor_headers("support.agent-2")
    monkeypatch.setenv("BUGCLONE_ACTOR_TOKEN_SUPPORT_AGENT_2", "tok")
    assert runtime._actor_headers("support.agent-2") == {"Authorization": "Bearer tok"}


@pytest.mark.req("FR-21")
def test_jsonable_normalises_database_values() -> None:
    class Opaque:
        def __str__(self) -> str:
            return "opaque-value"

    value = {
        "ts": datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
        "d": date(2026, 1, 2),
        "t": time(3, 4, 5),
        "id": UUID(ORDER_ID),
        "raw": b"\x01\xff",
        "view": memoryview(b"\x0a"),
        "arr": (1, [Decimal("1.50"), None, True]),
        7: "int key",
        "other": Opaque(),
    }
    assert runtime._jsonable(value) == {
        "ts": "2026-01-02T03:04:05+00:00",
        "d": "2026-01-02",
        "t": "03:04:05",
        "id": ORDER_ID,
        "raw": "01ff",
        "view": "0a",
        "arr": [1, [Decimal("1.50"), None, True]],
        "7": "int key",
        "other": "opaque-value",
    }


@pytest.mark.req("FR-21", "FR-36")
def test_live_lookup_scopes_observations_and_reports_unsupported_sources() -> None:
    obs = runtime.LiveObservations(
        http=[
            {"phase": "observe", "request": "r", "status": 3},
            {"phase": "setup", "request": "r", "status": 1},
            {"phase": "actions", "request": "r", "status": 2},
        ],
        sql=[{"phase": "observe", "name": "q", "rows": [{"n": 1}]}, {"phase": "setup", "name": "q", "rows": []}],
        variables={"order": {"id": "x"}},
    )
    lookup = runtime.LiveLookup(obs)
    assert [o["status"] for o in lookup.http_all("expected")] == [2, 3]
    assert lookup.http("r", "expected")["status"] == 3  # type: ignore[index]
    assert lookup.http("r", "precondition")["status"] == 1  # type: ignore[index]
    assert lookup.http("other", "expected") is None
    assert lookup.sql("q", "expected")["rows"] == [{"n": 1}]  # type: ignore[index]
    assert lookup.sql("nope", "expected") is None
    assert lookup.variable("order") == (True, {"id": "x"})
    assert lookup.variable("missing") == (False, None)
    assert lookup.command("c", "expected") is None
    assert lookup.ui_for_selector({"role": "button"}, "expected") == []
    assert lookup.ui_ref("ref", "expected") is None
    assert lookup.logs("api") is None
    assert "Playwright" in (lookup.unsupported_reason("ui") or "")
    assert "sandbox" in (lookup.unsupported_reason("command") or "")
    assert "bugclone replay" in (lookup.unsupported_reason("logs") or "")
    assert runtime.ENV_DB_DSN in (lookup.unsupported_reason("sql") or "")
    assert lookup.unsupported_reason("http") is None
    assert runtime.LiveLookup(runtime.LiveObservations(sql_enabled=True)).unsupported_reason("sql") is None


@pytest.mark.req("FR-21")
def test_eval_context_reads_normalization() -> None:
    ctx = runtime.eval_context({"normalization": {"patterns": ["uuid"], "dynamic_fields": ["$.at"]}})
    assert ctx.patterns == ("uuid",)
    assert ctx.dynamic_fields == ("$.at",)
    empty = runtime.eval_context({})
    assert empty.patterns == () and empty.dynamic_fields == ()


# ------------------------------------------------------------------------------------------- run_sql


@pytest.mark.req("FR-21", "TH-16")
def test_run_sql_records_rows_without_truncation(monkeypatch: pytest.MonkeyPatch) -> None:
    log = _install_psycopg(monkeypatch, [{"n": 0, "at": date(2026, 1, 1)}])
    observations = runtime.LiveObservations(sql_enabled=True)
    runtime.run_sql("postgresql://synthetic", "neg", {"sql": "SELECT 1"}, "observe", observations)
    assert ("execute", "SELECT 1", None) in log
    assert log[-1] == ("rollback",)
    assert observations.sql == [
        {"phase": "observe", "name": "neg", "rows": [{"n": 0, "at": "2026-01-01"}], "truncated": False, "error": None}
    ]


@pytest.mark.req("FR-21")
def test_run_sql_driver_error_is_an_infrastructure_error(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_psycopg(monkeypatch, [], fail=True)
    observations = runtime.LiveObservations(sql_enabled=True)
    with pytest.raises(runtime.ScenarioInfraError, match="_PsycopgError"):
        runtime.run_sql("postgresql://synthetic", "neg", {"sql": "SELECT 1"}, "observe", observations)
    assert observations.sql == []


@pytest.mark.req("FR-21")
def test_run_sql_without_psycopg_is_a_configuration_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "psycopg", None)
    with pytest.raises(runtime.ScenarioConfigError, match="psycopg 3 is required"):
        runtime.run_sql("postgresql://synthetic", "neg", {"sql": "SELECT 1"}, "observe", runtime.LiveObservations())


# ------------------------------------------------------------------------------------- preconditions


def _setup_obs(status: int | None) -> runtime.LiveObservations:
    http = [] if status is None else [{"phase": "setup", "request": "health", "status": status, "json_body": None}]
    return runtime.LiveObservations(http=http)


@pytest.mark.req("FR-21", "FR-36")
def test_check_preconditions_passes_fails_and_skips() -> None:
    oracle = _oracle()
    runtime.check_preconditions(oracle, _setup_obs(200))
    with pytest.raises(runtime.PreconditionFailed, match="pre-1 failed"):
        runtime.check_preconditions(oracle, _setup_obs(503))
    with pytest.raises(runtime.PreconditionFailed, match="pre-1 could not be evaluated"):
        runtime.check_preconditions(oracle, _setup_obs(None))

    oracle["preconditions"] = [
        {
            "id": "pre-sql",
            "kind": "sql_value",
            "observation": "negative_orders",
            "path": "$[0]",
            "operator": "eq",
            "value": 0,
        }
    ]
    with pytest.raises(pytest.skip.Exception, match="pre-sql cannot be evaluated here"):
        runtime.check_preconditions(oracle, _setup_obs(200))


# -------------------------------------------------------------------------------------- run_scenario


@pytest.mark.req("FR-21")
def test_run_scenario_skips_and_requires_base_url(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    oracle = _oracle()
    with pytest.raises(pytest.skip.Exception, match="needs the sandbox"):
        runtime.run_scenario(oracle, api_base_env=API_ENV, skip_reason="needs the sandbox", test_file="t.py")
    monkeypatch.setenv(API_ENV, "   ")
    with pytest.raises(runtime.ScenarioConfigError, match=API_ENV):
        runtime.run_scenario(oracle, api_base_env=API_ENV, skip_reason=None, test_file=str(tmp_path / "t.py"))


@pytest.mark.req("FR-21", "FR-36")
def test_run_scenario_full_flow_with_sql(
    monkeypatch: pytest.MonkeyPatch, mock_api: Callable[[Handler], None], tmp_path: Path
) -> None:
    seen: list[httpx.Request] = []
    mock_api(_order_api(total=-80, seen=seen))
    monkeypatch.setenv(runtime.ENV_DB_DSN, "postgresql://synthetic")
    log = _install_psycopg(monkeypatch, [{"n": 1}])
    oracle = _oracle()

    obs = runtime.run_scenario(oracle, api_base_env=API_ENV, skip_reason=None, test_file=str(tmp_path / "t.py"))

    assert [(r.method, r.url.path) for r in seen] == [("GET", "/healthz"), ("POST", "/orders")]
    assert str(seen[0].url).startswith("http://api.test/healthz")
    assert obs.sql_enabled is True
    assert obs.variables["order"] == {"id": ORDER_ID, "total": -80}
    assert [(o["phase"], o["request"], o["status"]) for o in obs.http] == [
        ("setup", "health", 200),
        ("actions", "create_order", 201),
    ]
    assert obs.sql[0]["name"] == "negative_orders" and obs.sql[0]["phase"] == "observe"
    assert ("connect", "postgresql://synthetic", False) in log

    runtime.assert_expected(oracle, obs, "rule-1")
    with pytest.raises(pytest.fail.Exception, match="rule-2 violated"):
        runtime.assert_expected(oracle, obs, "rule-2")
    with pytest.raises(pytest.fail.Exception, match="rule-3"):
        runtime.assert_expected(oracle, obs, "rule-3")
    runtime.assert_no_server_errors(oracle, obs)


@pytest.mark.req("FR-21", "FR-36")
def test_run_scenario_without_dsn_skips_sql_and_waits(
    monkeypatch: pytest.MonkeyPatch, mock_api: Callable[[Handler], None], tmp_path: Path
) -> None:
    mock_api(_order_api(total=40))
    monkeypatch.delenv(runtime.ENV_DB_DSN, raising=False)
    sleeps: list[float] = []
    monkeypatch.setattr(runtime.time, "sleep", sleeps.append)
    oracle = _oracle()
    oracle["phases"]["actions"].append({"kind": "wait", "ms": 250})

    obs = runtime.run_scenario(oracle, api_base_env=API_ENV, skip_reason=None, test_file=str(tmp_path / "t.py"))

    assert sleeps == [0.25]
    assert obs.sql == [] and obs.sql_enabled is False
    runtime.assert_expected(oracle, obs, "rule-2")
    with pytest.raises(pytest.skip.Exception, match=runtime.ENV_DB_DSN):
        runtime.assert_expected(oracle, obs, "rule-3")
    with pytest.raises(runtime.ScenarioConfigError, match="unknown check"):
        runtime.assert_expected(oracle, obs, "rule-99")


@pytest.mark.req("FR-21")
def test_run_scenario_stops_before_actions_when_precondition_fails(
    mock_api: Callable[[Handler], None], tmp_path: Path
) -> None:
    seen: list[httpx.Request] = []
    mock_api(_order_api(health=503, seen=seen))
    with pytest.raises(runtime.PreconditionFailed, match="pre-1 failed"):
        runtime.run_scenario(_oracle(), api_base_env=API_ENV, skip_reason=None, test_file=str(tmp_path / "t.py"))
    assert [r.url.path for r in seen] == ["/healthz"]


# --------------------------------------------------------------------------------------------- reports


@pytest.mark.req("FR-21", "FR-36")
def test_unresolved_expected_check_fails_with_reason() -> None:
    oracle = _oracle()
    obs = runtime.LiveObservations(http=[{"phase": "setup", "request": "health", "status": 200}])
    with pytest.raises(pytest.fail.Exception, match="rule-1 could not be evaluated"):
        runtime.assert_expected(oracle, obs, "rule-1")


@pytest.mark.req("FR-21", "FR-36")
def test_ungoverned_server_errors_fail_the_scenario() -> None:
    oracle = _oracle()
    obs = runtime.LiveObservations(
        http=[
            {"phase": "actions", "request": "create_order", "status": 500},
            {"phase": "observe", "request": "audit", "status": 502},
            {"phase": "observe", "request": "audit", "status": 503},
        ]
    )
    with pytest.raises(pytest.fail.Exception, match="unexpected server error 502 from request 'audit'"):
        runtime.assert_no_server_errors(oracle, obs)
    runtime.assert_no_server_errors(oracle, runtime.LiveObservations(http=obs.http[:1]))


# ------------------------------------------------------------------------------------ connection reuse


class _ClosingApi:
    """Loopback HTTP/1.1 server that, like uvicorn after an unhandled exception, answers ``POST /orders``
    with a complete keep-alive 500 and closes the connection a moment later without reading the next
    request; every other request gets a JSON 200. All data is synthetic."""

    def __init__(self) -> None:
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.url = f"http://127.0.0.1:{self.sock.getsockname()[1]}"
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    @staticmethod
    def _handle(conn: socket.socket) -> None:
        with conn:
            buffer = b""
            while True:
                while b"\r\n\r\n" not in buffer:
                    chunk = conn.recv(65536)
                    if not chunk:
                        return
                    buffer += chunk
                head, _, buffer = buffer.partition(b"\r\n\r\n")
                lines = head.decode("latin-1").split("\r\n")
                length = next(
                    (int(v) for k, _, v in (h.partition(":") for h in lines[1:]) if k.lower() == "content-length"), 0
                )
                while len(buffer) < length:
                    buffer += conn.recv(65536)
                buffer = buffer[length:]
                method, path = lines[0].split(" ")[:2]
                if method == "POST" and path == "/orders":
                    body = b"Internal Server Error"
                    conn.sendall(
                        b"HTTP/1.1 500 Internal Server Error\r\ncontent-type: text/plain\r\n"
                        + f"content-length: {len(body)}\r\n\r\n".encode()
                        + body
                    )
                    clock.sleep(0.3)  # the next request arrives on this connection and is never answered
                    return
                body = b'{"ok": true}'
                conn.sendall(
                    b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\n"
                    + f"content-length: {len(body)}\r\n\r\n".encode()
                    + body
                )

    def close(self) -> None:
        self.sock.close()


@pytest.mark.req("FR-21", "FR-36")
def test_a_server_error_that_closes_the_connection_does_not_fail_the_next_request(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A 500 from a target that then drops the connection is an observation, not an infrastructure
    error: the next request must not be sent on that closed connection."""
    server = _ClosingApi()
    monkeypatch.setenv(API_ENV, server.url)
    monkeypatch.delenv(runtime.ENV_DB_DSN, raising=False)
    oracle = _oracle()
    oracle["phases"]["observe"] = [{"kind": "http", "request": "health"}, {"kind": "http", "request": "health"}]
    try:
        obs = runtime.run_scenario(oracle, api_base_env=API_ENV, skip_reason=None, test_file=str(tmp_path / "t.py"))
    finally:
        server.close()

    assert [(o["phase"], o["request"], o["status"], o["error"]) for o in obs.http] == [
        ("setup", "health", 200, None),
        ("actions", "create_order", 500, None),
        ("observe", "health", 200, None),
        ("observe", "health", 200, None),
    ]
    with pytest.raises(pytest.fail.Exception, match="rule-1 violated"):
        runtime.assert_expected(oracle, obs, "rule-1")
