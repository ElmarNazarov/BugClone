# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import respx
from typer.testing import CliRunner, Result

from bugclone_capsule import CapsuleInputs, build_capsule, write_bcz
from bugclone_cli.main import app
from bugclone_domain.enums import CapsuleVariant, ExportGate, OracleOutcome, SourceKind, Verdict
from bugclone_domain.models.app import AppSpec, ServiceSpec
from bugclone_domain.models.capsule import CapsulePrivacy, CapsuleRuntime, CapsuleSource, CapsuleVerification
from bugclone_domain.models.oracle import OracleResult, OracleSpec

BASE = "http://127.0.0.1:7460"
API = BASE + "/api/v1"
NOW = "2026-12-20T00:00:00Z"
COMMIT = "0123456789abcdef0123456789abcdef01234567"


class P:
    """Minimal valid API payloads."""

    project = {
        "id": "p1",
        "slug": "demo",
        "name": "demo",
        "status": "ACTIVE",
        "policy_version": 1,
        "policy": {},
        "owner_id": "u1",
        "created_at": NOW,
        "version": 3,
    }
    case = {
        "id": "c1",
        "project_id": "p1",
        "title": "Overshipment",
        "category": "ui_api_data",
        "run_profile": "local_trusted",
        "data_mode": "synthetic_only",
        "budgets": {},
        "external_provider_allowed": False,
        "state": "DRAFT",
        "created_by": "u1",
        "created_at": NOW,
        "updated_at": NOW,
        "version": 1,
    }
    artifact = {
        "id": "a1",
        "project_id": "p1",
        "sha256": "0" * 64,
        "media_type": "image/png",
        "bytes": 4,
        "role": "screenshot",
        "classification": "PROJECT_SANITIZED",
        "status": "VALIDATED",
        "uploader_id": "u1",
        "created_at": NOW,
    }
    run = {
        "id": "r1",
        "case_id": "c1",
        "project_id": "p1",
        "kind": "reproduce",
        "status": "QUEUED",
        "workflow_id": "wf-1",
        "created_by": "u1",
        "created_at": NOW,
        "next_poll_seconds": 1,
    }
    approval = {
        "id": "ap1",
        "project_id": "p1",
        "case_id": "c1",
        "approval_type": "EXPORT_CAPSULE",
        "scope": {"approval_type": "EXPORT_CAPSULE", "project_id": "p1", "spec_hash": "sha256:00", "action": "export"},
        "scope_hash": "sha256:abcdef0123456789aaaa",
        "status": "PENDING",
        "requested_by": "u1",
        "created_at": NOW,
        "expires_at": NOW,
    }
    capsule = {
        "id": "cap1",
        "case_id": "c1",
        "run_id": "r1",
        "variant": "SOURCE_REFERENCE",
        "verification_state": "VERIFIED",
        "export_gate": "PASSED",
        "created_at": NOW,
        "artifact_id": "a9",
        "pending_approval_id": "ap9",
    }
    campaign = {
        "id": "cm1",
        "project_id": "p1",
        "status": "EXPLORING",
        "spec": {"project_id": "p1", "source_ref": "s1"},
        "spec_hash": "sha256:22",
        "created_by": "u1",
        "created_at": NOW,
    }
    report = {
        "run_id": "r1",
        "case_id": "c1",
        "kind": "reproduce",
        "status": "COMPLETED",
        "verdict": "VERIFIED_REPRODUCTION",
        "root_cause": "UNKNOWN",
        "fix_verdict": "NOT_TESTED",
        "export_gate": "PASSED",
        "summary": "3/3 fresh replays matched",
        "verification": {"matched_replays": 3, "total_replays": 3, "negative_control": "PASS"},
        "limitations": ["demo only"],
    }
    token = {
        "id": "t1",
        "principal_id": "u3",
        "name": "ci",
        "scopes": ["run:read"],
        "expires_at": NOW,
        "token": "bct_plaintext_secret",
    }

    @staticmethod
    def page(*items: dict[str, Any], next_cursor: str | None = None) -> dict[str, Any]:
        return {"items": list(items), "next_cursor": next_cursor}

    @staticmethod
    def event(seq: int, event_type: str = "stage_started", **payload: Any) -> dict[str, Any]:
        return {"run_id": "r1", "seq": seq, "event_type": event_type, "occurred_at": NOW, "payload": payload}

    @staticmethod
    def sse(*events: dict[str, Any]) -> bytes:
        return "".join(f"id: {e['seq']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()


@pytest.fixture
def payloads() -> type[P]:
    return P


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in ("BUGCLONE_TOKEN", "BUGCLONE_API_URL", "BUGCLONE_ALLOW_INSECURE_HTTP", "CI"):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "home"
    monkeypatch.setenv("BUGCLONE_HOME", str(path))
    return path


Invoke = Callable[..., Result]


@pytest.fixture
def cli(home: Path) -> Invoke:
    runner = CliRunner()

    def invoke(*args: str, input: str | None = None, env: dict[str, str] | None = None) -> Result:
        merged = {"BUGCLONE_TOKEN": "t-test", "BUGCLONE_API_URL": BASE, **(env or {})}
        return runner.invoke(app, list(args), input=input, env=merged)

    return invoke


@pytest.fixture
def api() -> Iterator[respx.MockRouter]:
    with respx.mock(base_url=API, assert_all_called=False) as router:
        yield router


@pytest.fixture(autouse=True)
def fast_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    import anyio.lowlevel

    async def no_sleep(seconds: float) -> None:
        await anyio.lowlevel.checkpoint()

    monkeypatch.setattr("bugclone_sdk.client._sleep", no_sleep)
    monkeypatch.setattr("bugclone_sdk._http._sleep", no_sleep)


def make_capsule_inputs(**overrides: Any) -> CapsuleInputs:
    oracle = OracleSpec.model_validate(
        {
            "oracle_id": "overshipment",
            "requests": {"get_order": {"method": "GET", "path": "/orders/1", "operation_id": "get_order"}},
            "expected": [{"kind": "http_status", "request": "get_order", "equals": 200}],
            "reference_failure": {"category": "http_error", "predicate": "status == 500"},
            "negative_control": {"fixture_ref": "generated:negative"},
        }
    )
    base: dict[str, Any] = {
        "capsule_id": "cap1",
        "case_id": "c1",
        "run_id": "r1",
        "created_at": datetime(2026, 12, 20, tzinfo=UTC),
        "title": "Overshipment",
        "expected_result": "shipped exceeds ordered",
        "variant": CapsuleVariant.SOURCE_REFERENCE,
        "verdict": Verdict.VERIFIED_REPRODUCTION,
        "source": CapsuleSource(kind=SourceKind.GIT_REVISION, commit=COMMIT),
        "runtime": CapsuleRuntime(images=["postgres:17.2-alpine"], adapter="fastapi-postgres"),
        "seed": 42,
        "verification": CapsuleVerification(matched_replays=3, total_replays=3, negative_control="PASS"),
        "privacy": CapsulePrivacy(gate=ExportGate.PASSED),
        "app_spec": AppSpec(
            source={"commit": COMMIT},
            adapter="fastapi-postgres",
            services=[ServiceSpec(name="api", role="backend", internal_port=8000)],
        ),
        "launch_template": {
            "services": [{"name": "db", "role": "target_database", "image": "postgres:17.2-alpine"}],
            "runtime": {"profile": "local_trusted", "network": "isolated"},
        },
        "schema_sql": "CREATE TABLE orders (id int primary key, ordered int, shipped int);\n",
        "fixture_sql": "INSERT INTO orders VALUES (1, 15, 15);\n",
        "dataset_spec": {"seed": 42},
        "oracle": oracle,
        "test_api_py": "def test_overshipment():\n    assert True\n",
        "test_ui_spec_ts": "test('ui', async () => {});\n",
        "negative_control_fixture_sql": "INSERT INTO orders VALUES (1, 15, 0);\n",
        "normalized_reference": {"signature_id": "sha256:abc"},
        "replay_results": [
            OracleResult(run_id="r1", run_index=i, outcome=OracleOutcome.MATCHED_FAILURE, preconditions_pass=True)
            for i in (1, 2, 3)
        ],
        "reproduction_report": {"verdict": "VERIFIED_REPRODUCTION"},
        "privacy_report": {"gate": "PASSED"},
    }
    base.update(overrides)
    return CapsuleInputs.model_validate(base)


@pytest.fixture
def capsule_bcz(tmp_path: Path) -> Path:
    folder = tmp_path / "capsule-src"
    build_capsule(out_dir=folder, inputs=make_capsule_inputs())
    out = tmp_path / "demo.bcz"
    write_bcz(folder, out)
    return out


def parse_json(result: Result) -> Any:
    return json.loads(result.stdout)


@pytest.fixture
def as_json() -> Callable[[Result], Any]:
    return parse_json
