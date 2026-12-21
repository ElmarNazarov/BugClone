# SPDX-License-Identifier: Apache-2.0
"""Shared fixtures for the datastore adapter tests (session-scoped Docker containers, always removed)."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from ds_testkit import (
    MONGO_IMAGE,
    MYSQL_IMAGE,
    PASSWORD,
    PG_IMAGE,
    REDIS_IMAGE,
    Container,
    docker_cmd,
    start_container,
    wait_ready,
)


@pytest.fixture(scope="session")
def pg_container() -> Iterator[Container]:
    container = start_container("pg", PG_IMAGE, 5432, {"POSTGRES_PASSWORD": PASSWORD, "POSTGRES_DB": "postgres"}, [])
    try:

        def ready() -> bool:
            code, _ = container.exec_result("pg_isready", "-U", "postgres", "-h", "127.0.0.1")
            if code != 0:
                return False
            code, _ = container.exec_result("psql", "-U", "postgres", "-h", "127.0.0.1", "-tAc", "SELECT 1")
            return code == 0

        wait_ready(ready, 90, container)
        yield container
    finally:
        docker_cmd("rm", "-f", container.name, check=False)


@pytest.fixture(scope="session")
def mysql_container() -> Iterator[Container]:
    container = start_container(
        "mysql",
        MYSQL_IMAGE,
        3306,
        {"MYSQL_ROOT_PASSWORD": PASSWORD},
        [],
    )
    try:

        def ready() -> bool:
            code, _ = container.exec_result(
                "mysql", "-h", "127.0.0.1", "-uroot", "-e", "SELECT 1", env={"MYSQL_PWD": PASSWORD}
            )
            return code == 0

        wait_ready(ready, 180, container)
        yield container
    finally:
        docker_cmd("rm", "-f", container.name, check=False)


@pytest.fixture(scope="session")
def redis_container() -> Iterator[Container]:
    container = start_container("redis", REDIS_IMAGE, 6379, {}, [])
    try:

        def ready() -> bool:
            code, out = container.exec_result("redis-cli", "ping")
            return code == 0 and out.strip() == "PONG"

        wait_ready(ready, 60, container)
        yield container
    finally:
        docker_cmd("rm", "-f", container.name, check=False)


@pytest.fixture(scope="session")
def mongo_container() -> Iterator[Container]:
    container = start_container("mongo", MONGO_IMAGE, 27017, {}, [])
    try:

        def ready() -> bool:
            code, out = container.exec_result("mongosh", "--quiet", "--norc", "--eval", "db.runCommand({ping: 1}).ok")
            return code == 0 and out.strip().endswith("1")

        wait_ready(ready, 120, container)
        yield container
    finally:
        docker_cmd("rm", "-f", container.name, check=False)
