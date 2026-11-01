"""Project policy (Owner-controlled): profiles, providers, egress, retention, budgets, limits."""

from __future__ import annotations

from pydantic import Field

from bugclone_domain.enums import RunProfile
from bugclone_domain.models.common import Budgets, ResourceLimits, StrictModel, omit_equal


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
