# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import shutil
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from bugclone_domain.enums import SupportLevel
from bugclone_domain.models.policy import UploadLimits
from bugclone_media import (
    compare_images,
    extract_keyframes,
    mask_regions,
    ocr_image,
    parse_tesseract_tsv,
    tool_availability,
)
from bugclone_media import ocr as ocr_module
from bugclone_media import video as video_module
from bugclone_media.errors import MediaRejectedError
from bugclone_media.tools import ToolInfo
from bugclone_media.video import probe_video


def _image(path: Path, size: tuple[int, int] = (100, 50), color: tuple[int, int, int] = (255, 255, 255)) -> Path:
    Image.new("RGB", size, color).save(path)
    return path


@pytest.mark.req("TH-05", "FR-05")
def test_mask_regions_is_opaque_and_strips_metadata(tmp_path: Path) -> None:
    src = tmp_path / "src.jpg"
    image = Image.new("RGB", (100, 50), (250, 250, 250))
    exif = Image.Exif()
    exif[0x010E] = "synthetic description"
    image.save(src, exif=exif.tobytes())
    out = mask_regions(src, [(0.1, 0.2, 0.5, 0.6)], tmp_path / "masked.png")
    with Image.open(out) as masked:
        assert masked.getpixel((20, 20)) == (0, 0, 0)
        assert masked.getpixel((90, 45)) != (0, 0, 0)
        assert not masked.getexif()
    with pytest.raises(ValueError):
        mask_regions(src, [(0.5, 0.5, 0.4, 0.9)], tmp_path / "bad.png")
    with pytest.raises(ValueError):
        mask_regions(src, [(0.0, 0.0, 1.5, 1.0)], tmp_path / "bad.png")


@pytest.mark.req("TH-05")
def test_mask_regions_masks_every_animation_frame(tmp_path: Path) -> None:
    frames = [Image.new("RGB", (40, 40), color) for color in ((255, 0, 0), (0, 255, 0), (0, 0, 255))]
    src = tmp_path / "anim.gif"
    frames[0].save(src, save_all=True, append_images=frames[1:], duration=50)
    out = mask_regions(src, [(0.0, 0.0, 0.5, 0.5)], tmp_path / "masked.gif")
    with Image.open(out) as masked:
        assert masked.n_frames == 3
        for index in range(3):
            masked.seek(index)
            assert masked.convert("RGB").getpixel((5, 5)) == (0, 0, 0)


@pytest.mark.req("FR-08", "T-12")
def test_compare_images_regions_mask_and_size(tmp_path: Path) -> None:
    expected = _image(tmp_path / "expected.png")
    actual_img = Image.new("RGB", (100, 50), (255, 255, 255))
    actual_img.paste((255, 0, 0), (10, 10, 20, 20))
    actual_img.paste((0, 0, 255), (80, 30, 90, 40))
    actual = tmp_path / "actual.png"
    actual_img.save(actual)
    result = compare_images(expected, actual, out_diff=tmp_path / "diff.png")
    assert result["comparable"] and not result["identical"]
    assert result["differing_pixels"] == 200
    assert result["bbox"] == [0.1, 0.2, 0.9, 0.8]
    assert len(result["regions"]) == 2
    assert Path(result["diff_path"]).exists()
    masked = compare_images(expected, actual, mask=[(0.75, 0.5, 1.0, 1.0)])
    assert masked["differing_pixels"] == 100 and masked["masked_pixels"] == 25 * 25
    tolerant = compare_images(expected, expected, threshold=10)
    assert tolerant["identical"] and tolerant["diff_ratio"] == 0.0
    other = _image(tmp_path / "other.png", size=(120, 50))
    mismatch = compare_images(expected, other)
    assert mismatch["comparable"] is False and mismatch["reason"] == "size_mismatch"
    assert mismatch["actual_size"] == [120, 50]


@pytest.mark.req("NFR-08", "TH-06")
def test_compare_images_enforces_pixel_limit(tmp_path: Path) -> None:
    big = _image(tmp_path / "big.png", size=(1500, 1000))
    with pytest.raises(MediaRejectedError) as info:
        compare_images(big, big, limits=UploadLimits(max_image_megapixels=1))
    assert info.value.reason_code == "image_too_large"


@pytest.mark.req("NFR-08", "FR-03")
def test_container_header_parsers(tmp_path: Path, synth: SimpleNamespace) -> None:
    mp4 = synth.write(tmp_path, "a.mp4", synth.mp4(seconds=90, width=640, height=360))
    meta = probe_video(mp4, "video/mp4")
    assert meta["duration_s"] == pytest.approx(90) and (meta["width"], meta["height"]) == (640, 360)
    assert meta["source"] == "container-header"
    webm = synth.write(tmp_path, "a.webm", synth.webm(seconds=12.345, width=800, height=600))
    meta = probe_video(webm, "video/webm")
    assert meta["container"] == "webm" and meta["duration_s"] == pytest.approx(12.345)
    assert (meta["width"], meta["height"]) == (800, 600)
    avi = synth.write(tmp_path, "a.avi", synth.avi(usec_per_frame=40_000, frames=250))
    meta = probe_video(avi, "video/x-msvideo")
    assert meta["duration_s"] == pytest.approx(10.0) and meta["width"] == 320


@pytest.mark.req("NFR-08")
def test_tool_availability_reports_blocked_honestly(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for env in ("BUGCLONE_FFMPEG_BIN", "BUGCLONE_FFPROBE_BIN", "BUGCLONE_TESSERACT_BIN"):
        monkeypatch.setenv(env, str(tmp_path / "missing-tool.exe"))
    reports = {r.component: r for r in tool_availability()}
    for name in ("ffmpeg", "ffprobe", "tesseract"):
        assert reports[name].level is SupportLevel.BLOCKED
        assert reports[name].remediation
    assert reports["pillow"].level is SupportLevel.SUPPORTED


@pytest.mark.req("NFR-08", "FR-08")
def test_keyframes_and_ocr_blocked_without_tools(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, synth: SimpleNamespace
) -> None:
    monkeypatch.setenv("BUGCLONE_FFMPEG_BIN", str(tmp_path / "nope"))
    monkeypatch.setenv("BUGCLONE_TESSERACT_BIN", str(tmp_path / "nope"))
    video = synth.write(tmp_path, "v.mp4", synth.mp4())
    result = extract_keyframes(video, tmp_path / "frames")
    assert result.status == "BLOCKED" and "ffmpeg" in (result.reason or "") and result.remediation
    image = _image(tmp_path / "s.png")
    ocr = ocr_image(image)
    assert ocr.status == "BLOCKED" and ocr.lines == [] and "tesseract" in (ocr.remediation or "").lower()


FAKE_FFMPEG = textwrap.dedent(
    """
    import sys
    from PIL import Image
    args = sys.argv[1:]
    pattern = args[-1]
    limit = int(args[args.index("-frames:v") + 1])
    assert "-i" in args and "-vf" in args and "showinfo" in args[args.index("-vf") + 1]
    for index in range(min(3, limit)):
        Image.new("RGB", (32, 18), (index * 60, 0, 0)).save(pattern.replace("%04d", f"{index + 1:04d}"))
        sys.stderr.write(f"[Parsed_showinfo_2 @ 0x1] n:{index} pts:{index} pts_time:{index * 1.5} duration:1\\n")
    """
)

FAKE_TESSERACT = textwrap.dedent(
    """
    import sys
    rows = [
        "level\\tpage_num\\tblock_num\\tpar_num\\tline_num\\tword_num\\tleft\\ttop\\twidth\\theight\\tconf\\ttext",
        "1\\t1\\t0\\t0\\t0\\t0\\t0\\t0\\t200\\t100\\t-1\\t",
        "5\\t1\\t1\\t1\\t1\\t1\\t10\\t10\\t40\\t10\\t96.5\\tHTTP",
        "5\\t1\\t1\\t1\\t1\\t2\\t55\\t10\\t30\\t10\\t95.0\\t500",
        "5\\t1\\t1\\t1\\t2\\t1\\t10\\t40\\t120\\t10\\t70.0\\tjane.roe@example.com",
    ]
    assert sys.argv[2] == "stdout" and sys.argv[-1] == "tsv"
    sys.stdout.write("\\n".join(rows) + "\\n")
    """
)


@pytest.mark.req("FR-08", "TH-05")
def test_ffmpeg_and_tesseract_integration_with_stand_in_binaries(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, synth: SimpleNamespace
) -> None:
    ffmpeg = tmp_path / "fake_ffmpeg.py"
    ffmpeg.write_text(FAKE_FFMPEG, encoding="utf-8")
    tesseract = tmp_path / "fake_tesseract.py"
    tesseract.write_text(FAKE_TESSERACT, encoding="utf-8")
    monkeypatch.setattr(
        video_module, "tool_info", lambda name: ToolInfo(name, (sys.executable, str(ffmpeg)), "ffmpeg fake")
    )
    monkeypatch.setattr(
        ocr_module, "tool_info", lambda name: ToolInfo(name, (sys.executable, str(tesseract)), "tesseract fake")
    )
    video = synth.write(tmp_path, "v.mp4", synth.mp4(seconds=10))
    result = extract_keyframes(video, tmp_path / "frames", duration_s=10)
    assert result.status == "OK" and [f.time_ms for f in result.frames] == [0, 1500, 3000]
    assert result.frames[0].width == 32 and result.truncated is False
    ocr = ocr_image(_image(tmp_path / "s.png", size=(200, 100)))
    assert ocr.status == "OK"
    assert [line.text_sanitized for line in ocr.lines] == ["HTTP 500", "[REDACTED:email]"]
    assert ocr.lines[0].bbox == (0.05, 0.1, 0.425, 0.2)
    assert ocr.lines[0].confidence == pytest.approx(0.9575)


@pytest.mark.req("FR-08")
def test_tesseract_tsv_parsing_filters_and_validates() -> None:
    tsv = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
    tsv += "5\t1\t1\t1\t1\t1\t0\t0\t10\t10\t20\tblurry\n5\t1\t1\t1\t1\t2\tx\t0\t10\t10\t90\tbroken-row\n"
    assert parse_tesseract_tsv(tsv, 100, 100, min_confidence=0.5) == []
    with pytest.raises(ValueError):
        parse_tesseract_tsv(tsv, 0, 100)
    with pytest.raises(ValueError):
        ocr_image(Path("x.png"), language="eng; rm -rf")


@pytest.mark.integration
@pytest.mark.req("FR-08", "NFR-08")
@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed on this host")
def test_real_ffmpeg_keyframes(tmp_path: Path) -> None:
    import subprocess

    clip = tmp_path / "clip.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=duration=4:size=320x240:rate=10",
            str(clip),
        ],
        check=True,
        timeout=120,
    )
    result = extract_keyframes(clip, tmp_path / "frames", duration_s=4)
    assert result.status == "OK" and 1 <= len(result.frames) <= 120


@pytest.mark.integration
@pytest.mark.req("FR-08")
@pytest.mark.skipif(shutil.which("tesseract") is None, reason="tesseract is not installed on this host")
def test_real_tesseract_ocr(tmp_path: Path) -> None:
    from PIL import ImageDraw, ImageFont

    image = Image.new("RGB", (600, 120), "white")
    ImageDraw.Draw(image).text((10, 30), "ERROR 500", fill="black", font=ImageFont.load_default(size=48))
    path = tmp_path / "text.png"
    image.save(path)
    result = ocr_image(path)
    assert result.status == "OK"
    assert any("500" in line.text_sanitized for line in result.lines)


FAKE_FFPROBE = textwrap.dedent(
    """
    import json, sys
    args = sys.argv[1:]
    assert args[args.index("-protocol_whitelist") + 1] == "file" and args[-1].startswith("file:")
    if args[-1].endswith("broken.mp4"):
        sys.stderr.write("Invalid data found when processing input")
        sys.exit(1)
    print(json.dumps({"format": {"duration": "42.5"}, "streams": [{"codec_type": "video", "width": 1920, "height": 1080, "codec_name": "h264"}]}))
    """
)


@pytest.mark.req("FR-03", "NFR-08", "TH-04")
def test_ffprobe_refines_metadata_and_rejects_undecodable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, synth: SimpleNamespace
) -> None:
    script = tmp_path / "fake_ffprobe.py"
    script.write_text(FAKE_FFPROBE, encoding="utf-8")
    monkeypatch.setattr(
        video_module, "tool_info", lambda name: ToolInfo(name, (sys.executable, str(script)), "ffprobe fake")
    )
    good = synth.write(tmp_path, "good.mp4", synth.mp4(seconds=12.5))
    meta = probe_video(good, "video/mp4")
    assert meta["source"] == "ffprobe" and meta["duration_s"] == 42.5 and meta["codec"] == "h264"
    broken = synth.write(tmp_path, "broken.mp4", synth.mp4(seconds=12.5))
    with pytest.raises(MediaRejectedError) as info:
        probe_video(broken, "video/mp4")
    assert info.value.reason_code == "corrupt_video"
