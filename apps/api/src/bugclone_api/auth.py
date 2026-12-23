# SPDX-License-Identifier: Apache-2.0
"""Authentication and request context (FR-47, TH-07, NFR-25).

Credentials (``Authorization: Bearer ...``):

* ``bct_...`` - bootstrap owner token or scoped service/personal token; only ``sha256(token)`` is stored.
  The bootstrap token is accepted from loopback clients only (unless disabled by configuration).
* a JWT - OIDC ID/access token validated against the configured issuer, audience and JWKS
  (``pyjwt[crypto]``). OIDC users are provisioned on first login; permissions come from memberships.

FastAPI dependencies: :func:`current_principal`, :func:`get_ctx`, :func:`require_scope`,
:func:`require_project_role`.
"""

from __future__ import annotations

import ipaddress
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Literal

import httpx
import jwt
from fastapi import Depends, Request
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError as SAIntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db.models import Membership, Principal, ServiceToken
from bugclone_api.errors import QuotaExceededError
from bugclone_api.principal import AuthPrincipal
from bugclone_api.rbac import ALL_SCOPES, GLOBAL_SCOPES, SERVICE_FORBIDDEN_SCOPES, parse_scopes
from bugclone_api.services import access, audit, tokens
from bugclone_api.services._common import sanitize_text, utcnow
from bugclone_api.settings import Settings
from bugclone_api.state import AppState
from bugclone_domain.enums import PrincipalKind, Role, Scope
from bugclone_domain.errors import BackendUnavailableError, ForbiddenError, UnauthenticatedError
from bugclone_domain.ids import new_id

LAST_USED_RESOLUTION = timedelta(minutes=5)
JWKS_MIN_REFRESH_SECONDS = 30.0


def is_loopback(host: str | None) -> bool:
    if not host:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def client_host(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def bearer_token(request: Request) -> str | None:
    header = request.headers.get("authorization")
    if not header:
        return None
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        return None
    return value.strip()


# ------------------------------------------------------------------------------------------ OIDC
class JwksCache:
    """Async JWKS fetcher with TTL; refreshes early (rate-limited) when an unknown ``kid`` shows up."""

    def __init__(self, url: str, ttl_seconds: int, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.url = url
        self.ttl = ttl_seconds
        self.transport = transport
        self._keys: dict[str, jwt.PyJWK] = {}
        self._fetched_at = 0.0

    async def _refresh(self) -> None:
        async with httpx.AsyncClient(timeout=10.0, transport=self.transport, follow_redirects=False) as client:
            response = await client.get(self.url, headers={"Accept": "application/json"})
        if response.status_code != 200:
            raise BackendUnavailableError("identity provider JWKS endpoint returned an error")
        try:
            data = response.json()
            keys: dict[str, jwt.PyJWK] = {}
            for entry in data.get("keys", []):
                if entry.get("use", "sig") != "sig":
                    continue
                key = jwt.PyJWK(entry)
                keys[str(entry.get("kid", ""))] = key
        except (ValueError, jwt.PyJWKError, json.JSONDecodeError) as exc:
            raise BackendUnavailableError("identity provider JWKS document is invalid") from exc
        self._keys = keys
        self._fetched_at = time.monotonic()

    async def get(self, kid: str | None) -> jwt.PyJWK:
        now = time.monotonic()
        if not self._keys or now - self._fetched_at > self.ttl:
            await self._refresh()
        key = self._keys.get(kid or "")
        if key is None and not kid and len(self._keys) == 1:
            key = next(iter(self._keys.values()))
        if key is None and now - self._fetched_at > JWKS_MIN_REFRESH_SECONDS:
            await self._refresh()
            key = self._keys.get(kid or "")
        if key is None:
            raise UnauthenticatedError("invalid token")
        return key


_jwks_caches: dict[str, JwksCache] = {}


def jwks_cache_for(settings: Settings) -> JwksCache:
    assert settings.oidc_jwks_url is not None
    cache = _jwks_caches.get(settings.oidc_jwks_url)
    if cache is None:
        cache = JwksCache(settings.oidc_jwks_url, settings.oidc_jwks_cache_seconds)
        _jwks_caches[settings.oidc_jwks_url] = cache
    return cache


async def _oidc_principal(session: AsyncSession, settings: Settings, raw: str, cache: JwksCache) -> AuthPrincipal:
    try:
        header = jwt.get_unverified_header(raw)
    except jwt.PyJWTError as exc:
        raise UnauthenticatedError("invalid token") from exc
    if header.get("alg") not in settings.oidc_algorithms:
        raise UnauthenticatedError("invalid token")
    key = await cache.get(header.get("kid"))
    try:
        claims = jwt.decode(
            raw,
            key=key.key,
            algorithms=settings.oidc_algorithms,
            audience=settings.oidc_audience,
            issuer=settings.oidc_issuer,
            leeway=30,
            options={"require": ["exp", "iat", "sub", "iss", "aud"]},
        )
    except jwt.PyJWTError as exc:
        raise UnauthenticatedError("invalid token") from exc
    sub = str(claims["sub"])
    subject = f"oidc:{sub}"[:300]
    display = sanitize_text(
        str(claims.get("name") or claims.get("preferred_username") or claims.get("email") or sub), max_len=200
    )
    operator = sub in settings.oidc_operator_subjects
    principal = (await session.execute(select(Principal).where(Principal.subject == subject))).scalar_one_or_none()
    if principal is None:
        principal = Principal(
            id=new_id(),
            kind=PrincipalKind.USER,
            subject=subject,
            display_name=display,
            system_roles=["operator"] if operator else [],
        )
        session.add(principal)
        try:
            await session.commit()
        except SAIntegrityError:
            await session.rollback()
            principal = (await session.execute(select(Principal).where(Principal.subject == subject))).scalar_one()
    elif ("operator" in principal.system_roles) != operator or principal.display_name != display:
        principal.system_roles = ["operator"] if operator else []
        principal.display_name = display
        await session.commit()
    if principal.disabled_at is not None:
        raise UnauthenticatedError("principal is disabled")
    return AuthPrincipal(
        id=principal.id,
        kind=PrincipalKind.USER,
        subject=principal.subject,
        display_name=principal.display_name,
        token_scopes=ALL_SCOPES,
        token_project_ids=None,
        system_roles=tuple(principal.system_roles),
        is_bootstrap_admin=False,
        credential_id=None,
        auth_method="oidc",
    )


# ------------------------------------------------------------------------------------------ tokens
def principal_from_token(principal: Principal, token: ServiceToken) -> AuthPrincipal:
    scopes = parse_scopes(token.scopes)
    if principal.kind == PrincipalKind.SERVICE:
        scopes -= SERVICE_FORBIDDEN_SCOPES
    return AuthPrincipal(
        id=principal.id,
        kind=principal.kind,
        subject=principal.subject,
        display_name=principal.display_name,
        token_scopes=scopes,
        token_project_ids=frozenset(token.project_ids) if token.project_ids else None,
        system_roles=tuple(principal.system_roles),
        is_bootstrap_admin=principal.is_bootstrap_admin and token.is_bootstrap,
        credential_id=token.id,
        auth_method="token",
    )


async def _token_principal(session: AsyncSession, settings: Settings, raw: str, host: str) -> AuthPrincipal:
    if not tokens.looks_like_token(raw):
        raise UnauthenticatedError("invalid or expired token")
    found = await tokens.find_active(session, raw)
    if found is None:
        raise UnauthenticatedError("invalid or expired token")
    token, principal = found
    if token.is_bootstrap and settings.bootstrap_loopback_only and not is_loopback(host):
        raise UnauthenticatedError("the bootstrap token is only accepted from loopback clients")
    now = utcnow()
    if token.last_used_at is None or now - token.last_used_at > LAST_USED_RESOLUTION:
        await session.execute(
            update(ServiceToken)
            .where(ServiceToken.id == token.id)
            .values(last_used_at=now)
            .execution_options(synchronize_session=False)
        )
        await session.commit()
    return principal_from_token(principal, token)


async def authenticate(request: Request, state: AppState) -> AuthPrincipal:
    raw = bearer_token(request)
    if raw is None:
        raise UnauthenticatedError("missing bearer token")
    async with state.db.session() as session:
        if raw.startswith(tokens.TOKEN_PREFIX):
            return await _token_principal(session, state.settings, raw, client_host(request))
        if state.settings.oidc_enabled and raw.count(".") == 2:
            return await _oidc_principal(session, state.settings, raw, jwks_cache_for(state.settings))
    raise UnauthenticatedError("invalid or expired token")


async def credential_still_valid(session: AsyncSession, principal: AuthPrincipal) -> bool:
    """Re-validation for long-lived requests (SSE) and signed download links."""
    row = await session.get(Principal, principal.id, populate_existing=True)
    if row is None or row.disabled_at is not None:
        return False
    if principal.credential_id is None:
        return principal.auth_method == "oidc"
    token = await session.get(ServiceToken, principal.credential_id, populate_existing=True)
    return token is not None and token.revoked_at is None and token.expires_at > utcnow()


async def load_principal_for_credential(
    session: AsyncSession, principal_id: str, credential_id: str | None
) -> AuthPrincipal | None:
    """Rebuild a principal from stored rows (signed download links carry ids, never credentials)."""
    principal = await session.get(Principal, principal_id)
    if principal is None or principal.disabled_at is not None:
        return None
    if credential_id is None:
        return AuthPrincipal(
            id=principal.id,
            kind=principal.kind,
            subject=principal.subject,
            display_name=principal.display_name,
            token_scopes=ALL_SCOPES,
            system_roles=tuple(principal.system_roles),
            auth_method="oidc",
        )
    token = await session.get(ServiceToken, credential_id)
    if token is None or token.principal_id != principal.id or token.revoked_at is not None:
        return None
    if token.expires_at <= utcnow():
        return None
    return principal_from_token(principal, token)


# ------------------------------------------------------------------------------------------ dependencies
def app_state(request: Request) -> AppState:
    state: AppState = request.app.state.bugclone
    return state


async def get_state(request: Request) -> AppState:
    state = app_state(request)
    await state.ensure_ready()
    return state


async def current_principal(request: Request, state: AppState = Depends(get_state)) -> AuthPrincipal:
    cached: AuthPrincipal | None = getattr(request.state, "principal", None)
    if cached is not None:
        return cached
    host = client_host(request)
    limits = state.limits
    if limits.precheck_before_auth:
        wait = await limits.auth_blocked_for(host)
        if wait > 0:
            state.metrics.rate_limited.inc()
            raise QuotaExceededError("too many failed authentication attempts", retry_after_seconds=wait)
    try:
        principal = await authenticate(request, state)
    except UnauthenticatedError:
        wait = await limits.auth_failed(host)
        if wait > 0:
            state.metrics.rate_limited.inc()
            raise QuotaExceededError("too many failed authentication attempts", retry_after_seconds=wait) from None
        raise
    host_wait, wait = await limits.admit(host, principal.id)
    if host_wait > 0:
        state.metrics.rate_limited.inc()
        raise QuotaExceededError("too many failed authentication attempts", retry_after_seconds=host_wait)
    if wait > 0:
        state.metrics.rate_limited.inc()
        raise QuotaExceededError("rate limit exceeded", retry_after_seconds=wait)
    request.state.principal = principal
    return principal


@dataclass
class Ctx:
    """Per-request unit of work: one session, the authenticated principal and app state."""

    request: Request
    state: AppState
    principal: AuthPrincipal
    session: AsyncSession

    @property
    def settings(self) -> Settings:
        return self.state.settings

    async def commit(self) -> None:
        await self.session.commit()

    async def audit(
        self,
        operation: str,
        *,
        project_id: str | None,
        subject_ref: str | None = None,
        metadata: dict[str, Any] | None = None,
        outcome: Literal["allowed", "denied", "error"] = "allowed",
    ) -> None:
        await audit.record(
            self.session,
            operation=operation,
            outcome=outcome,
            project_id=project_id,
            principal_id=self.principal.id,
            subject_ref=subject_ref,
            metadata=metadata,
        )


async def get_ctx(
    request: Request,
    state: AppState = Depends(get_state),
    principal: AuthPrincipal = Depends(current_principal),
) -> AsyncIterator[Ctx]:
    async with state.db.sessionmaker() as session:
        try:
            yield Ctx(request=request, state=state, principal=principal, session=session)
        finally:
            if session.in_transaction():
                await session.rollback()


def require_scope(scope: Scope) -> Callable[..., Awaitable[AuthPrincipal]]:
    """Coarse token-level gate. Global scopes (``workers:admin``) also need the operator system role;
    project scopes are re-checked against the project membership by the route."""

    async def dependency(principal: AuthPrincipal = Depends(current_principal)) -> AuthPrincipal:
        if scope in GLOBAL_SCOPES:
            allowed = principal.has_global_scope(scope)
        else:
            allowed = scope in principal.token_scopes and not (
                principal.kind == PrincipalKind.SERVICE and scope in SERVICE_FORBIDDEN_SCOPES
            )
        if not allowed:
            raise ForbiddenError(f"missing required scope '{scope.value}'", details={"scope": scope.value})
        return principal

    return dependency


def require_project_role(*roles: Role, scope: Scope | None = None) -> Callable[..., Awaitable[access.ProjectAccess]]:
    """Dependency for ``/projects/{project_id}/...`` routes: membership in one of ``roles`` (404 when the
    project is not visible, 403 when visible but the role or scope is insufficient)."""

    async def dependency(project_id: str, ctx: Ctx = Depends(get_ctx)) -> access.ProjectAccess:
        project_access = await access.require_project(ctx.session, ctx.principal, project_id, scope)
        if roles and project_access.role not in roles and not ctx.principal.is_bootstrap_admin:
            error = ForbiddenError(
                "insufficient project role", details={"required_roles": sorted(r.value for r in roles)}
            )
            error.audit_project_id = project_id  # type: ignore[attr-defined]
            raise error
        return project_access

    return dependency


async def membership_roles(session: AsyncSession, principal_id: str) -> dict[str, Role]:
    rows = await session.execute(
        select(Membership.project_id, Membership.role).where(Membership.principal_id == principal_id)
    )
    return {project_id: role for project_id, role in rows.all()}
