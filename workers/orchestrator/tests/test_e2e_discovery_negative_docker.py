# SPDX-License-Identifier: Apache-2.0
"""Discovery hand-off of an aggregate invariant to DISCOVERY_VERIFY, end to end in Docker.

Demo Order System, the DiscoveryBench ``order-overshipment`` scenario: the human-approved invariant
``order-shipped-lte-ordered-v1`` (``sum(shipments.quantity) <= ordered_quantity``, registered through the
API and approved by the owner) and the ``boundary_values`` strategy with seed 1. The campaign's strict
finding is handed off; the ``DISCOVERY_VERIFY`` run needs a negative control although its trigger (an
aggregate over the shipments) is not one the dataset engine can falsify. The run must still reach a
strict verdict with the negative control PASS - from a generated negative dataset or, for an
action-triggered hand-off, from the recorded sequence without the violating step - and only the
verification gate makes the finding ``VERIFIED_DEFECT``.

Image builds use a project-level ``ENABLE_DEPENDENCY_EGRESS`` approval bound to the AppSpec hash of the
campaign, decided by the owner through the API. Every Docker resource carries a unique ``bctest-``
executor label and is force-removed afterwards; the BugClone home is a short temporary directory.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from orch_testkit import DemoRepo, make_demo_repo, open_stack
from sqlalchemy import select
from test_e2e_orchestration_docker import (
    E2E_CONFIG,
    ENGINE_IMAGE,
    LABEL,
    RUNNER_IMAGE,
    _approve_build_egress,
    _containers,
    _docker_ready,
    _force_remove,
    _pending_approvals,
)

from bugclone_api.db.models import Capsule, DiscoveryCampaign, InvariantSpecRecord, Run
from bugclone_domain.enums import ApprovalType, FindingStatus, OracleOutcome, RunKind, RunStatus, Verdict
from bugclone_domain.ids import new_id
from bugclone_domain.models.oracle import VerificationSummary

pytestmark = [pytest.mark.docker, pytest.mark.slow, pytest.mark.e2e]

REPO_ROOT = Path(__file__).resolve().parents[3]
INVARIANTS = REPO_ROOT / "benchmarks" / "suites" / "discovery-bench" / "invariants" / "order-system.yaml"
INVARIANT_ID = "order-shipped-lte-ordered-v1"
SCENARIO_TIMEOUT_S = 2400


async def _scenario(root: Path, repo: DemoRepo, executor_id: str) -> dict[str, Any]:
    started = time.monotonic()
    out: dict[str, Any] = {"approvals_decided": []}
    async with open_stack(
        root / "s",
        repo,
        use_real_backends=True,
        executor_id=executor_id,
        config=E2E_CONFIG,
        runner_image=RUNNER_IMAGE,
    ) as stack:
        project = await stack.project()
        body = {"kind": "git_revision", "repo_path": str(repo.path), "commit": repo.bugged_sha}
        source = str((await stack.post(f"/projects/{project}/sources", body))["id"])

        (rule,) = [
            r for r in yaml.safe_load(INVARIANTS.read_text(encoding="utf-8")) if r["invariant_id"] == INVARIANT_ID
        ]
        registered = await stack.post(f"/projects/{project}/invariants", {"spec": rule})
        approval_id = registered.get("approval_id")
        if approval_id is None:  # InvariantOut.approval_id (wave4-contracts §3) is filled by the API builder
            async with stack.ctx.database.session() as session:
                approval_id = (
                    await session.execute(
                        select(InvariantSpecRecord.approval_id).where(InvariantSpecRecord.id == registered["id"])
                    )
                ).scalar_one()
        assert approval_id, registered
        await stack.approve(approval_id)  # the owner approves the rule (BD-11)
        out["approvals_decided"].append(ApprovalType.APPROVE_INVARIANT.value)
        await stack.drain()

        spec = {
            "project_id": project,
            "source_ref": source,
            "profile": "compose-pg",
            "actor_profiles": [],
            "allowed_capabilities": ["rest_contract", "store_observation"],
            "strategies": ["boundary_values"],
            "invariants": [INVARIANT_ID],
            "budget": {"max_episodes": 4, "max_actions": 120, "max_wall_seconds": 900},
            "seed": 1,
        }
        campaign = await stack.post(
            f"/projects/{project}/discovery/campaigns", {"idempotency_key": new_id(), "spec": spec}
        )
        async with stack.ctx.database.session() as session:
            row = await session.get(DiscoveryCampaign, campaign["id"])
            assert row is not None
            created_by = row.created_by
        await _approve_build_egress(stack, project, created_by, root, source)
        out["approvals_decided"].append(ApprovalType.ENABLE_DEPENDENCY_EGRESS.value)
        if campaign["status"] == "WAITING_APPROVAL":
            await stack.approve(campaign["pending_approval_id"])
            out["approvals_decided"].append(ApprovalType.START_DISCOVERY.value)

        executor = stack.executor(plugin_entry_points=None)
        for _ in range(12):
            await stack.drain(executor, rounds=50)
            pending = await _pending_approvals(stack, project)
            if not pending:
                break
            for approval_id, kind in pending:
                assert kind in (ApprovalType.LAUNCH_PLAN, ApprovalType.ENABLE_DEPENDENCY_EGRESS), kind
                await stack.approve(approval_id)  # the owner reviews the handed-off plan
                out["approvals_decided"].append(kind.value)
        out["seconds"] = round(time.monotonic() - started, 1)
        out["campaign"] = await stack.get(f"/discovery/campaigns/{campaign['id']}")
        out["findings"] = list((await stack.get(f"/discovery/campaigns/{campaign['id']}/findings?limit=100"))["items"])
        async with stack.ctx.database.session() as session:
            runs = list(
                (
                    await session.execute(
                        select(Run).where(Run.project_id == project, Run.kind == RunKind.DISCOVERY_VERIFY)
                    )
                ).scalars()
            )
            out["verify_runs"] = [
                {
                    "id": run.id,
                    "case_id": run.case_id,
                    "status": run.status,
                    "verdict": run.verdict,
                    "verification": run.verification,
                    "limitations": list((run.report or {}).get("limitations") or []),
                    "explain": await stack.explain(run.id),
                }
                for run in runs
            ]
        async with stack.ctx.database.session() as session:
            out["capsules"] = {
                str(run_id): str(capsule_id)
                for capsule_id, run_id in (await session.execute(select(Capsule.id, Capsule.run_id))).all()
            }
        out["replays"] = []
        for finding in out["findings"]:
            if finding["status"] != FindingStatus.VERIFIED_DEFECT.value or not finding.get("capsule_id"):
                continue
            # BD-18: the verified finding's own capsule replays model-free on the authorized source.
            replay = await stack.post(
                f"/capsules/{finding['capsule_id']}/replays", {"source_id": source, "idempotency_key": new_id()}
            )
            for _ in range(12):
                await stack.drain(executor, rounds=50)
                async with stack.ctx.database.session() as session:
                    current = await session.get(Run, replay["id"])
                    assert current is not None
                    waiting = current.status == RunStatus.WAITING_APPROVAL
                if not waiting:
                    break
                for approval_id, kind in await _pending_approvals(stack, project):
                    await stack.approve(approval_id)  # the owner approves the replay's build/launch
                    out["approvals_decided"].append(f"replay:{kind.value}")
            async with stack.ctx.database.session() as session:
                replayed = await session.get(Run, replay["id"])
                assert replayed is not None
                out["replays"].append(
                    {
                        "finding_id": finding["id"],
                        "capsule_id": finding["capsule_id"],
                        "status": replayed.status,
                        "verdict": replayed.verdict,
                        "explain": await stack.explain(replayed.id),
                    }
                )
        out["leftover_containers"] = _containers(f"{LABEL}={executor_id}")
    return out


@pytest.fixture(scope="module")
def outcome() -> Iterator[dict[str, Any]]:
    reason = _docker_ready()
    if reason is not None:
        pytest.skip(reason)
    root = Path(tempfile.mkdtemp(prefix="bcw4n"))
    executor_id = f"bctest-w4n-{new_id()[-10:]}"
    result: dict[str, Any] = {}
    try:
        repo = make_demo_repo(root / "repo")
        with pytest.MonkeyPatch.context() as mp:
            mp.setenv("BUGCLONE_ENGINE_IMAGE", ENGINE_IMAGE)
            mp.setenv("BUGCLONE_HOME", str(root / "env-home"))
            for name in ("BUGCLONE_ENGINE_BIN", "BUGCLONE_WORKER_ID", "BUGCLONE_DATABASE_URL"):
                mp.delenv(name, raising=False)
            try:
                result = asyncio.run(asyncio.wait_for(_scenario(root, repo, executor_id), SCENARIO_TIMEOUT_S))
            except BaseException as exc:  # reported by the test
                result = {"error": exc}
            finally:
                _force_remove(f"{LABEL}={executor_id}")
        yield result
    finally:
        shutil.rmtree(root, ignore_errors=True)


@pytest.mark.req("BD-16", "BD-17", "FR-25", "DT-13", "T-13")
def test_an_aggregate_invariant_finding_is_verified_with_a_passing_negative_control(outcome: dict[str, Any]) -> None:
    if "error" in outcome:
        raise outcome["error"]
    strict = [f for f in outcome["findings"] if f["confidence"] == "strict" and f["invariant_id"] == INVARIANT_ID]
    assert strict, outcome["findings"]
    handed_off = [f for f in strict if f["case_id"]]
    assert handed_off, strict
    assert ApprovalType.LAUNCH_PLAN.value in outcome["approvals_decided"]
    by_case = {r["case_id"]: r for r in outcome["verify_runs"]}
    for finding in handed_off:
        run = by_case[finding["case_id"]]
        assert run["status"] == RunStatus.COMPLETED, run["explain"]
        assert run["verdict"] == Verdict.VERIFIED_REPRODUCTION, run["explain"]
        summary = VerificationSummary.model_validate(run["verification"])
        assert summary.matched_replays >= 3, summary
        assert summary.negative_control == OracleOutcome.PASS.value, (summary, run["limitations"])
        assert finding["status"] == FindingStatus.VERIFIED_DEFECT.value, finding
    for finding in outcome["findings"]:
        if finding["status"] == FindingStatus.VERIFIED_DEFECT.value:
            assert finding["case_id"] in by_case, "VERIFIED_DEFECT only through a DISCOVERY_VERIFY run"
    assert outcome["leftover_containers"] == [], "the campaign and the runs cleaned their sandboxes"
    summary_line: dict[str, Any] = {
        "campaign": {k: outcome["campaign"].get(k) for k in ("status", "episodes_done", "actions_done", "stop_reason")},
        "findings": [
            {k: f.get(k) for k in ("invariant_id", "status", "confidence", "occurrence_count")}
            for f in outcome["findings"]
        ],
        "verify_runs": [
            {
                "verdict": str(r["verdict"]),
                "matched_replays": (r["verification"] or {}).get("matched_replays"),
                "total_replays": (r["verification"] or {}).get("total_replays"),
                "negative_control": (r["verification"] or {}).get("negative_control"),
                "negative_control_notes": [n for n in r["limitations"] if "negative control" in n.lower()],
            }
            for r in outcome["verify_runs"]
        ],
        "approvals_decided": outcome["approvals_decided"],
        "seconds": outcome["seconds"],
    }
    print("E2E-SUMMARY", json.dumps(summary_line, sort_keys=True))


@pytest.mark.req("BD-18", "DT-13", "BD-24")
def test_a_verified_finding_replays_from_the_capsule_of_its_verification_run(outcome: dict[str, Any]) -> None:
    """BD-18 at stack level: the VERIFIED_DEFECT finding names the capsule its DISCOVERY_VERIFY run packaged,
    and that capsule replays in fresh sandboxes to VERIFIED_REPRODUCTION without a model (BD-24)."""
    if "error" in outcome:
        raise outcome["error"]
    verified = [f for f in outcome["findings"] if f["status"] == FindingStatus.VERIFIED_DEFECT.value]
    assert verified, outcome["findings"]
    by_case = {r["case_id"]: r for r in outcome["verify_runs"]}
    for finding in verified:
        assert finding["capsule_id"], finding
        verify_run = by_case[finding["case_id"]]
        assert outcome["capsules"].get(verify_run["id"]) == finding["capsule_id"], "the verification run's capsule"
    assert len(outcome["replays"]) == len(verified)
    for replay in outcome["replays"]:
        assert replay["status"] == RunStatus.COMPLETED, replay["explain"]
        assert replay["verdict"] == Verdict.VERIFIED_REPRODUCTION, replay["explain"]
