# SPDX-License-Identifier: Apache-2.0
"""A case registered with a screenshot only, no source and no expected result (T-03, FR-02, FR-03, G-01).

The case, the upload and the analysis request go through the REST API; the analysis is the real
``bugclone_analysis.analyze_case`` the worker runs, fed with the observation the media worker's OCR
extracts from the screenshot (synthetic text). The API must then report HYPOTHESIS_ONLY or NEEDS_INPUT
and must not present a diagnosis: no plan, no code reference, no hypothesis without located evidence.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from bugclone_analysis import analyze_case
from bugclone_api.db.models import OutboxMessage
from bugclone_api.services import analysis
from bugclone_domain.enums import ConfidenceClass, FactKind
from bugclone_domain.models.case import CaseSpec
from bugclone_domain.models.common import Locator
from bugclone_domain.models.evidence import Observation

from .conftest import PNG_BYTES


@pytest.mark.req("FR-02", "FR-03", "G-01", "T-03")
@pytest.mark.parametrize("expected", [None, "shipped <= ordered"], ids=["no-expected", "expected-text-only"])
async def test_screenshot_only_case_is_never_given_a_fabricated_diagnosis(env, expected: str | None) -> None:
    project = await env.create_project()
    body = {"expected": {"text": expected}} if expected else {}
    case = await env.create_case(project["id"], title="Order page shows more shipped than ordered", **body)
    assert case["source_id"] is None
    upload = await env.client.post(
        f"/api/v1/projects/{project['id']}/artifacts",
        files={"file": ("order.png", PNG_BYTES, "image/png")},
        data={"role": "screenshot"},
        headers=env.owner.headers,
    )
    assert upload.status_code == 201, upload.text
    artifact_id = upload.json()["id"]
    attached = await env.client.post(
        f"/api/v1/cases/{case['id']}/artifacts",
        json={"artifact_id": artifact_id, "role": "screenshot"},
        headers=env.owner.headers,
    )
    assert attached.status_code in (200, 201), attached.text
    queued = await env.client.post(f"/api/v1/cases/{case['id']}/analyze", headers=env.owner.headers)
    assert queued.status_code == 202, queued.text

    spec = CaseSpec.model_validate(
        {"case_id": case["id"], "project_id": project["id"], "title": case["title"], "expected": case["expected"]}
    )
    ocr = Observation(
        id="obs-ocr-1",
        case_id=case["id"],
        source_artifact_id=artifact_id,
        locator=Locator(artifact_id=artifact_id, kind="bbox", page=1),
        fact_kind=FactKind.OBSERVED,
        text_sanitized="Shipped 18 / Ordered 15",
        confidence_class=ConfidenceClass.LIKELY,
        extractor="ocr",
    )
    result, plan = await analyze_case(case=spec, observations=[ocr])
    assert plan is None
    async with env.tx() as session:
        (job,) = (
            (await session.execute(select(OutboxMessage).where(OutboxMessage.event_type == "case.analyze")))
            .scalars()
            .all()
        )
        await analysis.record_result(session, analysis_id=job.payload["analysis_id"], result=result)

    out = (await env.client.get(f"/api/v1/cases/{case['id']}/analysis", headers=env.owner.headers)).json()
    assert out["status"] == "DONE"
    assert out["verdict_hint"] in ("HYPOTHESIS_ONLY", "NEEDS_INPUT")
    assert out["plan"] is None and out["code_refs"] == []
    asked = {m["field"] for m in out["missing_inputs"]}
    assert asked & {"source", "expected"}, asked
    located = {o["source_artifact_id"] for o in out["observations"] if o.get("source_artifact_id")}
    assert located == {artifact_id}
    for hypothesis in out["hypotheses"]:
        assert hypothesis["evidence_refs"], "a hypothesis must cite the screenshot evidence"
    state = (await env.client.get(f"/api/v1/cases/{case['id']}", headers=env.owner.headers)).json()["state"]
    assert state in ("NEEDS_INPUT", "READY")
    assert out["verdict_hint"] != "NEEDS_INPUT" or state == "NEEDS_INPUT"
