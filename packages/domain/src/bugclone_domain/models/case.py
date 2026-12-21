# SPDX-License-Identifier: Apache-2.0
"""CaseSpec v1 (§6.2)."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from bugclone_domain.enums import ArtifactRole, CaseCategory, DataMode, RunProfile, SourceKind
from bugclone_domain.models.common import Budgets, StrictModel
from bugclone_domain.version import CASE_SCHEMA


class PredicateText(StrictModel):
    """Human statement of expected/observed behaviour. It is an observation, not a root cause."""

    kind: Literal["predicate", "text", "value"] = "predicate"
    text: str = Field(min_length=1, max_length=2000)


class SourceRef(StrictModel):
    kind: SourceKind
    source_id: str | None = None
    commit: str | None = Field(default=None, pattern=r"^[0-9a-f]{7,64}$")
    snapshot_sha256: str | None = None
    repo_uri_redacted: str | None = None


class CaseArtifactLink(StrictModel):
    artifact_id: str
    role: ArtifactRole


class CaseSpec(StrictModel):
    schema_version: Literal["bugclone.case.v1"] = CASE_SCHEMA
    case_id: str
    project_id: str
    title: str = Field(min_length=1, max_length=300)
    description: str | None = Field(default=None, max_length=20_000)
    category: CaseCategory = CaseCategory.UI_API_DATA
    expected: PredicateText | None = None
    observed: PredicateText | None = None
    source: SourceRef | None = None
    artifacts: list[CaseArtifactLink] = Field(default_factory=list)
    run_profile: RunProfile = RunProfile.LOCAL_TRUSTED
    data_mode: DataMode = DataMode.SYNTHETIC_ONLY
    budgets: Budgets = Field(default_factory=Budgets)
    external_provider_allowed: bool = False
