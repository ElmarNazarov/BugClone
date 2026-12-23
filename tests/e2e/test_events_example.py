# SPDX-License-Identifier: Apache-2.0
"""The microservice event demo (Master §19.8: an event bug in microservices packaged as a capsule).

``examples/demo-events`` is a synthetic producer -> RabbitMQ -> dispatcher -> inventory service -> PostgreSQL
system with at-least-once delivery. The application has no fault switch: the approved oracle declares an FP-14
fault proxy in front of the inventory service that loses the answer to the first delivery of one event, so
RabbitMQ delivers it again, and the inventory service is not idempotent. These checks run without Docker;
``.github/workflows/demo-events.yml`` runs the case end to end through the product.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest
import yaml

from bugclone_adapter_sdk.app_manifest import load_app_manifest
from bugclone_adapters_apps import get_app_adapter
from bugclone_domain.models.app import ServiceRole
from bugclone_domain.models.oracle import OracleSpec
from bugclone_domain.protocols import SourceRefInput

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = REPO_ROOT / "examples" / "demo-events"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "demo-events.yml"


def _fixture() -> dict[str, list[dict[str, object]]]:
    data = json.loads((EXAMPLE / "reference" / "fixture.json").read_text(encoding="utf-8"))
    tables: dict[str, list[dict[str, object]]] = data["tables"]
    return tables


@pytest.mark.req("FP-12", "FT-09")
def test_the_manifest_declares_producer_broker_consumer_and_datastore() -> None:
    manifest = load_app_manifest(EXAMPLE / "bugclone.app.yaml")
    assert manifest.name == "demo-events"
    roles = {s.name: s.role for s in manifest.services}
    assert roles == {
        "db": ServiceRole.TARGET_DATABASE,
        "broker": ServiceRole.BROKER,
        "orders": ServiceRole.BACKEND,
        "inventory": ServiceRole.BACKEND,
        "dispatcher": ServiceRole.WORKER,
    }
    broker = next(s for s in manifest.services if s.name == "broker")
    assert broker.image is not None and broker.image.startswith("rabbitmq:") and "latest" not in broker.image
    inventory = next(s for s in manifest.services if s.name == "inventory")
    assert inventory.command and "app.inventory:app" in inventory.command
    dispatcher = next(s for s in manifest.services if s.name == "dispatcher")
    assert dispatcher.command and "app.dispatcher:app" in dispatcher.command
    assert dispatcher.env["INVENTORY_HOST"] == "inventory"
    for name in ("orders", "dispatcher"):
        svc = next(s for s in manifest.services if s.name == name)
        # the broker credential is injected at runtime, never committed
        assert "RABBITMQ_DEFAULT_PASS" in svc.env_keys and "RABBITMQ_DEFAULT_PASS" not in svc.env
    assert "RABBITMQ_DEFAULT_PASS" in broker.env_keys
    # the application has no fault switch: the fault comes from the product's fault proxy
    for svc in manifest.services:
        assert "APP_FAULT_INJECTION" not in svc.env, svc.name


@pytest.mark.req("FP-12", "FT-09")
async def test_the_fastapi_adapter_inspects_the_five_services() -> None:
    spec = await get_app_adapter("fastapi-postgres").inspect(
        SourceRefInput(source_id="src-demo-events", snapshot_dir=str(EXAMPLE))
    )
    assert [s.name for s in spec.services] == ["db", "broker", "orders", "inventory", "dispatcher"]
    assert (spec.database_service, spec.api_service) == ("db", "orders")


@pytest.mark.req("FP-14", "FT-09", "T-09")
def test_the_reference_dataset_is_reproducible_and_has_one_targeted_pending_event() -> None:
    check = subprocess.run(
        [sys.executable, "-I", str(EXAMPLE / "reference" / "generate.py"), "--check"],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert check.returncode == 0, check.stderr
    outbox = _fixture()["public.outbox_events"]
    assert all("relay_fault" not in r for r in outbox)
    targeted = [r for r in outbox if r["status"] == "pending" and r["event_id"] == "evt-4071"]
    assert len(targeted) == 1 and targeted[0]["order_id"] == 4071
    # other pending events exist, so the negative control still publishes and delivers events behind the proxy
    assert sum(1 for r in outbox if r["status"] == "pending" and r["event_id"] != "evt-4071") >= 3
    trigger = json.loads((EXAMPLE / "reference" / "trigger.json").read_text(encoding="utf-8"))
    assert [p["id"] for p in trigger] == ["lost-acknowledgement-trigger"]


@pytest.mark.req("FP-14", "FT-09")
def test_the_reference_stock_is_consistent_before_the_relay_runs() -> None:
    tables = _fixture()
    reserved: dict[object, int] = {}
    for row in tables["public.stock_reservations"]:
        reserved[row["product_id"]] = reserved.get(row["product_id"], 0) + int(str(row["quantity"]))
    for item in tables["public.stock_items"]:
        assert item["reserved"] == reserved.get(item["product_id"], 0)
        assert int(str(item["reserved"])) <= int(str(item["on_hand"]))
    ids = [r["event_id"] for r in tables["public.stock_reservations"]]
    assert len(ids) == len(set(ids))


@pytest.mark.req("FP-12", "FP-14", "FT-09")
def test_the_oracle_checks_the_invariant_after_relay_and_drain() -> None:
    spec = OracleSpec.model_validate(yaml.safe_load((EXAMPLE / "oracle.yaml").read_text(encoding="utf-8")))
    assert [(a.kind, getattr(a, "request", None)) for a in spec.actions] == [
        ("http", "relay_run"),
        ("http", "consumer_drain"),
    ]
    assert spec.requests["relay_run"].service == "orders"
    assert spec.requests["consumer_drain"].service == "dispatcher"
    assert spec.negative_control is not None and spec.negative_control.fixture_ref == "generated:negative"
    assert set(spec.reference_failure.failed_check_ids) == {
        "reservation-applied-once",
        "api-reserved-within-on-hand",
        "db-reserved-within-on-hand",
    }
    assert spec.repetitions >= 3 and not spec.symptom_only


@pytest.mark.req("FP-14", "FT-09")
def test_the_oracle_declares_the_fault_the_product_injects() -> None:
    spec = OracleSpec.model_validate(yaml.safe_load((EXAMPLE / "oracle.yaml").read_text(encoding="utf-8")))
    assert len(spec.fault_proxies) == 1
    proxy = spec.fault_proxies[0]
    assert (proxy.target_service, proxy.protocol, proxy.direction) == ("inventory", "http", "outbound")
    assert proxy.seed == 20261223
    (scenario,) = proxy.scenarios
    assert scenario.kind == "retry" and scenario.fail_first_n == 1 and scenario.mode == "http_503"
    assert scenario.methods == ["POST"] and scenario.path_prefix == "/events/evt-4071/"
    manifest = load_app_manifest(EXAMPLE / "bugclone.app.yaml")
    inventory = next(s for s in manifest.services if s.name == "inventory")
    assert proxy.port in (None, inventory.internal_port)
    for source in (EXAMPLE / "app").glob("*.py"):
        text = source.read_text(encoding="utf-8")
        assert "APP_FAULT_INJECTION" not in text and "relay_fault" not in text, source.name


@pytest.mark.req("FP-14", "FT-09")
def test_the_fault_evidence_checker_reads_a_capsule(tmp_path: Path) -> None:
    import zipfile

    from bugclone_domain.models.faults import FaultEvent, FaultEventLog

    oracle = yaml.safe_load((EXAMPLE / "oracle.yaml").read_text(encoding="utf-8"))
    spec = OracleSpec.model_validate(oracle)
    profile = spec.fault_proxies[0]

    def event(seq: int, attempt: int, action: str) -> FaultEvent:
        return FaultEvent(
            seq=seq,
            at_ms=seq,
            scenario="retry",
            scenario_index=0,
            action=action,  # type: ignore[arg-type]
            attempt=attempt,
            method="POST",
            path="/events/evt-4071/apply",
            status=503 if action == "failed" else None,
        )

    events = [event(0, 1, "failed"), event(1, 1, "passed"), event(0, 2, "failed"), event(1, 2, "passed")]
    log = FaultEventLog(profile_fingerprint=profile.fingerprint(), events=events)
    attempts = {"eval:verify:0": 1, "eval:verify:1": 2, "eval:negative:0": 3}
    report = {
        "fault_proxies": [
            {
                "target_service": "inventory",
                "profile_fingerprint": profile.fingerprint(),
                "event_count": len(events),
                "evaluation_attempts": attempts,
            }
        ]
    }
    capsule = tmp_path / "c.bcz"
    with zipfile.ZipFile(capsule, "w") as archive:
        archive.writestr("tests/oracle.yaml", yaml.safe_dump(oracle))
        archive.writestr("app/launch-template.yaml", yaml.safe_dump({"fault_proxies": oracle["fault_proxies"]}))
        archive.writestr("reports/reproduction-report.json", json.dumps(report))
        archive.writestr("evidence/fault-events-inventory.json", log.model_dump_json())
    script = REPO_ROOT / "scripts" / "demo" / "check_fault_evidence.py"

    def run(*extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(script), str(capsule), *extra], capture_output=True, text=True, timeout=60, check=False
        )

    ok = run("--expect-failed", "/events/evt-4071/")
    assert ok.returncode == 0, ok.stdout + ok.stderr
    summary = json.loads(ok.stdout)
    assert summary["proxies"][0]["injected_per_verification"] == [1, 1]
    assert summary["proxies"][0]["injected_per_negative_control"] == [0]
    # an injected failure in the negative control is not the declared fault
    report["fault_proxies"][0]["evaluation_attempts"] = {"eval:verify:0": 1, "eval:negative:0": 2}
    with zipfile.ZipFile(capsule, "w") as archive:
        archive.writestr("tests/oracle.yaml", yaml.safe_dump(oracle))
        archive.writestr("app/launch-template.yaml", yaml.safe_dump({"fault_proxies": oracle["fault_proxies"]}))
        archive.writestr("reports/reproduction-report.json", json.dumps(report))
    missing = run()
    assert missing.returncode == 1 and "fault-events-inventory.json is missing" in missing.stdout


@pytest.mark.req("FP-14", "FT-09")
def test_the_fix_makes_the_consumer_idempotent_and_touches_one_file() -> None:
    patch = (EXAMPLE / "patches" / "fix-idempotent-consumer.patch").read_text(encoding="utf-8")
    touched = {line.split(" b/", 1)[1] for line in patch.splitlines() if line.startswith("diff --git ")}
    assert touched == {"app/reservations.py"}
    assert "NOT EXISTS" in patch


@pytest.mark.req("FR-48", "T-32")
def test_the_demo_runner_and_repository_setup_know_the_case(scripts: tuple[ModuleType, ModuleType]) -> None:
    _stack, run_demo = scripts
    case = run_demo.CASES["demo-events"]
    assert case.directory == EXAMPLE and case.oracle_path.is_file()
    assert case.default_plan == "approved-oracle"
    setup = (REPO_ROOT / "scripts" / "demo" / "setup_demo_repos.py").read_text(encoding="utf-8")
    assert '"demo-events"' in setup


@pytest.mark.req("FR-48", "T-32")
def test_the_workflow_fails_unless_verified_and_replayed_on_a_fresh_runner() -> None:
    doc = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    triggers = doc.get("on") or doc.get(True)
    assert "workflow_dispatch" in triggers and "schedule" in triggers
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "--case demo-events" in text
    assert '"VERIFIED_REPRODUCTION"' in text and '"VERIFIED_ON_PATCH"' in text
    assert "bugclone replay" in text and "--require-signature" in text
    assert "check_fault_evidence.py" in text and "--expect-failed /events/evt-4071/" in text
    assert doc["jobs"]["replay"]["needs"] == "produce"
