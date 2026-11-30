"""``bugclone-bench`` / ``python -m bugclone_bench``: run, list and report benchmark suites.

Subcommands: ``run``, ``list``, ``report`` (INTERFACES §5) plus ``validate``, ``micro``,
``baseline`` and ``schema`` helpers. Exit codes: 0 success; 1 a release gate failed, a regression
was found or validation failed; 2 usage error; 3 the backend or inputs are unavailable (BLOCKED).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import anyio

from bugclone_bench.backends.base import Backend, BenchBlocked
from bugclone_bench.baseline import compare, extract_metrics, load_baseline, make_baseline
from bugclone_bench.demo_repos import load_demo_repos_file
from bugclone_bench.loader import SuiteLoadError, check_suite, find_suite, load_all_suites
from bugclone_bench.micro import MICRO_NAMES
from bugclone_bench.paths import baseline_path, results_dir, schemas_dir
from bugclone_bench.report import render_markdown, write_report
from bugclone_bench.results import BenchReport, ResultStatus
from bugclone_bench.runner import DEFAULT_SEED, RunConfig, run_benchmark, select
from bugclone_bench.schema import BASELINE_SCHEMA_FILE, SCHEMA_FILE, baseline_schema_text, report_schema_text
from bugclone_bench.suite import APPS
from bugclone_bench.version import BENCH_VERSION
from bugclone_domain.errors import BackendUnavailableError

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_BLOCKED = 3


def _print(text: str) -> None:
    sys.stdout.write(text if text.endswith("\n") else text + "\n")


def _err(text: str) -> None:
    sys.stderr.write(text if text.endswith("\n") else text + "\n")


# ------------------------------------------------------------------------------ arguments
def _selection_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--suite", action="append", default=[], help="suite id, directory name or suite.yaml path")
    p.add_argument("--split", choices=["all", "core", "holdout"], default="all")
    p.add_argument("--case", dest="patterns", action="append", default=[], help="case/scenario id glob")
    p.add_argument("--app", dest="apps", action="append", default=[], choices=list(APPS))
    p.add_argument("--limit", type=int, default=None, help="at most N items per suite")


def _micro_names(value: str) -> list[str]:
    names = list(MICRO_NAMES) if value == "all" else [v.strip() for v in value.split(",") if v.strip()]
    unknown = [n for n in names if n not in MICRO_NAMES]
    if unknown:
        raise argparse.ArgumentTypeError(f"unknown micro-benchmark(s): {', '.join(unknown)}")
    return names


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bugclone-bench", description="BugCloneBench and DiscoveryBench runner")
    parser.add_argument("--version", action="version", version=f"bugclone-bench {BENCH_VERSION}")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="run suites against a stack (or in-process) and write the report")
    _selection_args(run)
    run.add_argument("--api-url", default=None, help="BugClone API URL (default $BUGCLONE_API_URL)")
    run.add_argument("--home", type=Path, default=None, help="BugClone home holding the token file")
    run.add_argument("--in-process", action="store_true", help="embedded API + orchestrator worker")
    run.add_argument("--approve", action="store_true", help="approve the benchmark's own plans/exports/campaigns")
    run.add_argument("--no-replay", action="store_true", help="skip fresh capsule replay")
    run.add_argument("--no-fix", action="store_true", help="skip fix verification")
    run.add_argument("--demo-repos", type=Path, default=None, help="JSON from scripts/demo/setup_demo_repos.py")
    run.add_argument("--demo-home", type=Path, default=None, help="create demo repositories under this directory")
    run.add_argument(
        "--demo-builder",
        choices=["bench", "script"],
        default="bench",
        help="bench: manifest-consistent repositories (default); script: scripts/demo/setup_demo_repos.py",
    )
    run.add_argument(
        "--approve-build-egress",
        action="store_true",
        help="with --approve, also approve ENABLE_DEPENDENCY_EGRESS for building the demo images (build phase only)",
    )
    run.add_argument("--seed", type=int, default=DEFAULT_SEED)
    run.add_argument("--label", default=None, help="run label (default bench-<utc>-s<seed>)")
    run.add_argument("--concurrency", type=int, default=1)
    run.add_argument("--case-timeout", type=float, default=1800.0, help="seconds per case")
    run.add_argument("--campaign-timeout", type=float, default=2400.0, help="seconds per discovery campaign")
    run.add_argument("--poll-interval", type=float, default=2.0)
    run.add_argument("--price-per-1k-tokens", type=float, default=None, help="USD, for the cost estimate")
    run.add_argument("--model-provider", default=None)
    run.add_argument("--model", default=None)
    run.add_argument("--cache-state", choices=["cold", "warm", "unknown"], default="unknown")
    run.add_argument("--micro", type=_micro_names, default=[], help="also run micro-benchmarks: all or a,b")
    run.add_argument("--micro-quick", action="store_true")
    run.add_argument("--engine-image", default=None)
    run.add_argument("--baseline", type=Path, default=None, help="baseline JSON (default benchmarks/results)")
    run.add_argument("--no-baseline", action="store_true")
    run.add_argument("--out", type=Path, default=None, help="output directory (default benchmarks/results/runs)")
    run.add_argument("--require-pass", action="store_true", help="exit 1 unless every mandatory gate passes")

    ls = sub.add_parser("list", help="list suites and their cases/scenarios")
    _selection_args(ls)
    ls.add_argument("--json", action="store_true")

    rep = sub.add_parser("report", help="render a report JSON as Markdown (optionally re-compare)")
    rep.add_argument("report", type=Path)
    rep.add_argument("--baseline", type=Path, default=None)
    rep.add_argument("--out", type=Path, default=None, help="write <stem>.md (and updated .json) here")

    val = sub.add_parser("validate", help="validate every committed suite (and materialize datasets)")
    val.add_argument("--suite", action="append", default=[])
    val.add_argument("--no-datasets", action="store_true", help="skip materializing reference datasets")
    val.add_argument("--json", action="store_true")

    mic = sub.add_parser("micro", help="run the stack-free micro-benchmarks")
    mic.add_argument("--only", type=_micro_names, default=list(MICRO_NAMES))
    mic.add_argument("--quick", action="store_true", help="smoke mode: numbers are not measurements")
    mic.add_argument("--engine-image", default=None)
    mic.add_argument("--baseline", type=Path, default=None)
    mic.add_argument("--no-baseline", action="store_true")
    mic.add_argument("--out", type=Path, default=None)
    mic.add_argument("--label", default=None)

    base = sub.add_parser("baseline", help="write a baseline JSON from a report")
    base.add_argument("--from", dest="source", type=Path, required=True, help="report JSON")
    base.add_argument("--out", type=Path, default=None, help="default benchmarks/results/baseline.json")
    base.add_argument("--note", action="append", default=[])
    base.add_argument("--merge", action="store_true", help="keep existing metrics the report did not measure")

    sch = sub.add_parser("schema", help="print or check the committed report JSON schema")
    sch.add_argument("--check", action="store_true", help="exit 1 if the committed schema is stale")
    sch.add_argument("--write", action="store_true", help="rewrite the committed schema file")
    return parser


# ------------------------------------------------------------------------------ commands
def _make_backend(args: argparse.Namespace) -> Backend:
    from bugclone_bench.backends.stack import BENCH_APPROVAL_TYPES, SdkBackend, StackOptions
    from bugclone_domain.enums import ApprovalType

    options = StackOptions(
        approve=args.approve,
        case_timeout_s=args.case_timeout,
        campaign_timeout_s=args.campaign_timeout,
        poll_interval_s=args.poll_interval,
        replay=not args.no_replay,
        verify_fix=not args.no_fix,
        price_per_1k_tokens=args.price_per_1k_tokens,
        demo_repos_file=None,
        demo_home=args.demo_home,
        demo_builder=args.demo_builder,
        project_prefix=f"bench-s{args.seed}",
    )
    if args.approve_build_egress:
        options.approval_types = BENCH_APPROVAL_TYPES | {ApprovalType.ENABLE_DEPENDENCY_EGRESS}
    if args.demo_repos is not None:
        options.demo_repos = load_demo_repos_file(args.demo_repos)
    if args.in_process:
        from bugclone_bench.backends.inprocess import InProcessBackend

        return InProcessBackend(options, home=args.home)
    from bugclone_sdk import BugCloneClient

    client = BugCloneClient(args.api_url, home=args.home)
    return SdkBackend(client, options)


def _baseline_for(args: argparse.Namespace) -> Path | None:
    if getattr(args, "no_baseline", False):
        return None
    path: Path | None = args.baseline
    if path is None:
        try:
            path = baseline_path()
        except BackendUnavailableError:
            return None
    return path if path.is_file() else None


def _out_dir(explicit: Path | None) -> Path:
    return explicit if explicit is not None else results_dir() / "runs"


def _finish(report: BenchReport, out: Path, *, require_pass: bool) -> int:
    json_path, md_path = write_report(report, out, stem=report.run_label)
    _print(f"report: {json_path}")
    _print(f"markdown: {md_path}")
    _print(f"overall: {report.overall}")
    for gate in report.gates:
        if gate.mandatory:
            _print(f"  {gate.status.value:<13} {gate.id}")
    regressions = len(report.regressions.regressions) if report.regressions else 0
    if regressions:
        _print(f"regressions: {regressions} (see the Markdown report)")
    if report.overall == "FAIL" or regressions:
        return EXIT_FAILED
    if require_pass and report.overall != "PASS":
        return EXIT_FAILED
    return EXIT_OK


def cmd_run(args: argparse.Namespace) -> int:
    if args.in_process and args.api_url:
        _err("--in-process and --api-url are mutually exclusive")
        return EXIT_USAGE
    config = RunConfig(
        suites=args.suite,
        split=args.split,
        patterns=args.patterns,
        apps=args.apps,
        limit=args.limit,
        seed=args.seed,
        run_label=args.label,
        concurrency=args.concurrency,
        micro=args.micro,
        micro_quick=args.micro_quick,
        engine_image=args.engine_image,
        baseline=_baseline_for(args),
        api_url=None if args.in_process else args.api_url,
        model_provider=args.model_provider,
        model=args.model,
        cache_state=args.cache_state,
        notes=build_egress_notes(args),
    )
    plan = select(config)
    if not plan.cases and not plan.scenarios and not config.micro:
        _err("nothing selected: check --suite/--case/--app/--split (see `bugclone-bench list`)")
        return EXIT_USAGE
    try:
        backend = _make_backend(args)
    except BenchBlocked as exc:
        _err(f"BLOCKED: {exc.reason}\nremediation: {exc.remediation}")
        return EXIT_BLOCKED
    report = anyio.run(lambda: run_benchmark(config, backend))
    code = _finish(report, _out_dir(args.out), require_pass=args.require_pass)
    if code == EXIT_OK and all_blocked(report):
        _err("every selected item was BLOCKED; see the report's limitations for the remediation")
        return EXIT_BLOCKED
    return code


def build_egress_notes(args: argparse.Namespace) -> list[str]:
    if not args.approve_build_egress:
        return []
    if not args.approve:
        raise ValueError("--approve-build-egress needs --approve")
    return [
        "Operator flag --approve-build-egress: ENABLE_DEPENDENCY_EGRESS approvals were decided for the build "
        "phase of the fictional demo images (pinned dependencies); runtime sandboxes stayed on internal networks."
    ]


def all_blocked(report: BenchReport) -> bool:
    items = [
        *(report.reproduction.cases if report.reproduction else []),
        *(report.discovery.scenarios if report.discovery else []),
    ]
    return bool(items) and all(i.status == ResultStatus.BLOCKED for i in items)


def cmd_list(args: argparse.Namespace) -> int:
    config = RunConfig(suites=args.suite, split=args.split, patterns=args.patterns, apps=args.apps, limit=args.limit)
    plan = select(config)
    if args.json:
        payload: dict[str, Any] = {
            "suites": [s.model_dump(mode="json") for s in plan.summaries],
            "cases": [
                {
                    "suite": loaded.suite_id,
                    "id": c.id,
                    "app": c.app,
                    "label": c.label.value,
                    "split": c.split.value,
                    "category": c.category.value,
                    "expected_verdicts": [v.value for v in c.truth.expected_verdicts],
                }
                for loaded, c in plan.cases
            ],
            "scenarios": [
                {
                    "suite": loaded.suite_id,
                    "id": s.id,
                    "app": s.app,
                    "label": s.label.value,
                    "split": s.split.value,
                    "planted_defects": list(s.truth.planted_defects),
                }
                for loaded, s in plan.scenarios
            ],
        }
        _print(json.dumps(payload, indent=2, sort_keys=True))
        return EXIT_OK
    for summary in plan.summaries:
        labels = ", ".join(f"{k} {v}" for k, v in sorted(summary.by_label.items()))
        _print(
            f"{summary.suite_id} v{summary.version} ({summary.kind}): {summary.selected}/{summary.total} selected; "
            f"{summary.positive} positive, {summary.negative} negative, {summary.holdout} holdout; {labels}"
        )
    for loaded, c in plan.cases:
        verdicts = "|".join(v.value for v in c.truth.expected_verdicts)
        _print(f"  {loaded.suite_id}/{c.id} [{c.app} {c.label.value} {c.split.value}] -> {verdicts}")
    for loaded, s in plan.scenarios:
        defects = ",".join(s.truth.planted_defects) or "-"
        _print(f"  {loaded.suite_id}/{s.id} [{s.app} {s.label.value} {s.split.value}] defects={defects}")
    return EXIT_OK


def cmd_report(args: argparse.Namespace) -> int:
    report = BenchReport.model_validate_json(args.report.read_text(encoding="utf-8"))
    if args.baseline is not None:
        baseline = load_baseline(args.baseline)
        report = report.model_copy(
            update={"regressions": compare(extract_metrics(report), baseline, path=args.baseline.name)}
        )
    if args.out is None:
        _print(render_markdown(report))
        return EXIT_OK
    json_path, md_path = write_report(report, args.out, stem=args.report.stem)
    _print(f"report: {json_path}")
    _print(f"markdown: {md_path}")
    return EXIT_OK


def cmd_validate(args: argparse.Namespace) -> int:
    from bugclone_bench.materialize import materialize
    from bugclone_bench.suite import ReproductionSuite

    suites = [find_suite(name) for name in args.suite] if args.suite else load_all_suites()
    failed = False
    out: list[dict[str, Any]] = []
    for loaded in suites:
        check = check_suite(loaded)
        issues = list(check.issues)
        datasets = 0
        if not args.no_datasets and isinstance(loaded.suite, ReproductionSuite):
            for case in loaded.suite.expand():
                if case.uses_reference_dataset:
                    try:
                        materialize(case.app, case.dataset)
                        datasets += 1
                    except ValueError as exc:
                        issues.append(f"{case.id}: {exc}")
        failed = failed or bool(issues)
        out.append(
            {"suite": loaded.suite_id, "file": check.path, "items": check.cases, "datasets": datasets, "issues": issues}
        )
    if args.json:
        _print(json.dumps(out, indent=2, sort_keys=True))
    else:
        for entry in out:
            status = "OK" if not entry["issues"] else f"{len(entry['issues'])} issue(s)"
            _print(f"{entry['suite']}: {entry['items']} items, {entry['datasets']} datasets materialized: {status}")
            for issue in entry["issues"]:
                _print(f"  - {issue}")
    return EXIT_FAILED if failed else EXIT_OK


def cmd_micro(args: argparse.Namespace) -> int:
    config = RunConfig(
        suites=[],
        micro=args.only,
        micro_quick=args.quick,
        engine_image=args.engine_image,
        baseline=_baseline_for(args),
        run_label=args.label or f"micro-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}",
    )
    report = anyio.run(lambda: run_benchmark(config, None, suites=[]))
    for m in report.micro:
        metrics = ", ".join(f"{k}={v}" for k, v in sorted(m.metrics.items()) if not k.startswith(("rust_", "python_")))
        _print(f"{m.name}: {m.status}{' (quick)' if m.quick else ''} {metrics}{' - ' + m.reason if m.reason else ''}")
    code = _finish(report, _out_dir(args.out), require_pass=False)
    if any(m.status == "ERROR" or m.status == "DISAGREEMENT" for m in report.micro):
        return EXIT_FAILED
    return code


def cmd_baseline(args: argparse.Namespace) -> int:
    report = BenchReport.model_validate_json(args.source.read_text(encoding="utf-8"))
    if report.simulated:
        _err("refusing to write a baseline from a SIMULATED report")
        return EXIT_USAGE
    target = args.out or baseline_path()
    baseline = make_baseline(report, source=args.source.name, notes=args.note)
    if args.merge and target.is_file():
        previous = load_baseline(target)
        merged = dict(previous.metrics)
        merged.update({k: v for k, v in baseline.metrics.items() if v is not None})
        notes = list(dict.fromkeys([*previous.notes, *baseline.notes]))
        baseline = baseline.model_copy(update={"metrics": merged, "notes": notes})
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(baseline.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n")
    _print(f"baseline: {target}")
    return EXIT_OK


def cmd_schema(args: argparse.Namespace) -> int:
    files = {SCHEMA_FILE: report_schema_text(), BASELINE_SCHEMA_FILE: baseline_schema_text()}
    if args.write:
        for name, text in files.items():
            path = schemas_dir() / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
            _print(f"schema: {path}")
        return EXIT_OK
    if args.check:
        stale = []
        for name, text in files.items():
            path = schemas_dir() / name
            if not path.is_file() or path.read_text(encoding="utf-8") != text:
                stale.append(name)
        if stale:
            _err(f"stale schema file(s): {', '.join(stale)}; run `python -m bugclone_bench schema --write`")
            return EXIT_FAILED
        _print("schemas are up to date")
        return EXIT_OK
    _print(files[SCHEMA_FILE])
    return EXIT_OK


COMMANDS = {
    "run": cmd_run,
    "list": cmd_list,
    "report": cmd_report,
    "validate": cmd_validate,
    "micro": cmd_micro,
    "baseline": cmd_baseline,
    "schema": cmd_schema,
}


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return COMMANDS[args.command](args)
    except BenchBlocked as exc:
        _err(f"BLOCKED: {exc.reason}\nremediation: {exc.remediation}")
        return EXIT_BLOCKED
    except BackendUnavailableError as exc:
        details = getattr(exc, "details", {}) or {}
        _err(f"BLOCKED: {exc}\nremediation: {details.get('remediation', 'see benchmarks/README.md')}")
        return EXIT_BLOCKED
    except (SuiteLoadError, FileNotFoundError, ValueError) as exc:
        _err(f"error: {exc}")
        return EXIT_USAGE


if __name__ == "__main__":
    raise SystemExit(main())
