# SPDX-License-Identifier: Apache-2.0
"""List endpoints issue a bounded number of SQL statements, whatever the page size (Master §19.7).

The §19.7 operational target (metadata and queue read p95 <= 500 ms at 50 concurrent clients) failed
on the list endpoints first: every listed case ran its own artifact-count query and every listed run
its own usage query (N+1). These tests pin the statement count of one list request so that a page of
20 items costs the same number of round trips as a page of 2.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from sqlalchemy import event

from bugclone_api.db.models import UsageCounter
from bugclone_api.services import runs as run_service


async def _statements(env: Any, request: Callable[[], Awaitable[Any]]) -> tuple[Any, int]:
    """Run ``request`` and count the SQL statements the API executed meanwhile."""
    count = 0

    def on_execute(*_args: Any) -> None:
        nonlocal count
        count += 1

    engine = env.state.db.engine.sync_engine
    event.listen(engine, "before_cursor_execute", on_execute)
    try:
        response = await request()
    finally:
        event.remove(engine, "before_cursor_execute", on_execute)
    return response, count


async def _project_with(env: Any, cases: int) -> tuple[str, list[str], list[str]]:
    project = await env.create_project(name=f"Lists {cases}")
    case_ids: list[str] = []
    run_ids: list[str] = []
    for index in range(cases):
        case = await env.create_case(project["id"], title=f"Case {index}")
        run = await env.create_run(case["id"], f"run-{index}")
        case_ids.append(case["id"])
        run_ids.append(run["id"])
    async with env.tx() as session:  # usage rows make the per-run usage lookup visible in the output
        for run_id in run_ids:
            await session.merge(UsageCounter(run_id=run_id, metric=run_service.USAGE_CANDIDATES, used=2, limit_value=7))
    return project["id"], case_ids, run_ids


@pytest.mark.req("FP-27", "NFR-02")
async def test_case_list_statements_do_not_grow_with_the_page(env) -> None:
    small, _, _ = await _project_with(env, 2)
    large, large_cases, _ = await _project_with(env, 6)
    get = env.client.get
    few_resp, few = await _statements(env, lambda: get(f"/api/v1/projects/{small}/cases", headers=env.owner.headers))
    many_resp, many = await _statements(env, lambda: get(f"/api/v1/projects/{large}/cases", headers=env.owner.headers))
    assert few_resp.status_code == many_resp.status_code == 200
    assert len(many_resp.json()["items"]) == len(large_cases)
    assert many == few, f"case list ran {few} statements for 2 cases and {many} for 6"


@pytest.mark.req("FP-27", "NFR-02")
async def test_run_lists_statements_do_not_grow_with_the_page(env) -> None:
    small, _, _ = await _project_with(env, 2)
    large, _, large_runs = await _project_with(env, 6)
    get = env.client.get
    for template in ("/api/v1/projects/{p}/runs", "/api/v1/projects/{p}/runs?status=QUEUED"):
        few_resp, few = await _statements(env, lambda t=template: get(t.format(p=small), headers=env.owner.headers))
        many_resp, many = await _statements(env, lambda t=template: get(t.format(p=large), headers=env.owner.headers))
        assert few_resp.status_code == many_resp.status_code == 200, many_resp.text
        items = many_resp.json()["items"]
        assert {i["id"] for i in items} == set(large_runs)
        assert all(i["budget"]["candidate_runs"] == 2 and i["budget"]["candidate_limit"] == 7 for i in items)
        assert many == few, f"{template} ran {few} statements for 2 runs and {many} for 6"


@pytest.mark.req("FP-27", "NFR-02")
async def test_case_run_list_statements_do_not_grow_with_the_page(env) -> None:
    project = await env.create_project(name="Case runs")
    case = await env.create_case(project["id"])
    url = f"/api/v1/cases/{case['id']}/runs"
    await env.create_run(case["id"], "only-1")
    _, one = await _statements(env, lambda: env.client.get(url, headers=env.owner.headers))
    for index in range(4):
        await env.create_run(case["id"], f"more-{index}")
    resp, five = await _statements(env, lambda: env.client.get(url, headers=env.owner.headers))
    assert resp.status_code == 200 and len(resp.json()["items"]) == 5
    assert five == one, f"case run list ran {one} statements for 1 run and {five} for 5"
