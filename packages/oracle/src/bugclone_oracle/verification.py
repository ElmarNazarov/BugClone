# SPDX-License-Identifier: Apache-2.0
"""Verification gate and fix verdict (Master §7.1, §7.6, §7.7; FR-25, FR-26, NFR-20, NFR-22, TH-17).

``aggregate_verification`` rules:

* Only *strict* matches count: ``MATCHED_FAILURE`` with passing preconditions, no infrastructure
  failure and an observed signature. TIMEOUT / INFRA_ERROR / CANCELLED / POLICY_DENIED never match.
* Replays must be independent: duplicate ``(run_id, run_index)`` pairs and negative-control results
  passed as replays are ignored (and reported).
* ``VERIFIED_REPRODUCTION`` requires at least ``required`` replays (raised to 3 when lower), *all* strict
  matches with one signature, one candidate and one reference signature id, a negative control that
  ``PASS``-ed, and a baseline reference (``has_reference`` and a reference id on every result).
* Without a reference, or for an explicitly symptom-only oracle, the maximum is
  ``SYMPTOM_REPRODUCED`` (FR-22); a failed negative control demotes it to ``CANDIDATE``.
* Partial agreement (e.g. 2/3): ``FLAKY`` when some replay disagreed (PASS / DIFFERENT_FAILURE or
  inconsistent signatures), ``CANDIDATE`` when the others only failed to complete (timeout, infra,
  inconclusive).
* No match: ``NO_REPRODUCTION`` when every replay was evaluable (PASS / DIFFERENT_FAILURE),
  ``INCONCLUSIVE`` otherwise, ``NOT_EVALUATED`` when every replay ended in an infrastructure outcome.
"""

from __future__ import annotations

from typing import Final, Literal

from bugclone_domain.enums import FixVerdict, OracleOutcome, Verdict
from bugclone_domain.models.oracle import OracleResult, VerificationSummary
from bugclone_oracle.evaluator import INFRA_OUTCOMES

MIN_REQUIRED_REPLAYS: Final = 3
ControlStatus = Literal["PASS", "FAIL", "NOT_RUN"]


def is_strict_match(result: OracleResult) -> bool:
    """A result that may count towards verification."""
    return bool(
        result.outcome == OracleOutcome.MATCHED_FAILURE
        and result.preconditions_pass
        and result.infrastructure_ok
        and result.observed_signature is not None
        and not result.is_negative_control
    )


def _is_clean_pass(result: OracleResult) -> bool:
    return bool(result.outcome == OracleOutcome.PASS and result.preconditions_pass and result.infrastructure_ok)


def negative_control_status(control: OracleResult | None) -> tuple[ControlStatus, str | None]:
    """``PASS`` only for a clean PASS; infra outcomes mean the control did not run to completion."""
    if control is None:
        return "NOT_RUN", "negative control was not run"
    if control.outcome in INFRA_OUTCOMES:
        return "NOT_RUN", f"negative control did not complete ({control.outcome.value})"
    if _is_clean_pass(control):
        return "PASS", None
    return "FAIL", f"negative control did not pass ({control.outcome.value})"


def aggregate_verification(
    results: list[OracleResult],
    negative_control: OracleResult | None,
    *,
    required: int = 3,
    has_reference: bool = True,
    symptom_only: bool = False,
) -> VerificationSummary:
    """Aggregate independent replay results and the negative control into a verdict (FR-25)."""
    reasons: list[str] = []
    if required < MIN_REQUIRED_REPLAYS:
        reasons.append(f"required replays raised from {required} to the minimum of {MIN_REQUIRED_REPLAYS} (FR-25)")
        required = MIN_REQUIRED_REPLAYS
    replays: list[OracleResult] = []
    seen: set[tuple[str, int]] = set()
    for result in results:
        if result.is_negative_control:
            reasons.append("a negative-control result was passed as a replay and was ignored")
            continue
        key = (result.run_id, result.run_index)
        if key in seen:
            reasons.append(f"duplicate replay run_index {result.run_index} ignored (attempts must be independent)")
            continue
        seen.add(key)
        replays.append(result)

    control, control_reason = negative_control_status(negative_control)
    if control_reason is not None:
        reasons.append(control_reason)
    strict = [r for r in replays if is_strict_match(r)]
    total, matched = len(replays), len(strict)

    def summary(verdict: Verdict) -> VerificationSummary:
        return VerificationSummary(
            matched_replays=matched,
            total_replays=total,
            negative_control=control,
            outcomes=[r.outcome for r in replays],
            verdict=verdict,
            reasons=reasons,
            match_rate=(matched / total) if total else None,
        )

    if total == 0:
        reasons.append("no replay results")
        return summary(Verdict.NOT_EVALUATED)
    for r in replays:
        if r.outcome == OracleOutcome.MATCHED_FAILURE and not is_strict_match(r):
            reasons.append(
                f"replay {r.run_index}: MATCHED_FAILURE without passing preconditions, infrastructure "
                "or signature is not counted"
            )
    if all(r.outcome in INFRA_OUTCOMES for r in replays):
        reasons.append("every replay ended in an infrastructure, timeout, cancellation or policy outcome")
        return summary(Verdict.NOT_EVALUATED)

    if matched == 0:
        different = sum(1 for r in replays if r.outcome == OracleOutcome.DIFFERENT_FAILURE)
        if different:
            reasons.append(f"{different} replay(s) showed a different failure")
        if all(r.outcome in (OracleOutcome.PASS, OracleOutcome.DIFFERENT_FAILURE) for r in replays):
            reasons.append("the reported failure was not reproduced in the evaluated scenarios")
            return summary(Verdict.NO_REPRODUCTION)
        reasons.append("replays were inconclusive or did not complete")
        return summary(Verdict.INCONCLUSIVE)

    signature_ids = {r.observed_signature.signature_id() for r in strict if r.observed_signature is not None}
    candidates = {r.candidate_hash for r in strict}
    references = {r.reference_signature_id for r in strict}
    inconsistent = False
    if len(signature_ids) > 1:
        reasons.append("matched replays produced different failure signatures")
        inconsistent = True
    if len(candidates) > 1:
        reasons.append("matched replays used different candidates")
        inconsistent = True
    if len(references) > 1:
        reasons.append("matched replays were compared with different reference signatures")
        inconsistent = True
    non_matching = [r for r in replays if not is_strict_match(r)]
    if non_matching or inconsistent:
        reasons.append(f"{matched}/{total} replays matched")
        disagreeing = [r for r in non_matching if r.outcome in (OracleOutcome.PASS, OracleOutcome.DIFFERENT_FAILURE)]
        if disagreeing or len(signature_ids) > 1:
            reasons.append("the failure signature was not consistent across replays")
            return summary(Verdict.FLAKY)
        reasons.append("non-matching replays did not complete or were inconclusive")
        return summary(Verdict.CANDIDATE)

    if matched < required:
        reasons.append(f"only {matched} independent matching replays; {required} required")
        return summary(Verdict.CANDIDATE)
    if control == "FAIL":
        return summary(Verdict.CANDIDATE)
    if not has_reference or None in references:
        reasons.append("no baseline reference signature: only the symptom is confirmed (FR-22)")
        return summary(Verdict.SYMPTOM_REPRODUCED)
    if symptom_only:
        reasons.append("the oracle checks a symptom only (explicit human decision)")
        return summary(Verdict.SYMPTOM_REPRODUCED)
    if control != "PASS":
        return summary(Verdict.CANDIDATE)
    reasons.append(
        f"{matched}/{total} independent replays matched the reference signature and the negative control passed"
    )
    return summary(Verdict.VERIFIED_REPRODUCTION)


def explain_fix_verdict(
    on_patch: list[OracleResult], patch_control: OracleResult | None, baseline_still_fails: bool | None
) -> tuple[FixVerdict, list[str]]:
    """:func:`fix_verdict` with the reasons behind it."""
    if not on_patch:
        return FixVerdict.NOT_TESTED, ["the failing bundle was not run on the patch"]
    reasons: list[str] = []
    definite = [r for r in on_patch if r.outcome in (OracleOutcome.MATCHED_FAILURE, OracleOutcome.DIFFERENT_FAILURE)]
    if definite:
        reasons.append(
            f"{len(definite)} run(s) on the patch still fail ({', '.join(r.outcome.value for r in definite)})"
        )
    if patch_control is not None and patch_control.outcome in (
        OracleOutcome.MATCHED_FAILURE,
        OracleOutcome.DIFFERENT_FAILURE,
    ):
        reasons.append(f"negative control fails on the patch ({patch_control.outcome.value})")
    if reasons:
        return FixVerdict.REGRESSION_FOUND, reasons
    if not all(_is_clean_pass(r) for r in on_patch):
        reasons.append("not every run on the patch completed with a clean PASS")
    if patch_control is None or not _is_clean_pass(patch_control):
        reasons.append("negative control did not pass on the patch")
    if baseline_still_fails is None:
        reasons.append("the baseline was not re-checked; the change cannot be attributed to the patch")
    elif not baseline_still_fails:
        reasons.append("the baseline no longer fails; the change cannot be attributed to the patch")
    if reasons:
        return FixVerdict.INCONCLUSIVE, reasons
    return FixVerdict.VERIFIED_ON_PATCH, [
        f"{len(on_patch)} run(s) pass on the patch, the negative control passes and the baseline still fails"
    ]


def fix_verdict(
    on_patch: list[OracleResult], patch_control: OracleResult | None, baseline_still_fails: bool | None
) -> FixVerdict:
    """Fix verdict of a separate comparative run on a patch (Master §7.7, T-18, FT-12).

    ``VERIFIED_ON_PATCH`` only when every run of the original failing bundle PASSes on the patch, the
    negative control PASSes on the patch and the baseline revision still fails. Any remaining or new
    failure (on the bundle or the control) is ``REGRESSION_FOUND``; incomplete evidence is
    ``INCONCLUSIVE``; no run at all is ``NOT_TESTED``.
    """
    return explain_fix_verdict(on_patch, patch_control, baseline_still_fails)[0]
