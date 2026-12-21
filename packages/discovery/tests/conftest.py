# SPDX-License-Identifier: Apache-2.0
"""Shared fixtures: the in-process warehouse-crm replica, its loaded app model and sandboxes."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from bugclone_discovery.appmodel import LoadedApp, load_app
from bugclone_discovery.replicas import WarehouseReplica
from bugclone_discovery.testing import InProcessSandbox

REPO = Path(__file__).resolve().parents[3]
WAREHOUSE = REPO / "examples" / "warehouse-crm"
DATA = Path(__file__).resolve().parent / "data"


@pytest.fixture(scope="session")
def warehouse_app() -> LoadedApp:
    return load_app(WAREHOUSE)


@pytest.fixture
def fake_warehouse(warehouse_app: LoadedApp):
    def make(**kwargs: Any) -> WarehouseReplica:
        return WarehouseReplica(warehouse_app, **kwargs)

    return make


@pytest.fixture
def inproc_sandbox(fake_warehouse):
    def make(**kwargs: Any) -> InProcessSandbox:
        sandbox_kwargs = {k: kwargs.pop(k) for k in ("fail_runs",) if k in kwargs}
        return InProcessSandbox(fake_warehouse(**kwargs), **sandbox_kwargs)

    return make
