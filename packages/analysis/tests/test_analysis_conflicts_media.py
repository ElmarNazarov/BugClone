# SPDX-License-Identifier: Apache-2.0
"""FT-06 end to end: bugclone_media extracts observations from a synthetic screenshot (OCR), a synthetic
log and HAR, the visual laboratory compares the screenshot with a reference, and ``analyze_case`` flags the
conflict with both sources, withholds the plan and keeps the expected/actual diff.

The non-Docker test uses a deterministic stand-in Tesseract (reads ``<image>.ocr.json``); the Docker test
uses the real Tesseract of the media tools container on Pillow-rendered text.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest
from PIL import Image, ImageDraw, ImageFont

from bugclone_analysis import analyze_case, evidence_conflicts
from bugclone_domain.enums import ArtifactRole, FactKind
from bugclone_domain.models.evidence import Observation

media = pytest.importorskip("bugclone_media")
from bugclone_media import VisualInput, build_visual_timeline, extract_observations, timeline_observations  # noqa: E402
from bugclone_media import ocr as ocr_module  # noqa: E402
from bugclone_media.tools import ToolInfo, clear_tool_cache  # noqa: E402

CASE_ID = "case-demo"
LOG = (
    "2026-12-20T10:15:01Z INFO order-service GET /orders/42 handled\n"
    "2026-12-20T10:15:02Z ERROR shipment-audit order 42 ledger check: shipped=15 ordered=15\n"
)
STAND_IN_TESSERACT = textwrap.dedent(
    """
    import json, sys
    from pathlib import Path
    side = Path(sys.argv[1] + ".ocr.json")
    rows = ["level\\tpage_num\\tblock_num\\tpar_num\\tline_num\\tword_num\\tleft\\ttop\\twidth\\theight\\tconf\\ttext"]
    for li, line in enumerate(json.loads(side.read_text(encoding="utf-8")) if side.exists() else [], 1):
        x = line["x"]
        for wi, word in enumerate(line["text"].split(), 1):
            rows.append(f"5\\t1\\t1\\t1\\t{li}\\t{wi}\\t{x}\\t{line['y']}\\t{12 * len(word)}\\t20\\t95\\t{word}")
            x += 12 * len(word) + 10
    sys.stdout.write("\\n".join(rows) + "\\n")
    """
)


def _screens(root: Path, *, real_text: bool) -> tuple[Path, Path]:
    font = ImageFont.load_default(size=40)
    paths = []
    for name, text in (
        ("reference.png", "Order 42: Shipped 15 / Ordered 15"),
        ("actual.png", "Order 42: Shipped 18 / Ordered 15"),
    ):
        image = Image.new("RGB", (900, 200), "white")
        if real_text:
            ImageDraw.Draw(image).text((30, 60), text, fill="black", font=font)
        else:
            ImageDraw.Draw(image).rectangle(
                (30, 60, 60 + len(text) * 5, 90), fill=(0, 0, 0) if "18" in text else (20, 20, 20)
            )
            Path(str(root / name) + ".ocr.json").write_text(json.dumps([{"text": text, "x": 30, "y": 60}]), "utf-8")
        image.save(root / name)
        paths.append(root / name)
    return paths[0], paths[1]


def _evidence(root: Path, *, real_text: bool) -> list[Observation]:
    reference, actual = _screens(root, real_text=real_text)
    log = root / "service.log"
    log.write_text(LOG, encoding="utf-8")
    observations = [
        *extract_observations(
            case_id=CASE_ID, artifact_id="art-shot", role=ArtifactRole.SCREENSHOT, path=actual, media_type="image/png"
        ),
        *extract_observations(
            case_id=CASE_ID, artifact_id="art-log", role=ArtifactRole.LOG, path=log, media_type="text/plain"
        ),
    ]
    timeline = build_visual_timeline(
        case_id=CASE_ID,
        inputs=[
            VisualInput(
                artifact_id="art-ref", role=ArtifactRole.REFERENCE_SCREENSHOT, path=reference, media_type="image/png"
            ),
            VisualInput(artifact_id="art-shot", role=ArtifactRole.SCREENSHOT, path=actual, media_type="image/png"),
        ],
        out_dir=root / "lab",
    )
    return [*observations, *timeline_observations(timeline)]


async def _assert_conflict_flagged(case: Any, observations: list[Observation], app: dict[str, Any]) -> None:
    result, plan = await analyze_case(case=case, observations=observations, **app)
    assert plan is None and result.verdict_hint == "NEEDS_INPUT"
    conflicts = [c for c in evidence_conflicts(result) if c.subject == "field:shipped" and c.kind == "value_mismatch"]
    (conflict,) = [c for c in conflicts if {s.modality for s in c.sides} == {"visual", "machine"}]
    assert conflict.blocking and conflict.severity == "strong"
    visual = [s for s in conflict.sides if s.modality == "visual"]
    machine = [s for s in conflict.sides if s.modality == "machine"]
    assert visual and all(s.source_artifact_id == "art-shot" and s.locator and s.locator.bbox for s in visual)
    assert all(s.values == [18.0] for s in visual)
    assert [(s.source_artifact_id, s.locator.line if s.locator else None, s.values) for s in machine] == [
        ("art-log", 2, [15.0])
    ]
    sides = {s.modality: s for s in conflict.diff.sides}
    assert sides["visual"].checks[0].outcome == "violated" and sides["machine"].checks[0].outcome == "holds"
    assert conflict.diff.reference_values == {"ordered": [15.0], "shipped": [15.0]}, "read from the reference"
    (pixels,) = conflict.diff.visual_differences
    assert pixels.source_artifact_id == "art-shot" and pixels.expected_artifact_id == "art-ref"
    assert pixels.diff_ratio and pixels.diff_ratio > 0
    assert any(m.blocking and m.field == f"evidence_conflict.{conflict.id}" for m in result.missing_inputs)
    assert sum(o.fact_kind is FactKind.CONFLICT for o in result.observations) == len(evidence_conflicts(result))


@pytest.mark.req("FT-06", "FP-09", "FR-08")
async def test_media_evidence_conflict_end_to_end_with_stand_in_ocr(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, make_case: Any, order_app: Any, order_source: Any,
    demo_openapi: Any,
) -> None:  # fmt: skip
    script = tmp_path / "stand_in_tesseract.py"
    script.write_text(STAND_IN_TESSERACT, encoding="utf-8")
    monkeypatch.setattr(
        ocr_module, "tool_info", lambda name: ToolInfo(name, (sys.executable, str(script)), "tesseract stand-in")
    )
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    observations = _evidence(evidence, real_text=False)
    case = make_case("Order 42 shipped more than ordered", expected="shipped <= ordered", observed="see screenshot")
    app = {"app_spec": order_app, "openapi": demo_openapi["order"], "source_dir": order_source}
    await _assert_conflict_flagged(case, observations, app)


def _media_image_ready(image: str) -> str | None:
    docker = shutil.which("docker")
    if docker is None:
        return "docker CLI not found"
    try:
        probe = subprocess.run([docker, "image", "inspect", image], capture_output=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"Docker is not usable ({type(exc).__name__})"
    if probe.returncode != 0:
        return f"image {image} is not built (docker build -f infrastructure/docker/media-tools.Dockerfile -t {image} .)"
    return None


@pytest.mark.docker
@pytest.mark.slow
@pytest.mark.e2e
@pytest.mark.req("FT-06", "FP-09", "FR-08")
async def test_media_evidence_conflict_end_to_end_with_real_ocr(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, make_case: Any, order_app: Any, order_source: Any,
    demo_openapi: Any,
) -> None:  # fmt: skip
    image = os.environ.get("BUGCLONE_TEST_MEDIA_IMAGE", "bugclone/media-tools:dev")
    reason = _media_image_ready(image)
    if reason is not None:
        pytest.skip(reason)
    monkeypatch.setenv("BUGCLONE_MEDIA_IMAGE", image)
    monkeypatch.setenv("BUGCLONE_MEDIA_TOOLS", "container")
    monkeypatch.setenv("BUGCLONE_MEDIA_CONTAINER_PREFIX", "bctest-media")
    clear_tool_cache()
    try:
        evidence = tmp_path / "evidence"
        evidence.mkdir()
        observations = _evidence(evidence, real_text=True)
        ocr_lines = [o for o in observations if o.data.get("type") == "ocr_text"]
        assert any("Shipped 18" in o.text_sanitized for o in ocr_lines), [o.text_sanitized for o in ocr_lines]
        case = make_case("Order 42 shipped more than ordered", expected="shipped <= ordered", observed="see screenshot")
        app = {"app_spec": order_app, "openapi": demo_openapi["order"], "source_dir": order_source}
        await _assert_conflict_flagged(case, observations, app)
    finally:
        clear_tool_cache()
