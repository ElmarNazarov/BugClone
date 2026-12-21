# SPDX-License-Identifier: Apache-2.0
"""Workflow guard for pull requests (Master §20.6: SDD-03, SDD-05, SDD-12).

Usage::

    uv run python scripts/spec/workflow_guard.py --base origin/main [--head HEAD] [--json] [--root PATH]

The guard checks every non-merge commit of ``BASE..HEAD`` that changes production source (files under
a ``src/`` or ``crates/`` directory, tests excluded) and fails when the change does not follow the
spec-driven workflow:

* **conventional-commits**: the subject has a Conventional Commits type, so the kind of change is
  known;
* **SDD-05** (test first): a ``feat``, ``fix`` or ``perf`` commit is preceded or accompanied by a test
  change in the same range (the same commit or an earlier one). A test added only *after* the
  implementation does not satisfy the rule. ``refactor`` and other non-behavioural types need no test;
* **SDD-12** (regression test): a ``fix`` commit is preceded or accompanied by a changed test file that
  carries a requirement marker (``@pytest.mark.req``, Rust ``// req:``, TypeScript ``[ID]``), or it names
  an existing marked test with a ``Regression-Test: <path>`` trailer (an existing reproducible failure);
* **SDD-03** (spec before code): every changed source file is named by the ``Files:`` of a task in some
  ``specs/NNN-slug/tasks.md``, at least one such task is not ``blocked``, the feature is not ``blocked``
  and it has an ``analyze.md`` whose result is ``consistent``.

Documented exceptions (Master SDD-05: throwaway spikes and non-behavioural changes) carry a
``TDD-Exempt: <reason>`` trailer; they lift the SDD-05 and SDD-12 rules for that commit and are listed
in the report, never hidden. The guard reads git metadata and file contents only; nothing from the
repository is imported or executed.

``--units`` replays the rule over history: every merge on the first-parent line is checked as its pull
request (``M^1..M^2``) and every direct commit on its own, which is the input of the SDD-05/SDD-12
review evidence. Feature specs are always read from the working tree.

Exit status: 0 when no rule is violated, 1 on a violation, 2 when the range cannot be read.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import speclib

SCHEMA = "bugclone.workflow-guard.v1"
TEST_PATH = re.compile(
    r"(^|/)(tests?|__tests__|integration|golden)/|(^|/)test_[^/]+\.py$|\.(test|spec)\.[a-z]+$|_test\.py$"
)
SOURCE_PATH = re.compile(r"(^|/)(src|crates)/.+\.(py|rs|ts|tsx|js|mjs)$")
BEHAVIOUR_TYPES = ("feat", "fix", "perf")
KNOWN_TYPES = ("feat", "fix", "perf", "refactor", "style", "test", "docs", "build", "ci", "chore", "revert")
REQ_MARKER = re.compile(r"mark\.req\(|//\s*req:\s*[A-Z]|\[[A-Z]{1,4}-\d{2,3}[,\]]")
TRAILER = re.compile(r"^(TDD-Exempt|Regression-Test):[ \t]*(.+?)\s*$", re.M | re.I)
_SUBJECT = re.compile(r"^([a-z]+)(\([^)]*\))?!?: \S")
_TIMEOUT = 120


@dataclass
class Commit:
    sha: str
    subject: str
    body: str
    files: list[str] = field(default_factory=list)

    @property
    def kind(self) -> str:
        match = _SUBJECT.match(self.subject)
        return match.group(1) if match and match.group(1) in KNOWN_TYPES else "non-conventional"

    def trailer(self, name: str) -> str | None:
        for key, value in TRAILER.findall(self.body):
            if key.lower() == name.lower():
                return str(value)
        return None


@dataclass
class Violation:
    rule: str
    commit: str
    subject: str
    file: str
    message: str


@dataclass
class OwnedTask:
    feature: str
    task_id: str
    status: str
    paths: list[str]


class GitError(RuntimeError):
    pass


def _git(root: Path, *args: str) -> str:
    git = shutil.which("git")
    if git is None:
        raise GitError("git is not installed")
    proc = subprocess.run(
        [git, *args], cwd=root, capture_output=True, text=True, encoding="utf-8", timeout=_TIMEOUT, check=False
    )
    if proc.returncode != 0:
        raise GitError(proc.stderr.strip() or f"git {' '.join(args)} failed")
    return proc.stdout


def read_commits(root: Path, base: str, head: str) -> list[Commit]:
    for rev in (base, head):
        _git(root, "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}")
    out = _git(
        root, "log", "--reverse", "--no-merges", "--format=%x1e%H%x1f%s%x1f%b%x1d", "--name-only", f"{base}..{head}"
    )
    commits: list[Commit] = []
    for chunk in out.split("\x1e"):
        if not chunk.strip():
            continue
        meta, _, names = chunk.partition("\x1d")
        sha, subject, body = [*meta.split("\x1f"), "", ""][:3]
        commits.append(Commit(sha, subject, body, [n for n in names.split("\n") if n.strip()]))
    return commits


def is_test(path: str) -> bool:
    return bool(TEST_PATH.search(path))


def is_source(path: str) -> bool:
    return bool(SOURCE_PATH.search(path)) and not is_test(path)


def _blob(root: Path, rev: str, path: str) -> str | None:
    try:
        return _git(root, "show", f"{rev}:{path}")
    except GitError:
        return None  # deleted or renamed away at this revision


def load_tasks(root: Path) -> tuple[list[OwnedTask], dict[str, list[str]]]:
    """Every task with its file prefixes, and the SDD-03 problems of each feature."""
    tasks: list[OwnedTask] = []
    feature_problems: dict[str, list[str]] = {}
    for path in speclib.feature_dirs(root):
        feature = speclib.load_feature(path)
        problems = [f"{name} is missing" for name in feature.missing_files]
        status = str((feature.spec_meta or {}).get("status") or "")
        if status == "blocked":
            problems.append("the feature is blocked")
        analyze = path / "analyze.md"
        if not analyze.is_file():
            problems.append("analyze.md is missing (run scripts/spec/analyze.py --write)")
        else:
            meta, _ = speclib.split_front_matter(analyze.read_text(encoding="utf-8"))
            if (meta or {}).get("result") != "consistent":
                problems.append("the analyze record is not consistent")
        feature_problems[feature.feature_id] = problems
        parsed, _ = speclib.parse_tasks(feature.tasks_body)
        for task in parsed:
            paths = [
                p.strip().strip("`").rstrip("/")
                for p in task.fields.get("Files", "").split(",")
                if p.strip() and "*" not in p and "NNN" not in p
            ]
            state = task.fields.get("Status", "").strip().split(" ", 1)[0].lower()
            tasks.append(OwnedTask(feature.feature_id, task.task_id, state, [p for p in paths if p]))
    return tasks, feature_problems


def _owners(path: str, tasks: list[OwnedTask]) -> list[OwnedTask]:
    return [t for t in tasks if any(path == p or path.startswith(p + "/") for p in t.paths)]


def check(
    root: Path,
    base: str,
    head: str,
    loaded: tuple[list[OwnedTask], dict[str, list[str]]] | None = None,
) -> dict[str, Any]:
    commits = read_commits(root, base, head)
    tasks, feature_problems = loaded or load_tasks(root)
    violations: list[Violation] = []
    exemptions: list[dict[str, str]] = []
    tests_so_far: list[str] = []
    checked = 0
    for commit in commits:
        tests_so_far.extend(f for f in commit.files if is_test(f))
        sources = [f for f in commit.files if is_source(f)]
        if not sources:
            continue
        checked += 1
        short = commit.sha[:12]

        def flag(rule: str, file: str, message: str, commit: Commit = commit, short: str = short) -> None:
            violations.append(Violation(rule, short, commit.subject, file, message))

        if commit.kind == "non-conventional":
            flag("conventional-commits", sources[0], "the subject has no Conventional Commits type")
        exempt = commit.trailer("TDD-Exempt")
        if exempt:
            exemptions.append({"commit": short, "subject": commit.subject, "reason": exempt})
        elif commit.kind in BEHAVIOUR_TYPES:
            named = commit.trailer("Regression-Test") if commit.kind == "fix" else None
            named_ok = bool(named) and bool(REQ_MARKER.search(_blob(root, commit.sha, str(named)) or ""))
            if not tests_so_far and not named_ok:
                flag(
                    "SDD-05",
                    sources[0],
                    "behaviour changed without a test change in this or an earlier commit of the range",
                )
            if commit.kind == "fix" and not named_ok:
                # newest first: the regression test of a fix is usually in the fix commit or just before it
                candidates = list(dict.fromkeys(reversed(tests_so_far)))
                marked = any(REQ_MARKER.search(_blob(root, commit.sha, c) or "") for c in candidates)
                if named or not marked:
                    flag(
                        "SDD-12",
                        sources[0],
                        f"Regression-Test {named} is not an existing test with a requirement marker"
                        if named
                        else "no changed test file with a requirement marker (regression test linked to the spec)",
                    )
        for source in sources:
            owners = _owners(source, tasks)
            if not owners:
                flag("SDD-03", source, "no feature task names this file; specify the change in specs/ first")
                continue
            open_owners = [t for t in owners if t.status != "blocked"]
            if not open_owners:
                ids = ", ".join(f"{t.task_id} ({t.feature})" for t in owners)
                flag("SDD-03", source, f"every task naming this file is blocked: {ids}")
                continue
            problems = sorted({f"{t.feature}: {p}" for t in open_owners for p in feature_problems.get(t.feature, [])})
            if problems and all(feature_problems.get(t.feature) for t in open_owners):
                flag("SDD-03", source, "; ".join(problems))
    return {
        "schema_version": SCHEMA,
        "base": base,
        "head": head,
        "commits": len(commits),
        "commits_checked": checked,
        "ok": not violations,
        "violations": [asdict(v) for v in violations],
        "exemptions": exemptions,
    }


def check_units(root: Path, base: str, head: str) -> dict[str, Any]:
    """Check every integration unit on the first-parent line of ``BASE..HEAD`` separately.

    A merge commit ``M`` is the pull request ``M^1..M^2``; any other first-parent commit ``C`` is the
    single-commit unit ``C^..C``. This replays the per-PR rule over history (feature specs are read from
    the working tree, not from each unit's revision).
    """
    for rev in (base, head):
        _git(root, "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}")
    loaded = load_tasks(root)
    units: list[dict[str, Any]] = []
    for line in _git(root, "rev-list", "--first-parent", "--reverse", "--parents", f"{base}..{head}").splitlines():
        sha, *parents = line.split()
        if not parents:
            continue
        unit_base, unit_head = (parents[0], parents[1]) if len(parents) > 1 else (parents[0], sha)
        report = check(root, unit_base, unit_head, loaded)
        units.append(
            {
                "unit": sha[:12],
                "kind": "merge" if len(parents) > 1 else "commit",
                "subject": _git(root, "log", "-1", "--format=%s", sha).strip(),
                "commits_checked": report["commits_checked"],
                "violations": report["violations"],
                "exemptions": report["exemptions"],
            }
        )
    checked = [u for u in units if u["commits_checked"]]
    rules: dict[str, int] = {}
    for unit in checked:
        for rule in sorted({v["rule"] for v in unit["violations"]}):
            rules[rule] = rules.get(rule, 0) + 1
    return {
        "schema_version": SCHEMA,
        "mode": "units",
        "base": base,
        "head": head,
        "units": len(units),
        "units_changing_source": len(checked),
        "units_with_violations": sum(1 for u in checked if u["violations"]),
        "units_by_rule": rules,
        "ok": not any(u["violations"] for u in units),
        "unit_reports": units,
    }


def render(report: dict[str, Any]) -> str:
    if report.get("mode") == "units":
        lines = [
            f"workflow guard per integration unit {report['base']}..{report['head']}: {report['units']} unit(s), "
            f"{report['units_changing_source']} changing production source, "
            f"{report['units_with_violations']} with violations {report['units_by_rule']}"
        ]
        for unit in report["unit_reports"]:
            for v in unit["violations"]:
                lines.append(f"ERROR [{v['rule']}] {unit['kind']} {unit['unit']} {v['file']}: {v['message']}")
        lines.append("OK" if report["ok"] else "FAILED")
        return "\n".join(lines)

    lines = [
        f"workflow guard {report['base']}..{report['head']}: {report['commits']} commit(s), "
        f"{report['commits_checked']} changing production source"
    ]
    for v in report["violations"]:
        lines.append(f"ERROR [{v['rule']}] {v['commit']} {v['file']}: {v['message']} ({v['subject']})")
    for e in report["exemptions"]:
        lines.append(f"EXEMPT {e['commit']}: {e['reason']} ({e['subject']})")
    lines.append("OK" if report["ok"] else f"FAILED ({len(report['violations'])} violation(s))")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check the commits of a pull request against SDD-03/05/12.")
    parser.add_argument("--root", type=Path, default=speclib.repo_root())
    parser.add_argument("--base", required=True, help="the target branch revision, e.g. origin/main")
    parser.add_argument("--head", default="HEAD")
    parser.add_argument(
        "--units",
        action="store_true",
        help="check each merge (as its PR) and each direct first-parent commit separately (history review)",
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        runner = check_units if args.units else check
        report = runner(args.root.resolve(), args.base, args.head)
    except (GitError, subprocess.TimeoutExpired) as exc:
        print(f"error: cannot read {args.base}..{args.head}: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2, ensure_ascii=False) if args.json else render(report))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
