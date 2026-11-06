"""The worker's service principal (author of approval requests, internal artifacts and capsules).

Service principals can never decide approvals (``approvals.decide`` refuses non-USER kinds), so the
worker can request reviews but never grant them (TH-11).
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db.models import Principal
from bugclone_domain.enums import PrincipalKind
from bugclone_domain.ids import new_id

SERVICE_SUBJECT = "service:bugclone-orchestrator"
SERVICE_DISPLAY_NAME = "BugClone orchestrator"


async def ensure_service_principal(session: AsyncSession) -> str:
    existing = (
        await session.execute(select(Principal.id).where(Principal.subject == SERVICE_SUBJECT))
    ).scalar_one_or_none()
    if existing is not None:
        return str(existing)
    principal = Principal(
        id=new_id(),
        kind=PrincipalKind.SERVICE,
        subject=SERVICE_SUBJECT,
        display_name=SERVICE_DISPLAY_NAME,
        system_roles=[],
        is_bootstrap_admin=False,
    )
    session.add(principal)
    await session.flush()
    return str(principal.id)
