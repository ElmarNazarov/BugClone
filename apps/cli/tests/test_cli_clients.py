# SPDX-License-Identifier: Apache-2.0
"""Exit codes and request shapes of the wave-2 commands (fix proposals, experiments, visual compare, adapters,
integrations, paging) — states a live API cannot reach deterministically are mocked here; the happy paths run
against the real app in ``test_cli_real_api.py``."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
import respx

from bugclone_domain.enums import ExitCode

NOW = "2026-12-20T00:00:00Z"
PROPOSAL = {
    "id": "fp1",
    "case_id": "c1",
    "run_id": "r1",
    "status": "PENDING",
    "diff_artifact_id": None,
    "rationale": "",
    "max_context_files": 5,
    "created_at": NOW,
}
EXPERIMENT = {"id": "e1", "case_id": "c1", "status": "QUEUED", "created_at": NOW}
VISUAL = {
    "case_id": "c1",
    "expected_artifact_id": "a1",
    "actual_artifact_id": "a2",
    "pixel_diff_ratio": 0.0,
    "conclusion": "SAME",
}


@pytest.mark.req("FP-17", "T-21")
@pytest.mark.parametrize(
    ("status", "code"),
    [
        ("PROPOSED", ExitCode.OK),
        ("REJECTED", ExitCode.OK),
        ("NEEDS_INPUT", ExitCode.DIFFERENT_OR_UNKNOWN),
        ("FAILED", ExitCode.INFRA_OR_CONFIG),
    ],
)
def test_fix_wait_exit_codes(
    cli: Any, api: respx.MockRouter, fast_sleep: None, as_json: Any, status: str, code: int
) -> None:
    api.get("/fix-proposals/fp1").mock(
        side_effect=[httpx.Response(200, json=PROPOSAL), httpx.Response(200, json={**PROPOSAL, "status": status})]
    )
    result = cli("fix", "wait", "fp1", "--poll", "0.2", "--json")
    assert result.exit_code == code, result.stderr
    assert as_json(result)["status"] == status


@pytest.mark.req("FP-17", "T-21")
def test_fix_create_wait_and_unknown_future_status(cli: Any, api: respx.MockRouter, fast_sleep: None) -> None:
    route = api.post("/cases/c1/fix-proposals").mock(return_value=httpx.Response(202, json=PROPOSAL))
    api.get("/fix-proposals/fp1").mock(return_value=httpx.Response(200, json={**PROPOSAL, "status": "PROPOSED"}))
    created = cli("fix", "create", "c1", "--run", "r1", "--max-context-files", "2", "--wait", "--json")
    assert created.exit_code == 0, created.stderr
    body = json.loads(route.calls.last.request.content)
    assert body["run_id"] == "r1" and body["max_context_files"] == 2 and body["idempotency_key"]
    # the old spelling keeps working and never waits
    assert cli("case", "fix-proposal", "c1", "--run", "r1", "--json").exit_code == 0
    assert route.call_count == 2


@pytest.mark.req("FP-17", "TH-11")
def test_fix_pull_request_needs_approval(cli: Any, api: respx.MockRouter, payloads: Any, as_json: Any) -> None:
    approval = {**payloads.approval, "approval_type": "CREATE_PULL_REQUEST"}
    route = api.post("/fix-proposals/fp1/pull-request").mock(return_value=httpx.Response(202, json=approval))
    result = cli("fix", "pull-request", "fp1", "--repo", "acme/shop", "--head", "bugclone/fix-1", "--json")
    assert result.exit_code == 0
    assert "bugclone approval review ap1" in result.stderr
    sent = json.loads(route.calls.last.request.content)
    assert sent["repo"] == "acme/shop" and sent["base"] == "main" and sent["head_branch"] == "bugclone/fix-1"
    assert as_json(result)["approval_type"] == "CREATE_PULL_REQUEST"


@pytest.mark.req("FP-13", "FR-33")
@pytest.mark.parametrize(
    ("status", "code"),
    [
        ("COMPLETED", ExitCode.OK),
        ("FAILED", ExitCode.INFRA_OR_CONFIG),
        ("CANCELLED", ExitCode.TIMEOUT_OR_CANCELLED),
        ("POLICY_DENIED", ExitCode.DENIED),
    ],
)
def test_experiment_wait_exit_codes(cli: Any, api: respx.MockRouter, fast_sleep: None, status: str, code: int) -> None:
    api.post("/cases/c1/experiments").mock(return_value=httpx.Response(202, json=EXPERIMENT))
    api.get("/experiments/e1").mock(return_value=httpx.Response(200, json={**EXPERIMENT, "status": status}))
    result = cli("experiment", "run", "c1", "--kind", "flaky-repeat", "--wait", "--json")
    assert result.exit_code == code, result.stderr
    assert cli("experiment", "wait", "e1", "--json").exit_code == code


@pytest.mark.req("FP-13", "FR-33")
def test_experiment_list_filters_by_status(cli: Any, api: respx.MockRouter, payloads: Any, as_json: Any) -> None:
    route = api.get("/cases/c1/experiments").mock(
        return_value=httpx.Response(200, json=payloads.page(EXPERIMENT, next_cursor="n1"))
    )
    result = cli("experiment", "list", "c1", "--status", "queued", "--limit", "1", "--json")
    assert result.exit_code == 0
    assert route.calls.last.request.url.params["status"] == "QUEUED"
    assert as_json(result)["next_cursor"] == "n1"


@pytest.mark.req("FR-16")
def test_case_compare_sends_masks_and_threshold(cli: Any, api: respx.MockRouter, as_json: Any) -> None:
    route = api.get("/cases/c1/visual-comparison").mock(return_value=httpx.Response(200, json=VISUAL))
    result = cli(
        "case", "compare", "c1", "--expected", "a1", "--actual", "a2", "--mask", "0,0,0.5,0.25",
        "--mask", "0.5, 0.5, 1, 1", "--threshold", "12", "--json",
    )  # fmt: skip
    assert result.exit_code == 0, result.stderr
    params = route.calls.last.request.url.params
    assert params.get_list("mask") == ["0,0,0.5,0.25", "0.5,0.5,1,1"]
    assert (params["expected"], params["actual"], params["threshold"]) == ("a1", "a2", "12")
    assert as_json(result)["conclusion"] == "SAME"
    for bad in ("0,0,1", "a,b,c,d", "0,0,1.5,1", "0.5,0,0.5,1"):
        assert cli("case", "compare", "c1", "--mask", bad).exit_code == ExitCode.INFRA_OR_CONFIG
    assert route.call_count == 1


@pytest.mark.req("FP-24", "TH-07")
def test_adapters_validate_approval_required_is_denied(
    cli: Any, api: respx.MockRouter, payloads: Any, tmp_path: Any, as_json: Any
) -> None:
    api.get("/projects/p1").mock(return_value=httpx.Response(200, json=payloads.project))
    manifest = tmp_path / "adapter.yaml"
    manifest.write_text("kind: app\nname: acme-widget\nversion: 1.0.0\n", encoding="utf-8")
    route = api.post("/adapters/validate").mock(
        return_value=httpx.Response(
            200,
            json={
                "manifest": {"kind": "app", "name": "acme-widget", "version": "1.0.0"},
                "level": "supported",
                "trust_verdict": "approval_required",
                "approval_id": "ap9",
            },
        )
    )
    result = cli("adapters", "validate", str(manifest), "--project", "p1", "--json")
    assert result.exit_code == ExitCode.DENIED
    assert route.calls.last.request.url.params["project_id"] == "p1"
    assert "bugclone approval review ap9" in result.stderr
    assert as_json(result)["approval_id"] == "ap9"


@pytest.mark.req("FR-45", "FP-22")
def test_integrations_publish_check_run_target(cli: Any, api: respx.MockRouter, payloads: Any, as_json: Any) -> None:
    api.get("/projects/p1").mock(return_value=httpx.Response(200, json=payloads.project))
    approval = {**payloads.approval, "approval_type": "PUBLISH_CHECK_RUN"}
    route = api.post("/projects/p1/integrations/github/publish").mock(return_value=httpx.Response(202, json=approval))
    result = cli(
        "integrations", "publish", "p1", "github", "--run", "r1", "--kind", "check-run", "--repo", "acme/shop",
        "--head-sha", "a" * 40, "--conclusion", "failure", "--json",
    )  # fmt: skip
    assert result.exit_code == 0, result.stderr
    sent = json.loads(route.calls.last.request.content)
    assert sent["target"] == {
        "kind": "check_run",
        "provider": "github",
        "repo": "acme/shop",
        "head_sha": "a" * 40,
        "name": "BugClone",
        "conclusion": "failure",
    }
    assert sent["run_id"] == "r1" and sent["idempotency_key"]
    assert "nothing is published until a human approves" in result.stderr
    missing = cli("integrations", "publish", "p1", "github", "--run", "r1", "--kind", "check-run")
    assert missing.exit_code == ExitCode.INFRA_OR_CONFIG
    assert route.call_count == 1


@pytest.mark.req("FR-40", "T-25")
def test_paging_options_reach_the_api(cli: Any, api: respx.MockRouter, payloads: Any, as_json: Any) -> None:
    first = api.get("/runs/r1/events", params={"after": "0"}).mock(
        return_value=httpx.Response(200, json=payloads.page(payloads.event(1), next_cursor="1"))
    )
    second = api.get("/runs/r1/events", params={"after": "1"}).mock(
        return_value=httpx.Response(200, json=payloads.page(payloads.event(2)))
    )
    every = as_json(cli("events", "r1", "--all", "--json"))
    assert [e["seq"] for e in every["items"]] == [1, 2] and every["next_cursor"] is None
    assert first.calls.last.request.url.params["limit"] == "1000"
    assert second.called
    artifacts = api.get("/cases/c1/artifacts").mock(
        return_value=httpx.Response(
            200,
            json=payloads.page(
                {"case_id": "c1", "artifact": payloads.artifact, "role": "screenshot"}, next_cursor="k2"
            ),
        )
    )
    page = as_json(cli("case", "artifacts", "c1", "--limit", "1", "--cursor", "k1", "--json"))
    assert page["next_cursor"] == "k2"
    assert dict(artifacts.calls.last.request.url.params) == {"limit": "1", "cursor": "k1"}
    approvals = api.get("/projects/p1/approvals").mock(return_value=httpx.Response(200, json=payloads.page()))
    api.get("/projects/p1").mock(return_value=httpx.Response(200, json=payloads.project))
    assert cli("approval", "list", "--project", "p1", "--type", "export-capsule", "--json").exit_code == 0
    assert approvals.calls.last.request.url.params["approval_type"] == "EXPORT_CAPSULE"
    case_approvals = api.get("/cases/c1/approvals").mock(return_value=httpx.Response(200, json=payloads.page()))
    assert cli("approval", "list", "--case", "c1", "--type", "export-capsule", "--status", "pending").exit_code == 0
    sent = case_approvals.calls.last.request.url.params
    assert (sent["status"], sent["approval_type"]) == ("PENDING", "EXPORT_CAPSULE")
