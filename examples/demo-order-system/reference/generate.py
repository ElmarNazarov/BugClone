"""Deterministic generator of the Demo Order System reference dataset (fictional data only).

Writes, next to this script:

* ``dataset-schema.json`` - DatasetSchema (bugclone.dataset-schema.v1) mirroring ../schema.sql
* ``fixture.json``        - Fixture (bugclone.fixture.v1), about 1000 rows
* ``seed.sql``            - the same rows as INSERT statements (manual ``docker compose`` runs)
* ``trigger.json``        - ScopedPredicate list: the single bug trigger and the stored-state domain rule

Exactly one row triggers the planted defect: open order 1042 (ordered 15, already shipped 12).
Every other open order has at least 6 units remaining, so the oracle's shipment of 6 units can
only over-ship order 1042. ``--check`` verifies the committed files are byte-identical (T-09).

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

SEED = 20260417
TRIGGER_ORDER_ID = 1042
ORACLE_SHIP_QUANTITY = 6
GENERATOR_VERSION = "demo-order-system/1"

ADJECTIVES = [
    "Amber",
    "Brisk",
    "Cobalt",
    "Dune",
    "Ember",
    "Fjord",
    "Granite",
    "Harbor",
    "Indigo",
    "Juniper",
    "Kestrel",
    "Lumen",
    "Maple",
    "Nimbus",
    "Onyx",
    "Pine",
    "Quartz",
    "Russet",
    "Saffron",
    "Tundra",
]
NOUNS = [
    "Outfitters",
    "Supply",
    "Trading",
    "Works",
    "Provisions",
    "Goods",
    "Mercantile",
    "Depot",
    "Collective",
    "Exchange",
]
ITEMS = [
    "Widget",
    "Bracket",
    "Valve",
    "Hinge",
    "Sprocket",
    "Gasket",
    "Lantern",
    "Spindle",
    "Coupler",
    "Damper",
    "Fastener",
    "Pulley",
]
REGIONS = ["north", "south", "east", "west"]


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
                    col("contact_email", "text", "text", sensitive=True),
                    col("region", "text", "text"),
                    col("created_at", "date", "date"),
                ],
                "primary_key": ["id"],
                "uniques": [{"name": "customers_contact_email_key", "columns": ["contact_email"]}],
                "foreign_keys": [],
                "checks": [in_check("customers_region_check", "public.customers", "region", REGIONS)],
            },
            {
                "name": "public.products",
                "columns": [
                    col("id", "integer", "integer"),
                    col("sku", "text", "text"),
                    col("name", "text", "text"),
                    col("unit_price", "numeric", "numeric(10,2)", precision=10, scale=2),
                ],
                "primary_key": ["id"],
                "uniques": [{"name": "products_sku_key", "columns": ["sku"]}],
                "foreign_keys": [],
                "checks": [opaque_check("products_unit_price_check", "unit_price > 0")],
            },
            {
                "name": "public.orders",
                "columns": [
                    col("id", "integer", "integer", default="identity"),
                    col("customer_id", "integer", "integer"),
                    col("product_id", "integer", "integer"),
                    col("ordered_quantity", "integer", "integer"),
                    col("status", "text", "text"),
                    col("placed_at", "date", "date"),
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
                    {
                        "name": "orders_product_id_fkey",
                        "columns": ["product_id"],
                        "ref_table": "public.products",
                        "ref_columns": ["id"],
                    },
                ],
                "checks": [
                    cmp_check(
                        "orders_ordered_quantity_check",
                        "public.orders",
                        "ordered_quantity",
                        "gt",
                        0,
                        "ordered_quantity > 0",
                    ),
                    in_check("orders_status_check", "public.orders", "status", ["open", "fulfilled", "cancelled"]),
                ],
            },
            {
                "name": "public.shipments",
                "columns": [
                    col("id", "integer", "integer", default="identity"),
                    col("order_id", "integer", "integer"),
                    col("quantity", "integer", "integer"),
                    col("shipped_at", "timestamptz", "timestamp with time zone", default="expression"),
                ],
                "primary_key": ["id"],
                "uniques": [],
                "foreign_keys": [
                    {
                        "name": "shipments_order_id_fkey",
                        "columns": ["order_id"],
                        "ref_table": "public.orders",
                        "ref_columns": ["id"],
                    },
                ],
                "checks": [
                    cmp_check("shipments_quantity_check", "public.shipments", "quantity", "gt", 0, "quantity > 0")
                ],
            },
        ],
        "unsupported": [],
    }


IDENTITY_COLUMNS = [("public.orders", "id"), ("public.shipments", "id")]


def trigger_predicates() -> list[dict[str, Any]]:
    orders = "public.orders"
    shipped = {
        "kind": "agg",
        "fn": "sum",
        "table": "public.shipments",
        "column": "quantity",
        "via_fk": "shipments_order_id_fkey",
    }
    remaining = {
        "kind": "arith",
        "op": "sub",
        "left": {"kind": "col", "table": orders, "column": "ordered_quantity"},
        "right": shipped,
    }
    return [
        {
            "id": "overshipment-trigger",
            "scope_table": orders,
            "quantifier": "exists",
            "description": (
                f"an open order of at least {ORACLE_SHIP_QUANTITY} units with fewer than "
                f"{ORACLE_SHIP_QUANTITY} units left to ship"
            ),
            "predicate": {
                "kind": "and",
                "args": [
                    {
                        "kind": "cmp",
                        "left": {"kind": "col", "table": orders, "column": "status"},
                        "op": "eq",
                        "right": {"kind": "lit", "value": "open"},
                    },
                    # the defect checks the shipment against the ordered quantity only: a shipment
                    # larger than the whole order is refused on every revision
                    {
                        "kind": "cmp",
                        "left": {"kind": "col", "table": orders, "column": "ordered_quantity"},
                        "op": "ge",
                        "right": {"kind": "lit", "value": ORACLE_SHIP_QUANTITY},
                    },
                    {
                        "kind": "cmp",
                        "left": remaining,
                        "op": "lt",
                        "right": {"kind": "lit", "value": ORACLE_SHIP_QUANTITY},
                    },
                ],
            },
            "negate": False,
        },
        {
            # Domain rule of every stored state: the API never records more shipped than ordered, so
            # generated data must not start from such a state (the oracle would then fail on any
            # revision, fixed or not).
            "id": "shipped-within-ordered-rule",
            "scope_table": orders,
            "quantifier": "forall",
            "description": "stored shipments never exceed the ordered quantity",
            "predicate": {
                "kind": "or",
                "args": [
                    # no shipment yet (SQL: the sum of no rows is NULL)
                    {
                        "kind": "cmp",
                        "left": {**shipped, "fn": "count"},
                        "op": "eq",
                        "right": {"kind": "lit", "value": 0},
                    },
                    {
                        "kind": "cmp",
                        "left": shipped,
                        "op": "le",
                        "right": {"kind": "col", "table": orders, "column": "ordered_quantity"},
                    },
                ],
            },
            "negate": False,
        },
    ]


# ----------------------------------------------------------------------------------- rows
def generate(seed: int = SEED) -> dict[str, list[dict[str, Any]]]:
    rng = random.Random(seed)  # noqa: S311 - reproducible fictional data, not security-relevant
    base_day = date(2026, 1, 5)
    customers = []
    for cid in range(1, 121):
        name = f"{rng.choice(ADJECTIVES)} {rng.choice(NOUNS)} {cid:03d}"
        customers.append(
            {
                "id": cid,
                "name": name,
                "contact_email": f"orders.c{cid:04d}@example.invalid",
                "region": rng.choice(REGIONS),
                "created_at": (base_day + timedelta(days=rng.randint(0, 60))).isoformat(),
            }
        )
    products = []
    for pid in range(1, 61):
        cents = rng.randint(150, 25000)
        products.append(
            {
                "id": pid,
                "sku": f"SKU-{pid:04d}",
                "name": f"{rng.choice(ADJECTIVES)} {rng.choice(ITEMS)} {rng.randint(2, 99)}",
                "unit_price": f"{cents // 100}.{cents % 100:02d}",
            }
        )

    orders: list[dict[str, Any]] = []
    shipments: list[dict[str, Any]] = []

    def ship_rows(order_id: int, placed: date, quantities: list[int]) -> None:
        for i, qty in enumerate(quantities):
            at = datetime(placed.year, placed.month, placed.day, 9, 0, tzinfo=UTC)
            at += timedelta(days=i + 1, minutes=rng.randint(0, 600))
            shipments.append(
                {"id": len(shipments) + 1, "order_id": order_id, "quantity": qty, "shipped_at": at.isoformat()}
            )

    def split(total: int, parts: int) -> list[int]:
        parts = max(1, min(parts, total))
        cuts = sorted(rng.sample(range(1, total), parts - 1)) if parts > 1 else []
        bounds = [0, *cuts, total]
        return [bounds[i + 1] - bounds[i] for i in range(parts)]

    for oid in range(1001, 1361):
        placed = base_day + timedelta(days=rng.randint(30, 120))
        customer = rng.randint(1, 120)
        product = rng.randint(1, 60)
        if oid == TRIGGER_ORDER_ID:
            orders.append(
                {
                    "id": oid,
                    "customer_id": customer,
                    "product_id": product,
                    "ordered_quantity": 15,
                    "status": "open",
                    "placed_at": placed.isoformat(),
                }
            )
            ship_rows(oid, placed, [8, 4])
            continue
        roll = rng.random()
        if roll < 0.40:
            ordered = rng.randint(ORACLE_SHIP_QUANTITY + 1, 40)
            already = rng.randint(0, ordered - ORACLE_SHIP_QUANTITY)
            status = "open"
            quantities = split(already, rng.randint(1, 2)) if already > 0 else []
        elif roll < 0.85:
            ordered = rng.randint(1, 40)
            status = "fulfilled"
            quantities = split(ordered, rng.randint(1, 3))
        else:
            ordered = rng.randint(1, 40)
            status = "cancelled"
            quantities = []
        orders.append(
            {
                "id": oid,
                "customer_id": customer,
                "product_id": product,
                "ordered_quantity": ordered,
                "status": status,
                "placed_at": placed.isoformat(),
            }
        )
        ship_rows(oid, placed, quantities)

    return {
        "public.customers": customers,
        "public.products": products,
        "public.orders": orders,
        "public.shipments": shipments,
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
    return {
        "dataset-schema.json": json.dumps(schema, indent=2, ensure_ascii=False) + "\n",
        "fixture.json": render_fixture(
            {
                "public.customers": tables["public.customers"],
                "public.products": tables["public.products"],
                "public.orders": tables["public.orders"],
                "public.shipments": tables["public.shipments"],
            }
        ),
        "seed.sql": render_seed_sql(schema, tables, seed),
        "trigger.json": json.dumps(trigger_predicates(), indent=2, ensure_ascii=False) + "\n",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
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
