# SPDX-License-Identifier: Apache-2.0
"""Streamable HTTP transport (``/mcp``) with bearer authentication, Origin/Host checks and limits (ADR 0009).

Request pipeline (outermost first):

1. Route: only ``/mcp``; ``/healthz`` (liveness, no data) and, when an OIDC issuer and a public URL are
   configured, ``/.well-known/oauth-protected-resource[/mcp]`` (RFC 9728) are served without auth.
2. Host and Origin validation (DNS-rebinding protection) **before** authentication: unknown ``Host`` -> 421,
   foreign ``Origin`` (including ``null``) -> 403. Requests without ``Origin`` (non-browser clients) pass.
3. Per-client failed-authentication throttling -> 429 with ``Retry-After``.
4. Bearer token required; shape-checked, then resolved through ``GET /api/v1/me`` (short positive cache keyed by
   the token's SHA-256). Invalid/expired/revoked -> 401 with ``WWW-Authenticate``; API unreachable -> 503. The
   bootstrap admin token is refused unless the MCP client itself is on loopback (the API sees the MCP server's
   address, so this check must happen here).
5. The SDK session manager (body-size limit -> 413, session limit, sessions bound to the authenticated
   principal, its own Host/Origin/Content-Type checks). Tool calls use the caller's own token.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import re
import time
from collections import OrderedDict, deque
from collections.abc import AsyncIterator
from typing import Any

import anyio
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from starlette.authentication import AuthCredentials
from starlette.types import ASGIApp, Receive, Scope, Send

from bugclone_domain.enums import ErrorCode
from bugclone_domain.models.api import MeOut
from bugclone_mcp.backend import Backend, Caller
from bugclone_mcp.config import HttpSettings, is_loopback_host, normalize_origin
from bugclone_mcp.errors import ToolError
from bugclone_mcp.server import build_server
from bugclone_sdk.errors import ConnectionFailed, Forbidden, ServerUnavailable, Unauthenticated

logger = logging.getLogger("bugclone_mcp.http")

_TOKEN_RE = re.compile(r"^(bct_[A-Za-z0-9_\-]{16,200}|[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]*)$")
_MAX_TOKEN_CHARS = 8192
_CACHE_SIZE = 1024
_LOOPBACK_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "::1"})


class BugCloneUser(AuthenticatedUser):
    """Authenticated MCP HTTP caller. The SDK binds each session to (client_id, issuer, subject)."""

    def __init__(self, access_token: AccessToken, identity: MeOut) -> None:
        super().__init__(access_token)
        self.principal = identity


def http_caller(server: Server[Any, Any]) -> Caller:
    """Caller of the current HTTP request (each tool call uses the token of the request that carries it)."""
    request = server.request_context.request
    scope = getattr(request, "scope", None)
    user = scope.get("user") if isinstance(scope, dict) else None
    if not isinstance(user, BugCloneUser):
        raise ToolError(ErrorCode.UNAUTHENTICATED, "request is not authenticated")
    return Caller(
        token=user.access_token.token,
        transport="streamable-http",
        principal_id=user.principal.id,
        scopes=frozenset(scope_name.value for scope_name in user.principal.token_scopes),
    )


def _valid_port(port: str) -> bool:
    return 0 < len(port) <= 5 and port.isascii() and port.isdigit() and 0 < int(port) <= 65535


def _host_parts(host_header: str) -> tuple[str, str | None] | None:
    """Split a ``Host`` header into ``(name, port)``; ``None`` when it is not a well-formed ``host[:port]``.

    IPv6 literals must be bracketed (``[::1]:7462``) and a port must be a decimal number in 1..65535, so
    garbage such as ``localhost:``, ``127.0.0.1:x`` or ``[::1]junk`` is refused before any allow-list check.
    """
    value = host_header.strip().lower()
    port: str | None
    if value.startswith("["):
        end = value.find("]")
        if end == -1:
            return None
        name, rest = value[1:end], value[end + 1 :]
        if rest and not rest.startswith(":"):
            return None
        port = rest[1:] if rest else None
    elif value.count(":") > 1:
        return None  # an unbracketed IPv6 literal is not a valid Host header
    elif ":" in value:
        name, port = value.split(":", 1)
    else:
        name, port = value, None
    if not name or (port is not None and not _valid_port(port)):
        return None
    return name, port


class OriginHostGuard:
    """``Host`` and ``Origin`` allow-lists (DNS-rebinding protection).

    * A loopback name (``localhost``, ``127.0.0.1``, ``[::1]``) is accepted on **any** valid port (documented
      rule: a published or port-mapped loopback port works without configuration; a DNS-rebinding attacker
      cannot make a browser send a loopback ``Host``).
    * Every other ``Host`` must equal an allowed value exactly, port included: the server's own bind address,
      ``BUGCLONE_PUBLIC_URL`` (with and without its port) and ``BUGCLONE_MCP_ALLOWED_HOSTS`` entries. A listed
      ``mcp:7462`` does not admit ``mcp:7463``.
    * ``Origin`` values are always matched exactly (scheme, host and port), loopback included.
    """

    def __init__(self, settings: HttpSettings) -> None:
        self.origins = settings.effective_allowed_origins()
        self.hosts = settings.effective_allowed_hosts()

    def host_ok(self, host_header: str | None) -> bool:
        if not host_header:
            return False
        parts = _host_parts(host_header)
        if parts is None:
            return False
        name, _port = parts
        if name in _LOOPBACK_HOSTNAMES:
            return True
        return host_header.strip().lower() in self.hosts

    def origin_ok(self, origin: str | None) -> bool:
        if origin is None:
            return True
        try:
            return normalize_origin(origin) in self.origins
        except Exception:
            return False


class FailureLimiter:
    """Sliding-window counter of failed authentications per client address."""

    def __init__(self, burst: int, window: float) -> None:
        self.burst = burst
        self.window = window
        self._events: dict[str, deque[float]] = {}

    def _prune(self, key: str, now: float) -> deque[float]:
        events = self._events.setdefault(key, deque())
        while events and events[0] <= now - self.window:
            events.popleft()
        return events

    def blocked_for(self, key: str) -> float:
        now = time.monotonic()
        events = self._prune(key, now)
        if len(events) >= self.burst:
            return max(1.0, events[0] + self.window - now)
        return 0.0

    def record(self, key: str) -> None:
        now = time.monotonic()
        self._prune(key, now).append(now)
        if len(self._events) > 10_000:
            for stale in [k for k, v in self._events.items() if not v][:5000]:
                self._events.pop(stale, None)


class TokenVerifier:
    """Resolves bearer tokens through the API with a short positive cache (revocation lag <= TTL)."""

    def __init__(self, backend: Backend, ttl: float) -> None:
        self.backend = backend
        self.ttl = ttl
        self._cache: OrderedDict[str, tuple[MeOut, float]] = OrderedDict()
        self._lock = anyio.Lock()

    async def verify(self, token: str) -> MeOut:
        key = hashlib.sha256(token.encode("utf-8")).hexdigest()
        now = time.monotonic()
        cached = self._cache.get(key)
        if cached is not None and cached[1] > now:
            self._cache.move_to_end(key)
            return cached[0]
        identity = await self.backend.whoami(token)
        async with self._lock:
            self._cache[key] = (identity, now + self.ttl)
            self._cache.move_to_end(key)
            while len(self._cache) > _CACHE_SIZE:
                self._cache.popitem(last=False)
        return identity


async def _send_json(
    send: Send, status: int, body: dict[str, Any], headers: list[tuple[bytes, bytes]] | None = None
) -> None:
    payload = json.dumps(body, separators=(",", ":")).encode("utf-8")
    all_headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(payload)).encode()),
        (b"cache-control", b"no-store"),
        (b"x-content-type-options", b"nosniff"),
        *(headers or []),
    ]
    await send({"type": "http.response.start", "status": status, "headers": all_headers})
    await send({"type": "http.response.body", "body": payload})


def _error_body(code: ErrorCode, message: str) -> dict[str, Any]:
    return {"error": {"code": code.value, "message": message}}


async def _drain(receive: Receive) -> None:
    """Consume (and discard) at most a small request body before answering an early rejection."""
    received = 0
    while received < 64 * 1024:
        message = await receive()
        if message.get("type") != "http.request":
            return
        received += len(message.get("body", b""))
        if not message.get("more_body"):
            return


class McpHttpApp:
    """ASGI application serving the MCP endpoint."""

    def __init__(self, backend: Backend, settings: HttpSettings) -> None:
        self.backend = backend
        self.settings = settings
        self.guard = OriginHostGuard(settings)
        self.limiter = FailureLimiter(settings.auth_failure_burst, settings.auth_failure_window_seconds)
        self.verifier = TokenVerifier(backend, settings.auth_cache_seconds)
        self.server = build_server(backend, http_caller)
        self.manager = StreamableHTTPSessionManager(
            app=self.server,
            json_response=settings.json_response,
            stateless=settings.stateless,
            security_settings=TransportSecuritySettings(
                enable_dns_rebinding_protection=True,
                allowed_hosts=sorted({*(f"{h}:*" for h in ("127.0.0.1", "localhost", "[::1]")), *self.guard.hosts}),
                allowed_origins=sorted(self.guard.origins),
            ),
            session_idle_timeout=settings.session_idle_seconds,
            max_request_body_size=settings.max_body_bytes,
            max_sessions=settings.max_sessions,
        )
        self.resource_metadata_paths = (
            {"/.well-known/oauth-protected-resource", f"/.well-known/oauth-protected-resource{settings.path}"}
            if settings.public_url and settings.authorization_servers
            else set()
        )

    # ---------------------------------------------------------------------------------- lifecycle
    @contextlib.asynccontextmanager
    async def lifespan(self) -> AsyncIterator[None]:
        async with self.manager.run():
            try:
                yield
            finally:
                with anyio.CancelScope(shield=True):
                    await self.backend.aclose()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self._lifespan(receive, send)
            return
        if scope["type"] != "http":
            return
        path = scope.get("path", "")
        if path in (self.settings.path, self.settings.path + "/"):
            await self._mcp(scope, receive, send)
        elif path == "/healthz" and scope.get("method") == "GET":
            await _send_json(send, 200, {"status": "ok"})
        elif path in self.resource_metadata_paths and scope.get("method") == "GET":
            await _send_json(
                send,
                200,
                {
                    "resource": self.settings.resource_url(),
                    "authorization_servers": list(self.settings.authorization_servers),
                    "bearer_methods_supported": ["header"],
                    "resource_name": "BugClone MCP",
                },
            )
        else:
            await _drain(receive)
            await _send_json(send, 404, _error_body(ErrorCode.NOT_FOUND, "not found"))

    async def _lifespan(self, receive: Receive, send: Send) -> None:
        message = await receive()
        if message["type"] != "lifespan.startup":
            return
        stack = contextlib.AsyncExitStack()
        try:
            await stack.enter_async_context(self.lifespan())
        except Exception:
            logger.exception("MCP HTTP startup failed")
            await send({"type": "lifespan.startup.failed", "message": "startup failed"})
            return
        await send({"type": "lifespan.startup.complete"})
        message = await receive()
        try:
            await stack.aclose()
        finally:
            if message["type"] == "lifespan.shutdown":
                await send({"type": "lifespan.shutdown.complete"})

    # ---------------------------------------------------------------------------------- /mcp
    def _www_authenticate(self, error: str | None = None) -> list[tuple[bytes, bytes]]:
        parts = ['Bearer realm="bugclone"']
        if error:
            parts.append(f'error="{error}"')
        if self.resource_metadata_paths and self.settings.public_url:
            meta = self.settings.public_url.rstrip("/") + "/.well-known/oauth-protected-resource" + self.settings.path
            parts.append(f'resource_metadata="{meta}"')
        return [(b"www-authenticate", ", ".join(parts).encode())]

    async def _reject(
        self, receive: Receive, send: Send, status: int, code: ErrorCode, message: str, extra: list[tuple[bytes, bytes]]
    ) -> None:
        await _drain(receive)
        await _send_json(send, status, _error_body(code, message), extra)

    async def _mcp(self, scope: Scope, receive: Receive, send: Send) -> None:
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        if not self.guard.host_ok(headers.get("host")):
            await self._reject(receive, send, 421, ErrorCode.FORBIDDEN, "invalid Host header", [])
            return
        if not self.guard.origin_ok(headers.get("origin")):
            await self._reject(receive, send, 403, ErrorCode.FORBIDDEN, "origin not allowed", [])
            return
        client = scope.get("client")
        client_host = client[0] if client else "unknown"
        wait = self.limiter.blocked_for(client_host)
        if wait > 0:
            await self._reject(
                receive,
                send,
                429,
                ErrorCode.QUOTA_EXCEEDED,
                "too many failed authentication attempts",
                [(b"retry-after", str(int(wait + 0.999)).encode())],
            )
            return
        auth = headers.get("authorization", "")
        scheme, _, token = auth.partition(" ")
        token = token.strip()
        if scheme.lower() != "bearer" or not token:
            await self._reject(
                receive, send, 401, ErrorCode.UNAUTHENTICATED, "bearer token required", self._www_authenticate()
            )
            return
        if len(token) > _MAX_TOKEN_CHARS or not _TOKEN_RE.match(token):
            self.limiter.record(client_host)
            await self._reject(
                receive,
                send,
                401,
                ErrorCode.UNAUTHENTICATED,
                "invalid token",
                self._www_authenticate("invalid_token"),
            )
            return
        try:
            identity = await self.verifier.verify(token)
        except Unauthenticated:
            self.limiter.record(client_host)
            await self._reject(
                receive,
                send,
                401,
                ErrorCode.UNAUTHENTICATED,
                "invalid, expired or revoked token",
                self._www_authenticate("invalid_token"),
            )
            return
        except Forbidden:
            self.limiter.record(client_host)
            await self._reject(receive, send, 403, ErrorCode.FORBIDDEN, "the BugClone API refused this token", [])
            return
        except (ConnectionFailed, ServerUnavailable):
            await self._reject(receive, send, 503, ErrorCode.BACKEND_UNAVAILABLE, "the BugClone API is unavailable", [])
            return
        except Exception:
            logger.exception("token verification failed unexpectedly")
            await self._reject(receive, send, 502, ErrorCode.BACKEND_UNAVAILABLE, "token verification failed", [])
            return
        if identity.disabled:
            await self._reject(
                receive, send, 401, ErrorCode.UNAUTHENTICATED, "principal disabled", self._www_authenticate()
            )
            return
        if identity.is_bootstrap_admin and not is_loopback_host(client_host):
            await self._reject(
                receive,
                send,
                403,
                ErrorCode.FORBIDDEN,
                "the bootstrap token is accepted only from loopback clients; use a scoped token",
                [],
            )
            return
        access = AccessToken(
            token=token,
            client_id=identity.id,
            scopes=[scope_name.value for scope_name in identity.token_scopes],
            subject=identity.subject,
            claims={"iss": "bugclone", "auth_method": identity.auth_method},
        )
        scope["user"] = BugCloneUser(access, identity)
        scope["auth"] = AuthCredentials([scope_name.value for scope_name in identity.token_scopes])
        await self.manager.handle_request(scope, receive, send)


def build_http_app(backend: Backend, settings: HttpSettings) -> ASGIApp:
    return McpHttpApp(backend, settings)


async def serve_http(backend: Backend, settings: HttpSettings, log_level: str = "info") -> None:
    """Run the Streamable HTTP server with uvicorn (loopback by default; TLS optional)."""
    import uvicorn

    if not settings.loopback_only:
        logger.warning(
            "MCP HTTP is bound to %s: expose it remotely only behind TLS (Caddy) with scoped tokens", settings.host
        )
    app = McpHttpApp(backend, settings)
    config = uvicorn.Config(
        app,
        host=settings.host,
        port=settings.port,
        log_level=log_level.lower(),
        lifespan="on",
        proxy_headers=False,
        server_header=False,
        ssl_certfile=settings.tls_certfile,
        ssl_keyfile=settings.tls_keyfile,
        timeout_graceful_shutdown=5,
        log_config=None,
    )
    await uvicorn.Server(config).serve()
