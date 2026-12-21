# SPDX-License-Identifier: Apache-2.0
"""Golden JSONL fixtures shared by the Rust and Python test suites.

``python -m bugclone_engine.golden --write`` regenerates ``requests.jsonl`` and ``hashes.json`` in
``packages/engine-rs/testdata/golden``; ``--record ENGINE_BIN`` additionally runs the engine binary
over the requests and stores ``responses.jsonl``. The hashes are computed here with
``bugclone_domain.canonical.content_hash`` so the Rust tests prove byte-identical canonical JSON.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from bugclone_domain.canonical import canonical_json, content_hash
from bugclone_domain.models.dataset import Fixture
from bugclone_domain.version import ENGINE_PROTOCOL

GOLDEN_DIR_PARTS = ("packages", "engine-rs", "testdata", "golden")


def _col(name: str, kind: str, nullable: bool = True, **type_extra: Any) -> dict[str, Any]:
    return {"name": name, "type": {"kind": kind, **type_extra}, "nullable": nullable}


SHOP_SCHEMA: dict[str, Any] = {
    "tables": [
        {
            "name": "public.customers",
            "primary_key": ["id"],
            "uniques": [{"name": "customers_email_key", "columns": ["email"]}],
            "columns": [
                _col("id", "integer", False),
                _col("email", "varchar", False, length=64),
                _col("name", "text"),
            ],
        },
        {
            "name": "public.orders",
            "primary_key": ["id"],
            "columns": [
                _col("id", "integer", False),
                _col("customer_id", "integer", False),
                _col("quantity", "integer", False),
                _col("status", "enum", enum_values=["new", "paid", "shipped"]),
                _col("placed", "date"),
                _col("total", "numeric", precision=8, scale=2),
            ],
            "foreign_keys": [
                {
                    "name": "orders_customer_fk",
                    "columns": ["customer_id"],
                    "ref_table": "public.customers",
                    "ref_columns": ["id"],
                }
            ],
            "checks": [
                {
                    "name": "orders_quantity_positive",
                    "expression": "quantity > 0",
                    "supported": True,
                    "predicate": {
                        "kind": "cmp",
                        "left": {"kind": "col", "table": "public.orders", "column": "quantity"},
                        "op": "gt",
                        "right": {"kind": "lit", "value": 0},
                    },
                },
                {"name": "orders_opaque", "expression": "f(total) > 0", "supported": False},
            ],
        },
        {
            "name": "public.order_items",
            "primary_key": ["order_id", "line"],
            "columns": [
                _col("order_id", "integer", False),
                _col("line", "smallint", False),
                _col("qty", "integer", False),
                _col("category_id", "integer"),
            ],
            "foreign_keys": [
                {
                    "name": "items_order_fk",
                    "columns": ["order_id"],
                    "ref_table": "public.orders",
                    "ref_columns": ["id"],
                },
                {
                    "name": "items_category_fk",
                    "columns": ["category_id"],
                    "ref_table": "public.categories",
                    "ref_columns": ["id"],
                },
            ],
        },
        {
            "name": "public.categories",
            "primary_key": ["id"],
            "columns": [_col("id", "integer", False), _col("parent_id", "integer"), _col("label", "text")],
            "foreign_keys": [
                {
                    "name": "categories_parent_fk",
                    "columns": ["parent_id"],
                    "ref_table": "public.categories",
                    "ref_columns": ["id"],
                }
            ],
        },
    ]
}

SHOP_FIXTURE: dict[str, Any] = {
    "tables": {
        "public.customers": [
            {"id": 1, "email": "ada@example.test", "name": "Ada"},
            {"id": 2, "email": "lin@example.test", "name": "Lin"},
            {"id": 3, "email": "zoë@example.test", "name": "Zoë \u2013 東京 🚀"},
        ],
        "public.orders": [
            {"id": 10, "customer_id": 1, "quantity": 2, "status": "paid", "placed": "2024-02-29", "total": "19.99"},
            {"id": 11, "customer_id": 2, "quantity": 1, "status": "new", "placed": "2024-03-01", "total": "5.00"},
            {"id": 12, "customer_id": 1, "quantity": 5, "status": "shipped", "placed": "2024-03-02", "total": "120.50"},
        ],
        "public.order_items": [
            {"order_id": 10, "line": 1, "qty": 3, "category_id": 101},
            {"order_id": 10, "line": 2, "qty": 1, "category_id": None},
            {"order_id": 12, "line": 1, "qty": 5, "category_id": 102},
        ],
        "public.categories": [
            {"id": 100, "parent_id": None, "label": "root"},
            {"id": 101, "parent_id": 100, "label": "books"},
            {"id": 102, "parent_id": 101, "label": "sci-fi"},
        ],
    }
}

BROKEN_FIXTURE: dict[str, Any] = {
    "tables": {
        "public.customers": [
            {"id": 1, "email": "dup@example.test", "name": "A"},
            {"id": 1, "email": "dup@example.test", "name": "B"},
            {"id": None, "email": "x@example.test"},
        ],
        "public.orders": [
            {
                "id": 10,
                "customer_id": 99,
                "quantity": 0,
                "status": "lost",
                "placed": "2024-13-01",
                "total": "1234567.00",
            },
            {"id": 11, "customer_id": 1, "quantity": "two", "extra": True},
        ],
        "public.order_items": [{"order_id": 11, "line": 70000, "qty": 1}],
        "public.categories": [
            {"id": 1, "parent_id": 2, "label": "a"},
            {"id": 2, "parent_id": 1, "label": "b"},
        ],
        "public.ghosts": [{"id": 1}],
    }
}

CYCLE_SCHEMA: dict[str, Any] = {
    "tables": [
        {
            "name": "a",
            "primary_key": ["id"],
            "columns": [_col("id", "integer", False), _col("b_id", "integer")],
            "foreign_keys": [
                {"name": "a_b", "columns": ["b_id"], "ref_table": "b", "ref_columns": ["id"], "deferrable": True}
            ],
        },
        {
            "name": "b",
            "primary_key": ["id"],
            "columns": [_col("id", "integer", False), _col("a_id", "integer", False)],
            "foreign_keys": [{"name": "b_a", "columns": ["a_id"], "ref_table": "a", "ref_columns": ["id"]}],
        },
        {
            "name": "x",
            "primary_key": ["id"],
            "columns": [_col("id", "integer", False), _col("y_id", "integer", False)],
            "foreign_keys": [{"name": "x_y", "columns": ["y_id"], "ref_table": "y", "ref_columns": ["id"]}],
        },
        {
            "name": "y",
            "primary_key": ["id"],
            "columns": [_col("id", "integer", False), _col("x_id", "integer", False)],
            "foreign_keys": [{"name": "y_x", "columns": ["x_id"], "ref_table": "x", "ref_columns": ["id"]}],
        },
        {
            "name": "z",
            "primary_key": ["k1", "k2"],
            "columns": [_col("k1", "integer", False), _col("k2", "text", False), _col("a_id", "integer")],
            "foreign_keys": [{"name": "z_a", "columns": ["a_id"], "ref_table": "a", "ref_columns": ["id"]}],
        },
    ]
}

CYCLE_FIXTURE: dict[str, Any] = {
    "tables": {
        "a": [{"id": 1, "b_id": 1}, {"id": 2, "b_id": None}],
        "b": [{"id": 1, "a_id": 1}],
        "x": [{"id": 1, "y_id": 1}],
        "y": [{"id": 1, "x_id": 1}],
        "z": [{"k1": 1, "k2": "one", "a_id": 2}],
    }
}

PREDICATES: list[dict[str, Any]] = [
    {
        "id": "overship",
        "scope_table": "public.orders",
        "quantifier": "exists",
        "predicate": {
            "kind": "cmp",
            "left": {
                "kind": "agg",
                "fn": "sum",
                "table": "public.order_items",
                "column": "qty",
                "via_fk": "items_order_fk",
            },
            "op": "gt",
            "right": {"kind": "col", "table": "public.orders", "column": "quantity"},
        },
    },
    {
        "id": "placed_2024",
        "scope_table": "public.orders",
        "quantifier": "forall",
        "predicate": {
            "kind": "date_range",
            "expr": {"kind": "col", "table": "public.orders", "column": "placed"},
            "min": "2024-01-01",
            "max": "2024-12-31",
        },
    },
]

HASH_FIXTURES: dict[str, dict[str, Any]] = {
    "empty": {"tables": {}},
    "shop": SHOP_FIXTURE,
    "escapes": {
        "tables": {
            "t": [
                {
                    "quote": 'say "hi"',
                    "backslash": "C:\\temp\\new",
                    "controls": "tab\tnl\ncr\rbell\u0007nul\u0000del\u007f",
                    "unicode": "Zoë \u2013 東京 🚀 \u2028\u2029 \ufeff",
                    "bools": True,
                    "nothing": None,
                    "neg": -9223372036854775808,
                    "big": 9223372036854775807,
                    "zero": 0,
                    "decimal_text": "1.50",
                    "": "empty key",
                    "Ä": "sorted by code point",
                    "a": "lower",
                    "B": "upper",
                }
            ],
            "Z": [{}],
            "a.b": [{"k": 1}, {"k": 2}],
        }
    },
}


def _req(request_id: str, operation: str, payload: dict[str, Any] | None = None, **extra: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"request_id": request_id, "protocol_version": ENGINE_PROTOCOL, "operation": operation}
    if payload is not None:
        out["input"] = payload
    out.update(extra)
    return out


def _score_item(candidate_hash: str, matched: bool, rows: int, size: int) -> dict[str, Any]:
    return {
        "candidate_hash": candidate_hash,
        "matched": matched,
        "constraints_ok": True,
        "safety_ok": True,
        "rows": rows,
        "bytes": size,
    }


def requests() -> list[dict[str, Any]]:
    """The golden request sequence (order matters: responses are compared line by line)."""
    items_root = [{"table": "public.order_items", "key": [12, 1]}]
    return [
        _req("info", "engine.info"),
        {"request_id": "info-default-protocol", "operation": "engine.info"},
        _req("validate-ok", "graph.validate", {"schema": SHOP_SCHEMA, "fixture": SHOP_FIXTURE}),
        _req("validate-broken", "graph.validate", {"schema": SHOP_SCHEMA, "fixture": BROKEN_FIXTURE}),
        _req("validate-cycles", "graph.validate", {"schema": CYCLE_SCHEMA, "fixture": CYCLE_FIXTURE}),
        _req("scc-shop", "graph.scc", {"schema": SHOP_SCHEMA}),
        _req("scc-cycles", "graph.scc", {"schema": CYCLE_SCHEMA}),
        _req("closure-parents", "graph.closure", {"schema": SHOP_SCHEMA, "fixture": SHOP_FIXTURE, "roots": items_root}),
        _req(
            "closure-children",
            "graph.closure",
            {
                "schema": SHOP_SCHEMA,
                "fixture": SHOP_FIXTURE,
                "roots": [{"table": "public.orders", "key": [10]}],
                "include_children_via": ["items_order_fk"],
            },
        ),
        _req(
            "reduce-first",
            "reduce.next_candidate",
            {"schema": SHOP_SCHEMA, "reference_fixture": SHOP_FIXTURE, "roots": items_root, "max_evaluations": 50},
        ),
        _req(
            "generate-targeted",
            "candidate.generate",
            {
                "schema": SHOP_SCHEMA,
                "predicates": PREDICATES,
                "targets": [{"table": "public.orders", "min_rows": 2}],
                "seed": 42,
            },
        ),
        _req(
            "generate-negative",
            "candidate.generate",
            {
                "schema": SHOP_SCHEMA,
                "predicates": PREDICATES,
                "seed": 42,
                "strategy": "negative_control",
                "base_fixture": SHOP_FIXTURE,
            },
        ),
        _req(
            "generate-mutation",
            "candidate.generate",
            {
                "schema": SHOP_SCHEMA,
                "predicates": PREDICATES,
                "seed": 7,
                "strategy": "mutation",
                "mutation_index": 3,
                "base_fixture": SHOP_FIXTURE,
                "sensitive_columns": ["public.customers.name"],
                "forbidden_values": ["ada@example.test"],
            },
        ),
        _req(
            "score",
            "candidate.score",
            {
                "candidates": [
                    _score_item("sha256:bb", True, 4, 90),
                    _score_item("sha256:aa", True, 4, 80),
                    _score_item("sha256:cc", False, 1, 10),
                ]
            },
        ),
        _req("err-unknown-op", "graph.explode", {}),
        _req("err-protocol", "engine.info", protocol_version="bugclone.engine.v0"),
        _req("err-missing-field", "graph.validate", {"schema": SHOP_SCHEMA}),
        _req(
            "err-float",
            "graph.validate",
            {"schema": SHOP_SCHEMA, "fixture": {"tables": {"public.orders": [{"total": 1.5}]}}},
        ),
        _req(
            "err-schema-mismatch",
            "graph.scc",
            {
                "schema": {
                    "tables": [
                        {
                            "name": "t",
                            "columns": [_col("x", "integer")],
                            "foreign_keys": [
                                {"name": "f", "columns": ["x"], "ref_table": "nope", "ref_columns": ["id"]}
                            ],
                        }
                    ]
                }
            },
        ),
        _req(
            "err-unknown-root",
            "graph.closure",
            {"schema": SHOP_SCHEMA, "fixture": SHOP_FIXTURE, "roots": [{"table": "public.orders", "key": [999]}]},
        ),
        _req(
            "err-unsupported-predicate",
            "candidate.generate",
            {
                "schema": SHOP_SCHEMA,
                "predicates": [
                    {
                        "id": "unreachable",
                        "scope_table": "public.customers",
                        "predicate": {
                            "kind": "cmp",
                            "left": {"kind": "col", "table": "public.order_items", "column": "qty"},
                            "op": "gt",
                            "right": {"kind": "lit", "value": 1},
                        },
                    }
                ],
            },
        ),
        _req(
            "err-budget",
            "candidate.generate",
            {"schema": SHOP_SCHEMA, "targets": [{"table": "public.order_items", "min_rows": 500}], "max_rows": 100},
        ),
    ]


def hashes() -> list[dict[str, Any]]:
    """Python-computed content hashes of fixtures with tricky canonical encodings."""
    out = []
    for name, body in HASH_FIXTURES.items():
        fx = Fixture.model_validate(body)
        out.append(
            {
                "name": name,
                "fixture": fx.model_dump(mode="json", by_alias=True),
                "hash": content_hash(fx),
                "bytes": len(canonical_json(fx).encode("utf-8")),
            }
        )
    return out


def golden_dir(root: Path | None = None) -> Path:
    """``packages/engine-rs/testdata/golden`` of the repository containing this module."""
    base = root or Path(__file__).resolve().parents[4]
    return base.joinpath(*GOLDEN_DIR_PARTS)


def jsonl(items: list[dict[str, Any]]) -> str:
    return "".join(json.dumps(i, ensure_ascii=False, separators=(",", ":")) + "\n" for i in items)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Regenerate the engine golden JSONL fixtures.")
    parser.add_argument("--write", action="store_true", help="write requests.jsonl and hashes.json")
    parser.add_argument("--record", metavar="ENGINE_BIN", help="run this engine binary and store responses.jsonl")
    parser.add_argument("--dir", type=Path, default=None, help="golden directory (default: repository testdata)")
    args = parser.parse_args(argv)
    if not (args.write or args.record):
        parser.error("nothing to do: pass --write and/or --record")
    out_dir: Path = args.dir or golden_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    reqs = jsonl(requests())
    if args.write:
        (out_dir / "requests.jsonl").write_text(reqs, encoding="utf-8", newline="\n")
        body = json.dumps(hashes(), ensure_ascii=False, indent=2) + "\n"
        (out_dir / "hashes.json").write_text(body, encoding="utf-8", newline="\n")
    if args.record:
        proc = subprocess.run(
            [args.record, "serve"], input=reqs.encode("utf-8"), capture_output=True, check=False, timeout=300
        )
        if proc.returncode != 0:
            sys.stderr.write(f"engine exited with status {proc.returncode} while recording\n")
            return 1
        (out_dir / "responses.jsonl").write_bytes(proc.stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
