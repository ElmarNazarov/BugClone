# SPDX-License-Identifier: Apache-2.0
"""Server configuration from the environment and CLI flags (implementation guide §4).

* ``BUGCLONE_API_URL`` (default ``http://127.0.0.1:7460``): the REST API every tool calls.
* ``BUGCLONE_TOKEN`` or ``{BUGCLONE_HOME}/token``: the token of the **stdio** server (local user).
  It is never read from argv. The Streamable HTTP transport never uses it: every HTTP request is
  authorized with the caller's own bearer token (ADR 0009).
* ``BUGCLONE_PUBLIC_URL``: public origin when the HTTP transport sits behind a TLS proxy; its host and
  origin are allowed and it is the protected-resource URL announced to OAuth clients.
* ``BUGCLONE_MCP_ALLOWED_ORIGINS`` / ``BUGCLONE_MCP_ALLOWED_HOSTS``: extra comma-separated values for the
  Origin and Host header checks (DNS-rebinding protection).
* ``BUGCLONE_OIDC_ISSUER``: authorization server announced in the protected-resource metadata.
* ``BUGCLONE_MCP_MAX_OUTPUT_BYTES``, ``BUGCLONE_MCP_MAX_RESOURCE_BYTES``, ``BUGCLONE_MCP_MAX_BODY_BYTES``,
  ``BUGCLONE_MCP_AUTH_CACHE_SECONDS``, ``BUGCLONE_MCP_MAX_SESSIONS``, ``BUGCLONE_MCP_TIMEOUT_SECONDS``.
"""

from __future__ import annotations

import ipaddress
import os
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import urlsplit

from bugclone_domain.errors import ValidationFailedError
from bugclone_sdk.config import bugclone_home, read_token_file, resolve_api_url

DEFAULT_HTTP_HOST = "127.0.0.1"
DEFAULT_HTTP_PORT = 7462
MCP_PATH = "/mcp"

DEFAULT_MAX_OUTPUT_BYTES = 48 * 1024
DEFAULT_MAX_RESOURCE_BYTES = 256 * 1024
DEFAULT_MAX_BODY_BYTES = 1024 * 1024
DEFAULT_MAX_LIST_ITEMS = 50
DEFAULT_MAX_TEXT_CHARS = 2000
DEFAULT_TIMEOUT_SECONDS = 30.0
DEFAULT_AUTH_CACHE_SECONDS = 30.0
DEFAULT_MAX_SESSIONS = 256
DEFAULT_SESSION_IDLE_SECONDS = 30 * 60.0

_LOOPBACK_NAMES = ("127.0.0.1", "localhost", "[::1]")


def is_loopback_host(host: str) -> bool:
    name = host.strip().strip("[]").lower()
    if name in ("localhost", "localhost.localdomain") or name.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def _csv(value: str | None) -> list[str]:
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


def _positive_int(env: Mapping[str, str], name: str, default: int, *, minimum: int = 1) -> int:
    raw = env.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise ValidationFailedError(f"{name} must be an integer") from exc
    if value < minimum:
        raise ValidationFailedError(f"{name} must be >= {minimum}")
    return value


def _positive_float(env: Mapping[str, str], name: str, default: float) -> float:
    raw = env.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw.strip())
    except ValueError as exc:
        raise ValidationFailedError(f"{name} must be a number") from exc
    if not value > 0:
        raise ValidationFailedError(f"{name} must be > 0")
    return value


def normalize_origin(value: str) -> str:
    """``https://Example.com/`` -> ``https://example.com``; rejects anything that is not an origin."""
    parts = urlsplit(value.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValidationFailedError("allowed origins must be absolute http(s) origins")
    if parts.path not in ("", "/") or parts.query or parts.fragment or parts.username or parts.password:
        raise ValidationFailedError("allowed origins must not contain a path, query, fragment or credentials")
    host = parts.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    port = f":{parts.port}" if parts.port is not None else ""
    return f"{parts.scheme}://{host}{port}"


@dataclass(frozen=True)
class OutputLimits:
    """Bounds applied to every tool result and resource body (§10.4: structured small outputs)."""

    max_output_bytes: int = DEFAULT_MAX_OUTPUT_BYTES
    max_resource_bytes: int = DEFAULT_MAX_RESOURCE_BYTES
    max_list_items: int = DEFAULT_MAX_LIST_ITEMS
    max_text_chars: int = DEFAULT_MAX_TEXT_CHARS


@dataclass(frozen=True)
class HttpSettings:
    host: str = DEFAULT_HTTP_HOST
    port: int = DEFAULT_HTTP_PORT
    path: str = MCP_PATH
    allowed_origins: tuple[str, ...] = ()
    allowed_hosts: tuple[str, ...] = ()
    public_url: str | None = None
    authorization_servers: tuple[str, ...] = ()
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES
    max_sessions: int = DEFAULT_MAX_SESSIONS
    session_idle_seconds: float = DEFAULT_SESSION_IDLE_SECONDS
    auth_cache_seconds: float = DEFAULT_AUTH_CACHE_SECONDS
    auth_failure_burst: int = 30
    auth_failure_window_seconds: float = 60.0
    stateless: bool = False
    json_response: bool = False
    tls_certfile: str | None = None
    tls_keyfile: str | None = None

    @property
    def loopback_only(self) -> bool:
        return is_loopback_host(self.host)

    def own_origins(self) -> list[str]:
        """Origins of this server itself (a browser page served by it may call it)."""
        scheme = "https" if self.tls_certfile else "http"
        hosts = list(_LOOPBACK_NAMES) if self.loopback_only or self.host in ("0.0.0.0", "::") else [self.host]  # noqa: S104
        return [f"{scheme}://{h}:{self.port}" for h in hosts]

    def effective_allowed_origins(self) -> frozenset[str]:
        origins = set(self.own_origins())
        if self.public_url:
            origins.add(normalize_origin(self.public_url))
        origins.update(normalize_origin(o) for o in self.allowed_origins)
        return frozenset(origins)

    def effective_allowed_hosts(self) -> frozenset[str]:
        """Exact ``Host`` header values accepted (DNS-rebinding protection)."""
        hosts = {f"{h}:{self.port}" for h in _LOOPBACK_NAMES}
        if not self.loopback_only and self.host not in ("0.0.0.0", "::"):  # noqa: S104
            hosts.add(f"{self.host}:{self.port}")
        if self.public_url:
            parts = urlsplit(self.public_url)
            if parts.hostname:
                default_port = 443 if parts.scheme == "https" else 80
                name = parts.hostname.lower()
                hosts.add(name)
                hosts.add(f"{name}:{parts.port or default_port}")
        hosts.update(h.strip().lower() for h in self.allowed_hosts if h.strip())
        return frozenset(hosts)

    def resource_url(self) -> str:
        base = self.public_url.rstrip("/") if self.public_url else f"http://{self.host}:{self.port}"
        return base + self.path


@dataclass(frozen=True)
class ServerConfig:
    api_url: str
    home: Path
    limits: OutputLimits = field(default_factory=OutputLimits)
    http: HttpSettings = field(default_factory=HttpSettings)
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS
    allow_insecure_http: bool | None = None
    web_url: str | None = None

    @classmethod
    def from_env(
        cls, env: Mapping[str, str] | None = None, *, home: str | os.PathLike[str] | None = None
    ) -> ServerConfig:
        env = os.environ if env is None else env
        home_path = Path(home).expanduser() if home else _home_from(env)
        api_url = resolve_api_url(env.get("BUGCLONE_API_URL") or None)
        limits = OutputLimits(
            max_output_bytes=_positive_int(
                env, "BUGCLONE_MCP_MAX_OUTPUT_BYTES", DEFAULT_MAX_OUTPUT_BYTES, minimum=1024
            ),
            max_resource_bytes=_positive_int(
                env, "BUGCLONE_MCP_MAX_RESOURCE_BYTES", DEFAULT_MAX_RESOURCE_BYTES, minimum=4096
            ),
            max_list_items=_positive_int(env, "BUGCLONE_MCP_MAX_LIST_ITEMS", DEFAULT_MAX_LIST_ITEMS),
            max_text_chars=_positive_int(env, "BUGCLONE_MCP_MAX_TEXT_CHARS", DEFAULT_MAX_TEXT_CHARS, minimum=64),
        )
        issuer = (env.get("BUGCLONE_OIDC_ISSUER") or "").strip()
        public_url = (env.get("BUGCLONE_PUBLIC_URL") or "").strip() or None
        if public_url:
            normalize_origin(public_url)
        http = HttpSettings(
            allowed_origins=tuple(_csv(env.get("BUGCLONE_MCP_ALLOWED_ORIGINS"))),
            allowed_hosts=tuple(_csv(env.get("BUGCLONE_MCP_ALLOWED_HOSTS"))),
            public_url=public_url,
            authorization_servers=(issuer,) if issuer else (),
            max_body_bytes=_positive_int(env, "BUGCLONE_MCP_MAX_BODY_BYTES", DEFAULT_MAX_BODY_BYTES, minimum=4096),
            max_sessions=_positive_int(env, "BUGCLONE_MCP_MAX_SESSIONS", DEFAULT_MAX_SESSIONS),
            auth_cache_seconds=_positive_float(env, "BUGCLONE_MCP_AUTH_CACHE_SECONDS", DEFAULT_AUTH_CACHE_SECONDS),
        )
        insecure = (env.get("BUGCLONE_ALLOW_INSECURE_HTTP") or "").strip().lower() in {"1", "true", "yes", "on"}
        return cls(
            api_url=api_url,
            home=home_path,
            limits=limits,
            http=http,
            timeout_seconds=_positive_float(env, "BUGCLONE_MCP_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS),
            allow_insecure_http=insecure or None,
            web_url=(env.get("BUGCLONE_WEB_URL") or "").strip() or None,
        )

    def with_http(self, **changes: object) -> ServerConfig:
        return replace(self, http=replace(self.http, **changes))  # type: ignore[arg-type]

    def local_token(self, env: Mapping[str, str] | None = None) -> str | None:
        """The stdio server's own token: ``BUGCLONE_TOKEN`` or ``{BUGCLONE_HOME}/token`` (never argv)."""
        env = os.environ if env is None else env
        explicit = (env.get("BUGCLONE_TOKEN") or "").strip()
        return explicit or read_token_file(self.home)


def _home_from(env: Mapping[str, str]) -> Path:
    raw = (env.get("BUGCLONE_HOME") or "").strip()
    return Path(raw).expanduser() if raw else bugclone_home(None)
