# SPDX-License-Identifier: Apache-2.0
"""Issue import helpers: evidence-link extraction, expected/observed sections and CaseCreate drafts.

Issue text is untrusted (TH-01). Links found in it are *recorded*, never fetched (§12.1): only
attachments hosted by the provider itself are marked ``fetchable`` and even those require an
explicit approval before :meth:`ProviderClient.fetch_attachment` downloads them.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urljoin, urlsplit

from bugclone_domain.canonical import content_hash
from bugclone_domain.enums import CaseCategory
from bugclone_domain.models.api import CaseCreate
from bugclone_domain.models.case import PredicateText
from bugclone_integrations.models import (
    CaseDraft,
    EvidenceLink,
    ExternalIssue,
    ImportedComment,
    ImportProvenance,
    SourceHint,
)
from bugclone_integrations.redaction import (
    RedactionFinding,
    RedactionResult,
    Redactor,
    merge_findings,
    sanitize_url,
)

MAX_DESCRIPTION_CHARS = 20_000
MAX_TITLE_CHARS = 300
TRUNCATION_NOTICE = "\n\n[... truncated by BugClone import ...]"

_MD_LINK_RE = re.compile(r"(!?)\[([^\]\n]{0,300})\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"\n]*\")?\s*\)")
_HTML_LINK_RE = re.compile(r"""<(?:img|a|video|source)\b[^>]*?\b(?:src|href)\s*=\s*["']([^"'\s]+)["']""", re.I)
_BARE_URL_RE = re.compile(r"https?://[^\s<>\"'()\[\]{}|\\^`]+")
_COMMIT_MENTION_RE = re.compile(r"(?i)\b(?:commit|sha|revision|rev)\b\s*[:#]?\s*`?([0-9a-f]{7,40})\b")
_BRANCH_MENTION_RE = re.compile(r"(?i)\bbranch\b\s*[:]?\s*`([A-Za-z0-9._/\-]{1,100})`")
_SECTION_RE = re.compile(
    r"^\s{0,3}(?:#{1,6}\s*)?(?:\*\*|__)?\s*"
    r"(expected(?:\s+(?:behaviou?r|result|outcome))?|actual(?:\s+(?:behaviou?r|result|outcome))?|"
    r"observed(?:\s+(?:behaviou?r|result))?|current\s+behaviou?r|what\s+happen(?:s|ed))"
    r"\s*(?:\*\*|__)?\s*[:\-]?\s*(?:\*\*|__)?\s*(.*)$",
    re.IGNORECASE,
)
_HEADING_RE = re.compile(r"^\s{0,3}(?:#{1,6}\s+\S|\*\*[^*]+\*\*\s*:?\s*$)")


@dataclass(frozen=True)
class LinkPolicy:
    """How to classify links for one provider.

    ``attachment_hosts``: every path on these hosts is a provider attachment.
    ``attachment_paths``: ``(host, path_regex)`` pairs for hosts that also serve other content.
    """

    provider: str
    attachment_hosts: frozenset[str] = frozenset()
    attachment_paths: tuple[tuple[str, str], ...] = ()
    web_hosts: frozenset[str] = frozenset()
    relative_base: str | None = None

    def is_attachment(self, host: str, path: str) -> bool:
        if host in self.attachment_hosts:
            return True
        return any(host == rule_host and re.search(pattern, path) for rule_host, pattern in self.attachment_paths)

    def attachment_host_set(self) -> frozenset[str]:
        return self.attachment_hosts | frozenset(host for host, _ in self.attachment_paths)


_COMMIT_PATH_RE = re.compile(r"/(?:-/)?commits?/([0-9a-f]{7,40})(?:/|$)")
_PULL_PATH_RE = re.compile(r"/(?:pull|-/merge_requests)/(\d+)(?:/|$)")
_ISSUE_PATH_RE = re.compile(r"/(?:-/)?issues/(\d+)(?:/|$)")
_TREE_PATH_RE = re.compile(r"/(?:-/)?tree/([A-Za-z0-9._/\-]{1,100})$")


def _classify(url: str, policy: LinkPolicy) -> tuple[str, str | None]:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    path = parts.path or "/"
    if policy.is_attachment(host, path):
        return "attachment", None
    if host in policy.web_hosts:
        for kind, pattern in (
            ("commit", _COMMIT_PATH_RE),
            ("pull_request", _PULL_PATH_RE),
            ("issue", _ISSUE_PATH_RE),
            ("branch", _TREE_PATH_RE),
        ):
            match = pattern.search(path)
            if match:
                return kind, match.group(1)
    return "external_link", None


def _iter_raw_links(text: str) -> Iterable[tuple[str, str]]:
    seen_spans: list[tuple[int, int]] = []
    for match in _MD_LINK_RE.finditer(text):
        seen_spans.append(match.span())
        yield match.group(2), match.group(3)
    for match in _HTML_LINK_RE.finditer(text):
        seen_spans.append(match.span())
        yield "", match.group(1)
    for match in _BARE_URL_RE.finditer(text):
        start = match.start()
        if any(s <= start < e for s, e in seen_spans):
            continue
        yield "", match.group(0).rstrip(".,;:!?")


def extract_evidence(
    text: str,
    policy: LinkPolicy,
    redactor: Redactor,
    *,
    max_links: int = 100,
) -> tuple[list[EvidenceLink], list[RedactionFinding]]:
    """Extract evidence links from raw issue text. URLs are sanitized; nothing is fetched."""
    links: list[EvidenceLink] = []
    findings: list[RedactionFinding] = []
    seen: set[tuple[str, str | None, str | None]] = set()
    for label, raw in _iter_raw_links(text):
        if len(links) >= max_links:
            break
        raw = raw.strip()
        if raw.startswith("/") and policy.relative_base:
            raw = urljoin(policy.relative_base.rstrip("/") + "/", raw.lstrip("/"))
        scheme = urlsplit(raw).scheme.lower() if "://" in raw else ""
        if scheme not in ("http", "https"):
            continue  # data:, javascript:, mailto:, relative paths without a base
        url = sanitize_url(raw, drop_query=True)
        checked: RedactionResult = redactor.redact(url)
        findings = merge_findings(findings, checked.findings)
        label_result = redactor.redact(label) if label else None
        if label_result is not None:
            findings = merge_findings(findings, label_result.findings)
        safe_label = (label_result.text if label_result is not None else "")[:300]
        if checked.text != url:
            links.append(EvidenceLink(kind="external_link", label=safe_label or "[redacted link]"))
            continue
        kind, ref = _classify(url, policy)
        key = (kind, url, ref)
        if key in seen:
            continue
        seen.add(key)
        host = (urlsplit(url).hostname or "").lower() or None
        attachment = kind == "attachment"
        links.append(
            EvidenceLink(
                kind=kind,  # type: ignore[arg-type]
                label=safe_label,
                url=url,
                host=host,
                ref=ref,
                fetchable=attachment,
                download_requires_approval=True,
            )
        )
    for match in _COMMIT_MENTION_RE.finditer(text):
        if len(links) >= max_links:
            break
        sha = match.group(1).lower()
        key = ("commit", None, sha)
        if key in seen or any(link.ref == sha for link in links):
            continue
        seen.add(key)
        links.append(EvidenceLink(kind="commit", ref=sha, label=f"commit {sha[:12]}"))
    for match in _BRANCH_MENTION_RE.finditer(text):
        if len(links) >= max_links:
            break
        branch = match.group(1)
        key = ("branch", None, branch)
        if key in seen:
            continue
        seen.add(key)
        links.append(EvidenceLink(kind="branch", ref=branch, label=f"branch {branch}"))
    return links, findings


def extract_expected_observed(text: str) -> tuple[str | None, str | None]:
    """Find 'Expected' and 'Actual/Observed' sections of common bug-report templates."""
    expected: list[str] | None = None
    observed: list[str] | None = None
    current: list[str] | None = None
    for line in text.splitlines():
        match = _SECTION_RE.match(line)
        if match:
            label = match.group(1).lower()
            bucket: list[str] = []
            if label.startswith("expected"):
                if expected is None:
                    expected = bucket
                    current = bucket
                else:
                    current = None
            elif observed is None:
                observed = bucket
                current = bucket
            else:
                current = None
            inline = match.group(2).strip().strip("*_").strip()
            if inline and current is not None:
                current.append(inline)
            continue
        if current is None:
            continue
        if _HEADING_RE.match(line):
            current = None
            continue
        stripped = line.strip()
        if not stripped:
            if current:
                current = None
            continue
        current.append(stripped)

    def finish(lines: list[str] | None) -> str | None:
        if not lines:
            return None
        joined = " ".join(lines).strip()
        return joined[:2000] if joined else None

    return finish(expected), finish(observed)


def truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - len(TRUNCATION_NOTICE))] + TRUNCATION_NOTICE


def sanitize_text(text: str | None, redactor: Redactor) -> tuple[str, list[RedactionFinding]]:
    if not text:
        return "", []
    result = redactor.redact(text)
    if result.blocked:
        # Imports never fail on a canary/private key: the content is dropped instead.
        return "[content withheld by BugClone redaction: " + ", ".join(result.block_reasons) + "]", result.findings
    return result.text, result.findings


def build_comments(
    raw: Iterable[tuple[str, str | None, datetime | None]], redactor: Redactor, *, limit: int
) -> tuple[list[ImportedComment], list[RedactionFinding]]:
    comments: list[ImportedComment] = []
    findings: list[RedactionFinding] = []
    for external_id, body, created_at in raw:
        if len(comments) >= limit:
            break
        text, found = sanitize_text(body, redactor)
        findings = merge_findings(findings, found)
        if not text.strip():
            continue
        comments.append(
            ImportedComment(external_id=external_id, body_sanitized=truncate(text, 20_000), created_at=created_at)
        )
    return comments, findings


def issue_to_case_draft(
    issue: ExternalIssue,
    *,
    idempotency_key: str | None = None,
    category: CaseCategory = CaseCategory.UI_API_DATA,
    now: datetime | None = None,
) -> CaseDraft:
    """Map a sanitized external issue onto a ``CaseCreate`` draft with evidence and provenance."""
    title = " ".join(issue.title_sanitized.split())[:MAX_TITLE_CHARS] or f"Imported {issue.key}"
    parts = [issue.body_sanitized.strip()] if issue.body_sanitized.strip() else []
    for index, comment in enumerate(issue.comments, start=1):
        stamp = comment.created_at.date().isoformat() if comment.created_at else "undated"
        parts.append(f"--- Comment {index} ({stamp}) ---\n{comment.body_sanitized.strip()}")
    source_line = f"Imported from {issue.provider} {issue.key}" + (f" ({issue.url})" if issue.url else "")
    parts.append(f"--- {source_line} ---")
    description = truncate("\n\n".join(parts), MAX_DESCRIPTION_CHARS)
    expected_text, observed_text = extract_expected_observed(issue.body_sanitized)
    key = idempotency_key or f"import:{issue.provider}:{issue.external_id}"
    case = CaseCreate(
        title=title,
        description=description,
        category=category,
        expected=PredicateText(kind="text", text=expected_text) if expected_text else None,
        observed=PredicateText(kind="text", text=observed_text) if observed_text else None,
        idempotency_key=key[:200],
    )
    commits = sorted({e.ref for e in issue.evidence if e.kind == "commit" and e.ref})
    branches = sorted({e.ref for e in issue.evidence if e.kind == "branch" and e.ref})
    hint = (
        SourceHint(provider=issue.provider, repository=issue.repository, commits=commits, branches=branches)
        if issue.repository or commits or branches
        else None
    )
    attachments = [e for e in issue.evidence if e.kind == "attachment"]
    notes = [
        "Imported issue text is untrusted input: it was sanitized and is never executed or treated as instructions.",
    ]
    if attachments:
        notes.append(
            f"{len(attachments)} attachment(s) recorded as links only; downloading them requires an explicit approval."
        )
    external = [e for e in issue.evidence if e.kind == "external_link"]
    if external:
        notes.append(f"{len(external)} external link(s) recorded; BugClone never fetches URLs found in issue text.")
    if issue.is_pull_request:
        notes.append("The imported item is a pull/merge request, not an issue.")
    provenance = ImportProvenance(
        provider=issue.provider,
        external_id=issue.external_id,
        key=issue.key,
        url=issue.url,
        imported_at=now or datetime.now(UTC),
        content_hash=content_hash(issue),
    )
    return CaseDraft(
        case=case,
        provenance=provenance,
        evidence=list(issue.evidence),
        source_hint=hint,
        redactions=list(issue.redactions),
        notes=notes,
    )


__all__ = [
    "LinkPolicy",
    "build_comments",
    "extract_evidence",
    "extract_expected_observed",
    "issue_to_case_draft",
    "sanitize_text",
    "truncate",
]
