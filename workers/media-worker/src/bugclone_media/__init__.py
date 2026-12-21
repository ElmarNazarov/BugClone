# SPDX-License-Identifier: Apache-2.0
"""BugClone media worker: upload validation, safe archive extraction, image/PDF/video handling,
evidence parsers, deterministic observations and the FP-09 visual laboratory backend
(guide §6 ``bugclone_media``)."""

from bugclone_media.archive import ArchiveInventory, inspect_tar, inspect_zip, safe_extract_zip
from bugclone_media.dom import DomElement, parse_dom_snapshot, select_elements
from bugclone_media.errors import MediaRejectedError, UnsafeArchiveError
from bugclone_media.images import compare_images, inspect_image, mask_regions
from bugclone_media.models import Keyframe, KeyframeResult, OcrLine, OcrResult, ValidationReport, rejection_class
from bugclone_media.observations import extract_observations
from bugclone_media.ocr import ocr_image, parse_tesseract_tsv
from bugclone_media.parsers import (
    ParsedRecords,
    parse_har,
    parse_jaeger,
    parse_log,
    parse_otlp_json,
    parse_playwright_trace,
    parse_sentry_event,
)
from bugclone_media.pdf import extract_pdf_text, inspect_pdf
from bugclone_media.sniff import normalize_media_type, sniff_media_type
from bugclone_media.statements import Statement, extract_statements
from bugclone_media.tools import ToolInfo, ToolRun, ToolTimeoutError, run_tool, tool_availability, tool_info
from bugclone_media.validate import ROLE_MEDIA_TYPES, allowed_media_types, validate_upload, validate_upload_isolated
from bugclone_media.video import extract_keyframes, probe_video
from bugclone_media.visual import (
    EvidenceLink,
    GroundingQuery,
    GroundingResult,
    ManualCorrection,
    TimelineFrame,
    VisualDifference,
    VisualInput,
    VisualObservation,
    VisualTimeline,
    apply_corrections,
    build_visual_timeline,
    compare_frames,
    correlate_dom,
    ground,
    refresh_overlays,
    render_overlay,
    timeline_observations,
)

__all__ = [
    "ROLE_MEDIA_TYPES",
    "ArchiveInventory",
    "DomElement",
    "EvidenceLink",
    "GroundingQuery",
    "GroundingResult",
    "Keyframe",
    "KeyframeResult",
    "ManualCorrection",
    "MediaRejectedError",
    "OcrLine",
    "OcrResult",
    "ParsedRecords",
    "Statement",
    "TimelineFrame",
    "ToolInfo",
    "ToolRun",
    "ToolTimeoutError",
    "UnsafeArchiveError",
    "ValidationReport",
    "VisualDifference",
    "VisualInput",
    "VisualObservation",
    "VisualTimeline",
    "allowed_media_types",
    "apply_corrections",
    "build_visual_timeline",
    "compare_frames",
    "compare_images",
    "correlate_dom",
    "extract_keyframes",
    "extract_observations",
    "extract_pdf_text",
    "extract_statements",
    "ground",
    "inspect_image",
    "inspect_pdf",
    "inspect_tar",
    "inspect_zip",
    "mask_regions",
    "normalize_media_type",
    "ocr_image",
    "parse_dom_snapshot",
    "parse_har",
    "parse_jaeger",
    "parse_log",
    "parse_otlp_json",
    "parse_playwright_trace",
    "parse_sentry_event",
    "parse_tesseract_tsv",
    "probe_video",
    "refresh_overlays",
    "rejection_class",
    "render_overlay",
    "run_tool",
    "safe_extract_zip",
    "select_elements",
    "sniff_media_type",
    "timeline_observations",
    "tool_availability",
    "tool_info",
    "validate_upload",
    "validate_upload_isolated",
]
