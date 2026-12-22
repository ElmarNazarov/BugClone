# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import importlib.util
import json
import socket
import threading
import time
from collections.abc import Iterator, Mapping
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from bugclone_domain.compile import ExecutablePlan
from bugclone_domain.models.oracle import ExecutionReceipt
from bugclone_domain.models.platform import EventPlan
from bugclone_runner.constants import RECEIPT_STDOUT_BEGIN, RECEIPT_STDOUT_END
from bugclone_runner.context import (
    ActorCredential,
    DatabaseEndpoint,
    EventPlanBinding,
    HttpEventTransport,
    SandboxContext,
)
from bugclone_runner.sandbox_exec import execute_plan
from bugclone_runner.sandbox_exec.cli import main as cli_main
from bugclone_runner.sandbox_exec.executor import classify_http_error, substitute_value
from bugclone_runner.sandbox_exec.sql import SqlQueryError, SqlQueryResult, json_safe

SERVER = Path(__file__).parent / "fixtures" / "app" / "server.py"


@pytest.fixture
def app_url() -> Iterator[str]:
    """Fresh copy of the fixture service on an ephemeral loopback port."""
    spec = importlib.util.spec_from_file_location("bctest_fixture_server", SERVER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    server = ThreadingHTTPServer(("127.0.0.1", 0), module.Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def _closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class FakeSql:
    def __init__(self, rows: list[dict[str, Any]] | None = None, error: str | None = None) -> None:
        self.rows = rows or []
        self.error = error
        self.calls: list[tuple[str, dict[str, Any], int, int]] = []
        self.closed = False

    async def query(
        self,
        endpoint: DatabaseEndpoint,
        sql: str,
        params: Mapping[str, Any],
        *,
        max_rows: int,
        statement_timeout_ms: int,
    ) -> SqlQueryResult:
        self.calls.append((sql, dict(params), max_rows, statement_timeout_ms))
        if self.error:
            raise SqlQueryError(self.error)
        return SqlQueryResult(rows=self.rows[:max_rows], truncated=len(self.rows) > max_rows)

    async def close(self) -> None:
        self.closed = True


def _plan(**kwargs: Any) -> ExecutablePlan:
    return ExecutablePlan.model_validate({"plan_hash": "sha256:" + "a" * 64, "oracle_id": "t", **kwargs})


def _ctx(base: str, **kwargs: Any) -> SandboxContext:
    data: dict[str, Any] = {
        "run_id": "run-1",
        "runtime_id": "rt-1",
        "base_urls": {"api": base},
        "databases": {"db": {"host": "db", "password": "synthetic"}},
    }
    data.update(kwargs)
    return SandboxContext.model_validate(data)


ORDER_PLAN = {
    "requests": {
        "get_order": {"method": "GET", "service": "api", "path": "/orders/{order_id}", "operation_id": "get_order"},
        "ship": {"method": "POST", "service": "api", "path": "/orders/{order_id}/ship", "body": {"quantity": 3}},
        "whoami": {"method": "GET", "service": "api", "path": "/whoami", "actor": "alice"},
    },
    "sql_observations": {
        "orders": {"service": "db", "sql": "SELECT id FROM orders WHERE id = :id", "params": {"id": "{order_id}"}}
    },
    "variables": {"order_id": 1},
    "setup": [{"kind": "http", "request": "get_order", "save_as": "before"}],
    "actions": [{"kind": "http", "request": "ship"}, {"kind": "wait", "ms": 5}],
    "observe": [
        {"kind": "http", "request": "get_order"},
        {"kind": "http", "request": "whoami"},
        {"kind": "sql_observe", "observation": "orders"},
    ],
}


@pytest.mark.req("FR-21", "FR-24")
async def test_executes_phases_in_order(app_url: str) -> None:
    sql = FakeSql(rows=[{"id": 1}])
    ctx = _ctx(app_url, actors={"alice": ActorCredential(headers={"Authorization": "Bearer synthetic-alice"})})
    receipt = await execute_plan(_plan(**ORDER_PLAN), ctx, sql_backend=sql)
    assert receipt.infra.runner_ok and receipt.infra.errors == []
    assert [(o.phase, o.request, o.status) for o in receipt.http] == [
        ("setup", "get_order", 200),
        ("actions", "ship", 200),
        ("observe", "get_order", 200),
        ("observe", "whoami", 200),
    ]
    assert receipt.http[0].json_body == {"id": 1, "ordered": 2, "shipped": 0}
    assert receipt.http[2].json_body["shipped"] == 3
    assert receipt.http[2].path == "/orders/1"
    assert receipt.http[3].json_body == {"authorization": "Bearer synthetic-alice"}
    assert receipt.variables["before"]["shipped"] == 0
    assert receipt.sql[0].rows == [{"id": 1}] and receipt.sql[0].phase == "observe"
    assert sql.calls[0][1] == {"id": 1}, "exact placeholders keep their type"
    assert sql.calls[0][3] == ctx.statement_timeout_ms
    assert sql.closed
    assert (receipt.reached_actions, receipt.total_actions) == (6, 6)
    assert receipt.run_id == "run-1" and receipt.runtime_id == "rt-1"
    assert "content-type" in receipt.http[0].headers


@pytest.mark.req("FR-14", "FR-24")
async def test_target_errors_are_observations_not_crashes(app_url: str) -> None:
    plan = _plan(
        requests={
            "refused": {"service": "dead", "path": "/x"},
            "unknown_service": {"service": "nope", "path": "/x"},
            "missing_var": {"service": "api", "path": "/orders/{ghost}"},
            "no_actor": {"service": "api", "path": "/whoami", "actor": "bob"},
            "no_body": {"service": "api", "path": "/x", "method": "POST", "body_ref": "missing"},
            "not_found": {"service": "api", "path": "/nothing"},
        },
        actions=[
            {"kind": "http", "request": r}
            for r in ("refused", "unknown_service", "missing_var", "no_actor", "no_body", "not_found", "ghost")
        ],
    )
    ctx = _ctx(app_url, base_urls={"api": app_url, "dead": f"http://127.0.0.1:{_closed_port()}"})
    receipt = await execute_plan(plan, ctx, sql_backend=FakeSql())
    errors = {o.request: o.error for o in receipt.http}
    assert errors["refused"] == "connection_refused"
    assert errors["unknown_service"] == "policy_denied"
    assert errors["missing_var"] == "unresolved_variable:ghost"
    assert errors["no_actor"] == "actor_credentials_missing"
    assert errors["no_body"] == "body_ref_missing"
    assert errors["not_found"] is None
    assert errors["ghost"] == "unknown_request"
    assert next(o for o in receipt.http if o.request == "not_found").status == 404
    assert "policy_denied:unknown_service:nope" in receipt.infra.errors
    assert receipt.infra.policy_denied and receipt.infra.blocked_egress_attempts == 1
    assert "actor_credentials_missing:bob" in receipt.infra.errors
    assert receipt.reached_actions == 7


@pytest.mark.req("FR-21", "TH-13")
async def test_sql_errors_report_code_only(app_url: str) -> None:
    plan = _plan(
        sql_observations={
            "q": {"service": "db", "sql": "SELECT 1"},
            "other": {"service": "ghostdb", "sql": "SELECT 1"},
        },
        observe=[{"kind": "sql_observe", "observation": "q"}, {"kind": "sql_observe", "observation": "other"}],
    )
    receipt = await execute_plan(plan, _ctx(app_url), sql_backend=FakeSql(error="42P01"))
    assert receipt.sql[0].error == "sql_error:42P01"
    assert receipt.sql[1].error == "policy_denied"
    timeout = await execute_plan(plan, _ctx(app_url), sql_backend=FakeSql(error="57014"))
    assert timeout.sql[0].error == "sql_timeout:57014"


@pytest.mark.req("FR-21")
async def test_sql_row_cap_marks_truncation(app_url: str) -> None:
    plan = _plan(
        sql_observations={"q": {"service": "db", "sql": "SELECT 1", "max_rows": 2}},
        observe=[{"kind": "sql_observe", "observation": "q"}],
    )
    receipt = await execute_plan(plan, _ctx(app_url), sql_backend=FakeSql(rows=[{"i": i} for i in range(5)]))
    assert len(receipt.sql[0].rows) == 2 and receipt.sql[0].truncated and receipt.truncated


@pytest.mark.req("FR-24", "FR-14")
async def test_ui_and_command_actions_are_infra_errors_here(app_url: str) -> None:
    plan = _plan(
        commands={"c": {"command_id": "c", "argv": ["true"], "service": "api"}},
        actions=[{"kind": "command", "command": "c"}, {"kind": "ui", "steps": [{"action": "goto", "url": "/"}]}],
    )
    receipt = await execute_plan(plan, _ctx(app_url), sql_backend=FakeSql())
    assert not receipt.infra.runner_ok
    assert "action_not_supported_in_sandbox_exec:command" in receipt.infra.errors
    assert "action_not_supported_in_sandbox_exec:ui" in receipt.infra.errors


@pytest.mark.req("FR-16", "T-11")
async def test_overall_timeout_is_infra_timeout(app_url: str) -> None:
    plan = _plan(actions=[{"kind": "wait", "ms": 2000}, {"kind": "wait", "ms": 2000}])
    receipt = await execute_plan(plan, _ctx(app_url, timeout_ms=300), sql_backend=FakeSql())
    assert receipt.infra.timed_out
    assert "executor_timeout" in receipt.infra.errors
    assert receipt.reached_actions == 0


@pytest.mark.req("NFR-18", "FR-24")
async def test_large_responses_are_bounded_and_flagged(app_url: str) -> None:
    plan = _plan(requests={"o": {"service": "api", "path": "/orders/1"}}, actions=[{"kind": "http", "request": "o"}])
    receipt = await execute_plan(plan, _ctx(app_url, max_text_excerpt=64), sql_backend=FakeSql())
    assert receipt.http[0].json_body is not None
    big = await execute_plan(
        _plan(requests={"o": {"service": "api", "path": "/orders/1"}}, actions=[{"kind": "http", "request": "o"}] * 40),
        _ctx(app_url, max_output_bytes=4096),
        sql_backend=FakeSql(),
    )
    assert big.truncated
    assert len(big.model_dump_json()) <= 4096


@pytest.mark.req("DT-09", "FR-21")
async def test_event_plan_over_http_transport(app_url: str) -> None:
    event_plan = EventPlan.model_validate(
        {
            "plan_id": "ep1",
            "dependency_id": "webhooks",
            "steps": [
                {
                    "step_id": "s1",
                    "action": "publish",
                    "channel": "orders",
                    "correlation_token": "tok-1",
                    "payload": {"order": "{order_id}"},
                },
                {"step_id": "s2", "action": "redeliver", "channel": "orders", "correlation_token": "tok-1"},
                {
                    "step_id": "s3",
                    "action": "expect",
                    "channel": "orders",
                    "correlation_token": "tok-1",
                    "timeout_ms": 2000,
                },
                {"step_id": "s4", "action": "drop", "channel": "orders"},
            ],
        }
    )
    ctx = _ctx(
        app_url,
        event_plans={
            "ep1": EventPlanBinding(plan=event_plan, transport=HttpEventTransport(service="api")),
            "kafka": EventPlanBinding(plan=event_plan, protocol="kafka"),
        },
    )
    plan = _plan(
        variables={"order_id": 7},
        actions=[{"kind": "event", "event_plan_ref": "ep1"}, {"kind": "event", "event_plan_ref": "kafka"}],
    )
    receipt = await execute_plan(plan, ctx, sql_backend=FakeSql())
    names = [(o.request, o.status, o.error) for o in receipt.http]
    assert names == [("event:ep1:s1", 202, None), ("event:ep1:s2", 202, None), ("event:ep1:s3", 200, None)]
    events = receipt.http[2].json_body["events"]
    assert len(events) == 2 and events[0]["payload"] == {"order": 7}
    assert "event_step_unsupported:drop" in receipt.infra.errors
    assert "event_transport_unsupported:kafka" in receipt.infra.errors
    assert not receipt.infra.runner_ok


class _ClosingServer:
    """A keep-alive HTTP/1.1 server that, like uvicorn after an unhandled exception, sends a complete
    500 response and closes the connection a moment later without reading the next request."""

    def __init__(self) -> None:
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.url = f"http://127.0.0.1:{self.sock.getsockname()[1]}"
        self.connections = 0
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self.connections += 1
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
                path = lines[0].split(" ")[1]
                if path == "/boom":
                    body = b"Internal Server Error"
                    conn.sendall(
                        b"HTTP/1.1 500 Internal Server Error\r\ncontent-type: text/plain\r\n"
                        + f"content-length: {len(body)}\r\n\r\n".encode()
                        + body
                    )
                    time.sleep(0.3)  # the next request arrives on this connection and is never answered
                    return
                body = b'{"ok": true}'
                conn.sendall(
                    b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\n"
                    + f"content-length: {len(body)}\r\n\r\n".encode()
                    + body
                )

    def close(self) -> None:
        self.sock.close()


@pytest.mark.req("FR-14", "FR-24", "FT-12")
async def test_a_server_error_that_closes_the_connection_does_not_fail_the_next_request() -> None:
    """A 500 answered by a server that then drops the connection is an observation of the target; the
    next request must not reuse that connection and turn into an infrastructure error."""
    server = _ClosingServer()
    try:
        plan = _plan(
            requests={
                "boom": {"method": "POST", "service": "api", "path": "/boom", "body": {"quantity": 1}},
                "check": {"method": "GET", "service": "api", "path": "/check"},
            },
            actions=[{"kind": "http", "request": "boom"}],
            observe=[{"kind": "http", "request": "check"}, {"kind": "http", "request": "check"}],
        )
        receipt = await execute_plan(plan, _ctx(server.url), sql_backend=FakeSql())
    finally:
        server.close()
    assert [(o.phase, o.request, o.status, o.error) for o in receipt.http] == [
        ("actions", "boom", 500, None),
        ("observe", "check", 200, None),
        ("observe", "check", 200, None),
    ]
    assert receipt.infra.errors == []


@pytest.mark.req("FR-21")
def test_substitute_value_keeps_types() -> None:
    variables = {"id": 5, "name": "x"}
    assert substitute_value("{id}", variables) == 5
    assert substitute_value("n-{id}", variables) == "n-5"
    assert substitute_value({"a": ["{name}", {"b": "{id}"}]}, variables) == {"a": ["x", {"b": 5}]}


@pytest.mark.req("FR-14")
def test_classify_http_error() -> None:
    import httpx

    assert classify_http_error(httpx.ReadTimeout("t")) == "timeout"
    assert classify_http_error(httpx.RemoteProtocolError("p")) == "protocol_error"


@pytest.mark.req("FR-27")
def test_json_safe_values() -> None:
    import datetime as dt
    import uuid
    from decimal import Decimal

    assert json_safe(Decimal("2")) == 2
    assert json_safe(Decimal("2.5")) == 2.5
    assert json_safe(dt.date(2026, 1, 2)) == "2026-01-02"
    assert isinstance(json_safe(uuid.uuid4()), str)


# ----------------------------------------------------------------------------------------- CLI
def _write(path: Path, data: Any) -> str:
    path.write_text(json.dumps(data) if not isinstance(data, str) else data, encoding="utf-8")
    return str(path)


@pytest.mark.req("FR-24", "FR-14")
def test_cli_writes_receipt(tmp_path: Path, app_url: str) -> None:
    plan = _write(
        tmp_path / "plan.json",
        _plan(
            requests={"o": {"service": "api", "path": "/orders/1"}}, actions=[{"kind": "http", "request": "o"}]
        ).model_dump(mode="json"),
    )
    ctx = _write(tmp_path / "context.json", _ctx(app_url).model_dump(mode="json"))
    out = tmp_path / "out" / "receipt.json"
    assert cli_main(["--plan", plan, "--context", ctx, "--out", str(out)]) == 0
    receipt = ExecutionReceipt.model_validate_json(out.read_text(encoding="utf-8"))
    assert receipt.http[0].status == 200 and receipt.infra.errors == []


@pytest.mark.req("FR-14")
@pytest.mark.parametrize(
    ("plan", "context", "error"),
    [
        ({"plan_hash": "x", "oracle_id": "t"}, "{not json", "invalid_context"),
        ({"bogus": True, "actions": [1, 2]}, None, "invalid_plan"),
    ],
)
def test_cli_invalid_inputs_still_produce_receipts(tmp_path: Path, plan: Any, context: Any, error: str) -> None:
    plan_path = _write(tmp_path / "plan.json", plan)
    ctx_path = _write(
        tmp_path / "context.json", context if context is not None else _ctx("http://x").model_dump(mode="json")
    )
    out = tmp_path / "receipt.json"
    assert cli_main(["--plan", plan_path, "--context", ctx_path, "--out", str(out)]) == 0
    receipt = ExecutionReceipt.model_validate_json(out.read_text(encoding="utf-8"))
    assert error in receipt.infra.errors and not receipt.infra.runner_ok
    if error == "invalid_plan":
        assert receipt.run_id == "run-1" and receipt.total_actions == 2


@pytest.mark.req("FR-14")
def test_cli_crash_produces_infra_receipt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import bugclone_runner.sandbox_exec.cli as cli

    async def boom(*args: Any, **kwargs: Any) -> ExecutionReceipt:
        raise RuntimeError("secret-value-must-not-leak")

    monkeypatch.setattr(cli, "execute_plan", boom)
    plan = _write(tmp_path / "plan.json", _plan().model_dump(mode="json"))
    ctx = _write(tmp_path / "context.json", _ctx("http://x").model_dump(mode="json"))
    out = tmp_path / "receipt.json"
    assert cli_main(["--plan", plan, "--context", ctx, "--out", str(out)]) == 0
    text = out.read_text(encoding="utf-8")
    assert "runner_crash:RuntimeError" in text
    assert "secret-value-must-not-leak" not in text


@pytest.mark.req("FR-24")
def test_cli_stdout_receipt(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    plan = _write(tmp_path / "plan.json", _plan(actions=[{"kind": "wait", "ms": 1}]).model_dump(mode="json"))
    ctx = _write(tmp_path / "context.json", _ctx("http://x").model_dump(mode="json"))
    assert cli_main(["--plan", plan, "--context", ctx, "--out", "-"]) == 0
    stdout = capsys.readouterr().out
    body = stdout.split(RECEIPT_STDOUT_BEGIN, 1)[1].split(RECEIPT_STDOUT_END, 1)[0]
    assert ExecutionReceipt.model_validate_json(body).reached_actions == 1


@pytest.mark.req("FR-14")
def test_cli_unwritable_output_exit_code(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    plan = _write(tmp_path / "plan.json", _plan().model_dump(mode="json"))
    ctx = _write(tmp_path / "context.json", _ctx("http://x").model_dump(mode="json"))
    assert cli_main(["--plan", plan, "--context", ctx, "--out", str(blocker / "sub" / "r.json")]) == 2
