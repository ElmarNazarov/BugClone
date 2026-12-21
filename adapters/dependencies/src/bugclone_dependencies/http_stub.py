# SPDX-License-Identifier: Apache-2.0
"""HTTP virtualization server: ``python -m bugclone_dependencies.http_stub`` (FP-10, FT-08).

Modes:

* **stub** (default): answers only from the allowlisted :class:`~bugclone_dependencies.stubs.StubSet`.
  Unknown requests are denied with a typed ``STUB_NO_MATCH`` response and journaled as mismatches.
* **record**: forwards to one explicitly allowlisted upstream (ENABLE_DEPENDENCY_EGRESS approval is the
  orchestrator's job) and captures sanitized interactions that export as stub rules.

Admin API under ``/__bugclone`` (all but ``health`` need ``X-BugClone-Admin-Token``; it is disabled when
no token is configured): ``GET journal``, ``GET mismatches``, ``GET state``, ``POST reset``,
``PUT rules``, ``POST clock``, ``GET recording``.

Environment: ``BUGCLONE_STUB_RULES`` (StubSet JSON), ``BUGCLONE_STUB_RULES_FILE``,
``BUGCLONE_STUB_ADMIN_TOKEN``, ``BUGCLONE_STUB_HOST``, ``BUGCLONE_STUB_PORT``.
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
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from pydantic import Field, ValidationError

from bugclone_dependencies._httpserver import AbortConnection, H11Server, HttpRequest, HttpResponse
from bugclone_dependencies.egress import check_upstream
from bugclone_dependencies.recording import Recorder, RecordReport
from bugclone_dependencies.stubs import StubEngine, StubSet
from bugclone_domain.errors import PolicyDeniedError
from bugclone_domain.models.common import StrictModel

logger = logging.getLogger("bugclone_dependencies.http_stub")

ADMIN_PREFIX = "/__bugclone"
ADMIN_TOKEN_HEADER = "x-bugclone-admin-token"
HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "host",
        "content-length",
        "content-encoding",
    }
)


class RecordConfig(StrictModel):
    upstream: str
    egress_allowlist: list[str] = Field(min_length=1)
    timeout_s: float = Field(default=30.0, gt=0, le=300)
    verify_tls: bool = True


def _validation_messages(exc: ValidationError) -> list[str]:
    # Locations and messages only; never echo the submitted input values.
    return [f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}" for err in exc.errors(include_input=False)]


class StubServer:
    def __init__(
        self,
        stubset: StubSet | None = None,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        admin_token: str | None = None,
        record: RecordConfig | None = None,
        max_body_bytes: int = 10 * 1024 * 1024,
    ) -> None:
        self.engine = StubEngine(stubset or StubSet())
        self._admin_token = admin_token or None
        self._record = record
        self._origin: str | None = None
        self._recorder: Recorder | None = None
        self._client: httpx.AsyncClient | None = None
        self._record_lock = asyncio.Lock()
        if record is not None:
            self._origin = check_upstream(record.upstream, record.egress_allowlist)
            self._recorder = Recorder()
        self._server = H11Server(self._handle, host=host, port=port, max_body_bytes=max_body_bytes)

    # ------------------------------------------------------------------ lifecycle
    @property
    def mode(self) -> str:
        return "record" if self._record is not None else "stub"

    @property
    def port(self) -> int:
        return self._server.port

    @property
    def url(self) -> str:
        return self._server.url

    @property
    def recorder(self) -> Recorder | None:
        return self._recorder

    async def start(self) -> None:
        if self._record is not None and self._origin is not None:
            self._client = httpx.AsyncClient(
                base_url=self._origin,
                trust_env=False,
                follow_redirects=False,
                timeout=self._record.timeout_s,
                verify=self._record.verify_tls,
            )
        await self._server.start()

    async def stop(self) -> None:
        await self._server.close()
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def serve_forever(self) -> None:
        await self._server.serve_forever()

    async def __aenter__(self) -> StubServer:
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.stop()

    def export_recording(self) -> tuple[StubSet, RecordReport]:
        if self._recorder is None:
            raise PolicyDeniedError("the stub server is not in record mode")
        return self._recorder.export(dependency_id=self.engine.stubset.dependency_id)

    # ------------------------------------------------------------------ request handling
    async def _handle(self, req: HttpRequest) -> HttpResponse | AbortConnection:
        if req.path == ADMIN_PREFIX or req.path.startswith(ADMIN_PREFIX + "/"):
            return await self._admin(req)
        if self._record is not None:
            return await self._forward_and_record(req)
        decision = await self.engine.decide(req)
        if decision.delay_ms:
            await asyncio.sleep(decision.delay_ms / 1000)
        if decision.abort is not None:
            return decision.abort
        assert decision.response is not None
        return decision.response

    async def _forward_and_record(self, req: HttpRequest) -> HttpResponse:
        assert self._client is not None and self._recorder is not None
        headers = [(k, v) for k, v in req.headers if k not in HOP_BY_HOP]
        started = time.monotonic()
        try:
            upstream = await self._client.request(
                req.method,
                req.target if req.target.startswith("/") else req.path,
                headers=headers,
                content=req.body or None,
            )
        except httpx.HTTPError as exc:
            return HttpResponse.json_response(
                502, {"error": {"code": "UPSTREAM_UNAVAILABLE", "message": type(exc).__name__}}
            )
        duration_ms = int((time.monotonic() - started) * 1000)
        body = upstream.content
        resp_headers = [(k.lower(), v) for k, v in upstream.headers.multi_items() if k.lower() not in HOP_BY_HOP]
        async with self._record_lock:
            self._recorder.capture(
                req,
                status=upstream.status_code,
                response_headers=resp_headers,
                response_body=body,
                duration_ms=duration_ms,
            )
        return HttpResponse(status=upstream.status_code, headers=resp_headers, body=body)

    # ------------------------------------------------------------------ admin API
    def _authorized(self, req: HttpRequest) -> bool:
        token = req.header(ADMIN_TOKEN_HEADER)
        return bool(self._admin_token and token and hmac.compare_digest(token, self._admin_token))

    async def _admin(self, req: HttpRequest) -> HttpResponse:
        sub = req.path[len(ADMIN_PREFIX) :].strip("/")
        if sub == "health" and req.method == "GET":
            return HttpResponse.json_response(
                200,
                {
                    "status": "ok",
                    "mode": self.mode,
                    "rules": len(self.engine.stubset.rules),
                    "fingerprint": self.engine.stubset.fingerprint(),
                },
            )
        if self._admin_token is None:
            return HttpResponse.json_response(
                403, {"error": {"code": "ADMIN_DISABLED", "message": "admin API disabled (no admin token configured)"}}
            )
        if not self._authorized(req):
            return HttpResponse.json_response(403, {"error": {"code": "FORBIDDEN", "message": "invalid admin token"}})
        route = (req.method, sub)
        if route == ("GET", "journal"):
            since = int(req.query_dict().get("since", "0") or 0)
            entries = [e.model_dump(mode="json") for e in self.engine.journal if e.seq > since]
            return HttpResponse.json_response(200, {"entries": entries})
        if route == ("GET", "mismatches"):
            return HttpResponse.json_response(
                200, {"mismatches": [m.model_dump(mode="json") for m in self.engine.mismatches]}
            )
        if route == ("GET", "state"):
            return HttpResponse.json_response(
                200,
                {
                    "states": self.engine.states(),
                    "hits": self.engine.hits(),
                    "unused_rules": self.engine.unused_rules(),
                    "clock": self.engine.clock.now().isoformat(),
                    "clock_mode": self.engine.clock.mode,
                },
            )
        if route == ("POST", "reset"):
            await self.engine.reset()
            return HttpResponse.json_response(200, {"status": "reset"})
        if route == ("PUT", "rules"):
            try:
                stubset = StubSet.model_validate(req.json())
            except ValidationError as exc:
                return HttpResponse.json_response(
                    422, {"error": {"code": "VALIDATION_FAILED", "messages": _validation_messages(exc)}}
                )
            await self.engine.replace(stubset)
            return HttpResponse.json_response(200, {"rules": len(stubset.rules), "fingerprint": stubset.fingerprint()})
        if route == ("POST", "clock"):
            return self._admin_clock(req.json())
        if route == ("GET", "recording"):
            if self._recorder is None:
                return HttpResponse.json_response(
                    409, {"error": {"code": "NOT_RECORDING", "message": "not in record mode"}}
                )
            async with self._record_lock:
                stubset, report = self.export_recording()
            return HttpResponse.json_response(
                200, {"stubset": stubset.model_dump(mode="json"), "report": report.model_dump(mode="json")}
            )
        return HttpResponse.json_response(404, {"error": {"code": "NOT_FOUND", "message": "unknown admin route"}})

    def _admin_clock(self, payload: Any) -> HttpResponse:
        if not isinstance(payload, dict):
            return HttpResponse.json_response(
                422, {"error": {"code": "VALIDATION_FAILED", "message": "JSON object required"}}
            )
        try:
            if "advance_ms" in payload:
                now = self.engine.clock.advance(int(payload["advance_ms"]))
            elif "set" in payload:
                now = self.engine.clock.set(datetime.fromisoformat(str(payload["set"]).replace("Z", "+00:00")))
            else:
                raise ValueError("expected 'advance_ms' or 'set'")
        except (ValueError, TypeError) as exc:
            return HttpResponse.json_response(422, {"error": {"code": "VALIDATION_FAILED", "message": str(exc)}})
        return HttpResponse.json_response(200, {"clock": now.isoformat()})


# ---------------------------------------------------------------------------------------- CLI
def load_stubset(*, rules_path: str | None, env: dict[str, str] | None = None) -> StubSet:
    environ = env if env is not None else dict(os.environ)
    if rules_path:
        return StubSet.model_validate_json(Path(rules_path).read_text(encoding="utf-8"))
    if environ.get("BUGCLONE_STUB_RULES_FILE"):
        return StubSet.model_validate_json(Path(environ["BUGCLONE_STUB_RULES_FILE"]).read_text(encoding="utf-8"))
    if environ.get("BUGCLONE_STUB_RULES"):
        return StubSet.model_validate_json(environ["BUGCLONE_STUB_RULES"])
    return StubSet()


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="bugclone-http-stub", description="BugClone HTTP virtualization server")
    p.add_argument("--rules", help="Path to a StubSet JSON file (bugclone.http-stubs.v1)")
    p.add_argument("--host", default=os.environ.get("BUGCLONE_STUB_HOST", "127.0.0.1"))
    p.add_argument("--port", type=int, default=int(os.environ.get("BUGCLONE_STUB_PORT", "8080")))
    p.add_argument("--record-upstream", help="Record mode: allowlisted upstream base URL")
    p.add_argument("--egress-allow", action="append", default=[], help="Allowlisted upstream host[:port]")
    p.add_argument("--record-out", help="Record mode: write the sanitized StubSet here on shutdown")
    p.add_argument("--log-level", default="INFO")
    return p


async def _amain(args: argparse.Namespace) -> int:
    try:
        stubset = load_stubset(rules_path=args.rules)
    except (ValidationError, OSError, ValueError) as exc:
        detail = "; ".join(_validation_messages(exc)) if isinstance(exc, ValidationError) else type(exc).__name__
        logger.error("invalid stub rules: %s", detail)
        return 2
    record = None
    if args.record_upstream:
        if not args.egress_allow:
            logger.error("record mode requires at least one --egress-allow entry (default deny)")
            return 3
        record = RecordConfig(upstream=args.record_upstream, egress_allowlist=args.egress_allow)
    try:
        server = StubServer(
            stubset,
            host=args.host,
            port=args.port,
            admin_token=os.environ.get("BUGCLONE_STUB_ADMIN_TOKEN"),
            record=record,
        )
    except PolicyDeniedError as exc:
        logger.error("record upstream denied: %s (%s)", exc.message, exc.details.get("reason"))
        return 3
    await server.start()
    logger.info(
        "http stub listening on %s:%s mode=%s rules=%d fingerprint=%s",
        args.host,
        server.port,
        server.mode,
        len(stubset.rules),
        stubset.fingerprint(),
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError, RuntimeError):
            loop.add_signal_handler(sig, stop.set)
    try:
        await stop.wait()
    finally:
        if record is not None and args.record_out:
            exported, report = server.export_recording()
            await asyncio.to_thread(
                Path(args.record_out).write_text, exported.model_dump_json(indent=2), encoding="utf-8"
            )
            logger.info("recorded %d interactions into %d rules", report.interactions, report.rules)
        await server.stop()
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
