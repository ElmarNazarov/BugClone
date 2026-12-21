# SPDX-License-Identifier: Apache-2.0
"""Export the raw per-case metrics of a benchmark report in an anonymised, publishable form.

Master §19.7 requires public methodology and raw sanitized metrics. A ``bench-report.v1`` report
holds everything measured, but also run and capsule ids of the server that ran it, the API URL,
the artifact paths that were scanned, stable markers copied from failure output, and free-text
errors that can name host paths, hostnames, users or tokens. This module keeps every measured
number and every ground-truth label and drops or scrubs the rest:

* **dropped**: ``environment.api_url``, run/capsule/campaign/finding ids, ``signature.stable_markers``,
  ``privacy.checked`` (artifact paths), ``dataset.reference_digest``;
* **scrubbed** (free text: ``error``, ``blocked_reason``, ``remediation``, limitations, the run
  label): URLs, absolute Windows/UNC/POSIX paths, e-mail addresses, IP addresses, ``host:port``,
  bearer and vendor tokens, long random strings, the BugClone privacy scanner's findings and any
  extra term (the current user and host name by default) are replaced by ``<placeholder>``s, and
  the text is cut to ``MAX_TEXT`` characters;
* **kept**: suite, case and scenario ids, app, category, label, split, expected and observed
  verdicts, statuses, grades, timings, dataset sizes, budgets, replay/fix outcomes, canary counts,
  coverage counts, gates and the environment facts that describe the hardware and versions.

Usage::

    python -m bugclone_bench.raw_metrics REPORT.json --out DIR [--redact-term TERM ...]

writes ``<stem>.raw-metrics.json``, ``<stem>.cases.csv`` and ``<stem>.scenarios.csv``. Before writing,
the output is checked once more for the redaction terms and absolute paths; if anything survives,
nothing is written and the exit status is 1. Exit 2: the report cannot be read.
"""

from __future__ import annotations

import argparse
import csv
import getpass
import io
import json
import os
import re
import socket
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from bugclone_bench.results import BenchReport, CaseResult, DiscoveryResult
from bugclone_privacy import redact_text

RAW_SCHEMA = "bugclone.bench-raw-metrics.v1"
MAX_TEXT = 300

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s'\"<>()]+", re.I), "<url>"),
    (re.compile(r"(?i)\b(bearer|token|basic)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 <token>"),
    (re.compile(r"\b(gh[pousr]_|github_pat_|bc_|sk-|xox[abpr]-)[A-Za-z0-9_-]{8,}"), "<token>"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"), "<token>"),
    (re.compile(r"\\\\[^\s'\"<>]+"), "<path>"),
    (re.compile(r"\b[A-Za-z]:[\\/][^\s'\"<>]*"), "<path>"),
    (re.compile(r"(?<![\w.~-])(?:~|\.{1,2})?/(?:[^\s/'\"<>]+/)+[^\s'\"<>]*"), "<path>"),
    (re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b"), "<email>"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?\b"), "<ip>"),
    (re.compile(r"\[[0-9a-fA-F:]*:[0-9a-fA-F:]+\](?::\d{1,5})?"), "<ip>"),
    (re.compile(r"\b[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*:\d{2,5}\b"), "<host>"),
    (re.compile(r"\b(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9_-]{32,}\b"), "<secret>"),
]
_LEAK_PATTERNS = [
    re.compile(r"\b[A-Za-z]:(?:\\{1,2}|/)[A-Za-z0-9_.$ -]"),
    re.compile(r"(?<![\w.~<-])/(?:home|Users|root|tmp|var|etc|opt|mnt|srv|private|runner|github)/"),
]


# ------------------------------------------------------------------------------ text
def default_terms() -> list[str]:
    """The current user, host and home directory names: they must never appear in the export."""
    terms: set[str] = set()
    for getter in (getpass.getuser, socket.gethostname):
        try:
            value = getter()
        except (OSError, KeyError):  # pragma: no cover - depends on the host
            continue
        if value:
            terms.add(value)
    for key in ("USER", "USERNAME", "COMPUTERNAME", "HOSTNAME", "RUNNER_NAME"):
        env_value = os.environ.get(key)
        if env_value:
            terms.add(env_value)
    return sorted(t for t in terms if len(t) >= 3)


def _replace_terms(text: str, terms: Iterable[str]) -> str:
    for term in sorted({t for t in terms if t}, key=len, reverse=True):
        text = re.sub(re.escape(term), "<redacted>", text, flags=re.I)
    return text


def scrub(text: str | None, terms: Iterable[str] = ()) -> str | None:
    """Free text with paths, hosts, addresses, users and tokens replaced by placeholders."""
    if text is None:
        return None
    out = _replace_terms(text, terms)
    for pattern, placeholder in _PATTERNS:
        out = pattern.sub(placeholder, out)
    out = str(redact_text(out))
    if len(out) > MAX_TEXT:
        out = out[:MAX_TEXT] + "…"
    return out


def find_leaks(text: str, terms: Iterable[str]) -> list[str]:
    """Terms and absolute-path shapes still present in serialized output (case-insensitive terms)."""
    lowered = text.lower()
    found = [t for t in sorted({t for t in terms if t}) if t.lower() in lowered]
    for pattern in _LEAK_PATTERNS:
        match = pattern.search(text)
        if match:
            found.append(f"path-like text {match.group(0)!r}")
    return found


# ------------------------------------------------------------------------------ records
_ENV_FIELDS = (
    "os",
    "platform",
    "machine",
    "python",
    "cpu_count",
    "memory_bytes",
    "backend",
    "model_provider",
    "model",
    "cache_state",
    "git_commit",
    "docker_server",
    "tool_version",
    "bench_version",
)


def case_record(case: CaseResult, terms: Sequence[str] = ()) -> dict[str, Any]:
    sig = case.signature
    d, b, t, g = case.dataset, case.budget, case.timing, case.grade
    return {
        "suite_id": case.suite_id,
        "case_id": case.case_id,
        "template_id": case.template_id,
        "app": case.app,
        "category": case.category.value,
        "label": case.label.value,
        "split": case.split.value,
        "flags": case.flags.model_dump(mode="json"),
        "expected_verdicts": [v.value for v in case.expected_verdicts],
        "status": case.status.value,
        "verdict": case.verdict.value if case.verdict else None,
        "run_status": case.run_status,
        "matched_replays": case.matched_replays,
        "total_replays": case.total_replays,
        "negative_control": case.negative_control,
        "signature_kind": sig.kind if sig else None,
        "signature_operation_id": sig.operation_id if sig else None,
        "signature_failed_check_ids": list(sig.failed_check_ids) if sig else [],
        "signature_http_status": sig.http_status if sig else None,
        "signature_error_code": sig.error_code if sig else None,
        "data_mode": d.data_mode,
        "dataset_status": d.status,
        "baseline_rows": d.baseline_rows,
        "baseline_bytes": d.baseline_bytes,
        "final_rows": d.final_rows,
        "final_bytes": d.final_bytes,
        "synthetic": d.synthetic,
        "iterations": d.iterations,
        "tested_removals": d.tested_removals,
        "total_removals": d.total_removals,
        "one_minimal": d.one_minimal,
        "candidates": case.candidates,
        "oracle_runs": case.oracle_runs,
        "wall_seconds_used": b.wall_seconds_used,
        "wall_seconds_limit": b.wall_seconds_limit,
        "candidate_runs": b.candidate_runs,
        "candidate_limit": b.candidate_limit,
        "llm_calls": b.llm_calls,
        "llm_call_limit": b.llm_call_limit,
        "tokens": b.tokens,
        "token_limit": b.token_limit,
        "cost_estimate_usd": b.cost_estimate_usd,
        "budget_exhausted": b.exhausted,
        "budget_overrun": b.overrun,
        "enqueue_s": t.enqueue_s,
        "setup_s": t.setup_s,
        "time_to_verdict_s": t.time_to_verdict_s,
        "read_latency_ms": list(t.read_latency_ms),
        "replay_attempted": case.replay.attempted,
        "replay_verdict": case.replay.verdict.value if case.replay.verdict else None,
        "replay_success": case.replay.success,
        "fix_attempted": case.fix.attempted,
        "fix_verdict": case.fix.fix_verdict.value if case.fix.fix_verdict else None,
        "fix_success": case.fix.success,
        "canaries_seeded": case.privacy.canaries_seeded,
        "canary_leaks": case.privacy.leaks,
        "approvals_granted": case.approvals_granted,
        "verdict_correct": g.verdict_correct,
        "false_verified": g.false_verified,
        "signature_match": g.signature_match,
        "minimal_rows_ok": g.minimal_rows_ok,
        "fix_ok": g.fix_ok,
        "grade_notes": [scrub(n, terms) for n in g.notes],
        "blocked_reason": scrub(case.blocked_reason, terms),
        "remediation": scrub(case.remediation, terms),
        "error": scrub(case.error, terms),
    }


def scenario_record(scenario: DiscoveryResult, terms: Sequence[str] = ()) -> dict[str, Any]:
    by_status: dict[str, int] = {}
    for finding in scenario.findings:
        by_status[finding.status.value] = by_status.get(finding.status.value, 0) + 1
    return {
        "suite_id": scenario.suite_id,
        "scenario_id": scenario.scenario_id,
        "template_id": scenario.template_id,
        "app": scenario.app,
        "label": scenario.label.value,
        "split": scenario.split.value,
        "group": scenario.group,
        "arm": scenario.arm,
        "ai_assisted": scenario.ai_assisted,
        "planted_defects": list(scenario.planted_defects),
        "defect_classes": dict(sorted(scenario.defect_classes.items())),
        "status": scenario.status.value,
        "campaign_status": scenario.campaign_status,
        "stop_reason": scrub(scenario.stop_reason, terms),
        "findings_total": len(scenario.findings),
        "findings_by_status": dict(sorted(by_status.items())),
        "findings": [
            {
                "status": f.status.value,
                "invariant_id": f.invariant_id,
                "matched_defect": f.matched_defect,
                "duplicate": f.duplicate_of is not None,
                "confidence": f.confidence,
            }
            for f in scenario.findings
        ],
        "confirmed_defects": list(scenario.confirmed_defects),
        "unmatched_verified": scenario.unmatched_verified,
        "strict_false_positives": scenario.strict_false_positives,
        "time_to_first_verified_s": scenario.time_to_first_verified_s,
        "wall_s": scenario.wall_s,
        "actions": scenario.actions,
        "episodes": scenario.episodes,
        "model_calls": scenario.model_calls,
        "coverage": {k: [v.numerator, v.denominator] for k, v in sorted(scenario.coverage.items())},
        "replay_attempted": scenario.replay_attempted,
        "replay_success": scenario.replay_success,
        "approvals_granted": scenario.approvals_granted,
        "blocked_reason": scrub(scenario.blocked_reason, terms),
        "remediation": scrub(scenario.remediation, terms),
        "error": scrub(scenario.error, terms),
    }


def export(report: BenchReport, *, extra_terms: Iterable[str] = ()) -> dict[str, Any]:
    """The anonymised raw-metrics document of a report."""
    terms = sorted({*extra_terms})
    env = report.environment.model_dump(mode="json")
    return {
        "schema_version": RAW_SCHEMA,
        "source_schema": report.schema_version,
        "run_label": scrub(report.run_label, terms),
        "seed": report.seed,
        "started_at": report.started_at.isoformat(),
        "finished_at": report.finished_at.isoformat(),
        "simulated": report.simulated,
        "overall": report.overall,
        "environment": {k: env.get(k) for k in _ENV_FIELDS},
        "selection": report.selection.model_dump(mode="json"),
        "suites": [s.model_dump(mode="json") for s in report.suites],
        "gates": [
            {
                "id": g.id,
                "reference": g.reference,
                "scope": g.scope,
                "mandatory": g.mandatory,
                "comparator": g.comparator,
                "threshold": g.threshold,
                "value": g.value,
                "status": g.status.value,
            }
            for g in report.gates
        ],
        "cases": [case_record(c, terms) for c in (report.reproduction.cases if report.reproduction else [])],
        "scenarios": [scenario_record(s, terms) for s in (report.discovery.scenarios if report.discovery else [])],
        "limitations": [scrub(n, terms) for n in report.limitations],
        "anonymisation": {
            "dropped": [
                "environment.api_url",
                "run_id",
                "capsule_id",
                "campaign_id",
                "finding_id",
                "duplicate_of (kept as a boolean)",
                "signature.stable_markers",
                "privacy.checked",
                "dataset.reference_digest",
            ],
            "scrubbed": [
                "run_label",
                "error",
                "blocked_reason",
                "remediation",
                "stop_reason",
                "grade_notes",
                "limitations",
            ],
        },
    }


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return "|".join(_cell(v) for v in value)
    if isinstance(value, dict):
        return json.dumps(value, sort_keys=True, separators=(",", ":"))
    return str(value)


def to_csv(records: Sequence[dict[str, Any]], columns: Sequence[str]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(columns)
    for record in records:
        writer.writerow([_cell(record.get(c)) for c in columns])
    return buffer.getvalue()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m bugclone_bench.raw_metrics", description=__doc__.split("\n")[0])
    parser.add_argument("report", type=Path, help="bench-report.v1 JSON")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--redact-term", action="append", default=[], help="extra term to remove (repeatable)")
    parser.add_argument("--no-default-terms", action="store_true", help="do not add the current user/host names")
    args = parser.parse_args(argv)
    try:
        report = BenchReport.model_validate_json(args.report.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"error: cannot read {args.report.name}: {exc.__class__.__name__}\n")
        return 2
    terms = [*args.redact_term, *([] if args.no_default_terms else default_terms())]
    data = export(report, extra_terms=terms)
    stem = args.report.stem
    case_columns = list(data["cases"][0]) if data["cases"] else []
    scenario_columns = list(data["scenarios"][0]) if data["scenarios"] else []
    outputs = {
        f"{stem}.raw-metrics.json": json.dumps(data, indent=2, ensure_ascii=False) + "\n",
        f"{stem}.cases.csv": to_csv(data["cases"], case_columns or ["suite_id", "case_id"]),
        f"{stem}.scenarios.csv": to_csv(data["scenarios"], scenario_columns or ["suite_id", "scenario_id"]),
    }
    leaks = sorted({leak for text in outputs.values() for leak in find_leaks(text, terms)})
    if leaks:
        sys.stderr.write(f"refusing to write: {len(leaks)} identifying item(s) survived anonymisation\n")
        return 1
    args.out.mkdir(parents=True, exist_ok=True)
    for name, text in outputs.items():
        (args.out / name).write_text(text, encoding="utf-8", newline="\n")
        sys.stdout.write(f"wrote {name}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
