# SPDX-License-Identifier: Apache-2.0
"""Public result models of the privacy scanner (guide §6 ``bugclone_privacy``).

Findings never carry raw excerpts: only a keyed, truncated hash of the matched text
(:func:`bugclone_privacy.hashing.excerpt_hash`) so that the same value can be correlated locally
without the finding itself becoming a leak (Master §9.3: do not export raw hashes of PII).
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from bugclone_domain.enums import ExportGate, FindingKind

Confidence = Literal["high", "medium", "low"]

#: Finding kinds whose raw presence must never cross the trust boundary. Any of them makes
#: ``ScanResult.blocked`` true and the export gate ``BLOCKED``.
BLOCKING_KINDS: frozenset[FindingKind] = frozenset(
    {
        FindingKind.API_KEY,
        FindingKind.PASSWORD,
        FindingKind.TOKEN,
        FindingKind.PRIVATE_KEY,
        FindingKind.CONNECTION_STRING,
        FindingKind.COOKIE,
        FindingKind.AUTH_HEADER,
        FindingKind.CANARY,
        FindingKind.SENSITIVE_OVERLAP,
    }
)

#: Finding kinds that require a human review before export (personal data, likely secrets).
REVIEW_KINDS: frozenset[FindingKind] = frozenset(
    {
        FindingKind.EMAIL,
        FindingKind.PHONE,
        FindingKind.CARD_NUMBER,
        FindingKind.IP_ADDRESS,
        FindingKind.HIGH_ENTROPY,
        FindingKind.PERSON_NAME,
        FindingKind.BANK_ACCOUNT,
        FindingKind.NATIONAL_ID,
    }
)


class PrivacyFinding(BaseModel):
    """One detector hit. ``location`` is ``L<line>:C<col>`` for text, ``$.json.path[:L<line>:C<col>]``
    for JSON, prefixed with ``<file>:`` inside a leak-gate report."""

    kind: FindingKind
    rule: str
    location: str
    confidence: Confidence
    excerpt_hash: str

    @property
    def blocking(self) -> bool:
        return self.kind in BLOCKING_KINDS


class ScanResult(BaseModel):
    """Result of :func:`scan_text` / :func:`scan_json`.

    ``redacted`` is the sanitized equivalent of the input (same JSON shape for ``scan_json``).
    ``blocked`` is true when the *raw* input contained material that must never leave the trusted
    boundary (secrets, credentials, canaries, exact sensitive values) or could not be fully scanned;
    the redacted form may still be used.
    """

    findings: list[PrivacyFinding] = Field(default_factory=list)
    redacted: Any = None
    blocked: bool = False
    notes: list[str] = Field(default_factory=list)

    def kinds(self) -> set[FindingKind]:
        return {f.kind for f in self.findings}


class PrivacyReport(BaseModel):
    """Leak-gate report over an explicit list of export files (Master §9, §9.3)."""

    gate: ExportGate
    scope: str
    files_scanned: list[str] = Field(default_factory=list)
    findings: list[PrivacyFinding] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    counts_by_kind: dict[str, int] = Field(default_factory=dict)
