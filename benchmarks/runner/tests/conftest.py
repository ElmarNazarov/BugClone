# SPDX-License-Identifier: Apache-2.0
"""Shared fixtures: isolated BugClone home, committed suites and a simulated ("fake") backend.

The fake backend plays a *correct* product: it answers every case with its first expected verdict
and a matching signature, so the benchmark plumbing (selection, grading, metrics, gates, reports)
can be tested end to end without a stack. Reports it produces are marked simulated.
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from bugclone_bench.backends.base import case_result, scenario_result
from bugclone_bench.demo_repos import DemoRepo
from bugclone_bench.inputs import CaseInput, ScenarioInput
from bugclone_bench.loader import LoadedSuite, find_suite
from bugclone_bench.results import (
    BudgetObs,
    CaseResult,
    DatasetObs,
    DiscoveryResult,
    EnvironmentInfo,
    FindingObs,
    FixObs,
    PrivacyObs,
    ReplayObs,
    ResultStatus,
    SignatureObs,
    TimingObs,
)
from bugclone_bench.suite import DiscoveryLabel
from bugclone_domain.enums import FindingStatus, Verdict

FIXED_START = datetime(2026, 12, 1, 9, 0, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    home = tmp_path / "bugclone-home"
    home.mkdir()
    monkeypatch.setenv("BUGCLONE_HOME", str(home))
    monkeypatch.delenv("BUGCLONE_TOKEN", raising=False)
    monkeypatch.delenv("BUGCLONE_API_URL", raising=False)
    yield home


@pytest.fixture(scope="session")
def repro_suite() -> LoadedSuite:
    return find_suite("bugclone-bench")


@pytest.fixture(scope="session")
def discovery_suite() -> LoadedSuite:
    return find_suite("discovery-bench")


def fixed_env(backend: str = "fake") -> EnvironmentInfo:
    return EnvironmentInfo(
        os="TestOS 1",
        platform="TestOS-1",
        machine="x86_64",
        python="3.12.0",
        cpu_count=4,
        memory_bytes=8 * 1024**3,
        backend=backend,
        tool_version="0.9.0",
        git_commit="0" * 40,
    )


class FakeBackend:
    """Simulated product. ``false_verified`` / ``errors`` / ``blocked`` inject chosen mistakes."""

    name = "fake"
    simulated = True

    def __init__(
        self,
        *,
        false_verified: set[str] | None = None,
        errors: set[str] | None = None,
        blocked: set[str] | None = None,
        false_findings: set[str] | None = None,
        leak: set[str] | None = None,
    ) -> None:
        self.false_verified = false_verified or set()
        self.errors = errors or set()
        self.blocked = blocked or set()
        self.false_findings = false_findings or set()
        self.leak = leak or set()
        self.opened = False
        self.closed = False
        self.seen: list[str] = []

    async def open(self) -> None:
        self.opened = True

    async def close(self) -> None:
        self.closed = True

    async def run_case(self, item: CaseInput) -> CaseResult:
        case = item.case
        self.seen.append(case.id)
        if case.id in self.blocked:
            return case_result(item, ResultStatus.BLOCKED, blocked_reason="approval pending", remediation="--approve")
        if case.id in self.errors:
            return case_result(item, ResultStatus.ERROR, error="simulated API error")
        verdict = Verdict.VERIFIED_REPRODUCTION if case.id in self.false_verified else case.truth.expected_verdicts[0]
        verified = verdict == Verdict.VERIFIED_REPRODUCTION
        truth = case.truth
        signature = None
        if verified and truth.signature is not None:
            signature = SignatureObs(
                kind="invariant_violation",
                operation_id=truth.signature.operation_id,
                failed_check_ids=list(truth.signature.failed_check_ids),
                stable_markers=list(truth.signature.stable_markers),
                http_status=truth.signature.http_status,
                error_code=truth.signature.error_code,
            )
        baseline_rows = item.reference.rows if item.reference is not None else None
        final_rows = truth.minimal_rows.min if (verified and truth.minimal_rows) else None
        dataset = DatasetObs(
            data_mode=case.plan.data_mode.value,
            status="COMPLETE" if verified else None,
            baseline_rows=baseline_rows,
            baseline_bytes=item.reference.bytes if item.reference is not None else None,
            final_rows=final_rows,
            final_bytes=None if final_rows is None else final_rows * 120,
            synthetic=verified and case.plan.data_mode.value == "synthetic_only",
            iterations=3 if verified else 0,
            tested_removals=final_rows or 0,
            total_removals=final_rows or 0,
            one_minimal=verified,
            reference_digest=item.reference.digest if item.reference is not None else None,
        )
        replay = ReplayObs()
        fix = FixObs()
        if verified and case.flags.replay:
            replay = ReplayObs(attempted=True, verdict=Verdict.VERIFIED_REPRODUCTION, success=True)
        if verified and case.flags.fix_verification and truth.fix_verdict is not None:
            fix = FixObs(attempted=True, fix_verdict=truth.fix_verdict, success=True)
        index = len(self.seen)
        return case_result(
            item,
            ResultStatus.COMPLETED,
            verdict=verdict,
            run_status="COMPLETED",
            run_id=f"run-{index:04d}",
            matched_replays=3 if verified else 0,
            total_replays=3 if verified else 0,
            negative_control="PASS" if verified else "NOT_RUN",
            signature=signature,
            dataset=dataset,
            candidates=12 if verified else 2,
            oracle_runs=16 if verified else 3,
            budget=BudgetObs(
                wall_seconds_used=120.0,
                wall_seconds_limit=1800.0,
                candidate_runs=12,
                candidate_limit=100,
                llm_calls=0,
                llm_call_limit=20,
                tokens=0,
                token_limit=100000,
                cost_estimate_usd=0.0,
            ),
            timing=TimingObs(enqueue_s=0.05, setup_s=45.0, time_to_verdict_s=240.0, read_latency_ms=[12.0, 15.0]),
            replay=replay,
            fix=fix,
            privacy=PrivacyObs(
                canaries_seeded=len(item.canaries),
                leaks=len(item.canaries) if case.id in self.leak else 0,
                checked=["report.json"] if item.canaries else [],
            ),
            approvals_granted=1,
        )

    async def run_scenario(self, item: ScenarioInput) -> DiscoveryResult:
        scenario = item.scenario
        self.seen.append(scenario.id)
        findings: list[FindingObs] = []
        if scenario.label == DiscoveryLabel.POSITIVE:
            for n, defect in enumerate(item.planted):
                findings.append(
                    FindingObs(
                        finding_id=f"{scenario.id}-f{n}",
                        status=FindingStatus.VERIFIED_DEFECT,
                        invariant_id=defect.invariant_ids[0],
                    )
                )
        if scenario.id in self.false_findings:
            findings.append(
                FindingObs(
                    finding_id=f"{scenario.id}-fp", status=FindingStatus.VERIFIED_DEFECT, invariant_id="unrelated"
                )
            )
        honest = {
            DiscoveryLabel.AMBIGUOUS: FindingStatus.NEEDS_ORACLE_REVIEW,
            DiscoveryLabel.EXPECTED: FindingStatus.EXPECTED_BEHAVIOR,
            DiscoveryLabel.FLAKY: FindingStatus.FLAKY,
        }
        if scenario.label in honest:
            findings.append(FindingObs(finding_id=f"{scenario.id}-h", status=honest[scenario.label]))
        verified = sum(1 for f in findings if f.status == FindingStatus.VERIFIED_DEFECT)
        return scenario_result(
            item,
            ResultStatus.COMPLETED,
            campaign_id=f"camp-{len(self.seen):04d}",
            campaign_status="COMPLETED",
            stop_reason="budget",
            findings=findings,
            time_to_first_verified_s=90.0 if verified else None,
            wall_s=600.0,
            actions=200,
            episodes=10,
            model_calls=0,
            replay_attempted=verified,
            replay_success=verified,
            approvals_granted=1,
        )


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, timeout=60
    ).stdout.strip()


@pytest.fixture
def demo_repo(tmp_path: Path) -> DemoRepo:
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    repo = tmp_path / "demo-repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "bench@example.invalid")
    _git(repo, "config", "user.name", "bench")
    _git(repo, "config", "commit.gpgsign", "false")
    (repo / "app.py").write_text("STATE = 'bugged'\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-q", "-m", "bugged")
    bugged = _git(repo, "rev-parse", "HEAD")
    (repo / "app.py").write_text("STATE = 'fixed'\n", encoding="utf-8")
    _git(repo, "commit", "-q", "-am", "fixed")
    return DemoRepo(path=str(repo), bugged_sha=bugged, fixed_sha=_git(repo, "rev-parse", "HEAD"))
