# SPDX-License-Identifier: Apache-2.0
"""Minimal asyncio HTTP/1.1 server on top of ``h11``.

The stub server and the HTTP fault proxy need connection-level control that ASGI servers do not
expose: a real TCP reset (``SO_LINGER`` 0), holding a connection open without answering, and
throttled response bodies. This module provides exactly that and nothing more: HTTP/1.1 with
keep-alive, ``Content-Length`` / chunked request bodies (decoded by h11) and bounded request sizes.
It never logs request bodies or header values.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import socket
import struct
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import h11

logger = logging.getLogger(__name__)

MAX_BODY_BYTES_DEFAULT = 10 * 1024 * 1024
_READ_CHUNK = 65536


@dataclass
class HttpRequest:
    method: str
    target: str
    path: str
    query: list[tuple[str, str]]
    headers: list[tuple[str, str]]
    body: bytes
    client: tuple[str, int] | None = None
    _json_cache: Any = field(default=None, repr=False)
    _json_parsed: bool = field(default=False, repr=False)

    def header(self, name: str) -> str | None:
        lname = name.lower()
        for key, value in self.headers:
            if key == lname:
                return value
        return None

    def query_dict(self) -> dict[str, str]:
        """Last value wins for repeated keys."""
        return dict(self.query)

    def json(self) -> Any:
        """Parsed JSON body or ``None`` when the body is empty / not JSON."""
        if not self._json_parsed:
            self._json_parsed = True
            if self.body:
                try:
                    self._json_cache = json.loads(self.body.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    self._json_cache = None
        return self._json_cache

    @property
    def is_json(self) -> bool:
        return self.json() is not None or self.body.strip() == b"null"


@dataclass
class HttpResponse:
    status: int
    headers: list[tuple[str, str]] = field(default_factory=list)
    body: bytes = b""
    bandwidth_bytes_per_s: int | None = None

    @classmethod
    def json_response(cls, status: int, payload: Any, headers: list[tuple[str, str]] | None = None) -> HttpResponse:
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        hdrs = [("content-type", "application/json")]
        hdrs += [h for h in (headers or []) if h[0].lower() != "content-type"]
        return cls(status=status, headers=hdrs, body=data)


@dataclass
class AbortConnection:
    """Directive: drop the connection without a response.

    ``reset=True`` sends a TCP RST (``SO_LINGER`` 0); otherwise a normal FIN close. ``hold_ms`` keeps the
    connection open (and silent) before closing, which is how a timeout is simulated.
    """

    reset: bool = True
    hold_ms: int = 0


Handler = Callable[[HttpRequest], Awaitable[HttpResponse | AbortConnection]]


def _reason(status: int) -> bytes:
    from http import HTTPStatus

    try:
        return HTTPStatus(status).phrase.encode("ascii")
    except ValueError:
        return b"Unknown"


def abort_writer(writer: asyncio.StreamWriter, *, reset: bool) -> None:
    """Close a stream; with ``reset`` force an RST instead of a graceful FIN."""
    if reset:
        sock = writer.get_extra_info("socket")
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        writer.transport.abort()
    else:
        writer.close()


async def write_throttled(writer: asyncio.StreamWriter, data: bytes, bytes_per_s: int | None) -> None:
    if not data:
        return
    if not bytes_per_s:
        writer.write(data)
        await writer.drain()
        return
    # 10 slices per second keeps the effective rate close to the target for small payloads too.
    chunk = max(1, bytes_per_s // 10)
    for i in range(0, len(data), chunk):
        piece = data[i : i + chunk]
        writer.write(piece)
        await writer.drain()
        await asyncio.sleep(len(piece) / bytes_per_s)


class H11Server:
    """Small HTTP/1.1 server. ``port=0`` binds an ephemeral port (see :attr:`port`)."""

    def __init__(
        self,
        handler: Handler,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        max_body_bytes: int = MAX_BODY_BYTES_DEFAULT,
        idle_timeout_s: float = 60.0,
        server_header: str = "bugclone",
    ) -> None:
        self._handler = handler
        self._host = host
        self._port = port
        self._max_body = max_body_bytes
        self._idle_timeout = idle_timeout_s
        self._server_header = server_header.encode("ascii")
        self._server: asyncio.Server | None = None
        self._conns: set[asyncio.Task[None]] = set()

    @property
    def host(self) -> str:
        return self._host

    @property
    def port(self) -> int:
        if self._server is None or not self._server.sockets:
            return self._port
        return int(self._server.sockets[0].getsockname()[1])

    @property
    def url(self) -> str:
        host = "127.0.0.1" if self._host in ("0.0.0.0", "") else self._host  # noqa: S104 - display only
        return f"http://{host}:{self.port}"

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._on_client, self._host, self._port)

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            for task in list(self._conns):
                task.cancel()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._server.wait_closed(), timeout=5)
            self._server = None

    async def serve_forever(self) -> None:
        if self._server is None:
            await self.start()
        assert self._server is not None
        await self._server.serve_forever()

    async def __aenter__(self) -> H11Server:
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    # ------------------------------------------------------------------ connection loop
    async def _on_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._conns.add(task)
        try:
            await self._serve_connection(reader, writer)
        except (ConnectionError, asyncio.IncompleteReadError, TimeoutError):
            pass
        except asyncio.CancelledError:
            abort_writer(writer, reset=False)
            raise
        except Exception:
            logger.exception("http connection handler failed")
        finally:
            if task is not None:
                self._conns.discard(task)
            if not writer.is_closing():
                writer.close()

    async def _serve_connection(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        conn = h11.Connection(h11.SERVER, max_incomplete_event_size=64 * 1024)
        peer = writer.get_extra_info("peername")
        client = (str(peer[0]), int(peer[1])) if isinstance(peer, tuple) and len(peer) >= 2 else None
        while True:
            try:
                request = await self._read_request(conn, reader, client)
            except h11.RemoteProtocolError as exc:
                await self._send_error(conn, writer, exc.error_status_hint or 400, "malformed request")
                return
            except _BodyTooLarge:
                await self._send_error(conn, writer, 413, "request body too large")
                return
            if request is None:
                return
            result = await self._handler(request)
            if isinstance(result, AbortConnection):
                if result.hold_ms > 0:
                    await asyncio.sleep(result.hold_ms / 1000)
                abort_writer(writer, reset=result.reset)
                return
            await self._send_response(conn, writer, result, head=request.method == "HEAD")
            if conn.our_state is h11.MUST_CLOSE or conn.their_state is h11.MUST_CLOSE:
                return
            try:
                conn.start_next_cycle()
            except h11.LocalProtocolError:
                return

    async def _read_request(
        self, conn: h11.Connection, reader: asyncio.StreamReader, client: tuple[str, int] | None
    ) -> HttpRequest | None:
        head: h11.Request | None = None
        body = bytearray()
        while True:
            event = conn.next_event()
            if event is h11.NEED_DATA:
                data = await asyncio.wait_for(reader.read(_READ_CHUNK), timeout=self._idle_timeout)
                conn.receive_data(data)
                if not data and head is None and conn.their_state is h11.IDLE:
                    return None
                continue
            if isinstance(event, h11.Request):
                head = event
            elif isinstance(event, h11.Data):
                body.extend(event.data)
                if len(body) > self._max_body:
                    raise _BodyTooLarge
            elif isinstance(event, h11.EndOfMessage):
                assert head is not None
                return _build_request(head, bytes(body), client)
            elif isinstance(event, h11.ConnectionClosed):
                return None

    async def _send_response(
        self, conn: h11.Connection, writer: asyncio.StreamWriter, response: HttpResponse, *, head: bool
    ) -> None:
        headers = [
            (k.encode("latin-1"), v.encode("latin-1")) for k, v in response.headers if k.lower() != "content-length"
        ]
        names = {k.lower() for k, _ in headers}
        if b"server" not in names:
            headers.append((b"server", self._server_header))
        headers.append((b"content-length", str(len(response.body)).encode("ascii")))
        start = conn.send(h11.Response(status_code=response.status, headers=headers, reason=_reason(response.status)))
        writer.write(start or b"")
        await writer.drain()
        if not head and response.body:
            data = conn.send(h11.Data(data=response.body)) or b""
            await write_throttled(writer, data, response.bandwidth_bytes_per_s)
        end = conn.send(h11.EndOfMessage()) or b""
        writer.write(end)
        await writer.drain()

    async def _send_error(self, conn: h11.Connection, writer: asyncio.StreamWriter, status: int, message: str) -> None:
        if conn.our_state not in (h11.IDLE, h11.SEND_RESPONSE):
            return
        payload = json.dumps({"error": {"code": "HTTP_ERROR", "message": message}}).encode("utf-8")
        try:
            data = conn.send(
                h11.Response(
                    status_code=status,
                    headers=[
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(payload)).encode("ascii")),
                        (b"connection", b"close"),
                    ],
                    reason=_reason(status),
                )
            )
            writer.write(
                (data or b"") + (conn.send(h11.Data(data=payload)) or b"") + (conn.send(h11.EndOfMessage()) or b"")
            )
            await writer.drain()
        except (h11.LocalProtocolError, ConnectionError):
            return


class _BodyTooLarge(Exception):
    pass


def _build_request(head: h11.Request, body: bytes, client: tuple[str, int] | None) -> HttpRequest:
    target = head.target.decode("latin-1")
    split = urlsplit(target)
    path = split.path or "/"
    query = parse_qsl(split.query, keep_blank_values=True)
    headers = [(k.decode("latin-1").lower(), v.decode("latin-1")) for k, v in head.headers]
    return HttpRequest(
        method=head.method.decode("ascii").upper(),
        target=target,
        path=path,
        query=query,
        headers=headers,
        body=body,
        client=client,
    )
