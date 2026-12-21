# SPDX-License-Identifier: Apache-2.0
"""Typed SHA-256 digests are fingerprints, not secrets; ``key=value`` secrets nested in quoted or
chained values are found like the bare pair; reserved e-mail domains (INTERFACES 7, NFR-29)."""

from __future__ import annotations

import hashlib

import pytest

from bugclone_domain.enums import FindingKind
from bugclone_privacy import report_reserved_email_domains, scan_json, scan_text

DIGEST = hashlib.sha256(b"synthetic manifest").hexdigest()


@pytest.mark.req("FR-05", "TH-05")
@pytest.mark.parametrize(
    "text",
    [
        f"manifest_hash={DIGEST}",
        f"snapshot_sha256: {DIGEST}",
        f"snapshot_sha256: sha256:{DIGEST}",
        f'image_digest="sha256:{DIGEST}"',
        f"token_hash={DIGEST}",
        f'{{"token_count": 3, "app_spec_hash": "{DIGEST}"}}',
        f'{{"note": "ok", "secret_digest": "{DIGEST}"}}',
    ],
)
def test_typed_sha256_digests_are_not_secrets(text: str) -> None:
    result = scan_text(text)
    assert result.findings == []
    assert result.redacted == text
    assert result.blocked is False


@pytest.mark.req("FR-05", "TH-05")
def test_digest_exemption_is_narrow() -> None:
    # Upper-case hex, other lengths and non-digest names keep the high-entropy rule.
    assert FindingKind.HIGH_ENTROPY in scan_text(f"manifest_hash={DIGEST.upper()}").kinds()
    assert FindingKind.HIGH_ENTROPY in scan_text(f"manifest_hash={DIGEST[:40]}x9Q").kinds()
    assert FindingKind.API_KEY in scan_text(f"signing_key={DIGEST}").kinds()
    # An unsalted SHA-256 of a password can be brute-forced: it stays a password finding.
    result = scan_text(f"password_hash={DIGEST}")
    assert FindingKind.PASSWORD in result.kinds() and DIGEST not in result.redacted


@pytest.mark.req("FR-05", "TH-05")
def test_scan_json_keeps_typed_digests_and_redacts_secrets() -> None:
    result = scan_json(
        {"manifest_hash": DIGEST, "token_hash": DIGEST, "password_sha256": DIGEST, "nonce": "aB3dE5fG7hJ9kL1mN3pQ"}
    )
    assert result.redacted == {
        "manifest_hash": DIGEST,
        "token_hash": DIGEST,
        "password_sha256": "[REDACTED:password]",
        "nonce": "[REDACTED:secret]",
    }


@pytest.mark.req("FR-05", "TH-05")
@pytest.mark.parametrize(
    ("text", "secret", "kind"),
    [
        ('{"text": "reading sessionid=abcdef1234567890"}', "abcdef1234567890", FindingKind.TOKEN),
        ("{'msg': 'retry with api_key=Zx81Qw7Lp0Rt'}", "Zx81Qw7Lp0Rt", FindingKind.API_KEY),
        ('{"msg": "note: password=hunter2x and more"}', "hunter2x", FindingKind.PASSWORD),
        ("note: password=hunter2x and more", "hunter2x", FindingKind.PASSWORD),
        ('{"outer": "{\\"inner\\": \\"token=tk_51Hx9QwErTy\\"}"}', "tk_51Hx9QwErTy", FindingKind.TOKEN),
    ],
)
def test_key_value_secret_nested_in_quoted_or_chained_value(text: str, secret: str, kind: FindingKind) -> None:
    result = scan_text(text)
    assert kind in result.kinds()
    assert secret not in result.redacted
    assert result.blocked is True


@pytest.mark.req("FR-05", "NFR-29")
def test_reserved_email_domains_are_fictional_unless_switched() -> None:
    text = "contact jane.roe@example.com or ops@shop.test"
    assert scan_text(text).findings == []
    with report_reserved_email_domains():
        result = scan_text(text)
    assert [f.kind for f in result.findings] == [FindingKind.EMAIL, FindingKind.EMAIL]
    assert scan_text(text).findings == []  # the switch is scoped to the block
