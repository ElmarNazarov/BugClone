# SPDX-License-Identifier: Apache-2.0
"""Test kit for the datastore adapter tests (IR builders and Docker helpers).

Docker helpers start pinned images on random loopback ports (``-p 127.0.0.1::<port>``), name every
container ``bctest-ds-*`` and always remove it. When Docker is unavailable the tests skip cleanly.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from bugclone_domain.models.dataset import Column, ColumnKind, ColumnType, DatasetSchema, Fixture, ForeignKey, Table

DATA = Path(__file__).parent / "data"
PG_IMAGE = "postgres:16-alpine"
MYSQL_IMAGE = "mysql:8.4"
MONGO_IMAGE = "mongo:7.0"
REDIS_IMAGE = "redis:7.4-alpine"
RESERVED_PORTS = range(7460, 7463)
PASSWORD = "bctest"  # throwaway credential of a loopback-only test container


def read_data(name: str) -> str:
    return (DATA / name).read_text(encoding="utf-8")


def load_json(name: str) -> Any:
    return json.loads(read_data(name))


# ---------------------------------------------------------------------------- IR builders
def col(
    name: str,
    kind: ColumnKind = ColumnKind.INTEGER,
    *,
    nullable: bool = True,
    default: str = "none",
    generated: bool = False,
    enum_values: list[str] | None = None,
    length: int | None = None,
) -> Column:
    return Column(
        name=name,
        type=ColumnType(kind=kind, enum_values=enum_values, length=length),
        nullable=nullable,
        default=default,  # type: ignore[arg-type]
        generated=generated,
    )


def fk(
    name: str,
    columns: list[str],
    ref_table: str,
    ref_columns: list[str] | None = None,
    *,
    deferrable: bool = False,
) -> ForeignKey:
    return ForeignKey(
        name=name,
        columns=columns,
        ref_table=ref_table,
        ref_columns=ref_columns or ["id"],
        deferrable=deferrable,
        initially_deferred=deferrable,
    )


def table(
    name: str, columns: list[Column], *, pk: list[str] | None = None, fks: list[ForeignKey] | None = None
) -> Table:
    return Table(name=name, columns=columns, primary_key=pk if pk is not None else ["id"], foreign_keys=fks or [])


def schema(engine: str, *tables: Table) -> DatasetSchema:
    return DatasetSchema(engine=engine, tables=list(tables))  # type: ignore[arg-type]


# ---------------------------------------------------------------------------- docker
def docker_cmd(*args: str, timeout: float = 120, check: bool = True, stdin: str | None = None) -> str:
    proc = subprocess.run(
        ["docker", *args],
        input=stdin.encode("utf-8") if stdin is not None else None,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    if check and proc.returncode != 0:
        raise RuntimeError(f"docker {args[0]} failed: {proc.stderr.decode('utf-8', 'replace')[-2000:]}")
    return proc.stdout.decode("utf-8", "replace")


def docker_available() -> bool:
    if shutil.which("docker") is None:
        return False
    try:
        subprocess.run(
            ["docker", "info", "--format", "{{.ServerVersion}}"], capture_output=True, timeout=20, check=True
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def image_available(image: str) -> bool:
    try:
        subprocess.run(["docker", "image", "inspect", image], capture_output=True, timeout=30, check=True)
        return True
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        subprocess.run(["docker", "pull", image], capture_output=True, timeout=600, check=True)
    except (OSError, subprocess.SubprocessError):
        return False
    return True


@dataclass
class Container:
    name: str
    port: int

    def exec(
        self, *argv: str, stdin: str | None = None, env: dict[str, str] | None = None, timeout: float = 120
    ) -> str:
        env_args = [item for key, value in (env or {}).items() for item in ("-e", f"{key}={value}")]
        interactive = ["-i"] if stdin is not None else []
        return docker_cmd("exec", *interactive, *env_args, self.name, *argv, stdin=stdin, timeout=timeout)

    def exec_result(self, *argv: str, stdin: str | None = None, env: dict[str, str] | None = None) -> tuple[int, str]:
        env_args = [item for key, value in (env or {}).items() for item in ("-e", f"{key}={value}")]
        interactive = ["-i"] if stdin is not None else []
        proc = subprocess.run(
            ["docker", "exec", *interactive, *env_args, self.name, *argv],
            input=stdin.encode("utf-8") if stdin is not None else None,
            capture_output=True,
            timeout=120,
            check=False,
        )
        return proc.returncode, (proc.stdout + proc.stderr).decode("utf-8", "replace")


def start_container(engine: str, image: str, container_port: int, env: dict[str, str], cmd: list[str]) -> Container:
    if not docker_available():
        pytest.skip("Docker engine is not available")
    if not image_available(image):
        pytest.skip(f"Docker image {image} is not available")
    name = f"bctest-ds-{engine}-{uuid.uuid4().hex[:10]}"
    env_args = [item for key, value in env.items() for item in ("-e", f"{key}={value}")]
    docker_cmd("run", "-d", "--rm", "--name", name, "-p", f"127.0.0.1::{container_port}", *env_args, image, *cmd)
    try:
        mapping = docker_cmd("port", name, f"{container_port}/tcp").strip().splitlines()[0]
        port = int(mapping.rsplit(":", 1)[1])
        if port in RESERVED_PORTS:
            raise RuntimeError("docker assigned a reserved BugClone port")
    except Exception:
        docker_cmd("rm", "-f", name, check=False)
        raise
    return Container(name=name, port=port)


def wait_ready(probe: Callable[[], bool], timeout: float, container: Container) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if probe():
                return
        except Exception:
            pass
        time.sleep(1.0)
    logs = docker_cmd("logs", "--tail", "30", container.name, check=False)
    raise RuntimeError(f"container {container.name} did not become ready: {logs[-1500:]}")


def unique_name(prefix: str = "bctest") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


# ---------------------------------------------------------------------------- shared fixtures
def pg_valid_fixture() -> Fixture:
    """A fixture for tests/data/pg_schema.sql exercising cycles, composite keys and awkward text."""
    return Fixture(
        tables={
            "public.customers": [
                {"id": 1, "email": "a@example.test", "name": "Ünïcødé 🚀 O'Brien \\", "region": "EU", "credit": "0.10"},
                {"id": 2, "email": "b@example.test", "name": "B", "region": "US", "referred_by": 1, "vip": True},
            ],
            "public.warehouses": [{"region": "EU", "code": "W1", "name": "Main", "manager_id": 10}],
            "public.employees": [
                {"id": 10, "warehouse_region": "EU", "warehouse_code": "W1", "manager_id": 11},
                {"id": 11, "warehouse_region": "EU", "warehouse_code": "W1", "manager_id": None},
            ],
            "public.departments": [{"id": 1, "name": "D", "head_team_id": 5}],
            "public.teams": [{"id": 5, "department_id": 1, "label": "T"}],
            "public.orders": [
                {
                    "id": 3,
                    "customer_id": 1,
                    "status": "paid",
                    "ordered": 2,
                    "shipped": 1,
                    "meta": '{"k": [1, "é"]}',
                    "external_ref": "6F1C2A8E-3B1D-4A8E-9A55-0A7A1C2B3D4E",
                }
            ],
            "public.order_items": [
                {"order_id": 3, "line_no": 1, "sku": "ABC-1", "quantity": 2, "unit_price": "2.50", "total": "5.00"}
            ],
            "public.shipments": [{"id": 4, "order_id": 3, "line_no": 1, "qty": 1, "shipped_on": "2024-02-29"}],
        }
    )
