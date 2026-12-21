# SPDX-License-Identifier: Apache-2.0
"""Wave-3 platform requests: approval status filter of a case, outbox lease renewal / dead-lettering,
scoped (run-less) activities, explicit resume of WAITING_INPUT runs and long-path-safe source snapshots."""

from __future__ import annotations

import os
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select, update

from bugclone_api.db.models import Activity, ActivityReceipt, Approval, AuditEvent, OutboxMessage
from bugclone_api.services import activities, approvals, outbox
from bugclone_api.services import runs as run_service
from bugclone_api.services._common import utcnow
from bugclone_api.snapshots import build_git_snapshot
from bugclone_artifacts import long_path
from bugclone_domain.enums import ActivityState, ApprovalType, Role, RunStatus
from bugclone_domain.errors import NotFoundError, ValidationFailedError
from bugclone_domain.models.approvals import ApprovalScope

FAKE_TOKEN = "bct_" + "A1b2C3d4" * 4


# ------------------------------------------------------------------------------------------ approvals filter
@pytest.mark.req("TH-11", "T-21")
async def test_case_approvals_filter_on_effective_status_and_type(env, code) -> None:
    project = await env.create_project("Filters")
    case = await env.create_case(project["id"])
    async with env.tx() as session:
        pending = await approvals.request(
            session,
            scope=ApprovalScope(
                approval_type=ApprovalType.USE_REFERENCE_DATA,
                project_id=project["id"],
                case_id=case["id"],
                spec_hash="sha256:" + "1" * 64,
                action="use_reference_data",
            ),
            requested_by=env.owner.id,
        )
        stale = await approvals.request(
            session,
            scope=ApprovalScope(
                approval_type=ApprovalType.FETCH_PRIVATE_REPO,
                project_id=project["id"],
                case_id=case["id"],
                spec_hash="sha256:" + "2" * 64,
                action="fetch_private_repo",
            ),
            requested_by=env.owner.id,
        )
        await session.execute(
            update(Approval).where(Approval.id == stale.id).values(expires_at=utcnow() - timedelta(minutes=1))
        )
    url = f"/api/v1/cases/{case['id']}/approvals"
    every = await env.client.get(url, headers=env.owner.headers)
    assert {a["id"] for a in every.json()["items"]} == {pending.id, stale.id}
    live = await env.client.get(url, params={"status": "PENDING"}, headers=env.owner.headers)
    assert [a["id"] for a in live.json()["items"]] == [pending.id]
    expired = await env.client.get(url, params={"status": "EXPIRED"}, headers=env.owner.headers)
    assert [a["id"] for a in expired.json()["items"]] == [stale.id]
    typed = await env.client.get(url, params={"approval_type": "FETCH_PRIVATE_REPO"}, headers=env.owner.headers)
    assert [a["id"] for a in typed.json()["items"]] == [stale.id]
    invalid = await env.client.get(url, params={"status": "MAYBE"}, headers=env.owner.headers)
    assert invalid.status_code == 422
    outsider = await env.user("outsider")
    hidden = await env.client.get(url, params={"status": "PENDING"}, headers=outsider.headers)
    assert hidden.status_code == 404 and code(hidden) == "NOT_FOUND"


# ------------------------------------------------------------------------------------------ outbox
@pytest.mark.req("FR-39", "T-28")
async def test_outbox_claim_renewal_and_dead_letter(env) -> None:
    async with env.tx() as session:
        message = await outbox.add(
            session, event_type="test.long", aggregate_type="test", aggregate_id="agg-1", payload={"n": 1}
        )
    async with env.tx() as session:
        claimed = await outbox.claim(session, worker_id="worker-a", lease_seconds=5, event_types=["test.long"])
    assert [m.id for m in claimed] == [message.id]
    token = claimed[0].claim_token
    first_lease = claimed[0].lease_until
    assert token is not None and first_lease is not None
    async with env.tx() as session:
        assert await outbox.renew_claim(session, message.id, token, lease_seconds=600) is True
        assert await outbox.renew_claim(session, message.id, "not-the-claim", lease_seconds=600) is False
    async with env.session() as session:
        renewed = await session.get(OutboxMessage, message.id)
        assert renewed is not None and renewed.lease_until is not None
        assert renewed.lease_until > first_lease + timedelta(seconds=300)
    async with env.tx() as session:
        with pytest.raises(ValueError):
            await outbox.renew_claim(session, message.id, token, lease_seconds=0)
        assert await outbox.dead_letter(session, message.id, "not-the-claim", "boom") is False
        assert await outbox.dead_letter(session, message.id, token, f"permanent failure {FAKE_TOKEN}") is True
    async with env.session() as session:
        dead = await session.get(OutboxMessage, message.id)
        assert dead is not None and dead.status == outbox.DEAD and dead.claim_token is None
        assert dead.last_error is not None and FAKE_TOKEN not in dead.last_error
        assert dead.attempts == 1, "dead-lettering does not wait for max_attempts"
    async with env.tx() as session:
        assert await outbox.renew_claim(session, message.id, token) is False, "a dead message cannot be renewed"
        assert await outbox.claim(session, worker_id="worker-b", event_types=["test.long"]) == []
        with pytest.raises(NotFoundError):
            await outbox.renew_claim(session, "missing", token)
        with pytest.raises(NotFoundError):
            await outbox.dead_letter(session, "missing", token, "x")


# ------------------------------------------------------------------------------------------ activities
@pytest.mark.req("FR-39", "T-19")
async def test_run_less_activities_use_the_shared_receipts_table(env) -> None:
    project = await env.create_project("Scopes")
    case = await env.create_case(project["id"])
    run = await env.create_run(case["id"])
    scope = f"case:{case['id']}"
    async with env.tx() as session:
        start = await activities.begin(session, scope=scope, type="analysis", logical_key="extract", worker_id="w1")
        assert start.activity.run_id is None and start.activity.scope == scope
        await activities.complete(session, start.activity.id, receipt={"observations": 3})
    async with env.tx() as session:
        again = await activities.begin(session, scope=scope, type="analysis", logical_key="extract", worker_id="w2")
        assert again.already_completed and again.receipt == {"observations": 3}
        receipt = await activities.get_receipt(session, None, "extract", scope=scope)
        assert receipt is not None and receipt.run_id is None
        # The same logical key in a run scope is a different activity.
        run_start = await activities.begin(
            session, run_id=run["id"], type="analysis", logical_key="extract", worker_id="w1"
        )
        assert run_start.activity.scope == f"run:{run['id']}" and not run_start.already_completed
        via_scope = await activities.begin(
            session, scope=f"run:{run['id']}", type="analysis", logical_key="extract", worker_id="w1"
        )
        assert via_scope.resumed and via_scope.activity.id == run_start.activity.id
        await activities.complete(session, run_start.activity.id, receipt={"observations": 1})
        assert (await activities.get_receipt(session, run["id"], "extract")) is not None
    async with env.tx() as session:
        for bad in ("case", "Case:x", "case:", "case:../etc", "x" * 30 + ":" + "y" * 80):
            with pytest.raises(ValidationFailedError):
                await activities.begin(session, scope=bad, type="t", logical_key="k", worker_id="w")
        with pytest.raises(ValidationFailedError):
            await activities.begin(session, run_id=run["id"], scope=scope, type="t", logical_key="k", worker_id="w")
        with pytest.raises(ValidationFailedError):
            await activities.begin(session, type="t", logical_key="k", worker_id="w")
        with pytest.raises(NotFoundError):
            await activities.begin(session, scope="run:missing", type="t", logical_key="k", worker_id="w")
    async with env.tx() as session:
        # Rows written the pre-scope way (run_id only) get the run scope by default.
        session.add(
            Activity(
                run_id=run["id"],
                type="legacy",
                logical_key="legacy:1",
                attempt=1,
                state=ActivityState.RUNNING,
                worker_id="w-old",
            )
        )
    async with env.session() as session:
        legacy = (await session.execute(select(Activity).where(Activity.logical_key == "legacy:1"))).scalar_one()
        assert legacy.scope == f"run:{run['id']}"
        count = (await session.execute(select(func.count()).select_from(ActivityReceipt))).scalar_one()
        assert count == 2


# ------------------------------------------------------------------------------------------ resume
@pytest.mark.req("FR-39", "T-22")
async def test_resume_queues_one_run_resume_per_pause(env, code) -> None:
    project = await env.create_project("Resume")
    case = await env.create_case(project["id"])
    run = await env.create_run(case["id"])
    url = f"/api/v1/runs/{run['id']}/resume"
    not_waiting = await env.client.post(url, json={}, headers=env.owner.headers)
    assert not_waiting.status_code == 409 and code(not_waiting) == "CONFLICT"
    async with env.tx() as session:
        await run_service.transition(session, run["id"], RunStatus.INGESTING)
        await run_service.transition(session, run["id"], RunStatus.WAITING_INPUT, waiting_reason="need a HAR file")
    first = await env.client.post(url, json={"reason": f"HAR attached {FAKE_TOKEN}"}, headers=env.owner.headers)
    assert first.status_code == 202, first.text
    assert first.json()["status"] == "WAITING_INPUT", "the worker performs the transition"
    repeat = await env.client.post(url, headers=env.owner.headers)
    assert repeat.status_code == 202
    async with env.session() as session:
        messages = (
            (await session.execute(select(OutboxMessage).where(OutboxMessage.event_type == "run.resume")))
            .scalars()
            .all()
        )
        assert len(messages) == 1
        payload = messages[0].payload
        assert payload["run_id"] == run["id"] and payload["case_id"] == case["id"]
        assert FAKE_TOKEN not in payload["reason"]
        audits = (await session.execute(select(AuditEvent).where(AuditEvent.operation == "run.resume"))).scalars().all()
        assert len(audits) == 2 and all(a.subject_ref == f"run:{run['id']}" for a in audits)
    reviewer = await env.user("reviewer")
    await env.add_member(project["id"], reviewer.id, Role.REVIEWER)
    denied = await env.client.post(url, headers=reviewer.headers)
    assert denied.status_code == 403 and code(denied) == "FORBIDDEN"
    outsider = await env.user("stranger")
    hidden = await env.client.post(url, headers=outsider.headers)
    assert hidden.status_code == 404 and code(hidden) == "NOT_FOUND"
    missing = await env.client.post("/api/v1/runs/does-not-exist/resume", headers=env.owner.headers)
    assert missing.status_code == 404
    strict = await env.client.post(url, json={"reason": "x", "extra": 1}, headers=env.owner.headers)
    assert strict.status_code == 422


# ------------------------------------------------------------------------------------------ long paths
def _git(repo: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.test"})
    env.update({"GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.test"})
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True, env=env, timeout=60
    ).stdout.strip()


@pytest.mark.req("FR-07", "NFR-17")
@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed on this host")
def test_git_snapshot_below_a_long_home(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "app.py").write_text("print('synthetic')\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-q", "-m", "init")
    out_dir = tmp_path
    while len(str(out_dir)) < 230:
        out_dir = out_dir / ("home-" + "h" * 20)
    out_dir = out_dir / "tmp" / "snapshot-0190f3c2-9d7e-7a51-8c3b-2f7e5d1a6b40"
    try:
        snap = build_git_snapshot(repo, "HEAD", out_dir=out_dir, max_bytes=1024 * 1024)
        assert len(str(out_dir / f"{snap.commit_sha}.tar")) > 260
        assert snap.file_count == 1 and snap.size > 0
        assert long_path(snap.tar_path, force=True).is_file()
    finally:
        shutil.rmtree(long_path(tmp_path / ("home-" + "h" * 20), force=True), ignore_errors=True)


# ------------------------------------------------------------------------------------------ shared DTO fields
@pytest.mark.req("NFR-21", "FP-13")
async def test_analysis_status_and_experiment_details_are_served(env) -> None:
    project = await env.create_project("Dto")
    case = await env.create_case(project["id"])
    before = await env.client.get(f"/api/v1/cases/{case['id']}/analysis", headers=env.owner.headers)
    assert before.status_code == 200 and before.json()["status"] is None
    queued = await env.client.post(f"/api/v1/cases/{case['id']}/analyze", headers=env.owner.headers)
    assert queued.status_code == 202 and queued.json()["status"] == "PENDING"
    experiment = await env.client.post(
        f"/api/v1/cases/{case['id']}/experiments",
        json={"kind": "flaky_repeat", "attempts": 3, "idempotency_key": "dto-1"},
        headers=env.owner.headers,
    )
    assert experiment.status_code == 202, experiment.text
    body = experiment.json()
    assert body["kind"] == "flaky_repeat" and body["attempts"] == 3
    assert body["project_id"] == project["id"] and body["finished_at"] is None
