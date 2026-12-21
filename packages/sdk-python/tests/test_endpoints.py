# SPDX-License-Identifier: Apache-2.0
"""Every REST v1 endpoint of the implementation guide §7 is reachable through a typed SDK method."""

from __future__ import annotations

import inspect
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
import respx

from bugclone_domain.enums import ApprovalType, CaseState, RunKind
from bugclone_domain.models.api import (
    AuditExportCreate,
    CampaignCreate,
    CasePatch,
    ExperimentCreate,
    FindingReview,
    GithubIssueImport,
    GithubIssuePublish,
    IntegrationConfig,
    InvariantCreate,
    ManualCorrectionCreate,
    MemberSet,
    OverlayRequest,
    ProjectPatch,
    ScheduleCreate,
    SourceCreate,
    TokenCreate,
)
from bugclone_domain.models.approvals import ApprovalDecision
from bugclone_domain.models.capsule import CapsuleManifest
from bugclone_domain.models.discovery import DiscoverySpec, InvariantSpec
from bugclone_domain.models.faults import FaultProfile
from bugclone_domain.models.oracle import TestPlan
from bugclone_domain.models.platform import AdapterManifest
from bugclone_sdk import BugCloneClient, IntegrationPublishRequest, IssueCommentTarget

BASE = "http://127.0.0.1:7460"
API = "/api/v1"
NOW = "2026-12-20T00:00:00Z"

PLAN = {
    "plan_id": "pl1",
    "case_id": "c1",
    "oracle": {
        "oracle_id": "overshipment",
        "requests": {"get_order": {"method": "GET", "path": "/orders/1", "operation_id": "get_order"}},
        "expected": [{"kind": "http_status", "request": "get_order", "equals": 200}],
        "reference_failure": {"category": "http_error", "predicate": "status == 500"},
    },
}

MANIFEST = CapsuleManifest(
    capsule_id="cap1",
    case_id="c1",
    run_id="r1",
    created_at=datetime(2026, 12, 20, tzinfo=UTC),
    tool_version="0.9.0",
    capsule_variant="SOURCE_REFERENCE",
    verdict="VERIFIED_REPRODUCTION",
    source={"kind": "git_revision", "commit": "abc1234"},
    runtime={},
    oracle_sha256="sha256:00",
    verification={"matched_replays": 3, "total_replays": 3, "negative_control": "PASS"},
    privacy={"gate": "PASSED"},
    files=[],
).model_dump(mode="json")


@dataclass
class Case:
    name: str
    call: Callable[[BugCloneClient], Awaitable[Any]]
    method: str
    path: str
    response: Any
    status: int = 200
    check: Callable[[httpx.Request], None] | None = None


def body(request: httpx.Request) -> Any:
    return json.loads(request.content)


def cases(P: Any) -> list[Case]:
    spec = DiscoverySpec(project_id="p1", source_ref="s1")
    return [
        Case("healthz", lambda c: c.healthz(), "GET", "/healthz", P.health),
        Case("readyz", lambda c: c.readyz(), "GET", "/readyz", P.ready),
        Case("me", lambda c: c.me(), "GET", f"{API}/me", P.me),
        Case("create_token", lambda c: c.create_token(TokenCreate(name="ci")), "POST", f"{API}/tokens", P.token, 201),
        Case(
            "list_tokens",
            lambda c: c.list_tokens(limit=10),
            "GET",
            f"{API}/tokens",
            P.page(P.token, next_cursor="t1"),
            200,
            lambda r: r.url.params["limit"] == "10" or pytest.fail("limit missing"),
        ),
        Case("revoke_token", lambda c: c.revoke_token("t1"), "DELETE", f"{API}/tokens/t1", None, 204),
        Case(
            "create_project",
            lambda c: c.create_project(name="demo"),
            "POST",
            f"{API}/projects",
            P.project,
            201,
            lambda r: body(r) == {"name": "demo", "profile": "local_trusted"} or pytest.fail(r.content.decode()),
        ),
        Case("list_projects", lambda c: c.list_projects(limit=5), "GET", f"{API}/projects", P.page(P.project)),
        Case("get_project", lambda c: c.get_project("p1"), "GET", f"{API}/projects/p1", P.project),
        Case(
            "update_project",
            lambda c: c.update_project("p1", ProjectPatch(name="renamed"), version=3),
            "PATCH",
            f"{API}/projects/p1",
            P.project,
            200,
            lambda r: (r.headers["If-Match"] == "3" and body(r) == {"name": "renamed"}) or pytest.fail("bad patch"),
        ),
        Case("delete_project", lambda c: c.delete_project("p1"), "DELETE", f"{API}/projects/p1", P.approval, 202),
        Case(
            "run_retention",
            lambda c: c.run_retention("p1", dry_run=True),
            "POST",
            f"{API}/projects/p1/retention-runs",
            P.retention,
            200,
            lambda r: body(r) == {"dry_run": True} or pytest.fail(r.content.decode()),
        ),
        Case(
            "set_member",
            lambda c: c.set_member("p1", MemberSet(principal_id="u2", role="developer")),
            "POST",
            f"{API}/projects/p1/members",
            P.member,
        ),
        Case("list_members", lambda c: c.list_members("p1"), "GET", f"{API}/projects/p1/members", P.page(P.member)),
        Case(
            "remove_member", lambda c: c.remove_member("p1", "u2"), "DELETE", f"{API}/projects/p1/members/u2", None, 204
        ),
        Case(
            "create_source",
            lambda c: c.create_source("p1", SourceCreate(kind="git_revision", repo_path="/repo", commit="abc1234")),
            "POST",
            f"{API}/projects/p1/sources",
            P.source,
            201,
        ),
        Case("list_sources", lambda c: c.list_sources("p1"), "GET", f"{API}/projects/p1/sources", P.page(P.source)),
        Case("get_source", lambda c: c.get_source("s1"), "GET", f"{API}/sources/s1", P.source),
        Case(
            "upload_artifact",
            lambda c: c.upload_artifact("p1", b"\x89PNG", role="screenshot", filename="e.png"),
            "POST",
            f"{API}/projects/p1/artifacts",
            P.artifact,
            201,
        ),
        Case("get_artifact", lambda c: c.get_artifact("a1"), "GET", f"{API}/artifacts/a1", P.artifact),
        Case(
            "get_masked_artifact_view",
            lambda c: c.get_masked_artifact_view("a1"),
            "GET",
            f"{API}/artifacts/a1/masked-view",
            P.masked_view,
        ),
        Case(
            "list_project_artifacts",
            lambda c: c.list_project_artifacts("p1", role="screenshot", classification="PROJECT_SANITIZED"),
            "GET",
            f"{API}/projects/p1/artifacts",
            P.page(P.artifact),
            200,
            lambda r: (
                (r.url.params["role"], r.url.params["classification"]) == ("screenshot", "PROJECT_SANITIZED")
                or pytest.fail(str(r.url))
            ),
        ),
        Case(
            "create_download_link",
            lambda c: c.create_download_link("a1"),
            "POST",
            f"{API}/artifacts/a1/download-link",
            P.link,
        ),
        Case(
            "download_artifact",
            lambda c: c.download_artifact("a1", token="dl"),
            "GET",
            f"{API}/artifacts/a1/download",
            b"bytes",
        ),
        Case(
            "download_artifact_prefix",
            lambda c: c.download_artifact_prefix("a1", 3, token="dl"),
            "GET",
            f"{API}/artifacts/a1/download",
            b"bytes",
        ),
        Case(
            "create_case",
            lambda c: c.create_case("p1", "Overshipment", expected="shipped <= ordered"),
            "POST",
            f"{API}/projects/p1/cases",
            P.case,
            201,
            lambda r: (
                body(r)["expected"] == {"kind": "predicate", "text": "shipped <= ordered"}
                or pytest.fail("expected predicate missing")
            ),
        ),
        Case(
            "list_cases",
            lambda c: c.list_cases("p1", state=CaseState.READY),
            "GET",
            f"{API}/projects/p1/cases",
            P.page(P.case),
            200,
            lambda r: r.url.params["state"] == "READY" or pytest.fail("state filter missing"),
        ),
        Case("get_case", lambda c: c.get_case("c1"), "GET", f"{API}/cases/c1", P.case),
        Case(
            "update_case",
            lambda c: c.update_case("c1", CasePatch(expected_version=1, title="New")),
            "PATCH",
            f"{API}/cases/c1",
            P.case,
            200,
            lambda r: body(r) == {"expected_version": 1, "title": "New"} or pytest.fail("bad case patch"),
        ),
        Case("delete_case", lambda c: c.delete_case("c1"), "DELETE", f"{API}/cases/c1", P.approval, 202),
        Case(
            "attach_artifact",
            lambda c: c.attach_artifact("c1", "a1", "screenshot"),
            "POST",
            f"{API}/cases/c1/artifacts",
            P.case_artifact,
            201,
        ),
        Case(
            "attach", lambda c: c.attach("c1", "a1", "screenshot"), "POST", f"{API}/cases/c1/artifacts", P.case_artifact
        ),
        Case(
            "list_case_artifacts",
            lambda c: c.list_case_artifacts("c1", limit=2, cursor="k"),
            "GET",
            f"{API}/cases/c1/artifacts",
            P.page(P.case_artifact),
            200,
            lambda r: dict(r.url.params) == {"limit": "2", "cursor": "k"} or pytest.fail(str(r.url)),
        ),
        Case("analyze_case", lambda c: c.analyze_case("c1"), "POST", f"{API}/cases/c1/analyze", P.analysis),
        Case("get_analysis", lambda c: c.get_analysis("c1"), "GET", f"{API}/cases/c1/analysis", P.analysis),
        Case(
            "list_conflicts",
            lambda c: c.list_conflicts("c1", unresolved_only=True),
            "GET",
            f"{API}/cases/c1/analysis",
            {**P.analysis, "conflicts": [P.conflict]},
        ),
        Case(
            "resolve_conflict",
            lambda c: c.resolve_conflict("c1", "cf1", trusted="machine", note="HAR is authoritative"),
            "POST",
            f"{API}/cases/c1/conflicts/cf1/resolution",
            P.conflict_resolution,
            201,
            lambda r: (
                (body(r)["trusted"], body(r)["note"], body(r)["idempotency_key"])
                == ("machine", "HAR is authoritative", r.headers["Idempotency-Key"])
                or pytest.fail(r.content.decode())
            ),
        ),
        Case(
            "list_observations",
            lambda c: c.list_observations("c1"),
            "GET",
            f"{API}/cases/c1/observations",
            P.page(P.observation),
        ),
        Case(
            "list_hypotheses",
            lambda c: c.list_hypotheses("c1"),
            "GET",
            f"{API}/cases/c1/hypotheses",
            P.page(P.hypothesis),
        ),
        Case(
            "submit_plan",
            lambda c: c.submit_plan("c1", TestPlan.model_validate(PLAN)),
            "POST",
            f"{API}/cases/c1/plans",
            P.analysis,
        ),
        Case(
            "start_run",
            lambda c: c.start_run("c1", data_mode="synthetic_only", idempotency_key="k-1"),
            "POST",
            f"{API}/cases/c1/runs",
            P.run,
            202,
            lambda r: (
                (body(r)["idempotency_key"] == "k-1" == r.headers["Idempotency-Key"])
                or pytest.fail("idempotency key mismatch")
            ),
        ),
        Case("get_run", lambda c: c.get_run("r1"), "GET", f"{API}/runs/r1", P.run),
        Case("list_runs", lambda c: c.list_runs("c1"), "GET", f"{API}/cases/c1/runs", P.page(P.run)),
        Case(
            "list_run_events",
            lambda c: c.list_run_events("r1", after=4, limit=500),
            "GET",
            f"{API}/runs/r1/events",
            P.page(P.event),
            200,
            lambda r: dict(r.url.params) == {"after": "4", "limit": "500"} or pytest.fail(str(r.url)),
        ),
        Case(
            "list_project_runs",
            lambda c: c.list_project_runs("p1", status="completed", kind=RunKind.REPRODUCE),
            "GET",
            f"{API}/projects/p1/runs",
            P.page(P.run),
            200,
            lambda r: (
                (r.url.params["status"], r.url.params["kind"]) == ("completed", "reproduce") or pytest.fail(str(r.url))
            ),
        ),
        Case("cancel_run", lambda c: c.cancel_run("r1"), "POST", f"{API}/runs/r1/cancel", P.run),
        Case("retry_run", lambda c: c.retry_run("r1", "flaky infra"), "POST", f"{API}/runs/r1/retry", P.run),
        Case(
            "resume_run",
            lambda c: c.resume_run("r1", "uploaded the missing HAR"),
            "POST",
            f"{API}/runs/r1/resume",
            {**P.run, "status": "WAITING_INPUT"},
            202,
            lambda r: body(r) == {"reason": "uploaded the missing HAR"} or pytest.fail(r.content.decode()),
        ),
        Case("get_run_datasets", lambda c: c.get_run_datasets("r1"), "GET", f"{API}/runs/r1/datasets", P.dataset),
        Case(
            "list_oracle_results",
            lambda c: c.list_oracle_results("r1"),
            "GET",
            f"{API}/runs/r1/oracle-results",
            P.page(P.oracle_result),
        ),
        Case("get_report", lambda c: c.get_report("r1"), "GET", f"{API}/runs/r1/report", P.report),
        Case(
            "list_case_approvals",
            lambda c: c.list_case_approvals("c1", limit=5, status="pending", approval_type="export_capsule"),
            "GET",
            f"{API}/cases/c1/approvals",
            P.page(P.approval),
            200,
            lambda r: (
                dict(r.url.params) == {"limit": "5", "status": "PENDING", "approval_type": "EXPORT_CAPSULE"}
                or pytest.fail(str(r.url))
            ),
        ),
        Case(
            "list_project_approvals",
            lambda c: c.list_project_approvals("p1", status="PENDING", approval_type=ApprovalType.LAUNCH_PLAN),
            "GET",
            f"{API}/projects/p1/approvals",
            P.page(P.approval),
            200,
            lambda r: (
                (r.url.params["status"], r.url.params["approval_type"]) == ("PENDING", "LAUNCH_PLAN")
                or pytest.fail(str(r.url))
            ),
        ),
        Case("get_approval", lambda c: c.get_approval("ap1"), "GET", f"{API}/approvals/ap1", P.approval),
        Case(
            "decide_approval",
            lambda c: c.decide_approval(
                "ap1", ApprovalDecision(decision="approve", reviewed_scope_hash="sha256:abcdef0123456789")
            ),
            "POST",
            f"{API}/approvals/ap1/decide",
            P.approval,
        ),
        Case("request_capsule", lambda c: c.request_capsule("r1"), "POST", f"{API}/runs/r1/capsules", P.capsule, 202),
        Case("get_capsule", lambda c: c.get_capsule("cap1"), "GET", f"{API}/capsules/cap1", P.capsule),
        Case(
            "get_capsule_manifest",
            lambda c: c.get_capsule_manifest("cap1"),
            "GET",
            f"{API}/capsules/cap1/manifest",
            {"manifest_hash": "sha256:" + "1" * 64, "manifest": MANIFEST},
        ),
        Case("get_signing_key", lambda c: c.get_signing_key(), "GET", f"{API}/capsules/signing-key", P.signing_key),
        Case(
            "replay_capsule",
            lambda c: c.replay_capsule("cap1", source_id="s1"),
            "POST",
            f"{API}/capsules/cap1/replays",
            {**P.run, "kind": RunKind.REPLAY.value},
            202,
        ),
        Case(
            "verify_fix",
            lambda c: c.verify_fix("cap1", "s2"),
            "POST",
            f"{API}/capsules/cap1/verify-fix",
            {**P.run, "kind": "verify_fix"},
            202,
        ),
        Case(
            "import_github_issue",
            lambda c: c.import_github_issue(GithubIssueImport(project_id="p1", repo="acme/shop", issue_number=7)),
            "POST",
            f"{API}/integrations/github/issues/import",
            P.case,
        ),
        Case(
            "publish_github_issue",
            lambda c: c.publish_github_issue(
                GithubIssuePublish(run_id="r1", repo="acme/shop", issue_number=7, idempotency_key="k")
            ),
            "POST",
            f"{API}/integrations/github/issues/publish",
            {**P.approval, "approval_type": ApprovalType.PUBLISH_ISSUE.value},
        ),
        Case(
            "configure_integration",
            lambda c: c.configure_integration("p1", "github", IntegrationConfig(secret_ref="env:GITHUB_TOKEN")),
            "PUT",
            f"{API}/projects/p1/integrations/github",
            P.integration,
        ),
        Case(
            "test_integration",
            lambda c: c.test_integration("p1", "github"),
            "POST",
            f"{API}/projects/p1/integrations/github/test",
            P.integration_test,
        ),
        Case(
            "deliver_webhook",
            lambda c: c.deliver_webhook("github", b"{}", headers={"X-Hub-Signature-256": "sha256=00"}, project_id="p1"),
            "POST",
            f"{API}/integrations/github/webhooks",
            P.webhook_ack,
            200,
            lambda r: r.url.params["project_id"] == "p1" or pytest.fail(str(r.url)),
        ),
        Case(
            "list_integrations",
            lambda c: c.list_integrations("p1"),
            "GET",
            f"{API}/projects/p1/integrations",
            [P.integration],
        ),
        Case(
            "get_integration",
            lambda c: c.get_integration("p1", "github"),
            "GET",
            f"{API}/projects/p1/integrations/github",
            P.integration,
        ),
        Case(
            "delete_integration",
            lambda c: c.delete_integration("p1", "github"),
            "DELETE",
            f"{API}/projects/p1/integrations/github",
            None,
            204,
        ),
        Case(
            "publish_report",
            lambda c: c.publish_report(
                "p1",
                "github",
                IntegrationPublishRequest(
                    run_id="r1",
                    target=IssueCommentTarget(provider="github", container="acme/shop", item="7"),
                    idempotency_key="pub-1",
                ),
            ),
            "POST",
            f"{API}/projects/p1/integrations/github/publish",
            P.approval,
            202,
            lambda r: (
                body(r)["target"]
                == {"kind": "issue_comment", "provider": "github", "container": "acme/shop", "item": "7"}
                or pytest.fail(r.content.decode())
            ),
        ),
        Case(
            "list_publications",
            lambda c: c.list_publications("p1", status="published"),
            "GET",
            f"{API}/projects/p1/publications",
            P.page(P.publication),
            200,
            lambda r: r.url.params["status"] == "PUBLISHED" or pytest.fail(str(r.url)),
        ),
        Case("get_publication", lambda c: c.get_publication("pub1"), "GET", f"{API}/publications/pub1", P.publication),
        Case("list_workers", lambda c: c.list_workers(), "GET", f"{API}/admin/workers", [P.worker]),
        Case("list_worker_pools", lambda c: c.list_worker_pools(), "GET", f"{API}/worker-pools", [P.pool]),
        Case(
            "get_worker_pool_health",
            lambda c: c.get_worker_pool_health("default"),
            "GET",
            f"{API}/worker-pools/default/health",
            P.pool,
        ),
        Case(
            "list_audit_events", lambda c: c.list_audit_events("p1"), "GET", f"{API}/projects/p1/audit", P.page(P.audit)
        ),
        Case(
            "create_audit_export",
            lambda c: c.create_audit_export("p1", AuditExportCreate()),
            "POST",
            f"{API}/projects/p1/audit-exports",
            P.audit_export,
            201,
        ),
        Case("get_capabilities", lambda c: c.get_capabilities(), "GET", f"{API}/capabilities", P.capabilities),
        Case("list_adapters", lambda c: c.list_adapters(), "GET", f"{API}/adapters", [P.adapter]),
        Case(
            "validate_adapter",
            lambda c: c.validate_adapter(
                AdapterManifest(kind="app", name="my-adapter", version="1.0.0"), project_id="p1"
            ),
            "POST",
            f"{API}/adapters/validate",
            P.adapter_validation,
            202,
            lambda r: r.url.params["project_id"] == "p1" or pytest.fail(str(r.url)),
        ),
        Case(
            "create_experiment",
            lambda c: c.create_experiment("c1", ExperimentCreate(kind="flaky_repeat", idempotency_key="e1")),
            "POST",
            f"{API}/cases/c1/experiments",
            P.experiment,
            202,
        ),
        Case(
            "create_experiment",
            lambda c: c.create_experiment(
                "c1",
                kind="fault_injection",
                attempts=3,
                browsers=["chromium"],
                fault=FaultProfile(target_service="api", scenarios=[{"kind": "delay", "delay_ms": 250}]),
            ),
            "POST",
            f"{API}/cases/c1/experiments",
            P.experiment,
            202,
            lambda r: (
                (
                    (body(r)["fault"]["target_service"], body(r)["fault"]["scenarios"][0]["delay_ms"]) == ("api", 250)
                    and body(r)["browsers"] == ["chromium"]
                    and not body(r).get("fault_profile")
                )
                or pytest.fail(r.content.decode())
            ),
        ),
        Case(
            "create_experiment",
            lambda c: c.create_experiment(
                "c1",
                kind="version_variant",
                variants=["api=registry.example.test/api:1.2.3"],
                baseline_ref="commit:abc1234",
            ),
            "POST",
            f"{API}/cases/c1/experiments",
            P.experiment,
            202,
            lambda r: (
                (body(r)["variants"], body(r)["baseline_ref"])
                == (["api=registry.example.test/api:1.2.3"], "commit:abc1234")
                or pytest.fail(r.content.decode())
            ),
        ),
        Case("get_experiment", lambda c: c.get_experiment("x1"), "GET", f"{API}/experiments/x1", P.experiment),
        Case(
            "list_experiments",
            lambda c: c.list_experiments("c1", status="COMPLETED"),
            "GET",
            f"{API}/cases/c1/experiments",
            P.page(P.experiment),
            200,
            lambda r: r.url.params["status"] == "COMPLETED" or pytest.fail(str(r.url)),
        ),
        Case(
            "cancel_experiment",
            lambda c: c.cancel_experiment("x1"),
            "POST",
            f"{API}/experiments/x1/cancel",
            P.experiment,
        ),
        Case(
            "get_visual_comparison",
            lambda c: c.get_visual_comparison(
                "c1", expected="a1", actual="a2", masks=[(0, 0, 0.5, 0.25), "0.5,0.5,1,1"], threshold=8
            ),
            "GET",
            f"{API}/cases/c1/visual-comparison",
            P.visual,
            200,
            lambda r: (
                (
                    r.url.params.get_list("mask") == ["0,0,0.5,0.25", "0.5,0.5,1,1"]
                    and (r.url.params["expected"], r.url.params["actual"], r.url.params["threshold"])
                    == ("a1", "a2", "8")
                )
                or pytest.fail(str(r.url))
            ),
        ),
        Case(
            "get_visual_timeline",
            lambda c: c.get_visual_timeline("c1"),
            "GET",
            f"{API}/cases/c1/visual-timeline",
            P.visual_timeline,
        ),
        Case(
            "ground_visual",
            lambda c: c.ground_visual("c1", text="Shipped 18"),
            "POST",
            f"{API}/cases/c1/visual-timeline/ground",
            P.grounding,
            200,
            lambda r: body(r) == {"text": "Shipped 18"} or pytest.fail(r.content.decode()),
        ),
        Case(
            "correct_visual_observation",
            lambda c: c.correct_visual_observation(
                "c1", ManualCorrectionCreate(observation_id="vo1", action="replace_text", text="Shipped 18")
            ),
            "POST",
            f"{API}/cases/c1/visual-timeline/corrections",
            {**P.visual_timeline, "status": "PENDING"},
            200,
            lambda r: (
                (body(r)["action"], body(r)["idempotency_key"]) == ("replace_text", r.headers["Idempotency-Key"])
                or pytest.fail(r.content.decode())
            ),
        ),
        Case(
            "create_visual_overlays",
            lambda c: c.create_visual_overlays("c1", OverlayRequest(frame_ids=["f1"], masks=[(0, 0, 0.5, 0.5)])),
            "POST",
            f"{API}/cases/c1/visual-timeline/overlays",
            P.overlay,
            200,
            lambda r: (
                (body(r)["frame_ids"], body(r)["masks"]) == (["f1"], [[0.0, 0.0, 0.5, 0.5]])
                or pytest.fail(r.content.decode())
            ),
        ),
        Case(
            "create_fix_proposal",
            lambda c: c.create_fix_proposal("c1", "r1", max_context_files=3),
            "POST",
            f"{API}/cases/c1/fix-proposals",
            P.fix_pending,
            202,
            lambda r: (body(r)["run_id"], body(r)["max_context_files"]) == ("r1", 3) or pytest.fail(r.content.decode()),
        ),
        Case(
            "list_fix_proposals",
            lambda c: c.list_fix_proposals("c1", status="pending"),
            "GET",
            f"{API}/cases/c1/fix-proposals",
            P.page(P.fix_pending),
            200,
            lambda r: r.url.params["status"] == "PENDING" or pytest.fail(str(r.url)),
        ),
        Case("get_fix_proposal", lambda c: c.get_fix_proposal("f1"), "GET", f"{API}/fix-proposals/f1", P.fix),
        Case(
            "reject_fix_proposal",
            lambda c: c.reject_fix_proposal("f1"),
            "POST",
            f"{API}/fix-proposals/f1/reject",
            {**P.fix, "status": "REJECTED"},
        ),
        Case(
            "request_fix_pull_request",
            lambda c: c.request_fix_pull_request("f1", repo="acme/shop", base="main", head_branch="bugclone/fix-1"),
            "POST",
            f"{API}/fix-proposals/f1/pull-request",
            {**P.approval, "approval_type": "CREATE_PULL_REQUEST"},
            202,
            lambda r: (
                (
                    (body(r)["repo"], body(r)["head_branch"]) == ("acme/shop", "bugclone/fix-1")
                    and body(r)["idempotency_key"]
                )
                or pytest.fail(r.content.decode())
            ),
        ),
        Case(
            "create_campaign",
            lambda c: c.create_campaign("p1", CampaignCreate(spec=spec, idempotency_key="cm")),
            "POST",
            f"{API}/projects/p1/discovery/campaigns",
            P.campaign,
            202,
        ),
        Case(
            "list_campaigns",
            lambda c: c.list_campaigns("p1", status="EXPLORING"),
            "GET",
            f"{API}/projects/p1/discovery/campaigns",
            P.page(P.campaign),
            200,
            lambda r: r.url.params["status"] == "EXPLORING" or pytest.fail(str(r.url)),
        ),
        Case("get_campaign", lambda c: c.get_campaign("cm1"), "GET", f"{API}/discovery/campaigns/cm1", P.campaign),
        Case(
            "pause_campaign",
            lambda c: c.pause_campaign("cm1"),
            "POST",
            f"{API}/discovery/campaigns/cm1/pause",
            P.campaign,
        ),
        Case(
            "resume_campaign",
            lambda c: c.resume_campaign("cm1"),
            "POST",
            f"{API}/discovery/campaigns/cm1/resume",
            P.campaign,
        ),
        Case(
            "cancel_campaign",
            lambda c: c.cancel_campaign("cm1"),
            "POST",
            f"{API}/discovery/campaigns/cm1/cancel",
            P.campaign,
        ),
        Case(
            "get_campaign_coverage",
            lambda c: c.get_campaign_coverage("cm1"),
            "GET",
            f"{API}/discovery/campaigns/cm1/coverage",
            P.coverage,
        ),
        Case(
            "list_campaign_findings",
            lambda c: c.list_campaign_findings("cm1", status="CANDIDATE", severity="high"),
            "GET",
            f"{API}/discovery/campaigns/cm1/findings",
            P.page(P.finding),
            200,
            lambda r: (
                (r.url.params["status"], r.url.params["severity"]) == ("CANDIDATE", "high") or pytest.fail(str(r.url))
            ),
        ),
        Case("get_finding", lambda c: c.get_finding("fd1"), "GET", f"{API}/discovery/findings/fd1", P.finding),
        Case(
            "review_finding",
            lambda c: c.review_finding("fd1", FindingReview(decision="confirm_rule")),
            "POST",
            f"{API}/discovery/findings/fd1/review",
            P.finding,
        ),
        Case(
            "reproduce_finding",
            lambda c: c.reproduce_finding("fd1"),
            "POST",
            f"{API}/discovery/findings/fd1/reproduce",
            P.reproduce,
            202,
        ),
        Case(
            "list_invariants",
            lambda c: c.list_invariants("p1", review_status="APPROVED", invariant_id="no-overship"),
            "GET",
            f"{API}/projects/p1/invariants",
            P.page(P.invariant),
            200,
            lambda r: (
                (r.url.params["review_status"], r.url.params["invariant_id"]) == ("APPROVED", "no-overship")
                or pytest.fail(str(r.url))
            ),
        ),
        Case(
            "create_invariant",
            lambda c: c.create_invariant(
                "p1",
                InvariantCreate(
                    spec=InvariantSpec(invariant_id="no-overship", provenance="USER_APPROVED", scope="api")
                ),
            ),
            "POST",
            f"{API}/projects/p1/invariants",
            P.invariant,
            201,
        ),
        Case(
            "list_schedules",
            lambda c: c.list_schedules("p1"),
            "GET",
            f"{API}/projects/p1/discovery/schedules",
            P.page(P.schedule),
        ),
        Case(
            "create_schedule",
            lambda c: c.create_schedule("p1", ScheduleCreate(cron="0 3 * * *", spec=spec)),
            "POST",
            f"{API}/projects/p1/discovery/schedules",
            P.schedule,
            201,
        ),
    ]


#: Public methods intentionally not in the table: helpers built on top of the endpoints above,
#: exercised by dedicated tests (pagination, SSE, waiting, downloads).
HELPERS = {
    "paginate",
    "collect",
    "verify_capsule_signature",
    "aclose",
    "stream_events",
    "events",
    "wait_for_run",
    "wait_for_capsule",
    "wait_for_campaign",
    "wait_for_experiment",
    "wait_for_fix_proposal",
    "download_artifact_to",
    "download_capsule",
    "base_url",
}


@pytest.fixture
def endpoint_cases(payloads: Any) -> list[Case]:
    return cases(payloads)


@pytest.mark.req("FR-40", "FR-39", "FR-43", "FR-47")
async def test_every_endpoint_is_called_with_the_documented_route(
    client: BugCloneClient, endpoint_cases: list[Case]
) -> None:
    for case in endpoint_cases:
        with respx.mock(assert_all_called=True) as mock:
            if isinstance(case.response, bytes):
                response = httpx.Response(case.status, content=case.response)
            elif case.response is None:
                response = httpx.Response(case.status)
            else:
                response = httpx.Response(case.status, json=case.response)
            route = mock.route(method=case.method, url=f"{BASE}{case.path}").mock(return_value=response)
            result = await case.call(client)
            request = route.calls.last.request
            assert request.headers["Authorization"].startswith("Bearer "), case.name
            assert request.headers["X-Request-ID"], case.name
            if case.method in ("POST", "PUT", "PATCH", "DELETE"):
                assert request.headers.get("Idempotency-Key"), case.name
            if case.check is not None:
                case.check(request)
            if case.response is not None and not isinstance(case.response, bytes):
                assert result is not None, case.name


@pytest.mark.req("FR-40")
def test_endpoint_table_covers_every_public_method(payloads: Any) -> None:
    public = {
        name
        for name, member in inspect.getmembers(BugCloneClient)
        if not name.startswith("_") and (inspect.isfunction(member) or isinstance(member, property))
    }
    covered = {c.name for c in cases(payloads)}
    assert public - covered - HELPERS == set()
    assert covered <= public
