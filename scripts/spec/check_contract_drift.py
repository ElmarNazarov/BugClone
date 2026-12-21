# SPDX-License-Identifier: Apache-2.0
"""Contract drift check (Master §20.6 ``spec-contract-check``, SDD-04, NFR-21).

1. Regenerates every JSON Schema from ``bugclone_domain`` in check mode (the equivalent of
   ``bugclone-export-schemas --out schemas --check``; invoked as ``python -m
   bugclone_domain.schemas`` so it does not depend on console-script launchers) and fails on drift.
2. Reports *orphan* schema files under ``schemas/`` that no domain model produces any more
   (silent narrowing of the public contract).
3. Validates example documents (``examples/**/oracle.yaml`` and friends, the benchmark oracles and
   invariant lists under ``benchmarks/suites``) with
   the domain model **and** with the exported JSON Schema of the normalised document, so example
   files, typed DTOs and published schemas cannot disagree.

Usage::

    uv run python scripts/spec/check_contract_drift.py [--json] [--skip-export]
"""

from __future__ import annotations

import argparse
import fnmatch
import importlib
import json
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import speclib


@dataclass(frozen=True)
class ExampleKind:
    patterns: tuple[str, ...]
    schema_file: str
    model: str  # "module:Class" inside bugclone_domain
    #: The document may also be a YAML/JSON list of such objects (benchmark invariant files).
    many: bool = False


EXAMPLE_KINDS: tuple[ExampleKind, ...] = (
    ExampleKind(
        (
            "examples/**/oracle.yaml",
            "examples/**/oracle.yml",
            "examples/**/oracle.json",
            "benchmarks/suites/*/oracles/*.yaml",
        ),
        "oracle.v1.json",
        "bugclone_domain.models.oracle:OracleSpec",
    ),
    ExampleKind(
        ("examples/**/discovery.yaml", "examples/**/discovery-spec.yaml"),
        "discovery-spec.v1.json",
        "bugclone_domain.models.discovery:DiscoverySpec",
    ),
    ExampleKind(
        ("examples/**/invariants/*.yaml", "examples/**/invariants/*.yml", "benchmarks/suites/*/invariants/*.yaml"),
        "invariant.v1.json",
        "bugclone_domain.models.discovery:InvariantSpec",
        many=True,
    ),
    ExampleKind(
        ("examples/**/case.json", "examples/**/case.yaml"), "case.v1.json", "bugclone_domain.models.case:CaseSpec"
    ),
    ExampleKind(
        ("examples/**/app-spec.yaml", "examples/**/app-spec.json"),
        "app-spec.v1.json",
        "bugclone_domain.models.app:AppSpec",
    ),
    ExampleKind(
        ("examples/sample-capsules/**/manifest.json",),
        "capsule.v1.json",
        "bugclone_domain.models.capsule:CapsuleManifest",
    ),
    ExampleKind(
        ("examples/**/*.bugclone-evidence.json", "examples/**/evidence-bundle.json"),
        "evidence-bundle.v1.json",
        "bugclone_domain.models.evidence:EvidenceBundle",
    ),
)

EXCLUDED_PARTS = {"node_modules", ".venv", "target", ".next", "dist", "build"}
#: Directories holding example documents (the Master's ``benchmarks/cases`` layout is realised as
#: ``benchmarks/suites``; see DEC-014 in docs/specifications/decisions.md).
EXAMPLE_ROOTS = ("examples", "benchmarks/suites")


def _matches(rel: str, pattern: str) -> bool:
    """Glob match where ``**/`` may also match zero directories."""
    if fnmatch.fnmatchcase(rel, pattern):
        return True
    return "**/" in pattern and fnmatch.fnmatchcase(rel, pattern.replace("**/", "", 1))


def find_examples(root: Path) -> list[tuple[Path, ExampleKind]]:
    found: list[tuple[Path, ExampleKind]] = []
    for top in EXAMPLE_ROOTS:
        base = root / top
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file() or EXCLUDED_PARTS.intersection(path.relative_to(root).parts):
                continue
            rel = path.relative_to(root).as_posix()
            for kind in EXAMPLE_KINDS:
                if any(_matches(rel, pattern) for pattern in kind.patterns):
                    found.append((path, kind))
                    break
    return found


def _load_document(path: Path) -> Any:
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".json":
        return json.loads(text)
    return speclib.load_yaml_text(text)


def _load_model(spec: str) -> Any | None:
    module_name, _, attr = spec.partition(":")
    try:
        module = importlib.import_module(module_name)
    except ImportError:
        return None
    return getattr(module, attr, None)


def _format_pydantic_errors(exc: Exception) -> str:
    errors = getattr(exc, "errors", None)
    if callable(errors):
        parts = []
        for err in errors()[:5]:
            loc = ".".join(str(p) for p in err.get("loc", ()))
            parts.append(f"{loc or '<root>'}: {err.get('msg')}")
        return "; ".join(parts)
    return str(exc)


def validate_examples(root: Path) -> tuple[list[dict[str, Any]], list[str]]:
    import jsonschema

    results: list[dict[str, Any]] = []
    notes: list[str] = []
    domain_available = _load_model("bugclone_domain.models.case:CaseSpec") is not None
    if not domain_available:
        notes.append(
            "bugclone_domain is not importable: examples validated against JSON Schema only "
            "(run `uv sync --all-packages`)"
        )
    for path, kind in find_examples(root):
        rel = path.relative_to(root).as_posix()
        entry: dict[str, Any] = {"file": rel, "schema": kind.schema_file, "ok": True, "errors": []}
        results.append(entry)
        schema_path = root / "schemas" / kind.schema_file
        try:
            document = _load_document(path)
        except Exception as exc:  # any parse error is reported per file
            entry["ok"] = False
            entry["errors"].append(f"cannot parse: {type(exc).__name__}: {exc}")
            continue
        items = document if kind.many and isinstance(document, list) else [document]
        model = _load_model(kind.model)
        if not schema_path.is_file():
            entry["ok"] = False
            entry["errors"].append(f"schema {kind.schema_file} missing under schemas/")
            continue
        validator = jsonschema.Draft202012Validator(json.loads(schema_path.read_text(encoding="utf-8")))
        for index, item in enumerate(items):
            where = f"[{index}] " if len(items) > 1 or item is not document else ""
            normalized = item
            if model is not None:
                try:
                    normalized = model.model_validate(item).model_dump(mode="json", by_alias=True)
                except Exception as exc:  # pydantic.ValidationError (pydantic not imported here)
                    entry["ok"] = False
                    entry["errors"].append(f"{where}domain model {kind.model}: {_format_pydantic_errors(exc)}")
                    continue
            problems = sorted(validator.iter_errors(normalized), key=lambda e: list(e.path))
            for problem in problems[:5]:
                location = "/".join(str(p) for p in problem.path) or "<root>"
                entry["ok"] = False
                entry["errors"].append(f"{where}JSON Schema {kind.schema_file} at {location}: {problem.message}")
    return results, notes


def run_export_check(root: Path) -> tuple[bool, str]:
    cmd = [sys.executable, "-m", "bugclone_domain.schemas", "--out", "schemas", "--check"]
    try:
        proc = subprocess.run(cmd, cwd=root, capture_output=True, text=True, timeout=300, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"cannot run schema export: {exc}"
    output = (proc.stdout + proc.stderr).strip()
    if proc.returncode != 0 and "No module named" in output:
        return False, "bugclone_domain is not installed; run `uv sync --all-packages`"
    return proc.returncode == 0, output


def orphan_schemas(root: Path) -> tuple[list[str], str | None]:
    try:
        exporter = importlib.import_module("bugclone_domain.schemas")
    except ImportError:
        return [], "bugclone_domain not importable: orphan schema check skipped"
    produced = set(exporter.SCHEMAS) | set(exporter.api_schemas())
    schema_dir = root / "schemas"
    present = (
        {p.relative_to(schema_dir).as_posix() for p in schema_dir.rglob("*.json")} if schema_dir.is_dir() else set()
    )
    return sorted(present - produced), None


def build_report(root: Path, *, skip_export: bool) -> dict[str, Any]:
    errors: list[str] = []
    notes: list[str] = []
    export_ok, export_output = (True, "skipped") if skip_export else run_export_check(root)
    if not export_ok:
        errors.append("schema drift: " + (export_output or "exporter reported differences"))
    orphans, note = orphan_schemas(root)
    if note:
        notes.append(note)
    for orphan in orphans:
        errors.append(f"orphan schema schemas/{orphan}: no domain model produces it (silent contract narrowing)")
    examples, example_notes = validate_examples(root)
    notes.extend(example_notes)
    for entry in examples:
        for problem in entry["errors"]:
            errors.append(f"{entry['file']}: {problem}")
    if not examples:
        notes.append("no example documents found (examples/**/oracle.yaml, sample capsules, ...)")
    return {
        "ok": not errors,
        "schema_export": {"ok": export_ok, "output": export_output},
        "orphan_schemas": orphans,
        "examples": examples,
        "errors": errors,
        "notes": notes,
    }


def render(report: dict[str, Any]) -> str:
    lines = ["BugClone contract drift check"]
    lines.append(f"  schema export --check: {'ok' if report['schema_export']['ok'] else 'DRIFT'}")
    lines.append(f"  example documents validated: {len(report['examples'])}")
    for entry in report["examples"]:
        lines.append(f"    {'ok  ' if entry['ok'] else 'FAIL'} {entry['file']} ({entry['schema']})")
    for note in report["notes"]:
        lines.append(f"NOTE: {note}")
    for error in report["errors"]:
        lines.append(f"ERROR: {error}")
    lines.append("OK" if report["ok"] else f"FAILED with {len(report['errors'])} error(s)")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    speclib.configure_stdout()
    parser = argparse.ArgumentParser(description="Check JSON schema drift and validate example documents.")
    parser.add_argument("--root", type=Path, default=speclib.repo_root(), help="repository root")
    parser.add_argument("--json", action="store_true", help="print a JSON report")
    parser.add_argument("--skip-export", action="store_true", help="only validate example documents")
    args = parser.parse_args(argv)
    report = build_report(args.root.resolve(), skip_export=args.skip_export)
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(render(report))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
