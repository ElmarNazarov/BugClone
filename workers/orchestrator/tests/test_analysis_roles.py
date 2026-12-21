# SPDX-License-Identifier: Apache-2.0
"""Model roles of the worker's analysis: privacy-scanned egress (FR-05, T-10, TH-05), run budgets
(NFR-07), evidence conflicts on the result (FT-06) and the visual timeline at intake (FP-09)."""

from __future__ import annotations

import dataclasses
import json
from typing import Any

import pytest
from orch_testkit import FAST_CONFIG, synthetic_png
from sqlalchemy import select

from bugclone_analysis import CONFLICT_KIND
from bugclone_api.db.models import Analysis, Observation, UsageCounter
from bugclone_api.services import runs
from bugclone_domain.enums import ArtifactRole, ConfidenceClass, FactKind, ProviderLocality
from bugclone_domain.models.common import Locator
from bugclone_domain.models.evidence import AnalysisResult
from bugclone_domain.models.evidence import Observation as ObservationModel
from bugclone_domain.models.llm import ModelCapabilities
from bugclone_llm import MockProvider
from bugclone_orchestrator import llm_roles
from bugclone_orchestrator.analysis_run import with_conflicts
from bugclone_orchestrator.intake import VisualEvidence, covered_artifacts, visual_observations

CANARY = "bcx_canary_" + "0123456789abcdef" * 2
ROLES = dataclasses.replace(FAST_CONFIG, analysis_llm_calls=3)


class RecordingProvider(MockProvider):
    """Mock provider that records every request that actually reached it."""

    def __init__(self, locality: ProviderLocality = ProviderLocality.MOCK) -> None:
        super().__init__()
        self.requests: list[Any] = []
        self.locality = locality
        self.closed = False

    async def capabilities(self) -> ModelCapabilities:
        caps = await super().capabilities()
        if self.locality == ProviderLocality.MOCK:
            return caps
        return caps.model_copy(update={"provider": "openai", "locality": self.locality, "destination": "x.invalid"})

    async def generate(self, request: Any, schema: dict[str, Any], budget: Any) -> Any:
        self.requests.append(request)
        return await super().generate(request, schema, budget)

    async def aclose(self) -> None:
        self.closed = True


def _use(monkeypatch: Any, provider: RecordingProvider) -> list[int]:
    built: list[int] = []

    def factory(_settings: Any) -> RecordingProvider:
        built.append(1)
        return provider

    monkeypatch.setattr(llm_roles, "settings_provider", factory)
    return built


async def _analyzed_case(stack: Any, **extra: Any) -> str:
    project = await stack.project()
    source = await stack.source(project, stack.repo.bugged_sha)
    case = await stack.case(project, source, **extra)
    await stack.post(f"/cases/{case}/analyze", {})
    await stack.drain()
    return case


def _sent(provider: RecordingProvider) -> str:
    return json.dumps([[m.content for m in r.messages] for r in provider.requests])


@pytest.mark.req("FR-05", "T-10")
def test_every_caller_scans_with_the_privacy_scanner_and_its_case_values() -> None:
    scan = llm_roles.egress_scanner(canaries=[CANARY], sensitive_values=["Jane Example", "ab"])
    kinds = {f.kind for f in scan(f"order 42 shipped by Jane Example {CANARY}")}
    assert {"canary", "sensitive_overlap"} <= kinds
    # the privacy scanner also reads JSON literals of a prompt (a secret nested in a quoted value)
    nested = scan(json.dumps({"text": "reading sessionid=abcdef0123456789"}))
    assert any(f.secret for f in nested), nested
    assert scan("shipped <= ordered") == []


@pytest.mark.req("FR-05", "T-10", "TH-05")
async def test_a_canary_in_the_case_never_reaches_the_analysis_provider(stack_factory: Any, monkeypatch: Any) -> None:
    provider = RecordingProvider()
    built = _use(monkeypatch, provider)
    async with stack_factory(config=ROLES) as stack:
        case = await _analyzed_case(stack, observed={"kind": "text", "text": f"Shipped 18 / Ordered 15 {CANARY}"})
        async with stack.ctx.database.session() as session:
            status = (await session.execute(select(Analysis.status).where(Analysis.case_id == case))).scalar_one()
        assert status == "DONE"
        assert built == [1], "the analysis roles were built"
        assert CANARY not in _sent(provider), "the egress scanner blocks every prompt that quotes the canary"
        warnings = (await stack.get(f"/cases/{case}/analysis"))["warnings"]
        assert any("denied_by_policy" in w for w in warnings), warnings
        assert provider.closed


@pytest.mark.req("FR-05", "NFR-07")
async def test_analysis_roles_call_the_provider_within_the_case_budget(stack_factory: Any, monkeypatch: Any) -> None:
    provider = RecordingProvider()
    _use(monkeypatch, provider)
    async with stack_factory(config=ROLES) as stack:
        case = await _analyzed_case(stack, budgets={"wall_seconds": 600, "max_llm_calls": 2, "max_tokens": 50_000})
        assert 0 < len(provider.requests) <= 2, "the lease holds the case budget (2 calls)"
        out = await stack.get(f"/cases/{case}/analysis")
        assert out["status"] == "DONE"


@pytest.mark.req("FR-05", "NFR-07")
async def test_a_run_reserves_the_model_calls_of_its_analysis(stack_factory: Any, monkeypatch: Any) -> None:
    provider = RecordingProvider()
    _use(monkeypatch, provider)
    async with stack_factory(config=ROLES) as stack:
        project = await stack.project()
        source = await stack.source(project, stack.repo.bugged_sha)
        case = await stack.case(project, source)
        run_id = await stack.start_run(case)  # no plan: the run analyses the case itself
        await stack.drain()
        async with stack.ctx.database.session() as session:
            used = (
                await session.execute(
                    select(UsageCounter.used).where(
                        UsageCounter.run_id == run_id, UsageCounter.metric == runs.USAGE_LLM_CALLS
                    )
                )
            ).scalar_one()
        assert provider.requests, await stack.explain(run_id)
        assert used == len(provider.requests)


@pytest.mark.req("FR-05")
async def test_without_configured_roles_or_with_an_external_provider_the_analysis_is_deterministic(
    stack_factory: Any, monkeypatch: Any
) -> None:
    provider = RecordingProvider()
    built = _use(monkeypatch, provider)
    async with stack_factory() as stack:  # analysis_llm_calls = 0
        await _analyzed_case(stack)
    assert built == [] and provider.requests == []

    remote = RecordingProvider(ProviderLocality.REMOTE)
    _use(monkeypatch, remote)
    async with stack_factory(config=ROLES) as stack:
        case = await _analyzed_case(stack)
        out = await stack.get(f"/cases/{case}/analysis")
        assert remote.requests == [] and remote.closed
        assert any("external" in w for w in out["warnings"]), out["warnings"]


def _conflict_observation() -> ObservationModel:
    side = {
        "modality": "visual",
        "observation_id": "obs-ocr-1",
        "source_artifact_id": "art-shot",
        "confidence": "LIKELY",
        "claim": "shipped = 18",
        "values": [18.0],
    }
    conflict = {
        "id": "conflict-1",
        "fingerprint": "sha256:" + "a" * 64,
        "subject": "field:shipped",
        "kind": "value_mismatch",
        "severity": "strong",
        "blocking": True,
        "summary": "the screenshot shows shipped 18, the log shipped 15",
        "question": "Which value reflects the failure?",
        "sides": [side, {**side, "modality": "machine", "observation_id": "obs-log-12", "values": [15.0]}],
    }
    return ObservationModel(
        id="obs-conflict-1",
        case_id="case-1",
        fact_kind=FactKind.CONFLICT,
        text_sanitized="evidence conflict on field:shipped",
        confidence_class=ConfidenceClass.LIKELY,
        locator=Locator(artifact_id="art-shot", kind="bbox", bbox=(0.1, 0.1, 0.5, 0.2)),
        data={"kind": CONFLICT_KIND, "conflict": conflict},
    )


@pytest.mark.req("FT-06")
def test_the_result_carries_the_evidence_conflicts() -> None:
    result = AnalysisResult(case_id="case-1", observations=[_conflict_observation()])
    out = with_conflicts(result)
    assert [(c.id, c.subject, c.blocking, c.confidence_impact) for c in out.conflicts] == [
        ("conflict-1", "field:shipped", True, "all_hypotheses")
    ]
    assert with_conflicts(AnalysisResult(case_id="case-1")).conflicts == []


class _Store:
    def __init__(self) -> None:
        self.copied: list[str] = []

    async def copy_to_path(self, ref: Any, path: Any) -> None:
        self.copied.append(str(ref))
        path.write_bytes(b"\x89PNG\r\n\x1a\n")


@pytest.mark.req("FP-09", "FT-06", "FR-08")
async def test_visual_intake_builds_a_timeline_and_never_shadows_reviewed_observations(
    tmp_path: Any, monkeypatch: Any
) -> None:
    import bugclone_media

    calls: list[dict[str, Any]] = []

    def fake_build(**kwargs: Any) -> Any:
        calls.append(kwargs)
        return type("Timeline", (), {"notes": ["tesseract is not installed: no OCR"]})()

    def fake_export(_timeline: Any) -> list[ObservationModel]:
        return [
            ObservationModel(
                id=f"vis-{artifact}",
                case_id="case-1",
                source_artifact_id=artifact,
                locator=Locator(artifact_id=artifact, kind="bbox", bbox=(0.1, 0.1, 0.2, 0.2)),
                fact_kind=FactKind.OBSERVED,
                text_sanitized="Shipped 18 / Ordered 15",
                data={"type": "visual_ocr_text", "review_status": "auto"},
            )
            for artifact in ("art-new", "art-reviewed")
        ]

    monkeypatch.setattr(bugclone_media, "build_visual_timeline", fake_build)
    monkeypatch.setattr(bugclone_media, "timeline_observations", fake_export)
    ctx = type("Ctx", (), {"home": tmp_path, "artifacts": _Store()})()
    reviewed = ObservationModel(
        id="obs-reviewed",
        case_id="case-1",
        source_artifact_id="art-reviewed",
        locator=Locator(artifact_id="art-reviewed", kind="bbox", bbox=(0.1, 0.1, 0.2, 0.2)),
        fact_kind=FactKind.OBSERVED,
        text_sanitized="Shipped 15 / Ordered 15",
        confidence_class=ConfidenceClass.CONFIRMED,
        data={"type": "visual_ocr_text", "review_status": "corrected"},
    )
    evidence = [
        VisualEvidence("art-new", ArtifactRole.SCREENSHOT, "image/png", "ref-new"),
        VisualEvidence("art-reviewed", ArtifactRole.SCREENSHOT, "image/png", "ref-reviewed"),
        VisualEvidence("art-dom", ArtifactRole.DOM_SNAPSHOT, "text/html", "ref-dom"),
        VisualEvidence("art-log", ArtifactRole.LOG, "text/plain", "ref-log"),
    ]
    fresh, warnings = await visual_observations(
        ctx, case_id="case-1", evidence=evidence, stored=[reviewed], limits=None, texts=["Shipped 18 / Ordered 15"]
    )
    assert [o.source_artifact_id for o in fresh] == ["art-new"], "the reviewed artifact keeps its reviewed lines"
    assert warnings == ["visual timeline: tesseract is not installed: no OCR"]
    (call,) = calls
    assert [i.artifact_id for i in call["inputs"]] == ["art-new", "art-reviewed", "art-dom"]
    assert call["render"] is False and call["expected_texts"] == ["Shipped 18 / Ordered 15"]
    assert not list(tmp_path.joinpath("tmp").iterdir()), "the staged copies are removed"
    # everything covered: no timeline is built again
    again, _ = await visual_observations(
        ctx, case_id="case-1", evidence=evidence, stored=[reviewed, *fresh], limits=None
    )
    assert again == [] and len(calls) == 1
    assert covered_artifacts([reviewed, *fresh]) == {"art-new", "art-reviewed"}


@pytest.mark.req("FP-09", "FR-08")
async def test_case_analysis_stores_the_visual_timeline_observations(stack_factory: Any, monkeypatch: Any) -> None:
    import bugclone_media

    def fake_export(timeline: Any) -> list[ObservationModel]:
        return [
            ObservationModel(
                id="vis-1",
                case_id=timeline.case_id,
                source_artifact_id=timeline.artifact,
                locator=Locator(artifact_id=timeline.artifact, kind="bbox", bbox=(0.1, 0.1, 0.2, 0.2)),
                fact_kind=FactKind.OBSERVED,
                text_sanitized="Shipped 18 / Ordered 15",
                data={"type": "visual_ocr_text", "review_status": "auto"},
            )
        ]

    def fake_build(**kwargs: Any) -> Any:
        return type(
            "Timeline", (), {"notes": [], "case_id": kwargs["case_id"], "artifact": kwargs["inputs"][0].artifact_id}
        )()

    monkeypatch.setattr(bugclone_media, "build_visual_timeline", fake_build)
    monkeypatch.setattr(bugclone_media, "timeline_observations", fake_export)
    async with stack_factory() as stack:
        project = await stack.project()
        source = await stack.source(project, stack.repo.bugged_sha)
        case = await stack.case(project, source)
        shot = await stack.attach_evidence(
            case, synthetic_png(), role="screenshot", name="order-1042.png", media_type="image/png"
        )
        await stack.post(f"/cases/{case}/analyze", {})
        await stack.drain()
        async with stack.ctx.database.session() as session:
            rows = (
                await session.execute(
                    select(Observation.source_artifact_id, Observation.data).where(Observation.case_id == case)
                )
            ).all()
        visual = [artifact for artifact, data in rows if (data or {}).get("type") == "visual_ocr_text"]
        assert visual == [shot]


@pytest.mark.req("FR-05", "TH-05")
async def test_the_worker_ports_secret_scan_internal_outputs(stack_factory: Any) -> None:
    from bugclone_orchestrator.context import wire_bytes_scanner

    async with stack_factory() as stack:
        ports = stack.ctx.get_ports()
        assert ports.scan_bytes is not None
        found = await ports.scan_bytes(f"seeded {CANARY}\npassword=Sup3rSecretValue1".encode(), "text/plain")
        assert found.finding_kinds and found.blocked
        clean = await ports.scan_bytes(b"order 1042 shipped 18 of 15\n", "text/plain")
        assert not clean.blocked
        ports.scan_bytes = None
        wire_bytes_scanner(ports)
        assert ports.scan_bytes is not None, "an API port set without the scanner is completed"
