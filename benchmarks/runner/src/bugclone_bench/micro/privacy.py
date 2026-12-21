# SPDX-License-Identifier: Apache-2.0
"""Privacy scanning throughput: ``scan_text``, ``scan_json`` and the export ``leak_gate`` over
synthetic logs, HAR-like JSON and capsule-like files with seeded canaries (all fictional)."""

from __future__ import annotations

import json
import random
from typing import Any

from bugclone_bench.inputs import canary_for
from bugclone_bench.micro.common import MIB, measure, rate
from bugclone_bench.results import MicroBenchResult
from bugclone_privacy import leak_gate, scan_json, scan_text

LEVELS = ("INFO", "DEBUG", "WARN", "ERROR")
PATHS = ("/orders/{id}", "/orders/{id}/ship", "/invoices/{id}/total", "/allocations/{id}/confirm")


def synthetic_log(lines: int, seed: int, canary: str) -> str:
    rng = random.Random(seed)  # noqa: S311 - reproducible fictional data, not security-relevant
    out: list[str] = []
    for i in range(lines):
        path = rng.choice(PATHS).format(id=rng.randint(1000, 9999))
        status = rng.choice((200, 200, 200, 201, 404, 409, 500))
        out.append(
            f"2026-05-14T09:{i // 60 % 60:02d}:{i % 60:02d}Z {rng.choice(LEVELS):5s} api "
            f"request_id=req-{rng.randrange(16**6):06x} method=GET path={path} status={status} "
            f"duration_ms={rng.randint(1, 900)} customer=orders.c{rng.randint(1, 120):04d}@example.invalid"
        )
    out.insert(len(out) // 2, f"2026-05-14T09:30:00Z DEBUG auth session_token={canary} principal=support-07")
    return "\n".join(out) + "\n"


def synthetic_har(entries: int, seed: int, canary: str) -> dict[str, Any]:
    rng = random.Random(seed)  # noqa: S311 - reproducible fictional data, not security-relevant
    items: list[dict[str, Any]] = []
    for i in range(entries):
        token = canary if i == entries // 2 else f"fictional-{rng.randrange(16**8):08x}"
        items.append(
            {
                "request": {
                    "method": "GET",
                    "url": f"http://demo.invalid/invoices/{rng.randint(2001, 2250)}/total?page={i}",
                    "headers": [{"name": "Authorization", "value": f"Bearer {token}"}],
                },
                "response": {
                    "status": rng.choice((200, 500)),
                    "content": {
                        "mimeType": "application/json",
                        "text": json.dumps({"total_cents": rng.randint(0, 10**6)}),
                    },
                },
            }
        )
    return {"log": {"version": "1.2", "entries": items}}


def run_privacy(*, quick: bool) -> MicroBenchResult:
    lines = 2_000 if quick else 20_000
    entries = 200 if quick else 2_000
    repeat = 1 if quick else 5
    canary = canary_for(0, "privacy-micro")
    log = synthetic_log(lines, 7, canary)
    har = synthetic_har(entries, 11, canary)
    log_bytes = len(log.encode("utf-8"))
    har_bytes = len(json.dumps(har).encode("utf-8"))
    files = {
        "reproduction-report.json": json.dumps({"summary": "3/3 matched", "log": log[:20_000]}).encode("utf-8"),
        "fixture.sql": ("INSERT INTO orders VALUES (1042, 115, 34, 15, 'open', '2026-05-02');\n" * 2000).encode(),
        "evidence/app.log": log.encode("utf-8"),
    }
    gate_bytes = sum(len(v) for v in files.values())

    text_timing, text_result = measure(lambda: scan_text(log, canaries=[canary]), repeat=repeat)
    json_timing, json_result = measure(lambda: scan_json(har, canaries=[canary]), repeat=repeat)
    gate_timing, gate_report = measure(lambda: leak_gate(files, canaries=[canary]), repeat=repeat)

    missed = [
        name
        for name, blocked in (
            ("scan_text", text_result.blocked),
            ("scan_json", json_result.blocked),
            ("leak_gate", gate_report.gate.value != "PASSED"),
        )
        if not blocked
    ]
    if missed:
        return MicroBenchResult(
            name="privacy",
            status="ERROR",
            quick=quick,
            reason=f"seeded canary not detected by: {', '.join(missed)}",
        )
    return MicroBenchResult(
        name="privacy",
        status="OK",
        quick=quick,
        metrics={
            "scan_mib_per_s": round(rate(log_bytes / MIB, text_timing.median_s), 3),
            "scan_json_mib_per_s": round(rate(har_bytes / MIB, json_timing.median_s), 3),
            "leak_gate_mib_per_s": round(rate(gate_bytes / MIB, gate_timing.median_s), 3),
            "log_bytes": float(log_bytes),
            "har_bytes": float(har_bytes),
        },
        details={"gate": gate_report.gate.value, "canary_detected": True},
    )
