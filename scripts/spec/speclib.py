# SPDX-License-Identifier: Apache-2.0
"""Shared helpers for the BugClone Spec-Driven Development tooling (Master spec §20).

Pure Python (stdlib + PyYAML), cross-platform. Used by ``validate.py``, ``check_traceability.py``
and ``check_contract_drift.py``; importable from tests by adding ``scripts/spec`` to ``sys.path``.

Responsibilities:

* extract every stable requirement / acceptance ID from the Master specification, including the
  compact range notation used there (``FR-10`` en-dash ``17``, ``T-03/11`` en-dash ``15/18``);
* load YAML with duplicate-key detection (PyYAML silently keeps the last duplicate otherwise);
* describe the canonical repository map (implementation guide §2) used for code-path validation;
* parse feature specs (``specs/NNN-slug/{spec,plan,tasks}.md``) and their front matter.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

# ----------------------------------------------------------------------------- identifiers

#: Requirement / acceptance ID prefixes of the Master spec, in canonical display order.
KINDS: tuple[str, ...] = ("G", "FR", "NFR", "T", "TH", "FP", "FT", "BD", "DT", "SDD")

#: Human name of each prefix.
KIND_NAMES: dict[str, str] = {
    "G": "goal",
    "FR": "functional requirement",
    "NFR": "non-functional requirement",
    "T": "acceptance test group",
    "TH": "threat",
    "FP": "extended functional requirement",
    "FT": "extended acceptance test group",
    "BD": "discovery requirement",
    "DT": "discovery acceptance test group",
    "SDD": "SDD quality gate",
}

#: Prefixes whose IDs are themselves acceptance test groups (verified directly by tests).
ACCEPTANCE_KINDS: frozenset[str] = frozenset({"T", "FT", "DT"})

_ALT = "SDD|NFR|FR|FP|FT|BD|DT|TH|G|T"
ID_RE = re.compile(rf"^(?:{_ALT})-\d{{2}}$")
_DASHES = "/\u2013\u2014"  # list separator, en dash and em dash (ranges)
_REF_RE = re.compile(rf"(?<![A-Za-z0-9_\-])({_ALT})-(\d{{2}})((?:\s*[{_DASHES}]\s*\d{{2}}(?!\d))*)")
_TAIL_RE = re.compile(rf"([{_DASHES}])\s*(\d{{2}})")
_SECTION_RE = re.compile(r"^(#{2,4})\s+(\d+(?:\.\d+)*)\.?\s+(.*)$")
_STAGE_RE = re.compile(r"^#{3,4}\s+Этап\s+(\d+)\.")
_TABLE_DEF_RE = re.compile(rf"^\|\s*((?:{_ALT})-\d{{2}})\s*\|(.*)$")
_BULLET_DEF_RE = re.compile(rf"^-\s+((?:{_ALT})-\d{{2}}):\s*(.*)$")

#: First header cell of the Master spec tables that *define* IDs (the §16.3 traceability matrix,
#: whose header starts with "Requirements", only references them).
DEFINITION_TABLE_HEADERS: frozenset[str] = frozenset({"ID", "TH-ID", "Test ID"})

#: Allowed implementation states (Master §20.5) plus ``stale`` for changed requirements.
STATUSES: tuple[str, ...] = (
    "planned",
    "specified",
    "ready",
    "in_progress",
    "implemented",
    "verified",
    "accepted",
    "blocked",
    "stale",
)

#: Allowed verification methods for requirements.
VERIFICATION_METHODS: tuple[str, ...] = (
    "test",
    "benchmark",
    "measurement",
    "drill",
    "review",
    "inspection",
    "demo",
)

#: Release scopes: ``core`` = stages 0-17 (§1-18), ``full`` = stages 18-29 (§19-21).
SCOPES: tuple[str, ...] = ("core", "full")

#: Fields of a recorded evidence item (``requirements.yaml`` ``evidence`` lists, SDD-11).
EVIDENCE_FIELDS: frozenset[str] = frozenset({"kind", "ref", "sha256", "recorded", "result", "by", "accepted", "note"})
#: Outcome of the run, measurement or review the evidence documents.
EVIDENCE_RESULTS: tuple[str, ...] = ("pass", "fail", "partial", "blocked")
#: Prefix of ``by`` for evidence produced by an automated agent; such evidence is never accepted.
AUTOMATED_BY = "automated agent"


def is_repo_ref(ref: str) -> bool:
    """True for a repository-relative file reference (not a URL, digest or absolute path)."""
    return "://" not in ref and not ref.startswith(("sha256:", "/")) and ":" not in ref.split("/", 1)[0]


def evidence_accepted(item: dict[str, Any]) -> bool:
    """Evidence counts for a release only when it passed and a maintainer accepted it."""
    by = str(item.get("by") or "")
    return item.get("result") == "pass" and item.get("accepted") is True and not by.startswith(AUTOMATED_BY)


def id_kind(req_id: str) -> str:
    """Return the prefix of ``req_id`` (``"FR"`` for ``"FR-01"``)."""
    return req_id.rsplit("-", 1)[0]


def id_sort_key(req_id: str) -> tuple[int, int]:
    kind, num = req_id.rsplit("-", 1)
    return (KINDS.index(kind) if kind in KINDS else len(KINDS), int(num))


def sort_ids(ids: Iterable[str]) -> list[str]:
    return sorted(set(ids), key=id_sort_key)


def expand_reference(prefix: str, first: str, tail: str) -> list[str]:
    """Expand ``FR-01/02/07`` and ``T-03/11<en dash>15/18`` style notations into explicit IDs."""
    numbers = [int(first)]
    for sep, num_text in _TAIL_RE.findall(tail):
        num = int(num_text)
        if sep == "/":
            numbers.append(num)
        else:  # en dash / em dash = inclusive range from the previous number
            start = numbers[-1]
            if num < start:
                raise ValueError(f"descending range {prefix}-{start:02d}..{num:02d}")
            numbers.extend(range(start + 1, num + 1))
    return [f"{prefix}-{n:02d}" for n in numbers]


def find_ids(text: str) -> list[str]:
    """All IDs referenced in ``text`` (ranges expanded), in order of appearance, duplicates kept."""
    out: list[str] = []
    for m in _REF_RE.finditer(text):
        out.extend(expand_reference(m.group(1), m.group(2), m.group(3)))
    return out


# ----------------------------------------------------------------------------- master spec


@dataclass(frozen=True)
class Definition:
    """An ID defined by a table row or bullet item of the Master spec."""

    req_id: str
    section: str
    line: int
    text: str


@dataclass
class MasterIndex:
    path: Path
    sha256: str
    definitions: dict[str, Definition] = field(default_factory=dict)
    duplicate_definitions: list[tuple[str, int]] = field(default_factory=list)
    references: dict[str, list[int]] = field(default_factory=dict)
    stage_refs: dict[str, set[int]] = field(default_factory=dict)

    @property
    def all_ids(self) -> set[str]:
        return set(self.definitions) | set(self.references)

    @property
    def undefined_references(self) -> list[str]:
        return sort_ids(set(self.references) - set(self.definitions))


def normalized_bytes(path: Path) -> bytes:
    """File bytes with CRLF normalized to LF so the digest is platform independent."""
    return path.read_bytes().replace(b"\r\n", b"\n")


def file_digest(path: Path) -> str:
    return hashlib.sha256(normalized_bytes(path)).hexdigest()


def parse_master(path: Path) -> MasterIndex:
    """Index every requirement/acceptance ID defined or referenced in the Master spec."""
    text = normalized_bytes(path).decode("utf-8")
    index = MasterIndex(path=path, sha256=hashlib.sha256(text.encode("utf-8")).hexdigest())
    section = "0"
    stage: int | None = None
    table_header: str | None = None  # first cell of the current table's header row
    for lineno, line in enumerate(text.split("\n"), start=1):
        if line.startswith("#"):
            heading = _SECTION_RE.match(line)
            if heading:
                section = heading.group(2)
            stage_heading = _STAGE_RE.match(line)
            stage = int(stage_heading.group(1)) if stage_heading else None
        if line.startswith("|"):
            if table_header is None:
                table_header = line.strip("|").split("|", 1)[0].strip()
        else:
            table_header = None
        definition = None
        if table_header in DEFINITION_TABLE_HEADERS:
            definition = _TABLE_DEF_RE.match(line)
        if definition is None:
            definition = _BULLET_DEF_RE.match(line)
        if definition:
            req_id = definition.group(1)
            if req_id in index.definitions:
                index.duplicate_definitions.append((req_id, lineno))
            else:
                body = definition.group(2).strip().strip("|").strip()
                index.definitions[req_id] = Definition(req_id, section, lineno, body)
            rest = line[definition.end(1) :]
        else:
            rest = line
        for req_id in find_ids(rest):
            index.references.setdefault(req_id, []).append(lineno)
            if stage is not None:
                index.stage_refs.setdefault(req_id, set()).add(stage)
    return index


# ----------------------------------------------------------------------------- YAML


class DuplicateKeyError(ValueError):
    """A YAML mapping contains the same key twice."""


class UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate mapping keys (unique IDs, SDD-08)."""


def _construct_unique_mapping(loader: UniqueKeyLoader, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
    loader.flatten_mapping(node)
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise DuplicateKeyError(f"duplicate key {key!r} at line {key_node.start_mark.line + 1}")
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_unique_mapping)


def load_yaml(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as fh:
        return yaml.load(fh, Loader=UniqueKeyLoader)  # noqa: S506 - UniqueKeyLoader extends SafeLoader


def load_yaml_text(text: str) -> Any:
    return yaml.load(text, Loader=UniqueKeyLoader)  # noqa: S506 - UniqueKeyLoader extends SafeLoader


# ----------------------------------------------------------------------------- repository layout


def repo_root() -> Path:
    """Repository root (this file lives in ``scripts/spec``)."""
    return Path(__file__).resolve().parents[2]


#: The internal specification set (the Master, the decision register, the Constitution, templates and the
#: agent rules) is not part of the public repository. It is a separate checkout whose layout keeps the
#: original relative paths; the tooling finds it through ``BUGCLONE_INTERNAL_DIR`` (absolute, or relative to
#: the repository root) and otherwise at ``<repo>/internal`` (git-ignored). When it is absent, the checks that
#: need its text report SKIPPED with the reason instead of passing.
INTERNAL_ENV = "BUGCLONE_INTERNAL_DIR"
INTERNAL_DIR = Path("internal")
INTERNAL_SKIP_REASON = (
    f"internal specification not available (clone it to <repo>/{INTERNAL_DIR.as_posix()} or set {INTERNAL_ENV})"
)

# Paths inside the internal directory.
MASTER_SPEC = Path("docs/specifications/technical-specification.md")
DECISIONS = Path("docs/specifications/decisions.md")
CONSTITUTION = Path(".specify/memory/constitution.md")
AGENT_RULES = Path("AGENTS.md")

# Public paths inside the repository.
REVISION_MANIFEST = Path("specs/revision-manifest.json")
DECISION_CONFIRMATIONS = Path("specs/decision-confirmations.json")
REQUIREMENTS_FILE = Path("specs/requirements.yaml")
TRACEABILITY_FILE = Path("specs/traceability.yaml")
SPECS_DIR = Path("specs")


def internal_dir(root: Path) -> Path | None:
    """The internal specification directory, or ``None`` when it is not available."""
    configured = os.environ.get(INTERNAL_ENV, "").strip()
    path = Path(configured) if configured else INTERNAL_DIR
    if not path.is_absolute():
        path = root / path
    return path if path.is_dir() else None


def internal_path(root: Path, rel: Path) -> Path | None:
    """``rel`` inside the internal directory, or ``None`` when the directory is not available."""
    base = internal_dir(root)
    return base / rel if base is not None else None


def load_decision_confirmations(root: Path) -> dict[str, Any] | None:
    """The public record of the maintainer's decision confirmations, or ``None`` when absent or invalid."""
    path = root / DECISION_CONFIRMATIONS
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("confirmations"), list):
        return None
    return data


def confirmed_decisions(data: dict[str, Any]) -> tuple[set[str], set[str]]:
    """Decision IDs and ADR numbers named by the confirmations of the record."""
    decisions: set[str] = set()
    adrs: set[str] = set()
    for item in data.get("confirmations") or []:
        if isinstance(item, dict):
            decisions.update(str(d) for d in item.get("decisions") or [])
            adrs.update(str(a) for a in item.get("adrs") or [])
    return decisions, adrs


def register_decisions(text: str) -> list[str]:
    """Decision IDs defined in the decision register (table rows starting with ``| DEC-NNN |``)."""
    return sorted(set(re.findall(r"^\| (DEC-\d+) \|", text.replace("\r\n", "\n"), re.M)))


def adr_numbers(root: Path) -> list[str]:
    """Numbers of the public ADRs (``docs/adr/NNNN-*.md``)."""
    return sorted(p.name[:4] for p in (root / "docs/adr").glob("[0-9][0-9][0-9][0-9]-*.md"))


#: Canonical repository map (implementation guide §2). Code paths in traceability must start
#: with one of these roots; the folder may not exist yet while a requirement is only planned.
REPO_MAP: tuple[str, ...] = (
    ".github",
    "adapters/apps",
    "adapters/datastores",
    "adapters/dependencies",
    "adapters/devices",
    "adapters/integrations",
    "adapters/llm",
    "apps/api",
    "apps/capture-extension",
    "apps/cli",
    "apps/web",
    "benchmarks/runner",
    "benchmarks/suites",
    "docs",
    "examples",
    "infrastructure",
    "mcp/server",
    "migrations",
    "packages/adapter-sdk",
    "packages/analysis",
    "packages/artifact-store",
    "packages/browser-runner",
    "packages/capsule",
    "packages/discovery",
    "packages/domain",
    "packages/engine-bridge",
    "packages/engine-rs",
    "packages/oracle",
    "packages/privacy",
    "packages/sdk-python",
    "packages/sdk-typescript",
    "schemas",
    "scripts/demo",
    "scripts/dev",
    "scripts/spec",
    "specs",
    "tests/contract",
    "tests/e2e",
    "tests/integration",
    "tests/reliability",
    "tests/security",
    "workers/media-worker",
    "workers/orchestrator",
    "workers/runner-launcher",
)


def in_repo_map(path: str) -> bool:
    norm = path.replace("\\", "/").rstrip("/")
    return any(norm == root or norm.startswith(root + "/") for root in REPO_MAP)


#: Directories never scanned for tests or documents.
EXCLUDED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "target",
        ".next",
        "dist",
        "build",
        ".claude",
        "__pycache__",
        ".mypy_cache",
        ".ruff_cache",
        ".pytest_cache",
        ".bugclone",
        ".turbo",
        "playwright-report",
        "test-results",
        "coverage",
        "htmlcov",
    }
)


def iter_files(root: Path, *, suffixes: tuple[str, ...], exclude_top: Iterable[str] = ()) -> Iterator[Path]:
    """Yield files under ``root`` with one of ``suffixes``, skipping excluded directories."""
    excluded_top = {e.strip("/") for e in exclude_top}
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            entries = sorted(current.iterdir(), key=lambda p: p.name)
        except (PermissionError, FileNotFoundError):
            continue
        for entry in entries:
            if entry.is_symlink():
                continue
            if entry.is_dir():
                rel = entry.relative_to(root).as_posix()
                if entry.name in EXCLUDED_DIRS or rel in excluded_top:
                    continue
                stack.append(entry)
            elif entry.name.endswith(suffixes):
                yield entry


# ----------------------------------------------------------------------------- feature specs

_FRONT_MATTER_RE = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)
FEATURE_DIR_RE = re.compile(r"^(\d{3})-([a-z0-9]+(?:-[a-z0-9]+)*)$")
_TASK_HEADING_RE = re.compile(r"^###\s+([A-Z][A-Z0-9]*-\d{2,3})\b\s*(.*)$")
_TASK_FIELD_RE = re.compile(r"^-\s+\*\*(Requirements|Depends on|Files|Verify|Status):\*\*\s*(.*)$")


def split_front_matter(text: str) -> tuple[dict[str, Any] | None, str]:
    text = text.replace("\r\n", "\n")
    match = _FRONT_MATTER_RE.match(text)
    if not match:
        return None, text
    data = load_yaml_text(match.group(1))
    return (data if isinstance(data, dict) else None), text[match.end() :]


def markdown_headings(body: str) -> list[str]:
    headings: list[str] = []
    in_code = False
    for line in body.split("\n"):
        if line.startswith("```"):
            in_code = not in_code
            continue
        if not in_code and line.startswith("#"):
            headings.append(line.lstrip("#").strip())
    return headings


@dataclass
class Task:
    task_id: str
    title: str
    line: int
    fields: dict[str, str] = field(default_factory=dict)


def parse_tasks(body: str) -> tuple[list[Task], list[str]]:
    """Parse ``### PREFIX-NN Title`` blocks with ``- **Field:** value`` lines."""
    tasks: list[Task] = []
    problems: list[str] = []
    current: Task | None = None
    for lineno, line in enumerate(body.split("\n"), start=1):
        heading = _TASK_HEADING_RE.match(line)
        if heading:
            current = Task(heading.group(1), heading.group(2).strip(), lineno)
            tasks.append(current)
            continue
        if line.startswith("#"):
            current = None
            continue
        if current is not None:
            fld = _TASK_FIELD_RE.match(line)
            if fld:
                if fld.group(1) in current.fields:
                    problems.append(f"{current.task_id}: duplicate field {fld.group(1)!r}")
                current.fields[fld.group(1)] = fld.group(2).strip()
    return tasks, problems


@dataclass
class FeatureSpec:
    feature_id: str
    path: Path
    spec_meta: dict[str, Any] | None
    spec_body: str
    plan_meta: dict[str, Any] | None
    plan_body: str
    tasks_meta: dict[str, Any] | None
    tasks_body: str
    missing_files: list[str]


def load_feature(path: Path) -> FeatureSpec:
    parts: dict[str, tuple[dict[str, Any] | None, str]] = {}
    missing: list[str] = []
    for name in ("spec.md", "plan.md", "tasks.md"):
        file = path / name
        if file.is_file():
            parts[name] = split_front_matter(file.read_text(encoding="utf-8"))
        else:
            missing.append(name)
            parts[name] = (None, "")
    return FeatureSpec(
        feature_id=path.name,
        path=path,
        spec_meta=parts["spec.md"][0],
        spec_body=parts["spec.md"][1],
        plan_meta=parts["plan.md"][0],
        plan_body=parts["plan.md"][1],
        tasks_meta=parts["tasks.md"][0],
        tasks_body=parts["tasks.md"][1],
        missing_files=missing,
    )


def configure_stdout() -> None:
    """Make console output UTF-8 safe on Windows code pages (cp1252) without crashing."""
    import sys

    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


def load_requirements(root: Path) -> dict[str, Any]:
    data = load_yaml(root / REQUIREMENTS_FILE)
    return data if isinstance(data, dict) else {}


def load_traceability(root: Path) -> dict[str, Any]:
    data = load_yaml(root / TRACEABILITY_FILE)
    return data if isinstance(data, dict) else {}


def feature_dirs(root: Path) -> list[Path]:
    specs = root / SPECS_DIR
    if not specs.is_dir():
        return []
    return sorted(p for p in specs.iterdir() if p.is_dir() and FEATURE_DIR_RE.match(p.name))
