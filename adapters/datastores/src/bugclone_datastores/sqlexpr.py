# SPDX-License-Identifier: Apache-2.0
"""Dialect-aware tokenizer and recursive-descent parser for SQL *expressions*.

Used to read CHECK constraints, column defaults and SQLite ``CREATE TABLE`` statements as returned
by the catalogs (``pg_get_constraintdef``, ``information_schema.CHECK_CONSTRAINTS``,
``sqlite_master.sql``). Nothing is ever evaluated: the parser builds a small immutable AST that
:mod:`bugclone_datastores.checks` translates into the typed predicate DSL. Anything outside the
supported grammar raises :class:`SqlParseError`, and callers keep the raw text as unsupported.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal as TypingLiteral


class Dialect(StrEnum):
    POSTGRES = "postgresql"
    MYSQL = "mysql"
    SQLITE = "sqlite"


class SqlParseError(ValueError):
    """The text is outside the supported expression grammar."""


# ----------------------------------------------------------------------------------- tokens
TokenKind = TypingLiteral["ident", "qident", "string", "number", "op", "blob", "eof"]


@dataclass(frozen=True, slots=True)
class Token:
    kind: TokenKind
    value: str
    start: int
    end: int

    def is_word(self, *words: str) -> bool:
        return self.kind == "ident" and self.value.lower() in words

    def is_op(self, *ops: str) -> bool:
        return self.kind == "op" and self.value in ops


_MYSQL_VARIABLE_RE = re.compile(r"@@?(?:[A-Za-z0-9_$.]+|`(?:[^`]|``)*`|'(?:[^'\\]|\\.|'')*')")
_OPERATORS: tuple[str, ...] = (
    "!~~*",
    "<=>",
    "!~~",
    "~~*",
    "!~*",
    "::",
    "~~",
    "~*",
    "!~",
    "<=",
    ">=",
    "<>",
    "!=",
    "==",
    "||",
    "~",
    "=",
    "<",
    ">",
    "+",
    "-",
    "*",
    "/",
    "%",
    "(",
    ")",
    ",",
    "[",
    "]",
    ".",
    ";",
    "!",
)

_NUMBER_RE = re.compile(r"(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")
_IDENT_RE = re.compile(r"[A-Za-z_\u0080-￿][A-Za-z0-9_$\u0080-￿]*")
_INTRODUCER_RE = re.compile(r"_[A-Za-z0-9]+")
_DOLLAR_TAG_RE = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)?\$")

_SIMPLE_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "0": "\0", "Z": "\x1a"}


def _read_quoted(text: str, i: int, quote: str) -> tuple[str, int]:
    """Read a quoted run where the quote character is escaped by doubling. Returns (body, next index)."""
    out: list[str] = []
    n = len(text)
    j = i + 1
    while j < n:
        ch = text[j]
        if ch == quote:
            if j + 1 < n and text[j + 1] == quote:
                out.append(quote)
                j += 2
                continue
            return "".join(out), j + 1
        out.append(ch)
        j += 1
    raise SqlParseError("unterminated quoted token")


def _read_backslash_string(text: str, i: int, quote: str, *, mysql: bool) -> tuple[str, int]:
    """Read a string with C-style backslash escapes (PostgreSQL E'' strings, MySQL default mode)."""
    out: list[str] = []
    n = len(text)
    j = i + 1
    while j < n:
        ch = text[j]
        if ch == "\\":
            if j + 1 >= n:
                break
            nxt = text[j + 1]
            if mysql and nxt in "%_":
                out.append("\\" + nxt)
                j += 2
                continue
            if nxt in _SIMPLE_ESCAPES and (mysql or nxt not in "0Z"):
                out.append(_SIMPLE_ESCAPES[nxt])
                j += 2
                continue
            if not mysql and nxt == "x":
                m = re.match(r"[0-9A-Fa-f]{1,2}", text[j + 2 :])
                if m:
                    out.append(chr(int(m.group(0), 16)))
                    j += 2 + len(m.group(0))
                    continue
            if not mysql and nxt in "uU":
                width = 4 if nxt == "u" else 8
                hexpart = text[j + 2 : j + 2 + width]
                if len(hexpart) == width and re.fullmatch(r"[0-9A-Fa-f]+", hexpart):
                    out.append(chr(int(hexpart, 16)))
                    j += 2 + width
                    continue
            if not mysql and nxt in "01234567":
                m = re.match(r"[0-7]{1,3}", text[j + 1 :])
                if m:
                    out.append(chr(int(m.group(0), 8)))
                    j += 1 + len(m.group(0))
                    continue
            out.append(nxt)
            j += 2
            continue
        if ch == quote:
            if j + 1 < n and text[j + 1] == quote:
                out.append(quote)
                j += 2
                continue
            return "".join(out), j + 1
        out.append(ch)
        j += 1
    raise SqlParseError("unterminated string literal")


def tokenize(text: str, dialect: Dialect) -> list[Token]:
    """Split ``text`` into tokens. Comments and whitespace are dropped."""
    tokens: list[Token] = []
    i = 0
    n = len(text)
    mysql = dialect is Dialect.MYSQL
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
            continue
        if text.startswith("--", i) or (mysql and ch == "#"):
            nl = text.find("\n", i)
            i = n if nl < 0 else nl + 1
            continue
        if text.startswith("/*", i):
            end = text.find("*/", i + 2)
            if end < 0:
                raise SqlParseError("unterminated comment")
            i = end + 2
            continue
        start = i
        if ch == "'":
            if mysql:
                body, i = _read_backslash_string(text, i, "'", mysql=True)
            else:
                body, i = _read_quoted(text, i, "'")
            tokens.append(Token("string", body, start, i))
            continue
        if ch in "eE" and dialect is Dialect.POSTGRES and i + 1 < n and text[i + 1] == "'":
            body, i = _read_backslash_string(text, i + 1, "'", mysql=False)
            tokens.append(Token("string", body, start, i))
            continue
        if ch in "xX" and i + 1 < n and text[i + 1] == "'":
            body, i = _read_quoted(text, i + 1, "'")
            if not re.fullmatch(r"[0-9A-Fa-f]*", body):
                raise SqlParseError("malformed hex literal")
            tokens.append(Token("blob", body.lower(), start, i))
            continue
        if ch == '"':
            if mysql:
                body, i = _read_backslash_string(text, i, '"', mysql=True)
                tokens.append(Token("string", body, start, i))
            else:
                body, i = _read_quoted(text, i, '"')
                tokens.append(Token("qident", body, start, i))
            continue
        if ch == "`" and dialect in (Dialect.MYSQL, Dialect.SQLITE):
            body, i = _read_quoted(text, i, "`")
            tokens.append(Token("qident", body, start, i))
            continue
        if ch == "[" and dialect is Dialect.SQLITE:
            end = text.find("]", i + 1)
            if end < 0:
                raise SqlParseError("unterminated bracket identifier")
            tokens.append(Token("qident", text[i + 1 : end], start, end + 1))
            i = end + 1
            continue
        if ch == "$" and dialect is Dialect.POSTGRES:
            m = _DOLLAR_TAG_RE.match(text, i)
            if m:
                tag = m.group(0)
                end = text.find(tag, m.end())
                if end < 0:
                    raise SqlParseError("unterminated dollar-quoted string")
                tokens.append(Token("string", text[m.end() : end], start, end + len(tag)))
                i = end + len(tag)
                continue
        if mysql and ch == "_":
            # charset introducer: _utf8mb4'text'
            m = _INTRODUCER_RE.match(text, i)
            if m and m.end() < n and text[m.end()] == "'":
                body, i = _read_backslash_string(text, m.end(), "'", mysql=True)
                tokens.append(Token("string", body, start, i))
                continue
        if mysql and ch == "@":
            # user / system variables: @v, @@SESSION.sql_mode, @`quoted`, @'quoted'
            m = _MYSQL_VARIABLE_RE.match(text, i)
            if m is None:
                raise SqlParseError("malformed variable reference")
            i = m.end()
            tokens.append(Token("variable", m.group(0), start, i))
            continue
        if ch.isdigit() or (ch == "." and i + 1 < n and text[i + 1].isdigit()):
            m = _NUMBER_RE.match(text, i)
            if m is None:  # pragma: no cover - guarded by the condition above
                raise SqlParseError("malformed number")
            i = m.end()
            tokens.append(Token("number", m.group(0), start, i))
            continue
        m = _IDENT_RE.match(text, i)
        if m:
            i = m.end()
            tokens.append(Token("ident", m.group(0), start, i))
            continue
        for op in _OPERATORS:
            if text.startswith(op, i):
                i += len(op)
                tokens.append(Token("op", op, start, i))
                break
        else:
            raise SqlParseError("unexpected character in expression")
    tokens.append(Token("eof", "", n, n))
    return tokens


# ----------------------------------------------------------------------------------- AST
@dataclass(frozen=True, slots=True)
class ColumnRef:
    parts: tuple[str, ...]
    quoted: bool = False

    @property
    def name(self) -> str:
        return self.parts[-1]


LiteralKind = TypingLiteral["int", "decimal", "string", "bool", "null", "blob"]


@dataclass(frozen=True, slots=True)
class Lit:
    kind: LiteralKind
    value: int | str | bool | None


@dataclass(frozen=True, slots=True)
class Cast:
    expr: Node
    type_name: str


@dataclass(frozen=True, slots=True)
class Unary:
    op: str
    operand: Node


@dataclass(frozen=True, slots=True)
class Binary:
    op: str
    left: Node
    right: Node


@dataclass(frozen=True, slots=True)
class BoolOp:
    op: TypingLiteral["and", "or"]
    args: tuple[Node, ...]


@dataclass(frozen=True, slots=True)
class Not:
    operand: Node


@dataclass(frozen=True, slots=True)
class Func:
    name: str
    args: tuple[Node, ...]


@dataclass(frozen=True, slots=True)
class InList:
    expr: Node
    items: tuple[Node, ...]
    negated: bool


@dataclass(frozen=True, slots=True)
class Quantified:
    expr: Node
    op: str
    quantifier: TypingLiteral["any", "all"]
    array: Node


@dataclass(frozen=True, slots=True)
class ArrayLit:
    items: tuple[Node, ...]


@dataclass(frozen=True, slots=True)
class Between:
    expr: Node
    low: Node
    high: Node
    negated: bool
    symmetric: bool = False


@dataclass(frozen=True, slots=True)
class IsNull:
    expr: Node
    negated: bool


@dataclass(frozen=True, slots=True)
class IsBool:
    expr: Node
    value: bool
    negated: bool


@dataclass(frozen=True, slots=True)
class Match:
    """LIKE / ILIKE / GLOB / REGEXP / PostgreSQL ``~`` family."""

    op: TypingLiteral["like", "ilike", "glob", "regex", "iregex", "mysql_regexp"]
    expr: Node
    pattern: Node
    negated: bool
    escape: Node | None = None


Node = (
    ColumnRef
    | Lit
    | Cast
    | Unary
    | Binary
    | BoolOp
    | Not
    | Func
    | InList
    | Quantified
    | ArrayLit
    | Between
    | IsNull
    | IsBool
    | Match
)

COMPARISON_OPS = frozenset({"=", "==", "<>", "!=", "<", "<=", ">", ">="})
_KEYWORDS = frozenset(
    {
        "and",
        "or",
        "not",
        "is",
        "null",
        "true",
        "false",
        "in",
        "between",
        "like",
        "ilike",
        "glob",
        "regexp",
        "rlike",
        "any",
        "all",
        "some",
        "array",
        "cast",
        "as",
        "case",
        "when",
        "then",
        "else",
        "end",
        "escape",
        "symmetric",
        "distinct",
        "from",
        "isnull",
        "notnull",
        "collate",
        "similar",
        "match",
        "unknown",
    }
)
_TYPE_CONTINUATIONS = frozenset({"varying", "precision", "without", "with", "time", "zone", "unsigned", "signed"})
_TYPED_LITERAL_WORDS = frozenset({"date", "time", "timestamp", "timestamptz", "interval"})
_NILADIC_FUNCTIONS = frozenset(
    {"current_date", "current_time", "current_timestamp", "localtime", "localtimestamp", "current_user", "session_user"}
)


class _Parser:
    def __init__(self, tokens: list[Token], dialect: Dialect) -> None:
        self.tokens = tokens
        self.pos = 0
        self.dialect = dialect

    # -- helpers
    @property
    def cur(self) -> Token:
        return self.tokens[self.pos]

    def peek(self, offset: int = 1) -> Token:
        idx = min(self.pos + offset, len(self.tokens) - 1)
        return self.tokens[idx]

    def advance(self) -> Token:
        tok = self.tokens[self.pos]
        if tok.kind != "eof":
            self.pos += 1
        return tok

    def expect_op(self, op: str) -> Token:
        if not self.cur.is_op(op):
            raise SqlParseError(f"expected '{op}'")
        return self.advance()

    def accept_word(self, *words: str) -> bool:
        if self.cur.is_word(*words):
            self.advance()
            return True
        return False

    # -- grammar
    def parse_expr(self) -> Node:
        return self.parse_or()

    def parse_or(self) -> Node:
        args = [self.parse_and()]
        while self.cur.is_word("or") or (self.dialect is Dialect.MYSQL and self.cur.is_op("||")):
            self.advance()
            args.append(self.parse_and())
        return args[0] if len(args) == 1 else BoolOp("or", tuple(args))

    def parse_and(self) -> Node:
        args = [self.parse_not()]
        while self.cur.is_word("and"):
            self.advance()
            args.append(self.parse_not())
        return args[0] if len(args) == 1 else BoolOp("and", tuple(args))

    def parse_not(self) -> Node:
        if self.cur.is_word("not") or (self.dialect is Dialect.MYSQL and self.cur.is_op("!")):
            self.advance()
            return Not(self.parse_not())
        return self.parse_predicate()

    def parse_predicate(self) -> Node:
        left = self.parse_concat()
        tok = self.cur
        if tok.kind == "op" and tok.value in COMPARISON_OPS:
            op = self.advance().value
            if self.cur.is_word("any", "some", "all"):
                quant = self.advance().value.lower()
                self.expect_op("(")
                array = self.parse_expr()
                self.expect_op(")")
                return Quantified(left, op, "all" if quant == "all" else "any", array)
            right = self.parse_concat()
            if self.cur.kind == "op" and self.cur.value in COMPARISON_OPS:
                raise SqlParseError("chained comparison")
            return Binary(op, left, right)
        if tok.is_op("<=>"):
            raise SqlParseError("null-safe equality is not supported")
        if tok.is_op("~", "~*", "!~", "!~*", "~~", "!~~", "~~*", "!~~*"):
            op = self.advance().value
            right = self.parse_concat()
            negated = op.startswith("!")
            core = op.lstrip("!")
            kind: TypingLiteral["like", "ilike", "regex", "iregex"]
            kind = {"~": "regex", "~*": "iregex", "~~": "like", "~~*": "ilike"}[core]  # type: ignore[assignment]
            return Match(kind, left, right, negated)
        if tok.is_word("is"):
            self.advance()
            negated = self.accept_word("not")
            if self.accept_word("null"):
                return IsNull(left, negated)
            if self.accept_word("true"):
                return IsBool(left, True, negated)
            if self.accept_word("false"):
                return IsBool(left, False, negated)
            raise SqlParseError("unsupported IS predicate")
        if tok.is_word("isnull"):
            self.advance()
            return IsNull(left, False)
        if tok.is_word("notnull"):
            self.advance()
            return IsNull(left, True)
        negated = False
        if tok.is_word("not") and self.peek().is_word("in", "between", "like", "ilike", "glob", "regexp", "rlike"):
            self.advance()
            negated = True
            tok = self.cur
        if tok.is_word("in"):
            self.advance()
            self.expect_op("(")
            items = [self.parse_expr()]
            while self.cur.is_op(","):
                self.advance()
                items.append(self.parse_expr())
            self.expect_op(")")
            return InList(left, tuple(items), negated)
        if tok.is_word("between"):
            self.advance()
            symmetric = self.accept_word("symmetric")
            self.accept_word("asymmetric")
            low = self.parse_concat()
            if not self.accept_word("and"):
                raise SqlParseError("expected AND in BETWEEN")
            high = self.parse_concat()
            return Between(left, low, high, negated, symmetric)
        if tok.is_word("like", "ilike", "glob"):
            word = self.advance().value.lower()
            pattern = self.parse_concat()
            escape: Node | None = None
            if self.accept_word("escape"):
                escape = self.parse_concat()
            match_kind: TypingLiteral["like", "ilike", "glob"] = "like" if word == "like" else word  # type: ignore[assignment]
            return Match(match_kind, left, pattern, negated, escape)
        if tok.is_word("regexp", "rlike"):
            self.advance()
            pattern = self.parse_concat()
            return Match("mysql_regexp", left, pattern, negated)
        if negated:
            raise SqlParseError("dangling NOT")
        return left

    def parse_concat(self) -> Node:
        left = self.parse_additive()
        while self.cur.is_op("||") and self.dialect is not Dialect.MYSQL:
            self.advance()
            left = Binary("||", left, self.parse_additive())
        return left

    def parse_additive(self) -> Node:
        left = self.parse_multiplicative()
        while self.cur.is_op("+", "-"):
            op = self.advance().value
            left = Binary(op, left, self.parse_multiplicative())
        return left

    def parse_multiplicative(self) -> Node:
        left = self.parse_unary()
        while self.cur.is_op("*", "/", "%"):
            op = self.advance().value
            left = Binary(op, left, self.parse_unary())
        return left

    def parse_unary(self) -> Node:
        if self.cur.is_op("-", "+"):
            op = self.advance().value
            operand = self.parse_unary()
            if op == "+":
                return operand
            if isinstance(operand, Lit) and operand.kind in ("int", "decimal"):
                return _negate_literal(operand)
            return Unary("-", operand)
        return self.parse_postfix()

    def parse_postfix(self) -> Node:
        node = self.parse_primary()
        while True:
            if self.cur.is_op("::"):
                self.advance()
                node = Cast(node, self.parse_type_name())
                continue
            if self.cur.is_word("collate"):
                raise SqlParseError("COLLATE is not supported")
            if self.cur.is_op("["):
                raise SqlParseError("array subscripts are not supported")
            return node

    def parse_type_name(self) -> str:
        tok = self.cur
        if tok.kind not in ("ident", "qident"):
            raise SqlParseError("expected type name")
        words = [self.advance().value]
        while self.cur.is_op(".") and self.peek().kind in ("ident", "qident"):
            self.advance()
            words[-1] = words[-1] + "." + self.advance().value
        while self.cur.kind == "ident" and self.cur.value.lower() in _TYPE_CONTINUATIONS:
            words.append(self.advance().value)
        name = " ".join(words).lower()
        if self.cur.is_op("("):
            self.advance()
            mods = [self._type_modifier()]
            while self.cur.is_op(","):
                self.advance()
                mods.append(self._type_modifier())
            self.expect_op(")")
            name += "(" + ",".join(mods) + ")"
            while self.cur.kind == "ident" and self.cur.value.lower() in _TYPE_CONTINUATIONS:
                name += " " + self.advance().value.lower()
        while self.cur.is_op("[") and self.peek().is_op("]"):
            self.advance()
            self.advance()
            name += "[]"
        return name

    def _type_modifier(self) -> str:
        tok = self.advance()
        if tok.kind not in ("number", "ident"):
            raise SqlParseError("malformed type modifier")
        return tok.value

    def parse_primary(self) -> Node:
        tok = self.cur
        if tok.kind == "number":
            self.advance()
            return _number_literal(tok.value)
        if tok.kind == "string":
            self.advance()
            return Lit("string", tok.value)
        if tok.kind == "blob":
            self.advance()
            return Lit("blob", tok.value)
        if tok.is_op("("):
            self.advance()
            inner = self.parse_expr()
            if self.cur.is_op(","):
                raise SqlParseError("row constructors are not supported")
            self.expect_op(")")
            return inner
        if tok.kind == "qident":
            return self.parse_name_or_call()
        if tok.kind == "ident":
            word = tok.value.lower()
            if word == "null":
                self.advance()
                return Lit("null", None)
            if word in ("true", "false"):
                self.advance()
                return Lit("bool", word == "true")
            if word == "array" and self.peek().is_op("["):
                self.advance()
                self.advance()
                items: list[Node] = []
                if not self.cur.is_op("]"):
                    items.append(self.parse_expr())
                    while self.cur.is_op(","):
                        self.advance()
                        items.append(self.parse_expr())
                self.expect_op("]")
                return ArrayLit(tuple(items))
            if word == "cast" and self.peek().is_op("("):
                self.advance()
                self.advance()
                inner = self.parse_expr()
                if not self.accept_word("as"):
                    raise SqlParseError("expected AS in CAST")
                type_name = self.parse_type_name()
                self.expect_op(")")
                return Cast(inner, type_name)
            if word in _TYPED_LITERAL_WORDS and self.peek().kind == "string":
                self.advance()
                text = self.advance().value
                return Cast(Lit("string", text), word)
            if word in _NILADIC_FUNCTIONS and not self.peek().is_op("("):
                self.advance()
                return Func(word, ())
            if word in _KEYWORDS:
                raise SqlParseError("unsupported keyword in expression")
            return self.parse_name_or_call()
        raise SqlParseError("unexpected token in expression")

    def parse_name_or_call(self) -> Node:
        first = self.advance()
        parts = [first.value if first.kind == "qident" else self._fold(first.value)]
        quoted = first.kind == "qident"
        while self.cur.is_op(".") and self.peek().kind in ("ident", "qident"):
            self.advance()
            nxt = self.advance()
            parts.append(nxt.value if nxt.kind == "qident" else self._fold(nxt.value))
            quoted = quoted or nxt.kind == "qident"
        if self.cur.is_op("("):
            self.advance()
            if self.cur.is_word("distinct") or self.cur.is_op("*"):
                raise SqlParseError("aggregate call syntax is not supported")
            args: list[Node] = []
            if not self.cur.is_op(")"):
                args.append(self.parse_expr())
                while self.cur.is_op(","):
                    self.advance()
                    args.append(self.parse_expr())
            self.expect_op(")")
            return Func(".".join(parts).lower(), tuple(args))
        return ColumnRef(tuple(parts), quoted)

    def _fold(self, word: str) -> str:
        # PostgreSQL folds unquoted identifiers to lower case; MySQL / SQLite column names are
        # case-insensitive, so lower-casing is a safe canonical form for resolution as well.
        return word.lower()


def _number_literal(text: str) -> Lit:
    if re.fullmatch(r"\d+", text):
        return Lit("int", int(text))
    return Lit("decimal", text)


def _negate_literal(lit: Lit) -> Lit:
    if lit.kind == "int" and isinstance(lit.value, int):
        return Lit("int", -lit.value)
    text = str(lit.value)
    return Lit("decimal", text[1:] if text.startswith("-") else "-" + text)


def parse_expression(text: str, dialect: Dialect) -> Node:
    """Parse one complete SQL expression. Raises :class:`SqlParseError` outside the grammar."""
    tokens = tokenize(text, dialect)
    parser = _Parser(tokens, dialect)
    node = parser.parse_expr()
    if parser.cur.kind != "eof":
        raise SqlParseError("trailing tokens after expression")
    return node


def parse_tokens(tokens: list[Token], dialect: Dialect) -> Node:
    """Parse a token slice (must end with an ``eof`` token) as one expression."""
    parser = _Parser(tokens, dialect)
    node = parser.parse_expr()
    if parser.cur.kind != "eof":
        raise SqlParseError("trailing tokens after expression")
    return node


def split_check_definition(definition: str, dialect: Dialect) -> str:
    """Return the expression text inside ``CHECK (...)`` of a constraint definition.

    Trailing options such as ``NOT VALID`` / ``NO INHERIT`` are dropped. Raises SqlParseError when
    the definition is not a CHECK constraint.
    """
    tokens = tokenize(definition, dialect)
    if not tokens or not tokens[0].is_word("check") or not tokens[1].is_op("("):
        raise SqlParseError("not a CHECK definition")
    depth = 0
    for tok in tokens[1:]:
        if tok.is_op("("):
            depth += 1
        elif tok.is_op(")"):
            depth -= 1
            if depth == 0:
                return definition[tokens[1].end : tok.start]
    raise SqlParseError("unbalanced CHECK definition")


def matching_paren(tokens: list[Token], open_index: int) -> int:
    """Index of the ``)`` token matching the ``(`` at ``open_index``."""
    depth = 0
    for idx in range(open_index, len(tokens)):
        tok = tokens[idx]
        if tok.is_op("("):
            depth += 1
        elif tok.is_op(")"):
            depth -= 1
            if depth == 0:
                return idx
    raise SqlParseError("unbalanced parentheses")
