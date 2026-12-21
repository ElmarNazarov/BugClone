# SPDX-License-Identifier: Apache-2.0
"""Backend protocol: how a benchmark case reaches a BugClone deployment.

A backend never grades: it reports what the product answered (status, verdict, timings, dataset
metrics, replay/fix/privacy observations). ``BLOCKED`` is reserved for "the benchmark could not run
this here" (backend missing, approval not granted, route not implemented) and always carries a
remediation; it is excluded from every rate.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from bugclone_bench.inputs import CaseInput, ScenarioInput
from bugclone_bench.results import CaseResult, DiscoveryResult, ResultStatus
from bugclone_bench.suite import BenchCase, DiscoveryLabel


class BenchBlocked(Exception):
    """The benchmark cannot run here; ``remediation`` tells the operator what to do."""

    def __init__(self, reason: str, remediation: str) -> None:
        super().__init__(reason)
        self.reason = reason
        self.remediation = remediation


@runtime_checkable
class Backend(Protocol):
    name: str
    #: True only for test doubles; a simulated report is never a measurement.
    simulated: bool

    async def open(self) -> None:
        """Connect and check prerequisites; raise :class:`BenchBlocked` when the backend cannot run."""

    async def run_case(self, item: CaseInput) -> CaseResult:
        """Run one reproduction case end to end (ungraded result)."""

    async def run_scenario(self, item: ScenarioInput) -> DiscoveryResult:
        """Run one discovery scenario (ungraded result)."""

    async def close(self) -> None:
        """Release connections, workers and temporary state."""


def case_result(item: CaseInput, status: ResultStatus, **fields: object) -> CaseResult:
    return result_for_case(item.case, item.suite_id, status, **fields)


def result_for_case(case: BenchCase, suite_id: str, status: ResultStatus, **fields: object) -> CaseResult:
    """A typed result carrying the case's metadata (also used when inputs could not be prepared)."""
    return CaseResult.model_validate(
        {
            "case_id": case.id,
            "template_id": case.template_id,
            "suite_id": suite_id,
            "app": case.app,
            "category": case.category,
            "label": case.label,
            "split": case.split,
            "flags": case.flags,
            "expected_verdicts": list(case.truth.expected_verdicts),
            "status": status,
            **fields,
        }
    )


def blocked_case(item: CaseInput, reason: str, remediation: str, **fields: object) -> CaseResult:
    return case_result(item, ResultStatus.BLOCKED, blocked_reason=reason, remediation=remediation, **fields)


def scenario_result(item: ScenarioInput, status: ResultStatus, **fields: object) -> DiscoveryResult:
    scenario = item.scenario
    return DiscoveryResult.model_validate(
        {
            "scenario_id": scenario.id,
            "template_id": scenario.template_id,
            "suite_id": item.suite_id,
            "app": scenario.app,
            "label": scenario.label,
            "split": scenario.split,
            "group": scenario.group,
            "arm": scenario.arm,
            "ai_assisted": scenario.ai_assisted,
            "planted_defects": list(scenario.truth.planted_defects)
            if scenario.label == DiscoveryLabel.POSITIVE
            else [],
            "defect_classes": dict(item.defect_classes),
            "status": status,
            **fields,
        }
    )


def blocked_scenario(item: ScenarioInput, reason: str, remediation: str, **fields: object) -> DiscoveryResult:
    return scenario_result(item, ResultStatus.BLOCKED, blocked_reason=reason, remediation=remediation, **fields)
