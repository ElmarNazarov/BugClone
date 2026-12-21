# SPDX-License-Identifier: Apache-2.0
"""Workers/pools administration, capability reporting, case analysis and run reports (FR-46, FR-08, FR-35)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select, update

from bugclone_api.db.models import OutboxMessage, Worker
from bugclone_api.services import analysis, workers
from bugclone_api.services import runs as run_service
from bugclone_api.services._common import utcnow
from bugclone_domain.enums import ConfidenceClass, FactKind, RunStatus, Verdict
from bugclone_domain.models.evidence import AnalysisResult, Hypothesis, MissingInput, Observation

from .conftest import make_ports


@pytest.mark.req("FR-46")
async def test_worker_health_and_pools_are_reported_to_operators(env) -> None:
    async with env.tx() as session:
        await workers.heartbeat(
            session, worker_id="w-1", pool_id="local", kind="runner", capabilities=["docker", "playwright"]
        )
        await workers.heartbeat(session, worker_id="w-2", pool_id="local", kind="runner", capabilities=["docker"])
        await session.execute(
            update(Worker).where(Worker.id == "w-2").values(last_heartbeat_at=utcnow() - timedelta(minutes=10))
        )
    listed = await env.client.get("/api/v1/admin/workers", headers=env.owner.headers)
    assert listed.status_code == 200
    states = {w["id"]: w["state"] for w in listed.json()}
    assert states == {"w-1": "healthy", "w-2": "unhealthy"}
    pools = await env.client.get("/api/v1/worker-pools", headers=env.owner.headers)
    assert [p["pool_id"] for p in pools.json()] == ["local"]
    health = await env.client.get("/api/v1/worker-pools/local/health", headers=env.owner.headers)
    assert health.status_code == 200
    assert len(health.json()["workers"]) == 2
    missing = await env.client.get("/api/v1/worker-pools/nope/health", headers=env.owner.headers)
    assert missing.status_code == 404
    async with env.session() as session:
        assert await workers.healthy_worker_count(session, unhealthy_after_s=60) == 1


@pytest.mark.req("FR-46", "FR-48")
async def test_capabilities_report_missing_components_honestly(make_env) -> None:
    async with make_env(ports=make_ports(store=False, validator=False)) as env:
        response = await env.client.get("/api/v1/capabilities", headers=env.owner.headers)
        assert response.status_code == 200
        components = {c["component"]: c for c in response.json()["components"]}
        assert components["artifact-store"]["level"] == "blocked"
        assert components["artifact-store"]["remediation"]
        assert components["upload-validator"]["level"] == "blocked"
        assert components["privacy-scanner"]["level"] == "supported"
        assert components["metadata-db"]["level"] == "supported"
        assert components["oidc"]["level"] == "unsupported"
        adapters = await env.client.get("/api/v1/adapters", headers=env.owner.headers)
        assert adapters.status_code == 200 and adapters.json() == []


@pytest.mark.req("FR-08", "FR-09")
async def test_case_analysis_round_trip(env) -> None:
    project = await env.create_project()
    case = await env.create_case(project["id"])
    queued = await env.client.post(f"/api/v1/cases/{case['id']}/analyze", headers=env.owner.headers)
    assert queued.status_code == 202
    again = await env.client.post(f"/api/v1/cases/{case['id']}/analyze", headers=env.owner.headers)
    assert again.status_code == 202
    async with env.tx() as session:
        jobs = (
            (await session.execute(select(OutboxMessage).where(OutboxMessage.event_type == "case.analyze")))
            .scalars()
            .all()
        )
        assert len(jobs) == 1
        analysis_id = jobs[0].payload["analysis_id"]
        await analysis.record_result(
            session,
            analysis_id=analysis_id,
            result=AnalysisResult(
                case_id=case["id"],
                observations=[
                    Observation(
                        id="o1",
                        case_id=case["id"],
                        fact_kind=FactKind.REPORTED,
                        text_sanitized="Total shows 0.00",
                        confidence_class=ConfidenceClass.LIKELY,
                    )
                ],
                hypotheses=[Hypothesis(id="h1", case_id=case["id"], statement="discount applied twice")],
                missing_inputs=[MissingInput(field="steps", question="Which coupon was used?")],
            ),
        )
    result = await env.client.get(f"/api/v1/cases/{case['id']}/analysis", headers=env.owner.headers)
    assert result.status_code == 200
    body = result.json()
    assert [o["text_sanitized"] for o in body["observations"]] == ["Total shows 0.00"]
    assert [h["statement"] for h in body["hypotheses"]] == ["discount applied twice"]
    assert body["missing_inputs"][0]["field"] == "steps"
    observations = await env.client.get(f"/api/v1/cases/{case['id']}/observations", headers=env.owner.headers)
    assert len(observations.json()["items"]) == 1
    hypotheses = await env.client.get(f"/api/v1/cases/{case['id']}/hypotheses", headers=env.owner.headers)
    assert len(hypotheses.json()["items"]) == 1
    state = (await env.client.get(f"/api/v1/cases/{case['id']}", headers=env.owner.headers)).json()["state"]
    assert state == "NEEDS_INPUT"


@pytest.mark.req("FR-35", "FR-39")
async def test_run_report_is_available_once_terminal(env, code) -> None:
    project = await env.create_project()
    case = await env.create_case(project["id"])
    run = await env.create_run(case["id"])
    early = await env.client.get(f"/api/v1/runs/{run['id']}/report", headers=env.owner.headers)
    assert early.status_code == 409
    no_dataset = await env.client.get(f"/api/v1/runs/{run['id']}/datasets", headers=env.owner.headers)
    assert no_dataset.status_code == 404
    async with env.tx() as session:
        await run_service.transition(session, run["id"], RunStatus.INGESTING)
        await run_service.transition(session, run["id"], RunStatus.PLANNING)
        await run_service.set_outcome(
            session,
            run["id"],
            verdict=Verdict.NO_REPRODUCTION,
            report={"summary": "not reproduced", "limitations": ["synthetic data only"], "api_key": "s3cr3t"},
        )
        await run_service.transition(session, run["id"], RunStatus.COMPLETED)
    report = await env.client.get(f"/api/v1/runs/{run['id']}/report", headers=env.owner.headers)
    assert report.status_code == 200
    body = report.json()
    assert body["verdict"] == "NO_REPRODUCTION"
    assert body["summary"] == "not reproduced"
    assert body["limitations"] == ["synthetic data only"]
    assert "s3cr3t" not in report.text
    oracle = await env.client.get(f"/api/v1/runs/{run['id']}/oracle-results", headers=env.owner.headers)
    assert oracle.status_code == 200 and oracle.json()["items"] == []
