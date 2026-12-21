# SPDX-License-Identifier: Apache-2.0
"""Typed approvals (§9.4, TH-11, T-21, T-29).

* ``request`` binds an approval to the exact ``ApprovalScope`` (project, case, run, spec hash, action,
  materials, destinations); a new request for the same action with a different scope supersedes older
  pending ones.
* ``decide`` is reserved for human principals holding ``approval:decide`` in the project; the decider
  must echo the scope hash they reviewed. Service principals can never decide.
* ``validate_and_consume`` re-derives the scope hash from the caller's *current* spec: any change after
  approval (source revision, manifest, plan) is a mismatch. Single-use types are consumed atomically.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db.models import Approval, Run
from bugclone_api.errors import ApprovalExpiredError, ApprovalScopeMismatchError
from bugclone_api.services import outbox, runs
from bugclone_api.services._common import sanitize_text, utcnow
from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import ApprovalStatus, ApprovalType, PrincipalKind, RunEventType, Stage
from bugclone_domain.errors import ApprovalRequiredError, ConflictError, ForbiddenError, NotFoundError
from bugclone_domain.ids import new_id
from bugclone_domain.models.approvals import SINGLE_USE_TYPES, ApprovalDecision, ApprovalScope
from bugclone_domain.state import RUN_TERMINAL

DEFAULT_TTL_SECONDS = 3600


def effective_status(approval: Approval) -> ApprovalStatus:
    """Expiry is evaluated lazily: a PENDING/APPROVED approval past ``expires_at`` reads as EXPIRED."""
    if approval.status in (ApprovalStatus.PENDING, ApprovalStatus.APPROVED) and approval.expires_at <= utcnow():
        return ApprovalStatus.EXPIRED
    return approval.status


_LIVE = (ApprovalStatus.PENDING, ApprovalStatus.APPROVED)


def effective_status_clause(status: ApprovalStatus) -> Any:
    """SQL filter on the *effective* status: PENDING/APPROVED past ``expires_at`` read as EXPIRED."""
    now = utcnow()
    if status in _LIVE:
        return and_(Approval.status == status, Approval.expires_at > now)
    if status == ApprovalStatus.EXPIRED:
        return or_(
            Approval.status == ApprovalStatus.EXPIRED,
            and_(Approval.status.in_(_LIVE), Approval.expires_at <= now),
        )
    return Approval.status == status


async def get(session: AsyncSession, approval_id: str) -> Approval:
    approval = await session.get(Approval, approval_id, populate_existing=True)
    if approval is None:
        raise NotFoundError("approval not found")
    return approval


async def request(
    session: AsyncSession,
    *,
    scope: ApprovalScope,
    requested_by: str,
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
    reason: str = "",
) -> Approval:
    """Create (or return the identical pending) approval request bound to ``scope``."""
    scope_hash = scope.scope_hash()
    now = utcnow()
    same = (
        await session.execute(
            select(Approval).where(
                Approval.project_id == scope.project_id,
                Approval.scope_hash == scope_hash,
                Approval.status == ApprovalStatus.PENDING,
                Approval.expires_at > now,
            )
        )
    ).scalar_one_or_none()
    if same is not None:
        return same
    older = (
        await session.execute(
            select(Approval).where(
                Approval.project_id == scope.project_id,
                Approval.approval_type == scope.approval_type,
                Approval.status == ApprovalStatus.PENDING,
            )
        )
    ).scalars()
    for candidate in older:
        candidate_scope = candidate.scope or {}
        if (
            candidate.case_id == scope.case_id
            and candidate.run_id == scope.run_id
            and candidate_scope.get("action") == scope.action
            # A request for another destination (other issue, channel, repo) is not a newer version.
            and list(candidate_scope.get("destinations") or []) == list(scope.destinations)
        ):
            candidate.status = ApprovalStatus.SUPERSEDED
    approval = Approval(
        id=new_id(),
        project_id=scope.project_id,
        case_id=scope.case_id,
        run_id=scope.run_id,
        approval_type=scope.approval_type,
        scope=scope.model_dump(mode="json"),
        scope_hash=scope_hash,
        status=ApprovalStatus.PENDING,
        single_use=scope.approval_type in SINGLE_USE_TYPES,
        requested_by=requested_by,
        reason=sanitize_text(reason, max_len=1000),
        created_at=now,
        expires_at=now + timedelta(seconds=ttl_seconds),
    )
    session.add(approval)
    await session.flush()
    if scope.run_id is not None:
        status = (await session.execute(select(Run.status).where(Run.id == scope.run_id))).scalar_one_or_none()
        if status is not None and status not in RUN_TERMINAL:
            await runs.append_event(
                session,
                scope.run_id,
                RunEventType.APPROVAL_REQUIRED,
                stage=Stage.APPROVE,
                state=status,
                payload={
                    "approval_id": approval.id,
                    "approval_type": approval.approval_type.value,
                    "scope_hash": scope_hash,
                },
            )
    return approval


async def decide(
    session: AsyncSession,
    approval_id: str,
    *,
    decider_id: str,
    decider_kind: PrincipalKind,
    has_decide_scope: bool,
    decision: ApprovalDecision,
) -> Approval:
    """Human decision. Service principals and principals without ``approval:decide`` are refused."""
    if decider_kind != PrincipalKind.USER:
        raise ForbiddenError("service principals cannot decide approvals; a human reviewer must decide")
    if not has_decide_scope:
        raise ForbiddenError("approval:decide scope required")
    approval = await get(session, approval_id)
    status = effective_status(approval)
    if status == ApprovalStatus.EXPIRED:
        if approval.status != ApprovalStatus.EXPIRED:
            approval.status = ApprovalStatus.EXPIRED
            await session.flush()
        raise ApprovalExpiredError("approval expired; request a new review", details={"approval_id": approval_id})
    if status != ApprovalStatus.PENDING:
        raise ConflictError(
            f"approval is {status.value}, not pending", details={"approval_id": approval_id, "status": status.value}
        )
    if decision.reviewed_scope_hash != approval.scope_hash:
        raise ApprovalScopeMismatchError(
            "reviewed scope hash does not match the approval scope",
            details={"approval_id": approval_id, "scope_hash": approval.scope_hash},
        )
    now = utcnow()
    approval.status = ApprovalStatus.APPROVED if decision.decision == "approve" else ApprovalStatus.REJECTED
    approval.approved_by = decider_id
    approval.decided_at = now
    approval.comment = sanitize_text(decision.comment, max_len=2000) if decision.comment else None
    await session.flush()
    await outbox.add(
        session,
        event_type="approval.decided",
        aggregate_type="approval",
        aggregate_id=approval.id,
        dedup_key=f"approval.decided:{approval.id}",
        project_id=approval.project_id,
        payload={
            "approval_id": approval.id,
            "approval_type": approval.approval_type.value,
            "decision": approval.status.value,
            "run_id": approval.run_id,
            "case_id": approval.case_id,
        },
    )
    if approval.run_id is not None:
        run_status = (await session.execute(select(Run.status).where(Run.id == approval.run_id))).scalar_one_or_none()
        if run_status is not None and run_status not in RUN_TERMINAL:
            await runs.append_event(
                session,
                approval.run_id,
                RunEventType.STAGE_PROGRESS,
                stage=Stage.APPROVE,
                state=run_status,
                payload={"approval_id": approval.id, "decision": approval.status.value},
            )
    return approval


async def validate_and_consume(
    session: AsyncSession,
    *,
    approval_id: str,
    scope: ApprovalScope | None = None,
    expected_scope_hash: str | None = None,
    approval_type: ApprovalType | None = None,
) -> Approval:
    """Check an approval against the *current* scope and consume it when single-use.

    Raises APPROVAL_SCOPE_MISMATCH if the spec changed after approval (T-29), APPROVAL_EXPIRED when stale
    (T-21), APPROVAL_REQUIRED while pending/rejected/superseded and CONFLICT when already consumed.
    """
    if scope is None and expected_scope_hash is None:
        raise ApprovalScopeMismatchError("the current scope (or its hash) is required to validate an approval")
    approval = await get(session, approval_id)
    if approval_type is not None and approval.approval_type != approval_type:
        raise ApprovalScopeMismatchError(
            "approval type does not match the requested action",
            details={"approval_id": approval_id, "approval_type": approval.approval_type.value},
        )
    current_hash = scope.scope_hash() if scope is not None else expected_scope_hash
    stored_hash = content_hash(approval.scope)
    if current_hash != approval.scope_hash or stored_hash != approval.scope_hash:
        raise ApprovalScopeMismatchError(
            "approved scope differs from the current spec; a new human review is required",
            details={"approval_id": approval_id},
        )
    status = effective_status(approval)
    if status == ApprovalStatus.CONSUMED:
        raise ConflictError(
            "single-use approval was already consumed; request a new approval", details={"approval_id": approval_id}
        )
    if status == ApprovalStatus.EXPIRED:
        if approval.status != ApprovalStatus.EXPIRED:
            approval.status = ApprovalStatus.EXPIRED
            await session.flush()
        raise ApprovalExpiredError("approval expired; request a new review", details={"approval_id": approval_id})
    if status != ApprovalStatus.APPROVED:
        raise ApprovalRequiredError(
            f"approval is {status.value}", approval_id=approval_id, details={"status": status.value}
        )
    if approval.single_use:
        consumed = await session.execute(
            update(Approval)
            .where(Approval.id == approval_id, Approval.status == ApprovalStatus.APPROVED)
            .values(status=ApprovalStatus.CONSUMED, consumed_at=utcnow(), version=Approval.version + 1)
            .execution_options(synchronize_session=False)
        )
        if consumed.rowcount != 1:  # type: ignore[attr-defined]
            raise ConflictError("approval was consumed concurrently", details={"approval_id": approval_id})
        approval = await get(session, approval_id)
    return approval


async def find_reusable(
    session: AsyncSession, *, project_id: str, scope_hash: str, approval_type: ApprovalType
) -> Approval | None:
    """Latest non-final approval for exactly this scope (used by 'request or proceed' flows)."""
    rows = (
        await session.execute(
            select(Approval)
            .where(
                Approval.project_id == project_id,
                Approval.scope_hash == scope_hash,
                Approval.approval_type == approval_type,
                Approval.status.in_([ApprovalStatus.PENDING, ApprovalStatus.APPROVED]),
            )
            .order_by(Approval.created_at.desc())
        )
    ).scalars()
    for approval in rows:
        if effective_status(approval) in (ApprovalStatus.PENDING, ApprovalStatus.APPROVED):
            return approval
    return None


def summary(approval: Approval) -> dict[str, Any]:
    return {
        "approval_id": approval.id,
        "approval_type": approval.approval_type.value,
        "status": effective_status(approval).value,
        "scope_hash": approval.scope_hash,
    }
