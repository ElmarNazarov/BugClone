# SPDX-License-Identifier: Apache-2.0
"""``analyze_case``: evidence -> AnalysisResult (+ TestPlan when every required input is known).

The deterministic planner always runs first and alone decides what is executable. Optional LLM
roles (planner disambiguation, investigator, reviewer) only run with a :class:`StructuredCaller`
and a :class:`BudgetLease`; their outputs are cross-checked and can never introduce endpoints,
fields, accounts or code locations that do not exist.

Conflicting evidence (FT-06) is detected deterministically (:mod:`bugclone_analysis.conflicts`): it is
returned in ``AnalysisResult.conflicts`` and, for readers of results written before contracts 0.11, also
recorded as ``CONFLICT`` observations; it lowers confidence, adds no hypothesis, skips the LLM roles and
withholds the plan with a blocking question when it blocks planning.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from bugclone_analysis.codeindex import CodeIndex
from bugclone_analysis.conflicts import (
    CONFLICT_IDS_KEY,
    EvidenceConflict,
    assess_blocking,
    conflict_observation,
    detect_conflicts,
)
from bugclone_analysis.conventions import load_conventions
from bugclone_analysis.ddl import parse_ddl
from bugclone_analysis.evidence import CONFLICT_KIND, EvidenceSet, build_evidence
from bugclone_analysis.openapi import OpenApiIndex, Operation
from bugclone_analysis.planner import Overrides, PlanContext, PlannerOutcome, plan_case
from bugclone_analysis.predicates import extract_markers, parse_predicates
from bugclone_analysis.roles import (
    INVESTIGATOR_PROMPT,
    INVESTIGATOR_SCHEMA,
    PLANNER_PROMPT,
    REVIEWER_PROMPT,
    REVIEWER_SCHEMA,
    accept_hypotheses,
    accept_planner_choice,
    planner_schema,
    review_warnings,
    run_role,
)
from bugclone_domain.enums import ConfidenceClass, FactKind
from bugclone_domain.models.app import AppSpec
from bugclone_domain.models.case import CaseSpec
from bugclone_domain.models.evidence import AnalysisResult, Hypothesis, MissingInput, Observation
from bugclone_domain.models.llm import BudgetLease
from bugclone_domain.models.oracle import PlanProvenance, TestPlan
from bugclone_llm import StructuredCaller

CONFIDENCE_KIND = "hypothesis_confidence"
MAX_SNIPPETS = 4


def hypothesis_confidence(result: AnalysisResult) -> dict[str, ConfidenceClass]:
    """Confidence class per hypothesis id (encoded as INFERRED observations; see README contract gaps)."""
    out: dict[str, ConfidenceClass] = {}
    for obs in result.observations:
        if obs.data.get("kind") == CONFIDENCE_KIND and isinstance(obs.data.get("hypothesis_id"), str):
            out[obs.data["hypothesis_id"]] = obs.confidence_class
    return out


def _confidence_observation(case_id: str, hyp: Hypothesis, confidence: ConfidenceClass) -> Observation:
    return Observation(
        id=f"conf-{hyp.id}",
        case_id=case_id,
        fact_kind=FactKind.INFERRED,
        text_sanitized=f"Hypothesis {hyp.id} confidence: {confidence.value}",
        confidence_class=confidence,
        extractor="bugclone_analysis",
        data={"kind": CONFIDENCE_KIND, "hypothesis_id": hyp.id, "confidence": confidence.value},
    )


def _op_view(op: Operation) -> dict[str, Any]:
    return {"operation_id": op.operation_id, "method": op.method, "path": op.path, "summary": op.summary}


def _evidence_view(evidence: EvidenceSet) -> list[dict[str, Any]]:
    return [
        {"id": o.id, "kind": o.fact_kind.value, "confidence": o.confidence_class.value, "text": o.text_sanitized[:1000]}
        for o in evidence.usable()[:40]
    ]


def _case_view(case: CaseSpec, evidence: EvidenceSet) -> dict[str, Any]:
    q = evidence.quarantined_ids
    return {
        "title": case.title if "case-title" not in q else "[quarantined]",
        "expected": case.expected.text if case.expected and "case-expected" not in q else None,
        "observed": case.observed.text if case.observed and "case-observed" not in q else None,
        "category": case.category.value if hasattr(case.category, "value") else str(case.category),
    }


def _symptom_hypothesis(case: CaseSpec, evidence: EvidenceSet) -> tuple[Hypothesis, ConfidenceClass] | None:
    """Without an environment: one hypothesis that the reported symptom contradicts the expectation."""
    if case.expected is None or "case-expected" in evidence.quarantined_ids:
        return None
    located = [o for o in evidence.usable() if o.locator is not None and not o.id.startswith("case-")]
    refs = ["case-expected", *(["case-observed"] if case.observed else []), *(o.id for o in located)]
    observed = (
        case.observed.text if case.observed and "case-observed" not in evidence.quarantined_ids else "the evidence"
    )
    confidence = (
        ConfidenceClass.LIKELY
        if any(o.confidence_class in (ConfidenceClass.CONFIRMED, ConfidenceClass.LIKELY) for o in located)
        else ConfidenceClass.UNCERTAIN
    )
    return (
        Hypothesis(
            id="hyp-symptom",
            case_id=case.case_id,
            statement=f"The application shows '{observed[:300]}' although '{case.expected.text[:300]}' is expected.",
            evidence_refs=refs,
            predicted_signal="an oracle built from the expectation fails on the reported revision",
        ),
        confidence,
    )


async def analyze_case(
    *,
    case: CaseSpec,
    observations: list[Observation],
    app_spec: AppSpec | None = None,
    openapi: dict[str, Any] | None = None,
    source_dir: Path | None = None,
    commit: str | None = None,
    caller: StructuredCaller | None = None,
    budget: BudgetLease | None = None,
    code_index: CodeIndex | None = None,
) -> tuple[AnalysisResult, TestPlan | None]:
    evidence = build_evidence(case, observations)
    warnings = list(evidence.warnings)
    conventions = await asyncio.to_thread(load_conventions, source_dir, app_spec, openapi)
    warnings.extend(conventions.warnings)
    api: OpenApiIndex | None = None
    if conventions.openapi is not None:
        try:
            api = OpenApiIndex(conventions.openapi)
        except ValueError:
            warnings.append("the OpenAPI document is not usable (no 'paths'); API planning is disabled")
    schema = parse_ddl(conventions.schema_sql) if conventions.schema_sql else None
    effective_commit = commit or (case.source.commit if case.source else None)
    source_is_dir = source_dir is not None and await asyncio.to_thread(Path(source_dir).is_dir)
    if code_index is None and source_dir is not None and source_is_dir:
        code_index = await asyncio.to_thread(CodeIndex.build, Path(source_dir), effective_commit)
        if code_index.truncated:
            warnings.append("the source snapshot exceeds the index limits; code search is partial")
    ctx = PlanContext(
        case=case,
        evidence=evidence,
        conventions=conventions,
        api=api,
        schema=schema,
        app_spec=app_spec,
        code_index=code_index,
    )
    outcome = plan_case(ctx)
    confidence = dict(outcome.confidence)
    hypotheses = list(outcome.hypotheses)
    code_refs = list(outcome.code_refs)
    detected = detect_conflicts(case, evidence)
    conflicts = assess_blocking(detected, case=case, plan=outcome.plan, evidence=evidence)

    if caller is not None and budget is None:
        warnings.append("LLM roles skipped: no budget lease was granted")
    if caller is not None and budget is not None and any(c.blocking for c in conflicts):
        warnings.append(
            "LLM roles skipped: the evidence conflicts on what the failure is; no root cause is inferred from "
            "contradictory evidence"
        )
    elif caller is not None and budget is not None:
        outcome = await _llm_disambiguate(ctx, outcome, caller, budget, warnings)
        confidence = dict(outcome.confidence)
        hypotheses = list(outcome.hypotheses)
        code_refs = list(outcome.code_refs)
        accepted = await _llm_investigate(ctx, outcome, caller, budget, warnings, len(hypotheses))
        if accepted is not None:
            hypotheses.extend(accepted.hypotheses)
            confidence.update(accepted.confidence)
            code_refs.extend(r for r in accepted.code_refs if r not in code_refs)
            warnings.extend(accepted.warnings)
        if outcome.plan is not None:
            await _llm_review(ctx, outcome.plan, caller, budget, warnings)

    plan = outcome.plan
    conflicts = assess_blocking(detected, case=case, plan=plan, evidence=evidence)  # plan may have changed
    blocking = [c for c in conflicts if c.blocking]
    if blocking and plan is not None:
        warnings.append("the test plan is withheld until the conflicting evidence is resolved (FT-06)")
        plan = None
    if plan is None and not hypotheses:
        symptom = _symptom_hypothesis(case, evidence)
        if symptom is not None:
            hypotheses.append(symptom[0])
            confidence[symptom[0].id] = symptom[1]
    open_conflicts = [c for c in conflicts if not c.resolved]
    _lower_confidence(open_conflicts, hypotheses, confidence)
    warnings.extend(_conflict_warnings(open_conflicts))
    if plan is not None:
        plan = plan.model_copy(update={"hypothesis_ids": [h.id for h in hypotheses]})
        verdict = "PLAN_READY"
    elif blocking:
        verdict = "NEEDS_INPUT"
    elif not outcome.has_environment and hypotheses:
        verdict = "HYPOTHESIS_ONLY"
    else:
        verdict = "NEEDS_INPUT"
    linked = [h.model_copy(update={"test_plan_ref": plan.plan_id}) if plan else h for h in hypotheses]
    observations_out = [
        *_conflict_evidence(case.case_id, evidence, conflicts),
        *(_confidence_observation(case.case_id, h, confidence.get(h.id, ConfidenceClass.UNCERTAIN)) for h in linked),
    ]
    result = AnalysisResult(
        case_id=case.case_id,
        observations=observations_out,
        hypotheses=linked,
        missing_inputs=[*outcome.missing, *_conflict_questions(open_conflicts)],
        code_refs=code_refs,
        proposed_plan_id=plan.plan_id if plan else None,
        verdict_hint=verdict,  # type: ignore[arg-type]
        warnings=list(dict.fromkeys([*warnings, *outcome.warnings])),
        conflicts=conflicts,
    )
    return result, plan


def _conflict_questions(conflicts: list[EvidenceConflict]) -> list[MissingInput]:
    return [
        MissingInput(
            field=f"evidence_conflict.{c.id}"[:200],
            question=c.question[:1000],
            reason=f"{c.kind} ({c.severity}) between {', '.join(sorted({s.modality for s in c.sides}))} evidence"[:500],
            blocking=c.blocking,
        )
        for c in conflicts
    ]


def _conflict_warnings(conflicts: list[EvidenceConflict]) -> list[str]:
    if not conflicts:
        return []
    out = [
        f"evidence conflict {c.id} ({c.kind}, {c.severity}{', blocking' if c.blocking else ''}): {c.summary}"
        for c in conflicts
    ]
    out.append("conflicting evidence lowers confidence; no root cause is inferred from contradictory evidence")
    return out


def _lower_confidence(
    conflicts: list[EvidenceConflict], hypotheses: list[Hypothesis], confidence: dict[str, ConfidenceClass]
) -> None:
    """Hypotheses resting on contested evidence (or any, with a strong conflict) drop to UNCERTAIN."""
    if not conflicts:
        return
    involved = {oid for c in conflicts for oid in c.observation_ids()} | {"case-observed"}
    strong = any(c.severity == "strong" for c in conflicts)
    for hyp in hypotheses:
        if strong or involved & set(hyp.evidence_refs):
            confidence[hyp.id] = ConfidenceClass.UNCERTAIN


def _conflict_evidence(case_id: str, evidence: EvidenceSet, conflicts: list[EvidenceConflict]) -> list[Observation]:
    """Evidence with contested observations tagged (and non-machine ones lowered to UNCERTAIN), the
    previous conflict records replaced by the current ones (their stored ids are kept)."""
    stored: dict[str, str] = {}
    for obs in evidence.observations:
        conflict = obs.data.get("conflict") if obs.data.get("kind") == CONFLICT_KIND else None
        if isinstance(conflict, dict) and isinstance(conflict.get("fingerprint"), str):
            stored.setdefault(conflict["fingerprint"], obs.id)
    tags: dict[str, list[str]] = {}
    lower: set[str] = set()
    for conflict in conflicts:
        if conflict.resolved:
            continue
        for side in conflict.sides:
            tags.setdefault(side.observation_id, []).append(conflict.id)
            if side.modality != "machine":
                lower.add(side.observation_id)
    out: list[Observation] = []
    for obs in evidence.observations:
        if obs.data.get("kind") == CONFLICT_KIND:
            continue
        if obs.id in tags:
            data = dict(obs.data)
            data[CONFLICT_IDS_KEY] = sorted(set(tags[obs.id]))
            update: dict[str, Any] = {"data": data}
            if obs.id in lower and obs.confidence_class is ConfidenceClass.LIKELY:
                update["confidence_class"] = ConfidenceClass.UNCERTAIN
            obs = obs.model_copy(update=update)
        out.append(obs)
    out.extend(conflict_observation(case_id, c, observation_id=stored.get(c.fingerprint)) for c in conflicts)
    return out


async def _llm_disambiguate(
    ctx: PlanContext, outcome: PlannerOutcome, caller: StructuredCaller, budget: BudgetLease, warnings: list[str]
) -> PlannerOutcome:
    ambiguous = {m.field for m in outcome.blocking} & {"trigger_operation", "observe_operation"}
    if not ambiguous or not (outcome.trigger_candidates or outcome.observe_candidates):
        return outcome
    trigger_ids = [op.operation_id for op in outcome.trigger_candidates]
    observe_ids = [op.operation_id for op in outcome.observe_candidates]
    expected = ctx.case.expected.text if ctx.case.expected else ""
    role = await run_role(
        caller,
        budget,
        role="planner",
        case_id=ctx.case.case_id,
        purpose="planner",
        prompt_version=PLANNER_PROMPT,
        context={
            "case": _case_view(ctx.case, ctx.evidence),
            "evidence": _evidence_view(ctx.evidence),
            "predicate": expected,
            "trigger_candidates": [_op_view(op) for op in outcome.trigger_candidates],
            "observe_candidates": [_op_view(op) for op in outcome.observe_candidates],
        },
        schema=planner_schema(trigger_ids, observe_ids),
    )
    warnings.extend(role.warnings)
    if role.data is None or role.result is None:
        return outcome
    trigger, observe = accept_planner_choice(role.data, trigger_ids, observe_ids)
    if trigger is None and observe is None:
        warnings.append("the LLM planner role could not resolve the ambiguity; the question stays open")
        return outcome
    overrides = Overrides(
        trigger_operation=trigger,
        observe_operation=observe,
        provenance=PlanProvenance(
            planner="llm",
            provider=role.result.provider,
            model=role.result.model,
            prompt_version=role.result.prompt_version,
        ),
    )
    rerun = plan_case(ctx, overrides)
    chosen = ", ".join(x for x in (trigger, observe) if x)
    warnings.append(f"LLM planner role selected {chosen} among documented candidates; review before approval")
    return rerun


async def _llm_investigate(
    ctx: PlanContext,
    outcome: PlannerOutcome,
    caller: StructuredCaller,
    budget: BudgetLease,
    warnings: list[str],
    start_index: int,
) -> Any:
    index = ctx.code_index
    snippets: list[dict[str, Any]] = []
    if index is not None:
        for ref in outcome.code_refs[:MAX_SNIPPETS]:
            snippet = index.snippet(ref.path, ref.line, context=30)
            if snippet is None:
                continue
            start, lines, _ = snippet
            if any(s["path"] == ref.path for s in snippets):
                continue
            snippets.append({"path": ref.path, "start_line": start, "lines": lines})
    expected = parse_predicates(ctx.case.expected.text if ctx.case.expected else "")
    fields = sorted({f.name for cmp in expected.comparisons for f in cmp.fields()})
    observed_text = ctx.case.observed.text if ctx.case.observed else ""
    markers = list(extract_markers(observed_text).error_codes) + list(extract_markers(observed_text).exceptions)
    if not snippets and not ctx.evidence.usable():
        return None
    role = await run_role(
        caller,
        budget,
        role="investigator",
        case_id=ctx.case.case_id,
        purpose="investigator",
        prompt_version=INVESTIGATOR_PROMPT,
        context={
            "case": _case_view(ctx.case, ctx.evidence),
            "evidence": _evidence_view(ctx.evidence),
            "predicate": ctx.case.expected.text if ctx.case.expected else None,
            "fields": fields,
            "markers": markers,
            "code_snippets": snippets,
        },
        schema=INVESTIGATOR_SCHEMA,
    )
    warnings.extend(role.warnings)
    if role.data is None:
        return None
    return accept_hypotheses(
        role.data,
        case_id=ctx.case.case_id,
        evidence_ids={o.id for o in ctx.evidence.usable()},
        code_index=index,
        start_index=start_index + 1,
    )


async def _llm_review(
    ctx: PlanContext, plan: TestPlan, caller: StructuredCaller, budget: BudgetLease, warnings: list[str]
) -> None:
    oracle = plan.oracle
    role = await run_role(
        caller,
        budget,
        role="reviewer",
        case_id=ctx.case.case_id,
        purpose="reviewer",
        prompt_version=REVIEWER_PROMPT,
        context={
            "case": _case_view(ctx.case, ctx.evidence),
            "plan": {
                "oracle_id": oracle.oracle_id,
                "preconditions": [c.model_dump(mode="json") for c in oracle.preconditions],
                "actions": [a.model_dump(mode="json") for a in oracle.actions],
                "expected": [c.model_dump(mode="json") for c in oracle.expected],
                "negative_control": oracle.negative_control is not None,
                "reference_failure": oracle.reference_failure.model_dump(mode="json"),
            },
        },
        schema=REVIEWER_SCHEMA,
    )
    warnings.extend(role.warnings)
    if role.data is not None:
        warnings.extend(review_warnings(role.data))
