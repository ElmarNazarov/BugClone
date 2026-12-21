# SPDX-License-Identifier: Apache-2.0
"""Static facts extracted from snapshot files (dependencies, ports, routes, env names).

Everything here is text analysis of bounded files; no snapshot code is imported or executed.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Iterable

from bugclone_adapters_apps.layout import ENV_KEY
from bugclone_adapters_apps.snapshot import SnapshotReader

HEALTH_PATHS = ("/healthz", "/health", "/livez", "/readyz", "/api/health", "/api/healthz", "/ping", "/status")
REQUIREMENTS_FILES = ("requirements.txt", "requirements.in", "requirements/base.txt", "requirements/prod.txt")
OPENAPI_FILES = (
    "openapi.json",
    "openapi.yaml",
    "openapi.yml",
    "docs/openapi.json",
    "docs/openapi.yaml",
    "api/openapi.json",
    "api/openapi.yaml",
)
SCHEMA_FILES = ("schema.sql", "db/schema.sql", "sql/schema.sql", "database/schema.sql", "db/structure.sql")
MAX_SOURCE_FILES = 400
MAX_ENV_NAMES = 64

_REQ_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._\-]*)")
_EXPOSE = re.compile(r"^\s*EXPOSE\s+(\d{1,5})", re.IGNORECASE | re.MULTILINE)
_PY_ENV = re.compile(r"""os\.(?:environ\.get|getenv|environ\[)\(?\s*["']([A-Z][A-Z0-9_]{0,63})["']""")
# ``process.env.X`` / ``process.env["X"]`` and the common ``env.X`` alias of ``process.env``.
_JS_ENV = re.compile(r"""\benv(?:\.([A-Z][A-Z0-9_]{0,63})\b|\[\s*["']([A-Z][A-Z0-9_]{0,63})["']\s*\])""")


def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _requirement_names(lines: Iterable[str]) -> set[str]:
    out: set[str] = set()
    for line in lines:
        line = line.split("#", 1)[0].strip()
        if not line or line.startswith(("-", "git+", "http:", "https:")):
            continue
        m = _REQ_NAME.match(line)
        if m:
            out.add(normalize(m.group(1)))
    return out


def python_dependencies(reader: SnapshotReader) -> set[str]:
    deps: set[str] = set()
    pyproject = reader.read_toml("pyproject.toml")
    if isinstance(pyproject, dict):
        project = pyproject.get("project")
        if isinstance(project, dict):
            deps |= _requirement_names(d for d in project.get("dependencies", []) if isinstance(d, str))
        poetry = pyproject.get("tool", {}).get("poetry", {}) if isinstance(pyproject.get("tool"), dict) else {}
        if isinstance(poetry, dict) and isinstance(poetry.get("dependencies"), dict):
            deps |= {normalize(str(k)) for k in poetry["dependencies"] if str(k).lower() != "python"}
    for rel in REQUIREMENTS_FILES:
        text = reader.read_text(rel)
        if text is not None:
            deps |= _requirement_names(text.splitlines())
    return deps


def node_dependencies(reader: SnapshotReader) -> set[str]:
    pkg = reader.read_json("package.json")
    if not isinstance(pkg, dict):
        return set()
    deps: set[str] = set()
    for key in ("dependencies", "devDependencies", "peerDependencies"):
        section = pkg.get(key)
        if isinstance(section, dict):
            deps |= {str(k).lower() for k in section}
    return deps


def dockerfile_port(reader: SnapshotReader, dockerfile: str = "Dockerfile") -> int | None:
    text = reader.read_text(dockerfile)
    if text is None:
        return None
    m = _EXPOSE.search(text)
    if m and 1 <= int(m.group(1)) <= 65535:
        return int(m.group(1))
    for line in text.splitlines():
        if line.strip().upper().startswith("CMD") and "--port" in line:
            tokens = re.split(r"[\s,\[\]\"']+", line)
            for i, token in enumerate(tokens[:-1]):
                if token == "--port" and tokens[i + 1].isdigit():
                    return int(tokens[i + 1])
    return None


def source_files(reader: SnapshotReader, suffixes: tuple[str, ...]) -> list[str]:
    files = reader.walk(suffixes=suffixes)
    if len(files) > MAX_SOURCE_FILES:
        reader.note(f"source scan limited to {MAX_SOURCE_FILES} files")
    return files[:MAX_SOURCE_FILES]


def find_route(reader: SnapshotReader, files: list[str], pattern: re.Pattern[str], *, prefix: str = "") -> str | None:
    """First conventional health route (by preference order) declared in ``files``."""
    declared: set[str] = set()
    for rel in files:
        text = reader.read_text(rel)
        if text is None:
            continue
        for m in pattern.finditer(text):
            route = next((g for g in m.groups() if g is not None), "")
            declared.add(prefix + route if prefix and not route.startswith("/") else route)
    return next((p for p in HEALTH_PATHS if p in declared or p + "/" in declared), None)


def env_names(reader: SnapshotReader, files: list[str], *, language: str) -> list[str]:
    """Environment variable names the application reads (names only)."""
    pattern = _PY_ENV if language == "python" else _JS_ENV
    names: set[str] = set()
    for rel in files:
        text = reader.read_text(rel)
        if text is None:
            continue
        for m in pattern.finditer(text):
            name = next((g for g in m.groups() if g), None)
            if name and ENV_KEY.match(name):
                names.add(name)
    if len(names) > MAX_ENV_NAMES:
        reader.note(f"only the first {MAX_ENV_NAMES} environment variable names are kept")
    return sorted(names)[:MAX_ENV_NAMES]


def split_command(text: str) -> list[str]:
    return shlex.split(text, posix=True)
