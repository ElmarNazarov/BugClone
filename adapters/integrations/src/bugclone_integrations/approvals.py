# SPDX-License-Identifier: Apache-2.0
"""Approval enforcement for outbound integration actions (§9.4, TH-11, T-21, T-29).

An approval object (``ApprovalRecord`` from the domain or the ``ApprovalOut`` REST DTO) authorizes
exactly one scope: approval type, project, optional case/run, action, destination and the
``spec_hash`` of the exact sanitized payload the human reviewed. Anything else is rejected.
Single-use approvals are consumed through an :class:`ApprovalLedger` (the API plugs in its
transactional ``approvals.validate_and_consume`` service; :class:`InMemoryApprovalLedger` is the
default for local use and tests).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Protocol, runtime_checkable

from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import ApprovalStatus, ApprovalType, ErrorCode
from bugclone_domain.models.api import ApprovalOut
from bugclone_domain.models.approvals import SINGLE_USE_TYPES, ApprovalRecord, ApprovalScope
from bugclone_integrations.errors import PublishApprovalError

ApprovalLike = ApprovalRecord | ApprovalOut

#: Approval type used for attachment downloads (no dedicated enum member exists; see README).
ATTACHMENT_FETCH_APPROVAL = ApprovalType.FETCH_PRIVATE_REPO
ATTACHMENT_FETCH_ACTION = "fetch_issue_attachments"
ATTACHMENT_FETCH_DESTINATION = "bugclone:quarantine"


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _fail(message: str, code: ErrorCode, *, provider: str, **details: object) -> PublishApprovalError:
    return PublishApprovalError(
        message,
        provider=provider,
        operation="approval_check",
        code=code,
        details={k: v for k, v in details.items() if v is not None},
    )


def validate_approval(
    approval: ApprovalLike | None,
    *,
    provider: str,
    required_type: ApprovalType,
    project_id: str,
    action: str,
    destination: str,
    spec_hash: str,
    case_id: str | None = None,
    run_id: str | None = None,
    now: datetime | None = None,
    material: str | None = None,
) -> ApprovalScope:
    """Raise :class:`PublishApprovalError` unless ``approval`` authorizes exactly this action."""
    if approval is None:
        raise _fail(
            f"{action} requires an approved {required_type.value} approval",
            ErrorCode.APPROVAL_REQUIRED,
            provider=provider,
            approval_type=required_type.value,
        )
    approval_id = approval.id
    if approval.approval_type != required_type or approval.scope.approval_type != required_type:
        raise _fail(
            f"approval type {approval.approval_type.value} does not authorize {action}",
            ErrorCode.APPROVAL_SCOPE_MISMATCH,
            provider=provider,
            approval_id=approval_id,
            approval_type=required_type.value,
        )
    status = approval.status
    if status in (ApprovalStatus.PENDING, ApprovalStatus.REJECTED):
        raise _fail(
            f"approval is {status.value}; a human must approve it first",
            ErrorCode.APPROVAL_REQUIRED,
            provider=provider,
            approval_id=approval_id,
        )
    if status in (ApprovalStatus.EXPIRED, ApprovalStatus.CONSUMED, ApprovalStatus.SUPERSEDED):
        raise _fail(
            f"approval is {status.value}; request a new review",
            ErrorCode.APPROVAL_EXPIRED,
            provider=provider,
            approval_id=approval_id,
        )
    if status != ApprovalStatus.APPROVED or not approval.approved_by:
        raise _fail("approval has no recorded approver", ErrorCode.APPROVAL_REQUIRED, provider=provider)
    current = _aware(now or datetime.now(UTC))
    if _aware(approval.expires_at) <= current:
        raise _fail(
            "approval expired; request a new review",
            ErrorCode.APPROVAL_EXPIRED,
            provider=provider,
            approval_id=approval_id,
        )
    scope = approval.scope
    if content_hash(scope) != approval.scope_hash:
        raise _fail(
            "approval scope integrity check failed",
            ErrorCode.APPROVAL_SCOPE_MISMATCH,
            provider=provider,
            approval_id=approval_id,
        )
    if approval.project_id != project_id or scope.project_id != project_id:
        raise _fail(
            "approval belongs to a different project",
            ErrorCode.APPROVAL_SCOPE_MISMATCH,
            provider=provider,
            approval_id=approval_id,
        )
    for field_name, expected in (("case_id", case_id), ("run_id", run_id)):
        approved_value = getattr(scope, field_name)
        if approved_value is not None and approved_value != expected:
            raise _fail(
                f"approval is bound to a different {field_name}",
                ErrorCode.APPROVAL_SCOPE_MISMATCH,
                provider=provider,
                approval_id=approval_id,
            )
    if scope.action != action:
        raise _fail(
            f"approval authorizes action {scope.action!r}, not {action!r}",
            ErrorCode.APPROVAL_SCOPE_MISMATCH,
            provider=provider,
            approval_id=approval_id,
        )
    if destination not in scope.destinations:
        raise _fail(
            "approval does not cover this destination",
            ErrorCode.APPROVAL_SCOPE_MISMATCH,
            provider=provider,
            approval_id=approval_id,
        )
    if material is not None and material not in scope.materials:
        raise _fail(
            "approval does not cover this material",
            ErrorCode.APPROVAL_SCOPE_MISMATCH,
            provider=provider,
            approval_id=approval_id,
        )
    if scope.spec_hash != spec_hash:
        raise _fail(
            "content changed after approval; the reviewed spec hash does not match",
            ErrorCode.APPROVAL_SCOPE_MISMATCH,
            provider=provider,
            approval_id=approval_id,
        )
    return scope


def is_single_use(approval: ApprovalLike) -> bool:
    return bool(approval.single_use) or approval.approval_type in SINGLE_USE_TYPES


@runtime_checkable
class ApprovalLedger(Protocol):
    """Consumption record for single-use approvals."""

    async def consume(self, approval_id: str, scope_hash: str) -> bool:
        """Mark consumed; return ``False`` if it was already consumed."""
        ...

    async def release(self, approval_id: str) -> None:
        """Undo a consumption when the provider provably did not apply the action."""
        ...


class InMemoryApprovalLedger:
    """Process-local ledger (local profile, tests)."""

    def __init__(self) -> None:
        self._consumed: dict[str, str] = {}
        self._lock = asyncio.Lock()

    async def consume(self, approval_id: str, scope_hash: str) -> bool:
        async with self._lock:
            if approval_id in self._consumed:
                return False
            self._consumed[approval_id] = scope_hash
            return True

    async def release(self, approval_id: str) -> None:
        async with self._lock:
            self._consumed.pop(approval_id, None)

    def is_consumed(self, approval_id: str) -> bool:
        return approval_id in self._consumed


def attachment_fetch_scope(
    *,
    project_id: str,
    urls: Iterable[str],
    case_id: str | None = None,
    expected_effect: str = "Download issue attachments into the BugClone quarantine for sanitization",
) -> ApprovalScope:
    """The approval scope a human reviews before issue attachments are downloaded."""
    materials = sorted(set(urls))
    return ApprovalScope(
        approval_type=ATTACHMENT_FETCH_APPROVAL,
        project_id=project_id,
        case_id=case_id,
        spec_hash=content_hash({"attachments": materials}),
        action=ATTACHMENT_FETCH_ACTION,
        materials=materials,
        destinations=[ATTACHMENT_FETCH_DESTINATION],
        expected_effect=expected_effect,
    )


def validate_attachment_approval(
    approval: ApprovalLike | None,
    *,
    provider: str,
    project_id: str,
    url: str,
    case_id: str | None = None,
    now: datetime | None = None,
) -> None:
    if approval is None:
        raise _fail(
            "attachment download requires an approval; attachments are never fetched automatically",
            ErrorCode.APPROVAL_REQUIRED,
            provider=provider,
            approval_type=ATTACHMENT_FETCH_APPROVAL.value,
        )
    validate_approval(
        approval,
        provider=provider,
        required_type=ATTACHMENT_FETCH_APPROVAL,
        project_id=project_id,
        action=ATTACHMENT_FETCH_ACTION,
        destination=ATTACHMENT_FETCH_DESTINATION,
        spec_hash=approval.scope.spec_hash,
        case_id=case_id,
        now=now,
        material=url,
    )
    expected = content_hash({"attachments": sorted(set(approval.scope.materials))})
    if approval.scope.spec_hash != expected:
        raise _fail(
            "attachment approval spec hash does not match its materials",
            ErrorCode.APPROVAL_SCOPE_MISMATCH,
            provider=provider,
            approval_id=approval.id,
        )


Clock = Callable[[], datetime]

__all__ = [
    "ATTACHMENT_FETCH_ACTION",
    "ATTACHMENT_FETCH_APPROVAL",
    "ATTACHMENT_FETCH_DESTINATION",
    "ApprovalLedger",
    "ApprovalLike",
    "Clock",
    "InMemoryApprovalLedger",
    "attachment_fetch_scope",
    "is_single_use",
    "validate_approval",
    "validate_attachment_approval",
]
