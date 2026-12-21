# SPDX-License-Identifier: Apache-2.0
"""Image decoding with bomb limits, region masking and deterministic comparison (Master §8.2).

Pixel dimensions are checked from the header *before* any decode. Boxes are normalized
``(x0, y0, x1, y1)`` in ``[0..1]`` with ``x0 < x1`` and ``y0 < y1`` (same convention as
``Locator.bbox`` produced by this package).
"""

from __future__ import annotations

import math
import struct
import warnings
from collections import deque
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from PIL import Image, ImageChops, ImageDraw, ImageSequence, UnidentifiedImageError

from bugclone_domain.models.policy import UploadLimits
from bugclone_media.errors import MediaRejectedError

Box = tuple[float, float, float, float]

ALLOWED_FORMATS = frozenset({"PNG", "JPEG", "GIF", "WEBP", "BMP", "TIFF"})
MAX_ANIMATION_FRAMES = 1000
DIFF_GRID = 64
MAX_REGIONS = 50
_EXIF_GPS_TAG = 0x8825


def max_pixels(limits: UploadLimits | None) -> int:
    return int((limits or UploadLimits()).max_image_megapixels * 1_000_000)


@contextmanager
def open_image(path: Path, *, limits: UploadLimits | None = None) -> Iterator[Image.Image]:
    """Open lazily and enforce the megapixel limit before decoding (NFR-08, TH-06)."""
    limit = max_pixels(limits)
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        try:
            # Only the allowed decoders may parse the header: other Pillow plugins (EPS, PDF, MIC, FPX...)
            # never see untrusted bytes (NFR-26).
            image = Image.open(path, formats=sorted(ALLOWED_FORMATS))
        except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
            raise MediaRejectedError("image_too_large", "image dimensions exceed the decoder safety limit") from exc
        except UnidentifiedImageError as exc:
            raise MediaRejectedError("corrupt_image", "image header is not decodable") from exc
        except (OSError, ValueError, SyntaxError) as exc:
            raise MediaRejectedError("corrupt_image", f"image cannot be opened ({type(exc).__name__})") from exc
    try:
        width, height = image.size
        if width <= 0 or height <= 0:
            raise MediaRejectedError("corrupt_image", "image has zero width or height")
        if width * height > limit:
            raise MediaRejectedError(
                "image_too_large",
                f"image is {width}x{height} = {width * height / 1e6:.1f} MP; limit is {limit / 1e6:.0f} MP",
                metadata={"width": width, "height": height},
            )
        yield image
    finally:
        image.close()


_DECODE_ERRORS = (OSError, ValueError, SyntaxError, EOFError, IndexError, TypeError, ZeroDivisionError, struct.error)


def _load_fully(image: Image.Image) -> None:
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        try:
            image.load()
        except (Image.DecompressionBombWarning, Image.DecompressionBombError) as exc:
            raise MediaRejectedError("image_too_large", "image exceeds the decoder safety limit") from exc
        except _DECODE_ERRORS as exc:
            if "truncated" in str(exc).lower():
                raise MediaRejectedError("truncated_image", "image data is truncated") from exc
            raise MediaRejectedError("corrupt_image", f"image data cannot be decoded ({type(exc).__name__})") from exc


def inspect_image(path: Path, *, limits: UploadLimits | None = None) -> dict[str, Any]:
    """Validate structure and full decodability; return metadata (no pixel data)."""
    with open_image(path, limits=limits) as image:
        fmt = (image.format or "").upper()
        if fmt not in ALLOWED_FORMATS:
            raise MediaRejectedError("unsupported_image_format", f"image format {fmt or 'unknown'} is not supported")
        try:
            image.verify()  # must run directly after open (Pillow contract)
        except _DECODE_ERRORS as exc:
            if "truncated" in str(exc).lower():
                raise MediaRejectedError("truncated_image", "image data is truncated") from exc
            raise MediaRejectedError("corrupt_image", f"image structure check failed ({type(exc).__name__})") from exc
    with open_image(path, limits=limits) as image:
        width, height = image.size
        try:
            n_frames = int(getattr(image, "n_frames", 1) or 1)
            exif = image.getexif()
        except _DECODE_ERRORS as exc:
            raise MediaRejectedError("corrupt_image", f"image metadata cannot be read ({type(exc).__name__})") from exc
        if n_frames > MAX_ANIMATION_FRAMES:
            raise MediaRejectedError(
                "too_many_frames", f"animated image has {n_frames} frames (limit {MAX_ANIMATION_FRAMES})"
            )
        metadata: dict[str, Any] = {
            "format": fmt,
            "width": width,
            "height": height,
            "megapixels": round(width * height / 1e6, 3),
            "mode": image.mode,
            "animated": n_frames > 1,
            "n_frames": n_frames,
            "has_exif": bool(exif),
            "exif_gps": _EXIF_GPS_TAG in exif,
        }
        image.seek(0)
        _load_fully(image)
    return metadata


def _pixel_box(box: Sequence[float], width: int, height: int) -> tuple[int, int, int, int]:
    if len(box) != 4:
        raise ValueError("a box needs four coordinates (x0, y0, x1, y1)")
    x0, y0, x1, y1 = (float(v) for v in box)
    if not all(0.0 <= v <= 1.0 for v in (x0, y0, x1, y1)) or not all(math.isfinite(v) for v in (x0, y0, x1, y1)):
        raise ValueError("box coordinates must be normalized to [0..1]")
    if x0 >= x1 or y0 >= y1:
        raise ValueError("box must satisfy x0 < x1 and y0 < y1")
    return (
        math.floor(x0 * width),
        math.floor(y0 * height),
        max(math.ceil(x1 * width), math.floor(x0 * width) + 1),
        max(math.ceil(y1 * height), math.floor(y0 * height) + 1),
    )


def _fill(image: Image.Image, boxes: Sequence[Sequence[float]], color: Any) -> Image.Image:
    draw = ImageDraw.Draw(image)
    for box in boxes:
        x0, y0, x1, y1 = _pixel_box(box, *image.size)
        draw.rectangle((x0, y0, x1 - 1, y1 - 1), fill=color)
    return image


def _opaque_black(mode: str) -> Any:
    if mode in ("RGBA", "LA"):
        return (0, 0, 0, 255) if mode == "RGBA" else (0, 255)
    if mode in ("RGB",):
        return (0, 0, 0)
    return 0


def mask_regions(
    image: Path, boxes: list[tuple[float, float, float, float]], out: Path, *, limits: UploadLimits | None = None
) -> Path:
    """Irreversibly paint ``boxes`` opaque black and write ``out`` without EXIF/text metadata.

    Every frame of an animation is masked. The output format follows ``out``'s suffix
    (PNG when unknown). Returns ``out``.
    """
    boxes = list(boxes)
    for box in boxes:
        _pixel_box(box, 2, 2)  # validate before decoding
    out = Path(out)
    with open_image(Path(image), limits=limits) as source:
        _load_fully(source)
        frames: list[Image.Image] = []
        durations: list[int] = []
        for frame in ImageSequence.Iterator(source):
            copy = frame.copy()
            if copy.mode not in ("RGB", "RGBA", "L", "LA"):
                copy = copy.convert("RGBA" if "transparency" in copy.info or copy.mode in ("P", "PA") else "RGB")
            frames.append(_fill(copy, boxes, _opaque_black(copy.mode)))
            durations.append(int(frame.info.get("duration", 100) or 100))
    fmt = Image.registered_extensions().get(out.suffix.lower(), "PNG")
    if fmt == "JPEG":
        frames = [f.convert("RGB") for f in frames]
    out.parent.mkdir(parents=True, exist_ok=True)
    if len(frames) > 1 and fmt in ("PNG", "GIF", "WEBP"):
        frames[0].save(out, format=fmt, save_all=True, append_images=frames[1:], duration=durations, loop=0)
    else:
        frames[0].save(out, format=fmt)
    return out


def _grid_regions(diff_mask: Image.Image) -> list[Box]:
    width, height = diff_mask.size
    cols, rows = min(DIFF_GRID, width), min(DIFF_GRID, height)
    cell_w, cell_h = width / cols, height / rows
    hot: set[tuple[int, int]] = set()
    for row in range(rows):
        for col in range(cols):
            box = (
                int(col * cell_w),
                int(row * cell_h),
                max(int((col + 1) * cell_w), int(col * cell_w) + 1),
                max(int((row + 1) * cell_h), int(row * cell_h) + 1),
            )
            if diff_mask.crop(box).getbbox() is not None:
                hot.add((col, row))
    regions: list[Box] = []
    seen: set[tuple[int, int]] = set()
    for start in sorted(hot, key=lambda c: (c[1], c[0])):
        if start in seen:
            continue
        queue = deque([start])
        seen.add(start)
        min_c = max_c = start[0]
        min_r = max_r = start[1]
        while queue:
            col, row = queue.popleft()
            min_c, max_c, min_r, max_r = min(min_c, col), max(max_c, col), min(min_r, row), max(max_r, row)
            for dc, dr in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (-1, -1), (1, -1), (-1, 1)):
                nxt = (col + dc, row + dr)
                if nxt in hot and nxt not in seen:
                    seen.add(nxt)
                    queue.append(nxt)
        regions.append(
            (
                round(min_c * cell_w / width, 6),
                round(min_r * cell_h / height, 6),
                round(min(1.0, (max_c + 1) * cell_w / width), 6),
                round(min(1.0, (max_r + 1) * cell_h / height), 6),
            )
        )
    regions.sort(key=lambda b: (b[2] - b[0]) * (b[3] - b[1]), reverse=True)
    return regions[:MAX_REGIONS]


def compare_images(
    expected: Path,
    actual: Path,
    *,
    mask: Sequence[tuple[float, float, float, float]] = (),
    out_diff: Path | None = None,
    threshold: int = 0,
    limits: UploadLimits | None = None,
) -> dict[str, Any]:
    """Deterministic pixel comparison at identical dimensions (Master §8.2 step 4).

    Images of different size are *not* resized: the result is ``comparable=False`` with both sizes.
    ``threshold`` is the per-channel tolerance (0..255). Masked boxes are excluded on both sides.
    Besides the global ratio the result lists the differing regions (normalized boxes) so a
    comparison is never reduced to a single score.
    """
    if not 0 <= threshold <= 255:
        raise ValueError("threshold must be within 0..255")
    with open_image(Path(expected), limits=limits) as exp_img, open_image(Path(actual), limits=limits) as act_img:
        _load_fully(exp_img)
        _load_fully(act_img)
        result: dict[str, Any] = {
            "expected_size": list(exp_img.size),
            "actual_size": list(act_img.size),
            "expected_mode": exp_img.mode,
            "actual_mode": act_img.mode,
            "threshold": threshold,
            "masked_boxes": [list(b) for b in mask],
        }
        if exp_img.size != act_img.size:
            result.update(comparable=False, identical=False, reason="size_mismatch", diff_path=None)
            return result
        exp_rgba = exp_img.convert("RGBA")
        act_rgba = act_img.convert("RGBA")
    width, height = exp_rgba.size
    mask_layer = Image.new("L", (width, height), 0)
    _fill(mask_layer, mask, 255)
    masked_pixels = sum(mask_layer.histogram()[255:])

    diff = ImageChops.difference(exp_rgba, act_rgba)
    channel_max = ImageChops.lighter(
        ImageChops.lighter(diff.getchannel(0), diff.getchannel(1)),
        ImageChops.lighter(diff.getchannel(2), diff.getchannel(3)),
    )
    channel_max = ImageChops.subtract(channel_max, mask_layer)
    max_delta = channel_max.getextrema()[1]
    diff_mask = channel_max.point(lambda v: 255 if v > threshold else 0)
    differing = diff_mask.histogram()[255]
    compared = width * height - masked_pixels
    bbox = diff_mask.getbbox()
    result.update(
        comparable=True,
        identical=differing == 0,
        width=width,
        height=height,
        compared_pixels=compared,
        masked_pixels=masked_pixels,
        differing_pixels=differing,
        diff_ratio=round(differing / compared, 8) if compared else 0.0,
        max_channel_delta=int(max_delta),
        bbox=None
        if bbox is None
        else [
            round(bbox[0] / width, 6),
            round(bbox[1] / height, 6),
            round(bbox[2] / width, 6),
            round(bbox[3] / height, 6),
        ],
        regions=[list(r) for r in _grid_regions(diff_mask)] if differing else [],
        diff_path=None,
    )
    if out_diff is not None:
        out_diff = Path(out_diff)
        out_diff.parent.mkdir(parents=True, exist_ok=True)
        base = Image.blend(act_rgba.convert("RGB"), Image.new("RGB", (width, height), (255, 255, 255)), 0.6)
        base.paste((255, 0, 0), mask=diff_mask)
        base.paste((128, 128, 128), mask=mask_layer)
        base.save(out_diff, format="PNG")
        result["diff_path"] = str(out_diff)
    return result
