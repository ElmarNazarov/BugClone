# SPDX-License-Identifier: Apache-2.0
"""Idempotent run starts and the Idempotency-Key header (FR-39, NFR-15, T-20)."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select

from bugclone_api.db.models import OutboxMessage, Project, Run
from bugclone_api.services.runs import request_hash
from bugclone_domain.enums import DataMode, RunKind, RunProfile
from bugclone_domain.models.common import Budgets


@pytest.mark.req("FR-39", "NFR-15", "T-20")
async def test_duplicate_run_start_with_same_body_returns_the_same_run(env) -> None:
    project = await env.create_project()
    case = await env.create_case(project["id"])
    first = await env.create_run(case["id"], key="dup")
    second = await env.create_run(case["id"], key="dup")
    assert first["id"] == second["id"]
    async with env.session() as session:
        runs = (await session.execute(select(func.count()).select_from(Run))).scalar_one()
        starts = (
            await session.execute(
                select(func.count()).select_from(OutboxMessage).where(OutboxMessage.event_type == "run.start")
            )
        ).scalar_one()
    assert runs == 1 and starts == 1


@pytest.mark.req("FR-39", "NFR-15", "T-20")
async def test_same_key_different_request_conflicts(env, code) -> None:
    project = await env.create_project()
    case = await env.create_case(project["id"])
    await env.create_run(case["id"], key="k1")
    response = await env.client.post(
        f"/api/v1/cases/{case['id']}/runs",
        json={"idempotency_key": "k1", "budgets": {"max_candidates": 5}},
        headers=env.owner.headers,
    )
    assert response.status_code == 409
    assert code(response) == "IDEMPOTENCY_CONFLICT"


@pytest.mark.req("FR-39", "NFR-15", "T-20")
async def test_concurrent_duplicate_starts_create_one_run(env) -> None:
    project = await env.create_project()
    case = await env.create_case(project["id"])
    responses = await asyncio.gather(
        *[
            env.client.post(
                f"/api/v1/cases/{case['id']}/runs", json={"idempotency_key": "race"}, headers=env.owner.headers
            )
            for _ in range(4)
        ]
    )
    ids = {r.json()["id"] for r in responses if r.status_code == 202}
    assert len(ids) == 1
    assert all(r.status_code in (202, 409) for r in responses)
    async with env.session() as session:
        assert (await session.execute(select(func.count()).select_from(Run))).scalar_one() == 1


@pytest.mark.req("NFR-15", "T-20")
async def test_idempotency_key_header_replays_stored_response(env, code) -> None:
    headers = {**env.owner.headers, "Idempotency-Key": "create-project-1"}
    first = await env.client.post("/api/v1/projects", json={"name": "Once"}, headers=headers)
    assert first.status_code == 201
    replay = await env.client.post("/api/v1/projects", json={"name": "Once"}, headers=headers)
    assert replay.status_code == 201
    assert replay.headers["idempotent-replayed"] == "true"
    assert replay.json() == first.json()
    different = await env.client.post("/api/v1/projects", json={"name": "Other"}, headers=headers)
    assert different.status_code == 409
    assert code(different) == "IDEMPOTENCY_CONFLICT"
    async with env.session() as session:
        assert (await session.execute(select(func.count()).select_from(Project))).scalar_one() == 1

    other_user = await env.user("other")
    isolated = await env.client.post(
        "/api/v1/projects",
        json={"name": "Once"},
        headers={**other_user.headers, "Idempotency-Key": "create-project-1"},
    )
    assert isolated.status_code == 201
    assert isolated.json()["id"] != first.json()["id"]


@pytest.mark.req("NFR-15")
async def test_failed_requests_are_not_stored_under_the_key(env) -> None:
    headers = {**env.owner.headers, "Idempotency-Key": "retry-after-fix"}
    bad = await env.client.post("/api/v1/projects", json={"name": ""}, headers=headers)
    assert bad.status_code == 422
    good = await env.client.post("/api/v1/projects", json={"name": ""}, headers=headers)
    assert good.status_code == 422
    assert "idempotent-replayed" not in good.headers
    invalid_key = await env.client.post(
        "/api/v1/projects", json={"name": "x"}, headers={**env.owner.headers, "Idempotency-Key": "x" * 300}
    )
    assert invalid_key.status_code == 400


async def _retry_when_the_response_completes(env: Any, body: dict[str, Any], key: str) -> list[httpx.Response]:
    """Send a request and repeat it at the moment its last response byte reaches the client."""
    app = env.client._transport.app
    headers = {**env.owner.headers, "Idempotency-Key": key}
    retries: list[httpx.Response] = []

    async def observed(scope: Any, receive: Any, send: Any) -> None:
        async def observing_send(message: Any) -> None:
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                retries.append(await env.client.post("/api/v1/projects", json=body, headers=headers))

        await app(scope, receive, observing_send)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=observed), base_url="http://testserver") as client:
        first = await client.post("/api/v1/projects", json=body, headers=headers)
    return [first, *retries]


@pytest.mark.req("FR-39", "NFR-15", "T-20")
async def test_retry_right_after_the_response_replays_it(env) -> None:
    first, retry = await _retry_when_the_response_completes(env, {"name": "Immediate"}, "immediate-retry")
    assert first.status_code == 201
    assert retry.status_code == 201, retry.text
    assert retry.headers["idempotent-replayed"] == "true"
    assert retry.json() == first.json()


@pytest.mark.req("NFR-15")
async def test_retry_right_after_a_failed_response_is_not_in_progress(env) -> None:
    first, retry = await _retry_when_the_response_completes(env, {"name": ""}, "immediate-failed-retry")
    assert first.status_code == 422
    assert retry.status_code == 422, retry.text


@pytest.mark.req("FR-39", "NFR-15", "T-20")
def test_run_request_hash_covers_profile_data_mode_and_budgets() -> None:
    """Regression for ad55922: the run request hash ignored the profile, data mode and budgets."""
    base = {"case_id": "case-1", "kind": RunKind.REPRODUCE, "params": {"reason": None}}
    hashes = {
        request_hash(**base),
        request_hash(**base, profile=RunProfile.HARDENED),
        request_hash(**base, profile=RunProfile.LOCAL_TRUSTED),
        request_hash(**base, data_mode=DataMode.SYNTHETIC_ONLY),
        request_hash(**base, budgets=Budgets(max_candidates=5)),
    }
    assert len(hashes) == 5
    assert request_hash(**base, profile=RunProfile.HARDENED) == request_hash(**base, profile=RunProfile.HARDENED)


@pytest.mark.req("FR-39", "NFR-15", "T-20")
async def test_same_run_key_with_another_profile_conflicts(env, code) -> None:
    """Regression for ad55922: a retry that changed only the isolation profile replayed the first run."""
    project = await env.create_project()
    case = await env.create_case(project["id"])
    assert case["run_profile"] == "local_trusted"
    await env.create_run(case["id"], key="profile-change")
    response = await env.client.post(
        f"/api/v1/cases/{case['id']}/runs",
        json={"idempotency_key": "profile-change", "profile": "hardened"},
        headers=env.owner.headers,
    )
    assert response.status_code == 409, response.text
    assert code(response) == "IDEMPOTENCY_CONFLICT"


@pytest.mark.req("NFR-15", "T-20")
async def test_idempotency_key_replay_returns_the_stored_status_headers_and_body(env) -> None:
    """Regression for ad55922: the replay is served from the stored record columns (status, headers, body)."""
    headers = {**env.owner.headers, "Idempotency-Key": "replay-columns-1"}
    first = await env.client.post("/api/v1/projects", json={"name": "Replay columns"}, headers=headers)
    assert first.status_code == 201
    replay = await env.client.post("/api/v1/projects", json={"name": "Replay columns"}, headers=headers)
    assert replay.status_code == first.status_code
    assert replay.headers["idempotent-replayed"] == "true"
    assert replay.headers["content-type"] == first.headers["content-type"]
    assert replay.headers["content-length"] == str(len(first.content))
    assert replay.content == first.content
