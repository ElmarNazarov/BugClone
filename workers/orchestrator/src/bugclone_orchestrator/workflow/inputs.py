# SPDX-License-Identifier: Apache-2.0
"""Immutable inputs of a run, loaded once per claim (case, source, run spec, project policy)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import select

from bugclone_adapters_apps import detect_adapter, get_app_adapter
from bugclone_api.db.models import Artifact, Case, CaseArtifact, Project, RunSpec, Source
from bugclone_api.services import runs
from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import ArtifactStatus, DataMode, RunProfile
from bugclone_domain.errors import NotFoundError, ValidationFailedError
from bugclone_domain.models.app import AppSpec
from bugclone_domain.models.case import CaseSpec, PredicateText, SourceRef
from bugclone_domain.models.common import Budgets
from bugclone_domain.models.policy import ProjectPolicy
from bugclone_domain.protocols import SourceRefInput
from bugclone_orchestrator.runstate import RunView

_COMMIT_CHARS = set("0123456789abcdef")


@dataclass(frozen=True)
class SourceView:
    id: str
    kind: Any
    commit_sha: str | None
    subdir: str | None
    snapshot_artifact_id: str | None
    snapshot_sha256: str | None
    adapter_id: str | None
    repo_uri_redacted: str | None
    license_note: str | None


@dataclass(frozen=True)
class CaseArtifactView:
    artifact_id: str
    role: Any
    media_type: str
    status: Any
    classification: Any


@dataclass(frozen=True)
class RunInputs:
    run: RunView
    params: dict[str, Any]
    plan_record_id: str | None
    case_id: str
    project_id: str
    case_title: str
    case_description: str | None
    case_category: Any
    case_expected: dict[str, Any] | None
    case_observed: dict[str, Any] | None
    case_profile: RunProfile
    case_data_mode: DataMode
    case_budgets: dict[str, Any]
    external_provider_allowed: bool
    policy: ProjectPolicy
    source: SourceView | None
    artifacts: list[CaseArtifactView] = field(default_factory=list)

    @property
    def reference_dataset_artifact_id(self) -> str | None:
        value = self.params.get("reference_dataset_artifact_id")
        return str(value) if value else None

    def evidence_key(self) -> str:
        """Short fingerprint of what the analysis reads: the case text and its evidence artifacts.

        The ingest and analysis activities are keyed by it, so a run resumed after the reporter
        supplied the missing input (``WAITING_INPUT`` -> ``INGESTING``) reads the new evidence instead
        of replaying the receipts of the paused attempt; an unchanged case replays them."""
        material = {
            "title": self.case_title,
            "description": self.case_description,
            "category": str(self.case_category) if self.case_category is not None else None,
            "expected": self.case_expected,
            "observed": self.case_observed,
            "artifacts": sorted([a.artifact_id, str(a.status)] for a in self.artifacts),
        }
        return content_hash(material)[7:23]

    def case_spec(self) -> CaseSpec:
        source_ref = None
        if self.source is not None:
            commit = self.source.commit_sha
            if commit is not None and (len(commit) < 7 or not set(commit) <= _COMMIT_CHARS):
                commit = None
            source_ref = SourceRef(
                kind=self.source.kind,
                source_id=self.source.id,
                commit=commit,
                snapshot_sha256=self.source.snapshot_sha256,
                repo_uri_redacted=self.source.repo_uri_redacted,
            )
        return CaseSpec(
            case_id=self.case_id,
            project_id=self.project_id,
            title=self.case_title[:300] or "untitled case",
            description=self.case_description,
            category=self.case_category,
            expected=_predicate(self.case_expected),
            observed=_predicate(self.case_observed),
            source=source_ref,
            run_profile=self.run.profile,
            data_mode=self.run.data_mode,
            budgets=Budgets.model_validate(self.params.get("budgets") or self.case_budgets or {}),
            external_provider_allowed=self.external_provider_allowed,
        )


def _predicate(value: dict[str, Any] | None) -> PredicateText | None:
    if not value or not value.get("text"):
        return None
    try:
        return PredicateText.model_validate(value)
    except ValueError:
        return PredicateText(kind="text", text=str(value.get("text"))[:2000])


async def load_inputs(ctx: Any, run_id: str) -> RunInputs:
    async with ctx.database.session() as session:
        run = await runs.get_run(session, run_id)
        view = RunView.of(run)
        spec = await session.get(RunSpec, run.run_spec_id)
        case = await session.get(Case, run.case_id)
        project = await session.get(Project, run.project_id)
        if spec is None or case is None or project is None:
            raise NotFoundError("run spec, case or project is missing", details={"run_id": run_id})
        source_id = spec.source_id or (spec.params or {}).get("source_id") or case.source_id
        source_view = None
        if source_id:
            source = await session.get(Source, source_id)
            if source is not None:
                source_view = SourceView(
                    id=source.id,
                    kind=source.kind,
                    commit_sha=source.commit_sha,
                    subdir=source.subdir,
                    snapshot_artifact_id=source.snapshot_artifact_id,
                    snapshot_sha256=source.snapshot_sha256,
                    adapter_id=source.adapter_id,
                    repo_uri_redacted=source.repo_uri_redacted,
                    license_note=source.license_note,
                )
        rows = (
            await session.execute(
                select(CaseArtifact, Artifact)
                .join(Artifact, Artifact.id == CaseArtifact.artifact_id)
                .where(CaseArtifact.case_id == case.id)
                .order_by(CaseArtifact.created_at, CaseArtifact.id)
            )
        ).all()
        artifacts = [
            CaseArtifactView(
                artifact_id=a.id,
                role=link.role,
                media_type=a.media_type,
                status=a.status,
                classification=a.classification,
            )
            for link, a in rows
        ]
        return RunInputs(
            run=view,
            params=dict(spec.params or {}),
            plan_record_id=spec.plan_id or (spec.params or {}).get("plan_id"),
            case_id=case.id,
            project_id=case.project_id,
            case_title=case.title,
            case_description=case.description_sanitized,
            case_category=case.category,
            case_expected=case.expected,
            case_observed=case.observed,
            case_profile=case.run_profile,
            case_data_mode=case.data_mode,
            case_budgets=dict(case.budgets or {}),
            external_provider_allowed=bool(case.external_provider_allowed),
            policy=ProjectPolicy.model_validate(project.policy or {}),
            source=source_view,
            artifacts=artifacts,
        )


USABLE_ARTIFACT_STATUSES = {ArtifactStatus.VALIDATED, ArtifactStatus.PUBLISHED}


async def inspect_app(
    app_dir: Path,
    *,
    source_id: str,
    commit: str | None,
    snapshot_sha256: str | None,
    adapter_id: str | None = None,
    profile: RunProfile | None = None,
) -> AppSpec:
    """AppSpec of a snapshot through the app adapters (manifest first, then detection)."""
    name = adapter_id or await asyncio.to_thread(detect_adapter, app_dir)
    adapter = get_app_adapter(name)
    app: AppSpec = await adapter.inspect(
        SourceRefInput(source_id=source_id, snapshot_dir=str(app_dir), commit=commit, snapshot_sha256=snapshot_sha256)
    )
    if profile is not None and app.runtime.profile != profile:
        app = app.model_copy(update={"runtime": app.runtime.model_copy(update={"profile": profile})})
    if not app.services:
        raise ValidationFailedError("the application adapter returned no services")
    return app


def app_hash(app: AppSpec) -> str:
    return str(content_hash(app))
