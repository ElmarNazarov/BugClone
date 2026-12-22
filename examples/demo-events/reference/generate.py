# SPDX-License-Identifier: Apache-2.0
"""Deterministic generator of the Demo events reference dataset (fictional data only).

Writes, next to this script:

* ``dataset-schema.json`` - DatasetSchema (bugclone.dataset-schema.v1) mirroring ../schema.sql
* ``fixture.json``        - Fixture (bugclone.fixture.v1), about 1000 rows
* ``seed.sql``            - the same rows as INSERT statements (manual ``docker compose`` runs)
* ``trigger.json``        - ScopedPredicate list describing the single bug trigger

Exactly one row triggers the planted defect: the pending outbox event of order 4071 (5 units of product 17,
which has 10 on hand and 4 reserved) declares the deterministic fault ``relay_fault = 'confirm_lost'``, so the
relay publishes it twice. Five other pending events have no fault. Every published event already has its
stock reservation, and every stock item's ``reserved`` equals the sum of its reservations.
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

SEED = 20261223
GENERATOR_VERSION = "demo-events/1"
TRIGGER_ORDER_ID = 4071
TRIGGER_PRODUCT_ID = 17
TRIGGER_PRODUCT_ON_HAND = 10
EARLIER_ORDER_ID = 4031  # the already published order of the trigger product (4 units reserved)
PENDING_ORDER_IDS = (4123, 4188, 4215, 4262, 4297)
FIRST_ORDER_ID = 4001
LAST_ORDER_ID = 4300

ADJECTIVES = ["Amber", "Brisk", "Cobalt", "Dune", "Ember", "Frost", "Granite", "Harbor", "Indigo", "Juniper"]
NOUNS = ["Crate", "Pallet", "Bracket", "Lantern", "Kettle", "Spool", "Hinge", "Basket", "Valve", "Tile"]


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


def in_check(name: str, table: str, column: str, values: list[str]) -> dict[str, Any]:
    quoted = ", ".join(f"'{v}'" for v in values)
    return {
        "name": name,
        "expression": f"{column} IN ({quoted})",
        "predicate": {"kind": "in", "expr": {"kind": "col", "table": table, "column": column}, "values": values},
        "supported": True,
    }


def fk(name: str, column: str, ref_table: str, ref_column: str) -> dict[str, Any]:
    return {"name": name, "columns": [column], "ref_table": ref_table, "ref_columns": [ref_column]}


def dataset_schema() -> dict[str, Any]:
    orders, outbox, stock, reservations = (
        "public.orders",
        "public.outbox_events",
        "public.stock_items",
        "public.stock_reservations",
    )
    return {
        "schema_version": "bugclone.dataset-schema.v1",
        "engine": "postgresql",
        "tables": [
            {
                "name": "public.products",
                "columns": [col("id", "integer", "integer"), col("sku", "text", "text"), col("name", "text", "text")],
                "primary_key": ["id"],
                "uniques": [{"name": "products_sku_key", "columns": ["sku"]}],
                "foreign_keys": [],
                "checks": [],
            },
            {
                "name": orders,
                "columns": [
                    col("id", "integer", "integer"),
                    col("product_id", "integer", "integer"),
                    col("quantity", "integer", "integer"),
                    col("status", "text", "text"),
                    col("placed_on", "date", "date"),
                ],
                "primary_key": ["id"],
                "uniques": [],
                "foreign_keys": [fk("orders_product_id_fkey", "product_id", "public.products", "id")],
                "checks": [
                    cmp_check("orders_quantity_check", orders, "quantity", "gt", 0, "quantity > 0"),
                    in_check("orders_status_check", orders, "status", ["placed", "cancelled"]),
                ],
            },
            {
                "name": outbox,
                "columns": [
                    col("id", "integer", "integer"),
                    col("event_id", "text", "text"),
                    col("order_id", "integer", "integer"),
                    col("event_type", "text", "text"),
                    col("status", "text", "text"),
                    {**col("publish_attempts", "integer", "integer", default="literal"), "default_literal": "0"},
                    {**col("relay_fault", "text", "text", default="literal"), "default_literal": "'none'"},
                ],
                "primary_key": ["id"],
                "uniques": [{"name": "outbox_events_event_id_key", "columns": ["event_id"]}],
                "foreign_keys": [fk("outbox_events_order_id_fkey", "order_id", orders, "id")],
                "checks": [
                    in_check("outbox_events_event_type_check", outbox, "event_type", ["order_placed"]),
                    in_check("outbox_events_status_check", outbox, "status", ["pending", "published"]),
                    cmp_check(
                        "outbox_events_publish_attempts_check",
                        outbox,
                        "publish_attempts",
                        "ge",
                        0,
                        "publish_attempts >= 0",
                    ),
                    in_check("outbox_events_relay_fault_check", outbox, "relay_fault", ["none", "confirm_lost"]),
                ],
            },
            {
                "name": stock,
                "columns": [
                    col("product_id", "integer", "integer"),
                    col("on_hand", "integer", "integer"),
                    {**col("reserved", "integer", "integer", default="literal"), "default_literal": "0"},
                ],
                "primary_key": ["product_id"],
                "uniques": [],
                "foreign_keys": [fk("stock_items_product_id_fkey", "product_id", "public.products", "id")],
                "checks": [
                    cmp_check("stock_items_on_hand_check", stock, "on_hand", "ge", 0, "on_hand >= 0"),
                    cmp_check("stock_items_reserved_check", stock, "reserved", "ge", 0, "reserved >= 0"),
                ],
            },
            {
                "name": reservations,
                "columns": [
                    col("id", "text", "text"),
                    col("event_id", "text", "text"),
                    col("order_id", "integer", "integer"),
                    col("product_id", "integer", "integer"),
                    col("quantity", "integer", "integer"),
                ],
                "primary_key": ["id"],
                "uniques": [],
                "foreign_keys": [fk("stock_reservations_product_id_fkey", "product_id", "public.products", "id")],
                "checks": [
                    cmp_check("stock_reservations_quantity_check", reservations, "quantity", "gt", 0, "quantity > 0")
                ],
            },
        ],
        "unsupported": [],
    }


def trigger_predicates() -> list[dict[str, Any]]:
    outbox = "public.outbox_events"
    return [
        {
            "id": "lost-publish-confirm-trigger",
            "scope_table": outbox,
            "quantifier": "exists",
            "description": (
                "a pending outbox event whose first publish loses its broker confirm, so the relay publishes it "
                "again (at-least-once delivery)"
            ),
            "predicate": {
                "kind": "and",
                "args": [
                    {
                        "kind": "cmp",
                        "left": {"kind": "col", "table": outbox, "column": "status"},
                        "op": "eq",
                        "right": {"kind": "lit", "value": "pending"},
                    },
                    {
                        "kind": "cmp",
                        "left": {"kind": "col", "table": outbox, "column": "relay_fault"},
                        "op": "eq",
                        "right": {"kind": "lit", "value": "confirm_lost"},
                    },
                ],
            },
            "negate": False,
        }
    ]


# ----------------------------------------------------------------------------------- rows
def generate(seed: int = SEED) -> dict[str, list[dict[str, Any]]]:
    rng = random.Random(seed)  # noqa: S311 - reproducible fictional data, not security-relevant
    products = [
        {"id": pid, "sku": f"SKU-{pid:04d}", "name": f"{rng.choice(ADJECTIVES)} {rng.choice(NOUNS)} {pid:02d}"}
        for pid in range(1, 41)
    ]
    others = [p["id"] for p in products if p["id"] != TRIGGER_PRODUCT_ID]
    orders: list[dict[str, Any]] = []
    outbox: list[dict[str, Any]] = []
    reservations: list[dict[str, Any]] = []
    reserved: dict[int, int] = {p["id"]: 0 for p in products}
    pending_qty: dict[int, int] = {p["id"]: 0 for p in products}
    start = date(2026, 11, 2)
    for oid in range(FIRST_ORDER_ID, LAST_ORDER_ID + 1):
        product_id = rng.choice(others)
        quantity = rng.randint(1, 6)
        if oid == EARLIER_ORDER_ID:
            product_id, quantity = TRIGGER_PRODUCT_ID, 4
        elif oid == TRIGGER_ORDER_ID:
            product_id, quantity = TRIGGER_PRODUCT_ID, 5
        placed = start + timedelta(days=(oid - FIRST_ORDER_ID) // 6)
        orders.append(
            {
                "id": oid,
                "product_id": product_id,
                "quantity": quantity,
                "status": "placed",
                "placed_on": placed.isoformat(),
            }
        )
        pending = oid == TRIGGER_ORDER_ID or oid in PENDING_ORDER_IDS
        outbox.append(
            {
                "id": oid - FIRST_ORDER_ID + 1,
                "event_id": f"evt-{oid}",
                "order_id": oid,
                "event_type": "order_placed",
                "status": "pending" if pending else "published",
                "publish_attempts": 0 if pending else 1,
                "relay_fault": "confirm_lost" if oid == TRIGGER_ORDER_ID else "none",
            }
        )
        if pending:
            pending_qty[product_id] += quantity
            continue
        reservations.append(
            {
                "id": f"rsv-{len(reservations) + 1:05d}",
                "event_id": f"evt-{oid}",
                "order_id": oid,
                "product_id": product_id,
                "quantity": quantity,
            }
        )
        reserved[product_id] += quantity
    stock = []
    for p in products:
        pid = p["id"]
        if pid == TRIGGER_PRODUCT_ID:
            on_hand = TRIGGER_PRODUCT_ON_HAND
        else:
            on_hand = reserved[pid] + pending_qty[pid] + rng.randint(10, 60)
        stock.append({"product_id": pid, "on_hand": on_hand, "reserved": reserved[pid]})
    return {
        "public.products": products,
        "public.orders": orders,
        "public.outbox_events": outbox,
        "public.stock_items": stock,
        "public.stock_reservations": reservations,
    }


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
