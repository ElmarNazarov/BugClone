# SPDX-License-Identifier: Apache-2.0
"""Experiment requests of contracts 0.11 (§8; FP-14, BD-12, BD-13): typed ``fault``, the free-form
``fault_profile`` validated against ``FaultProfile``, protocol semantics, version variants and pinned
revisions. Synthetic values only."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import select

from bugclone_api.db.models import OutboxMessage
from bugclone_api.services import experiments
from bugclone_domain.models.faults import FaultProfile

DIGEST = "sha256:" + "ab" * 32
FAULT = {
    "target_service": "api",
    "scenarios": [
        {"kind": "retry", "fail_first_n": 2},
        {"kind": "duplicate", "rate": 0.5},
        {"kind": "delay", "delay_ms": 200, "methods": ["GET"], "path_prefix": "/orders"},
    ],
    "seed": 7,
}


async def _post(env: Any, body: dict[str, Any]) -> Any:
    project = await env.create_project()
    case = await env.create_case(project["id"])
    return await env.client.post(
        f"/api/v1/cases/{case['id']}/experiments", json={"attempts": 3, **body}, headers=env.owner.headers
    )


async def _start_payload(env: Any, experiment_id: str) -> dict[str, Any]:
    async with env.session() as session:
        payloads = (
            (
                await session.execute(
                    select(OutboxMessage.payload).where(OutboxMessage.event_type == experiments.START_EVENT)
                )
            )
            .scalars()
            .all()
        )
    return next(p for p in payloads if p["experiment_id"] == experiment_id)


@pytest.mark.req("FP-14", "BD-12")
@pytest.mark.parametrize("field", ["fault", "fault_profile"])
async def test_fault_injection_accepts_a_conforming_profile_in_either_field(env, field: str) -> None:
    response = await _post(env, {"kind": "fault_injection", field: FAULT, "idempotency_key": f"f-{field}"})
    assert response.status_code == 202, response.text
    payload = await _start_payload(env, response.json()["id"])
    typed = FaultProfile.model_validate(FAULT)
    assert payload["fault"] == typed.model_dump(mode="json")
    assert payload["fault_fingerprint"] == typed.fingerprint()
    assert payload["fault"]["scenarios"][1]["only_methods"] == ["GET", "PUT", "DELETE"], "idempotent by default"


@pytest.mark.req("FP-14", "BD-12")
async def test_declared_redelivery_of_non_idempotent_methods_is_accepted(env) -> None:
    fault = {"target_service": "webhook", "scenarios": [{"kind": "duplicate", "rate": 1.0, "only_methods": ["POST"]}]}
    response = await _post(env, {"kind": "fault_injection", "fault": fault, "idempotency_key": "declared"})
    assert response.status_code == 202, response.text
    payload = await _start_payload(env, response.json()["id"])
    assert payload["fault"]["scenarios"][0]["only_methods"] == ["POST"]


@pytest.mark.req("FP-14", "BD-12")
@pytest.mark.security
@pytest.mark.parametrize(
    ("profile", "needle"),
    [
        ({"service": "db", "fault": "latency"}, "target_service"),  # the pre-0.11 free-form shape
        ({"target_service": "api", "scenarios": []}, "scenarios"),
        # duplicating POST without declaring it: ``methods`` is not a duplicate field (only ``only_methods``)
        ({"target_service": "api", "scenarios": [{"kind": "duplicate", "rate": 0.5, "methods": ["POST"]}]}, "methods"),
        ({"target_service": "api", "scenarios": [{"kind": "duplicate", "rate": 0.5, "only_methods": []}]}, "only"),
        ({"target_service": "db", "protocol": "tcp", "scenarios": [{"kind": "duplicate", "rate": 0.5}]}, "protocol"),
        (
            {
                "target_service": "db",
                "protocol": "tcp",
                "scenarios": [{"kind": "failure", "mode": "http_503", "rate": 1}],
            },
            "http_503",
        ),
        (
            {
                "target_service": "db",
                "protocol": "tcp",
                "scenarios": [{"kind": "delay", "delay_ms": 5, "methods": ["GET"]}],
            },
            "filters",
        ),
        ({"target_service": "api", "scenarios": [{"kind": "delay", "delay_ms": 5, "path_prefix": "/a/../b"}]}, ".."),
        ({"target_service": "api", "scenarios": [{"kind": "reorder", "window": 1}]}, "window"),
    ],
)
async def test_non_conforming_fault_profiles_are_rejected(env, code, profile: dict[str, Any], needle: str) -> None:
    response = await _post(env, {"kind": "fault_injection", "fault_profile": profile, "idempotency_key": "bad"})
    assert response.status_code == 422, response.text
    assert code(response) == "VALIDATION_FAILED"
    error = response.json()["error"]
    assert needle in response.text
    if "errors" in error["details"]:
        assert all(e["loc"][0] == "fault_profile" for e in error["details"]["errors"])
        assert all("input" not in e for e in error["details"]["errors"]), "submitted values are not echoed"


@pytest.mark.req("FP-14", "BD-12")
@pytest.mark.parametrize(
    "scenario", [{"kind": "failure", "mode": "reset", "rate": 0}, {"kind": "duplicate", "rate": 0}]
)
async def test_scenarios_that_never_apply_are_rejected(env, code, scenario: dict[str, Any]) -> None:
    fault = {"target_service": "api", "scenarios": [scenario]}
    response = await _post(env, {"kind": "fault_injection", "fault": fault, "idempotency_key": "zero"})
    assert response.status_code == 422 and code(response) == "VALIDATION_FAILED"
    assert response.json()["error"]["details"] == {"rule": "zero_rate", "scenario_index": 0}


@pytest.mark.req("FP-14", "FP-13")
@pytest.mark.parametrize(
    "body",
    [
        {"kind": "fault_injection", "fault": FAULT, "fault_profile": FAULT},
        {"kind": "flaky_repeat", "fault": FAULT},
        {"kind": "fault_injection"},
        {"kind": "flaky_repeat", "fault_profile": FAULT},
        {"kind": "fault_injection", "fault_profile": {"target_service": "api", "pad": "x" * 20_000}},
    ],
)
async def test_fault_fields_belong_to_fault_injection_only(env, code, body: dict[str, Any]) -> None:
    response = await _post(env, {**body, "idempotency_key": "where"})
    assert response.status_code == 422 and code(response) == "VALIDATION_FAILED"


@pytest.mark.req("BD-13", "FP-07")
async def test_version_variants_and_pinned_revisions(env, code) -> None:
    variants = await _post(
        env,
        {
            "kind": "version_variant",
            "variants": [f"api=registry.example.test/shop/api@{DIGEST}", "web=registry.example.test/shop/web:2.4.1"],
            "baseline_ref": "commit:" + "a" * 40,
            "idempotency_key": "vv",
        },
    )
    assert variants.status_code == 202, variants.text
    assert variants.json()["kind"] == "version_variant"
    payload = await _start_payload(env, variants.json()["id"])
    assert payload["spec"]["variants"][0].endswith(DIGEST) and "fault" not in payload
    differential = await _post(
        env,
        {
            "kind": "differential",
            "baseline_ref": "commit:" + "a" * 40,
            "variant_ref": "snapshot:" + DIGEST,
            "idempotency_key": "diff",
        },
    )
    assert differential.status_code == 202, differential.text
    no_variant = await _post(env, {"kind": "differential", "idempotency_key": "diff-0"})
    assert no_variant.status_code == 202, "accepted; the executor ends it BLOCKED (nothing to compare)"
    for bad in (
        {"kind": "version_variant", "variants": []},
        {"kind": "version_variant", "variants": ["api=registry.example.test/shop/api:latest"]},
        {"kind": "version_variant", "variants": ["api=registry.example.test/shop/api"]},
        {"kind": "flaky_repeat", "variants": ["api=registry.example.test/shop/api:1.0"]},
        {"kind": "differential", "baseline_ref": "main", "variant_ref": "commit:" + "b" * 40},
        {"kind": "differential", "baseline_ref": "commit:" + "a" * 40, "variant_ref": "commit:" + "a" * 40},
        {"kind": "flaky_repeat", "variant_ref": "commit:" + "b" * 40},
    ):
        rejected = await _post(env, {**bad, "idempotency_key": "bad-ref"})
        assert rejected.status_code == 422 and code(rejected) == "VALIDATION_FAILED", bad
