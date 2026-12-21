# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
from collections.abc import AsyncIterator

import httpx
import pytest
import respx

from bugclone_domain.enums import ConfidenceClass, FactKind
from bugclone_integrations.errors import IntegrationPolicyError, IntegrationValidationError, WebhookPayloadError
from bugclone_integrations.providers.sentry import SentryClient
from bugclone_integrations.sentry_events import import_sentry_event, sanitize_sentry_event, sentry_observations

API = "https://sentry.io/api/0"
TRACE_ID = "4bf92f3577b34da6a3ce929d0e0e4736"

RAW_EVENT = {
    "event_id": "9f1c7c4e2b3a4d5e8f6a7b8c9d0e1f2a",
    "title": "ZeroDivisionError: division by zero",
    "level": "error",
    "platform": "python",
    "timestamp": "2026-12-01T10:00:00Z",
    "exception": {
        "values": [
            {
                "type": "ZeroDivisionError",
                "value": "division by zero for user carol@example.com",
                "stacktrace": {
                    "frames": [
                        {"filename": "django/core/handlers.py", "function": "inner", "lineno": 10, "in_app": False},
                        {
                            "filename": "shop/cart.py",
                            "function": "average",
                            "lineno": 42,
                            "in_app": True,
                            "vars": {"password": "hunter2", "items": "[]"},
                            "context_line": "return total / count",
                        },
                    ]
                },
                "mechanism": {"type": "generic", "handled": False},
            }
        ]
    },
    "request": {
        "method": "POST",
        "url": "https://shop.example/api/cart/average?session=abc123",
        "headers": {"Authorization": "Bearer secret-token", "Cookie": "sid=1"},
        "data": {"card": "4111111111111111"},
        "cookies": "sid=1",
    },
    "user": {"email": "carol@example.com", "ip_address": "203.0.113.9"},
    "tags": [["environment", "prod"], ["release", "shop@1.2.3"], ["customer_name", "Carol"]],
    "contexts": {"trace": {"trace_id": TRACE_ID, "span_id": "00f067aa0ba902b7", "op": "http.server"}},
    "breadcrumbs": {
        "values": [
            {
                "category": "http",
                "type": "http",
                "data": {"method": "GET", "url": "https://api.example/x?k=v", "status_code": 200},
            },
            {
                "category": "http",
                "type": "http",
                "data": {"method": "POST", "url": "https://pay.example/charge?token=t", "status_code": 502},
            },
        ]
    },
    "server_name": "prod-web-7.internal",
    "extra": {"db_password": "x"},
}


@pytest.mark.req("FP-22", "T-10", "TH-13")
def test_sentry_event_sanitized_document_drops_sensitive_fields() -> None:
    document, findings = sanitize_sentry_event(RAW_EVENT)
    text = json.dumps(document)
    for leaked in (
        "hunter2",
        "secret-token",
        "4111111111111111",
        "carol@example.com",
        "203.0.113.9",
        "abc123",
        "prod-web-7",
        "Carol",
        "db_password",
        "sid=1",
        "context_line",
        "return total / count",
    ):
        assert leaked not in text, leaked
    assert document["request"] == {"method": "POST", "url_path": "/api/cart/average"}
    assert document["tags"] == {"environment": "prod", "release": "shop@1.2.3"}
    assert document["breadcrumbs"][1]["data"] == {"method": "POST", "status_code": 502, "url": "/charge"}
    frames = document["exception"]["values"][0]["stacktrace"]["frames"]
    assert frames[-1] == {
        "filename": "shop/cart.py",
        "module": None,
        "function": "average",
        "lineno": 42,
        "colno": None,
        "in_app": True,
    }
    assert "email" in {f.kind for f in findings}


@pytest.mark.req("FP-22", "FR-38")
def test_sentry_observations_with_locators() -> None:
    document, _ = sanitize_sentry_event(RAW_EVENT)
    observations = sentry_observations(document, case_id="case_1", artifact_id="art_1")
    texts = [o.text_sanitized for o in observations]
    assert texts[0].startswith("Sentry exception ZeroDivisionError")
    assert "shop/cart.py:42 in average" in texts[0]
    assert any("Failing request: POST /api/cart/average" in t for t in texts)
    assert any("-> 502" in t for t in texts)
    assert any(TRACE_ID in t for t in texts)
    for obs in observations:
        assert obs.fact_kind == FactKind.OBSERVED and obs.confidence_class == ConfidenceClass.LIKELY
        assert obs.locator is not None and obs.locator.kind == "jsonpath" and obs.source_artifact_id == "art_1"
    assert observations[0].locator.jsonpath == "$.exception.values[0]"

    unanchored = sentry_observations(document, case_id="case_1")
    assert all(o.fact_kind == FactKind.REPORTED and o.locator is None for o in unanchored)


@pytest.mark.req("FP-22")
def test_offline_import_of_api_shaped_event_and_webhook_envelope() -> None:
    api_event = {
        "eventID": "abc",
        "title": "TypeError",
        "entries": [
            {
                "type": "exception",
                "data": {
                    "values": [
                        {
                            "type": "TypeError",
                            "value": "x is undefined",
                            "stacktrace": {"frames": [{"filename": "app.js", "lineNo": 3, "inApp": True}]},
                        }
                    ]
                },
            },
            {"type": "request", "data": {"method": "GET", "url": "https://web.example/page?q=1"}},
        ],
        "tags": [{"key": "browser", "value": "Chrome 120"}],
    }
    document, observations, _ = import_sentry_event(json.dumps(api_event).encode(), case_id="case_2")
    assert document["exception"]["values"][0]["stacktrace"]["frames"][0]["lineno"] == 3
    assert document["request"]["url_path"] == "/page"
    assert observations and observations[0].text_sanitized.startswith("Sentry exception TypeError")

    envelope = {"data": {"event": {"event_id": "e1", "message": "Out of memory", "level": "fatal"}}}
    document, observations, _ = import_sentry_event(envelope, case_id="case_3")
    assert document["message"] == "Out of memory"
    assert observations[0].text_sanitized == "Sentry message: Out of memory"

    with pytest.raises(WebhookPayloadError):
        import_sentry_event(b"not json", case_id="case_4")


@pytest.fixture
async def sentry(make_client) -> AsyncIterator[SentryClient]:
    client = make_client(SentryClient, {"organization": "acme", "projects": ["shop"]}, secret_ref="env:SENTRY_TOKEN_T")
    yield client
    await client.aclose()


@pytest.mark.req("FP-22", "FT-17")
async def test_sentry_issue_import_with_latest_event(sentry, tokens) -> None:
    issue = {
        "id": "1234",
        "shortId": "SHOP-1A",
        "title": "ZeroDivisionError: division by zero",
        "culprit": "shop.cart in average",
        "level": "error",
        "status": "unresolved",
        "count": "57",
        "userCount": 9,
        "permalink": "https://acme.sentry.io/issues/1234/?referrer=webhook",
        "firstSeen": "2026-11-30T10:00:00Z",
        "lastSeen": "2026-12-01T10:00:00Z",
        "project": {"slug": "shop"},
    }
    async with respx.mock(base_url=API, assert_all_called=True) as mock:
        route = mock.get("/organizations/acme/issues/1234/").mock(return_value=httpx.Response(200, json=issue))
        mock.get("/organizations/acme/issues/1234/events/latest/").mock(
            return_value=httpx.Response(200, json=RAW_EVENT)
        )
        imported = await sentry.import_issue("1234")
    assert route.calls.last.request.headers["authorization"] == f"Bearer {tokens['SENTRY_TOKEN_T']}"
    issue_out = imported.issue
    assert issue_out.key == "SHOP-1A" and issue_out.url == "https://acme.sentry.io/issues/1234/"
    assert "Events: 57" in issue_out.body_sanitized
    assert {e.kind for e in issue_out.evidence} == {"sentry_event", "trace"}
    assert imported.event is not None and imported.event["issue_id"] == "1234"
    observations = imported.observations(case_id="case_9", artifact_id="art_9")
    assert observations and all(o.source_artifact_id == "art_9" for o in observations)

    draft, _ = await _import_case(sentry, issue)
    assert draft.case.idempotency_key == "import:sentry:1234"


async def _import_case(sentry: SentryClient, issue: dict):
    async with respx.mock(base_url=API) as mock:
        mock.get("/organizations/acme/issues/1234/").mock(return_value=httpx.Response(200, json=issue))
        mock.get("/organizations/acme/issues/1234/events/latest/").mock(
            return_value=httpx.Response(200, json=RAW_EVENT)
        )
        return await sentry.import_case("1234")


@pytest.mark.req("FP-22", "FT-17")
async def test_sentry_project_allowlist_and_id_validation(sentry) -> None:
    async with respx.mock(base_url=API) as mock:
        mock.get("/organizations/acme/issues/77/").mock(
            return_value=httpx.Response(200, json={"id": "77", "project": {"slug": "billing"}})
        )
        with pytest.raises(IntegrationPolicyError):
            await sentry.import_issue("77")
    with pytest.raises(IntegrationValidationError):
        await sentry.import_issue("../etc")


@pytest.mark.req("FP-22", "FT-17")
async def test_sentry_connection_test(sentry) -> None:
    async with respx.mock(base_url=API) as mock:
        mock.get("/organizations/acme/").mock(return_value=httpx.Response(200, json={"slug": "acme"}))
        assert (await sentry.test_connection()).ok
    async with respx.mock(base_url=API) as mock:
        mock.get("/organizations/acme/").mock(return_value=httpx.Response(401))
        result = await sentry.test_connection()
    assert not result.ok
