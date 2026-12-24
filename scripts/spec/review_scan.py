# SPDX-License-Identifier: Apache-2.0
"""Automated review scans behind the review-verified requirements (NFR-01, NFR-28, NFR-29, SDD-03,
SDD-05, SDD-06, SDD-09, SDD-10, SDD-12).

Usage::

    uv run python scripts/spec/review_scan.py [--root PATH] [--json] [--only language,demo-data,workflow]
        [--since REV]

The scans collect **facts** for a reviewer; they decide nothing. Each finding names a file and line
(and never prints a matched secret or e-mail address: values are redacted to their kind and length).

* ``language`` (NFR-28): root ``README.md`` present; Cyrillic text in English documentation (the
  internal Master and ``docs/ru/`` are Russian by design); Cyrillic in string
  literals of first-party Python sources (CLI/API error messages); Web UI message catalogs (``en``
  and ``ru`` key sets).
* ``demo-data`` (NFR-29): in ``examples/``, ``benchmarks/suites/``, ``tests/`` and every ``tests``,
  ``fixtures`` and ``testdata`` directory: e-mail addresses outside reserved example domains,
  credential-shaped strings (private keys, cloud and VCS tokens, JWTs, connection strings with an
  inline password), mentions of the proprietary organisation named by the Master (NFR-29), and
  binary or archive files that would need a manual look.
* ``workflow`` (SDD-03/05/06/09/10/12): artifacts of every feature spec, required agent rules,
  decision records, and from ``git log``: commits that changed behaviour (``feat``/``fix``) with and
  without test changes, ``fix`` commits with regression tests, commits that touched the Master. The agent
  rules, the decision register and the Master history are internal (``speclib.internal_dir``); without the
  internal specification those facts are listed under ``skipped`` with the reason.

Exit status is always ``0`` unless the repository cannot be read (``2``); the findings are input to
an evidence document, not a gate.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import shutil
import subprocess
import sys
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import speclib
import yaml

CYRILLIC = re.compile(r"[\u0400-\u04FF]")
RUSSIAN_BY_DESIGN = ("docs/ru/",)
DOC_SUFFIXES = (".md",)
PY_ROOTS = ("apps", "packages", "workers", "adapters", "mcp", "integrations")
DATA_ROOTS = ("examples", "benchmarks/suites", "tests")
DATA_DIR_NAMES = {"tests", "fixtures", "testdata", "golden"}
TEXT_SUFFIXES = {
    ".py", ".json", ".jsonl", ".yaml", ".yml", ".md", ".txt", ".csv", ".sql", ".log", ".har", ".ts",
    ".tsx", ".js", ".mjs", ".html", ".toml", ".ini", ".env", ".patch", ".rs", ".xml",
}  # fmt: skip
BINARY_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".pdf", ".mp4", ".webm", ".zip", ".gz", ".bcz", ".tar"}
#: An address, not URL userinfo (``user:pw@host``) and not an SSH remote (``git@host:repo``).
EMAIL = re.compile(r"(?<![\w.+:/-])[A-Za-z0-9._%+-]+@((?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,24})\b(?!\.?[\w(:])")
#: Suffixes that make an ``x@y.z`` match a file name or a dotted code path rather than an address.
NOT_A_TLD = {"txt", "py", "json", "md", "yaml", "yml", "log", "js", "ts", "req", "lock", "toml", "har", "csv"}
RESERVED_EMAIL = re.compile(
    r"(^|\.)(example\.(com|org|net)|example|test|invalid|localhost|local|bugclone\.test|bugclone\.invalid)$", re.I
)
SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |ENCRYPTED )?PRIVATE KEY-----")),
    ("AWS access key id", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("GitHub token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36}\b|\bgithub_pat_[A-Za-z0-9_]{60,}\b")),
    ("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b")),
    ("OpenAI/Anthropic-style key", re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{32,}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("JWT", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    ("connection string with password", re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s:/@]+:[^\s@/]{3,}@[^\s/]+", re.I)),
)
#: The proprietary organisation named by Master NFR-29, in Latin and Cyrillic spelling (escaped).
PROPRIETARY = re.compile(r"\bRM[\s-]?Group\b|\u0420\u041c\s?\u0413\u0440\u0443\u043f\u043f", re.I)
AGENTS_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("forbids silent requirement changes", ("never change requirements silently",)),
    ("forbids fabricated tests, results and evidence", ("never fabricate tests",)),
    ("requires reading spec, constitution, plan and tasks", ("constitution", "plan.md", "tasks.md", "spec.md")),
    ("requires staying in scope / change control", ("change-control", "scope")),
    ("forbids model-assigned verdicts", ("never assign a verdict from model output",)),
    ("forbids simulated success / unauthorised actions", ("never simulate success", "never weaken security")),
)
BEHAVIOUR_TYPES = ("feat", "fix", "perf", "refactor")
TEST_PATH = re.compile(
    r"(^|/)(tests?|__tests__|integration|golden)/|(^|/)test_[^/]+\.py$|\.(test|spec)\.[a-z]+$|_test\.py$"
)
SOURCE_PATH = re.compile(r"(^|/)(src|crates)/.+\.(py|rs|ts|tsx|js|mjs)$")


def _rel(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


def _tracked(root: Path) -> list[str]:
    git = shutil.which("git")
    if git is None:
        return []
    proc = subprocess.run([git, "ls-files"], cwd=root, capture_output=True, text=True, check=False)
    return proc.stdout.splitlines() if proc.returncode == 0 else []


def _redact(kind: str, length: int) -> str:
    """Describe a credential-shaped match by its kind and length only; the matched text is never kept."""
    return f"<{kind}, {length} chars>"


# ----------------------------------------------------------------------------- language (NFR-28)
def scan_language(root: Path, files: list[str]) -> dict[str, Any]:
    docs = [f for f in files if f.endswith(DOC_SUFFIXES) and not f.startswith(RUSSIAN_BY_DESIGN)]
    cyrillic_docs: list[dict[str, Any]] = []
    for rel in docs:
        if "/node_modules/" in rel:
            continue
        lines = (root / rel).read_text(encoding="utf-8", errors="replace").splitlines()
        hits = [i + 1 for i, line in enumerate(lines) if CYRILLIC.search(line)]
        if hits:
            cyrillic_docs.append({"file": rel, "lines": hits[:10], "count": len(hits)})
    py_files = [f for f in files if f.endswith(".py") and f.split("/", 1)[0] in PY_ROOTS and "/tests/" not in f]
    cyrillic_strings: list[dict[str, Any]] = []
    for rel in py_files:
        try:
            tree = ast.parse((root / rel).read_text(encoding="utf-8"), filename=rel)
        except (SyntaxError, UnicodeDecodeError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and CYRILLIC.search(node.value):
                cyrillic_strings.append({"file": rel, "line": node.lineno})
    catalogs: dict[str, int] = {}
    for locale in ("en", "ru"):
        path = root / "apps/web/src/i18n/messages" / f"{locale}.ts"
        if path.is_file():
            catalogs[locale] = len(re.findall(r'^\s*"[^"]+":', path.read_text(encoding="utf-8"), re.M))
    return {
        "root_readme": (root / "README.md").is_file(),
        "english_docs_scanned": len(docs),
        "docs_with_cyrillic": cyrillic_docs,
        "python_sources_scanned": len(py_files),
        "python_strings_with_cyrillic": cyrillic_strings,
        "web_catalog_keys": catalogs,
        "russian_docs": sorted(f for f in files if f.startswith("docs/ru/")),
    }


# ----------------------------------------------------------------------------- demo data (NFR-29)
def _data_file(rel: str) -> bool:
    parts = rel.split("/")
    return rel.startswith(tuple(r + "/" for r in DATA_ROOTS)) or any(p in DATA_DIR_NAMES for p in parts[:-1])


def scan_demo_data(root: Path, files: list[str]) -> dict[str, Any]:
    scanned = 0
    emails: Counter[str] = Counter()
    foreign_emails: list[dict[str, Any]] = []
    credential_hits: list[dict[str, Any]] = []
    proprietary: list[dict[str, Any]] = []
    binaries: list[str] = []
    for rel in files:
        if not _data_file(rel) or "/node_modules/" in rel:
            continue
        path = root / rel
        suffix = path.suffix.lower()
        if suffix in BINARY_SUFFIXES:
            binaries.append(rel)
            continue
        if suffix not in TEXT_SUFFIXES and path.name not in ("Dockerfile", ".env.example"):
            continue
        scanned += 1
        text = path.read_text(encoding="utf-8", errors="replace")
        for number, line in enumerate(text.splitlines(), start=1):
            for match in EMAIL.finditer(line):
                domain = match.group(1).lower()
                if domain.rsplit(".", 1)[-1] in NOT_A_TLD:
                    continue
                emails[domain] += 1
                if not RESERVED_EMAIL.search(domain):
                    foreign_emails.append({"file": rel, "line": number, "domain": domain})
            for kind, pattern in SECRET_PATTERNS:
                for match in pattern.finditer(line):
                    redacted = _redact(kind, match.end() - match.start())
                    credential_hits.append({"file": rel, "line": number, "kind": kind, "value": redacted})
            if PROPRIETARY.search(line):
                proprietary.append({"file": rel, "line": number})
    return {
        "text_files_scanned": scanned,
        "email_domains": dict(sorted(emails.items())),
        "emails_outside_reserved_domains": foreign_emails,
        "credential_shaped_strings": credential_hits,
        "proprietary_mentions": proprietary,
        "binary_files_for_manual_review": binaries,
    }


# ----------------------------------------------------------------------------- workflow (SDD-*)
def _git_log(root: Path, since: str | None) -> list[dict[str, Any]]:
    git = shutil.which("git")
    if git is None:
        return []
    argv = [git, "log", "--no-merges", "--format=%x1e%H%x1f%s%x1f%aI", "--name-only"]
    if since:
        argv.append(f"{since}..HEAD")
    proc = subprocess.run(argv, cwd=root, capture_output=True, text=True, encoding="utf-8", check=False)
    commits = []
    for chunk in proc.stdout.split("\x1e"):
        if not chunk.strip():
            continue
        head, _, names = chunk.partition("\n")
        sha, subject, date = [*head.split("\x1f"), "", ""][:3]
        commits.append({"sha": sha, "subject": subject, "date": date, "files": [n for n in names.split("\n") if n]})
    return commits


def _commit_type(subject: str) -> str:
    match = re.match(r"^([a-z]+)(\([^)]*\))?!?:", subject)
    return match.group(1) if match else "non-conventional"


def scan_workflow(root: Path, files: list[str], since: str | None) -> dict[str, Any]:
    features = []
    for feature in speclib.feature_dirs(root):
        artifacts = sorted(p.name for p in feature.iterdir() if p.is_file())
        meta: dict[str, Any] = {}
        spec = feature / "spec.md"
        if spec.is_file():
            match = re.match(r"^---\n(.*?)\n---\n", spec.read_text(encoding="utf-8"), re.S)
            if match:
                meta = yaml.safe_load(match.group(1)) or {}
        plan = (feature / "plan.md").read_text(encoding="utf-8") if (feature / "plan.md").is_file() else ""
        spec_text = spec.read_text(encoding="utf-8") if spec.is_file() else ""
        features.append(
            {
                "feature": feature.name,
                "artifacts": artifacts,
                "status": meta.get("status"),
                "has_spec_plan_tasks": all((feature / n).is_file() for n in ("spec.md", "plan.md", "tasks.md")),
                "plan_has_checklist": bool(re.search(r"^## .*Checklist", plan, re.M)),
                "has_clarifications": bool(re.search(r"^## .*Clarif", spec_text, re.M)),
            }
        )
    internal = speclib.internal_dir(root)
    skipped: list[str] = []
    rules: list[dict[str, Any]] = []
    decision_ids: list[str] = []
    master_commits: list[dict[str, Any]] = []
    if internal is None:
        skipped = [
            f"{fact}: {speclib.INTERNAL_SKIP_REASON}"
            for fact in ("agent rules", "decision register", "commits that touched the Master")
        ]
    else:
        agents_file = internal / speclib.AGENT_RULES
        agents = agents_file.read_text(encoding="utf-8").lower() if agents_file.is_file() else ""
        rules = [{"rule": name, "present": all(n in agents for n in needles)} for name, needles in AGENTS_RULES]
        decisions = internal / speclib.DECISIONS
        decision_text = decisions.read_text(encoding="utf-8") if decisions.is_file() else ""
        decision_ids = sorted(set(re.findall(r"\b(DEC-\d{3}|GAP-\d{2})\b", decision_text)))
        if (internal / ".git").exists():
            master_commits = [
                {"sha": c["sha"][:12], "subject": c["subject"], "date": c["date"]}
                for c in _git_log(internal, None)
                if speclib.MASTER_SPEC.as_posix() in c["files"]
            ]
        else:
            skipped.append(f"commits that touched the Master: {internal} is not a git checkout")
    adrs = sorted(f for f in files if re.match(r"^docs/adr/\d{4}-.*\.md$", f))
    commits = _git_log(root, since)
    by_type = Counter(_commit_type(c["subject"]) for c in commits)
    behaviour = [c for c in commits if _commit_type(c["subject"]) in ("feat", "fix")]
    with_source = [c for c in behaviour if any(SOURCE_PATH.search(f) for f in c["files"])]
    with_tests = [c for c in with_source if any(TEST_PATH.search(f) for f in c["files"])]
    fixes = [c for c in with_source if _commit_type(c["subject"]) == "fix"]
    fixes_with_tests = [c for c in fixes if any(TEST_PATH.search(f) for f in c["files"])]
    manifest_path = root / speclib.REVISION_MANIFEST
    manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
    review_artifacts = sorted(
        f
        for f in files
        if re.search(r"(^|/)(convergence|review)[^/]*\.md$", f, re.I) and not f.startswith("docs/evidence/")
    )
    return {
        "features": features,
        "agents_rules": rules,
        "decision_ids": decision_ids,
        "adrs": adrs,
        "commits": len(commits),
        "commits_by_type": dict(by_type.most_common()),
        "behaviour_commits_touching_source": len(with_source),
        "behaviour_commits_with_tests": len(with_tests),
        "behaviour_commits_without_tests": [
            {"sha": c["sha"][:12], "subject": c["subject"]} for c in with_source if c not in with_tests
        ],
        "fix_commits_touching_source": len(fixes),
        "fix_commits_with_tests": len(fixes_with_tests),
        "master_commits": master_commits,
        "master_revision": {k: manifest.get(k) for k in ("revision", "approved", "commit")},
        "review_artifacts": review_artifacts,
        "skipped": skipped,
    }


def _summary_lines(report: dict[str, Any]) -> Iterable[str]:
    if "language" in report:
        lang = report["language"]
        yield (
            f"language: README.md {'present' if lang['root_readme'] else 'MISSING'}; "
            f"{len(lang['docs_with_cyrillic'])}/{lang['english_docs_scanned']} English docs with Cyrillic; "
            f"{len(lang['python_strings_with_cyrillic'])} Cyrillic string literals in "
            f"{lang['python_sources_scanned']} Python sources; web catalogs {lang['web_catalog_keys']}"
        )
    if "demo_data" in report:
        data = report["demo_data"]
        yield (
            f"demo-data: {data['text_files_scanned']} files; {len(data['emails_outside_reserved_domains'])} e-mails "
            f"outside reserved domains; {len(data['credential_shaped_strings'])} credential-shaped strings; "
            f"{len(data['proprietary_mentions'])} proprietary mentions; "
            f"{len(data['binary_files_for_manual_review'])} binary files for manual review"
        )
    if "workflow" in report:
        wf = report["workflow"]
        yield (
            f"workflow: {len(wf['features'])} features; {wf['commits']} commits; behaviour commits touching "
            f"source {wf['behaviour_commits_touching_source']} (with tests {wf['behaviour_commits_with_tests']}); "
            f"fix commits {wf['fix_commits_touching_source']} (with tests {wf['fix_commits_with_tests']}); "
            f"Master commits {len(wf['master_commits'])}"
        )
        for skipped in wf.get("skipped", []):
            yield f"SKIPPED: {skipped}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Automated review scans (facts for reviewers; not a gate).")
    parser.add_argument("--root", type=Path, default=speclib.repo_root())
    parser.add_argument("--only", default="language,demo-data,workflow")
    parser.add_argument("--since", default=None, help="limit the git history scan to REV..HEAD")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    root: Path = args.root.resolve()
    files = _tracked(root)
    if not files:
        print("error: cannot list tracked files (git missing or not a repository)", file=sys.stderr)
        return 2
    wanted = {w.strip() for w in args.only.split(",") if w.strip()}
    report: dict[str, Any] = {"schema_version": "bugclone.review-scan.v1", "tracked_files": len(files)}
    if "language" in wanted:
        report["language"] = scan_language(root, files)
    if "demo-data" in wanted:
        report["demo_data"] = scan_demo_data(root, files)
    if "workflow" in wanted:
        report["workflow"] = scan_workflow(root, files, args.since)
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        for line in _summary_lines(report):
            print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
