"""BugClone media worker: upload validation, safe archive extraction, image/PDF/video handling,
evidence parsers and deterministic observations (guide §6 ``bugclone_media``)."""

from bugclone_media.archive import ArchiveInventory, inspect_tar, inspect_zip, safe_extract_zip
from bugclone_media.errors import MediaRejectedError, UnsafeArchiveError
from bugclone_media.images import compare_images, inspect_image, mask_regions
from bugclone_media.models import Keyframe, KeyframeResult, OcrLine, OcrResult, ValidationReport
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

__all__ = [
    "ROLE_MEDIA_TYPES",
    "ArchiveInventory",
    "Keyframe",
    "KeyframeResult",
    "MediaRejectedError",
    "OcrLine",
    "OcrResult",
    "ParsedRecords",
    "Statement",
    "ToolInfo",
    "ToolRun",
    "ToolTimeoutError",
    "UnsafeArchiveError",
    "ValidationReport",
    "allowed_media_types",
    "compare_images",
    "extract_keyframes",
    "extract_observations",
    "extract_pdf_text",
    "extract_statements",
    "inspect_image",
    "inspect_pdf",
    "inspect_tar",
    "inspect_zip",
    "mask_regions",
    "normalize_media_type",
    "ocr_image",
    "parse_har",
    "parse_jaeger",
    "parse_log",
    "parse_otlp_json",
    "parse_playwright_trace",
    "parse_sentry_event",
    "parse_tesseract_tsv",
    "probe_video",
    "run_tool",
    "safe_extract_zip",
    "sniff_media_type",
    "tool_availability",
    "tool_info",
    "validate_upload",
    "validate_upload_isolated",
]
