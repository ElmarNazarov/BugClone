# SPDX-License-Identifier: Apache-2.0
"""Grading of observed outcomes against the predeclared ground truth.

Grading never changes a verdict: it only compares the product's answer with the label.
"""

from __future__ import annotations

from bugclone_bench.results import CaseResult, DiscoveryResult, FindingObs, Grade, ResultStatus, SignatureObs
from bugclone_bench.suite import BenchCase, DefectSpec, DiscoveryLabel, DiscoveryScenario, Label, SignatureTruth
from bugclone_domain.enums import ErrorCode, FindingStatus, FixVerdict, Verdict

#: Typed product refusals (Master §10.1): the product declined the target as invalid or unsupported.
REFUSAL_CODES = frozenset(
    {
        ErrorCode.VALIDATION_FAILED,
        ErrorCode.UNSUPPORTED_PROFILE,
        ErrorCode.UNSUPPORTED_CONSTRAINT,
        ErrorCode.UNSUPPORTED_MEDIA,
    }
)


def signature_matches(truth: SignatureTruth, observed: SignatureObs | None) -> tuple[bool, list[str]]:
    """Every declared field must equal the observed one; declared lists must be subsets."""
    if observed is None:
        return False, ["no observed signature"]
    problems: list[str] = []
    if truth.operation_id is not None and truth.operation_id != observed.operation_id:
        problems.append("operation_id differs")
    if truth.http_status is not None and truth.http_status != observed.http_status:
        problems.append("http_status differs")
    if truth.error_code is not None and truth.error_code != observed.error_code:
        problems.append("error_code differs")
    missing_checks = sorted(set(truth.failed_check_ids) - set(observed.failed_check_ids))
    if missing_checks:
        problems.append(f"failed checks not observed: {', '.join(missing_checks)}")
    missing_markers = sorted(set(truth.stable_markers) - set(observed.stable_markers))
    if missing_markers:
        problems.append(f"stable markers not observed: {', '.join(missing_markers)}")
    return not problems, problems


def grade_case(case: BenchCase, result: CaseResult) -> Grade:
    grade = Grade()
    if result.status == ResultStatus.BLOCKED:
        grade.notes.append("not measured: blocked")
        return grade
    verdict = result.verdict
    expected = set(case.truth.expected_verdicts)
    grade.false_verified = case.is_strict_negative and verdict == Verdict.VERIFIED_REPRODUCTION
    if verdict is None:
        # Errors and timeouts never produced an answer: wrong for positives, harmless for negatives.
        grade.verdict_correct = False if case.is_positive else None
        grade.notes.append(f"no verdict ({result.status.value})")
    else:
        grade.verdict_correct = verdict in expected
    if case.is_positive and verdict == Verdict.VERIFIED_REPRODUCTION:
        if case.truth.signature is not None:
            ok, problems = signature_matches(case.truth.signature, result.signature)
            grade.signature_match = ok
            grade.notes.extend(problems)
        if case.truth.minimal_rows is not None:
            final = result.dataset.final_rows
            grade.minimal_rows_ok = final is not None and case.truth.minimal_rows.contains(final)
            if final is None:
                grade.notes.append("final dataset size not reported")
    if result.fix.attempted and case.truth.fix_verdict is not None:
        grade.fix_ok = result.fix.fix_verdict == case.truth.fix_verdict
    if grade.false_verified:
        grade.notes.append(f"FALSE VERIFIED on a {case.label.value} case")
    if case.label == Label.FLAKY and verdict == Verdict.VERIFIED_REPRODUCTION:
        grade.notes.append("flaky case verified")
    return grade


def fix_success(observed: FixVerdict | None, expected: FixVerdict | None) -> bool | None:
    if observed is None or expected is None:
        return None
    return observed == expected


# ------------------------------------------------------------------------------ discovery
def match_defect(finding_invariant: str | None, defects: list[DefectSpec]) -> str | None:
    """Map a finding to a planted defect through its invariant id (version suffixes are kept as
    declared; ``allocation-lte-order-v1`` matches only that id)."""
    if finding_invariant is None:
        return None
    for defect in defects:
        if finding_invariant in defect.invariant_ids:
            return defect.id
    return None


def expects_refusal(scenario: DiscoveryScenario) -> bool:
    """The ground truth says the correct answer is a refusal: an infra scenario expecting INFRA_ERROR."""
    return scenario.label == DiscoveryLabel.INFRA and FindingStatus.INFRA_ERROR in scenario.truth.expected_statuses


def settle_refusal(scenario: DiscoveryScenario, result: DiscoveryResult) -> DiscoveryResult:
    """Score a typed product refusal as the answer of a scenario whose truth expects it.

    Only an ERROR carrying a typed refusal code (recorded by the backend from the product's own typed
    error) on an infra scenario that expects INFRA_ERROR becomes COMPLETED; the refusal reason stays
    visible. Everything else (untyped errors, crashes, timeouts, 5xx, refusals on any other scenario,
    or a refusal that came with a verified finding) is returned unchanged. A refusal never confirms a
    planted defect: infra scenarios plant none and grading still reads only verified findings.
    """
    if result.status != ResultStatus.ERROR or result.refusal_code not in REFUSAL_CODES:
        return result
    if not expects_refusal(scenario):
        return result
    if any(f.status == FindingStatus.VERIFIED_DEFECT for f in result.findings):
        return result
    return result.model_copy(
        update={
            "status": ResultStatus.COMPLETED,
            "refusal": result.error or str(result.refusal_code),
            "error": None,
        }
    )


def grade_scenario(result: DiscoveryResult, planted: list[DefectSpec], *, positive: bool) -> DiscoveryResult:
    """Fill confirmed defects, unmatched verified findings and strict false positives."""
    confirmed: set[str] = set()
    unmatched = 0
    false_positives = 0
    graded: list[FindingObs] = []
    for finding in result.findings:
        defect = match_defect(finding.invariant_id, planted) if positive else None
        graded.append(finding.model_copy(update={"matched_defect": defect}))
        if finding.status != FindingStatus.VERIFIED_DEFECT:
            continue
        if not positive:
            false_positives += 1
        elif defect is None:
            unmatched += 1
        else:
            confirmed.add(defect)
    return result.model_copy(
        update={
            "findings": graded,
            "confirmed_defects": sorted(confirmed & set(result.planted_defects)),
            "unmatched_verified": unmatched,
            "strict_false_positives": false_positives,
        }
    )
