# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: RUF001 - Russian keywords and typographic dashes are intentional
"""Deterministic extraction of checkable statements from report text (English and Russian).

Recognized: HTTP status codes, error codes / exception names, numeric relations ("shipped 18 of 15
ordered", "expected 15 but got 18", "18 instead of 15"), Expected/Actual lines, reproduction steps
and URLs. Every statement carries its 1-based line number. Text is redacted before it is returned.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from bugclone_domain.enums import ConfidenceClass
from bugclone_media.parsers.common import sanitize_text, sanitize_url, url_pattern

_NUM = r"-?\d{1,3}(?:[ ,]\d{3})+(?:\.\d+)?|-?\d+(?:[.,]\d+)?"
_REASONS = (
    "Continue|Switching Protocols|OK|Created|Accepted|No Content|Partial Content|Moved Permanently|Found|See Other|"
    "Not Modified|Temporary Redirect|Permanent Redirect|Bad Request|Unauthorized|Payment Required|Forbidden|Not Found|"
    "Method Not Allowed|Not Acceptable|Request Timeout|Conflict|Gone|Length Required|Precondition Failed|"
    "Payload Too Large|Content Too Large|URI Too Long|Unsupported Media Type|Range Not Satisfiable|Expectation Failed|"
    "Unprocessable (?:Entity|Content)|Locked|Failed Dependency|Too Early|Upgrade Required|Precondition Required|"
    "Too Many Requests|Request Header Fields Too Large|Unavailable For Legal Reasons|Internal Server Error|"
    "Not Implemented|Bad Gateway|Service Unavailable|Gateway Timeout|HTTP Version Not Supported|Insufficient Storage"
)
_HTTP_STRONG = re.compile(
    rf"\bHTTP(?:/\d(?:\.\d)?)?\s*(?:status\s*)?(?:code\s*)?[:=]?\s*(?P<a>[1-5]\d\d)\b(?:\s+(?P<reason_a>{_REASONS})\b)?"
    rf"|\b(?:status(?:\s*code)?|response\s*code|код(?:\s*ответа)?|статус(?:\s*ответа)?)\s*(?:is|was|of|=|:|-|—)?\s*(?P<b>[1-5]\d\d)\b"
    rf"|\b(?P<c>[1-5]\d\d)\s+(?P<reason>{_REASONS})\b",
    re.IGNORECASE,
)
_HTTP_WEAK = re.compile(
    r"\b(?:returns?|returned|got|gets|getting|receive[sd]?|responds?|responded|fails?\s+with|failed\s+with|"
    r"error|ошибк[аиу]|возвращает|вернул[аи]?|получил[аи]?)\s+(?:an?\s+|with\s+|the\s+)?(?:HTTP\s*)?(?P<d>[1-5]\d\d)\b"
    r"(?!\s*(?:items?|units?|pcs|ms|sec|seconds?|minutes?|%|of\b|из\b|шт|руб|rub|usd|eur|\$))",
    re.IGNORECASE,
)
_EXCEPTION = re.compile(r"\b(?:[a-z_][\w]*\.)*(?P<name>[A-Z][A-Za-z0-9]*(?:Error|Exception|Fault))\b")
_CODE_CONTEXT = re.compile(r"(?:code|error|err|errno|ошибк\w*|код)\s*[:=#]?\s*[\"'`(\[]?\s*$", re.IGNORECASE)
_SNAKE_CODE = re.compile(r"\b(?P<code>(?:ERR|E)_[A-Z0-9_]{2,}|[A-Z][A-Z0-9]{1,}(?:_[A-Z0-9]{2,}){1,6})\b")
_OTHER_CODE = re.compile(r"\b(?P<code>ORA-\d{5}|SQLSTATE\s*\[?[0-9A-Z]{5}\]?|PG-\d{5}|E\d{3,5}|ERR\d{2,6})\b")
_ERRORISH = frozenset(
    {
        "ERR", "ERROR", "FAIL", "FAILED", "FAILURE", "INVALID", "NOT", "DENIED", "FORBIDDEN", "CONFLICT",
        "INSUFFICIENT", "EXCEEDED", "EXCEEDS", "MISSING", "TIMEOUT", "UNAVAILABLE", "DUPLICATE", "MISMATCH",
        "LIMIT", "REJECTED", "UNKNOWN", "ILLEGAL", "BAD", "EXPIRED", "LOCKED", "UNAUTHORIZED", "OVERFLOW",
        "NEGATIVE", "OUT", "NO", "CANNOT", "UNABLE", "VIOLATION", "TOO", "ALREADY", "UNSUPPORTED", "UNEXPECTED",
        "INTERNAL", "CONSTRAINT",
    }
)  # fmt: skip
_PART_OF = re.compile(
    rf"(?:(?P<verb>[^\W\d_]{{3,}})\s+)?(?P<a>{_NUM})\s+(?:of|out of|из)\s+(?P<b>{_NUM})"
    rf"(?:\s+(?P<noun>[^\W\d_]{{3,}}))?",
    re.IGNORECASE,
)
_EXPECTED_ACTUAL = re.compile(
    rf"(?:expected|expecting|should\s+(?:be|equal|show|display|return|contain)|must\s+be|ожидал(?:ось|ся|ась|и)?|ожидаемо|должно\s+быть|должен\s+быть)"
    rf"\s*(?:value\s*|to\s+be\s*|is\s*|was\s*|:|=|-)?\s*(?P<e>{_NUM})[^\d\n]{{0,40}}?"
    rf"(?:\bbut\b|\bhowever\b|\binstead\b|,|;|\bа\b|\bно\b|\bфактически\b)\s*"
    rf"(?:it\s+)?(?:got|gets|received|receives|was|is|shows?|showed|displays?|displayed|returns?|returned|actual(?:ly)?|"
    rf"получено|получили|получил[аи]?|показывает|показано|отображается|фактически|есть|стало)?\s*(?:value\s*)?[:=]?\s*(?P<a>{_NUM})",
    re.IGNORECASE,
)
_ACTUAL_EXPECTED = re.compile(
    rf"(?:got|received|shows?|showed|displays?|returned|returns|actual(?:ly)?|получено|показывает|фактически)\s*[:=]?\s*(?P<a>{_NUM})"
    rf"[^\d\n]{{0,40}}?(?:instead\s+of|but\s+expected|while\s+expected|expected|вместо|а\s+ожидалось|ожидалось)\s*[:=]?\s*(?P<e>{_NUM})",
    re.IGNORECASE,
)
_INSTEAD_OF = re.compile(rf"(?P<a>{_NUM})\s*(?:[^\W\d_]+\s+)?(?:instead\s+of|вместо)\s+(?P<e>{_NUM})", re.IGNORECASE)
_COMPARISON = re.compile(rf"(?<![\w.])(?P<a>{_NUM})\s*(?P<op>>=|<=|!=|≠|≥|≤|>|<)\s*(?P<b>{_NUM})(?![\w.])")
_EXPECTED_LINE = re.compile(
    r"^\s*(?:[*_#>\-\s]*)(?:expected(?:\s+(?:result|behaviou?r|outcome))?|ожидаемый\s+результат|ожидаемое\s+поведение|ожидается|ожидание)"
    r"\s*[*_]*\s*[:\-–—]\s*(?P<text>\S.*)$",
    re.IGNORECASE,
)
_ACTUAL_LINE = re.compile(
    r"^\s*(?:[*_#>\-\s]*)(?:actual(?:\s+(?:result|behaviou?r|outcome))?|фактический\s+результат|фактическое\s+поведение|фактически|на\s+деле)"
    r"\s*[*_]*\s*[:\-–—]\s*(?P<text>\S.*)$",
    re.IGNORECASE,
)
_STEPS_HEADER = re.compile(
    r"^\s*[#*_\s]*(?:steps(?:\s+to\s+reproduce)?|how\s+to\s+reproduce|repro(?:duction)?\s+steps|шаги(?:\s+воспроизведения)?|как\s+воспроизвести)\b",
    re.IGNORECASE,
)
_STEP_LINE = re.compile(r"^\s*(?:(?P<n>\d{1,3})[.)]|[-*•])\s+(?P<text>\S.*)$")
_URL = re.compile(r"https?://[^\s<>\"'`)\]]+", re.IGNORECASE)


@dataclass
class Statement:
    type: str
    line: int
    text: str
    confidence: ConfidenceClass
    data: dict[str, Any] = field(default_factory=dict)

    def key(self) -> str:
        return f"{self.type}|{self.line}|{sorted(self.data.items())!r}"


def parse_number(raw: str) -> float | int:
    text = raw.replace(" ", "").replace("\u00a0", "")
    if re.fullmatch(r"-?\d{1,3}(?:,\d{3})+(?:\.\d+)?", text):
        text = text.replace(",", "")
    elif re.fullmatch(r"-?\d+,\d+", text):
        text = text.replace(",", ".")
    value = float(text)
    return int(value) if value.is_integer() and "." not in text else value


def _sentence(line: str, start: int, end: int) -> str:
    left = max(
        line.rfind(". ", 0, start), line.rfind("; ", 0, start), line.rfind("! ", 0, start), line.rfind("? ", 0, start)
    )
    left = 0 if left < 0 else left + 2
    rights = [
        i for i in (line.find(". ", end), line.find("; ", end), line.find("! ", end), line.find("? ", end)) if i >= 0
    ]
    right = min(rights) + 1 if rights else len(line)
    return sanitize_text(line[left:right].strip(), max_len=500)


def _relation(a: float | int, e: float | int) -> dict[str, Any]:
    return {"expected": e, "actual": a, "difference": round(a - e, 10), "violates_expectation": a != e}


def _numeric(line: str, number: int, out: list[Statement]) -> None:
    taken: list[tuple[int, int]] = []

    def free(m: re.Match[str]) -> bool:
        return all(m.end() <= s or m.start() >= e for s, e in taken)

    for pattern, kind in (
        (_EXPECTED_ACTUAL, "expected_actual"),
        (_ACTUAL_EXPECTED, "expected_actual"),
        (_INSTEAD_OF, "instead_of"),
    ):
        for m in pattern.finditer(line):
            if not free(m):
                continue
            taken.append((m.start(), m.end()))
            actual, expected = parse_number(m.group("a")), parse_number(m.group("e"))
            out.append(
                Statement(
                    "numeric_relation", number, _sentence(line, m.start(), m.end()), ConfidenceClass.LIKELY,
                    {"relation": kind, **_relation(actual, expected)},
                )
            )  # fmt: skip
    for m in _PART_OF.finditer(line):
        if not free(m):
            continue
        taken.append((m.start(), m.end()))
        part, whole = parse_number(m.group("a")), parse_number(m.group("b"))
        out.append(
            Statement(
                "numeric_relation",
                number,
                _sentence(line, m.start(), m.end()),
                ConfidenceClass.LIKELY,
                {
                    "relation": "part_of_whole",
                    "part": part,
                    "whole": whole,
                    "part_label": (m.group("verb") or "").lower() or None,
                    "whole_label": (m.group("noun") or "").lower() or None,
                    "part_exceeds_whole": part > whole,
                },
            )
        )
    for m in _COMPARISON.finditer(line):
        if not free(m):
            continue
        taken.append((m.start(), m.end()))
        op = {"≥": ">=", "≤": "<=", "≠": "!="}.get(m.group("op"), m.group("op"))
        out.append(
            Statement(
                "numeric_relation", number, _sentence(line, m.start(), m.end()), ConfidenceClass.UNCERTAIN,
                {
                    "relation": "comparison",
                    "left": parse_number(m.group("a")),
                    "operator": op,
                    "right": parse_number(m.group("b")),
                },
            )
        )  # fmt: skip


def _http(line: str, number: int, out: list[Statement]) -> None:
    seen: set[int] = set()
    for m in _HTTP_STRONG.finditer(line):
        code = int(m.group("a") or m.group("b") or m.group("c"))
        if code in seen:
            continue
        seen.add(code)
        data: dict[str, Any] = {"status": code, "class": f"{code // 100}xx"}
        reason = m.group("reason") or m.group("reason_a")
        if reason:
            data["reason"] = reason
        out.append(Statement("http_status", number, _sentence(line, m.start(), m.end()), ConfidenceClass.LIKELY, data))
    for m in _HTTP_WEAK.finditer(line):
        code = int(m.group("d"))
        if code in seen:
            continue
        seen.add(code)
        out.append(
            Statement(
                "http_status", number, _sentence(line, m.start(), m.end()), ConfidenceClass.UNCERTAIN,
                {"status": code, "class": f"{code // 100}xx"},
            )
        )  # fmt: skip


def _codes(line: str, number: int, out: list[Statement]) -> None:
    seen: set[str] = set()
    for m in _EXCEPTION.finditer(line):
        name = m.group("name")
        if name not in seen:
            seen.add(name)
            out.append(
                Statement(
                    "error_code",
                    number,
                    _sentence(line, m.start(), m.end()),
                    ConfidenceClass.LIKELY,
                    {"code": name, "kind": "exception"},
                )
            )
    for m in _SNAKE_CODE.finditer(line):
        code = m.group("code")
        if code in seen or code.startswith("REDACTED"):
            continue
        parts = set(code.split("_"))
        contextual = bool(_CODE_CONTEXT.search(line[max(0, m.start() - 24) : m.start()]))
        if not (parts & _ERRORISH or contextual):
            continue
        seen.add(code)
        confidence = (
            ConfidenceClass.LIKELY
            if (parts & _ERRORISH and contextual) or code.startswith(("ERR_", "E_"))
            else ConfidenceClass.UNCERTAIN
        )
        out.append(
            Statement(
                "error_code",
                number,
                _sentence(line, m.start(), m.end()),
                confidence,
                {"code": code, "kind": "symbolic"},
            )
        )
    for m in _OTHER_CODE.finditer(line):
        code = re.sub(r"\s+", " ", m.group("code"))
        if code in seen:
            continue
        if (
            code.startswith("E")
            and code[1:].isdigit()
            and not _CODE_CONTEXT.search(line[max(0, m.start() - 24) : m.start()])
        ):
            continue
        seen.add(code)
        out.append(
            Statement(
                "error_code",
                number,
                _sentence(line, m.start(), m.end()),
                ConfidenceClass.LIKELY,
                {"code": code, "kind": "vendor"},
            )
        )


def extract_statements(text: str, *, max_statements: int = 500) -> tuple[list[Statement], bool]:
    """All statements in ``text`` (deduplicated, in line order) and whether the cap was hit."""
    out: list[Statement] = []
    in_steps = False
    step_index = 0
    for number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.rstrip()
        if not line.strip():
            in_steps = False if step_index else in_steps
            continue
        if _STEPS_HEADER.match(line):
            in_steps, step_index = True, 0
            continue
        expected = _EXPECTED_LINE.match(line)
        actual = _ACTUAL_LINE.match(line)
        if expected or actual:
            in_steps = False
            match = expected or actual
            assert match is not None
            out.append(
                Statement(
                    "expected_statement" if expected else "actual_statement",
                    number,
                    sanitize_text(match.group("text").strip(), max_len=1000),
                    ConfidenceClass.LIKELY,
                )
            )
        elif in_steps:
            step = _STEP_LINE.match(line)
            if step:
                step_index += 1
                out.append(
                    Statement(
                        "step", number, sanitize_text(step.group("text").strip(), max_len=1000), ConfidenceClass.LIKELY,
                        {"index": int(step.group("n")) if step.group("n") else step_index},
                    )
                )  # fmt: skip
            else:
                in_steps = False
        _http(line, number, out)
        _codes(line, number, out)
        _numeric(line, number, out)
        for m in _URL.finditer(line):
            url = m.group(0).rstrip(".,;:!?")
            out.append(
                Statement(
                    "url", number, sanitize_url(url), ConfidenceClass.LIKELY,
                    {"url": sanitize_url(url), "pattern": url_pattern(url)},
                )
            )  # fmt: skip
    unique: dict[str, Statement] = {}
    for statement in out:
        unique.setdefault(statement.key(), statement)
    statements = list(unique.values())
    return statements[:max_statements], len(statements) > max_statements
