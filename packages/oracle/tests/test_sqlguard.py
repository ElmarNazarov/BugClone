# SPDX-License-Identifier: Apache-2.0
"""SQL guard: exactly one read-only SELECT (Master §6.4 SQL observations; threat TH-16)."""

from __future__ import annotations

import pytest

from bugclone_domain.errors import PolicyDeniedError, ValidationFailedError
from bugclone_oracle import is_read_only_select, sql_parameter_names, to_numeric_params, validate_select
from bugclone_oracle.sqlguard import MAX_SQL_LENGTH

pytestmark = pytest.mark.security


def _reason(sql: str) -> str:
    with pytest.raises(PolicyDeniedError) as info:
        validate_select(sql)
    assert info.value.message.startswith("SQL rejected: ")
    return str(info.value.details["reason"])


@pytest.mark.req("FR-21", "TH-16")
@pytest.mark.parametrize(
    ("sql", "normalized"),
    [
        ("SELECT 1", "SELECT 1"),
        ("select count(*) as n from orders", "select count(*) as n from orders"),
        ("  SELECT\n\tid ,  total\nFROM orders  ", "SELECT id , total FROM orders"),
        ("SELECT id FROM orders;", "SELECT id FROM orders"),
        ("SELECT id FROM orders ; ", "SELECT id FROM orders"),
        ("/* lead */ SELECT 1 -- trailing", "SELECT 1"),
        ("SELECT /* a /* nested */ comment */ 1", "SELECT 1"),
        ("SELECT a FROM t WHERE b = %(b)s", "SELECT a FROM t WHERE b = %(b)s"),
        ("WITH x AS (SELECT 1 AS v) SELECT v FROM x", "WITH x AS (SELECT 1 AS v) SELECT v FROM x"),
        ("(SELECT 1) UNION ALL (SELECT 2)", "(SELECT 1) UNION ALL (SELECT 2)"),
        ("SELECT 'it''s; DROP TABLE t' AS s", "SELECT 'it''s; DROP TABLE t' AS s"),
        ("SELECT $$ ; DELETE FROM t $$ AS s", "SELECT $$ ; DELETE FROM t $$ AS s"),
        ("SELECT $tag$x$tag$", "SELECT $tag$x$tag$"),
        ("SELECT E'a\\'b' AS s", "SELECT E'a\\'b' AS s"),
        ("SELECT 'привет' AS greeting", "SELECT 'привет' AS greeting"),
        ('SELECT "delete", "update" FROM "audit log"', 'SELECT "delete", "update" FROM "audit log"'),
        ("SELECT a::int, b->>'k', c @> '{}' FROM t", "SELECT a::int, b->>'k', c @> '{}' FROM t"),
        ("SELECT arr[1] FROM t", "SELECT arr[1] FROM t"),
        ("SELECT lower(name), coalesce(x, 0) FROM t", "SELECT lower(name), coalesce(x, 0) FROM t"),
        ("SELECT lo_col FROM t", "SELECT lo_col FROM t"),
        ("SELECT * FROM t ORDER BY a FOR READ ONLY", "SELECT * FROM t ORDER BY a FOR READ ONLY"),
        ("SELECT 1.5e3, .5, 0x1F", "SELECT 1.5e3, .5, 0x1F"),
    ],
)
def test_accepts_read_only_selects(sql: str, normalized: str) -> None:
    assert validate_select(sql) == normalized
    assert is_read_only_select(sql)


@pytest.mark.req("FR-21", "TH-16")
def test_normalization_is_idempotent() -> None:
    sql = "/* c */ SELECT\n  a,\n  b -- x\nFROM t WHERE c = 'a  b' ;"
    once = validate_select(sql)
    assert validate_select(once) == once
    assert once == "SELECT a, b FROM t WHERE c = 'a  b'"


@pytest.mark.req("FR-21", "TH-16")
@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        # statement type
        ("DELETE FROM orders", "not_select"),
        ("UPDATE orders SET total = 0", "not_select"),
        ("INSERT INTO t VALUES (1)", "not_select"),
        ("TRUNCATE orders", "not_select"),
        ("DROP TABLE orders", "not_select"),
        ("COPY (SELECT 1) TO PROGRAM 'id'", "not_select"),
        ("EXPLAIN ANALYZE DELETE FROM t", "not_select"),
        ("VALUES (1)", "not_select"),
        ("TABLE orders", "not_select"),
        ("SET statement_timeout = 0", "not_select"),
        ("", "empty"),
        ("  -- only a comment\n", "empty"),
        (";", "empty"),
        # multiple statements
        ("SELECT 1; DELETE FROM orders", "multiple_statements"),
        ("SELECT 1;;", "multiple_statements"),
        ("SELECT 1; SELECT 2", "multiple_statements"),
        ("SELECT 1 /* ; */ ; SELECT pg_sleep(1)", "multiple_statements"),
        # data-modifying CTEs and SELECT INTO
        ("WITH d AS (DELETE FROM t RETURNING *) SELECT * FROM d", "forbidden_keyword"),
        ("WITH u AS (UPDATE t SET a = 1 RETURNING a) SELECT a FROM u", "forbidden_keyword"),
        ("WITH i AS (INSERT INTO t VALUES (1) RETURNING 1) SELECT 1", "forbidden_keyword"),
        ("WITH x AS (SELECT 1) DELETE FROM t", "forbidden_keyword"),
        ("WITH x AS (SELECT 1) MERGE INTO t USING x ON true WHEN MATCHED THEN DELETE", "forbidden_keyword"),
        ("SELECT * INTO copy_of_orders FROM orders", "forbidden_keyword"),
        ("SELECT 1 INTO TEMP t", "forbidden_keyword"),
        # row locking
        ("SELECT * FROM t FOR UPDATE", "row_locking"),
        ("SELECT * FROM t FOR NO KEY UPDATE", "row_locking"),
        ("SELECT * FROM t FOR SHARE", "row_locking"),
        ("SELECT * FROM t FOR KEY SHARE SKIP LOCKED", "row_locking"),
        ("SELECT * FROM t for /* x */ update", "row_locking"),
        # dangerous functions and relations
        ("SELECT pg_sleep(10)", "forbidden_function"),
        ("SELECT pg_catalog.pg_sleep(10)", "forbidden_function"),
        ('SELECT "pg_sleep"(10)', "forbidden_function"),
        ('SELECT "PG_SLEEP"(10)', "forbidden_function"),
        ("SELECT pg_sleep /* gap */ (10)", "forbidden_function"),
        ("SELECT pg_sleep_for('1 minute')", "forbidden_function"),
        ("SELECT pg_read_file('/etc/passwd')", "forbidden_function"),
        ("SELECT pg_read_binary_file('/etc/passwd')", "forbidden_function"),
        ("SELECT pg_ls_dir('.')", "forbidden_function"),
        ("SELECT lo_import('/etc/passwd')", "forbidden_function"),
        ("SELECT lo_export(1, '/tmp/x')", "forbidden_function"),
        ("SELECT dblink('host=evil', 'SELECT 1')", "forbidden_function"),
        ("SELECT dblink_exec('DELETE FROM t')", "forbidden_function"),
        ("SELECT set_config('statement_timeout', '0', false)", "forbidden_function"),
        ("SELECT current_setting('data_directory')", "forbidden_function"),
        ("SELECT pg_terminate_backend(1)", "forbidden_function"),
        ("SELECT pg_cancel_backend(1)", "forbidden_function"),
        ("SELECT pg_advisory_lock(1)", "forbidden_function"),
        ("SELECT nextval('orders_id_seq')", "forbidden_function"),
        ("SELECT setval('orders_id_seq', 1)", "forbidden_function"),
        ("SELECT query_to_xml('DELETE FROM t', true, true, '')", "forbidden_function"),
        ("SELECT pg_notify('c', 'x')", "forbidden_function"),
        ("SELECT * FROM pg_authid", "forbidden_function"),
        ("SELECT * FROM pg_catalog.pg_shadow", "forbidden_function"),
        ("SELECT * FROM pg_file_settings", "forbidden_function"),
        ("SELECT txid_current()", "forbidden_function"),
        # case tricks
        ("sElEcT 1; dElEtE FROM t", "multiple_statements"),
        ("SeLeCt * FrOm t FoR uPdAtE", "row_locking"),
        ("WITH d AS (DeLeTe FROM t RETURNING 1) SELECT 1", "forbidden_keyword"),
        # unicode and lexical tricks
        ("SELECT 1\uff1bDELETE FROM t", "unexpected_character"),  # fullwidth semicolon
        ("\uff33\uff25\uff2c\uff25\uff23\uff34 1", "unexpected_character"),  # fullwidth SELECT
        ("\u0455elect 1", "unexpected_character"),  # Cyrillic dze homoglyph
        ("SELECT 1​", "unexpected_character"),
        ("SELECT 1 \\g", "unexpected_character"),
        ('SELECT U&"\\0070g_sleep"(1)', "unicode_escape"),
        ("SELECT U&'\\0041'", "unicode_escape"),
        ("SELECT 'a\\'; DELETE FROM t; --'", "ambiguous_backslash"),
        ("SELECT 'unterminated", "unterminated_string"),
        ("SELECT $$unterminated", "unterminated_string"),
        ("SELECT 1 /* unterminated", "unterminated_comment"),
        ("SELECT 1 /* /* nested */", "unterminated_comment"),
        ('SELECT "" FROM t', "empty_identifier"),
        ('SELECT "unterminated FROM t', "unterminated_identifier"),
        ("SELECT (1", "unbalanced"),
        ("SELECT 1)", "unbalanced"),
        ("SELECT 1\x00; DELETE FROM t", "nul_byte"),
        # other forbidden keywords
        ("SELECT 1 RETURNING 1", "forbidden_keyword"),
        ("SELECT 1 LOCK", "forbidden_keyword"),
        ("SELECT * FROM t WHERE EXECUTE IS NULL", "forbidden_keyword"),
    ],
)
def test_rejects_unsafe_sql(sql: str, reason: str) -> None:
    assert _reason(sql) == reason
    assert not is_read_only_select(sql)


@pytest.mark.req("FR-21", "TH-16")
def test_rejects_oversized_and_non_text_sql() -> None:
    assert _reason("SELECT " + "1" * MAX_SQL_LENGTH) == "too_long"
    assert _reason(b"SELECT 1") == "not_text"  # type: ignore[arg-type]


@pytest.mark.req("FR-21", "TH-16", "NFR-20")
def test_denial_does_not_echo_sql_literals() -> None:
    secret = "s3cr3t-value-from-fixture"
    with pytest.raises(PolicyDeniedError) as info:
        validate_select(f"SELECT '{secret}'; DELETE FROM t")
    assert secret not in info.value.message
    assert secret not in repr(info.value.details)
    assert info.value.details == {"reason": "multiple_statements", "position": len("SELECT ''") + len(secret)}


@pytest.mark.req("FR-21")
def test_parameter_helpers() -> None:
    sql = "SELECT a FROM t WHERE b = %(b)s AND c = %(c)s OR d = %(b)s AND e LIKE 'x%%'"
    assert sql_parameter_names(sql) == ["b", "c"]
    rewritten, args = to_numeric_params(sql, {"b": 1, "c": "two", "unused": 3})
    assert rewritten == "SELECT a FROM t WHERE b = $1 AND c = $2 OR d = $1 AND e LIKE 'x%'"
    assert args == [1, "two"]
    assert to_numeric_params("SELECT a FROM t WHERE b LIKE 'x%'", {}) == ("SELECT a FROM t WHERE b LIKE 'x%'", [])
    assert to_numeric_params("SELECT 5 %% 2 + %(x)s", {"x": 1}) == ("SELECT 5 % 2 + $1", [1])


@pytest.mark.req("FR-21")
def test_parameter_helper_errors() -> None:
    with pytest.raises(ValidationFailedError):
        to_numeric_params("SELECT a FROM t WHERE b = %(b)s", {})
    with pytest.raises(ValidationFailedError):
        to_numeric_params("SELECT a FROM t WHERE b = %(b)s AND c = $1", {"b": 1})
    with pytest.raises(PolicyDeniedError):
        to_numeric_params("DELETE FROM t WHERE b = %(b)s", {"b": 1})
