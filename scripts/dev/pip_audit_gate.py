# SPDX-License-Identifier: Apache-2.0
"""Gate over a pip-audit JSON report with time-limited accepted advisories (Master NFR-26).

Usage::

    uv run python scripts/dev/pip_audit_gate.py --report build/pip-audit.json
        [--exceptions security/pip-audit-exceptions.toml] [--today YYYY-MM-DD]

pip-audit's own ``--ignore-vuln`` has no expiry and keeps ignoring an advisory after a fix ships, so
the security-audit workflow runs pip-audit without ignores, writes JSON and lets this gate decide.
An advisory passes only when an entry of the exceptions file

* names it (by id or alias) for that exact package and version,
* has not expired (``expires`` is the last day it is valid), and
* the advisory lists no fixed version — once a fix is published the finding fails again and the
  dependency must be upgraded.

Every other advisory fails. Entries that match no finding are reported as stale (a warning; remove
them). Exit status: 0 pass, 1 findings, 2 unreadable report or exceptions file.
"""

from __future__ import annotations

import argparse
import json
import sys
import tomllib
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

EXIT_OK, EXIT_FINDINGS, EXIT_ERROR = 0, 1, 2
DEFAULT_EXCEPTIONS = Path(__file__).resolve().parents[2] / "security" / "pip-audit-exceptions.toml"
REQUIRED = ("id", "package", "versions", "expires", "reason", "mitigation")


class GateError(ValueError):
    """The report or the exceptions file cannot be used."""


@dataclass
class GateResult:
    failures: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    accepted: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.failures


def _norm(name: str) -> str:
    return name.strip().lower().replace("_", "-").replace(".", "-")


def validate_entries(
    entries: list[dict[str, Any]], *, today: date | None = None, max_days: int | None = None
) -> list[dict[str, Any]]:
    """Check every entry is complete; with ``today`` and ``max_days``, also that it is short-lived."""
    for index, entry in enumerate(entries):
        for key in REQUIRED:
            value = entry.get(key)
            if not value or (isinstance(value, str) and not value.strip()):
                raise GateError(f"exception #{index + 1}: '{key}' is missing or empty")
        if not isinstance(entry["versions"], list) or not all(isinstance(v, str) for v in entry["versions"]):
            raise GateError(f"exception #{index + 1}: 'versions' must be a list of exact versions")
        try:
            expires = date.fromisoformat(str(entry["expires"]))
        except ValueError as exc:
            raise GateError(f"exception #{index + 1}: 'expires' is not an ISO date") from exc
        if today is not None and max_days is not None and (expires - today).days > max_days:
            raise GateError(f"exception #{index + 1}: expires more than {max_days} days ahead")
    return entries


def _ids(vuln: dict[str, Any]) -> set[str]:
    return {str(vuln.get("id", "")), *(str(a) for a in vuln.get("aliases") or [])} - {""}


def _matches(entry: dict[str, Any], package: str, version: str, ids: set[str]) -> bool:
    entry_ids = {str(entry["id"]), *(str(a) for a in entry.get("aliases") or [])}
    return _norm(str(entry["package"])) == package and version in entry["versions"] and bool(entry_ids & ids)


def evaluate(report: dict[str, Any], entries: list[dict[str, Any]], today: date) -> GateResult:
    validate_entries(entries)
    result = GateResult()
    used: set[int] = set()
    for dep in report.get("dependencies", []):
        package, version = _norm(str(dep.get("name", ""))), str(dep.get("version", ""))
        for vuln in dep.get("vulns") or []:
            ids = _ids(vuln)
            label = f"{package} {version} {vuln.get('id')}"
            match = next((i for i, e in enumerate(entries) if _matches(e, package, version, ids)), None)
            if match is None:
                result.failures.append(f"{label}: not accepted")
                continue
            used.add(match)
            entry = entries[match]
            fixes = [str(v) for v in vuln.get("fix_versions") or []]
            expires = date.fromisoformat(str(entry["expires"]))
            if today > expires:
                result.failures.append(f"{label}: acceptance expired on {expires.isoformat()}; review it")
            elif fixes:
                result.failures.append(f"{label}: fixed in {', '.join(fixes)}; upgrade instead of accepting")
            else:
                result.accepted.append(f"{label}: accepted until {expires.isoformat()} ({entry['mitigation']})")
    for index, entry in enumerate(entries):
        if index not in used:
            result.warnings.append(f"{entry['id']} ({entry['package']}): matches no finding; remove the entry")
    return result


def load_exceptions(path: Path) -> list[dict[str, Any]]:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise GateError(f"cannot read exceptions file {path}: {exc}") from exc
    entries = data.get("exception", [])
    if not isinstance(entries, list):
        raise GateError("'exception' must be an array of tables")
    return validate_entries(entries)


def load_report(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GateError(f"cannot read pip-audit report {path}: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("dependencies"), list):
        raise GateError("pip-audit report has no 'dependencies' list")
    return data


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--exceptions", type=Path, default=DEFAULT_EXCEPTIONS)
    parser.add_argument("--today", type=date.fromisoformat, default=None)
    args = parser.parse_args(argv)
    today = args.today or datetime.now(UTC).date()
    try:
        result = evaluate(load_report(args.report), load_exceptions(args.exceptions), today)
    except GateError as exc:
        print(f"::error::{exc}")
        return EXIT_ERROR
    for line in result.accepted:
        print(f"::warning::accepted advisory: {line}")
    for line in result.warnings:
        print(f"::warning::stale exception: {line}")
    for line in result.failures:
        print(f"::error::{line}")
    counts = (len(result.failures), len(result.accepted), len(result.warnings))
    print("pip-audit gate: {} failing, {} accepted, {} stale".format(*counts))
    return EXIT_OK if result.ok else EXIT_FINDINGS


if __name__ == "__main__":
    sys.exit(main())
