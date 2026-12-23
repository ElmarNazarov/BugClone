# SPDX-License-Identifier: Apache-2.0
"""Idempotent local bootstrap: home layout, migrations, signing key and the owner token file.

Running it again keeps a still-valid token (the file is the source of truth for clients); an invalid,
expired or revoked token is rotated and every older bootstrap token is revoked. Only the token hash
is stored in the database; the plaintext lives only in ``{home}/token`` (mode 0600 on POSIX).
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from sqlalchemy.engine import make_url

from bugclone_api.db import Database, init_db
from bugclone_api.services import tokens
from bugclone_api.settings import Settings
from bugclone_api.signing import load_or_create_key, write_private_file

HOME_DIRS = ("cas", "sandboxes", "snapshots", "demo-repos", "logs", "tmp")


def _read_token(path: Path) -> str | None:
    if not path.is_file():
        return None
    value = path.read_text(encoding="utf-8").strip()
    return value or None


def redacted_url(url: str) -> str:
    return make_url(url).render_as_string(hide_password=True)


async def register_operator_token(settings: Settings, plaintext: str, *, name: str, ttl_days: int) -> dict[str, Any]:
    """Register the first operator token of a Helm install (the chart's generated Secret, read from the
    environment by the migration job). Prints and returns ids only, never the token."""
    await asyncio.to_thread(settings.home.mkdir, parents=True, exist_ok=True)
    db = Database(settings.resolved_database_url())
    try:
        await init_db(db.engine)
        async with db.transaction() as session:
            status, row = await tokens.ensure_registered_token(
                session, plaintext=plaintext.strip(), name=name, ttl_days=ttl_days
            )
            result: dict[str, Any] = {
                "status": status,
                "token_id": row.id,
                "principal_id": row.principal_id,
                "token_prefix": row.token_prefix[:8],
                "expires_at": row.expires_at.isoformat(),
            }
    finally:
        await db.dispose()
    if status == "revoked_or_expired":
        result["remediation"] = "rotate the operator token Secret (delete it and run helm upgrade) to issue a new one"
    return result


async def bootstrap(settings: Settings) -> dict[str, Any]:
    home = settings.home
    for name in HOME_DIRS:
        await asyncio.to_thread((home / name).mkdir, parents=True, exist_ok=True)
    key_file = settings.resolved_signing_key_file()
    await asyncio.to_thread(load_or_create_key, key_file)
    url = settings.resolved_database_url()
    db = Database(url)
    try:
        revision = await init_db(db.engine)
        existing = await asyncio.to_thread(_read_token, settings.token_file)
        async with db.transaction() as session:
            principal, issued, active = await tokens.ensure_bootstrap_token(
                session, existing_plaintext=existing, ttl_days=settings.bootstrap_token_ttl_days
            )
            principal_id = principal.id
            token_id = active.id
            expires_at = active.expires_at
        if issued is not None:
            await asyncio.to_thread(write_private_file, settings.token_file, issued.plaintext.encode("utf-8") + b"\n")
    finally:
        await db.dispose()
    return {
        "home": str(home),
        "database_url": redacted_url(url),
        "schema_revision": revision,
        "principal_id": principal_id,
        "token_id": token_id,
        "token_file": str(settings.token_file),
        "token_rotated": issued is not None,
        "token_expires_at": expires_at.isoformat(),
        "signing_key_file": str(key_file),
    }
