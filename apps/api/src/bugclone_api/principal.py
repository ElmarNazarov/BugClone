# SPDX-License-Identifier: Apache-2.0
"""Authenticated principal as seen by routes and services."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from bugclone_api.rbac import effective_global_scopes
from bugclone_domain.enums import PrincipalKind, Scope
from bugclone_domain.protocols import Principal as DomainPrincipal


@dataclass(frozen=True)
class AuthPrincipal:
    id: str
    kind: PrincipalKind
    subject: str
    display_name: str
    token_scopes: frozenset[Scope]
    token_project_ids: frozenset[str] | None = None
    system_roles: tuple[str, ...] = ()
    is_bootstrap_admin: bool = False
    credential_id: str | None = None
    auth_method: Literal["token", "oidc", "system"] = "token"
    project_roles: dict[str, str] = field(default_factory=dict, compare=False)

    @property
    def is_human(self) -> bool:
        return self.kind == PrincipalKind.USER

    def can_see_project(self, project_id: str) -> bool:
        return self.token_project_ids is None or project_id in self.token_project_ids

    def global_scopes(self) -> frozenset[Scope]:
        return effective_global_scopes(
            token_scopes=self.token_scopes,
            is_bootstrap_admin=self.is_bootstrap_admin,
            system_roles=self.system_roles,
        )

    def has_global_scope(self, scope: Scope) -> bool:
        return scope in self.global_scopes()

    def to_domain(self, project_roles: dict[str, str] | None = None) -> DomainPrincipal:
        return DomainPrincipal(
            id=self.id,
            kind=self.kind.value,
            subject=self.subject,
            scopes=sorted(s.value for s in self.token_scopes),
            project_roles=dict(project_roles or self.project_roles),
            is_bootstrap_admin=self.is_bootstrap_admin,
        )


SYSTEM_PRINCIPAL_ID = "00000000-0000-7000-8000-000000000000"
