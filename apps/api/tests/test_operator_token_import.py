# SPDX-License-Identifier: Apache-2.0
"""First operator credential of a Helm install (FR-47, NFR-25, FP-26).

The chart generates a random ``bct_`` token into a Kubernetes Secret; the migration job registers its
SHA-256 digest as a personal (non-bootstrap) token of the local owner. The plaintext only ever lives in
the Secret: it is never printed, logged or stored in the database.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from bugclone_api.bootstrap import register_operator_token
from bugclone_api.db import Database
from bugclone_api.db.models import ServiceToken
from bugclone_api.services import tokens
from bugclone_api.services._common import utcnow
from bugclone_api.settings import Settings
from bugclone_domain.errors import ValidationFailedError


def _token() -> str:
    return "bct_" + secrets.token_urlsafe(32)


@pytest.mark.req("FR-47", "NFR-25", "FP-26")
@pytest.mark.security
async def test_registers_the_secret_token_once_and_stores_only_its_digest(tmp_path: Path) -> None:
    settings = Settings(home=tmp_path / "home")
    token = _token()
    first = await register_operator_token(settings, token, name="helm-initial-operator", ttl_days=30)
    assert first["status"] == "registered" and first["token_id"]
    assert token not in json.dumps(first)
    again = await register_operator_token(settings, token, name="helm-initial-operator", ttl_days=30)
    assert again["status"] == "unchanged" and again["token_id"] == first["token_id"]
    db = Database(settings.resolved_database_url())
    try:
        async with db.session() as session:
            found = await tokens.find_active(session, token)
            assert found is not None
            row, principal = found
            assert row.is_bootstrap is False, "usable remotely: not a loopback-only bootstrap token"
            assert principal.is_bootstrap_admin and principal.subject == tokens.BOOTSTRAP_SUBJECT
            assert row.name == "helm-initial-operator" and row.token_prefix == token[:12]
            assert {s.value for s in tokens.ALL_SCOPES} == set(row.scopes)
            assert row.expires_at - utcnow() <= timedelta(days=30)
            digests = (await session.execute(select(ServiceToken.token_digest))).scalars().all()
            assert digests == [tokens.digest_token(token)]
    finally:
        await db.dispose()
    assert token.encode() not in (settings.home / "bugclone.db").read_bytes()


@pytest.mark.req("FR-47", "NFR-25")
@pytest.mark.security
async def test_expired_or_revoked_secret_token_is_reported_not_revived(tmp_path: Path) -> None:
    settings = Settings(home=tmp_path / "home")
    token = _token()
    first = await register_operator_token(settings, token, name="helm-initial-operator", ttl_days=1)
    db = Database(settings.resolved_database_url())
    try:
        async with db.transaction() as session:
            row = await session.get(ServiceToken, first["token_id"])
            assert row is not None
            row.revoked_at = utcnow()
    finally:
        await db.dispose()
    result = await register_operator_token(settings, token, name="helm-initial-operator", ttl_days=1)
    assert result["status"] == "revoked_or_expired" and result["token_id"] == first["token_id"]
    assert "rotate" in result["remediation"]


@pytest.mark.req("FR-47", "NFR-25")
@pytest.mark.security
@pytest.mark.parametrize("value", ["", "bct_short", "ghp_" + "a" * 43, "bct_" + "a" * 42 + "!", "bct_" + "a" * 200])
async def test_malformed_tokens_are_refused(tmp_path: Path, value: str) -> None:
    with pytest.raises(ValidationFailedError):
        await register_operator_token(Settings(home=tmp_path / "home"), value, name="x", ttl_days=1)


@pytest.mark.req("FR-48", "FR-47", "FP-26")
@pytest.mark.security
def test_operator_token_cli_reads_the_env_and_never_prints_the_token(tmp_path: Path) -> None:
    home = tmp_path / "cli-home"
    token = _token()
    env = {k: v for k, v in os.environ.items() if not k.startswith("BUGCLONE_")}
    argv = [sys.executable, "-m", "bugclone_api", "operator-token", "--home", str(home)]
    argv += ["--from-env", "BCTEST_OPERATOR_TOKEN", "--name", "helm-initial-operator", "--days", "7"]
    skipped = subprocess.run(argv, capture_output=True, text=True, timeout=120, env=env, check=False)
    assert skipped.returncode == 0, skipped.stderr
    assert json.loads(skipped.stdout)["status"] == "skipped"
    done = subprocess.run(
        argv, capture_output=True, text=True, timeout=120, env={**env, "BCTEST_OPERATOR_TOKEN": token}, check=False
    )
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout)["status"] == "registered"
    assert token not in done.stdout and token not in done.stderr
    bad = subprocess.run(
        argv, capture_output=True, text=True, timeout=120, env={**env, "BCTEST_OPERATOR_TOKEN": "nope"}, check=False
    )
    assert bad.returncode == 2 and "nope" not in bad.stdout + bad.stderr
