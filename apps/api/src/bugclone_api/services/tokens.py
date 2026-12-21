# SPDX-License-Identifier: Apache-2.0
"""Bearer tokens: bootstrap owner token and scoped service tokens (FR-47, NFR-25).

Tokens look like ``bct_<43 urlsafe chars>`` (256 bits). Only ``sha256(token)`` is stored; the plaintext
is returned exactly once. Tokens carry a scope cap and an optional project allow-list, expire and can be
revoked. Minting never escalates: requested scopes must be held by the caller.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db.models import Membership, Principal, ServiceToken
from bugclone_api.principal import AuthPrincipal
from bugclone_api.rbac import ALL_SCOPES, SERVICE_FORBIDDEN_SCOPES, effective_project_scopes
from bugclone_api.services import access
from bugclone_api.services._common import utcnow
from bugclone_domain.enums import PrincipalKind, Role, Scope
from bugclone_domain.errors import ForbiddenError, NotFoundError, PolicyDeniedError, ValidationFailedError
from bugclone_domain.ids import new_id
from bugclone_domain.models.api import TokenCreate

TOKEN_PREFIX = "bct_"
BOOTSTRAP_SUBJECT = "local:owner"


def generate_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def digest_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def looks_like_token(value: str) -> bool:
    return value.startswith(TOKEN_PREFIX) and 20 <= len(value) <= 200


@dataclass(frozen=True)
class IssuedToken:
    token: ServiceToken
    plaintext: str


async def find_active(session: AsyncSession, plaintext: str) -> tuple[ServiceToken, Principal] | None:
    digest = digest_token(plaintext)
    row = (
        await session.execute(
            select(ServiceToken, Principal)
            .join(Principal, Principal.id == ServiceToken.principal_id)
            .where(ServiceToken.token_digest == digest)
        )
    ).first()
    if row is None:
        return None
    token, principal = row
    # constant-time re-check guards against digest prefix tricks in custom DB collations
    if not hmac.compare_digest(token.token_digest, digest):
        return None
    now = utcnow()
    if token.revoked_at is not None or token.expires_at <= now or principal.disabled_at is not None:
        return None
    return token, principal


async def issue(
    session: AsyncSession,
    *,
    principal_id: str,
    name: str,
    scopes: frozenset[Scope],
    project_ids: list[str],
    expires_at: datetime,
    created_by: str | None,
    is_bootstrap: bool = False,
) -> IssuedToken:
    plaintext = generate_token()
    token = ServiceToken(
        id=new_id(),
        principal_id=principal_id,
        name=name[:100],
        token_digest=digest_token(plaintext),
        token_prefix=plaintext[:12],
        scopes=sorted(s.value for s in scopes),
        project_ids=sorted(set(project_ids)),
        is_bootstrap=is_bootstrap,
        created_by=created_by,
        expires_at=expires_at,
    )
    session.add(token)
    await session.flush()
    return IssuedToken(token, plaintext)


async def create_for_request(session: AsyncSession, *, actor: AuthPrincipal, request: TokenCreate) -> IssuedToken:
    """POST /tokens. USER kind: a personal token for the caller. SERVICE kind: a new service principal
    with memberships (role ``request.role``) in projects the caller owns."""
    requested = frozenset(request.scopes)
    if not requested <= actor.token_scopes:
        raise ForbiddenError(
            "requested scopes exceed the caller's token scopes",
            details={"missing": sorted(s.value for s in requested - actor.token_scopes)},
        )
    if Scope.WORKERS_ADMIN in requested and not actor.has_global_scope(Scope.WORKERS_ADMIN):
        raise ForbiddenError("workers:admin can only be delegated by an operator")
    expires_at = utcnow() + timedelta(days=request.expires_in_days)
    projects = sorted(set(request.project_ids))
    for project_id in projects:
        await access.require_project(
            session, actor, project_id, Scope.PROJECT_ADMIN if request.kind == PrincipalKind.SERVICE else None
        )
    if request.kind == PrincipalKind.USER:
        if not actor.is_human:
            raise ForbiddenError("service principals cannot mint user tokens")
        return await issue(
            session,
            principal_id=actor.id,
            name=request.name,
            scopes=requested,
            project_ids=projects,
            expires_at=expires_at,
            created_by=actor.id,
        )
    if request.role == Role.OWNER:
        raise PolicyDeniedError("service principals cannot hold the owner role")
    if not projects and not actor.is_bootstrap_admin:
        raise ValidationFailedError("service tokens must be restricted to at least one project (project_ids)")
    service = Principal(
        id=new_id(),
        kind=PrincipalKind.SERVICE,
        subject=f"service:{new_id()}",
        display_name=request.name,
        system_roles=["operator"] if Scope.WORKERS_ADMIN in requested else [],
        created_by=actor.id,
    )
    session.add(service)
    await session.flush()
    for project_id in projects:
        session.add(
            Membership(
                id=new_id(), project_id=project_id, principal_id=service.id, role=request.role, created_by=actor.id
            )
        )
    await session.flush()
    return await issue(
        session,
        principal_id=service.id,
        name=request.name,
        scopes=requested - SERVICE_FORBIDDEN_SCOPES,
        project_ids=projects,
        expires_at=expires_at,
        created_by=actor.id,
    )


async def list_for(session: AsyncSession, actor: AuthPrincipal) -> list[ServiceToken]:
    stmt = select(ServiceToken).order_by(ServiceToken.created_at.desc(), ServiceToken.id.desc())
    if not actor.is_bootstrap_admin:
        stmt = stmt.where((ServiceToken.principal_id == actor.id) | (ServiceToken.created_by == actor.id))
    return list((await session.execute(stmt)).scalars().all())


async def revoke(session: AsyncSession, actor: AuthPrincipal, token_id: str) -> ServiceToken:
    token = await session.get(ServiceToken, token_id)
    if token is None or not (
        actor.is_bootstrap_admin or token.principal_id == actor.id or token.created_by == actor.id
    ):
        raise NotFoundError("token not found")
    if token.revoked_at is None:
        token.revoked_at = utcnow()
        await session.flush()
    return token


async def ensure_bootstrap_principal(session: AsyncSession) -> Principal:
    principal = (
        await session.execute(select(Principal).where(Principal.subject == BOOTSTRAP_SUBJECT))
    ).scalar_one_or_none()
    if principal is None:
        principal = Principal(
            id=new_id(),
            kind=PrincipalKind.USER,
            subject=BOOTSTRAP_SUBJECT,
            display_name="Local owner",
            system_roles=["operator"],
            is_bootstrap_admin=True,
        )
        session.add(principal)
        await session.flush()
    return principal


async def ensure_bootstrap_token(
    session: AsyncSession, *, existing_plaintext: str | None, ttl_days: int
) -> tuple[Principal, IssuedToken | None, ServiceToken]:
    """Reuse the token in ``{home}/token`` when it is still valid; otherwise rotate (old ones revoked).

    Returns ``(principal, issued_or_none, active_token_row)``; ``issued`` is set only when a new
    plaintext must be written to the token file.
    """
    principal = await ensure_bootstrap_principal(session)
    if existing_plaintext:
        found = await find_active(session, existing_plaintext.strip())
        if found is not None and found[0].is_bootstrap and found[1].id == principal.id:
            return principal, None, found[0]
    now = utcnow()
    stale = (
        await session.execute(
            select(ServiceToken).where(
                ServiceToken.principal_id == principal.id,
                ServiceToken.is_bootstrap.is_(True),
                ServiceToken.revoked_at.is_(None),
            )
        )
    ).scalars()
    for token in stale:
        token.revoked_at = now
    issued = await issue(
        session,
        principal_id=principal.id,
        name="bootstrap",
        scopes=ALL_SCOPES,
        project_ids=[],
        expires_at=now + timedelta(days=ttl_days),
        created_by=principal.id,
        is_bootstrap=True,
    )
    return principal, issued, issued.token


def project_scopes_for(actor: AuthPrincipal, role: Role | None, additional: list[str]) -> frozenset[Scope]:
    return effective_project_scopes(
        kind=actor.kind,
        token_scopes=actor.token_scopes,
        is_bootstrap_admin=actor.is_bootstrap_admin,
        role=role,
        additional_scopes=additional,
    )
