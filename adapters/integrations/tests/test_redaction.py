# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from types import SimpleNamespace

import pytest

from bugclone_integrations.redaction import (
    ChainedRedactor,
    DefaultRedactor,
    ScanFunctionRedactor,
    redact_structure,
    sanitize_url,
)

CANARY = "bcx_canary_7f3a9c2e5b1d4a60"


@pytest.mark.req("T-10", "TH-13", "NFR-20")
@pytest.mark.parametrize(
    ("text", "kind", "leaked"),
    [
        ("token ghp_abcdefghijklmnopqrstuvwxyz0123456789", "github_token", "ghp_abcdefghijklmnopqrstuvwxyz0123456789"),
        ("gl glpat-abcdefghij0123456789", "gitlab_token", "glpat-abcdefghij0123456789"),
        ("slack xoxb-123456789012-abcdefghijkl", "slack_token", "xoxb-123456789012-abcdefghijkl"),
        ("key AKIAABCDEFGHIJKLMNOP here", "aws_access_key", "AKIAABCDEFGHIJKLMNOP"),
        ("Authorization: Bearer abc.def-ghi_jkl", "authorization_header", "abc.def-ghi_jkl"),
        ("password=hunter2hunter2", "secret_value", "hunter2hunter2"),
        ("mail alice@example.com now", "email", "alice@example.com"),
        ("https://user:pass@db.internal/x", "credentials_in_url", "user:pass"),
        ("card 4111 1111 1111 1111 used", "card_number", "4111 1111 1111 1111"),
        (
            "jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U",
            "jwt",
            "eyJzdWIiOiIxMjM0NTY3ODkwIn0",
        ),
        (
            "hook https://hooks.slack.com/services/T0000/B0000/XXXXXXXXXXXXXXXXXXXXXXXX",
            "slack_webhook",
            "XXXXXXXXXXXXXXXXXXXXXXXX",
        ),
    ],
)
def test_default_redactor_removes_secret_material(text: str, kind: str, leaked: str) -> None:
    result = DefaultRedactor().redact(text)
    assert kind in result.kinds
    assert leaked not in result.text
    assert f"[REDACTED:{kind}]" in result.text


@pytest.mark.req("T-10", "TH-13")
def test_canaries_and_private_keys_block_publication() -> None:
    redactor = DefaultRedactor()
    canary = redactor.redact(f"log line with {CANARY} inside")
    assert canary.blocked and "canary" in canary.kinds
    assert CANARY not in canary.text
    key = redactor.redact("-----BEGIN RSA PRIVATE KEY-----\nMIIEow\n-----END RSA PRIVATE KEY-----")
    assert key.blocked and "private_key" in key.kinds


@pytest.mark.req("T-10", "TH-13")
def test_configured_canaries_and_sensitive_values_are_exact_matched() -> None:
    redactor = DefaultRedactor(canaries=["CANARY-XYZ-123"], sensitive_values=["customer-42-name"])
    result = redactor.redact("a CANARY-XYZ-123 b customer-42-name c")
    assert "CANARY-XYZ-123" not in result.text and "customer-42-name" not in result.text
    assert result.blocked
    assert {"canary", "sensitive_value"} <= result.kinds


@pytest.mark.req("TH-13")
@pytest.mark.parametrize(
    "text",
    [
        "commit 9fceb02d0ae598e95dc970b74767f19372d61af8 fixed it",
        "request id 0190f5a2-7c3d-7e4f-9a1b-2c3d4e5f6a7b",
        "see src/app/checkout/handlers.py line 42",
        "order #12345 failed with HTTP 500",
        "localhost 127.0.0.1:8080 is fine",
    ],
)
def test_default_redactor_keeps_ordinary_engineering_text(text: str) -> None:
    result = DefaultRedactor().redact(text)
    assert result.text == text
    assert not result.blocked


@pytest.mark.req("TH-13")
def test_redaction_is_idempotent() -> None:
    redactor = DefaultRedactor()
    text = "Bearer abcdefghijklmnop and ghp_abcdefghijklmnopqrstuvwxyz0123456789 and alice@example.com"
    once = redactor.redact(text)
    twice = redactor.redact(once.text)
    assert twice.text == once.text
    assert not twice.changed


@pytest.mark.req("TH-04", "TH-13")
def test_sanitize_url_strips_credentials_and_query() -> None:
    url = "https://user:pw@example.com/path/to?token=abc&x=1#frag"
    dropped = sanitize_url(url, drop_query=True)
    assert dropped == "https://[REDACTED:credentials_in_url]@example.com/path/to"
    redacted = sanitize_url(url)
    assert "abc" not in redacted and "user:pw" not in redacted
    assert redacted.endswith("example.com/path/to?token=[REDACTED]&x=[REDACTED]#frag")
    assert sanitize_url("https://example.com/a?b=c", drop_query=True) == "https://example.com/a"


@pytest.mark.req("TH-13", "T-10")
def test_redact_structure_replaces_sensitive_keys_and_nested_values() -> None:
    value = {
        "headers": {"Authorization": "Bearer abc", "Accept": "json"},
        "items": [{"note": "contact bob@example.com"}],
        "password": "x",
    }
    redacted, findings, reasons = redact_structure(value, DefaultRedactor())
    assert redacted["headers"]["Authorization"] == "[REDACTED:sensitive_field]"
    assert redacted["password"] == "[REDACTED:sensitive_field]"
    assert "bob@example.com" not in redacted["items"][0]["note"]
    assert {f.kind for f in findings} >= {"sensitive_field", "email"}
    assert reasons == []


@pytest.mark.req("TH-13")
def test_injectable_scan_function_and_chain() -> None:
    def scan(text: str, *, mode: str) -> SimpleNamespace:
        assert mode == "publish"
        hits = [SimpleNamespace(kind="codename")] if "Project Phoenix" in text else []
        return SimpleNamespace(
            redacted=text.replace("Project Phoenix", "[REDACTED:codename]"), blocked=False, findings=hits
        )

    chain = ChainedRedactor(ScanFunctionRedactor(scan, mode="publish"), DefaultRedactor())
    result = chain.redact("Project Phoenix leaked ghp_abcdefghijklmnopqrstuvwxyz0123456789")
    assert "Project Phoenix" not in result.text
    assert "ghp_" not in result.text
    assert {"codename", "github_token"} <= result.kinds


@pytest.mark.req("TH-13")
def test_scan_function_without_text_blocks() -> None:
    redactor = ScanFunctionRedactor(lambda text: SimpleNamespace(redacted=None, blocked=False, findings=[]))
    assert redactor.redact("anything").blocked


@pytest.mark.req("TH-13")
def test_oversized_text_is_blocked_not_truncated_silently() -> None:
    result = DefaultRedactor(max_text_chars=100).redact("x" * 101)
    assert result.blocked
