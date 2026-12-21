# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json

import pytest

from bugclone_dependencies.egress import check_upstream
from bugclone_dependencies.manifests import list_dependency_adapters, require_capabilities
from bugclone_dependencies.sanitize import (
    REDACTED,
    SanitizeReport,
    sanitize_headers,
    sanitize_json,
    sanitize_query,
    sanitize_text,
    strip_redacted,
)
from bugclone_domain.enums import SupportLevel
from bugclone_domain.errors import BackendUnavailableError, PolicyDeniedError
from bugclone_domain.models.platform import AdapterManifest, CapabilityReport

CANARY = "bcx_canary_" + "7f3a9c"
CARD = "4111 1111 1111 1111"  # published test PAN (Luhn-valid)


@pytest.mark.req("TH-05", "T-10")
def test_sanitizer_redacts_secrets_and_reports_counts_only() -> None:
    report = SanitizeReport()
    body = {
        "user": {"email": "jane.doe@example.org", "password": "hunter2", "api_token": "abc"},
        "note": f"Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.c2lnbmF0dXJl and {CANARY}",
        "card": CARD,
        "order_no": "1234 5678 9012 3456",  # not Luhn-valid: kept
        "dsn": "postgres://app:pw@db.internal:5432/shop",
        "nested": [{"secret": "x"}, {"ok": 1}],
    }
    out = sanitize_json(body, report)
    dumped = json.dumps(out)
    for leaked in ("jane.doe", "hunter2", CANARY, "4111", "app:pw", "eyJhbGci"):
        assert leaked not in dumped
    assert out["user"]["password"] == REDACTED and out["nested"][0]["secret"] == REDACTED
    assert out["order_no"] == "1234 5678 9012 3456" and out["nested"][1] == {"ok": 1}
    assert report.total >= 7
    assert all(isinstance(v, int) for v in report.redactions.values())
    assert sanitize_text("AKIAABCDEFGHIJKLMNOP", report).startswith("[REDACTED:")


@pytest.mark.req("TH-05", "TH-13")
def test_header_allowlist_query_redaction_and_strip() -> None:
    report = SanitizeReport()
    headers = sanitize_headers(
        [("Authorization", "Bearer x"), ("Cookie", "sid=1"), ("Content-Type", "application/json"), ("X-Api-Key", "k")],
        report,
    )
    assert headers == {"content-type": "application/json"} and report.dropped_headers == 3
    query = sanitize_query([("page", "2"), ("access_token", "t0k"), ("q", "jane.doe@example.org")], report)
    assert query["page"] == "2" and query["access_token"] == REDACTED and "jane" not in query["q"]
    stripped = strip_redacted({"a": REDACTED, "b": {"c": "[REDACTED:email]", "d": 1}, "e": [1, REDACTED], "f": "ok"})
    assert stripped == {"b": {"d": 1}, "f": "ok"}


@pytest.mark.req("TH-04", "TH-08", "T-06")
def test_egress_allowlist_and_metadata_denial() -> None:
    assert check_upstream("http://127.0.0.1:8080/api", ["127.0.0.1:8080"]) == "http://127.0.0.1:8080"
    upstream = check_upstream("https://api.sandbox.example/v1", ["*.sandbox.example"], resolve=False)
    assert upstream == "https://api.sandbox.example:443"
    cases = {
        "ftp://127.0.0.1/": "scheme",
        "http://user:pw@127.0.0.1/": "userinfo",
        "http://10.0.0.5/": "not_allowlisted",
        "http://127.0.0.1:9999/": "not_allowlisted",
        "http://metadata.google.internal/computeMetadata/v1/": "metadata",
        "http://169.254.169.254/latest/meta-data/": "link_local",
        "http://[fd00:ec2::254]/": "link_local",
        "http://sandbox.example/": "not_allowlisted",
    }
    allow = [
        "127.0.0.1:8080",
        "10.0.0.6",
        "169.254.169.254",
        "fd00:ec2::254",
        "metadata.google.internal",
        "*.sandbox.example",
    ]
    for url, reason in cases.items():
        with pytest.raises(PolicyDeniedError) as exc:
            check_upstream(url, allow)
        assert exc.value.details["reason"] == reason, url


@pytest.mark.req("FP-01")
def test_manifests_are_valid_and_complete() -> None:
    manifests = list_dependency_adapters()
    names = [m.name for m in manifests]
    assert names == ["http-virtualizer", "fault-proxy", "redis", "rabbitmq", "kafka", "event-oracle", "flaky-lab"]
    for m in manifests:
        AdapterManifest.model_validate(m.model_dump())
        assert m.version == "0.9.0" and m.supported_features and m.unsupported_features
    redis = next(m for m in manifests if m.name == "redis")
    assert redis.tested_versions["image"] == "redis:7.4-alpine"
    assert "latest" not in json.dumps([m.model_dump(mode="json") for m in manifests])

    ok = CapabilityReport(component="redis", level=SupportLevel.SUPPORTED, detail="ok")
    require_capabilities([ok])
    blocked = CapabilityReport(component="kafka", level=SupportLevel.BLOCKED, detail="down", remediation="start it")
    with pytest.raises(BackendUnavailableError) as exc:
        require_capabilities([ok, blocked])
    assert exc.value.details["remediation"] == "start it"
