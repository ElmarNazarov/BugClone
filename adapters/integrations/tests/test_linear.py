# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import pytest
import respx

from bugclone_integrations.errors import (
    IntegrationAuthError,
    IntegrationPolicyError,
    IntegrationValidationError,
    RateLimitedError,
)
from bugclone_integrations.providers.linear import LinearClient
from bugclone_integrations.publisher import InMemoryApprovalLedger, IssueCommentTarget, Publisher
from bugclone_integrations.rendering import report_document_from_text

API = "https://api.linear.app/graphql"
ISSUE_UUID = "0b9f3c1e-1111-4222-8333-944455556666"


def graphql_router(handlers: dict[str, Callable[[dict[str, Any]], httpx.Response]]):
    """Dispatch on the GraphQL operation name (all Linear calls hit the same endpoint)."""
    seen: list[tuple[str, dict[str, Any]]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        name = body["query"].split("(")[0].split("{")[0].split()[-1]
        seen.append((name, body["variables"]))
        return handlers[name](body["variables"])

    return respond, seen


def ok(data: dict[str, Any]) -> Callable[[dict[str, Any]], httpx.Response]:
    return lambda variables: httpx.Response(200, json={"data": data})


@pytest.fixture
async def linear(make_client) -> AsyncIterator[LinearClient]:
    client = make_client(LinearClient, {"teams": ["ENG"]}, secret_ref="env:LINEAR_TOKEN_T")
    yield client
    await client.aclose()


@pytest.fixture
def publisher(now) -> Publisher:
    return Publisher(clock=lambda: now, ledger=InMemoryApprovalLedger())


ISSUE = {
    "issue": {
        "id": ISSUE_UUID,
        "identifier": "ENG-12",
        "title": "Search returns stale results",
        "description": (
            "Expected: fresh results\nObserved: results from yesterday\n\n"
            "key lin_api_abcdefghijklmnopqrstuvwxyz0123456789ABCD"
        ),
        "url": "https://linear.app/acme/issue/ENG-12/search",
        "createdAt": "2026-12-01T10:00:00.000Z",
        "state": {"name": "Todo"},
        "team": {"key": "ENG"},
        "labels": {"nodes": [{"name": "bugclone"}]},
        "attachments": {
            "nodes": [
                {
                    "id": "att1",
                    "title": "screen.png",
                    "url": "https://uploads.linear.app/a/b/screen.png",
                    "sourceType": "upload",
                },
                {"id": "att2", "title": "PR", "url": "https://github.com/acme/app/pull/3", "sourceType": "github"},
            ]
        },
        "comments": {"nodes": [{"id": "c1", "body": "Seen in prod too", "createdAt": "2026-12-02T00:00:00Z"}]},
    }
}


@pytest.mark.req("FP-21", "TH-01", "T-10")
async def test_linear_import(linear, tokens) -> None:
    respond, seen = graphql_router({"BugCloneIssue": ok(ISSUE)})
    async with respx.mock(assert_all_called=True) as mock:
        route = mock.post(API).mock(side_effect=respond)
        draft = await linear.import_case("ENG-12", include_comments=True)
    assert route.calls.last.request.headers["authorization"] == tokens["LINEAR_TOKEN_T"]
    assert seen[0][1]["id"] == "ENG-12"
    case = draft.case
    assert case.expected is not None and case.expected.text == "fresh results"
    assert case.observed is not None and case.observed.text == "results from yesterday"
    assert "lin_api_" not in case.description
    assert "Seen in prod too" in case.description
    upload = next(e for e in draft.evidence if e.provider_attachment_id == "att1")
    assert upload.kind == "attachment" and upload.fetchable
    pr = next(e for e in draft.evidence if e.provider_attachment_id == "att2")
    assert pr.kind == "external_link" and not pr.fetchable


@pytest.mark.req("FP-21", "FT-17")
async def test_linear_team_allowlist_and_identifier_validation(linear) -> None:
    async with respx.mock(assert_all_mocked=True) as mock:
        with pytest.raises(IntegrationPolicyError):
            await linear.import_issue("OPS-1")
        with pytest.raises(IntegrationValidationError):
            await linear.import_issue("not-an-id")
        assert mock.calls.call_count == 0


@pytest.mark.req("FP-21", "FT-17", "T-27")
async def test_linear_graphql_errors_are_typed(linear, fake_sleep) -> None:
    auth_error = {"errors": [{"message": "Authentication required", "extensions": {"code": "AUTHENTICATION_ERROR"}}]}
    async with respx.mock() as mock:
        mock.post(API).mock(return_value=httpx.Response(400, json=auth_error))
        with pytest.raises(IntegrationAuthError) as info:
            await linear.import_issue("ENG-12")
    assert info.value.details.get("remediation")

    limited = {"errors": [{"message": "Rate limit", "extensions": {"code": "RATELIMITED"}}]}
    async with respx.mock() as mock:
        mock.post(API).mock(return_value=httpx.Response(400, json=limited))
        with pytest.raises(RateLimitedError):
            await linear.import_issue("ENG-12")

    async with respx.mock() as mock:
        mock.post(API).mock(return_value=httpx.Response(200, json={"data": {"issue": None}}))
        from bugclone_integrations.errors import IntegrationNotFoundError

        with pytest.raises(IntegrationNotFoundError):
            await linear.import_issue("ENG-12")


@pytest.mark.req("FP-21", "FR-42", "TH-11")
async def test_linear_comment_publish_updates_own_marked_comment(linear, publisher, project_id, make_approval) -> None:
    preview = publisher.prepare(
        project_id=project_id,
        target=IssueCommentTarget(provider="linear", item="ENG-12"),
        idempotency_key="lin-1",
        document=report_document_from_text("BugClone", "Reproduced: 3/3 <script>alert(1)</script>"),
        case_id="case_l",
    )
    markdown = preview.payload.body["markdown"]
    assert f"bugclone-publish-key: {preview.payload.marker}" in markdown
    footer = f"bugclone-publish-key: {preview.payload.marker}"
    respond, seen = graphql_router(
        {
            "BugCloneIssueRef": ok({"issue": {"id": ISSUE_UUID, "identifier": "ENG-12", "team": {"key": "ENG"}}}),
            "BugCloneViewer": ok({"viewer": {"id": "user-bot"}, "organization": {"urlKey": "acme"}}),
            "BugCloneComments": ok(
                {
                    "issue": {
                        "comments": {
                            "nodes": [
                                {"id": "spoof", "body": footer, "user": {"id": "user-mallory"}},
                                {"id": "mine", "body": footer, "user": {"id": "user-bot"}},
                            ],
                            "pageInfo": {"hasNextPage": False, "endCursor": None},
                        }
                    }
                }
            ),
            "BugCloneCommentUpdate": ok(
                {"commentUpdate": {"success": True, "comment": {"id": "mine", "url": "https://linear.app/c/mine"}}}
            ),
        }
    )
    async with respx.mock() as mock:
        mock.post(API).mock(side_effect=respond)
        receipt = await publisher.publish(preview, approval=make_approval(preview.approval_scope()), client=linear)
    names = [name for name, _ in seen]
    assert names[-1] == "BugCloneCommentUpdate"
    assert seen[-1][1] == {"id": "mine", "input": {"body": markdown}}
    assert receipt.operation == "updated" and receipt.external_id == "mine"


@pytest.mark.req("FP-21", "FR-42")
async def test_linear_comment_create_and_team_write_guard(linear, publisher, project_id, make_approval) -> None:
    preview = publisher.prepare(
        project_id=project_id,
        target=IssueCommentTarget(provider="linear", item="ENG-12"),
        idempotency_key="lin-2",
        document=report_document_from_text("BugClone", "Reproduced"),
    )
    respond, seen = graphql_router(
        {
            "BugCloneIssueRef": ok({"issue": {"id": ISSUE_UUID, "team": {"key": "ENG"}}}),
            "BugCloneViewer": ok({"viewer": {"id": "user-bot"}}),
            "BugCloneComments": ok(
                {"issue": {"comments": {"nodes": [], "pageInfo": {"hasNextPage": False, "endCursor": None}}}}
            ),
            "BugCloneCommentCreate": ok({"commentCreate": {"success": True, "comment": {"id": "new1"}}}),
        }
    )
    async with respx.mock() as mock:
        mock.post(API).mock(side_effect=respond)
        receipt = await publisher.publish(preview, approval=make_approval(preview.approval_scope()), client=linear)
    assert receipt.operation == "created" and receipt.external_id == "new1"
    assert seen[-1][1]["input"]["issueId"] == ISSUE_UUID

    other_team = publisher.prepare(
        project_id=project_id,
        target=IssueCommentTarget(provider="linear", item="OPS-3"),
        idempotency_key="lin-3",
        document=report_document_from_text("BugClone", "Reproduced"),
    )
    respond, seen = graphql_router({"BugCloneIssueRef": ok({"issue": {"id": ISSUE_UUID, "team": {"key": "OPS"}}})})
    async with respx.mock() as mock:
        mock.post(API).mock(side_effect=respond)
        with pytest.raises(IntegrationPolicyError):
            await publisher.publish(
                other_team, approval=make_approval(other_team.approval_scope(), approval_id="apr_l3"), client=linear
            )
    assert [name for name, _ in seen] == ["BugCloneIssueRef"]


@pytest.mark.req("FP-21", "FT-17")
async def test_linear_connection_test(linear) -> None:
    respond, _ = graphql_router({"BugCloneViewer": ok({"viewer": {"id": "u"}, "organization": {"urlKey": "acme"}})})
    async with respx.mock() as mock:
        mock.post(API).mock(side_effect=respond)
        result = await linear.test_connection()
    assert result.ok and "acme" in result.detail
