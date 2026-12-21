# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import pytest

from bugclone_runner.postgres import (
    COUNTS_MARKER,
    INTROSPECTION_QUERY,
    JSON_MARKER,
    LOAD_PREAMBLE_LINES,
    load_script,
    parse_marker_json,
    parse_psql_error,
    psql_argv,
    query_script,
    reset_script,
)
from bugclone_runner.sqltext import (
    SqlTextError,
    check_script,
    code_only,
    single_statement,
    statements,
    to_psycopg,
)


@pytest.mark.req("FR-11", "TH-02")
@pytest.mark.parametrize(
    "sql",
    [
        "\\! rm -rf /",
        "SELECT 1;\n\\copy t FROM '/etc/passwd'",
        "INSERT INTO t VALUES (1); \\i /etc/shadow",
        "COPY t FROM PROGRAM 'curl http://x'",
        "copy t to program 'sh'",
    ],
)
def test_dangerous_scripts_rejected(sql: str) -> None:
    with pytest.raises(SqlTextError):
        check_script(sql)


@pytest.mark.req("FR-11", "FR-28")
@pytest.mark.parametrize(
    "sql", ["BEGIN;", "COMMIT", "rollback;", "START TRANSACTION", "END;", "PREPARE TRANSACTION 'x'"]
)
def test_transaction_control_reserved_for_runner(sql: str) -> None:
    with pytest.raises(SqlTextError):
        check_script(sql)
    check_script(sql, allow_transaction_control=True)


@pytest.mark.req("FR-11")
@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO t(v) VALUES ('back\\slash');",
        "INSERT INTO t(v) VALUES (E'tab\\t');",
        "SELECT $$ \\! not a command $$;",
        "SELECT $fn$ COPY x FROM PROGRAM 'y' $fn$;",
        "-- \\! comment only\nSELECT 1;",
        "/* nested /* \\! */ still comment */ SELECT 1;",
        'SELECT "weird\\name" FROM t;',
        "COPY t FROM STDIN;",
    ],
)
def test_backslashes_and_keywords_inside_literals_are_fine(sql: str) -> None:
    check_script(sql)


@pytest.mark.req("FR-11")
def test_lexer_segments() -> None:
    sql = "SELECT 'a;b', $$c;d$$ -- e;f\n; SELECT 2"
    assert code_only(sql).count(";") == 1
    assert len(statements(sql)) == 2
    assert statements(sql)[1] == "SELECT 2"
    assert statements("  ;; ") == []


@pytest.mark.req("FR-11")
def test_single_statement() -> None:
    assert single_statement("SELECT 1;").strip() == "SELECT 1"
    assert single_statement("SELECT ';'").strip() == "SELECT ';'"
    with pytest.raises(SqlTextError):
        single_statement("SELECT 1; SELECT 2")
    with pytest.raises(SqlTextError):
        single_statement("-- nothing")


@pytest.mark.req("FR-21")
def test_to_psycopg_placeholders() -> None:
    sql = "SELECT * FROM t WHERE id = :id AND v LIKE 'a%' AND x::int > :n AND s = ':id'"
    out = to_psycopg(sql, {"id": 1, "n": 2})
    assert out == "SELECT * FROM t WHERE id = %(id)s AND v LIKE 'a%%' AND x::int > %(n)s AND s = ':id'"
    assert to_psycopg("SELECT 'a%' WHERE x = :y", {}) == "SELECT 'a%' WHERE x = :y"
    assert to_psycopg("SELECT %(y)s", {"y": 1}) == "SELECT %(y)s"
    assert to_psycopg("SELECT :unknown", {"y": 1}) == "SELECT :unknown"


@pytest.mark.req("FR-28")
def test_psql_argv() -> None:
    argv = psql_argv(user="u", dbname="d")
    assert argv[:2] == ["psql", "--single-transaction"]
    assert "ON_ERROR_STOP=1" in argv
    assert "-X" in argv
    assert "--single-transaction" not in psql_argv(user="u", dbname="d", single_transaction=False)


@pytest.mark.req("FR-28", "T-07")
def test_load_script_defers_constraints_and_counts_rows() -> None:
    script = load_script("INSERT INTO a VALUES (1)")
    lines = script.splitlines()
    assert lines[0] == "\\set VERBOSITY sqlstate"
    assert lines[1] == "SET CONSTRAINTS ALL DEFERRED;"
    assert lines[LOAD_PREAMBLE_LINES] == "INSERT INTO a VALUES (1);"
    assert COUNTS_MARKER in script
    with pytest.raises(SqlTextError):
        load_script("BEGIN; INSERT INTO a VALUES (1); COMMIT;")


@pytest.mark.req("FR-28")
def test_reset_script_drops_user_schemas() -> None:
    script = reset_script("CREATE TABLE a(id int primary key);")
    assert "DROP SCHEMA %I CASCADE" in script
    assert "CREATE SCHEMA public;" in script
    assert script.rstrip().endswith("CREATE TABLE a(id int primary key);")
    with pytest.raises(SqlTextError):
        reset_script("\\! id")


@pytest.mark.req("FR-27")
def test_query_script_is_read_only() -> None:
    script = query_script("SELECT 1 AS x;", statement_timeout_ms=1234)
    assert "BEGIN READ ONLY;" in script
    assert "SET LOCAL statement_timeout = 1234;" in script
    assert script.rstrip().endswith("ROLLBACK;")
    assert JSON_MARKER in script
    with pytest.raises(SqlTextError):
        query_script("SELECT 1; DROP TABLE x")
    query_script(INTROSPECTION_QUERY)


@pytest.mark.req("FR-28", "TH-13")
def test_parse_psql_error_reports_sqlstate_and_line_only() -> None:
    stderr = "psql:<stdin>:7: ERROR:  23503\n"
    err = parse_psql_error(stderr, line_offset=2)
    assert (err.sqlstate, err.line, err.error_class) == ("23503", 5, "foreign_key_violation")
    assert parse_psql_error("ERROR:  22P02").error_class == "data_exception"
    assert parse_psql_error("could not connect").error_class == "psql_failed"


@pytest.mark.req("FR-27")
def test_parse_marker_json() -> None:
    assert parse_marker_json('noise\nBCJSON:[{"a": 1}]\n', JSON_MARKER) == [{"a": 1}]
    with pytest.raises(ValueError):
        parse_marker_json("nothing", JSON_MARKER)
