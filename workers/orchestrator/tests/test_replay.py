# SPDX-License-Identifier: Apache-2.0
"""Capsule replay and fix verification: standalone API and queued runs (Master §7.7, §11, T-18)."""

from __future__ import annotations

import json
import os
import subprocess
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


def _git_checkout(repo: Path, sha: str, dest: Path) -> Path:
    """A git working tree of ``repo`` at ``sha`` (detached HEAD)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    subprocess.run(["git", "clone", "--quiet", "--no-checkout", str(repo), str(dest)], check=True, env=env)
    subprocess.run(
        ["git", "-C", str(dest), "-c", "advice.detachedHead=false", "checkout", "--quiet", sha], check=True, env=env
    )
    return dest


@pytest.mark.req("FR-37", "NFR-20", "T-32")
async def test_replay_refuses_a_different_source_revision_before_any_command(
    stack_factory: Any, short_tmp: Path
) -> None:
    async with stack_factory() as stack:
        _, bcz, _ = await _capsule(stack, short_tmp)
        runner = FakeRunner()
        refusals = {
            # a plain directory (git archive) of the fixed revision: its content differs from the capsule's
            "archive-of-fixed": stack.repo.checkout(stack.repo.fixed_sha, short_tmp / "fixed"),
            # a git checkout of the fixed revision: HEAD is not the recorded commit
            "git-at-fixed": _git_checkout(stack.repo.path, stack.repo.fixed_sha, short_tmp / "fixed-git"),
        }
        edited = _git_checkout(stack.repo.path, stack.repo.bugged_sha, short_tmp / "edited-git")
        tracked = sorted(p for p in edited.rglob("*.py") if ".git" not in p.relative_to(edited).parts)[0]
        tracked.write_bytes(tracked.read_bytes() + b"\n# local change\n")
        # the recorded commit with a modified tracked file is not the exact revision either
        refusals["git-at-bugged-with-local-change"] = edited
        for label, source in refusals.items():
            result = await replay_capsule(bcz, source=source, home=stack.home, runner=runner)
            assert result.status == "POLICY_DENIED", (label, result)
            assert result.error_code == "SOURCE_MISMATCH", (label, result.error_code, result.message)
            assert result.exit_code == int(ExitCode.DENIED), label
            assert result.remediation and result.message, label
            assert result.verdict == Verdict.NOT_EVALUATED and result.results == [], label
        assert runner.provisioned == [], "no sandbox may start for a wrong revision"

        exact = {
            "archive-of-bugged": stack.repo.checkout(stack.repo.bugged_sha, short_tmp / "bugged"),
            "git-at-bugged": _git_checkout(stack.repo.path, stack.repo.bugged_sha, short_tmp / "bugged-git"),
        }
        for label, source in exact.items():
            ok = await replay_capsule(bcz, source=source, home=stack.home, runner=FakeRunner())
            assert ok.verdict == Verdict.VERIFIED_REPRODUCTION, (label, ok)
            assert ok.source == "explicit-directory" and ok.source_verified is True, label
            assert not any("snapshot hash was not verified" in item for item in ok.limitations), label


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


@pytest.mark.req("FR-26", "FR-30", "FP-17", "FT-12", "T-18")
async def test_verify_fix_report_explains_each_fix_verdict(stack_factory: Any, short_tmp: Path) -> None:
    """The run report of a VERIFY_FIX run carries the fix verdict's reasons (summary and verification)."""
    async with stack_factory() as stack:
        project, _, capsule_id = await _capsule(stack, short_tmp)
        fixed_source = await stack.source(project, stack.repo.fixed_sha)
        unchanged_source = await stack.source(project, stack.repo.bugged_sha)
        fixed = await stack.post(
            f"/capsules/{capsule_id}/verify-fix", {"source_id": fixed_source, "idempotency_key": "fix-ok"}
        )
        unchanged = await stack.post(
            f"/capsules/{capsule_id}/verify-fix", {"source_id": unchanged_source, "idempotency_key": "fix-none"}
        )
        await stack.drain()

        ok = await stack.get(f"/runs/{fixed['id']}/report")
        assert ok["fix_verdict"] == FixVerdict.VERIFIED_ON_PATCH.value, await stack.explain(fixed["id"])
        assert ok["summary"].startswith("Fix verdict VERIFIED_ON_PATCH: ")
        assert ok["verification"]["negative_control"] == "PASS"
        assert ok["verification"]["total_replays"] >= 3 and ok["verification"]["matched_replays"] == 0
        assert ok["verification"]["outcomes"] == [OracleOutcome.PASS.value] * ok["verification"]["total_replays"]
        assert len(ok["verification"]["reasons"]) == 1
        assert "the negative control passes and the baseline still fails" in ok["verification"]["reasons"][0]

        bad = await stack.get(f"/runs/{unchanged['id']}/report")
        assert bad["fix_verdict"] == FixVerdict.REGRESSION_FOUND.value, await stack.explain(unchanged["id"])
        assert bad["summary"].startswith("Fix verdict REGRESSION_FOUND: ")
        reasons = bad["verification"]["reasons"]
        assert any("run(s) on the patch still fail (MATCHED_FAILURE" in reason for reason in reasons), reasons
        assert bad["verification"]["matched_replays"] == bad["verification"]["total_replays"] >= 3
        assert bad["verification"]["verdict"] == Verdict.NOT_EVALUATED.value


@pytest.mark.req("FR-30", "NFR-12")
@pytest.mark.parametrize(("env", "expected"), [(None, "replay-local"), ("ws-07 east/1", "ws-07_east_1")])
async def test_standalone_replays_honour_the_worker_id(
    monkeypatch: pytest.MonkeyPatch, short_tmp: Path, env: str | None, expected: str
) -> None:
    from datetime import UTC, datetime, timedelta
    from types import SimpleNamespace

    from bugclone_domain.enums import SandboxState
    from bugclone_domain.models.app import RuntimeRef
    from bugclone_orchestrator import replay

    if env is None:
        monkeypatch.delenv("BUGCLONE_WORKER_ID", raising=False)
    else:
        monkeypatch.setenv("BUGCLONE_WORKER_ID", env)
    assert replay.replay_worker_id() == expected
    runner = replay._default_runner(short_tmp)
    assert runner.executor_id == expected, "sandboxes are labelled with the worker id"

    holders: list[str] = []

    class LeaseRecorder:
        async def provision(self, approved: Any, lease: Any, *, snapshot_dir: Path) -> RuntimeRef:
            holders.append(lease.holder)
            return RuntimeRef(
                runtime_id="rt-replay",
                run_id="replay-x",
                status=SandboxState.READY,
                network_name="bctest-replay",
                expires_at=datetime.now(UTC) + timedelta(minutes=5),
            )

    approved = SimpleNamespace(manifest=SimpleNamespace(runtime=SimpleNamespace(ttl_seconds=300)))
    rt = replay.standalone_runtime(replay.StandaloneContext(short_tmp), LeaseRecorder(), "replay-x")
    await rt.acquire(approved, short_tmp)  # type: ignore[arg-type]
    assert holders == [expected]
