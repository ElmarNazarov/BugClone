# SPDX-License-Identifier: Apache-2.0
"""Loading and cross-validation of committed suite files.

YAML is parsed with a safe loader that rejects aliases (alias-expansion bombs). Model validation
checks the structure and the label/ground-truth consistency; :func:`check_suite` additionally
resolves every referenced file (oracles, evidence, invariants, patches) and compiles every oracle
with the oracle package's safety checks.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from bugclone_bench.paths import examples_dir, resolve_repo_path, resolve_within, suites_dir
from bugclone_bench.suite import (
    BenchCase,
    DiscoveryScenario,
    DiscoverySuite,
    Label,
    ReproductionSuite,
    Suite,
)
from bugclone_domain.models.discovery import InvariantSpec
from bugclone_domain.models.oracle import OracleSpec

MAX_SUITE_BYTES = 4 * 1024 * 1024


class SuiteLoadError(ValueError):
    """A suite file is missing, malformed or inconsistent. The message names the file and the field."""


class _NoAliasLoader(yaml.SafeLoader):
    """Safe YAML loader that refuses aliases."""

    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(yaml.events.AliasEvent):
            event = self.peek_event()
            raise yaml.composer.ComposerError(None, None, "YAML aliases are not allowed", event.start_mark)
        return super().compose_node(parent, index)


def load_yaml(path: Path) -> Any:
    size = path.stat().st_size
    if size > MAX_SUITE_BYTES:
        raise SuiteLoadError(f"{path.name}: file exceeds {MAX_SUITE_BYTES} bytes")
    text = path.read_text(encoding="utf-8")
    try:
        return yaml.load(text, Loader=_NoAliasLoader)  # noqa: S506 - SafeLoader subclass without aliases
    except yaml.YAMLError as exc:
        raise SuiteLoadError(f"{path.name}: invalid YAML ({exc.__class__.__name__})") from exc


@dataclass(frozen=True)
class LoadedSuite:
    path: Path
    suite: Suite

    @property
    def directory(self) -> Path:
        return self.path.parent

    @property
    def suite_id(self) -> str:
        return self.suite.suite_id


def _validation_summary(exc: ValidationError) -> str:
    parts = []
    for err in exc.errors()[:8]:
        loc = ".".join(str(p) for p in err.get("loc", ()))
        parts.append(f"{loc}: {err.get('msg', 'invalid')}")
    more = "" if exc.error_count() <= 8 else f" (+{exc.error_count() - 8} more)"
    return "; ".join(parts) + more


def parse_suite(data: Any, *, source: str = "<memory>") -> Suite:
    if not isinstance(data, dict):
        raise SuiteLoadError(f"{source}: a suite file is a mapping")
    kind = data.get("kind")
    model: type[ReproductionSuite] | type[DiscoverySuite]
    if kind == "reproduction":
        model = ReproductionSuite
    elif kind == "discovery":
        model = DiscoverySuite
    else:
        raise SuiteLoadError(f"{source}: kind must be 'reproduction' or 'discovery'")
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise SuiteLoadError(f"{source}: {_validation_summary(exc)}") from exc


def load_suite(path: Path) -> LoadedSuite:
    if not path.is_file():
        raise SuiteLoadError(f"suite file not found: {path.name}")
    return LoadedSuite(path=path.resolve(), suite=parse_suite(load_yaml(path), source=path.name))


def suite_files(root: Path | None = None) -> list[Path]:
    base = root or suites_dir()
    return sorted(base.glob("*/suite.yaml"))


def load_all_suites(root: Path | None = None) -> list[LoadedSuite]:
    return [load_suite(p) for p in suite_files(root)]


def find_suite(name: str, root: Path | None = None) -> LoadedSuite:
    """By suite id, by suite directory name, or by path to a suite file."""
    candidate = Path(name)
    if candidate.suffix in {".yaml", ".yml"} and candidate.is_file():
        return load_suite(candidate)
    for path in suite_files(root):
        loaded = load_suite(path)
        if name in {loaded.suite_id, path.parent.name}:
            return loaded
    raise SuiteLoadError(f"unknown suite {name!r}")


# ------------------------------------------------------------------------------ references
def load_oracle(relative: str) -> OracleSpec:
    path = resolve_repo_path(relative)
    if not path.is_file():
        raise SuiteLoadError(f"oracle file not found: {relative}")
    try:
        return OracleSpec.model_validate(load_yaml(path))
    except ValidationError as exc:
        raise SuiteLoadError(f"{relative}: {_validation_summary(exc)}") from exc


def bind_oracle(spec: OracleSpec, bind: dict[str, Any]) -> OracleSpec:
    """Bind case values into the oracle: ``variables`` and SQL ``params`` that already declare the
    key are replaced; unknown keys are an error (no silent no-op)."""
    if not bind:
        return spec
    data = spec.model_dump(mode="json", exclude_none=False)
    used: set[str] = set()
    variables = data.get("variables") or {}
    for key, value in bind.items():
        if key in variables:
            variables[key] = value
            used.add(key)
    for observation in (data.get("sql_observations") or {}).values():
        params = observation.get("params") or {}
        for key, value in bind.items():
            if key in params:
                params[key] = value
                used.add(key)
    unknown = sorted(set(bind) - used)
    if unknown:
        raise SuiteLoadError(f"oracle {spec.oracle_id}: bound values {unknown} match no variable or SQL parameter")
    return OracleSpec.model_validate(data)


def load_invariant(ref: str, suite_dir: Path) -> InvariantSpec:
    """``<file>#<invariant_id>``; ``examples/...`` paths are repository-relative, others suite-relative."""
    if "#" not in ref:
        raise SuiteLoadError(f"invariant reference {ref!r} must be '<file>#<invariant_id>'")
    file_part, invariant_id = ref.split("#", 1)
    path = resolve_repo_path(file_part) if file_part.startswith("examples/") else resolve_within(suite_dir, file_part)
    if not path.is_file():
        raise SuiteLoadError(f"invariant file not found: {file_part}")
    data = load_yaml(path)
    items = data if isinstance(data, list) else [data]
    for item in items:
        if isinstance(item, dict) and item.get("invariant_id") == invariant_id:
            try:
                return InvariantSpec.model_validate(item)
            except ValidationError as exc:
                raise SuiteLoadError(f"{ref}: {_validation_summary(exc)}") from exc
    raise SuiteLoadError(f"invariant {invariant_id!r} not found in {file_part}")


@dataclass
class SuiteCheck:
    suite_id: str
    path: str
    cases: int = 0
    issues: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.issues


def _check_case(case: BenchCase, suite_dir: Path, issues: list[str]) -> None:
    from bugclone_oracle import compile_oracle  # lazy: only validation needs the oracle compiler

    app_dir = examples_dir() / case.app
    if not (app_dir / "bugclone.app.yaml").is_file():
        issues.append(f"{case.id}: demo app {case.app} not found")
    for evidence in case.report.evidence:
        try:
            if not resolve_within(suite_dir, evidence.path).is_file():
                issues.append(f"{case.id}: evidence file missing: {evidence.path}")
        except ValueError:
            issues.append(f"{case.id}: evidence path escapes the suite directory")
    if case.plan.oracle:
        try:
            oracle = bind_oracle(load_oracle(case.plan.oracle), dict(case.plan.bind))
            compile_oracle(oracle)
        except (SuiteLoadError, ValueError) as exc:
            issues.append(f"{case.id}: {exc}")
        except Exception as exc:  # compile errors are typed BugCloneErrors; report the class only
            issues.append(f"{case.id}: oracle does not compile ({exc.__class__.__name__}: {exc})")
    if case.label == Label.POSITIVE and case.truth.signature is None:
        issues.append(f"{case.id}: positive cases need a labelled failure signature")
    if case.flags.fix_verification and case.truth.fix_verdict is None:
        issues.append(f"{case.id}: fix verification needs an expected fix verdict")


def _check_scenario(scenario: DiscoveryScenario, suite: DiscoverySuite, suite_dir: Path, issues: list[str]) -> None:
    known_invariants: set[str] = set()
    for ref in scenario.invariants:
        try:
            known_invariants.add(load_invariant(ref, suite_dir).invariant_id)
        except (SuiteLoadError, ValueError) as exc:
            issues.append(f"{scenario.id}: {exc}")
    for defect_id in scenario.truth.planted_defects:
        defect = suite.defect(defect_id)
        if not set(defect.invariant_ids) & known_invariants:
            issues.append(f"{scenario.id}: none of the invariants of planted defect {defect_id} is enabled")


def check_suite(loaded: LoadedSuite) -> SuiteCheck:
    suite = loaded.suite
    result = SuiteCheck(suite_id=suite.suite_id, path=loaded.path.name)
    if isinstance(suite, ReproductionSuite):
        cases = suite.expand()
        result.cases = len(cases)
        for case in cases:
            _check_case(case, loaded.directory, result.issues)
    else:
        scenarios = suite.expand()
        result.cases = len(scenarios)
        for defect in suite.defects:
            if defect.fixed_by:
                try:
                    if not resolve_repo_path(defect.fixed_by).is_file():
                        result.issues.append(f"defect {defect.id}: patch not found: {defect.fixed_by}")
                except ValueError:
                    result.issues.append(f"defect {defect.id}: patch path escapes the repository")
        for scenario in scenarios:
            _check_scenario(scenario, suite, loaded.directory, result.issues)
    return result
