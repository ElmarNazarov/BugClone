# SPDX-License-Identifier: Apache-2.0
"""Wave-3 orchestration end to end with the real Docker runner, runner image and engine image.

(a) ``examples/warehouse-crm``: API discovery campaign -> worker plug-in explores the sandboxed app ->
    strict findings are handed off (case + reviewed plan) -> a human approves the launch plan ->
    ``DISCOVERY_VERIFY`` run (>= 3 strict replays + negative control against the lab reference) ->
    the finding becomes ``VERIFIED_DEFECT`` through the verification gate only.
(b) Demo Order System: a verified reproduction, then a ``flaky_repeat`` experiment of its plan.
(c) The warehouse capsule from (a) replayed on a fresh BugClone home: prerequisites checked, zero
    model calls, the same verdict.

Every Docker resource carries a unique ``bctest-`` executor label and is force-removed afterwards.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from orch_testkit import FAST_CONFIG, DemoRepo, ModelCallCounter, make_warehouse_repo, open_stack
from sqlalchemy import select

from bugclone_api.db.models import Approval, Artifact, Capsule, DiscoveryCampaign, Run
from bugclone_api.services import approvals
from bugclone_api.services.artifacts import to_ref
from bugclone_domain.enums import ApprovalType, FindingStatus, OracleOutcome, RunKind, RunStatus, Verdict
from bugclone_domain.ids import new_id
from bugclone_domain.models.oracle import VerificationSummary
from bugclone_orchestrator import replay_capsule
from bugclone_orchestrator.signing import public_key
from bugclone_orchestrator.workflow.gates import egress_scope

pytestmark = [pytest.mark.docker, pytest.mark.slow, pytest.mark.e2e]

RUNNER_IMAGE = "bugclone/runner:dev"
ENGINE_IMAGE = "bugclone/engine:dev"
REQUIRED_IMAGES = (RUNNER_IMAGE, ENGINE_IMAGE, "postgres:17.5-alpine", "python:3.12.12-slim-bookworm")
LABEL = "org.bugclone.executor_id"
SCENARIO_TIMEOUT_S = 3600
E2E_CONFIG = dataclasses.replace(
    FAST_CONFIG,
    run_lease_s=300,
    activity_lease_s=900,
    outbox_lease_s=1800,
    cleanup_timeout_s=180,
    max_run_retries=3,
)
PLANTED = {"allocation-lte-order-v1", "shipped-lte-order-v1"}


def _docker(*args: str, timeout: float = 120) -> subprocess.CompletedProcess[str]:
    docker = shutil.which("docker") or "docker"
    return subprocess.run([docker, *args], capture_output=True, text=True, timeout=timeout, check=False)


def _docker_ready() -> str | None:
    if shutil.which("docker") is None:
        return "docker CLI not found"
    try:
        if _docker("info", "--format", "{{.ServerVersion}}", timeout=30).returncode != 0:
            return "Docker engine not reachable"
        for image in REQUIRED_IMAGES:
            if _docker("image", "inspect", image, "--format", "{{.Id}}", timeout=30).returncode != 0:
                return f"image {image} is not present (build or pull it first)"
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"docker unavailable: {type(exc).__name__}"
    return None


def _containers(label: str) -> list[str]:
    return [line for line in _docker("ps", "--all", "--quiet", "--filter", f"label={label}").stdout.split() if line]


def _force_remove(label: str) -> None:
    for listing, remove in (
        (["ps", "--all", "--quiet"], ["rm", "--force", "--volumes"]),
        (["network", "ls", "--quiet"], ["network", "rm"]),
        (["volume", "ls", "--quiet"], ["volume", "rm", "--force"]),
        (["image", "ls", "--quiet"], ["image", "rm", "--force"]),
    ):
        ids = [line for line in _docker(*listing, "--filter", f"label={label}").stdout.split() if line]
        if ids:
            _docker(*remove, *ids, timeout=300)


@dataclasses.dataclass
class WarehouseOutcome:
    """What scenario (a) produced; (c) replays its capsule."""

    repo: DemoRepo
    campaign: dict[str, Any] = dataclasses.field(default_factory=dict)
    findings: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    verify_runs: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    approvals_decided: list[str] = dataclasses.field(default_factory=list)
    capsule: Path | None = None
    public_key_pem: bytes | None = None
    egress_approved: bool = False
    leftover_containers: list[str] = dataclasses.field(default_factory=list)
    seconds: dict[str, float] = dataclasses.field(default_factory=dict)
    error: BaseException | None = None

    def require(self) -> WarehouseOutcome:
        if self.error is not None:
            raise self.error
        return self


async def _pending_approvals(stack: Any, project_id: str) -> list[tuple[str, ApprovalType]]:
    """Approvals the runs of the project are waiting for (a human reviews each one)."""
    async with stack.ctx.database.session() as session:
        rows = (
            await session.execute(
                select(Approval.id, Approval.approval_type)
                .join(Run, Run.pending_approval_id == Approval.id)
                .where(Run.project_id == project_id, Run.status == RunStatus.WAITING_APPROVAL)
            )
        ).all()
    return [(str(i), ApprovalType(t)) for i, t in rows]


async def _approve_build_egress(
    stack: Any, project_id: str, requested_by: str, root: Path, source_id: str | None = None
) -> None:
    """The maintainer allows the image builds of this project to download the pinned wheels.

    The discovery sandbox reads project-level ENABLE_DEPENDENCY_EGRESS approvals bound to the exact
    AppSpec hash of the registered source snapshot (the one its reproduction runs compute, so the
    DISCOVERY_VERIFY runs reuse it); the request is made for the project and decided by the human owner
    through the API (build step only, execution stays offline)."""
    from bugclone_api.db.models import Source
    from bugclone_discovery.appmodel import load_app
    from bugclone_discovery.worker import canonical_app_spec_hash
    from bugclone_domain.models.app import AppSourceLock

    lock = AppSourceLock()
    if source_id is not None:
        async with stack.ctx.database.session() as session:
            row = await session.get(Source, source_id)
            assert row is not None
            lock = AppSourceLock(commit=row.commit_sha, snapshot_sha256=row.snapshot_sha256)
    checkout = stack.repo.checkout(stack.repo.bugged_sha, root / "egress-scope")
    app = load_app(checkout, source=lock)
    scope = egress_scope(
        project_id=project_id,
        case_id=None,
        app_spec_hash=await canonical_app_spec_hash(app),
        services=[s.name for s in app.app_spec.services if s.build_context_ref],
    )
    async with stack.ctx.database.transaction() as session:
        approval = await approvals.request(
            session, scope=scope, requested_by=requested_by, reason="image builds of the discovery sandbox"
        )
        approval_id = approval.id
    await stack.approve(approval_id)
    shutil.rmtree(checkout, ignore_errors=True)


async def _warehouse_scenario(root: Path, repo: DemoRepo, executor_id: str, out: WarehouseOutcome) -> None:
    started = time.monotonic()
    async with open_stack(
        root / "a",
        repo,
        use_real_backends=True,
        executor_id=executor_id,
        config=E2E_CONFIG,
        runner_image=RUNNER_IMAGE,
    ) as stack:
        project = await stack.project()
        body = {"kind": "git_revision", "repo_path": str(repo.path), "commit": repo.bugged_sha}
        source = str((await stack.post(f"/projects/{project}/sources", body))["id"])
        spec = {
            "project_id": project,
            "source_ref": source,
            "profile": "compose-pg",
            "actor_profiles": ["buyer", "warehouse_operator", "test_admin"],
            "allowed_capabilities": ["rest_contract", "store_observation"],
            "strategies": ["model_based", "multi_actor", "async_fault", "boundary_values"],
            "budget": {"max_episodes": 8, "max_actions": 400, "max_wall_seconds": 1800},
            "seed": 20260420,
        }
        campaign = await stack.post(
            f"/projects/{project}/discovery/campaigns", {"idempotency_key": new_id(), "spec": spec}
        )
        async with stack.ctx.database.session() as session:
            row = await session.get(DiscoveryCampaign, campaign["id"])
            assert row is not None
            created_by = row.created_by
        await _approve_build_egress(stack, project, created_by, root, source)
        out.egress_approved = True
        if campaign["status"] == "WAITING_APPROVAL":
            await stack.approve(campaign["pending_approval_id"])  # START_DISCOVERY, reviewed by the owner
            out.approvals_decided.append(ApprovalType.START_DISCOVERY.value)

        # the installed plug-ins are loaded through their entry points (bugclone_discovery.worker)
        executor = stack.executor(plugin_entry_points=None)
        for _ in range(12):
            await stack.drain(executor, rounds=50)
            pending = await _pending_approvals(stack, project)
            if not pending:
                break
            for approval_id, kind in pending:
                assert kind in (ApprovalType.LAUNCH_PLAN, ApprovalType.ENABLE_DEPENDENCY_EGRESS), kind
                await stack.approve(approval_id)  # a human principal reviews the handed-off plan
                out.approvals_decided.append(kind.value)
        out.seconds["campaign_and_verification"] = round(time.monotonic() - started, 1)

        assert any(r.name == "discovery" and r.loaded for r in executor.plugin_reports), executor.plugin_reports
        out.campaign = await stack.get(f"/discovery/campaigns/{campaign['id']}")
        out.findings = list((await stack.get(f"/discovery/campaigns/{campaign['id']}/findings?limit=100"))["items"])
        async with stack.ctx.database.session() as session:
            runs = list(
                (
                    await session.execute(
                        select(Run).where(Run.project_id == project, Run.kind == RunKind.DISCOVERY_VERIFY)
                    )
                ).scalars()
            )
            explained = {run.id: await stack.explain(run.id) for run in runs}
            for run in runs:
                capsule = (await session.execute(select(Capsule).where(Capsule.run_id == run.id))).scalar_one_or_none()
                out.verify_runs.append(
                    {
                        "id": run.id,
                        "case_id": run.case_id,
                        "status": run.status,
                        "verdict": run.verdict,
                        "verification": run.verification,
                        "capsule_artifact_id": None if capsule is None else capsule.capsule_artifact_id,
                        "explain": explained[run.id],
                        "report": {
                            k: (run.report or {}).get(k)
                            for k in ("export_gate", "privacy_findings", "limitations", "capsule_artifact_id")
                        },
                    }
                )
            packaged = [r for r in out.verify_runs if r["capsule_artifact_id"] is not None]
            if packaged:
                artifact = await session.get(Artifact, packaged[0]["capsule_artifact_id"])
                assert artifact is not None
                ref = to_ref(artifact)
            else:
                ref = None
        if ref is not None:
            out.capsule = root / "warehouse.bcz"
            await stack.ctx.artifacts.copy_to_path(ref, out.capsule)
        out.public_key_pem = public_key(stack.home)
        out.leftover_containers = _containers(f"{LABEL}={executor_id}")


@pytest.fixture(scope="module")
def e2e_root() -> Iterator[Path]:
    reason = _docker_ready()
    if reason is not None:
        pytest.skip(reason)
    root = Path(tempfile.mkdtemp(prefix="bcw3"))
    try:
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)


@pytest.fixture(scope="module")
def warehouse(e2e_root: Path) -> Iterator[WarehouseOutcome]:
    executor_id = f"bctest-w3d-{new_id()[-10:]}"
    out = WarehouseOutcome(repo=make_warehouse_repo(e2e_root / "repo"))
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("BUGCLONE_ENGINE_IMAGE", ENGINE_IMAGE)
        mp.setenv("BUGCLONE_HOME", str(e2e_root / "env-home"))
        for name in ("BUGCLONE_ENGINE_BIN", "BUGCLONE_WORKER_ID", "BUGCLONE_DATABASE_URL"):
            mp.delenv(name, raising=False)
        try:
            asyncio.run(asyncio.wait_for(_warehouse_scenario(e2e_root, out.repo, executor_id, out), SCENARIO_TIMEOUT_S))
        except BaseException as exc:  # reported by the tests that need the outcome
            out.error = exc
        finally:
            _force_remove(f"{LABEL}={executor_id}")
        yield out


@pytest.mark.req("BD-16", "BD-17", "DT-13", "FR-25", "FR-17")
def test_warehouse_campaign_finding_is_verified_only_through_discovery_verify(warehouse: WarehouseOutcome) -> None:
    out = warehouse.require()
    assert out.campaign["status"] == "COMPLETED", out.campaign
    strict = [f for f in out.findings if f["confidence"] == "strict"]
    assert {f["invariant_id"] for f in strict} >= PLANTED, out.findings
    handed_off = [f for f in out.findings if f["case_id"]]
    assert handed_off, out.findings
    assert ApprovalType.LAUNCH_PLAN.value in out.approvals_decided, "a human reviewed every handed-off plan"
    assert out.verify_runs and len(out.verify_runs) == len(handed_off), out.verify_runs
    by_case = {r["case_id"]: r for r in out.verify_runs}
    for finding in out.findings:
        run = by_case.get(finding["case_id"]) if finding["case_id"] else None
        if run is None:
            assert finding["status"] != FindingStatus.VERIFIED_DEFECT.value, finding
            continue
        assert run["status"] == RunStatus.COMPLETED, run["explain"]
        assert run["verdict"] == Verdict.VERIFIED_REPRODUCTION, run["explain"]
        summary = VerificationSummary.model_validate(run["verification"])
        assert summary.matched_replays >= 3 and summary.negative_control == OracleOutcome.PASS.value, summary
        assert finding["status"] == FindingStatus.VERIFIED_DEFECT.value, finding
    assert any(f["status"] == FindingStatus.VERIFIED_DEFECT.value for f in out.findings)
    reports = json.dumps([r["report"] for r in out.verify_runs], default=str)
    assert out.capsule is not None and out.capsule.is_file(), reports
    assert out.leftover_containers == [], "the campaign and the runs cleaned their sandboxes"
    summary = {
        "campaign": {k: out.campaign.get(k) for k in ("status", "episodes_done", "actions_done", "stop_reason")},
        "findings": [
            {k: f.get(k) for k in ("invariant_id", "status", "confidence", "occurrence_count")} for f in out.findings
        ],
        "verify_runs": [
            {
                "verdict": str(r["verdict"]),
                "matched_replays": (r["verification"] or {}).get("matched_replays"),
                "total_replays": (r["verification"] or {}).get("total_replays"),
                "negative_control": (r["verification"] or {}).get("negative_control"),
                "export_gate": r["report"].get("export_gate"),
            }
            for r in out.verify_runs
        ],
        "approvals_decided": out.approvals_decided,
        "seconds": out.seconds,
    }
    print("E2E-SUMMARY", json.dumps(summary, sort_keys=True))


@pytest.mark.req("FP-28", "FT-24", "T-17", "T-24")
def test_warehouse_capsule_replays_offline_on_a_fresh_home_without_model_calls(
    warehouse: WarehouseOutcome, e2e_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from bugclone_runner.docker_runner import DockerRunner

    out = warehouse.require()
    assert out.capsule is not None
    fresh = e2e_root / "fresh"
    home = fresh / "home"
    source = out.repo.checkout(out.repo.bugged_sha, fresh / "src")
    executor_id = f"bctest-w3r-{new_id()[-10:]}"
    monkeypatch.setenv("BUGCLONE_HOME", str(home))
    for name in list(os.environ):
        if name.startswith("BUGCLONE_LLM_"):
            monkeypatch.delenv(name, raising=False)
    counter = ModelCallCounter(monkeypatch)
    runner = DockerRunner(
        home=home, executor_id=executor_id, runner_image=RUNNER_IMAGE, browser_image="bctest/browser-runner:absent"
    )
    started = time.monotonic()
    try:
        replay = asyncio.run(
            asyncio.wait_for(
                replay_capsule(
                    out.capsule,
                    source=source,
                    home=home,
                    runner=runner,
                    public_key_pem=out.public_key_pem,
                    require_signature=True,
                    allow_dependency_egress=out.egress_approved,
                ),
                SCENARIO_TIMEOUT_S,
            )
        )
        leftover = _containers(f"{LABEL}={executor_id}")
    finally:
        _force_remove(f"{LABEL}={executor_id}")
    out.seconds["offline_replay"] = round(time.monotonic() - started, 1)
    assert counter.calls == 0
    assert replay.status == "COMPLETED", replay.model_dump_json(indent=2)
    assert replay.verdict == Verdict.VERIFIED_REPRODUCTION and replay.matches_capsule, replay.model_dump_json(indent=2)
    assert replay.negative_control is not None and replay.negative_control.outcome == OracleOutcome.PASS
    assert replay.prerequisites and all(check.ok for check in replay.prerequisites), replay.prerequisites
    kinds = {check.kind for check in replay.prerequisites}
    assert {"adapter", "host", "source", "fixture_set"} <= kinds, kinds
    assert leftover == []
    summary = {
        "verdict": str(replay.verdict),
        "repetitions": replay.repetitions,
        "matches_capsule": replay.matches_capsule,
        "negative_control": str(replay.negative_control.outcome),
        "prerequisites_ok": sum(1 for check in replay.prerequisites if check.ok),
        "prerequisites_total": len(replay.prerequisites),
        "limitations": replay.limitations,
        "model_calls": counter.calls,
        "seconds": out.seconds.get("offline_replay"),
    }
    print("E2E-SUMMARY", json.dumps(summary, sort_keys=True, default=str))


async def _demo_flaky_scenario(stack: Any) -> dict[str, Any]:
    project = await stack.project()
    source = await stack.source(project, stack.repo.bugged_sha)
    case = await stack.case(project, source)
    plan_id, _ = await stack.submit_plan(case)
    run_id = await stack.start_run(case, plan_id=plan_id)
    for _ in range(5):
        await stack.drain()
        run = await stack.run(run_id)
        if run["status"] != RunStatus.WAITING_APPROVAL.value:
            break
        await stack.approve(run["pending_approval_id"])  # ENABLE_DEPENDENCY_EGRESS for the pinned wheels
    assert run["verdict"] == Verdict.VERIFIED_REPRODUCTION.value, await stack.explain(run_id)
    flaky = await stack.post(
        f"/cases/{case}/experiments", {"kind": "flaky_repeat", "attempts": 5, "idempotency_key": "flaky"}
    )
    fault = await stack.post(
        f"/cases/{case}/experiments",
        {
            "kind": "fault_injection",
            "attempts": 3,
            "idempotency_key": "fault",
            "fault_profile": {"service": "db", "fault": "latency"},
        },
        expect=422,
    )
    await stack.drain()
    return {"flaky": await stack.get(f"/experiments/{flaky['id']}"), "fault": fault}


@pytest.mark.req("FP-15", "FT-11", "FP-14", "FR-25")
async def test_demo_flaky_repeat_experiment_runs_strict_attempts_in_docker(
    short_tmp: Path, demo_repo: DemoRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    reason = _docker_ready()
    if reason is not None:
        pytest.skip(reason)
    monkeypatch.setenv("BUGCLONE_ENGINE_IMAGE", ENGINE_IMAGE)
    monkeypatch.delenv("BUGCLONE_ENGINE_BIN", raising=False)
    executor_id = f"bctest-w3f-{new_id()[-10:]}"
    try:
        async with open_stack(
            short_tmp / "b",
            demo_repo,
            use_real_backends=True,
            executor_id=executor_id,
            config=E2E_CONFIG,
            runner_image=RUNNER_IMAGE,
        ) as stack:
            outcome = await asyncio.wait_for(_demo_flaky_scenario(stack), SCENARIO_TIMEOUT_S)
        leftover = _containers(f"{LABEL}={executor_id}")
    finally:
        _force_remove(f"{LABEL}={executor_id}")
    flaky = outcome["flaky"]
    assert flaky["status"] == "COMPLETED", flaky
    result = flaky["result"]
    assert result["sample_count"] == 5 and result["match_count"] == 5, result
    assert result["strict_verdict"] == Verdict.VERIFIED_REPRODUCTION.value, result
    assert result["parameters"]["match_rate"] == 1.0 and result["parameters"]["negative_control"] == "PASS"
    assert result["blocked_reasons"] == []
    # Fault injection runs for real since wave 4 (test_e2e_experiments_docker); a profile outside the
    # FaultProfile contract is refused before any sandbox starts.
    fault = outcome["fault"]
    assert fault["error"]["code"] == "VALIDATION_FAILED", fault
    assert leftover == [], "the experiment sandbox was cleaned up"
    summary = {
        "flaky": {k: result.get(k) for k in ("strict_verdict", "match_count", "sample_count", "confidence_interval")},
        "match_rate": result["parameters"].get("match_rate"),
        "negative_control": result["parameters"].get("negative_control"),
        "fault": {"refused": fault["error"]["code"]},
    }
    print("E2E-SUMMARY", json.dumps(summary, sort_keys=True, default=str))
