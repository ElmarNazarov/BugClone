# SPDX-License-Identifier: Apache-2.0
"""FT-06: UI screenshot/video with conflicting log/HTTP evidence -> evidence conflict flagged, no invented
root cause, expected/actual diff available. All evidence is synthetic."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest

from bugclone_analysis import (
    MOCK_RULES,
    analyze_case,
    build_evidence,
    conflict_resolution,
    detect_conflicts,
    evidence_conflicts,
    expected_actual_diff,
    hypothesis_confidence,
)
from bugclone_domain.enums import ConfidenceClass, FactKind
from bugclone_domain.models.common import Locator
from bugclone_domain.models.evidence import AnalysisResult, Observation
from bugclone_domain.models.evidence import EvidenceConflict as DomainEvidenceConflict
from bugclone_llm import MockProvider

CASE_ID = "case-demo"


def ocr(text: str, *, artifact: str = "art-shot", bbox: tuple[float, float, float, float] = (0.05, 0.1, 0.7, 0.2),
        obs_id: str = "obs-ocr-1", **data: Any) -> Observation:  # fmt: skip
    return Observation(
        id=obs_id,
        case_id=CASE_ID,
        source_artifact_id=artifact,
        locator=Locator(artifact_id=artifact, kind="bbox", bbox=bbox),
        fact_kind=FactKind.OBSERVED,
        text_sanitized=text,
        confidence_class=ConfidenceClass.LIKELY,
        extractor="tesseract 5.5.0",
        data={"type": "ocr_text", "ocr_confidence": 0.93, **data},
    )


def log_record(text: str, *, line: int = 12, obs_id: str = "obs-log-12", **data: Any) -> Observation:
    return Observation(
        id=obs_id,
        case_id=CASE_ID,
        source_artifact_id="art-log",
        locator=Locator(artifact_id="art-log", kind="line", line=line),
        fact_kind=FactKind.OBSERVED,
        text_sanitized=text,
        confidence_class=ConfidenceClass.CONFIRMED,
        extractor="bugclone_media.log",
        data={"type": "log_record", "level": "ERROR", **data},
    )


def har_summary(requests: int, failed: int) -> Observation:
    return Observation(
        id="obs-har-summary",
        case_id=CASE_ID,
        source_artifact_id="art-har",
        locator=Locator(artifact_id="art-har", kind="jsonpath", jsonpath="$.log.entries"),
        fact_kind=FactKind.OBSERVED,
        text_sanitized=f"HAR with {requests} requests, {failed} failed",
        confidence_class=ConfidenceClass.CONFIRMED,
        extractor="bugclone_media.har",
        data={"type": "summary", "requests": requests, "failed": failed, "truncated": False},
    )


def har_request(status: int, index: int = 3) -> Observation:
    return Observation(
        id=f"obs-har-{index}",
        case_id=CASE_ID,
        source_artifact_id="art-har",
        locator=Locator(artifact_id="art-har", kind="jsonpath", jsonpath=f"$.log.entries[{index}]"),
        fact_kind=FactKind.OBSERVED,
        text_sanitized=f"GET /invoices/7/total -> {status}",
        confidence_class=ConfidenceClass.CONFIRMED,
        extractor="bugclone_media.har",
        data={"type": "http_request", "method": "GET", "url_pattern": "/invoices/{id}/total", "status": status,
              "failed": True, "slow": False, "duration_ms": 12.0, "error_fields": {}},
    )  # fmt: skip


def _overshipment(make_case: Any) -> Any:
    return make_case(
        "Order 42 shipped more than ordered",
        expected="shipped <= ordered",
        observed="the order page shows more shipped than ordered",
    )


def _invoice(make_case: Any) -> Any:
    return make_case(
        "Invoice total fails with HTTP 500",
        expected="GET /invoices/{id}/total returns 200",
        observed="GET /invoices/7/total returned 500 TOTAL_OVERFLOW when a line has NULL discount",
    )


def _blocking(result: AnalysisResult) -> list[str]:
    return [m.field for m in result.missing_inputs if m.blocking]


@pytest.mark.req("FT-06", "FP-09", "FR-09", "T-03")
async def test_screenshot_value_conflicting_with_log_blocks_the_plan(
    make_case: Any, order_app: Any, order_source: Any, demo_openapi: Any
) -> None:
    case = _overshipment(make_case)
    shot = ocr("Order 42: Shipped 18 / Ordered 15")
    log = log_record("shipment audit order 42 ledger: shipped=15 ordered=15")
    baseline, baseline_plan = await analyze_case(
        case=case, observations=[shot], app_spec=order_app, openapi=demo_openapi["order"], source_dir=order_source
    )
    assert baseline.verdict_hint == "PLAN_READY" and baseline_plan is not None and evidence_conflicts(baseline) == []

    result, plan = await analyze_case(
        case=case, observations=[shot, log], app_spec=order_app, openapi=demo_openapi["order"], source_dir=order_source
    )
    assert plan is None and result.proposed_plan_id is None
    assert result.verdict_hint == "NEEDS_INPUT"
    (conflict,) = evidence_conflicts(result)
    assert conflict.kind == "value_mismatch" and conflict.subject == "field:shipped"
    assert conflict.severity == "strong" and conflict.blocking and not conflict.resolved
    visual, machine = conflict.sides
    assert (visual.modality, visual.source_artifact_id, visual.locator) == ("visual", "art-shot", shot.locator)
    assert (machine.modality, machine.source_artifact_id, machine.locator) == ("machine", "art-log", log.locator)
    assert visual.values == [18.0] and machine.values == [15.0]
    assert _blocking(result) == [f"evidence_conflict.{conflict.id}"]
    question = next(m.question for m in result.missing_inputs if m.blocking)
    assert "art-shot" in question and "art-log line 12" in question and "shipped = 18" in question
    # The expected/actual diff: the screenshot violates the expectation, the log does not.
    sides = {s.modality: s for s in conflict.diff.sides}
    assert conflict.diff.expected == "shipped <= ordered" and conflict.diff.comparisons == ["shipped <= ordered"]
    assert sides["visual"].values == {"ordered": [15.0], "shipped": [18.0]}
    assert sides["visual"].checks[0].outcome == "violated" and sides["visual"].checks[0].detail == "18 <= 15 is false"
    assert sides["machine"].checks[0].outcome == "holds"
    assert any(d.field == "shipped" and d.delta == -3.0 for d in conflict.diff.differences)
    # No invented root cause: the conflict adds no hypothesis; the deterministic ones drop to UNCERTAIN.
    assert [h.statement for h in result.hypotheses] == [h.statement for h in baseline.hypotheses]
    assert all("log" not in h.statement.lower() for h in result.hypotheses)
    assert set(hypothesis_confidence(result).values()) == {ConfidenceClass.UNCERTAIN}
    contested = next(o for o in result.observations if o.id == shot.id)
    assert contested.confidence_class is ConfidenceClass.UNCERTAIN and contested.data["conflict_ids"] == [conflict.id]
    machine_obs = next(o for o in result.observations if o.id == log.id)
    assert machine_obs.confidence_class is ConfidenceClass.CONFIRMED and machine_obs.data["conflict_ids"] == [
        conflict.id
    ]
    record = next(o for o in result.observations if o.fact_kind is FactKind.CONFLICT)
    assert record.id == conflict.id and record.locator is None and "blocking" in record.text_sanitized
    assert any("withheld" in w for w in result.warnings)
    assert any("no root cause is inferred" in w for w in result.warnings)


@pytest.mark.req("FT-06", "FR-09")
async def test_reported_status_not_in_the_capture_blocks_the_status_plan(
    make_case: Any, api_app: Any, api_source: Any, demo_openapi: Any
) -> None:
    case = _invoice(make_case)
    shot = ocr("HTTP 500 Internal Server Error", obs_id="obs-ocr-500")
    result, plan = await analyze_case(
        case=case,
        observations=[shot, har_summary(requests=4, failed=0)],
        app_spec=api_app,
        openapi=demo_openapi["api"],
        source_dir=api_source,
    )
    assert plan is None and result.verdict_hint == "NEEDS_INPUT"
    conflicts = evidence_conflicts(result)
    assert [c.kind for c in conflicts] == ["failure_not_captured"]
    (conflict,) = conflicts
    assert conflict.subject == "http_status" and conflict.blocking and conflict.severity == "strong"
    modalities = [s.modality for s in conflict.sides]
    assert modalities.count("machine") == 1 and "visual" in modalities and "reported" in modalities
    har = next(s for s in conflict.sides if s.modality == "machine")
    assert har.locator is not None and har.locator.jsonpath == "$.log.entries" and har.claim == "4 requests, 0 failed"
    assert "records 4 requests and none failed" in conflict.summary


@pytest.mark.req("FT-06", "T-12")
async def test_screenshot_status_differs_from_the_failing_request(make_case: Any) -> None:
    case = make_case("Order page shows a server error", expected=None, observed="the page shows HTTP 500")
    result, plan = await analyze_case(
        case=case, observations=[ocr("Error 500 - Internal Server Error"), har_request(404)]
    )
    (conflict,) = evidence_conflicts(result)
    assert conflict.kind == "status_mismatch" and conflict.blocking
    machine = next(s for s in conflict.sides if s.modality == "machine")
    assert machine.statuses == [404] and machine.locator is not None
    assert machine.locator.jsonpath == "$.log.entries[3]"
    assert plan is None and result.verdict_hint == "NEEDS_INPUT", "not HYPOTHESIS_ONLY while evidence conflicts"


@pytest.mark.req("FT-06", "FR-08")
async def test_corroborated_evidence_is_not_a_conflict(
    make_case: Any, api_app: Any, api_source: Any, demo_openapi: Any
) -> None:
    case = _invoice(make_case)
    result, plan = await analyze_case(
        case=case,
        observations=[ocr("HTTP 500 Internal Server Error"), har_request(500), har_summary(4, 1)],
        app_spec=api_app,
        openapi=demo_openapi["api"],
        source_dir=api_source,
    )
    assert plan is not None and result.verdict_hint == "PLAN_READY"
    assert evidence_conflicts(result) == [] and not any("conflict" in m.field for m in result.missing_inputs)


@pytest.mark.req("FT-06", "FR-09")
async def test_weak_conflict_is_flagged_without_blocking(
    make_case: Any, api_app: Any, api_source: Any, demo_openapi: Any
) -> None:
    case = _invoice(make_case)
    quiet_log = Observation(
        id="obs-log-summary",
        case_id=CASE_ID,
        source_artifact_id="art-log",
        locator=Locator(artifact_id="art-log", kind="whole"),
        fact_kind=FactKind.OBSERVED,
        text_sanitized="log with 40 records: INFO 38, WARN 2",
        confidence_class=ConfidenceClass.CONFIRMED,
        extractor="bugclone_media.log",
        data={"type": "summary", "records": 40, "levels": {"INFO": 38, "WARN": 2}, "truncated": False},
    )
    result, plan = await analyze_case(
        case=case,
        observations=[ocr("HTTP 500 Internal Server Error"), quiet_log],
        app_spec=api_app,
        openapi=demo_openapi["api"],
        source_dir=api_source,
    )
    assert plan is not None and result.verdict_hint == "PLAN_READY"
    (conflict,) = evidence_conflicts(result)
    assert conflict.kind == "no_error_logged" and conflict.severity == "weak" and not conflict.blocking
    (question,) = [m for m in result.missing_inputs if m.field.startswith("evidence_conflict.")]
    assert question.blocking is False
    assert any(conflict.id in w for w in result.warnings)


@pytest.mark.req("FT-06", "FR-08")
def test_other_entities_and_other_fields_are_not_compared(make_case: Any) -> None:
    case = _overshipment(make_case)
    evidence = build_evidence(
        case,
        [
            ocr("Order 42: Shipped 18 / Ordered 15"),
            log_record("audit order 7: shipped=3 ordered=3", obs_id="obs-other-order"),
            log_record("warehouse picked=15 for order 42", obs_id="obs-other-field", line=13),
        ],
    )
    assert detect_conflicts(case, evidence) == []
    diff = expected_actual_diff(case, evidence)
    visual = next(s for s in diff.sides if s.modality == "visual")
    assert visual.values == {"ordered": [15.0], "shipped": [18.0]} and visual.checks[0].outcome == "violated"
    assert all(s.modality != "machine" for s in diff.sides), "order 7 is another entity"


@pytest.mark.req("FT-06", "FP-09", "FR-09")
async def test_a_human_resolution_unblocks_planning(
    make_case: Any, order_app: Any, order_source: Any, demo_openapi: Any
) -> None:
    case = _overshipment(make_case)
    evidence = [ocr("Order 42: Shipped 18 / Ordered 15"), log_record("ledger order 42: shipped=15 ordered=15")]
    first, _ = await analyze_case(
        case=case, observations=evidence, app_spec=order_app, openapi=demo_openapi["order"], source_dir=order_source
    )
    (conflict,) = evidence_conflicts(first)
    decision = conflict_resolution(
        case_id=CASE_ID,
        conflict=conflict,
        trusted="both",
        author="user:qa",
        note="the UI renders a value the ledger never stored",
        resolution_id="obs-resolution-1",
    )
    assert decision.fact_kind is FactKind.REPORTED and decision.data["fingerprint"] == conflict.fingerprint
    result, plan = await analyze_case(
        case=case,
        observations=[*evidence, decision],
        app_spec=order_app,
        openapi=demo_openapi["order"],
        source_dir=order_source,
    )
    assert plan is not None and result.verdict_hint == "PLAN_READY"
    (resolved,) = evidence_conflicts(result)
    assert resolved.resolved and not resolved.blocking and resolved.resolution is not None
    assert (resolved.resolution.trusted, resolved.resolution.author) == ("both", "user:qa")
    assert resolved.resolution.observation_id == "obs-resolution-1" and resolved.resolution.conflict_id == conflict.id
    assert resolved.confidence_impact == "none"
    assert not any(m.field.startswith("evidence_conflict.") for m in result.missing_inputs)
    with pytest.raises(ValueError):
        conflict_resolution(
            case_id=CASE_ID,
            conflict=conflict,
            trusted="llm",
            author="u",
            resolution_id="x",  # type: ignore[arg-type]
        )


@pytest.mark.req("FT-06", "FP-09", "FR-08")
async def test_manual_ocr_correction_supersedes_the_misread_line(
    make_case: Any, order_app: Any, order_source: Any, demo_openapi: Any
) -> None:
    case = _overshipment(make_case)
    misread = ocr("Order 42: Shipped 18 / Ordered 15", obs_id="obs-auto")
    log = log_record("ledger order 42: shipped=15 ordered=15")
    corrected = ocr(
        "Order 42: Shipped 15 / Ordered 15",
        obs_id="obs-reviewed",
        bbox=(0.05, 0.1, 0.69, 0.2),
        review_status="corrected",
        ocr_bbox=[0.05, 0.1, 0.7, 0.2],
        reviews=[{"action": "replace_text", "author": "user:qa", "reason": "8 misread as 5"}],
    )
    evidence = build_evidence(case, [misread, log, corrected])
    assert "obs-auto" in evidence.excluded_ids and any("superseded" in w for w in evidence.warnings)
    assert detect_conflicts(case, evidence) == []
    rejected = ocr("Order 42: Shipped 18 / Ordered 15", obs_id="obs-rejected", review_status="rejected")
    evidence = build_evidence(case, [misread.model_copy(update={"id": "obs-auto-2"}), log, rejected])
    assert {"obs-rejected", "obs-auto-2"} <= evidence.excluded_ids
    result, plan = await analyze_case(
        case=case,
        observations=[misread, log, corrected],
        app_spec=order_app,
        openapi=demo_openapi["order"],
        source_dir=order_source,
    )
    assert plan is not None and evidence_conflicts(result) == []


@pytest.mark.req("FT-06", "FR-08")
async def test_reanalysis_of_stored_evidence_keeps_one_conflict_record(make_case: Any) -> None:
    case = _overshipment(make_case)
    first, _ = await analyze_case(
        case=case,
        observations=[ocr("Order 42: Shipped 18 / Ordered 15"), log_record("order 42: shipped=15 ordered=15")],
    )
    (conflict,) = evidence_conflicts(first)
    # The API stores every observation under a new id (append-only rows) and feeds them back.
    stored = [o.model_copy(update={"id": str(uuid.uuid4())}) for o in first.observations]
    second, _ = await analyze_case(case=case, observations=stored)
    records = [o for o in second.observations if o.fact_kind is FactKind.CONFLICT]
    assert len(records) == 1
    stored_record = next(o for o in stored if o.fact_kind is FactKind.CONFLICT)
    assert records[0].id == stored_record.id, "the stored record is updated, not duplicated"
    (again,) = evidence_conflicts(second)
    assert again.fingerprint == conflict.fingerprint and again.blocking
    assert {s.observation_id for s in again.sides} <= {o.id for o in stored}


@pytest.mark.req("FT-06", "FR-05", "TH-17")
async def test_llm_roles_are_skipped_while_evidence_conflicts(
    make_case: Any, order_app: Any, order_source: Any, demo_openapi: Any, mock_caller: Any, lease: Any
) -> None:
    provider = MockProvider(rules=list(MOCK_RULES))
    case = _overshipment(make_case)
    evidence = [ocr("Order 42: Shipped 18 / Ordered 15"), log_record("order 42 ledger: shipped=15 ordered=15")]
    common: dict[str, Any] = {"app_spec": order_app, "openapi": demo_openapi["order"], "source_dir": order_source}
    deterministic, _ = await analyze_case(case=case, observations=evidence, **common)
    result, plan = await analyze_case(
        case=case, observations=evidence, caller=mock_caller(provider=provider), budget=lease(), **common
    )
    assert plan is None and provider.calls == []
    assert any("LLM roles skipped: the evidence conflicts" in w for w in result.warnings)
    assert [h.id for h in result.hypotheses] == [h.id for h in deterministic.hypotheses]


@pytest.mark.req("FT-06", "FP-09")
def test_diff_links_visual_laboratory_differences(make_case: Any) -> None:
    case = _overshipment(make_case)
    difference = Observation(
        id="obs-diff",
        case_id=CASE_ID,
        source_artifact_id="art-shot",
        locator=Locator(artifact_id="art-shot", kind="bbox", bbox=(0.28, 0.1, 0.35, 0.2)),
        fact_kind=FactKind.OBSERVED,
        text_sanitized="actual differs from the reference in 1 region(s), ratio 0.0066",
        confidence_class=ConfidenceClass.CONFIRMED,
        extractor="bugclone_media.compare_images",
        data={
            "type": "visual_difference",
            "expected_artifact_id": "art-ref",
            "diff_ratio": 0.0066,
            "text_differences": [{"kind": "changed", "expected": "Shipped 15", "actual": "Shipped 18"}],
        },
    )
    diff = expected_actual_diff(case, build_evidence(case, [difference, ocr("Order 42: Shipped 18 / Ordered 15")]))
    (ref,) = diff.visual_differences
    assert (ref.source_artifact_id, ref.expected_artifact_id, ref.diff_ratio) == ("art-shot", "art-ref", 0.0066)
    assert ref.text_differences[0]["actual"] == "Shipped 18"
    assert [s.modality for s in diff.sides] == ["visual"], "a pixel difference is not a value claim"


@pytest.mark.req("FT-06", "FR-09")
async def test_conflicts_are_typed_on_the_result_and_still_recorded_as_observations(
    make_case: Any, order_app: Any, order_source: Any, demo_openapi: Any
) -> None:
    case = _overshipment(make_case)
    evidence = [ocr("Order 42: Shipped 18 / Ordered 15"), log_record("ledger order 42: shipped=15 ordered=15")]
    result, _ = await analyze_case(
        case=case, observations=evidence, app_spec=order_app, openapi=demo_openapi["order"], source_dir=order_source
    )
    (typed,) = result.conflicts
    assert isinstance(typed, DomainEvidenceConflict) and typed.blocking and not typed.resolved
    assert typed.confidence_impact == "all_hypotheses"
    recorded = [o for o in result.observations if o.fact_kind is FactKind.CONFLICT]
    assert [o.data["conflict"]["fingerprint"] for o in recorded] == [typed.fingerprint], "older readers"
    assert result.model_dump(mode="json")["conflicts"][0]["id"] == typed.id

    # A result written before contracts 0.11 (no typed field) is decoded from its observations.
    legacy = result.model_copy(update={"conflicts": []})
    assert "conflicts" not in legacy.model_dump(mode="json")
    (decoded,) = evidence_conflicts(legacy)
    assert decoded.fingerprint == typed.fingerprint and decoded.blocking

    stamp = datetime(2026, 12, 1, 9, 30, tzinfo=UTC)
    decision = conflict_resolution(
        case_id=CASE_ID, conflict=typed, trusted="machine", author="user:qa", resolution_id="r-1", created_at=stamp
    )
    again, _ = await analyze_case(
        case=case,
        observations=[*evidence, decision],
        app_spec=order_app,
        openapi=demo_openapi["order"],
        source_dir=order_source,
    )
    (resolved,) = again.conflicts
    assert resolved.resolved and resolved.resolution is not None and resolved.resolution.created_at == stamp
