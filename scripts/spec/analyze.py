# SPDX-License-Identifier: Apache-2.0
"""Cross-artifact consistency analysis of every feature (Master §20.3 "analyze", SDD-03, SDD-10).

For each ``specs/NNN-slug/`` the script compares the four SDD artifacts with each other and with the
repository (static analysis only; nothing is imported or executed):

* **spec <-> traceability**: the IDs in the spec front matter equal the IDs that
  ``specs/traceability.yaml`` maps to the feature, and every declared requirement is stated in the
  spec's ``## Requirements`` section;
* **spec <-> tasks**: every declared ID is covered by a task, every task ID is declared by the spec,
  task dependencies resolve and the task's files exist;
* **plan <-> traceability**: the plan's ``Test selectors (traceability)`` line names every selector
  of the feature's trace entries, and every selector exists;
* **plan checklist**: the items with an automated criterion are checked exactly when it holds;
* **tasks <-> evidence**: a task is ``done`` only when every ID it lists has a *passing* test inside
  the task's files (from a pytest JUnit report given with ``--results``) or a recorded evidence item
  with result ``pass`` in ``specs/requirements.yaml``, and the task carries an ``- **Evidence:**``
  line. Without results no task can be derived ``done`` (a traced test is not a passing test); a
  recorded ``done`` is then only checked for its evidence line. With results, ``--update-tasks`` also
  sets the feature status in ``spec.md``: ``implemented`` when every task is done, ``in_progress``
  when any task has started (``verified``, ``accepted`` and ``blocked`` are never set or changed).

Usage::

    uv run python scripts/spec/analyze.py [--json]                      # report only
    uv run python scripts/spec/analyze.py --results junit.xml --write    # write specs/*/analyze.md
    uv run python scripts/spec/analyze.py --results junit.xml --update-tasks
    uv run python scripts/spec/analyze.py --results junit.xml --save-results results.json
    uv run python scripts/spec/analyze.py --check                        # analyze.md present and current

``--results`` accepts pytest JUnit XML files (``pytest --junitxml``) and JSON files written by
``--save-results``; it may be repeated. ``--results-js PKG=FILE`` adds a Vitest or Playwright JUnit
report of the package directory ``PKG`` (test files are named relative to it), and
``--results-rust CRATE=FILE`` the captured output of ``cargo test`` in the workspace ``CRATE``
(``test path::name ... ok`` lines; a test is matched by its function name inside the crate).
``--results-ref`` names where the run is recorded (an evidence document); it is written into every
analyze record.

Exit status: 1 when a feature has an error finding (an inconsistency between the artifacts, a task
recorded ``done`` without passing evidence, a checked checklist item whose criterion fails) or, with
``--check``, when an ``analyze.md`` is missing or out of date; 2 on usage errors.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree  # parses pytest's own JUnit output, never untrusted input

import check_traceability
import speclib

ANALYZE_FILE = "analyze.md"
TOOL = "scripts/spec/analyze.py"
_STATUS_LINE = re.compile(r"^-\s+\*\*Status:\*\*\s*(.*)$")
_EVIDENCE_LINE = re.compile(r"^-\s+\*\*Evidence:\*\*")
_SELECTOR_LINE = re.compile(r"^Test selectors \(traceability\):(.*)$", re.M)
_CHECKBOX = re.compile(r"^- \[( |x|X)\] (.*)$")
#: One or more trailing references written by ``annotate_plan`` (the link inside holds a ``)``).
_CHECKLIST_REF = re.compile(
    r"(?:\s*\(checked by `scripts/spec/analyze\.py`, see \[analyze\.md\]\(analyze\.md\)\))+\s*$"
)
_PARAMS = re.compile(r"\[.*\]$")
#: A TypeScript test node of ``check_traceability``: ``path/to/x.test.ts:LINE title``.
_JS_NODE = re.compile(r"\.[cm]?[jt]sx?:\d+$")


# ----------------------------------------------------------------------------- test results


@dataclass
class Results:
    """Passing tests of one or more pytest runs, keyed ``module.dotted.path::Qual.name``."""

    passed: set[str] = field(default_factory=set)
    sources: list[dict[str, Any]] = field(default_factory=list)

    @property
    def available(self) -> bool:
        return bool(self.sources)


def _junit(path: Path, results: Results) -> None:
    tree = ElementTree.parse(path)  # noqa: S314 - pytest JUnit report produced by the caller's own run
    suites = [tree.getroot()] if tree.getroot().tag == "testsuite" else list(tree.getroot().iter("testsuite"))
    counts = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0, "passed": 0}
    timestamp: str | None = None
    for suite in suites:
        timestamp = timestamp or suite.get("timestamp")  # the host name is not kept (personal data)
        for case in suite.iter("testcase"):
            counts["tests"] += 1
            outcome = next((child.tag for child in case if child.tag in ("failure", "error", "skipped")), None)
            if outcome is not None:
                counts["failures" if outcome == "failure" else "errors" if outcome == "error" else "skipped"] += 1
                continue
            counts["passed"] += 1
            classname = case.get("classname") or ""
            name = _PARAMS.sub("", case.get("name") or "")
            results.passed.add(f"{classname}::{name}")
    summary: dict[str, Any] = {"source": path.name, "timestamp": timestamp, **counts}
    results.sources.append(summary)


def _junit_js(package: str, path: Path, results: Results) -> None:
    """A Vitest/Playwright JUnit report: ``classname`` is the test file relative to ``package``."""
    tree = ElementTree.parse(path)  # noqa: S314 - JUnit report produced by the caller's own run
    counts = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0, "passed": 0}
    timestamp: str | None = None
    for suite in tree.getroot().iter("testsuite"):
        timestamp = timestamp or suite.get("timestamp")
        for case in suite.iter("testcase"):
            counts["tests"] += 1
            outcome = next((child.tag for child in case if child.tag in ("failure", "error", "skipped")), None)
            if outcome is not None:
                counts["failures" if outcome == "failure" else "errors" if outcome == "error" else "skipped"] += 1
                continue
            counts["passed"] += 1
            file = (case.get("classname") or case.get("file") or "").replace("\\", "/").lstrip("./")
            results.passed.add(f"ts:{package.rstrip('/')}/{file}::{case.get('name') or ''}")
    results.sources.append({"source": f"{package}:{path.name}", "timestamp": timestamp, **counts})


_CARGO_LINE = re.compile(r"^test (\S+) \.\.\. (ok|FAILED|ignored)\s*$", re.M)


def _cargo(crate: str, path: Path, results: Results) -> None:
    """Captured ``cargo test`` output: ``test module::name ... ok``."""
    counts = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0, "passed": 0}
    for match in _CARGO_LINE.finditer(path.read_text(encoding="utf-8", errors="replace")):
        counts["tests"] += 1
        if match.group(2) == "ok":
            counts["passed"] += 1
            results.passed.add(f"rs:{crate.rstrip('/')}::{match.group(1)}")
        elif match.group(2) == "ignored":
            counts["skipped"] += 1
        else:
            counts["failures"] += 1
    results.sources.append({"source": f"{crate}:{path.name}", "timestamp": None, **counts})


def _pair(value: str) -> tuple[str, Path]:
    directory, sep, file = value.partition("=")
    if not sep or not directory or not file:
        raise argparse.ArgumentTypeError(f"expected DIR=FILE, got {value!r}")
    return directory.replace("\\", "/"), Path(file)


def load_results(
    paths: list[Path],
    js: list[tuple[str, Path]] | None = None,
    rust: list[tuple[str, Path]] | None = None,
) -> Results:
    results = Results()
    for package, path in js or []:
        _junit_js(package, path, results)
    for crate, path in rust or []:
        _cargo(crate, path, results)
    for path in paths:
        if path.suffix.lower() == ".json":
            data = json.loads(path.read_text(encoding="utf-8"))
            results.passed.update(data.get("passed") or [])
            results.sources.extend(data.get("sources") or [])
        else:
            _junit(path, results)
    return results


def save_results(results: Results, path: Path) -> None:
    data = {"schema": "bugclone.test-results.v1", "sources": results.sources, "passed": sorted(results.passed)}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8", newline="\n")


def _passing(node: str, results: Results, modules: dict[str, str]) -> bool:
    """True when the traced test ``node`` (``path.py::Qual`` or a module) has a passing test case."""
    if (
        " " in node
        and not node.split(" ", 1)[0].count("::")
        and re.search(r"\.[cm]?[jt]sx?:\d+$", node.split(" ", 1)[0])
    ):
        file, title = node.split(":", 1)[0], node.split(" ", 1)[1]
        prefix = f"ts:{file}::"
        return any(key.startswith(prefix) and title in key[len(prefix) :] for key in results.passed)
    if node.split("::", 1)[0].endswith(".rs"):
        file, _, fn = node.partition("::")
        if not fn:
            return False
        for key in results.passed:
            if not key.startswith("rs:"):
                continue
            crate, _, test = key[3:].partition("::")
            if (file == crate or file.startswith(crate + "/")) and test.rsplit("::", 1)[-1] == fn:
                return True
        return False
    file_part, _, qual = node.partition("::")
    module = modules.get(file_part)
    if module is None:
        return False
    qual = qual.replace("::", ".")
    for key in results.passed:
        classname, _, name = key.partition("::")
        if classname != module and not classname.startswith(module + "."):
            continue
        full = (classname[len(module) + 1 :] + "." if classname != module else "") + name
        if not qual or full == qual or full.startswith(qual + "."):
            return True
    return False


# ----------------------------------------------------------------------------- analysis


@dataclass
class Finding:
    severity: str  # "error" | "warning" | "info"
    check: str
    message: str


@dataclass
class TaskState:
    task_id: str
    title: str
    recorded: str
    derived: str
    files: list[str]
    ids: list[str]
    proven: dict[str, str]  # ID -> how it is proven (a passing test node or an evidence ref)
    unproven: list[str]
    traced_unrun: dict[str, int]  # ID -> traced tests in the task's files without a passing result


@dataclass
class FeatureAnalysis:
    feature_id: str
    title: str
    inputs_sha256: str
    findings: list[Finding] = field(default_factory=list)
    checks: list[tuple[str, str, str]] = field(default_factory=list)
    tasks: list[TaskState] = field(default_factory=list)
    checklist: list[tuple[bool, str, str]] = field(default_factory=list)

    @property
    def errors(self) -> int:
        return sum(1 for f in self.findings if f.severity == "error")


def _files(value: str) -> list[str]:
    return [part.strip().strip("`").rstrip("/") for part in value.split(",") if part.strip()]


PACKAGE_TOPS = ("apps", "packages", "workers", "adapters", "mcp", "benchmarks", "integrations")


def _test_scope(root: Path, paths: list[str]) -> list[str]:
    """The task's paths plus the test directories of the packages they lie in.

    A task naming ``apps/api/src/bugclone_api/auth.py`` is proven by tests in ``apps/api/tests``: tests
    live next to the package, not inside the source file the task changes.
    """
    scope = list(paths)
    for path in paths:
        parts = path.split("/")
        if len(parts) > 2 and parts[0] in PACKAGE_TOPS:
            for name in ("tests", "test"):
                candidate = f"{parts[0]}/{parts[1]}/{name}"
                if candidate not in scope and (root / candidate).is_dir():
                    scope.append(candidate)
    return scope


def _under(node: str, paths: list[str]) -> bool:
    file_part = node.split("::", 1)[0].split(":", 1)[0]
    return any(file_part == p or file_part.startswith(p + "/") for p in paths if p)


def _section(body: str, title: str) -> str:
    match = re.search(rf"^## {re.escape(title)}\b.*?$(.*?)(?=^## |\Z)", body, re.M | re.S)
    return match.group(1) if match else ""


def _digest(*parts: str) -> str:
    digest = hashlib.sha256()
    for part in parts:
        digest.update(part.replace("\r\n", "\n").encode("utf-8"))
        digest.update(b"\0")
    return digest.hexdigest()


def _checklist_criteria(
    item: str, uncovered: list[str], unmapped_acceptance: list[str]
) -> tuple[bool | None, str] | None:
    text = item.lower()
    if text.startswith("every requirement in the spec front matter is covered by at least one task"):
        ok = not uncovered
        return ok, "every declared ID has a task" if ok else f"IDs without a task: {', '.join(uncovered)}"
    if text.startswith("acceptance groups are mapped in"):
        ok = not unmapped_acceptance
        return ok, (
            "every acceptance ID has a trace entry"
            if ok
            else f"acceptance IDs not mapped: {', '.join(unmapped_acceptance)}"
        )
    return None


def analyze_feature(
    root: Path,
    path: Path,
    requirements: dict[str, Any],
    trace: dict[str, Any],
    tests_by_id: dict[str, list[str]],
    results: Results,
    modules: dict[str, str],
) -> FeatureAnalysis:
    feature = speclib.load_feature(path)
    fid = feature.feature_id
    meta = feature.spec_meta or {}
    declared_reqs = [str(i) for i in meta.get("requirements") or []]
    declared_acc = [str(i) for i in meta.get("acceptance") or []]
    declared = set(declared_reqs) | set(declared_acc)
    mapped = {req_id for req_id, entry in trace.items() if fid in (entry or {}).get("features", [])}
    trace_text = json.dumps({k: trace[k] for k in speclib.sort_ids(mapped)}, sort_keys=True)
    result = FeatureAnalysis(
        fid,
        str(meta.get("title") or fid),
        _digest(feature.spec_body, feature.plan_body, feature.tasks_body, json.dumps(meta, sort_keys=True), trace_text),
    )

    def check(name: str, problems: list[str], severity: str = "error", ok_text: str = "consistent") -> None:
        result.checks.append((name, "ok" if not problems else severity, ok_text if not problems else problems[0]))
        result.findings.extend(Finding(severity, name, message) for message in problems)

    # spec <-> traceability
    check(
        "spec front matter = traceability mapping",
        [f"{i} is mapped to {fid} in traceability.yaml but not declared by the spec" for i in sorted(mapped - declared)]
        + [f"{i} is declared by the spec but not mapped to {fid}" for i in sorted(declared - mapped)],
    )
    stated = set(speclib.find_ids(_section(feature.spec_body, "Requirements")))
    check(
        "declared requirements stated in spec ## Requirements",
        [f"{i} is declared but not stated in ## Requirements" for i in speclib.sort_ids(set(declared_reqs) - stated)],
        "warning",
    )
    accepted_text = set(speclib.find_ids(feature.spec_body))
    check(
        "acceptance groups referenced in the spec body",
        [
            f"acceptance {i} is declared but never referenced"
            for i in speclib.sort_ids(set(declared_acc) - accepted_text)
        ],
        "warning",
    )

    # spec <-> tasks
    tasks, problems = speclib.parse_tasks(feature.tasks_body)
    covered: set[str] = set()
    task_ids = {t.task_id for t in tasks}
    for task in tasks:
        covered.update(speclib.find_ids(task.fields.get("Requirements", "")))
    uncovered = speclib.sort_ids(declared - covered)
    check(
        "every declared ID covered by a task",
        [f"{i} has no task" for i in uncovered] + [f"tasks.md: {p}" for p in problems],
    )
    check(
        "task IDs declared by the spec",
        [f"tasks reference {i}, which the spec does not declare" for i in speclib.sort_ids(covered - declared)],
        "warning",
    )
    dep_problems: list[str] = []
    file_problems: list[str] = []
    for task in tasks:
        deps = task.fields.get("Depends on", "")
        if deps and deps.lower() not in ("none", "-"):
            for dep in re.split(r"[,\s]+", deps):
                if dep and dep not in task_ids and not re.match(r"^[A-Z][A-Z0-9]*-\d{2,3}$", dep):
                    dep_problems.append(f"{task.task_id} depends on {dep!r}, which is not a task ID")
        for rel in _files(task.fields.get("Files", "")):
            if "*" in rel or "NNN" in rel:
                continue
            if not (root / rel).exists():
                file_problems.append(f"{task.task_id} names {rel}, which does not exist")
    check("task dependencies resolve", dep_problems)
    check("task files exist", file_problems, "warning")

    # plan <-> traceability
    selectors: list[str] = []
    for req_id in speclib.sort_ids(mapped):
        for selector in (trace.get(req_id) or {}).get("test_selectors", []):
            if selector not in selectors:
                selectors.append(selector)
    line = _SELECTOR_LINE.search(feature.plan_body)
    planned = re.findall(r"`([^`]+)`", line.group(1)) if line else []
    plan_problems = [] if line else ["plan.md has no 'Test selectors (traceability):' line"]
    plan_problems += [f"trace selector {s} is not named in plan.md" for s in selectors if line and s not in planned]
    plan_problems += [
        f"plan.md names {s}, which no trace entry of the feature uses" for s in planned if s not in selectors
    ]
    check("plan test selectors = traceability selectors", plan_problems, "warning")
    check(
        "trace selectors exist",
        [f"selector {s} does not exist" for s in selectors if not (root / s).exists()],
    )

    # plan checklist
    unmapped_acc = [i for i in declared_acc if i not in trace]
    checklist_problems: list[str] = []
    for raw in _section(feature.plan_body, "Checklist").split("\n"):
        box = _CHECKBOX.match(raw)
        if not box:
            continue
        checked = box.group(1) != " "
        item = _CHECKLIST_REF.sub("", box.group(2)).strip()
        criterion = _checklist_criteria(item, uncovered, unmapped_acc)
        if criterion is None:
            how = "no automated criterion: needs a recorded review (left as written)"
        else:
            ok, how = criterion
            if checked and not ok:
                checklist_problems.append(f"checked item fails its criterion: {item} ({how})")
            how = f"automated: {how}"
        result.checklist.append((checked, item, how))
    check("checked plan items hold", checklist_problems)

    # tasks <-> evidence
    status_problems: list[str] = []
    for task in tasks:
        ids = speclib.sort_ids(set(speclib.find_ids(task.fields.get("Requirements", ""))))
        files = _files(task.fields.get("Files", ""))
        existing = [f for f in files if "*" not in f and (root / f).exists()]
        scope = _test_scope(root, existing)
        proven: dict[str, str] = {}
        unrun: dict[str, int] = {}
        for req_id in ids:
            nodes = [n for n in tests_by_id.get(req_id, []) if _under(n, scope)]
            passing = [n for n in nodes if results.available and _passing(n, results, modules)]
            if passing:
                proven[req_id] = passing[0]
                continue
            evidence = [
                item
                for item in (requirements.get(req_id) or {}).get("evidence") or []
                if isinstance(item, dict) and item.get("result") == "pass"
            ]
            if evidence:
                proven[req_id] = str(evidence[0].get("ref"))
            elif nodes:
                unrun[req_id] = len(nodes)
        unproven = [i for i in ids if i not in proven]
        recorded = task.fields.get("Status", "")
        block = re.search(rf"^### {re.escape(task.task_id)}\b.*?(?=^#|\Z)", feature.tasks_body, re.M | re.S)
        evidence_line = bool(block and re.search(r"^-\s+\*\*Evidence:\*\*", block.group(0), re.M))
        if recorded == "blocked":
            derived = "blocked"
        elif ids and not unproven:
            derived = "done"
        elif existing or proven:
            derived = "in_progress"
        else:
            derived = "planned"
        if recorded == "done" and not evidence_line:
            status_problems.append(f"{task.task_id} is recorded done without an '- **Evidence:**' line")
        if recorded == "done" and derived != "done" and (results.available or not evidence_line):
            status_problems.append(
                f"{task.task_id} is recorded done but {', '.join(unproven)} have no passing test or evidence"
            )
        result.tasks.append(TaskState(task.task_id, task.title, recorded, derived, files, ids, proven, unproven, unrun))
    check("tasks recorded done have passing evidence", status_problems)
    if results.available:
        drift = [
            f"{t.task_id}: recorded {t.recorded}, evidence says {t.derived}"
            for t in result.tasks
            if t.recorded != t.derived
        ]
        check("task states match the evidence", drift, "warning")
    else:
        result.checks.append(
            ("task states match the evidence", "not checked", "no test results given; done tasks need an evidence line")
        )
    return result


def analyze(root: Path, results: Results) -> list[FeatureAnalysis]:
    requirements = speclib.load_requirements(root).get("requirements") or {}
    trace = speclib.load_traceability(root).get("trace") or {}
    scan = check_traceability.scan_repository(root)
    tests_by_id: dict[str, list[str]] = {}
    modules: dict[str, str] = {}
    for ref in scan.tests:
        file_part = ref.node.split("::", 1)[0]
        if ref.language == "python" and file_part.endswith(".py"):
            modules[file_part] = file_part[:-3].replace("/", ".")
        for req_id in ref.ids:
            tests_by_id.setdefault(req_id, []).append(ref.node)
    return [
        analyze_feature(root, path, requirements, trace, tests_by_id, results, modules)
        for path in speclib.feature_dirs(root)
    ]


# ----------------------------------------------------------------------------- rendering


def _results_text(results: Results, ref: str | None) -> str:
    if not results.available:
        return "none given: no task can be derived `done` (a traced test is not a passing test)."
    runs = "; ".join(
        f"`{s.get('source')}` ({s.get('timestamp') or 'no timestamp'}: {s.get('tests')} tests, "
        f"{s.get('passed')} passed, {s.get('failures')} failed, {s.get('errors')} errors, {s.get('skipped')} skipped)"
        for s in results.sources
    )
    return runs + (f"; recorded in {ref}" if ref else "")


def render(analysis: FeatureAnalysis, results: Results, ref: str | None) -> str:
    verdict = "consistent" if not analysis.findings else ("inconsistent" if analysis.errors else "findings")
    lines = [
        "---",
        f"feature: {analysis.feature_id}",
        f"generated_by: {TOOL}",
        f"inputs_sha256: {analysis.inputs_sha256}",
        f"result: {verdict}",
        "---",
        "",
        f"# Analyze: {analysis.title}",
        "",
        "Automated cross-artifact consistency check (Master §20.3 analyze step) of `spec.md`, `plan.md`,",
        "`tasks.md` and `specs/traceability.yaml`, produced by `scripts/spec/analyze.py`. It is a script",
        "output, not a maintainer review. It was produced after implementation had started, so it does",
        "not show that the analyze step preceded production code (SDD-03).",
        "",
        f"Test results used: {_results_text(results, ref)}",
        "",
        "## Checks",
        "",
        "| Check | Result | Detail |",
        "|---|---|---|",
    ]
    lines += [f"| {name} | {state} | {detail} |" for name, state, detail in analysis.checks]
    lines += ["", "## Tasks", "", "| Task | Recorded | Evidence says | Proven IDs | IDs without passing evidence |"]
    lines.append("|---|---|---|---|---|")
    for task in analysis.tasks:
        missing = ", ".join(
            f"{i} ({task.traced_unrun[i]} traced, none passing)" if i in task.traced_unrun else i for i in task.unproven
        )
        lines.append(
            f"| {task.task_id} {task.title} | {task.recorded} | {task.derived} | "
            f"{', '.join(task.proven) or '-'} | {missing or '-'} |"
        )
    lines += ["", "## Plan checklist", "", "| State | Item | How it was checked |", "|---|---|---|"]
    lines += [f"| {'[x]' if c else '[ ]'} | {item} | {how} |" for c, item, how in analysis.checklist]
    lines += ["", "## Findings", ""]
    if analysis.findings:
        lines += [f"* **{f.severity}** ({f.check}): {f.message}" for f in analysis.findings]
    else:
        lines.append("None.")
    return "\n".join(lines) + "\n"


def _task_evidence_line(task: TaskState, ref: str | None) -> str:
    where = f" (run recorded in {ref})" if ref else ""
    if task.derived == "done":
        sample = next(iter(task.proven.values()))
        return (
            f"- **Evidence:** every listed ID has a passing test in the task's files or passing recorded "
            f"evidence{where}, e.g. `{sample}`; details in [analyze.md](analyze.md)"
        )
    if task.derived == "planned":
        return "- **Evidence:** none: no file of the task exists yet; see [analyze.md](analyze.md)"
    return (
        f"- **Evidence:** without a passing test in the task's files: {', '.join(task.unproven)}{where}; "
        "see [analyze.md](analyze.md)"
    )


def update_tasks(path: Path, analysis: FeatureAnalysis, ref: str | None) -> bool:
    file = path / "tasks.md"
    lines = file.read_text(encoding="utf-8").replace("\r\n", "\n").split("\n")
    states = {t.task_id: t for t in analysis.tasks}
    out: list[str] = []
    current: TaskState | None = None
    for line in lines:
        heading = re.match(r"^###\s+([A-Z][A-Z0-9]*-\d{2,3})\b", line)
        if heading:
            current = states.get(heading.group(1))
        elif line.startswith("#"):
            current = None
        if current is not None and _EVIDENCE_LINE.match(line):
            continue
        if current is not None and _STATUS_LINE.match(line):
            out.append(f"- **Status:** {current.derived}")
            out.append(_task_evidence_line(current, ref))
            continue
        out.append(line)
    text = "\n".join(out)
    changed = text != "\n".join(lines)
    if changed:
        file.write_text(text, encoding="utf-8", newline="\n")
    return changed


#: Feature states the script may set; verified/accepted need a maintainer and blocked a recorded reason.
DERIVABLE_FEATURE_STATES = ("draft", "specified", "ready", "in_progress", "implemented")


def derived_feature_status(analysis: FeatureAnalysis, recorded: str) -> str:
    """``implemented`` when every task is done, ``in_progress`` when any task has started, else unchanged."""
    if recorded not in DERIVABLE_FEATURE_STATES or not analysis.tasks:
        return recorded
    states = {t.derived for t in analysis.tasks}
    if states == {"done"}:
        return "implemented"
    if states & {"done", "in_progress"}:
        return "in_progress"
    return recorded


def update_feature_status(path: Path, analysis: FeatureAnalysis) -> bool:
    file = path / "spec.md"
    text = file.read_text(encoding="utf-8").replace("\r\n", "\n")
    match = re.search(r"^status: *(\S+) *$", text.split("\n---", 1)[0], re.M)
    if not match:
        return False
    new_status = derived_feature_status(analysis, match.group(1))
    if new_status == match.group(1):
        return False
    file.write_text(
        text[: match.start()] + f"status: {new_status}" + text[match.end() :], encoding="utf-8", newline="\n"
    )
    return True


def annotate_plan(path: Path, analysis: FeatureAnalysis) -> bool:
    """Append the automated reference to checked items whose criterion holds."""
    file = path / "plan.md"
    text = file.read_text(encoding="utf-8").replace("\r\n", "\n")
    holds = {item for checked, item, how in analysis.checklist if checked and how.startswith("automated:")}
    out: list[str] = []
    for line in text.split("\n"):
        box = _CHECKBOX.match(line)
        if box and box.group(1) != " ":
            item = _CHECKLIST_REF.sub("", box.group(2)).strip()
            if item in holds:
                line = f"- [x] {item} (checked by `scripts/spec/analyze.py`, see [analyze.md](analyze.md))"
        out.append(line)
    new = "\n".join(out)
    if new != text:
        file.write_text(new, encoding="utf-8", newline="\n")
    return new != text


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Cross-artifact consistency analysis (SDD analyze step).")
    parser.add_argument("--root", type=Path, default=speclib.repo_root())
    parser.add_argument("--results", type=Path, action="append", default=[], help="pytest JUnit XML or saved JSON")
    parser.add_argument(
        "--results-js", type=_pair, action="append", default=[], help="PKG=FILE: Vitest/Playwright JUnit XML of PKG"
    )
    parser.add_argument(
        "--results-rust", type=_pair, action="append", default=[], help="CRATE=FILE: captured cargo test output"
    )
    parser.add_argument("--results-ref", default=None, help="where the test run is recorded (evidence document)")
    parser.add_argument("--save-results", type=Path, default=None, help="write the passing tests as JSON")
    parser.add_argument("--write", action="store_true", help="write specs/NNN-*/analyze.md")
    parser.add_argument("--update-tasks", action="store_true", help="set task states and evidence lines from evidence")
    parser.add_argument("--check", action="store_true", help="fail when an analyze.md is missing or out of date")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    root: Path = args.root.resolve()
    missing = [
        str(p)
        for p in [*args.results, *(f for _, f in args.results_js), *(f for _, f in args.results_rust)]
        if not p.is_file()
    ]
    if missing:
        print(f"error: results file(s) not found: {', '.join(missing)}", file=sys.stderr)
        return 2
    try:
        results = load_results(args.results, args.results_js, args.results_rust)
    except (ElementTree.ParseError, json.JSONDecodeError) as exc:
        print(f"error: cannot read test results: {exc}", file=sys.stderr)
        return 2
    if args.save_results:
        save_results(results, args.save_results)
    if args.update_tasks:
        for path, analysis in zip(speclib.feature_dirs(root), analyze(root, results), strict=True):
            update_tasks(path, analysis, args.results_ref)
        for path, analysis in zip(speclib.feature_dirs(root), analyze(root, results), strict=True):
            if results.available:
                update_feature_status(path, analysis)
    analyses = analyze(root, results)
    stale: list[str] = []
    for path, analysis in zip(speclib.feature_dirs(root), analyses, strict=True):
        if args.write:
            annotate_plan(path, analysis)
    if args.write:
        analyses = analyze(root, results)
    for path, analysis in zip(speclib.feature_dirs(root), analyses, strict=True):
        record = path / ANALYZE_FILE
        if args.write:
            record.write_text(render(analysis, results, args.results_ref), encoding="utf-8", newline="\n")
        elif args.check:
            if not record.is_file():
                stale.append(f"specs/{analysis.feature_id}/{ANALYZE_FILE} is missing")
            else:
                meta, _ = speclib.split_front_matter(record.read_text(encoding="utf-8"))
                if (meta or {}).get("inputs_sha256") != analysis.inputs_sha256:
                    stale.append(f"specs/{analysis.feature_id}/{ANALYZE_FILE} is out of date (inputs changed)")
    errors = sum(a.errors for a in analyses)
    ok = errors == 0 and not stale
    if args.json:
        report = {
            "ok": ok,
            "results": results.sources,
            "stale": stale,
            "features": {
                a.feature_id: {
                    "errors": a.errors,
                    "findings": [f.__dict__ for f in a.findings],
                    "tasks": {t.task_id: {"recorded": t.recorded, "derived": t.derived, "unproven": t.unproven}
                              for t in a.tasks},
                }
                for a in analyses
            },
        }  # fmt: skip
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        for analysis in analyses:
            counts = {s: sum(1 for t in analysis.tasks if t.derived == s) for s in ("done", "in_progress", "planned")}
            print(
                f"{analysis.feature_id}: {analysis.errors} error(s), {len(analysis.findings) - analysis.errors} "
                f"other finding(s); tasks by evidence: {counts}"
            )
            for finding in analysis.findings:
                if finding.severity == "error":
                    print(f"  ERROR ({finding.check}): {finding.message}")
        for message in stale:
            print(f"STALE: {message}")
        print("OK" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
