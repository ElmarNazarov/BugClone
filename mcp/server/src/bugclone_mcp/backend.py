# SPDX-License-Identifier: Apache-2.0
"""The REST bridge: one pooled HTTP connection set, one ``BugCloneClient`` per caller credential.

The MCP server holds no data and no authority of its own (§10.4, ADR 0009). Every tool call is a thin
call to the REST API through :class:`bugclone_sdk.BugCloneClient` with the **caller's** token:

* stdio: the local user's token (``BUGCLONE_TOKEN`` or ``{BUGCLONE_HOME}/token``);
* Streamable HTTP: the bearer token of the HTTP request that carries the tool call.

So the API's authorization (scopes, project roles, approvals, non-disclosure 404s, rate limits) applies
unchanged, and CLI/UI/MCP rights are identical (stage 13 exit gate).
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Literal

import anyio
import httpx

from bugclone_domain.enums import ErrorCode
from bugclone_domain.models.api import MeOut
from bugclone_domain.version import TOOL_VERSION
from bugclone_mcp.config import ServerConfig
from bugclone_mcp.errors import ToolError, remediation_for
from bugclone_sdk import BugCloneClient, RetryPolicy
from bugclone_sdk.config import API_PREFIX, check_transport_security
from bugclone_sdk.errors import ConnectionFailed

USER_AGENT = f"bugclone-mcp/{TOOL_VERSION}"
#: Bounded retries for idempotent calls: an MCP tool call must not hang on a flapping API (T-27).
TOOL_RETRY = RetryPolicy(max_retries=2, backoff_base=0.2, backoff_max=2.0)
_PROBE_TTL_POSITIVE = 300.0
_PROBE_TTL_NEGATIVE = 30.0

TransportKind = Literal["stdio", "streamable-http", "memory"]


@dataclass(frozen=True)
class Caller:
    """Who is calling. ``token`` is used only as the API credential and is never logged or returned."""

    token: str | None
    transport: TransportKind = "stdio"
    principal_id: str | None = None
    scopes: frozenset[str] = field(default_factory=frozenset)

    def __repr__(self) -> str:
        return f"Caller(transport={self.transport!r}, principal_id={self.principal_id!r})"


class Backend:
    """Factory for per-caller SDK clients (every API call goes through ``BugCloneClient``) plus feature probes."""

    def __init__(
        self,
        config: ServerConfig,
        *,
        http_client: httpx.AsyncClient | None = None,
        retry: RetryPolicy | None = None,
    ) -> None:
        check_transport_security(config.api_url, allow_insecure_http=config.allow_insecure_http)
        self.config = config
        self.retry = retry or TOOL_RETRY
        self._http = http_client
        self._owns_http = http_client is None
        self._probes: dict[str, tuple[bool, float]] = {}
        self._probe_lock = anyio.Lock()

    # ------------------------------------------------------------------------------------ lifecycle
    def http(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(
                timeout=httpx.Timeout(self.config.timeout_seconds, connect=5.0),
                headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
                limits=httpx.Limits(max_connections=64, max_keepalive_connections=16),
                follow_redirects=False,
            )
        return self._http

    async def aclose(self) -> None:
        if self._http is not None and self._owns_http:
            await self._http.aclose()
            self._http = None

    # ------------------------------------------------------------------------------------ clients
    def client(self, caller: Caller) -> BugCloneClient:
        """An SDK client bound to the caller's credential (shares the connection pool)."""
        if not caller.token:
            # Defence in depth: the HTTP auth middleware already rejected requests without a token,
            # and the server's own token is never used on behalf of an HTTP caller. A stdio server
            # without a configured token reports UNAUTHENTICATED with remediation instead.
            raise ToolError(
                ErrorCode.UNAUTHENTICATED,
                "no BugClone API token is configured for this MCP server",
                remediation=remediation_for(ErrorCode.UNAUTHENTICATED),
            )
        return BugCloneClient(
            base_url=self.config.api_url,
            token=caller.token,
            home=self.config.home,
            http_client=self.http(),
            retry=self.retry,
            allow_insecure_http=self.config.allow_insecure_http,
            user_agent=USER_AGENT,
        )

    # ------------------------------------------------------------------------------------ identity
    async def whoami(self, token: str) -> MeOut:
        """Resolve a bearer token through ``GET /me`` (authoritative: expiry, revocation, OIDC)."""
        client = self.client(Caller(token=token, transport="memory"))
        try:
            return await client.me()
        finally:
            await client.aclose()

    # ------------------------------------------------------------------------------------ feature probes
    async def route_served(self, path: str) -> bool:
        """Whether the API serves ``path`` at all (any method), probed without credentials.

        ``OPTIONS`` on a known path answers 405 (method not allowed) while an unknown path answers 404,
        so an endpoint of a module that is not installed is told apart from a missing resource without
        side effects. Results are cached (positive 5 min, negative 30 s).
        """
        now = time.monotonic()
        cached = self._probes.get(path)
        if cached is not None and cached[1] > now:
            return cached[0]
        async with self._probe_lock:
            try:
                response = await self.http().request(
                    "OPTIONS",
                    self.config.api_url + API_PREFIX + path,
                    headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
                )
            except httpx.TransportError as exc:
                raise ConnectionFailed(f"cannot reach the BugClone API ({type(exc).__name__})") from exc
            served = response.status_code != 404
            ttl = _PROBE_TTL_POSITIVE if served else _PROBE_TTL_NEGATIVE
            self._probes[path] = (served, now + ttl)
            return served
