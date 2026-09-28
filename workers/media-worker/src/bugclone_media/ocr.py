"""OCR through the Tesseract CLI (Master §8.2 step 3). Honest ``BLOCKED`` when it is not installed.

Recognized text is sanitized with ``bugclone_privacy`` before it is returned; raw OCR text never
leaves this module. Boxes are normalized ``(x0, y0, x1, y1)``.
"""

from __future__ import annotations

import csv
import io
import re
import subprocess
from collections.abc import Iterable
from pathlib import Path

from bugclone_domain.models.policy import UploadLimits
from bugclone_media.errors import MediaRejectedError
from bugclone_media.images import open_image
from bugclone_media.models import OcrLine, OcrResult
from bugclone_media.tools import REMEDIATION, tool_info
from bugclone_privacy import redact_text

DEFAULT_TIMEOUT_S = 60
_LANGUAGE = re.compile(r"^[a-z]{3}(?:_[a-z]{3,8})?(?:\+[a-z]{3}(?:_[a-z]{3,8})?){0,4}$")


def parse_tesseract_tsv(
    tsv: str,
    width: int,
    height: int,
    *,
    min_confidence: float = 0.0,
    canaries: Iterable[str] = (),
    sensitive_values: Iterable[str] = (),
) -> list[OcrLine]:
    """Group Tesseract TSV word rows into sanitized lines with normalized boxes."""
    if width <= 0 or height <= 0:
        raise ValueError("image dimensions must be positive")
    canaries = tuple(canaries)
    sensitive_values = tuple(sensitive_values)
    lines: dict[tuple[str, str, str, str], dict[str, list]] = {}
    reader = csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE)
    for row in reader:
        try:
            if int(row.get("level") or 0) != 5:
                continue
            conf = float(row.get("conf") or -1)
            left, top = int(row["left"]), int(row["top"])
            w, h = int(row["width"]), int(row["height"])
        except (KeyError, TypeError, ValueError):
            continue
        text = (row.get("text") or "").strip()
        if not text or conf < 0:
            continue
        key = (row.get("page_num", "1"), row.get("block_num", "0"), row.get("par_num", "0"), row.get("line_num", "0"))
        group = lines.setdefault(key, {"words": [], "conf": [], "boxes": []})
        group["words"].append(text)
        group["conf"].append(conf)
        group["boxes"].append((left, top, left + w, top + h))
    result: list[OcrLine] = []
    for group in lines.values():
        confidence = sum(group["conf"]) / len(group["conf"]) / 100.0
        if confidence < min_confidence:
            continue
        x0 = min(b[0] for b in group["boxes"])
        y0 = min(b[1] for b in group["boxes"])
        x1 = max(b[2] for b in group["boxes"])
        y1 = max(b[3] for b in group["boxes"])
        bbox = (
            round(max(0.0, min(1.0, x0 / width)), 6),
            round(max(0.0, min(1.0, y0 / height)), 6),
            round(max(0.0, min(1.0, x1 / width)), 6),
            round(max(0.0, min(1.0, y1 / height)), 6),
        )
        text = redact_text(" ".join(group["words"]), canaries=canaries, sensitive_values=sensitive_values)
        result.append(
            OcrLine(text_sanitized=text[:4000], confidence=round(confidence, 4), bbox=bbox, words=len(group["words"]))
        )
    result.sort(key=lambda line: (line.bbox[1], line.bbox[0]))
    return result


def ocr_image(
    path: Path,
    *,
    language: str = "eng",
    limits: UploadLimits | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    min_confidence: float = 0.0,
    canaries: Iterable[str] = (),
    sensitive_values: Iterable[str] = (),
) -> OcrResult:
    """Run Tesseract on an already validated image; ``BLOCKED`` when Tesseract is unavailable."""
    if not _LANGUAGE.match(language):
        raise ValueError("language must be Tesseract language codes such as 'eng' or 'eng+deu'")
    info = tool_info("tesseract")
    if not info.available or info.argv is None:
        return OcrResult(
            status="BLOCKED",
            reason="tesseract is not installed on this host; OCR was not performed",
            remediation=REMEDIATION["tesseract"],
            language=language,
        )
    path = Path(path).resolve()
    try:
        with open_image(path, limits=limits) as image:
            width, height = image.size
    except MediaRejectedError as exc:
        return OcrResult(status="FAILED", reason=str(exc), language=language, tool_version=info.version)
    argv = [*info.argv, str(path), "stdout", "-l", language, "--psm", "3", "tsv"]
    try:
        proc = subprocess.run(argv, capture_output=True, timeout=timeout_s, check=False)
    except subprocess.TimeoutExpired:
        return OcrResult(
            status="TIMEOUT",
            reason=f"tesseract exceeded {timeout_s:.0f}s",
            language=language,
            tool_version=info.version,
        )
    if proc.returncode != 0:
        return OcrResult(
            status="FAILED",
            reason=f"tesseract exited with code {proc.returncode}",
            remediation="check that the language data is installed (`tesseract --list-langs`)",
            language=language,
            tool_version=info.version,
        )
    lines = parse_tesseract_tsv(
        proc.stdout.decode("utf-8", "replace"),
        width,
        height,
        min_confidence=min_confidence,
        canaries=canaries,
        sensitive_values=sensitive_values,
    )
    return OcrResult(status="OK", lines=lines, language=language, tool_version=info.version)
