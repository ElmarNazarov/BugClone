# SPDX-License-Identifier: Apache-2.0
"""End-to-end discovery on the real ``examples/warehouse-crm`` sandbox (Docker).

The campaign gets only the source snapshot, its OpenAPI document, the synthetic role accounts and the
approved invariants: never the planted defects. It must find both of them, deduplicate repeated
occurrences, and hand one off to reproduction through an oracle that independently matches the failure.
Precision and recall are scored against the package's ground truth.

Marked docker/slow/e2e and skipped cleanly without a Linux Docker engine. Every Docker resource carries
a ``bctest-`` executor label and is force-removed afterwards; the BugClone home is a temp directory.
"""

from __future__ import annotations

import asyncio
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from bugclone_discovery.bench import GroundTruth, bench_spec, docker_sandbox_factory, run_bench
from bugclone_discovery.handoff import derive_oracle
from bugclone_domain.compile import compile_executable_plan
from bugclone_domain.enums import FindingStatus, RunProfile
from bugclone_domain.ids import new_id
from bugclone_domain.models.policy import ProjectPolicy
from bugclone_oracle import DefaultOracleEvaluator

pytestmark = [pytest.mark.docker, pytest.mark.slow, pytest.mark.e2e]

REPO = Path(__file__).resolve().parents[3]
WAREHOUSE = REPO / "examples" / "warehouse-crm"
TRUTH = Path(__file__).resolve().parent / "data" / "warehouse-crm.ground-truth.json"
RUNNER_IMAGE = "bugclone/runner:dev"
LABEL = "org.bugclone.executor_id"


def _docker() -> str | None:
    return shutil.which("docker")


def _docker_ok() -> bool:
    docker = _docker()
    if docker is None:
        return False
    try:
        proc = subprocess.run(
            [docker, "version", "--format", "{{.Server.Os}}"], capture_output=True, text=True, timeout=30, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return proc.returncode == 0 and proc.stdout.strip() == "linux"


def _force_remove(label: str) -> None:
    docker = _docker() or "docker"
    for listing, remove in (
        (["ps", "--all", "--quiet"], ["rm", "--force", "--volumes"]),
        (["network", "ls", "--quiet"], ["network", "rm"]),
        (["volume", "ls", "--quiet"], ["volume", "rm", "--force"]),
        (["image", "ls", "--quiet"], ["image", "rm", "--force"]),
    ):
        proc = subprocess.run(
            [docker, *listing, "--filter", f"label={label}"], capture_output=True, text=True, timeout=60, check=False
        )
        ids = [line for line in proc.stdout.split() if line]
        if ids:
            subprocess.run([docker, *remove, *ids], capture_output=True, timeout=300, check=False)


@pytest.fixture
def executor_id() -> Iterator[str]:
    if not _docker_ok():
        pytest.skip("Docker engine (linux) not available")
    ident = f"bctest-disc-{new_id()[-10:]}"
    yield ident
    _force_remove(f"{LABEL}={ident}")


@pytest.fixture(scope="module")
def runner_image() -> str:
    if not _docker_ok():
        pytest.skip("Docker engine (linux) not available")
    from bugclone_runner.images import build_runner_image, find_repo_root

    result = asyncio.run(build_runner_image(find_repo_root(REPO), tag=RUNNER_IMAGE))
    if not result.ok:
        pytest.fail(f"runner image build failed: {result.err_text(4000)}")
    return RUNNER_IMAGE


@pytest.mark.req("BD-01", "BD-07", "BD-11", "BD-12", "BD-15", "BD-17", "BD-22", "BD-24")
@pytest.mark.req("DT-01", "DT-04", "DT-06", "DT-08", "DT-09", "DT-12", "DT-13", "DT-18")
def test_docker_campaign_finds_both_planted_defects_and_hands_one_off(
    tmp_path: Path, executor_id: str, runner_image: str
) -> None:
    from bugclone_runner.docker_runner import DockerRunner

    runner = DockerRunner(
        home=tmp_path / "bugclone-home",
        executor_id=executor_id,
        runner_image=runner_image,
        browser_image="bctest/browser-runner:absent",
    )
    policy = ProjectPolicy(allowed_profiles=[RunProfile.LOCAL_TRUSTED, RunProfile.HARDENED])
    truth = GroundTruth.load(TRUTH)
    from bugclone_discovery.appmodel import load_app

    app = load_app(WAREHOUSE)
    report = asyncio.run(
        run_bench(
            WAREHOUSE,
            truth,
            sandbox_factory=docker_sandbox_factory(runner, policy=policy, allow_build_egress=True),
            spec=bench_spec(app),
        )
    )
    summary = report.summary()
    result = report.result
    assert result.stop_reason == "completed", summary
    score = report.score
    assert score.found == ["allocation-overcommit", "duplicate-shipment-event"], summary
    assert score.recall == 1.0
    assert score.precision == 1.0, score.false_positives
    fingerprints = [f.fingerprint for f in result.findings]
    assert len(fingerprints) == len(set(fingerprints)), "findings are deduplicated by signature"
    assert any(f.occurrence_count > 1 for f in result.findings), "repeat occurrences are grouped, not lost"
    strict = [
        f
        for f in result.findings
        if f.status == FindingStatus.CANDIDATE and f.triage.get("outcome") == "MATCHED_FAILURE"
    ]
    assert {f.violation.invariant_id for f in strict} >= {"allocation-lte-order-v1", "shipped-lte-order-v1"}
    assert all(f.status != FindingStatus.VERIFIED_DEFECT for f in result.findings)

    # hand-off: the derived oracle replays the recorded sequence in a fresh sandbox and matches again
    handoff = next(f for f in strict if f.violation.invariant_id == "allocation-lte-order-v1")
    spec, plan = compile_executable_plan(derive_oracle(handoff.spec_payload()))

    async def replay() -> str:
        sandbox = docker_sandbox_factory(runner, policy=policy, allow_build_egress=True)(app, new_id())
        await sandbox.start()
        try:
            await sandbox.reset()
            receipt = await sandbox.run(plan, label="handoff-replay")
        finally:
            await sandbox.close("handoff replay finished")
        outcome = await DefaultOracleEvaluator().evaluate(spec, receipt, None)
        return outcome.outcome.value

    assert asyncio.run(replay()) == "MATCHED_FAILURE"
    metrics = {m.metric_kind: m for m in result.coverage.metrics}
    assert metrics["endpoints"].numerator >= 11
