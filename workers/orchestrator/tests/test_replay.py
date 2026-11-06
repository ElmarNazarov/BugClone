"""Capsule replay and fix verification: standalone API and queued runs (Master §7.7, §11, T-18)."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

import pytest
from orch_testkit import FakeRunner
from sqlalchemy import select

from bugclone_api.db.models import Artifact, Capsule
from bugclone_api.services.artifacts import to_ref
from bugclone_domain.enums import ExitCode, FixVerdict, OracleOutcome, RunStatus, Verdict
from bugclone_orchestrator import replay_capsule, verify_fix_capsule
from bugclone_orchestrator.signing import public_key


async def _capsule(stack: Any, dest: Path) -> tuple[str, Path, str]:
    project = await stack.project()
    source = await stack.source(project, stack.repo.bugged_sha)
    case = await stack.case(project, source)
    plan_id, _ = await stack.submit_plan(case)
    run_id = await stack.start_run(case, plan_id=plan_id)
    await stack.drain()
    run = await stack.run(run_id)
    assert run["verdict"] == Verdict.VERIFIED_REPRODUCTION.value, await stack.explain(run_id)
    async with stack.ctx.database.session() as session:
        capsule = (await session.execute(select(Capsule).where(Capsule.run_id == run_id))).scalar_one()
        artifact = await session.get(Artifact, capsule.capsule_artifact_id)
        assert artifact is not None
        ref = to_ref(artifact)
        capsule_id = capsule.id
    bcz = dest / "capsule.bcz"
    await stack.ctx.artifacts.copy_to_path(ref, bcz)
    return project, bcz, capsule_id


@pytest.mark.req("FR-29", "FR-30", "T-18")
async def test_replay_and_fix_verification_standalone(stack_factory: Any, short_tmp: Path) -> None:
    async with stack_factory() as stack:
        _, bcz, _ = await _capsule(stack, short_tmp)
        bugged = stack.repo.checkout(stack.repo.bugged_sha, short_tmp / "bugged")
        fixed = stack.repo.checkout(stack.repo.fixed_sha, short_tmp / "fixed")
        pub = public_key(stack.home)
        assert pub is not None

        replay = await replay_capsule(
            bcz, source=bugged, home=stack.home, runner=FakeRunner(), public_key_pem=pub, require_signature=True
        )
        assert replay.status == "COMPLETED", replay.message
        assert replay.verdict == Verdict.VERIFIED_REPRODUCTION
        assert replay.matches_capsule is True
        assert replay.signature_verified is True
        assert replay.negative_control is not None and replay.negative_control.outcome == OracleOutcome.PASS
        assert all(r.outcome == OracleOutcome.MATCHED_FAILURE for r in replay.results) and len(replay.results) >= 3
        assert replay.exit_code == int(ExitCode.DEFECT_REPRODUCED)

        fix = await verify_fix_capsule(bcz, source=fixed, baseline_source=bugged, home=stack.home, runner=FakeRunner())
        assert fix.status == "COMPLETED", fix.message
        assert fix.verdict == FixVerdict.VERIFIED_ON_PATCH
        assert fix.baseline_still_fails is True
        assert all(r.outcome == OracleOutcome.PASS for r in fix.on_patch)
        assert fix.exit_code == int(ExitCode.OK)

        regression = await verify_fix_capsule(
            bcz, source=bugged, baseline_source=bugged, home=stack.home, runner=FakeRunner()
        )
        assert regression.verdict == FixVerdict.REGRESSION_FOUND


@pytest.mark.req("FR-29", "TH-11")
async def test_replay_refuses_tampered_or_unsigned_capsules(stack_factory: Any, short_tmp: Path) -> None:
    async with stack_factory() as stack:
        _, bcz, _ = await _capsule(stack, short_tmp)
        bugged = stack.repo.checkout(stack.repo.bugged_sha, short_tmp / "bugged")
        tampered = short_tmp / "tampered.bcz"
        with zipfile.ZipFile(bcz) as src, zipfile.ZipFile(tampered, "w") as dst:
            for item in src.infolist():
                data = src.read(item.filename)
                if item.filename.endswith("fixtures/synthetic-data.sql"):
                    data = data.replace(b"15", b"99", 1)
                dst.writestr(item, data)
        runner = FakeRunner()
        result = await replay_capsule(tampered, source=bugged, home=stack.home, runner=runner)
        assert result.status == "POLICY_DENIED"
        assert result.exit_code == int(ExitCode.DENIED)
        assert runner.provisioned == []

        wrong = await replay_capsule(
            bcz, source=bugged, home=stack.home, runner=runner, expected_manifest_hash="sha256:" + "0" * 64
        )
        assert wrong.status == "POLICY_DENIED"


@pytest.mark.req("FR-29")
async def test_replay_without_source_is_blocked_with_remediation(stack_factory: Any, short_tmp: Path) -> None:
    async with stack_factory() as stack:
        _, bcz, _ = await _capsule(stack, short_tmp)
        other_home = short_tmp / "other-home"
        result = await replay_capsule(bcz, home=other_home, runner=FakeRunner())
        assert result.status == "FAILED" and result.blocked
        assert result.error_code == "SOURCE_REQUIRED" and result.remediation


@pytest.mark.req("FR-29", "T-18")
async def test_replay_reports_missing_egress_approval(stack_factory: Any, short_tmp: Path) -> None:
    async with stack_factory() as stack:
        _, bcz, _ = await _capsule(stack, short_tmp)
        bugged = stack.repo.checkout(stack.repo.bugged_sha, short_tmp / "bugged")
        runner = FakeRunner(needs_egress=True)
        blocked = await replay_capsule(bcz, source=bugged, home=stack.home, runner=runner)
        assert blocked.status == "FAILED" and blocked.blocked and blocked.error_code == "APPROVAL_REQUIRED"
        allowed = await replay_capsule(bcz, source=bugged, home=stack.home, runner=runner, allow_dependency_egress=True)
        assert allowed.verdict == Verdict.VERIFIED_REPRODUCTION


@pytest.mark.req("FR-29", "FR-30", "T-18")
async def test_queued_replay_and_verify_fix_runs(stack_factory: Any, short_tmp: Path) -> None:
    async with stack_factory() as stack:
        project, _, capsule_id = await _capsule(stack, short_tmp)
        bugged_source = await stack.source(project, stack.repo.bugged_sha)
        fixed_source = await stack.source(project, stack.repo.fixed_sha)
        replay = await stack.post(
            f"/capsules/{capsule_id}/replays", {"source_id": bugged_source, "idempotency_key": "replay-1"}
        )
        fix = await stack.post(
            f"/capsules/{capsule_id}/verify-fix", {"source_id": fixed_source, "idempotency_key": "fix-1"}
        )
        await stack.drain()
        replay_run = await stack.run(replay["id"])
        assert replay_run["status"] == RunStatus.COMPLETED.value, await stack.explain(replay["id"])
        assert replay_run["verdict"] == Verdict.VERIFIED_REPRODUCTION.value
        fix_run = await stack.run(fix["id"])
        assert fix_run["status"] == RunStatus.COMPLETED.value, await stack.explain(fix["id"])
        assert fix_run["fix_verdict"] == FixVerdict.VERIFIED_ON_PATCH.value, await stack.explain(fix["id"])
        report = await stack.get(f"/runs/{fix['id']}/report")
        assert json.dumps(report)
        assert not stack.runner.live
