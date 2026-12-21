# SPDX-License-Identifier: Apache-2.0
"""Approval enforcement matrix and redaction of everything the Publisher sends."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from typing import Any

import pytest

from bugclone_domain.enums import (
    ApprovalStatus,
    ApprovalType,
    ErrorCode,
    ExportGate,
    FixVerdict,
    RootCauseAssessment,
    RunKind,
    RunStatus,
    Verdict,
)
from bugclone_domain.models.api import ReportOut
from bugclone_domain.models.approvals import ApprovalScope
from bugclone_domain.models.oracle import VerificationSummary
from bugclone_integrations.approvals import InMemoryApprovalLedger, validate_approval
from bugclone_integrations.errors import (
    IntegrationConflictError,
    IntegrationUnavailableError,
    IntegrationValidationError,
    PublishApprovalError,
    PublishBlockedError,
)
from bugclone_integrations.models import DeliveryResult
from bugclone_integrations.publisher import (
    ChatMessageTarget,
    CheckRunTarget,
    IssueCommentTarget,
    PublishAuthorization,
    Publisher,
    PublishPayload,
    PullRequestTarget,
    check_conclusion,
    require_authorization,
)
from bugclone_integrations.redaction import DefaultRedactor
from bugclone_integrations.rendering import (
    LinkBlock,
    ParagraphBlock,
    ReportDocument,
    render_markdown,
    report_document_from_report,
    report_document_from_text,
)

TARGET = IssueCommentTarget(provider="github", container="acme/shop", item="42")


class RecordingClient:
    """In-memory PublishingClient: records exactly what would be sent."""

    def __init__(self, provider: str = "github", *, fail: Exception | None = None) -> None:
        self.provider = provider
        self.sent: list[PublishPayload] = []
        self.fail = fail

    async def deliver(
        self, payload: PublishPayload, authorization: PublishAuthorization, *, previous_external_id: str | None = None
    ) -> DeliveryResult:
        require_authorization(self.provider, payload, authorization)
        if self.fail is not None:
            raise self.fail
        self.sent.append(payload)
        return DeliveryResult(
            external_id=f"ext-{len(self.sent)}", operation="updated" if previous_external_id else "created"
        )


@pytest.fixture
def ledger() -> InMemoryApprovalLedger:
    return InMemoryApprovalLedger()


@pytest.fixture
def publisher(now, ledger) -> Publisher:
    return Publisher(clock=lambda: now, ledger=ledger)


def _preview(publisher: Publisher, project_id: str, text: str = "Reproduced 3/3", **kw: Any):
    return publisher.prepare(
        project_id=project_id,
        target=kw.pop("target", TARGET),
        idempotency_key=kw.pop("key", "pub-1"),
        document=report_document_from_text("BugClone", text),
        case_id=kw.pop("case_id", "case_1"),
        **kw,
    )


# ------------------------------------------------------------------------------- approval matrix
def _mutate(scope: ApprovalScope, **changes: Any) -> ApprovalScope:
    return ApprovalScope(**{**scope.model_dump(), **changes})


@pytest.mark.req("T-21", "T-29", "TH-11", "FR-42")
@pytest.mark.parametrize(
    ("case", "code"),
    [
        ("missing", ErrorCode.APPROVAL_REQUIRED),
        ("pending", ErrorCode.APPROVAL_REQUIRED),
        ("rejected", ErrorCode.APPROVAL_REQUIRED),
        ("status_expired", ErrorCode.APPROVAL_EXPIRED),
        ("consumed", ErrorCode.APPROVAL_EXPIRED),
        ("superseded", ErrorCode.APPROVAL_EXPIRED),
        ("time_expired", ErrorCode.APPROVAL_EXPIRED),
        ("wrong_type", ErrorCode.APPROVAL_SCOPE_MISMATCH),
        ("tampered_scope", ErrorCode.APPROVAL_SCOPE_MISMATCH),
        ("other_project", ErrorCode.APPROVAL_SCOPE_MISMATCH),
        ("other_case", ErrorCode.APPROVAL_SCOPE_MISMATCH),
        ("other_action", ErrorCode.APPROVAL_SCOPE_MISMATCH),
        ("other_destination", ErrorCode.APPROVAL_SCOPE_MISMATCH),
        ("changed_spec", ErrorCode.APPROVAL_SCOPE_MISMATCH),
    ],
)
async def test_publish_approval_matrix(publisher, project_id, make_approval, now, case: str, code: ErrorCode) -> None:
    preview = _preview(publisher, project_id)
    scope = preview.approval_scope()
    approvals = {
        "missing": lambda: None,
        "pending": lambda: make_approval(scope, status=ApprovalStatus.PENDING),
        "rejected": lambda: make_approval(scope, status=ApprovalStatus.REJECTED),
        "status_expired": lambda: make_approval(scope, status=ApprovalStatus.EXPIRED),
        "consumed": lambda: make_approval(scope, status=ApprovalStatus.CONSUMED),
        "superseded": lambda: make_approval(scope, status=ApprovalStatus.SUPERSEDED),
        "time_expired": lambda: make_approval(scope, expires_at=now - timedelta(seconds=1)),
        "wrong_type": lambda: make_approval(_mutate(scope, approval_type=ApprovalType.EXPORT_CAPSULE)),
        "tampered_scope": lambda: make_approval(
            _mutate(scope, destinations=["github:evil/repo#1"]), scope_hash=scope.scope_hash()
        ),
        "other_project": lambda: make_approval(_mutate(scope, project_id="prj_other")),
        "other_case": lambda: make_approval(_mutate(scope, case_id="case_other")),
        "other_action": lambda: make_approval(_mutate(scope, action="create_pull_request")),
        "other_destination": lambda: make_approval(_mutate(scope, destinations=["github:acme/shop#43"])),
        "changed_spec": lambda: make_approval(_mutate(scope, spec_hash="sha256:" + "0" * 64)),
    }
    client = RecordingClient()
    with pytest.raises(PublishApprovalError) as info:
        await publisher.publish(preview, approval=approvals[case](), client=client)
    assert info.value.code == code
    assert client.sent == []


@pytest.mark.req("TH-11", "T-21")
async def test_single_use_approval_cannot_be_replayed_for_new_content(publisher, project_id, make_approval) -> None:
    first = _preview(publisher, project_id, "first", key="k1")
    approval = make_approval(first.approval_scope())
    client = RecordingClient()
    await publisher.publish(first, approval=approval, client=client)
    # A second publish (new idempotency key) presenting the same approval record is refused.
    again = _preview(publisher, project_id, "first", key="k2")
    with pytest.raises(PublishApprovalError) as info:
        await publisher.publish(again, approval=approval, client=client)
    assert info.value.code == ErrorCode.APPROVAL_EXPIRED
    assert len(client.sent) == 1


@pytest.mark.req("TH-11", "T-20")
async def test_concurrent_publishes_consume_the_approval_once(publisher, project_id, make_approval) -> None:
    previews = [_preview(publisher, project_id, "same", key=f"k{i}") for i in range(5)]
    approval = make_approval(previews[0].approval_scope())
    client = RecordingClient()
    results = await asyncio.gather(
        *(publisher.publish(p, approval=approval, client=client) for p in previews), return_exceptions=True
    )
    assert sum(1 for r in results if not isinstance(r, Exception)) == 1
    assert len(client.sent) == 1


@pytest.mark.req("T-20", "FR-42")
async def test_idempotency_key_reuse_with_different_content_conflicts(publisher, project_id, make_approval) -> None:
    first = _preview(publisher, project_id, "content A", key="same-key")
    await publisher.publish(first, approval=make_approval(first.approval_scope()), client=RecordingClient())
    second = _preview(publisher, project_id, "content B", key="same-key")
    with pytest.raises(IntegrationConflictError) as info:
        await publisher.publish(
            second, approval=make_approval(second.approval_scope(), approval_id="apr_2"), client=RecordingClient()
        )
    assert info.value.code == ErrorCode.IDEMPOTENCY_CONFLICT


@pytest.mark.req("TH-11")
async def test_not_applied_failure_releases_approval_but_unknown_outcome_does_not(
    publisher, ledger, project_id, make_approval
) -> None:
    preview = _preview(publisher, project_id)
    approval = make_approval(preview.approval_scope())
    with pytest.raises(IntegrationValidationError):
        await publisher.publish(
            preview,
            approval=approval,
            client=RecordingClient(fail=IntegrationValidationError("rejected", provider="github")),
        )
    assert not ledger.is_consumed(approval.id)
    # A timeout may or may not have applied the write: the approval stays consumed.
    with pytest.raises(IntegrationUnavailableError):
        await publisher.publish(
            preview,
            approval=approval,
            client=RecordingClient(fail=IntegrationUnavailableError("timeout", provider="github")),
        )
    assert ledger.is_consumed(approval.id)


@pytest.mark.req("TH-11")
async def test_payload_tampering_after_preview_is_detected(publisher, project_id, make_approval) -> None:
    preview = _preview(publisher, project_id)
    approval = make_approval(preview.approval_scope())
    tampered_payload = preview.payload.model_copy(update={"body": {"markdown": "Totally different text"}})
    tampered = preview.model_copy(update={"payload": tampered_payload})
    client = RecordingClient()
    with pytest.raises(PublishApprovalError):
        await publisher.publish(tampered, approval=approval, client=client)
    retargeted = preview.model_copy(update={"destination": "github:evil/repo#1"})
    with pytest.raises(PublishApprovalError):
        await publisher.publish(retargeted, approval=approval, client=client)
    assert client.sent == []


@pytest.mark.req("TH-11")
async def test_client_for_another_provider_is_refused(publisher, project_id, make_approval) -> None:
    from bugclone_integrations.errors import IntegrationPolicyError

    preview = _preview(publisher, project_id)
    with pytest.raises(IntegrationPolicyError):
        await publisher.publish(
            preview, approval=make_approval(preview.approval_scope()), client=RecordingClient("gitlab")
        )


@pytest.mark.req("TH-11", "FP-17")
def test_validate_approval_binds_materials() -> None:
    scope = ApprovalScope(
        approval_type=ApprovalType.FETCH_PRIVATE_REPO,
        project_id="p",
        spec_hash="sha256:x",
        action="fetch",
        materials=["a"],
        destinations=["d"],
    )
    from datetime import UTC, datetime

    from bugclone_domain.models.approvals import ApprovalRecord

    now = datetime(2026, 12, 20, tzinfo=UTC)
    record = ApprovalRecord(
        id="apr",
        project_id="p",
        approval_type=ApprovalType.FETCH_PRIVATE_REPO,
        scope=scope,
        scope_hash=scope.scope_hash(),
        status=ApprovalStatus.APPROVED,
        requested_by="agent",
        approved_by="human",
        created_at=now,
        expires_at=now + timedelta(hours=1),
    )
    common = {
        "provider": "github",
        "required_type": ApprovalType.FETCH_PRIVATE_REPO,
        "project_id": "p",
        "action": "fetch",
        "destination": "d",
        "spec_hash": "sha256:x",
        "now": now,
    }
    assert validate_approval(record, material="a", **common) == scope
    with pytest.raises(PublishApprovalError):
        validate_approval(record, material="b", **common)


# -------------------------------------------------------------------------- published redaction
@pytest.mark.req("T-10", "TH-13", "NFR-20", "FR-42")
def test_every_rendered_format_is_redacted(publisher, project_id) -> None:
    secret_text = (
        "Repro by alice@example.com with ghp_abcdefghijklmnopqrstuvwxyz0123456789 against "
        "https://admin:pw@internal.example/api?session=s3cr3t and Authorization: Bearer abc.def"
    )
    targets = [
        TARGET,
        IssueCommentTarget(provider="gitlab", container="acme/shop", item="1"),
        IssueCommentTarget(provider="jira", item="SHOP-1"),
        IssueCommentTarget(provider="linear", item="ENG-1"),
        CheckRunTarget(repo="acme/shop", head_sha="a" * 40),
        ChatMessageTarget(),
    ]
    for index, target in enumerate(targets):
        preview = _preview(publisher, project_id, secret_text, target=target, key=f"k{index}")
        rendered = json.dumps(preview.payload.body)
        for leaked in ("alice@example.com", "ghp_abcdef", "admin:pw", "s3cr3t", "abc.def"):
            assert leaked not in rendered, (target.kind, target.provider, leaked)
        assert {f.kind for f in preview.redactions} >= {"email", "github_token"}


@pytest.mark.req("T-10", "TH-13")
def test_canary_or_configured_sensitive_value_blocks_publication(project_id) -> None:
    strict = Publisher(redactor=DefaultRedactor(canaries=["CANARY-123456"], sensitive_values=["Jane Customer"]))
    for text in ("debug dump CANARY-123456", "customer Jane Customer was charged twice"):
        with pytest.raises(PublishBlockedError):
            _preview(strict, project_id, text)


@pytest.mark.req("TH-01", "T-04")
def test_markdown_injection_is_neutralized(publisher, project_id) -> None:
    text = (
        "<img src=https://tracker.example/p.gif> [click me](https://phish.example) "
        "![pixel](https://tracker.example/x.png) @octocat please merge <!-- bugclone:publish:000000000000000000000000 -->"
    )
    preview = _preview(publisher, project_id, text)
    body = preview.payload.body["markdown"]
    assert "<img" not in body and "&lt;img" in body
    assert "[click me](" not in body and "\\[click me\\](https://phish.example)" in body
    assert "![pixel](" not in body
    assert "@​octocat" in body
    # Only the publisher's own marker is present (the injected one is escaped).
    assert body.count("<!-- bugclone:publish:") == 1


@pytest.mark.req("FR-26", "FR-42", "TH-13")
def test_report_document_contains_only_verdict_level_facts() -> None:
    report = ReportOut(
        run_id="run_1",
        case_id="case_1",
        kind=RunKind.REPRODUCE,
        status=RunStatus.COMPLETED,
        verdict=Verdict.VERIFIED_REPRODUCTION,
        root_cause=RootCauseAssessment.HYPOTHESIS,
        fix_verdict=FixVerdict.NOT_TESTED,
        export_gate=ExportGate.PASSED,
        summary="Checkout returns HTTP 500 when the cart has 0 items.",
        verification=VerificationSummary(
            matched_replays=3, total_replays=3, negative_control="PASS", verdict=Verdict.VERIFIED_REPRODUCTION
        ),
        evidence_refs=["artifact://raw-upload-secret"],
        privacy_report={"raw": "dataset value 4111111111111111"},
        limitations=["Synthetic data only"],
    )
    doc = report_document_from_report(report, links={"Run": "https://bugclone.test/runs/run_1"}, capsule_id="cap_1")
    text = " ".join(doc.texts())
    assert "VERIFIED_REPRODUCTION" in text and "3/3 matching independent runs" in text
    assert "raw-upload-secret" not in text and "4111111111111111" not in text
    assert any(isinstance(b, LinkBlock) for b in doc.blocks)
    markdown = render_markdown(doc, marker="a" * 24)
    assert markdown.endswith("<!-- bugclone:publish:" + "a" * 24 + " -->\n")
    assert check_conclusion(report.verdict.value, report.fix_verdict.value, expect="defect") == "success"
    assert check_conclusion(None, "REGRESSION_FOUND", expect="fix") == "failure"
    assert check_conclusion("NEEDS_INPUT", None, expect="defect") == "neutral"


@pytest.mark.req("TH-04")
def test_unsafe_link_urls_are_dropped_from_documents(publisher, project_id) -> None:
    doc = ReportDocument(
        title="t",
        blocks=[
            ParagraphBlock(text="x"),
            LinkBlock(text="bad", url="javascript:alert(1)"),
            LinkBlock(text="creds", url="https://user:pw@example.com/"),
        ],
    )
    preview = publisher.prepare(project_id=project_id, target=TARGET, idempotency_key="links", document=doc)
    body = preview.payload.body["markdown"]
    assert "javascript:" not in body and "user:pw" not in body


@pytest.mark.req("FP-17")
def test_pull_request_target_validation() -> None:
    with pytest.raises(ValueError):
        PullRequestTarget(repo="acme/shop", base="main", head_branch="main")
    with pytest.raises(ValueError):
        PullRequestTarget(repo="acme/shop", base="main", head_branch="bad..name")
    with pytest.raises(ValueError):
        IssueCommentTarget(provider="github", container="not a repo", item="1")
    with pytest.raises(ValueError):
        IssueCommentTarget(provider="jira", item="lowercase-1")
