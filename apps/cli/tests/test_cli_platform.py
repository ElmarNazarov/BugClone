# SPDX-License-Identifier: Apache-2.0
"""Adapters, experiments, integrations, workers, audit, GitHub, invariants and schedules."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from bugclone_domain.enums import ExitCode

NOW = "2026-12-20T00:00:00Z"
MANIFEST = {"kind": "app", "name": "fastapi-postgres", "version": "1.0.0"}
WORKER = {"id": "w1", "pool": "local", "kind": "runner", "state": "healthy", "heartbeat_age_seconds": 1.5}


@pytest.fixture
def project_found(api: respx.MockRouter, payloads: Any) -> None:
    api.get("/projects/p1").mock(return_value=httpx.Response(200, json=payloads.project))


@pytest.mark.req("FR-48", "NFR-26")
def test_adapters_list_and_validate(cli: Any, api: respx.MockRouter, tmp_path: Path, as_json: Any) -> None:
    api.get("/adapters").mock(
        return_value=httpx.Response(200, json=[{"manifest": MANIFEST, "installed": True, "level": "supported"}])
    )
    listed = cli("adapters", "list")
    assert listed.exit_code == 0
    assert "fastapi-postgres" in listed.stdout
    manifest = tmp_path / "adapter.yaml"
    manifest.write_text("kind: app\nname: custom\nversion: 0.1.0\n", encoding="utf-8")
    route = api.post("/adapters/validate").mock(
        return_value=httpx.Response(
            200, json={"manifest": {**MANIFEST, "name": "custom"}, "level": "unsupported", "detail": "missing host"}
        )
    )
    result = cli("adapters", "validate", str(manifest), "--json")
    assert result.exit_code == ExitCode.INFRA_OR_CONFIG  # unsupported adapters are not silently accepted
    assert json.loads(route.calls.last.request.content)["manifest"]["name"] == "custom"
    assert as_json(result)["level"] == "unsupported"


@pytest.mark.req("FR-27", "FR-28")
def test_experiment_run_status_cancel(cli: Any, api: respx.MockRouter, as_json: Any) -> None:
    out = {"id": "e1", "case_id": "c1", "status": "QUEUED", "created_at": NOW}
    create = api.post("/cases/c1/experiments").mock(return_value=httpx.Response(202, json=out))
    result = cli(
        "experiment", "run", "c1", "--kind", "cross-browser", "--browser", "Firefox", "--browser", "webkit", "--json"
    )
    assert result.exit_code == 0, result.stderr
    body = json.loads(create.calls.last.request.content)
    assert body["kind"] == "cross_browser"
    assert body["browsers"] == ["firefox", "webkit"]
    assert body["idempotency_key"]
    api.get("/experiments/e1").mock(return_value=httpx.Response(200, json={**out, "status": "SEARCHING"}))
    assert as_json(cli("experiment", "status", "e1", "--json"))["status"] == "SEARCHING"
    api.post("/experiments/e1/cancel").mock(return_value=httpx.Response(200, json={**out, "status": "CANCELLING"}))
    assert cli("experiment", "cancel", "e1").exit_code == 0
    bad = cli("experiment", "run", "c1", "--kind", "chaos-monkey")
    assert bad.exit_code == ExitCode.INFRA_OR_CONFIG


@pytest.mark.req("FR-45", "NFR-25")
def test_integrations_configure_uses_references(cli: Any, api: respx.MockRouter, project_found: None) -> None:
    route = api.put("/projects/p1/integrations/github").mock(
        return_value=httpx.Response(200, json={"project_id": "p1", "provider": "github", "enabled": True})
    )
    result = cli(
        "integrations",
        "configure",
        "p1",
        "github",
        "--secret-ref",
        "env:GITHUB_TOKEN",
        "--setting",
        'repos=["acme/app"]',
        "--setting",
        "label=bugclone",
    )
    assert result.exit_code == 0, result.stderr
    body = json.loads(route.calls.last.request.content)
    assert body["secret_ref"] == "env:GITHUB_TOKEN"
    assert body["settings"] == {"repos": ["acme/app"], "label": "bugclone"}
    assert cli("integrations", "configure", "p1", "github", "--setting", "novalue").exit_code == 13


@pytest.mark.req("FR-45")
@pytest.mark.parametrize(("ok", "code"), [(True, 0), (False, ExitCode.INFRA_OR_CONFIG)])
def test_integrations_test(cli: Any, api: respx.MockRouter, project_found: None, ok: bool, code: int) -> None:
    api.post("/projects/p1/integrations/github/test").mock(
        return_value=httpx.Response(200, json={"provider": "github", "ok": ok, "detail": "checked"})
    )
    assert cli("integrations", "test", "p1", "github").exit_code == code


@pytest.mark.req("FR-14", "NFR-06")
def test_workers_commands(cli: Any, api: respx.MockRouter, as_json: Any) -> None:
    api.get("/admin/workers").mock(return_value=httpx.Response(200, json=[WORKER]))
    assert "w1" in cli("workers", "list").stdout
    api.get("/worker-pools").mock(
        return_value=httpx.Response(200, json=[{"pool_id": "local", "workers": [WORKER], "queue_depth": 2}])
    )
    pools = cli("workers", "pools")
    assert pools.stdout.splitlines()[1].split() == ["local", "1", "2", "0"]
    api.get("/worker-pools/local/health").mock(
        return_value=httpx.Response(200, json={"pool_id": "local", "workers": [{**WORKER, "state": "unhealthy"}]})
    )
    assert cli("workers", "health", "local").exit_code == ExitCode.INFRA_OR_CONFIG


@pytest.mark.req("FR-43")
def test_audit_list_and_export(cli: Any, api: respx.MockRouter, project_found: None, as_json: Any) -> None:
    event = {"id": "ev1", "operation": "run.start", "outcome": "allowed", "occurred_at": NOW}
    api.get("/projects/p1/audit").mock(return_value=httpx.Response(200, json={"items": [event], "next_cursor": None}))
    assert as_json(cli("audit", "list", "--project", "p1", "--json"))["items"][0]["operation"] == "run.start"
    route = api.post("/projects/p1/audit-exports").mock(
        return_value=httpx.Response(
            201,
            json={
                "id": "x1",
                "project_id": "p1",
                "status": "COMPLETED",
                "artifact_id": "a1",
                "event_count": 1,
                "chain_verified": True,
                "created_at": NOW,
            },
        )
    )
    result = cli("audit", "export", "--project", "p1", "--since", "2026-12-01", "--until", "2026-12-20")
    assert result.exit_code == 0, result.stderr
    body = json.loads(route.calls.last.request.content)
    assert body["since"].startswith("2026-12-01")


@pytest.mark.req("FR-45", "T-21")
def test_github_import_and_publish(cli: Any, api: respx.MockRouter, payloads: Any, project_found: None) -> None:
    imported = api.post("/integrations/github/issues/import").mock(return_value=httpx.Response(201, json=payloads.case))
    assert cli("github", "import", "--project", "p1", "--repo", "acme/app", "--issue", "12").exit_code == 0
    assert json.loads(imported.calls.last.request.content)["issue_number"] == 12
    api.post("/integrations/github/issues/publish").mock(
        return_value=httpx.Response(202, json={**payloads.approval, "approval_type": "PUBLISH_ISSUE"})
    )
    result = cli("github", "publish", "--run", "r1", "--repo", "acme/app", "--issue", "12")
    assert result.exit_code == 0
    assert "nothing is posted until a human approves" in result.stderr


@pytest.mark.req("DT-02", "DT-03")
def test_invariant_create_and_list(cli: Any, api: respx.MockRouter, project_found: None, tmp_path: Path) -> None:
    spec = tmp_path / "invariant.yaml"
    spec.write_text(
        "invariant_id: no-overshipment\nversion: 1\nprovenance: USER_APPROVED\nscope: store\n"
        "description: shipped never exceeds ordered\n",
        encoding="utf-8",
    )
    route = api.post("/projects/p1/invariants").mock(
        return_value=httpx.Response(
            201,
            json={
                "id": "i1",
                "project_id": "p1",
                "invariant_id": "no-overshipment",
                "version": 1,
                "spec": {
                    "invariant_id": "no-overshipment",
                    "version": 1,
                    "provenance": "USER_APPROVED",
                    "scope": "store",
                },
                "review_status": "PENDING_REVIEW",
                "created_by": "u1",
                "created_at": NOW,
            },
        )
    )
    result = cli("invariant", "create", "--project", "p1", "--file", str(spec))
    assert result.exit_code == 0, result.stderr
    assert json.loads(route.calls.last.request.content)["spec"]["invariant_id"] == "no-overshipment"
    api.get("/projects/p1/invariants").mock(return_value=httpx.Response(200, json={"items": [], "next_cursor": None}))
    assert "(none)" in cli("invariant", "list", "--project", "p1").stdout


@pytest.mark.req("DT-16")
def test_schedule_create(cli: Any, api: respx.MockRouter, project_found: None, tmp_path: Path) -> None:
    spec = tmp_path / "discovery.yaml"
    spec.write_text("source_ref: s1\n", encoding="utf-8")
    route = api.post("/projects/p1/discovery/schedules").mock(
        return_value=httpx.Response(
            201,
            json={
                "id": "sc1",
                "project_id": "p1",
                "cron": "0 3 * * *",
                "spec": {"project_id": "p1", "source_ref": "s1"},
                "severity_threshold": "high",
                "enabled": True,
                "approval_status": "PENDING",
                "created_at": NOW,
            },
        )
    )
    result = cli("discover", "schedules", "create", "--project", "p1", "--cron", "0 3 * * *", "--spec", str(spec))
    assert result.exit_code == 0, result.stderr
    body = json.loads(route.calls.last.request.content)
    assert body["cron"] == "0 3 * * *"
    assert body["spec"]["project_id"] == "p1"
