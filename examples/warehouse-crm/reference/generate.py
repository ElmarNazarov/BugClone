"""Deterministic generator of the Warehouse CRM reference dataset (fictional data only).

Writes, next to this script:

* ``dataset-schema.json`` - DatasetSchema (bugclone.dataset-schema.v1) mirroring ../schema.sql
* ``fixture.json``        - Fixture (bugclone.fixture.v1), about 1000 rows
* ``seed.sql``            - the same rows as INSERT statements (manual ``docker compose`` runs)
* ``trigger.json``        - ScopedPredicate list describing the trigger of each planted defect

Exactly one row triggers each planted defect:

* (a) open order 3015 (quantity 15) has a confirmed allocation of 10 and a second, still reserved
  allocation 30152 of 8 that was made before the first one was confirmed;
* (b) shipment 30202 (8 units of order 3020) is the only dispatched shipment awaiting the
  carrier's ``shipment_confirmed`` event.

No API tokens are generated: test tokens are minted at seed time by ``python -m app.issue_tokens``.
``--check`` verifies the committed files are byte-identical (T-09).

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

SEED = 20260420
GENERATOR_VERSION = "warehouse-crm/1"
OVERCOMMIT_ORDER_ID = 3015
OVERCOMMIT_ALLOCATION_ID = 30152
DUPLICATE_EVENT_ORDER_ID = 3020
DUPLICATE_EVENT_SHIPMENT_ID = 30202

ADJECTIVES = ["Amber", "Brisk", "Cobalt", "Dune", "Ember", "Frost", "Granite", "Harbor", "Indigo", "Juniper"]
NOUNS = ["Crate", "Pallet", "Bracket", "Lantern", "Kettle", "Spool", "Hinge", "Basket", "Valve", "Tile"]
WAREHOUSES = [
    (1, "WH-N", "North Depot (fictional)"),
    (2, "WH-S", "South Depot (fictional)"),
    (3, "WH-E", "East Depot (fictional)"),
    (4, "WH-W", "West Depot (fictional)"),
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


def in_check(name: str, table: str, column: str, values: list[str]) -> dict[str, Any]:
    quoted = ", ".join(f"'{v}'" for v in values)
    return {
        "name": name,
        "expression": f"{column} IN ({quoted})",
        "predicate": {"kind": "in", "expr": {"kind": "col", "table": table, "column": column}, "values": values},
        "supported": True,
    }


def fk(name: str, column: str, ref_table: str, ref_column: str = "id", on_delete: str | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"name": name, "columns": [column], "ref_table": ref_table, "ref_columns": [ref_column]}
    if on_delete:
        out["on_delete"] = on_delete
    return out


def regex_check(name: str, table: str, column: str, pattern: str) -> dict[str, Any]:
    return {
        "name": name,
        "expression": f"{column} ~ '{pattern}'",
        "predicate": {
            "kind": "regex",
            "expr": {"kind": "col", "table": table, "column": column},
            "pattern": pattern,
            "max_length": 32,
        },
        "supported": True,
    }


def dataset_schema() -> dict[str, Any]:
    acc, tok, wh, prod, stock = (
        "public.accounts",
        "public.api_tokens",
        "public.warehouses",
        "public.products",
        "public.stock_levels",
    )
    orders, allocs, ships, events = (
        "public.sales_orders",
        "public.allocations",
        "public.shipments",
        "public.shipment_events",
    )
    return {
        "schema_version": "bugclone.dataset-schema.v1",
        "engine": "postgresql",
        "tables": [
            {
                "name": acc,
                "columns": [
                    col("id", "text", "text"),
                    col("role", "text", "text"),
                    col("display_name", "text", "text"),
                    {**col("active", "boolean", "boolean", default="literal"), "default_literal": "true"},
                ],
                "primary_key": ["id"],
                "uniques": [],
                "foreign_keys": [],
                "checks": [
                    regex_check("accounts_id_check", acc, "id", "^[a-z][a-z0-9_-]{0,31}$"),
                    in_check("accounts_role_check", acc, "role", ["buyer", "warehouse_operator", "test_admin"]),
                ],
            },
            {
                "name": tok,
                "columns": [
                    col("token_sha256", "char", "character(64)", sensitive=True, length=64),
                    col("account_id", "text", "text"),
                    col("created_at", "timestamptz", "timestamp with time zone", default="expression"),
                    col("expires_at", "timestamptz", "timestamp with time zone"),
                ],
                "primary_key": ["token_sha256"],
                "uniques": [],
                "foreign_keys": [fk("api_tokens_account_id_fkey", "account_id", acc, on_delete="CASCADE")],
                "checks": [],
            },
            {
                "name": wh,
                "columns": [col("id", "integer", "integer"), col("code", "text", "text"), col("name", "text", "text")],
                "primary_key": ["id"],
                "uniques": [{"name": "warehouses_code_key", "columns": ["code"]}],
                "foreign_keys": [],
                "checks": [],
            },
            {
                "name": prod,
                "columns": [col("id", "integer", "integer"), col("sku", "text", "text"), col("name", "text", "text")],
                "primary_key": ["id"],
                "uniques": [{"name": "products_sku_key", "columns": ["sku"]}],
                "foreign_keys": [],
                "checks": [],
            },
            {
                "name": stock,
                "columns": [
                    col("warehouse_id", "integer", "integer"),
                    col("product_id", "integer", "integer"),
                    col("on_hand", "integer", "integer"),
                    {**col("reserved", "integer", "integer", default="literal"), "default_literal": "0"},
                ],
                "primary_key": ["warehouse_id", "product_id"],
                "uniques": [],
                "foreign_keys": [
                    fk("stock_levels_warehouse_id_fkey", "warehouse_id", wh),
                    fk("stock_levels_product_id_fkey", "product_id", prod),
                ],
                "checks": [
                    cmp_check("stock_levels_on_hand_check", stock, "on_hand", "ge", 0, "on_hand >= 0"),
                    cmp_check("stock_levels_reserved_check", stock, "reserved", "ge", 0, "reserved >= 0"),
                ],
            },
            {
                "name": orders,
                "columns": [
                    col("id", "integer", "integer", default="identity"),
                    col("buyer_id", "text", "text"),
                    col("product_id", "integer", "integer"),
                    col("order_quantity", "integer", "integer"),
                    {**col("allocated_quantity", "integer", "integer", default="literal"), "default_literal": "0"},
                    {**col("shipped_quantity", "integer", "integer", default="literal"), "default_literal": "0"},
                    {**col("status", "text", "text", default="literal"), "default_literal": "'open'"},
                    col("created_on", "date", "date"),
                ],
                "primary_key": ["id"],
                "uniques": [],
                "foreign_keys": [
                    fk("sales_orders_buyer_id_fkey", "buyer_id", acc),
                    fk("sales_orders_product_id_fkey", "product_id", prod),
                ],
                "checks": [
                    cmp_check(
                        "sales_orders_order_quantity_check", orders, "order_quantity", "gt", 0, "order_quantity > 0"
                    ),
                    in_check("sales_orders_status_check", orders, "status", ["open", "fulfilled", "cancelled"]),
                ],
            },
            {
                "name": allocs,
                "columns": [
                    col("id", "integer", "integer", default="identity"),
                    col("order_id", "integer", "integer"),
                    col("warehouse_id", "integer", "integer"),
                    col("quantity", "integer", "integer"),
                    {**col("status", "text", "text", default="literal"), "default_literal": "'reserved'"},
                ],
                "primary_key": ["id"],
                "uniques": [],
                "foreign_keys": [
                    fk("allocations_order_id_fkey", "order_id", orders),
                    fk("allocations_warehouse_id_fkey", "warehouse_id", wh),
                ],
                "checks": [
                    cmp_check("allocations_quantity_check", allocs, "quantity", "gt", 0, "quantity > 0"),
                    in_check("allocations_status_check", allocs, "status", ["reserved", "confirmed", "released"]),
                ],
            },
            {
                "name": ships,
                "columns": [
                    col("id", "integer", "integer", default="identity"),
                    col("order_id", "integer", "integer"),
                    col("warehouse_id", "integer", "integer"),
                    col("quantity", "integer", "integer"),
                    {**col("status", "text", "text", default="literal"), "default_literal": "'dispatched'"},
                ],
                "primary_key": ["id"],
                "uniques": [],
                "foreign_keys": [
                    fk("shipments_order_id_fkey", "order_id", orders),
                    fk("shipments_warehouse_id_fkey", "warehouse_id", wh),
                ],
                "checks": [
                    cmp_check("shipments_quantity_check", ships, "quantity", "gt", 0, "quantity > 0"),
                    in_check("shipments_status_check", ships, "status", ["dispatched", "confirmed"]),
                ],
            },
            {
                "name": events,
                "columns": [
                    col("id", "integer", "integer", default="identity"),
                    col("event_id", "text", "text"),
                    col("shipment_id", "integer", "integer"),
                    {**col("kind", "text", "text", default="literal"), "default_literal": "'shipment_confirmed'"},
                    col("received_at", "timestamptz", "timestamp with time zone", default="expression"),
                ],
                "primary_key": ["id"],
                "uniques": [],
                "foreign_keys": [fk("shipment_events_shipment_id_fkey", "shipment_id", ships)],
                "checks": [in_check("shipment_events_kind_check", events, "kind", ["shipment_confirmed"])],
            },
        ],
        "unsupported": [],
    }


IDENTITY_COLUMNS = [
    ("public.sales_orders", "id"),
    ("public.allocations", "id"),
    ("public.shipments", "id"),
    ("public.shipment_events", "id"),
]


def trigger_predicates() -> list[dict[str, Any]]:
    orders, ships = "public.sales_orders", "public.shipments"
    allocated = {
        "kind": "agg",
        "fn": "sum",
        "table": "public.allocations",
        "column": "quantity",
        "via_fk": "allocations_order_id_fkey",
    }
    return [
        {
            "id": "allocation-overcommit-trigger",
            "scope_table": orders,
            "quantifier": "exists",
            "description": "an open order whose reserved plus confirmed allocations exceed the order quantity "
            "(released allocations only exist on cancelled orders)",
            "predicate": {
                "kind": "and",
                "args": [
                    {
                        "kind": "cmp",
                        "left": {"kind": "col", "table": orders, "column": "status"},
                        "op": "eq",
                        "right": {"kind": "lit", "value": "open"},
                    },
                    {
                        "kind": "cmp",
                        "left": allocated,
                        "op": "gt",
                        "right": {"kind": "col", "table": orders, "column": "order_quantity"},
                    },
                ],
            },
            "negate": False,
        },
        {
            # The API's confirm step adds to the stored allocated_quantity, which the trigger above
            # cannot see (the predicate language has no status-filtered aggregate). Under this rule a
            # negative control cannot drop a confirmed allocation and keep its stored units: the stored
            # total must stay covered by the order's allocation rows (it is the sum of the confirmed
            # ones; reserved rows only add to the sum).
            "id": "allocation-consistency-rule",
            "scope_table": orders,
            "quantifier": "forall",
            "description": "an order's stored allocated_quantity is covered by its allocation rows "
            "(it is the sum of the confirmed ones)",
            "predicate": {
                "kind": "or",
                "args": [
                    {
                        "kind": "cmp",
                        "left": {"kind": "col", "table": orders, "column": "allocated_quantity"},
                        "op": "eq",
                        "right": {"kind": "lit", "value": 0},
                    },
                    {
                        "kind": "cmp",
                        "left": {"kind": "col", "table": orders, "column": "allocated_quantity"},
                        "op": "le",
                        "right": allocated,
                    },
                ],
            },
            "negate": False,
        },
        {
            "id": "pending-shipment-event-trigger",
            "scope_table": ships,
            "quantifier": "exists",
            "description": "a dispatched shipment still waiting for the carrier's shipment_confirmed event",
            "predicate": {
                "kind": "cmp",
                "left": {"kind": "col", "table": ships, "column": "status"},
                "op": "eq",
                "right": {"kind": "lit", "value": "dispatched"},
            },
            "negate": False,
        },
    ]


# ----------------------------------------------------------------------------------- rows
def generate(seed: int = SEED) -> dict[str, list[dict[str, Any]]]:
    rng = random.Random(seed)  # noqa: S311 - reproducible fictional data, not security-relevant
    accounts = [
        {"id": f"buyer-{n:02d}", "role": "buyer", "display_name": f"Fictional Buyer {n:02d}", "active": n != 13}
        for n in range(1, 14)
    ]
    accounts += [
        {
            "id": f"operator-{n:02d}",
            "role": "warehouse_operator",
            "display_name": f"Fictional Operator {n:02d}",
            "active": True,
        }
        for n in range(1, 4)
    ]
    accounts.append(
        {"id": "test-admin-01", "role": "test_admin", "display_name": "Fictional Test Admin", "active": True}
    )
    warehouses = [{"id": i, "code": c, "name": n} for i, c, n in WAREHOUSES]
    products = [
        {"id": pid, "sku": f"WC-{pid:04d}", "name": f"{rng.choice(ADJECTIVES)} {rng.choice(NOUNS)} {pid:02d}"}
        for pid in range(1, 41)
    ]
    orders: list[dict[str, Any]] = []
    allocations: list[dict[str, Any]] = []
    shipments: list[dict[str, Any]] = []
    events: list[dict[str, Any]] = []
    held: dict[tuple[int, int], int] = {}  # (warehouse, product) -> reserved stock still held
    start = date(2026, 4, 1)

    def allocate(oid: int, wid: int, qty: int, status: str) -> None:
        allocations.append(
            {
                "id": oid * 10 + 1 + sum(a["order_id"] == oid for a in allocations),
                "order_id": oid,
                "warehouse_id": wid,
                "quantity": qty,
                "status": status,
            }
        )

    def ship(oid: int, wid: int, qty: int, status: str, day: date) -> None:
        sid = oid * 10 + 1 + sum(s["order_id"] == oid for s in shipments)
        shipments.append({"id": sid, "order_id": oid, "warehouse_id": wid, "quantity": qty, "status": status})
        if status == "confirmed":
            at = datetime(day.year, day.month, day.day, 9, 0, tzinfo=UTC) + timedelta(days=2, minutes=len(events))
            events.append(
                {
                    "id": len(events) + 1,
                    "event_id": f"evt-{sid}",
                    "shipment_id": sid,
                    "kind": "shipment_confirmed",
                    "received_at": at.isoformat(),
                }
            )

    for oid in range(3001, 3251):
        day = start + timedelta(days=rng.randint(0, 120))
        product = rng.randint(1, 40)
        wid = rng.randint(1, 4)
        qty = rng.randint(5, 40)
        roll = rng.random()
        status, allocated, shipped = "open", 0, 0
        if oid == OVERCOMMIT_ORDER_ID:
            qty = 15
            allocate(oid, wid, 10, "confirmed")
            allocate(oid, wid, 8, "reserved")
            allocated = 10
        elif oid == DUPLICATE_EVENT_ORDER_ID:
            qty = 20
            allocate(oid, wid, 20, "confirmed")
            ship(oid, wid, 12, "confirmed", day)
            ship(oid, wid, 8, "dispatched", day)
            allocated, shipped = 20, 12
        elif roll < 0.08:
            status = "cancelled"
            if rng.random() < 0.5:
                allocate(oid, wid, rng.randint(1, qty), "released")
        elif roll < 0.38:
            status, allocated, shipped = "fulfilled", qty, qty
            first = rng.randint(1, qty - 1) if rng.random() < 0.4 else qty
            allocate(oid, wid, first, "confirmed")
            if first < qty:
                allocate(oid, wid, qty - first, "confirmed")
            part = rng.randint(1, qty - 1) if rng.random() < 0.4 else qty
            ship(oid, wid, part, "confirmed", day)
            if part < qty:
                ship(oid, wid, qty - part, "confirmed", day)
        else:
            variant = rng.randrange(4)
            if variant == 1:
                allocate(oid, wid, rng.randint(1, qty), "reserved")
            elif variant == 2:
                allocated = rng.randint(1, qty - 1)
                allocate(oid, wid, allocated, "confirmed")
                if rng.random() < 0.5:
                    allocate(oid, wid, rng.randint(1, qty - allocated), "reserved")
            elif variant == 3:
                allocated, shipped = qty, rng.randint(1, qty - 1)
                allocate(oid, wid, qty, "confirmed")
                ship(oid, wid, shipped, "confirmed", day)
        orders.append(
            {
                "id": oid,
                "buyer_id": f"buyer-{rng.randint(1, 12):02d}",
                "product_id": product,
                "order_quantity": qty,
                "allocated_quantity": allocated,
                "shipped_quantity": shipped,
                "status": status,
                "created_on": day.isoformat(),
            }
        )
        live = sum(a["quantity"] for a in allocations if a["order_id"] == oid and a["status"] != "released")
        moved = sum(s["quantity"] for s in shipments if s["order_id"] == oid)
        held[(wid, product)] = held.get((wid, product), 0) + live - moved

    stock = [
        {
            "warehouse_id": w,
            "product_id": p,
            "on_hand": held.get((w, p), 0) + rng.randint(20, 300),
            "reserved": held.get((w, p), 0),
        }
        for w in range(1, 5)
        for p in range(1, 41)
    ]
    return {
        "public.accounts": accounts,
        "public.api_tokens": [],
        "public.warehouses": warehouses,
        "public.products": products,
        "public.stock_levels": stock,
        "public.sales_orders": orders,
        "public.allocations": allocations,
        "public.shipments": shipments,
        "public.shipment_events": events,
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
