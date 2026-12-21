# SPDX-License-Identifier: Apache-2.0
"""Runtime injection of synthetic environment values and actor credentials (§6.3, §9.3).

AppSpec/LaunchManifest only carry env *names* (``env_keys``). The trusted launcher resolves values at
provision time from, in order: values supplied by the caller (a synthetic provider), well-known
derived values (``DATABASE_URL`` of the sandbox database) and finally a per-sandbox synthetic secret
derived with HMAC from a launcher key. Derived values are reproducible after a launcher restart
without being persisted anywhere.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from collections.abc import Callable, Mapping
from pathlib import Path
from urllib.parse import quote

from bugclone_domain.models.app import LaunchManifest, ServiceRole, ServiceSpec, SharedEnvKey
from bugclone_runner.context import ActorCredential, DatabaseEndpoint

EnvValueSource = Mapping[str, str] | Callable[[str, str], str | None]
ActorCredentialSource = Mapping[str, Mapping[str, str]] | Callable[[str, str], Mapping[str, str] | None]

_DEFAULT_PG_PORT = 5432


def load_or_create_key(path: Path) -> bytes:
    """Launcher HMAC key (created with owner-only permissions where the OS supports it)."""
    if path.exists():
        data = path.read_bytes()
        if len(data) >= 32:
            return data
    path.parent.mkdir(parents=True, exist_ok=True)
    key = secrets.token_bytes(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(key)
    return key


def _check_value(value: str) -> str:
    if any(c in value for c in ("\n", "\r", "\x00")):
        raise ValueError("environment values may not contain line breaks or NUL")
    return value


class SyntheticEnv:
    """Resolves ``env_keys`` values for one launcher."""

    def __init__(self, key: bytes, source: EnvValueSource | None = None) -> None:
        self._key = key
        self._source = source

    def synthetic(self, runtime_id: str, name: str) -> str:
        digest = hmac.new(self._key, f"{runtime_id}\x00{name}".encode(), hashlib.sha256).hexdigest()
        return "bcx" + digest[:29]

    def _supplied(self, service: str, name: str) -> str | None:
        if self._source is None:
            return None
        if callable(self._source):
            return self._source(service, name)
        return self._source.get(f"{service}.{name}", self._source.get(name))

    def raw_value(self, runtime_id: str, service: str, name: str) -> str:
        supplied = self._supplied(service, name)
        return _check_value(supplied) if supplied is not None else self.synthetic(runtime_id, name)

    def service_value(self, runtime_id: str, manifest: LaunchManifest, service: ServiceSpec, name: str) -> str:
        """Value of literal env or injected key ``name`` for ``service``.

        A ``LaunchManifest.shared_env`` key gives every listed service the same value: a caller value
        supplied under the bare name, else the derived database URL (``source='database_url'``) or the
        per-runtime synthetic secret."""
        if name in service.env:
            return str(service.env[name])
        shared = _shared_key(manifest, service.name, name)
        if shared is not None:
            supplied = self._supplied_shared(name)
            if supplied is not None:
                return _check_value(supplied)
            if shared.source == "database_url" and shared.derive_from is not None:
                db = database_service(manifest, shared.derive_from)
                if db is not None and is_postgres(db):
                    return self._database_url(runtime_id, manifest, db)
            return self.synthetic(runtime_id, name)
        supplied = self._supplied(service.name, name)
        if supplied is not None:
            return _check_value(supplied)
        if name == "DATABASE_URL" or name.endswith("_DATABASE_URL"):
            db = database_service(manifest)
            if db is not None and is_postgres(db):
                return self._database_url(runtime_id, manifest, db)
        return self.synthetic(runtime_id, name)

    def _supplied_shared(self, name: str) -> str | None:
        if self._source is None:
            return None
        if callable(self._source):
            return self._source("", name)
        return self._source.get(name)

    def _database_url(self, runtime_id: str, manifest: LaunchManifest, db: ServiceSpec) -> str:
        ep = self.database_endpoint(runtime_id, manifest, db)
        password = quote(ep.password or "", safe="")
        return f"postgresql://{quote(ep.user, safe='')}:{password}@{ep.host}:{ep.port}/{quote(ep.dbname, safe='')}"

    def injected_env(self, runtime_id: str, manifest: LaunchManifest, service: ServiceSpec) -> dict[str, str]:
        return {name: self.service_value(runtime_id, manifest, service, name) for name in service.env_keys}

    def lookup(self, runtime_id: str, manifest: LaunchManifest, svc: ServiceSpec, name: str) -> str | None:
        """Value of ``name`` in ``svc``'s environment (literal or injected), ``None`` if not set."""
        return self._lookup(runtime_id, manifest, svc, name)

    def _lookup(self, runtime_id: str, manifest: LaunchManifest, svc: ServiceSpec, name: str) -> str | None:
        if name in svc.env:
            return str(svc.env[name])
        if name in svc.env_keys:
            return self.service_value(runtime_id, manifest, svc, name)
        return None

    def database_endpoint(self, runtime_id: str, manifest: LaunchManifest, svc: ServiceSpec) -> DatabaseEndpoint:
        user = self._lookup(runtime_id, manifest, svc, "POSTGRES_USER") or "postgres"
        password = self._lookup(runtime_id, manifest, svc, "POSTGRES_PASSWORD")
        dbname = self._lookup(runtime_id, manifest, svc, "POSTGRES_DB") or user
        return DatabaseEndpoint(
            host=svc.name, port=svc.internal_port or _DEFAULT_PG_PORT, user=user, password=password, dbname=dbname
        )

    def all_injected_values(self, runtime_id: str, manifest: LaunchManifest) -> list[str]:
        """Injected values (for log redaction)."""
        values: list[str] = []
        for svc in manifest.services:
            values.extend(self.injected_env(runtime_id, manifest, svc).values())
        return [v for v in values if len(v) >= 6]


def _shared_key(manifest: LaunchManifest, service: str, name: str) -> SharedEnvKey | None:
    for key in getattr(manifest, "shared_env", None) or []:
        if key.name == name and service in key.services:
            return key
    return None


def database_service(manifest: LaunchManifest, name: str | None = None) -> ServiceSpec | None:
    for svc in manifest.services:
        if name is not None and svc.name == name:
            return svc
    if name is not None:
        return None
    for svc in manifest.services:
        if svc.role is ServiceRole.TARGET_DATABASE:
            return svc
    return None


def is_postgres(svc: ServiceSpec) -> bool:
    if svc.healthcheck.kind.value == "pg_ready":
        return True
    if svc.image and "postgres" in svc.image.lower():
        return True
    return any(k.startswith("POSTGRES_") for k in (*svc.env, *svc.env_keys))


class ActorCredentials:
    """Synthetic actor credentials (request headers) supplied by a trusted provider."""

    def __init__(self, source: ActorCredentialSource | None = None) -> None:
        self._source = source

    def resolve(self, runtime_id: str, actor: str) -> ActorCredential | None:
        if self._source is None:
            return None
        headers = self._source(runtime_id, actor) if callable(self._source) else self._source.get(actor)
        if headers is None:
            return None
        return ActorCredential(headers={str(k): _check_value(str(v)) for k, v in headers.items()})
