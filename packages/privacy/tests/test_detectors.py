# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import base64
import json
import re

import pytest

from bugclone_domain.enums import FindingKind
from bugclone_privacy import (
    CANARY_PATTERN,
    excerpt_hash,
    make_canary,
    redact_text,
    scan_text,
    set_excerpt_hash_key,
)

# Synthetic secrets only: shapes of real formats, values invented for tests.
SECRET_SAMPLES: list[tuple[str, str, FindingKind]] = [
    ("aws key AKIAQWERTYUIOPASDFGH in config", "AKIAQWERTYUIOPASDFGH", FindingKind.API_KEY),
    (
        "aws_secret_access_key = Zm9vYmFyYmF6cXV4MTIzNDU2Nzg5MGFiY2RlZmdo",
        "Zm9vYmFyYmF6cXV4MTIzNDU2Nzg5MGFiY2RlZmdo",
        FindingKind.API_KEY,
    ),
    (
        "gh token ghp_A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8",
        "ghp_A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8",
        FindingKind.TOKEN,
    ),
    (
        "pat github_pat_11ABCDEFG0123456789_abcdefghijklmnop",
        "github_pat_11ABCDEFG0123456789_abcdefghijklmnop",
        FindingKind.TOKEN,
    ),
    ("gitlab glpat-Zx9Yw8Vu7Ts6Rq5Po4Nm", "glpat-Zx9Yw8Vu7Ts6Rq5Po4Nm", FindingKind.TOKEN),
    ("slack xoxb-123456789012-abcdefABCDEF", "xoxb-123456789012-abcdefABCDEF", FindingKind.TOKEN),
    (
        "jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ0ZXN0In0.c2lnbmF0dXJlLXZhbHVl here",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ0ZXN0In0.c2lnbmF0dXJlLXZhbHVl",
        FindingKind.TOKEN,
    ),
    ("db=postgresql://app_user:Sup3rS3cret@db:5432/app", "Sup3rS3cret", FindingKind.CONNECTION_STRING),
    ("see https://deploy:Pa55w0rdX@git.internal.test/repo.git", "Pa55w0rdX", FindingKind.PASSWORD),
    ("Authorization: Basic ZGVtbzpkZW1vMTIz", "ZGVtbzpkZW1vMTIz", FindingKind.AUTH_HEADER),
    (
        "Cookie: sid=8f14e45fceea167a5a36dedd4bea2543; theme=dark",
        "8f14e45fceea167a5a36dedd4bea2543",
        FindingKind.COOKIE,
    ),
    ("Set-Cookie: auth=QWERTY123456; Path=/; HttpOnly", "QWERTY123456", FindingKind.COOKIE),
    ("Server=sql1;Database=shop;User Id=sa;Password=Tr0ub4dor&3x;", "Tr0ub4dor&3x", FindingKind.CONNECTION_STRING),
    ('{"password": "correct horse battery"}', "correct horse battery", FindingKind.PASSWORD),
    ("DB_PASSWORD=hunter2hunter2", "hunter2hunter2", FindingKind.PASSWORD),
    ("X-Api-Key: k_9f8e7d6c5b4a", "k_9f8e7d6c5b4a", FindingKind.API_KEY),
    ("run --password=OpenSesame42 now", "OpenSesame42", FindingKind.PASSWORD),
    ("<password>Xyzzy-Plugh-9</password>", "Xyzzy-Plugh-9", FindingKind.PASSWORD),
    ("stripe sk_live_4eC39HqLyjWDarjtT1zdp7dc", "sk_live_4eC39HqLyjWDarjtT1zdp7dc", FindingKind.API_KEY),
]


@pytest.mark.req("FR-05", "TH-05", "T-10", "FR-33")
@pytest.mark.parametrize(("text", "secret", "kind"), SECRET_SAMPLES)
def test_secret_detectors_redact_and_block(text: str, secret: str, kind: FindingKind) -> None:
    result = scan_text(text)
    assert secret not in result.redacted
    assert result.blocked is True
    assert kind in result.kinds()
    assert "[REDACTED:" in result.redacted


@pytest.mark.req("FR-05", "TH-05")
def test_pem_private_key_block_is_removed_entirely() -> None:
    body = "MIIEowIBAAKCAQEAsyntheticKeyMaterialOnlyForTests0123456789"
    text = f"key:\n-----BEGIN OPENSSH PRIVATE KEY-----\n{body}\n-----END OPENSSH PRIVATE KEY-----\ndone"
    result = scan_text(text)
    assert body not in result.redacted
    assert "BEGIN OPENSSH" not in result.redacted
    assert result.redacted.endswith("done")
    assert result.kinds() == {FindingKind.PRIVATE_KEY}


@pytest.mark.req("FR-05", "TH-05")
def test_truncated_pem_block_is_redacted_to_end() -> None:
    text = "-----BEGIN RSA PRIVATE KEY-----\nMIIBOgIBAAJBAKj34GkxFhD90vcNLYLInFEX6Ppy1tPf9Cnzj4p4WGeKLs1Pt8Qu"
    result = scan_text(text)
    assert "MIIBOg" not in result.redacted


PII_SAMPLES: list[tuple[str, str, FindingKind, str]] = [
    ("mail jane.roe@example.com now", "jane.roe@example.com", FindingKind.EMAIL, "email"),
    ("call +44 20 7946 0958 today", "+44 20 7946 0958", FindingKind.PHONE, "phone"),
    ("call (212) 555-0187 today", "(212) 555-0187", FindingKind.PHONE, "phone"),
    ("card 4111 1111 1111 1111 exp", "4111 1111 1111 1111", FindingKind.CARD_NUMBER, "card_number"),
    ("card 5555-5555-5555-4444 exp", "5555-5555-5555-4444", FindingKind.CARD_NUMBER, "card_number"),
    ("iban GB82 WEST 1234 5698 7654 32 ok", "GB82 WEST 1234 5698 7654 32", FindingKind.BANK_ACCOUNT, "iban"),
    ("ssn 078-05-1120 on file", "078-05-1120", FindingKind.NATIONAL_ID, "national_id"),
    ("passport no: X12345678 seen", "X12345678", FindingKind.NATIONAL_ID, "national_id"),
    ("client 8.8.4.4 connected", "8.8.4.4", FindingKind.IP_ADDRESS, "ip_address"),
    ("client 2606:4700:4700::1111 connected", "2606:4700:4700::1111", FindingKind.IP_ADDRESS, "ip_address"),
]


@pytest.mark.req("FR-05", "TH-05", "NFR-24")
@pytest.mark.parametrize(("text", "value", "kind", "label"), PII_SAMPLES)
@pytest.mark.usefixtures("reserved_emails_reported")
def test_pii_detectors_use_typed_placeholders(text: str, value: str, kind: FindingKind, label: str) -> None:
    result = scan_text(text)
    assert value not in result.redacted
    assert f"[REDACTED:{label}]" in result.redacted
    assert kind in result.kinds()
    assert result.blocked is False  # personal data needs review, it does not hard-block


NEGATIVE_SAMPLES = [
    "user1@example.com and qa@shop.test are fictional",
    "card 4111 1111 1111 1112 fails Luhn",
    "internal 10.0.0.12, loopback 127.0.0.1, docs 192.0.2.10",
    "User-Agent: Mozilla/5.0 Chrome/120.0.0.0 Safari/537.36",
    "released 2024-01-15 at 12:30:45 build 1.2.3.4567",
    "order ORD-1234-5678-9012 shipped 18 of 15 ordered",
    "max_tokens=1000 token_type=bearer password_reset_url=/reset",
    "Basic authentication failed for request",
    "trace 0190f3c2-7a4b-7c3d-9e8f-0123456789ab",
]


@pytest.mark.req("FR-05")
@pytest.mark.parametrize("text", NEGATIVE_SAMPLES)
def test_no_false_positives_on_benign_text(text: str) -> None:
    result = scan_text(text)
    assert result.findings == []
    assert result.redacted == text


@pytest.mark.req("T-10", "FR-05")
def test_make_canary_shapes_and_detection_without_registration() -> None:
    token = make_canary()
    assert re.fullmatch(r"bcx_canary_[0-9a-f]{32}", token)
    assert make_canary() != token
    email = make_canary("email")
    assert email.endswith("@canary.invalid") and CANARY_PATTERN.search(email)
    url = make_canary("url")
    assert CANARY_PATTERN.search(url)
    with pytest.raises(ValueError):
        make_canary("unknown")
    for planted in (token, email, url):
        result = scan_text(f"glued{planted}glued")
        assert CANARY_PATTERN.search(result.redacted) is None
        assert FindingKind.CANARY in result.kinds()
        assert result.blocked


@pytest.mark.req("T-10", "FR-05", "FR-33")
def test_explicit_canaries_and_sensitive_values_exact_match() -> None:
    canary = "my-custom-canary-value"
    sensitive = "Acme Order 77812 for Rowena"
    text = f"log: {canary.upper()} / {sensitive} / tail"
    result = scan_text(text, canaries=[canary], sensitive_values=[sensitive, "ab"])
    assert canary.upper() not in result.redacted
    assert sensitive not in result.redacted
    assert "[REDACTED:sensitive_value]" in result.redacted
    assert {FindingKind.CANARY, FindingKind.SENSITIVE_OVERLAP} <= result.kinds()
    assert any("shorter than" in n for n in result.notes)
    assert result.blocked


@pytest.mark.req("TH-05", "T-10")
def test_base64_blob_with_secret_is_redacted() -> None:
    canary = make_canary()
    inner = f'{{"api_key": "{canary}"}}'
    blob = base64.b64encode(inner.encode()).decode()
    urlsafe = base64.urlsafe_b64encode(b"password=correct-horse-staple!").decode().rstrip("=")
    result = scan_text(f"payload={blob} other {urlsafe}")
    assert blob not in result.redacted
    assert urlsafe not in result.redacted
    assert any(f.rule.startswith("base64:") for f in result.findings)


@pytest.mark.req("TH-05")
def test_url_query_and_fragment_parameters() -> None:
    text = (
        "GET https://api.shop.io/v1/cb?code=AbC123xyz&page=2&next=https%3A%2F%2Fx.io%2F%3Ftoken%3Dsecret99#id_token=eyz"
    )
    result = scan_text(text)
    assert "AbC123xyz" not in result.redacted
    assert "secret99" not in result.redacted
    assert "eyz" not in result.redacted.split("#", 1)[1]
    assert "page=2" in result.redacted


@pytest.mark.req("TH-05", "FR-05")
def test_findings_carry_hash_not_excerpt() -> None:
    secret = "ghp_Q1w2E3r4T5y6U7i8O9p0A1s2D3f4G5h6J7k8"
    result = scan_text(f"token {secret}")
    dumped = json.dumps([f.model_dump(mode="json") for f in result.findings])
    assert secret not in dumped
    finding = result.findings[0]
    assert finding.excerpt_hash.startswith("hmac-sha256:")
    assert finding.excerpt_hash == excerpt_hash(secret)
    assert finding.location == "L1:C7"


@pytest.mark.req("TH-05")
def test_excerpt_hash_key_rotation() -> None:
    before = excerpt_hash("value")
    set_excerpt_hash_key(b"k" * 32)
    try:
        assert excerpt_hash("value") != before
        assert excerpt_hash("value") == excerpt_hash("value")
    finally:
        set_excerpt_hash_key(b"z" * 32)
    with pytest.raises(ValueError):
        set_excerpt_hash_key(b"short")


@pytest.mark.req("FR-05")
@pytest.mark.usefixtures("reserved_emails_reported")
def test_multiline_locations_and_redact_text_helper() -> None:
    text = "line one\nsecond line with bob@corp.test\n"
    result = scan_text(text)
    assert result.findings[0].location == "L2:C18"
    assert redact_text(text) == "line one\nsecond line with [REDACTED:email]\n"


@pytest.mark.req("FR-05", "TH-05")
def test_authorization_scheme_inside_log_line() -> None:
    text = "request headers={'Authorization': 'Bearer abcdef0123456789xyz', 'Accept': 'json'}"
    result = scan_text(text)
    assert "abcdef0123456789xyz" not in result.redacted
    assert "'Accept': 'json'" in result.redacted
