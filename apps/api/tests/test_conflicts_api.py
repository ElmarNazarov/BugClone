# SPDX-License-Identifier: Apache-2.0
"""FT-06 through the API: typed conflicts on AnalysisOut, the human resolution route and its use by the next
analysis. The analysis runs the real ``bugclone_analysis`` package on synthetic evidence."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import update

from bugclone_api.db.models import Analysis
from bugclone_api.db.models import Observation as ObservationRow
from bugclone_api.services import analysis as analysis_service
from bugclone_api.services import conflicts as conflict_service
from bugclone_domain.enums import ConfidenceClass, FactKind, PrincipalKind, Role, SourceKind
from bugclone_domain.ids import new_id
from bugclone_domain.models.api import AnalysisOut, ConflictResolutionOut
from bugclone_domain.models.case import CaseSpec, PredicateText, SourceRef
from bugclone_domain.models.common import Locator

analysis_pkg = pytest.importorskip("bugclone_analysis", reason="needs the bugclone-analysis workspace package")


def _spec(case_id: str, project_id: str) -> CaseSpec:
    return CaseSpec(
        case_id=case_id,
        project_id=project_id,
        title="Order 42 shipped more than ordered",
        expected=PredicateText(text="shipped <= ordered"),
        observed=PredicateText(kind="text", text="the order page shows more shipped than ordered"),
        source=SourceRef(kind=SourceKind.GIT_REVISION, commit="c" * 40),
    )


async def _store_evidence(env: Any, case_id: str) -> None:
    rows = [
        ObservationRow(
            id=new_id(), case_id=case_id, source_artifact_id=None,
            locator=Locator(artifact_id="art-shot", kind="bbox", bbox=(0.05, 0.1, 0.7, 0.2)).model_dump(mode="json"),
            fact_kind=FactKind.OBSERVED, text_sanitized="Order 42: Shipped 18 / Ordered 15",
            confidence_class=ConfidenceClass.LIKELY, extractor="tesseract 5.5.0",
            data={"type": "ocr_text", "ocr_confidence": 0.93},
        ),
        ObservationRow(
            id=new_id(), case_id=case_id, source_artifact_id=None,
            locator=Locator(artifact_id="art-log", kind="line", line=12).model_dump(mode="json"),
            fact_kind=FactKind.OBSERVED, text_sanitized="ledger order 42: shipped=15 ordered=15",
            confidence_class=ConfidenceClass.CONFIRMED, extractor="bugclone_media.log",
            data={"type": "log_record", "level": "ERROR"},
        ),
    ]  # fmt: skip
    async with env.tx() as session:
        session.add_all(rows)


async def _analyze(env: Any, case: dict[str, Any], *, typed: bool = True) -> None:
    """What the orchestrator's ``case.analyze`` handler does: stored observations in, new ones recorded."""
    async with env.tx() as session:
        case_row = await session.get(analysis_service.Case, case["id"])
        record, _ = await analysis_service.request(session, case=case_row, requested_by=env.owner.id)
        stored = [
            analysis_service.observation_out(r) for r in await analysis_service.observations_for(session, case["id"])
        ]
    result, _ = await analysis_pkg.analyze_case(case=_spec(case["id"], case["project_id"]), observations=stored)
    stored_ids = {o.id for o in stored}
    update_fields: dict[str, Any] = {"observations": [o for o in result.observations if o.id not in stored_ids]}
    if not typed:
        update_fields["conflicts"] = []  # a producer before contracts 0.11
    async with env.tx() as session:
        await analysis_service.record_result(
            session, analysis_id=record.id, result=result.model_copy(update=update_fields)
        )


async def _analysis(env: Any, case_id: str, user: Any = None) -> AnalysisOut:
    response = await env.client.get(f"/api/v1/cases/{case_id}/analysis", headers=(user or env.owner).headers)
    assert response.status_code == 200, response.text
    return AnalysisOut.model_validate(response.json())


async def _conflicted_case(env: Any, **kw: Any) -> tuple[dict[str, Any], AnalysisOut]:
    project = await env.create_project("Conflicts")
    case = await env.create_case(project["id"])
    await _store_evidence(env, case["id"])
    await _analyze(env, case, **kw)
    return case, await _analysis(env, case["id"])


@pytest.mark.req("FT-06", "FR-09", "FP-09")
async def test_analysis_out_carries_typed_conflicts(env) -> None:
    case, out = await _conflicted_case(env)
    (conflict,) = out.conflicts
    assert conflict.kind == "value_mismatch" and conflict.blocking and not conflict.resolved
    assert {side.modality for side in conflict.sides} == {"visual", "machine"}
    assert conflict.confidence_impact == "all_hypotheses"
    assert out.verdict_hint == "NEEDS_INPUT"
    assert any(o.fact_kind == FactKind.CONFLICT for o in out.observations), "CONFLICT observations stay"
    async with env.session() as session:
        stored = await analysis_service.latest(session, case["id"])
        assert stored is not None and stored.conflicts and stored.conflicts[0]["id"] == conflict.id


@pytest.mark.req("FT-06", "FR-09")
async def test_results_without_the_typed_field_are_decoded_from_observations(env) -> None:
    case, out = await _conflicted_case(env, typed=False)
    assert [c.kind for c in out.conflicts] == ["value_mismatch"]
    async with env.tx() as session:  # an analysis row recorded before migration 0004
        await session.execute(update(Analysis).where(Analysis.case_id == case["id"]).values(conflicts=None))
    legacy = await _analysis(env, case["id"])
    assert [c.fingerprint for c in legacy.conflicts] == [c.fingerprint for c in out.conflicts]


@pytest.mark.req("FT-06", "FR-09", "FP-09")
@pytest.mark.security
async def test_a_human_resolution_is_recorded_and_used_by_the_next_analysis(env, code) -> None:
    case, out = await _conflicted_case(env)
    (conflict,) = out.conflicts
    url = f"/api/v1/cases/{case['id']}/conflicts/{conflict.id}/resolution"
    body = {"trusted": "both", "note": "the UI renders a value the ledger never stored", "idempotency_key": "r-1"}
    created = await env.client.post(url, json=body, headers=env.owner.headers)
    assert created.status_code == 201, created.text
    resolution = ConflictResolutionOut.model_validate(created.json())
    assert (resolution.case_id, resolution.conflict_id, resolution.fingerprint) == (
        case["id"],
        conflict.id,
        conflict.fingerprint,
    )
    assert (resolution.trusted, resolution.author) == ("both", env.owner.id)
    replay = await env.client.post(url, json=body, headers=env.owner.headers)
    assert replay.status_code == 200 and replay.json()["id"] == resolution.id
    clash = await env.client.post(url, json={**body, "trusted": "machine"}, headers=env.owner.headers)
    assert clash.status_code == 409 and code(clash) == "IDEMPOTENCY_CONFLICT"

    now = await _analysis(env, case["id"])
    (resolved,) = now.conflicts
    assert resolved.resolved and not resolved.blocking and resolved.confidence_impact == "none"
    assert resolved.resolution is not None and resolved.resolution.observation_id == resolution.id
    assert resolved.resolution.author == env.owner.id and resolved.resolution.trusted == "both"
    reported = next(o for o in now.observations if o.id == resolution.id)
    assert reported.fact_kind == FactKind.REPORTED and reported.data["kind"] == conflict_service.RESOLUTION_KIND
    assert conflict_service.RESOLUTION_KIND == analysis_pkg.RESOLUTION_KIND
    assert conflict_service.CONFLICT_KIND == analysis_pkg.CONFLICT_KIND

    await _analyze(env, case)  # the next analysis sees the stored decision
    after = await _analysis(env, case["id"])
    (again,) = after.conflicts
    assert again.resolved and not again.blocking
    assert not any(m.field.startswith("evidence_conflict.") for m in after.missing_inputs)
    run_verdicts = {"VERIFIED_REPRODUCTION", "NO_REPRODUCTION", "SYMPTOM_REPRODUCED"}
    assert after.verdict_hint not in run_verdicts, "a resolution never sets a verdict"


@pytest.mark.req("FT-06", "NFR-15", "T-01")
@pytest.mark.security
async def test_resolution_route_rejects_unknown_conflicts_agents_and_outsiders(env, code) -> None:
    case, out = await _conflicted_case(env)
    (conflict,) = out.conflicts
    body = {"trusted": "machine", "idempotency_key": "k"}
    unknown = await env.client.post(
        f"/api/v1/cases/{case['id']}/conflicts/conflict-nope/resolution", json=body, headers=env.owner.headers
    )
    assert unknown.status_code == 404 and code(unknown) == "NOT_FOUND"
    url = f"/api/v1/cases/{case['id']}/conflicts/{conflict.id}/resolution"
    bot = await env.user("conflict-bot", kind=PrincipalKind.SERVICE)
    await env.add_member(case["project_id"], bot.id, Role.DEVELOPER)
    agent = await env.client.post(url, json=body, headers=bot.headers)
    assert agent.status_code == 403 and code(agent) == "FORBIDDEN"
    outsider = await env.user("conflict-outsider")
    hidden = await env.client.post(url, json=body, headers=outsider.headers)
    assert hidden.status_code == 404 and code(hidden) == "NOT_FOUND"
    reviewer = await env.user("conflict-reviewer")
    await env.add_member(case["project_id"], reviewer.id, Role.REVIEWER)
    read_only = await env.client.post(url, json=body, headers=reviewer.headers)
    assert read_only.status_code == 403
    invalid = await env.client.post(url, json={"trusted": "llm", "idempotency_key": "x"}, headers=env.owner.headers)
    assert invalid.status_code == 422 and code(invalid) == "VALIDATION_FAILED"
    secret_note = await env.client.post(
        url,
        json={"trusted": "machine", "note": "see api_key=sk_live_0123456789abcdefABCDEF", "idempotency_key": "n"},
        headers=env.owner.headers,
    )
    assert secret_note.status_code == 201
    assert "sk_live_0123456789abcdefABCDEF" not in secret_note.text
    assert (await _analysis(env, case["id"])).conflicts[0].resolved
