# SPDX-License-Identifier: Apache-2.0
"""The worker's service principal (author of approval requests, internal artifacts and capsules).

Service principals can never decide approvals (``approvals.decide`` refuses non-USER kinds), so the
worker can request reviews but never grant them (TH-11).
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db.models import Principal
from bugclone_domain.enums import PrincipalKind
from bugclone_domain.ids import new_id

SERVICE_SUBJECT = "service:bugclone-orchestrator"
SERVICE_DISPLAY_NAME = "BugClone orchestrator"


async def _lookup(session: AsyncSession) -> str | None:
    existing = (
        await session.execute(select(Principal.id).where(Principal.subject == SERVICE_SUBJECT))
    ).scalar_one_or_none()
    return None if existing is None else str(existing)


async def ensure_service_principal(session: AsyncSession) -> str:
    """Id of the service principal, created on first use. Runs that start together may race to
    create it: the insert runs in a savepoint, and the loser reads the winner's row."""
    existing = await _lookup(session)
    if existing is not None:
        return existing
    principal = Principal(
        id=new_id(),
        kind=PrincipalKind.SERVICE,
        subject=SERVICE_SUBJECT,
        display_name=SERVICE_DISPLAY_NAME,
        system_roles=[],
        is_bootstrap_admin=False,
    )
    try:
        async with session.begin_nested():
            session.add(principal)
    except IntegrityError:
        winner = await _lookup(session)
        if winner is None:
            raise
        return winner
    return str(principal.id)
