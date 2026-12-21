# SPDX-License-Identifier: Apache-2.0
"""Wave-4 commands (contracts 0.11): visual laboratory, evidence conflicts, run resume, typed fault and
version-variant experiments, masked artifact view, retention and the reproduce hand-off.

Request shapes and exit codes are mocked here; ``test_cli_real_api.py`` runs the served routes against the app.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from bugclone_domain.enums import ExitCode

NOW = "2026-12-20T00:00:00Z"
CONFLICT = {
    "id": "cf1",
    "fingerprint": "sha256:" + "2" * 64,
    "subject": "http_status",
    "kind": "status_mismatch",
    "severity": "strong",
    "blocking": True,
    "summary": "the screenshot shows an error, the HAR shows 200",
}
RESOLVED = {**CONFLICT, "id": "cf2", "blocking": False, "resolved": True}


# ------------------------------------------------------------------------------------------- visual laboratory
@pytest.mark.req("FP-09", "FR-15")
def test_visual_timeline_and_grounding(cli: Any, api: respx.MockRouter, as_json: Any) -> None:
    api.get("/cases/c1/visual-timeline").mock(
        return_value=httpx.Response(200, json={"case_id": "c1", "status": "NOT_BUILT", "reason": "no frames yet"})
    )
    shown = cli("visual", "timeline", "c1")
    assert shown.exit_code == 0, shown.stderr
    assert "visual timeline NOT_BUILT" in shown.stdout and "no frames yet" in shown.stdout
    ground = api.post("/cases/c1/visual-timeline/ground").mock(
        return_value=httpx.Response(
            200,
            json={"case_id": "c1", "query": {"text": "Shipped 18"}, "status": "NOT_FOUND", "recorded": False},
        )
    )
    result = cli("visual", "ground", "c1", "--text", "Shipped 18", "--frame", "fr1", "--json")
    assert result.exit_code == 0, result.stderr
    assert as_json(result)["status"] == "NOT_FOUND"
    sent = json.loads(ground.calls.last.request.content)
    assert sent == {"text": "Shipped 18", "frame_id": "fr1"}
    assert ground.calls.last.request.headers["Idempotency-Key"]
    assert cli("visual", "ground", "c1").exit_code == ExitCode.INFRA_OR_CONFIG
    assert ground.call_count == 1


@pytest.mark.req("FP-09", "FR-15")
def test_visual_correction_is_validated_before_sending(cli: Any, api: respx.MockRouter) -> None:
    route = api.post("/cases/c1/visual-timeline/corrections").mock(
        return_value=httpx.Response(200, json={"case_id": "c1", "status": "READY"})
    )
    ok = cli("visual", "correct", "c1", "obs1", "--action", "set-bbox", "--bbox", "0.1,0.1,0.5,0.4")
    assert ok.exit_code == 0, ok.stderr
    sent = json.loads(route.calls.last.request.content)
    assert sent["action"] == "set_bbox" and sent["bbox"] == [0.1, 0.1, 0.5, 0.4]
    bad = cli("visual", "correct", "c1", "obs1", "--action", "set-bbox", "--bbox", "0.5,0.1,0.2,0.4")
    assert bad.exit_code == ExitCode.INFRA_OR_CONFIG and "--bbox" in bad.stderr
    unknown = cli("visual", "correct", "c1", "obs1", "--action", "delete")
    assert unknown.exit_code == ExitCode.INFRA_OR_CONFIG
    assert route.call_count == 1


@pytest.mark.req("FP-09", "FR-15")
def test_visual_overlays_with_a_comparison(cli: Any, api: respx.MockRouter, as_json: Any) -> None:
    route = api.post("/cases/c1/visual-timeline/overlays").mock(
        return_value=httpx.Response(200, json={"case_id": "c1", "overlays": [], "differences": [], "notes": ["x"]})
    )
    result = cli(
        "visual",
        "overlays",
        "c1",
        "--frame",
        "fr1",
        "--mask",
        "0,0,0.5,0.1",
        "--expected-frame",
        "fr1",
        "--actual-frame",
        "fr2",
        "--threshold",
        "8",
        "--json",
    )
    assert result.exit_code == 0, result.stderr
    sent = json.loads(route.calls.last.request.content)
    assert sent["frame_ids"] == ["fr1"] and sent["masks"] == [[0.0, 0.0, 0.5, 0.1]]
    assert sent["compare"]["expected_frame_id"] == "fr1" and sent["compare"]["threshold"] == 8
    half = cli("visual", "overlays", "c1", "--expected-frame", "fr1")
    assert half.exit_code == ExitCode.INFRA_OR_CONFIG
    assert route.call_count == 1


# ------------------------------------------------------------------------------------------- conflicts
@pytest.mark.req("FT-06", "FR-13")
def test_conflicts_are_listed_and_resolved(cli: Any, api: respx.MockRouter, payloads: Any, as_json: Any) -> None:
    api.get("/cases/c1/analysis").mock(
        return_value=httpx.Response(
            200, json={"case_id": "c1", "verdict_hint": "NEEDS_INPUT", "conflicts": [CONFLICT, RESOLVED]}
        )
    )
    every = as_json(cli("conflict", "list", "c1", "--json"))
    assert [c["id"] for c in every["items"]] == ["cf1", "cf2"]
    open_only = cli("conflict", "list", "c1", "--unresolved")
    assert open_only.exit_code == 0 and "cf1" in open_only.stdout and "cf2" not in open_only.stdout
    route = api.post("/cases/c1/conflicts/cf1/resolution").mock(
        return_value=httpx.Response(
            201,
            json={
                "id": "o9",
                "case_id": "c1",
                "conflict_id": "cf1",
                "trusted": "machine",
                "note": "HAR is authoritative",
                "author": "u1",
                "created_at": NOW,
            },
        )
    )
    done = cli("conflict", "resolve", "c1", "cf1", "--trust", "machine", "--note", "HAR is authoritative", "--json")
    assert done.exit_code == 0, done.stderr
    sent = json.loads(route.calls.last.request.content)
    assert sent["trusted"] == "machine" and sent["note"] == "HAR is authoritative" and sent["idempotency_key"]
    assert cli("conflict", "resolve", "c1", "cf1", "--trust", "model").exit_code == ExitCode.INFRA_OR_CONFIG
    assert route.call_count == 1


# ------------------------------------------------------------------------------------------- runs
@pytest.mark.req("FR-24", "FR-40")
def test_run_resume(cli: Any, api: respx.MockRouter, payloads: Any, as_json: Any) -> None:
    route = api.post("/runs/r1/resume").mock(
        return_value=httpx.Response(202, json={**payloads.run, "status": "WAITING_INPUT"})
    )
    result = cli("run", "resume", "r1", "--reason", "credentials supplied", "--json")
    assert result.exit_code == 0, result.stderr
    assert as_json(result)["id"] == "r1"
    sent = json.loads(route.calls.last.request.content)
    assert sent == {"reason": "credentials supplied"}
    assert route.calls.last.request.headers["Idempotency-Key"]
    assert cli("run", "resume", "r1", "--reason", "x" * 501).exit_code == ExitCode.INFRA_OR_CONFIG
    api.post("/runs/r2/resume").mock(
        return_value=httpx.Response(
            409, json={"error": {"code": "CONFLICT", "message": "run is not waiting for input"}}
        )
    )
    conflict = cli("run", "resume", "r2")
    assert conflict.exit_code != 0 and "not waiting for input" in conflict.stderr


# ------------------------------------------------------------------------------------------- experiments
@pytest.mark.req("FT-02", "FR-28")
def test_fault_injection_experiment_takes_a_typed_fault_profile(
    cli: Any, api: respx.MockRouter, tmp_path: Path
) -> None:
    route = api.post("/cases/c1/experiments").mock(
        return_value=httpx.Response(202, json={"id": "e1", "case_id": "c1", "status": "QUEUED", "created_at": NOW})
    )
    fault = tmp_path / "fault.yaml"
    fault.write_text(
        "target_service: api\nport: 8000\nscenarios:\n  - kind: delay\n    delay_ms: 250\nseed: 7\n", encoding="utf-8"
    )
    result = cli("experiment", "run", "c1", "--kind", "fault-injection", "--fault", str(fault), "--browser", "firefox")
    assert result.exit_code == 0, result.stderr
    sent = json.loads(route.calls.last.request.content)
    assert sent["kind"] == "fault_injection" and sent["browsers"] == ["firefox"]
    assert sent["fault"]["target_service"] == "api" and sent["fault"]["scenarios"][0]["delay_ms"] == 250
    bad = tmp_path / "bad.yaml"
    bad.write_text("target_service: api\nscenarios: []\n", encoding="utf-8")
    refused = cli("experiment", "run", "c1", "--kind", "fault-injection", "--fault", str(bad))
    assert refused.exit_code == ExitCode.INFRA_OR_CONFIG and "FaultProfile" in refused.stderr
    assert route.call_count == 1


@pytest.mark.req("FT-02", "FR-28")
def test_version_variant_experiment_sends_pinned_variants(cli: Any, api: respx.MockRouter) -> None:
    route = api.post("/cases/c1/experiments").mock(
        return_value=httpx.Response(202, json={"id": "e2", "case_id": "c1", "status": "QUEUED", "created_at": NOW})
    )
    result = cli(
        "experiment",
        "run",
        "c1",
        "--kind",
        "version-variant",
        "--variant",
        "db=postgres:16.4-alpine",
        "--variant",
        "db=postgres:17.2-alpine",
        "--baseline-ref",
        "commit:0123456",
    )
    assert result.exit_code == 0, result.stderr
    sent = json.loads(route.calls.last.request.content)
    assert sent["kind"] == "version_variant" and sent["variants"] == [
        "db=postgres:16.4-alpine",
        "db=postgres:17.2-alpine",
    ]
    assert sent["baseline_ref"] == "commit:0123456"
    latest = cli("experiment", "run", "c1", "--kind", "version-variant", "--variant", "db=postgres:latest")
    assert latest.exit_code == ExitCode.INFRA_OR_CONFIG and "invalid experiment" in latest.stderr
    wrong_kind = cli("experiment", "run", "c1", "--kind", "flaky-repeat", "--variant", "db=postgres:16.4-alpine")
    assert wrong_kind.exit_code == ExitCode.INFRA_OR_CONFIG
    assert route.call_count == 1


# ------------------------------------------------------------------------------------------- data access
@pytest.mark.req("FR-38", "NFR-27")
def test_masked_artifact_view_and_retention_run(cli: Any, api: respx.MockRouter, payloads: Any, as_json: Any) -> None:
    api.get("/artifacts/a1/masked-view").mock(
        return_value=httpx.Response(
            200,
            json={
                "artifact_id": "a1",
                "project_id": "p1",
                "role": "reviewer",
                "max_visible_level": "internal",
                "mask": "redact",
                "content": {"orders": [{"id": 1, "email": "[masked]"}]},
                "masked_fields": [{"table": "orders", "column": "email", "level": "sensitive", "values_masked": 1}],
            },
        )
    )
    shown = cli("artifact", "masked-view", "a1")
    assert shown.exit_code == 0, shown.stderr
    assert "masked orders.email (sensitive): 1 values" in shown.stdout and "[masked]" in shown.stdout
    api.get("/projects/p1").mock(return_value=httpx.Response(200, json=payloads.project))
    route = api.post("/projects/p1/retention-runs").mock(
        return_value=httpx.Response(
            200, json={"project_id": "p1", "dry_run": True, "started_at": NOW, "finished_at": NOW}
        )
    )
    result = cli("project", "retention-run", "p1", "--dry-run", "--json")
    assert result.exit_code == 0, result.stderr
    assert as_json(result)["dry_run"] is True
    assert json.loads(route.calls.last.request.content)["dry_run"] is True


# ------------------------------------------------------------------------------------------- discovery hand-off
@pytest.mark.req("DT-01", "FR-40")
def test_reproduce_handoff_uses_the_approval_named_by_the_api(
    cli: Any, api: respx.MockRouter, payloads: Any, as_json: Any
) -> None:
    handoff = {
        "finding_id": "f1",
        "case_id": "c2",
        "status": "WAITING_APPROVAL",
        "approval_id": "ap-launch",
        "plan_id": "discovery-f1",
        "finding": {
            "id": "f1",
            "campaign_id": "cm1",
            "fingerprint": "fp",
            "status": "CANDIDATE",
            "expected": "a",
            "actual": "b",
            "occurrence_count": 1,
            "confidence": "observation",
            "case_id": "c2",
        },
    }
    api.post("/discovery/findings/f1/reproduce").mock(return_value=httpx.Response(202, json=handoff))
    api.get("/approvals/ap-launch").mock(
        return_value=httpx.Response(200, json={**payloads.approval, "id": "ap-launch", "approval_type": "LAUNCH_PLAN"})
    )
    listing = api.get("/cases/c2/approvals")
    result = cli("discover", "reproduce", "f1", "--json")
    assert result.exit_code == 0, result.output
    data = as_json(result)
    assert (data["finding_id"], data["case_id"], data["plan_id"]) == ("f1", "c2", "discovery-f1")
    assert (data["status"], data["handoff_status"]) == ("approval_required", "WAITING_APPROVAL")
    assert data["approval"]["id"] == "ap-launch"
    assert not listing.called
