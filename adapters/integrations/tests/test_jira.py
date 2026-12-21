# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import base64
import json
from collections.abc import AsyncIterator

import httpx
import pytest
import respx

from bugclone_integrations.errors import IntegrationPolicyError, IntegrationValidationError
from bugclone_integrations.providers.jira import COMMENT_PROPERTY_KEY, JiraClient
from bugclone_integrations.publisher import InMemoryApprovalLedger, IssueCommentTarget, Publisher
from bugclone_integrations.rendering import (
    BulletsBlock,
    CodeBlock,
    Fact,
    FactsBlock,
    LinkBlock,
    ParagraphBlock,
    ReportDocument,
    adf_to_text,
    render_adf,
)

SITE = "https://acme.atlassian.net"


def _adf(*paragraphs: list[dict]) -> dict:
    return {"version": 1, "type": "doc", "content": [{"type": "paragraph", "content": p} for p in paragraphs]}


ISSUE = {
    "id": "10042",
    "key": "SHOP-42",
    "fields": {
        "summary": "Cart total wrong",
        "description": _adf(
            [{"type": "text", "text": "Expected: total 10.00"}],
            [{"type": "text", "text": "Actual: total 9.99"}],
            [
                {"type": "text", "text": "see "},
                {
                    "type": "text",
                    "text": "this log",
                    "marks": [{"type": "link", "attrs": {"href": "https://logs.example/view?id=1"}}],
                },
                {"type": "mention", "attrs": {"id": "abc", "text": "@Alice Smith"}},
            ],
        ),
        "labels": ["bugclone"],
        "status": {"name": "To Do"},
        "project": {"key": "SHOP"},
        "created": "2026-12-01T10:00:00.000+0000",
        "attachment": [
            {
                "id": "555",
                "filename": "har.json",
                "mimeType": "application/json",
                "size": 1234,
                "content": f"{SITE}/rest/api/3/attachment/content/555",
            }
        ],
        "comment": {
            "comments": [
                {"id": "1", "body": _adf([{"type": "text", "text": "Happens on Safari only"}]), "created": "2026-12-01"}
            ]
        },
    },
}


@pytest.fixture
async def jira(make_client) -> AsyncIterator[JiraClient]:
    client = make_client(
        JiraClient,
        {"site_url": SITE, "email": "bot@acme.test", "projects": ["SHOP"]},
        secret_ref="env:JIRA_TOKEN_T",
    )
    yield client
    await client.aclose()


@pytest.fixture
def publisher(now) -> Publisher:
    return Publisher(clock=lambda: now, ledger=InMemoryApprovalLedger())


@pytest.mark.req("FP-21", "FR-42", "TH-01")
async def test_jira_issue_import_from_adf(jira, tokens) -> None:
    async with respx.mock(base_url=SITE, assert_all_called=True) as mock:
        route = mock.get("/rest/api/3/issue/SHOP-42").mock(return_value=httpx.Response(200, json=ISSUE))
        draft = await jira.import_case("SHOP-42", include_comments=True)
    request = route.calls.last.request
    expected_auth = base64.b64encode(f"bot@acme.test:{tokens['JIRA_TOKEN_T']}".encode()).decode()
    assert request.headers["authorization"] == f"Basic {expected_auth}"
    assert "attachment" in request.url.params["fields"]

    case = draft.case
    assert case.title == "Cart total wrong"
    assert case.expected is not None and case.expected.text == "total 10.00"
    assert case.observed is not None and case.observed.text == "total 9.99"
    assert "Alice" not in case.description  # mentions are dropped from imported text
    assert "Happens on Safari only" in case.description
    attachment = next(e for e in draft.evidence if e.kind == "attachment")
    assert attachment.fetchable and attachment.provider_attachment_id == "555"
    assert attachment.size_bytes == 1234 and attachment.label == "har.json"
    link = next(e for e in draft.evidence if e.kind == "external_link")
    assert link.url == "https://logs.example/view" and not link.fetchable
    assert draft.provenance.url == f"{SITE}/browse/SHOP-42"


@pytest.mark.req("FP-21", "FT-17")
async def test_jira_key_validation_and_allowlist(jira) -> None:
    async with respx.mock(base_url=SITE, assert_all_mocked=True) as mock:
        with pytest.raises(IntegrationValidationError):
            await jira.import_issue("not a key")
        with pytest.raises(IntegrationPolicyError):
            await jira.import_issue("OPS-1")
        assert mock.calls.call_count == 0


@pytest.mark.req("FP-21")
def test_jira_settings_require_email_for_basic_auth(make_client) -> None:
    with pytest.raises(IntegrationValidationError) as info:
        make_client(JiraClient, {"site_url": SITE}, secret_ref="env:JIRA_TOKEN_T")
    assert "email" in str(info.value.details)
    with pytest.raises(IntegrationValidationError):
        make_client(JiraClient, {"site_url": "http://acme.atlassian.net", "email": "a@b.c"}, secret_ref="env:X_T")


@pytest.mark.req("FP-21")
def test_adf_rendering_round_trip_and_escaping() -> None:
    doc = ReportDocument(
        title="BugClone report",
        blocks=[
            ParagraphBlock(text="Verdict: VERIFIED_REPRODUCTION"),
            FactsBlock(facts=[Fact(label="Replays", value="3/3")]),
            BulletsBlock(items=["no secrets", "synthetic data"]),
            CodeBlock(text="assert total == 10", language="python"),
            LinkBlock(text="Run", url="https://bugclone.test/runs/1"),
        ],
    )
    adf = render_adf(doc)
    assert adf["version"] == 1 and adf["type"] == "doc"
    types = [node["type"] for node in adf["content"]]
    assert types[0] == "heading" and "codeBlock" in types and "bulletList" in types
    text = adf_to_text(adf)
    for fragment in ("BugClone report", "Replays: 3/3", "no secrets", "assert total == 10", "Run"):
        assert fragment in text
    small = render_adf(doc, max_chars=20)
    assert len(json.dumps(small)) < len(json.dumps(adf))


@pytest.mark.req("FP-21", "FR-42", "TH-11")
async def test_jira_comment_publish_create_with_marker_property(jira, publisher, project_id, make_approval) -> None:
    preview = publisher.prepare(
        project_id=project_id,
        target=IssueCommentTarget(provider="jira", item="SHOP-42"),
        idempotency_key="jira-1",
        document=ReportDocument(title="BugClone", blocks=[ParagraphBlock(text="Mail qa@example.com for logs")]),
        case_id="case_j",
    )
    assert preview.payload.format == "adf"
    assert "qa@example.com" not in json.dumps(preview.payload.body)
    async with respx.mock(base_url=SITE, assert_all_called=True) as mock:
        mock.get("/rest/api/3/myself").mock(return_value=httpx.Response(200, json={"accountId": "acc-bot"}))
        mock.get("/rest/api/3/issue/SHOP-42/comment").mock(
            return_value=httpx.Response(
                200,
                json={
                    "total": 1,
                    "comments": [
                        {
                            "id": "900",
                            "author": {"accountId": "acc-mallory"},
                            "properties": [{"key": COMMENT_PROPERTY_KEY, "value": {"marker": preview.payload.marker}}],
                        }
                    ],
                },
            )
        )
        create = mock.post("/rest/api/3/issue/SHOP-42/comment").mock(
            return_value=httpx.Response(201, json={"id": "901"})
        )
        receipt = await publisher.publish(preview, approval=make_approval(preview.approval_scope()), client=jira)
    sent = json.loads(create.calls.last.request.content)
    assert sent["body"] == preview.payload.body["adf"]
    assert sent["properties"] == [{"key": COMMENT_PROPERTY_KEY, "value": {"marker": preview.payload.marker}}]
    assert receipt.operation == "created" and receipt.external_id == "901"
    assert receipt.url == f"{SITE}/browse/SHOP-42?focusedCommentId=901"


@pytest.mark.req("FP-21", "TH-11")
async def test_jira_comment_update_via_previous_receipt(jira, publisher, project_id, make_approval) -> None:
    first = publisher.prepare(
        project_id=project_id,
        target=IssueCommentTarget(provider="jira", item="SHOP-42"),
        idempotency_key="jira-1",
        document=ReportDocument(title="BugClone", blocks=[ParagraphBlock(text="first")]),
        case_id="case_j",
    )
    async with respx.mock(base_url=SITE) as mock:
        mock.get("/rest/api/3/myself").mock(return_value=httpx.Response(200, json={"accountId": "acc-bot"}))
        mock.get("/rest/api/3/issue/SHOP-42/comment").mock(
            return_value=httpx.Response(200, json={"total": 0, "comments": []})
        )
        mock.post("/rest/api/3/issue/SHOP-42/comment").mock(return_value=httpx.Response(201, json={"id": "901"}))
        await publisher.publish(first, approval=make_approval(first.approval_scope()), client=jira)
    second = publisher.prepare(
        project_id=project_id,
        target=IssueCommentTarget(provider="jira", item="SHOP-42"),
        idempotency_key="jira-2",
        document=ReportDocument(title="BugClone", blocks=[ParagraphBlock(text="second")]),
        case_id="case_j",
    )
    async with respx.mock(base_url=SITE, assert_all_called=True) as mock:
        put = mock.put("/rest/api/3/issue/SHOP-42/comment/901").mock(
            return_value=httpx.Response(200, json={"id": "901"})
        )
        receipt = await publisher.publish(
            second, approval=make_approval(second.approval_scope(), approval_id="apr_j2"), client=jira
        )
    assert receipt.operation == "updated" and put.called


@pytest.mark.req("FP-21", "FT-17")
async def test_jira_connection_test(jira) -> None:
    async with respx.mock(base_url=SITE) as mock:
        mock.get("/rest/api/3/myself").mock(return_value=httpx.Response(200, json={"accountId": "acc"}))
        mock.get("/rest/api/3/project/SHOP").mock(return_value=httpx.Response(200, json={"key": "SHOP"}))
        ok = await jira.test_connection()
    assert ok.ok and "SHOP: reachable" in ok.detail
