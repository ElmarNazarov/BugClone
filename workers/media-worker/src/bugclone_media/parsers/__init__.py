# SPDX-License-Identifier: Apache-2.0
"""Evidence parsers. Every value that leaves a parser has passed ``bugclone_privacy`` redaction."""

from bugclone_media.parsers.common import ParsedRecords, json_shape, sanitize_url, url_pattern
from bugclone_media.parsers.har import parse_har, sanitize_har_entry
from bugclone_media.parsers.logs import parse_log
from bugclone_media.parsers.playwright import parse_playwright_trace
from bugclone_media.parsers.sentry import parse_sentry_event
from bugclone_media.parsers.traces import parse_jaeger, parse_otlp_json

__all__ = [
    "ParsedRecords",
    "json_shape",
    "parse_har",
    "parse_jaeger",
    "parse_log",
    "parse_otlp_json",
    "parse_playwright_trace",
    "parse_sentry_event",
    "sanitize_har_entry",
    "sanitize_url",
    "url_pattern",
]
