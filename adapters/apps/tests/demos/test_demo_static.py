# SPDX-License-Identifier: Apache-2.0
"""Static checks of the four fictional demo apps (no Docker): manifests, oracles, datasets, patches."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import TypeAdapter

from bugclone_adapter_sdk import is_pinned_image, load_app_manifest
from bugclone_domain.compile import compile_executable_plan
from bugclone_domain.models.dataset import DatasetSchema, Fixture, ScopedPredicate
from bugclone_domain.models.discovery import InvariantSpec
from bugclone_domain.models.oracle import OracleSpec

EXAMPLES = Path(__file__).resolve().parents[4] / "examples"
DEMOS = ["demo-api", "demo-data-only", "demo-order-system", "warehouse-crm"]
EXPECTED_TRIGGERS = {
    "demo-order-system": {"overshipment-trigger": [1042]},
    "demo-api": {"null-discount-trigger": [228]},  # line 2 of invoice 2077
    "demo-data-only": {"split-payment-trigger": [5123]},
    "warehouse-crm": {"allocation-overcommit-trigger": [3015], "pending-shipment-event-trigger": [30202]},
}
#: Domain rules (``forall``) shipped next to the triggers: every row of the reference data satisfies
#: them, and so must every negative control generated from it.
EXPECTED_RULES = {
    "demo-order-system": ["shipped-within-ordered-rule"],
    "demo-api": [],
    "demo-data-only": [],
    "warehouse-crm": ["allocation-consistency-rule"],
}


def is_witness(scoped: dict[str, Any]) -> bool:
    """A predicate that needs *some* row (a failure trigger), as opposed to a rule for every row."""
    return (scoped.get("quantifier", "exists") == "exists") != bool(scoped.get("negate", False))


def load_reference(demo: str) -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]], list[dict[str, Any]]]:
    ref = EXAMPLES / demo / "reference"
    schema = json.loads((ref / "dataset-schema.json").read_text(encoding="utf-8"))
    fixture = json.loads((ref / "fixture.json").read_text(encoding="utf-8"))
    triggers = json.loads((ref / "trigger.json").read_text(encoding="utf-8"))
    return schema, fixture["tables"], triggers


# ----------------------------------------------------------------------------- predicate evaluation
class Evaluator:
    """Reference evaluation of the predicate DSL subset used by the demo datasets (SQL NULL semantics)."""

    def __init__(self, schema: dict[str, Any], tables: dict[str, list[dict[str, Any]]]) -> None:
        self.tables = tables
        self.fks = {fk["name"]: (t["name"], fk) for t in schema["tables"] for fk in t["foreign_keys"]}

    def expr(self, e: dict[str, Any], row: dict[str, Any]) -> Any:
        kind = e["kind"]
        if kind == "col":
            return row[e["column"]]
        if kind == "lit":
            return e["value"]
        if kind == "agg":
            child_table, fk = self.fks[e["via_fk"]]
            assert child_table == e["table"]
            children = [
                c
                for c in self.tables[child_table]
                if all(c[col] == row[ref] for col, ref in zip(fk["columns"], fk["ref_columns"], strict=True))
            ]
            if e["fn"] == "count":
                return len(children)
            values = [c[e["column"]] for c in children if c[e["column"]] is not None]
            if not values:
                return None
            return {"sum": sum, "min": min, "max": max}[e["fn"]](values)
        if kind == "arith":
            left, right = self.expr(e["left"], row), self.expr(e["right"], row)
            if left is None or right is None:
                return None
            return {"add": left + right, "sub": left - right, "mul": left * right}[e["op"]]
        raise AssertionError(f"unsupported expression kind {kind}")

    def pred(self, p: dict[str, Any], row: dict[str, Any]) -> bool | None:
        kind = p["kind"]
        if kind in ("and", "or", "not"):
            values = [self.pred(a, row) for a in p["args"]]
            if kind == "not":
                return None if values[0] is None else not values[0]
            if kind == "and":
                return False if False in values else (None if None in values else True)
            return True if True in values else (None if None in values else False)
        if kind == "cmp":
            left, right = self.expr(p["left"], row), self.expr(p["right"], row)
            if left is None or right is None:
                return None
            ops = {"eq": "__eq__", "ne": "__ne__", "lt": "__lt__", "le": "__le__", "gt": "__gt__", "ge": "__ge__"}
            return bool(getattr(left, ops[p["op"]])(right))
        if kind == "in":
            value = self.expr(p["expr"], row)
            return None if value is None else value in p["values"]
        if kind == "regex":
            value = self.expr(p["expr"], row)
            return None if value is None else re.search(p["pattern"], str(value)) is not None
        if kind in ("is_null", "not_null"):
            value = self.expr(p["expr"], row)
            return (value is None) == (kind == "is_null")
        raise AssertionError(f"unsupported predicate kind {kind}")

    def matching(self, scoped: dict[str, Any]) -> list[dict[str, Any]]:
        if scoped["predicate"]["kind"] == "unique":
            raise AssertionError("unique predicates are evaluated with unique_holds()")
        rows = self.tables[scoped["scope_table"]]
        return [r for r in rows if self.pred(scoped["predicate"], r) is True]

    def unique_holds(self, table: str, columns: list[str]) -> bool:
        keys = [tuple(r[c] for c in columns) for r in self.tables[table]]
        return len(keys) == len(set(keys))


# ----------------------------------------------------------------------------- manifests and oracles
@pytest.mark.req("FR-10", "FR-48", "FP-02")
@pytest.mark.parametrize("demo", DEMOS)
def test_manifest_references_exist(demo: str) -> None:
    root = EXAMPLES / demo
    manifest = load_app_manifest(root / "bugclone.app.yaml")
    assert manifest.name == demo
    for rel in manifest.referenced_paths():
        assert (root / rel).exists(), rel
    for required in ("Dockerfile", "compose.yaml", "schema.sql", "README.md"):
        assert (root / required).is_file(), required
    assert manifest.reference is not None and manifest.patches


@pytest.mark.req("FR-48", "BD-04", "BD-10")
@pytest.mark.parametrize("demo", DEMOS)
def test_oracles_validate_and_compile(demo: str) -> None:
    root = EXAMPLES / demo
    manifest = load_app_manifest(root / "bugclone.app.yaml")
    operations: set[str] = set()
    if manifest.openapi:
        doc = json.loads((root / manifest.openapi).read_text(encoding="utf-8"))
        operations = {op["operationId"] for path in doc["paths"].values() for op in path.values()}
    accounts = {a.id for a in manifest.synthetic_accounts}
    service_names = {s.name for s in manifest.services}
    assert manifest.oracles
    for rel in manifest.oracles:
        spec = OracleSpec.model_validate(yaml.safe_load((root / rel).read_text(encoding="utf-8")))
        normalized, plan = compile_executable_plan(spec)
        assert plan.oracle_id == spec.oracle_id and normalized.expected
        for request in spec.requests.values():
            assert request.service in service_names
            if request.operation_id:
                assert request.operation_id in operations, request.operation_id
            if request.actor:
                assert request.actor in accounts, "oracle actor must be a declared synthetic account"
        for obs in spec.sql_observations.values():
            assert obs.service == (manifest.database.service if manifest.database else None)
            assert re.match(r"^\s*SELECT\b", obs.sql, re.IGNORECASE), "observations are read-only SELECTs"
        for command in spec.commands.values():
            assert command.service in service_names
        failure = spec.reference_failure
        assert set(failure.failed_check_ids) <= {c.id for c in normalized.expected}
        if failure.operation_id:
            assert failure.operation_id in operations
        assert spec.negative_control is not None


@pytest.mark.req("BD-10", "DT-09")
def test_warehouse_invariants_validate_and_hold_on_reference_data() -> None:
    raw = yaml.safe_load((EXAMPLES / "warehouse-crm" / "invariants.yaml").read_text(encoding="utf-8"))
    invariants = TypeAdapter(list[InvariantSpec]).validate_python(raw)
    ids = {i.invariant_id for i in invariants}
    assert {"allocation-lte-order-v1", "shipment-idempotency-v1"} <= ids
    assert all(i.supports_strict_verification() for i in invariants)
    schema, tables, _ = load_reference("warehouse-crm")
    ev = Evaluator(schema, tables)
    for inv in invariants:
        for scoped in inv.store_predicates:
            raw_pred = scoped.model_dump(mode="json")
            if raw_pred["predicate"]["kind"] == "unique":
                assert ev.unique_holds(raw_pred["predicate"]["table"], raw_pred["predicate"]["columns"])
            else:
                rows = tables[raw_pred["scope_table"]]
                assert len(ev.matching(raw_pred)) == len(rows), inv.invariant_id


# ----------------------------------------------------------------------------- reference datasets
@pytest.mark.req("T-08", "FR-27", "FR-30")
@pytest.mark.parametrize("demo", DEMOS)
def test_reference_dataset_is_valid_and_consistent(demo: str) -> None:
    schema, tables, triggers = load_reference(demo)
    DatasetSchema.model_validate(schema)
    Fixture.model_validate({"schema_version": "bugclone.fixture.v1", "tables": tables})
    TypeAdapter(list[ScopedPredicate]).validate_python(triggers)
    total = sum(len(rows) for rows in tables.values())
    assert 900 <= total <= 1200, total
    ev = Evaluator(schema, tables)
    for table in schema["tables"]:
        rows = tables.get(table["name"], [])
        columns = {c["name"]: c for c in table["columns"]}
        for row in rows:
            assert set(row) == set(columns), table["name"]
            for name, col in columns.items():
                assert col["nullable"] or row[name] is not None, f"{table['name']}.{name} is NOT NULL"
        assert ev.unique_holds(table["name"], table["primary_key"])
        for unique in table["uniques"]:
            assert ev.unique_holds(table["name"], unique["columns"]), unique["name"]
        for fk in table["foreign_keys"]:
            targets = {tuple(r[c] for c in fk["ref_columns"]) for r in tables[fk["ref_table"]]}
            for row in rows:
                assert tuple(row[c] for c in fk["columns"]) in targets, fk["name"]
        for check in table["checks"]:
            if check["supported"]:
                for row in rows:
                    assert ev.pred(check["predicate"], row) is not False, check["name"]


@pytest.mark.req("T-08")
@pytest.mark.parametrize("demo", DEMOS)
def test_exactly_one_trigger_row(demo: str) -> None:
    schema, tables, triggers = load_reference(demo)
    ev = Evaluator(schema, tables)
    expected = EXPECTED_TRIGGERS[demo]
    witnesses = [t for t in triggers if is_witness(t)]
    assert sorted(t["id"] for t in witnesses) == sorted(expected)
    for trigger in witnesses:
        matches = ev.matching(trigger)
        assert len(matches) == 1, f"{trigger['id']}: {len(matches)} rows"
        assert [m["id"] for m in matches] == expected[trigger["id"]]


@pytest.mark.req("T-08", "FR-25")
@pytest.mark.parametrize("demo", DEMOS)
def test_reference_rules_hold_for_every_row(demo: str) -> None:
    schema, tables, triggers = load_reference(demo)
    ev = Evaluator(schema, tables)
    rules = [t for t in triggers if not is_witness(t)]
    assert sorted(r["id"] for r in rules) == sorted(EXPECTED_RULES[demo])
    for rule in rules:
        rows = tables[rule["scope_table"]]
        assert len(ev.matching(rule)) == len(rows), rule["id"]


@pytest.mark.req("FR-25", "T-13")
def test_warehouse_rule_rejects_a_control_that_drops_a_confirmed_allocation() -> None:
    """The stored ``allocated_quantity`` is what the API's confirm step adds to. Dropping order 3015's
    confirmed allocation 30151 makes the trigger false but leaves the stored 10 units, so confirming
    reservation 30152 still over-allocates: such a near copy is no negative control. The consistency
    rule must refuse it (the engine then has to repair the stored total instead)."""
    schema, tables, triggers = load_reference("warehouse-crm")
    by_id = {t["id"]: t for t in triggers}
    trigger, rule = by_id["allocation-overcommit-trigger"], by_id["allocation-consistency-rule"]
    near = {**tables, "public.allocations": [r for r in tables["public.allocations"] if r["id"] != 30151]}
    ev = Evaluator(schema, near)
    order = next(r for r in near["public.sales_orders"] if r["id"] == 3015)
    assert ev.pred(trigger["predicate"], order) is False
    assert ev.pred(rule["predicate"], order) is False
    repaired = {**order, "allocated_quantity": 0}
    assert ev.pred(trigger["predicate"], repaired) is False
    assert ev.pred(rule["predicate"], repaired) is True


@pytest.mark.req("T-09")
@pytest.mark.parametrize("demo", DEMOS)
def test_generator_is_deterministic(demo: str, tmp_path: Path) -> None:
    generator = EXAMPLES / demo / "reference" / "generate.py"
    check = subprocess.run(
        [sys.executable, "-I", str(generator), "--check"], capture_output=True, text=True, timeout=120
    )
    assert check.returncode == 0, check.stderr
    out = subprocess.run(
        [sys.executable, "-I", str(generator), "--out", str(tmp_path)], capture_output=True, text=True, timeout=120
    )
    assert out.returncode == 0, out.stderr
    for name in ("dataset-schema.json", "fixture.json", "seed.sql", "trigger.json"):
        assert (tmp_path / name).read_bytes() == (generator.parent / name).read_bytes(), name


@pytest.mark.req("FR-33", "TH-13")
@pytest.mark.parametrize("demo", DEMOS)
def test_reference_data_is_fictional(demo: str) -> None:
    _, tables, _ = load_reference(demo)
    emails = [v for rows in tables.values() for r in rows for v in r.values() if isinstance(v, str) and "@" in v]
    assert all(e.endswith("@example.invalid") for e in emails)
    assert not tables.get("public.api_tokens"), "test tokens are minted at seed time, never committed"


# ----------------------------------------------------------------------------- patches
def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=60)


@pytest.mark.req("T-18")
@pytest.mark.parametrize("demo", DEMOS)
def test_patches_apply_to_the_bugged_tree(demo: str, tmp_path: Path) -> None:
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    root = EXAMPLES / demo
    manifest = load_app_manifest(root / "bugclone.app.yaml")
    patches = [root / p for p in manifest.patches]
    for patch in patches:
        copy = tmp_path / f"single-{patch.stem}"
        shutil.copytree(root, copy, ignore=shutil.ignore_patterns("__pycache__", "node_modules"))
        result = _git(copy, "apply", "--check", str(patch))
        assert result.returncode == 0, result.stderr
    together = tmp_path / "all"
    shutil.copytree(root, together, ignore=shutil.ignore_patterns("__pycache__", "node_modules"))
    for patch in reversed(patches):
        result = _git(together, "apply", str(patch))
        assert result.returncode == 0, result.stderr
    assert _git(together, "apply", "--check", str(patches[0])).returncode != 0, "patch must not apply twice"


# ----------------------------------------------------------------------------- images and locks
@pytest.mark.req("T-31", "TH-02")
@pytest.mark.parametrize("demo", DEMOS)
def test_images_are_pinned_and_non_root(demo: str) -> None:
    root = EXAMPLES / demo
    dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
    bases = re.findall(r"^FROM\s+(\S+)", dockerfile, re.MULTILINE)
    assert bases and all(is_pinned_image(b) for b in bases), bases
    users = re.findall(r"^USER\s+(\S+)", dockerfile, re.MULTILINE)
    assert users and users[-1].split(":")[0] not in ("root", "0")
    compose = yaml.safe_load((root / "compose.yaml").read_text(encoding="utf-8"))
    for svc in compose["services"].values():
        if "image" in svc:
            assert is_pinned_image(svc["image"]), svc["image"]
        assert svc.get("privileged") is not True
    manifest = load_app_manifest(root / "bugclone.app.yaml")
    assert all(s.image is None or is_pinned_image(s.image) for s in manifest.services)


@pytest.mark.req("T-31")
@pytest.mark.parametrize("demo", DEMOS)
def test_dependencies_are_locked(demo: str) -> None:
    root = EXAMPLES / demo
    if (root / "requirements.txt").is_file():
        text = (root / "requirements.txt").read_text(encoding="utf-8")
        blocks = re.split(r"\n(?=[A-Za-z0-9])", text.split("\n", 1)[1] if text.startswith("#") else text)
        pins = [b for b in blocks if re.match(r"^[A-Za-z0-9][A-Za-z0-9._\-\[\]]*==", b)]
        assert pins and all("--hash=sha256:" in b for b in pins)
        assert "--require-hashes" in (root / "Dockerfile").read_text(encoding="utf-8")
    else:
        lock = json.loads((root / "package-lock.json").read_text(encoding="utf-8"))
        assert lock["lockfileVersion"] == 3
        deps = {k: v for k, v in lock["packages"].items() if k}
        assert deps and all("integrity" in v for v in deps.values())
        assert "npm ci" in (root / "Dockerfile").read_text(encoding="utf-8")
