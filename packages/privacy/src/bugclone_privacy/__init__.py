# SPDX-License-Identifier: Apache-2.0
"""BugClone privacy toolkit: secret/PII detectors, typed redaction, canaries, leak gate and log
redaction (guide §6, Master §9, TH-05, TH-13, T-10)."""

from bugclone_privacy.canary import CANARY_PATTERN, CANARY_PREFIX, contains_canary, make_canary
from bugclone_privacy.gate import SCOPE_DISCLAIMER, leak_gate
from bugclone_privacy.hashing import excerpt_hash, set_excerpt_hash_key
from bugclone_privacy.keys import classify_key, classify_url_param, shannon_entropy
from bugclone_privacy.log_filter import RedactingLogFilter, install_log_redaction
from bugclone_privacy.models import (
    BLOCKING_KINDS,
    REVIEW_KINDS,
    Confidence,
    PrivacyFinding,
    PrivacyReport,
    ScanResult,
)
from bugclone_privacy.rules import report_reserved_email_domains
from bugclone_privacy.scanner import placeholder, redact_text, scan_json, scan_text
from bugclone_privacy.web import header_kind, redact_header_value, redact_headers, redact_url

__all__ = [
    "BLOCKING_KINDS",
    "CANARY_PATTERN",
    "CANARY_PREFIX",
    "REVIEW_KINDS",
    "SCOPE_DISCLAIMER",
    "Confidence",
    "PrivacyFinding",
    "PrivacyReport",
    "RedactingLogFilter",
    "ScanResult",
    "classify_key",
    "classify_url_param",
    "contains_canary",
    "excerpt_hash",
    "header_kind",
    "install_log_redaction",
    "leak_gate",
    "make_canary",
    "placeholder",
    "redact_header_value",
    "redact_headers",
    "redact_text",
    "redact_url",
    "report_reserved_email_domains",
    "scan_json",
    "scan_text",
    "set_excerpt_hash_key",
    "shannon_entropy",
]
