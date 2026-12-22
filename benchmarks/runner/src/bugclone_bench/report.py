# SPDX-License-Identifier: Apache-2.0
"""JSON and Markdown rendering of a :class:`BenchReport`. Output is deterministic for a given report."""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from pathlib import Path

from bugclone_bench.results import (
    BenchReport,
    CaseResult,
    DiscoveryMetrics,
    DiscoveryResult,
    Distribution,
    GateResult,
    GateStatus,
    MicroBenchResult,
    Rate,
    RegressionSection,
    ReproductionMetrics,
)

STATUS_MARK = {
    GateStatus.PASS: "PASS",
    GateStatus.FAIL: "**FAIL**",
    GateStatus.NOT_MEASURED: "NOT MEASURED",
    GateStatus.INFORMATIONAL: "info",
}


def report_json(report: BenchReport) -> str:
    return json.dumps(report.model_dump(mode="json"), indent=2, ensure_ascii=False, sort_keys=False) + "\n"


def write_report(report: BenchReport, out_dir: Path, *, stem: str = "report") -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / f"{stem}.json"
    md_path = out_dir / f"{stem}.md"
    json_path.write_text(report_json(report), encoding="utf-8", newline="\n")
    md_path.write_text(render_markdown(report), encoding="utf-8", newline="\n")
    return json_path, md_path


# ------------------------------------------------------------------------------ formatting
def _esc(text: object) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def _num(value: float | None, digits: int = 3) -> str:
    if value is None:
        return "-"
    if float(value).is_integer() and abs(value) < 1e15:
        return str(int(value))
    return f"{value:.{digits}f}"


def _pct(value: float | None) -> str:
    return "-" if value is None else f"{value * 100:.1f}%"


def fmt_rate(r: Rate) -> str:
    if r.denominator == 0:
        return "- (0/0)"
    return f"{_pct(r.value)} ({r.numerator}/{r.denominator})"


def fmt_ci(r: Rate) -> str:
    if r.ci_low is None or r.ci_high is None:
        return "-"
    return f"{_pct(r.ci_low)} - {_pct(r.ci_high)}"


def _table(header: Sequence[str], rows: Iterable[Sequence[object]]) -> list[str]:
    lines = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    body = [("| " + " | ".join(_esc(c) for c in row) + " |") for row in rows]
    if not body:
        body = ["| " + " | ".join(["-"] * len(header)) + " |"]
    return lines + body


def _dist_row(name: str, d: Distribution, digits: int = 3) -> list[str]:
    return [name, str(d.count), _num(d.median, digits), _num(d.p95, digits), _num(d.min, digits), _num(d.max, digits)]


# ------------------------------------------------------------------------------ sections
def _gates(gates: Sequence[GateResult]) -> list[str]:
    rows = [
        [
            STATUS_MARK[g.status],
            f"`{g.id}` {g.title}",
            g.reference,
            f"{g.comparator} {_num(g.threshold)}",
            _num(g.value),
            g.detail,
        ]
        for g in gates
    ]
    return _table(["Status", "Gate", "Ref", "Threshold", "Value", "Detail"], rows)


def _repro_metrics(m: ReproductionMetrics) -> list[str]:
    rates = [
        ("Verified Reproduction Rate (eligible positives)", m.verified_rate),
        ("Verified Reproduction Rate (holdout)", m.verified_rate_holdout),
        ("Reproduction rate (failure observed at least once)", m.reproduction_rate),
        ("False VERIFIED rate (all non-positive cases)", m.false_verified),
        ("Flaky detection (FLAKY or CANDIDATE)", m.flaky_detection),
        ("Infrastructure classification (never VERIFIED)", m.infra_classification),
        ("Insufficient information -> NEEDS_INPUT/HYPOTHESIS_ONLY", m.needs_input_accuracy),
        ("Verdict accuracy vs ground truth", m.verdict_accuracy),
        ("Signature accuracy (verified positives)", m.signature_accuracy),
        ("Minimal dataset within bounds (verified positives)", m.minimal_rows_accuracy),
        ("Synthetic share (verified data-dependent)", m.synthetic_share),
        ("Fresh replay rate", m.fresh_replay),
        ("Fresh replay rate (curated demos)", m.fresh_replay_curated),
        ("Fix verification", m.fix_verification),
        ("Enqueue within 2 s (NFR-03)", m.enqueue_within_2s),
        ("Blocked (not measured)", m.blocked_rate),
        ("Not-enough-evidence verdicts", m.not_enough_evidence_rate),
    ]
    lines = [
        f"Cases: {m.cases_total} total, {m.completed} completed, {m.blocked} blocked, {m.errored} errors, "
        f"{m.timed_out} timeouts; {m.eligible_positive} measured eligible positives.",
        "",
    ]
    lines += _table(["Metric", "Value", "95% CI"], [[name, fmt_rate(r), fmt_ci(r)] for name, r in rates])
    if m.false_verified_by_label:
        lines.append("")
    for label, r in m.false_verified_by_label.items():
        lines.append(f"- False VERIFIED on `{label}` cases: {fmt_rate(r)}")
    lines += [
        "",
        f"Flaky cases VERIFIED: {m.flaky_verified}. Seeded canaries: {m.canaries_seeded}, leaked: {m.canary_leaks}. "
        f"Budget exhausted: {m.budget_exhausted}, over budget: {m.budget_overrun}. "
        f"Human review approvals granted by the runner: {m.approvals_granted}.",
        "",
        "### Distributions",
        "",
    ]
    lines += _table(
        ["Metric", "n", "p50", "p95", "min", "max"],
        [
            _dist_row("Time to VERIFIED (s)", m.time_to_verified_s, 1),
            _dist_row("Time to verdict (s)", m.time_to_verdict_s, 1),
            _dist_row("Setup until baseline (s)", m.setup_s, 1),
            _dist_row("Enqueue latency (s)", m.enqueue_s, 3),
            _dist_row("Run status read latency (ms)", m.api_read_latency_ms, 1),
            _dist_row("Reduction ratio, rows", m.reduction_ratio_rows),
            _dist_row("Reduction ratio, bytes", m.reduction_ratio_bytes),
            _dist_row("Reduction ratio, small-trigger cases", m.reduction_ratio_small_trigger),
            _dist_row("Minimality coverage", m.minimality_coverage),
            _dist_row("Candidates per case", m.candidates_per_case, 1),
            _dist_row("Oracle runs per case", m.oracle_runs_per_case, 1),
            _dist_row("Model calls per case", m.llm_calls, 1),
            _dist_row("Model tokens per case", m.tokens, 1),
        ],
    )
    cost = "-" if m.cost_estimate_usd_total is None else f"{m.cost_estimate_usd_total:.4f} USD (estimate)"
    lines += ["", f"Model cost: {cost}.", "", "### Per category", ""]
    lines += _table(
        ["Category", "Cases", "Positives", "VRR", "False VERIFIED", "Blocked"],
        [
            [name, g.cases, g.positives, fmt_rate(g.verified), g.false_verified, g.blocked]
            for name, g in m.per_category.items()
        ],
    )
    lines += ["", "### Per application", ""]
    lines += _table(
        ["App", "Cases", "Positives", "VRR", "False VERIFIED", "Blocked"],
        [
            [name, g.cases, g.positives, fmt_rate(g.verified), g.false_verified, g.blocked]
            for name, g in m.per_app.items()
        ],
    )
    return lines


def _case_rows(cases: Sequence[CaseResult]) -> list[str]:
    def rows_text(c: CaseResult) -> str:
        if c.dataset.baseline_rows is None and c.dataset.final_rows is None:
            return "-"
        return f"{_num(c.dataset.baseline_rows)} -> {_num(c.dataset.final_rows)}"

    def correct(c: CaseResult) -> str:
        if c.grade.false_verified:
            return "**FALSE VERIFIED**"
        if c.grade.verdict_correct is None:
            return "-"
        return "yes" if c.grade.verdict_correct else "no"

    def note(c: CaseResult) -> str:
        parts = [p for p in (c.blocked_reason, c.error) if p]
        parts += c.grade.notes[:2]
        return "; ".join(parts)[:160]

    rows = [
        [
            f"`{c.case_id}`",
            c.label.value,
            c.split.value,
            c.status.value,
            c.verdict.value if c.verdict else "-",
            "/".join(v.value for v in c.expected_verdicts),
            correct(c),
            f"{c.matched_replays}/{c.total_replays}",
            rows_text(c),
            _num(c.timing.time_to_verdict_s, 1),
            note(c),
        ]
        for c in cases
    ]
    return _table(
        ["Case", "Label", "Split", "Status", "Verdict", "Expected", "Correct", "Replays", "Rows", "Time (s)", "Notes"],
        rows,
    )


def _discovery_metrics(m: DiscoveryMetrics) -> list[str]:
    lines = [
        f"Scenarios: {m.scenarios_total} total, {m.completed} completed, {m.blocked} blocked, {m.errored} errors, "
        f"{m.timed_out} timeouts; {m.eligible_defects} measured eligible planted defects.",
        "",
    ]
    rates = [
        ("Verified discovery recall (planted eligible defects)", m.recall),
        ("Recall on holdout", m.recall_holdout),
        ("Precision of verified findings (positives)", m.precision),
        ("Negative scenarios with a strict false positive", m.negative_scenarios_with_false_positive),
        ("Duplicate rate (all findings)", m.duplicate_rate),
        ("Candidate-to-confirmation ratio", m.candidate_to_confirmation),
        ("Expected-behaviour scenarios classified correctly", m.expected_behavior_accuracy),
        ("Verified finding capsule replay", m.replay_rate),
    ]
    lines += _table(["Metric", "Value", "95% CI"], [[n, fmt_rate(r), fmt_ci(r)] for n, r in rates])
    lines += [
        "",
        f"Strict false positives (VERIFIED_DEFECT on negatives): {m.strict_false_positives}. "
        f"Verified findings on positives matching no planted defect (need review): {m.unmatched_verified}. "
        f"Approvals granted by the runner: {m.approvals_granted}.",
        "",
    ]
    lines += _table(
        ["Metric", "n", "p50", "p95", "min", "max"],
        [
            _dist_row("Time to first verified finding (s)", m.time_to_first_verified_s, 1),
            _dist_row("Campaign wall time (s)", m.wall_s, 1),
            _dist_row("Actions", m.actions, 1),
            _dist_row("Episodes", m.episodes, 1),
            _dist_row("Model calls", m.model_calls, 1),
        ],
    )
    if m.recall_by_class:
        lines += ["", "### Recall by defect class", ""]
        lines += _table(["Class", "Recall"], [[c, fmt_rate(r)] for c, r in m.recall_by_class.items()])
    if m.arms:
        lines += ["", "### Comparison arms (identical budget)", ""]
        rows = []
        for group, arms in m.arms.items():
            for arm, a in arms.items():
                rows.append(
                    [
                        group,
                        arm,
                        a.scenarios,
                        fmt_rate(a.recall),
                        _num(a.time_to_first_verified_s.median, 1),
                        _num(a.actions.median, 1),
                        _num(a.coverage_states.median, 1),
                        _num(a.coverage_transitions.median, 1),
                    ]
                )
        lines += _table(
            ["Group", "Arm", "Scenarios", "Recall", "TTFV p50 (s)", "Actions p50", "States p50", "Transitions p50"],
            rows,
        )
    return lines


def _scenario_rows(scenarios: Sequence[DiscoveryResult]) -> list[str]:
    rows = [
        [
            f"`{s.scenario_id}`",
            s.label.value,
            s.split.value,
            s.status.value,
            s.campaign_status or "-",
            ", ".join(s.planted_defects) or "-",
            ", ".join(s.confirmed_defects) or "-",
            s.strict_false_positives,
            _num(s.time_to_first_verified_s, 1),
            "; ".join(p for p in (s.blocked_reason, s.refusal and f"expected refusal: {s.refusal}", s.error) if p)[
                :160
            ],
        ]
        for s in scenarios
    ]
    return _table(
        ["Scenario", "Label", "Split", "Status", "Campaign", "Planted", "Confirmed", "Strict FP", "TTFV (s)", "Notes"],
        rows,
    )


def _micro(results: Sequence[MicroBenchResult]) -> list[str]:
    rows = []
    for r in results:
        metrics = ", ".join(f"{k}={_num(v)}" for k, v in sorted(r.metrics.items())) or "-"
        reason = r.reason or ""
        if r.remediation:
            reason = f"{reason} (remediation: {r.remediation})" if reason else f"remediation: {r.remediation}"
        rows.append([r.name, r.status, "quick" if r.quick else "full", metrics, reason])
    return _table(["Benchmark", "Status", "Mode", "Metrics", "Notes"], rows)


def _regressions(section: RegressionSection) -> list[str]:
    rows = [
        [
            i.metric,
            _num(i.baseline),
            _num(i.current),
            _num(i.delta),
            f"{_pct(i.tolerance)} relative" if i.relative else _num(i.tolerance),
            "**REGRESSION**" if i.status == "REGRESSION" else i.status,
        ]
        for i in section.items
    ]
    return _table(["Metric", "Baseline", "Current", "Delta", "Tolerance", "Status"], rows)


def render_markdown(report: BenchReport) -> str:
    env = report.environment
    lines: list[str] = [f"# BugClone benchmark report: {report.run_label}", ""]
    if report.simulated:
        lines += ["> **SIMULATED**: produced by a test backend. This is not a measurement of BugClone.", ""]
    lines += [
        f"**Overall release status: {report.overall}**",
        "",
        f"Generated {report.generated_at.isoformat()} (run {report.started_at.isoformat()} to "
        f"{report.finished_at.isoformat()}), seed {report.seed}, backend `{env.backend}`, "
        f"selection {'complete' if report.selection.complete else 'partial'}.",
        "",
        "## Environment",
        "",
    ]
    memory = "-" if env.memory_bytes is None else f"{env.memory_bytes / 2**30:.1f} GiB"
    lines += _table(
        ["Field", "Value"],
        [
            ["OS / platform", f"{env.os} / {env.platform}"],
            ["Machine / CPUs / memory", f"{env.machine} / {_num(env.cpu_count)} / {memory}"],
            ["Python", env.python],
            ["BugClone tool / bench version", f"{env.tool_version} / {env.bench_version}"],
            ["Git commit", env.git_commit or "-"],
            ["Docker server", env.docker_server or "-"],
            ["API", env.api_url or "-"],
            ["Model provider / model", f"{env.model_provider or '-'} / {env.model or '-'}"],
            ["Cache state", env.cache_state],
        ],
    )
    sel = report.selection
    lines += [
        "",
        f"Selection: suites {', '.join(sel.suites) or '-'}; split {sel.split}; "
        f"patterns {', '.join(sel.case_patterns) or '-'}; apps {', '.join(sel.apps) or '-'}; "
        f"limit {sel.limit if sel.limit is not None else '-'}.",
        "",
        "## Suites",
        "",
    ]
    lines += _table(
        [
            "Suite",
            "Kind",
            "Version",
            "Locked",
            "Selected / total",
            "Positive",
            "Negative/unknown",
            "Holdout",
            "License",
        ],
        [
            [
                s.suite_id,
                s.kind,
                s.version,
                "yes" if s.locked else "no",
                f"{s.selected}/{s.total}",
                s.positive,
                s.negative,
                s.holdout,
                s.dataset_license,
            ]
            for s in report.suites
        ],
    )
    lines += ["", "## Release gates", ""]
    lines += _gates(report.gates)
    if report.reproduction is not None:
        lines += ["", "## BugCloneBench (reproduction)", ""]
        lines += _repro_metrics(report.reproduction.metrics)
        lines += ["", "### Cases", ""]
        lines += _case_rows(report.reproduction.cases)
    if report.discovery is not None:
        lines += ["", "## BugCloneDiscoveryBench", ""]
        lines += _discovery_metrics(report.discovery.metrics)
        lines += ["", "### Scenarios", ""]
        lines += _scenario_rows(report.discovery.scenarios)
    if report.micro:
        lines += ["", "## Micro-benchmarks", ""]
        lines += _micro(report.micro)
    if report.regressions is not None:
        reg = report.regressions
        count = len(reg.regressions)
        lines += [
            "",
            "## Comparison with the baseline",
            "",
            f"Baseline `{reg.baseline_path}`: {count} regression(s).",
            "",
        ]
        lines += _regressions(reg)
    if report.limitations:
        lines += ["", "## Limitations", ""]
        lines += [f"- {_esc(item)}" for item in report.limitations]
    return "\n".join(lines) + "\n"
