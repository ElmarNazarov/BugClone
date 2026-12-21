# SPDX-License-Identifier: Apache-2.0
"""Exit-code semantics (Master spec §10.2, discovery gate §21.8).

| code | meaning |
|---:|---|
| 0  | operation successful (status/report read, verified fix, or the outcome chosen with ``--expect``) |
| 10 | replay/run matched the expected failure: defect reproduced (verified) |
| 11 | test passed where the failure was expected (no reproduction) |
| 12 | different failure, unknown, flaky, candidate-only or inconclusive |
| 13 | infrastructure or configuration problem (API down, missing component, bad input, not found) |
| 14 | denial: policy, permission, missing approval or an integrity failure |
| 15 | timeout, cancellation or exhausted budget |
"""

from __future__ import annotations

import enum

from bugclone_domain.enums import CampaignStatus, ExitCode, FixVerdict, RunKind, RunStatus, Verdict
from bugclone_domain.errors import (
    ApprovalRequiredError,
    BackendUnavailableError,
    BudgetExhaustedError,
    ForbiddenError,
    IntegrityError,
    PolicyDeniedError,
    UnauthenticatedError,
)
from bugclone_domain.models.api import CampaignOut, RunOut
from bugclone_sdk.errors import (
    ApprovalInvalid,
    ApprovalRequired,
    ConnectionFailed,
    Forbidden,
    InvalidResponse,
    NotFound,
    Unauthenticated,
    WaitTimeout,
)


class Expect(enum.StrEnum):
    """Outcome a CI job treats as success (``--expect``); the structured result is unchanged."""

    DEFECT = "defect"
    FIX = "fix"


_DENIED = (
    ApprovalRequiredError,
    ApprovalInvalid,
    ForbiddenError,
    PolicyDeniedError,
    UnauthenticatedError,
    IntegrityError,
)


def exit_code_for_error(exc: BaseException) -> ExitCode:
    if isinstance(exc, _DENIED):
        return ExitCode.DENIED
    if isinstance(exc, (TimeoutError, BudgetExhaustedError, KeyboardInterrupt)):
        return ExitCode.TIMEOUT_OR_CANCELLED
    return ExitCode.INFRA_OR_CONFIG


def remediation_for_error(exc: BaseException) -> str | None:
    if isinstance(exc, ApprovalRequired):
        target = exc.approval_id or "<approval-id>"
        return f"a human must review it: bugclone approval review {target}"
    if isinstance(exc, ApprovalInvalid):
        return "the approval expired or its scope changed; request a new approval and review it again"
    if isinstance(exc, Unauthenticated):
        return "set BUGCLONE_TOKEN, pass --token, or run `bugclone init` to create {BUGCLONE_HOME}/token"
    if isinstance(exc, Forbidden):
        return "your token lacks the required project role or scope"
    if isinstance(exc, ConnectionFailed):
        return "is the API running? start it with `bugclone up` or check --api-url / BUGCLONE_API_URL"
    if isinstance(exc, BackendUnavailableError):
        return "a backend component is unavailable; run `bugclone status` and `bugclone doctor`"
    if isinstance(exc, NotFound):
        return "check the identifier; resources of other projects are reported as not found"
    if isinstance(exc, InvalidResponse):
        return "CLI and API versions may differ; compare `bugclone version` with the server build"
    if isinstance(exc, WaitTimeout):
        follow = {
            "run": f"bugclone events {exc.resource_id} --follow",
            "campaign": f"bugclone discover wait {exc.resource_id}",
            "experiment": f"bugclone experiment wait {exc.resource_id}",
            "fix_proposal": f"bugclone fix wait {exc.resource_id}",
            "capsule": f"bugclone capsule show {exc.resource_id}",
        }.get(exc.resource)
        hint = f"; continue with `{follow}`" if follow else ""
        return f"the {exc.resource} keeps going on the server: increase --timeout{hint}"
    if isinstance(exc, TimeoutError):
        return "increase --timeout or keep following with `bugclone events <run-id> --follow`"
    return None


def run_outcome(run: RunOut, expect: Expect | None = None) -> ExitCode:
    """Exit code for a finished run."""
    if run.status == RunStatus.COMPLETED:
        if run.kind == RunKind.VERIFY_FIX:
            if run.fix_verdict == FixVerdict.VERIFIED_ON_PATCH:
                return ExitCode.OK
            if expect is Expect.DEFECT and run.fix_verdict == FixVerdict.REGRESSION_FOUND:
                return ExitCode.OK
            return ExitCode.DIFFERENT_OR_UNKNOWN
        return apply_expect(verdict_exit_code(run.verdict), expect)
    return status_exit_code(run.status)


def verdict_exit_code(verdict: Verdict | str | None) -> ExitCode:
    value = Verdict(verdict) if verdict is not None else None
    if value == Verdict.VERIFIED_REPRODUCTION:
        return ExitCode.DEFECT_REPRODUCED
    if value == Verdict.NO_REPRODUCTION:
        return ExitCode.PASSED_WHERE_FAILURE_EXPECTED
    return ExitCode.DIFFERENT_OR_UNKNOWN


def apply_expect(code: ExitCode, expect: Expect | None) -> ExitCode:
    if expect is Expect.DEFECT and code == ExitCode.DEFECT_REPRODUCED:
        return ExitCode.OK
    if expect is Expect.FIX and code == ExitCode.PASSED_WHERE_FAILURE_EXPECTED:
        return ExitCode.OK
    return code


def status_exit_code(status: RunStatus) -> ExitCode:
    if status in (RunStatus.CANCELLED, RunStatus.BUDGET_EXHAUSTED, RunStatus.CANCELLING):
        return ExitCode.TIMEOUT_OR_CANCELLED
    if status == RunStatus.POLICY_DENIED:
        return ExitCode.DENIED
    if status == RunStatus.FAILED:
        return ExitCode.INFRA_OR_CONFIG
    if status == RunStatus.COMPLETED:
        return ExitCode.OK
    # Not terminal: the caller stopped waiting (approval/input pending).
    if status in (RunStatus.WAITING_APPROVAL,):
        return ExitCode.DENIED
    return ExitCode.TIMEOUT_OR_CANCELLED


def campaign_outcome(campaign: CampaignOut, expect: Expect | None = None) -> ExitCode:
    """Discovery CI gate (§21.8): verified finding → 10, candidates only → 12, nothing found → 0."""
    status = campaign.status
    stopped = status in (CampaignStatus.COMPLETED, CampaignStatus.BUDGET_EXHAUSTED, CampaignStatus.CANCELLED)
    if stopped and campaign.verified_findings > 0:
        return apply_expect(ExitCode.DEFECT_REPRODUCED, expect)
    if status == CampaignStatus.COMPLETED:
        if campaign.findings_count > 0:
            return ExitCode.DIFFERENT_OR_UNKNOWN
        return ExitCode.OK
    if status in (CampaignStatus.CANCELLED, CampaignStatus.BUDGET_EXHAUSTED, CampaignStatus.CANCELLING):
        return ExitCode.TIMEOUT_OR_CANCELLED
    if status in (CampaignStatus.POLICY_DENIED, CampaignStatus.WAITING_APPROVAL):
        return ExitCode.DENIED
    if status == CampaignStatus.FAILED:
        return ExitCode.INFRA_OR_CONFIG
    if status in (CampaignStatus.PAUSED, CampaignStatus.WAITING_INPUT):
        return ExitCode.DIFFERENT_OR_UNKNOWN
    return ExitCode.TIMEOUT_OR_CANCELLED


def outcome_name(code: ExitCode) -> str:
    return {
        ExitCode.OK: "ok",
        ExitCode.DEFECT_REPRODUCED: "defect_reproduced",
        ExitCode.PASSED_WHERE_FAILURE_EXPECTED: "passed_where_failure_expected",
        ExitCode.DIFFERENT_OR_UNKNOWN: "different_or_unknown",
        ExitCode.INFRA_OR_CONFIG: "infrastructure_or_config",
        ExitCode.DENIED: "denied",
        ExitCode.TIMEOUT_OR_CANCELLED: "timeout_or_cancelled",
    }[ExitCode(code)]


__all__ = [
    "Expect",
    "apply_expect",
    "campaign_outcome",
    "exit_code_for_error",
    "outcome_name",
    "remediation_for_error",
    "run_outcome",
    "status_exit_code",
    "verdict_exit_code",
]
