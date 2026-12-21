# SPDX-License-Identifier: Apache-2.0
"""psql scripts for the disposable sandbox database: reset, fixture load and introspection.

Scripts are piped to ``psql`` on stdin inside the database container (``docker compose exec -T db
psql ...``). User-provided SQL is statically checked first (no psql meta-commands, no
``COPY ... PROGRAM``, no transaction control) because psql would otherwise interpret it.
Fixture load errors are reported as SQLSTATE + line only (``VERBOSITY sqlstate``) so that dataset
values never reach logs or exceptions.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from bugclone_runner.sqltext import check_script, single_statement

JSON_MARKER = "BCJSON:"
COUNTS_MARKER = "BCROWCOUNTS:"

_ERROR_LINE = re.compile(r"psql:<stdin>:(\d+):\s*ERROR:\s*([0-9A-Z]{5})")
_ERROR_ANY = re.compile(r"ERROR:\s*([0-9A-Z]{5})")

SQLSTATE_CLASSES = {
    "23505": "unique_violation",
    "23503": "foreign_key_violation",
    "23502": "not_null_violation",
    "23514": "check_violation",
    "23P01": "exclusion_violation",
    "23001": "restrict_violation",
    "40001": "serialization_failure",
    "40P01": "deadlock_detected",
    "57014": "query_canceled",
    "42601": "syntax_error",
    "42P01": "undefined_table",
    "42703": "undefined_column",
    "42804": "datatype_mismatch",
}


def sqlstate_class(code: str) -> str:
    if code in SQLSTATE_CLASSES:
        return SQLSTATE_CLASSES[code]
    prefix = code[:2]
    return {
        "22": "data_exception",
        "23": "integrity_constraint_violation",
        "42": "syntax_error_or_access_rule_violation",
        "53": "insufficient_resources",
        "08": "connection_exception",
    }.get(prefix, "sql_error")


def psql_argv(*, user: str, dbname: str, single_transaction: bool = True) -> list[str]:
    argv = [
        "psql",
        "-X",
        "-q",
        "-A",
        "-t",
        "-v",
        "ON_ERROR_STOP=1",
        "-P",
        "pager=off",
        "-U",
        user,
        "-d",
        dbname,
        # Script on stdin as a file: errors carry ``psql:<stdin>:<line>:`` and
        # --single-transaction is guaranteed to wrap it.
        "-f",
        "-",
    ]
    if single_transaction:
        argv.insert(1, "--single-transaction")
    return argv


_RESET_PREAMBLE = """\\set VERBOSITY sqlstate
DO $bc_reset$
DECLARE s record;
BEGIN
  FOR s IN SELECT nspname FROM pg_namespace
           WHERE nspname NOT IN ('pg_catalog', 'information_schema') AND nspname NOT LIKE 'pg\\_%'
  LOOP
    EXECUTE format('DROP SCHEMA %I CASCADE', s.nspname);
  END LOOP;
END
$bc_reset$;
CREATE SCHEMA public;
DO $bc_grant$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pg_database_owner') THEN
    EXECUTE 'ALTER SCHEMA public OWNER TO pg_database_owner';
  END IF;
  EXECUTE 'GRANT USAGE, CREATE ON SCHEMA public TO PUBLIC';
END
$bc_grant$;
SET search_path TO public;
"""


def reset_script(schema_sql: str) -> str:
    """Drop every user schema, recreate ``public`` and apply ``schema_sql`` (single transaction)."""
    check_script(schema_sql)
    return _RESET_PREAMBLE + schema_sql.rstrip() + "\n"


_ROW_COUNTS = (
    "SELECT 'BCROWCOUNTS:' || coalesce(json_object_agg(t.table_schema || '.' || t.table_name, "
    "(xpath('/row/c/text()', query_to_xml(format('SELECT count(*) AS c FROM %I.%I', t.table_schema, t.table_name), "
    "false, true, '')))[1]::text::bigint)::text, '{}') "
    "FROM information_schema.tables t WHERE t.table_type = 'BASE TABLE' "
    "AND t.table_schema NOT IN ('pg_catalog', 'information_schema');\n"
)

_LOAD_PREAMBLE = "\\set VERBOSITY sqlstate\nSET CONSTRAINTS ALL DEFERRED;\n"
LOAD_PREAMBLE_LINES = _LOAD_PREAMBLE.count("\n")


def load_script(fixture_sql: str) -> str:
    """Fixture load: deferred constraints, one transaction (psql ``--single-transaction``),
    followed by exact per-table row counts."""
    check_script(fixture_sql)
    body = fixture_sql.rstrip()
    if body and not body.endswith(";"):
        body += ";"
    return _LOAD_PREAMBLE + body + "\n" + _ROW_COUNTS


_OWN_TX_PREAMBLE = "\\set VERBOSITY sqlstate\n"
OWN_TX_PREAMBLE_LINES = _OWN_TX_PREAMBLE.count("\n")


def own_transaction_script(script_sql: str) -> str:
    """A script that manages its own transaction(s) - a rendered fixture or a reference ``seed.sql``
    with ``BEGIN; ... COMMIT;`` and ``setval`` - run as-is with ``ON_ERROR_STOP`` (never wrapped in
    ``--single-transaction`` a second time). Meta-commands and ``COPY ... PROGRAM`` stay rejected."""
    check_script(script_sql, allow_transaction_control=True)
    body = script_sql.rstrip()
    if body and not body.endswith(";"):
        body += ";"
    return _OWN_TX_PREAMBLE + body + "\n"


def row_counts_script() -> str:
    """Exact per-table row counts of every user table (one ``BCROWCOUNTS:`` JSON object)."""
    return "\\set VERBOSITY sqlstate\nBEGIN READ ONLY;\n" + _ROW_COUNTS + "ROLLBACK;\n"


def query_script(query: str, *, statement_timeout_ms: int = 30_000) -> str:
    """Read-only query returning its rows as one JSON array after :data:`JSON_MARKER`."""
    check_script(query, allow_transaction_control=False)
    inner = single_statement(query)
    return (
        "\\set VERBOSITY sqlstate\n"
        "BEGIN READ ONLY;\n"
        f"SET LOCAL statement_timeout = {int(statement_timeout_ms)};\n"
        f"SELECT '{JSON_MARKER}' || coalesce(json_agg(row_to_json(bc_q))::text, '[]') FROM (\n{inner}\n) AS bc_q;\n"
        "ROLLBACK;\n"
    )


@dataclass
class PsqlError:
    sqlstate: str | None
    line: int | None
    error_class: str


def parse_psql_error(stderr: str, *, line_offset: int = 0) -> PsqlError:
    m = _ERROR_LINE.search(stderr)
    if m:
        line = int(m.group(1)) - line_offset
        code = m.group(2)
        return PsqlError(sqlstate=code, line=line if line > 0 else None, error_class=sqlstate_class(code))
    m2 = _ERROR_ANY.search(stderr)
    if m2:
        return PsqlError(sqlstate=m2.group(1), line=None, error_class=sqlstate_class(m2.group(1)))
    return PsqlError(sqlstate=None, line=None, error_class="psql_failed")


def parse_marker_json(stdout: str, marker: str) -> Any:
    """JSON value printed after ``marker`` (the remainder of the output; psql may wrap long values)."""
    idx = stdout.find(marker)
    if idx < 0:
        raise ValueError("marker not found in psql output")
    return json.loads(stdout[idx + len(marker) :].strip())


# Built-in catalog introspection: one JSON object per row with a ``kind`` discriminator.
INTROSPECTION_QUERY = r"""
SELECT r FROM (
  SELECT json_build_object(
    'kind', 'column', 'schema', c.table_schema, 'table', c.table_name, 'name', c.column_name,
    'position', c.ordinal_position, 'data_type', c.data_type, 'udt_name', c.udt_name,
    'nullable', c.is_nullable = 'YES', 'default', c.column_default,
    'is_identity', c.is_identity = 'YES', 'identity_generation', c.identity_generation,
    'is_generated', c.is_generated <> 'NEVER', 'generation_expression', c.generation_expression,
    'max_length', c.character_maximum_length, 'numeric_precision', c.numeric_precision,
    'numeric_scale', c.numeric_scale) AS r, 1 AS ord, c.table_schema AS s, c.table_name AS t, c.ordinal_position AS p
  FROM information_schema.columns c
  JOIN information_schema.tables tb ON tb.table_schema = c.table_schema AND tb.table_name = c.table_name
  WHERE tb.table_type = 'BASE TABLE' AND c.table_schema NOT IN ('pg_catalog', 'information_schema')
  UNION ALL
  SELECT json_build_object(
    'kind', 'constraint', 'schema', n.nspname, 'table', cl.relname, 'name', con.conname,
    'constraint_type', CASE con.contype WHEN 'p' THEN 'primary_key' WHEN 'f' THEN 'foreign_key'
      WHEN 'u' THEN 'unique' WHEN 'c' THEN 'check' WHEN 'x' THEN 'exclusion' ELSE con.contype::text END,
    'columns', (SELECT json_agg(a.attname ORDER BY k.ord) FROM unnest(con.conkey) WITH ORDINALITY AS k(attnum, ord)
                JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum),
    'ref_schema', rn.nspname, 'ref_table', rcl.relname,
    'ref_columns', (SELECT json_agg(a.attname ORDER BY k.ord) FROM unnest(con.confkey) WITH ORDINALITY AS k(attnum, ord)
                    JOIN pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = k.attnum),
    'on_delete', con.confdeltype, 'on_update', con.confupdtype,
    'deferrable', con.condeferrable, 'initially_deferred', con.condeferred,
    'definition', pg_get_constraintdef(con.oid)), 2, n.nspname, cl.relname, 0
  FROM pg_constraint con
  JOIN pg_class cl ON cl.oid = con.conrelid
  JOIN pg_namespace n ON n.oid = cl.relnamespace
  LEFT JOIN pg_class rcl ON rcl.oid = con.confrelid
  LEFT JOIN pg_namespace rn ON rn.oid = rcl.relnamespace
  WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname NOT LIKE 'pg\_%'
  UNION ALL
  SELECT json_build_object('kind', 'index', 'schema', n.nspname, 'table', cl.relname, 'name', ic.relname,
    'unique', ix.indisunique, 'primary', ix.indisprimary, 'definition', pg_get_indexdef(ix.indexrelid)),
    3, n.nspname, cl.relname, 0
  FROM pg_index ix
  JOIN pg_class cl ON cl.oid = ix.indrelid
  JOIN pg_class ic ON ic.oid = ix.indexrelid
  JOIN pg_namespace n ON n.oid = cl.relnamespace
  WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname NOT LIKE 'pg\_%'
  UNION ALL
  SELECT json_build_object('kind', 'enum', 'schema', n.nspname, 'name', t.typname,
    'values', (SELECT json_agg(e.enumlabel ORDER BY e.enumsortorder) FROM pg_enum e WHERE e.enumtypid = t.oid)),
    4, n.nspname, t.typname, 0
  FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
  WHERE t.typtype = 'e' AND n.nspname NOT IN ('pg_catalog', 'information_schema')
  UNION ALL
  SELECT json_build_object('kind', 'sequence', 'schema', s.schemaname, 'name', s.sequencename,
    'data_type', s.data_type::text, 'start_value', s.start_value, 'increment_by', s.increment_by,
    'min_value', s.min_value, 'max_value', s.max_value, 'owned_by', (
      SELECT json_build_object('table', tc.relname, 'column', a.attname)
      FROM pg_depend d JOIN pg_class sc ON sc.oid = d.objid
      JOIN pg_namespace sn ON sn.oid = sc.relnamespace
      JOIN pg_class tc ON tc.oid = d.refobjid
      JOIN pg_attribute a ON a.attrelid = d.refobjid AND a.attnum = d.refobjsubid
      WHERE d.classid = 'pg_class'::regclass AND d.refclassid = 'pg_class'::regclass AND d.deptype IN ('a', 'i')
        AND sc.relname = s.sequencename AND sn.nspname = s.schemaname LIMIT 1)),
    5, s.schemaname, s.sequencename, 0
  FROM pg_sequences s WHERE s.schemaname NOT IN ('pg_catalog', 'information_schema')
  UNION ALL
  SELECT json_build_object('kind', 'trigger', 'schema', n.nspname, 'table', cl.relname, 'name', tg.tgname,
    'definition', pg_get_triggerdef(tg.oid)), 6, n.nspname, cl.relname, 0
  FROM pg_trigger tg JOIN pg_class cl ON cl.oid = tg.tgrelid JOIN pg_namespace n ON n.oid = cl.relnamespace
  WHERE NOT tg.tgisinternal AND n.nspname NOT IN ('pg_catalog', 'information_schema')
  UNION ALL
  SELECT json_build_object('kind', 'extension', 'name', e.extname, 'version', e.extversion), 7, '', e.extname, 0
  FROM pg_extension e WHERE e.extname <> 'plpgsql'
) AS catalog
ORDER BY ord, s, t, p
"""
