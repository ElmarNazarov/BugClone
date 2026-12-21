# SPDX-License-Identifier: Apache-2.0
"""Token and URL resolution and transport-security policy (FR-47, NFR-25)."""

from __future__ import annotations

import ssl
from pathlib import Path

import certifi
import httpx
import pytest
import respx

from bugclone_domain.errors import ValidationFailedError
from bugclone_sdk import BugCloneClient, resolve_api_url, resolve_token
from bugclone_sdk._http import RetryPolicy, Transport, tls_context
from bugclone_sdk.config import check_transport_security, is_loopback_host, resolve_link


@pytest.mark.req("FR-47")
def test_token_precedence_explicit_env_file(isolated_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert resolve_token() is None
    isolated_env.mkdir(parents=True)
    (isolated_env / "token").write_text("file-token\n", encoding="utf-8")
    assert resolve_token() == "file-token"
    monkeypatch.setenv("BUGCLONE_TOKEN", "env-token")
    assert resolve_token() == "env-token"
    assert resolve_token("explicit") == "explicit"


@pytest.mark.req("FR-47")
def test_token_file_in_explicit_home(isolated_env: Path, tmp_path: Path) -> None:
    other = tmp_path / "other-home"
    other.mkdir()
    (other / "token").write_text("  other-token  ", encoding="utf-8")
    assert resolve_token(home=other) == "other-token"


@pytest.mark.req("FR-47", "NFR-25")
def test_oversized_or_empty_token_file_is_ignored(isolated_env: Path) -> None:
    isolated_env.mkdir(parents=True)
    (isolated_env / "token").write_text("   \n", encoding="utf-8")
    assert resolve_token() is None
    (isolated_env / "token").write_bytes(b"x" * (65 * 1024))
    assert resolve_token() is None


@pytest.mark.req("FR-47")
async def test_client_sends_token_from_environment(isolated_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BUGCLONE_TOKEN", "env-token")
    with respx.mock:
        route = respx.get("http://127.0.0.1:7460/healthz").mock(
            return_value=httpx.Response(200, json={"status": "ok", "build_version": "0.9.0"})
        )
        async with BugCloneClient() as client:
            await client.healthz()
    assert route.calls.last.request.headers["Authorization"] == "Bearer env-token"


@pytest.mark.req("FR-47")
async def test_no_token_means_no_authorization_header(isolated_env: Path) -> None:
    with respx.mock:
        route = respx.get("http://127.0.0.1:7460/healthz").mock(
            return_value=httpx.Response(200, json={"status": "ok", "build_version": "0.9.0"})
        )
        async with BugCloneClient() as client:
            await client.healthz()
    assert "Authorization" not in route.calls.last.request.headers


@pytest.mark.req("FR-40")
def test_api_url_resolution(isolated_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert resolve_api_url() == "http://127.0.0.1:7460"
    assert resolve_api_url("https://bugclone.example.com/api/v1/") == "https://bugclone.example.com"
    assert resolve_api_url("http://localhost:9000/prefix") == "http://localhost:9000/prefix"
    monkeypatch.setenv("BUGCLONE_API_URL", "http://127.0.0.1:8123")
    assert resolve_api_url() == "http://127.0.0.1:8123"


@pytest.mark.req("NFR-25")
@pytest.mark.parametrize(
    "url",
    ["ftp://host", "file:///etc/passwd", "http://user:pw@host", "https://host/?a=1", "https://host/#frag", "host:80"],
)
def test_unsafe_api_urls_are_rejected(url: str) -> None:
    with pytest.raises(ValidationFailedError):
        resolve_api_url(url)


@pytest.mark.req("FR-47", "NFR-25")
def test_plain_http_to_remote_host_is_refused(isolated_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for host in ("127.0.0.1", "localhost", "::1", "127.8.9.1"):
        assert is_loopback_host(host)
    assert not is_loopback_host("bugclone.example.com")
    check_transport_security("http://localhost:7460")
    check_transport_security("https://bugclone.example.com")
    with pytest.raises(ValidationFailedError):
        BugCloneClient("http://bugclone.example.com", "t")
    check_transport_security("http://10.0.0.5:7460", allow_insecure_http=True)
    monkeypatch.setenv("BUGCLONE_ALLOW_INSECURE_HTTP", "1")
    check_transport_security("http://10.0.0.5:7460")


@pytest.mark.req("FR-47", "NFR-25")
def test_tls_verification_cannot_be_disabled() -> None:
    with pytest.raises(ValidationFailedError):
        BugCloneClient("https://bugclone.example.com", "t", verify=False)


@pytest.mark.req("FR-47", "NFR-25")
def test_transport_always_builds_a_verifying_tls_context(tmp_path: Path) -> None:
    with pytest.raises(ValidationFailedError):
        tls_context(False)
    default = tls_context(True)
    assert default.verify_mode == ssl.CERT_REQUIRED and default.check_hostname
    bundle = tls_context(certifi.where())
    assert bundle.verify_mode == ssl.CERT_REQUIRED and bundle.check_hostname
    with pytest.raises(ValidationFailedError):
        tls_context(str(tmp_path / "missing-ca.pem"))
    with pytest.raises(ValidationFailedError):
        Transport("https://bugclone.example.com", "t", timeout=1.0, retry=RetryPolicy(), verify=False)


@pytest.mark.req("NFR-25", "T-25")
@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("/api/v1/artifacts/a1/download?token=t", "https://bc.example.test/api/v1/artifacts/a1/download?token=t"),
        ("https://bc.example.test/api/v1/x?token=t", "https://bc.example.test/api/v1/x?token=t"),
        ("HTTPS://BC.example.test/api/v1/x", "HTTPS://BC.example.test/api/v1/x"),
    ],
)
def test_resolve_link_joins_relative_paths_on_the_api_origin(url: str, expected: str) -> None:
    assert resolve_link("https://bc.example.test", url) == expected


@pytest.mark.req("NFR-25", "T-25")
@pytest.mark.parametrize(
    "url", ["https://evil.example.com/x", "//evil.example.com/x", "http://bc.example.test/x", "relative/path"]
)
def test_resolve_link_refuses_other_origins_and_relative_paths(url: str) -> None:
    with pytest.raises(ValidationFailedError):
        resolve_link("https://bc.example.test", url)
