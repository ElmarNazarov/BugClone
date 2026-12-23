# SPDX-License-Identifier: Apache-2.0
"""Production-grade backup profile of the Compose stack (Master §19.7 RPO <= 15 min, NFR-19, FT-22).

``infrastructure/compose/compose.backup.yaml`` adds a scheduled ``backup`` service that runs
``infrastructure/compose/backup/bugclone-backup.sh``. The overlay is checked statically; the script is
run with stand-ins for ``pg_dump``/``psql``/``pg_restore`` (POSIX ``sh``, ``tar`` and ``sha256sum`` are
the real tools). The end-to-end drill with PostgreSQL (write, crash, restore, measured RPO/RTO) runs in
``.github/workflows/ops-targets.yml`` (``scripts/dev/ops_targets.py backup-drill``).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tarfile
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE = REPO_ROOT / "infrastructure" / "compose"
OVERLAY = COMPOSE / "compose.backup.yaml"
SCRIPT = COMPOSE / "backup" / "bugclone-backup.sh"
RPO_TARGET_S = 15 * 60

SH = shutil.which("sh")
TOOLS = all(shutil.which(tool) for tool in ("tar", "sha256sum", "date", "sort"))
needs_sh = pytest.mark.skipif(SH is None or not TOOLS, reason="POSIX sh, tar and sha256sum are not installed")


def _sh_path(path: Path) -> str:
    """The path as the POSIX tools see it (Git for Windows' tar reads ``C:/x`` as a remote host)."""
    text = path.resolve().as_posix()
    if os.name == "nt" and len(text) > 1 and text[1] == ":":
        return f"/{text[0].lower()}{text[2:]}"
    return text


def _load(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data


def _default(value: str) -> int:
    """``${NAME:-300}`` -> 300."""
    assert value.startswith("${") and ":-" in value, value
    return int(value.split(":-", 1)[1].rstrip("}"))


@pytest.mark.req("FP-27", "NFR-19", "FT-22")
def test_the_backup_overlay_schedules_backups_well_within_the_15_minute_rpo() -> None:
    overlay = _load(OVERLAY)
    local = _load(COMPOSE / "compose.local.yaml")
    backup = overlay["services"]["backup"]
    env = overlay["x-backup-env"]
    interval = _default(env["BUGCLONE_BACKUP_INTERVAL_SECONDS"])
    assert 60 <= interval <= 840, "interval + one backup must stay within the 15-minute RPO"
    assert _default(env["BUGCLONE_BACKUP_KEEP"]) * interval >= 24 * 3600, "at least one day of backups"
    # pg_dump comes from the metadata database's own pinned image (same major version)
    assert backup["image"] == local["services"]["metadata-db"]["image"]
    assert ":latest" not in backup["image"]
    assert backup["command"] == ["loop"]
    assert "bugclone-home:/data:ro" in backup["volumes"]
    assert backup["networks"] == ["metadata"] and "ports" not in backup
    assert backup["cap_drop"] == ["ALL"] and backup["cap_add"] == ["DAC_READ_SEARCH"]
    assert backup["read_only"] is True
    assert backup["healthcheck"]["test"][-1] == "check"
    assert env["PGPASSWORD"].startswith("${BUGCLONE_DB_PASSWORD"), "the password comes from the environment"
    restore = overlay["services"]["restore"]
    assert restore["profiles"] == ["restore"], "restore never starts with the stack"
    assert "bugclone-backups:/backups:ro" in restore["volumes"]
    assert "/var/run/docker.sock" not in str(overlay), "no Docker socket outside the worker"


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    """A backup directory, a home with a token and transient directories, and pg tool stand-ins."""
    home = tmp_path / "home"
    (home / "cas" / "objects").mkdir(parents=True)
    (home / "cas" / "objects" / "a1").write_bytes(b"synthetic artifact bytes")
    (home / "keys").mkdir()
    (home / "keys" / "capsule-ed25519.pem").write_text("synthetic key material\n", encoding="utf-8")
    (home / "token").write_text("bct_synthetic_never_backed_up\n", encoding="utf-8")
    for transient in ("tmp", "sandboxes", "locks"):
        (home / transient).mkdir()
        (home / transient / "junk").write_text("x", encoding="utf-8")
    backups = tmp_path / "backups"
    backups.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls.log"
    stubs = {
        # pg_dump --format=custom --no-password --file FILE
        "pg_dump": 'echo "pg_dump $*" >> "$STUB_LOG"; while [ $# -gt 0 ]; do '
        '[ "$1" = "--file" ] && printf "PGDMP synthetic dump\\n" > "$2"; shift; done',
        "psql": 'echo "psql $*" >> "$STUB_LOG"; case "$*" in *server_version*) echo "16.16" ;; '
        '*pg_tables*) echo "${STUB_TABLES:-0}" ;; esac',
        "pg_restore": 'echo "pg_restore $*" >> "$STUB_LOG"',
    }
    for name, body in stubs.items():
        path = bin_dir / name
        path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8", newline="\n")
        path.chmod(0o755)
    return {
        **{k: v for k, v in os.environ.items() if not k.startswith(("BUGCLONE_", "PG"))},
        "PATH": f"{bin_dir.as_posix()}{os.pathsep}{os.environ.get('PATH', '')}",
        "BUGCLONE_BACKUP_DIR": _sh_path(backups),
        "BUGCLONE_BACKUP_HOME": _sh_path(home),
        "BUGCLONE_BACKUP_INTERVAL_SECONDS": "300",
        "BUGCLONE_BACKUP_KEEP": "2",
        "PGDATABASE": "bugclone",
        "PGPASSWORD": "synthetic-password",
        "STUB_LOG": _sh_path(log),
        "TEST_BACKUP_DIR": str(backups),
        "TEST_LOG": str(log),
    }


def _run(env: dict[str, str], *args: str, **extra: str) -> subprocess.CompletedProcess[str]:
    assert SH is not None
    return subprocess.run(
        [SH, SCRIPT.as_posix(), *args],
        env={**env, **extra},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def _backups(env: dict[str, str]) -> list[Path]:
    return sorted(p for p in Path(env["TEST_BACKUP_DIR"]).iterdir() if p.is_dir())


@needs_sh
@pytest.mark.req("FP-27", "NFR-19", "FT-22")
def test_a_backup_holds_a_consistent_dump_and_the_home_without_the_token(env: dict[str, str]) -> None:
    done = _run(env, "once")
    assert done.returncode == 0, done.stderr
    [backup] = _backups(env)
    assert not backup.name.endswith(".partial")
    assert sorted(p.name for p in backup.iterdir()) == ["BACKUP", "SHA256SUMS", "bugclone-db.dump", "bugclone-home.tar"]
    facts = dict(line.split("=", 1) for line in (backup / "BACKUP").read_text(encoding="utf-8").splitlines())
    assert facts["format"] == "bugclone.compose-backup.v1"
    assert facts["snapshot_started_utc"] <= facts["finished_utc"]
    assert facts["server_version"] == "16.16" and facts["interval_seconds"] == "300"
    assert ":" in facts["home_owner"] and facts["home_mode"].isdigit(), "the restore gives the home back its owner"
    assert (Path(env["TEST_BACKUP_DIR"]) / "LATEST").read_text(encoding="utf-8").strip() == backup.name
    with tarfile.open(backup / "bugclone-home.tar") as tar:
        names = {n.removeprefix("./") for n in tar.getnames()}
    assert {"cas/objects/a1", "keys/capsule-ed25519.pem"} <= names
    assert not names & {"token", "tmp/junk", "sandboxes/junk", "locks/junk"}, "token and transient files left out"
    calls = Path(env["TEST_LOG"]).read_text(encoding="utf-8")
    assert "pg_dump --format=custom --no-password --file" in calls
    assert "synthetic-password" not in calls, "the password never reaches argv"
    assert _run(env, "check").returncode == 0


@needs_sh
@pytest.mark.req("FP-27", "NFR-19")
def test_old_backups_are_pruned_and_half_written_ones_never_count(env: dict[str, str]) -> None:
    backups = Path(env["TEST_BACKUP_DIR"])
    stale = backups / "20200101T000000Z.partial"
    stale.mkdir()
    for stamp in ("20200101T000500Z", "20200101T001000Z"):
        (backups / stamp).mkdir()
        (backups / stamp / "SHA256SUMS").write_text("", encoding="utf-8")
    done = _run(env, "once")
    assert done.returncode == 0, done.stderr
    names = [p.name for p in _backups(env)]
    assert len(names) == 2 and "20200101T000500Z" not in names, "KEEP=2 keeps the two newest"
    assert not stale.exists(), "a half-written backup of a crashed run is removed"
    listed = _run(env, "list").stdout.split()
    assert listed == sorted(names)


@needs_sh
@pytest.mark.req("FP-27", "NFR-19", "FT-22")
def test_restore_needs_an_empty_database_and_home_and_verifies_the_checksums(
    env: dict[str, str], tmp_path: Path
) -> None:
    assert _run(env, "once").returncode == 0
    [backup] = _backups(env)
    target = tmp_path / "restored-home"
    target.mkdir()
    restore_env = {**env, "BUGCLONE_BACKUP_HOME": _sh_path(target)}
    refused = _run(restore_env, "restore", "latest", STUB_TABLES="42")
    assert refused.returncode != 0 and "not empty" in refused.stderr
    (target / "stray").write_text("x", encoding="utf-8")
    refused = _run(restore_env, "restore", "latest")
    assert refused.returncode != 0 and "home is not empty" in refused.stderr
    (target / "stray").unlink()
    assert _run(restore_env, "restore", "../etc").returncode != 0, "only UTC stamps name a backup"
    done = _run(restore_env, "restore", backup.name)
    assert done.returncode == 0, done.stderr
    assert (target / "cas" / "objects" / "a1").read_bytes() == b"synthetic artifact bytes"
    assert not (target / "token").exists()
    assert "pg_restore --no-password --no-owner --exit-on-error --dbname bugclone" in Path(env["TEST_LOG"]).read_text(
        encoding="utf-8"
    )
    # a tampered backup is refused
    for child in target.iterdir():
        shutil.rmtree(child) if child.is_dir() else child.unlink()
    with (backup / "bugclone-db.dump").open("ab") as dump:
        dump.write(b"tampered")
    tampered = _run(restore_env, "restore", "latest")
    assert tampered.returncode != 0 and "SHA256SUMS" in tampered.stderr


@needs_sh
@pytest.mark.req("FP-27", "NFR-19")
def test_the_schedule_and_the_health_check_refuse_bad_settings(env: dict[str, str]) -> None:
    assert _run(env, "check").returncode != 0, "no backup yet is unhealthy"
    for bad in ("59", "86401", "5m", "-1"):
        failed = _run(env, "once", BUGCLONE_BACKUP_INTERVAL_SECONDS=bad)
        assert failed.returncode != 0 and "BUGCLONE_BACKUP_INTERVAL_SECONDS" in failed.stderr
    assert _run(env, "once", BUGCLONE_BACKUP_KEEP="0").returncode != 0
    assert _run(env, "bogus").returncode != 0
