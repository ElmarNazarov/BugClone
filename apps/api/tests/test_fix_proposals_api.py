# SPDX-License-Identifier: Apache-2.0
"""Fix proposals (FP-17, TH-11): queued generation, stored diff artifacts, never auto-applied, and a draft pull
request only through a CREATE_PULL_REQUEST approval."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from bugclone_api.db.models import IntegrationPublication, OutboxMessage
from bugclone_api.services import fix_proposals, integrations
from bugclone_api.services import runs as run_service
from bugclone_domain.enums import Role, RunStatus, Verdict

DIFF = "--- a/app/totals.py\n+++ b/app/totals.py\n@@ -1 +1 @@\n-total = price\n+total = price - discount\n"


async def _completed_run(env, project_id: str) -> tuple[str, str]:
    case = await env.create_case(project_id)
    run = await env.create_run(case["id"])
    async with env.tx() as session:
        await run_service.transition(session, run["id"], RunStatus.INGESTING)
        await run_service.transition(session, run["id"], RunStatus.PLANNING)
        await run_service.set_outcome(session, run["id"], verdict=Verdict.NO_REPRODUCTION)
        await run_service.transition(session, run["id"], RunStatus.COMPLETED)
    return case["id"], run["id"]


async def _generate(env, proposal_id: str, **result: object) -> None:
    async with env.tx() as session:
        await fix_proposals.record_result(
            session,
            ports=env.ports,
            proposal_id=proposal_id,
            result=fix_proposals.FixProposalResult.model_validate(result),
            created_by=env.owner.id,
        )


@pytest.mark.req("FP-17", "FR-34")
async def test_fix_proposal_is_queued_and_recorded_for_review(env, code) -> None:
    project = await env.create_project()
    case_id, run_id = await _completed_run(env, project["id"])
    url = f"/api/v1/cases/{case_id}/fix-proposals"
    body = {"run_id": run_id, "max_context_files": 3, "idempotency_key": "fp-1"}
    created = await env.client.post(url, json=body, headers=env.owner.headers)
    assert created.status_code == 202, created.text
    proposal = created.json()
    assert proposal["status"] == "PENDING" and proposal["diff_artifact_id"] is None
    assert proposal["requires_approval_for_pr"] is True
    again = await env.client.post(url, json=body, headers=env.owner.headers)
    assert again.status_code == 200 and again.json()["id"] == proposal["id"]
    conflict = await env.client.post(url, json={**body, "max_context_files": 4}, headers=env.owner.headers)
    assert conflict.status_code == 409 and code(conflict) == "IDEMPOTENCY_CONFLICT"
    async with env.session() as session:
        events = (
            (
                await session.execute(
                    select(OutboxMessage).where(OutboxMessage.event_type == fix_proposals.GENERATE_EVENT)
                )
            )
            .scalars()
            .all()
        )
        assert [e.payload["fix_proposal_id"] for e in events] == [proposal["id"]]
        assert events[0].payload["max_context_files"] == 3

    with pytest.raises(Exception, match="non-empty diff"):
        await _generate(env, proposal["id"], status="PROPOSED", diff="  ")
    await _generate(
        env,
        proposal["id"],
        status="PROPOSED",
        diff=DIFF,
        files=[{"path": "app/totals.py", "content": "total = price - discount\n"}],
        rationale="Apply the discount before computing the total.",
        evidence_refs=["oracle:totals"],
    )
    shown = (await env.client.get(f"/api/v1/fix-proposals/{proposal['id']}", headers=env.owner.headers)).json()
    assert shown["status"] == "PROPOSED" and shown["rationale"].startswith("Apply the discount")
    assert shown["diff_artifact_id"] and shown["files_artifact_id"]
    diff_meta = (
        await env.client.get(f"/api/v1/artifacts/{shown['diff_artifact_id']}", headers=env.owner.headers)
    ).json()
    assert diff_meta["role"] == "patch" and diff_meta["classification"] == "PROJECT_RESTRICTED"
    await _generate(env, proposal["id"], status="FAILED")
    unchanged = (await env.client.get(f"/api/v1/fix-proposals/{proposal['id']}", headers=env.owner.headers)).json()
    assert unchanged["status"] == "PROPOSED", "a finished proposal is not overwritten"
    listed = await env.client.get(url, params={"status": "proposed"}, headers=env.owner.headers)
    assert [p["id"] for p in listed.json()["items"]] == [proposal["id"]]

    rejected = await env.client.post(f"/api/v1/fix-proposals/{proposal['id']}/reject", headers=env.owner.headers)
    assert rejected.status_code == 200 and rejected.json()["status"] == "REJECTED"
    twice = await env.client.post(f"/api/v1/fix-proposals/{proposal['id']}/reject", headers=env.owner.headers)
    assert twice.status_code == 409


@pytest.mark.req("FP-17", "NFR-15")
@pytest.mark.security
async def test_fix_proposal_preconditions_and_rbac(env, code) -> None:
    project = await env.create_project()
    case_id, run_id = await _completed_run(env, project["id"])
    other_case = await env.create_case(project["id"], title="Other")
    active_run = await env.create_run(other_case["id"], "active")
    url = f"/api/v1/cases/{case_id}/fix-proposals"
    foreign = await env.client.post(
        url, json={"run_id": active_run["id"], "idempotency_key": "x"}, headers=env.owner.headers
    )
    assert foreign.status_code == 404
    not_done = await env.client.post(
        f"/api/v1/cases/{other_case['id']}/fix-proposals",
        json={"run_id": active_run["id"], "idempotency_key": "y"},
        headers=env.owner.headers,
    )
    assert not_done.status_code == 409
    invalid = await env.client.post(
        url, json={"run_id": run_id, "max_context_files": 99, "idempotency_key": "z"}, headers=env.owner.headers
    )
    assert invalid.status_code == 422
    reviewer = await env.user("reviewer")
    await env.add_member(project["id"], reviewer.id, Role.REVIEWER)
    denied = await env.client.post(url, json={"run_id": run_id, "idempotency_key": "r"}, headers=reviewer.headers)
    assert denied.status_code == 403 and code(denied) == "FORBIDDEN"
    created = (
        await env.client.post(url, json={"run_id": run_id, "idempotency_key": "o"}, headers=env.owner.headers)
    ).json()
    assert (await env.client.get(f"/api/v1/fix-proposals/{created['id']}", headers=reviewer.headers)).status_code == 200
    outsider = await env.user("outsider")
    hidden = await env.client.get(f"/api/v1/fix-proposals/{created['id']}", headers=outsider.headers)
    assert hidden.status_code == 404


@pytest.mark.req("FP-17", "TH-11", "T-21")
@pytest.mark.security
async def test_pull_request_requires_create_pull_request_approval(env, code, monkeypatch) -> None:
    monkeypatch.setenv("BCTEST_GH_TOKEN", "ghp_SyntheticTestToken000000000000000000")
    project = await env.create_project()
    case_id, run_id = await _completed_run(env, project["id"])
    created = (
        await env.client.post(
            f"/api/v1/cases/{case_id}/fix-proposals",
            json={"run_id": run_id, "idempotency_key": "fp"},
            headers=env.owner.headers,
        )
    ).json()
    pr_url = f"/api/v1/fix-proposals/{created['id']}/pull-request"
    pr_body = {"repo": "acme/shop", "base": "main", "head_branch": "bugclone/fix-1", "idempotency_key": "pr-1"}
    pending = await env.client.post(pr_url, json=pr_body, headers=env.owner.headers)
    assert pending.status_code == 409, "no PR before a proposal exists"
    await _generate(
        env,
        created["id"],
        status="PROPOSED",
        diff=DIFF,
        files=[{"path": "app/totals.py", "content": "total = price - discount\n"}],
        rationale="Apply the discount.",
    )
    unconfigured = await env.client.post(pr_url, json=pr_body, headers=env.owner.headers)
    assert unconfigured.status_code == 404
    configured = await env.client.put(
        f"/api/v1/projects/{project['id']}/integrations/github",
        json={"enabled": True, "settings": {"repositories": ["acme/shop"]}, "secret_ref": "env:BCTEST_GH_TOKEN"},
        headers=env.owner.headers,
    )
    assert configured.status_code == 201
    bad_branch = await env.client.post(pr_url, json={**pr_body, "head_branch": "main"}, headers=env.owner.headers)
    assert bad_branch.status_code == 422
    requested = await env.client.post(pr_url, json=pr_body, headers=env.owner.headers)
    assert requested.status_code == 202, requested.text
    approval = requested.json()
    assert approval["approval_type"] == "CREATE_PULL_REQUEST" and approval["status"] == "PENDING"
    assert approval["scope"]["destinations"] == ["github:acme/shop:pull:main<-bugclone/fix-1"]

    developer = await env.user("dev")
    await env.add_member(project["id"], developer.id, Role.DEVELOPER)
    cannot_decide = await env.client.post(
        f"/api/v1/approvals/{approval['id']}/decide",
        json={"decision": "approve", "reviewed_scope_hash": approval["scope_hash"]},
        headers=developer.headers,
    )
    assert cannot_decide.status_code == 403
    decided = await env.client.post(
        f"/api/v1/approvals/{approval['id']}/decide",
        json={"decision": "approve", "reviewed_scope_hash": approval["scope_hash"]},
        headers=env.owner.headers,
    )
    assert decided.status_code == 200
    async with env.session() as session:
        publication = (
            await session.execute(
                select(IntegrationPublication).where(
                    IntegrationPublication.subject_ref == f"fix_proposal:{created['id']}"
                )
            )
        ).scalar_one()
        assert publication.kind == "pull_request" and publication.status == "QUEUED"
        queued = (
            (await session.execute(select(OutboxMessage).where(OutboxMessage.event_type == integrations.PUBLISH_EVENT)))
            .scalars()
            .all()
        )
        assert [m.payload["publication_id"] for m in queued] == [publication.id]
    proposal = (await env.client.get(f"/api/v1/fix-proposals/{created['id']}", headers=env.owner.headers)).json()
    assert proposal["status"] == "PROPOSED", "approving a PR never changes or applies the proposal itself"
