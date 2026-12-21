# SPDX-License-Identifier: Apache-2.0
"""Human approval gates of a run (Master §7.2, FR-19, TH-11).

The worker only *requests* approvals (as its service principal) and *validates* them against the
exact current scope; deciding is reserved to human principals. A gate either returns the approved
approval or raises ``WaitForApproval`` so the driver parks the run in WAITING_APPROVAL; the
``approval.decided`` handler moves it back to PLANNING and the workflow replays to this gate.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from bugclone_api.db.models import Case
from bugclone_api.errors import IdempotencyConflictError
from bugclone_api.services import analysis as analysis_service
from bugclone_api.services import approvals
from bugclone_domain.compile import compile_executable_plan
from bugclone_domain.enums import ApprovalStatus, ApprovalType
from bugclone_domain.errors import NotFoundError, PolicyDeniedError
from bugclone_domain.models.approvals import ApprovalScope
from bugclone_domain.models.oracle import TestPlan
from bugclone_orchestrator.signals import WaitForApproval

LAUNCH_DESTINATIONS = ["local-sandbox"]


@dataclass(frozen=True)
class GrantedApproval:
    approval_id: str
    scope_hash: str


def normalized_plan(plan: TestPlan) -> TestPlan:
    """The plan exactly as ``submit_plan`` stores and approves it (compiled oracle)."""
    compiled, _ = compile_executable_plan(plan.oracle)
    return plan.model_copy(update={"oracle": compiled})


def _ttl(ctx: Any) -> int:
    configured = ctx.config.approval_ttl_s
    return int(configured if configured else ctx.settings.approval_ttl_seconds)


async def launch_plan_gate(ctx: Any, *, case_id: str, plan: TestPlan, requested_by: str) -> GrantedApproval:
    """LAUNCH_PLAN approval bound to the normalized plan hash (which includes the AppSpec hash)."""
    plan = normalized_plan(plan)
    async with ctx.database.transaction() as session:
        case = await session.get(Case, case_id)
        if case is None:
            raise NotFoundError("case not found")
        scope = analysis_service.plan_scope(case, plan)
        scope_hash = scope.scope_hash()
        approval = await approvals.find_reusable(
            session, project_id=case.project_id, scope_hash=scope_hash, approval_type=ApprovalType.LAUNCH_PLAN
        )
        if approval is None:
            try:
                _, approval = await analysis_service.submit_plan(
                    session, case=case, plan=plan, submitted_by=requested_by, ttl_seconds=_ttl(ctx)
                )
            except IdempotencyConflictError:
                # Same plan id, different content (e.g. a re-planned AppSpec): approve it under a new id.
                plan = plan.model_copy(update={"plan_id": f"{plan.plan_id[:40]}-{plan.spec_hash()[7:19]}"})
                scope = analysis_service.plan_scope(case, plan)
                scope_hash = scope.scope_hash()
                _, approval = await analysis_service.submit_plan(
                    session, case=case, plan=plan, submitted_by=requested_by, ttl_seconds=_ttl(ctx)
                )
        status = approvals.effective_status(approval)
        approval_id = approval.id
        if status == ApprovalStatus.APPROVED:
            await approvals.validate_and_consume(
                session, approval_id=approval_id, scope=scope, approval_type=ApprovalType.LAUNCH_PLAN
            )
            return GrantedApproval(approval_id, scope_hash)
    raise WaitForApproval(approval_id, f"launch plan {plan.plan_id} needs a human review")


async def scoped_gate(
    ctx: Any,
    *,
    scope: ApprovalScope,
    requested_by: str,
    reason: str,
    request_if_missing: bool = True,
) -> GrantedApproval | None:
    """Generic gate: approved -> granted; pending -> wait; missing -> request (then wait) or ``None``."""
    scope_hash = scope.scope_hash()
    async with ctx.database.transaction() as session:
        approval = await approvals.find_reusable(
            session, project_id=scope.project_id, scope_hash=scope_hash, approval_type=scope.approval_type
        )
        if approval is not None and approvals.effective_status(approval) == ApprovalStatus.APPROVED:
            await approvals.validate_and_consume(
                session, approval_id=approval.id, scope=scope, approval_type=scope.approval_type
            )
            return GrantedApproval(approval.id, scope_hash)
        if approval is None:
            if not request_if_missing:
                return None
            approval = await approvals.request(
                session, scope=scope, requested_by=requested_by, ttl_seconds=_ttl(ctx), reason=reason
            )
        approval_id = approval.id
    raise WaitForApproval(approval_id, reason)


async def is_approved(ctx: Any, scope: ApprovalScope) -> GrantedApproval | None:
    """Approved (and still valid) approval for exactly ``scope``; never requests one."""
    async with ctx.database.transaction() as session:
        approval = await approvals.find_reusable(
            session, project_id=scope.project_id, scope_hash=scope.scope_hash(), approval_type=scope.approval_type
        )
        if approval is None or approvals.effective_status(approval) != ApprovalStatus.APPROVED:
            return None
        await approvals.validate_and_consume(
            session, approval_id=approval.id, scope=scope, approval_type=scope.approval_type
        )
        return GrantedApproval(approval.id, scope.scope_hash())


async def approved_build_egress(
    ctx: Any, *, project_id: str, app_spec_hash: str, services: list[str]
) -> GrantedApproval | None:
    """An approved ENABLE_DEPENDENCY_EGRESS of this project for exactly this AppSpec hash whose
    services cover ``services`` - requested for any case, a campaign or the project. One approved
    build egress is reused by every run of the same AppSpec (INTERFACES 3); a changed AppSpec (other
    images, other build contexts) needs a new review. Never requests one."""
    from sqlalchemy import select

    from bugclone_api.db.models import Approval
    from bugclone_domain.canonical import content_hash

    wanted = set(services)
    async with ctx.database.transaction() as session:
        rows = (
            await session.execute(
                select(Approval)
                .where(
                    Approval.project_id == project_id,
                    Approval.approval_type == ApprovalType.ENABLE_DEPENDENCY_EGRESS,
                    Approval.status == ApprovalStatus.APPROVED,
                )
                .order_by(Approval.created_at.desc())
            )
        ).scalars()
        for approval in rows:
            scope = approval.scope or {}
            if (
                approvals.effective_status(approval) != ApprovalStatus.APPROVED
                or scope.get("spec_hash") != app_spec_hash
                or not wanted <= set(scope.get("materials") or wanted)
                or content_hash(scope) != approval.scope_hash
            ):
                continue
            await approvals.validate_and_consume(
                session,
                approval_id=approval.id,
                expected_scope_hash=approval.scope_hash,
                approval_type=ApprovalType.ENABLE_DEPENDENCY_EGRESS,
            )
            return GrantedApproval(approval.id, approval.scope_hash)
    return None


def egress_scope(*, project_id: str, case_id: str | None, app_spec_hash: str, services: list[str]) -> ApprovalScope:
    """ENABLE_DEPENDENCY_EGRESS for the image builds of one AppSpec (build step only, never execution)."""
    return ApprovalScope(
        approval_type=ApprovalType.ENABLE_DEPENDENCY_EGRESS,
        project_id=project_id,
        case_id=case_id,
        spec_hash=app_spec_hash,
        action="enable_dependency_egress",
        materials=sorted(services),
        destinations=["package-registries"],
        expected_effect="image builds of the listed services may download dependencies; execution stays offline",
    )


def reference_data_scope(*, project_id: str, case_id: str, artifact_id: str, artifact_sha256: str) -> ApprovalScope:
    """USE_REFERENCE_DATA: reduce an approved reference dataset inside the local sandbox only."""
    return ApprovalScope(
        approval_type=ApprovalType.USE_REFERENCE_DATA,
        project_id=project_id,
        case_id=case_id,
        spec_hash=f"sha256:{artifact_sha256}",
        action="use_reference_data",
        materials=[artifact_id],
        destinations=["local-sandbox"],
        expected_effect="load the reference dataset into the sandbox and reduce it; only synthetic output is exported",
    )


def ensure_plan_matches_app(plan: TestPlan, app_spec_hash: str) -> TestPlan:
    """A plan that pins an AppSpec hash runs only against that AppSpec; a plan reviewed for another
    one is refused. A plan without a pinned hash (hand-written) is used exactly as reviewed: its
    approval stays valid and the launch is bound to the case's immutable source snapshot, whose
    AppSpec hash is recorded in the launch manifest."""
    if plan.app_spec_hash is None:
        return plan
    if plan.app_spec_hash != app_spec_hash:
        raise PolicyDeniedError(
            "the test plan was reviewed for a different application spec; submit it again for the current source",
            details={"plan_id": plan.plan_id},
        )
    return plan
