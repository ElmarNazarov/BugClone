# SPDX-License-Identifier: Apache-2.0
"""Pure-ASGI middleware: request ids, security headers, metrics, body limits and Idempotency-Key.

Pure ASGI (no ``BaseHTTPMiddleware``) keeps streaming responses (SSE, downloads) and uploads streaming.
"""

from __future__ import annotations

import hashlib
import logging
import time
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError as SAIntegrityError
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from bugclone_api.context import normalize_request_id, reset_request_id, set_request_id
from bugclone_api.db.models import IdempotencyRecord
from bugclone_api.services._common import utcnow
from bugclone_api.state import AppState
from bugclone_domain.enums import ErrorCode
from bugclone_domain.errors import ErrorBody, ErrorEnvelope
from bugclone_domain.ids import new_id

logger = logging.getLogger("bugclone_api")

API_PREFIX = "/api/v1"
DOCS_PATHS = ("/docs", "/redoc", "/openapi.json")
API_CSP = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
DOCS_CSP = (
    "default-src 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; img-src 'self' data: https://fastapi.tiangolo.com; "
    "frame-ancestors 'none'"
)
IDEMPOTENT_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
MAX_IDEMPOTENT_RESPONSE_BYTES = 1024 * 1024
STORED_RESPONSE_HEADERS = frozenset({"content-type", "location", "etag", "retry-after"})


def route_template(scope: Scope) -> str:
    """Matched route template incl. router prefix (bounded metric label), ``unmatched`` otherwise."""
    context = (scope.get("fastapi") or {}).get("effective_route_context")
    path = getattr(context, "path", None)
    if isinstance(path, str) and path:
        return path
    route = scope.get("route")
    path = getattr(route, "path", None)
    return path if isinstance(path, str) and path else "unmatched"


def _header(scope: Scope, name: bytes) -> str | None:
    for key, value in scope.get("headers", []):
        if key.lower() == name:
            return value.decode("latin-1")
    return None


def error_payload(
    code: ErrorCode, message: str, request_id: str | None, details: dict[str, Any] | None = None
) -> bytes:
    envelope = ErrorEnvelope(error=ErrorBody(code=code, message=message, request_id=request_id, details=details or {}))
    return envelope.model_dump_json().encode("utf-8")


async def send_error(
    send: Send,
    status: int,
    code: ErrorCode,
    message: str,
    request_id: str | None,
    details: dict[str, Any] | None = None,
    extra_headers: list[tuple[bytes, bytes]] | None = None,
) -> None:
    body = error_payload(code, message, request_id, details)
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
    headers.extend(extra_headers or [])
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


class RequestContextMiddleware:
    """Outermost layer: X-Request-ID, security headers, request metrics and a last-resort 500 envelope."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = normalize_request_id(_header(scope, b"x-request-id"))
        scope.setdefault("state", {})["request_id"] = request_id
        token = set_request_id(request_id)
        started = time.perf_counter()
        status_holder = {"status": 500, "started": False}
        path: str = scope.get("path", "")
        is_docs = path.startswith(DOCS_PATHS)

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                status_holder["status"] = message["status"]
                status_holder["started"] = True
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() != b"x-request-id"]
                existing = {k.lower() for k, _ in headers}
                headers.append((b"x-request-id", request_id.encode("ascii")))
                defaults = [
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-frame-options", b"DENY"),
                    (b"referrer-policy", b"no-referrer"),
                    (b"cross-origin-opener-policy", b"same-origin"),
                    (b"cross-origin-resource-policy", b"same-site"),
                    (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
                    (b"content-security-policy", (DOCS_CSP if is_docs else API_CSP).encode("ascii")),
                ]
                if not is_docs:
                    defaults.append((b"cache-control", b"no-store"))
                headers.extend((k, v) for k, v in defaults if k not in existing)
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception as exc:
            logger.error("unhandled error request_id=%s type=%s", request_id, type(exc).__name__)
            if status_holder["started"]:
                raise  # the response is already on the wire: let the server abort the connection
            await send_error(send_wrapper, 500, ErrorCode.INTERNAL, "internal server error", request_id)
        finally:
            reset_request_id(token)
            app_state: AppState | None = getattr(getattr(scope.get("app"), "state", None), "bugclone", None)
            if app_state is not None:
                app_state.metrics.observe_request(
                    scope.get("method", "GET"),
                    route_template(scope),
                    int(status_holder["status"]),
                    time.perf_counter() - started,
                )


class BodyLimitMiddleware:
    """Reject oversized non-multipart bodies (multipart uploads are limited while streaming)."""

    def __init__(self, app: ASGIApp, *, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("method") in ("GET", "HEAD", "OPTIONS"):
            await self.app(scope, receive, send)
            return
        content_type = (_header(scope, b"content-type") or "").lower()
        if content_type.startswith("multipart/"):
            await self.app(scope, receive, send)
            return
        request_id = scope.get("state", {}).get("request_id")
        declared = _header(scope, b"content-length")
        if declared is not None and declared.isdigit() and int(declared) > self.max_bytes:
            await send_error(
                send, 413, ErrorCode.PAYLOAD_TOO_LARGE, "request body too large", request_id, {"limit": self.max_bytes}
            )
            return
        received = 0
        response_started = False

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    raise _BodyTooLarge()
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except _BodyTooLarge:
            if not response_started:
                await send_error(
                    send,
                    413,
                    ErrorCode.PAYLOAD_TOO_LARGE,
                    "request body too large",
                    request_id,
                    {"limit": self.max_bytes},
                )


class _BodyTooLarge(Exception):
    pass


class IdempotencyMiddleware:
    """``Idempotency-Key`` for mutations: the first 2xx response is stored and replayed for retries.

    Keys are scoped to the caller's credential (hash of the Authorization header). Reusing a key with a
    different request yields ``409 IDEMPOTENCY_CONFLICT``; a retry while the first request is still in
    progress yields ``409 CONFLICT``. Non-2xx responses are not stored (the work was rolled back).
    The end of the response is sent only after the key is settled, so a client that has the whole
    response can retry at once without a false ``409 CONFLICT``.
    """

    def __init__(self, app: ASGIApp, *, max_body_bytes: int) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope.get("method") not in IDEMPOTENT_METHODS
            or not scope.get("path", "").startswith(API_PREFIX)
        ):
            await self.app(scope, receive, send)
            return
        key = _header(scope, b"idempotency-key")
        authorization = _header(scope, b"authorization")
        content_type = (_header(scope, b"content-type") or "").lower()
        if not key or not authorization or content_type.startswith("multipart/"):
            await self.app(scope, receive, send)
            return
        request_id = scope.get("state", {}).get("request_id")
        if len(key) > 200 or not key.isprintable():
            await send_error(send, 400, ErrorCode.INVALID_REQUEST, "invalid Idempotency-Key header", request_id)
            return
        app_state: AppState = scope["app"].state.bugclone
        try:
            await app_state.ensure_ready()
        except Exception:
            await self.app(scope, receive, send)
            return

        body = bytearray()
        more = True
        while more:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body.extend(message.get("body", b""))
            more = message.get("more_body", False)
            if len(body) > self.max_body_bytes:
                await send_error(send, 413, ErrorCode.PAYLOAD_TOO_LARGE, "request body too large", request_id)
                return
        scope_key = hashlib.sha256(authorization.encode("utf-8")).hexdigest()
        query = scope.get("query_string", b"")
        request_hash = hashlib.sha256(
            b"\n".join([scope["method"].encode(), scope["path"].encode(), query, bytes(body)])
        ).hexdigest()

        record_id = await self._reserve(app_state, scope_key, key, scope, request_hash, send, request_id)
        if record_id is None:
            return

        replayed = False

        async def replay_receive() -> Message:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        captured: dict[str, Any] = {"status": None, "headers": [], "body": bytearray(), "overflow": False}
        final_message: Message | None = None

        async def capture_send(message: Message) -> None:
            nonlocal final_message
            if message["type"] == "http.response.start":
                captured["status"] = message["status"]
                captured["headers"] = list(message.get("headers", []))
            elif message["type"] == "http.response.body":
                if len(captured["body"]) + len(message.get("body", b"")) > MAX_IDEMPOTENT_RESPONSE_BYTES:
                    captured["overflow"] = True
                else:
                    captured["body"].extend(message.get("body", b""))
                if not message.get("more_body", False):
                    final_message = message
                    return
            await send(message)

        try:
            await self.app(scope, replay_receive, capture_send)
        except BaseException:
            await self._release(app_state, record_id)
            raise
        try:
            await self._settle(app_state, record_id, captured)
        finally:
            if final_message is not None:
                await send(final_message)

    async def _settle(self, app_state: AppState, record_id: str, captured: dict[str, Any]) -> None:
        """Store a 2xx response for replay, or free the key so that the request can be retried."""
        status = captured["status"]
        if status is not None and 200 <= status < 300 and not captured["overflow"]:
            headers = {
                k.decode("latin-1").lower(): v.decode("latin-1")
                for k, v in captured["headers"]
                if k.decode("latin-1").lower() in STORED_RESPONSE_HEADERS
            }
            async with app_state.db.transaction() as session:
                await session.execute(
                    update(IdempotencyRecord)
                    .where(IdempotencyRecord.id == record_id)
                    .values(
                        state="COMPLETED",
                        response_status=status,
                        response_headers=headers,
                        response_body=bytes(captured["body"]),
                    )
                )
        else:
            await self._release(app_state, record_id)

    async def _reserve(
        self,
        app_state: AppState,
        scope_key: str,
        key: str,
        scope: Scope,
        request_hash: str,
        send: Send,
        request_id: str | None,
    ) -> str | None:
        ttl = timedelta(hours=app_state.settings.idempotency_ttl_hours)
        for _ in range(3):
            now = utcnow()
            record_id = new_id()
            try:
                async with app_state.db.transaction() as session:
                    session.add(
                        IdempotencyRecord(
                            id=record_id,
                            scope_key=scope_key,
                            idem_key=key,
                            method=scope["method"],
                            path=scope["path"][:500],
                            request_hash=request_hash,
                            state="IN_PROGRESS",
                            expires_at=now + ttl,
                        )
                    )
                return record_id
            except SAIntegrityError:
                pass
            async with app_state.db.session() as session:
                row = (
                    await session.execute(
                        select(
                            IdempotencyRecord.id,
                            IdempotencyRecord.expires_at,
                            IdempotencyRecord.request_hash,
                            IdempotencyRecord.state,
                            IdempotencyRecord.response_status,
                            IdempotencyRecord.response_headers,
                            IdempotencyRecord.response_body,
                        ).where(IdempotencyRecord.scope_key == scope_key, IdempotencyRecord.idem_key == key)
                    )
                ).one_or_none()
            if row is None:
                continue
            existing_id, expires_at, stored_hash, state, stored_status, stored_headers, stored_body = row
            if expires_at <= now:
                async with app_state.db.transaction() as session:
                    await session.execute(delete(IdempotencyRecord).where(IdempotencyRecord.id == existing_id))
                continue
            if stored_hash != request_hash:
                await send_error(
                    send,
                    409,
                    ErrorCode.IDEMPOTENCY_CONFLICT,
                    "Idempotency-Key was already used for a different request",
                    request_id,
                )
                return None
            if state != "COMPLETED" or stored_status is None:
                await send_error(
                    send, 409, ErrorCode.CONFLICT, "a request with this Idempotency-Key is in progress", request_id
                )
                return None
            body = stored_body or b""
            headers = [(k.encode("latin-1"), v.encode("latin-1")) for k, v in (stored_headers or {}).items()]
            headers.append((b"content-length", str(len(body)).encode()))
            headers.append((b"idempotent-replayed", b"true"))
            await send({"type": "http.response.start", "status": stored_status, "headers": headers})
            await send({"type": "http.response.body", "body": body})
            return None
        await send_error(send, 409, ErrorCode.CONFLICT, "could not reserve Idempotency-Key", request_id)
        return None

    async def _release(self, app_state: AppState, record_id: str) -> None:
        try:
            async with app_state.db.transaction() as session:
                await session.execute(delete(IdempotencyRecord).where(IdempotencyRecord.id == record_id))
        except Exception as exc:  # the record expires by TTL if the delete fails
            logger.warning("could not release idempotency record: %s", type(exc).__name__)
