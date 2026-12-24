# SPDX-License-Identifier: Apache-2.0
"""Runs, events, reports, export, approvals, plans, discovery and verify-fix through the CLI."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from bugclone_domain.enums import ExitCode

SSE = {"content-type": "text/event-stream"}


def done(payloads: Any, **changes: Any) -> dict[str, Any]:
    return {**payloads.run, "status": "COMPLETED", **changes}


@pytest.mark.req("FR-39", "FR-40")
def test_run_case_id_dispatches_to_start(cli: Any, api: respx.MockRouter, payloads: Any, as_json: Any) -> None:
    route = api.post("/cases/c1/runs").mock(return_value=httpx.Response(202, json=payloads.run))
    result = cli("run", "c1", "--data-mode", "synthetic-only", "--json")
    assert result.exit_code == 0, result.stderr
    assert as_json(result)["id"] == "r1"
    body = json.loads(route.calls.last.request.content)
    assert body["data_mode"] == "synthetic_only"
    assert body["idempotency_key"] == route.calls.last.request.headers["Idempotency-Key"]


@pytest.mark.req("NFR-15", "T-20")
def test_run_idempotency_key_is_forwarded(cli: Any, api: respx.MockRouter, payloads: Any) -> None:
    route = api.post("/cases/c1/runs").mock(return_value=httpx.Response(202, json=payloads.run))
    assert cli("run", "start", "c1", "--idempotency-key", "ci-build-42").exit_code == 0
    assert route.calls.last.request.headers["Idempotency-Key"] == "ci-build-42"
    assert json.loads(route.calls.last.request.content)["idempotency_key"] == "ci-build-42"


@pytest.mark.req("FR-39", "FR-25", "T-13")
@pytest.mark.parametrize(
    ("final", "expect", "code"),
    [
        ({"verdict": "VERIFIED_REPRODUCTION"}, [], ExitCode.DEFECT_REPRODUCED),
        ({"verdict": "VERIFIED_REPRODUCTION"}, ["--expect", "defect"], ExitCode.OK),
        ({"verdict": "NO_REPRODUCTION"}, [], ExitCode.PASSED_WHERE_FAILURE_EXPECTED),
        ({"verdict": "FLAKY"}, [], ExitCode.DIFFERENT_OR_UNKNOWN),
    ],
)
def test_run_wait_exit_codes(
    cli: Any, api: respx.MockRouter, payloads: Any, as_json: Any, final: dict[str, Any], expect: list[str], code: int
) -> None:
    api.post("/cases/c1/runs").mock(return_value=httpx.Response(202, json=payloads.run))
    api.get("/runs/r1").mock(
        side_effect=[
            httpx.Response(200, json={**payloads.run, "status": "SEARCHING"}),
            httpx.Response(200, json=done(payloads, **final)),
        ]
    )
    result = cli("run", "c1", "--wait", *expect, "--json")
    assert result.exit_code == code, result.stderr
    data = as_json(result)
    assert data["exit_code"] == code
    assert data["run"]["verdict"] == final["verdict"]
    assert "SEARCHING" in result.stderr  # progress goes to stderr


@pytest.mark.req("NFR-04", "FR-39")
def test_run_watch_streams_events_to_stderr(cli: Any, api: respx.MockRouter, payloads: Any, as_json: Any) -> None:
    api.post("/cases/c1/runs").mock(return_value=httpx.Response(202, json=payloads.run))
    api.get("/runs/r1/events").mock(
        return_value=httpx.Response(
            200,
            content=payloads.sse(
                payloads.event(1, "stage_started", message="provisioning"),
                payloads.event(2, "approval_required", approval_id="ap1"),
                payloads.event(3, "run_terminal"),
            ),
            headers=SSE,
        )
    )
    api.get("/runs/r1").mock(return_value=httpx.Response(200, json=done(payloads, verdict="VERIFIED_REPRODUCTION")))
    result = cli("run", "start", "c1", "--watch", "--json")
    assert result.exit_code == ExitCode.DEFECT_REPRODUCED
    assert "[1] stage_started - provisioning" in result.stderr
    assert "bugclone approval review ap1" in result.stderr
    assert as_json(result)["outcome"] == "defect_reproduced"


@pytest.mark.req("FR-39", "T-22")
def test_run_wait_timeout_exits_15(
    cli: Any, api: respx.MockRouter, payloads: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import anyio

    monkeypatch.setattr("bugclone_sdk.client._sleep", anyio.sleep)
    api.get("/runs/r1").mock(
        return_value=httpx.Response(200, json={**payloads.run, "status": "SEARCHING", "next_poll_seconds": 1})
    )
    result = cli("run", "wait", "r1", "--timeout", "1")
    assert result.exit_code == ExitCode.TIMEOUT_OR_CANCELLED
    assert "timed out" in result.stderr


@pytest.mark.req("FR-39")
def test_status_of_run_is_a_read(cli: Any, api: respx.MockRouter, payloads: Any, as_json: Any) -> None:
    api.get("/runs/r1").mock(return_value=httpx.Response(200, json=done(payloads, verdict="NO_REPRODUCTION")))
    result = cli("status", "r1", "--json")
    assert result.exit_code == 0
    assert as_json(result)["verdict"] == "NO_REPRODUCTION"


@pytest.mark.req("NFR-04")
def test_events_follow_writes_ndjson(cli: Any, api: respx.MockRouter, payloads: Any) -> None:
    api.get("/runs/r1/events").mock(
        return_value=httpx.Response(
            200, content=payloads.sse(payloads.event(1), payloads.event(2, "run_terminal")), headers=SSE
        )
    )
    result = cli("events", "r1", "--follow", "--json")
    assert result.exit_code == 0, result.stderr
    lines = [json.loads(line) for line in result.stdout.splitlines()]
    assert [e["seq"] for e in lines] == [1, 2]


@pytest.mark.req("FR-39")
def test_events_list_after(cli: Any, api: respx.MockRouter, payloads: Any) -> None:
    route = api.get("/runs/r1/events").mock(return_value=httpx.Response(200, json=[payloads.event(5)]))
    result = cli("events", "r1", "--after", "4")
    assert result.exit_code == 0
    assert "[5] stage_started" in result.stdout
    assert route.calls.last.request.url.params["after"] == "4"


@pytest.mark.req("FR-39", "T-22")
def test_cancel_is_acknowledged(cli: Any, api: respx.MockRouter, payloads: Any) -> None:
    api.post("/runs/r1/cancel").mock(return_value=httpx.Response(200, json={**payloads.run, "status": "CANCELLING"}))
    result = cli("cancel", "r1")
    assert result.exit_code == 0
    assert "asynchronously" in result.stderr


@pytest.mark.req("FR-35", "FR-38")
def test_report_formats(cli: Any, api: respx.MockRouter, payloads: Any, as_json: Any, tmp_path: Path) -> None:
    api.get("/runs/r1/report").mock(return_value=httpx.Response(200, json=payloads.report))
    markdown = cli("report", "r1", "--format", "markdown")
    assert markdown.exit_code == 0
    assert markdown.stdout.startswith("# BugClone report for run r1")
    assert "3/3 matched replays" in markdown.stdout
    assert as_json(cli("report", "r1", "--format", "json"))["verdict"] == "VERIFIED_REPRODUCTION"
    out = tmp_path / "report.md"
    assert cli("report", "r1", "--format", "markdown", "--output", str(out)).exit_code == 0
    assert "## Limitations" in out.read_text(encoding="utf-8")


@pytest.mark.req("FR-36", "T-21")
def test_export_pending_approval_is_denied(
    cli: Any, api: respx.MockRouter, payloads: Any, tmp_path: Path, as_json: Any
) -> None:
    pending = {**payloads.capsule, "pending_approval_id": "ap7", "export_gate": "NEEDS_REVIEW"}
    api.post("/runs/r1/capsules").mock(return_value=httpx.Response(202, json=pending))
    api.get("/approvals/ap7").mock(return_value=httpx.Response(200, json={**payloads.approval, "id": "ap7"}))
    link = api.post("/artifacts/a9/download-link")
    result = cli("export", "r1", "--output", str(tmp_path / "x.bcz"), "--json")
    assert result.exit_code == ExitCode.DENIED
    data = as_json(result)
    assert data["exported"] is False and data["approval"]["status"] == "PENDING"
    assert "bugclone approval review ap7" in result.stderr
    # Running export again requests a new capsule (and a new approval): the hint names the download of this one.
    assert f"bugclone capsule download {payloads.capsule['id']}" in result.stderr
    assert not (tmp_path / "x.bcz").exists()
    assert not link.called


def _approved(payloads: Any, approval_id: str = "ap9", status: str = "APPROVED") -> dict[str, Any]:
    return {**payloads.approval, "id": approval_id, "status": status}


@pytest.mark.req("FR-36", "T-21")
def test_export_waits_for_the_human_decision_then_downloads(
    cli: Any,
    api: respx.MockRouter,
    payloads: Any,
    tmp_path: Path,
    capsule_bcz: Path,
    as_json: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from bugclone_capsule import inspect_capsule

    monkeypatch.setattr("bugclone_cli.commands.runs._EXPORT_POLL_SECONDS", 0.01)
    ready = {**payloads.capsule, "manifest_hash": inspect_capsule(capsule_bcz).manifest_hash}
    building = {**ready, "artifact_id": None, "pending_approval_id": None}
    api.post("/runs/r1/capsules").mock(return_value=httpx.Response(202, json=building))
    api.get("/capsules/cap1").mock(return_value=httpx.Response(200, json=ready))
    decisions = api.get("/approvals/ap9").mock(
        side_effect=[
            httpx.Response(200, json=_approved(payloads, status="PENDING")),
            httpx.Response(200, json=_approved(payloads, status="PENDING")),
            httpx.Response(200, json=_approved(payloads)),
            httpx.Response(200, json=_approved(payloads)),
        ]
    )
    api.post("/artifacts/a9/download-link").mock(
        return_value=httpx.Response(
            200, json={"url": "/api/v1/artifacts/a9/download?token=x", "expires_at": "2026-12-20T00:00:00Z"}
        )
    )
    api.get("/artifacts/a9/download").mock(return_value=httpx.Response(200, content=capsule_bcz.read_bytes()))
    target = tmp_path / "waited.bcz"
    result = cli("export", "r1", "--output", str(target), "--wait-approval", "--json")
    assert result.exit_code == 0, result.stderr
    assert "waiting for a human: bugclone approval review ap9" in result.stderr
    assert as_json(result)["exported"] is True
    assert decisions.call_count == 3  # polls until the human decision; the download link re-checks it
    assert target.read_bytes() == capsule_bcz.read_bytes()


@pytest.mark.req("FR-36", "T-21")
def test_export_with_a_used_approval_is_a_conflict(
    cli: Any, api: respx.MockRouter, payloads: Any, tmp_path: Path
) -> None:
    api.post("/runs/r1/capsules").mock(return_value=httpx.Response(202, json=payloads.capsule))
    api.get("/capsules/cap1").mock(return_value=httpx.Response(200, json=payloads.capsule))
    api.get("/approvals/ap9").mock(return_value=httpx.Response(200, json=_approved(payloads, status="CONSUMED")))
    link = api.post("/artifacts/a9/download-link")
    result = cli("export", "r1", "--output", str(tmp_path / "x.bcz"))
    assert result.exit_code != 0
    assert "already used" in result.stderr
    assert not link.called


@pytest.mark.req("FR-36", "T-16")
def test_export_verifies_download_and_removes_tampered_file(
    cli: Any, api: respx.MockRouter, payloads: Any, tmp_path: Path
) -> None:
    api.post("/runs/r1/capsules").mock(return_value=httpx.Response(202, json=payloads.capsule))
    api.get("/capsules/cap1").mock(return_value=httpx.Response(200, json=payloads.capsule))
    api.get("/approvals/ap9").mock(return_value=httpx.Response(200, json=_approved(payloads)))
    api.post("/artifacts/a9/download-link").mock(
        return_value=httpx.Response(
            200, json={"url": "/api/v1/artifacts/a9/download?token=x", "expires_at": "2026-12-20T00:00:00Z"}
        )
    )
    api.get("/artifacts/a9/download").mock(return_value=httpx.Response(200, content=b"PK\x03\x04 not a capsule"))
    target = tmp_path / "x.bcz"
    result = cli("export", "r1", "--output", str(target))
    assert result.exit_code == ExitCode.DENIED
    assert "failed verification" in result.stderr
    assert not target.exists()


@pytest.mark.req("FR-36", "FR-37")
def test_export_downloads_verified_capsule(
    cli: Any, api: respx.MockRouter, payloads: Any, tmp_path: Path, capsule_bcz: Path, as_json: Any
) -> None:
    from bugclone_capsule import inspect_capsule

    manifest_hash = inspect_capsule(capsule_bcz).manifest_hash
    ready = {**payloads.capsule, "manifest_hash": manifest_hash}
    api.post("/runs/r1/capsules").mock(return_value=httpx.Response(202, json=ready))
    api.get("/capsules/cap1").mock(return_value=httpx.Response(200, json=ready))
    api.get("/approvals/ap9").mock(return_value=httpx.Response(200, json=_approved(payloads)))
    api.post("/artifacts/a9/download-link").mock(
        return_value=httpx.Response(
            200, json={"url": "/api/v1/artifacts/a9/download?token=x", "expires_at": "2026-12-20T00:00:00Z"}
        )
    )
    api.get("/artifacts/a9/download").mock(return_value=httpx.Response(200, content=capsule_bcz.read_bytes()))
    target = tmp_path / "out" / "demo.bcz"
    result = cli("export", "r1", "--output", str(target), "--json")
    assert result.exit_code == 0, result.stderr
    data = as_json(result)
    assert data["exported"] is True
    assert data["verification"]["valid"] is True
    assert target.read_bytes() == capsule_bcz.read_bytes()


@pytest.mark.req("T-21", "NFR-25")
def test_approval_review_refuses_non_interactive(cli: Any, api: respx.MockRouter, payloads: Any) -> None:
    decide = api.post("/approvals/ap1/decide").mock(return_value=httpx.Response(200, json=payloads.approval))
    result = cli("approval", "review", "ap1", input="approve\nabcdef012345\n\n")
    assert result.exit_code == ExitCode.DENIED
    assert "interactive" in result.stderr
    assert not decide.called


@pytest.mark.req("T-21", "T-29")
def test_approval_review_binds_decision_to_scope_hash(
    cli: Any, api: respx.MockRouter, payloads: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("bugclone_cli.commands.cases.is_interactive", lambda: True)
    api.get("/approvals/ap1").mock(return_value=httpx.Response(200, json=payloads.approval))
    decide = api.post("/approvals/ap1/decide").mock(
        return_value=httpx.Response(200, json={**payloads.approval, "status": "APPROVED"})
    )
    wrong = cli("approval", "review", "ap1", input="approve\n000000000000\n")
    assert wrong.exit_code == ExitCode.DENIED
    assert not decide.called
    ok = cli("approval", "review", "ap1", input="approve\nabcdef012345\nlooks right\n")
    assert ok.exit_code == 0, ok.stderr
    body = json.loads(decide.calls.last.request.content)
    assert body == {
        "decision": "approve",
        "reviewed_scope_hash": "sha256:abcdef0123456789aaaa",
        "comment": "looks right",
    }
    assert "EXPORT_CAPSULE" in ok.stdout


@pytest.mark.req("T-21")
def test_approval_review_skip_records_nothing(
    cli: Any, api: respx.MockRouter, payloads: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("bugclone_cli.commands.cases.is_interactive", lambda: True)
    api.get("/approvals/ap1").mock(return_value=httpx.Response(200, json=payloads.approval))
    decide = api.post("/approvals/ap1/decide").mock(return_value=httpx.Response(200, json=payloads.approval))
    assert cli("approval", "review", "ap1", input="skip\n").exit_code == 0
    assert not decide.called


@pytest.mark.req("T-21")
def test_interactive_detection_refuses_ci(monkeypatch: pytest.MonkeyPatch) -> None:
    from bugclone_cli.state import is_interactive

    class Tty:
        def isatty(self) -> bool:
            return True

    monkeypatch.setattr("sys.stdin", Tty())
    monkeypatch.setattr("sys.stdout", Tty())
    monkeypatch.delenv("CI", raising=False)
    assert is_interactive()
    monkeypatch.setenv("CI", "true")
    assert not is_interactive()


@pytest.mark.req("FR-19", "FR-09")
def test_plan_case_id_analyzes(cli: Any, api: respx.MockRouter, as_json: Any) -> None:
    analysis = {
        "case_id": "c1",
        "verdict_hint": "PLAN_READY",
        "plan_approval_id": "ap3",
        "missing_inputs": [{"field": "source_id", "question": "Which commit?", "reason": "needed", "blocking": True}],
    }
    api.post("/cases/c1/analyze").mock(return_value=httpx.Response(200, json=analysis))
    result = cli("plan", "c1", "--json")
    assert result.exit_code == 0, result.stderr
    assert as_json(result)["plan_approval_id"] == "ap3"
    assert "bugclone approval review ap3" in result.stderr
    human = cli("plan", "c1")
    assert "missing: Which commit?" in human.stdout


@pytest.mark.req("FR-18", "FR-40")
def test_plan_submit_from_yaml(cli: Any, api: respx.MockRouter, tmp_path: Path) -> None:
    plan = tmp_path / "plan.yaml"
    plan.write_text(
        "plan_id: pl1\ncase_id: c1\noracle:\n  oracle_id: o1\n  requests:\n    get:\n      method: GET\n      path: /x\n"
        "  expected:\n    - kind: http_status\n      request: get\n      equals: 200\n"
        "  reference_failure:\n    category: http_error\n    predicate: status == 500\n",
        encoding="utf-8",
    )
    route = api.post("/cases/c1/plans").mock(return_value=httpx.Response(200, json={"case_id": "c1"}))
    result = cli("plan", "submit", "c1", "--file", str(plan))
    assert result.exit_code == 0, result.stderr
    assert json.loads(route.calls.last.request.content)["plan"]["plan_id"] == "pl1"


@pytest.mark.req("FR-40")
def test_invalid_spec_file_is_reported_without_values(cli: Any, tmp_path: Path) -> None:
    bad = tmp_path / "inv.yaml"
    bad.write_text("invariant_id: x\nprovenance: SECRET_VALUE_123\n", encoding="utf-8")
    result = cli("invariant", "create", "--project", "p1", "--file", str(bad))
    assert result.exit_code == ExitCode.INFRA_OR_CONFIG
    assert "SECRET_VALUE_123" not in result.stderr


@pytest.mark.req("DT-01", "FR-40")
@pytest.mark.parametrize(
    ("final", "code"),
    [
        ({"status": "COMPLETED", "findings_count": 1, "verified_findings": 1}, ExitCode.DEFECT_REPRODUCED),
        ({"status": "COMPLETED", "findings_count": 0}, ExitCode.OK),
        ({"status": "COMPLETED", "findings_count": 4}, ExitCode.DIFFERENT_OR_UNKNOWN),
    ],
)
def test_discover_run_wait_gate(
    cli: Any, api: respx.MockRouter, payloads: Any, tmp_path: Path, as_json: Any, final: dict[str, Any], code: int
) -> None:
    spec = tmp_path / "discovery.yaml"
    spec.write_text("source_ref: s1\nseed: 7\n", encoding="utf-8")
    api.get("/projects/p1").mock(return_value=httpx.Response(200, json=payloads.project))
    create = api.post("/projects/p1/discovery/campaigns").mock(return_value=httpx.Response(202, json=payloads.campaign))
    api.get("/discovery/campaigns/cm1").mock(return_value=httpx.Response(200, json={**payloads.campaign, **final}))
    result = cli("discover", "run", "--project", "p1", "--spec", str(spec), "--wait", "--json")
    assert result.exit_code == code, result.stderr
    sent = json.loads(create.calls.last.request.content)
    assert sent["spec"]["project_id"] == "p1"
    assert sent["spec"]["seed"] == 7
    assert as_json(result)["exit_code"] == code


def _gate_finding(fid: str, status: str, severity: str | None, fingerprint: str) -> dict[str, Any]:
    return {
        "id": fid,
        "campaign_id": "cm1",
        "fingerprint": fingerprint,
        "status": status,
        "expected": "allocated <= ordered",
        "actual": "allocated > ordered",
        "occurrence_count": 1,
        "severity": severity,
        "confidence": "strict" if status == "VERIFIED_DEFECT" else "observation",
    }


@pytest.mark.req("BD-21", "DT-16")
@pytest.mark.parametrize(
    ("options", "known", "code", "gating_verified"),
    [
        ([], None, ExitCode.DEFECT_REPRODUCED, None),
        (["--fail-on-severity", "high"], None, ExitCode.DEFECT_REPRODUCED, 1),
        (["--fail-on-severity", "critical"], None, ExitCode.DIFFERENT_OR_UNKNOWN, 0),
        (["--fail-on-severity", "high"], ["sha256:fp-high"], ExitCode.DIFFERENT_OR_UNKNOWN, 0),
        ([], {"items": [{"fingerprint": "sha256:fp-high"}, {"fingerprint": "sha256:fp-low"}]}, 12, 0),
    ],
)
def test_discover_wait_gate_follows_the_user_selected_severity_and_known_findings(
    cli: Any,
    api: respx.MockRouter,
    payloads: Any,
    tmp_path: Path,
    as_json: Any,
    options: list[str],
    known: Any,
    code: int,
    gating_verified: int | None,
) -> None:
    """BD-21: the CI policy decides which verified findings fail the pipeline; accepted prior findings
    (the baseline) never fail it again, and the candidate left over keeps the gate inconclusive (12),
    never all-clear."""
    final = {**payloads.campaign, "status": "COMPLETED", "findings_count": 4, "verified_findings": 2}
    api.get("/discovery/campaigns/cm1").mock(return_value=httpx.Response(200, json=final))
    findings = [
        _gate_finding("f1", "VERIFIED_DEFECT", "high", "sha256:fp-high"),
        _gate_finding("f2", "VERIFIED_DEFECT", "low", "sha256:fp-low"),
        _gate_finding("f3", "CANDIDATE", "critical", "sha256:fp-candidate"),
        _gate_finding("f4", "EXPECTED_BEHAVIOR", "critical", "sha256:fp-expected"),
    ]
    listed = api.get("/discovery/campaigns/cm1/findings").mock(
        return_value=httpx.Response(200, json=payloads.page(*findings))
    )
    args = ["discover", "wait", "cm1", "--json", *options]
    if known is not None:
        baseline = tmp_path / "known.json"
        baseline.write_text(json.dumps(known), encoding="utf-8")
        args += ["--known-findings", str(baseline)]
    result = cli(*args)
    assert result.exit_code == code, result.output
    data = as_json(result)
    assert data["exit_code"] == code
    if gating_verified is None:
        assert "policy" not in data and not listed.called, "without a policy the server counters decide"
    else:
        assert data["policy"]["gating_verified_findings"] == gating_verified


@pytest.mark.req("BD-21", "DT-16")
def test_discover_wait_gate_rejects_an_unknown_severity_and_a_malformed_baseline(cli: Any, tmp_path: Path) -> None:
    result = cli("discover", "wait", "cm1", "--fail-on-severity", "urgent")
    assert result.exit_code == ExitCode.INFRA_OR_CONFIG
    assert "unknown severity" in result.stderr
    baseline = tmp_path / "known.json"
    baseline.write_text(json.dumps({"fingerprints": "sha256:x"}), encoding="utf-8")
    result = cli("discover", "wait", "cm1", "--known-findings", str(baseline))
    assert result.exit_code == ExitCode.INFRA_OR_CONFIG
    assert "--known-findings" in result.stderr


@pytest.mark.req("DT-01")
def test_discover_commands(cli: Any, api: respx.MockRouter, payloads: Any, as_json: Any) -> None:
    api.post("/discovery/campaigns/cm1/pause").mock(
        return_value=httpx.Response(200, json={**payloads.campaign, "status": "PAUSED"})
    )
    assert as_json(cli("discover", "pause", "cm1", "--json"))["status"] == "PAUSED"
    finding = {
        "id": "f1",
        "campaign_id": "cm1",
        "fingerprint": "fp",
        "status": "CANDIDATE",
        "expected": "a",
        "actual": "b",
        "occurrence_count": 1,
        "confidence": "observation",
        "case_id": "c2",
    }
    api.post("/discovery/findings/f1/reproduce").mock(return_value=httpx.Response(202, json=finding))
    launch = {
        **payloads.approval,
        "id": "ap-launch",
        "case_id": "c2",
        "approval_type": "LAUNCH_PLAN",
        "scope": {
            "approval_type": "LAUNCH_PLAN",
            "project_id": "p1",
            "case_id": "c2",
            "spec_hash": "sha256:11",
            "action": "launch_plan",
            "materials": ["discovery-f1"],
        },
    }
    other = {**payloads.approval, "id": "ap-other", "case_id": "c2"}
    api.get("/cases/c2/approvals").mock(return_value=httpx.Response(200, json=payloads.page(other, launch)))
    result = cli("discover", "reproduce", "f1", "--json")
    assert result.exit_code == 0, result.output
    data = as_json(result)
    assert (data["case_id"], data["plan_id"], data["status"]) == ("c2", "discovery-f1", "approval_required")
    assert data["approval"]["id"] == "ap-launch" and data["finding"]["id"] == "f1"
    assert "bugclone approval review ap-launch" in result.stderr
    review = api.post("/discovery/findings/f1/review").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "f1",
                "campaign_id": "cm1",
                "fingerprint": "fp",
                "status": "VERIFIED_DEFECT",
                "expected": "a",
                "actual": "b",
                "occurrence_count": 1,
                "confidence": "verified",
            },
        )
    )
    assert cli("discover", "review", "f1", "--decision", "confirm-rule").exit_code == 0
    assert json.loads(review.calls.last.request.content)["decision"] == "confirm_rule"


@pytest.mark.req("FR-26", "T-18")
@pytest.mark.parametrize(("fix", "code"), [("VERIFIED_ON_PATCH", 0), ("REGRESSION_FOUND", 12)])
def test_verify_fix_by_capsule_file(
    cli: Any, api: respx.MockRouter, payloads: Any, capsule_bcz: Path, fix: str, code: int
) -> None:
    started = {**payloads.run, "kind": "verify_fix"}
    post = api.post("/capsules/cap1/verify-fix").mock(return_value=httpx.Response(202, json=started))
    api.get("/runs/r1/events").mock(
        return_value=httpx.Response(200, content=payloads.sse(payloads.event(1, "run_terminal")), headers=SSE)
    )
    api.get("/runs/r1").mock(
        return_value=httpx.Response(200, json={**started, "status": "COMPLETED", "fix_verdict": fix})
    )
    result = cli("verify-fix", str(capsule_bcz), "--source", "s2")
    assert result.exit_code == code, result.stderr
    assert json.loads(post.calls.last.request.content)["source_id"] == "s2"


@pytest.mark.req("FR-37")
def test_remote_replay_by_capsule_id(cli: Any, api: respx.MockRouter, payloads: Any) -> None:
    replay_run = {**payloads.run, "kind": "replay"}
    api.post("/capsules/cap1/replays").mock(return_value=httpx.Response(202, json=replay_run))
    api.get("/runs/r1/events").mock(
        return_value=httpx.Response(200, content=payloads.sse(payloads.event(1, "run_terminal")), headers=SSE)
    )
    api.get("/runs/r1").mock(
        return_value=httpx.Response(200, json={**replay_run, "status": "COMPLETED", "verdict": "VERIFIED_REPRODUCTION"})
    )
    assert cli("replay", "cap1").exit_code == ExitCode.DEFECT_REPRODUCED
