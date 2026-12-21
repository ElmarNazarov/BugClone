# SPDX-License-Identifier: Apache-2.0
"""Wave-4 additive contract changes (0.11): capsule manifest envelope, publish request, finding hand-off,
evidence conflicts, the visual laboratory, lenient scopes, the signing key, FP-14 fault profiles,
experiment arms, actor auth, capsule portability and the campaign approval transitions.

Every document written before 0.11 keeps its exact JSON form; the hashes below were computed with the
0.10 models (``git archive`` of the previous ``main``) before the additions and must never change.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import CampaignStatus, ConfidenceClass, FindingStatus, Scope
from bugclone_domain.errors import InvalidStateTransition
from bugclone_domain.models.api import (
    AnalysisOut,
    CampaignOut,
    CapsuleManifestOut,
    ConflictResolutionCreate,
    ConflictResolutionOut,
    ExperimentCreate,
    FindingOut,
    FindingReproduceOut,
    GroundingRequest,
    GroundingResultOut,
    IntegrationPublishRequest,
    InvariantOut,
    ManualCorrectionCreate,
    MeOut,
    OverlayOut,
    OverlayRequest,
    SigningKeyOut,
    VisualCompareRequest,
    VisualTimelineOut,
)
from bugclone_domain.models.app import AppSpec, AuthSpec, LaunchManifest
from bugclone_domain.models.capsule import CapsuleManifest, CapsulePortability, ExperimentSummary
from bugclone_domain.models.evidence import AnalysisResult, EvidenceConflict
from bugclone_domain.models.faults import (
    DuplicateScenario,
    FaultEvent,
    FaultEventLog,
    FaultProfile,
    ReorderScenario,
)
from bugclone_domain.models.integrations import ChatMessageTarget, CheckRunTarget, IssueCommentTarget
from bugclone_domain.models.platform import ExperimentResult, ExperimentVariantResult
from bugclone_domain.models.visual import (
    ManualCorrection,
    VisualDifference,
    VisualTimeline,
    normalized_box,
)
from bugclone_domain.schemas import API_EXTRA_SCHEMAS, SCHEMAS, api_schemas
from bugclone_domain.state import allowed_campaign_transitions, check_campaign_transition
from bugclone_domain.version import CONTRACTS_VERSION, PROTOCOL_VERSIONS

TS = datetime(2026, 12, 20, tzinfo=UTC)
SHA = "ab" * 32

# Hashes of the same documents under the 0.10 models (see module docstring).
MANIFEST_HASH_0_10 = "sha256:e615a62fe86aca0b3741aea56e6ddeb94c7b7f1e1cd754d1491ebad37c881c6b"
EXPERIMENT_HASH_0_10 = "sha256:b634f36e84064cc9831251cfe6c7c9b858b615e0c361c65ae869295354e94c05"
ANALYSIS_HASH_0_10 = "sha256:7a274ba186d0fc9fd56bd86e8a2163136f31c53dfe3eeef3aa2c7ee0148884e8"


def _manifest_doc(**extra: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "capsule_id": "cap_demo",
        "case_id": "case_demo",
        "run_id": "run_demo",
        "created_at": TS,
        "tool_version": "0.9.0",
        "capsule_variant": "SOURCE_REFERENCE",
        "verdict": "VERIFIED_REPRODUCTION",
        "source": {"kind": "git_revision", "commit": "0" * 40, "snapshot_sha256": SHA},
        "runtime": {"images": ["example.test/api@sha256:" + SHA], "adapter": "fastapi", "adapter_version": "1.0.0"},
        "oracle_sha256": SHA,
        "verification": {"matched_replays": 3, "total_replays": 3, "negative_control": "PASS"},
        "privacy": {"gate": "PASSED", "findings_count": 0},
        "files": [
            {"path": "oracle/oracle.json", "sha256": SHA, "bytes": 120, "role": "oracle"},
            {"path": "tests/negative-control/oracle.json", "sha256": SHA, "bytes": 90, "role": "oracle"},
        ],
        "limitations": ["synthetic data only"],
    }
    doc.update(extra)
    return doc


def _portability_doc() -> dict[str, Any]:
    """The shape ``bugclone_capsule`` writes to ``app/portability.json``."""
    return {
        "schema_version": "bugclone.portability.v1",
        "support_profile_ids": ["fastapi@1.0.0/postgresql/local_trusted"],
        "run_profile": "local_trusted",
        "adapters": [
            {"kind": "app", "name": "fastapi", "version": "1.0.0"},
            {"kind": "datastore", "name": "postgresql", "version": "1.0.0"},
        ],
        "images": [
            {"service": "api", "origin": "build", "ref": None, "build_context": "app", "dockerfile": "Dockerfile"},
            {"service": "db", "origin": "digest", "ref": "postgres@sha256:" + SHA, "digest": "sha256:" + SHA},
        ],
        "runner_image": None,
        "source": {"kind": "git_revision", "commit": "0" * 40, "snapshot_sha256": SHA, "subdir": None},
        "dependency_graph": {
            "services": [{"name": "api", "role": "app", "depends_on": ["db"]}, {"name": "db", "role": "datastore"}],
            "start_order": ["db", "api"],
            "lockfiles": [{"path": "app/requirements.txt", "sha256": SHA}],
        },
        "fixture_sets": [
            {
                "datastore": "db",
                "engine": "postgresql",
                "files": [{"path": "fixtures/synthetic-data.sql", "sha256": SHA}],
            }
        ],
        "event_scripts": [],
        "device_prerequisites": [],
        "host_requirements": ["docker-engine", "docker-compose"],
        "requires_model_provider": False,
    }


def _launch(**extra: Any) -> LaunchManifest:
    return LaunchManifest.model_validate(
        {
            "manifest_id": "lm_1",
            "project_id": "prj_1",
            "run_id": "run_1",
            "app_spec_hash": "sha256:" + SHA,
            "services": [
                {"name": "api", "role": "backend", "image": "example.test/api:1.0", "internal_port": 8000},
                {"name": "db", "role": "target_database", "image": "postgres:16.4"},
            ],
            "runtime": {},
            **extra,
        }
    )


# ------------------------------------------------------------------------------ versions / exports
@pytest.mark.req("SDD-04", "NFR-21")
def test_contract_version_and_new_schema_ids_are_published() -> None:
    assert CONTRACTS_VERSION == "0.12"
    assert PROTOCOL_VERSIONS["visual_timeline"] == "bugclone.visual-timeline.v1"
    assert PROTOCOL_VERSIONS["portability"] == "bugclone.portability.v1"
    assert PROTOCOL_VERSIONS["fault_events"] == "bugclone.fault-events.v1"
    assert SCHEMAS["visual-timeline.v1.json"] is VisualTimeline
    assert SCHEMAS["capsule-portability.v1.json"] is CapsulePortability
    assert SCHEMAS["fault-events.v1.json"] is FaultEventLog
    api = set(api_schemas())
    for name in (
        "CapsuleManifestOut",
        "SigningKeyOut",
        "IntegrationPublishRequest",
        "ConflictResolutionCreate",
        "ConflictResolutionOut",
        "VisualTimelineOut",
        "GroundingRequest",
        "GroundingResultOut",
        "ManualCorrectionCreate",
        "OverlayRequest",
        "OverlayOut",
        "VisualCompareRequest",
    ):
        assert f"api/{name}.json" in api
    for envelope in ("ErrorEnvelope", "ErrorBody", "ErrorCode", "ApprovalDecision", "Page"):
        assert f"api/{envelope}.json" in API_EXTRA_SCHEMAS


# ------------------------------------------------------------------------------ capsule manifest (FR-36, FP-28)
@pytest.mark.req("FR-36", "NFR-21", "T-16")
def test_manifest_hash_of_a_0_10_manifest_is_unchanged() -> None:
    manifest = CapsuleManifest.model_validate(_manifest_doc())
    assert manifest.manifest_hash() == MANIFEST_HASH_0_10
    dumped = manifest.model_dump(mode="json")
    for key in ("portability", "negative_control_oracle_path", "experiments"):
        assert key not in dumped


@pytest.mark.req("FR-36", "T-16")
def test_capsule_manifest_out_matches_the_router_envelope() -> None:
    manifest = CapsuleManifest.model_validate(_manifest_doc())
    envelope = {"manifest_hash": manifest.manifest_hash(), "manifest": manifest.model_dump(mode="json")}
    out = CapsuleManifestOut.model_validate(envelope)
    assert out.manifest == manifest
    assert out.manifest.manifest_hash() == out.manifest_hash
    assert out.model_dump(mode="json") == envelope


@pytest.mark.req("FP-28", "FT-24", "FR-36")
def test_manifest_carries_portability_negative_oracle_and_experiments() -> None:
    portability = CapsulePortability.model_validate(_portability_doc())
    assert [f.path for f in portability.capsule_files()] == ["fixtures/synthetic-data.sql"]
    files = [
        *_manifest_doc()["files"],
        {"path": "evidence/experiments/exp_1.json", "sha256": SHA, "bytes": 10, "role": "evidence"},
        {"path": "evidence/experiments/exp_1-faults.json", "sha256": SHA, "bytes": 10, "role": "evidence"},
    ]
    summary = {
        "experiment_id": "exp_1",
        "kind": "fault_injection",
        "strict_verdict": "VERIFIED_REPRODUCTION",
        "match_count": 3,
        "sample_count": 3,
        "profile_fingerprint": "sha256:" + SHA,
        "fault_profile_fingerprint": "sha256:" + SHA,
        "result_path": "evidence/experiments/exp_1.json",
        "fault_events_path": "evidence/experiments/exp_1-faults.json",
    }
    manifest = CapsuleManifest.model_validate(
        _manifest_doc(
            files=files,
            portability=_portability_doc(),
            negative_control_oracle_path="tests/negative-control/oracle.json",
            experiments=[summary],
        )
    )
    assert manifest.portability == portability
    assert manifest.experiments[0].fault_events_path == "evidence/experiments/exp_1-faults.json"
    again = CapsuleManifest.model_validate_json(manifest.model_dump_json())
    assert again.manifest_hash() == manifest.manifest_hash() != MANIFEST_HASH_0_10

    with pytest.raises(ValidationError, match="not listed in files"):
        CapsuleManifest.model_validate(_manifest_doc(negative_control_oracle_path="tests/missing.json"))
    with pytest.raises(ValidationError, match="unsafe capsule path"):
        CapsuleManifest.model_validate(_manifest_doc(negative_control_oracle_path="../oracle.json"))
    with pytest.raises(ValidationError, match="match_count"):
        ExperimentSummary.model_validate({**summary, "match_count": 4})
    with pytest.raises(ValidationError):
        CapsulePortability.model_validate({**_portability_doc(), "requires_model_provider": True})
    with pytest.raises(ValidationError):
        CapsulePortability.model_validate({**_portability_doc(), "unexpected": 1})


@pytest.mark.req("FR-36", "NFR-25")
def test_signing_key_out_ties_key_id_to_the_fingerprint() -> None:
    fingerprint = "cd" * 32
    pem = "-----BEGIN PUBLIC KEY-----\nMCowBQYDK2VwAyEAexample\n-----END PUBLIC KEY-----\n"
    out = SigningKeyOut(key_id=f"sha256:{fingerprint}", public_key_pem=pem, fingerprint_sha256=fingerprint)
    assert out.algorithm == "ed25519"
    with pytest.raises(ValidationError, match="key_id"):
        SigningKeyOut(key_id=f"sha256:{SHA}", public_key_pem=pem, fingerprint_sha256=fingerprint)
    with pytest.raises(ValidationError):
        SigningKeyOut(
            key_id="sha256:" + fingerprint, public_key_pem=pem, fingerprint_sha256=fingerprint, algorithm="rsa"
        )


# ------------------------------------------------------------------------------ integrations (FP-21)
@pytest.mark.req("FP-21", "FP-22", "SDD-04")
def test_publish_request_wire_form_is_unchanged() -> None:
    bodies = [
        {"kind": "issue_comment", "provider": "github", "container": "acme/shop", "item": "12"},
        {"kind": "issue_comment", "provider": "jira", "item": "SHOP-7"},
        {"kind": "check_run", "repo": "acme/shop", "head_sha": "a" * 40, "details_url": "https://ci.example.com/r/1"},
        {"kind": "chat_message", "channel": "C0123456"},
    ]
    for target in bodies:
        request = IntegrationPublishRequest.model_validate(
            {"run_id": "run_1", "target": target, "idempotency_key": "k"}
        )
        assert request.model_dump(mode="json", exclude_unset=True)["target"] == target
    assert isinstance(
        IntegrationPublishRequest.model_validate({"run_id": "r", "target": bodies[2], "idempotency_key": "k"}).target,
        CheckRunTarget,
    )
    for url in (
        "https://ci.example.com/r?token=1",
        "https://ci.example.com/r#frag",
        "https://user:pw@ci.example.com/r",
        " https://ci.example.com/r",
        "ftp://ci.example.com/r",
        "HTTPS://ci.example.com/r",
    ):
        with pytest.raises(ValidationError, match="details_url"):
            CheckRunTarget(repo="acme/shop", head_sha="a" * 40, details_url=url)
    with pytest.raises(ValidationError):
        IssueCommentTarget(provider="github", item="12")
    with pytest.raises(ValidationError):
        ChatMessageTarget(channel="#general")
    with pytest.raises(ValidationError):
        IntegrationPublishRequest.model_validate(
            {"run_id": "r", "target": {"kind": "pull_request", "repo": "a/b"}, "idempotency_key": "k"}
        )


# ------------------------------------------------------------------------------ discovery hand-off (BD-17, DT-07)
@pytest.mark.req("BD-17", "DT-07")
def test_finding_hand_off_fields() -> None:
    finding = FindingOut.model_validate(
        {
            "id": "fnd_1",
            "campaign_id": "cmp_1",
            "fingerprint": "sha256:" + SHA,
            "status": FindingStatus.NEEDS_ORACLE_REVIEW,
            "expected": "shipped <= ordered",
            "actual": "shipped 3 > ordered 2",
            "occurrence_count": 1,
            "confidence": "UNCERTAIN",
            "case_id": "case_1",
            "reproduction_run_id": "run_9",
        }
    )
    assert finding.reproduction_run_id == "run_9"
    handoff = FindingReproduceOut.model_validate(
        {
            "finding_id": "fnd_1",
            "case_id": "case_1",
            "run_id": "run_9",
            "plan_id": "plan_3",
            "status": "QUEUED",
            "finding": finding.model_dump(mode="json"),
        }
    )
    assert handoff.plan_id == "plan_3" and handoff.finding is not None
    assert handoff.finding.status is FindingStatus.NEEDS_ORACLE_REVIEW
    legacy = FindingReproduceOut.model_validate({"finding_id": "fnd_1", "approval_id": "apr_1", "status": "X"})
    assert legacy.plan_id is None and legacy.finding is None
    invariant = InvariantOut.model_validate(
        {
            "id": "inv_row",
            "project_id": "prj_1",
            "invariant_id": "no_overshipment",
            "version": 2,
            "spec": {
                "invariant_id": "no_overshipment",
                "version": 2,
                "provenance": "AI_PROPOSED",
                "scope": "store",
                "description": "shipped quantity never exceeds ordered quantity",
            },
            "review_status": "PROPOSED",
            "created_by": "usr_1",
            "created_at": TS,
            "approval_id": "apr_7",
        }
    )
    assert invariant.approval_id == "apr_7"
    # An AI-proposed rule pending its approval never supports a strict defect (DT-07).
    assert not invariant.spec.supports_strict_verification()
    campaign = CampaignOut.model_validate(
        {
            "id": "cmp_1",
            "project_id": "prj_1",
            "status": "WAITING_APPROVAL",
            "spec": {"project_id": "prj_1", "source_ref": "src_1"},
            "spec_hash": "sha256:" + SHA,
            "created_by": "usr_1",
            "created_at": TS,
            "pending_approval_id": "apr_8",
            "pending_approval_type": "ENABLE_DEPENDENCY_EGRESS",
            "llm_calls": 4,
        }
    )
    assert campaign.llm_calls == 4 and campaign.pending_approval_type is not None


@pytest.mark.req("BD-17", "NFR-21")
def test_campaign_approval_transitions() -> None:
    waiting = CampaignStatus.WAITING_APPROVAL
    for target in (CampaignStatus.QUEUED, CampaignStatus.PROVISIONING, CampaignStatus.CANCELLED):
        assert check_campaign_transition(waiting, target) is target
    assert CampaignStatus.POLICY_DENIED in allowed_campaign_transitions(waiting)
    for source in (CampaignStatus.QUEUED, CampaignStatus.PROVISIONING):
        assert check_campaign_transition(source, waiting) is waiting
    with pytest.raises(InvalidStateTransition):
        check_campaign_transition(waiting, CampaignStatus.EXPLORING)
    with pytest.raises(InvalidStateTransition):
        check_campaign_transition(CampaignStatus.EXPLORING, waiting)


# ------------------------------------------------------------------------------ evidence conflicts (FT-06)
def _conflict_dump(**extra: Any) -> dict[str, Any]:
    """The shape ``bugclone_analysis`` stores in a CONFLICT observation's ``data["conflict"]``."""
    doc: dict[str, Any] = {
        "id": "cfl_1",
        "fingerprint": "sha256:" + SHA,
        "subject": "http_status",
        "kind": "status_mismatch",
        "severity": "strong",
        "blocking": True,
        "resolved": False,
        "resolution": None,
        "summary": "The screenshot shows an error banner but the HAR has only 200 responses.",
        "question": "Which run does the screenshot come from?",
        "sides": [
            {
                "modality": "visual",
                "observation_id": "obs_ocr",
                "source_artifact_id": "art_png",
                "locator": {"artifact_id": "art_png", "kind": "bbox", "bbox": [0.1, 0.2, 0.5, 0.3]},
                "extractor": "ocr",
                "confidence": "LIKELY",
                "claim": "HTTP 500",
                "statuses": [500],
            },
            {
                "modality": "machine",
                "observation_id": "obs_har",
                "source_artifact_id": "art_har",
                "locator": None,
                "extractor": "har",
                "confidence": "CONFIRMED",
                "claim": "all responses 200",
                "statuses": [200],
            },
        ],
        "diff": {
            "expected": "status == 200",
            "comparisons": ["status == 200"],
            "sides": [
                {"modality": "visual", "statuses": [500], "checks": [{"comparison": "x", "outcome": "violated"}]}
            ],
            "differences": [
                {"field": "status", "left": "visual", "left_values": [500], "right": "machine", "right_values": [200]}
            ],
            "visual_differences": [{"observation_id": "obs_diff", "diff_ratio": 0.2, "text_differences": [{"k": 1}]}],
        },
        "future_field": "ignored by lenient readers",
    }
    doc.update(extra)
    return doc


@pytest.mark.req("FT-06", "FR-08")
def test_evidence_conflict_mirrors_the_analysis_encoding() -> None:
    conflict = EvidenceConflict.model_validate(_conflict_dump())
    assert conflict.blocking and conflict.confidence_impact == "all_hypotheses"
    assert conflict.observation_ids() == ["obs_ocr", "obs_har"]
    assert conflict.sides[0].confidence is ConfidenceClass.LIKELY
    weak = EvidenceConflict.model_validate(_conflict_dump(severity="weak", blocking=False))
    assert weak.confidence_impact == "contested_evidence"
    resolved = EvidenceConflict.model_validate(
        _conflict_dump(
            resolved=True,
            blocking=False,
            resolution={"observation_id": "obs_res", "trusted": "machine", "author": "usr_1", "note": "old shot"},
        )
    )
    assert resolved.confidence_impact == "none" and resolved.resolution is not None
    assert resolved.resolution.trusted == "machine"

    analysis = AnalysisResult(case_id="case_demo", warnings=["no logs"])
    assert content_hash(analysis) == ANALYSIS_HASH_0_10
    assert "conflicts" not in analysis.model_dump(mode="json")
    with_conflict = AnalysisResult(case_id="case_demo", conflicts=[conflict])
    assert with_conflict.model_dump(mode="json")["conflicts"][0]["id"] == "cfl_1"
    out = AnalysisOut.model_validate({"case_id": "case_demo", "conflicts": [_conflict_dump()]})
    assert out.conflicts[0].kind == "status_mismatch"
    assert AnalysisOut(case_id="c").conflicts == []


@pytest.mark.req("FT-06")
def test_conflict_resolution_request_and_response() -> None:
    request = ConflictResolutionCreate(trusted="both", note="the banner is the bug", idempotency_key="k1")
    assert request.trusted == "both"
    with pytest.raises(ValidationError):
        ConflictResolutionCreate.model_validate({"trusted": "model", "idempotency_key": "k"})
    with pytest.raises(ValidationError):
        ConflictResolutionCreate(trusted="visual", note="x" * 2001, idempotency_key="k")
    with pytest.raises(ValidationError):
        ConflictResolutionCreate.model_validate({"trusted": "visual", "idempotency_key": "k", "verdict": "PASS"})
    out = ConflictResolutionOut(
        id="obs_res", case_id="case_1", conflict_id="cfl_1", trusted="visual", author="usr_1", created_at=TS
    )
    assert out.note == "" and out.fingerprint is None


# ------------------------------------------------------------------------------ visual laboratory (FP-09)
def _timeline() -> dict[str, Any]:
    link = {"artifact_id": "art_png", "role": "screenshot", "locator": {"artifact_id": "art_png", "kind": "whole"}}
    return {
        "case_id": "case_1",
        "frames": [
            {
                "id": "art_png",
                "artifact_id": "art_png",
                "kind": "screenshot",
                "width": 800,
                "height": 600,
                "image_path": "art_png.png",
                "evidence": link,
                "ocr_status": "OK",
                "image_artifact_id": "art_png",
            }
        ],
        "observations": [
            {
                "id": "obs_1",
                "frame_id": "art_png",
                "kind": "ocr_text",
                "text_sanitized": "Total 12",
                "bbox": [0.1, 0.1, 0.4, 0.15],
                "confidence": 0.9,
                "confidence_class": "LIKELY",
                "evidence": link,
                "word_boxes": [{"text": "Total", "bbox": [0.1, 0.1, 0.2, 0.15], "confidence": 0.9}],
            },
            {
                "id": "obs_2",
                "frame_id": "art_png",
                "kind": "ocr_text",
                "text_sanitized": "noise",
                "evidence": link,
                "status": "rejected",
            },
        ],
        "overlays": [{"frame_id": "art_png", "path": "overlay-art_png.png", "boxes": 2, "artifact_id": "art_ov"}],
        "capabilities": [{"component": "tesseract", "level": "supported", "detail": "tesseract OK"}],
    }


@pytest.mark.req("FP-09", "FR-08")
def test_visual_timeline_document_and_api_envelope() -> None:
    timeline = VisualTimeline.model_validate(_timeline())
    assert timeline.schema_version == "bugclone.visual-timeline.v1"
    assert timeline.frame("art_png").image_artifact_id == "art_png"
    assert [o.id for o in timeline.active_observations()] == ["obs_1"]
    assert timeline.observations[0].evidence.locator.artifact_id == "art_png"
    with pytest.raises(KeyError):
        timeline.frame("missing")
    out = VisualTimelineOut(case_id="case_1", status="READY", timeline=timeline, updated_at=TS)
    assert VisualTimelineOut.model_validate_json(out.model_dump_json()).timeline == timeline
    assert VisualTimelineOut(case_id="case_1", status="NOT_BUILT").timeline is None
    with pytest.raises(ValidationError):
        VisualTimelineOut.model_validate({"case_id": "c", "status": "DONE"})


@pytest.mark.req("FP-09", "DT-07")
def test_boxes_are_normalized_and_corrections_are_checked() -> None:
    assert normalized_box([0.1234567, 0, 1, 0.5]) == (0.123457, 0.0, 1.0, 0.5)
    for bad in ([0.5, 0.1, 0.4, 0.2], [0, 0, 1.2, 1], [0, 0, 1], [float("nan"), 0, 1, 1]):
        with pytest.raises(ValueError):
            normalized_box(bad)
    assert ManualCorrectionCreate(observation_id="obs_1", action="confirm").text is None
    fixed = ManualCorrectionCreate(observation_id="obs_1", action="set_bbox", bbox=(0.1, 0.1, 0.30000001, 0.2))
    assert fixed.bbox == (0.1, 0.1, 0.3, 0.2)
    assert ManualCorrectionCreate(observation_id="obs_1", action="replace_text", text="Total 13").text == "Total 13"
    for body in (
        {"observation_id": "o", "action": "replace_text"},
        {"observation_id": "o", "action": "set_bbox"},
        {"observation_id": "o", "action": "set_bbox", "bbox": [0.5, 0, 0.4, 1]},
        {"observation_id": "o", "action": "confirm", "text": "x"},
        {"observation_id": "o", "action": "reject", "bbox": [0, 0, 1, 1]},
        {"observation_id": "o", "action": "confirm", "author": "usr_9"},
    ):
        with pytest.raises(ValidationError):
            ManualCorrectionCreate.model_validate(body)
    stored = ManualCorrection(observation_id="obs_1", action="set_bbox", author="usr_1", bbox=(0, 0, 0.5, 0.5))
    assert stored.author == "usr_1"
    # A visual difference is evidence only: neither the timeline nor a difference can carry a verdict (DT-07).
    assert "verdict" not in VisualTimeline.model_fields and "verdict" not in VisualDifference.model_fields


@pytest.mark.req("FP-09")
def test_grounding_and_overlay_requests() -> None:
    assert GroundingRequest(text="Total 12").selector is None
    with pytest.raises(ValidationError, match="text and/or selector"):
        GroundingRequest()
    result = GroundingResultOut.model_validate(
        {"case_id": "case_1", "query": {"text": "Total 12"}, "status": "NOT_FOUND", "recorded": True}
    )
    assert result.recorded and result.matches == []
    compare = VisualCompareRequest(expected_frame_id="ref", actual_frame_id="art_png", masks=[(0, 0, 0.1, 0.1)])
    assert compare.threshold == 0
    request = OverlayRequest(frame_ids=["art_png"], masks=[(0, 0, 1, 0.05)], compare=compare, idempotency_key="k")
    assert request.compare is not None
    with pytest.raises(ValidationError):
        OverlayRequest(masks=[(0, 0, 2, 1)])
    with pytest.raises(ValidationError):
        VisualCompareRequest(expected_frame_id="a", actual_frame_id="b", threshold=256)
    out = OverlayOut.model_validate({"case_id": "case_1", "overlays": _timeline()["overlays"]})
    assert out.overlays[0].artifact_id == "art_ov"


# ------------------------------------------------------------------------------ /me (NFR-25)
@pytest.mark.req("NFR-25", "FR-01")
def test_me_out_decodes_unknown_scopes_leniently() -> None:
    body = {
        "id": "usr_1",
        "kind": "user",
        "subject": "ada@example.com",
        "display_name": "Ada",
        "project_roles": {"prj_1": "developer"},
        "token_scopes": ["case:read", "quantum:entangle", "run:write", "quantum:entangle"],
    }
    me = MeOut.model_validate(body)
    assert me.token_scopes == [Scope("case:read"), Scope("run:write")]
    assert me.unknown_scopes == ["quantum:entangle"]
    assert MeOut.model_validate({**body, "token_scopes": ["case:read"]}).unknown_scopes == []
    built = MeOut(id="u", kind="user", subject="s", display_name="d", token_scopes=[Scope("case:read")])
    assert built.unknown_scopes == []
    with pytest.raises(ValidationError):
        MeOut.model_validate({**body, "token_scopes": [42]})


# ------------------------------------------------------------------------------ fault profiles (FP-14, BD-12)
def _fault() -> dict[str, Any]:
    return {
        "target_service": "api",
        "scenarios": [
            {"kind": "delay", "delay_ms": 300, "jitter_ms": 50},
            {"kind": "failure", "mode": "http_503", "rate": 0.25, "methods": ["POST"], "path_prefix": "/orders"},
            {"kind": "retry", "fail_first_n": 2},
            {"kind": "duplicate", "rate": 0.5},
            {"kind": "reorder", "window": 4},
        ],
        "seed": 7,
    }


@pytest.mark.req("FP-14", "BD-12")
def test_fault_profile_scenarios_and_bounds() -> None:
    profile = FaultProfile.model_validate(_fault())
    assert profile.direction == "outbound" and profile.protocol == "http" and profile.max_events == 1000
    duplicate = profile.scenarios[3]
    assert isinstance(duplicate, DuplicateScenario) and duplicate.only_methods == ["GET", "PUT", "DELETE"]
    assert isinstance(profile.scenarios[4], ReorderScenario) and profile.scenarios[4].hold_ms == 250
    assert profile.fingerprint() == FaultProfile.model_validate(_fault()).fingerprint()
    assert profile.fingerprint() != FaultProfile.model_validate({**_fault(), "seed": 8}).fingerprint()
    bad_scenarios = [
        {"kind": "reorder", "window": 1},
        {"kind": "reorder", "window": 17},
        {"kind": "failure", "mode": "http_503", "rate": 1.5},
        {"kind": "failure", "mode": "drop", "rate": 0.5},
        {"kind": "duplicate", "rate": 0.1, "only_methods": []},
        {"kind": "delay", "delay_ms": 10, "path_prefix": "/a/../admin"},
        {"kind": "delay", "delay_ms": 10, "path_prefix": "/a?x=1"},
        {"kind": "delay", "delay_ms": 10, "methods": ["GET", "GET"]},
        {"kind": "partition"},
    ]
    for scenario in bad_scenarios:
        with pytest.raises(ValidationError):
            FaultProfile.model_validate({**_fault(), "scenarios": [scenario]})
    with pytest.raises(ValidationError):
        FaultProfile.model_validate({**_fault(), "target_service": "API"})
    with pytest.raises(ValidationError):
        FaultProfile.model_validate({**_fault(), "scenarios": []})
    tcp = {"target_service": "db", "protocol": "tcp", "direction": "inbound"}
    assert FaultProfile.model_validate({**tcp, "scenarios": [{"kind": "failure", "mode": "reset", "rate": 0.1}]})
    for scenario in (
        {"kind": "duplicate", "rate": 0.1},
        {"kind": "failure", "mode": "http_503", "rate": 0.1},
        {"kind": "delay", "delay_ms": 5, "methods": ["GET"]},
    ):
        with pytest.raises(ValidationError):
            FaultProfile.model_validate({**tcp, "scenarios": [scenario]})


@pytest.mark.req("FP-14", "BD-12")
def test_fault_event_log_is_ordered_and_bounded() -> None:
    events = [
        FaultEvent(seq=0, at_ms=5, scenario="retry", scenario_index=2, action="failed", attempt=1, status=503),
        FaultEvent(seq=1, at_ms=9, scenario="duplicate", scenario_index=3, action="duplicated", attempt=1),
        FaultEvent(seq=0, at_ms=4, scenario="delay", scenario_index=0, action="delayed", attempt=2, delay_ms=300),
    ]
    log = FaultEventLog(profile_fingerprint=FaultProfile.model_validate(_fault()).fingerprint(), events=events)
    assert log.schema_version == "bugclone.fault-events.v1"
    with pytest.raises(ValidationError, match="ordered"):
        FaultEventLog(profile_fingerprint="sha256:" + SHA, events=[events[1], events[0]])
    with pytest.raises(ValidationError, match="truncated"):
        FaultEventLog(profile_fingerprint="sha256:" + SHA, dropped=3)
    with pytest.raises(ValidationError):
        FaultEvent(seq=0, at_ms=0, scenario="delay", scenario_index=0, action="delayed", path="/a?token=1")
    with pytest.raises(ValidationError):
        FaultEvent.model_validate(
            {"seq": 0, "at_ms": 0, "scenario": "delay", "scenario_index": 0, "action": "delayed", "headers": {}}
        )


@pytest.mark.req("FP-14", "FP-07", "BD-13")
def test_experiment_create_fault_and_variant_fields() -> None:
    typed = ExperimentCreate.model_validate({"kind": "fault_injection", "fault": _fault(), "idempotency_key": "k"})
    assert typed.fault is not None and typed.fault.seed == 7
    legacy = ExperimentCreate.model_validate(
        {"kind": "fault_injection", "fault_profile": _fault(), "idempotency_key": "k"}
    )
    assert FaultProfile.model_validate(legacy.fault_profile) == FaultProfile.model_validate(_fault())
    browsers = ExperimentCreate.model_validate(
        {"kind": "cross_browser", "browsers": ["chromium", "firefox", "webkit"], "idempotency_key": "k"}
    )
    assert browsers.variants == []
    variant = ExperimentCreate.model_validate(
        {
            "kind": "version_variant",
            "variants": ["db=postgres:17.2", "api=registry.example.com/shop/api@sha256:" + SHA],
            "baseline_ref": "commit:" + "a" * 40,
            "idempotency_key": "k",
        }
    )
    assert len(variant.variants) == 2
    differential = ExperimentCreate.model_validate(
        {
            "kind": "differential",
            "baseline_ref": "source:src_1",
            "variant_ref": "snapshot:sha256:" + SHA,
            "idempotency_key": "k",
        }
    )
    assert differential.variant_ref is not None
    invalid = [
        {"kind": "flaky_repeat", "fault": _fault()},
        {"kind": "fault_injection", "fault": _fault(), "fault_profile": {"x": 1}},
        {"kind": "version_variant"},
        {"kind": "version_variant", "variants": ["db=postgres:latest"]},
        {"kind": "version_variant", "variants": ["db=postgres"]},
        {"kind": "version_variant", "variants": ["DB=postgres:16"]},
        {"kind": "version_variant", "variants": ["db=postgres@sha256:short"]},
        {"kind": "version_variant", "variants": ["db=postgres:16", "db=postgres:16"]},
        {"kind": "flaky_repeat", "variants": ["db=postgres:16"]},
        {"kind": "flaky_repeat", "baseline_ref": "source:src_1"},
        {"kind": "version_variant", "variants": ["db=postgres:16"], "variant_ref": "source:src_2"},
        {"kind": "differential", "variant_ref": "main"},
        {"kind": "differential", "baseline_ref": "source:a", "variant_ref": "source:a"},
    ]
    for body in invalid:
        with pytest.raises(ValidationError):
            ExperimentCreate.model_validate({**body, "idempotency_key": "k"})


@pytest.mark.req("FP-07", "FT-05", "FP-14", "NFR-21")
def test_experiment_result_arms_and_fault_events_are_additive() -> None:
    base = ExperimentResult(
        experiment_id="exp_demo",
        case_id="case_demo",
        run_ids=["run_a", "run_b"],
        kind="flaky_repeat",
        profile_fingerprint="sha256:" + SHA,
        strict_verdict="FLAKY_REPRODUCTION",
        match_count=1,
        sample_count=2,
        confidence_interval=(0.1, 0.9),
    )
    assert content_hash(base) == EXPERIMENT_HASH_0_10
    arms = [
        ExperimentVariantResult(name="chromium", kind="browser", match_count=3, sample_count=3, strict_verdict="PASS"),
        ExperimentVariantResult(name="webkit", kind="browser", match_count=0, sample_count=3, strict_verdict="FAIL"),
    ]
    result = ExperimentResult.model_validate(
        {
            **base.model_dump(mode="json"),
            "kind": "cross_browser",
            "variants": [a.model_dump(mode="json") for a in arms],
            "fault_events_artifact_id": "art_faults",
        }
    )
    assert [a.name for a in result.variants] == ["chromium", "webkit"]
    assert result.variants[1].negative_control == "NOT_RUN"
    with pytest.raises(ValidationError):
        ExperimentVariantResult(name="x", match_count=2, sample_count=1)
    assert ExperimentResult.model_validate({**base.model_dump(mode="json"), "kind": "version_variant"})


# ------------------------------------------------------------------------------ actor auth and fault proxies
@pytest.mark.req("FR-36", "NFR-21", "SDD-04")
def test_auth_declaration_accounts_and_token_table() -> None:
    issue = {"service": "api", "argv": ["python", "-m", "app.issue_tokens"], "output": "json_account_token_map"}
    auth = AuthSpec.model_validate(
        {
            "scheme": "bearer",
            "issue_command": issue,
            "accounts": ["buyer-01", "clerk_02"],
            "token_table": "public.api_tokens",
        }
    )
    assert auth.accounts == ["buyer-01", "clerk_02"]
    plain = AuthSpec.model_validate({"scheme": "bearer", "issue_command": issue})
    assert set(plain.model_dump(mode="json")) == {"scheme", "header", "issue_command"}
    for bad in (
        {"scheme": "none", "accounts": ["buyer-01"]},
        {"scheme": "none", "token_table": "api_tokens"},
        {"scheme": "bearer", "issue_command": issue, "accounts": ["Buyer"]},
        {"scheme": "bearer", "issue_command": issue, "accounts": ["a", "a"]},
        {"scheme": "bearer", "issue_command": issue, "token_table": "api_tokens; drop table x"},
    ):
        with pytest.raises(ValidationError):
            AuthSpec.model_validate(bad)
    app = {
        "source": {"commit": "abcdef1"},
        "adapter": "fastapi-postgres",
        "services": [{"name": "api", "role": "backend", "internal_port": 8000}],
        "synthetic_accounts": ["buyer-01"],
    }
    assert AppSpec.model_validate(
        {**app, "auth": {"scheme": "bearer", "issue_command": issue, "accounts": ["buyer-01"]}}
    )
    with pytest.raises(ValidationError, match="not synthetic_accounts"):
        AppSpec.model_validate({**app, "auth": {"scheme": "bearer", "issue_command": issue, "accounts": ["clerk"]}})


@pytest.mark.req("FP-14", "NFR-21")
def test_launch_manifest_fault_proxies_are_additive() -> None:
    plain = _launch()
    assert "fault_proxies" not in plain.model_dump(mode="json")
    with_proxy = _launch(
        fault_proxies=[
            {**_fault(), "target_service": "db", "protocol": "tcp", "scenarios": [{"kind": "delay", "delay_ms": 20}]}
        ]
    )
    assert with_proxy.fault_proxies[0].target_service == "db"
    assert content_hash(with_proxy) != content_hash(plain)
    with pytest.raises(ValidationError, match="unknown services"):
        _launch(fault_proxies=[{**_fault(), "target_service": "cache"}])
    with pytest.raises(ValidationError, match="one profile per target"):
        _launch(fault_proxies=[_fault(), _fault()])
