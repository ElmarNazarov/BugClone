# SPDX-License-Identifier: Apache-2.0
"""Visual laboratory routes (FP-09) over stored artifacts, through the real sibling packages.

Images are synthetic Pillow renderings. OCR uses a stand-in tesseract that reads the expected lines from a
PNG text chunk of the image (the API copies stored artifacts under new names, so a sidecar file would not
follow them); keyframes use a stand-in ffmpeg. Real OCR is exercised by the media container tests.
"""

from __future__ import annotations

import io
import json
import struct
import sys
import tempfile
import textwrap
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from PIL import Image, ImageDraw
from PIL.PngImagePlugin import PngInfo
from sqlalchemy import select

from bugclone_api.db.models import Membership, Observation, OutboxMessage, VisualTimelineRecord
from bugclone_api.services import visual_lab
from bugclone_api.worker_handlers import create_handlers
from bugclone_domain.enums import PrincipalKind, Role, Scope, SupportLevel
from bugclone_domain.errors import ValidationFailedError
from bugclone_domain.ids import new_id
from bugclone_media import ocr as ocr_module
from bugclone_media import video as video_module
from bugclone_media.tools import ToolInfo

OCR_CHUNK = "bugclone-test-ocr"

STAND_IN_TESSERACT = textwrap.dedent(
    """
    import json, sys
    from PIL import Image
    with Image.open(sys.argv[1]) as image:
        lines = json.loads(image.info.get("bugclone-test-ocr", "[]"))
    rows = ["level\\tpage_num\\tblock_num\\tpar_num\\tline_num\\tword_num\\tleft\\ttop\\twidth\\theight\\tconf\\ttext"]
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
    from PIL.PngImagePlugin import PngInfo
    pattern = sys.argv[-1]
    for index in range(2):
        out = pattern.replace("%04d", f"{index + 1:04d}")
        info = PngInfo()
        info.add_text("bugclone-test-ocr", json.dumps([{"text": "Order 42 shipped 18", "x": 20, "y": 60}]))
        Image.new("RGB", (400, 200), (240, 240, 240)).save(out, pnginfo=info)
        sys.stderr.write(f"[Parsed_showinfo_2 @ 0x1] n:{index} pts:{index} pts_time:{index * 1.5}\\n")
    """
)

DOM = """<!doctype html>
<html><head><title>Orders</title></head>
<body><main>
  <div class="row" data-testid="shipped-row">Shipped <span data-testid="shipped-qty">18</span> / Ordered
    <span>15</span></div>
  <p id="status" role="status">Status: OK</p>
</main></body></html>
"""

REFERENCE_LINES = [{"text": "Shipped 15 / Ordered 15", "x": 20, "y": 20}, {"text": "Status: OK", "x": 20, "y": 100}]
ACTUAL_LINES = [{"text": "Shipped 18 / Ordered 15", "x": 20, "y": 20}, {"text": "Status: OK", "x": 20, "y": 100}]
CHANGED = (114, 20, 138, 40)


def _shot(lines: list[dict[str, Any]], *, mark: tuple[int, int, int, int] | None = None, size=(400, 200)) -> bytes:
    image = Image.new("RGB", size, "white")
    if mark is not None:
        ImageDraw.Draw(image).rectangle(mark, fill=(200, 0, 0))
    info = PngInfo()
    info.add_text(OCR_CHUNK, json.dumps(lines))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", pnginfo=info)
    return buffer.getvalue()


def _box(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", 8 + len(payload)) + kind + payload


def _mp4(seconds: float = 4.0, width: int = 400, height: int = 200) -> bytes:
    """A synthetic MP4 header (ftyp/moov/mdat) that container probing reads without ffprobe."""
    timescale = 1000
    ftyp = _box(b"ftyp", b"isom" + struct.pack(">I", 512) + b"isomiso2avc1mp41")
    mvhd = b"\x00\x00\x00\x00" + struct.pack(">IIII", 0, 0, timescale, int(seconds * timescale)) + b"\x00" * 80
    tkhd = (
        b"\x00\x00\x00\x07"
        + struct.pack(">IIII", 0, 0, 1, 0)
        + struct.pack(">I", int(seconds * timescale))
        + b"\x00" * 52
        + struct.pack(">II", width << 16, height << 16)
    )
    moov = _box(b"moov", _box(b"mvhd", mvhd) + _box(b"trak", _box(b"tkhd", tkhd)))
    return ftyp + moov + _box(b"mdat", b"\x00" * 256)


@pytest.fixture
def short_home() -> Iterator[Path]:
    """The filesystem CAS nests directories deeply; a short home keeps paths under the Windows limit."""
    with tempfile.TemporaryDirectory(prefix="bcv", ignore_cleanup_errors=True) as root:
        yield Path(root)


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


async def _attach(env, project_id: str, case_id: str, data: bytes, role: str, name: str, media_type: str) -> str:
    uploaded = await env.client.post(
        f"/api/v1/projects/{project_id}/artifacts",
        files={"file": (name, data, media_type)},
        data={"role": role},
        headers=env.owner.headers,
    )
    assert uploaded.status_code in (200, 201), uploaded.text
    assert uploaded.json()["status"] == "VALIDATED", uploaded.json()
    artifact_id = uploaded.json()["id"]
    linked = await env.client.post(
        f"/api/v1/cases/{case_id}/artifacts", json={"artifact_id": artifact_id, "role": role}, headers=env.owner.headers
    )
    assert linked.status_code in (200, 201), linked.text
    return str(artifact_id)


async def _evidence_case(env, *, dom: bool = True) -> tuple[dict[str, Any], dict[str, str]]:
    project = await env.create_project()
    case = await env.create_case(project["id"])
    ids = {
        "reference": await _attach(
            env, project["id"], case["id"], _shot(REFERENCE_LINES), "reference_screenshot", "ref.png", "image/png"
        ),
        "actual": await _attach(
            env, project["id"], case["id"], _shot(ACTUAL_LINES, mark=CHANGED), "screenshot", "act.png", "image/png"
        ),
    }
    if dom:
        ids["dom"] = await _attach(
            env, project["id"], case["id"], DOM.encode(), "dom_snapshot", "dom-snapshot-1.html", "text/html"
        )
    return case, ids


def _worker(env) -> Any:
    return create_handlers(SimpleNamespace(database=env.state.db, settings=env.settings, ports=env.ports))


async def _build_messages(env, case_id: str) -> list[dict[str, Any]]:
    async with env.session() as session:
        rows = (
            await session.execute(
                select(OutboxMessage.payload).where(
                    OutboxMessage.event_type == visual_lab.BUILD_EVENT, OutboxMessage.aggregate_id == case_id
                )
            )
        ).scalars()
        return [dict(p) for p in rows]


async def _built(env, case_id: str) -> dict[str, Any]:
    """GET (queues the build), run the queued worker job, GET again."""
    url = f"/api/v1/cases/{case_id}/visual-timeline"
    pending = await env.client.get(url, headers=env.owner.headers)
    assert pending.status_code == 200, pending.text
    assert pending.json()["status"] == "PENDING"
    handler = _worker(env)[visual_lab.BUILD_EVENT]
    await handler((await _build_messages(env, case_id))[-1])
    ready = await env.client.get(url, headers=env.owner.headers)
    assert ready.status_code == 200 and ready.json()["status"] == "READY", ready.text
    return dict(ready.json())


def _obs_id(timeline: dict[str, Any], frame_kind: str, text_start: str) -> str:
    frames = {f["id"]: f for f in timeline["frames"]}
    for obs in timeline["observations"]:
        if frames[obs["frame_id"]]["kind"] == frame_kind and obs["text_sanitized"].startswith(text_start):
            return str(obs["id"])
    raise AssertionError(f"no {frame_kind} observation starting with {text_start!r}")


def _frame_id(timeline: dict[str, Any], kind: str) -> str:
    return str(next(f["id"] for f in timeline["frames"] if f["kind"] == kind))


# ------------------------------------------------------------------------------------------ build + read
@pytest.mark.req("FP-09", "FR-16", "DT-07")
async def test_timeline_is_queued_built_by_the_worker_and_served_with_artifacts(
    make_env, short_home, stand_ins
) -> None:
    async with make_env(real_ports=True, home=short_home) as env:
        project = await env.create_project()
        empty_case = await env.create_case(project["id"])
        empty = await env.client.get(f"/api/v1/cases/{empty_case['id']}/visual-timeline", headers=env.owner.headers)
        assert empty.status_code == 200
        assert empty.json()["status"] == "NOT_BUILT" and empty.json()["timeline"] is None
        assert await _build_messages(env, empty_case["id"]) == []

        case, ids = await _evidence_case(env)
        url = f"/api/v1/cases/{case['id']}/visual-timeline"
        first = await env.client.get(url, headers=env.owner.headers)
        assert first.json()["status"] == "PENDING" and "worker" in first.json()["reason"]
        again = await env.client.get(url, headers=env.owner.headers)
        assert again.json()["status"] == "PENDING"
        messages = await _build_messages(env, case["id"])
        assert len(messages) == 1, "an unchanged evidence set is queued once"
        assert set(messages[0]) == {"case_id", "evidence_key"}

        out = await _built(env, case["id"])
        timeline = out["timeline"]
        assert out["updated_at"] and out["reason"] is None
        assert timeline["schema_version"] == "bugclone.visual-timeline.v1"
        assert [f["kind"] for f in timeline["frames"]] == ["reference", "screenshot"]
        for frame in timeline["frames"]:
            assert frame["ocr_status"] == "OK"
            assert frame["image_artifact_id"] == frame["artifact_id"]
            assert "/" not in frame["image_path"] and "\\" not in frame["image_path"]
        assert {f["artifact_id"] for f in timeline["frames"]} == {ids["reference"], ids["actual"]}
        assert timeline["dom_artifact_id"] == ids["dom"]
        assert {c["component"]: c["level"] for c in timeline["capabilities"]}["tesseract"] != SupportLevel.BLOCKED.value

        texts = sorted(o["text_sanitized"] for o in timeline["observations"])
        assert "Shipped 18 / Ordered 15" in texts and "Shipped 15 / Ordered 15" in texts
        assert all(o["confidence_class"] != "CONFIRMED" for o in timeline["observations"]), "OCR is never confirmed"

        (difference,) = timeline["differences"]
        assert difference["comparable"] is True and difference["identical"] is False
        assert difference["regions"] and difference["diff_artifact_id"]
        assert difference["diff_image_path"] and "/" not in difference["diff_image_path"]
        assert any(t["kind"] == "changed" for t in difference["text_differences"])
        assert timeline["overlays"] and all(o["artifact_id"] for o in timeline["overlays"])
        assert all("/" not in o["path"] and "\\" not in o["path"] for o in timeline["overlays"])

        for artifact_id, kind in (
            (difference["diff_artifact_id"], "image/png"),
            (timeline["overlays"][0]["artifact_id"], "image/png"),
            (out["timeline_artifact_id"], "application/json"),
        ):
            meta = (await env.client.get(f"/api/v1/artifacts/{artifact_id}", headers=env.owner.headers)).json()
            assert meta["role"] == "other" and meta["media_type"] == kind
            assert meta["classification"] == "PROJECT_RESTRICTED", "derived files keep the source classification"
        linked = await env.client.get(
            f"/api/v1/cases/{case['id']}/artifacts", params={"limit": 100}, headers=env.owner.headers
        )
        linked_ids = {item["artifact"]["id"] for item in linked.json()["items"]}
        assert {difference["diff_artifact_id"], out["timeline_artifact_id"]} <= linked_ids

        observations = await env.client.get(
            f"/api/v1/cases/{case['id']}/observations", params={"limit": 100}, headers=env.owner.headers
        )
        stored = {o["id"]: o for o in observations.json()["items"]}
        for obs in timeline["observations"]:
            assert obs["id"] in stored, "timeline observations are stored as case observations"
            assert stored[obs["id"]]["source_artifact_id"] in {ids["reference"], ids["actual"]}
        assert len(await _build_messages(env, case["id"])) == 1
        repeated = await env.client.get(url, headers=env.owner.headers)
        assert repeated.json()["status"] == "READY", "a built timeline is not queued again"


@pytest.mark.req("FP-09", "FR-16")
async def test_video_keyframes_are_stored_as_derived_png_artifacts(make_env, short_home, stand_ins) -> None:
    async with make_env(real_ports=True, home=short_home) as env:
        project = await env.create_project()
        case = await env.create_case(project["id"])
        video = await _attach(env, project["id"], case["id"], _mp4(), "video", "recording.mp4", "video/mp4")
        timeline = (await _built(env, case["id"]))["timeline"]
        keyframes = [f for f in timeline["frames"] if f["kind"] == "keyframe"]
        assert len(keyframes) == 2
        for frame in keyframes:
            assert frame["artifact_id"] == video
            assert frame["image_artifact_id"] and frame["image_artifact_id"] != video
            meta = await env.client.get(f"/api/v1/artifacts/{frame['image_artifact_id']}", headers=env.owner.headers)
            assert meta.json()["media_type"] == "image/png" and meta.json()["role"] == "other"
        assert any(o["text_sanitized"] == "Order 42 shipped 18" for o in timeline["observations"])
        grounded = await env.client.post(
            f"/api/v1/cases/{case['id']}/visual-timeline/ground", json={"text": "shipped 18"}, headers=env.owner.headers
        )
        assert grounded.json()["status"] in ("FOUND", "AMBIGUOUS")
        assert {m["frame_id"] for m in grounded.json()["matches"]} <= {f["id"] for f in keyframes}


@pytest.mark.req("FP-09", "DT-07")
async def test_missing_ocr_tool_is_reported_blocked_never_simulated(
    make_env, short_home, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ocr_module, "tool_info", lambda name: ToolInfo(name, None, None))
    monkeypatch.setattr(video_module, "tool_info", lambda name: ToolInfo(name, None, None))
    async with make_env(real_ports=True, home=short_home) as env:
        case, _ = await _evidence_case(env, dom=False)
        timeline = (await _built(env, case["id"]))["timeline"]
        assert timeline["observations"] == []
        assert {f["ocr_status"] for f in timeline["frames"]} == {"BLOCKED"}
        blocked = {c["component"]: c for c in timeline["capabilities"]}["tesseract"]
        assert blocked["level"] == SupportLevel.BLOCKED.value and blocked["remediation"]
        grounded = await env.client.post(
            f"/api/v1/cases/{case['id']}/visual-timeline/ground", json={"text": "Shipped"}, headers=env.owner.headers
        )
        assert grounded.status_code == 200 and grounded.json()["status"] == "BLOCKED"
        assert grounded.json()["matches"] == []


# ------------------------------------------------------------------------------------------ grounding
@pytest.mark.req("FP-09", "FR-16")
async def test_grounding_finds_text_and_selectors_and_records_only_for_writers(
    make_env, short_home, stand_ins, code
) -> None:
    async with make_env(real_ports=True, home=short_home) as env:
        case, _ = await _evidence_case(env)
        url = f"/api/v1/cases/{case['id']}/visual-timeline/ground"
        not_built = await env.client.post(url, json={"text": "Shipped"}, headers=env.owner.headers)
        assert not_built.status_code == 409 and code(not_built) == "CONFLICT"
        timeline = (await _built(env, case["id"]))["timeline"]
        actual_frame = _frame_id(timeline, "screenshot")

        found = await env.client.post(url, json={"text": "Shipped 18"}, headers=env.owner.headers)
        assert found.status_code == 200, found.text
        body = found.json()
        assert body["case_id"] == case["id"] and body["recorded"] is True
        assert body["status"] == "FOUND" and body["matches"][0]["frame_id"] == actual_frame
        assert body["matches"][0]["evidence"]["locator"]["bbox"]

        by_selector = await env.client.post(
            url, json={"selector": "[data-testid=shipped-qty]"}, headers=env.owner.headers
        )
        assert by_selector.json()["status"] in ("FOUND", "AMBIGUOUS", "NOT_FOUND")
        assert by_selector.json()["query"]["selector"] == "[data-testid=shipped-qty]"
        missing = await env.client.post(url, json={"text": "Refunded"}, headers=env.owner.headers)
        assert missing.json()["status"] == "NOT_FOUND"
        stored = (await env.client.get(f"/api/v1/cases/{case['id']}/visual-timeline", headers=env.owner.headers)).json()
        queries = [g["query"] for g in stored["timeline"]["groundings"]]
        assert {"text": "Shipped 18", "selector": None, "frame_id": None} in queries

        unknown = await env.client.post(url, json={"text": "x", "frame_id": "nope"}, headers=env.owner.headers)
        assert unknown.status_code == 404 and code(unknown) == "NOT_FOUND"
        empty = await env.client.post(url, json={}, headers=env.owner.headers)
        assert empty.status_code == 422 and code(empty) == "VALIDATION_FAILED"

        reader = await env.user("visual-reader")
        async with env.tx() as session:
            session.add(
                Membership(
                    id=new_id(),
                    project_id=case["project_id"],
                    principal_id=reader.id,
                    role=Role.REVIEWER,
                    additional_scopes=[Scope.ARTIFACT_RESTRICTED_READ.value],
                )
            )
        read_only = await env.client.post(url, json={"text": "Status: OK"}, headers=reader.headers)
        assert read_only.status_code == 200 and read_only.json()["recorded"] is False
        after = (await env.client.get(f"/api/v1/cases/{case['id']}/visual-timeline", headers=env.owner.headers)).json()
        assert {"text": "Status: OK", "selector": None, "frame_id": None} not in [
            g["query"] for g in after["timeline"]["groundings"]
        ]


# ------------------------------------------------------------------------------------------ corrections
@pytest.mark.req("FP-09", "DT-07", "NFR-15")
async def test_corrections_are_human_reviews_that_feed_the_case_observations(
    make_env, short_home, stand_ins, code
) -> None:
    async with make_env(real_ports=True, home=short_home) as env:
        case, ids = await _evidence_case(env)
        url = f"/api/v1/cases/{case['id']}/visual-timeline/corrections"
        timeline = (await _built(env, case["id"]))["timeline"]
        line = _obs_id(timeline, "screenshot", "Shipped 18")
        status_line = _obs_id(timeline, "screenshot", "Status")
        fake_token = "ghp_Synth3ticT0kenValue0123456789abcdefAB"

        replaced = await env.client.post(
            url,
            json={
                "observation_id": line,
                "action": "replace_text",
                "text": f"Shipped 18 / Ordered 15 {fake_token}",
                "reason": "OCR merged two cells",
                "idempotency_key": "fix-1",
            },
            headers=env.owner.headers,
        )
        assert replaced.status_code == 200, replaced.text
        out = replaced.json()
        assert out["status"] == "READY"
        corrected = next(o for o in out["timeline"]["observations"] if o["id"] == line)
        assert corrected["status"] == "corrected"
        assert fake_token not in json.dumps(out), "replaced text goes through the privacy redactor"
        (correction,) = out["timeline"]["corrections"]
        assert correction["author"] == env.owner.id and correction["action"] == "replace_text"
        assert out["timeline"]["overlays"] and all(o["artifact_id"] for o in out["timeline"]["overlays"])

        replay = await env.client.post(
            url,
            json={
                "observation_id": line,
                "action": "replace_text",
                "text": f"Shipped 18 / Ordered 15 {fake_token}",
                "reason": "OCR merged two cells",
                "idempotency_key": "fix-1",
            },
            headers=env.owner.headers,
        )
        assert replay.status_code == 200 and len(replay.json()["timeline"]["corrections"]) == 1
        reused = await env.client.post(
            url,
            json={"observation_id": line, "action": "reject", "idempotency_key": "fix-1"},
            headers=env.owner.headers,
        )
        assert reused.status_code == 409

        confirmed = await env.client.post(
            url, json={"observation_id": status_line, "action": "confirm"}, headers=env.owner.headers
        )
        assert confirmed.status_code == 200
        confirmed_obs = next(o for o in confirmed.json()["timeline"]["observations"] if o["id"] == status_line)
        assert confirmed_obs["confidence_class"] == "CONFIRMED", "only a human confirms OCR text"

        async with env.session() as session:
            stored = await session.get(Observation, line)
            assert stored is not None and stored.source_artifact_id == ids["actual"]
            assert stored.data["review_status"] == "corrected"
            assert fake_token not in stored.text_sanitized
            confirmed_row = await session.get(Observation, status_line)
            assert confirmed_row is not None and confirmed_row.confidence_class.value == "CONFIRMED"

        unknown = await env.client.post(
            url, json={"observation_id": "nope", "action": "confirm"}, headers=env.owner.headers
        )
        assert unknown.status_code == 404 and code(unknown) == "NOT_FOUND"
        for bad in (
            {"observation_id": line, "action": "replace_text"},
            {"observation_id": line, "action": "set_bbox", "bbox": [0.5, 0.5, 0.4, 0.9]},
            {"observation_id": line, "action": "confirm", "text": "x"},
        ):
            invalid = await env.client.post(url, json=bad, headers=env.owner.headers)
            assert invalid.status_code == 422 and code(invalid) == "VALIDATION_FAILED", bad

        moved = await env.client.post(
            url,
            json={"observation_id": status_line, "action": "set_bbox", "bbox": [0.05, 0.5, 0.4, 0.62]},
            headers=env.owner.headers,
        )
        moved_obs = next(o for o in moved.json()["timeline"]["observations"] if o["id"] == status_line)
        assert moved_obs["bbox"] == [0.05, 0.5, 0.4, 0.62]

        bot = await env.user("visual-bot", kind=PrincipalKind.SERVICE)
        await env.add_member(case["project_id"], bot.id, Role.DEVELOPER)
        agent = await env.client.post(url, json={"observation_id": line, "action": "confirm"}, headers=bot.headers)
        assert agent.status_code == 403 and code(agent) == "FORBIDDEN"


@pytest.mark.req("FP-09", "FR-16")
async def test_new_evidence_rebuilds_and_keeps_human_corrections(make_env, short_home, stand_ins) -> None:
    async with make_env(real_ports=True, home=short_home) as env:
        case, _ = await _evidence_case(env, dom=False)
        timeline = (await _built(env, case["id"]))["timeline"]
        line = _obs_id(timeline, "screenshot", "Status")
        rejected = await env.client.post(
            f"/api/v1/cases/{case['id']}/visual-timeline/corrections",
            json={"observation_id": line, "action": "reject", "reason": "dynamic banner"},
            headers=env.owner.headers,
        )
        assert rejected.status_code == 200
        await _attach(
            env,
            case["project_id"],
            case["id"],
            _shot([{"text": "Shipped 18 / Ordered 18", "x": 20, "y": 20}]),
            "screenshot",
            "later.png",
            "image/png",
        )
        pending = (
            await env.client.get(f"/api/v1/cases/{case['id']}/visual-timeline", headers=env.owner.headers)
        ).json()
        assert pending["status"] == "PENDING" and pending["timeline"] is not None, "the previous timeline is kept"
        rebuilt = await _built_again(env, case["id"])
        assert len(rebuilt["frames"]) == 3
        kept = next(o for o in rebuilt["observations"] if o["id"] == line)
        assert kept["status"] == "rejected" and len(rebuilt["corrections"]) == 1


async def _built_again(env, case_id: str) -> dict[str, Any]:
    handler = _worker(env)[visual_lab.BUILD_EVENT]
    await handler((await _build_messages(env, case_id))[-1])
    out = (await env.client.get(f"/api/v1/cases/{case_id}/visual-timeline", headers=env.owner.headers)).json()
    assert out["status"] == "READY"
    return dict(out["timeline"])


# ------------------------------------------------------------------------------------------ overlays
@pytest.mark.req("FP-09", "FR-16", "DT-07")
async def test_overlays_compare_expected_and_actual_with_masks(make_env, short_home, stand_ins, code) -> None:
    async with make_env(real_ports=True, home=short_home) as env:
        case, ids = await _evidence_case(env, dom=False)
        url = f"/api/v1/cases/{case['id']}/visual-timeline/overlays"
        timeline = (await _built(env, case["id"]))["timeline"]
        reference, actual = _frame_id(timeline, "reference"), _frame_id(timeline, "screenshot")
        compare = {"expected_frame_id": reference, "actual_frame_id": actual}

        different = await env.client.post(
            url, json={"frame_ids": [actual], "compare": compare, "idempotency_key": "ov-1"}, headers=env.owner.headers
        )
        assert different.status_code == 200, different.text
        out = different.json()
        (difference,) = out["differences"]
        assert difference["identical"] is False and difference["regions"] and difference["diff_artifact_id"]
        assert "/" not in (difference["diff_image_path"] or "")
        (overlay,) = out["overlays"]
        assert overlay["frame_id"] == actual and overlay["artifact_id"] and overlay["boxes"] >= 1
        assert overlay["legend"]["mask"].startswith("grey")
        png = await _download(env, overlay["artifact_id"])
        with Image.open(io.BytesIO(png)) as rendered:
            assert rendered.size == (400, 200)
        meta = (await env.client.get(f"/api/v1/artifacts/{overlay['artifact_id']}", headers=env.owner.headers)).json()
        assert meta["classification"] == "PROJECT_RESTRICTED" and meta["role"] == "other"

        replay = await env.client.post(
            url, json={"frame_ids": [actual], "compare": compare, "idempotency_key": "ov-1"}, headers=env.owner.headers
        )
        assert replay.json() == out
        reused = await env.client.post(url, json={"idempotency_key": "ov-1"}, headers=env.owner.headers)
        assert reused.status_code == 409

        masked = await env.client.post(
            url,
            json={"compare": {**compare, "masks": [[0.25, 0.05, 0.4, 0.25]]}, "masks": [[0.0, 0.9, 1.0, 1.0]]},
            headers=env.owner.headers,
        )
        assert masked.status_code == 200, masked.text
        (masked_diff,) = masked.json()["differences"]
        assert masked_diff["identical"] is True and masked_diff["diff_artifact_id"] is None
        assert masked_diff["masks"] == [[0.25, 0.05, 0.4, 0.25]]
        assert {o["frame_id"] for o in masked.json()["overlays"]} == {reference, actual}, "empty = every frame"
        stored = (await env.client.get(f"/api/v1/cases/{case['id']}/visual-timeline", headers=env.owner.headers)).json()
        assert [d["identical"] for d in stored["timeline"]["differences"]] == [True]

        wide = await _attach(
            env,
            case["project_id"],
            case["id"],
            _shot(ACTUAL_LINES, size=(401, 200)),
            "screenshot",
            "w.png",
            "image/png",
        )
        rebuilt = await _built(env, case["id"])
        wide_frame = next(f["id"] for f in rebuilt["timeline"]["frames"] if f["artifact_id"] == wide)
        resized = await env.client.post(
            url,
            json={
                "frame_ids": [wide_frame],
                "compare": {"expected_frame_id": reference, "actual_frame_id": wide_frame},
            },
            headers=env.owner.headers,
        )
        assert resized.status_code == 200
        assert resized.json()["differences"][0]["comparable"] is False and resized.json()["notes"]
        assert resized.json()["differences"][0]["diff_artifact_id"] is None

        unknown = await env.client.post(url, json={"frame_ids": ["nope"]}, headers=env.owner.headers)
        assert unknown.status_code == 404 and code(unknown) == "NOT_FOUND"
        bad_mask = await env.client.post(url, json={"masks": [[0.6, 0.1, 0.2, 0.3]]}, headers=env.owner.headers)
        assert bad_mask.status_code == 422
        assert ids["actual"] != overlay["artifact_id"]


async def _download(env, artifact_id: str) -> bytes:
    link = await env.client.post(f"/api/v1/artifacts/{artifact_id}/download-link", headers=env.owner.headers)
    assert link.status_code in (200, 201), link.text
    url = link.json()["url"]
    assert url.startswith("/api/v1/")
    response = await env.client.get(url)
    assert response.status_code == 200, response.text
    return bytes(response.content)


# ------------------------------------------------------------------------------------------ access + worker
@pytest.mark.req("FP-09", "NFR-15")
@pytest.mark.security
async def test_visual_laboratory_access_rules(make_env, short_home, stand_ins, code) -> None:
    async with make_env(real_ports=True, home=short_home) as env:
        case, _ = await _evidence_case(env, dom=False)
        await _built(env, case["id"])
        base = f"/api/v1/cases/{case['id']}/visual-timeline"
        outsider = await env.user("visual-outsider")
        for method, path, body in (
            ("GET", base, None),
            ("POST", f"{base}/ground", {"text": "Shipped"}),
            ("POST", f"{base}/corrections", {"observation_id": "x", "action": "confirm"}),
            ("POST", f"{base}/overlays", {}),
        ):
            hidden = await env.client.request(method, path, json=body, headers=outsider.headers)
            assert hidden.status_code == 404 and code(hidden) == "NOT_FOUND", path
        reviewer = await env.user("visual-reviewer")
        await env.add_member(case["project_id"], reviewer.id, Role.REVIEWER)
        restricted = await env.client.get(base, headers=reviewer.headers)
        assert restricted.status_code == 403 and code(restricted) == "FORBIDDEN", "restricted screenshots"
        overlays = await env.client.post(f"{base}/overlays", json={}, headers=reviewer.headers)
        assert overlays.status_code == 403
        corrections = await env.client.post(
            f"{base}/corrections", json={"observation_id": "x", "action": "confirm"}, headers=reviewer.headers
        )
        assert corrections.status_code == 403, "corrections need case:write"


@pytest.mark.req("FP-09")
async def test_worker_job_ignores_stale_messages_and_rejects_bad_payloads(make_env, short_home, stand_ins) -> None:
    async with make_env(real_ports=True, home=short_home) as env:
        case, _ = await _evidence_case(env, dom=False)
        await env.client.get(f"/api/v1/cases/{case['id']}/visual-timeline", headers=env.owner.headers)
        handler = _worker(env)[visual_lab.BUILD_EVENT]
        with pytest.raises(ValidationFailedError):
            await handler({"case_id": case["id"]})
        with pytest.raises(ValidationFailedError):
            await handler({"evidence_key": "sha256:x"})
        await handler({"case_id": case["id"], "evidence_key": "sha256:stale"})
        async with env.session() as session:
            record = (
                await session.execute(select(VisualTimelineRecord).where(VisualTimelineRecord.case_id == case["id"]))
            ).scalar_one()
            assert record.status == "PENDING" and record.timeline is None
        ports_from_settings = create_handlers(SimpleNamespace(database=env.state.db, settings=env.settings))
        assert visual_lab.BUILD_EVENT in ports_from_settings


@pytest.mark.req("FP-09")
async def test_failed_builds_are_recorded_and_retried_a_bounded_number_of_times(
    make_env, short_home, stand_ins, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_build = visual_lab._run_build

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("synthetic build failure")

    monkeypatch.setattr(visual_lab, "_run_build", broken)
    async with make_env(real_ports=True, home=short_home) as env:
        case, _ = await _evidence_case(env, dom=False)
        url = f"/api/v1/cases/{case['id']}/visual-timeline"
        handler = _worker(env)[visual_lab.BUILD_EVENT]
        for attempt in range(1, visual_lab.MAX_BUILD_ATTEMPTS + 1):
            queued = await env.client.get(url, headers=env.owner.headers)
            assert queued.json()["status"] == "PENDING", "a read queues the build, or re-queues a failed one"
            messages = await _build_messages(env, case["id"])
            assert len(messages) == attempt, "each retry is a new job"
            await handler(messages[-1])
        exhausted = await env.client.get(url, headers=env.owner.headers)
        assert exhausted.json()["status"] == "FAILED"
        reason = exhausted.json()["reason"]
        assert "RuntimeError" in reason and "no attempts left" in reason
        assert "synthetic" not in reason, "exception messages are never stored"
        assert len(await _build_messages(env, case["id"])) == visual_lab.MAX_BUILD_ATTEMPTS

        monkeypatch.setattr(visual_lab, "_run_build", real_build)
        await _attach(env, case["project_id"], case["id"], _shot(ACTUAL_LINES), "screenshot", "again.png", "image/png")
        rebuilt = await _built(env, case["id"])
        assert rebuilt["status"] == "READY", "new evidence starts a new build"
