# SPDX-License-Identifier: Apache-2.0
"""Choice of the PostgreSQL client tools for backup/restore (FT-22, NFR-19).

``pg_dump``/``pg_restore`` from ``PATH`` are used only when their major version matches the server's; a newer
host client writes statements an older server rejects (``SET transaction_timeout`` from client 17+ against a
16 server), so the pinned image is used instead when its major version matches.
"""

from __future__ import annotations

import pytest

from bugclone_api import backup
from bugclone_domain.errors import BackendUnavailableError


def _target(server_major: int | None) -> backup._PgTarget:
    return backup._PgTarget("127.0.0.1", 5432, "postgres", "pw", "db", server_major=server_major)


def _which(available: set[str]) -> object:
    return lambda name: f"/usr/bin/{name}" if name in available else None


@pytest.mark.req("FT-22", "NFR-19")
@pytest.mark.parametrize(
    ("available", "host_major", "server_major", "image", "expected"),
    [
        ({"pg_restore", "docker"}, 16, 16, "postgres:16.16-alpine", "host"),
        ({"pg_restore", "docker"}, 18, 16, "postgres:16.16-alpine", "docker"),
        ({"pg_restore", "docker"}, 18, 17, "postgres:16.16-alpine", "host"),
        ({"pg_restore"}, 18, 16, "postgres:16.16-alpine", "host"),
        ({"pg_restore", "docker"}, 18, None, "postgres:16.16-alpine", "host"),
        ({"pg_restore", "docker"}, None, 16, "postgres:16.16-alpine", "docker"),
        ({"docker"}, None, 16, "postgres:16.16-alpine", "docker"),
    ],
)
def test_pg_tool_prefers_a_client_with_the_server_major_version(
    available: set[str],
    host_major: int | None,
    server_major: int | None,
    image: str,
    expected: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(backup.shutil, "which", _which(available))
    monkeypatch.setattr(backup, "_tool_major", lambda path: host_major)
    monkeypatch.setenv(backup.PG_TOOLS_IMAGE_ENV, image)
    argv, env = backup._pg_tool("pg_restore", _target(server_major), ["--dbname", "db"])
    if expected == "host":
        assert argv[0] == "/usr/bin/pg_restore"
    else:
        assert argv[:2] == ["docker", "run"] and image in argv
    assert env["PGPASSWORD"] == "pw" and "pw" not in argv


@pytest.mark.req("FT-22", "NFR-19")
@pytest.mark.parametrize(
    ("platform", "expected_host", "expected_flag"),
    [
        ("linux", "127.0.0.1", "--network=host"),
        ("win32", "host.docker.internal", "--add-host=host.docker.internal:host-gateway"),
        ("darwin", "host.docker.internal", "--add-host=host.docker.internal:host-gateway"),
    ],
)
def test_pg_tool_container_reaches_a_loopback_server(
    platform: str, expected_host: str, expected_flag: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # On a Linux engine the host gateway cannot reach a port published on 127.0.0.1 only, so the client
    # container shares the host network; Docker Desktop forwards host.docker.internal to the host loopback.
    monkeypatch.setattr(backup.shutil, "which", _which({"docker"}))
    monkeypatch.setattr(backup.sys, "platform", platform)
    monkeypatch.setenv(backup.PG_TOOLS_IMAGE_ENV, "postgres:16.16-alpine")
    argv, _ = backup._pg_tool("pg_dump", _target(16), [])
    assert expected_flag in argv
    assert argv[argv.index("--host") + 1] == expected_host


@pytest.mark.req("FT-22", "NFR-19")
def test_pg_tool_without_client_or_docker_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backup.shutil, "which", _which(set()))
    with pytest.raises(BackendUnavailableError):
        backup._pg_tool("pg_dump", _target(16), [])


@pytest.mark.req("FT-22", "NFR-19")
@pytest.mark.parametrize(
    ("text", "major"),
    [
        ("pg_restore (PostgreSQL) 18.7 (Ubuntu 18.7-1.pgdg26.04+5)", 18),
        ("pg_dump (PostgreSQL) 16.16", 16),
        ("garbage", None),
    ],
)
def test_client_major_version_is_parsed(text: str, major: int | None) -> None:
    assert backup._parse_major(text) == major
    assert backup._parse_major("postgres:16.16-alpine".split(":", 1)[1]) == 16
