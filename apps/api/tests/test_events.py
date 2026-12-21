# SPDX-License-Identifier: Apache-2.0
"""Run event stream: SSE with Last-Event-ID resume and JSON polling fallback (NFR-04, FR-39, T-01)."""

from __future__ import annotations

import asyncio
import json

import pytest

from bugclone_api.services import runs as run_service
from bugclone_domain.enums import RunStatus


def _parse_sse(text: str) -> list[dict[str, str]]:
    events: list[dict[str, str]] = []
    current: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip():
            if current:
                events.append(current)
                current = {}
            continue
        if line.startswith(":"):
            continue
        name, _, value = line.partition(":")
        current[name] = value.strip()
    if current:
        events.append(current)
    return [e for e in events if "id" in e]


async def _run_with_events(env) -> tuple[str, dict]:
    project = await env.create_project()
    case = await env.create_case(project["id"])
    run = await env.create_run(case["id"])
    async with env.tx() as session:
        await run_service.transition(session, run["id"], RunStatus.INGESTING)
        await run_service.transition(session, run["id"], RunStatus.PLANNING)
    return run["id"], project


@pytest.mark.req("NFR-04", "FR-39")
async def test_json_polling_fallback_pages_by_sequence(env) -> None:
    run_id, _ = await _run_with_events(env)
    url = f"/api/v1/runs/{run_id}/events"
    everything = await env.client.get(url, headers=env.owner.headers)
    assert everything.status_code == 200
    seqs = [e["seq"] for e in everything.json()["items"]]
    assert seqs == [1, 2, 3]
    assert everything.json()["next_cursor"] is None
    first_page = await env.client.get(url, params={"limit": 1}, headers=env.owner.headers)
    assert [e["seq"] for e in first_page.json()["items"]] == [1]
    assert first_page.json()["next_cursor"] == "1"
    resumed = await env.client.get(url, params={"after": 1}, headers=env.owner.headers)
    assert [e["seq"] for e in resumed.json()["items"]] == [2, 3]
    assert resumed.json()["items"][0]["event_type"] == "status_changed"
    assert resumed.json()["items"][0]["state"] == "INGESTING"


@pytest.mark.req("NFR-04", "FR-39")
async def test_sse_resumes_after_last_event_id_and_closes_on_terminal(env) -> None:
    run_id, _ = await _run_with_events(env)

    async def finish_later() -> None:
        await asyncio.sleep(0.3)
        async with env.tx() as session:
            await run_service.transition(session, run_id, RunStatus.FAILED, reason="worker lost")

    finisher = asyncio.create_task(finish_later())
    headers = {**env.owner.headers, "Accept": "text/event-stream", "Last-Event-ID": "2"}
    async with asyncio.timeout(10):
        async with env.client.stream("GET", f"/api/v1/runs/{run_id}/events", headers=headers) as response:
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            body = "".join([chunk async for chunk in response.aiter_text()])
    await finisher
    events = _parse_sse(body)
    assert [int(e["id"]) for e in events] == [3, 4, 5]
    assert events[-1]["event"] == "run_terminal"
    terminal = json.loads(events[-1]["data"])
    assert terminal["payload"]["status"] == "FAILED"

    # a reconnect after the terminal event returns immediately with nothing new
    headers["Last-Event-ID"] = "5"
    async with asyncio.timeout(10):
        late = await env.client.get(f"/api/v1/runs/{run_id}/events", headers=headers)
    assert _parse_sse(late.text) == []


@pytest.mark.req("FR-01", "T-01", "TH-07")
@pytest.mark.security
async def test_sse_of_another_project_is_not_disclosed(env, code) -> None:
    run_id, _ = await _run_with_events(env)
    outsider = await env.user("outsider")
    response = await env.client.get(
        f"/api/v1/runs/{run_id}/events", headers={**outsider.headers, "Accept": "text/event-stream"}
    )
    assert response.status_code == 404
    assert code(response) == "NOT_FOUND"


@pytest.mark.req("NFR-04")
async def test_invalid_last_event_id_is_rejected(env, code) -> None:
    run_id, _ = await _run_with_events(env)
    response = await env.client.get(
        f"/api/v1/runs/{run_id}/events",
        headers={**env.owner.headers, "Accept": "text/event-stream", "Last-Event-ID": "abc"},
    )
    assert response.status_code == 400
    assert code(response) == "INVALID_REQUEST"
