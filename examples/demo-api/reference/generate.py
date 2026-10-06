"""Deterministic generator of the Demo API (invoicing) reference dataset (fictional data only).

Writes, next to this script:

* ``dataset-schema.json`` - DatasetSchema (bugclone.dataset-schema.v1) mirroring ../schema.sql
* ``fixture.json``        - Fixture (bugclone.fixture.v1), about 1000 rows
* ``seed.sql``            - the same rows as INSERT statements (manual ``docker compose`` runs)
* ``trigger.json``        - ScopedPredicate list describing the single bug trigger

Exactly one row triggers the planted defect: line 2 of invoice 2077 has a NULL ``discount_cents``.
Every other line has an explicit discount (0 or a positive amount below the line amount).
``--check`` verifies the committed files are byte-identical (T-09).

Standard library only; run with ``python reference/generate.py [--check]``.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

SEED = 20260418
TRIGGER_INVOICE_ID = 2077
TRIGGER_LINE_NO = 2
GENERATOR_VERSION = "demo-api/1"

COMPANY_A = [
    "Aurora",
    "Basalt",
    "Cedar",
    "Delta",
    "Evergreen",
    "Falcon",
    "Glacier",
    "Heron",
    "Iris",
    "Jasper",
    "Kelp",
    "Lagoon",
    "Meadow",
    "Nova",
    "Orchid",
    "Pebble",
]
COMPANY_B = ["Labs", "Studios", "Logistics", "Foods", "Textiles", "Robotics", "Ceramics", "Analytics"]
COUNTRIES = ["DE", "FR", "NL", "ES", "IT", "PL", "SE", "PT"]
SERVICES = [
    "Consulting hour",
    "Support plan",
    "Fictional widget",
    "Shipping fee",
    "Setup package",
    "Training seat",
    "Storage unit",
    "Licence seat",
    "Maintenance visit",
    "Design review",
]


# ----------------------------------------------------------------------------------- schema IR
def col(
    name: str,
    kind: str,
    db_type: str,
    *,
    nullable: bool = False,
    default: str = "none",
    sensitive: bool = False,
    **type_extra: Any,
) -> dict[str, Any]:
    return {
        "name": name,
        "type": {"kind": kind, "db_type": db_type, **type_extra},
        "nullable": nullable,
        "default": default,
        "sensitive": sensitive,
    }


def cmp_check(name: str, table: str, column: str, op: str, value: Any, expression: str) -> dict[str, Any]:
    return {
        "name": name,
        "expression": expression,
        "predicate": {
            "kind": "cmp",
            "left": {"kind": "col", "table": table, "column": column},
            "op": op,
            "right": {"kind": "lit", "value": value},
        },
        "supported": True,
    }


def opaque_check(name: str, expression: str) -> dict[str, Any]:
    """Kept as opaque SQL text: numeric (string-encoded) comparisons are not evaluated by the engine."""
    return {"name": name, "expression": expression, "predicate": None, "supported": False}


def in_check(name: str, table: str, column: str, values: list[str]) -> dict[str, Any]:
    quoted = ", ".join(f"'{v}'" for v in values)
    return {
        "name": name,
        "expression": f"{column} IN ({quoted})",
        "predicate": {"kind": "in", "expr": {"kind": "col", "table": table, "column": column}, "values": values},
        "supported": True,
    }


def regex_check(name: str, table: str, column: str, pattern: str) -> dict[str, Any]:
    return {
        "name": name,
        "expression": f"{column} ~ '{pattern}'",
        "predicate": {
            "kind": "regex",
            "expr": {"kind": "col", "table": table, "column": column},
            "pattern": pattern,
            "max_length": 2,
        },
        "supported": True,
    }


def dataset_schema() -> dict[str, Any]:
    lines = "public.invoice_lines"
    return {
        "schema_version": "bugclone.dataset-schema.v1",
        "engine": "postgresql",
        "tables": [
            {
                "name": "public.customers",
                "columns": [
                    col("id", "integer", "integer"),
                    col("name", "text", "text"),
                    col("country_code", "char", "character(2)", length=2),
                ],
                "primary_key": ["id"],
                "uniques": [],
                "foreign_keys": [],
                "checks": [
                    regex_check("customers_country_code_check", "public.customers", "country_code", "^[A-Z]{2}$")
                ],
            },
            {
                "name": "public.invoices",
                "columns": [
                    col("id", "integer", "integer", default="identity"),
                    col("customer_id", "integer", "integer"),
                    col("number", "text", "text"),
                    col("issued_on", "date", "date"),
                    {**col("currency", "char", "character(3)", default="literal", length=3), "default_literal": "EUR"},
                    col("status", "text", "text"),
                ],
                "primary_key": ["id"],
                "uniques": [{"name": "invoices_number_key", "columns": ["number"]}],
                "foreign_keys": [
                    {
                        "name": "invoices_customer_id_fkey",
                        "columns": ["customer_id"],
                        "ref_table": "public.customers",
                        "ref_columns": ["id"],
                    },
                ],
                "checks": [
                    in_check("invoices_status_check", "public.invoices", "status", ["draft", "issued", "paid", "void"])
                ],
            },
            {
                "name": lines,
                "columns": [
                    col("id", "integer", "integer", default="identity"),
                    col("invoice_id", "integer", "integer"),
                    col("line_no", "integer", "integer"),
                    col("description", "text", "text"),
                    col("quantity", "integer", "integer"),
                    col("unit_price_cents", "bigint", "bigint"),
                    col("discount_cents", "bigint", "bigint", nullable=True),
                ],
                "primary_key": ["id"],
                "uniques": [{"name": "invoice_lines_invoice_id_line_no_key", "columns": ["invoice_id", "line_no"]}],
                "foreign_keys": [
                    {
                        "name": "invoice_lines_invoice_id_fkey",
                        "columns": ["invoice_id"],
                        "ref_table": "public.invoices",
                        "ref_columns": ["id"],
                        "on_delete": "CASCADE",
                    },
                ],
                "checks": [
                    cmp_check("invoice_lines_quantity_check", lines, "quantity", "gt", 0, "quantity > 0"),
                    cmp_check(
                        "invoice_lines_unit_price_cents_check",
                        lines,
                        "unit_price_cents",
                        "ge",
                        0,
                        "unit_price_cents >= 0",
                    ),
                    cmp_check(
                        "invoice_lines_discount_cents_check", lines, "discount_cents", "ge", 0, "discount_cents >= 0"
                    ),
                ],
            },
        ],
        "unsupported": [],
    }


IDENTITY_COLUMNS = [("public.invoices", "id"), ("public.invoice_lines", "id")]


def trigger_predicates() -> list[dict[str, Any]]:
    return [
        {
            "id": "null-discount-trigger",
            "scope_table": "public.invoice_lines",
            "quantifier": "exists",
            "description": "an invoice line whose discount is NULL (no discount recorded)",
            "predicate": {
                "kind": "is_null",
                "expr": {"kind": "col", "table": "public.invoice_lines", "column": "discount_cents"},
            },
            "negate": False,
        }
    ]


# ----------------------------------------------------------------------------------- rows
def generate(seed: int = SEED) -> dict[str, list[dict[str, Any]]]:
    rng = random.Random(seed)  # noqa: S311 - reproducible fictional data, not security-relevant
    customers = [
        {
            "id": cid,
            "name": f"{rng.choice(COMPANY_A)} {rng.choice(COMPANY_B)} {cid:03d}",
            "country_code": rng.choice(COUNTRIES),
        }
        for cid in range(1, 81)
    ]
    invoices: list[dict[str, Any]] = []
    lines: list[dict[str, Any]] = []
    start = date(2026, 2, 2)
    for iid in range(2001, 2251):
        issued = start + timedelta(days=rng.randint(0, 200))
        status = rng.choices(["draft", "issued", "paid", "void"], weights=[15, 35, 45, 5])[0]
        if iid == TRIGGER_INVOICE_ID:
            status = "issued"
        invoices.append(
            {
                "id": iid,
                "customer_id": rng.randint(1, 80),
                "number": f"INV-2026-{iid:05d}",
                "issued_on": issued.isoformat(),
                "currency": "EUR",
                "status": status,
            }
        )
        count = 3 if iid == TRIGGER_INVOICE_ID else rng.randint(1, 5)
        for line_no in range(1, count + 1):
            quantity = rng.randint(1, 20)
            price = rng.randint(100, 250_000)
            amount = quantity * price
            discount: int | None = 0 if rng.random() < 0.7 else rng.randint(1, amount // 4)
            if iid == TRIGGER_INVOICE_ID and line_no == TRIGGER_LINE_NO:
                discount = None
            lines.append(
                {
                    "id": len(lines) + 1,
                    "invoice_id": iid,
                    "line_no": line_no,
                    "description": rng.choice(SERVICES),
                    "quantity": quantity,
                    "unit_price_cents": price,
                    "discount_cents": discount,
                }
            )
    return {"public.customers": customers, "public.invoices": invoices, "public.invoice_lines": lines}


# ----------------------------------------------------------------------------------- writers
def sql_literal(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    return "'" + str(value).replace("'", "''") + "'"


def render_fixture(tables: dict[str, list[dict[str, Any]]]) -> str:
    out = ["{", '  "schema_version": "bugclone.fixture.v1",', '  "tables": {']
    names = list(tables)
    for i, name in enumerate(names):
        rows = tables[name]
        out.append(f"    {json.dumps(name)}: [")
        for j, row in enumerate(rows):
            sep = "," if j < len(rows) - 1 else ""
            out.append("      " + json.dumps(row, ensure_ascii=False) + sep)
        out.append("    ]" + ("," if i < len(names) - 1 else ""))
    out += ["  }", "}"]
    return "\n".join(out) + "\n"


def render_seed_sql(schema: dict[str, Any], tables: dict[str, list[dict[str, Any]]], seed: int) -> str:
    lines = [
        f"-- Generated by reference/generate.py (seed {seed}, {GENERATOR_VERSION}). Do not edit.",
        "-- Fictional data only.",
        "BEGIN;",
    ]
    for table in schema["tables"]:
        rows = tables.get(table["name"], [])
        columns = [c["name"] for c in table["columns"]]
        for start in range(0, len(rows), 200):
            chunk = rows[start : start + 200]
            lines.append(f"INSERT INTO {table['name']} ({', '.join(columns)}) VALUES")
            values = ["  (" + ", ".join(sql_literal(row.get(c)) for c in columns) + ")" for row in chunk]
            lines.append(",\n".join(values) + ";")
    for table, column in IDENTITY_COLUMNS:
        lines.append(
            # Identifiers come from the IDENTITY_COLUMNS constant (offline seed file, no user input).
            f"SELECT setval(pg_get_serial_sequence('{table}', '{column}'), (SELECT MAX({column}) FROM {table}));"  # noqa: S608
        )
    lines.append("COMMIT;")
    return "\n".join(lines) + "\n"


def render_all(seed: int) -> dict[str, str]:
    schema = dataset_schema()
    tables = generate(seed)
    ordered = {t["name"]: tables.get(t["name"], []) for t in schema["tables"]}
    return {
        "dataset-schema.json": json.dumps(schema, indent=2, ensure_ascii=False) + "\n",
        "fixture.json": render_fixture(ordered),
        "seed.sql": render_seed_sql(schema, ordered, seed),
        "trigger.json": json.dumps(trigger_predicates(), indent=2, ensure_ascii=False) + "\n",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--seed", type=int, default=SEED)
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--check", action="store_true", help="exit 1 if committed files differ")
    args = parser.parse_args(argv)
    files = render_all(args.seed)
    if args.check:
        drift = [
            n
            for n, text in files.items()
            if not (args.out / n).is_file() or (args.out / n).read_text(encoding="utf-8") != text
        ]
        if drift:
            print("reference dataset drift: " + ", ".join(drift), file=sys.stderr)
            return 1
        return 0
    args.out.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (args.out / name).write_text(text, encoding="utf-8", newline="\n")
    rows = sum(len(r) for r in generate(args.seed).values())
    print(json.dumps({"rows": rows, "seed": args.seed, "files": sorted(files)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
