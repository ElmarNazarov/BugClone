# SPDX-License-Identifier: Apache-2.0
"""Record mode: capture upstream interactions and turn them into sanitized stub rules (FP-10).

Interactions are sanitized at capture time (nothing raw is retained), then grouped by
``(method, path, query, JSON body)``. Repeated requests with different responses become a stateful
response sequence. Credentials, cookies and sensitive values never reach the exported rules.
"""

from __future__ import annotations

import json
import re
from collections import OrderedDict
from typing import Any

from pydantic import Field

from bugclone_dependencies._httpserver import HttpRequest
from bugclone_dependencies.sanitize import (
    REDACTED,
    SanitizeReport,
    contains_redaction,
    digest,
    sanitize_headers,
    sanitize_json,
    sanitize_query,
    sanitize_text,
    strip_redacted,
)
from bugclone_dependencies.stubs import StubResponse, StubRule, StubSet
from bugclone_domain.canonical import canonical_json
from bugclone_domain.models.common import StrictModel

_SKIP_RESPONSE_HEADERS = frozenset({"content-length", "date", "transfer-encoding", "connection"})


class RecordedInteraction(StrictModel):
    """A sanitized request/response pair."""

    seq: int
    method: str
    path: str
    query: dict[str, str] = Field(default_factory=dict)
    request_body: Any | None = None
    request_body_digest: str | None = None
    status: int
    response_headers: dict[str, str] = Field(default_factory=dict)
    response_body: Any | None = None
    response_text: str | None = None
    response_binary_digest: str | None = None
    duration_ms: int = 0


class RecordReport(StrictModel):
    interactions: int = 0
    rules: int = 0
    redactions: dict[str, int] = Field(default_factory=dict)
    dropped_headers: int = 0
    dropped_binary_bodies: int = 0
    unmatched_body_shapes: int = 0
    notes: list[str] = Field(default_factory=list)


def _decode_body(content_type: str, data: bytes, report: SanitizeReport) -> tuple[Any | None, str | None, str | None]:
    """Return (json, text, binary_digest) — exactly one is set (or none for empty bodies)."""
    if not data:
        return None, None, None
    ctype = content_type.lower()
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        report.dropped_binary_bodies += 1
        return None, None, digest(data)
    if "json" in ctype or text.lstrip().startswith(("{", "[")):
        try:
            return sanitize_json(json.loads(text), report), None, None
        except ValueError:
            pass
    if ctype.startswith("text/") or "xml" in ctype or "json" in ctype or "form" in ctype or not ctype:
        return None, sanitize_text(text, report), None
    report.dropped_binary_bodies += 1
    return None, None, digest(data)


class Recorder:
    """Collects sanitized interactions. Thread-unsafe by design; the stub server serializes access."""

    def __init__(self) -> None:
        self.interactions: list[RecordedInteraction] = []
        self.sanitize_report = SanitizeReport()

    def capture(
        self,
        req: HttpRequest,
        *,
        status: int,
        response_headers: list[tuple[str, str]],
        response_body: bytes,
        duration_ms: int,
    ) -> RecordedInteraction:
        rep = self.sanitize_report
        raw_json = req.json()
        req_json = sanitize_json(raw_json, rep) if raw_json is not None else None
        resp_ctype = next((v for k, v in response_headers if k.lower() == "content-type"), "")
        body, text, binary = _decode_body(resp_ctype, response_body, rep)
        headers = sanitize_headers(
            [(k, v) for k, v in response_headers if k.lower() not in _SKIP_RESPONSE_HEADERS], rep
        )
        interaction = RecordedInteraction(
            seq=len(self.interactions) + 1,
            method=req.method,
            path=req.path,
            query=sanitize_query(req.query, rep),
            request_body=req_json,
            request_body_digest=digest(req.body) if req.body else None,
            status=status,
            response_headers=headers,
            response_body=body,
            response_text=text,
            response_binary_digest=binary,
            duration_ms=duration_ms,
        )
        self.interactions.append(interaction)
        return interaction

    def export(self, *, dependency_id: str = "http", unmatched_status: int = 404) -> tuple[StubSet, RecordReport]:
        groups: OrderedDict[str, list[RecordedInteraction]] = OrderedDict()
        for it in self.interactions:
            matcher_body = strip_redacted(it.request_body) if isinstance(it.request_body, dict) else None
            key = canonical_json([it.method, it.path, sorted(it.query.items()), matcher_body])
            groups.setdefault(key, []).append(it)
        report = RecordReport(
            interactions=len(self.interactions),
            redactions=dict(self.sanitize_report.redactions),
            dropped_headers=self.sanitize_report.dropped_headers,
            dropped_binary_bodies=self.sanitize_report.dropped_binary_bodies,
        )
        rules: list[StubRule] = []
        for n, items in enumerate(groups.values(), start=1):
            first = items[0]
            query = {
                k: ({"exists": True} if v == REDACTED or contains_redaction(v) else v) for k, v in first.query.items()
            }
            body_matcher: dict[str, Any] | None = None
            if isinstance(first.request_body, dict):
                stripped = strip_redacted(first.request_body)
                body_matcher = stripped or None
            elif first.request_body is not None:
                report.unmatched_body_shapes += 1
            responses = [
                StubResponse(
                    status=it.status,
                    headers=dict(it.response_headers),
                    body=it.response_body,
                    body_text=it.response_text,
                )
                for it in items
            ]
            distinct = {canonical_json(r) for r in responses}
            slug = re.sub(r"[^a-z0-9]+", "-", first.path.lower()).strip("-")[:48] or "root"
            rule = StubRule(
                rule_id=f"rec-{n:03d}-{first.method.lower()}-{slug}",
                method=first.method,
                path=first.path,
                query=query,
                body_matcher=body_matcher,
                response_status=responses[0].status if len(distinct) == 1 else 200,
                response_body=responses[0].body if len(distinct) == 1 else None,
                response_text=responses[0].body_text if len(distinct) == 1 else None,
                response_headers=dict(responses[0].headers) if len(distinct) == 1 else {},
                responses=[] if len(distinct) == 1 else responses,
                sequence_mode="repeat_last",
            )
            rules.append(rule)
        if any(it.response_binary_digest for it in self.interactions):
            report.notes.append("binary response bodies were not recorded; only their digests were observed")
        report.rules = len(rules)
        return StubSet(dependency_id=dependency_id, rules=rules, unmatched_status=unmatched_status), report
