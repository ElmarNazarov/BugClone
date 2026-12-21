# SPDX-License-Identifier: Apache-2.0
"""Fault proxy (Toxiproxy-style, test network only): ``python -m bugclone_dependencies.fault_proxy``.

* :class:`TcpFaultProxy` relays bytes to one upstream and injects latency, bandwidth limits, resets
  (optionally after N bytes), timeouts (silent hold) and partitions (refuse or blackhole).
* :class:`HttpFaultProxy` is HTTP-aware and adds synthetic error responses and duplicate delivery
  (the request is forwarded several times; the client sees one response) with method/path filters.
* :class:`FaultControlServer` exposes a token-protected control API to change faults at runtime:
  ``GET /health``, ``GET /faults``, ``PUT /faults``, ``DELETE /faults``, ``POST /faults/<id>/enable|disable``.

The proxy only ever connects to the single configured upstream (a sandbox service).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hmac
import logging
import os
import signal
import sys
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import ValidationError

from bugclone_dependencies._httpserver import (
    AbortConnection,
    H11Server,
    HttpRequest,
    HttpResponse,
    abort_writer,
    write_throttled,
)
from bugclone_dependencies.egress import check_upstream
from bugclone_dependencies.faults import FaultInjector, FaultProfile, FaultSpec
from bugclone_dependencies.http_stub import HOP_BY_HOP

logger = logging.getLogger("bugclone_dependencies.fault_proxy")

CONTROL_TOKEN_HEADER = "x-bugclone-admin-token"
_CHUNK = 65536


class _Reset(Exception):
    """Internal: abort both sides of a relayed connection with RST."""


class _ConnState:
    def __init__(self, reset_budget: int | None) -> None:
        self.reset_budget = reset_budget
        self.relayed = 0


class TcpFaultProxy:
    mode: Literal["tcp"] = "tcp"

    def __init__(
        self,
        *,
        upstream_host: str,
        upstream_port: int,
        profile: FaultProfile | None = None,
        listen_host: str = "127.0.0.1",
        listen_port: int = 0,
        connect_timeout_s: float = 5.0,
    ) -> None:
        profile = profile or FaultProfile()
        profile.validate_for_mode("tcp")
        self.injector = FaultInjector(profile)
        self._upstream = (upstream_host, upstream_port)
        self._listen = (listen_host, listen_port)
        self._connect_timeout = connect_timeout_s
        self._server: asyncio.Server | None = None
        self._writers: set[asyncio.StreamWriter] = set()
        self._tasks: set[asyncio.Task[None]] = set()

    @property
    def port(self) -> int:
        if self._server is None or not self._server.sockets:
            return self._listen[1]
        return int(self._server.sockets[0].getsockname()[1])

    @property
    def address(self) -> tuple[str, int]:
        return ("127.0.0.1" if self._listen[0] in ("0.0.0.0", "") else self._listen[0], self.port)  # noqa: S104

    def update_profile(self, profile: FaultProfile) -> None:
        profile.validate_for_mode("tcp")
        self.injector.replace(profile)
        part = self.injector.partitioned()
        if part is not None and part.partition_mode == "refuse":
            for w in list(self._writers):
                abort_writer(w, reset=True)

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._on_client, self._listen[0], self._listen[1])

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            for w in list(self._writers):
                abort_writer(w, reset=False)
            for t in list(self._tasks):
                t.cancel()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._server.wait_closed(), timeout=5)
            self._server = None

    async def __aenter__(self) -> TcpFaultProxy:
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.stop()

    async def _on_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
        self._writers.add(writer)
        try:
            await self._relay(reader, writer)
        except (ConnectionError, OSError, asyncio.IncompleteReadError):
            abort_writer(writer, reset=False)
        finally:
            self._writers.discard(writer)
            if task is not None:
                self._tasks.discard(task)

    async def _relay(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        inj = self.injector
        inj.stats.connections += 1
        partition = inj.active({"partition"})
        if partition:
            await self._partition(reader, writer, partition[0])
            return
        conn_faults = {f.kind: f for f in inj.active({"reset", "timeout"})}
        try:
            up_reader, up_writer = await asyncio.wait_for(
                asyncio.open_connection(*self._upstream), timeout=self._connect_timeout
            )
        except (OSError, TimeoutError):
            abort_writer(writer, reset=True)
            return
        self._writers.add(up_writer)
        try:
            if "timeout" in conn_faults:
                await self._hold(reader, conn_faults["timeout"].hold_ms)
                abort_writer(writer, reset=False)
                abort_writer(up_writer, reset=False)
                return
            budget = conn_faults["reset"].reset_after_bytes if "reset" in conn_faults else None
            if "reset" in conn_faults and not budget:
                abort_writer(writer, reset=True)
                abort_writer(up_writer, reset=True)
                return
            state = _ConnState(budget)
            tasks = [
                asyncio.create_task(self._pump(reader, up_writer, "upstream", state)),
                asyncio.create_task(self._pump(up_reader, writer, "downstream", state)),
            ]
            try:
                done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
                failed = [t for t in done if t.exception() is not None]
                if failed:
                    for t in pending:
                        t.cancel()
                    reset = any(isinstance(t.exception(), _Reset) for t in failed)
                    abort_writer(writer, reset=reset)
                    abort_writer(up_writer, reset=reset)
                    return
                if pending:
                    await asyncio.wait(pending)
            finally:
                for t in tasks:
                    if not t.done():
                        t.cancel()
            for w in (writer, up_writer):
                with contextlib.suppress(Exception):
                    w.close()
        finally:
            self._writers.discard(up_writer)

    async def _partition(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, fault: FaultSpec) -> None:
        if fault.partition_mode == "refuse":
            abort_writer(writer, reset=True)
            return
        await self._hold(reader, fault.hold_ms)
        abort_writer(writer, reset=False)

    @staticmethod
    async def _hold(reader: asyncio.StreamReader, hold_ms: int) -> None:
        """Swallow client bytes silently until ``hold_ms`` elapses or the client gives up."""

        async def drain() -> None:
            while await reader.read(_CHUNK):
                pass

        with contextlib.suppress(TimeoutError, ConnectionError, OSError):
            await asyncio.wait_for(drain(), timeout=hold_ms / 1000)

    async def _pump(
        self,
        src: asyncio.StreamReader,
        dst: asyncio.StreamWriter,
        direction: Literal["upstream", "downstream"],
        state: _ConnState,
    ) -> None:
        inj = self.injector
        while True:
            data = await src.read(_CHUNK)
            if not data:
                with contextlib.suppress(OSError, RuntimeError):
                    if dst.can_write_eof():
                        dst.write_eof()
                return
            part = inj.partitioned()
            if part is not None:
                if part.partition_mode == "refuse":
                    raise _Reset
                continue  # blackhole: bytes vanish
            bandwidth: int | None = None
            for f in inj.stream_faults(direction):
                if f.kind == "latency":
                    await asyncio.sleep(inj.latency_s(f))
                elif f.bandwidth_bytes_per_s is not None:
                    bandwidth = min(bandwidth or f.bandwidth_bytes_per_s, f.bandwidth_bytes_per_s)
            cut = False
            if state.reset_budget is not None:
                remaining = state.reset_budget - state.relayed
                if len(data) >= remaining:
                    data, cut = data[: max(remaining, 0)], True
            await write_throttled(dst, data, bandwidth)
            state.relayed += len(data)
            if direction == "upstream":
                inj.stats.bytes_upstream += len(data)
            else:
                inj.stats.bytes_downstream += len(data)
            if cut:
                raise _Reset


class HttpFaultProxy:
    mode: Literal["http"] = "http"

    def __init__(
        self,
        *,
        upstream_url: str,
        profile: FaultProfile | None = None,
        egress_allowlist: list[str] | None = None,
        listen_host: str = "127.0.0.1",
        listen_port: int = 0,
        timeout_s: float = 30.0,
    ) -> None:
        profile = profile or FaultProfile()
        profile.validate_for_mode("http")
        upstream_host = urlsplit(upstream_url).hostname or ""
        self._origin = check_upstream(upstream_url, egress_allowlist or [upstream_host])
        self.injector = FaultInjector(profile)
        self._timeout = timeout_s
        self._client: httpx.AsyncClient | None = None
        self._server = H11Server(self._handle, host=listen_host, port=listen_port)
        self.upstream_requests = 0

    @property
    def port(self) -> int:
        return self._server.port

    @property
    def url(self) -> str:
        return self._server.url

    def update_profile(self, profile: FaultProfile) -> None:
        profile.validate_for_mode("http")
        self.injector.replace(profile)

    async def start(self) -> None:
        self._client = httpx.AsyncClient(
            base_url=self._origin, trust_env=False, follow_redirects=False, timeout=self._timeout
        )
        await self._server.start()

    async def stop(self) -> None:
        await self._server.close()
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def __aenter__(self) -> HttpFaultProxy:
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.stop()

    async def _forward(self, req: HttpRequest) -> HttpResponse:
        assert self._client is not None
        headers = [(k, v) for k, v in req.headers if k not in HOP_BY_HOP]
        self.upstream_requests += 1
        try:
            upstream = await self._client.request(req.method, req.target, headers=headers, content=req.body or None)
        except httpx.HTTPError as exc:
            return HttpResponse.json_response(
                502, {"error": {"code": "UPSTREAM_UNAVAILABLE", "message": type(exc).__name__}}
            )
        resp_headers = [(k.lower(), v) for k, v in upstream.headers.multi_items() if k.lower() not in HOP_BY_HOP]
        return HttpResponse(status=upstream.status_code, headers=resp_headers, body=upstream.content)

    async def _handle(self, req: HttpRequest) -> HttpResponse | AbortConnection:
        inj = self.injector
        inj.stats.requests += 1
        fired = {f.kind: f for f in inj.active(None, method=req.method, path=req.path)}
        if "partition" in fired:
            f = fired["partition"]
            return (
                AbortConnection(reset=True)
                if f.partition_mode == "refuse"
                else AbortConnection(reset=False, hold_ms=f.hold_ms)
            )
        if "reset" in fired:
            return AbortConnection(reset=True)
        if "timeout" in fired:
            return AbortConnection(reset=False, hold_ms=fired["timeout"].hold_ms)
        if "latency" in fired:
            await asyncio.sleep(inj.latency_s(fired["latency"]))
        if "error" in fired:
            f = fired["error"]
            body = (
                f.error_body
                if f.error_body is not None
                else {"error": {"code": "INJECTED_FAULT", "fault_id": f.fault_id}}
            )
            return HttpResponse.json_response(f.error_status, body, [("x-bugclone-fault", f.fault_id)])
        copies = 1 + (fired["duplicate"].duplicates if "duplicate" in fired else 0)
        first = await self._forward(req)
        for _ in range(copies - 1):
            await self._forward(req)
        if "bandwidth" in fired:
            first.bandwidth_bytes_per_s = fired["bandwidth"].bandwidth_bytes_per_s
        return first


class FaultControlServer:
    """Runtime control API for a fault proxy. All routes except ``/health`` require the admin token."""

    def __init__(
        self, proxy: TcpFaultProxy | HttpFaultProxy, *, host: str = "127.0.0.1", port: int = 0, token: str | None = None
    ) -> None:
        self._proxy = proxy
        self._token = token or None
        self._server = H11Server(self._handle, host=host, port=port)

    @property
    def url(self) -> str:
        return self._server.url

    @property
    def port(self) -> int:
        return self._server.port

    async def start(self) -> None:
        await self._server.start()

    async def stop(self) -> None:
        await self._server.close()

    async def __aenter__(self) -> FaultControlServer:
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.stop()

    def _state(self) -> dict[str, object]:
        inj = self._proxy.injector
        return {
            "mode": self._proxy.mode,
            "profile": inj.profile.model_dump(mode="json"),
            "fingerprint": inj.profile.fingerprint(),
            "stats": inj.stats.as_dict(),
        }

    async def _handle(self, req: HttpRequest) -> HttpResponse:
        path = req.path.rstrip("/") or "/"
        if path == "/health" and req.method == "GET":
            return HttpResponse.json_response(200, {"status": "ok", "mode": self._proxy.mode})
        token = req.header(CONTROL_TOKEN_HEADER)
        if not (self._token and token and hmac.compare_digest(token, self._token)):
            return HttpResponse.json_response(403, {"error": {"code": "FORBIDDEN", "message": "admin token required"}})
        if path == "/faults" and req.method == "GET":
            return HttpResponse.json_response(200, self._state())
        if path == "/faults" and req.method == "PUT":
            try:
                profile = FaultProfile.model_validate(req.json())
                self._proxy.update_profile(profile)
            except ValidationError as exc:
                msgs = [f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors(include_input=False)]
                return HttpResponse.json_response(422, {"error": {"code": "VALIDATION_FAILED", "messages": msgs}})
            except ValueError as exc:
                return HttpResponse.json_response(422, {"error": {"code": "VALIDATION_FAILED", "messages": [str(exc)]}})
            return HttpResponse.json_response(200, self._state())
        if path == "/faults" and req.method == "DELETE":
            self._proxy.update_profile(FaultProfile(profile_id="none"))
            return HttpResponse.json_response(200, self._state())
        parts = path.strip("/").split("/")
        if len(parts) == 3 and parts[0] == "faults" and parts[2] in ("enable", "disable") and req.method == "POST":
            if not self._proxy.injector.set_enabled(parts[1], parts[2] == "enable"):
                return HttpResponse.json_response(404, {"error": {"code": "NOT_FOUND", "message": "unknown fault id"}})
            return HttpResponse.json_response(200, self._state())
        return HttpResponse.json_response(404, {"error": {"code": "NOT_FOUND", "message": "unknown control route"}})


# ---------------------------------------------------------------------------------------- CLI
def _hostport(value: str) -> tuple[str, int]:
    host, _, port = value.rpartition(":")
    if not host or not port.isdigit():
        raise argparse.ArgumentTypeError(f"expected HOST:PORT, got {value!r}")
    return host, int(port)


def load_profile(path: str | None) -> FaultProfile:
    if path:
        return FaultProfile.model_validate_json(Path(path).read_text(encoding="utf-8"))
    if os.environ.get("BUGCLONE_FAULT_PROFILE"):
        return FaultProfile.model_validate_json(os.environ["BUGCLONE_FAULT_PROFILE"])
    return FaultProfile()


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="bugclone-fault-proxy", description="BugClone fault injection proxy")
    p.add_argument("--mode", choices=["tcp", "http"], default="tcp")
    p.add_argument("--listen", type=_hostport, default=("127.0.0.1", 8666))
    p.add_argument("--upstream", required=True, help="tcp: HOST:PORT; http: base URL of the sandbox service")
    p.add_argument("--profile", help="FaultProfile JSON (bugclone.fault-profile.v1)")
    p.add_argument("--control", type=_hostport, help="Control API HOST:PORT (token: BUGCLONE_FAULT_ADMIN_TOKEN)")
    p.add_argument("--log-level", default="INFO")
    return p


async def _amain(args: argparse.Namespace) -> int:
    try:
        profile = load_profile(args.profile)
        proxy: TcpFaultProxy | HttpFaultProxy
        if args.mode == "tcp":
            up_host, up_port = _hostport(args.upstream)
            proxy = TcpFaultProxy(
                upstream_host=up_host,
                upstream_port=up_port,
                profile=profile,
                listen_host=args.listen[0],
                listen_port=args.listen[1],
            )
        else:
            proxy = HttpFaultProxy(
                upstream_url=args.upstream, profile=profile, listen_host=args.listen[0], listen_port=args.listen[1]
            )
    except (ValidationError, ValueError, OSError, argparse.ArgumentTypeError) as exc:
        logger.error("invalid fault proxy configuration: %s", type(exc).__name__)
        return 2
    await proxy.start()
    control = None
    if args.control:
        control = FaultControlServer(
            proxy, host=args.control[0], port=args.control[1], token=os.environ.get("BUGCLONE_FAULT_ADMIN_TOKEN")
        )
        await control.start()
    logger.info(
        "fault proxy mode=%s listening on %s:%s profile=%s",
        args.mode,
        args.listen[0],
        proxy.port,
        profile.fingerprint(),
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError, RuntimeError):
            loop.add_signal_handler(sig, stop.set)
    try:
        await stop.wait()
    finally:
        if control is not None:
            await control.stop()
        await proxy.stop()
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    logging.basicConfig(level=args.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        return asyncio.run(_amain(args))
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
