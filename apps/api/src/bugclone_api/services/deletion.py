# SPDX-License-Identifier: Apache-2.0
"""Approved structured deletions (FR-43, FR-44, FP-32, T-25): executed by workers from ``case.delete`` /
``project.delete`` jobs.

Deletion is staged: active runs (and, for a project, active discovery campaigns) are cancelled first; the job
reports ``pending`` and is retried by the outbox backoff until they are terminal. Then, for every case:

* capsules are revoked and their archives removed;
* case-exclusive artifacts are removed from the store together with their sanitized copies and the artifacts
  derived from the case's runs (fix-proposal diffs and files, dataset schemas/constraints, activity receipts,
  run-spec inputs);
* derived rows are deleted: datasets (specs, candidates, reports), oracle runs, store/dependency plans, usage
  counters, activities and receipts, run events, analyses, test plans, observations, hypotheses,
  experiments and fix proposals; run reports are scrubbed and integration previews emptied;
* free-text case fields are scrubbed.

A project deletion additionally removes every remaining project artifact, discovery data (campaigns,
episodes, actions, states, transitions, findings, occurrences, coverage, schedules, approvals, invariants),
integrations and device profiles, revokes or narrows scoped tokens and removes memberships.

The result is a :class:`DeletionManifest` (rows/objects per store) recorded in the audit chain. Audit events
are append-only and kept (sanitized metadata only). There is no search index in this deployment; list
queries read the metadata tables, so nothing else holds copies. Backups and external providers are out of
scope (§9.3) and stated in the manifest notes.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Literal

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db.base import Base
from bugclone_api.db.models import (
    Activity,
    ActivityReceipt,
    Analysis,
    Artifact,
    CampaignApproval,
    CampaignSchedule,
    Candidate,
    Capsule,
    Case,
    CaseArtifact,
    CoverageSnapshot,
    DatasetReportRecord,
    DatasetSpecRecord,
    DependencyPlanRecord,
    DeviceProfileRecord,
    DiscoveryAction,
    DiscoveryCampaign,
    DiscoveryEpisode,
    DiscoveryFinding,
    DiscoveryState,
    DiscoveryTransition,
    Experiment,
    ExperimentAttempt,
    FindingOccurrence,
    FixProposal,
    Hypothesis,
    IntegrationPublication,
    InvariantSpecRecord,
    Membership,
    Observation,
    OracleRun,
    Project,
    ProjectIntegration,
    Run,
    RunEvent,
    RunSpec,
    ServiceToken,
    Source,
    StorePlanRecord,
    TestPlanRecord,
    UsageCounter,
)
from bugclone_api.ports import Ports
from bugclone_api.services import artifacts as artifact_service
from bugclone_api.services import audit, runs
from bugclone_api.services._common import utcnow
from bugclone_domain.enums import ArtifactStatus, CaseState, ProjectStatus
from bugclone_domain.errors import ConflictError, InvalidStateTransition, NotFoundError
from bugclone_domain.models.api import DeletionManifest
from bugclone_domain.state import CAMPAIGN_TERMINAL, RUN_TERMINAL

OUT_OF_SCOPE_NOTE = "backups and external providers keep their own copies; their retention is the owner's (§9.3)"
NO_SEARCH_INDEX_NOTE = "no search index is configured; list queries read the metadata tables"


@dataclass
class DeletionResult:
    done: bool
    cancelled_runs: list[str] = field(default_factory=list)
    deleted_artifacts: int = 0
    bytes_removed: int = 0
    pending_reason: str | None = None
    stores: dict[str, int] = field(default_factory=dict)
    revoked_tokens: int = 0
    notes: list[str] = field(default_factory=list)

    def count(self, store: str, n: int) -> None:
        if n > 0:
            self.stores[store] = self.stores.get(store, 0) + n

    def merge(self, other: DeletionResult) -> None:
        self.cancelled_runs.extend(other.cancelled_runs)
        self.deleted_artifacts += other.deleted_artifacts
        self.bytes_removed += other.bytes_removed
        for store, n in other.stores.items():
            self.count(store, n)

    def manifest(self, scope: Literal["case", "project"], subject_id: str) -> DeletionManifest:
        stores = dict(self.stores)
        if self.deleted_artifacts:
            stores["artifact_objects"] = self.deleted_artifacts
        return DeletionManifest(
            scope=scope,
            subject_id=subject_id,
            done=self.done,
            stores=dict(sorted(stores.items())),
            bytes_removed=self.bytes_removed,
            revoked_tokens=self.revoked_tokens,
            pending_reason=self.pending_reason,
            notes=[NO_SEARCH_INDEX_NOTE, OUT_OF_SCOPE_NOTE, *self.notes],
        )


def _audit_metadata(manifest: DeletionManifest) -> dict[str, Any]:
    # "token" in a key is redacted by the audit sanitizer; "_count" keys are kept.
    return {
        "deleted_artifacts": manifest.stores.get("artifact_objects", 0),
        "bytes_removed": manifest.bytes_removed,
        "stores": manifest.stores,
        "revoked_token_count": manifest.revoked_tokens,
        "notes": manifest.notes,
    }


async def _rows(session: AsyncSession, result: DeletionResult, store: str, model: type[Base], *where: Any) -> None:
    outcome = await session.execute(delete(model).where(*where).execution_options(synchronize_session=False))
    result.count(store, int(outcome.rowcount or 0))  # type: ignore[attr-defined]


async def _cancel_active_runs(session: AsyncSession, run_ids: list[str], actor: str) -> list[str]:
    cancelled: list[str] = []
    for run_id in run_ids:
        run = await runs.get_run(session, run_id)
        if run.status not in RUN_TERMINAL:
            await runs.request_cancel(session, run_id, actor=actor, reason="deletion requested")
            cancelled.append(run_id)
    return cancelled


async def _delete_artifact(session: AsyncSession, artifact: Artifact, ports: Ports, result: DeletionResult) -> None:
    if artifact.status == ArtifactStatus.DELETED:
        return
    if await artifact_service.mark_deleted(session, artifact, ports=ports):
        result.bytes_removed += artifact.bytes
    result.deleted_artifacts += 1


async def _shared_elsewhere(session: AsyncSession, artifact_id: str, case_id: str) -> bool:
    other_links = (
        await session.execute(
            select(func.count())
            .select_from(CaseArtifact)
            .where(CaseArtifact.artifact_id == artifact_id, CaseArtifact.case_id != case_id)
        )
    ).scalar_one()
    if other_links:
        return True
    snapshot = (
        await session.execute(
            select(func.count()).select_from(Source).where(Source.snapshot_artifact_id == artifact_id)
        )
    ).scalar_one()
    return bool(snapshot)


async def _delete_exclusive(
    session: AsyncSession, artifact_ids: Iterable[str | None], case_id: str, ports: Ports, result: DeletionResult
) -> None:
    """Delete artifacts (and their sanitized copies) unless another case or a source snapshot uses them."""
    pending = sorted({ref for ref in artifact_ids if ref})
    seen: set[str] = set()
    while pending:
        artifact_id = pending.pop()
        if artifact_id in seen:
            continue
        seen.add(artifact_id)
        if await _shared_elsewhere(session, artifact_id, case_id):
            continue
        artifact = await session.get(Artifact, artifact_id)
        if artifact is None:
            continue
        if artifact.sanitized_artifact_id:
            pending.append(artifact.sanitized_artifact_id)
        await _delete_artifact(session, artifact, ports, result)


async def _delete_run_derivatives(
    session: AsyncSession, run_ids: list[str], case_id: str, ports: Ports, result: DeletionResult
) -> None:
    if not run_ids:
        return
    derived: list[str | None] = []
    for dataset_spec in (
        await session.execute(select(DatasetSpecRecord).where(DatasetSpecRecord.run_id.in_(run_ids)))
    ).scalars():
        derived.extend([dataset_spec.schema_artifact_id, dataset_spec.constraints_artifact_id])
    derived.extend(
        (await session.execute(select(Activity.receipt_artifact_id).where(Activity.run_id.in_(run_ids)))).scalars()
    )
    derived.extend(
        (
            await session.execute(
                select(ActivityReceipt.receipt_artifact_id).where(ActivityReceipt.run_id.in_(run_ids))
            )
        ).scalars()
    )
    spec_ids = list((await session.execute(select(Run.run_spec_id).where(Run.id.in_(run_ids)))).scalars())
    for run_spec in (await session.execute(select(RunSpec).where(RunSpec.id.in_(spec_ids)))).scalars():
        derived.extend([run_spec.app_spec_artifact_id, run_spec.oracle_spec_artifact_id, run_spec.policy_artifact_id])
        run_spec.params = {}
    await _delete_exclusive(session, derived, case_id, ports, result)

    await _rows(session, result, "candidates", Candidate, Candidate.run_id.in_(run_ids))
    await _rows(session, result, "dataset_reports", DatasetReportRecord, DatasetReportRecord.run_id.in_(run_ids))
    await _rows(session, result, "dataset_specs", DatasetSpecRecord, DatasetSpecRecord.run_id.in_(run_ids))
    await _rows(session, result, "oracle_runs", OracleRun, OracleRun.run_id.in_(run_ids))
    await _rows(session, result, "store_plans", StorePlanRecord, StorePlanRecord.run_id.in_(run_ids))
    await _rows(session, result, "dependency_plans", DependencyPlanRecord, DependencyPlanRecord.run_id.in_(run_ids))
    await _rows(session, result, "usage_counters", UsageCounter, UsageCounter.run_id.in_(run_ids))
    activity_ids = select(Activity.id).where(Activity.run_id.in_(run_ids))
    await _rows(session, result, "activity_receipts", ActivityReceipt, ActivityReceipt.activity_id.in_(activity_ids))
    await _rows(session, result, "activities", Activity, Activity.run_id.in_(run_ids))
    await _rows(session, result, "run_events", RunEvent, RunEvent.run_id.in_(run_ids))
    scrubbed = await session.execute(
        update(Run)
        .where(Run.id.in_(run_ids))
        .values(report=None, verification=None, reference_signature=None)
        .execution_options(synchronize_session=False)
    )
    result.count("run_reports_scrubbed", int(scrubbed.rowcount or 0))  # type: ignore[attr-defined]


async def _delete_case_records(
    session: AsyncSession, case: Case, run_ids: list[str], ports: Ports, result: DeletionResult
) -> None:
    proposals = list((await session.execute(select(FixProposal).where(FixProposal.case_id == case.id))).scalars())
    proposal_artifacts: list[str | None] = []
    for proposal in proposals:
        proposal_artifacts.append(proposal.diff_artifact_id)
        files = (proposal.parameters or {}).get("files_artifact_id")
        proposal_artifacts.append(files if isinstance(files, str) else None)
    await _delete_exclusive(session, proposal_artifacts, case.id, ports, result)
    subjects = [f"case:{case.id}", *(f"fix_proposal:{p.id}" for p in proposals)]
    previews = await session.execute(
        update(IntegrationPublication)
        .where(IntegrationPublication.subject_ref.in_(subjects))
        .values(preview={})
        .execution_options(synchronize_session=False)
    )
    result.count("integration_previews_scrubbed", int(previews.rowcount or 0))  # type: ignore[attr-defined]
    await _rows(session, result, "fix_proposals", FixProposal, FixProposal.case_id == case.id)
    experiment_ids = select(Experiment.id).where(Experiment.case_id == case.id)
    await _rows(
        session, result, "experiment_attempts", ExperimentAttempt, ExperimentAttempt.experiment_id.in_(experiment_ids)
    )
    await _rows(session, result, "experiments", Experiment, Experiment.case_id == case.id)
    await _delete_run_derivatives(session, run_ids, case.id, ports, result)
    await _rows(session, result, "observations", Observation, Observation.case_id == case.id)
    await _rows(session, result, "hypotheses", Hypothesis, Hypothesis.case_id == case.id)
    await _rows(session, result, "analyses", Analysis, Analysis.case_id == case.id)
    await _rows(session, result, "test_plans", TestPlanRecord, TestPlanRecord.case_id == case.id)
    case_scope = f"case:{case.id}"
    scoped = select(Activity.id).where(Activity.scope == case_scope)
    await _rows(session, result, "activity_receipts", ActivityReceipt, ActivityReceipt.activity_id.in_(scoped))
    await _rows(session, result, "activities", Activity, Activity.scope == case_scope)


async def process_case_deletion(session: AsyncSession, *, case_id: str, ports: Ports, actor: str) -> DeletionResult:
    case = await session.get(Case, case_id, populate_existing=True)
    if case is None:
        raise NotFoundError("case not found")
    if case.state == CaseState.DELETED:
        return DeletionResult(done=True)
    if case.state != CaseState.DELETING:
        raise ConflictError("case deletion was not approved", details={"state": case.state.value})
    result = DeletionResult(done=False)
    run_ids = list((await session.execute(select(Run.id).where(Run.case_id == case.id))).scalars().all())
    result.cancelled_runs = await _cancel_active_runs(session, run_ids, actor)
    still_active = (
        await session.execute(
            select(func.count()).select_from(Run).where(Run.case_id == case.id, Run.status.not_in(list(RUN_TERMINAL)))
        )
    ).scalar_one()
    if still_active:
        result.pending_reason = f"{still_active} run(s) still cancelling"
        return result

    # capsules of this case: revoke and remove archives
    for capsule in (await session.execute(select(Capsule).where(Capsule.case_id == case.id))).scalars():
        if capsule.revoked_at is None:
            capsule.revoked_at = utcnow()
            result.count("capsules_revoked", 1)
        if capsule.capsule_artifact_id:
            artifact = await session.get(Artifact, capsule.capsule_artifact_id)
            if artifact is not None:
                await _delete_artifact(session, artifact, ports, result)

    # artifacts attached only to this case (shared ones and source snapshots stay with the project)
    linked = (await session.execute(select(CaseArtifact.artifact_id).where(CaseArtifact.case_id == case.id))).scalars()
    await _delete_exclusive(session, list(linked), case.id, ports, result)
    await _delete_case_records(session, case, run_ids, ports, result)
    case.title = "[deleted]"
    case.description_sanitized = None
    case.expected = None
    case.observed = None
    case.state = CaseState.DELETED
    case.deleted_at = utcnow()
    await session.flush()
    result.done = True
    manifest = result.manifest("case", case.id)
    await audit.record(
        session,
        operation="case.deleted",
        project_id=case.project_id,
        principal_id=actor,
        subject_ref=f"case:{case.id}",
        metadata=_audit_metadata(manifest),
    )
    return result


async def _stop_campaigns(session: AsyncSession, project_id: str, result: DeletionResult) -> int:
    """Cancel the project's active discovery campaigns; returns how many are not terminal yet."""
    from bugclone_api.services import discovery as discovery_service

    active = 0
    campaigns = (
        await session.execute(
            select(DiscoveryCampaign).where(
                DiscoveryCampaign.project_id == project_id,
                DiscoveryCampaign.status.not_in(list(CAMPAIGN_TERMINAL)),
            )
        )
    ).scalars()
    for campaign in list(campaigns):
        try:
            await discovery_service.control_campaign(session, campaign, "cancel")
        except InvalidStateTransition:
            pass
        if campaign.status not in CAMPAIGN_TERMINAL:
            active += 1
    return active


async def _delete_discovery(session: AsyncSession, project_id: str, result: DeletionResult) -> None:
    campaign_ids = select(DiscoveryCampaign.id).where(DiscoveryCampaign.project_id == project_id)
    finding_ids = select(DiscoveryFinding.id).where(DiscoveryFinding.project_id == project_id)
    await _rows(
        session, result, "finding_occurrences", FindingOccurrence, FindingOccurrence.finding_id.in_(finding_ids)
    )
    await _rows(session, result, "discovery_findings", DiscoveryFinding, DiscoveryFinding.project_id == project_id)
    await _rows(session, result, "coverage_snapshots", CoverageSnapshot, CoverageSnapshot.campaign_id.in_(campaign_ids))
    await _rows(
        session, result, "discovery_transitions", DiscoveryTransition, DiscoveryTransition.campaign_id.in_(campaign_ids)
    )
    await _rows(session, result, "discovery_states", DiscoveryState, DiscoveryState.campaign_id.in_(campaign_ids))
    await _rows(session, result, "discovery_actions", DiscoveryAction, DiscoveryAction.campaign_id.in_(campaign_ids))
    await _rows(session, result, "discovery_episodes", DiscoveryEpisode, DiscoveryEpisode.campaign_id.in_(campaign_ids))
    await _rows(session, result, "campaign_approvals", CampaignApproval, CampaignApproval.project_id == project_id)
    await _rows(session, result, "campaign_schedules", CampaignSchedule, CampaignSchedule.project_id == project_id)
    await _rows(session, result, "discovery_campaigns", DiscoveryCampaign, DiscoveryCampaign.project_id == project_id)
    await _rows(session, result, "invariant_specs", InvariantSpecRecord, InvariantSpecRecord.project_id == project_id)


async def process_project_deletion(
    session: AsyncSession, *, project_id: str, ports: Ports, actor: str
) -> DeletionResult:
    project = await session.get(Project, project_id, populate_existing=True)
    if project is None:
        raise NotFoundError("project not found")
    if project.status == ProjectStatus.DELETED:
        return DeletionResult(done=True)
    if project.status != ProjectStatus.DELETING:
        raise ConflictError("project deletion was not approved", details={"status": project.status.value})
    total = DeletionResult(done=False)
    active_campaigns = await _stop_campaigns(session, project.id, total)
    for case in (await session.execute(select(Case).where(Case.project_id == project.id))).scalars().all():
        if case.state != CaseState.DELETED:
            case.state = CaseState.DELETING
            await session.flush()
            partial = await process_case_deletion(session, case_id=case.id, ports=ports, actor=actor)
            total.merge(partial)
            if not partial.done:
                total.pending_reason = partial.pending_reason
                return total
    if active_campaigns:
        total.pending_reason = f"{active_campaigns} discovery campaign(s) still cancelling"
        return total
    for artifact in (await session.execute(select(Artifact).where(Artifact.project_id == project.id))).scalars():
        await _delete_artifact(session, artifact, ports, total)
    await _delete_discovery(session, project.id, total)
    await _rows(session, total, "integrations", ProjectIntegration, ProjectIntegration.project_id == project.id)
    await _rows(session, total, "device_profiles", DeviceProfileRecord, DeviceProfileRecord.project_id == project.id)
    now = utcnow()
    for token in (await session.execute(select(ServiceToken).where(ServiceToken.revoked_at.is_(None)))).scalars():
        if token.project_ids and project.id in token.project_ids:
            remaining = [pid for pid in token.project_ids if pid != project.id]
            if remaining:
                token.project_ids = remaining
            else:
                token.revoked_at = now
                total.revoked_tokens += 1
    await _rows(session, total, "memberships", Membership, Membership.project_id == project.id)
    project.status = ProjectStatus.DELETED
    project.deleted_at = now
    project.name = "[deleted]"
    project.slug = f"deleted-{project.id}"[:63]
    await session.flush()
    total.done = True
    manifest = total.manifest("project", project.id)
    await audit.record(
        session,
        operation="project.deleted",
        project_id=project.id,
        principal_id=actor,
        subject_ref=f"project:{project.id}",
        metadata=_audit_metadata(manifest),
    )
    return total
