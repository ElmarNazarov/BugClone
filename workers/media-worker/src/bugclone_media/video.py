# SPDX-License-Identifier: Apache-2.0
"""Video metadata and keyframe sampling (Master §8.2 step 5, NFR-08).

Container headers of MP4/QuickTime, WebM/Matroska and AVI are parsed in pure Python (bounded reads,
no decoding) so duration limits work without FFmpeg. ``ffprobe`` refines metadata when present.
Keyframe extraction needs ``ffmpeg`` (native or in the media tools container, see
:mod:`bugclone_media.tools`); without it the result is an honest ``BLOCKED``.
"""

from __future__ import annotations

import json
import math
import os
import re
import struct
from pathlib import Path
from typing import Any, BinaryIO

from PIL import Image

from bugclone_domain.models.policy import UploadLimits
from bugclone_media.errors import MediaRejectedError
from bugclone_media.models import Keyframe, KeyframeResult
from bugclone_media.tools import REMEDIATION, ToolTimeoutError, describe_mode, run_tool, tool_info

MAX_HEADER_BYTES = 64 * 1024 * 1024
FFPROBE_TIMEOUT_S = 30
MAX_FRAME_WIDTH = 1920
SCENE_THRESHOLD = 0.3
#: Bounded decoder/encoder/filter threads (fits the container PID and CPU limits, TH-09).
FFMPEG_THREADS = 2
_SHOWINFO_TIME = re.compile(r"pts_time:\s*([0-9.]+)")


# --------------------------------------------------------------------------- MP4 / QuickTime


def _read_box_header(fh: BinaryIO, file_size: int) -> tuple[str, int, int] | None:
    start = fh.tell()
    header = fh.read(8)
    if len(header) < 8:
        return None
    size, kind = struct.unpack(">I4s", header)
    header_len = 8
    if size == 1:
        large = fh.read(8)
        if len(large) < 8:
            return None
        size = struct.unpack(">Q", large)[0]
        header_len = 16
    elif size == 0:
        size = file_size - start
    if size < header_len:
        raise MediaRejectedError("corrupt_video", "MP4 box has an invalid size")
    return kind.decode("latin-1"), size, header_len


def _children(data: bytes) -> list[tuple[str, bytes]]:
    out: list[tuple[str, bytes]] = []
    pos = 0
    while pos + 8 <= len(data):
        size, kind = struct.unpack(">I4s", data[pos : pos + 8])
        header = 8
        if size == 1 and pos + 16 <= len(data):
            size = struct.unpack(">Q", data[pos + 8 : pos + 16])[0]
            header = 16
        elif size == 0:
            size = len(data) - pos
        if size < header or pos + size > len(data):
            break
        out.append((kind.decode("latin-1"), data[pos + header : pos + size]))
        pos += size
    return out


def _parse_mvhd(body: bytes) -> tuple[int, int] | None:
    if len(body) < 20:
        return None
    version = body[0]
    if version == 1 and len(body) >= 32:
        timescale = struct.unpack(">I", body[20:24])[0]
        duration = struct.unpack(">Q", body[24:32])[0]
    else:
        timescale = struct.unpack(">I", body[12:16])[0]
        duration = struct.unpack(">I", body[16:20])[0]
    return timescale, duration


def _parse_tkhd(body: bytes) -> tuple[float, float] | None:
    if len(body) < 84:
        return None
    width, height = struct.unpack(">II", body[-8:])
    return width / 65536.0, height / 65536.0


def probe_mp4(path: Path) -> dict[str, Any]:
    file_size = path.stat().st_size
    meta: dict[str, Any] = {"container": "mp4", "truncated": False}
    moov: bytes | None = None
    fragmented = False
    with path.open("rb") as fh:
        while fh.tell() < file_size:
            start = fh.tell()
            header = _read_box_header(fh, file_size)
            if header is None:
                meta["truncated"] = True
                break
            kind, size, header_len = header
            if start + size > file_size:
                meta["truncated"] = True
            if kind == "moov":
                if size > MAX_HEADER_BYTES:
                    raise MediaRejectedError("video_header_too_large", "MP4 metadata box exceeds 64 MiB")
                moov = fh.read(size - header_len)
                if len(moov) < size - header_len:
                    meta["truncated"] = True
            elif kind == "moof":
                fragmented = True
            fh.seek(start + size)
    if moov is None:
        if fragmented:
            meta.update(duration_s=None, fragmented=True)
            return meta
        raise MediaRejectedError("corrupt_video", "MP4/QuickTime file has no movie header (moov box)")
    meta["fragmented"] = fragmented
    duration_s: float | None = None
    width = height = None
    for kind, body in _children(moov):
        if kind == "mvhd":
            parsed = _parse_mvhd(body)
            if parsed and parsed[0] > 0 and parsed[1] not in (0, 0xFFFFFFFF, 0xFFFFFFFFFFFFFFFF):
                duration_s = parsed[1] / parsed[0]
        elif kind == "mvex":
            for sub, sub_body in _children(body):
                if sub == "mehd" and duration_s is None and len(sub_body) >= 8:
                    meta["fragment_duration_units"] = struct.unpack(">I", sub_body[4:8])[0]
        elif kind == "trak":
            for sub, sub_body in _children(body):
                if sub == "tkhd":
                    dims = _parse_tkhd(sub_body)
                    if dims and dims[0] > 0 and dims[1] > 0 and width is None:
                        width, height = int(dims[0]), int(dims[1])
    meta.update(duration_s=duration_s, width=width, height=height)
    return meta


# --------------------------------------------------------------------------- EBML (WebM / Matroska)

_EBML_ID = 0x1A45DFA3
_SEGMENT = 0x18538067
_INFO = 0x1549A966
_TIMECODE_SCALE = 0x2AD7B1
_DURATION = 0x4489
_TRACKS = 0x1654AE6B
_TRACK_ENTRY = 0xAE
_VIDEO = 0xE0
_PIXEL_WIDTH = 0xB0
_PIXEL_HEIGHT = 0xBA
_CLUSTER = 0x1F43B675
_DOCTYPE = 0x4282


def _vint(fh: BinaryIO, *, keep_marker: bool) -> tuple[int, int, bool] | None:
    first = fh.read(1)
    if not first:
        return None
    byte = first[0]
    if byte == 0:
        raise MediaRejectedError("corrupt_video", "invalid EBML variable-length integer")
    length = 8 - byte.bit_length() + 1
    rest = fh.read(length - 1)
    if len(rest) < length - 1:
        return None
    value = byte if keep_marker else byte & ((1 << (8 - length)) - 1)
    for b in rest:
        value = (value << 8) | b
    unknown = not keep_marker and value == (1 << (7 * length)) - 1
    return value, length, unknown


def _ebml_elements(fh: BinaryIO, end: int) -> Any:
    while fh.tell() < end:
        ident = _vint(fh, keep_marker=True)
        if ident is None:
            return
        size = _vint(fh, keep_marker=False)
        if size is None:
            return
        data_start = fh.tell()
        yield ident[0], size[0], size[2], data_start


def _read_uint(data: bytes) -> int:
    return int.from_bytes(data, "big") if data else 0


def _read_float(data: bytes) -> float | None:
    if len(data) == 4:
        return struct.unpack(">f", data)[0]
    if len(data) == 8:
        return struct.unpack(">d", data)[0]
    return None


def probe_ebml(path: Path) -> dict[str, Any]:
    file_size = path.stat().st_size
    meta: dict[str, Any] = {
        "container": "matroska",
        "truncated": False,
        "duration_s": None,
        "width": None,
        "height": None,
    }
    scale = 1_000_000
    duration_ticks: float | None = None
    with path.open("rb") as fh:
        for ident, size, unknown, start in _ebml_elements(fh, file_size):
            end = file_size if unknown else start + size
            if end > file_size:
                meta["truncated"] = True
                end = file_size
            if ident == _EBML_ID:
                for sub, sub_size, _, sub_start in _ebml_elements(fh, end):
                    if sub == _DOCTYPE and sub_size <= 64:
                        doctype = fh.read(sub_size).decode("ascii", "replace").rstrip("\x00")
                        meta["container"] = "webm" if doctype == "webm" else "matroska"
                    fh.seek(sub_start + sub_size)
            elif ident == _SEGMENT:
                for sub, sub_size, sub_unknown, sub_start in _ebml_elements(fh, end):
                    if sub == _CLUSTER:
                        break
                    if sub_unknown:
                        break
                    sub_end = min(sub_start + sub_size, file_size)
                    if sub_start + sub_size > file_size:
                        meta["truncated"] = True
                    if sub == _INFO and sub_size <= MAX_HEADER_BYTES:
                        for leaf, leaf_size, _, leaf_start in _ebml_elements(fh, sub_end):
                            if leaf_size <= 8 and leaf in (_TIMECODE_SCALE, _DURATION):
                                data = fh.read(leaf_size)
                                if leaf == _TIMECODE_SCALE:
                                    scale = _read_uint(data) or scale
                                else:
                                    duration_ticks = _read_float(data)
                            fh.seek(leaf_start + leaf_size)
                    elif sub == _TRACKS and sub_size <= MAX_HEADER_BYTES:
                        _ebml_tracks(fh, sub_end, meta)
                    fh.seek(sub_end)
                break
            fh.seek(end)
    if duration_ticks is not None and math.isfinite(duration_ticks) and duration_ticks > 0:
        meta["duration_s"] = duration_ticks * scale / 1e9
    return meta


def _ebml_tracks(fh: BinaryIO, end: int, meta: dict[str, Any]) -> None:
    for entry, entry_size, _, entry_start in _ebml_elements(fh, end):
        entry_end = min(entry_start + entry_size, end)
        if entry == _TRACK_ENTRY:
            for sub, sub_size, _, sub_start in _ebml_elements(fh, entry_end):
                if sub == _VIDEO:
                    for leaf, leaf_size, _, leaf_start in _ebml_elements(fh, min(sub_start + sub_size, entry_end)):
                        if leaf in (_PIXEL_WIDTH, _PIXEL_HEIGHT) and leaf_size <= 8:
                            key = "width" if leaf == _PIXEL_WIDTH else "height"
                            value = _read_uint(fh.read(leaf_size))
                            if meta.get(key) is None:
                                meta[key] = value
                        fh.seek(leaf_start + leaf_size)
                fh.seek(min(sub_start + sub_size, entry_end))
        fh.seek(entry_end)


# --------------------------------------------------------------------------- AVI


def probe_avi(path: Path) -> dict[str, Any]:
    with path.open("rb") as fh:
        head = fh.read(4096)
    meta: dict[str, Any] = {"container": "avi", "truncated": False, "duration_s": None, "width": None, "height": None}
    pos = head.find(b"avih")
    if pos < 0 or len(head) < pos + 8 + 40:
        raise MediaRejectedError("corrupt_video", "AVI file has no main header (avih)")
    body = head[pos + 8 : pos + 8 + 40]
    usec_per_frame, _, _, _, total_frames = struct.unpack("<5I", body[:20])
    width, height = struct.unpack("<II", body[32:40])
    if usec_per_frame and total_frames:
        meta["duration_s"] = usec_per_frame * total_frames / 1e6
    meta.update(width=width or None, height=height or None)
    riff_size = struct.unpack("<I", head[4:8])[0] if len(head) >= 8 else 0
    meta["truncated"] = riff_size + 8 > path.stat().st_size
    return meta


# --------------------------------------------------------------------------- public API


#: Explicit ``file:`` input so a crafted name can never select another FFmpeg protocol (TH-04). ``{in}`` is
#: replaced by :func:`bugclone_media.tools.run_tool` with the resolved host path or the container path.
_FILE_INPUT = "file:{in}"
#: The only protocol FFmpeg/ffprobe may open (NFR-26, TH-04): never network protocols such as ``rist://``
#: (librist, mbedtls), ``srt://`` or ``http(s)://``, and never nested protocols such as ``concat:``.
FFMPEG_PROTOCOL_WHITELIST = "file"
#: The only demuxers the product needs: ``mov`` (MP4/QuickTime), ``matroska`` (Matroska/WebM) and ``avi``.
#: XML-based demuxers (DASH, IMF: libxml2), playlists (HLS, concat), image sequences and device or network
#: demuxers are refused by FFmpeg itself, on top of the explicit ``-f`` chosen by :func:`ffmpeg_input_format`.
FFMPEG_FORMAT_WHITELIST = "mov,matroska,avi"
#: A URL or protocol prefix (``rist:``, ``concat:``, ``file:``); two or more letters, so Windows drives pass.
_URL_LIKE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]+:")
_MP4_TOP_BOXES = frozenset({b"ftyp", b"moov", b"mdat", b"free", b"skip", b"wide", b"pnot", b"moof", b"styp", b"uuid"})


def ffmpeg_input_format(path: Path | str) -> str:
    """The FFmpeg demuxer (``mov``, ``matroska`` or ``avi``) for a local video file, decided from its bytes.

    Raises :class:`MediaRejectedError` before anything reaches FFmpeg: ``url_input_not_allowed`` for URL or
    protocol inputs (``rist://``, ``concat:``), ``unreadable`` when the input is not a regular local file and
    ``unsupported_video_format`` for everything else, notably DASH manifests, IMF CPLs and HLS playlists."""
    raw = os.fspath(path)
    if _URL_LIKE.match(raw):
        raise MediaRejectedError(
            "url_input_not_allowed", "only local files are passed to FFmpeg; URL and protocol inputs are refused"
        )
    local = Path(raw)
    if local.is_symlink() or not local.is_file():
        raise MediaRejectedError("unreadable", "video input is not a regular local file")
    with local.open("rb") as fh:
        head = fh.read(16)
    if head[4:8] in _MP4_TOP_BOXES:
        return "mov"
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return "matroska"
    if head[:4] == b"RIFF" and head[8:12] == b"AVI ":
        return "avi"
    raise MediaRejectedError(
        "unsupported_video_format",
        "content is not an MP4/QuickTime, Matroska/WebM or AVI container; manifests, playlists and XML formats "
        "are not decoded",
    )


def _input_policy(demuxer: str) -> list[str]:
    """Input options placed before the input of every FFmpeg/ffprobe call (NFR-26, TH-04)."""
    return [
        "-protocol_whitelist", FFMPEG_PROTOCOL_WHITELIST,
        "-format_whitelist", FFMPEG_FORMAT_WHITELIST,
        "-f", demuxer,
    ]  # fmt: skip


def _ffprobe(path: Path, demuxer: str) -> dict[str, Any] | None:
    info = tool_info("ffprobe")
    if not info.available or info.argv is None:
        return None
    args = [
        "-v", "error", *_input_policy(demuxer),
        "-print_format", "json", "-show_format", "-show_streams", _FILE_INPUT,
    ]  # fmt: skip
    try:
        proc = run_tool(info, args, input_path=Path(path), timeout_s=FFPROBE_TIMEOUT_S)
    except ToolTimeoutError as exc:
        raise MediaRejectedError("decoder_timeout", f"ffprobe exceeded {FFPROBE_TIMEOUT_S}s") from exc
    if proc.returncode != 0:
        raise MediaRejectedError("corrupt_video", "ffprobe could not read the container")
    try:
        data = json.loads(proc.stdout.decode("utf-8", "replace") or "{}")
    except ValueError:
        return None
    meta: dict[str, Any] = {"source": "ffprobe", "ffprobe_version": info.version}
    fmt = data.get("format") or {}
    try:
        meta["duration_s"] = float(fmt["duration"])
    except (KeyError, TypeError, ValueError):
        meta["duration_s"] = None
    video_streams = [s for s in data.get("streams") or [] if s.get("codec_type") == "video"]
    if not video_streams:
        raise MediaRejectedError("no_video_stream", "container has no video stream")
    first = video_streams[0]
    meta.update(width=first.get("width"), height=first.get("height"), codec=first.get("codec_name"))
    return meta


def probe_video(path: Path, media_type: str) -> dict[str, Any]:
    """Container metadata: ``duration_s`` (``None`` when the container does not record it),
    ``width``, ``height``, ``truncated`` and ``source`` (``container-header`` or ``ffprobe``).

    The content must be an MP4/QuickTime, Matroska/WebM or AVI file (:func:`ffmpeg_input_format`)."""
    demuxer = ffmpeg_input_format(path)
    path = Path(path)
    if media_type in ("video/mp4", "video/quicktime"):
        meta = probe_mp4(path)
    elif media_type in ("video/webm", "video/x-matroska"):
        meta = probe_ebml(path)
    elif media_type == "video/x-msvideo":
        meta = probe_avi(path)
    else:
        raise MediaRejectedError("unsupported_video_format", f"{media_type} is not a supported video container")
    meta["source"] = "container-header"
    refined = _ffprobe(path, demuxer)
    if refined is not None:
        header_duration = meta.get("duration_s")
        meta.update({k: v for k, v in refined.items() if v is not None})
        if refined.get("duration_s") is None:
            meta["duration_s"] = header_duration
    return meta


def _blocked(reason: str, remediation: str | None = None) -> KeyframeResult:
    return KeyframeResult(status="BLOCKED", reason=reason, remediation=remediation or REMEDIATION["ffmpeg"])


def extract_keyframes(
    path: Path,
    out_dir: Path,
    *,
    limits: UploadLimits | None = None,
    duration_s: float | None = None,
    interval_s: float | None = None,
    timeout_s: float | None = None,
) -> KeyframeResult:
    """Sample frames at scene changes plus a bounded interval, at most ``limits.max_video_frames``
    and only within the first ``limits.max_video_seconds`` (``truncated`` flags anything cut)."""
    limits = limits or UploadLimits()
    demuxer = ffmpeg_input_format(path)  # typed rejection before FFmpeg is even looked up
    info = tool_info("ffmpeg")
    if not info.available or info.argv is None:
        return _blocked("ffmpeg is not installed on this host; keyframes were not extracted")
    max_frames = max(1, limits.max_video_frames)
    window = float(limits.max_video_seconds)
    span = min(duration_s, window) if duration_s else window
    interval = interval_s or max(1.0, span / max_frames)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stale = sorted(out_dir.glob("frame_*.png"))
    if stale:
        raise ValueError("out_dir already contains frame_*.png files; use an empty directory")
    select = f"gt(scene\\,{SCENE_THRESHOLD})+isnan(prev_selected_t)+gte(t-prev_selected_t\\,{interval:.3f})"
    vf = f"select='{select}',scale='min({MAX_FRAME_WIDTH}\\,iw)':-2,showinfo"
    args = [
        "-hide_banner", "-nostdin", "-loglevel", "info",
        *_input_policy(demuxer), "-threads", str(FFMPEG_THREADS), "-t", f"{window:.3f}", "-i", _FILE_INPUT,
        "-vf", vf, "-fps_mode", "vfr", "-frames:v", str(max_frames), "-an", "-sn", "-dn",
        "-threads", str(FFMPEG_THREADS), "-filter_threads", str(FFMPEG_THREADS),
        "{out}/frame_%04d.png",
    ]  # fmt: skip
    budget = timeout_s or min(600.0, max(60.0, span * 2))
    mode = describe_mode(info)
    try:
        proc = run_tool(info, args, input_path=Path(path), output_dir=out_dir, timeout_s=budget)
    except ToolTimeoutError:
        return KeyframeResult(
            status="TIMEOUT", reason=f"ffmpeg exceeded {budget:.0f}s", tool_version=info.version, tool_mode=mode
        )
    if proc.returncode != 0:
        return KeyframeResult(
            status="FAILED",
            reason=f"ffmpeg exited with code {proc.returncode}",
            tool_version=info.version,
            tool_mode=mode,
        )
    times = [float(m.group(1)) for m in _SHOWINFO_TIME.finditer(proc.stderr.decode("utf-8", "replace"))]
    files = sorted(out_dir.glob("frame_*.png"))
    frames = []
    for index, file in enumerate(files):
        time_ms = round(times[index] * 1000) if index < len(times) else None
        width = height = None
        try:
            with Image.open(file, formats=["PNG"]) as frame_image:
                width, height = frame_image.size
        except (OSError, ValueError):
            width = height = None
        frames.append(Keyframe(index=index, time_ms=time_ms, path=str(file), width=width, height=height))
    truncated = bool(duration_s and duration_s > window) or len(frames) >= max_frames
    return KeyframeResult(status="OK", frames=frames, truncated=truncated, tool_version=info.version, tool_mode=mode)
