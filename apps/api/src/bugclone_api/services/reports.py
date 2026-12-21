# SPDX-License-Identifier: Apache-2.0
"""Run report assembly (``GET /runs/{id}/report``), shared with outbound publishing."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bugclone_api.db.models import DatasetReportRecord, OracleRun, Run, RunSpec
from bugclone_api.services import analysis
from bugclone_api.views import run_out
from bugclone_domain.errors import ConflictError
from bugclone_domain.models.api import ReportOut
from bugclone_domain.models.dataset import DatasetReport
from bugclone_domain.models.oracle import OracleResult, VerificationSummary
from bugclone_domain.state import RUN_TERMINAL


async def build_report(session: AsyncSession, run: Run) -> ReportOut:
    """Report of a terminal run; ``CONFLICT`` while the run is still active."""
    if run.status not in RUN_TERMINAL:
        raise ConflictError("the report is available once the run is terminal", details={"status": run.status.value})
    report: dict[str, Any] = dict(run.report or {})
    dataset_record = await session.get(DatasetReportRecord, run.id)
    oracle_rows = (
        await session.execute(select(OracleRun).where(OracleRun.run_id == run.id).order_by(OracleRun.id).limit(200))
    ).scalars()
    observations = [analysis.observation_out(o) for o in await analysis.observations_for(session, run.case_id)]
    hypotheses = [analysis.hypothesis_out(h) for h in await analysis.hypotheses_for(session, run.case_id)]
    out = await run_out(session, run)
    verdict_text = run.verdict.value if run.verdict else "NOT_EVALUATED"
    spec = await session.get(RunSpec, run.run_spec_id)
    plan_id = spec.plan_id if spec is not None else None
    return ReportOut(
        run_id=run.id,
        case_id=run.case_id,
        kind=run.kind,
        status=run.status,
        verdict=run.verdict,
        root_cause=run.root_cause,
        fix_verdict=run.fix_verdict,
        export_gate=run.export_gate,
        summary=str(report.get("summary") or f"Run finished with status {run.status.value}, verdict {verdict_text}."),
        verification=VerificationSummary.model_validate(run.verification or {}),
        dataset=DatasetReport.model_validate(dataset_record.report) if dataset_record else None,
        oracle_results=[OracleResult.model_validate(r.result) for r in oracle_rows],
        observations=observations,
        hypotheses=hypotheses,
        evidence_refs=[str(ref) for ref in report.get("evidence_refs", [])][:200],
        limitations=[str(item) for item in report.get("limitations", [])][:100],
        privacy_report=dict(report.get("privacy_report") or {}),
        budget=out.budget,
        reference_signature_id=(run.reference_signature or {}).get("signature_id") if run.reference_signature else None,
        plan_id=plan_id,
    )
