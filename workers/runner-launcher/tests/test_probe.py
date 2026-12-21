# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
import socket
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from bugclone_runner.probe import ProbeSpec, main, run_probe


class _Health(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: object) -> None:
        return

    def do_GET(self) -> None:
        self.send_response(200 if self.path == "/healthz" else 503)
        self.send_header("Content-Length", "0")
        self.end_headers()


@pytest.fixture
def health_port() -> Iterator[int]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Health)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield int(server.server_address[1])
    finally:
        server.shutdown()
        server.server_close()


def _closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.mark.req("FR-14")
async def test_probe_reports_each_target(health_port: int) -> None:
    closed = _closed_port()
    spec = ProbeSpec.model_validate(
        {
            "targets": [
                {"name": "http_ok", "kind": "http", "url": f"http://127.0.0.1:{health_port}/healthz"},
                {"name": "http_503", "kind": "http", "url": f"http://127.0.0.1:{health_port}/broken"},
                {"name": "tcp_ok", "kind": "tcp", "host": "127.0.0.1", "port": health_port},
                {"name": "tcp_closed", "kind": "tcp", "host": "127.0.0.1", "port": closed},
                {"name": "invalid", "kind": "tcp"},
            ],
            "timeout_s": 1.5,
            "interval_s": 0.2,
        }
    )
    results = await run_probe(spec)
    assert results["http_ok"].healthy and results["http_ok"].status == 200
    assert not results["http_503"].healthy and results["http_503"].error == "http_status"
    assert results["http_503"].attempts > 1
    assert results["tcp_ok"].healthy
    assert not results["tcp_closed"].healthy
    assert results["invalid"].error == "invalid_target"


@pytest.mark.req("FR-14")
def test_probe_cli(health_port: int, capsys: pytest.CaptureFixture[str]) -> None:
    spec = {
        "targets": [{"name": "api", "kind": "http", "url": f"http://127.0.0.1:{health_port}/healthz"}],
        "timeout_s": 2,
    }
    assert main(["--spec", json.dumps(spec)]) == 0
    assert json.loads(capsys.readouterr().out)["results"]["api"]["healthy"] is True
    assert main(["--spec", "{bad"]) == 2
    assert json.loads(capsys.readouterr().out) == {"error": "invalid_spec"}
