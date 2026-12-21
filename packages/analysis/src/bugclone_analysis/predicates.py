# SPDX-License-Identifier: Apache-2.0
"""Tiny, closed predicate grammar for human expected/observed statements.

Supported forms (several may be joined with ``and``, ``&&``, ``;`` or newlines)::

    shipped <= ordered            order.shipped <= order.ordered
    status == 200                 returns 200 / HTTP 200 / status code 200
    total == sum(items)           total == sum(items.amount)      count(payments) <= 1
    allocated_quantity <= order_quantity

Operators: ``== = != <> <= >= < > ≤ ≥ ≠``. Anything else is reported as unparsed text; the planner
asks for clarification instead of guessing (FR-09).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

CmpOp = Literal["eq", "ne", "lt", "le", "gt", "ge"]
AggFn = Literal["sum", "count", "min", "max", "avg"]

OP_SYMBOL: dict[str, str] = {"eq": "==", "ne": "!=", "lt": "<", "le": "<=", "gt": ">", "ge": ">="}
NEGATION: dict[str, CmpOp] = {"eq": "ne", "ne": "eq", "lt": "ge", "ge": "lt", "le": "gt", "gt": "le"}
MIRROR: dict[str, CmpOp] = {"eq": "eq", "ne": "ne", "lt": "gt", "gt": "lt", "le": "ge", "ge": "le"}
_OPS: dict[str, CmpOp] = {
    "==": "eq",
    "=": "eq",
    "!=": "ne",
    "<>": "ne",
    "≠": "ne",
    "<=": "le",
    "≤": "le",
    "=<": "le",
    ">=": "ge",
    "≥": "ge",
    "=>": "ge",
    "<": "lt",
    ">": "gt",
}
STATUS_NAMES = frozenset({"status", "status_code", "http_status", "statuscode", "http_status_code", "response_status"})


@dataclass(frozen=True, slots=True)
class FieldRef:
    parts: tuple[str, ...]

    @property
    def name(self) -> str:
        return self.parts[-1]

    def render(self) -> str:
        return ".".join(self.parts)


@dataclass(frozen=True, slots=True)
class LiteralValue:
    value: int | float | str | bool | None

    def render(self) -> str:
        if isinstance(self.value, str):
            return repr(self.value)
        if self.value is None:
            return "null"
        if isinstance(self.value, bool):
            return "true" if self.value else "false"
        return str(self.value)


@dataclass(frozen=True, slots=True)
class Aggregate:
    fn: AggFn
    arg: FieldRef

    def render(self) -> str:
        return f"{self.fn}({self.arg.render()})"


@dataclass(frozen=True, slots=True)
class StatusRef:
    def render(self) -> str:
        return "status"


Term = FieldRef | LiteralValue | Aggregate | StatusRef


@dataclass(frozen=True, slots=True)
class Comparison:
    left: Term
    op: CmpOp
    right: Term

    def render(self) -> str:
        return f"{self.left.render()} {OP_SYMBOL[self.op]} {self.right.render()}"

    def negated(self) -> Comparison:
        return Comparison(self.left, NEGATION[self.op], self.right)

    def normalized(self) -> Comparison:
        """Status / literal on the right-hand side."""
        if isinstance(self.left, LiteralValue | StatusRef) and not isinstance(self.right, LiteralValue | StatusRef):
            return Comparison(self.right, MIRROR[self.op], self.left)
        if isinstance(self.left, LiteralValue) and isinstance(self.right, StatusRef):
            return Comparison(self.right, MIRROR[self.op], self.left)
        return self

    @property
    def is_status(self) -> bool:
        return isinstance(self.left, StatusRef) or isinstance(self.right, StatusRef)

    @property
    def has_aggregate(self) -> bool:
        return isinstance(self.left, Aggregate) or isinstance(self.right, Aggregate)

    def fields(self) -> list[FieldRef]:
        out: list[FieldRef] = []
        for term in (self.left, self.right):
            if isinstance(term, FieldRef):
                out.append(term)
            elif isinstance(term, Aggregate):
                out.append(term.arg)
        return out

    def slug(self) -> str:
        def part(term: Term) -> str:
            if isinstance(term, FieldRef):
                return "-".join(term.parts)
            if isinstance(term, Aggregate):
                return f"{term.fn}-{'-'.join(term.arg.parts)}"
            if isinstance(term, StatusRef):
                return "status"
            return re.sub(r"[^a-z0-9]+", "-", str(term.value).lower()).strip("-") or "value"

        raw = f"{part(self.left)}-{self.op}-{part(self.right)}".lower()
        return re.sub(r"[^a-z0-9-]+", "-", raw).strip("-")[:56]


@dataclass(frozen=True, slots=True)
class ParseResult:
    comparisons: tuple[Comparison, ...]
    unparsed: tuple[str, ...]


_TOKEN_RE = re.compile(
    r"\s*(?:"
    r"(?P<num>-?\d+(?:\.\d+)?)(?![\w.])"
    r"|(?P<str>\"[^\"]{0,200}\"|'[^']{0,200}')"
    r"|(?P<op>==|!=|<>|<=|>=|=<|=>|≤|≥|≠|<|>|=)"
    r"|(?P<lp>\()|(?P<rp>\))"
    r"|(?P<ident>[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)"
    r")"
)
_SPLIT_RE = re.compile(r"\s*(?:\band\b|&&|;|\n)\s*", re.IGNORECASE)
_STATUS_PHRASE_RE = re.compile(
    r"\b(?:returns?|responds?(?:\s+with)?|status(?:\s+code)?|http(?:\s+status)?|code)\s*(?:==|=|:|is|of)?\s*"
    r"(?P<code>[1-5]\d\d)\b",
    re.IGNORECASE,
)
_AGGS: frozenset[str] = frozenset({"sum", "count", "min", "max", "avg"})
_KEYWORDS: dict[str, LiteralValue] = {
    "true": LiteralValue(True),
    "false": LiteralValue(False),
    "null": LiteralValue(None),
    "none": LiteralValue(None),
}


class _Parser:
    def __init__(self, text: str) -> None:
        self.tokens: list[tuple[str, str]] = []
        pos = 0
        text = text.strip().rstrip(".")
        while pos < len(text):
            match = _TOKEN_RE.match(text, pos)
            if not match or match.end() == pos:
                raise ValueError("unexpected character")
            kind = match.lastgroup
            if kind is None:
                break
            self.tokens.append((kind, match.group(kind)))
            pos = match.end()
            while pos < len(text) and text[pos].isspace():
                pos += 1
        self.i = 0

    def peek(self) -> tuple[str, str] | None:
        return self.tokens[self.i] if self.i < len(self.tokens) else None

    def take(self, kind: str) -> str:
        tok = self.peek()
        if tok is None or tok[0] != kind:
            raise ValueError(f"expected {kind}")
        self.i += 1
        return tok[1]

    def term(self) -> Term:
        tok = self.peek()
        if tok is None:
            raise ValueError("missing operand")
        kind, value = tok
        if kind == "num":
            self.i += 1
            return LiteralValue(float(value) if "." in value else int(value))
        if kind == "str":
            self.i += 1
            return LiteralValue(value[1:-1])
        if kind == "ident":
            self.i += 1
            lowered = value.lower()
            nxt = self.peek()
            if lowered in _AGGS and nxt is not None and nxt[0] == "lp":
                self.take("lp")
                arg = self.take("ident")
                self.take("rp")
                return Aggregate(fn=lowered, arg=FieldRef(tuple(arg.split("."))))  # type: ignore[arg-type]
            if lowered in STATUS_NAMES:
                return StatusRef()
            if lowered in _KEYWORDS:
                return _KEYWORDS[lowered]
            return FieldRef(tuple(value.split(".")))
        raise ValueError("unexpected token")

    def comparison(self) -> Comparison:
        left = self.term()
        op = _OPS[self.take("op")]
        right = self.term()
        if self.peek() is not None:
            raise ValueError("trailing tokens")
        return Comparison(left, op, right).normalized()


def parse_comparison(text: str) -> Comparison | None:
    """Parse one comparison; ``None`` when the text is not in the closed grammar."""
    candidate = text.strip().strip("`").strip()
    if not candidate:
        return None
    try:
        return _Parser(candidate).comparison()
    except (ValueError, KeyError):
        pass
    phrase = _STATUS_PHRASE_RE.search(candidate)
    if phrase and len(candidate) <= 120:
        negative = re.search(r"\b(not|never|no|instead of|rather than)\b", candidate[: phrase.start()], re.IGNORECASE)
        return Comparison(StatusRef(), "ne" if negative else "eq", LiteralValue(int(phrase.group("code"))))
    return None


def parse_predicates(text: str | None) -> ParseResult:
    """Split ``text`` into clauses and parse each one."""
    if not text:
        return ParseResult((), ())
    comparisons: list[Comparison] = []
    unparsed: list[str] = []
    for clause in _SPLIT_RE.split(text):
        clause = clause.strip()
        if not clause:
            continue
        parsed = parse_comparison(clause)
        if parsed is None:
            unparsed.append(clause[:200])
        elif parsed not in comparisons:
            comparisons.append(parsed)
    return ParseResult(tuple(comparisons), tuple(unparsed))


_ERROR_CODE_RE = re.compile(r"\b[A-Z][A-Z0-9]{1,30}(?:_[A-Z0-9]{1,30})+\b")
_EXCEPTION_RE = re.compile(r"\b[A-Z][A-Za-z0-9]{2,60}(?:Error|Exception)\b")
_HTTP_STATUS_RE = re.compile(
    r"\b(?:HTTP|status(?:\s+code)?|returns?|returned|got)\s*[:=]?\s*([1-5]\d\d)\b", re.IGNORECASE
)
_BARE_ERROR_STATUS_RE = re.compile(r"\b(5\d\d)\b(?=\s*(?:internal|server|error|bad gateway|service))", re.IGNORECASE)
_NOT_MARKERS = frozenset({"HTTP_STATUS", "STATUS_CODE"})


@dataclass(frozen=True, slots=True)
class FailureMarkers:
    http_status: int | None
    error_codes: tuple[str, ...]
    exceptions: tuple[str, ...]


def extract_markers(text: str | None) -> FailureMarkers:
    """Stable failure identifiers mentioned in free text (error codes, exception names, HTTP status)."""
    if not text:
        return FailureMarkers(None, (), ())
    status: int | None = None
    match = _HTTP_STATUS_RE.search(text) or _BARE_ERROR_STATUS_RE.search(text)
    if match:
        status = int(match.group(1))
    codes = tuple(dict.fromkeys(c for c in _ERROR_CODE_RE.findall(text) if c not in _NOT_MARKERS))[:5]
    exceptions = tuple(dict.fromkeys(_EXCEPTION_RE.findall(text)))[:5]
    return FailureMarkers(status, codes, exceptions)


_SUFFIXES = ("ations", "ation", "ments", "ment", "ings", "ing", "ions", "ion", "ies", "ed", "es", "s")


def stem(word: str) -> str:
    """Very small English stemmer used to relate field names to operation names."""
    w = word.lower()
    for suffix in _SUFFIXES:
        if w.endswith(suffix) and len(w) - len(suffix) >= 3:
            w = w[: -len(suffix)]
            break
    if len(w) >= 4 and w[-1] == w[-2] and w[-1] not in "aeiou":
        w = w[:-1]
    if w.endswith("e") and len(w) > 4:
        w = w[:-1]
    return w


def stems_related(a: str, b: str) -> bool:
    if a == b:
        return True
    shorter, longer = sorted((a, b), key=len)
    return len(shorter) >= 4 and longer.startswith(shorter)


def words(text: str) -> list[str]:
    """Identifier-aware word split: ``allocated_quantity`` -> [allocated, quantity]; camelCase too."""
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    return [w.lower() for w in re.split(r"[^A-Za-z0-9]+", spaced) if w]
