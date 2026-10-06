"""Deterministic generator of the data-only (sales reporting) reference dataset (fictional data only).

Writes, next to this script:

* ``dataset-schema.json`` - DatasetSchema (bugclone.dataset-schema.v1) mirroring ../schema.sql
* ``fixture.json``        - Fixture (bugclone.fixture.v1), about 1000 rows
* ``seed.sql``            - the same rows as INSERT statements (manual ``docker compose`` runs)
* ``trigger.json``        - ScopedPredicate list describing the single bug trigger

Exactly one row triggers the planted defect: paid order 5123 is settled by two payments (card +
voucher). Every other paid order has exactly one payment; pending orders have none and refunded
orders keep their single original payment. ``--check`` verifies the committed files (T-09).

Standard library only; run with ``python reference/generate.py [--check]``.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

SEED = 20260419
TRIGGER_ORDER_ID = 5123
GENERATOR_VERSION = "demo-data-only/1"

FIRST = [
    "Alder",
    "Birch",
    "Clover",
    "Dahlia",
    "Elm",
    "Fern",
    "Ginkgo",
    "Hazel",
    "Ivy",
    "Juniper",
    "Laurel",
    "Myrtle",
    "Nettle",
    "Olive",
    "Poppy",
    "Rowan",
]
SECOND = ["Market", "Corner Shop", "Wholesale", "Online Store", "Bazaar", "Pantry", "Emporium", "Outlet"]
SEGMENTS = ["retail", "wholesale", "online"]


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


def dataset_schema() -> dict[str, Any]:
    return {
        "schema_version": "bugclone.dataset-schema.v1",
        "engine": "postgresql",
        "tables": [
            {
                "name": "public.customers",
                "columns": [
                    col("id", "integer", "integer"),
                    col("name", "text", "text"),
                    col("segment", "text", "text"),
                ],
                "primary_key": ["id"],
                "uniques": [],
                "foreign_keys": [],
                "checks": [in_check("customers_segment_check", "public.customers", "segment", SEGMENTS)],
            },
            {
                "name": "public.orders",
                "columns": [
                    col("id", "integer", "integer"),
                    col("customer_id", "integer", "integer"),
                    col("order_date", "date", "date"),
                    col("total_cents", "bigint", "bigint"),
                    col("status", "text", "text"),
                ],
                "primary_key": ["id"],
                "uniques": [],
                "foreign_keys": [
                    {
                        "name": "orders_customer_id_fkey",
                        "columns": ["customer_id"],
                        "ref_table": "public.customers",
                        "ref_columns": ["id"],
                    },
                ],
                "checks": [
                    cmp_check("orders_total_cents_check", "public.orders", "total_cents", "ge", 0, "total_cents >= 0"),
                    in_check("orders_status_check", "public.orders", "status", ["pending", "paid", "refunded"]),
                ],
            },
            {
                "name": "public.payments",
                "columns": [
                    col("id", "integer", "integer"),
                    col("order_id", "integer", "integer"),
                    col("amount_cents", "bigint", "bigint"),
                    col("method", "text", "text"),
                    col("paid_at", "timestamptz", "timestamp with time zone"),
                ],
                "primary_key": ["id"],
                "uniques": [],
                "foreign_keys": [
                    {
                        "name": "payments_order_id_fkey",
                        "columns": ["order_id"],
                        "ref_table": "public.orders",
                        "ref_columns": ["id"],
                    },
                ],
                "checks": [
                    cmp_check(
                        "payments_amount_cents_check", "public.payments", "amount_cents", "gt", 0, "amount_cents > 0"
                    ),
                    in_check("payments_method_check", "public.payments", "method", ["card", "transfer", "voucher"]),
                ],
            },
        ],
        "unsupported": [],
    }


IDENTITY_COLUMNS: list[tuple[str, str]] = []


def trigger_predicates() -> list[dict[str, Any]]:
    orders = "public.orders"
    payments = {"kind": "agg", "fn": "count", "table": "public.payments", "via_fk": "payments_order_id_fkey"}
    return [
        {
            "id": "split-payment-trigger",
            "scope_table": orders,
            "quantifier": "exists",
            "description": "a paid order settled by more than one payment",
            "predicate": {
                "kind": "and",
                "args": [
                    {
                        "kind": "cmp",
                        "left": {"kind": "col", "table": orders, "column": "status"},
                        "op": "eq",
                        "right": {"kind": "lit", "value": "paid"},
                    },
                    {"kind": "cmp", "left": payments, "op": "gt", "right": {"kind": "lit", "value": 1}},
                ],
            },
            "negate": False,
        }
    ]


# ----------------------------------------------------------------------------------- rows
def generate(seed: int = SEED) -> dict[str, list[dict[str, Any]]]:
    rng = random.Random(seed)  # noqa: S311 - reproducible fictional data, not security-relevant
    customers = [
        {"id": cid, "name": f"{rng.choice(FIRST)} {rng.choice(SECOND)} {cid:03d}", "segment": rng.choice(SEGMENTS)}
        for cid in range(1, 101)
    ]
    orders: list[dict[str, Any]] = []
    payments: list[dict[str, Any]] = []
    start = date(2026, 3, 2)

    def pay(order_id: int, day: date, amount: int, method: str, minute: int) -> None:
        at = datetime(day.year, day.month, day.day, 10, 0, tzinfo=UTC) + timedelta(minutes=minute)
        payments.append(
            {
                "id": len(payments) + 1,
                "order_id": order_id,
                "amount_cents": amount,
                "method": method,
                "paid_at": at.isoformat(),
            }
        )

    for oid in range(5001, 5501):
        day = start + timedelta(days=rng.randint(0, 150))
        total = rng.randint(500, 400_000)
        status = rng.choices(["pending", "paid", "refunded"], weights=[20, 72, 8])[0]
        if oid == TRIGGER_ORDER_ID:
            status = "paid"
        orders.append(
            {
                "id": oid,
                "customer_id": rng.randint(1, 100),
                "order_date": day.isoformat(),
                "total_cents": total,
                "status": status,
            }
        )
        if oid == TRIGGER_ORDER_ID:
            voucher = total // 5
            pay(oid, day, total - voucher, "card", 5)
            pay(oid, day, voucher, "voucher", 6)
        elif status in ("paid", "refunded"):
            pay(oid, day, total, rng.choice(["card", "card", "transfer"]), rng.randint(0, 600))
    return {"public.customers": customers, "public.orders": orders, "public.payments": payments}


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
