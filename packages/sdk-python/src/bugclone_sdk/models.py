"""Local response models for endpoints whose response DTO is not (yet) in ``bugclone_domain``.

These are lenient (unknown fields ignored, extra fields kept) so they keep working when the shared
contract is promoted. Listed under "Contract gaps" in the package README.
"""

from __future__ import annotations

from typing import Any

from pydantic import ConfigDict, Field

from bugclone_domain.models.api import PrincipalOut
from bugclone_domain.models.common import LenientModel


class MeOut(PrincipalOut):
    """``GET /me``: principal plus its roles (guide §7: "PrincipalOut + roles")."""

    roles: dict[str, str] | list[dict[str, Any]] | None = Field(
        default=None, description="project_id -> role (shape not fixed by the shared contract)"
    )
    scopes: list[str] = Field(default_factory=list)


class AuditExportOut(LenientModel):
    """``POST /projects/{id}/audit-exports`` acknowledgement."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    id: str | None = None
    status: str | None = None
    artifact_id: str | None = None
    approval_id: str | None = None
    event_count: int | None = None


class FindingReproduceOut(LenientModel):
    """``POST /discovery/findings/{id}/reproduce``: deduplicated run/case handle or pending approval."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    finding_id: str | None = None
    case_id: str | None = None
    run_id: str | None = None
    approval_id: str | None = None
    status: str | None = None
    deduplicated: bool = False


class WebhookAck(LenientModel):
    """``POST /integrations/{provider}/webhooks`` acknowledgement."""

    model_config = ConfigDict(extra="allow", populate_by_name=True)

    accepted: bool | None = None
    receipt_id: str | None = None
