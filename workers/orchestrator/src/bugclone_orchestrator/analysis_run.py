# SPDX-License-Identifier: Apache-2.0
"""One case analysis as the worker runs it (``case.analyze`` and a run's planning step).

``bugclone_analysis.analyze_case`` over the stored and the freshly extracted evidence, with:

* the optional model roles (:mod:`bugclone_orchestrator.llm_roles`): a privacy-scanned structured
  caller within the case budget; a run reserves the calls and tokens it used;
* the visual timeline's observations (:mod:`bugclone_orchestrator.intake`), stored with the result;
* ``AnalysisResult.conflicts`` filled from the analysis' ``CONFLICT`` observations (FT-06, wave-4
  contracts §4), so readers do not have to decode observations.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from bugclone_domain.errors import BudgetExhaustedError
from bugclone_domain.models.app import AppSpec
from bugclone_domain.models.case import CaseSpec
from bugclone_domain.models.evidence import AnalysisResult, Observation
from bugclone_domain.models.oracle import TestPlan
from bugclone_domain.models.policy import ProjectPolicy
from bugclone_orchestrator.llm_roles import ProviderFactory, analysis_roles
from bugclone_orchestrator.logs import get_logger

log = get_logger("analysis_run")


def with_conflicts(result: AnalysisResult) -> AnalysisResult:
    """``result`` with ``conflicts`` decoded from its ``CONFLICT`` observations (when the field exists)."""
    if "conflicts" not in AnalysisResult.model_fields or result.conflicts:
        return result
    try:
        from bugclone_analysis import evidence_conflicts
        from bugclone_domain.models.evidence import EvidenceConflict
    except ImportError:  # pragma: no cover - both ship with the workspace
        return result
    conflicts: list[Any] = []
    for conflict in evidence_conflicts(result):
        try:
            conflicts.append(EvidenceConflict.model_validate(conflict.model_dump(mode="json")))
        except ValueError as exc:
            log.info("evidence conflict not representable", extra={"error": type(exc).__name__})
    return result.model_copy(update={"conflicts": conflicts}) if conflicts else result


async def _remaining(ctx: Any, run_id: str) -> tuple[int | None, int | None]:
    from bugclone_api.services import runs

    async with ctx.database.session() as session:
        usage = await runs.usage_snapshot(session, run_id)

    def left(metric: str) -> int | None:
        used, limit = usage.get(metric, (0.0, None))
        return None if limit is None else max(0, int(limit - used))

    return left(runs.USAGE_LLM_CALLS), left(runs.USAGE_TOKENS)


async def _account(ctx: Any, run_id: str, calls: int, tokens: int, warnings: list[str]) -> None:
    from bugclone_api.services import runs

    async with ctx.database.transaction() as session:
        for metric, amount in ((runs.USAGE_LLM_CALLS, calls), (runs.USAGE_TOKENS, tokens)):
            if amount <= 0:
                continue
            try:
                await runs.reserve_usage(session, run_id, metric, float(amount))
            except BudgetExhaustedError:
                warnings.append(f"the analysis used more {metric} than the run budget had left")


async def run_analysis(
    ctx: Any,
    *,
    case: CaseSpec,
    policy: ProjectPolicy,
    stored: list[Observation],
    fresh: list[Observation],
    visual: Sequence[Observation] = (),
    visual_warnings: Iterable[str] = (),
    app_spec: AppSpec | None,
    openapi: dict[str, Any] | None,
    source_dir: Path | None,
    commit: str | None,
    lease_id: str,
    run_id: str | None = None,
    provider_factory: ProviderFactory | None = None,
) -> tuple[AnalysisResult, TestPlan | None]:
    """Analyse the case; the returned result carries only observations that are not stored yet."""
    from bugclone_analysis import analyze_case

    calls_left: int | None = None
    tokens_left: int | None = None
    if run_id is not None:
        calls_left, tokens_left = await _remaining(ctx, run_id)
    evidence = [*stored, *fresh, *visual]
    roles = await analysis_roles(
        ctx,
        case=case,
        policy=policy,
        observations=evidence,
        calls_available=calls_left,
        tokens_available=tokens_left,
        lease_id=lease_id,
        provider_factory=provider_factory,
    )
    try:
        result, plan = await analyze_case(
            case=case,
            observations=evidence,
            app_spec=app_spec,
            openapi=openapi,
            source_dir=source_dir,
            commit=commit,
            caller=roles.caller,
            budget=roles.budget,
        )
    finally:
        await roles.aclose()
    warnings = [*result.warnings, *visual_warnings, *roles.warnings]
    tokens_in, tokens_out = roles.tokens()
    if tokens_in:
        ctx.metrics.tokens("input", tokens_in)
    if tokens_out:
        ctx.metrics.tokens("output", tokens_out)
    if run_id is not None and roles.calls:
        await _account(ctx, run_id, roles.calls, tokens_in + tokens_out, warnings)
    result = with_conflicts(result)
    stored_ids = {o.id for o in stored}
    keep = [o for o in result.observations if o.id not in stored_ids]
    returned = {o.id for o in keep}
    keep.extend(o for o in visual if o.id not in returned and o.id not in stored_ids)  # kept even if unused
    return result.model_copy(update={"observations": keep, "warnings": list(dict.fromkeys(warnings))}), plan
