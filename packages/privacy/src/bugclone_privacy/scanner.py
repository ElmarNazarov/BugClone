# SPDX-License-Identifier: Apache-2.0
"""Scanning and redaction engine: ``scan_text`` and ``scan_json`` (guide §6, Master §9.3, TH-05)."""

from __future__ import annotations

import bisect
import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel

from bugclone_domain.enums import FindingKind
from bugclone_privacy.hashing import excerpt_hash
from bugclone_privacy.keys import classify_key, digest_exempt, is_weak_secret_key, looks_random_secret
from bugclone_privacy.models import BLOCKING_KINDS, PrivacyFinding, ScanResult
from bugclone_privacy.rules import (
    PLACEHOLDER_RE,
    Match,
    ScanContext,
    all_matches,
    is_placeholder_value,
    literal_pattern,
)

MAX_REDACTION_PASSES = 3
MAX_JSON_DEPTH = 256
MAX_EMBEDDED_JSON_CHARS = 4 * 1024 * 1024
#: Sensitive values shorter than this are ignored (they would match almost anything).
MIN_SENSITIVE_VALUE_LENGTH = 4


def placeholder(label: str) -> str:
    return f"[REDACTED:{label}]"


def _better(a: Match, b: Match) -> bool:
    return (a.priority, a.end - a.start) > (b.priority, b.end - b.start)


def _select_findings(matches: list[Match]) -> list[Match]:
    """Highest-priority, longest non-overlapping matches become findings (one finding per secret)."""
    ordered = sorted(matches, key=lambda m: (-m.priority, -(m.end - m.start), m.start))
    starts: list[int] = []
    accepted: list[Match] = []
    for m in ordered:
        i = bisect.bisect_left(starts, m.start)
        if i > 0 and accepted[i - 1].end > m.start:
            continue
        if i < len(accepted) and accepted[i].start < m.end:
            continue
        starts.insert(i, m.start)
        accepted.insert(i, m)
    return accepted


def _apply(text: str, matches: list[Match]) -> str:
    """Replace the union of all matched spans with typed placeholders (overlaps merged)."""
    regions: list[list[Any]] = []
    for m in sorted(matches, key=lambda x: (x.start, -x.end)):
        if regions and m.start < regions[-1][1]:
            region = regions[-1]
            region[1] = max(region[1], m.end)
            if _better(m, region[2]):
                region[2] = m
        else:
            regions.append([m.start, m.end, m])
    out: list[str] = []
    cursor = 0
    for start, end, best in regions:
        out.append(text[cursor:start])
        out.append(placeholder(best.label))
        cursor = end
    out.append(text[cursor:])
    return "".join(out)


class _LineIndex:
    def __init__(self, text: str) -> None:
        self._newlines = [i for i, ch in enumerate(text) if ch == "\n"]

    def locate(self, offset: int) -> str:
        line = bisect.bisect_left(self._newlines, offset)
        col = offset - (self._newlines[line - 1] + 1 if line > 0 else 0)
        return f"L{line + 1}:C{col + 1}"


@dataclass
class _Accumulator:
    findings: list[PrivacyFinding] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    incomplete: bool = False


def _only_placeholders(fragment: str) -> bool:
    """True when a span contains nothing but earlier placeholders and punctuation."""
    rest = PLACEHOLDER_RE.sub("", fragment)
    return not any(ch.isalnum() for ch in rest)


def _matches(text: str, ctx: ScanContext) -> list[Match]:
    """All detector matches except those that only re-detect earlier placeholders."""
    found = all_matches(text, ctx)
    if "[REDACTED:" not in text:
        return found
    holes = [(p.start(), p.end()) for p in PLACEHOLDER_RE.finditer(text)]
    starts = [h[0] for h in holes]
    kept: list[Match] = []
    for m in found:
        if _only_placeholders(text[m.start : m.end]):
            continue
        i = bisect.bisect_right(starts, m.start) - 1
        if i >= 0 and holes[i][0] <= m.start and m.end <= holes[i][1]:
            continue
        kept.append(m)
    return kept


def _redact_string(text: str, ctx: ScanContext, acc: _Accumulator, prefix: str) -> str:
    current = text
    for pass_no in range(MAX_REDACTION_PASSES):
        matches = _matches(current, ctx)
        if not matches:
            return current
        index = _LineIndex(current)
        suffix = "" if pass_no == 0 else f"#pass{pass_no + 1}"
        for m in _select_findings(matches):
            acc.findings.append(
                PrivacyFinding(
                    kind=m.kind,
                    rule=m.rule,
                    location=f"{prefix}{index.locate(m.start)}{suffix}",
                    confidence=m.confidence,
                    excerpt_hash=excerpt_hash(current[m.start : m.end]),
                )
            )
        current = _apply(current, matches)
    if _matches(current, ctx):
        acc.incomplete = True
        acc.notes.append(f"{prefix or 'text'}: redaction did not converge after {MAX_REDACTION_PASSES} passes")
    return current


def _context(canaries: Iterable[str], sensitive_values: Iterable[str], notes: list[str]) -> ScanContext:
    canary_list = [c for c in canaries if c]
    values = [v for v in sensitive_values if v]
    short = [v for v in values if len(v) < MIN_SENSITIVE_VALUE_LENGTH]
    if short:
        notes.append(
            f"{len(short)} sensitive value(s) shorter than {MIN_SENSITIVE_VALUE_LENGTH} characters were not matched"
        )
    usable = [v for v in values if len(v) >= MIN_SENSITIVE_VALUE_LENGTH]
    return ScanContext(literal_pattern(canary_list), literal_pattern(usable), 0, notes)


def _result(redacted: Any, acc: _Accumulator) -> ScanResult:
    blocked = acc.incomplete or any(f.kind in BLOCKING_KINDS for f in acc.findings)
    return ScanResult(findings=acc.findings, redacted=redacted, blocked=blocked, notes=list(dict.fromkeys(acc.notes)))


def scan_text(text: str, *, canaries: Iterable[str] = (), sensitive_values: Iterable[str] = ()) -> ScanResult:
    """Detect secrets/PII/canaries/sensitive values in ``text``; ``redacted`` is the sanitized text."""
    acc = _Accumulator()
    ctx = _context(canaries, sensitive_values, acc.notes)
    redacted = _redact_string(text, ctx, acc, "")
    return _result(redacted, acc)


# --------------------------------------------------------------------------- JSON
def _path_key(path: str, key: str) -> str:
    if key.isidentifier():
        return f"{path}.{key}"
    escaped = key.replace("\\", "\\\\").replace("'", "\\'")
    return f"{path}['{escaped}']"


class _JsonWalker:
    def __init__(self, ctx: ScanContext, acc: _Accumulator) -> None:
        self.ctx = ctx
        self.acc = acc

    def _field_finding(self, kind: FindingKind, rule: str, path: str, raw: str, confidence: str = "high") -> None:
        self.acc.findings.append(
            PrivacyFinding(
                kind=kind,
                rule=rule,
                location=path,
                confidence=confidence,  # type: ignore[arg-type]
                excerpt_hash=excerpt_hash(raw),
            )
        )

    def _scalar_text(self, value: Any) -> str | None:
        if isinstance(value, bool) or value is None:
            return None
        if isinstance(value, str | int | float):
            return str(value)
        return None

    def walk(self, value: Any, path: str, depth: int, key_hint: str | None) -> Any:
        if depth > MAX_JSON_DEPTH:
            self.acc.incomplete = True
            self.acc.notes.append(f"{path}: nesting deeper than {MAX_JSON_DEPTH} levels was not scanned")
            return placeholder("unscanned")
        if isinstance(value, BaseModel):
            value = value.model_dump(mode="json")
        if key_hint is not None:
            redacted = self._by_key(value, path, key_hint)
            if redacted is not _NO_CHANGE:
                return redacted
        if isinstance(value, dict):
            return self._walk_dict(value, path, depth)
        if isinstance(value, list | tuple):
            return [self.walk(item, f"{path}[{i}]", depth + 1, None) for i, item in enumerate(value)]
        if isinstance(value, str):
            return self._walk_string(value, path, depth)
        if isinstance(value, bool) or value is None or isinstance(value, float):
            return value
        if isinstance(value, int):
            text = str(value)
            if len(text) < 9:
                return value
            before = len(self.acc.findings)
            redacted_text = _redact_string(text, self.ctx, self.acc, f"{path}:")
            return value if len(self.acc.findings) == before else redacted_text
        if isinstance(value, bytes | bytearray):
            return self._walk_string(bytes(value).decode("utf-8", "replace"), path, depth)
        return self._walk_string(str(value), path, depth)

    def _by_key(self, value: Any, path: str, key: str) -> Any:
        kind = classify_key(key)
        text = self._scalar_text(value)
        if text is None or is_placeholder_value(text):
            return _NO_CHANGE
        if digest_exempt(key, text, kind):
            return _NO_CHANGE
        if kind is not None:
            self._field_finding(kind, f"field:{kind.value}", path, text)
            return placeholder(kind.value)
        if isinstance(value, str) and is_weak_secret_key(key) and looks_random_secret(value):
            self._field_finding(FindingKind.HIGH_ENTROPY, "high_entropy_field", path, value, "medium")
            return placeholder("secret")
        return _NO_CHANGE

    def _walk_dict(self, value: dict[Any, Any], path: str, depth: int) -> dict[str, Any]:
        out: dict[str, Any] = {}
        pair_name = None
        for name_field in ("name", "key"):
            candidate = value.get(name_field)
            if isinstance(candidate, str) and "value" in value:
                pair_name = candidate
                break
        for raw_key, child in value.items():
            key = str(raw_key)
            safe_key = key
            if key:
                before = len(self.acc.findings)
                safe_key = _redact_string(key, self.ctx, self.acc, f"{path}<key>:")
                if len(self.acc.findings) != before and safe_key in out:
                    n = 2
                    while f"{safe_key}#{n}" in out:
                        n += 1
                    safe_key = f"{safe_key}#{n}"
            child_path = _path_key(path, safe_key)
            if pair_name is not None and key == "value" and classify_key(pair_name) is not None:
                out[safe_key] = self._redact_subtree(child, child_path, classify_key(pair_name))
                continue
            out[safe_key] = self.walk(child, child_path, depth + 1, key)
        return out

    def _redact_subtree(self, value: Any, path: str, kind: FindingKind | None) -> Any:
        assert kind is not None
        if isinstance(value, dict):
            return {k: self._redact_subtree(v, _path_key(path, str(k)), kind) for k, v in value.items()}
        if isinstance(value, list):
            return [self._redact_subtree(v, f"{path}[{i}]", kind) for i, v in enumerate(value)]
        text = self._scalar_text(value)
        if text is None or is_placeholder_value(text):
            return value
        self._field_finding(kind, f"field:{kind.value}", path, text)
        return placeholder(kind.value)

    def _walk_string(self, value: str, path: str, depth: int) -> Any:
        stripped = value.strip()
        if stripped[:1] in ("{", "[") and len(stripped) <= MAX_EMBEDDED_JSON_CHARS:
            try:
                parsed = json.loads(stripped)
            except (ValueError, RecursionError):
                parsed = None
            if isinstance(parsed, dict | list):
                before = len(self.acc.findings)
                redacted = self.walk(parsed, f"{path}<json>", depth + 1, None)
                if len(self.acc.findings) == before:
                    return value
                return json.dumps(redacted, ensure_ascii=False)
        return _redact_string(value, self.ctx, self.acc, f"{path}:")


_NO_CHANGE: Any = object()


def scan_json(value: Any, *, canaries: Iterable[str] = (), sensitive_values: Iterable[str] = ()) -> ScanResult:
    """Scan a JSON-like value recursively: keys, values, sensitive field names, name/value pairs,
    URLs and query parameters, base64 blobs and JSON documents embedded in strings.
    ``redacted`` keeps the same structure with typed placeholders."""
    acc = _Accumulator()
    ctx = _context(canaries, sensitive_values, acc.notes)
    walker = _JsonWalker(ctx, acc)
    redacted = walker.walk(value, "$", 0, None)
    return _result(redacted, acc)


def redact_text(text: str, *, canaries: Iterable[str] = (), sensitive_values: Iterable[str] = ()) -> str:
    """Convenience: the sanitized form of ``text``."""
    return str(scan_text(text, canaries=canaries, sensitive_values=sensitive_values).redacted)
