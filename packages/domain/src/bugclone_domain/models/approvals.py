# SPDX-License-Identifier: Apache-2.0
"""Typed approvals (§9.4, TH-11). An approval is bound to scope, project, case, spec hash, action,
expiry and actor. Write/export approvals are single-consume. Agents (service principals) can request
approvals but can never decide them."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import Field

from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import ApprovalStatus, ApprovalType
from bugclone_domain.models.common import StrictModel

SINGLE_USE_TYPES: frozenset[ApprovalType] = frozenset(
    {
        ApprovalType.EXPORT_CAPSULE,
        ApprovalType.EXPORT_PRIVATE_CODE,
        ApprovalType.PUBLISH_ISSUE,
        ApprovalType.DELETE_PROJECT,
        ApprovalType.DELETE_CASE,
        ApprovalType.CREATE_PULL_REQUEST,
        ApprovalType.SEND_SANITIZED_TO_PROVIDER,
        ApprovalType.PUBLISH_CHECK_RUN,
        ApprovalType.PUBLISH_CHAT,
        ApprovalType.DOWNLOAD_ARTIFACT,
    }
)


class ApprovalScope(StrictModel):
    approval_type: ApprovalType
    project_id: str
    case_id: str | None = None
    run_id: str | None = None
    spec_hash: str = Field(description="Hash of the exact spec/manifest/plan being approved")
    action: str = Field(description="Machine action name, e.g. launch_run, export_capsule")
    materials: list[str] = Field(default_factory=list, description="Artifact ids / refs involved")
    destinations: list[str] = Field(default_factory=list, description="Where data goes (provider, repo, file)")
    expected_effect: str = ""

    def scope_hash(self) -> str:
        return content_hash(self)


class ApprovalRequest(StrictModel):
    scope: ApprovalScope
    ttl_seconds: int = Field(default=3600, ge=60, le=7 * 86_400)
    reason: str = ""


class ApprovalDecision(StrictModel):
    decision: Literal["approve", "reject"]
    reviewed_scope_hash: str = Field(description="The scope hash the human actually reviewed")
    comment: str | None = Field(default=None, max_length=2000)


class ApprovalRecord(StrictModel):
    id: str
    project_id: str
    case_id: str | None = None
    run_id: str | None = None
    approval_type: ApprovalType
    scope: ApprovalScope
    scope_hash: str
    status: ApprovalStatus
    requested_by: str
    approved_by: str | None = None
    single_use: bool = False
    created_at: datetime
    expires_at: datetime
    decided_at: datetime | None = None
    consumed_at: datetime | None = None
    reason: str = ""
    comment: str | None = None
