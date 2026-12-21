# SPDX-License-Identifier: Apache-2.0
"""Side effects of human approval decisions that the API applies synchronously.

``DELETE_CASE`` / ``DELETE_PROJECT``: an approval consumes itself and moves the resource to DELETING in
the decision's transaction, queueing the deletion job. Other approval types are consumed by the
component that performs the gated action (workflow for LAUNCH_PLAN, download for EXPORT_CAPSULE, ...).

``PUBLISH_ISSUE`` / ``CREATE_PULL_REQUEST``: an APPROVED decision queues ``integration.publish`` for the
publication bound to the approval (the worker consumes the approval right before contacting the
provider); a REJECTED decision closes the publication.

``INSTALL_ADAPTER``: an APPROVED decision records the per-project adapter installation approval.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db.models import Approval, Case, Project
from bugclone_api.services import adapters, approvals, cases, integrations, projects
from bugclone_domain.enums import ApprovalStatus, ApprovalType


async def apply_decision(session: AsyncSession, approval: Approval, *, actor_id: str) -> None:
    if approval.approval_type in integrations.PUBLISH_APPROVAL_TYPES:
        await integrations.on_approval_decided(session, approval)
        return
    if approval.approval_type == ApprovalType.INSTALL_ADAPTER:
        await adapters.on_approval_decided(session, approval, actor_id=actor_id)
        return
    if approval.status != ApprovalStatus.APPROVED:
        return
    if approval.approval_type == ApprovalType.DELETE_CASE and approval.case_id:
        case = await session.get(Case, approval.case_id)
        if case is None:
            return
        await approvals.validate_and_consume(
            session, approval_id=approval.id, scope=cases.delete_scope(case), approval_type=ApprovalType.DELETE_CASE
        )
        await cases.start_deletion(session, case, actor_id=actor_id, approval_id=approval.id)
    elif approval.approval_type == ApprovalType.DELETE_PROJECT:
        project = await session.get(Project, approval.project_id)
        if project is None:
            return
        await approvals.validate_and_consume(
            session,
            approval_id=approval.id,
            scope=projects.delete_scope(project),
            approval_type=ApprovalType.DELETE_PROJECT,
        )
        await projects.start_deletion(session, project, actor_id=actor_id, approval_id=approval.id)
