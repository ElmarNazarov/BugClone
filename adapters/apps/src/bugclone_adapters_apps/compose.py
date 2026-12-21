# SPDX-License-Identifier: Apache-2.0
"""Static translation of a Compose file into ServiceSpecs (nothing is run, pulled or mounted).

Secrets never leave the snapshot: secret-looking or interpolated environment values become key
names only (injected at runtime), ``env_file`` contents are never read, bind mounts of snapshot
or host paths are dropped, and privileged settings are ignored with a note.
"""

from __future__ import annotations

import re
import shlex
from typing import Any

from bugclone_adapter_sdk import AdapterLifecycleError, default_health, is_pinned_image
from bugclone_adapter_sdk.secrets import is_interpolated, split_env
from bugclone_adapters_apps.layout import ENV_KEY, Layout, classify_image
from bugclone_adapters_apps.snapshot import SnapshotReader, relative_parts
from bugclone_domain.models.app import (
    SERVICE_NAME_PATTERN,
    HealthcheckKind,
    HealthSpec,
    ServiceRole,
    ServiceSpec,
    VolumeSpec,
)

COMPOSE_FILENAMES = ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml")
MAX_SERVICES = 32
_SERVICE_NAME = re.compile(SERVICE_NAME_PATTERN)
_DURATION = re.compile(r"(\d+(?:\.\d+)?)(us|ms|s|m|h)")
_DEFAULT_INTERPOLATION = re.compile(r"^\$\{[A-Za-z_][A-Za-z0-9_]*:?-([^}]*)\}$")
_URL = re.compile(r"https?://(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\])(?::(\d{1,5}))?(/[^\s'\"]*)?")
_PRIVILEGED_KEYS = ("privileged", "cap_add", "devices", "pid", "ipc", "network_mode", "security_opt", "userns_mode")
_WORKER_HINTS = ("worker", "queue", "celery", "consumer", "scheduler", "cron", "job")
_FRONTEND_HINTS = ("web", "frontend", "ui", "client", "spa")


def find_compose(reader: SnapshotReader) -> str | None:
    return reader.first_file(COMPOSE_FILENAMES)


def _schema_error(rel: str, message: str) -> AdapterLifecycleError:
    return AdapterLifecycleError(
        "schema_mismatch",
        f"{rel}: {message}",
        remediation="describe the services explicitly in bugclone.app.yaml",
    )


def service_name(raw: str, rel: str) -> str:
    name = re.sub(r"[^a-z0-9-]+", "-", raw.lower()).strip("-")
    if not _SERVICE_NAME.match(name):
        raise _schema_error(rel, "service names must start with a letter and have at most 31 characters")
    return name


def parse_duration(value: Any, default: float) -> float:
    """Compose duration (``1m30s``, ``500ms``, ``10``) in seconds."""
    if isinstance(value, int | float) and not isinstance(value, bool):
        return float(value)
    if not isinstance(value, str) or not value.strip():
        return default
    total = 0.0
    matched = False
    for amount, unit in _DURATION.findall(value):
        matched = True
        total += float(amount) * {"us": 1e-6, "ms": 1e-3, "s": 1.0, "m": 60.0, "h": 3600.0}[unit]
    return total if matched else default


def _resolve_image(image: Any, rel: str) -> str:
    if not isinstance(image, str) or not image.strip():
        raise _schema_error(rel, "service image must be a string")
    image = image.strip()
    if is_interpolated(image):
        m = _DEFAULT_INTERPOLATION.match(image)
        if m is None or not m.group(1):
            raise _schema_error(rel, "service image uses host variable interpolation without a default")
        image = m.group(1)
    return image


def _build(raw: Any, rel: str) -> tuple[str, str | None]:
    if isinstance(raw, str):
        context, dockerfile = raw, None
    elif isinstance(raw, dict):
        context, dockerfile = raw.get("context", "."), raw.get("dockerfile")
        if "args" in raw:
            raise _schema_error(rel, "build args are not supported (they commonly carry credentials)")
    else:
        raise _schema_error(rel, "build must be a string or a mapping")
    if not isinstance(context, str) or "://" in context or context.startswith("git@"):
        raise AdapterLifecycleError(
            "unsupported", f"{rel}: remote build contexts are not supported", remediation="build from the snapshot"
        )
    parts = relative_parts(context or ".", "build context")
    if dockerfile is not None:
        if not isinstance(dockerfile, str):
            raise _schema_error(rel, "build.dockerfile must be a string")
        relative_parts(dockerfile, "build.dockerfile")
    return "/".join(parts) or ".", dockerfile


def _environment(raw: Any, rel: str) -> dict[str, Any]:
    if raw is None:
        return {}
    if isinstance(raw, dict):
        return {str(k): v for k, v in raw.items()}
    if isinstance(raw, list):
        out: dict[str, Any] = {}
        for item in raw:
            key, sep, value = str(item).partition("=")
            out[key] = value if sep else None
        return out
    raise _schema_error(rel, "environment must be a mapping or a list")


def _container_port(entry: Any) -> int | None:
    if isinstance(entry, int) and not isinstance(entry, bool):
        return entry
    if isinstance(entry, dict):
        target = entry.get("target")
        return int(target) if isinstance(target, int | str) and str(target).isdigit() else None
    if isinstance(entry, str):
        spec = entry.split("/", 1)[0]
        last = spec.rsplit(":", 1)[-1]
        first = last.split("-", 1)[0]
        return int(first) if first.isdigit() else None
    return None


def _internal_port(svc: dict[str, Any], default: int | None) -> int | None:
    for key in ("ports", "expose"):
        entries = svc.get(key)
        if isinstance(entries, list):
            for entry in entries:
                port = _container_port(entry)
                if port is not None and 1 <= port <= 65535:
                    return port
    return default


def _health_from_test(test: Any, port: int | None) -> HealthSpec | None:
    """Translate a Compose healthcheck ``test`` into a declarative probe (never a shell string)."""
    if isinstance(test, str):
        argv, shell = [test], True
    elif isinstance(test, list) and test and all(isinstance(t, str) for t in test):
        head, rest = test[0].upper(), test[1:]
        if head == "NONE":
            return HealthSpec(kind=HealthcheckKind.NONE)
        argv, shell = (rest, head == "CMD-SHELL") if head in ("CMD", "CMD-SHELL") else (test, False)
    else:
        return None
    text = " ".join(argv)
    if "pg_isready" in text:
        return HealthSpec(kind=HealthcheckKind.PG_READY, port=port)
    if "mysqladmin" in text and "ping" in text:
        return HealthSpec(kind=HealthcheckKind.MYSQL_READY, port=port)
    if "mongosh" in text or "mongo " in text:
        return HealthSpec(kind=HealthcheckKind.MONGO_READY, port=port)
    if "redis-cli" in text and "ping" in text.lower():
        return HealthSpec(kind=HealthcheckKind.REDIS_READY, port=port)
    url = _URL.search(text)
    if url:
        url_port = int(url.group(1)) if url.group(1) else (port or 80)
        return HealthSpec(kind=HealthcheckKind.HTTP_READY, path=url.group(2) or "/", port=url_port)
    if not shell and argv:
        return HealthSpec(kind=HealthcheckKind.COMMAND, argv=list(argv), port=port)
    return None


def _with_timing(health: HealthSpec, hc: dict[str, Any]) -> HealthSpec:
    """Carry over Compose probe interval and retries (bounded); the overall timeout stays the default."""
    interval = min(max(parse_duration(hc.get("interval"), health.interval_s), 0.1), 60.0)
    retries_raw = hc.get("retries")
    retries = int(retries_raw) if isinstance(retries_raw, int) and not isinstance(retries_raw, bool) else health.retries
    return health.model_copy(update={"interval_s": interval, "retries": min(max(retries, 1), 1000)})


def _volumes(raw: Any, svc_name: str, layout: Layout) -> list[VolumeSpec]:
    volumes: list[VolumeSpec] = []
    if not isinstance(raw, list):
        return volumes
    for entry in raw:
        kind, source, target = "volume", None, None
        if isinstance(entry, str):
            pieces = entry.split(":")
            if len(pieces) == 1:
                source, target = None, pieces[0]
            else:
                source, target = pieces[0], pieces[1]
                if source.startswith((".", "/", "~")) or "\\" in source or (len(source) == 1 and source.isalpha()):
                    kind = "bind"
        elif isinstance(entry, dict):
            kind = str(entry.get("type", "volume"))
            source, target = entry.get("source"), entry.get("target")
        if kind == "bind":
            layout.note(f"{svc_name}: bind mount dropped (snapshot and host paths are never mounted)")
            continue
        if not isinstance(target, str) or not target.startswith("/") or ".." in target.split("/"):
            layout.note(f"{svc_name}: volume with an unsupported target dropped")
            continue
        base = source if isinstance(source, str) and source else target.strip("/").replace("/", "-")
        name = re.sub(r"[^a-z0-9-]+", "-", f"{svc_name}-{base}".lower()).strip("-")[:31].rstrip("-")
        volume_kind = "tmpfs" if kind == "tmpfs" else "ephemeral"
        volumes.append(VolumeSpec(name=name, mount_path=target, kind=volume_kind))
    return volumes


def _role(name: str, image: str | None, has_build: bool, port: int | None) -> tuple[ServiceRole, str | None]:
    if image:
        known = classify_image(image)
        if known is not None:
            return known[0], known[1]
    lowered = name.lower()
    if any(h in lowered for h in _WORKER_HINTS):
        return ServiceRole.WORKER, None
    if any(lowered == h or lowered.startswith(h + "-") or lowered.endswith("-" + h) for h in _FRONTEND_HINTS):
        return ServiceRole.FRONTEND, None
    if has_build or port is not None:
        return ServiceRole.BACKEND, None
    return ServiceRole.DEPENDENCY, None


def parse_compose(reader: SnapshotReader, rel: str) -> Layout:
    doc = reader.read_yaml(rel)
    if not isinstance(doc, dict):
        raise _schema_error(rel, "a Compose file must be a mapping")
    services = doc.get("services")
    if not isinstance(services, dict) or not services:
        raise _schema_error(rel, "no services defined")
    if len(services) > MAX_SERVICES:
        raise _schema_error(rel, f"more than {MAX_SERVICES} services")
    layout = Layout()
    names = {str(raw): service_name(str(raw), rel) for raw in services}
    if len(set(names.values())) != len(names):
        raise _schema_error(rel, "service names collide after normalization")
    for raw_name in sorted(services, key=str):
        name = names[str(raw_name)]
        svc = services[raw_name]
        if not isinstance(svc, dict):
            raise _schema_error(rel, f"service {name} must be a mapping")
        if svc.get("extends"):
            raise _schema_error(rel, f"service {name} uses 'extends', which is not supported")
        image = _resolve_image(svc["image"], rel) if svc.get("image") is not None else None
        build_context, dockerfile = _build(svc["build"], rel) if svc.get("build") is not None else (None, None)
        if image is None and build_context is None:
            raise _schema_error(rel, f"service {name} has neither image nor build")
        if build_context is not None and not reader.is_dir(build_context):
            raise _schema_error(rel, f"build context of service {name} does not exist in the snapshot")
        if image is not None and build_context is None and not is_pinned_image(image):
            layout.note(f"{name}: image is not pinned to a version tag or digest; launch policy may reject it")
        known = classify_image(image) if image else None
        port = _internal_port(svc, known[2] if known else None)
        role, engine = _role(name, image, build_context is not None, port)

        env = _environment(svc.get("environment"), rel)
        literals, env_keys, dropped = split_env(env)
        valid_keys = [k for k in env_keys if ENV_KEY.match(k)]
        invalid = sorted(set(env_keys) - set(valid_keys)) + dropped
        if invalid:
            layout.note(f"{name}: {len(invalid)} environment entries dropped (unsupported names or values)")
        if svc.get("env_file") is not None:
            layout.note(f"{name}: env_file ignored (its values are never read; inject keys at runtime)")
        for key in _PRIVILEGED_KEYS:
            if svc.get(key) is not None:
                layout.note(f"{name}: '{key}' ignored (sandbox settings are owned by the launcher)")

        health: HealthSpec | None = None
        hc = svc.get("healthcheck")
        if isinstance(hc, dict) and not hc.get("disable"):
            health = _health_from_test(hc.get("test"), port)
            if health is None:
                layout.note(f"{name}: shell healthcheck not imported; using a declarative default")
            else:
                health = _with_timing(health, hc)
                layout.explicit_health.add(name)
        if health is None:
            health = default_health(role, port, engine=engine, image=image)

        command = svc.get("command")
        if isinstance(command, str):
            command = shlex.split(command)
        if command is not None and not (isinstance(command, list) and all(isinstance(c, str) for c in command)):
            raise _schema_error(rel, f"command of service {name} must be a string or a list of strings")
        if svc.get("entrypoint") is not None:
            layout.note(f"{name}: entrypoint override ignored")

        depends = svc.get("depends_on") or []
        depends_raw = list(depends) if isinstance(depends, dict | list) else []
        depends_on = sorted({names[str(d)] for d in depends_raw if str(d) in names})

        layout.services.append(
            ServiceSpec(
                name=name,
                role=role,
                image=image if build_context is None else None,
                build_context_ref=build_context,
                dockerfile=dockerfile,
                internal_port=port,
                healthcheck=health,
                env=literals,
                env_keys=valid_keys,
                command=command,
                depends_on=depends_on,
                volumes=_volumes(svc.get("volumes"), name, layout),
            )
        )
    layout.resolve_roles()
    layout.note(f"services imported from {rel}")
    return layout
