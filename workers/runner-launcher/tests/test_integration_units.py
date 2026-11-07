"""Unit tests for the wave-2 integration contracts (no Docker engine required)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from bugclone_runner.compose_render import render_compose, runtime_labels
from bugclone_runner.constants import LABEL_EXECUTOR_ID, LABEL_MANAGED, LABEL_ROLE, LABEL_RUNTIME_ID, ROLE_BROWSER
from bugclone_runner.docker_cli import DockerCLI
from bugclone_runner.docker_runner import DockerRunner
from bugclone_runner.naming import network_name, project_name
from bugclone_runner.sandbox_state import SandboxRecord

RUNTIME_ID = "01a29021-d01a-73e3-9182-c6e625b01a3c"
EXPIRES = datetime(2026, 12, 1, 13, 0, tzinfo=UTC)


def _offline_runner(tmp_path: Path, **kwargs: Any) -> DockerRunner:
    return DockerRunner(home=tmp_path / "home", docker=DockerCLI(docker=str(tmp_path / "no-docker-here")), **kwargs)


def _record(h: Any, manifest: Any = None) -> SandboxRecord:
    manifest = manifest or h.compile_manifest(h.app_spec())
    return SandboxRecord(
        runtime_id=RUNTIME_ID,
        run_id=manifest.run_id,
        project_id=manifest.project_id,
        executor_id="exec-1",
        manifest=manifest,
        created_at=EXPIRES,
        expires_at=EXPIRES,
        project_name=project_name(RUNTIME_ID),
        network_name=network_name(RUNTIME_ID),
    )


# ------------------------------------------------------------------------------------- labels
@pytest.mark.req("TH-14", "NFR-13")
def test_every_launcher_resource_carries_the_managed_label(tmp_path: Path, h: Any) -> None:
    manifest = h.compile_manifest(h.app_spec())
    labels = runtime_labels(manifest, runtime_id=RUNTIME_ID, executor_id="exec-1", expires_at=EXPIRES, lease_id=None)
    assert labels[LABEL_MANAGED] == "true"
    assert labels[LABEL_RUNTIME_ID] == RUNTIME_ID and labels[LABEL_EXECUTOR_ID] == "exec-1"
    doc = render_compose(
        manifest,
        runtime_id=RUNTIME_ID,
        executor_id="exec-1",
        expires_at=EXPIRES,
        built_images={"api": "bc-x-api:sandbox"},
        env_files={},
        lease_id=None,
    )
    assert doc["networks"]["sandbox"]["labels"][LABEL_MANAGED] == "true"
    for svc in doc["services"].values():
        assert svc["labels"][LABEL_MANAGED] == "true"
    runner = _offline_runner(tmp_path)
    args = runner._label_args(_record(h, manifest), ROLE_BROWSER)
    pairs = {args[i + 1] for i in range(0, len(args), 2) if args[i] == "--label"}
    assert f"{LABEL_MANAGED}=true" in pairs and f"{LABEL_ROLE}={ROLE_BROWSER}" in pairs
    assert f"{LABEL_RUNTIME_ID}={RUNTIME_ID}" in pairs


# ------------------------------------------------------------------------------------- own-transaction scripts
@pytest.mark.req("FR-28", "T-07")
def test_seed_scripts_with_their_own_transaction_run_unwrapped() -> None:
    from bugclone_runner.postgres import COUNTS_MARKER, OWN_TX_PREAMBLE_LINES, own_transaction_script, row_counts_script
    from bugclone_runner.sqltext import SqlTextError, has_transaction_control

    seed = "BEGIN;\nINSERT INTO a VALUES (1);\nSELECT setval(pg_get_serial_sequence('a', 'id'), 1);\nCOMMIT"
    assert has_transaction_control(seed)
    assert not has_transaction_control("INSERT INTO a VALUES ('BEGIN;'); -- COMMIT;")
    assert not has_transaction_control("SELECT $$ COMMIT $$;")
    script = own_transaction_script(seed)
    lines = script.splitlines()
    assert lines[0] == "\\set VERBOSITY sqlstate" and OWN_TX_PREAMBLE_LINES == 1
    assert lines[OWN_TX_PREAMBLE_LINES] == "BEGIN;" and lines[-1] == "COMMIT;"
    assert "SET CONSTRAINTS" not in script and COUNTS_MARKER not in script
    for bad in ("BEGIN;\n\\! id\nCOMMIT;", "BEGIN; COPY t FROM PROGRAM 'id'; COMMIT;"):
        with pytest.raises(SqlTextError):
            own_transaction_script(bad)
    counts = row_counts_script()
    assert "BEGIN READ ONLY;" in counts and counts.rstrip().endswith("ROLLBACK;") and COUNTS_MARKER in counts


@pytest.mark.req("FR-28", "T-07")
def test_rendered_datastore_fixture_is_an_own_transaction_script() -> None:
    import json

    from bugclone_datastores import dependency_groups, get_datastore_adapter
    from bugclone_domain.models.dataset import DatasetSchema, Fixture
    from bugclone_runner.postgres import own_transaction_script
    from bugclone_runner.sqltext import has_transaction_control

    root = Path(__file__).resolve().parents[3] / "examples" / "demo-order-system" / "reference"
    schema = DatasetSchema.model_validate(json.loads((root / "dataset-schema.json").read_text(encoding="utf-8")))
    fixture = Fixture.model_validate(json.loads((root / "fixture.json").read_text(encoding="utf-8")))
    adapter = get_datastore_adapter("postgresql")
    rendered = adapter.render_fixture(schema, fixture, dependency_groups(schema, fixture.tables))
    assert has_transaction_control(rendered)
    own_transaction_script(rendered)  # passes the static checks unchanged
    seed = (root / "seed.sql").read_text(encoding="utf-8")
    assert has_transaction_control(seed)
    own_transaction_script(seed)
