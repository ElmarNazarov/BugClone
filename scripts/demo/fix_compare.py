#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Patch comparison demo: several candidate fixes for one verified bug (Master §19.8, §7.7, FP-17, FT-12).

The demo runs the product end to end against a RUNNING stack (`just build-images`, `just up`):

1. ``run_demo.py`` reproduces the synthetic ``demo-order-system`` over-shipment defect to
   ``VERIFIED_REPRODUCTION`` with the reviewed oracle (API and database checks; ``--plan``) and
   exports its Bug Capsule (the same steps as ``just demo``);
2. every candidate of ``scripts/demo/fix-candidates/<case>/candidates.json`` becomes a commit of a
   throw-away clone of the demo repository (the reference fix is the demo's own fixed commit, the
   others are the bugged commit plus one candidate patch), is uploaded as a ``workspace_snapshot``
   source and is compared with ``POST /capsules/{id}/verify-fix``: a separate VERIFY_FIX run that
   re-checks the baseline, runs the capsule's failing bundle on the candidate and runs the negative
   control on the candidate;
3. each run report is read with the product CLI (``bugclone report <run> --format json|markdown``)
   and the comparison table is written as JSON and Markdown.

The fix verdict and its reasons come only from the product (the deterministic oracle and
``bugclone_oracle.explain_fix_verdict`` in the worker). This script never decides a verdict: it
compares what the product reported with the expectation recorded next to each candidate and exits
non-zero when they differ. Patches are review-only inputs; nothing is merged or pushed.

Exit codes: 0 every candidate got its expected verdict; 1 a step failed or a verdict differed;
2 blocked (prerequisite, approval or input missing); 3 timeout.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import shutil
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

from bugclone_domain.enums import FixVerdict, RunKind, RunStatus
from bugclone_domain.ids import new_id
from bugclone_domain.models.api import VerifyFixRequest

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
CANDIDATES_ROOT = HERE / "fix-candidates"
DEFAULT_CASE = "demo-order-system"
SCHEMA_VERSION = "bugclone.demo-fix-candidates.v1"
REPORT_VERSION = "bugclone.demo-fix-comparison.v1"
#: Fixed commit dates of the candidate commits (index i uses day 7 + i), so their SHAs are reproducible.
CANDIDATE_DATE = "2026-01-{day:02d}T09:00:00+00:00"
REFERENCE = "reference"


def _load(name: str, path: Path) -> ModuleType:
    module = sys.modules.get(name)
    if module is not None:
        return module
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


run_demo = _load("bugclone_demo_run_demo", HERE / "run_demo.py")
setup_repos = _load("bugclone_demo_setup_repos", HERE / "setup_demo_repos.py")
DemoError = run_demo.DemoError
EXIT_OK: int = run_demo.EXIT_OK
EXIT_FAILED: int = run_demo.EXIT_FAILED
EXIT_BLOCKED: int = run_demo.EXIT_BLOCKED
EXIT_TIMEOUT: int = run_demo.EXIT_TIMEOUT


# ------------------------------------------------------------------------------- candidates
@dataclass(frozen=True)
class Candidate:
    id: str
    title: str
    description: str
    source: str  # "reference": the demo's fixed commit; "patch": the bugged commit plus ``patch``
    patch: str | None
    expected_fix_verdict: str
    expected_reasons: tuple[str, ...]


def load_candidates(case: str, root: Path = CANDIDATES_ROOT) -> list[Candidate]:
    """Read and validate ``<root>/<case>/candidates.json`` (ids unique, verdicts known, patches present)."""
    folder = root / case
    manifest = folder / "candidates.json"
    if not manifest.is_file():
        raise DemoError("candidates", f"{manifest} does not exist", EXIT_BLOCKED)
    data = json.loads(manifest.read_text(encoding="utf-8"))
    if data.get("schema_version") != SCHEMA_VERSION or data.get("case") != case:
        raise DemoError("candidates", f"{manifest.name} is not a {SCHEMA_VERSION} file for {case}", EXIT_BLOCKED)
    known = {verdict.value for verdict in FixVerdict}
    out: list[Candidate] = []
    for raw in data.get("candidates", []):
        source = raw.get("source", "patch")
        patch = raw.get("patch")
        verdict = raw.get("expected_fix_verdict")
        problem = None
        if verdict not in known:
            problem = f"unknown expected_fix_verdict {verdict!r}"
        elif source == REFERENCE and patch is not None:
            problem = "the reference candidate is the demo's fixed commit and takes no patch"
        elif source == "patch" and (not patch or not (folder / patch).is_file()):
            problem = f"patch {patch!r} is missing"
        elif source not in (REFERENCE, "patch"):
            problem = f"unknown source {source!r}"
        if problem:
            raise DemoError("candidates", f"candidate {raw.get('id')!r}: {problem}", EXIT_BLOCKED)
        out.append(
            Candidate(
                id=str(raw["id"]),
                title=str(raw["title"]),
                description=str(raw.get("description", "")),
                source=source,
                patch=str(folder / patch) if patch else None,
                expected_fix_verdict=str(verdict),
                expected_reasons=tuple(str(r) for r in raw.get("expected_reasons", [])),
            )
        )
    ids = [c.id for c in out]
    if len(out) < 2 or len(set(ids)) != len(ids):
        raise DemoError("candidates", "at least two candidates with unique ids are required", EXIT_BLOCKED)
    return out


def build_candidate_commits(
    repo: Path, bugged: str, fixed: str, candidates: list[Candidate], scratch: Path
) -> dict[str, str]:
    """Commit each patch candidate onto the bugged revision in a clone of ``repo``; returns id -> commit.

    The demo repository itself is never modified (``setup_demo_repos.py`` would rebuild it). Commits use
    the fictional demo identity and fixed dates, so the same patch always gives the same SHA.
    """
    scratch.mkdir(parents=True, exist_ok=True)
    git = setup_repos.Git(Path(tempfile.mkdtemp(prefix="git-", dir=scratch)))
    clone = scratch / "candidates-repo"
    try:
        git(scratch, "clone", "-q", "--no-hardlinks", str(repo), str(clone))
        commits: dict[str, str] = {}
        for index, cand in enumerate(candidates):
            if cand.source == REFERENCE:
                commits[cand.id] = fixed
                continue
            assert cand.patch is not None
            git(clone, "checkout", "-q", "--detach", bugged)
            git(clone, "apply", "--whitespace=nowarn", cand.patch)
            git(clone, "add", "-A")
            git(
                clone,
                "commit",
                "-q",
                "-m",
                f"candidate fix {cand.id} (fictional demo, review only)",
                date=CANDIDATE_DATE.format(day=7 + index),
            )
            commits[cand.id] = git(clone, "rev-parse", "HEAD")
    except setup_repos.SetupError as exc:
        raise DemoError("candidate commits", str(exc), EXIT_FAILED) from None
    return commits


# ------------------------------------------------------------------------------- comparison
@dataclass
class CandidateResult:
    id: str
    title: str
    commit: str = ""
    source_id: str = ""
    run_id: str = ""
    run_status: str = ""
    fix_verdict: str = ""
    reasons: list[str] = field(default_factory=list)
    on_patch: list[str] = field(default_factory=list)
    patch_negative_control: str = ""
    baseline_still_fails: bool | None = None
    limitations: list[str] = field(default_factory=list)
    expected_fix_verdict: str = ""
    expected_reasons: list[str] = field(default_factory=list)
    as_expected: bool = False
    problems: list[str] = field(default_factory=list)
    report_markdown: str = ""


def judge(candidate: Candidate, report: dict[str, Any]) -> CandidateResult:
    """Compare a VERIFY_FIX run report (``GET /runs/{id}/report``) with the candidate's expectation.

    Reads the product's verdict and reasons; it never derives a verdict from the oracle results.
    """
    verification = report.get("verification") or {}
    reasons = [str(r) for r in verification.get("reasons") or []]
    result = CandidateResult(
        id=candidate.id,
        title=candidate.title,
        run_id=str(report.get("run_id", "")),
        run_status=str(report.get("status", "")),
        fix_verdict=str(report.get("fix_verdict", "")),
        reasons=reasons,
        on_patch=[str(o) for o in verification.get("outcomes") or []],
        patch_negative_control=str(verification.get("negative_control", "")),
        limitations=[str(item) for item in report.get("limitations") or []],
        expected_fix_verdict=candidate.expected_fix_verdict,
        expected_reasons=list(candidate.expected_reasons),
    )
    summary = str(report.get("summary", ""))
    if result.run_status != RunStatus.COMPLETED.value:
        result.problems.append(f"run status {result.run_status}, expected COMPLETED")
    if report.get("kind") != RunKind.VERIFY_FIX.value:
        result.problems.append(f"run kind {report.get('kind')}, expected {RunKind.VERIFY_FIX.value}")
    if result.fix_verdict != candidate.expected_fix_verdict:
        result.problems.append(f"fix verdict {result.fix_verdict}, expected {candidate.expected_fix_verdict}")
    for expected in candidate.expected_reasons:
        if not any(expected in reason for reason in reasons):
            result.problems.append(f"no reason contains {expected!r}")
    if not summary.startswith(f"Fix verdict {result.fix_verdict}"):
        result.problems.append("the report summary does not state the fix verdict")
    result.as_expected = not result.problems
    return result


def comparison_document(meta: dict[str, Any], results: list[CandidateResult]) -> dict[str, Any]:
    return {
        "schema_version": REPORT_VERSION,
        **meta,
        "all_as_expected": bool(results) and all(r.as_expected for r in results),
        "candidates": [asdict(r) for r in results],
    }


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def render_markdown(doc: dict[str, Any]) -> str:
    lines = [
        f"# Fix comparison: {doc.get('case')} (synthetic data)",
        "",
        f"- Capsule: `{doc.get('capsule_id')}` ({doc.get('capsule_manifest_hash')})",
        f"- Reproduction run: `{doc.get('reproduction_run_id')}` ({doc.get('reproduction_verdict')}; "
        f"plan: {doc.get('plan_source')})",
        f"- Bugged commit: `{doc.get('bugged_commit')}`",
        f"- API: {doc.get('api_url')}",
        "- Verdicts and reasons: the product's VERIFY_FIX run reports (`bugclone report <run>`); "
        '"expected" is the demo\'s recorded expectation.',
        "",
        "| Candidate | Commit | Fix verdict | Expected | Runs on patch | Negative control on patch | Run | OK |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for c in doc.get("candidates", []):
        lines.append(
            "| "
            + " | ".join(
                [
                    _cell(f"{c['id']}: {c['title']}"),
                    f"`{c['commit'][:12]}`",
                    f"**{c['fix_verdict'] or '-'}**",
                    c["expected_fix_verdict"],
                    ", ".join(c["on_patch"]) or "-",
                    c["patch_negative_control"] or "-",
                    f"`{c['run_id']}`",
                    "yes" if c["as_expected"] else "NO",
                ]
            )
            + " |"
        )
    lines += ["", "## Reasons reported by the product", ""]
    for c in doc.get("candidates", []):
        lines.append(f"- **{c['id']}** ({c['fix_verdict'] or '-'}):")
        lines += [f"  - {_cell(reason)}" for reason in c["reasons"]] or ["  - (none)"]
        lines += [f"  - limitation: {_cell(item)}" for item in c["limitations"]]
        lines += [f"  - MISMATCH: {_cell(problem)}" for problem in c["problems"]]
    lines += ["", f"All candidates as expected: **{'yes' if doc.get('all_as_expected') else 'no'}**", ""]
    return "\n".join(lines)


# ------------------------------------------------------------------------------- product calls
def _cli_report(api_url: str, home: Path | None, run_id: str, fmt: str, out: Path) -> None:
    argv = [sys.executable, "-m", "bugclone_cli", "--api-url", api_url, "--quiet"]
    if home is not None:
        argv += ["--home", str(home)]
    argv += ["report", run_id, "--format", fmt, "--output", str(out)]
    run_demo._run_tool(argv, step=f"bugclone report {run_id}", env=run_demo._cli_env(), timeout=300)


@dataclass
class CompareOptions:
    candidates: list[Candidate]
    out_dir: Path
    home: Path | None = None
    results: list[CandidateResult] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)


async def compare_candidates(demo: Any, work: Path, opts: CompareOptions) -> None:
    """The ``after_capsule`` step of :func:`run_demo.run_demo`: one VERIFY_FIX run per candidate."""
    s = demo.s
    if not s.capsule_id or demo.repo_path is None:
        raise DemoError("fix comparison", "the demo did not export a capsule", EXIT_FAILED)
    opts.out_dir.mkdir(parents=True, exist_ok=True)
    commits = await demo.timed(
        "candidate commits",
        asyncio.to_thread(
            build_candidate_commits, demo.repo_path, s.bugged_commit, s.fixed_commit, opts.candidates, work / "cand"
        ),
    )
    opts.meta.update(
        case=s.case,
        api_url=s.api_url,
        project_id=s.project_id,
        case_id=s.case_id,
        reproduction_run_id=s.run_id,
        reproduction_verdict=s.verdict,
        plan_source=s.plan_source,
        capsule_id=s.capsule_id,
        capsule_manifest_hash=s.capsule_manifest_hash,
        bugged_commit=s.bugged_commit,
    )
    for cand in opts.candidates:
        commit = commits[cand.id]
        step = f"verify fix {cand.id}"
        demo.out(f"    candidate {cand.id}: {cand.title} (commit {commit[:12]})")
        if cand.source == REFERENCE and s.fixed_source_id:
            source_id = s.fixed_source_id
        else:
            tar = run_demo._git_archive(work / "cand" / "candidates-repo", commit, work / f"candidate-{cand.id}.tar")
            source_id = await demo.timed(f"upload {cand.id}", demo.upload_source(s.project_id, tar, commit))
        started = await demo.c.verify_fix(s.capsule_id, VerifyFixRequest(source_id=source_id, idempotency_key=new_id()))
        run = await demo.timed(step, demo.drive_run(started.id, step))
        json_path = opts.out_dir / f"report-{cand.id}.json"
        md_path = opts.out_dir / f"report-{cand.id}.md"
        await asyncio.to_thread(_cli_report, s.api_url, opts.home, run.id, "json", json_path)
        await asyncio.to_thread(_cli_report, s.api_url, opts.home, run.id, "markdown", md_path)
        result = judge(cand, json.loads(json_path.read_text(encoding="utf-8")))
        result.commit, result.source_id, result.report_markdown = commit, source_id, md_path.name
        opts.results.append(result)
        mark = "as expected" if result.as_expected else "NOT as expected: " + "; ".join(result.problems)
        demo.out(f"    {cand.id}: {result.fix_verdict} ({mark})")
        for reason in result.reasons:
            demo.out(f"      reason: {reason}")


# ------------------------------------------------------------------------------- entry point
def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--case", default=DEFAULT_CASE, help="demo case with a candidates.json (default %(default)s)")
    parser.add_argument("--api-url", help="API origin (default BUGCLONE_API_URL, the stack's port or 127.0.0.1:7460)")
    parser.add_argument("--home", type=Path, help="BugClone home with the token (default BUGCLONE_HOME)")
    parser.add_argument("--work-dir", type=Path, help="snapshots, capsule and candidate clone")
    parser.add_argument("--out-dir", type=Path, default=Path("build/fix-compare"), help="comparison report folder")
    parser.add_argument("--yes", action="store_true", help="approve every printed approval scope as the operator")
    key = parser.add_mutually_exclusive_group()
    key.add_argument("--public-key", type=Path, help="capsule signing public key (PEM) to require a valid signature")
    key.add_argument("--stack-project", help="compose project of the stack: API port and signing public key")
    parser.add_argument(
        "--plan",
        choices=["auto", "analysis", "approved-oracle"],
        default="approved-oracle",
        help="plan of the reproduction whose capsule is compared (default %(default)s: the reviewed oracle, "
        "which checks the API and the database)",
    )
    parser.add_argument("--timeout", type=float, default=5400.0, help="overall time limit in seconds")
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")
    args = _parser().parse_args(argv)
    out_dir = args.out_dir.resolve()
    try:
        candidates = load_candidates(args.case)
    except DemoError as exc:
        print(f"BLOCKED at step '{exc.step}': {exc.reason}", file=sys.stderr)
        return int(exc.exit_code)
    work = args.work_dir.resolve() if args.work_dir else Path(tempfile.mkdtemp(prefix="bcfix-"))
    opts = CompareOptions(candidates=candidates, out_dir=out_dir, home=args.home)
    options = run_demo.DemoOptions(
        api_url=args.api_url,
        home=args.home,
        work_dir=work,
        approve_all=args.yes,
        case=args.case,
        plan=args.plan,
        public_key=args.public_key,
        stack_project=args.stack_project,
        timeout_s=args.timeout,
        offline_replay=False,
        verify_fix=False,
    )

    async def after(demo: Any, folder: Path) -> None:
        await compare_candidates(demo, folder, opts)

    code: int = EXIT_OK
    summary = None
    try:
        summary = asyncio.run(run_demo.run_demo(options, after_capsule=after))
    except DemoError as exc:
        label = {EXIT_BLOCKED: "BLOCKED", EXIT_TIMEOUT: "TIMEOUT"}.get(exc.exit_code, "FAILED")
        print(f"{label} at step '{exc.step}': {exc.reason}", file=sys.stderr)
        code = exc.exit_code
    except KeyboardInterrupt:
        print("FAILED: interrupted", file=sys.stderr)
        code = EXIT_FAILED
    finally:
        if args.work_dir is None:
            shutil.rmtree(work, ignore_errors=True)
    doc = comparison_document(opts.meta, opts.results)
    doc["complete"] = len(opts.results) == len(candidates)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "comparison.json").write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    markdown = render_markdown(doc)
    (out_dir / "comparison.md").write_text(markdown, encoding="utf-8", newline="\n")
    if summary is not None:
        (out_dir / "demo-summary.json").write_text(
            json.dumps(summary.as_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    print(markdown)
    if code == EXIT_OK and not (doc["complete"] and doc["all_as_expected"]):
        print("FAILED: at least one candidate did not get its expected fix verdict", file=sys.stderr)
        code = EXIT_FAILED
    return code


if __name__ == "__main__":
    raise SystemExit(main())
