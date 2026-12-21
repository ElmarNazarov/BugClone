# SPDX-License-Identifier: Apache-2.0
"""Background writers must not turn a user's command into a spurious ``409 VERSION_CONFLICT``.

The analysis worker records its result (analysis row and case state) while the user submits a plan
or starts a run. Each test reproduces the interleaving deterministically: the API request has read
the row, the worker commits ``record_result`` in its own transaction, then the request writes.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from sqlalchemy import select

from bugclone_api.db.models import Analysis, Case, OutboxMessage
from bugclone_api.services import analysis as analysis_service
from bugclone_api.services import runs as run_service
from bugclone_domain.enums import CaseState
from bugclone_domain.models.evidence import AnalysisResult, MissingInput

REPO_ROOT = Path(__file__).resolve().parents[3]
ORACLE = REPO_ROOT / "examples" / "demo-api" / "oracle.yaml"


def _plan(case_id: str, plan_id: str = "race-plan") -> dict[str, Any]:
    return {
        "plan_id": plan_id,
        "case_id": case_id,
        "oracle": yaml.safe_load(ORACLE.read_text(encoding="utf-8")),
        "fixture_strategy": {"data_mode": "synthetic_only", "root_tables": ["public.invoice_lines"]},
        "provenance": {"planner": "human"},
    }


async def _running_analysis(env: Any) -> tuple[dict[str, Any], str]:
    """A case whose analysis the worker has picked up (RUNNING) but not finished."""
    project = await env.create_project()
    case = await env.create_case(project["id"])
    queued = await env.client.post(f"/api/v1/cases/{case['id']}/analyze", headers=env.owner.headers)
    assert queued.status_code == 202, queued.text
    async with env.tx() as session:
        job = (
            (await session.execute(select(OutboxMessage).where(OutboxMessage.event_type == "case.analyze")))
            .scalars()
            .one()
        )
        analysis_id = str(job.payload["analysis_id"])
        row = await session.get(Analysis, analysis_id)
        assert row is not None
        row.status = analysis_service.RUNNING
    return case, analysis_id


async def _worker_records_result(env: Any, case_id: str, analysis_id: str) -> None:
    """What the orchestrator's ``case.analyze`` handler commits when the analysis ends (no plan)."""
    async with env.tx() as session:
        await analysis_service.record_result(
            session,
            analysis_id=analysis_id,
            result=AnalysisResult(
                case_id=case_id,
                missing_inputs=[MissingInput(field="steps", question="Which invoice line?", blocking=False)],
                verdict_hint="NEEDS_INPUT",
            ),
        )


async def _versions(env: Any, case_id: str, analysis_id: str) -> tuple[Case, Analysis]:
    """Committed rows, detached with their loaded values (the session is closed afterwards)."""
    async with env.session() as session:
        case = await session.get(Case, case_id)
        row = await session.get(Analysis, analysis_id)
        assert case is not None and row is not None
        session.expunge_all()
        return case, row


@pytest.mark.req("FR-19", "FR-39")
async def test_plan_submission_survives_an_analysis_result_recorded_meanwhile(
    env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    case, analysis_id = await _running_analysis(env)
    real_submit = analysis_service.submit_plan
    read: list[Any] = []  # keeps the row the request read in its identity map

    async def racing_submit(session: Any, **kwargs: Any) -> Any:
        # The request reads the analysis row (version N), then the worker commits its result (N+1).
        read.append(await analysis_service.latest(session, kwargs["case"].id))
        await _worker_records_result(env, case["id"], analysis_id)
        return await real_submit(session, **kwargs)

    monkeypatch.setattr(analysis_service, "submit_plan", racing_submit)
    response = await env.client.post(
        f"/api/v1/cases/{case['id']}/plans", json={"plan": _plan(case["id"])}, headers=env.owner.headers
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["plan"]["plan_id"] == "race-plan" and body["plan_approval_id"]
    assert body["status"] == "DONE", "the worker's result is kept, not rolled back"

    stored_case, row = await _versions(env, case["id"], analysis_id)
    plan = await _plan_record(env, case["id"])
    assert row.status == analysis_service.DONE and row.verdict_hint == "NEEDS_INPUT"
    assert row.plan_id == plan
    assert stored_case.state == CaseState.READY


async def _plan_record(env: Any, case_id: str) -> str:
    async with env.session() as session:
        record = await analysis_service.latest_plan(session, case_id)
        assert record is not None
        return str(record.id)


@pytest.mark.req("FR-39")
async def test_run_start_survives_an_analysis_result_recorded_meanwhile(
    env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    case, analysis_id = await _running_analysis(env)
    real_enqueue = run_service.enqueue

    async def racing_enqueue(session: Any, **kwargs: Any) -> Any:
        # The request has read the case; the worker moves it DRAFT -> READY before the run is stored.
        await _worker_records_result(env, case["id"], analysis_id)
        return await real_enqueue(session, **kwargs)

    monkeypatch.setattr(run_service, "enqueue", racing_enqueue)
    response = await env.client.post(
        f"/api/v1/cases/{case['id']}/runs", json={"idempotency_key": "race-run"}, headers=env.owner.headers
    )
    assert response.status_code == 202, response.text
    run_id = response.json()["id"]

    stored_case, row = await _versions(env, case["id"], analysis_id)
    assert row.status == analysis_service.DONE
    assert (stored_case.state, stored_case.latest_run_id) == (CaseState.IN_PROGRESS, run_id)
    assert stored_case.version >= case["version"] + 2, "both writers bumped the case version"


@pytest.mark.req("FR-19", "FR-39")
async def test_a_late_analysis_result_keeps_the_submitted_plan_and_the_started_run(env: Any) -> None:
    case, analysis_id = await _running_analysis(env)
    submitted = await env.client.post(
        f"/api/v1/cases/{case['id']}/plans", json={"plan": _plan(case["id"])}, headers=env.owner.headers
    )
    assert submitted.status_code == 201, submitted.text
    started = await env.client.post(
        f"/api/v1/cases/{case['id']}/runs", json={"idempotency_key": "late-run"}, headers=env.owner.headers
    )
    assert started.status_code == 202, started.text
    before, _ = await _versions(env, case["id"], analysis_id)

    await _worker_records_result(env, case["id"], analysis_id)

    after, row = await _versions(env, case["id"], analysis_id)
    assert row.status == analysis_service.DONE
    assert row.plan_id == await _plan_record(env, case["id"]), "a result without a plan keeps the submitted one"
    assert after.state == CaseState.IN_PROGRESS and after.latest_run_id == started.json()["id"]
    assert after.version == before.version, "no case transition, no version bump"


@pytest.mark.req("FR-39")
async def test_an_edit_from_a_stale_case_version_is_still_a_conflict(env: Any, code: Any) -> None:
    case, analysis_id = await _running_analysis(env)
    await _worker_records_result(env, case["id"], analysis_id)
    stale = await env.client.patch(
        f"/api/v1/cases/{case['id']}",
        json={"expected_version": case["version"], "title": "Edited from a stale page"},
        headers=env.owner.headers,
    )
    assert stale.status_code == 409
    assert code(stale) == "VERSION_CONFLICT"
