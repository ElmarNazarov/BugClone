# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import base64
import json

import pytest

from bugclone_domain.enums import FindingKind
from bugclone_privacy import (
    classify_key,
    classify_url_param,
    header_kind,
    make_canary,
    redact_headers,
    redact_url,
    scan_json,
)


@pytest.mark.req("FR-05", "TH-05", "T-10", "FR-33")
@pytest.mark.usefixtures("reserved_emails_reported")
def test_nested_json_sensitive_fields_pairs_and_embedded_documents() -> None:
    canary = make_canary()
    doc = {
        "user": {"email": "rowena@example.org", "password": "pw-123456", "name": "fictional"},
        "headers": [{"name": "Authorization", "value": "Bearer abcdefghijkl0123"}, {"name": "Accept", "value": "*/*"}],
        "attributes": [{"key": "http.request.header.cookie", "value": {"stringValue": "sid=1"}}],
        "payload": json.dumps({"nested": {"api_key": "k-1"}, "note": f"see {canary}"}),
        "blob": base64.b64encode(f"token={canary}".encode()).decode(),
        "card": 4012888888881881,
        "count": 3,
        "ok": True,
        "missing": None,
        "redirect": "https://shop.io/cb?access_token=tok-abc&x=1",
    }
    result = scan_json(doc)
    redacted = result.redacted
    rendered = json.dumps(redacted)
    for secret in (
        "rowena@example.org",
        "pw-123456",
        "abcdefghijkl0123",
        "sid=1",
        "k-1",
        canary,
        "tok-abc",
        "4012888888881881",
    ):
        assert secret not in rendered
    assert redacted["user"]["name"] == "fictional"
    assert redacted["headers"][1]["value"] == "*/*"
    assert redacted["count"] == 3 and redacted["ok"] is True and redacted["missing"] is None
    assert redacted["redirect"].endswith("&x=1")
    assert json.loads(redacted["payload"])["nested"]["api_key"] == "[REDACTED:api_key]"
    assert result.blocked
    locations = {f.location for f in result.findings}
    assert "$.user.password" in locations
    assert "$.headers[0].value" in locations
    assert "$.payload<json>.nested.api_key" in locations


@pytest.mark.req("TH-05")
def test_secret_in_json_key_is_redacted_and_not_in_location() -> None:
    secret_key = "ghp_Z9y8X7w6V5u4T3s2R1q0P9o8N7m6L5k4J3i2"
    result = scan_json({secret_key: 1})
    assert secret_key not in json.dumps(result.redacted)
    assert all(secret_key not in f.location for f in result.findings)


@pytest.mark.req("TH-05")
def test_weak_secret_key_only_redacted_when_random() -> None:
    result = scan_json({"content_hash": "a8f5f167f44f4964e6c998dee827110c", "sort_key": "created_at"})
    assert result.redacted["content_hash"] == "[REDACTED:secret]"
    assert result.redacted["sort_key"] == "created_at"
    assert {f.kind for f in result.findings} == {FindingKind.HIGH_ENTROPY}
    assert result.blocked is False


@pytest.mark.req("TH-05")
def test_scan_json_depth_limit_marks_blocked() -> None:
    deep: dict[str, object] = {}
    node = deep
    for _ in range(300):
        child: dict[str, object] = {}
        node["n"] = child
        node = child
    result = scan_json(deep)
    assert result.blocked
    assert any("nesting deeper" in n for n in result.notes)


@pytest.mark.req("FR-05", "TH-05")
def test_redact_headers() -> None:
    headers = {
        "Authorization": "Bearer abc.def.ghi",
        "Cookie": "a=b; c=d",
        "X-Api-Key": "zzz",
        "X-Request-ID": "req-42",
        "Referer": "https://shop.io/orders?session=abcd1234&tab=2",
        "X-Forwarded-For": "8.8.8.8",
        "Content-Type": "application/json",
    }
    out = redact_headers(headers)
    assert out["Authorization"] == "[REDACTED:authorization_header]"
    assert out["Cookie"] == "[REDACTED:cookie]"
    assert out["X-Api-Key"] == "[REDACTED:api_key]"
    assert out["X-Request-ID"] == "req-42"
    assert out["Referer"] == "https://shop.io/orders?session=[REDACTED:token]&tab=2"
    assert out["X-Forwarded-For"] == "[REDACTED:ip_address]"
    assert out["Content-Type"] == "application/json"
    assert headers["Authorization"] == "Bearer abc.def.ghi"  # input untouched


@pytest.mark.req("FR-05", "TH-04", "TH-05")
@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://u:p4ssw0rd@host.io/a", "https://u:[REDACTED:password]@host.io/a"),
        ("https://host.io/a?token=abc&q=shoes", "https://host.io/a?token=[REDACTED:token]&q=shoes"),
        (
            "https://host.io/a?X-Amz-Signature=deadbeef&X-Amz-Date=1",
            "https://host.io/a?X-Amz-Signature=[REDACTED:token]&X-Amz-Date=1",
        ),
        (
            "https://host.io/cb#access_token=abc&expires_in=3600",
            "https://host.io/cb#access_token=[REDACTED:token]&expires_in=3600",
        ),
        ("https://host.io/users/ann%40corp.test/orders", "https://host.io/users/[REDACTED:email]/orders"),
        ("/relative/path?api_key=k1", "/relative/path?api_key=[REDACTED:api_key]"),
        ("https://host.io/plain/path?page=3", "https://host.io/plain/path?page=3"),
    ],
)
@pytest.mark.usefixtures("reserved_emails_reported")
def test_redact_url(url: str, expected: str) -> None:
    assert redact_url(url) == expected


@pytest.mark.req("FR-05")
def test_key_classification() -> None:
    assert classify_key("password") is FindingKind.PASSWORD
    assert classify_key("dbPassword") is FindingKind.PASSWORD
    assert classify_key("X-Api-Key") is FindingKind.API_KEY
    assert classify_key("client_secret") is FindingKind.API_KEY
    assert classify_key("accessToken") is FindingKind.TOKEN
    assert classify_key("session_id") is FindingKind.TOKEN
    assert classify_key("Set-Cookie") is FindingKind.COOKIE
    assert classify_key("DATABASE_URL") is FindingKind.CONNECTION_STRING
    assert classify_key("private_key") is FindingKind.PRIVATE_KEY
    assert classify_key("authorization") is FindingKind.AUTH_HEADER
    for benign in ("author", "max_tokens", "token_type", "password_reset_url", "key", "oauth_provider", "status"):
        assert classify_key(benign) is None, benign
    assert classify_url_param("code") is FindingKind.TOKEN
    assert classify_url_param("key") is FindingKind.API_KEY
    assert classify_url_param("page") is None
    assert header_kind("Proxy-Authorization") is FindingKind.AUTH_HEADER
    assert header_kind("Accept") is None


@pytest.mark.req("FR-05")
def test_a_declared_token_table_name_is_metadata_not_a_secret() -> None:
    # AppSpec.auth.token_table (contracts 0.11) names the table whose rows are secrets; the name itself
    # is exported in the resolved AppSpec and must not block the capsule.
    assert classify_key("token_table") is None
    assert scan_json({"auth": {"token_table": "api_tokens", "scheme": "bearer"}}).findings == []
    assert scan_json({"auth": {"token": "Zq8vT3kLm9Rx2Wc7Yp4Nb6Hd"}}).findings
