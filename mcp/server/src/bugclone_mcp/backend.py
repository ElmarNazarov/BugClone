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
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import parse_qs, quote, urlsplit

import anyio
import httpx
from pydantic import BaseModel, ConfigDict, Field

from bugclone_domain.enums import ErrorCode, Scope
from bugclone_domain.version import TOOL_VERSION
from bugclone_mcp.config import ServerConfig
from bugclone_mcp.errors import ToolError, remediation_for
from bugclone_sdk import BugCloneClient, RetryPolicy
from bugclone_sdk.config import API_PREFIX, check_transport_security
from bugclone_sdk.errors import ConnectionFailed, InvalidResponse, error_from_response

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


class Identity(BaseModel):
    """``GET /me`` as returned by the API (local model: the shared ``MeOut`` DTO is a contract gap)."""

    model_config = ConfigDict(extra="ignore")

    id: str
    kind: str
    subject: str
    display_name: str = ""
    disabled: bool = False
    token_scopes: list[str] = Field(default_factory=list)
    token_project_ids: list[str] | None = None
    is_bootstrap_admin: bool = False
    auth_method: str = "token"

    @property
    def can_decide_approvals(self) -> bool:
        return Scope.APPROVAL_DECIDE.value in self.token_scopes


class Backend:
    """Factory for per-caller SDK clients plus a few raw calls the SDK does not cover."""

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

    def _headers(self, token: str | None) -> dict[str, str]:
        headers = {"Accept": "application/json", "X-Request-ID": str(uuid.uuid4()), "User-Agent": USER_AGENT}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    async def get_json(self, caller: Caller, path: str, params: Mapping[str, Any] | None = None) -> Any:
        """Raw authenticated GET (for responses the SDK does not expose, e.g. page cursors)."""
        clean = {k: v for k, v in (params or {}).items() if v is not None}
        try:
            response = await self.http().get(
                self.config.api_url + API_PREFIX + path, params=clean or None, headers=self._headers(caller.token)
            )
        except httpx.TransportError as exc:
            raise ConnectionFailed(f"cannot reach the BugClone API ({type(exc).__name__})") from exc
        if not response.is_success:
            raise error_from_response(response)
        try:
            return response.json()
        except ValueError as exc:
            raise InvalidResponse("API response is not JSON", status_code=response.status_code) from exc

    async def read_artifact_prefix(self, caller: Caller, artifact_id: str, max_bytes: int) -> tuple[bytes, bool]:
        """Read at most ``max_bytes`` of an artifact through a short-lived signed download link.

        The link is minted by the API for the caller (authorization, revocation and audit happen there);
        only its signed token is reused against the configured API origin so a public ``api_url`` behind a
        proxy does not matter. Returns ``(prefix, truncated)``.
        """
        link = await self.client(caller).create_download_link(artifact_id)
        token_values = parse_qs(urlsplit(link.url).query).get("token") or []
        if len(token_values) != 1 or not token_values[0]:
            raise InvalidResponse("download link does not carry a signed token")
        url = f"{self.config.api_url}{API_PREFIX}/artifacts/{quote(artifact_id, safe='')}/download"
        chunks: list[bytes] = []
        total = 0
        truncated = False
        try:
            async with self.http().stream(
                "GET",
                url,
                params={"token": token_values[0]},
                headers={"Accept": "*/*", "User-Agent": USER_AGENT, "X-Request-ID": str(uuid.uuid4())},
            ) as response:
                if not response.is_success:
                    await response.aread()
                    raise error_from_response(response)
                async for chunk in response.aiter_bytes(16 * 1024):
                    room = max_bytes - total
                    if len(chunk) > room:
                        chunks.append(chunk[:room])
                        total += room
                        truncated = True
                        break
                    chunks.append(chunk)
                    total += len(chunk)
        except httpx.TransportError as exc:
            raise ConnectionFailed(f"cannot reach the BugClone API ({type(exc).__name__})") from exc
        return b"".join(chunks), truncated

    # ------------------------------------------------------------------------------------ identity
    async def whoami(self, token: str) -> Identity:
        """Resolve a bearer token through ``GET /me`` (authoritative: expiry, revocation, OIDC)."""
        payload = await self.get_json(Caller(token=token, transport="memory"), "/me")
        try:
            return Identity.model_validate(payload)
        except ValueError as exc:
            raise InvalidResponse("GET /me response does not match the expected identity shape") from exc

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
