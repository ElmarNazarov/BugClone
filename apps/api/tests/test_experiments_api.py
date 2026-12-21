# SPDX-License-Identifier: Apache-2.0
"""Experiments (FP-13, FR-33): validation, RBAC, idempotency, queueing via the outbox, cancellation and
worker-side result recording."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from bugclone_api.db.models import AuditEvent, OutboxMessage
from bugclone_api.services import experiments
from bugclone_domain.enums import Role, RunStatus
from bugclone_domain.models.platform import AttemptSummary, ExperimentResult


def _body(key: str, **extra: object) -> dict[str, object]:
    return {"kind": "flaky_repeat", "attempts": 3, "seeds": [1, 2], "idempotency_key": key, **extra}


@pytest.mark.req("FP-13", "FR-33")
async def test_experiment_is_queued_idempotently(env, code) -> None:
    project = await env.create_project()
    case = await env.create_case(project["id"])
    url = f"/api/v1/cases/{case['id']}/experiments"
    created = await env.client.post(url, json=_body("e-1"), headers=env.owner.headers)
    assert created.status_code == 202, created.text
    experiment = created.json()
    assert experiment["status"] == "QUEUED" and experiment["result"] is None
    assert created.headers["location"] == f"/api/v1/experiments/{experiment['id']}"
    again = await env.client.post(url, json=_body("e-1"), headers=env.owner.headers)
    assert again.status_code == 200 and again.json()["id"] == experiment["id"]
    conflict = await env.client.post(url, json=_body("e-1", attempts=4), headers=env.owner.headers)
    assert conflict.status_code == 409 and code(conflict) == "IDEMPOTENCY_CONFLICT"

    async with env.session() as session:
        events = (
            (await session.execute(select(OutboxMessage).where(OutboxMessage.event_type == experiments.START_EVENT)))
            .scalars()
            .all()
        )
        assert len(events) == 1
        assert events[0].payload["experiment_id"] == experiment["id"]
        assert events[0].payload["spec"]["attempts"] == 3
        audited = await session.scalar(
            select(AuditEvent.id).where(AuditEvent.operation == "experiment.create").limit(1)
        )
    assert audited is not None
    listed = await env.client.get(url, headers=env.owner.headers)
    assert [e["id"] for e in listed.json()["items"]] == [experiment["id"]]


@pytest.mark.req("FP-13")
@pytest.mark.parametrize(
    "extra",
    [
        {"kind": "cross_browser", "browsers": ["chromium"]},
        {"kind": "fault_injection"},
        {"kind": "flaky_repeat", "fault_profile": {"latency_ms": 50}},
        {"kind": "flaky_repeat", "browsers": ["chromium", "firefox"]},
        {"attempts": 1, "seeds": [1, 2]},
        {"seeds": [3, 3]},
        {"attempts": 0},
        {"attempts": 101},
        {"kind": "rain_dance"},
    ],
)
async def test_experiment_validation(env, code, extra) -> None:
    project = await env.create_project()
    case = await env.create_case(project["id"])
    response = await env.client.post(
        f"/api/v1/cases/{case['id']}/experiments", json=_body("v", **extra), headers=env.owner.headers
    )
    assert response.status_code == 422, response.text
    assert code(response) == "VALIDATION_FAILED"


@pytest.mark.req("FP-13", "NFR-15")
@pytest.mark.security
async def test_experiment_rbac_and_active_limit(env, code) -> None:
    project = await env.create_project()
    case = await env.create_case(project["id"])
    url = f"/api/v1/cases/{case['id']}/experiments"
    reviewer = await env.user("reviewer")
    await env.add_member(project["id"], reviewer.id, Role.REVIEWER)
    denied = await env.client.post(url, json=_body("r"), headers=reviewer.headers)
    assert denied.status_code == 403 and code(denied) == "FORBIDDEN"
    developer = await env.user("dev")
    await env.add_member(project["id"], developer.id, Role.DEVELOPER)
    ids = []
    for index in range(experiments.MAX_ACTIVE_PER_CASE):
        response = await env.client.post(url, json=_body(f"d-{index}"), headers=developer.headers)
        assert response.status_code == 202
        ids.append(response.json()["id"])
    over = await env.client.post(url, json=_body("d-over"), headers=developer.headers)
    assert over.status_code == 409 and code(over) == "CONFLICT"
    readable = await env.client.get(f"/api/v1/experiments/{ids[0]}", headers=reviewer.headers)
    assert readable.status_code == 200
    cannot_cancel = await env.client.post(f"/api/v1/experiments/{ids[0]}/cancel", headers=reviewer.headers)
    assert cannot_cancel.status_code == 403
    outsider = await env.user("outsider")
    hidden = await env.client.get(f"/api/v1/experiments/{ids[0]}", headers=outsider.headers)
    assert hidden.status_code == 404 and code(hidden) == "NOT_FOUND"
    missing = await env.client.get("/api/v1/experiments/01J00000000000000000000000", headers=env.owner.headers)
    assert missing.status_code == 404


@pytest.mark.req("FP-13", "FR-33")
async def test_cancel_and_worker_results(env, code) -> None:
    project = await env.create_project()
    case = await env.create_case(project["id"])
    url = f"/api/v1/cases/{case['id']}/experiments"
    queued = (await env.client.post(url, json=_body("c-1"), headers=env.owner.headers)).json()
    cancelled = await env.client.post(f"/api/v1/experiments/{queued['id']}/cancel", headers=env.owner.headers)
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "CANCELLED"
    twice = await env.client.post(f"/api/v1/experiments/{queued['id']}/cancel", headers=env.owner.headers)
    assert twice.status_code == 409

    running = (await env.client.post(url, json=_body("c-2"), headers=env.owner.headers)).json()
    async with env.tx() as session:
        await experiments.mark_running(session, running["id"])
        await experiments.record_attempt(
            session, running["id"], AttemptSummary(attempt=1, seed=1, outcome="MATCH", duration_ms=40)
        )
    partial = (await env.client.get(f"/api/v1/experiments/{running['id']}", headers=env.owner.headers)).json()
    assert partial["status"] == "SEARCHING"
    assert partial["result"]["strict_verdict"] == "PENDING" and partial["result"]["sample_count"] == 1
    async with env.tx() as session:
        await experiments.record_attempt(
            session, running["id"], AttemptSummary(attempt=1, seed=1, outcome="MATCH", duration_ms=40)
        )
        await experiments.record_attempt(
            session, running["id"], AttemptSummary(attempt=2, seed=2, outcome="NO_MATCH", duration_ms=55)
        )
        with pytest.raises(Exception, match="out of range"):
            await experiments.record_attempt(session, running["id"], AttemptSummary(attempt=9, outcome="MATCH"))
    async with env.tx() as session:
        await experiments.finish(
            session,
            running["id"],
            ExperimentResult(
                experiment_id=running["id"],
                case_id=case["id"],
                kind="flaky_repeat",
                profile_fingerprint="sha256:" + "0" * 64,
                strict_verdict="FLAKY",
                match_count=1,
                sample_count=99,
                confidence_interval=(0.1, 0.9),
            ),
        )
    done = (await env.client.get(f"/api/v1/experiments/{running['id']}", headers=env.owner.headers)).json()
    assert done["status"] == "COMPLETED"
    result = done["result"]
    assert result["strict_verdict"] == "FLAKY"
    assert result["sample_count"] == 2, "stored attempts are authoritative"
    assert [a["outcome"] for a in result["attempts"]] == ["MATCH", "NO_MATCH"]
    finished = await env.client.post(f"/api/v1/experiments/{running['id']}/cancel", headers=env.owner.headers)
    assert finished.status_code == 409
    completed = await env.client.get(url, params={"status": RunStatus.COMPLETED.value}, headers=env.owner.headers)
    assert [e["id"] for e in completed.json()["items"]] == [running["id"]]
    async with env.session() as session:
        cancel_events = (
            (await session.execute(select(OutboxMessage).where(OutboxMessage.event_type == experiments.CANCEL_EVENT)))
            .scalars()
            .all()
        )
    assert len(cancel_events) == 1
