# SPDX-License-Identifier: Apache-2.0
"""Wave-3 additive contract changes (0.10): API DTOs the API used to keep locally, the per-project data
policy (FP-32) and the DOWNLOAD_ARTIFACT approval (SDD-04, NFR-21)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import ApprovalType, DataClassification, ExportGate, FieldLevel, Role
from bugclone_domain.models.api import (
    AdapterValidationOut,
    AnalysisOut,
    ArtifactScan,
    DeletionManifest,
    ExperimentOut,
    FixProposalOut,
    PublicationOut,
    PullRequestCreate,
    RetentionRunOut,
    WebhookAck,
)
from bugclone_domain.models.approvals import SINGLE_USE_TYPES
from bugclone_domain.models.policy import (
    DEFAULT_MASKED_VIEWS,
    DataGovernancePolicy,
    FieldClassification,
    MaskedView,
    ProjectPolicy,
)

TS = datetime(2026, 12, 20, tzinfo=UTC)


@pytest.mark.req("NFR-21", "SDD-04")
def test_project_policy_without_data_governance_keeps_its_wire_form_and_hash() -> None:
    policy = ProjectPolicy()
    assert "data_governance" not in policy.model_dump(mode="json")
    governed = ProjectPolicy(data_governance=DataGovernancePolicy())
    dumped = governed.model_dump(mode="json")
    assert dumped["data_governance"]["secret_upload_action"] == "restrict"
    assert content_hash(policy) != content_hash(governed)
    # A stored policy without the key reads back unchanged.
    assert ProjectPolicy.model_validate(policy.model_dump(mode="json")) == policy


@pytest.mark.req("NFR-21", "SDD-04")
def test_data_policy_rejects_duplicates_and_visible_secrets() -> None:
    entry = {"table": "public.users", "column": "email", "level": "sensitive"}
    with pytest.raises(ValidationError):
        DataGovernancePolicy.model_validate({"field_classifications": [entry, {**entry, "column": "EMAIL"}]})
    with pytest.raises(ValidationError):
        DataGovernancePolicy.model_validate({"masked_views": [{"role": "owner"}, {"role": "owner"}]})
    with pytest.raises(ValidationError):
        MaskedView.model_validate({"role": "owner", "max_visible_level": "secret"})
    with pytest.raises(ValidationError):
        DataGovernancePolicy.model_validate({"unknown": True})


@pytest.mark.req("NFR-21", "SDD-04")
def test_field_levels_resolve_to_the_most_restrictive_match() -> None:
    policy = DataGovernancePolicy(
        field_classifications=[
            FieldClassification(table="*", column="email", level=FieldLevel.SENSITIVE),
            FieldClassification(table="public.users", column="email", level=FieldLevel.INTERNAL),
            FieldClassification(store="billing", table="cards", column="pan", level=FieldLevel.SECRET),
            FieldClassification(table="public.products", column="name", level=FieldLevel.PUBLIC),
        ],
        default_field_level=FieldLevel.INTERNAL,
    )
    assert policy.level_for("public.users", "Email") is FieldLevel.SENSITIVE
    assert policy.level_for("cards", "pan", store="billing") is FieldLevel.SECRET
    assert policy.level_for("cards", "pan", store="other") is FieldLevel.INTERNAL
    assert policy.level_for("cards", "pan") is FieldLevel.INTERNAL
    assert policy.level_for("public.products", "name") is FieldLevel.PUBLIC
    assert [level.rank for level in FieldLevel] == [0, 1, 2, 3]


@pytest.mark.req("NFR-21", "SDD-04")
def test_masked_views_fall_back_to_role_defaults() -> None:
    policy = DataGovernancePolicy(masked_views=[MaskedView(role=Role.DEVELOPER, max_visible_level=FieldLevel.PUBLIC)])
    assert policy.view_for(Role.DEVELOPER).max_visible_level is FieldLevel.PUBLIC
    assert policy.view_for(Role.OWNER) == DEFAULT_MASKED_VIEWS[Role.OWNER]
    assert policy.view_for(None).max_visible_level is FieldLevel.PUBLIC
    assert all(view.max_visible_level is not FieldLevel.SECRET for view in DEFAULT_MASKED_VIEWS.values())
    gated = DataGovernancePolicy(download_approval_classifications=[DataClassification.PROJECT_RESTRICTED])
    assert gated.requires_download_approval(DataClassification.PROJECT_RESTRICTED)
    assert not gated.requires_download_approval(DataClassification.PROJECT_SANITIZED)


@pytest.mark.req("NFR-21", "SDD-04")
def test_download_artifact_approval_is_single_use() -> None:
    assert ApprovalType.DOWNLOAD_ARTIFACT.value == "DOWNLOAD_ARTIFACT"
    assert ApprovalType.DOWNLOAD_ARTIFACT in SINGLE_USE_TYPES


@pytest.mark.req("NFR-21", "SDD-04")
def test_fix_proposal_out_covers_the_queue_states() -> None:
    base = {"id": "fp1", "case_id": "c1", "run_id": "r1"}
    for status in ("PENDING", "PROPOSED", "NEEDS_INPUT", "REJECTED", "FAILED"):
        assert FixProposalOut.model_validate({**base, "status": status}).status == status
    full = FixProposalOut.model_validate(
        {**base, "status": "PROPOSED", "files_artifact_id": "a1", "max_context_files": 3, "created_at": TS}
    )
    assert full.files_artifact_id == "a1" and full.max_context_files == 3 and full.finished_at is None
    # Older producers that do not send the new keys still validate.
    assert FixProposalOut.model_validate({**base, "status": "PROPOSED"}).files_artifact_id is None


@pytest.mark.req("NFR-21", "SDD-04")
def test_pull_request_create_validates_branches_and_repo() -> None:
    ok = PullRequestCreate(repo="acme/shop", base="main", head_branch="bugclone/fix-1", idempotency_key="k")
    assert ok.title is None
    for bad in (
        {"repo": "acme", "base": "main", "head_branch": "fix"},
        {"repo": "acme/shop", "base": "main", "head_branch": "main"},
        {"repo": "acme/shop", "base": "main", "head_branch": "../x"},
        {"repo": "acme/shop", "base": "main", "head_branch": "fix.lock"},
        {"repo": "acme/shop", "base": "-main", "head_branch": "fix"},
    ):
        with pytest.raises(ValidationError):
            PullRequestCreate.model_validate({**bad, "idempotency_key": "k"})
    with pytest.raises(ValidationError):
        PullRequestCreate.model_validate(
            {"repo": "acme/shop", "base": "main", "head_branch": "fix", "idempotency_key": "k", "draft": False}
        )


@pytest.mark.req("NFR-21", "SDD-04")
def test_response_dto_additions_are_optional() -> None:
    assert ArtifactScan().gate is None
    assert ArtifactScan.model_validate({"gate": "NEEDS_REVIEW"}).gate is ExportGate.NEEDS_REVIEW
    assert AnalysisOut(case_id="c1").status is None
    assert AnalysisOut(case_id="c1", status="RUNNING").status == "RUNNING"
    ack = WebhookAck.model_validate({"ok": True})
    assert ack.status == "accepted" and ack.accepted is None
    assert WebhookAck(status="duplicate", accepted=False).accepted is False
    experiment = ExperimentOut.model_validate({"id": "e1", "case_id": "c1", "status": "QUEUED", "created_at": TS})
    assert experiment.kind is None and experiment.attempts is None
    publication = PublicationOut(
        id="p1",
        project_id="pr1",
        provider="github",
        kind="issue_comment",
        destination="acme/shop#1",
        status="PENDING_APPROVAL",
        spec_hash="sha256:" + "0" * 64,
        created_at=TS,
    )
    assert publication.receipt is None
    adapter = AdapterValidationOut.model_validate(
        {
            "manifest": {"name": "demo", "kind": "datastore", "version": "1.0.0"},
            "problems": ["x"],
        }
    )
    assert adapter.problems == ["x"] and adapter.reports == []
    manifest = DeletionManifest(scope="case", subject_id="c1", done=True, stores={"artifacts": 2})
    assert manifest.bytes_removed == 0
    run = RetentionRunOut(project_id="p1", dry_run=True, started_at=TS, finished_at=TS)
    assert run.metadata_rows_pruned == {}
