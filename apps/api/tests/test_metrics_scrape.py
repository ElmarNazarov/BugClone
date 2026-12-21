# SPDX-License-Identifier: Apache-2.0
"""Metric names aligned with GAP-03 / DEC-013 and the Prometheus scrape token (INTERFACES 8; NFR-16)."""

from __future__ import annotations

import re

import pytest

from bugclone_api.services import workers as worker_service
from bugclone_domain.enums import Scope

SCRAPE = "s" * 20 + "0123456789abcdef"  # synthetic, 36 characters


def _names(body: str) -> set[str]:
    return {m.group(1) for m in re.finditer(r"^([a-z_]+)(?:\{|\s)", body, re.MULTILINE)}


@pytest.mark.req("NFR-16", "FR-44")
async def test_api_metrics_use_the_operator_guide_names(env) -> None:
    await env.create_run((await env.create_case((await env.create_project())["id"]))["id"])
    async with env.tx() as session:
        await worker_service.heartbeat(
            session, worker_id="bctest-metrics-worker", pool_id="default", kind="local", capabilities=[]
        )
    response = await env.client.get("/metrics", headers=env.owner.headers)
    assert response.status_code == 200
    names = _names(response.text)
    assert {"bugclone_queue_depth", "bugclone_worker_heartbeat_age_seconds"} <= names
    assert re.search(r"^bugclone_queue_depth 1\.0$", response.text, re.MULTILINE)
    assert 'bugclone_worker_heartbeat_age_seconds{worker_id="bctest-metrics-worker"}' in response.text
    assert "bugclone_runs_in_progress" in names
    assert "bugclone_runs" not in names, "the run gauge never shares the worker's bugclone_runs family"
    assert "bugclone_http_requests_total" in names
    # Counters are exposed with the _total suffix (the operator-guide convention).
    counters = set(re.findall(r"^# TYPE (\S+) counter$", response.text, re.MULTILINE))
    assert counters == {"bugclone_http_requests_total", "bugclone_authz_denials_total", "bugclone_rate_limited_total"}


@pytest.mark.req("NFR-16", "FR-46")
@pytest.mark.security
async def test_scrape_token_opens_metrics_only(make_env, code) -> None:
    async with make_env(metrics_token=SCRAPE) as env:
        scraped = await env.client.get("/metrics", headers={"Authorization": f"Bearer {SCRAPE}"})
        assert scraped.status_code == 200 and "bugclone_queue_depth" in scraped.text
        assert SCRAPE not in scraped.text
        for path in ("/api/v1/me", "/api/v1/projects"):
            elsewhere = await env.client.get(path, headers={"Authorization": f"Bearer {SCRAPE}"})
            assert elsewhere.status_code == 401, path
        wrong = await env.client.get("/metrics", headers={"Authorization": f"Bearer {SCRAPE[:-1]}x"})
        assert wrong.status_code == 401 and code(wrong) == "UNAUTHENTICATED"
        basic = await env.client.get("/metrics", headers={"Authorization": f"Basic {SCRAPE}"})
        assert basic.status_code == 401
        assert (await env.client.get("/metrics", headers=env.owner.headers)).status_code == 200, "admin still works"
        developer = await env.user("metrics-dev", scopes=frozenset({Scope.CASE_READ}))
        assert (await env.client.get("/metrics", headers=developer.headers)).status_code == 403


@pytest.mark.req("NFR-16", "FR-46")
@pytest.mark.security
async def test_scrape_token_file_is_reread_and_weak_tokens_are_refused(make_env, tmp_path) -> None:
    token_file = tmp_path / "metrics.token"
    token_file.write_text(SCRAPE + "\n", encoding="utf-8")
    async with make_env(metrics_token_file=token_file) as env:
        ok = await env.client.get("/metrics", headers={"Authorization": f"Bearer {SCRAPE}"})
        assert ok.status_code == 200
        rotated = "r" * 40
        token_file.write_text(rotated, encoding="utf-8")
        old = await env.client.get("/metrics", headers={"Authorization": f"Bearer {SCRAPE}"})
        assert old.status_code == 401
        assert (await env.client.get("/metrics", headers={"Authorization": f"Bearer {rotated}"})).status_code == 200
        token_file.write_text("short", encoding="utf-8")
        weak = await env.client.get("/metrics", headers={"Authorization": "Bearer short"})
        assert weak.status_code == 401, "a too short token file disables token scraping"
        token_file.unlink()
        gone = await env.client.get("/metrics", headers={"Authorization": f"Bearer {rotated}"})
        assert gone.status_code == 401


@pytest.mark.req("NFR-16")
def test_inline_scrape_token_must_be_strong(tmp_path) -> None:
    from pydantic import ValidationError

    from bugclone_api.settings import Settings

    with pytest.raises(ValidationError):
        Settings(home=tmp_path, metrics_token="too-short")
    assert Settings(home=tmp_path, metrics_token=SCRAPE).metrics_token is not None
