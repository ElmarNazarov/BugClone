"""The SDK decodes responses into the published ``bugclone_domain`` DTOs, never local copies (FR-40, FP-23)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
import respx

import bugclone_sdk
from bugclone_domain.enums import Role, Scope
from bugclone_domain.models import api as domain_api
from bugclone_sdk import BugCloneClient, BugCloneSyncClient

BASE = "http://127.0.0.1:7460"  # never contacted: every request is answered by respx
API = BASE + "/api/v1"


@pytest.mark.req("FR-40", "FP-23")
def test_public_dtos_are_the_domain_contracts() -> None:
    for name in ("MeOut", "AuditExportOut", "FindingReproduceOut", "WebhookAck"):
        assert getattr(bugclone_sdk, name) is getattr(domain_api, name), name
        assert name in bugclone_sdk.__all__


@pytest.mark.req("FR-40", "FP-25")
async def test_me_decodes_roles_and_token_scopes(client: BugCloneClient, payloads: Any) -> None:
    with respx.mock:
        respx.get(f"{API}/me").mock(return_value=httpx.Response(200, json=payloads.me))
        me = await client.me()
    assert isinstance(me, domain_api.MeOut)
    assert me.project_roles == {"p1": Role.OWNER}
    assert me.token_scopes == [Scope.CASE_READ, Scope.RUN_WRITE]
    assert me.is_bootstrap_admin and me.token_project_ids is None and me.auth_method == "token"


@pytest.mark.req("FR-43", "FP-25")
async def test_audit_export_decodes_chain_verification(client: BugCloneClient, payloads: Any) -> None:
    with respx.mock:
        respx.post(f"{API}/projects/p1/audit-exports").mock(
            return_value=httpx.Response(201, json=payloads.audit_export)
        )
        export = await client.create_audit_export("p1")
    assert export.status == "COMPLETED" and export.chain_verified and export.event_count == 3
    assert export.artifact_id == "a9"


@pytest.mark.req("FP-22", "FT-17")
@pytest.mark.parametrize(
    ("response", "status"),
    [
        (httpx.Response(200), "accepted"),
        (httpx.Response(200, json={"status": "duplicate", "provider": "github", "delivery_id": "d-1"}), "duplicate"),
        (httpx.Response(200, json={"status": "ignored", "reason": "event not handled"}), "ignored"),
        (httpx.Response(200, json={"ok": True}), "accepted"),
    ],
    ids=["empty", "duplicate", "ignored", "provider-body"],
)
async def test_webhook_ack_statuses(client: BugCloneClient, response: httpx.Response, status: str) -> None:
    with respx.mock:
        respx.post(f"{API}/integrations/slack/webhooks").mock(return_value=response)
        ack = await client.deliver_webhook("slack", b"{}", headers={"X-Slack-Signature": "v0=00"})
    assert isinstance(ack, domain_api.WebhookAck)
    assert ack.status == status


@pytest.mark.req("BD-17", "FR-40")
def test_sync_client_reproduce_finding_returns_the_finding_with_its_case(payloads: Any) -> None:
    with respx.mock:
        respx.post(f"{API}/discovery/findings/fd1/reproduce").mock(
            return_value=httpx.Response(202, json=payloads.reproduce)
        )
        with BugCloneSyncClient(BASE, "t") as client:
            out = client.reproduce_finding("fd1")
    assert isinstance(out, domain_api.FindingOut)
    assert (out.id, out.case_id, out.status) == ("fd1", "c2", "CANDIDATE")


@pytest.mark.req("FP-17", "FR-40")
@pytest.mark.parametrize("status", ["PENDING", "PROPOSED", "NEEDS_INPUT", "REJECTED", "FAILED", "SOMETHING_NEW"])
async def test_fix_proposal_statuses_decode_tolerantly(client: BugCloneClient, payloads: Any, status: str) -> None:
    with respx.mock:
        respx.get(f"{API}/fix-proposals/f1").mock(
            return_value=httpx.Response(200, json={**payloads.fix_pending, "status": status})
        )
        proposal = await client.get_fix_proposal("f1")
    assert isinstance(proposal, domain_api.FixProposalOut)
    assert proposal.status == status
    assert proposal.is_final is (status in {"PROPOSED", "NEEDS_INPUT", "REJECTED", "FAILED"})
