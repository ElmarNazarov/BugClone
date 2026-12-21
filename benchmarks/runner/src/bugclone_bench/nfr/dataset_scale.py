# SPDX-License-Identifier: Apache-2.0
"""NFR-09: reference dataset scale through the Rust engine (small and medium profiles).

``python -m bugclone_bench nfr dataset-scale [--profiles small,medium] [--engine-image bugclone/engine:dev]``

Profiles (Master NFR-09): **small** = 50,000 rows over 10 tables, **medium** = 1,000,000 rows over
100 tables. The synthetic graph is deterministic: tables ``public.t000..`` form a tree (fan-out 4)
of single-column foreign keys, every table has an integer primary key, a nullable parent reference,
a text code, a numeric amount and a date; exactly one row of the last table carries an orphan
parent id, so validation must report exactly one violation.

For every profile the engine (``EngineClient``: a long-lived ``bugclone-engine serve`` process, in
container mode when ``BUGCLONE_ENGINE_IMAGE`` is set) runs, each timed end to end including the JSON
transfer: ``graph.validate`` on the whole fixture, ``graph.closure`` of 10 rows of the deepest table,
and the first ``reduce.next_candidate`` step for one root. The pure-Python reference computes the same
answers and must agree. Finally a request beyond the engine's declared limit
(``candidate.generate`` with ``max_rows`` = 2,000,000) must be refused with a typed, actionable error
instead of a crash. A profile is ``PASS`` when every operation succeeds within the engine's own
per-request budget and agrees with the reference.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import Callable
from typing import Any

from bugclone_bench.nfr.common import NfrReport, header_markdown, host_facts, notes_markdown, now

PROFILES: dict[str, tuple[int, int]] = {"small": (10, 50_000), "medium": (100, 1_000_000)}
FANOUT = 4
ENV_IMAGE = "BUGCLONE_ENGINE_IMAGE"
ENV_BIN = "BUGCLONE_ENGINE_BIN"
CALL_TIMEOUT_S = 600.0


def table_name(index: int) -> str:
    return f"public.t{index:03d}"


def parent_of(index: int) -> int | None:
    return None if index == 0 else (index - 1) // FANOUT


def _col(name: str, kind: str, nullable: bool = True) -> dict[str, Any]:
    return {"name": name, "type": {"kind": kind}, "nullable": nullable}


def build_schema(tables: int) -> dict[str, Any]:
    out: list[dict[str, Any]] = []
    for k in range(tables):
        table: dict[str, Any] = {
            "name": table_name(k),
            "primary_key": ["id"],
            "columns": [
                _col("id", "integer", False),
                _col("parent_id", "integer"),
                _col("code", "text", False),
                _col("amount", "numeric"),
                _col("created", "date"),
            ],
        }
        parent = parent_of(k)
        if parent is not None:
            table["foreign_keys"] = [
                {
                    "name": f"t{k:03d}_parent_fk",
                    "columns": ["parent_id"],
                    "ref_table": table_name(parent),
                    "ref_columns": ["id"],
                }
            ]
        out.append(table)
    return {"tables": out}


def rows_per_table(tables: int, total_rows: int) -> list[int]:
    base = total_rows // tables
    counts = [base] * tables
    counts[-1] += total_rows - base * tables
    return counts


def build_fixture(tables: int, total_rows: int) -> dict[str, Any]:
    counts = rows_per_table(tables, total_rows)
    data: dict[str, list[dict[str, Any]]] = {}
    for k in range(tables):
        parent = parent_of(k)
        n_parent = counts[parent] if parent is not None else 0
        rows = []
        for i in range(counts[k]):
            rows.append(
                {
                    "id": i,
                    "parent_id": (i * 7) % n_parent if parent is not None else None,
                    "code": f"k{k}-{i}",
                    "amount": f"{i % 1000}.{i % 100:02d}",
                    "created": f"2026-{1 + i % 12:02d}-{1 + i % 28:02d}",
                }
            )
        data[table_name(k)] = rows
    last = data[table_name(tables - 1)]
    parent_count = counts[parent_of(tables - 1) or 0]
    last[-1]["parent_id"] = parent_count + 5  # the single planted orphan
    return {"tables": data}


def deepest_roots(fixture: dict[str, Any], tables: int, count: int) -> list[dict[str, Any]]:
    rows = fixture["tables"][table_name(tables - 1)]
    step = max(1, (len(rows) - 1) // count)
    return [{"table": table_name(tables - 1), "key": [rows[i]["id"]]} for i in range(0, len(rows) - 1, step)][:count]


def runner_kind() -> str:
    if os.environ.get(ENV_BIN):
        return "binary"
    return "container" if os.environ.get(ENV_IMAGE) else "binary (discovered)"


async def _timed(client: Any, operation: str, payload: dict[str, Any]) -> tuple[float, dict[str, Any]]:
    began = time.perf_counter()
    result: dict[str, Any] = await client.call(operation, payload)
    return time.perf_counter() - began, result


def _timed_sync(fn: Callable[[], Any]) -> tuple[float, Any]:
    began = time.perf_counter()
    value = fn()
    return time.perf_counter() - began, value


async def run_profile(name: str, tables: int, total_rows: int, *, check_reference: bool) -> dict[str, Any]:
    from bugclone_engine import reference
    from bugclone_engine.client import EngineCallError, EngineClient

    info: dict[str, Any] = {"profile": name, "tables": tables, "rows": total_rows}
    build_s, fixture = _timed_sync(lambda: build_fixture(tables, total_rows))
    schema = build_schema(tables)
    info["fixture_build_s"] = round(build_s, 3)
    info["fixture_json_bytes"] = len(json.dumps(fixture, separators=(",", ":")).encode("utf-8"))
    roots = deepest_roots(fixture, tables, 10)
    one_root = roots[:1]
    operations: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    try:
        async with EngineClient(timeout_s=CALL_TIMEOUT_S) as client:
            engine_info = await client.info()
            info["engine_version"] = getattr(engine_info, "engine_version", None) or str(engine_info)[:80]
            seconds, validate = await _timed(client, "graph.validate", {"schema": schema, "fixture": fixture})
            operations["graph.validate"] = {
                "seconds": round(seconds, 3),
                "valid": validate.get("valid"),
                "violations": len(validate.get("violations", [])),
            }
            seconds, closure = await _timed(
                client,
                "graph.closure",
                {"schema": schema, "fixture": fixture, "roots": roots, "include_children_via": []},
            )
            operations["graph.closure"] = {"seconds": round(seconds, 3), "row_count": closure.get("row_count")}
            seconds, step = await _timed(
                client,
                "reduce.next_candidate",
                {"schema": schema, "reference_fixture": fixture, "roots": one_root, "max_evaluations": 100},
            )
            best = step.get("best") or {}
            candidate = step.get("candidate") or {}
            operations["reduce.next_candidate"] = {
                "seconds": round(seconds, 3),
                "best_rows": best.get("row_count"),
                "candidate_removed": len(candidate.get("removed", []) or []) if candidate else 0,
                "best_hash": best.get("candidate_hash"),
                "candidate_hash": candidate.get("candidate_hash") if candidate else None,
            }
            try:
                await client.call(
                    "candidate.generate", {"schema": build_schema(2), "targets": [], "max_rows": 2_000_000}
                )
                info["limit_probe"] = {"refused": False, "detail": "the engine accepted max_rows above its limit"}
            except EngineCallError as exc:
                info["limit_probe"] = {
                    "refused": True,
                    "code": str(getattr(exc.code, "value", exc.code)),
                    "message": str(exc.message)[:200],
                    "field": (exc.details or {}).get("field") or (exc.details or {}).get("path"),
                }
    except EngineCallError as exc:
        errors.append(f"{getattr(exc.code, 'value', exc.code)}: {str(exc.message)[:200]}")
    except Exception as exc:  # the engine bridge of another package: report the class, never data
        errors.append(f"{exc.__class__.__name__}: {str(exc)[:200]}")
    info["operations"] = operations

    agreement: dict[str, Any] = {}
    if check_reference and not errors:
        seconds, py_validate = _timed_sync(lambda: reference.validate_dict(schema, fixture))
        agreement["graph.validate"] = {
            "python_s": round(seconds, 3),
            "agree": py_validate["valid"] == operations["graph.validate"]["valid"]
            and len(py_validate["violations"]) == operations["graph.validate"]["violations"],
        }
        seconds, py_closure = _timed_sync(lambda: reference.closure_dict(schema, fixture, roots, []))
        agreement["graph.closure"] = {
            "python_s": round(seconds, 3),
            "agree": py_closure["row_count"] == operations["graph.closure"]["row_count"],
        }
        seconds, py_step = _timed_sync(lambda: reference.reduce_first_step_dict(schema, fixture, one_root))
        rust_step = operations["reduce.next_candidate"]
        py_candidate = py_step.get("candidate")
        agreement["reduce.next_candidate"] = {
            "python_s": round(seconds, 3),
            "agree": py_step["best"]["candidate_hash"] == rust_step["best_hash"]
            and (py_candidate is None or py_candidate["candidate_hash"] == rust_step["candidate_hash"]),
        }
    info["reference"] = agreement
    info["errors"] = errors
    expected_violations = operations.get("graph.validate", {}).get("violations") == 1
    probe_ok = bool(info.get("limit_probe", {}).get("refused"))
    agree_ok = all(entry["agree"] for entry in agreement.values()) if check_reference else True
    if errors or len(operations) < 3:
        info["status"] = "FAIL"
        info["reason"] = "; ".join(errors) or "not every operation completed"
    elif not expected_violations:
        info["status"] = "FAIL"
        info["reason"] = "validation did not report exactly the one planted orphan"
    elif not agree_ok:
        info["status"] = "FAIL"
        info["reason"] = "the engine and the Python reference disagree"
    elif not probe_ok:
        info["status"] = "FAIL"
        info["reason"] = "the over-limit request was not refused with a typed error"
    else:
        info["status"] = "PASS"
        slowest = max(op["seconds"] for op in operations.values())
        info["reason"] = f"all operations completed (slowest {slowest} s), results agree, over-limit request refused"
    return info


async def measure(profiles: list[str], *, run_label: str, command: str, check_reference: bool = True) -> NfrReport:
    started = now()
    results = []
    for name in profiles:
        tables, rows = PROFILES[name]
        results.append(await run_profile(name, tables, rows, check_reference=check_reference))
    statuses = [r["status"] for r in results]
    if all(s == "PASS" for s in statuses):
        verdict, reason = "PASS", "every profile completed with agreeing results and a refused over-limit request"
    elif any(s == "PASS" for s in statuses):
        failed = ", ".join(r["profile"] for r in results if r["status"] != "PASS")
        verdict, reason = "PARTIAL", f"not met for: {failed}"
    else:
        verdict, reason = "FAIL", "no profile met the criteria"
    return NfrReport(
        requirement="NFR-09",
        title="Dataset scale (small and medium reference profiles) through the Rust engine",
        run_label=run_label,
        started_at=started,
        finished_at=now(),
        command=command,
        host=host_facts(probe_docker=runner_kind() == "container"),
        method=[
            "Deterministic synthetic FK tree (fan-out 4), integer PKs, one planted orphan row; small = 50,000 rows / "
            "10 tables, medium = 1,000,000 rows / 100 tables (Master NFR-09).",
            f"Engine runner: {runner_kind()} (`EngineClient`, one long-lived `bugclone-engine serve`; in container "
            "mode the JSON goes through the `docker run -i` pipe, no network, read-only, 4 GiB memory limit).",
            "Timed per call, end to end (client encode, transfer, engine work, response decode): graph.validate of "
            "the whole fixture, graph.closure of 10 deepest rows, the first reduce.next_candidate step for 1 root.",
            "The pure-Python reference (`bugclone_engine.reference`) recomputes the same answers; results must agree.",
            "Limit probe: candidate.generate with max_rows = 2,000,000 must be refused with a typed error.",
        ],
        parameters={"profiles": profiles, "fanout": FANOUT, "engine_runner": runner_kind()},
        results={"profiles": results},
        verdict=verdict,
        verdict_reason=reason,
        notes=[
            "Timings include the host-to-container pipe; the native engine on Linux is faster (see the NFR-11 report).",
            "The planted orphan makes graph.validate report exactly one violation; a valid fixture of the same size "
            "would cost the same.",
        ],
    )


def render_markdown(report: NfrReport) -> str:
    lines = header_markdown(report)
    lines += [
        "## Results",
        "",
        "| Profile | Tables | Rows | Fixture JSON | validate s | closure s (rows) | reduce step s | "
        "Python ref s (v/c/r) | Agree | Limit probe | Status |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---|---|---|",
    ]
    for p in report.results.get("profiles", []):
        ops = p.get("operations", {})
        ref = p.get("reference", {})
        probe = p.get("limit_probe", {})
        mib = p.get("fixture_json_bytes", 0) / 1024**2
        validate = ops.get("graph.validate", {})
        closure = ops.get("graph.closure", {})
        reduce = ops.get("reduce.next_candidate", {})
        ref_times = "/".join(str(ref.get(op, {}).get("python_s", "-")) for op in ops)
        agree = all(v.get("agree") for v in ref.values()) if ref else None
        probe_text = f"refused {probe.get('code')}" if probe.get("refused") else "NOT refused"
        lines.append(
            f"| {p['profile']} | {p['tables']} | {p['rows']:,} | {mib:.1f} MiB | {validate.get('seconds', '-')} | "
            f"{closure.get('seconds', '-')} ({closure.get('row_count', '-')}) | {reduce.get('seconds', '-')} | "
            f"{ref_times} | {agree} | {probe_text} | **{p['status']}** |"
        )
    lines.append("")
    for p in report.results.get("profiles", []):
        lines.append(f"* {p['profile']}: {p['reason']} (fixture built in {p.get('fixture_build_s')} s)")
        for error in p.get("errors", []):
            lines.append(f"  * error: {error}")
    lines.append("")
    lines += notes_markdown(report.notes)
    return "\n".join(lines)


def run_sync(profiles: list[str], *, run_label: str, command: str, check_reference: bool = True) -> NfrReport:
    return asyncio.run(measure(profiles, run_label=run_label, command=command, check_reference=check_reference))
