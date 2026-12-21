# SPDX-License-Identifier: Apache-2.0
"""Run lifecycle services: outbox atomicity, terminal immutability, claims, activities, budgets."""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import func, select

from bugclone_api.db.models import Case, OutboxMessage, Run, RunEvent
from bugclone_api.services import activities, outbox
from bugclone_api.services import runs as run_service
from bugclone_domain.enums import DataMode, RunStatus, Stage, Verdict
from bugclone_domain.errors import BudgetExhaustedError, ConflictError, InvalidStateTransition, ValidationFailedError
from bugclone_domain.models.dataset import CandidateMetrics
from bugclone_domain.models.oracle import VerificationSummary


async def _project_case(env) -> tuple[str, str]:
    project = await env.create_project()
    case = await env.create_case(project["id"])
    return project["id"], case["id"]


@pytest.mark.req("FR-39", "T-28")
@pytest.mark.reliability
async def test_run_and_start_message_are_written_in_one_transaction(env) -> None:
    project_id, case_id = await _project_case(env)

    class Crash(RuntimeError):
        pass

    with pytest.raises(Crash):
        async with env.tx() as session:
            await env.direct_run(session, project_id, case_id, "atomic")
            raise Crash("process died before commit")
    async with env.session() as session:
        assert (await session.execute(select(func.count()).select_from(Run))).scalar_one() == 0
        assert (await session.execute(select(func.count()).select_from(OutboxMessage))).scalar_one() == 0

    async with env.tx() as session:
        run_id = await env.direct_run(session, project_id, case_id, "atomic")
    async with env.session() as session:
        message = (
            await session.execute(select(OutboxMessage).where(OutboxMessage.aggregate_id == run_id))
        ).scalar_one()
        assert message.event_type == "run.start"
        assert message.status == "PENDING"
        status = (await session.execute(select(Run.status).where(Run.id == run_id))).scalar_one()
        assert status == RunStatus.QUEUED


@pytest.mark.req("FR-39", "T-28")
async def test_outbox_claim_and_mark_done(env) -> None:
    project_id, case_id = await _project_case(env)
    async with env.tx() as session:
        await env.direct_run(session, project_id, case_id, "o1")
    async with env.tx() as session:
        claimed = await outbox.claim(session, worker_id="w1", event_types=["run.start"])
        assert len(claimed) == 1
        message_id, token = claimed[0].id, claimed[0].claim_token
    async with env.tx() as session:
        assert await outbox.claim(session, worker_id="w2", event_types=["run.start"]) == []
        assert await outbox.mark_done(session, message_id, claim_token="stale-token") is False
        assert await outbox.mark_done(session, message_id, claim_token=token) is True
        assert await outbox.pending_count(session) == 0


@pytest.mark.req("FR-39", "T-22", "G-07")
async def test_terminal_runs_are_immutable(env) -> None:
    project_id, case_id = await _project_case(env)
    async with env.tx() as session:
        run_id = await env.direct_run(session, project_id, case_id, "t1")
        await run_service.transition(session, run_id, RunStatus.INGESTING)
        await run_service.transition(session, run_id, RunStatus.FAILED, reason="adapter crashed")
    async with env.tx() as session:
        with pytest.raises(InvalidStateTransition):
            await run_service.transition(session, run_id, RunStatus.PLANNING)
        with pytest.raises(InvalidStateTransition):
            await run_service.set_outcome(session, run_id, verdict=Verdict.NO_REPRODUCTION)
        with pytest.raises(InvalidStateTransition):
            await run_service.reserve_usage(session, run_id, run_service.USAGE_CANDIDATES)
        with pytest.raises(InvalidStateTransition):
            await run_service.update_progress(session, run_id, stage=Stage.REDUCE, done=1, total=2)
    async with env.session() as session:
        run = await session.get(Run, run_id)
        assert run is not None and run.verdict == Verdict.NOT_EVALUATED and run.finished_at is not None
        events = (
            (await session.execute(select(RunEvent.event_type).where(RunEvent.run_id == run_id).order_by(RunEvent.seq)))
            .scalars()
            .all()
        )
        assert events[-1].value == "run_terminal"
        case_state = (await session.execute(select(Case.state).where(Case.id == case_id))).scalar_one()
        assert case_state.value == "READY"


@pytest.mark.req("FR-26", "TH-17")
async def test_verified_verdict_requires_oracle_evidence(env) -> None:
    project_id, case_id = await _project_case(env)
    async with env.tx() as session:
        run_id = await env.direct_run(session, project_id, case_id, "v1")
        with pytest.raises(ValidationFailedError):
            await run_service.set_outcome(
                session,
                run_id,
                verdict=Verdict.VERIFIED_REPRODUCTION,
                verification=VerificationSummary(
                    matched_replays=1, total_replays=1, verdict=Verdict.VERIFIED_REPRODUCTION
                ),
            )
        await run_service.transition(session, run_id, RunStatus.INGESTING)
        await run_service.transition(session, run_id, RunStatus.PLANNING)
        with pytest.raises(ValidationFailedError):
            await run_service.transition(session, run_id, RunStatus.COMPLETED)


@pytest.mark.req("FR-39", "NFR-05")
@pytest.mark.reliability
async def test_claim_next_hands_each_run_to_exactly_one_worker(env) -> None:
    project_id, case_id = await _project_case(env)
    async with env.tx() as session:
        policy_ids = [await env.direct_run(session, project_id, case_id, f"c{i}") for i in range(3)]
    async with env.tx() as session:
        from bugclone_api.db.models import Project

        project = await session.get(Project, project_id)
        assert project is not None
        project.policy = {**project.policy, "max_concurrent_runs": 10}

    async def claim(worker: str) -> str | None:
        async with env.tx() as session:
            run = await run_service.claim_next(session, worker_id=worker, lease_seconds=60)
            return run.id if run else None

    results = await asyncio.gather(*[claim(f"worker-{i}") for i in range(6)])
    claimed = [r for r in results if r]
    assert sorted(claimed) == sorted(policy_ids)
    assert len(set(claimed)) == len(claimed)


@pytest.mark.req("NFR-05")
async def test_claim_respects_project_concurrency_cap(env) -> None:
    project_id, case_id = await _project_case(env)
    async with env.tx() as session:
        for i in range(3):
            await env.direct_run(session, project_id, case_id, f"cap{i}")
    claimed = []
    for i in range(3):
        async with env.tx() as session:
            run = await run_service.claim_next(session, worker_id=f"w{i}")
            claimed.append(run.id if run else None)
    assert claimed[0] is not None and claimed[1] is not None and claimed[2] is None


@pytest.mark.req("FR-39", "NFR-12", "T-19")
@pytest.mark.reliability
async def test_activity_receipt_survives_worker_crash(env) -> None:
    project_id, case_id = await _project_case(env)
    async with env.tx() as session:
        run_id = await env.direct_run(session, project_id, case_id, "a1")
        await run_service.transition(session, run_id, RunStatus.PROVISIONING)
        await run_service.transition(session, run_id, RunStatus.BASELINE)
        await run_service.transition(session, run_id, RunStatus.SEARCHING)
        spec = await run_service.record_dataset_spec(
            session,
            run_id,
            schema_hash="sha256:" + "1" * 64,
            seed=7,
            generation_mode=DataMode.SYNTHETIC_ONLY,
            generator_version="0.9.0",
        )
        start = await activities.begin(
            session, run_id=run_id, type="candidate_eval", logical_key="cand:abc", worker_id="w1", lease_seconds=60
        )
        await run_service.record_candidate(
            session,
            run_id,
            CandidateMetrics(candidate_hash="abc", origin="synthetic", row_count=3, bytes=10, accepted=True),
            dataset_spec_id=spec.id,
        )
        await activities.complete(session, start.activity.id, receipt={"candidate_hash": "abc", "accepted": True})
    # the worker dies here; a new worker resumes the same logical activity
    async with env.tx() as session:
        resumed = await activities.begin(
            session, run_id=run_id, type="candidate_eval", logical_key="cand:abc", worker_id="w2"
        )
        assert resumed.already_completed is True
        assert resumed.receipt == {"candidate_hash": "abc", "accepted": True}
        with pytest.raises(InvalidStateTransition):
            await run_service.record_candidate(
                session,
                run_id,
                CandidateMetrics(candidate_hash="abc", origin="synthetic", row_count=3, bytes=10, accepted=False),
                dataset_spec_id=spec.id,
            )
    async with env.tx() as session:
        running = await activities.begin(
            session, run_id=run_id, type="candidate_eval", logical_key="cand:def", worker_id="w1", lease_seconds=60
        )
        assert running.already_completed is False
        with pytest.raises(ConflictError):
            await activities.begin(
                session, run_id=run_id, type="candidate_eval", logical_key="cand:def", worker_id="w2"
            )


@pytest.mark.req("NFR-07", "NFR-14", "T-22")
async def test_usage_reservation_is_hard_capped(env) -> None:
    project_id, case_id = await _project_case(env)
    async with env.tx() as session:
        run_id = await env.direct_run(session, project_id, case_id, "budget")
        counter_limit = (await run_service.usage_snapshot(session, run_id))[run_service.USAGE_CANDIDATES][1]
        assert counter_limit == 100.0
        reservation = await run_service.reserve_usage(session, run_id, run_service.USAGE_CANDIDATES, 99)
        assert reservation.used == 99
        await run_service.reserve_usage(session, run_id, run_service.USAGE_CANDIDATES, 1)
        with pytest.raises(BudgetExhaustedError):
            await run_service.reserve_usage(session, run_id, run_service.USAGE_CANDIDATES, 1)
        await run_service.release_usage(session, run_id, run_service.USAGE_CANDIDATES, 5)
        assert (await run_service.usage_snapshot(session, run_id))[run_service.USAGE_CANDIDATES][0] == 95


@pytest.mark.req("FR-39", "T-22")
async def test_cancel_active_run_goes_through_cancelling(env) -> None:
    project_id, case_id = await _project_case(env)
    async with env.tx() as session:
        run_id = await env.direct_run(session, project_id, case_id, "cancel")
        await run_service.transition(session, run_id, RunStatus.INGESTING)
    response = await env.client.post(f"/api/v1/runs/{run_id}/cancel", headers=env.owner.headers)
    assert response.status_code == 200
    assert response.json()["status"] == "CANCELLING"
    async with env.session() as session:
        jobs = (
            (await session.execute(select(OutboxMessage.event_type).where(OutboxMessage.aggregate_id == run_id)))
            .scalars()
            .all()
        )
    assert "run.cancel" in jobs
    async with env.tx() as session:
        await run_service.transition(session, run_id, RunStatus.CANCELLED)
    final = await env.client.get(f"/api/v1/runs/{run_id}", headers=env.owner.headers)
    assert final.json()["status"] == "CANCELLED"
    assert final.json()["verdict"] == "NOT_EVALUATED"


@pytest.mark.req("FR-39")
async def test_retry_creates_a_linked_attempt(env, code) -> None:
    project_id, case_id = await _project_case(env)
    async with env.tx() as session:
        run_id = await env.direct_run(session, project_id, case_id, "retry")
    early = await env.client.post(
        f"/api/v1/runs/{run_id}/retry", json={"reason": "flaky", "idempotency_key": "r1"}, headers=env.owner.headers
    )
    assert early.status_code == 409
    async with env.tx() as session:
        await run_service.transition(session, run_id, RunStatus.FAILED)
    retried = await env.client.post(
        f"/api/v1/runs/{run_id}/retry", json={"reason": "flaky", "idempotency_key": "r1"}, headers=env.owner.headers
    )
    assert retried.status_code == 202, retried.text
    body = retried.json()
    assert body["parent_run_id"] == run_id and body["attempt_no"] == 2 and body["status"] == "QUEUED"
    again = await env.client.post(
        f"/api/v1/runs/{run_id}/retry", json={"reason": "flaky", "idempotency_key": "r1"}, headers=env.owner.headers
    )
    assert again.json()["id"] == body["id"]
