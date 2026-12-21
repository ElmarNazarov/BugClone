# SPDX-License-Identifier: Apache-2.0
"""NFR-11 benchmark: Rust engine vs the pure-Python reference on synthetic FK graphs.

``python -m bugclone_engine.bench [--sizes 10000,100000,1000000] [--repeat 3] [--memory]``

For every graph size and operation (``graph.validate``, ``graph.closure``, the first
``reduce.next_candidate`` step) it measures median wall times:

* ``rust_process_s``: ``bugclone-engine once`` on the pre-encoded request -- the whole engine
  process: start, reading, JSON parse, graph work and JSON output (the NFR-11 metric);
* ``rust_roundtrip_s``: a call through :class:`EngineClient` on a running ``serve`` process,
  including the client's JSON encoding, asyncio pipe transfer and response validation;
* ``python_s``: the reference implementation on already-parsed dictionaries, computing the same
  answer (for the reduction step: best, candidate, removed rows and hashes; not the opaque state).

``speedup = python_s / rust_process_s`` is compared with the NFR-11 target of 2x;
``speedup_roundtrip = python_s / rust_roundtrip_s`` is reported as well. Both engine paths must
agree with the reference (validity and violation count, closure row count, candidate/best hashes
and removed rows) or the report status is ``DISAGREEMENT``.

``--memory`` adds the Python peak allocation (``tracemalloc``) and, for a native engine on Linux,
the engine's peak RSS (``VmHWM``). The report is printed as JSON; when the engine cannot be
started the report has ``"status": "BLOCKED"`` with a remediation and the exit code is 2.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import statistics
import subprocess
import sys
import time
import tracemalloc
from collections.abc import Callable
from pathlib import Path
from typing import Any

from bugclone_domain.enums import EngineErrorCode
from bugclone_domain.errors import BackendUnavailableError
from bugclone_domain.version import ENGINE_PROTOCOL
from bugclone_engine import reference
from bugclone_engine.client import EngineCallError, EngineClient, resolve_engine_command

TARGET_SPEEDUP = 2.0
DEFAULT_SIZES = (10_000, 100_000)
OPERATIONS = ("graph.validate", "graph.closure", "reduce.next_candidate")


def _col(name: str, kind: str, nullable: bool = True) -> dict[str, Any]:
    return {"name": name, "type": {"kind": kind}, "nullable": nullable}


BENCH_SCHEMA: dict[str, Any] = {
    "tables": [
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
        {
            "name": "public.customers",
            "primary_key": ["id"],
            "uniques": [{"name": "customers_email_key", "columns": ["email"]}],
            "columns": [_col("id", "integer", False), _col("email", "text", False), _col("tier", "smallint")],
        },
        {
            "name": "public.orders",
            "primary_key": ["id"],
            "columns": [
                _col("id", "integer", False),
                _col("customer_id", "integer", False),
                _col("placed", "date"),
                _col("total", "numeric"),
            ],
            "foreign_keys": [
                {
                    "name": "orders_customer_fk",
                    "columns": ["customer_id"],
                    "ref_table": "public.customers",
                    "ref_columns": ["id"],
                }
            ],
        },
        {
            "name": "public.order_items",
            "primary_key": ["order_id", "line"],
            "columns": [
                _col("order_id", "integer", False),
                _col("line", "integer", False),
                _col("category_id", "integer"),
                _col("qty", "integer", False),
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
    ]
}


def build_graph(total_rows: int) -> dict[str, Any]:
    """Deterministic fixture with ``total_rows`` rows: 1% categories (a tree), 10% customers,
    30% orders and the rest order items (composite keys, nullable category references)."""
    if total_rows < 10:
        raise ValueError("total_rows must be at least 10")
    n_cat = max(1, total_rows // 100)
    n_cust = max(1, total_rows // 10)
    n_ord = max(1, total_rows * 3 // 10)
    n_item = total_rows - n_cat - n_cust - n_ord
    categories = [{"id": i, "parent_id": (i - 1) // 4 if i else None, "label": f"c{i}"} for i in range(n_cat)]
    customers = [{"id": i, "email": f"user{i}@example.test", "tier": i % 3} for i in range(n_cust)]
    orders = [
        {
            "id": i,
            "customer_id": (i * 7) % n_cust,
            "placed": f"2024-{1 + i % 12:02d}-{1 + i % 28:02d}",
            "total": f"{i % 1000}.{i % 100:02d}",
        }
        for i in range(n_ord)
    ]
    items = [
        {"order_id": i % n_ord, "line": i // n_ord, "category_id": (i % n_cat) if i % 5 else None, "qty": 1 + i % 9}
        for i in range(n_item)
    ]
    return {
        "tables": {
            "public.categories": categories,
            "public.customers": customers,
            "public.orders": orders,
            "public.order_items": items,
        }
    }


def _roots(fixture: dict[str, Any], count: int) -> list[dict[str, Any]]:
    orders = fixture["tables"]["public.orders"]
    step = max(1, len(orders) // count)
    return [{"table": "public.orders", "key": [orders[i]["id"]]} for i in range(0, len(orders), step)][:count]


def _item_root(fixture: dict[str, Any]) -> list[dict[str, Any]]:
    item = fixture["tables"]["public.order_items"][len(fixture["tables"]["public.order_items"]) // 2]
    return [{"table": "public.order_items", "key": [item["order_id"], item["line"]]}]


def _bench_process(
    argv: list[str], operation: str, payload: dict[str, Any], repeat: int, timeout_s: float
) -> tuple[list[float], dict[str, Any]]:
    """Wall times of ``bugclone-engine once`` on the pre-encoded request (process start, reading,
    JSON parse, graph work, JSON output) and the last result."""
    request = {"request_id": "bench", "protocol_version": ENGINE_PROTOCOL, "operation": operation, "input": payload}
    data = json.dumps(request, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    times: list[float] = []
    result: dict[str, Any] = {}
    for _ in range(repeat):
        started = time.perf_counter()
        proc = subprocess.run(argv, input=data, capture_output=True, timeout=timeout_s, check=False)
        times.append(time.perf_counter() - started)
        response = json.loads(proc.stdout)
        if proc.returncode != 0 or not response.get("ok"):
            raise EngineCallError(EngineErrorCode.ENGINE_ERROR, f"engine once failed for {operation}")
        result = response["result"]
    return times, result


def _peak_rss(pid: int | None) -> int | None:
    if pid is None:
        return None
    status = Path(f"/proc/{pid}/status")
    try:
        text = status.read_text(encoding="ascii")
    except OSError:
        return None
    for line in text.splitlines():
        if line.startswith("VmHWM:"):
            return int(line.split()[1]) * 1024
    return None


def _python_peak(fn: Callable[[], Any]) -> int:
    tracemalloc.start()
    try:
        fn()
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def _cases(fixture: dict[str, Any]) -> dict[str, tuple[dict[str, Any], Callable[[], Any], Callable[[Any, Any], bool]]]:
    schema = BENCH_SCHEMA
    roots = _roots(fixture, 100)
    item_root = _item_root(fixture)

    def agree_validate(rust: Any, py: Any) -> bool:
        return bool(rust["valid"] == py["valid"] and len(rust["violations"]) == len(py["violations"]))

    def agree_closure(rust: Any, py: Any) -> bool:
        return bool(rust["row_count"] == py["row_count"])

    def agree_reduce(rust: Any, py: Any) -> bool:
        if rust["best"]["candidate_hash"] != py["best"]["candidate_hash"]:
            return False
        if py["candidate"] is None:
            return True
        cand = rust["candidate"]
        return bool(
            cand["candidate_hash"] == py["candidate"]["candidate_hash"]
            and cand["removed"] == py["candidate"]["removed"]
        )

    return {
        "graph.validate": (
            {"schema": schema, "fixture": fixture},
            lambda: reference.validate_dict(schema, fixture),
            agree_validate,
        ),
        "graph.closure": (
            {"schema": schema, "fixture": fixture, "roots": roots, "include_children_via": ["items_order_fk"]},
            lambda: reference.closure_dict(schema, fixture, roots, ["items_order_fk"]),
            agree_closure,
        ),
        "reduce.next_candidate": (
            {"schema": schema, "reference_fixture": fixture, "roots": item_root, "max_evaluations": 100},
            lambda: reference.reduce_first_step_dict(schema, fixture, item_root),
            agree_reduce,
        ),
    }


async def _bench_rust(
    binary: str | None, operation: str, payload: dict[str, Any], repeat: int, timeout_s: float
) -> tuple[list[float], Any, int | None]:
    times: list[float] = []
    result: Any = None
    async with EngineClient(binary, timeout_s=timeout_s) as client:
        for _ in range(repeat):
            started = time.perf_counter()
            result = await client.call(operation, payload)
            times.append(time.perf_counter() - started)
        rss = _peak_rss(client.pid)
    return times, result, rss


def run(
    sizes: tuple[int, ...] = DEFAULT_SIZES,
    repeat: int = 3,
    operations: tuple[str, ...] = OPERATIONS,
    binary: str | None = None,
    memory: bool = False,
    timeout_s: float = 600.0,
) -> dict[str, Any]:
    """Run the benchmark and return the JSON-serializable report."""
    report: dict[str, Any] = {
        "nfr": "NFR-11",
        "target_speedup": TARGET_SPEEDUP,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "method": (
            "median wall time. rust_process_s: `bugclone-engine once` on the pre-encoded request (NFR-11 metric); "
            "rust_roundtrip_s: EngineClient call incl. client JSON encode/decode and pipe transfer; "
            "python_s: reference on parsed dicts computing the same answer"
        ),
        "results": [],
    }
    try:
        info = asyncio.run(_engine_info(binary, timeout_s))
    except (BackendUnavailableError, EngineCallError) as exc:
        report.update({"status": "BLOCKED", "reason": str(exc), "details": getattr(exc, "details", {})})
        return report
    report["engine_version"] = info["engine_version"]
    once_argv = resolve_engine_command(binary)
    once_argv[-1] = "once"
    results: list[dict[str, Any]] = report["results"]
    for rows in sizes:
        fixture = build_graph(rows)
        for operation, (payload, py_fn, agree) in _cases(fixture).items():
            if operation not in operations:
                continue
            rust_times, rust_result, rss = asyncio.run(_bench_rust(binary, operation, payload, repeat, timeout_s))
            process_times, process_result = _bench_process(once_argv, operation, payload, repeat, timeout_s)
            py_times: list[float] = []
            py_result: Any = None
            for _ in range(repeat):
                started = time.perf_counter()
                py_result = py_fn()
                py_times.append(time.perf_counter() - started)
            roundtrip_s = statistics.median(rust_times)
            process_s = statistics.median(process_times)
            python_s = statistics.median(py_times)
            speedup = python_s / process_s
            entry: dict[str, Any] = {
                "rows": rows,
                "operation": operation,
                "repeat": repeat,
                "rust_process_s": round(process_s, 6),
                "rust_roundtrip_s": round(roundtrip_s, 6),
                "python_s": round(python_s, 6),
                "speedup": round(speedup, 3),
                "speedup_roundtrip": round(python_s / roundtrip_s, 3),
                "meets_target": round(speedup, 3) >= TARGET_SPEEDUP,
                "agree": agree(rust_result, py_result) and agree(process_result, py_result),
            }
            if memory:
                entry["python_peak_bytes"] = _python_peak(py_fn)
                entry["rust_peak_rss_bytes"] = rss
            results.append(entry)
    largest = max(sizes) if sizes else 0
    at_largest = [r for r in results if r["rows"] == largest]
    report["summary"] = {
        "operations_meeting_target": sum(1 for r in results if r["meets_target"]),
        "total": len(results),
        "all_agree": all(r["agree"] for r in results),
        "meets_target_at_largest_size": bool(at_largest) and all(r["meets_target"] for r in at_largest),
    }
    report["status"] = "OK" if report["summary"]["all_agree"] else "DISAGREEMENT"
    return report


async def _engine_info(binary: str | None, timeout_s: float) -> dict[str, Any]:
    async with EngineClient(binary, timeout_s=timeout_s) as client:
        info: dict[str, Any] = (await client.info()).model_dump(mode="json")
        return info


def _sizes(text: str) -> tuple[int, ...]:
    out = tuple(int(part.replace("_", "")) for part in text.split(",") if part.strip())
    if not out or any(n < 10 for n in out):
        raise argparse.ArgumentTypeError("sizes must be integers >= 10")
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="NFR-11 engine benchmark (Rust vs Python reference)")
    parser.add_argument("--sizes", type=_sizes, default=DEFAULT_SIZES, help="comma-separated row counts")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--ops", default=",".join(OPERATIONS), help="comma-separated operations")
    parser.add_argument("--binary", default=None, help="engine binary (default: discovery as in EngineClient)")
    parser.add_argument("--memory", action="store_true", help="also measure peak memory")
    parser.add_argument("--timeout", type=float, default=600.0, help="per-call timeout in seconds")
    parser.add_argument("--out", type=Path, default=None, help="also write the JSON report to this file")
    args = parser.parse_args(argv)
    if args.repeat < 1:
        parser.error("--repeat must be >= 1")
    ops = tuple(op for op in args.ops.split(",") if op)
    unknown = [op for op in ops if op not in OPERATIONS]
    if unknown:
        parser.error(f"unknown operations: {', '.join(unknown)}")
    report = run(args.sizes, args.repeat, ops, args.binary, args.memory, args.timeout)
    text = json.dumps(report, indent=2)
    sys.stdout.write(text + "\n")
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8", newline="\n")
    return 2 if report["status"] == "BLOCKED" else 0


if __name__ == "__main__":
    raise SystemExit(main())
