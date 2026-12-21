# SPDX-License-Identifier: Apache-2.0
"""Role -> scope mapping (§3.1, §10.4) and effective-scope computation.

Effective scopes for a request in project P = token scopes intersected with
(role scopes union membership additional scopes), restricted to the token's project allow-list.
Service principals never hold ``approval:decide``.
"""

from __future__ import annotations

from collections.abc import Iterable

from bugclone_domain.enums import PrincipalKind, Role, Scope

ALL_SCOPES: frozenset[Scope] = frozenset(Scope)

GLOBAL_SCOPES: frozenset[Scope] = frozenset({Scope.WORKERS_ADMIN})
PROJECT_SCOPES: frozenset[Scope] = ALL_SCOPES - GLOBAL_SCOPES

ROLE_SCOPES: dict[Role, frozenset[Scope]] = {
    Role.OWNER: PROJECT_SCOPES,
    Role.DEVELOPER: frozenset(
        {
            Scope.CASE_READ,
            Scope.CASE_WRITE,
            Scope.RUN_READ,
            Scope.RUN_WRITE,
            Scope.ARTIFACT_READ,
            Scope.ARTIFACT_WRITE,
            Scope.EXPORT_REQUEST,
            Scope.INTEGRATION_REQUEST,
            Scope.DISCOVERY_READ,
            Scope.DISCOVERY_WRITE,
        }
    ),
    Role.REVIEWER: frozenset(
        {
            Scope.CASE_READ,
            Scope.RUN_READ,
            Scope.ARTIFACT_READ,
            Scope.DISCOVERY_READ,
            Scope.AUDIT_READ,
            Scope.APPROVAL_DECIDE,
        }
    ),
    # Project-level operators manage execution, not case content (§3.1).
    Role.OPERATOR: frozenset(),
    Role.AGENT: frozenset(
        {
            Scope.CASE_READ,
            Scope.CASE_WRITE,
            Scope.RUN_READ,
            Scope.RUN_WRITE,
            Scope.ARTIFACT_READ,
            Scope.ARTIFACT_WRITE,
            Scope.EXPORT_REQUEST,
            Scope.DISCOVERY_READ,
        }
    ),
}

SYSTEM_ROLE_SCOPES: dict[str, frozenset[Scope]] = {"operator": GLOBAL_SCOPES}

SERVICE_FORBIDDEN_SCOPES: frozenset[Scope] = frozenset({Scope.APPROVAL_DECIDE})


def parse_scopes(values: Iterable[str]) -> frozenset[Scope]:
    result: set[Scope] = set()
    for value in values:
        try:
            result.add(Scope(value))
        except ValueError:
            continue
    return frozenset(result)


def role_scopes(role: Role, additional: Iterable[str] = ()) -> frozenset[Scope]:
    return ROLE_SCOPES.get(role, frozenset()) | (parse_scopes(additional) & PROJECT_SCOPES)


def effective_project_scopes(
    *,
    kind: PrincipalKind,
    token_scopes: frozenset[Scope],
    is_bootstrap_admin: bool,
    role: Role | None,
    additional_scopes: Iterable[str] = (),
) -> frozenset[Scope]:
    if is_bootstrap_admin:
        granted = PROJECT_SCOPES
    elif role is None:
        return frozenset()
    else:
        granted = role_scopes(role, additional_scopes)
    scopes = granted & token_scopes
    if kind == PrincipalKind.SERVICE:
        scopes -= SERVICE_FORBIDDEN_SCOPES
    return scopes


def effective_global_scopes(
    *, token_scopes: frozenset[Scope], is_bootstrap_admin: bool, system_roles: Iterable[str]
) -> frozenset[Scope]:
    granted: set[Scope] = set()
    if is_bootstrap_admin:
        granted |= GLOBAL_SCOPES
    for role in system_roles:
        granted |= SYSTEM_ROLE_SCOPES.get(role, frozenset())
    return frozenset(granted) & token_scopes
