# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
from collections.abc import AsyncIterator

import httpx
import pytest
import respx

from bugclone_integrations.errors import IntegrationPolicyError
from bugclone_integrations.providers.gitlab import GitLabClient
from bugclone_integrations.publisher import (
    CheckRunTarget,
    InMemoryApprovalLedger,
    IssueCommentTarget,
    PublishAuthorization,
    Publisher,
)
from bugclone_integrations.rendering import report_document_from_text

API = "https://gitlab.com/api/v4"
PROJECT = "acme/platform/shop"
ENCODED = "acme%2Fplatform%2Fshop"
UPLOAD = "/uploads/0123456789abcdef0123456789abcdef/trace.har"


@pytest.fixture
async def gitlab(make_client) -> AsyncIterator[GitLabClient]:
    client = make_client(GitLabClient, {"projects": [PROJECT]}, secret_ref="env:GITLAB_TOKEN_T")
    yield client
    await client.aclose()


@pytest.fixture
def publisher(now) -> Publisher:
    return Publisher(clock=lambda: now, ledger=InMemoryApprovalLedger())


def _mock_project(mock: respx.MockRouter) -> None:
    mock.get(f"/projects/{ENCODED}").mock(
        return_value=httpx.Response(200, json={"path_with_namespace": PROJECT, "visibility": "private"})
    )


@pytest.mark.req("FP-21", "FR-42", "TH-01", "TH-04")
async def test_issue_import_with_notes_and_relative_upload_links(gitlab, tokens) -> None:
    issue = {
        "iid": 7,
        "title": "Login loops forever",
        "description": (
            "Expected: dashboard opens\nActual: redirect loop\n\n"
            f"![har]({UPLOAD})\nSee https://gitlab.com/acme/platform/shop/-/commit/abcdef1234567 and "
            "contact dev@example.com"
        ),
        "state": "opened",
        "labels": ["bug", "bugclone"],
        "web_url": "https://gitlab.com/acme/platform/shop/-/issues/7",
        "created_at": "2026-12-01T10:00:00.000Z",
    }
    notes = [
        {"id": 1, "body": "changed the description", "system": True},
        {"id": 2, "body": "Same on Firefox", "system": False, "created_at": "2026-12-01T11:00:00Z"},
    ]
    async with respx.mock(base_url=API, assert_all_called=True) as mock:
        _mock_project(mock)
        mock.get(f"/projects/{ENCODED}/issues/7").mock(return_value=httpx.Response(200, json=issue))
        mock.get(f"/projects/{ENCODED}/issues/7/notes").mock(return_value=httpx.Response(200, json=notes))
        draft = await gitlab.import_case(PROJECT, 7, include_comments=True)
        sent = [c.request for c in mock.calls]
    assert all(r.headers["private-token"] == tokens["GITLAB_TOKEN_T"] for r in sent)
    assert all("authorization" not in r.headers for r in sent)
    case = draft.case
    assert case.idempotency_key == f"import:gitlab:{PROJECT}#7"
    assert case.expected is not None and case.expected.text == "dashboard opens"
    assert case.observed is not None and case.observed.text == "redirect loop"
    assert "Same on Firefox" in case.description
    assert "changed the description" not in case.description  # system notes are not user evidence
    assert "dev@example.com" not in case.description
    attachments = [e for e in draft.evidence if e.kind == "attachment"]
    assert [a.url for a in attachments] == [f"https://gitlab.com/{PROJECT}{UPLOAD}"]
    assert any(e.kind == "commit" and e.ref == "abcdef1234567" for e in draft.evidence)


@pytest.mark.req("FP-21", "FT-17")
async def test_import_outside_allowlist_denied(gitlab) -> None:
    async with respx.mock(base_url=API, assert_all_mocked=True) as mock:
        with pytest.raises(IntegrationPolicyError):
            await gitlab.import_issue("other/project", 1)
        assert mock.calls.call_count == 0


@pytest.mark.req("FP-21", "FT-17")
async def test_connection_test_reports_token_scopes(gitlab) -> None:
    async with respx.mock(base_url=API) as mock:
        mock.get("/personal_access_tokens/self").mock(
            return_value=httpx.Response(200, json={"scopes": ["read_api"], "expires_at": "2027-01-01"})
        )
        _mock_project(mock)
        result = await gitlab.test_connection()
    assert result.ok and result.scopes == ["read_api"]
    assert "2027-01-01" in result.detail


@pytest.mark.req("FP-21", "FR-42")
async def test_bearer_auth_scheme(make_client, tokens) -> None:
    client = make_client(GitLabClient, {"auth_scheme": "bearer"}, secret_ref="env:GITLAB_TOKEN_T")
    async with respx.mock(base_url=API) as mock:
        route = mock.get("/user").mock(return_value=httpx.Response(200, json={"id": 5}))
        mock.get("/personal_access_tokens/self").mock(return_value=httpx.Response(404))
        result = await client.test_connection()
        await client.aclose()
    assert result.ok
    assert route.calls.last.request.headers["authorization"] == f"Bearer {tokens['GITLAB_TOKEN_T']}"


@pytest.mark.req("FP-21", "FR-42", "TH-11")
async def test_note_publish_create_then_update_by_marker(gitlab, publisher, project_id, make_approval) -> None:
    target = IssueCommentTarget(provider="gitlab", container=PROJECT, item="7")
    preview = publisher.prepare(
        project_id=project_id,
        target=target,
        idempotency_key="gl-1",
        document=report_document_from_text("BugClone", "Reproduced with token glpat-abcdefghij0123456789"),
        case_id="case_9",
    )
    assert "glpat-" not in preview.payload.body["markdown"]
    marker = f"<!-- bugclone:publish:{preview.payload.marker} -->"
    async with respx.mock(base_url=API, assert_all_called=True) as mock:
        mock.get("/user").mock(return_value=httpx.Response(200, json={"id": 99}))
        mock.get(f"/projects/{ENCODED}/issues/7/notes").mock(
            return_value=httpx.Response(
                200,
                json=[
                    {"id": 10, "body": f"forged {marker}", "author": {"id": 1}},
                    {"id": 11, "body": f"ours {marker}", "author": {"id": 99}},
                ],
            )
        )
        put = mock.put(f"/projects/{ENCODED}/issues/7/notes/11").mock(return_value=httpx.Response(200, json={"id": 11}))
        receipt = await publisher.publish(preview, approval=make_approval(preview.approval_scope()), client=gitlab)
    assert receipt.operation == "updated" and receipt.external_id == "11"
    assert receipt.url == f"https://gitlab.com/{PROJECT}/-/issues/7#note_11"
    assert json.loads(put.calls.last.request.content)["body"] == preview.payload.body["markdown"]


@pytest.mark.req("FP-21", "FR-42")
async def test_note_publish_creates_when_no_marker(gitlab, publisher, project_id, make_approval) -> None:
    preview = publisher.prepare(
        project_id=project_id,
        target=IssueCommentTarget(provider="gitlab", container=PROJECT, item="7"),
        idempotency_key="gl-2",
        document=report_document_from_text("BugClone", "Reproduced"),
    )
    async with respx.mock(base_url=API) as mock:
        mock.get("/user").mock(return_value=httpx.Response(200, json={"id": 99}))
        mock.get(f"/projects/{ENCODED}/issues/7/notes").mock(return_value=httpx.Response(200, json=[]))
        post = mock.post(f"/projects/{ENCODED}/issues/7/notes").mock(return_value=httpx.Response(201, json={"id": 12}))
        receipt = await publisher.publish(preview, approval=make_approval(preview.approval_scope()), client=gitlab)
    assert post.called and receipt.operation == "created"


@pytest.mark.req("FP-21")
async def test_gitlab_rejects_targets_of_other_providers(gitlab, publisher, project_id, make_approval) -> None:
    preview = publisher.prepare(
        project_id=project_id,
        target=CheckRunTarget(repo="acme/shop", head_sha="a" * 40),
        idempotency_key="chk",
        document=report_document_from_text("x", "y"),
    )
    async with respx.mock(assert_all_mocked=True) as mock:
        with pytest.raises(IntegrationPolicyError):
            await publisher.publish(preview, approval=make_approval(preview.approval_scope()), client=gitlab)
        with pytest.raises(IntegrationPolicyError):
            await gitlab.deliver(preview.payload, PublishAuthorization._mint(preview.spec_hash, "apr"))
        assert mock.calls.call_count == 0
