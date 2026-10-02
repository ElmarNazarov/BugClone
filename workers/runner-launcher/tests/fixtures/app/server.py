"""Tiny stdlib HTTP service used by the Docker integration tests (synthetic data only)."""

from __future__ import annotations

import json
import os
import socket
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ORDERS = {"1": {"id": 1, "ordered": 2, "shipped": 0}}
EVENTS: dict[str, list[dict]] = {}
LOCK = threading.Lock()


class Handler(BaseHTTPRequestHandler):
    server_version = "bctest/1"

    def log_message(self, fmt: str, *args: object) -> None:
        print("request", self.command, self.path.split("?", 1)[0], flush=True)

    def _json(self, status: int, body: object) -> None:
        data = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self) -> object:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        return json.loads(raw) if raw else None

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        parts = [p for p in parsed.path.split("/") if p]
        query = urllib.parse.parse_qs(parsed.query)
        if parsed.path == "/healthz":
            self._json(200, {"ok": True})
        elif len(parts) == 2 and parts[0] == "orders":
            order = ORDERS.get(parts[1])
            self._json(200, order) if order else self._json(404, {"error": "not_found"})
        elif parsed.path == "/whoami":
            self._json(200, {"authorization": self.headers.get("Authorization")})
        elif parsed.path == "/env":
            url = os.environ.get("DATABASE_URL", "")
            self._json(200, {"database_url_scheme": url.split("://", 1)[0] if url else None})
        elif parsed.path == "/egress":
            target = query.get("url", [""])[0]
            try:
                with urllib.request.urlopen(target, timeout=3) as resp:
                    self._json(200, {"reached": True, "status": resp.status})
            except (urllib.error.URLError, OSError) as exc:
                self._json(200, {"reached": False, "error": type(exc).__name__})
        elif parsed.path == "/tcp":
            host, port = query.get("host", [""])[0], int(query.get("port", ["0"])[0])
            try:
                with socket.create_connection((host, port), timeout=3):
                    self._json(200, {"reached": True})
            except OSError as exc:
                self._json(200, {"reached": False, "error": type(exc).__name__})
        elif len(parts) == 2 and parts[0] == "events":
            with LOCK:
                self._json(200, {"events": EVENTS.get(parts[1], [])})
        else:
            self._json(404, {"error": "not_found"})

    def do_POST(self) -> None:
        parts = [p for p in urllib.parse.urlparse(self.path).path.split("/") if p]
        if len(parts) == 3 and parts[0] == "orders" and parts[2] == "ship":
            order = ORDERS.get(parts[1])
            if order is None:
                self._json(404, {"error": "not_found"})
                return
            body = self._body() or {}
            with LOCK:
                order["shipped"] += int(body.get("quantity", 1))
            self._json(200, order)
        elif len(parts) == 2 and parts[0] == "events":
            body = self._body()
            with LOCK:
                EVENTS.setdefault(parts[1], []).append(body if isinstance(body, dict) else {})
            self._json(202, {"accepted": True})
        else:
            self._json(404, {"error": "not_found"})


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
