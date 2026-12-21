# SPDX-License-Identifier: Apache-2.0
"""Integrations API (FR-40, FP-21, FP-22, TH-11): secret-ref-only configuration, connection tests, GitHub
issue import, approval-gated publishing with exactly-once delivery, and signed, deduplicated webhooks.

The GitHub API is simulated with ``httpx.MockTransport`` (no network); secrets are synthetic env values."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select

from bugclone_api.db.models import Approval, AuditEvent, IntegrationPublication, OutboxMessage, WebhookReceipt
from bugclone_api.services import integrations
from bugclone_api.services import runs as run_service
from bugclone_api.worker_handlers import create_handlers
from bugclone_domain.enums import ApprovalStatus, Role, RunStatus, Verdict
from bugclone_integrations import PublishApprovalError
from bugclone_integrations.webhooks.handlers import sign_github

TOKEN_ENV = "BCTEST_GH_TOKEN"
HOOK_ENV = "BCTEST_GH_HOOK"
TOKEN_VALUE = "ghp_SyntheticTestToken000000000000000000"
HOOK_SECRET = "synthetic-webhook-secret-0123456789"
REPO = "acme/shop"


class FakeGitHub:
    """Just enough of the GitHub REST API for connection tests, issue import and comment publishing."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.comments: list[dict[str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        method, path = request.method, request.url.path
        self.calls.append((method, path))
        if (
            request.headers.get("authorization") != f"Bearer {TOKEN_VALUE}"
            and request.headers.get("authorization") != f"token {TOKEN_VALUE}"
        ):
            return httpx.Response(401, json={"message": "Bad credentials"})
        if path == "/user":
            return httpx.Response(200, json={"login": "bugclone-bot"}, headers={"x-oauth-scopes": "repo"})
        if path == f"/repos/{REPO}":
            return httpx.Response(
                200,
                json={
                    "full_name": REPO,
                    "private": False,
                    "permissions": {"pull": True, "push": True},
                    "default_branch": "main",
                },
            )
        if path == f"/repos/{REPO}/issues/7" and method == "GET":
            return httpx.Response(
                200,
                json={
                    "number": 7,
                    "title": "Checkout total ignores the discount",
                    "body": "Expected: total 90\nObserved: total 100\nSee commit 1a2b3c4d5e6f",
                    "state": "open",
                    "labels": [{"name": "bug"}],
                    "comments": 0,
                    "html_url": f"https://github.com/{REPO}/issues/7",
                    "created_at": "2026-01-01T00:00:00Z",
                    "updated_at": "2026-01-02T00:00:00Z",
                },
            )
        if path == f"/repos/{REPO}/issues/7/comments" and method == "GET":
            return httpx.Response(200, json=self.comments)
        if path == f"/repos/{REPO}/issues/7/comments" and method == "POST":
            comment_id = 100 + len(self.comments) + 1
            body = json.loads(request.content)["body"]
            comment = {
                "id": comment_id,
                "body": body,
                "user": {"login": "bugclone-bot"},
                "html_url": f"https://github.com/{REPO}/issues/7#issuecomment-{comment_id}",
            }
            self.comments.append(comment)
            return httpx.Response(201, json=comment)
        return httpx.Response(404, json={"message": "Not Found"})

    @property
    def posts(self) -> int:
        return sum(1 for method, _ in self.calls if method == "POST")


@pytest.fixture
def github(env, monkeypatch: pytest.MonkeyPatch) -> FakeGitHub:
    monkeypatch.setenv(TOKEN_ENV, TOKEN_VALUE)
    monkeypatch.setenv(HOOK_ENV, HOOK_SECRET)
    fake = FakeGitHub()
    env.state.integration_transport = httpx.MockTransport(fake)
    return fake


async def _configure(env, project_id: str, **extra: Any) -> httpx.Response:
    body = {
        "enabled": True,
        "settings": {"repositories": [REPO]},
        "secret_ref": f"env:{TOKEN_ENV}",
        **extra,
    }
    return await env.client.put(
        f"/api/v1/projects/{project_id}/integrations/github", json=body, headers=env.owner.headers
    )


async def _completed_run(env, project_id: str) -> tuple[str, str]:
    case = await env.create_case(project_id)
    run = await env.create_run(case["id"])
    async with env.tx() as session:
        await run_service.transition(session, run["id"], RunStatus.INGESTING)
        await run_service.transition(session, run["id"], RunStatus.PLANNING)
        await run_service.set_outcome(session, run["id"], verdict=Verdict.NO_REPRODUCTION)
        await run_service.transition(session, run["id"], RunStatus.COMPLETED)
    return case["id"], run["id"]


def _worker(env) -> Any:
    ctx = SimpleNamespace(
        database=env.state.db, settings=env.settings, integration_transport=env.state.integration_transport
    )
    return create_handlers(ctx)


# ------------------------------------------------------------------------------------------ configuration
@pytest.mark.req("FR-40", "TH-11")
@pytest.mark.security
async def test_configuration_stores_secret_references_only(env, github, code) -> None:
    project = await env.create_project()
    created = await _configure(env, project["id"])
    assert created.status_code == 201, created.text
    out = created.json()
    assert out["provider"] == "github" and out["has_secret"] is True and out["last_test_ok"] is None
    assert TOKEN_ENV not in created.text and TOKEN_VALUE not in created.text
    updated = await _configure(env, project["id"], webhook_secret_ref=f"env:{HOOK_ENV}")
    assert updated.status_code == 200
    listed = await env.client.get(f"/api/v1/projects/{project['id']}/integrations", headers=env.owner.headers)
    assert [i["provider"] for i in listed.json()] == ["github"]

    pasted = await _configure(env, project["id"], secret_ref=TOKEN_VALUE)
    assert pasted.status_code == 422
    assert TOKEN_VALUE not in pasted.text
    bad_settings = await env.client.put(
        f"/api/v1/projects/{project['id']}/integrations/github",
        json={"enabled": True, "settings": {"api_url": "http://example.com"}, "secret_ref": f"env:{TOKEN_ENV}"},
        headers=env.owner.headers,
    )
    assert bad_settings.status_code == 422
    unknown = await env.client.put(
        f"/api/v1/projects/{project['id']}/integrations/myspace", json={"enabled": True}, headers=env.owner.headers
    )
    assert unknown.status_code == 404

    developer = await env.user("dev")
    await env.add_member(project["id"], developer.id, Role.DEVELOPER)
    denied = await env.client.put(
        f"/api/v1/projects/{project['id']}/integrations/github",
        json={"enabled": False},
        headers=developer.headers,
    )
    assert denied.status_code == 403 and code(denied) == "FORBIDDEN"
    readable = await env.client.get(f"/api/v1/projects/{project['id']}/integrations/github", headers=developer.headers)
    assert readable.status_code == 200
    outsider = await env.user("outsider")
    hidden = await env.client.get(f"/api/v1/projects/{project['id']}/integrations", headers=outsider.headers)
    assert hidden.status_code == 404

    async with env.session() as session:
        operations = (
            (await session.execute(select(AuditEvent.operation).where(AuditEvent.project_id == project["id"])))
            .scalars()
            .all()
        )
    assert "integration.configure" in operations
    deleted = await env.client.delete(
        f"/api/v1/projects/{project['id']}/integrations/github", headers=env.owner.headers
    )
    assert deleted.status_code == 204
    gone = await env.client.get(f"/api/v1/projects/{project['id']}/integrations/github", headers=env.owner.headers)
    assert gone.status_code == 404


@pytest.mark.req("FR-40", "FP-21")
async def test_connection_test_records_result_without_leaking_secrets(env, github, monkeypatch) -> None:
    project = await env.create_project()
    await _configure(env, project["id"])
    result = await env.client.post(
        f"/api/v1/projects/{project['id']}/integrations/github/test", headers=env.owner.headers
    )
    assert result.status_code == 200, result.text
    assert result.json()["ok"] is True
    assert ("GET", "/user") in github.calls
    stored = await env.client.get(f"/api/v1/projects/{project['id']}/integrations/github", headers=env.owner.headers)
    assert stored.json()["last_test_ok"] is True

    monkeypatch.delenv(TOKEN_ENV)
    failed = await env.client.post(
        f"/api/v1/projects/{project['id']}/integrations/github/test", headers=env.owner.headers
    )
    assert failed.status_code == 200
    assert failed.json()["ok"] is False and failed.json()["detail"]
    assert TOKEN_VALUE not in failed.text
    stored = await env.client.get(f"/api/v1/projects/{project['id']}/integrations/github", headers=env.owner.headers)
    assert stored.json()["last_test_ok"] is False


# ------------------------------------------------------------------------------------------ import
@pytest.mark.req("FR-40", "TH-01")
async def test_github_issue_import_creates_one_case(env, github, code) -> None:
    project = await env.create_project()
    body = {"project_id": project["id"], "repo": REPO, "issue_number": 7}
    missing = await env.client.post("/api/v1/integrations/github/issues/import", json=body, headers=env.owner.headers)
    assert missing.status_code == 404
    await _configure(env, project["id"])
    imported = await env.client.post("/api/v1/integrations/github/issues/import", json=body, headers=env.owner.headers)
    assert imported.status_code == 201, imported.text
    case = imported.json()
    assert case["title"] == "Checkout total ignores the discount"
    again = await env.client.post("/api/v1/integrations/github/issues/import", json=body, headers=env.owner.headers)
    assert again.status_code == 200 and again.json()["id"] == case["id"]

    reviewer = await env.user("reviewer")
    await env.add_member(project["id"], reviewer.id, Role.REVIEWER)
    denied = await env.client.post("/api/v1/integrations/github/issues/import", json=body, headers=reviewer.headers)
    assert denied.status_code == 403 and code(denied) == "FORBIDDEN"
    agent = await env.user("agent")
    await env.add_member(project["id"], agent.id, Role.AGENT)
    no_integration_scope = await env.client.post(
        "/api/v1/integrations/github/issues/import", json=body, headers=agent.headers
    )
    assert no_integration_scope.status_code == 403
    outside = await env.client.post(
        "/api/v1/integrations/github/issues/import", json={**body, "repo": "other/repo"}, headers=env.owner.headers
    )
    assert outside.status_code in (403, 422)


# ------------------------------------------------------------------------------------------ publishing
@pytest.mark.req("FR-40", "TH-11", "T-21")
@pytest.mark.security
async def test_publish_is_gated_by_approval_and_delivered_once(env, github, code) -> None:
    project = await env.create_project()
    await _configure(env, project["id"])
    case_id, run_id = await _completed_run(env, project["id"])
    body = {"run_id": run_id, "repo": REPO, "issue_number": 7, "idempotency_key": "pub-1"}
    requested = await env.client.post(
        "/api/v1/integrations/github/issues/publish", json=body, headers=env.owner.headers
    )
    assert requested.status_code == 202, requested.text
    approval = requested.json()
    assert approval["approval_type"] == "PUBLISH_ISSUE" and approval["status"] == "PENDING"
    assert github.posts == 0
    repeated = await env.client.post("/api/v1/integrations/github/issues/publish", json=body, headers=env.owner.headers)
    assert repeated.status_code == 202 and repeated.json()["id"] == approval["id"]

    async with env.session() as session:
        publication = (
            await session.execute(select(IntegrationPublication).where(IntegrationPublication.run_id == run_id))
        ).scalar_one()
        assert publication.status == "AWAITING_APPROVAL" and publication.case_id == case_id
        publication_id = publication.id

    # A forged outbox event before the decision cannot publish anything.
    with pytest.raises(PublishApprovalError):
        await integrations.perform_publication(env.state.db, publication_id, transport=env.state.integration_transport)
    assert github.posts == 0
    async with env.tx() as session:
        row = await session.get(IntegrationPublication, publication_id)
        row.status = "AWAITING_APPROVAL"

    decided = await env.client.post(
        f"/api/v1/approvals/{approval['id']}/decide",
        json={"decision": "approve", "reviewed_scope_hash": approval["scope_hash"]},
        headers=env.owner.headers,
    )
    assert decided.status_code == 200 and decided.json()["status"] == "APPROVED"
    async with env.session() as session:
        events = (
            (await session.execute(select(OutboxMessage).where(OutboxMessage.event_type == integrations.PUBLISH_EVENT)))
            .scalars()
            .all()
        )
        assert len(events) == 1 and events[0].payload["publication_id"] == publication_id
        assert (await session.get(IntegrationPublication, publication_id)).status == "QUEUED"
        payload = dict(events[0].payload)

    handlers = _worker(env)
    await handlers[integrations.PUBLISH_EVENT](payload)
    assert github.posts == 1
    assert "BugClone" in github.comments[0]["body"]
    await handlers[integrations.PUBLISH_EVENT](payload)
    assert github.posts == 1, "a redelivered event must not publish twice"

    async with env.session() as session:
        row = await session.get(IntegrationPublication, publication_id)
        assert row.status == "PUBLISHED" and row.receipt["external_id"] == "101"
        assert (await session.get(Approval, approval["id"])).status == ApprovalStatus.CONSUMED

    shown = await env.client.get(f"/api/v1/publications/{publication_id}", headers=env.owner.headers)
    assert shown.status_code == 200 and shown.json()["status"] == "PUBLISHED"
    listed = await env.client.get(
        f"/api/v1/projects/{project['id']}/publications", params={"status": "published"}, headers=env.owner.headers
    )
    assert [p["id"] for p in listed.json()["items"]] == [publication_id]

    conflict = await env.client.post(
        "/api/v1/integrations/github/issues/publish",
        json={**body, "issue_number": 7, "capsule_id": "01J00000000000000000000000"},
        headers=env.owner.headers,
    )
    assert conflict.status_code == 409 and code(conflict) == "IDEMPOTENCY_CONFLICT"
    outsider = await env.user("outsider")
    assert (await env.client.get(f"/api/v1/publications/{publication_id}", headers=outsider.headers)).status_code == 404


@pytest.mark.req("FR-40", "TH-11")
async def test_rejected_publication_is_closed_without_delivery(env, github) -> None:
    project = await env.create_project()
    await _configure(env, project["id"], settings={"repositories": [REPO]})
    _, run_id = await _completed_run(env, project["id"])
    requested = await env.client.post(
        f"/api/v1/projects/{project['id']}/integrations/github/publish",
        json={
            "run_id": run_id,
            "target": {"kind": "issue_comment", "provider": "github", "container": REPO, "item": "7"},
            "idempotency_key": "pub-r",
        },
        headers=env.owner.headers,
    )
    assert requested.status_code == 202, requested.text
    approval = requested.json()
    rejected = await env.client.post(
        f"/api/v1/approvals/{approval['id']}/decide",
        json={"decision": "reject", "reviewed_scope_hash": approval["scope_hash"]},
        headers=env.owner.headers,
    )
    assert rejected.json()["status"] == "REJECTED"
    async with env.session() as session:
        row = (
            await session.execute(select(IntegrationPublication).where(IntegrationPublication.run_id == run_id))
        ).scalar_one()
        assert row.status == "REJECTED"
        queued = await session.scalar(
            select(func.count())
            .select_from(OutboxMessage)
            .where(OutboxMessage.event_type == integrations.PUBLISH_EVENT)
        )
    assert queued == 0 and github.posts == 0

    mismatch = await env.client.post(
        f"/api/v1/projects/{project['id']}/integrations/gitlab/publish",
        json={
            "run_id": run_id,
            "target": {"kind": "issue_comment", "provider": "github", "container": REPO, "item": "7"},
            "idempotency_key": "pub-x",
        },
        headers=env.owner.headers,
    )
    assert mismatch.status_code == 403
    active_case = await env.create_case(project["id"])
    active_run = await env.create_run(active_case["id"], "active")
    not_terminal = await env.client.post(
        "/api/v1/integrations/github/issues/publish",
        json={"run_id": active_run["id"], "repo": REPO, "issue_number": 7, "idempotency_key": "pub-a"},
        headers=env.owner.headers,
    )
    assert not_terminal.status_code == 409


# ------------------------------------------------------------------------------------------ webhooks
def _signed(body: bytes, delivery: str, event: str = "issues", secret: str = HOOK_SECRET) -> dict[str, str]:
    return {
        "content-type": "application/json",
        "x-github-event": event,
        "x-github-delivery": delivery,
        "x-hub-signature-256": sign_github(secret, body),
    }


ISSUE_EVENT = json.dumps(
    {
        "action": "opened",
        "repository": {"full_name": REPO},
        "issue": {
            "number": 7,
            "title": "Total wrong",
            "labels": [{"name": "bugclone"}],
            "html_url": "https://github.com/acme/shop/issues/7",
        },
    }
).encode()


@pytest.mark.req("FR-40", "FP-22", "TH-11")
@pytest.mark.security
async def test_webhooks_are_verified_deduplicated_and_opt_in(env, github, code) -> None:
    project = await env.create_project()
    url = "/api/v1/integrations/github/webhooks"
    not_opted_in = await env.client.post(
        url, params={"project_id": project["id"]}, content=ISSUE_EVENT, headers=_signed(ISSUE_EVENT, "d-0")
    )
    assert not_opted_in.status_code == 403
    await _configure(env, project["id"], webhook_secret_ref=f"env:{HOOK_ENV}")

    first = await env.client.post(
        url, params={"project_id": project["id"]}, content=ISSUE_EVENT, headers=_signed(ISSUE_EVENT, "d-1")
    )
    assert first.status_code in (200, 202), first.text
    assert first.json()["accepted"] is True and first.json()["receipt_id"]
    duplicate = await env.client.post(
        url, params={"project_id": project["id"]}, content=ISSUE_EVENT, headers=_signed(ISSUE_EVENT, "d-1")
    )
    assert duplicate.status_code == 200 and duplicate.json()["status"] == "duplicate"
    implicit = await env.client.post(url, content=ISSUE_EVENT, headers=_signed(ISSUE_EVENT, "d-2"))
    assert implicit.status_code in (200, 202) and implicit.json()["accepted"] is True

    forged = await env.client.post(
        url,
        params={"project_id": project["id"]},
        content=ISSUE_EVENT,
        headers=_signed(ISSUE_EVENT, "d-3", secret="not-the-secret"),
    )
    assert forged.status_code == 401 and code(forged) == "UNAUTHENTICATED"
    tampered = await env.client.post(
        url,
        params={"project_id": project["id"]},
        content=ISSUE_EVENT + b" ",
        headers=_signed(ISSUE_EVENT, "d-4"),
    )
    assert tampered.status_code == 401
    unknown_project = await env.client.post(
        url,
        params={"project_id": "01J00000000000000000000000"},
        content=ISSUE_EVENT,
        headers=_signed(ISSUE_EVENT, "d-5"),
    )
    assert unknown_project.status_code == 403
    unknown_provider = await env.client.post(
        "/api/v1/integrations/myspace/webhooks", content=ISSUE_EVENT, headers=_signed(ISSUE_EVENT, "d-6")
    )
    assert unknown_provider.status_code == 404

    async with env.session() as session:
        receipts = (await session.execute(select(WebhookReceipt))).scalars().all()
        # Claims are project-scoped: "<project_id>:<delivery id>".
        assert sorted(r.delivery_id for r in receipts) == [f"{project['id']}:d-1", f"{project['id']}:d-2"]
        assert all(r.project_id == project["id"] and r.status == "accepted" for r in receipts)
        events = (
            (await session.execute(select(OutboxMessage).where(OutboxMessage.event_type == integrations.WEBHOOK_EVENT)))
            .scalars()
            .all()
        )
        assert len(events) == 2
        assert events[0].payload["event"]["suggested_action"] in ("import_issue", "none", "refresh_status")
        assert HOOK_SECRET not in json.dumps([e.payload for e in events])
        first_payload = dict(events[0].payload)

    handlers = _worker(env)
    await handlers[integrations.WEBHOOK_EVENT](first_payload)
    async with env.session() as session:
        processed = await session.scalar(
            select(func.count()).select_from(AuditEvent).where(AuditEvent.operation == "integration.webhook.processed")
        )
    assert processed == 1


@pytest.mark.req("FR-40", "FP-22")
async def test_webhook_handshake_keeps_provider_body(env, github) -> None:
    project = await env.create_project()
    await _configure(env, project["id"], webhook_secret_ref=f"env:{HOOK_ENV}")
    ping = json.dumps({"zen": "Keep it logically awesome.", "repository": {"full_name": REPO}}).encode()
    response = await env.client.post(
        "/api/v1/integrations/github/webhooks",
        params={"project_id": project["id"]},
        content=ping,
        headers=_signed(ping, "ping-1", event="ping"),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True and body["accepted"] is True and body["receipt_id"]


@pytest.mark.req("FR-40")
def test_worker_handlers_are_published_as_an_entry_point() -> None:
    from importlib.metadata import entry_points

    registered = {ep.name: ep for ep in entry_points(group="bugclone.worker_handlers")}
    assert registered["api"].value == "bugclone_api.worker_handlers:create_handlers"
    assert registered["api"].load() is create_handlers
    with pytest.raises(TypeError, match=r"ctx\.database"):
        create_handlers(SimpleNamespace(database="sqlite:///not-a-database-object"))
