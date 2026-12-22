# SPDX-License-Identifier: Apache-2.0
"""Unit tests: output bounding, configuration, error mapping, log redaction, Host/Origin guard."""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from mcp.server.auth.provider import AccessToken

from bugclone_domain.enums import ErrorCode, PrincipalKind, Scope
from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.models.api import MeOut
from bugclone_mcp.backend import Backend
from bugclone_mcp.config import HttpSettings, ServerConfig, normalize_origin
from bugclone_mcp.errors import ToolError, from_api_error, from_exception, scrub
from bugclone_mcp.http_transport import BugCloneUser, FailureLimiter, OriginHostGuard, http_caller
from bugclone_mcp.logs import RedactingFilter, redact
from bugclone_mcp.output import bound, json_size
from bugclone_sdk.errors import ApprovalRequired, ConnectionFailed, NotFound, RateLimited

TOKEN = "bct_" + "Z" * 43


@pytest.mark.req("FR-41")
def test_bound_cuts_long_text_and_lists_and_respects_the_byte_budget() -> None:
    value = {"items": [{"text": "x" * 5000} for _ in range(200)], "id": "keep"}
    result = bound(value, max_bytes=8000, max_items=50, max_text=2000)
    assert result.truncated is True
    assert result.size <= 8000
    assert json_size(result.value) == result.size
    assert result.value["id"] == "keep"
    assert len(result.value["items"]) < 200
    assert result.omitted and any("items" in note for note in result.omitted)
    small = bound({"a": "b"}, max_bytes=8000, max_items=50, max_text=2000)
    assert small.truncated is False and small.value == {"a": "b"}


@pytest.mark.req("FR-41")
def test_bound_refuses_values_that_cannot_fit() -> None:
    value = {f"k{i}": "v" * 60 for i in range(500)}
    with pytest.raises(ToolError) as excinfo:
        bound(value, max_bytes=1024, max_items=50, max_text=2000)
    assert excinfo.value.code == ErrorCode.PAYLOAD_TOO_LARGE


@pytest.mark.req("FR-41", "NFR-25")
def test_config_from_env_and_origin_rules(tmp_path: Path) -> None:
    env = {
        "BUGCLONE_API_URL": "http://127.0.0.1:7460",
        "BUGCLONE_PUBLIC_URL": "https://bugs.example.test",
        "BUGCLONE_MCP_ALLOWED_ORIGINS": "https://ide.example.test, http://localhost:3000",
        "BUGCLONE_MCP_MAX_OUTPUT_BYTES": "4096",
        "BUGCLONE_TOKEN": TOKEN,
    }
    config = ServerConfig.from_env(env, home=tmp_path)
    assert config.limits.max_output_bytes == 4096
    assert config.local_token(env) == TOKEN
    assert config.local_token({}) is None
    (tmp_path / "token").write_text(TOKEN + "\n", encoding="utf-8")
    assert config.local_token({}) == TOKEN
    origins = config.http.effective_allowed_origins()
    assert {"https://bugs.example.test", "https://ide.example.test", "http://localhost:3000"} <= origins
    assert "http://127.0.0.1:7462" in origins
    hosts = config.http.effective_allowed_hosts()
    assert {"bugs.example.test", "bugs.example.test:443", "127.0.0.1:7462"} <= hosts
    with pytest.raises(ValidationFailedError):
        ServerConfig.from_env({"BUGCLONE_MCP_MAX_OUTPUT_BYTES": "12"}, home=tmp_path)
    with pytest.raises(ValidationFailedError):
        normalize_origin("https://example.test/path")
    assert normalize_origin("HTTPS://Example.TEST/") == "https://example.test"


@pytest.mark.req("TH-15", "NFR-25")
def test_origin_host_guard() -> None:
    guard = OriginHostGuard(HttpSettings(port=7462, public_url="https://bugs.example.test"))
    assert guard.host_ok("127.0.0.1:7462") and guard.host_ok("localhost:9999") and guard.host_ok("[::1]:7462")
    assert guard.host_ok("bugs.example.test")
    assert not guard.host_ok("evil.example:7462") and not guard.host_ok(None) and not guard.host_ok("")
    assert guard.origin_ok(None)
    assert guard.origin_ok("http://localhost:7462") and guard.origin_ok("https://bugs.example.test")
    assert not guard.origin_ok("https://evil.example") and not guard.origin_ok("null")
    assert not guard.origin_ok("http://localhost:3000")


@pytest.mark.req("TH-15", "NFR-25")
@pytest.mark.security
def test_host_allow_list_honours_ports_except_for_the_documented_loopback_rule() -> None:
    guard = OriginHostGuard(
        HttpSettings(host="0.0.0.0", port=7462, allowed_hosts=("127.0.0.1:7462", "mcp:7462", "bugs.example.test:8443"))
    )
    # explicit non-loopback entries are exact, port included
    assert guard.host_ok("mcp:7462") and guard.host_ok("MCP:7462")
    assert not guard.host_ok("mcp:7463") and not guard.host_ok("mcp")
    assert guard.host_ok("bugs.example.test:8443") and not guard.host_ok("bugs.example.test:443")
    assert not guard.host_ok("bugs.example.test")
    # documented rule: loopback names are accepted on any valid port (published / port-mapped loopback ports)
    assert guard.host_ok("127.0.0.1:49152") and guard.host_ok("localhost") and guard.host_ok("[::1]:65535")
    # malformed values are refused before any allow-list check, loopback included
    for bad in (
        "localhost:",
        "127.0.0.1:x",
        "127.0.0.1:0",
        "127.0.0.1:65536",
        "127.0.0.1:123456",
        "localhost:7462:1",
        "[::1]junk",
        "[::1",
        "::1",
        ":7462",
        "127.0.0.1:\u0667\u0664",
        "evil.example:7462",
    ):
        assert not guard.host_ok(bad), bad
    bound = OriginHostGuard(HttpSettings(host="10.0.0.5", port=7462))
    assert bound.host_ok("10.0.0.5:7462") and not bound.host_ok("10.0.0.5:7463") and not bound.host_ok("10.0.0.5")


@pytest.mark.req("TH-15")
def test_failure_limiter_blocks_after_burst() -> None:
    limiter = FailureLimiter(burst=3, window=60)
    for _ in range(3):
        assert limiter.blocked_for("10.0.0.1") == 0
        limiter.record("10.0.0.1")
    assert limiter.blocked_for("10.0.0.1") >= 1
    assert limiter.blocked_for("10.0.0.2") == 0


@pytest.mark.req("FR-41", "T-27")
def test_error_mapping_is_typed_and_sanitized() -> None:
    approval = from_api_error(ApprovalRequired("needs approval", status_code=403, details={"approval_id": "a-1"}))
    assert approval.code == ErrorCode.APPROVAL_REQUIRED and approval.details["approval_id"] == "a-1"
    assert "MCP clients can never approve" in (approval.remediation or "")
    limited = from_api_error(RateLimited("slow down", status_code=429, retry_after=3))
    assert limited.retryable is True and limited.details["retry_after"] == 3
    gone = from_api_error(ConnectionFailed("boom"))
    assert gone.code == ErrorCode.BACKEND_UNAVAILABLE and gone.retryable is True
    leaky = from_api_error(NotFound(f"token {TOKEN} not found", status_code=404, details={"secret": TOKEN}))
    assert TOKEN not in leaky.message and "secret" not in leaky.details
    internal = from_exception(RuntimeError(f"db password {TOKEN}"))
    assert internal.code == ErrorCode.INTERNAL and TOKEN not in internal.message
    assert scrub("Authorization: Bearer abc.def.ghi") == "Authorization: [redacted]"


@pytest.mark.req("NFR-25", "TH-15")
def test_log_redaction_covers_tokens_bearer_headers_jwts_and_link_tokens() -> None:
    jwt = "eyJhbGciOiJSUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJl"
    text = f"t={TOKEN} Authorization: Bearer {jwt} url=/download?token=abc123&x=1"
    cleaned = redact(text)
    assert TOKEN not in cleaned and jwt not in cleaned and "abc123" not in cleaned
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "token %s", (TOKEN,), None)
    try:
        raise RuntimeError(f"failure with {TOKEN}")
    except RuntimeError:
        import sys

        record.exc_info = sys.exc_info()
    assert RedactingFilter().filter(record)
    assert TOKEN not in record.getMessage()
    assert record.exc_text is not None and TOKEN not in record.exc_text


@pytest.mark.req("FR-41", "FR-47", "NFR-25")
def test_compose_environment_documented_in_the_readme(tmp_path: Path) -> None:
    """The env block of mcp/server/README.md "Docker Compose": API over the private network, Host/Origin lists."""
    env = {
        "BUGCLONE_API_URL": "http://api:7460",
        "BUGCLONE_ALLOW_INSECURE_HTTP": "1",
        "BUGCLONE_MCP_ALLOWED_HOSTS": "mcp:7462",
        "BUGCLONE_PUBLIC_URL": "https://mcp.example.test",
        "BUGCLONE_MCP_ALLOWED_ORIGINS": "http://localhost:7461",
        "BUGCLONE_HOME": str(tmp_path / "home"),
    }
    config = ServerConfig.from_env(env).with_http(host="0.0.0.0", port=7462)
    Backend(config)  # plain HTTP to the "api" service is accepted only with the explicit opt-in
    with pytest.raises(ValidationFailedError):
        Backend(ServerConfig.from_env({k: v for k, v in env.items() if k != "BUGCLONE_ALLOW_INSECURE_HTTP"}))
    guard = OriginHostGuard(config.http)
    for host in ("mcp:7462", "localhost:7462", "127.0.0.1:7462", "mcp.example.test"):
        assert guard.host_ok(host), host
    assert not guard.host_ok("evil.example.test:7462")
    assert not guard.host_ok("mcp:7463")
    for origin in ("https://mcp.example.test", "http://localhost:7461", None):
        assert guard.origin_ok(origin), origin
    assert not guard.origin_ok("https://evil.example.test")
    resource = urlsplit(config.http.resource_url())
    assert (resource.scheme, resource.netloc) == ("https", "mcp.example.test")


@pytest.mark.req("FR-41", "TH-15")
def test_http_user_keeps_starlette_identity_and_exposes_the_principal() -> None:
    """Regression for e7f32ce: assigning ``identity`` collided with Starlette's read-only user identity."""
    me = MeOut(
        id="prn-synthetic-1",
        kind=PrincipalKind.USER,
        subject="synthetic-user",
        display_name="Synthetic User",
        token_scopes=[Scope.CASE_READ, Scope.RUN_READ],
    )
    access = AccessToken(token=TOKEN, client_id=me.id, scopes=[s.value for s in me.token_scopes])
    user = BugCloneUser(access, me)
    assert user.principal is me
    assert user.identity == me.id
    assert user.is_authenticated is True
    request = SimpleNamespace(scope={"user": user})
    caller = http_caller(SimpleNamespace(request_context=SimpleNamespace(request=request)))  # type: ignore[arg-type]
    assert caller.token == TOKEN
    assert caller.principal_id == "prn-synthetic-1"
    assert caller.scopes == frozenset({"case:read", "run:read"})
    assert caller.transport == "streamable-http"
