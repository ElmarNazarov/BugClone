# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest

from bugclone_sdk import BugCloneClient, RetryPolicy

BASE = "http://127.0.0.1:7460"
API = BASE + "/api/v1"
NOW = "2026-12-20T00:00:00Z"
TOKEN = "bct_test_0123456789"

SCOPE = {"approval_type": "EXPORT_CAPSULE", "project_id": "p1", "spec_hash": "sha256:00", "action": "export_capsule"}
SPEC = {"project_id": "p1", "source_ref": "s1"}


class P:
    """Minimal valid JSON payloads for every response DTO."""

    project = {
        "id": "p1",
        "slug": "demo",
        "name": "demo",
        "status": "ACTIVE",
        "policy_version": 1,
        "policy": {},
        "owner_id": "u1",
        "created_at": NOW,
        "version": 3,
    }
    member = {"project_id": "p1", "principal_id": "u2", "role": "developer"}
    source = {"id": "s1", "project_id": "p1", "kind": "git_revision", "commit_sha": "abc1234", "created_at": NOW}
    artifact = {
        "id": "a1",
        "project_id": "p1",
        "sha256": "0" * 64,
        "media_type": "image/png",
        "bytes": 4,
        "role": "screenshot",
        "classification": "PROJECT_SANITIZED",
        "status": "VALIDATED",
        "uploader_id": "u1",
        "created_at": NOW,
    }
    case = {
        "id": "c1",
        "project_id": "p1",
        "title": "Overshipment",
        "category": "ui_api_data",
        "run_profile": "local_trusted",
        "data_mode": "synthetic_only",
        "budgets": {},
        "external_provider_allowed": False,
        "state": "DRAFT",
        "created_by": "u1",
        "created_at": NOW,
        "updated_at": NOW,
        "version": 1,
    }
    run = {
        "id": "r1",
        "case_id": "c1",
        "project_id": "p1",
        "kind": "reproduce",
        "status": "QUEUED",
        "workflow_id": "wf-1",
        "created_by": "u1",
        "created_at": NOW,
        "next_poll_seconds": 1,
    }
    approval = {
        "id": "ap1",
        "project_id": "p1",
        "approval_type": "EXPORT_CAPSULE",
        "scope": SCOPE,
        "scope_hash": "sha256:abcdef0123456789",
        "status": "PENDING",
        "requested_by": "u1",
        "created_at": NOW,
        "expires_at": NOW,
    }
    capsule = {
        "id": "cap1",
        "case_id": "c1",
        "run_id": "r1",
        "variant": "SOURCE_REFERENCE",
        "verification_state": "VERIFIED",
        "export_gate": "PASSED",
        "created_at": NOW,
        "artifact_id": "a9",
        "manifest_hash": "sha256:" + "1" * 64,
    }
    token = {"id": "t1", "principal_id": "u3", "name": "ci", "scopes": ["case:read"], "expires_at": NOW}
    analysis = {"case_id": "c1", "verdict_hint": "PLAN_READY"}
    event = {"run_id": "r1", "seq": 1, "event_type": "stage_started", "occurred_at": NOW}
    dataset = {"run_id": "r1", "report": {}}
    report = {
        "run_id": "r1",
        "case_id": "c1",
        "kind": "reproduce",
        "status": "COMPLETED",
        "verdict": "VERIFIED_REPRODUCTION",
        "root_cause": "UNKNOWN",
        "fix_verdict": "NOT_TESTED",
        "export_gate": "PASSED",
        "summary": "3/3",
        "verification": {"matched_replays": 3, "total_replays": 3, "negative_control": "PASS"},
    }
    oracle_result = {"run_id": "r1", "outcome": "MATCHED_FAILURE"}
    observation = {"id": "o1", "case_id": "c1", "fact_kind": "OBSERVED", "text_sanitized": "Shipped 18 / Ordered 15"}
    hypothesis = {"id": "h1", "case_id": "c1", "statement": "cumulative check missing"}
    link = {"url": "/api/v1/artifacts/a1/download?token=dl-token", "expires_at": NOW}
    case_artifact = {"case_id": "c1", "artifact": artifact, "role": "screenshot"}
    health = {"status": "ok", "build_version": "0.9.0"}
    ready = {"ready": True, "dependencies": {"db": True}}
    me = {
        "id": "u1",
        "kind": "user",
        "subject": "local",
        "display_name": "Local",
        "disabled": False,
        "system_roles": [],
        "project_roles": {"p1": "owner"},
        "token_scopes": ["case:read", "run:write"],
        "token_project_ids": None,
        "is_bootstrap_admin": True,
        "auth_method": "token",
    }
    worker = {"id": "w1", "pool": "default", "kind": "local", "state": "healthy", "heartbeat_age_seconds": 1.5}
    pool = {"pool_id": "default", "workers": [worker]}
    audit = {"id": "e1", "operation": "case.create", "outcome": "allowed", "occurred_at": NOW}
    audit_export = {
        "id": "x1",
        "project_id": "p1",
        "status": "COMPLETED",
        "artifact_id": "a9",
        "event_count": 3,
        "head_hash": "ab" * 32,
        "chain_verified": True,
        "since": None,
        "until": None,
        "created_at": NOW,
    }
    capabilities = {"tool_version": "0.9.0", "components": [{"component": "docker", "level": "supported"}]}
    adapter = {"manifest": {"kind": "app", "name": "fastapi-postgres", "version": "1.0.0"}}
    integration = {"project_id": "p1", "provider": "github", "enabled": True}
    integration_test = {"provider": "github", "ok": True, "detail": "token scopes ok"}
    experiment = {"id": "x1", "case_id": "c1", "status": "QUEUED", "created_at": NOW}
    visual = {"case_id": "c1", "conclusion": "DIFFERENT"}
    fix = {"id": "f1", "case_id": "c1", "run_id": "r1", "status": "PROPOSED"}
    fix_pending = {
        "id": "f1",
        "case_id": "c1",
        "run_id": "r1",
        "status": "PENDING",
        "diff_artifact_id": None,
        "files_artifact_id": None,
        "rationale": "",
        "evidence_refs": [],
        "requires_approval_for_pr": True,
        "max_context_files": 5,
        "created_at": NOW,
        "finished_at": None,
    }
    adapter_validation = {
        "manifest": {"kind": "app", "name": "my-adapter", "version": "1.0.0"},
        "trust_verdict": "allowlisted_unpinned",
        "approval_id": "ap7",
        "problems": [],
        "reports": [],
    }
    publication = {
        "id": "pub1",
        "project_id": "p1",
        "provider": "github",
        "kind": "issue_comment",
        "destination": "github:acme/shop#7",
        "status": "AWAITING_APPROVAL",
        "approval_id": "ap1",
        "spec_hash": "sha256:33",
        "created_at": NOW,
    }
    campaign = {
        "id": "cm1",
        "project_id": "p1",
        "status": "EXPLORING",
        "spec": SPEC,
        "spec_hash": "sha256:22",
        "created_by": "u1",
        "created_at": NOW,
    }
    coverage = {"campaign_id": "cm1"}
    finding = {
        "id": "fd1",
        "campaign_id": "cm1",
        "fingerprint": "fp",
        "status": "CANDIDATE",
        "expected": "a",
        "actual": "b",
        "occurrence_count": 1,
        "confidence": "observation",
    }
    reproduce = {**finding, "case_id": "c2"}
    reproduce_out = {
        "finding_id": "fd1",
        "case_id": "c2",
        "status": "WAITING_APPROVAL",
        "approval_id": "ap7",
        "plan_id": "discovery-fd1",
        "finding": {**finding, "case_id": "c2"},
    }
    signing_key = {
        "key_id": "sha256:" + "ab" * 32,
        "algorithm": "ed25519",
        "public_key_pem": "-----BEGIN PUBLIC KEY-----\nMCowBQYDK2VwAyEA\n-----END PUBLIC KEY-----\n",
        "fingerprint_sha256": "ab" * 32,
    }
    visual_timeline = {"case_id": "c1", "status": "NOT_BUILT", "reason": "no visual evidence yet"}
    grounding = {"case_id": "c1", "query": {"text": "Shipped 18"}, "status": "NOT_FOUND", "recorded": False}
    overlay = {"case_id": "c1", "overlays": [], "differences": [], "notes": ["no frames"]}
    conflict = {
        "id": "cf1",
        "fingerprint": "sha256:" + "2" * 64,
        "subject": "http_status",
        "kind": "status_mismatch",
        "severity": "strong",
        "blocking": True,
        "summary": "the screenshot shows an error, the HAR shows 200",
    }
    conflict_resolution = {
        "id": "o9",
        "case_id": "c1",
        "conflict_id": "cf1",
        "trusted": "machine",
        "note": "HAR is authoritative",
        "author": "u1",
        "created_at": NOW,
    }
    masked_view = {
        "artifact_id": "a1",
        "project_id": "p1",
        "role": "reviewer",
        "max_visible_level": "internal",
        "mask": "redact",
        "content": {"orders": [{"id": 1, "email": "[masked]"}]},
        "masked_fields": [{"table": "orders", "column": "email", "level": "sensitive", "values_masked": 1}],
    }
    retention = {"project_id": "p1", "dry_run": True, "started_at": NOW, "finished_at": NOW}
    webhook_ack = {"status": "accepted", "provider": "github", "delivery_id": "d-1"}
    invariant = {
        "id": "i1",
        "project_id": "p1",
        "invariant_id": "no-overship",
        "version": 1,
        "spec": {"invariant_id": "no-overship", "provenance": "USER_APPROVED", "scope": "api"},
        "review_status": "PROPOSED",
        "created_by": "u1",
        "created_at": NOW,
    }
    schedule = {
        "id": "sc1",
        "project_id": "p1",
        "cron": "0 3 * * *",
        "spec": SPEC,
        "severity_threshold": "high",
        "enabled": True,
        "approval_status": "PENDING",
        "created_at": NOW,
    }

    @staticmethod
    def page(*items: dict[str, Any], next_cursor: str | None = None) -> dict[str, Any]:
        return {"items": list(items), "next_cursor": next_cursor}


@pytest.fixture
def payloads() -> type[P]:
    return P


FAST_RETRY = RetryPolicy(max_retries=3, backoff_base=0.0, jitter=False)


@pytest.fixture
async def client() -> AsyncIterator[BugCloneClient]:
    async with BugCloneClient(BASE, TOKEN, retry=FAST_RETRY) as c:
        yield c


@pytest.fixture
def isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> Iterator[Any]:
    for name in ("BUGCLONE_TOKEN", "BUGCLONE_API_URL", "BUGCLONE_ALLOW_INSECURE_HTTP"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("BUGCLONE_HOME", str(tmp_path / "home"))
    yield tmp_path / "home"
