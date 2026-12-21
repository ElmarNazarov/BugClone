# SPDX-License-Identifier: Apache-2.0
"""Visual comparison (FR-16): deterministic pixel diff of two case screenshots, masks, no resizing, a stored
diff artifact, and restricted-content access rules."""

from __future__ import annotations

import io

import pytest
from PIL import Image

from bugclone_domain.enums import Role


def _png(size: tuple[int, int] = (40, 30), block: tuple[int, int, int, int] | None = None) -> bytes:
    image = Image.new("RGB", size, (200, 30, 30))
    if block is not None:
        image.paste((20, 20, 220), block)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


async def _attach(env, project_id: str, case_id: str, data: bytes, role: str, name: str = "shot.png") -> str:
    uploaded = await env.client.post(
        f"/api/v1/projects/{project_id}/artifacts",
        files={"file": (name, data, "image/png")},
        data={"role": role},
        headers=env.owner.headers,
    )
    assert uploaded.status_code in (200, 201), uploaded.text
    artifact_id = uploaded.json()["id"]
    linked = await env.client.post(
        f"/api/v1/cases/{case_id}/artifacts",
        json={"artifact_id": artifact_id, "role": role},
        headers=env.owner.headers,
    )
    assert linked.status_code in (200, 201), linked.text
    return artifact_id


@pytest.mark.req("FR-16")
async def test_visual_comparison_reports_regions_and_stores_diff(env, code) -> None:
    project = await env.create_project()
    case = await env.create_case(project["id"])
    url = f"/api/v1/cases/{case['id']}/visual-comparison"
    empty = await env.client.get(url, headers=env.owner.headers)
    assert empty.status_code == 200
    assert empty.json()["conclusion"] == "INCONCLUSIVE" and len(empty.json()["notes"]) == 2

    expected = await _attach(env, project["id"], case["id"], _png(), "reference_screenshot", "expected.png")
    actual = await _attach(env, project["id"], case["id"], _png(block=(30, 20, 38, 28)), "screenshot")
    compared = await env.client.get(url, headers=env.owner.headers)
    assert compared.status_code == 200, compared.text
    out = compared.json()
    assert out["expected_artifact_id"] == expected and out["actual_artifact_id"] == actual
    assert out["conclusion"] == "DIFFERENT"
    assert out["viewport"] == [40, 30]
    assert 0 < out["pixel_diff_ratio"] < 0.1
    assert out["regions"] and out["regions"][0]["unit"] == "normalized"
    diff_id = out["diff_artifact_id"]
    assert diff_id
    diff = (await env.client.get(f"/api/v1/artifacts/{diff_id}", headers=env.owner.headers)).json()
    assert diff["media_type"] == "image/png" and diff["role"] == "other"
    assert diff["classification"] == "PROJECT_RESTRICTED"
    repeated = (await env.client.get(url, headers=env.owner.headers)).json()
    assert repeated["diff_artifact_id"] == diff_id, "the diff is content-addressed"
    assert repeated["actual_artifact_id"] == actual, "a stored diff is never picked as the actual screenshot"

    masked = await env.client.get(url, params={"mask": "0.7,0.6,1,1"}, headers=env.owner.headers)
    assert masked.json()["conclusion"] == "SAME" and masked.json()["diff_artifact_id"] is None
    tolerant = await env.client.get(url, params={"threshold": 255}, headers=env.owner.headers)
    assert tolerant.json()["conclusion"] == "SAME"

    other_size = await _attach(env, project["id"], case["id"], _png(size=(41, 30)), "screenshot", "wide.png")
    resized = await env.client.get(url, params={"expected": expected, "actual": other_size}, headers=env.owner.headers)
    assert resized.json()["conclusion"] == "INCONCLUSIVE"
    assert "never resized" in resized.json()["notes"][0]


@pytest.mark.req("FR-16", "NFR-15")
@pytest.mark.security
async def test_visual_comparison_validation_and_access(env, code) -> None:
    project = await env.create_project()
    case = await env.create_case(project["id"])
    expected = await _attach(env, project["id"], case["id"], _png(), "reference_screenshot")
    await _attach(env, project["id"], case["id"], _png(block=(0, 0, 4, 4)), "screenshot")
    url = f"/api/v1/cases/{case['id']}/visual-comparison"
    for bad in ("0,0,1", "0.5,0.5,0.4,0.9", "a,b,c,d", "0,0,2,1"):
        response = await env.client.get(url, params={"mask": bad}, headers=env.owner.headers)
        assert response.status_code == 422, bad
        assert code(response) == "VALIDATION_FAILED"
    too_high = await env.client.get(url, params={"threshold": 256}, headers=env.owner.headers)
    assert too_high.status_code == 422

    other_case = await env.create_case(project["id"], title="Other")
    unlinked = await env.client.get(
        f"/api/v1/cases/{other_case['id']}/visual-comparison", params={"expected": expected}, headers=env.owner.headers
    )
    assert unlinked.status_code == 404 and code(unlinked) == "NOT_FOUND"

    reviewer = await env.user("reviewer")
    await env.add_member(project["id"], reviewer.id, Role.REVIEWER)
    restricted = await env.client.get(url, headers=reviewer.headers)
    assert restricted.status_code == 403 and code(restricted) == "FORBIDDEN"
    outsider = await env.user("outsider")
    hidden = await env.client.get(url, headers=outsider.headers)
    assert hidden.status_code == 404
