# SPDX-License-Identifier: Apache-2.0
"""Browser-runner file contract, upload validation, internal artifact store, event bindings and REST DTOs."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from pydantic import ValidationError

from bugclone_domain.enums import (
    ApprovalType,
    ArtifactRole,
    DataClassification,
    ErrorCode,
    FindingKind,
    Role,
    Scope,
)
from bugclone_domain.models.api import AuditExportOut, FindingReproduceOut, MeOut, WebhookAck
from bugclone_domain.models.approvals import SINGLE_USE_TYPES
from bugclone_domain.models.browser import BrowserProfile, UiActorCredentials, UiPlan, UiResult
from bugclone_domain.models.media import UploadValidation
from bugclone_domain.models.platform import EventPlan, EventPlanBinding, EventStep, HttpEventTransport
from bugclone_domain.protocols import ArtifactRef, ArtifactStore, InternalArtifactStore
from bugclone_domain.schemas import SCHEMAS, api_schemas, render, schema_name
from bugclone_domain.version import PROTOCOL_VERSIONS, UI_RESULT_SCHEMA

OBSERVATION = {
    "phase": "actions",
    "action_index": 0,
    "step_index": 1,
    "action": "fill",
    "ok": True,
    "error": None,
    "text": None,
    "visible": None,
    "url": "http://web:3000/orders/new",
    "screenshot_ref": None,
    "browser": "chromium",
}


# ------------------------------------------------------------------------------ enums
@pytest.mark.req("FR-06", "FR-05", "FP-21", "FP-08")
def test_new_enum_members_have_stable_values() -> None:
    assert ArtifactRole.DOM_SNAPSHOT.value == "dom_snapshot"
    assert ArtifactRole.NETWORK_LOG.value == "network_log"
    assert FindingKind.BANK_ACCOUNT.value == "bank_account"
    assert FindingKind.NATIONAL_ID.value == "national_id"
    assert ApprovalType.PUBLISH_CHECK_RUN.value == "PUBLISH_CHECK_RUN"
    assert ApprovalType.PUBLISH_CHAT.value == "PUBLISH_CHAT"
    assert ApprovalType.FETCH_ATTACHMENT.value == "FETCH_ATTACHMENT"
    # External publication is single-use like the other publish approvals; fetching is not.
    assert {ApprovalType.PUBLISH_CHECK_RUN, ApprovalType.PUBLISH_CHAT} <= SINGLE_USE_TYPES
    assert ApprovalType.FETCH_ATTACHMENT not in SINGLE_USE_TYPES


# ------------------------------------------------------------------------------ browser runner
@pytest.mark.req("FR-23", "FP-07", "T-29")
def test_minimal_guide_ui_result_validates() -> None:
    result = UiResult.model_validate(
        {
            "observations": [OBSERVATION],
            "infra": {"browser_available": True, "errors": []},
            "screenshots": [{"name": "s1.png", "sha256": "a" * 64, "path": "/out/artifacts/s1.png"}],
        }
    )
    assert result.schema_version == UI_RESULT_SCHEMA == PROTOCOL_VERSIONS["ui_result"]
    assert result.infra.runner_ok is True and result.infra.timed_out is False
    assert result.observations[0].action == "fill"


@pytest.mark.req("FR-23", "FP-07", "FT-05")
def test_full_runner_result_parses_and_ignores_unknown_envelope_keys() -> None:
    raw: dict[str, Any] = {
        "schema_version": "bugclone.ui-result.v1",
        "observations": [{**OBSERVATION, "value": "[masked]", "count": 1, "selector": {"testid": "qty"}}],
        "infra": {
            "browser_available": True,
            "errors": [],
            "timed_out": False,
            "runner_ok": True,
            "blocked_egress_attempts": 2,
        },
        "screenshots": [],
        "runner": {"name": "bugclone-browser-runner", "version": "0.9.0", "playwright_version": "1.49.1"},
        "browsers": {"chromium": "131.0.6778.33"},
        "sessions": [
            {
                "key": "chromium|1280x800|buyer-01",
                "browser": "chromium",
                "browser_version": "131.0.6778.33",
                "viewport": [1280, 800],
                "actor": "buyer-01",
                "locale": "en-US",
                "timezone_id": "UTC",
                "color_scheme": "light",
                "reduced_motion": "reduce",
                "device": None,
                "is_mobile": False,
                "service_workers": "block",
            }
        ],
        "details": [
            {
                "phase": "actions",
                "action_index": 0,
                "step_index": 1,
                "value": "[masked]",
                "count": 1,
                "selector_strategy": "testid",
                "http_status": None,
                "duration_ms": 12,
                "text_truncated": False,
                "failure_screenshot": None,
            }
        ],
        "console_errors": [
            {
                "phase": "actions",
                "action_index": 0,
                "step_index": 1,
                "browser": "chromium",
                "kind": "pageerror",
                "message": "TypeError: x is undefined",
                "location": None,
            }
        ],
        "failed_requests": [
            {
                "phase": None,
                "action_index": None,
                "step_index": None,
                "browser": "chromium",
                "method": "GET",
                "url": "https://cdn.example.test/a.js",
                "resource_type": "script",
                "status": None,
                "failure": "blocked by egress policy",
                "blocked": True,
            }
        ],
        "dialogs": [
            {
                "phase": "actions",
                "action_index": 0,
                "step_index": 1,
                "browser": "chromium",
                "type": "confirm",
                "message": "Delete?",
                "handled": "accepted",
            }
        ],
        "notes": ["service workers blocked"],
        "started_at": "2026-12-20T10:00:00.000Z",
        "finished_at": "2026-12-20T10:00:01.500Z",
        "duration_ms": 1500,
        "future_runner_field": {"anything": True},
    }
    result = UiResult.model_validate(raw)
    assert result.observations[0].selector is not None and result.observations[0].selector.testid == "qty"
    assert result.sessions[0].viewport == (1280, 800)
    assert result.failed_requests[0].blocked is True
    assert result.infra.blocked_egress_attempts == 2
    jsonschema.validate(raw, json.loads(render(UiResult)))


@pytest.mark.req("FR-23", "SDD-04")
def test_ui_result_observations_stay_strict() -> None:
    with pytest.raises(ValidationError):
        UiResult.model_validate(
            {"observations": [{**OBSERVATION, "html": "<p>"}], "infra": {"browser_available": True}}
        )
    with pytest.raises(ValidationError):
        UiResult.model_validate({"observations": []})  # infra is mandatory (guide §6)
    with pytest.raises(ValidationError):
        UiResult.model_validate({"infra": {"browser_available": True}, "schema_version": "bugclone.ui-result.v2"})


def _plan(**overrides: Any) -> dict[str, Any]:
    plan: dict[str, Any] = {
        "base_urls": {"web": "http://web:3000"},
        "items": [
            {
                "phase": "actions",
                "action_index": 0,
                "action": {"kind": "ui", "service": "web", "steps": [{"action": "goto", "url": "/orders"}]},
            }
        ],
        "artifacts_dir": "/out/artifacts",
    }
    plan.update(overrides)
    return plan


@pytest.mark.req("FR-23", "FP-07", "TH-05")
def test_ui_plan_validates_and_hides_actor_credentials() -> None:
    plan = UiPlan.model_validate(
        _plan(
            profile={"locale": "de-DE", "timezone_id": "Europe/Berlin", "fixed_time": "2026-12-20T10:00:00+00:00"},
            actors={"buyer-01": {"extra_http_headers": {"Authorization": "Bearer synthetic-token-123"}}},
            allow_origins=["http://api:8000"],
        )
    )
    assert plan.profile.locale == "de-DE" and plan.max_text_chars == 2000 and plan.screenshot_on_failure
    assert "synthetic-token-123" not in repr(plan)
    assert "synthetic-token-123" not in repr(plan.actors["buyer-01"])
    assert BrowserProfile().reduced_motion == "reduce" and BrowserProfile().color_scheme == "light"


@pytest.mark.req("FR-23", "TH-05", "TH-11")
@pytest.mark.parametrize(
    "overrides",
    [
        {"base_urls": {"web": "http://user:pw@web:3000"}},
        {"base_urls": {"web": "file:///etc/passwd"}},
        {"base_urls": {"web": "/relative"}},
        {"artifacts_dir": "/out/../etc"},
        {"allow_origins": ["ftp://files"]},
        {"profile": {"fixed_time": "2026-12-20T10:00:00"}},
        {"profile": {"device_scale_factor": 10}},
        {"max_text_chars": 10},
        {
            "items": [
                {
                    "phase": "teardown",
                    "action_index": 0,
                    "action": {"kind": "ui", "steps": [{"action": "goto", "url": "/"}]},
                }
            ]
        },
    ],
    ids=[
        "url-credentials",
        "file-url",
        "relative-url",
        "dotdot",
        "ftp-origin",
        "naive-time",
        "scale",
        "text-cap",
        "phase",
    ],
)
def test_ui_plan_rejects_unsafe_or_invalid_values(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        UiPlan.model_validate(_plan(**overrides))


@pytest.mark.req("TH-05")
def test_actor_headers_reject_header_injection() -> None:
    with pytest.raises(ValidationError):
        UiActorCredentials(extra_http_headers={"X-Test": "a\r\nSet-Cookie: x"})


# ------------------------------------------------------------------------------ uploads
@pytest.mark.req("FR-03", "NFR-08", "T-02")
@pytest.mark.parametrize(
    ("code", "error", "status"),
    [
        ("invalid", ErrorCode.VALIDATION_FAILED, 422),
        ("unsupported_media", ErrorCode.UNSUPPORTED_MEDIA, 415),
        ("too_large", ErrorCode.PAYLOAD_TOO_LARGE, 413),
    ],
)
def test_upload_validation_maps_rejections_to_error_codes(code: str, error: ErrorCode, status: int) -> None:
    report = UploadValidation(
        ok=False, media_type="application/pdf", reason="rejected", code=code, reason_code="page_limit"
    )
    assert report.error_code() is error and report.http_status() == status


@pytest.mark.req("FR-03", "NFR-18")
def test_upload_validation_defaults() -> None:
    accepted = UploadValidation(ok=True, media_type="image/png", truncated=True, code="too_large")
    assert accepted.code is None and accepted.error_code() is None and accepted.http_status() is None
    rejected = UploadValidation.model_validate({"ok": False, "media_type": "application/octet-stream"})
    assert rejected.code == "invalid" and rejected.http_status() == 422
    with pytest.raises(ValidationError):
        UploadValidation(ok=False, media_type="x/y", code="corrupt")


# ------------------------------------------------------------------------------ internal artifact store
class _PublicStore:
    async def put_quarantined(
        self, project_id: str, stream: AsyncIterator[bytes], media_type: str, max_bytes: int
    ) -> ArtifactRef:
        raise NotImplementedError

    async def publish(self, artifact_id: str, review: Any) -> ArtifactRef:
        raise NotImplementedError

    async def get_stream(self, project_id: str, artifact_id: str, principal: Any) -> AsyncIterator[bytes]:
        raise NotImplementedError


class _InternalStore(_PublicStore):
    async def put_bytes(
        self, project_id: str, data: bytes, media_type: str, classification: DataClassification
    ) -> ArtifactRef:
        raise NotImplementedError

    async def read_bytes(self, ref: ArtifactRef) -> bytes:
        raise NotImplementedError

    def local_path(self, ref: ArtifactRef) -> Path | None:
        return None

    async def delete(self, ref: ArtifactRef) -> bool:
        return False


@pytest.mark.req("FR-49", "T-21")
def test_internal_artifact_store_extends_the_public_protocol() -> None:
    assert isinstance(_InternalStore(), InternalArtifactStore)
    assert not isinstance(_PublicStore(), InternalArtifactStore)
    assert issubclass(InternalArtifactStore, ArtifactStore)
    public_methods = {"put_quarantined", "publish", "get_stream"}
    assert public_methods <= set(dir(ArtifactStore))
    assert not {"put_bytes", "read_bytes", "local_path", "delete"} & set(vars(ArtifactStore))


# ------------------------------------------------------------------------------ events
@pytest.mark.req("FP-11", "FP-12", "FT-19")
def test_event_plan_binding_mirrors_the_runner_shape() -> None:
    plan = EventPlan(
        plan_id="ep1",
        dependency_id="payments",
        steps=[EventStep(step_id="s1", action="publish", channel="payment.settled")],
    )
    binding = EventPlanBinding(plan=plan, transport=HttpEventTransport(service="payments"))
    assert binding.protocol == "http"
    assert binding.transport is not None and binding.transport.publish_path == "/events/{channel}"
    assert EventPlanBinding.model_validate(binding.model_dump(mode="json")) == binding
    with pytest.raises(ValidationError):
        HttpEventTransport(service="payments", publish_path="https://evil.example/hook")
    with pytest.raises(ValidationError):
        EventPlanBinding.model_validate({"plan": plan.model_dump(), "transport": {"service": "x", "extra": 1}})


# ------------------------------------------------------------------------------ REST DTOs
@pytest.mark.req("FR-40", "FP-25", "FR-01")
def test_me_out_parses_the_api_payload() -> None:
    me = MeOut.model_validate(
        {
            "id": "pr_1",
            "kind": "user",
            "subject": "alice@example.test",
            "display_name": "Alice",
            "disabled": False,
            "system_roles": ["operator"],
            "project_roles": {"p1": "owner", "p2": "reviewer"},
            "token_scopes": ["case:read", "run:write"],
            "token_project_ids": ["p1"],
            "is_bootstrap_admin": True,
            "auth_method": "token",
        }
    )
    assert me.project_roles["p1"] is Role.OWNER and Scope.CASE_READ in me.token_scopes
    defaults = MeOut(id="pr_2", kind="user", subject="s", display_name="S")
    assert defaults.token_project_ids is None and defaults.auth_method == "token"
    with pytest.raises(ValidationError):
        MeOut(id="x", kind="user", subject="s", display_name="S", auth_method="password")


@pytest.mark.req("FR-43", "FP-25")
def test_audit_export_and_reproduce_dtos() -> None:
    export = AuditExportOut.model_validate(
        {
            "id": "ae_1",
            "project_id": "p1",
            "status": "COMPLETED",
            "artifact_id": "art_1",
            "event_count": 42,
            "head_hash": "sha256:" + "0" * 64,
            "chain_verified": True,
            "since": None,
            "until": "2026-12-20T00:00:00Z",
            "created_at": "2026-12-20T00:00:01Z",
        }
    )
    assert export.chain_verified and export.event_count == 42
    with pytest.raises(ValidationError):
        AuditExportOut.model_validate(
            {"id": "a", "project_id": "p", "status": "DONE", "created_at": "2026-12-20T00:00:00Z"}
        )

    out = FindingReproduceOut.model_validate({"finding_id": "f1", "case_id": "c1", "run_id": "r1", "status": "QUEUED"})
    assert out.deduplicated is False and out.approval_id is None
    waiting = FindingReproduceOut(finding_id="f1", approval_id="ap1", status="WAITING_APPROVAL")
    assert waiting.case_id is None


@pytest.mark.req("FP-22", "FT-17")
@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({}, "accepted"),
        ({"status": "duplicate"}, "duplicate"),
        ({"status": "ignored", "reason": "event not handled"}, "ignored"),
        ({"ok": True}, "accepted"),
        ({"challenge": "c-123"}, "accepted"),
    ],
)
def test_webhook_ack_accepts_provider_bodies(body: dict[str, Any], status: str) -> None:
    assert WebhookAck.model_validate(body).status == status


# ------------------------------------------------------------------------------ schema export
@pytest.mark.req("FR-40", "FP-23", "SDD-04")
def test_api_schema_export_includes_shared_wire_contracts() -> None:
    exported = api_schemas()
    for name in (
        "ErrorEnvelope",
        "ErrorBody",
        "ErrorCode",
        "ApprovalDecision",
        "Page",
        "MeOut",
        "AuditExportOut",
        "FindingReproduceOut",
        "WebhookAck",
    ):
        model = exported[f"api/{name}.json"]
        schema = json.loads(render(model))
        assert schema["title"] == name == schema_name(model)
        assert schema["$id"] == f"https://bugclone.dev/schemas/{name}"
        jsonschema.Draft202012Validator.check_schema(schema)
    codes = json.loads(render(exported["api/ErrorCode.json"]))
    assert codes["enum"] == [c.value for c in ErrorCode]
    page = json.loads(render(exported["api/Page.json"]))
    assert set(page["properties"]) == {"items", "next_cursor"} and "cursor" in page["description"]
    assert {"ui-plan.v1.json", "ui-result.v1.json"} <= set(SCHEMAS)
