# SPDX-License-Identifier: Apache-2.0
"""Defence-in-depth read authorization for ``get_stream`` (FR-01, TH-07, T-01).

The API layer performs full RBAC; the store additionally refuses to stream an artifact to a
principal that has no role in the artifact's project (reported as *not found*, never revealing that
the artifact exists elsewhere) and requires the ``artifact:restricted-read`` scope (or the project
owner role) for restricted classifications.
"""

from __future__ import annotations

from bugclone_artifacts.errors import ArtifactAccessDeniedError, ArtifactNotFoundError
from bugclone_domain.enums import DataClassification, Role, Scope
from bugclone_domain.protocols import Principal

RESTRICTED_CLASSIFICATIONS = frozenset({DataClassification.PROJECT_RESTRICTED, DataClassification.SECRET_REF})


def check_read_access(principal: Principal, project_id: str, classification: DataClassification) -> None:
    if principal.is_bootstrap_admin:
        return
    role = principal.project_roles.get(project_id)
    if role is None:
        raise ArtifactNotFoundError()
    if classification in RESTRICTED_CLASSIFICATIONS:
        if Scope.ARTIFACT_RESTRICTED_READ.value in principal.scopes or role == Role.OWNER.value:
            return
        raise ArtifactAccessDeniedError(
            "restricted artifact requires the artifact:restricted-read scope",
            details={"required_scope": Scope.ARTIFACT_RESTRICTED_READ.value},
        )
