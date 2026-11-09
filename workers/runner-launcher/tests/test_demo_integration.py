"""End-to-end Docker tests: every demo app in ``examples/`` reproduces its planted defect in a sandbox.

For each demo the bugged tree and a patched copy are provisioned exactly as the orchestrator does:
``bugclone.app.yaml`` -> ``bugclone_adapters_apps`` -> ``AppSpec`` -> ``compile_launch_manifest`` ->
``DockerRunner.provision``. The reference fixture is loaded through the app adapter's ``SeedPlan``
(datastore-rendered ``fixture.json`` or the demo's own ``seed.sql``), synthetic actor tokens are
minted with the app's issue command, the compiled oracle plan is executed (HTTP, SQL, command and
UI through the browser-runner image) and judged by ``DefaultOracleEvaluator``: ``MATCHED_FAILURE``
on the bugged tree, ``PASS`` once the demo patch is applied. Every sandbox is cleaned up and checked
for leftovers; test resources carry a ``bctest-`` executor id.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import subprocess
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import pytest
import yaml

from bugclone_domain.enums import ApprovalType, DataClassification, OracleOutcome, SandboxState
from bugclone_domain.ids import new_id
from bugclone_domain.models.oracle import ExecutionReceipt, OracleResult, OracleSpec
from bugclone_domain.protocols import ArtifactRef, ExecutionLimits, SourceRefInput
from bugclone_runner.constants import DEFAULT_BROWSER_IMAGE, LABEL_EXECUTOR_ID, LABEL_MANAGED, LABEL_RUNTIME_ID
from bugclone_runner.docker_runner import DockerRunner
from bugclone_runner.naming import network_name, project_name
from bugclone_runner.sandbox_state import sandbox_dir

pytestmark = [pytest.mark.docker, pytest.mark.integration, pytest.mark.slow]

REPO_ROOT = Path(__file__).resolve().parents[3]
EXAMPLES = REPO_ROOT / "examples"
BROWSER_DOCKERFILE = REPO_ROOT / "infrastructure" / "runner-images" / "browser-runner" / "Dockerfile"
BROWSER_IMAGE = os.environ.get("BUGCLONE_BROWSER_IMAGE", DEFAULT_BROWSER_IMAGE)
DOCKER = shutil.which("docker") or "docker"
GIT = shutil.which("git") or "git"
LIMITS = ExecutionLimits(timeout_ms=300_000)

SeedMode = Literal["fixture_json", "fixture_json_introspected", "seed_sql"]


class KnownOracleGap(AssertionError):
    """The runner reproduced the defect, but a demo oracle and bugclone_oracle disagree on the verdict."""


def demo_api_unresolvable_check(result: OracleResult, receipt: ExecutionReceipt) -> bool:
    """examples/demo-api/oracle.yaml lists ``total-matches-lines`` in ``reference_failure``, but on the
    bugged tree the 500 body has no ``total_cents``, so bugclone_oracle reports the check unresolved
    (not failed) and the signature cannot match. Everything else about the reproduction is asserted."""
    total = [o for o in receipt.http if o.request == "get_invoice_total"]
    return (
        result.outcome is OracleOutcome.DIFFERENT_FAILURE
        and len(total) == 1
        and total[0].status == 500
        and "TOTAL_OVERFLOW" in json.dumps(total[0].json_body)
        and sorted(a.id for a in result.assertions if not a.passed) == ["no-overflow-marker", "total-ok"]
        and any("total-matches-lines unresolved" in note for note in result.notes)
    )


KNOWN_GAPS: dict[str, Callable[[OracleResult, ExecutionReceipt], bool]] = {
    "invoice-total-null-discount": demo_api_unresolvable_check,
}


@dataclass(frozen=True)
class Demo:
    name: str
    oracles: tuple[str, ...]
    patches: tuple[str, ...]
    seed: SeedMode
    accounts: tuple[str, ...] = field(default_factory=tuple)


DEMOS = {
    # HTTP + SQL oracle and the UI oracle (Playwright Chromium in the browser-runner image).
    "demo-order-system": Demo(
        "demo-order-system",
        ("oracle.yaml", "oracles/overshipment-ui.yaml"),
        ("patches/fix-overshipment.patch",),
        "fixture_json",
    ),
    "demo-api": Demo("demo-api", ("oracle.yaml",), ("patches/fix-null-discount.patch",), "seed_sql"),
    # Command oracle (approved CLI + pytest) inside the report container; fixture rendered against
    # the schema introspected from the sandbox database.
    "demo-data-only": Demo(
        "demo-data-only",
        ("oracle.yaml",),
        ("patches/fix-split-payment-double-count.patch",),
        "fixture_json_introspected",
    ),
    # Role-based API: requests run as synthetic accounts with tokens minted by the app itself.
    "warehouse-crm": Demo(
        "warehouse-crm",
        ("oracle.yaml", "oracles/duplicate-shipment-event.yaml"),
        ("patches/fix-allocation-overcommit.patch", "patches/fix-idempotent-shipment-event.patch"),
        "seed_sql",
        ("buyer-01", "buyer-02", "operator-01", "operator-02", "test-admin-01"),
    ),
}

# Role checks of warehouse-crm through the runner's actor injection: each actor's token resolves to
# its own synthetic account, a buyer may not confirm allocations, no token is rejected.
ROLE_GUARD: dict[str, Any] = {
    "schema_version": "bugclone.oracle.v1",
    "oracle_id": "warehouse-role-guard",
    "description": "Synthetic actor tokens map to their accounts and roles are enforced.",
    "requests": {
        "me_buyer": {"method": "GET", "service": "api", "path": "/me", "operation_id": "get_me", "actor": "buyer-01"},
        "me_operator": {
            "method": "GET",
            "service": "api",
            "path": "/me",
            "operation_id": "get_me",
            "actor": "operator-01",
        },
        "me_anonymous": {"method": "GET", "service": "api", "path": "/me", "operation_id": "get_me"},
        "confirm_as_buyer": {
            "method": "POST",
            "service": "api",
            "path": "/allocations/30152/confirm",
            "operation_id": "confirm_allocation",
            "actor": "buyer-01",
        },
    },
    "preconditions": [
        {"id": "buyer-account", "kind": "json_field", "request": "me_buyer", "path": "$.account_id", "equals": "buyer-01"}
    ],
    "actions": [{"kind": "http", "request": "confirm_as_buyer"}],
    "expected": [
        {"id": "buyer-forbidden", "kind": "http_status", "request": "confirm_as_buyer", "equals": 403},
        {"id": "operator-role", "kind": "json_field", "request": "me_operator", "path": "$.role", "equals": "warehouse_operator"},
        {"id": "anonymous-rejected", "kind": "http_status", "request": "me_anonymous", "equals": 401},
    ],
    "reference_failure": {
        "category": "http_error",
        "predicate": "a buyer token can confirm an allocation",
        "operation_id": "confirm_allocation",
        "failed_check_ids": ["buyer-forbidden"],
    },
}  # fmt: skip


def run[T](coro: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(coro)


def docker(*args: str, timeout: float = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run([DOCKER, *args], capture_output=True, text=True, timeout=timeout, check=False)


@pytest.fixture(scope="module")
def browser_image(runner_image: str) -> str:
    """The browser-runner image built from the current sources (docker layer cache)."""
    built = docker(
        "build", "-f", str(BROWSER_DOCKERFILE), "--target", "runtime", "-t", BROWSER_IMAGE, str(REPO_ROOT),
        timeout=1800,
    )  # fmt: skip
    if built.returncode != 0:
        pytest.fail(f"browser-runner image build failed: {built.stderr[-3000:]}")
    return BROWSER_IMAGE


def demo_tree(tmp_path: Path, demo: Demo, *, patched: bool) -> Path:
    """Copy of the demo outside the repository; the patched variant has every demo patch applied."""
    target = tmp_path / ("patched" if patched else "bugged") / demo.name
    shutil.copytree(
        EXAMPLES / demo.name, target, ignore=shutil.ignore_patterns("__pycache__", "node_modules", ".pytest_cache")
    )
    if patched:
        for patch in demo.patches:
            applied = subprocess.run(
                [GIT, "apply", "--whitespace=nowarn", str(target / patch)],
                cwd=target,
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            assert applied.returncode == 0, applied.stderr[-2000:]
    return target


def fixture_ref(content: bytes, media_type: str) -> ArtifactRef:
    digest = hashlib.sha256(content).hexdigest()
    return ArtifactRef(
        artifact_id=f"art-fixture-{digest[:12]}",
        project_id="prj-test",
        sha256=digest,
        bytes=len(content),
        media_type=media_type,
        classification=DataClassification.PUBLIC_FIXTURE,
        status="VALIDATED",
        storage_key=f"cas/{digest[:2]}/{digest}",
    )


class DemoSandbox:
    """One provisioned demo tree: seed, mint tokens, run and judge oracles."""

    def __init__(self, runner: DockerRunner, root: Path, demo: Demo, h: Any) -> None:
        from bugclone_adapter_sdk.app_manifest import load_app_manifest
        from bugclone_adapters_apps import get_app_adapter

        self.runner = runner
        self.root = root
        self.demo = demo
        self.manifest = load_app_manifest(root / "bugclone.app.yaml")
        adapter = get_app_adapter(self.manifest.adapter)
        self.app = adapter.inspect_sync(SourceRefInput(source_id=f"src-{demo.name}", snapshot_dir=str(root)))
        self.launch = h.compile_manifest(self.app, granted={ApprovalType.ENABLE_DEPENDENCY_EGRESS})
        self.h = h
        self.runtime_id = ""

    def provision(self) -> None:
        ref = run(self.runner.provision(self.h.approved(self.launch), self.h.lease(), snapshot_dir=self.root))
        self.runtime_id = ref.runtime_id
        assert ref.status is SandboxState.READY, ref.status

    def seed(self) -> dict[str, Any]:
        from bugclone_adapters_apps.seed import build_seed_plan

        reference = self.root / "reference"
        assert self.app.schema_sql_path is not None
        schema_sql = (self.root / self.app.schema_sql_path).read_text(encoding="utf-8")
        dataset_schema = None
        if self.demo.seed == "seed_sql":
            content = (reference / "seed.sql").read_bytes()
            ref = fixture_ref(content, "application/sql")
        else:
            content = (reference / "fixture.json").read_bytes()
            ref = fixture_ref(content, "application/json")
            if self.demo.seed == "fixture_json":
                dataset_schema = json.loads((reference / "dataset-schema.json").read_text(encoding="utf-8"))
        plan = build_seed_plan(self.app, ref)
        assert plan.format == ("sql" if self.demo.seed == "seed_sql" else "fixture_json")
        loaded = run(
            self.runner.load_seed_plan(
                self.runtime_id, plan, fixture=content, schema_sql=schema_sql, dataset_schema=dataset_schema
            )
        )
        assert loaded["loaded"] is True, {k: loaded.get(k) for k in ("error_class", "sqlstate", "line", "detail")}
        assert loaded["reset"] is True and loaded["own_transaction"] is True
        assert self.manifest.reference is not None
        assert loaded["total_rows"] == self.manifest.reference.rows
        if self.manifest.auth.issue_command is not None:
            # The app stores token digests in its database: mint fresh tokens after every load.
            accounts = run(self.runner.issue_actor_tokens(self.runtime_id, self.manifest))
            assert accounts == sorted(self.demo.accounts)
        return loaded

    def judge(self, spec_doc: dict[str, Any]) -> tuple[OracleResult, ExecutionReceipt]:
        from bugclone_oracle import DefaultOracleEvaluator, compile_oracle

        spec, plan = compile_oracle(OracleSpec.model_validate(spec_doc))
        receipt = run(
            self.runner.execute_plan(self.runtime_id, plan, run_id=new_id(), candidate_hash=None, limits=LIMITS)
        )
        return DefaultOracleEvaluator().evaluate_sync(spec, receipt, None), receipt

    def oracle(self, rel: str) -> dict[str, Any]:
        doc = yaml.safe_load((self.root / rel).read_text(encoding="utf-8"))
        assert isinstance(doc, dict)
        return doc

    def secrets(self) -> list[str]:
        return self.runner.tokens.secret_values(self.runtime_id)

    def state_files_text(self) -> str:
        directory = sandbox_dir(self.runner.home, self.runtime_id)
        return "\n".join(
            p.read_text(encoding="utf-8", errors="replace")
            for p in directory.rglob("*")
            if p.is_file() and p.suffix in {".json", ".log", ".txt", ".yaml", ".yml", ""}
        )

    def cleanup(self) -> None:
        if not self.runtime_id:
            return
        receipt = run(self.runner.cleanup(self.runtime_id, "test"))
        assert receipt.errors == [], receipt.errors
        label = f"{LABEL_RUNTIME_ID}={self.runtime_id}"
        for kind in ("container", "network", "volume", "image"):
            assert self.h.docker_ids(kind, label) == [], kind
        project = f"com.docker.compose.project={project_name(self.runtime_id)}"
        for kind in ("container", "network", "volume"):
            assert self.h.docker_ids(kind, project) == [], kind
        names = docker("network", "ls", "--quiet", "--filter", f"name={network_name(self.runtime_id)}")
        assert names.stdout.strip() == ""


def describe(result: OracleResult, receipt: ExecutionReceipt) -> str:
    """Failure context for assertion messages: outcome, notes, failed checks and infra errors."""
    failed = [a.id for a in result.assertions if not a.passed]
    return json.dumps(
        {
            "outcome": result.outcome.value,
            "notes": result.notes,
            "failed": failed,
            "infra": receipt.infra.model_dump(mode="json"),
            "http": [(o.phase, o.request, o.status, o.error) for o in receipt.http],
            "sql": [(o.phase, o.name, o.error) for o in receipt.sql],
            "commands": [(c.command, c.exit_code, c.timed_out) for c in receipt.commands],
            "ui": [(u.phase, u.step_index, u.action, u.ok, u.error, u.text) for u in receipt.ui],
        },
        default=str,
    )[:6000]


def run_variant(
    runner: DockerRunner,
    root: Path,
    demo: Demo,
    h: Any,
    expected: OracleOutcome,
    extra: Callable[[DemoSandbox], None] | None = None,
    gaps: list[str] | None = None,
) -> dict[str, tuple[OracleResult, ExecutionReceipt]]:
    sandbox = DemoSandbox(runner, root, demo, h)
    results: dict[str, tuple[OracleResult, ExecutionReceipt]] = {}
    try:
        sandbox.provision()
        for rel in demo.oracles:
            sandbox.seed()
            doc = sandbox.oracle(rel)
            result, receipt = sandbox.judge(doc)
            results[doc["oracle_id"]] = (result, receipt)
            assert receipt.infra.errors == [], describe(result, receipt)
            known = KNOWN_GAPS.get(doc["oracle_id"])
            if gaps is not None and result.outcome is not expected and known is not None and known(result, receipt):
                gaps.append(f"{doc['oracle_id']}: {describe(result, receipt)}")
            else:
                assert result.outcome is expected, describe(result, receipt)
            dumped = receipt.model_dump_json()
            assert all(secret not in dumped for secret in sandbox.secrets())
        if extra is not None:
            extra(sandbox)
        text = sandbox.state_files_text()
        assert all(secret not in text for secret in sandbox.secrets())
    finally:
        sandbox.cleanup()
    assert runner.tokens.accounts(sandbox.runtime_id) == []
    return results


def make_runner(home: Path, executor_id: str, runner_image: str, browser_image: str, **kwargs: Any) -> DockerRunner:
    return DockerRunner(
        home=home, executor_id=executor_id, runner_image=runner_image, browser_image=browser_image, **kwargs
    )


def assert_no_test_leftovers(h: Any, executor_id: str) -> None:
    for kind in ("container", "network", "volume"):
        assert h.docker_ids(kind, f"{LABEL_EXECUTOR_ID}={executor_id}") == [], kind


# ------------------------------------------------------------------------------------------- tests
@pytest.mark.req("FR-12", "FR-14", "FR-21", "FR-24", "T-11")
@pytest.mark.parametrize(
    "name",
    [
        pytest.param(
            "demo-api",
            marks=pytest.mark.xfail(
                raises=KnownOracleGap,
                strict=True,
                reason="examples/demo-api/oracle.yaml declares total-matches-lines failed; bugclone_oracle "
                "reports it unresolved on the 500 body (cross-package request)",
            ),
        ),
        "demo-data-only",
    ],
)
def test_demo_reproduces_and_patch_passes(
    name: str, tmp_path: Path, runner_image: str, executor_id: str, h: Any
) -> None:
    demo = DEMOS[name]
    runner = make_runner(tmp_path / "home", executor_id, runner_image, "bctest/browser-runner:unused")
    gaps: list[str] = []
    patched = run_variant(runner, demo_tree(tmp_path, demo, patched=True), demo, h, OracleOutcome.PASS)
    bugged = run_variant(
        runner, demo_tree(tmp_path, demo, patched=False), demo, h, OracleOutcome.MATCHED_FAILURE, gaps=gaps
    )
    assert sorted(bugged) == sorted(patched) and len(bugged) == len(demo.oracles)
    assert_no_test_leftovers(h, executor_id)
    if gaps:
        raise KnownOracleGap("; ".join(gaps))


@pytest.mark.req("FR-12", "FR-21", "FR-23", "FR-24", "T-11")
def test_order_system_reproduces_over_http_sql_and_ui(
    tmp_path: Path, runner_image: str, browser_image: str, executor_id: str, h: Any
) -> None:
    demo = DEMOS["demo-order-system"]
    stored: list[tuple[str, str, str]] = []

    async def sink(project_id: str, name: str, data: bytes, media_type: str) -> str:
        assert data.startswith(b"\x89PNG")
        stored.append((project_id, name, media_type))
        return f"artifact:bctest-{len(stored)}"

    runner = make_runner(tmp_path / "home", executor_id, runner_image, browser_image, artifact_sink=sink)
    bugged = run_variant(runner, demo_tree(tmp_path, demo, patched=False), demo, h, OracleOutcome.MATCHED_FAILURE)
    ui_result, ui_receipt = bugged["overshipment-ui"]
    summary = [o for o in ui_receipt.ui if o.action == "expect_visible"]
    assert [(o.phase, o.visible, o.text) for o in summary] == [("observe", True, "Shipped 18 / Ordered 15")]
    assert len([a for a in ui_result.assertions if a.phase == "expected" and not a.passed]) == 2
    shots = [o.screenshot_ref for o in ui_receipt.ui if o.action == "screenshot"]
    assert len(shots) == 1 and shots[0] is not None and shots[0].startswith("artifact:bctest-")
    assert shots[0] in ui_receipt.evidence_refs and shots[0] in ui_result.evidence_refs
    assert stored and all(p == "prj-test" and m == "image/png" for p, _, m in stored)
    patched = run_variant(runner, demo_tree(tmp_path, demo, patched=True), demo, h, OracleOutcome.PASS)
    assert sorted(patched) == ["overshipment", "overshipment-ui"]
    fixed = [o.text for o in patched["overshipment-ui"][1].ui if o.action == "expect_visible"]
    assert fixed == ["Shipped 12 / Ordered 15"]  # the patched API rejects the over-shipment (409)
    assert_no_test_leftovers(h, executor_id)


@pytest.mark.req("FR-12", "FR-21", "FR-24", "BD-04", "T-11")
def test_warehouse_crm_reproduces_with_synthetic_actor_tokens(
    tmp_path: Path, runner_image: str, executor_id: str, h: Any
) -> None:
    demo = DEMOS["warehouse-crm"]
    runner = make_runner(tmp_path / "home", executor_id, runner_image, "bctest/browser-runner:unused")

    def role_guard(sandbox: DemoSandbox) -> None:
        sandbox.seed()
        result, receipt = sandbox.judge(ROLE_GUARD)
        assert result.outcome is OracleOutcome.PASS, describe(result, receipt)
        dumped = receipt.model_dump_json()
        assert all(secret not in dumped for secret in sandbox.secrets())
        assert "Bearer" not in dumped

    bugged = run_variant(
        runner, demo_tree(tmp_path, demo, patched=False), demo, h, OracleOutcome.MATCHED_FAILURE, extra=role_guard
    )
    assert sorted(bugged) == ["allocation-lte-order", "shipment-event-idempotency"]
    patched = run_variant(runner, demo_tree(tmp_path, demo, patched=True), demo, h, OracleOutcome.PASS)
    assert sorted(patched) == sorted(bugged)
    assert_no_test_leftovers(h, executor_id)


@pytest.mark.req("FR-12", "FR-14", "TH-12")
def test_managed_label_marks_every_demo_resource(tmp_path: Path, runner_image: str, executor_id: str, h: Any) -> None:
    """While a demo sandbox runs, each of its containers, networks and volumes is io.bugclone.managed."""
    demo = DEMOS["demo-api"]
    runner = make_runner(tmp_path / "home", executor_id, runner_image, "bctest/browser-runner:unused")
    sandbox = DemoSandbox(runner, demo_tree(tmp_path, demo, patched=False), demo, h)
    try:
        sandbox.provision()
        label = f"{LABEL_RUNTIME_ID}={sandbox.runtime_id}"
        for kind in ("container", "network", "volume"):
            ids = h.docker_ids(kind, label)
            if kind != "volume":
                assert ids, kind
            managed = set(h.docker_ids(kind, f"{LABEL_MANAGED}=true"))
            assert set(ids) <= managed, kind
    finally:
        sandbox.cleanup()
    assert_no_test_leftovers(h, executor_id)
