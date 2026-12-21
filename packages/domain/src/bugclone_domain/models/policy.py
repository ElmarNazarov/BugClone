# SPDX-License-Identifier: Apache-2.0
"""Project policy (Owner-controlled): profiles, providers, egress, retention, budgets, limits, data governance."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from bugclone_domain.enums import DataClassification, FieldLevel, FindingKind, Role, RunProfile
from bugclone_domain.models.common import Budgets, ResourceLimits, StrictModel, omit_equal, omit_none


class RetentionPolicy(StrictModel):
    """§9.3 defaults: restricted 7 days, sanitized 30 days, metadata/audit 90 days."""

    restricted_days: int = Field(default=7, ge=0, le=3650)
    sanitized_days: int = Field(default=30, ge=0, le=3650)
    metadata_days: int = Field(default=90, ge=1, le=3650)


class UploadLimits(StrictModel):
    """NFR-08."""

    max_file_mib: int = Field(default=100, ge=1)
    max_case_mib: int = Field(default=300, ge=1)
    max_image_megapixels: int = Field(default=24, ge=1)
    max_video_seconds: int = Field(default=300, ge=1)
    max_video_frames: int = Field(default=120, ge=1)
    max_archive_expanded_mib: int = Field(default=1024, ge=1)
    max_archive_entries: int = Field(default=10_000, ge=1)
    max_pdf_pages: int = Field(
        default=500,
        ge=1,
        description="PDFs with more pages are rejected before any page is decoded (added in 0.9)",
        exclude_if=omit_equal(500),
    )


# ------------------------------------------------------------------------------ data governance (FP-32, FT-23)
#: Privacy finding kinds that count as *secrets* for the upload/evidence secret scan. Personal data (email,
#: phone, names, ...) is handled by redaction and masking; credentials are what ``secret_upload_action``
#: acts on.
SECRET_FINDING_KINDS: frozenset[str] = frozenset(
    {
        FindingKind.API_KEY.value,
        FindingKind.PASSWORD.value,
        FindingKind.TOKEN.value,
        FindingKind.PRIVATE_KEY.value,
        FindingKind.CONNECTION_STRING.value,
        FindingKind.COOKIE.value,
        FindingKind.AUTH_HEADER.value,
        FindingKind.CANARY.value,
    }
)

MaskStyle = Literal["redact", "type_only", "drop"]


class FieldClassification(StrictModel):
    """Classification of one dataset column (``store``/``table``/``column``; ``*`` matches any store or table)."""

    store: str = Field(default="*", min_length=1, max_length=200, description="Datastore/service name or *")
    table: str = Field(min_length=1, max_length=300, description="Table name as written in fixtures, or *")
    column: str = Field(min_length=1, max_length=300)
    level: FieldLevel
    note: str = Field(default="", max_length=500)

    def matches(self, store: str | None, table: str, column: str) -> bool:
        if self.column.casefold() != column.casefold():
            return False
        if self.table != "*" and self.table.casefold() != table.casefold():
            return False
        return self.store == "*" or (store is not None and self.store.casefold() == store.casefold())


class MaskedView(StrictModel):
    """What one project role sees of classified fields in evidence views.

    Values classified above ``max_visible_level`` are masked with ``mask``: ``redact`` replaces the value by
    ``[MASKED:<level>]``, ``type_only`` by ``<type>``, ``drop`` removes the field. A mask never contains a hash
    or any other derivative of the value (§9.3). ``secret`` values are masked for every role.
    """

    role: Role
    max_visible_level: Literal[FieldLevel.PUBLIC, FieldLevel.INTERNAL, FieldLevel.SENSITIVE] = FieldLevel.INTERNAL
    mask: MaskStyle = "redact"


#: Views used for roles the data policy does not configure.
DEFAULT_MASKED_VIEWS: dict[Role, MaskedView] = {
    Role.OWNER: MaskedView(role=Role.OWNER, max_visible_level=FieldLevel.SENSITIVE),
    Role.DEVELOPER: MaskedView(role=Role.DEVELOPER, max_visible_level=FieldLevel.INTERNAL),
    Role.REVIEWER: MaskedView(role=Role.REVIEWER, max_visible_level=FieldLevel.INTERNAL),
    Role.OPERATOR: MaskedView(role=Role.OPERATOR, max_visible_level=FieldLevel.PUBLIC),
    Role.AGENT: MaskedView(role=Role.AGENT, max_visible_level=FieldLevel.PUBLIC),
}
#: View of a caller without a project role (never more than public fields).
NO_ROLE_VIEW = MaskedView(role=Role.OPERATOR, max_visible_level=FieldLevel.PUBLIC)


class DataGovernancePolicy(StrictModel):
    """Per-project data policy (FP-32, FT-23).

    * ``field_classifications`` classify dataset columns; unclassified columns get ``default_field_level``.
    * ``masked_views`` configure what each role sees of classified values (``DEFAULT_MASKED_VIEWS`` otherwise).
    * ``download_approval_classifications``: downloading an artifact of one of these classifications needs a
      single-use ``DOWNLOAD_ARTIFACT`` approval bound to the artifact, its content hash and the requester.
    * ``secret_upload_action``: what happens to an upload whose privacy scan finds credentials
      (``SECRET_FINDING_KINDS``): ``restrict`` keeps it ``PROJECT_RESTRICTED`` and blocked from external use,
      ``reject`` refuses it (422) and removes the quarantined bytes.
    """

    field_classifications: list[FieldClassification] = Field(default_factory=list, max_length=5000)
    default_field_level: FieldLevel = FieldLevel.INTERNAL
    masked_views: list[MaskedView] = Field(default_factory=list, max_length=len(Role))
    download_approval_classifications: list[DataClassification] = Field(default_factory=list)
    secret_upload_action: Literal["restrict", "reject"] = "restrict"

    @model_validator(mode="after")
    def _unique_entries(self) -> DataGovernancePolicy:
        seen: set[tuple[str, str, str]] = set()
        for entry in self.field_classifications:
            key = (entry.store.casefold(), entry.table.casefold(), entry.column.casefold())
            if key in seen:
                raise ValueError(f"duplicate field classification {entry.store}/{entry.table}/{entry.column}")
            seen.add(key)
        roles = [view.role for view in self.masked_views]
        if len(set(roles)) != len(roles):
            raise ValueError("masked_views lists a role more than once")
        if len(set(self.download_approval_classifications)) != len(self.download_approval_classifications):
            raise ValueError("download_approval_classifications lists a classification more than once")
        return self

    def level_for(self, table: str, column: str, *, store: str | None = None) -> FieldLevel:
        """Most restrictive level among the matching classifications, else ``default_field_level``."""
        levels = [c.level for c in self.field_classifications if c.matches(store, table, column)]
        if not levels:
            return self.default_field_level
        return max(levels, key=lambda level: level.rank)

    def view_for(self, role: Role | None) -> MaskedView:
        if role is None:
            return NO_ROLE_VIEW
        for view in self.masked_views:
            if view.role == role:
                return view
        return DEFAULT_MASKED_VIEWS[role]

    def requires_download_approval(self, classification: DataClassification) -> bool:
        return classification in self.download_approval_classifications


class ProjectPolicy(StrictModel):
    policy_version: int = Field(default=1, ge=1)
    default_profile: RunProfile = RunProfile.LOCAL_TRUSTED
    allowed_profiles: list[RunProfile] = Field(default_factory=lambda: [RunProfile.LOCAL_TRUSTED, RunProfile.HARDENED])
    require_hardened: bool = False
    external_provider_allowed: bool = False
    allowed_providers: list[str] = Field(default_factory=lambda: ["mock", "ollama"])
    build_egress_allowlist: list[str] = Field(
        default_factory=lambda: ["pypi.org", "files.pythonhosted.org", "registry.npmjs.org"]
    )
    retention: RetentionPolicy = Field(default_factory=RetentionPolicy)
    budgets: Budgets = Field(default_factory=Budgets)
    limits: ResourceLimits = Field(default_factory=ResourceLimits)
    uploads: UploadLimits = Field(default_factory=UploadLimits)
    max_concurrent_runs: int = Field(default=2, ge=1, le=1000)
    allow_private_source_export: bool = False
    capture_origin_allowlist: list[str] = Field(default_factory=list)
    data_governance: DataGovernancePolicy | None = Field(
        default=None,
        description="Per-project data policy: field classification, masked views, download approval, secret "
        "uploads (FP-32, FT-23; added in 0.10). Absent = no field masking and no download approval.",
        exclude_if=omit_none,
    )
