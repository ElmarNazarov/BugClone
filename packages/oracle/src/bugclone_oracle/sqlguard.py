# SPDX-License-Identifier: Apache-2.0
"""Read-only SELECT guard for oracle SQL observations (TH-16, FR-19).

:func:`validate_select` accepts exactly one read-only PostgreSQL query: ``SELECT`` (optionally wrapped
in parentheses, with ``WITH``/``WITH RECURSIVE`` CTEs, set operations, sub-queries and parameters).
It is a self-contained lexer that follows the PostgreSQL lexical rules that matter for statement
boundaries (nested block comments, ``--`` comments, standard / ``E''`` / dollar-quoted strings,
quoted identifiers, operators that never swallow comment starts) so that what the guard inspects is
exactly what the server will parse.

Denied (``PolicyDeniedError``, ``details["reason"]`` carries a stable code):

* anything that is not a single statement (``;`` other than one trailing), or that does not start
  with ``SELECT``/``WITH``;
* DML/DDL keywords anywhere (``INSERT``/``UPDATE``/``DELETE``/``MERGE`` in data-modifying CTEs,
  ``SELECT ... INTO``, ``COPY``, ``CREATE``, ``RETURNING`` ...), row-locking clauses
  (``FOR UPDATE``/``FOR NO KEY UPDATE``/``FOR SHARE``/``FOR KEY SHARE``);
* dangerous functions (sleep, server file access, large objects, dblink, configuration and backend
  signalling, sequence mutation, advisory locks, functions that execute SQL text) and credential
  catalogs, whether quoted, schema-qualified or split by comments;
* lexical ambiguity: ``U&`` unicode escapes, backslashes inside standard strings (their meaning
  depends on ``standard_conforming_strings``), non-ASCII or control characters outside literals,
  NUL bytes, unterminated literals/comments, unbalanced parentheses.

The guard is defence in depth: the executor must additionally run the query in a ``READ ONLY``
transaction with a ``statement_timeout`` against the disposable sandbox database only.
"""

from __future__ import annotations

import re
import string
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final, Literal

from bugclone_domain.errors import PolicyDeniedError, ValidationFailedError

MAX_SQL_LENGTH: Final = 10_000

TokenKind = Literal["ident", "qident", "string", "number", "param", "op", "punct"]

DENIED_KEYWORDS: Final[frozenset[str]] = frozenset(
    {
        "insert",
        "update",
        "delete",
        "merge",
        "upsert",
        "truncate",
        "drop",
        "create",
        "alter",
        "grant",
        "revoke",
        "copy",
        "into",
        "vacuum",
        "analyze",
        "analyse",
        "execute",
        "prepare",
        "deallocate",
        "listen",
        "notify",
        "unlisten",
        "returning",
        "declare",
        "lock",
    }
)

LOCKING_WORDS: Final[frozenset[str]] = frozenset({"update", "share", "no", "key"})

DENIED_FUNCTIONS: Final[frozenset[str]] = frozenset(
    {
        "pg_sleep",
        "pg_sleep_for",
        "pg_sleep_until",
        "pg_read_file",
        "pg_read_binary_file",
        "pg_stat_file",
        "pg_ls_dir",
        "pg_logdir_ls",
        "pg_current_logfile",
        "set_config",
        "current_setting",
        "pg_terminate_backend",
        "pg_cancel_backend",
        "pg_reload_conf",
        "pg_rotate_logfile",
        "pg_switch_wal",
        "pg_switch_xlog",
        "pg_promote",
        "pg_backup_start",
        "pg_backup_stop",
        "pg_start_backup",
        "pg_stop_backup",
        "pg_wal_replay_pause",
        "pg_wal_replay_resume",
        "pg_logical_emit_message",
        "pg_notify",
        "pg_import_system_collations",
        "pg_log_backend_memory_contexts",
        "pg_drop_replication_slot",
        "pg_replication_slot_advance",
        "nextval",
        "setval",
        "loread",
        "lowrite",
        "ts_stat",
        "ts_rewrite",
        "txid_current",
        "pg_current_xact_id",
    }
)

DENIED_FUNCTION_PREFIXES: Final[tuple[str, ...]] = (
    "pg_sleep",
    "pg_read_",
    "pg_ls_",
    "pg_file_",
    "pg_stat_reset",
    "pg_advisory_",
    "pg_try_advisory_",
    "pg_create_",
    "pg_copy_",
    "pg_replication_origin_",
    "pg_logical_slot_",
    "lo_",
    "dblink",
)

DENIED_FUNCTION_SUFFIXES: Final[tuple[str, ...]] = ("_to_xml", "_to_xmlschema", "_to_xml_and_xmlschema")

DENIED_RELATIONS: Final[frozenset[str]] = frozenset(
    {
        "pg_authid",
        "pg_shadow",
        "pg_user_mapping",
        "pg_user_mappings",
        "pg_hba_file_rules",
        "pg_ident_file_mappings",
        "pg_file_settings",
        "pg_largeobject",
        "pg_largeobject_metadata",
        "pg_statistic",
        "pg_subscription",
    }
)

_WHITESPACE = frozenset(" \t\n\r\f\v")
_IDENT_START = frozenset(string.ascii_letters + "_")
_IDENT_CONT = frozenset(string.ascii_letters + string.digits + "_$")
_DIGITS = frozenset(string.digits)
_OPERATOR_CHARS = frozenset("+-*/<>=~!@#%^&|`?")
_SINGLE_PUNCT = frozenset("(),;[].")
_PREFIXED_STRING = frozenset("eEbBxXnN")
_PYFORMAT = re.compile(r"%\(([A-Za-z_][A-Za-z0-9_]{0,62})\)s")
_POSITIONAL = re.compile(r"\$([0-9]{1,5})(?![0-9A-Za-z_$])")
_DOLLAR_TAG = re.compile(r"\$(?:[A-Za-z_][A-Za-z0-9_]*)?\$")
_NUMBER = re.compile(
    r"0[xX][0-9a-fA-F_]+|0[oO][0-7_]+|0[bB][01_]+"
    r"|(?:[0-9][0-9_]*(?:\.[0-9_]*)?|\.[0-9][0-9_]*)(?:[eE][+-]?[0-9]+)?"
)


@dataclass(frozen=True, slots=True)
class SqlToken:
    """One significant lexical token (comments and whitespace are not tokens)."""

    kind: TokenKind
    text: str
    start: int
    end: int
    preceded_by_gap: bool

    @property
    def name(self) -> str:
        """Case-folded identifier value (unquoted or quoted), ``""`` for other tokens."""
        if self.kind == "ident":
            return self.text.lower()
        if self.kind == "qident":
            return unicodedata.normalize("NFKC", self.text[1:-1].replace('""', '"')).lower()
        return ""


def _deny(message: str, code: str, position: int | None = None) -> PolicyDeniedError:
    details: dict[str, Any] = {"reason": code}
    if position is not None:
        details["position"] = position
    return PolicyDeniedError(f"SQL rejected: {message}", details=details)


def _skip_block_comment(sql: str, start: int) -> int:
    depth = 0
    i, n = start, len(sql)
    while i < n:
        if sql.startswith("/*", i):
            depth += 1
            i += 2
        elif sql.startswith("*/", i):
            depth -= 1
            i += 2
            if depth == 0:
                return i
        else:
            i += 1
    raise _deny("unterminated block comment", "unterminated_comment", start)


def _line_comment_end(sql: str, start: int) -> int:
    ends = [pos for pos in (sql.find("\n", start), sql.find("\r", start)) if pos >= 0]
    return min(ends) if ends else len(sql)


def _scan_standard_string(sql: str, quote: int) -> int:
    i, n = quote + 1, len(sql)
    while i < n:
        char = sql[i]
        if char == "'":
            if i + 1 < n and sql[i + 1] == "'":
                i += 2
                continue
            return i + 1
        if char == "\\":
            raise _deny(
                "backslash inside a standard string literal is ambiguous (standard_conforming_strings); "
                "use an E'' literal or a parameter",
                "ambiguous_backslash",
                i,
            )
        i += 1
    raise _deny("unterminated string literal", "unterminated_string", quote)


def _scan_escape_string(sql: str, quote: int) -> int:
    i, n = quote + 1, len(sql)
    while i < n:
        char = sql[i]
        if char == "\\":
            i += 2
            continue
        if char == "'":
            if i + 1 < n and sql[i + 1] == "'":
                i += 2
                continue
            return i + 1
        i += 1
    raise _deny("unterminated string literal", "unterminated_string", quote)


def _scan_quoted_identifier(sql: str, quote: int) -> int:
    i, n = quote + 1, len(sql)
    while i < n:
        if sql[i] == '"':
            if i + 1 < n and sql[i + 1] == '"':
                i += 2
                continue
            if i == quote + 1:
                raise _deny("zero-length quoted identifier", "empty_identifier", quote)
            return i + 1
        i += 1
    raise _deny("unterminated quoted identifier", "unterminated_identifier", quote)


def tokenize(sql: str) -> list[SqlToken]:
    """Lex ``sql`` like the PostgreSQL scanner; raises ``PolicyDeniedError`` on unsafe/ambiguous input."""
    if not isinstance(sql, str):
        raise _deny("SQL must be text", "not_text")
    if len(sql) > MAX_SQL_LENGTH:
        raise _deny(f"SQL longer than {MAX_SQL_LENGTH} characters", "too_long")
    if "\x00" in sql:
        raise _deny("NUL byte in SQL", "nul_byte", sql.index("\x00"))
    tokens: list[SqlToken] = []
    i, n = 0, len(sql)
    gap = False
    while i < n:
        char = sql[i]
        if char in _WHITESPACE:
            i += 1
            gap = True
            continue
        if sql.startswith("--", i):
            i = _line_comment_end(sql, i)
            gap = True
            continue
        if sql.startswith("/*", i):
            i = _skip_block_comment(sql, i)
            gap = True
            continue
        start = i
        kind: TokenKind
        nxt = sql[i + 1] if i + 1 < n else ""
        if char == "'":
            i = _scan_standard_string(sql, i)
            kind = "string"
        elif char in _PREFIXED_STRING and nxt == "'":
            i = _scan_escape_string(sql, i + 1) if char in "eE" else _scan_standard_string(sql, i + 1)
            kind = "string"
        elif char in "uU" and nxt == "&" and i + 2 < n and sql[i + 2] in "'\"":
            raise _deny("U& unicode-escape literals and identifiers are not allowed", "unicode_escape", i)
        elif char == '"':
            i = _scan_quoted_identifier(sql, i)
            kind = "qident"
        elif char == "$":
            positional = _POSITIONAL.match(sql, i)
            if positional is not None:
                i = positional.end()
                kind = "param"
            else:
                tag = _DOLLAR_TAG.match(sql, i)
                if tag is None:
                    raise _deny("unexpected '$'", "unexpected_character", i)
                close = sql.find(tag.group(0), tag.end())
                if close < 0:
                    raise _deny("unterminated dollar-quoted string", "unterminated_string", i)
                i = close + len(tag.group(0))
                kind = "string"
        elif char in _IDENT_START:
            j = i + 1
            while j < n and sql[j] in _IDENT_CONT:
                j += 1
            i = j
            kind = "ident"
        elif char in _DIGITS or (char == "." and nxt in _DIGITS and nxt != ""):
            number = _NUMBER.match(sql, i)
            i = number.end() if number is not None and number.end() > i else i + 1
            kind = "number"
        elif char == "%" and (pyformat := _PYFORMAT.match(sql, i)) is not None:
            i = pyformat.end()
            kind = "param"
        elif char == ":":
            i += 2 if nxt == ":" else 1
            kind = "punct"
        elif char in _SINGLE_PUNCT:
            i += 1
            kind = "punct"
        elif char in _OPERATOR_CHARS:
            j = i
            while j < n and sql[j] in _OPERATOR_CHARS and not sql.startswith(("--", "/*"), j):
                j += 1
            i = j
            kind = "op"
        else:
            label = f"U+{ord(char):04X}"
            raise _deny(f"character {label} is not allowed outside literals", "unexpected_character", i)
        tokens.append(SqlToken(kind, sql[start:i], start, i, gap))
        gap = False
    return tokens


def _check_balanced(tokens: list[SqlToken]) -> None:
    stack: list[str] = []
    pairs = {")": "(", "]": "["}
    for token in tokens:
        if token.kind != "punct":
            continue
        if token.text in ("(", "["):
            stack.append(token.text)
        elif token.text in pairs:
            if not stack or stack.pop() != pairs[token.text]:
                raise _deny("unbalanced parentheses or brackets", "unbalanced", token.start)
    if stack:
        raise _deny("unbalanced parentheses or brackets", "unbalanced")


def _is_denied_name(name: str, *, call: bool) -> bool:
    if name in DENIED_FUNCTIONS or name in DENIED_RELATIONS:
        return True
    if any(name.endswith(suffix) for suffix in DENIED_FUNCTION_SUFFIXES):
        return True
    return call and any(name.startswith(prefix) for prefix in DENIED_FUNCTION_PREFIXES)


def _significant_statement(tokens: list[SqlToken]) -> list[SqlToken]:
    body = tokens[:-1] if tokens and tokens[-1].kind == "punct" and tokens[-1].text == ";" else tokens
    if not body:
        raise _deny("empty statement", "empty")
    for token in body:
        if token.kind == "punct" and token.text == ";":
            raise _deny("multiple statements are not allowed", "multiple_statements", token.start)
    return body


def _check_statement(body: list[SqlToken]) -> None:
    _check_balanced(body)
    first = next((t for t in body if not (t.kind == "punct" and t.text == "(")), None)
    if first is None or first.kind != "ident" or first.name not in ("select", "with"):
        raise _deny("only a read-only SELECT (optionally with WITH) is allowed", "not_select")
    for index, token in enumerate(body):
        following = body[index + 1] if index + 1 < len(body) else None
        if token.kind == "ident" and token.name in DENIED_KEYWORDS:
            raise _deny(f"forbidden keyword {token.name.upper()}", "forbidden_keyword", token.start)
        if (
            token.kind == "ident"
            and token.name == "for"
            and following is not None
            and following.kind == "ident"
            and following.name in LOCKING_WORDS
        ):
            raise _deny("row-locking clauses (FOR UPDATE/SHARE) are not allowed", "row_locking", token.start)
        if token.kind in ("ident", "qident"):
            is_call = following is not None and following.kind == "punct" and following.text == "("
            if _is_denied_name(token.name, call=is_call):
                raise _deny(f"forbidden function or relation {token.name!r}", "forbidden_function", token.start)


def _render(tokens: list[SqlToken]) -> str:
    parts: list[str] = []
    for index, token in enumerate(tokens):
        if index and token.preceded_by_gap:
            parts.append(" ")
        parts.append(token.text)
    return "".join(parts)


def validate_select(sql: str) -> str:
    """Validate a single read-only SELECT and return its normalized form.

    Normalization removes comments, collapses whitespace between tokens to one space and drops one
    trailing semicolon; tokens themselves (literals, identifiers, keyword case) are kept verbatim, so
    the normalized query is semantically identical to the input. Raises ``PolicyDeniedError``.
    """
    body = _significant_statement(tokenize(sql))
    _check_statement(body)
    return _render(body)


def is_read_only_select(sql: str) -> bool:
    """Boolean form of :func:`validate_select`."""
    try:
        validate_select(sql)
    except PolicyDeniedError:
        return False
    return True


def sql_parameter_names(sql: str) -> list[str]:
    """Names of ``%(name)s`` placeholders in order of first appearance (literals are not inspected)."""
    names: list[str] = []
    for token in tokenize(sql):
        if token.kind == "param" and token.text.startswith("%("):
            name = token.text[2:-2]
            if name not in names:
                names.append(name)
    return names


def to_numeric_params(sql: str, params: Mapping[str, Any]) -> tuple[str, list[Any]]:
    """Rewrite ``%(name)s`` placeholders to ``$n`` (asyncpg style) and return the positional arguments.

    The SQL is validated first. When the statement uses ``%(name)s`` placeholders, pyformat rules
    apply as in psycopg: ``%%`` anywhere (operators, string literals, quoted identifiers) is a
    literal ``%``. Mixing ``$n`` and ``%(name)s`` placeholders or referencing a missing parameter
    raises ``ValidationFailedError``.
    """
    normalized = validate_select(sql)
    tokens = _significant_statement(tokenize(normalized))
    order: list[str] = []
    rendered: list[SqlToken] = []
    has_positional = any(t.kind == "param" and t.text.startswith("$") for t in tokens)
    pyformat = any(t.kind == "param" and t.text.startswith("%(") for t in tokens)
    for token in tokens:
        if token.kind == "param" and token.text.startswith("%("):
            if has_positional:
                raise ValidationFailedError("SQL mixes $n and %(name)s placeholders")
            name = token.text[2:-2]
            if name not in params:
                raise ValidationFailedError(f"SQL parameter {name!r} has no value")
            if name not in order:
                order.append(name)
            token = SqlToken("param", f"${order.index(name) + 1}", token.start, token.end, token.preceded_by_gap)
        elif pyformat and token.kind in ("op", "string", "qident") and "%%" in token.text:
            token = SqlToken(token.kind, token.text.replace("%%", "%"), token.start, token.end, token.preceded_by_gap)
        rendered.append(token)
    return _render(rendered), [params[name] for name in order]
