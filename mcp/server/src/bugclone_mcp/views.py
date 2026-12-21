# SPDX-License-Identifier: Apache-2.0
"""Converters from REST DTOs (``bugclone_domain.models.api``) to the compact MCP output views."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from urllib.parse import quote

from bugclone_domain.enums import DataClassification
from bugclone_domain.models.api import (
    ApprovalOut,
    ArtifactOut,
    BudgetUsage,
    CampaignOut,
    CapsuleOut,
    CaseOut,
    ExperimentOut,
    FindingOut,
    ProjectOut,
    RunEventOut,
    RunOut,
    SourceOut,
    VisualComparisonOut,
)
from bugclone_domain.models.dataset import DatasetReport
from bugclone_domain.models.evidence import Hypothesis, MissingInput, Observation
from bugclone_domain.models.oracle import OracleResult, TestPlan, VerificationSummary
from bugclone_domain.state import is_campaign_terminal, is_run_terminal
from bugclone_mcp.schemas import (
    ApprovalHandle,
    ApprovalView,
    ArtifactPolicy,
    ArtifactView,
    AssertionView,
    AttemptView,
    BudgetView,
    CampaignView,
    CapsuleView,
    CaseSummaryView,
    CaseView,
    DatasetSummaryView,
    EventView,
    ExperimentResultView,
    ExperimentView,
    FindingView,
    FixRunSideView,
    HypothesisView,
    MissingInputView,
    ObservationView,
    OracleResultView,
    PlanView,
    ProgressView,
    ProjectView,
    RunView,
    SignatureView,
    SourceView,
    VerificationView,
    VisualComparisonOutput,
)

RESTRICTED = frozenset({DataClassification.PROJECT_RESTRICTED, DataClassification.SECRET_REF})


def seg(value: str) -> str:
    return quote(value, safe="")


# ----------------------------------------------------------------------------------- resource URIs
def case_summary_uri(case_id: str) -> str:
    return f"bugclone://cases/{seg(case_id)}/summary"


def case_spec_uri(case_id: str) -> str:
    return f"bugclone://cases/{seg(case_id)}/spec"


def oracle_spec_uri(case_id: str) -> str:
    return f"bugclone://cases/{seg(case_id)}/oracle-spec"


def run_report_uri(run_id: str) -> str:
    return f"bugclone://runs/{seg(run_id)}/report"


def artifact_preview_uri(artifact_id: str) -> str:
    return f"bugclone://artifacts/{seg(artifact_id)}/sanitized-preview"


def capsule_manifest_uri(capsule_id: str) -> str:
    return f"bugclone://capsules/{seg(capsule_id)}/manifest"


def campaign_summary_uri(campaign_id: str) -> str:
    return f"bugclone://discovery/campaigns/{seg(campaign_id)}/summary"


def finding_uri(finding_id: str) -> str:
    return f"bugclone://discovery/findings/{seg(finding_id)}"


def iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _iso(value: datetime) -> str:
    return value.isoformat()


# ----------------------------------------------------------------------------------- converters
def project_view(p: ProjectOut) -> ProjectView:
    policy = p.policy
    return ProjectView(
        id=p.id,
        slug=p.slug,
        name=p.name,
        status=p.status.value,
        my_role=p.my_role.value if p.my_role else None,
        version=p.version,
        policy_version=p.policy_version,
        default_profile=policy.default_profile.value,
        allowed_profiles=[x.value for x in policy.allowed_profiles],
        require_hardened=policy.require_hardened,
        external_provider_allowed=policy.external_provider_allowed,
        allow_private_source_export=policy.allow_private_source_export,
    )


def source_view(s: SourceOut) -> SourceView:
    return SourceView(
        id=s.id,
        project_id=s.project_id,
        kind=s.kind.value,
        repo_uri_redacted=s.repo_uri_redacted,
        commit_sha=s.commit_sha,
        subdir=s.subdir,
        snapshot_sha256=s.snapshot_sha256,
        adapter_id=s.adapter_id,
        created_at=_iso(s.created_at),
    )


def case_summary(c: CaseOut) -> CaseSummaryView:
    return CaseSummaryView(
        id=c.id,
        project_id=c.project_id,
        title=c.title,
        state=c.state.value,
        category=c.category.value,
        latest_run_id=c.latest_run_id,
        latest_verdict=c.latest_verdict.value if c.latest_verdict else None,
        artifact_count=c.artifact_count,
        updated_at=_iso(c.updated_at),
    )


def case_view(c: CaseOut) -> CaseView:
    return CaseView(
        **case_summary(c).model_dump(),
        description=c.description_sanitized,
        expected=c.expected.text if c.expected else None,
        observed=c.observed.text if c.observed else None,
        source_id=c.source_id,
        run_profile=c.run_profile.value,
        data_mode=c.data_mode.value,
        external_provider_allowed=c.external_provider_allowed,
        version=c.version,
        created_at=_iso(c.created_at),
        budgets=c.budgets.model_dump(mode="json"),
    )


def is_restricted(a: ArtifactOut) -> bool:
    return a.classification in RESTRICTED


def artifact_view(a: ArtifactOut) -> ArtifactView:
    restricted = is_restricted(a)
    previewable = not restricted or a.sanitized_artifact_id is not None
    return ArtifactView(
        id=a.id,
        role=a.role.value,
        media_type=a.media_type,
        bytes=a.bytes,
        sha256=a.sha256,
        classification=a.classification.value,
        status=a.status.value,
        original_name=a.original_name,
        created_at=_iso(a.created_at),
        sanitized_artifact_id=a.sanitized_artifact_id,
        policy=ArtifactPolicy(
            restricted=restricted,
            blocked_external=a.scan.blocked_external,
            findings_count=a.scan.findings_count,
            finding_kinds=list(a.scan.finding_kinds),
        ),
        preview_resource=artifact_preview_uri(a.id) if previewable else None,
    )


def observation_view(o: Observation) -> ObservationView:
    return ObservationView(
        id=o.id,
        fact_kind=o.fact_kind.value,
        text=o.text_sanitized,
        confidence=o.confidence_class.value,
        source_artifact_id=o.source_artifact_id,
        extractor=o.extractor,
    )


def hypothesis_view(h: Hypothesis) -> HypothesisView:
    return HypothesisView(
        id=h.id,
        statement=h.statement,
        state=h.state.value,
        evidence_refs=list(h.evidence_refs),
        predicted_signal=h.predicted_signal,
        test_plan_ref=h.test_plan_ref,
        run_id=h.run_id,
    )


def missing_input_view(m: MissingInput) -> MissingInputView:
    return MissingInputView(field=m.field, question=m.question, reason=m.reason, blocking=m.blocking)


def plan_view(plan: TestPlan) -> PlanView:
    return PlanView(
        plan_id=plan.plan_id,
        oracle_id=plan.oracle.oracle_id,
        planner=plan.provenance.planner,
        missing_inputs=list(plan.missing_inputs),
        repetitions=plan.oracle.repetitions,
        has_negative_control=plan.oracle.negative_control is not None,
        symptom_only=plan.oracle.symptom_only,
    )


def approval_handle(a: ApprovalOut) -> ApprovalHandle:
    return ApprovalHandle(
        approval_id=a.id,
        approval_type=a.approval_type.value,
        status=a.status.value,
        expires_at=_iso(a.expires_at),
        review_url=a.review_url,
        scope_hash=a.scope_hash,
        action=a.scope.action,
        expected_effect=a.scope.expected_effect or None,
    )


def bare_approval_handle(approval_id: str) -> ApprovalHandle:
    return ApprovalHandle(approval_id=approval_id)


def approval_view(a: ApprovalOut) -> ApprovalView:
    return ApprovalView(
        **approval_handle(a).model_dump(),
        project_id=a.project_id,
        case_id=a.case_id,
        run_id=a.run_id,
        requested_by=a.requested_by,
        created_at=_iso(a.created_at),
        decided_at=iso(a.decided_at),
        single_use=a.single_use,
        destinations=list(a.scope.destinations),
        materials=list(a.scope.materials),
    )


def budget_view(b: BudgetUsage) -> BudgetView:
    return BudgetView(
        candidate_runs=b.candidate_runs,
        remaining=max(0, b.candidate_limit - b.candidate_runs),
        candidate_limit=b.candidate_limit,
        wall_seconds_used=b.wall_seconds_used,
        wall_seconds_limit=b.wall_seconds_limit,
        llm_calls=b.llm_calls,
        llm_call_limit=b.llm_call_limit,
    )


def run_view(r: RunOut) -> RunView:
    p = r.progress
    return RunView(
        run_id=r.id,
        case_id=r.case_id,
        project_id=r.project_id,
        kind=r.kind.value,
        status=r.status.value,
        verdict=r.verdict.value if r.verdict else None,
        root_cause=r.root_cause.value,
        fix_verdict=r.fix_verdict.value,
        export_gate=r.export_gate.value,
        terminal=is_run_terminal(r.status),
        progress=ProgressView(stage=p.stage.value if p.stage else None, done=p.done, total=p.total, message=p.message),
        budget=budget_view(r.budget),
        waiting_reason=r.waiting_reason,
        pending_approval_id=r.pending_approval_id,
        capsule_id=r.capsule_id,
        attempt_no=r.attempt_no,
        created_at=_iso(r.created_at),
        started_at=iso(r.started_at),
        finished_at=iso(r.finished_at),
        next_poll_seconds=max(1, min(r.next_poll_seconds, 60)),
        report_resource=run_report_uri(r.id),
    )


def event_view(e: RunEventOut) -> EventView:
    return EventView(
        seq=e.seq,
        event_type=e.event_type.value,
        stage=e.stage.value if e.stage else None,
        state=e.state.value if e.state else None,
        occurred_at=_iso(e.occurred_at),
        payload=dict(e.payload),
    )


def verification_view(v: VerificationSummary) -> VerificationView:
    return VerificationView(
        verdict=v.verdict.value,
        matched_replays=v.matched_replays,
        total_replays=v.total_replays,
        negative_control=v.negative_control,
        match_rate=v.match_rate,
        outcomes=[o.value for o in v.outcomes],
        reasons=list(v.reasons),
    )


def oracle_result_view(o: OracleResult) -> OracleResultView:
    sig = o.observed_signature
    return OracleResultView(
        run_index=o.run_index,
        outcome=o.outcome.value,
        is_negative_control=o.is_negative_control,
        preconditions_pass=o.preconditions_pass,
        infrastructure_ok=o.infrastructure_ok,
        candidate_hash=o.candidate_hash,
        reference_signature_id=o.reference_signature_id,
        observed_signature=SignatureView(
            kind=sig.kind,
            operation_id=sig.operation_id,
            http_status=sig.http_status,
            error_code=sig.error_code,
            failed_check_ids=list(sig.failed_check_ids),
            stable_markers=list(sig.stable_markers),
        )
        if sig is not None
        else None,
        assertions=[
            AssertionView(
                id=a.id, phase=a.phase, passed=a.passed, message=a.message, expected=a.expected, actual=a.actual
            )
            for a in o.assertions
        ],
        duration_ms=o.duration_ms,
        notes=list(o.notes),
    )


def dataset_summary(d: DatasetReport) -> DatasetSummaryView:
    return DatasetSummaryView(
        status=d.status,
        data_mode=d.data_mode.value,
        synthetic=d.synthetic,
        baseline_rows=d.baseline_rows,
        final_rows=d.final_rows,
        reduction_ratio=d.reduction_ratio,
        iterations=d.iterations,
        unsupported_constraints=list(d.unsupported_constraints),
        limitations=list(d.limitations),
    )


def capsule_view(c: CapsuleOut) -> CapsuleView:
    return CapsuleView(
        capsule_id=c.id,
        run_id=c.run_id,
        case_id=c.case_id,
        variant=c.variant.value,
        verification_state=c.verification_state.value,
        export_gate=c.export_gate.value,
        manifest_hash=c.manifest_hash,
        artifact_ready=c.artifact_id is not None,
        revoked=c.revoked,
        created_at=_iso(c.created_at),
        manifest_resource=capsule_manifest_uri(c.id),
    )


def campaign_view(c: CampaignOut) -> CampaignView:
    return CampaignView(
        campaign_id=c.id,
        project_id=c.project_id,
        status=c.status.value,
        spec_hash=c.spec_hash,
        terminal=is_campaign_terminal(c.status),
        episodes_done=c.episodes_done,
        actions_done=c.actions_done,
        findings_count=c.findings_count,
        verified_findings=c.verified_findings,
        stop_reason=c.stop_reason,
        pending_approval_id=c.pending_approval_id,
        created_at=_iso(c.created_at),
        started_at=iso(c.started_at),
        finished_at=iso(c.finished_at),
        coverage_summary=dict(c.coverage_summary),
        summary_resource=campaign_summary_uri(c.id),
    )


def finding_view(f: FindingOut) -> FindingView:
    return FindingView(
        finding_id=f.id,
        campaign_id=f.campaign_id,
        status=f.status.value,
        fingerprint=f.fingerprint,
        expected=f.expected,
        actual=f.actual,
        confidence=f.confidence,
        occurrence_count=f.occurrence_count,
        severity=f.severity,
        invariant_id=f.invariant_id,
        invariant_version=f.invariant_version,
        case_id=f.case_id,
        capsule_id=f.capsule_id,
        duplicate_of=f.duplicate_of,
        evidence_refs=list(f.evidence_refs),
        actions=[dict(a) for a in f.actions],
        first_seen_at=iso(f.first_seen_at),
        last_seen_at=iso(f.last_seen_at),
        resource=finding_uri(f.id),
    )


def privacy_gate(report: dict[str, Any]) -> str | None:
    gate = report.get("gate") if isinstance(report, dict) else None
    return str(gate) if gate is not None else None


def visual_output(
    v: VisualComparisonOut, *, masks_applied: int, diff_artifact: ArtifactOut | None = None
) -> VisualComparisonOutput:
    return VisualComparisonOutput(
        case_id=v.case_id,
        conclusion=v.conclusion,
        pixel_diff_ratio=v.pixel_diff_ratio,
        expected_artifact_id=v.expected_artifact_id,
        actual_artifact_id=v.actual_artifact_id,
        diff_artifact_id=v.diff_artifact_id,
        diff_artifact=artifact_view(diff_artifact) if diff_artifact is not None else None,
        viewport=list(v.viewport) if v.viewport else None,
        regions=[dict(r) for r in v.regions],
        dom_differences=list(v.dom_differences),
        notes=list(v.notes),
        masks_applied=masks_applied,
    )


def experiment_view(e: ExperimentOut) -> ExperimentView:
    result = e.result
    return ExperimentView(
        experiment_id=e.id,
        case_id=e.case_id,
        status=e.status.value,
        terminal=is_run_terminal(e.status),
        created_at=_iso(e.created_at),
        result=None
        if result is None
        else ExperimentResultView(
            kind=result.kind,
            strict_verdict=result.strict_verdict,
            match_count=result.match_count,
            sample_count=result.sample_count,
            confidence_interval=list(result.confidence_interval) if result.confidence_interval else None,
            profile_fingerprint=result.profile_fingerprint,
            run_ids=list(result.run_ids),
            attempts=[
                AttemptView(
                    attempt=a.attempt,
                    seed=a.seed,
                    outcome=a.outcome,
                    duration_ms=a.duration_ms,
                    evidence_refs=list(a.evidence_refs),
                )
                for a in result.attempts
            ],
            blocked_reasons=list(result.blocked_reasons),
            parameters=dict(result.parameters),
        ),
    )


def fix_side_view(r: RunOut, verification: VerificationSummary | None) -> FixRunSideView:
    return FixRunSideView(
        run_id=r.id,
        kind=r.kind.value,
        status=r.status.value,
        terminal=is_run_terminal(r.status),
        verdict=r.verdict.value if r.verdict else None,
        fix_verdict=r.fix_verdict.value,
        verification=verification_view(verification) if verification is not None else None,
        report_resource=run_report_uri(r.id),
    )
