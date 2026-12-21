# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from bugclone_domain.enums import ArtifactRole, ConfidenceClass, FactKind
from bugclone_media import extract_observations, extract_statements
from bugclone_media import ocr as ocr_module
from bugclone_media.cli import main
from bugclone_media.tools import ToolInfo

CASE = "0190f3c2-0000-7000-8000-00000000c0de"
ART = "0190f3c2-0000-7000-8000-0000000a7f1d"

REPORT = """Title: Over-shipment on partial orders
Steps to reproduce:
1. Create an order for 15 units
2. Ship it via POST https://shop.test/api/orders/123/ship?token=abc123secret

Expected: shipped quantity never exceeds the ordered quantity
Actual: warehouse shipped 18 of 15 ordered; API returned HTTP 500 Internal Server Error with code INSUFFICIENT_STOCK
Also expected 15 but got 18. Logs show NullPointerException.
Ожидалось 15, получено 18. Статус ответа 409.
The total was 120 instead of 100. Contact jane.roe@example.com
"""


def _by_type(statements: list, kind: str) -> list:
    return [s for s in statements if s.type == kind]


@pytest.mark.req("FR-08", "FR-02")
def test_report_statements() -> None:
    statements, truncated = extract_statements(REPORT)
    assert not truncated
    relations = [s.data for s in _by_type(statements, "numeric_relation")]
    assert {
        "relation": "part_of_whole", "part": 18, "whole": 15, "part_label": "shipped", "whole_label": "ordered", "part_exceeds_whole": True,
    } in relations  # fmt: skip
    assert {
        "relation": "expected_actual",
        "expected": 15,
        "actual": 18,
        "difference": 3,
        "violates_expectation": True,
    } in relations
    assert any(r["relation"] == "instead_of" and r["expected"] == 100 and r["actual"] == 120 for r in relations)
    assert sum(1 for r in relations if r["relation"] == "expected_actual") == 2  # English and Russian
    statuses = {s.data["status"]: s for s in _by_type(statements, "http_status")}
    assert set(statuses) == {500, 409}
    assert (
        statuses[500].data["reason"] == "Internal Server Error" and statuses[500].confidence is ConfidenceClass.LIKELY
    )
    codes = {s.data["code"] for s in _by_type(statements, "error_code")}
    assert {"INSUFFICIENT_STOCK", "NullPointerException"} <= codes
    steps = _by_type(statements, "step")
    assert [s.data["index"] for s in steps] == [1, 2] and steps[0].line == 3
    assert _by_type(statements, "expected_statement")[0].line == 6
    assert "18 of 15" in _by_type(statements, "actual_statement")[0].text
    urls = _by_type(statements, "url")
    assert urls[0].data["pattern"] == "https://shop.test/api/orders/{id}/ship?token"
    blob = json.dumps([s.text for s in statements] + [s.data for s in statements], ensure_ascii=False, default=str)
    assert "abc123secret" not in blob and "jane.roe@example.com" not in blob


@pytest.mark.req("FR-08")
def test_statement_false_positives_are_avoided() -> None:
    statements, _ = extract_statements("We sold 500 items in 2024 and the page has 404 words. NODE_ENV is production.")
    assert not _by_type(statements, "http_status")
    assert not _by_type(statements, "error_code")


@pytest.mark.req("FR-08", "FR-02")
def test_report_text_observations_have_line_locators(tmp_path: Path) -> None:
    path = tmp_path / "report.md"
    path.write_text(REPORT, encoding="utf-8")
    observations = extract_observations(
        case_id=CASE, artifact_id=ART, role=ArtifactRole.REPORT_TEXT, path=path, media_type="text/markdown"
    )
    assert observations
    assert all(o.fact_kind is FactKind.REPORTED for o in observations)
    assert all(
        o.locator is not None and o.locator.kind == "line" and o.locator.artifact_id == ART for o in observations
    )
    again = extract_observations(
        case_id=CASE, artifact_id=ART, role=ArtifactRole.REPORT_TEXT, path=path, media_type="text/markdown"
    )
    assert [o.id for o in observations] == [o.id for o in again]  # deterministic ids
    override = extract_observations(
        case_id=CASE,
        artifact_id=ART,
        role=ArtifactRole.REPORT_TEXT,
        path=path,
        media_type="text/plain",
        report_text="HTTP 502 Bad Gateway",
    )
    assert [o.data["status"] for o in override] == [502]


@pytest.mark.req("FR-08", "TH-17")
def test_har_observations_are_confirmed_with_jsonpath(tmp_path: Path, synth: SimpleNamespace) -> None:
    path = synth.write(tmp_path, "net.har", json.dumps(synth.har()))
    observations = extract_observations(
        case_id=CASE,
        artifact_id=ART,
        role=ArtifactRole.HAR,
        path=path,
        media_type="application/json",
        report_text=REPORT,
    )
    failed = [o for o in observations if o.data.get("type") == "http_request"]
    assert len(failed) == 1
    obs = failed[0]
    assert obs.fact_kind is FactKind.OBSERVED and obs.confidence_class is ConfidenceClass.CONFIRMED
    assert obs.source_artifact_id == ART and obs.locator is not None and obs.locator.jsonpath == "$.log.entries[1]"
    assert obs.text_sanitized.startswith("POST https://shop.test/api/orders/{id}/ship?token -> 500")
    assert "code INSUFFICIENT_STOCK" in obs.text_sanitized
    assert obs.data["corroborates_report"] == ["http_status:500", "error_code:INSUFFICIENT_STOCK"]


@pytest.mark.req("FR-08")
def test_log_trace_sentry_playwright_bundle_observations(tmp_path: Path, synth: SimpleNamespace) -> None:
    log = synth.write(tmp_path, "app.log", "INFO start\n2026-01-02 10:00:00 ERROR shipping failed\nINFO done\n")
    obs = extract_observations(case_id=CASE, artifact_id=ART, role=ArtifactRole.LOG, path=log, media_type="text/plain")
    errors = [o for o in obs if o.data.get("type") == "log_record"]
    assert len(errors) == 1 and errors[0].locator.line == 2

    otlp = synth.write(tmp_path, "t.json", json.dumps(synth.otlp()))
    obs = extract_observations(
        case_id=CASE, artifact_id=ART, role=ArtifactRole.OTEL_TRACE, path=otlp, media_type="application/json"
    )
    span = next(o for o in obs if o.data.get("type") == "span")
    assert span.locator.kind == "event" and span.locator.event_id == "eee19b7ec3c1b174" and span.locator.end_ms == 250
    assert "InsufficientStockError" in span.text_sanitized

    jaeger = synth.write(tmp_path, "j.json", json.dumps(synth.jaeger()))
    obs = extract_observations(
        case_id=CASE, artifact_id=ART, role=ArtifactRole.JAEGER_TRACE, path=jaeger, media_type="application/json"
    )
    assert any("TimeoutError" in o.text_sanitized for o in obs)

    sentry = synth.write(tmp_path, "s.json", json.dumps(synth.sentry()))
    obs = extract_observations(
        case_id=CASE, artifact_id=ART, role=ArtifactRole.SENTRY_EVENT, path=sentry, media_type="application/json"
    )
    exc = next(o for o in obs if o.data.get("type") == "exception")
    assert (
        exc.locator.jsonpath == "$.exception.values[0]"
        and "checkout.js" in exc.text_sanitized
        and "handleSubmit" in exc.text_sanitized
    )

    trace = synth.write(tmp_path, "trace.zip", synth.playwright())
    obs = extract_observations(
        case_id=CASE, artifact_id=ART, role=ArtifactRole.PLAYWRIGHT_TRACE, path=trace, media_type="application/zip"
    )
    types = {o.data.get("type") for o in obs}
    assert {"action_error", "console_error", "page_error", "http_request", "summary"} <= types
    action = next(o for o in obs if o.data.get("type") == "action_error")
    assert action.locator.event_id == "call@3" and action.locator.start_ms == 700 and action.locator.end_ms == 5700

    bundle = {
        "schema_version": "bugclone.evidence-bundle.v1",
        "created_at": "2026-01-02T10:00:00Z",
        "origin_allowlist": ["https://shop.test"],
        "events": [
            {"event_id": "e1", "relative_ms": 10, "type": "click", "locator_candidates": ["#ship"]},
            {
                "event_id": "e2",
                "relative_ms": 25,
                "type": "network",
                "method": "POST",
                "url_pattern": "/api/ship",
                "status": 500,
            },
        ],
    }
    path = synth.write(tmp_path, "b.json", json.dumps(bundle))
    obs = extract_observations(
        case_id=CASE, artifact_id=ART, role=ArtifactRole.EVIDENCE_BUNDLE, path=path, media_type="application/json"
    )
    assert [(o.locator.event_id, o.locator.start_ms) for o in obs] == [("e2", 25)]


@pytest.mark.req("FR-08", "NFR-08")
def test_media_observations_report_missing_capabilities(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, synth: SimpleNamespace
) -> None:
    monkeypatch.setenv("BUGCLONE_FFMPEG_BIN", str(tmp_path / "none"))
    monkeypatch.setenv("BUGCLONE_TESSERACT_BIN", str(tmp_path / "none"))
    shot = synth.write(tmp_path, "s.png", synth.png(120, 80))
    obs = extract_observations(
        case_id=CASE, artifact_id=ART, role=ArtifactRole.SCREENSHOT, path=shot, media_type="image/png"
    )
    assert obs[0].data["type"] == "image_metadata" and obs[0].confidence_class is ConfidenceClass.CONFIRMED
    missing = [o for o in obs if o.fact_kind is FactKind.MISSING]
    assert missing and missing[0].data["capability"] == "tesseract" and missing[0].data["status"] == "BLOCKED"
    video = synth.write(tmp_path, "v.mp4", synth.mp4(seconds=12.5))
    obs = extract_observations(
        case_id=CASE, artifact_id=ART, role=ArtifactRole.VIDEO, path=video, media_type="video/mp4"
    )
    assert obs[0].locator.kind == "timestamp" and obs[0].locator.end_ms == 12500
    assert obs[1].fact_kind is FactKind.MISSING and obs[1].data["capability"] == "ffmpeg"


@pytest.mark.req("FR-08")
def test_screenshot_ocr_observations_are_never_confirmed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    script = tmp_path / "fake_tesseract.py"
    script.write_text(
        "import sys\n"
        "print('level\\tpage_num\\tblock_num\\tpar_num\\tline_num\\tword_num\\tleft\\ttop\\twidth\\theight\\tconf\\ttext')\n"
        "print('5\\t1\\t1\\t1\\t1\\t1\\t0\\t0\\t50\\t10\\t97\\tERROR')\n"
        "print('5\\t1\\t1\\t1\\t1\\t2\\t55\\t0\\t20\\t10\\t97\\t500')\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(ocr_module, "tool_info", lambda name: ToolInfo(name, (sys.executable, str(script)), "fake"))
    shot = tmp_path / "s.png"
    Image.new("RGB", (100, 20), "white").save(shot)
    obs = extract_observations(
        case_id=CASE, artifact_id=ART, role=ArtifactRole.SCREENSHOT, path=shot, media_type="image/png"
    )
    ocr = next(o for o in obs if o.data.get("type") == "ocr_text")
    assert ocr.text_sanitized == "ERROR 500" and ocr.confidence_class is ConfidenceClass.LIKELY
    assert ocr.locator.kind == "bbox" and ocr.locator.bbox == (0.0, 0.0, 0.75, 0.5)
    assert "http_status" in ocr.data["statement_types"]


@pytest.mark.req("FR-08")
def test_pdf_observations_use_page_locators(tmp_path: Path, synth: SimpleNamespace) -> None:
    path = synth.write(tmp_path, "r.pdf", synth.pdf(["Intro page", "API returned HTTP 500 Internal Server Error"]))
    obs = extract_observations(
        case_id=CASE, artifact_id=ART, role=ArtifactRole.PDF, path=path, media_type="application/pdf"
    )
    status = next(o for o in obs if o.data.get("type") == "http_status")
    assert status.fact_kind is FactKind.REPORTED and status.locator.kind == "page" and status.locator.page == 2


@pytest.mark.req("FR-08")
def test_roles_without_symptom_evidence_yield_nothing(tmp_path: Path) -> None:
    path = tmp_path / "openapi.json"
    path.write_text('{"openapi": "3.1.0", "paths": {}}', encoding="utf-8")
    assert (
        extract_observations(
            case_id=CASE, artifact_id=ART, role=ArtifactRole.OPENAPI, path=path, media_type="application/json"
        )
        == []
    )


@pytest.mark.req("FR-03", "T-02")
def test_cli_validate_tools_observe_and_extract(
    tmp_path: Path, synth: SimpleNamespace, capsysbinary: pytest.CaptureFixture[bytes]
) -> None:
    shot = synth.write(tmp_path, "s.png", synth.png())
    assert main(["validate", str(shot), "--role", "screenshot", "--declared", "image/png"]) == 0
    payload = json.loads(capsysbinary.readouterr().out.decode("utf-8"))
    assert payload["ok"] is True and payload["media_type"] == "image/png"
    assert main(["validate", str(shot), "--role", "pdf"]) == 14
    assert json.loads(capsysbinary.readouterr().out.decode("utf-8"))["code"] == "media_type_not_allowed"
    assert main(["validate", str(shot), "--role", "screenshot", "--limits-json", "{bad"]) == 13
    capsysbinary.readouterr()
    assert main(["tools"]) == 0
    components = {r["component"] for r in json.loads(capsysbinary.readouterr().out.decode("utf-8"))}
    assert {"ffmpeg", "ffprobe", "tesseract", "pillow", "pypdf"} <= components
    report = synth.write(tmp_path, "r.txt", "Ожидалось 15, получено 18")
    assert (
        main(
            [
                "observe",
                str(report),
                "--role",
                "report_text",
                "--media-type",
                "text/plain",
                "--case-id",
                CASE,
                "--artifact-id",
                ART,
            ]
        )
        == 0
    )
    observed = json.loads(capsysbinary.readouterr().out.decode("utf-8"))
    assert observed[0]["data"]["actual"] == 18 and "Ожидалось" in observed[0]["text_sanitized"]
    import zipfile

    archive = tmp_path / "a.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("../x.txt", "x")
    assert main(["extract-zip", str(archive), str(tmp_path / "out")]) == 14
    assert json.loads(capsysbinary.readouterr().out.decode("utf-8"))["code"] == "path_traversal"
