# SPDX-License-Identifier: Apache-2.0
"""Check the documentation set: required documents, relative links, anchors and file encoding.

Usage: ``uv run python scripts/dev/docs_check.py [--root PATH] [--json] [--strict]``

Checks every Markdown file of the repository (excluding dependencies, build outputs and worktrees):

* required documents exist (Master §17, §20; repository conventions);
* relative links (``[text](path)``, ``[text](path#anchor)``, reference definitions and HTML
  ``href``/``src`` attributes) resolve to an existing file or directory inside the repository;
* ``#anchor`` fragments that point to Markdown files match a heading (GitHub slug rules);
* files are UTF-8 without BOM and use LF line endings.

External links (``http(s):``, ``mailto:``) are not fetched. A missing root ``README.md`` (owned by the
integrator) is a warning; ``--strict`` turns warnings into errors. The internal specification checkout
(``<repo>/internal`` or ``BUGCLONE_INTERNAL_DIR`` inside the repository) is not part of the public
documentation and is not checked.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote

import devlib

REQUIRED_DOCS: tuple[str, ...] = (
    "docs/index.md",
    "docs/getting-started.md",
    "docs/concepts.md",
    "docs/cli.md",
    "docs/api.md",
    "docs/security-model.md",
    "docs/operator-guide.md",
    "docs/capsule-format.md",
    "docs/discovery.md",
    "docs/benchmark.md",
    "docs/troubleshooting.md",
    "docs/ru/quickstart.md",
    "docs/adr/README.md",
    "docs/architecture/implementation-guide.md",
    "CONTRIBUTING.md",
    "SECURITY.md",
    "CODE_OF_CONDUCT.md",
    "CHANGELOG.md",
    "LICENSE",
    "docs/known-limitations.md",
    ".github/ISSUE_TEMPLATE/bug_report.yml",
)
INTEGRATOR_DOCS: tuple[str, ...] = ("README.md",)
INTERNAL_ENV = "BUGCLONE_INTERNAL_DIR"
EXCLUDED_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "node_modules",
        "target",
        ".next",
        "dist",
        "build",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        ".claude",
        ".bugclone",
        "__pycache__",
        "test-results",
        "playwright-report",
    }
)

_FENCE_RE = re.compile(r"^\s{0,3}(```|~~~)")
_INLINE_CODE_RE = re.compile(r"`+[^`\n]*`+")
_LINK_RE = re.compile(r"!?\[(?:[^\[\]]|\[[^\]]*\])*\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
_REF_DEF_RE = re.compile(r"^\s{0,3}\[[^\]]+\]:\s*<?(\S+?)>?(?:\s+.*)?$")
_HTML_ATTR_RE = re.compile(r"""(?:href|src)\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
_HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_HTML_ANCHOR_RE = re.compile(r"""<a\s+(?:name|id)\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


@dataclass
class DocsReport:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    files_checked: int = 0
    links_checked: int = 0


def internal_dirs(root: Path) -> tuple[Path, ...]:
    """Where an internal specification checkout may be (its files are not public documentation)."""
    dirs = [(root / "internal").resolve()]
    configured = os.environ.get(INTERNAL_ENV, "").strip()
    if configured:
        path = Path(configured)
        dirs.append((path if path.is_absolute() else root / path).resolve())
    return tuple(dirs)


def iter_markdown(root: Path) -> list[Path]:
    files: list[Path] = []
    internal = internal_dirs(root)
    for path in sorted(root.rglob("*.md")):
        rel_parts = path.relative_to(root).parts
        if any(part in EXCLUDED_DIRS for part in rel_parts[:-1]):
            continue
        if any(path.resolve().is_relative_to(d) for d in internal):
            continue
        files.append(path)
    return files


def github_slug(text: str) -> str:
    """GitHub-compatible heading anchor: strip markup/punctuation, lower-case, spaces to hyphens."""
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)  # links -> their text
    text = re.sub(r"<[^>]+>", "", text)  # inline HTML
    text = text.strip().lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


def strip_code(lines: list[str]) -> list[str]:
    """Blank out fenced code blocks and inline code spans so their content is not parsed as links."""
    out: list[str] = []
    fence: str | None = None
    for line in lines:
        match = _FENCE_RE.match(line)
        if fence is not None:
            if match and match.group(1) == fence:
                fence = None
            out.append("")
            continue
        if match:
            fence = match.group(1)
            out.append("")
            continue
        out.append(_INLINE_CODE_RE.sub("", line))
    return out


def anchors_of(path: Path, cache: dict[Path, set[str]]) -> set[str]:
    if path in cache:
        return cache[path]
    anchors: set[str] = set()
    counts: dict[str, int] = {}
    text = path.read_text(encoding="utf-8", errors="replace")
    fence: str | None = None
    for line in text.splitlines():
        match = _FENCE_RE.match(line)
        if fence is not None:
            if match and match.group(1) == fence:
                fence = None
            continue
        if match:
            fence = match.group(1)
            continue
        for explicit in _HTML_ANCHOR_RE.findall(line):
            anchors.add(explicit)
        heading = _HEADING_RE.match(line)
        if heading:
            slug = github_slug(heading.group(2))
            n = counts.get(slug, 0)
            anchors.add(slug if n == 0 else f"{slug}-{n}")
            counts[slug] = n + 1
    cache[path] = anchors
    return anchors


def extract_targets(lines: list[str]) -> list[tuple[int, str]]:
    targets: list[tuple[int, str]] = []
    for lineno, line in enumerate(lines, start=1):
        for regex in (_LINK_RE, _HTML_ATTR_RE):
            for match in regex.finditer(line):
                targets.append((lineno, match.group(1)))
        ref = _REF_DEF_RE.match(line)
        if ref:
            targets.append((lineno, ref.group(1)))
    return targets


def check_file(root: Path, path: Path, report: DocsReport, anchor_cache: dict[Path, set[str]]) -> None:
    rel = path.relative_to(root).as_posix()
    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        report.errors.append(f"{rel}: UTF-8 BOM found (files must be UTF-8 without BOM)")
    if b"\r\n" in raw:
        report.errors.append(f"{rel}: CRLF line endings found (files must use LF)")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        report.errors.append(f"{rel}: not valid UTF-8 (byte {exc.start})")
        return
    lines = strip_code(text.splitlines())
    for lineno, target in extract_targets(lines):
        report.links_checked += 1
        if _SCHEME_RE.match(target) or target.startswith("//"):
            continue  # external link or URI scheme: not fetched
        target_path, _, fragment = target.partition("#")
        target_path = unquote(target_path.split("?", 1)[0])
        if not target_path:
            resolved = path
        elif target_path.startswith("/"):
            resolved = root / target_path.lstrip("/")
        else:
            resolved = (path.parent / target_path).resolve()
        try:
            resolved.relative_to(root)
        except ValueError:
            report.errors.append(f"{rel}:{lineno}: link escapes the repository: {target}")
            continue
        if not resolved.exists():
            report.errors.append(f"{rel}:{lineno}: broken link: {target}")
            continue
        if fragment and resolved.is_file() and resolved.suffix.lower() == ".md":
            if unquote(fragment).lower() not in {a.lower() for a in anchors_of(resolved, anchor_cache)}:
                report.errors.append(
                    f"{rel}:{lineno}: missing anchor #{fragment} in {resolved.relative_to(root).as_posix()}"
                )


def check(root: Path, *, strict: bool = False) -> DocsReport:
    report = DocsReport()
    for rel in REQUIRED_DOCS:
        if not (root / rel).is_file():
            report.errors.append(f"required document missing: {rel}")
    for rel in INTEGRATOR_DOCS:
        if not (root / rel).is_file():
            message = f"root document missing: {rel} (owned by the integrator)"
            (report.errors if strict else report.warnings).append(message)
    anchor_cache: dict[Path, set[str]] = {}
    for path in iter_markdown(root):
        report.files_checked += 1
        check_file(root, path, report, anchor_cache)
    if strict:
        report.errors.extend(report.warnings)
        report.warnings = []
    return report


def main(argv: list[str] | None = None) -> int:
    devlib.configure_stdout()
    parser = argparse.ArgumentParser(description="Check documentation links, anchors, encoding and required docs.")
    parser.add_argument("--root", type=Path, default=devlib.repo_root())
    parser.add_argument("--json", action="store_true", help="print a JSON report")
    parser.add_argument("--strict", action="store_true", help="treat warnings as errors")
    args = parser.parse_args(argv)
    report = check(args.root.resolve(), strict=args.strict)
    if args.json:
        print(json.dumps(report.__dict__, indent=2))
    else:
        print(f"docs check: {report.files_checked} Markdown file(s), {report.links_checked} link(s)")
        for warning in report.warnings:
            print(f"WARNING: {warning}")
        for error in report.errors:
            print(f"ERROR: {error}", file=sys.stderr)
        print("OK" if not report.errors else f"FAILED with {len(report.errors)} error(s)")
    return devlib.EXIT_OK if not report.errors else devlib.EXIT_FAILED


if __name__ == "__main__":
    raise SystemExit(main())
