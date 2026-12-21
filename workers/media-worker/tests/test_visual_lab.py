# SPDX-License-Identifier: Apache-2.0
"""FP-09 visual laboratory backend: timeline, OCR boxes, grounding, DOM correlation, differences,
overlays, evidence links and manual correction.

OCR and keyframes use deterministic stand-in binaries (the real tools run in
``test_media_container_docker.py``): the stand-in Tesseract reads ``<image>.ocr.json`` written by the
test, so every recognised line and box is known in advance. All data is synthetic.
"""

from __future__ import annotations

import json
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image, ImageDraw

from bugclone_domain.enums import ArtifactRole, ConfidenceClass, FactKind, SupportLevel
from bugclone_domain.models.policy import UploadLimits
from bugclone_media import (
    GroundingQuery,
    ManualCorrection,
    VisualInput,
    apply_corrections,
    build_visual_timeline,
    ground,
    parse_dom_snapshot,
    refresh_overlays,
    render_overlay,
    select_elements,
    timeline_observations,
    validate_upload,
)
from bugclone_media import ocr as ocr_module
from bugclone_media import video as video_module
from bugclone_media.tools import ToolInfo

STAND_IN_TESSERACT = textwrap.dedent(
    """
    import json, sys
    from pathlib import Path
    image = Path(sys.argv[1])
    side = Path(str(image) + ".ocr.json")
    rows = ["level\\tpage_num\\tblock_num\\tpar_num\\tline_num\\tword_num\\tleft\\ttop\\twidth\\theight\\tconf\\ttext"]
    lines = json.loads(side.read_text(encoding="utf-8")) if side.exists() else []
    for li, line in enumerate(lines, 1):
        x, y, h = line["x"], line["y"], line.get("h", 20)
        for wi, word in enumerate(line["text"].split(), 1):
            w = 12 * len(word)
            rows.append(f"5\\t1\\t1\\t1\\t{li}\\t{wi}\\t{x}\\t{y}\\t{w}\\t{h}\\t{line.get('conf', 95)}\\t{word}")
            x += w + 10
    sys.stdout.write("\\n".join(rows) + "\\n")
    """
)

STAND_IN_FFMPEG = textwrap.dedent(
    """
    import json, sys
    from PIL import Image
    args = sys.argv[1:]
    pattern = args[-1]
    for index in range(2):
        out = pattern.replace("%04d", f"{index + 1:04d}")
        Image.new("RGB", (400, 200), (240, 240, 240)).save(out)
        with open(out + ".ocr.json", "w", encoding="utf-8") as fh:
            json.dump([{"text": "Order 42 shipped 18", "x": 20, "y": 60}], fh)
        sys.stderr.write(f"[Parsed_showinfo_2 @ 0x1] n:{index} pts:{index} pts_time:{index * 1.5}\\n")
    """
)

DOM = """<!doctype html>
<html><head><title>Orders</title><script>window.leak = "alert(1)";</script><style>.x{}</style></head>
<body>
<main>
  <div class="row" data-testid="shipped-row">Shipped <span data-testid="shipped-qty">18</span> / Ordered
    <span>15</span></div>
  <p id="status" role="status">Status: OK</p>
  <p id=":r7:">Contact jane.roe@example.com</p>
  <button aria-label="Ship order">Ship</button>
  <span data-testid="dup">same</span><span data-testid="dup">same</span>
</main>
</body></html>
"""


def _screen(path: Path, lines: list[dict[str, Any]], *, mark: tuple[int, int, int, int] | None = None) -> Path:
    image = Image.new("RGB", (400, 200), "white")
    if mark is not None:
        ImageDraw.Draw(image).rectangle(mark, fill=(200, 0, 0))
    image.save(path)
    Path(str(path) + ".ocr.json").write_text(json.dumps(lines), encoding="utf-8")
    return path


@pytest.fixture
def stand_ins(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    tesseract = tmp_path / "stand_in_tesseract.py"
    tesseract.write_text(STAND_IN_TESSERACT, encoding="utf-8")
    ffmpeg = tmp_path / "stand_in_ffmpeg.py"
    ffmpeg.write_text(STAND_IN_FFMPEG, encoding="utf-8")
    monkeypatch.setattr(
        ocr_module, "tool_info", lambda name: ToolInfo(name, (sys.executable, str(tesseract)), "tesseract stand-in")
    )

    def video_tools(name: str) -> ToolInfo:
        if name == "ffmpeg":
            return ToolInfo(name, (sys.executable, str(ffmpeg)), "ffmpeg stand-in")
        return ToolInfo(name, None, None)  # ffprobe absent: container headers are used

    monkeypatch.setattr(video_module, "tool_info", video_tools)


@pytest.fixture
def case_inputs(tmp_path: Path, synth: SimpleNamespace) -> list[VisualInput]:
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    reference = _screen(
        evidence / "reference.png",
        [{"text": "Shipped 15 / Ordered 15", "x": 20, "y": 20}, {"text": "Status: OK", "x": 20, "y": 100}],
    )
    actual = _screen(
        evidence / "actual.png",
        [{"text": "Shipped 18 / Ordered 15", "x": 20, "y": 20}, {"text": "Status: OK", "x": 20, "y": 100}],
        mark=(114, 20, 138, 40),
    )
    video = synth.write(evidence, "recording.mp4", synth.mp4(seconds=4))
    dom = evidence / "dom-snapshot-1.html"
    dom.write_text(DOM, encoding="utf-8")
    return [
        VisualInput(artifact_id="art-actual", role=ArtifactRole.SCREENSHOT, path=actual, media_type="image/png",
                    captured_ms=5000),
        VisualInput(artifact_id="art-video", role=ArtifactRole.VIDEO, path=video, media_type="video/mp4",
                    captured_ms=1000),
        VisualInput(artifact_id="art-ref", role=ArtifactRole.REFERENCE_SCREENSHOT, path=reference,
                    media_type="image/png"),
        VisualInput(artifact_id="art-dom", role=ArtifactRole.DOM_SNAPSHOT, path=dom, media_type="text/html"),
    ]  # fmt: skip


@pytest.mark.req("FP-09", "FR-08")
def test_timeline_orders_frames_and_links_every_observation(
    stand_ins: None, case_inputs: list[VisualInput], tmp_path: Path
) -> None:
    timeline = build_visual_timeline(case_id="case-1", inputs=case_inputs, out_dir=tmp_path / "lab")
    assert [(f.id, f.kind, f.time_ms) for f in timeline.frames] == [
        ("art-ref", "reference", None),
        ("art-video#f0", "keyframe", 1000),
        ("art-video#f1", "keyframe", 2500),
        ("art-actual", "screenshot", 5000),
    ]
    keyframe = timeline.frame("art-video#f1").evidence.locator
    assert (keyframe.kind, keyframe.frame_index, keyframe.start_ms, keyframe.artifact_id) == (
        "frame",
        1,
        1500,
        "art-video",
    )
    assert timeline.frame("art-actual").evidence.locator.kind == "whole"
    assert all(f.ocr_status == "OK" for f in timeline.frames)
    assert {c.component: c.level for c in timeline.capabilities} == {
        "ffmpeg": SupportLevel.SUPPORTED,
        "tesseract": SupportLevel.SUPPORTED,
    }
    actual_lines = [o for o in timeline.observations if o.frame_id == "art-actual"]
    assert [o.text_sanitized for o in actual_lines] == ["Shipped 18 / Ordered 15", "Status: OK"]
    first = actual_lines[0]
    assert first.bbox == (0.05, 0.1, 0.72, 0.2)
    assert first.evidence.artifact_id == "art-actual" and first.evidence.locator.kind == "bbox"
    assert first.evidence.locator.bbox == first.bbox
    assert first.confidence_class is ConfidenceClass.LIKELY, "OCR is never CONFIRMED by the tool"
    for obs in timeline.observations:
        assert obs.evidence.artifact_id and obs.evidence.locator.bbox == obs.bbox
        x0, y0, x1, y1 = obs.bbox or (0, 0, 0, 0)
        assert 0 <= x0 <= x1 <= 1 and 0 <= y0 <= y1 <= 1
    keyframe_obs = next(o for o in timeline.observations if o.frame_id == "art-video#f0")
    assert keyframe_obs.evidence.locator.kind == "frame" and keyframe_obs.evidence.locator.frame_index == 0
    assert timeline.truncated is False and timeline.notes == []


@pytest.mark.req("FP-09", "FR-08")
def test_dom_correlation_maps_ocr_text_to_elements(
    stand_ins: None, case_inputs: list[VisualInput], tmp_path: Path
) -> None:
    timeline = build_visual_timeline(case_id="case-1", inputs=case_inputs, out_dir=tmp_path / "lab")
    assert timeline.dom_artifact_id == "art-dom"
    texts = " ".join(e.text_sanitized for e in timeline.dom_elements)
    assert "alert" not in texts and "Orders" not in texts, "scripts, styles and head are not content"
    assert "jane.roe" not in texts and "[REDACTED:email]" in texts
    actual_line = next(o for o in timeline.observations if o.frame_id == "art-actual" and "Shipped" in o.text_sanitized)
    matches = [m for m in timeline.dom_matches if m.observation_id == actual_line.id]
    assert matches and matches[0].element.selector == '[data-testid="shipped-row"]'
    assert matches[0].match == "exact" and matches[0].score == 1.0
    assert matches[0].evidence.artifact_id == "art-dom" and matches[0].evidence.locator.kind == "line"
    assert matches[0].evidence.locator.line == 5
    status = next(m for m in timeline.dom_matches if m.element.selector == "#status")
    assert status.element.role == "status"
    exported = {o.id: o for o in timeline_observations(timeline)}
    assert exported[actual_line.id].data["dom"][0]["selector"] == '[data-testid="shipped-row"]'


@pytest.mark.req("FP-09", "FR-08")
def test_grounding_by_text_and_by_selector(stand_ins: None, case_inputs: list[VisualInput], tmp_path: Path) -> None:
    timeline = build_visual_timeline(
        case_id="case-1",
        inputs=case_inputs,
        out_dir=tmp_path / "lab",
        expected_texts=["Status: OK"],
        selectors=['[data-testid="shipped-qty"]', '[data-testid="dup"]', "div > span::after", "#missing"],
    )
    by_query = {(g.query.text, g.query.selector): g for g in timeline.groundings}
    status = by_query[("Status: OK", None)]
    assert status.status == "FOUND" and {m.frame_id for m in status.matches} == {"art-ref", "art-actual"}
    assert status.matches[0].bbox == (0.05, 0.5, 0.345, 0.6)
    qty = by_query[(None, '[data-testid="shipped-qty"]')]
    assert qty.status == "FOUND" and qty.matches[0].element is not None
    on_actual = next(m for m in qty.matches if m.frame_id == "art-actual")
    assert on_actual.bbox == (0.285, 0.1, 0.345, 0.2), "narrowed to the word '18'"
    assert on_actual.evidence.locator.bbox == on_actual.bbox and on_actual.evidence.artifact_id == "art-actual"
    assert by_query[(None, '[data-testid="dup"]')].status == "AMBIGUOUS"
    assert by_query[(None, "div > span::after")].status == "NOT_FOUND"
    assert by_query[(None, "#missing")].status == "NOT_FOUND"
    only_ref = ground(timeline, GroundingQuery(text="Shipped 18", frame_id="art-ref"))
    assert only_ref.status == "NOT_FOUND"
    on_frame = ground(timeline, GroundingQuery(text="Shipped 18", frame_id="art-actual"))
    assert on_frame.status == "FOUND" and on_frame.matches[0].bbox == (0.05, 0.1, 0.345, 0.2)
    split = ground(timeline, GroundingQuery(text="Ordered 15 Status OK", frame_id="art-actual"))
    assert split.status == "FOUND" and len(split.matches[0].observation_ids) == 2
    with pytest.raises(ValueError):
        ground(timeline, GroundingQuery())
    with pytest.raises(KeyError):
        ground(timeline, GroundingQuery(text="x", frame_id="nope"))


@pytest.mark.req("FP-09", "FT-06", "T-12")
def test_expected_actual_difference_masks_and_overlays(
    stand_ins: None, case_inputs: list[VisualInput], tmp_path: Path
) -> None:
    timeline = build_visual_timeline(
        case_id="case-1", inputs=case_inputs, out_dir=tmp_path / "lab", expected_texts=["Status: OK"]
    )
    [diff] = timeline.differences
    assert (diff.expected_frame_id, diff.actual_frame_id) == ("art-ref", "art-actual")
    assert diff.comparable and diff.identical is False and diff.differing_pixels == 25 * 21
    assert diff.regions and diff.diff_image_path and Path(diff.diff_image_path).is_file()
    assert diff.expected.artifact_id == "art-ref" and diff.actual.artifact_id == "art-actual"
    assert [(t.kind, t.expected, t.actual) for t in diff.text_differences] == [
        ("changed", "Shipped 15 / Ordered 15", "Shipped 18 / Ordered 15")
    ]
    overlays = {o.frame_id: o for o in timeline.overlays}
    assert set(overlays) == {f.id for f in timeline.frames}
    with Image.open(overlays["art-actual"].path) as image:
        assert image.size == (400, 200) and image.format == "PNG"
        rgb = image.convert("RGB")
        assert rgb.getpixel((20, 30)) == (30, 110, 255), "OCR line outline (blue)"
        assert rgb.getpixel((20, 110)) == (0, 170, 60), "grounded region outline (green)"
        assert not image.info.get("exif")
    masked = build_visual_timeline(
        case_id="case-1",
        inputs=case_inputs,
        out_dir=tmp_path / "lab-masked",
        masks=[(0.25, 0.05, 0.4, 0.25)],
        render=True,
    )
    [masked_diff] = masked.differences
    assert (
        masked_diff.identical is True and masked_diff.regions == [] and masked_diff.masks == [(0.25, 0.05, 0.4, 0.25)]
    )
    with Image.open(next(o.path for o in masked.overlays if o.frame_id == "art-ref")) as image:
        assert image.convert("RGB").getpixel((130, 30)) != (255, 255, 255), "mask is shaded"
    exported = timeline_observations(timeline)
    difference = next(o for o in exported if o.data.get("type") == "visual_difference")
    assert difference.fact_kind is FactKind.OBSERVED and difference.source_artifact_id == "art-actual"
    assert difference.locator.bbox is not None and difference.data["expected_artifact_id"] == "art-ref"
    assert "'Shipped 15 / Ordered 15' became 'Shipped 18 / Ordered 15'" in difference.text_sanitized
    assert all(o.source_artifact_id and o.locator.artifact_id == o.source_artifact_id for o in exported)


@pytest.mark.req("FP-09", "FR-08", "TH-05")
def test_manual_corrections_are_recorded_and_applied(
    stand_ins: None, case_inputs: list[VisualInput], tmp_path: Path
) -> None:
    timeline = build_visual_timeline(
        case_id="case-1", inputs=case_inputs, out_dir=tmp_path / "lab", expected_texts=["Order 42 shipped 18"]
    )
    assert timeline.groundings[0].status == "FOUND"
    keyframe_ids = [o.id for o in timeline.observations if o.frame_id.startswith("art-video")]
    actual = [o for o in timeline.observations if o.frame_id == "art-actual"]
    corrections = [
        *[
            ManualCorrection(observation_id=i, action="reject", author="user:qa", reason="blurred")
            for i in keyframe_ids
        ],
        ManualCorrection(observation_id=actual[0].id, action="confirm", author="user:qa"),
        ManualCorrection(
            observation_id=actual[1].id,
            action="replace_text",
            author="user:qa",
            text="Status: OK for jane.roe@example.com",
        ),
    ]
    reviewed = apply_corrections(timeline, corrections)
    assert reviewed.groundings[0].status == "NOT_FOUND", "rejected lines no longer ground"
    assert len(reviewed.corrections) == len(corrections)
    confirmed = next(o for o in reviewed.observations if o.id == actual[0].id)
    assert confirmed.status == "confirmed" and confirmed.confidence_class is ConfidenceClass.CONFIRMED
    assert confirmed.data["reviews"] == [{"action": "confirm", "author": "user:qa", "reason": ""}]
    replaced = next(o for o in reviewed.observations if o.id == actual[1].id)
    assert replaced.text_sanitized == "Status: OK for [REDACTED:email]" and replaced.data["ocr_text"] == "Status: OK"
    assert replaced.word_boxes == []
    moved = apply_corrections(
        reviewed,
        [ManualCorrection(observation_id=actual[1].id, action="set_bbox", author="user:qa", bbox=(0.0, 0.5, 0.5, 0.6))],
    )
    moved_obs = next(o for o in moved.observations if o.id == actual[1].id)
    assert moved_obs.bbox == (0.0, 0.5, 0.5, 0.6) and moved_obs.evidence.locator.bbox == (0.0, 0.5, 0.5, 0.6)
    exported = {o.id: o for o in timeline_observations(moved)}
    assert all(exported[i].data["review_status"] == "rejected" for i in keyframe_ids), "rejections are recorded"
    assert all(exported[i].confidence_class is ConfidenceClass.UNCERTAIN for i in keyframe_ids)
    assert exported[actual[1].id].data["ocr_text"] == "Status: OK"
    assert exported[actual[1].id].data["ocr_bbox"] == [0.05, 0.5, 0.345, 0.6]
    assert exported[actual[0].id].confidence_class is ConfidenceClass.CONFIRMED
    assert exported[actual[1].id].data["review_status"] == "corrected"
    assert "jane.roe" not in json.dumps([o.model_dump(mode="json") for o in exported.values()])
    refreshed = refresh_overlays(moved, tmp_path / "lab")
    assert {o.frame_id for o in refreshed.overlays} >= {"art-actual", "art-ref"}
    with pytest.raises(KeyError):
        apply_corrections(timeline, [ManualCorrection(observation_id="nope", action="confirm", author="u")])
    with pytest.raises(ValueError):
        ManualCorrection(observation_id="x", action="set_bbox", author="u", bbox=(0.5, 0.5, 0.2, 0.9))
    with pytest.raises(ValueError):
        apply_corrections(timeline, [ManualCorrection(observation_id=actual[0].id, action="set_bbox", author="u")])


@pytest.mark.req("FP-09", "NFR-08")
def test_without_tesseract_ocr_and_grounding_are_blocked_but_pixels_compare(
    monkeypatch: pytest.MonkeyPatch, case_inputs: list[VisualInput], tmp_path: Path
) -> None:
    monkeypatch.setattr(ocr_module, "tool_info", lambda name: ToolInfo(name, None, None))
    monkeypatch.setattr(video_module, "tool_info", lambda name: ToolInfo(name, None, None))
    timeline = build_visual_timeline(
        case_id="case-1", inputs=case_inputs, out_dir=tmp_path / "lab", expected_texts=["Status: OK"]
    )
    assert [f.id for f in timeline.frames] == ["art-ref", "art-actual"]
    assert all(f.ocr_status == "BLOCKED" for f in timeline.frames) and timeline.observations == []
    caps = {c.component: c for c in timeline.capabilities}
    assert caps["tesseract"].level is SupportLevel.BLOCKED and caps["tesseract"].remediation
    assert caps["ffmpeg"].level is SupportLevel.BLOCKED and caps["ffmpeg"].remediation
    assert any("keyframes of video art-video not extracted: BLOCKED" in n for n in timeline.notes)
    assert timeline.groundings[0].status == "BLOCKED"
    assert timeline.differences[0].identical is False and timeline.differences[0].text_differences == []


@pytest.mark.req("FP-09", "FR-08", "TH-05")
def test_dom_snapshot_parser_and_selectors(tmp_path: Path) -> None:
    dom = tmp_path / "dom.html"
    dom.write_text(DOM, encoding="utf-8")
    elements, truncated = parse_dom_snapshot(dom, sensitive_values=["Ship order"])
    assert truncated is False
    assert {e.tag for e in elements} >= {"main", "div", "span", "p", "button"}
    assert not {"script", "style", "title", "head"} & {e.tag for e in elements}
    assert [e.text_sanitized for e in select_elements(elements, '[data-testid="shipped-qty"]')] == ["18"]
    assert select_elements(elements, "#status")[0].line == 7
    assert select_elements(elements, '[role="status"]')[0].selector == "#status"
    auto_id = next(e for e in elements if e.tag == "p" and "REDACTED" in e.text_sanitized)
    assert auto_id.selector == "body:nth-of-type(1) > main:nth-of-type(1) > p:nth-of-type(2)", "no generated ids"
    button = select_elements(elements, "button")[0]
    assert button.label is not None and "Ship order" not in button.label
    assert len(select_elements(elements, '[data-testid="dup"]')) == 2
    with pytest.raises(ValueError):
        select_elements(elements, "div > span::after")
    with pytest.raises(ValueError):
        select_elements(elements, '[onclick="x"]')
    capped, cut = parse_dom_snapshot(dom, max_bytes=120)
    assert cut is True and len(capped) < len(elements)


@pytest.mark.req("FP-09", "T-02")
def test_dom_snapshot_and_network_log_roles_validate(tmp_path: Path, synth: SimpleNamespace) -> None:
    dom = tmp_path / "dom-snapshot-1.html"
    dom.write_text(DOM, encoding="utf-8")
    limits = UploadLimits()
    report = validate_upload(dom, declared_media_type="text/html", role=ArtifactRole.DOM_SNAPSHOT, limits=limits)
    assert report.ok and report.media_type == "text/html"
    assert not validate_upload(dom, declared_media_type="text/html", role=ArtifactRole.SCREENSHOT, limits=limits).ok
    png = synth.write(tmp_path, "s.png", synth.png())
    assert not validate_upload(png, declared_media_type="image/png", role=ArtifactRole.DOM_SNAPSHOT, limits=limits).ok
    log = tmp_path / "network.json"
    log.write_text(json.dumps([{"method": "GET", "url": "/api/orders/42", "status": 200}]), encoding="utf-8")
    net = validate_upload(log, declared_media_type="application/json", role=ArtifactRole.NETWORK_LOG, limits=limits)
    assert net.ok
    with pytest.raises(ValueError):
        VisualInput(artifact_id="a", role=ArtifactRole.HAR, path=log, media_type="application/json")


@pytest.mark.req("FP-09")
def test_render_overlay_draws_boxes_and_rejects_bad_boxes(tmp_path: Path) -> None:
    source = tmp_path / "s.png"
    Image.new("RGB", (100, 50), "white").save(source)
    out = render_overlay(source, [((0.1, 0.2, 0.5, 0.8), "difference")], tmp_path / "o.png", masks=[(0.6, 0, 1, 1)])
    with Image.open(out) as image:
        rgb = image.convert("RGB")
        assert rgb.getpixel((10, 25)) == (230, 20, 20) and rgb.getpixel((80, 25)) != (255, 255, 255)
        assert rgb.getpixel((30, 25)) == (255, 255, 255)
    with pytest.raises(ValueError):
        render_overlay(source, [((0.5, 0.2, 0.1, 0.8), "ocr")], tmp_path / "bad.png")
