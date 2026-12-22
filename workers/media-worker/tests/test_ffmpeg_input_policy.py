# SPDX-License-Identifier: Apache-2.0
"""FFmpeg/ffprobe input policy (NFR-26, TH-04, FR-03).

Uploads are untrusted. Only the file protocol and the demuxers the product genuinely needs (MP4/QuickTime,
Matroska/WebM, AVI) may ever reach FFmpeg, so the XML-based demuxers (DASH, IMF; libxml2) and network
protocols such as rist:// (librist, mbedtls) stay unreachable. Every input here is synthetic; the stand-in
"ffmpeg"/"ffprobe" is a Python script that records each invocation, so "never reached" is observable.
"""

from __future__ import annotations

import json
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

from bugclone_domain.enums import ArtifactRole
from bugclone_domain.models.policy import UploadLimits
from bugclone_media import validate_upload
from bugclone_media import video as video_module
from bugclone_media.errors import MediaRejectedError
from bugclone_media.tools import ToolInfo
from bugclone_media.video import (
    FFMPEG_FORMAT_WHITELIST,
    FFMPEG_PROTOCOL_WHITELIST,
    extract_keyframes,
    ffmpeg_input_format,
    probe_video,
)

DASH_MPD = (
    b'<?xml version="1.0" encoding="UTF-8"?>\n'
    b'<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static" mediaPresentationDuration="PT4S" '
    b'profiles="urn:mpeg:dash:profile:isoff-on-demand:2011"><Period><AdaptationSet mimeType="video/mp4">'
    b'<Representation id="v1" bandwidth="1000" width="320" height="240"><BaseURL>segment.mp4</BaseURL>'
    b"</Representation></AdaptationSet></Period></MPD>\n"
)
IMF_CPL = (
    b'<?xml version="1.0" encoding="UTF-8"?>\n'
    b'<CompositionPlaylist xmlns="http://www.smpte-ra.org/schemas/2067-3/2016">'
    b"<Id>urn:uuid:00000000-0000-4000-8000-000000000001</Id><ContentTitle>synthetic</ContentTitle>"
    b"<EditRate>24 1</EditRate><SegmentList><Segment><Id>urn:uuid:00000000-0000-4000-8000-000000000002</Id>"
    b"<SequenceList/></Segment></SegmentList></CompositionPlaylist>\n"
)
#: An MPD without the XML declaration and with a UTF-8 BOM and leading whitespace (probe-score evasion).
DASH_MPD_BOM = b"\xef\xbb\xbf  \n" + DASH_MPD.split(b"\n", 1)[1]
HLS_PLAYLIST = b"#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4.0,\nrist://127.0.0.1:5000\n#EXT-X-ENDLIST\n"
RIST_URL = "rist://127.0.0.1:5000"

RECORDER = textwrap.dedent(
    """
    import json, sys
    from PIL import Image
    marker, args = sys.argv[1], sys.argv[2:]
    with open(marker, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(args) + "\\n")
    if "-show_streams" in args:
        print(json.dumps({"format": {"duration": "4.0"},
                          "streams": [{"codec_type": "video", "width": 320, "height": 240, "codec_name": "h264"}]}))
        sys.exit(0)
    pattern = args[-1]
    Image.new("RGB", (32, 18), (0, 0, 0)).save(pattern.replace("%04d", "0001"))
    sys.stderr.write("[Parsed_showinfo_2 @ 0x1] n:0 pts:0 pts_time:0.0 duration:1\\n")
    """
)


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Stand-in ffmpeg/ffprobe; returns the marker file that lists every invocation (absent = never run)."""
    script = tmp_path / "recorder.py"
    script.write_text(RECORDER, encoding="utf-8")
    marker = tmp_path / "invocations.jsonl"
    monkeypatch.setattr(
        video_module,
        "tool_info",
        lambda name: ToolInfo(name, (sys.executable, str(script), str(marker)), f"{name} stand-in"),
    )
    return marker


def _calls(marker: Path) -> list[list[str]]:
    if not marker.exists():
        return []
    return [json.loads(line) for line in marker.read_text(encoding="utf-8").splitlines() if line]


XML_AND_PLAYLISTS = [
    pytest.param("manifest.mpd", DASH_MPD, id="dash-mpd"),
    pytest.param("manifest.mp4", DASH_MPD, id="dash-mpd-disguised-as-mp4"),
    pytest.param("manifest.webm", DASH_MPD_BOM, id="dash-mpd-bom-disguised-as-webm"),
    pytest.param("CPL_synthetic.xml", IMF_CPL, id="imf-cpl"),
    pytest.param("cpl.mov", IMF_CPL, id="imf-cpl-disguised-as-mov"),
    pytest.param("playlist.mp4", HLS_PLAYLIST, id="hls-playlist-with-rist-url"),
]


@pytest.mark.req("TH-04", "NFR-26", "FR-03")
@pytest.mark.parametrize(("name", "content"), XML_AND_PLAYLISTS)
def test_xml_manifests_and_playlists_never_reach_ffmpeg(
    tmp_path: Path, recorder: Path, name: str, content: bytes
) -> None:
    path = tmp_path / name
    path.write_bytes(content)
    with pytest.raises(MediaRejectedError) as probe_err:
        probe_video(path, "video/mp4")
    assert probe_err.value.reason_code == "unsupported_video_format"
    with pytest.raises(MediaRejectedError) as frames_err:
        extract_keyframes(path, tmp_path / "frames")
    assert frames_err.value.reason_code == "unsupported_video_format"
    with pytest.raises(MediaRejectedError):
        ffmpeg_input_format(path)
    assert _calls(recorder) == []
    assert not list((tmp_path / "frames").glob("*")) if (tmp_path / "frames").exists() else True


@pytest.mark.req("TH-04", "NFR-26", "FR-03")
@pytest.mark.parametrize(
    "source", [RIST_URL, "rist://203.0.113.5:1968?secret=synthetic", "concat:a.mp4|b.mp4", "file:../a.mp4"]
)
def test_url_and_protocol_inputs_are_rejected_before_ffmpeg(tmp_path: Path, recorder: Path, source: str) -> None:
    with pytest.raises(MediaRejectedError) as probe_err:
        probe_video(Path(source), "video/mp4")
    assert probe_err.value.reason_code == "url_input_not_allowed"
    with pytest.raises(MediaRejectedError) as frames_err:
        extract_keyframes(Path(source), tmp_path / "frames")
    assert frames_err.value.reason_code == "url_input_not_allowed"
    assert _calls(recorder) == []


@pytest.mark.req("TH-04", "NFR-26", "FR-03")
def test_uploaded_dash_and_imf_manifests_are_rejected_without_running_ffprobe(tmp_path: Path, recorder: Path) -> None:
    for name, content, declared in (
        ("manifest.mpd", DASH_MPD, None),
        ("manifest.mpd", DASH_MPD, "application/dash+xml"),
        ("manifest.mp4", DASH_MPD, "video/mp4"),
        ("cpl.xml", IMF_CPL, None),
        ("cpl.mp4", IMF_CPL, "video/mp4"),
    ):
        path = tmp_path / name
        path.write_bytes(content)
        report = validate_upload(path, declared_media_type=declared, role=ArtifactRole.VIDEO, limits=UploadLimits())
        assert report.ok is False and report.rejection_class == "unsupported_media", (name, declared, report)
    assert _calls(recorder) == []


@pytest.mark.req("TH-04", "NFR-26", "FR-08")
@pytest.mark.parametrize(
    ("name", "builder", "media_type", "demuxer"),
    [
        ("clip.mp4", "mp4", "video/mp4", "mov"),
        ("clip.mov", "mp4", "video/quicktime", "mov"),
        ("clip.webm", "webm", "video/webm", "matroska"),
        ("clip.avi", "avi", "video/x-msvideo", "avi"),
    ],
)
def test_synthetic_media_still_runs_with_the_restrictive_input_policy(
    tmp_path: Path, recorder: Path, synth: SimpleNamespace, name: str, builder: str, media_type: str, demuxer: str
) -> None:
    path = synth.write(tmp_path, name, getattr(synth, builder)())
    assert ffmpeg_input_format(path) == demuxer
    meta = probe_video(path, media_type)
    assert meta["source"] == "ffprobe" and meta["width"] == 320
    result = extract_keyframes(path, tmp_path / "frames", duration_s=4)
    assert result.status == "OK" and len(result.frames) == 1
    calls = _calls(recorder)
    assert len(calls) == 2
    for args in calls:
        inputs = [i for i, arg in enumerate(args) if arg.startswith("file:")]
        assert len(inputs) == 1  # exactly one input, always through the file protocol
        before = args[: inputs[0]]
        assert before[before.index("-protocol_whitelist") + 1] == FFMPEG_PROTOCOL_WHITELIST == "file"
        assert before[before.index("-format_whitelist") + 1] == FFMPEG_FORMAT_WHITELIST == "mov,matroska,avi"
        assert before[before.index("-f") + 1] == demuxer
    assert calls[0][-1].startswith("file:")  # ffprobe: the input is the last argument
    assert calls[1][calls[1].index("-i") + 1].startswith("file:")  # ffmpeg: the input follows -i


@pytest.mark.req("TH-04", "NFR-26")
def test_format_whitelist_excludes_xml_and_network_demuxers() -> None:
    allowed = set(FFMPEG_FORMAT_WHITELIST.split(","))
    assert allowed == {"mov", "matroska", "avi"}
    assert not allowed & {"dash", "imf", "hls", "rtsp", "sdp", "concat", "image2", "lavfi", "rist", "srt"}
    assert FFMPEG_PROTOCOL_WHITELIST.split(",") == ["file"]
