# SPDX-License-Identifier: Apache-2.0
"""AdapterProtocol v1 contract kit on every built-in app adapter."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bugclone_adapter_sdk.contract_kit import run_app_adapter_contract, run_lifecycle_contract
from bugclone_adapters_apps import get_app_adapter, list_app_adapters

SYNTHETIC = {
    "django": {
        "manage.py": "",
        "requirements.txt": "Django==5.2\npsycopg==3.3.10\n",
        "Dockerfile": "FROM python:3.12.12-slim-bookworm\nEXPOSE 8000\n",
        "site/urls.py": "urlpatterns = [path('health/', health)]\n",
    },
    "nestjs": {
        "package.json": json.dumps({"dependencies": {"@nestjs/core": "^11", "pg": "^8"}}),
        "Dockerfile": "FROM node:24.19.0-alpine3.24\nEXPOSE 3000\n",
        "src/app.controller.ts": "@Controller()\nexport class C { @Get('healthz') h() {} }\n",
    },
    "generic-http": {"Dockerfile": "FROM busybox:1.37\nEXPOSE 8080\n"},
}
DEMO_SOURCES = {
    "compose-generic": "demo-data-only",
    "fastapi-postgres": "demo-order-system",
    "node-express-postgres": "demo-api",
}


@pytest.mark.req("FP-01", "FT-01", "FR-10")
@pytest.mark.parametrize("name", sorted(m.name for m in list_app_adapters()))
async def test_builtin_adapter_passes_contract_kit(
    name: str, examples_dir: Path, make_snapshot, source_for, fixture_ref, tmp_path: Path
) -> None:
    if name in DEMO_SOURCES:
        root = examples_dir / DEMO_SOURCES[name]
    else:
        root = make_snapshot(SYNTHETIC[name])
    scratch = tmp_path / "contract-scratch"
    scratch.mkdir()
    report = await run_app_adapter_contract(
        get_app_adapter(name),
        source=source_for(root, commit="0123456789abcdef", snapshot_sha256="cd" * 32),
        fixture=fixture_ref(),
        scratch_dir=scratch,
    )
    report.assert_passed()
    assert any(c.name.startswith("lifecycle.") for c in report.checks)


@pytest.mark.req("FP-01", "FT-01")
@pytest.mark.parametrize("name", sorted(m.name for m in list_app_adapters()))
async def test_builtin_adapter_lifecycle_contract(name: str) -> None:
    (await run_lifecycle_contract(get_app_adapter(name))).assert_passed()
