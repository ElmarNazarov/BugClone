# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

from pathlib import Path

import pytest

from bugclone_adapter_sdk import AdapterLifecycleError
from bugclone_adapters_apps import get_app_adapter


async def spec_for(name: str, root: Path, source_for):
    adapter = get_app_adapter(name)
    return adapter, await adapter.inspect(source_for(root))


@pytest.mark.req("FR-10", "FR-30")
async def test_sql_fixture_plan_loads_schema_then_fixture(examples_dir: Path, source_for, fixture_ref) -> None:
    adapter, spec = await spec_for("fastapi-postgres", examples_dir / "demo-order-system", source_for)
    plan = await adapter.seed_plan(spec, fixture_ref("application/sql"))
    assert (plan.store, plan.format, plan.statements_ref, plan.deferred) == ("db", "sql", "art-fixture-0001", False)
    assert plan.load_order == [["schema_sql:schema.sql"], ["fixture:art-fixture-0001"]]


@pytest.mark.req("FR-10", "FR-30")
async def test_fixture_ir_plan_is_deferred_to_the_datastore(examples_dir: Path, source_for, fixture_ref) -> None:
    adapter, spec = await spec_for("node-express-postgres", examples_dir / "demo-api", source_for)
    plan = await adapter.seed_plan(spec, fixture_ref("application/json; charset=utf-8"))
    assert (plan.format, plan.deferred) == ("fixture_json", True)


@pytest.mark.req("FR-10")
async def test_unknown_media_type_is_schema_mismatch(examples_dir: Path, source_for, fixture_ref) -> None:
    adapter, spec = await spec_for("compose-generic", examples_dir / "demo-data-only", source_for)
    with pytest.raises(AdapterLifecycleError) as exc:
        await adapter.seed_plan(spec, fixture_ref("text/csv"))
    assert exc.value.lifecycle_code == "schema_mismatch"


@pytest.mark.req("FR-10", "TH-06")
@pytest.mark.parametrize("status", ["QUARANTINED", "REJECTED", "REVOKED", "DELETED"])
async def test_unvalidated_fixture_is_denied(examples_dir: Path, source_for, fixture_ref, status: str) -> None:
    adapter, spec = await spec_for("fastapi-postgres", examples_dir / "warehouse-crm", source_for)
    with pytest.raises(AdapterLifecycleError) as exc:
        await adapter.seed_plan(spec, fixture_ref(status=status))
    assert exc.value.lifecycle_code == "permission_denied"


@pytest.mark.req("FR-10")
async def test_app_without_database_is_unsupported(make_snapshot, source_for, fixture_ref) -> None:
    root = make_snapshot({"Dockerfile": "FROM busybox:1.37\nEXPOSE 80\n"})
    adapter, spec = await spec_for("generic-http", root, source_for)
    with pytest.raises(AdapterLifecycleError) as exc:
        await adapter.seed_plan(spec, fixture_ref())
    assert exc.value.lifecycle_code == "unsupported"


@pytest.mark.req("FR-10")
async def test_mongodb_takes_json_documents_only(make_snapshot, source_for, fixture_ref) -> None:
    root = make_snapshot({"compose.yaml": "services:\n  store:\n    image: mongo:8.0.4\n"})
    adapter, spec = await spec_for("compose-generic", root, source_for)
    plan = await adapter.seed_plan(spec, fixture_ref("application/x-ndjson"))
    assert (plan.store, plan.format, plan.load_order) == ("store", "json_documents", [["fixture:art-fixture-0001"]])
    with pytest.raises(AdapterLifecycleError) as exc:
        await adapter.seed_plan(spec, fixture_ref("application/sql"))
    assert exc.value.lifecycle_code == "schema_mismatch"


@pytest.mark.req("FR-10")
async def test_unknown_database_engine_is_unsupported(make_snapshot, source_for, fixture_ref) -> None:
    root = make_snapshot(
        {
            "bugclone.app.yaml": "name: x\nadapter: compose-generic\nservices:\n  - name: store\n"
            "    role: target_database\n    image: example/customdb:1.0\n    internal_port: 7000\n"
        }
    )
    adapter, spec = await spec_for("compose-generic", root, source_for)
    with pytest.raises(AdapterLifecycleError) as exc:
        await adapter.seed_plan(spec, fixture_ref())
    assert exc.value.lifecycle_code == "unsupported"
