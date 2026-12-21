# SPDX-License-Identifier: Apache-2.0
"""Dependency licence audit and SPDX policy check (Master NFR-30, ADR 0014).

Usage::

    uv run python scripts/spec/license_audit.py [--root PATH] [--json OUT] [--markdown OUT]
        [--notices OUT] [--node-modules DIR] [--cargo-home DIR] [--uv-cache DIR]
        [--registry-metadata] [--strict]

Inventories **every locked third-party package** of the three ecosystems and resolves its declared
licence from local metadata:

* Python — ``uv.lock``; ``METADATA`` of the installed distribution (``License-Expression``, then
  ``License``, then the ``License ::`` classifiers), else of the wheel unpacked in the uv cache;
* JavaScript — ``pnpm-lock.yaml``; ``package.json`` under ``node_modules/.pnpm`` (``license`` or the
  legacy ``licenses`` list);
* Rust — ``packages/engine-rs/Cargo.lock``; the crate's ``Cargo.toml`` in the Cargo registry source
  directory, or read from the downloaded ``.crate`` archive without unpacking it.

Packages whose metadata is not on this host (platform-specific wheels, optional native packages)
stay ``unresolved`` unless ``--registry-metadata`` allows a read-only lookup in the public registry
JSON APIs (PyPI, npm, crates.io); the source of every licence is recorded.

Every package is classified by its SPDX expression (``OR`` takes the most permissive choice,
``AND`` the most restrictive, ``WITH`` exceptions keep the base licence): ``permissive``,
``weak-copyleft`` (MPL-2.0 is allowed unmodified by ADR 0014; LGPL/EPL need review),
``strong-copyleft`` (GPL/AGPL/SSPL: not allowed in shipped artifacts without a D2 decision) or
``unknown``. Each package also gets a scope: ``runtime`` when it is reachable from the non-dev
dependencies of a first-party package, ``dev`` otherwise.

First-party policy: every uv workspace member, pnpm workspace package and engine crate must declare
``Apache-2.0``; ``LICENSE`` must be the Apache License 2.0 and ``NOTICE`` must exist; tracked source
files are scanned for ``SPDX-License-Identifier`` headers (a header naming another licence is a
finding). Every tracked first-party code file (Python, Rust, TypeScript/JavaScript, shell,
PowerShell) must carry ``SPDX-License-Identifier: Apache-2.0`` in its first five lines (Master NFR-30
"SPDX tags"); exempt are ``examples/`` (demo targets whose planted defects are referenced by file and
line), test fixtures and golden data, and files that declare themselves ``GENERATED``.

Exit status: 0 when no runtime package is strong-copyleft, unknown or unresolved and the first-party
policy holds; 1 otherwise (``--strict`` also fails on weak-copyleft runtime packages needing review
and on dev-only findings); 2 when a lockfile is missing.
"""

from __future__ import annotations

import argparse
import email.message
import email.parser
import json
import re
import shutil
import subprocess
import sys
import tarfile
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from importlib import metadata as importlib_metadata
from pathlib import Path
from typing import Any

import yaml

SCHEMA = "bugclone.license-audit.v1"
REGISTRY_TIMEOUT_S = 20.0
USER_AGENT = "bugclone-license-audit/1 (+local release tooling)"

# ----------------------------------------------------------------------------- licence knowledge

PERMISSIVE = {
    "0BSD",
    "AFL-2.1",
    "Apache-2.0",
    "BlueOak-1.0.0",
    "BSD-1-Clause",
    "BSD-2-Clause",
    "BSD-3-Clause",
    "BSD-3-Clause-Clear",
    "BSD-4-Clause",
    "BSL-1.0",
    "CC-BY-3.0",
    "CC-BY-4.0",
    "CC0-1.0",
    "HPND",
    "ISC",
    "MIT",
    "MIT-0",
    "MIT-CMU",
    "NCSA",
    "PSF-2.0",
    "Python-2.0",
    "Python-2.0.1",
    "Unicode-3.0",
    "Unicode-DFS-2016",
    "Unlicense",
    "W3C",
    "WTFPL",
    "X11",
    "Zlib",
    "ZPL-2.1",
    "BSD-like",
}
WEAK_COPYLEFT = {
    "CDDL-1.0",
    "CDDL-1.1",
    "EPL-1.0",
    "EPL-2.0",
    "LGPL-2.0-only",
    "LGPL-2.0-or-later",
    "LGPL-2.1-only",
    "LGPL-2.1-or-later",
    "LGPL-3.0-only",
    "LGPL-3.0-or-later",
    "MPL-1.1",
    "MPL-2.0",
    "OFL-1.1",
    "CC-BY-SA-4.0",
}
STRONG_COPYLEFT = {
    "AGPL-1.0",
    "AGPL-3.0-only",
    "AGPL-3.0-or-later",
    "GPL-1.0-or-later",
    "GPL-2.0-only",
    "GPL-2.0-or-later",
    "GPL-3.0-only",
    "GPL-3.0-or-later",
    "SSPL-1.0",
    "EUPL-1.2",
    "OSL-3.0",
}
#: ADR 0014: MPL-2.0 is accepted for unmodified use; other weak-copyleft licences need a review.
ALLOWED_WEAK = {"MPL-2.0"}
CATEGORY_ORDER = {"permissive": 0, "weak-copyleft": 1, "strong-copyleft": 2, "unknown": 3}

#: Deprecated or informal identifiers seen in package metadata, mapped to SPDX.
ALIASES = {
    "apache 2.0": "Apache-2.0",
    "apache license 2.0": "Apache-2.0",
    "apache license, version 2.0": "Apache-2.0",
    "apache software license": "Apache-2.0",
    "apache-2": "Apache-2.0",
    "apache2": "Apache-2.0",
    "apache 2": "Apache-2.0",
    "apache license version 2.0": "Apache-2.0",
    "asl 2.0": "Apache-2.0",
    "bsd": "BSD-like",
    "bsd license": "BSD-like",
    "new bsd": "BSD-3-Clause",
    "new bsd license": "BSD-3-Clause",
    "bsd-3": "BSD-3-Clause",
    "3-clause bsd": "BSD-3-Clause",
    "bsd 3-clause": "BSD-3-Clause",
    "bsd-2": "BSD-2-Clause",
    "simplified bsd": "BSD-2-Clause",
    "mit license": "MIT",
    "the mit license": "MIT",
    "mit/x11": "MIT",
    "expat": "MIT",
    "isc license": "ISC",
    "iscl": "ISC",
    "psf": "PSF-2.0",
    "psfl": "PSF-2.0",
    "python software foundation license": "PSF-2.0",
    "mpl 2.0": "MPL-2.0",
    "mpl-2": "MPL-2.0",
    "mozilla public license 2.0": "MPL-2.0",
    "lgplv3": "LGPL-3.0-only",
    "lgplv2+": "LGPL-2.1-or-later",
    "gplv3": "GPL-3.0-only",
    "gplv2": "GPL-2.0-only",
    "gpl-2.0": "GPL-2.0-only",
    "gpl-3.0": "GPL-3.0-only",
    "gpl-2.0+": "GPL-2.0-or-later",
    "gpl-3.0+": "GPL-3.0-or-later",
    "lgpl-2.1": "LGPL-2.1-only",
    "lgpl-3.0": "LGPL-3.0-only",
    "lgpl-2.1+": "LGPL-2.1-or-later",
    "lgpl-3.0+": "LGPL-3.0-or-later",
    "agpl-3.0": "AGPL-3.0-only",
    "unlicense": "Unlicense",
    "the unlicense": "Unlicense",
    "public domain": "Unlicense",
    "zlib/libpng": "Zlib",
    "zpl 2.1": "ZPL-2.1",
    "cc0": "CC0-1.0",
    "hpnd": "HPND",
    "blueoak-1.0.0": "BlueOak-1.0.0",
}
CLASSIFIERS = {
    "Apache Software License": "Apache-2.0",
    "BSD License": "BSD-like",
    "MIT License": "MIT",
    "MIT No Attribution License (MIT-0)": "MIT-0",
    "ISC License (ISCL)": "ISC",
    "Python Software Foundation License": "PSF-2.0",
    "Mozilla Public License 2.0 (MPL 2.0)": "MPL-2.0",
    "Historical Permission Notice and Disclaimer (HPND)": "HPND",
    "The Unlicense (Unlicense)": "Unlicense",
    "Zope Public License": "ZPL-2.1",
    "Boost Software License 1.0 (BSL-1.0)": "BSL-1.0",
    "GNU Lesser General Public License v2 (LGPLv2)": "LGPL-2.0-only",
    "GNU Lesser General Public License v2 or later (LGPLv2+)": "LGPL-2.0-or-later",
    "GNU Lesser General Public License v3 (LGPLv3)": "LGPL-3.0-only",
    "GNU Lesser General Public License v3 or later (LGPLv3+)": "LGPL-3.0-or-later",
    "GNU Library or Lesser General Public License (LGPL)": "LGPL-2.0-or-later",
    "GNU General Public License v2 (GPLv2)": "GPL-2.0-only",
    "GNU General Public License v2 or later (GPLv2+)": "GPL-2.0-or-later",
    "GNU General Public License v3 (GPLv3)": "GPL-3.0-only",
    "GNU General Public License v3 or later (GPLv3+)": "GPL-3.0-or-later",
    "GNU Affero General Public License v3": "AGPL-3.0-only",
    "GNU Affero General Public License v3 or later (AGPLv3+)": "AGPL-3.0-or-later",
    "Eclipse Public License 2.0 (EPL-2.0)": "EPL-2.0",
    "Universal Permissive License (UPL)": "UPL-1.0",
    "CC0 1.0 Universal (CC0 1.0) Public Domain Dedication": "CC0-1.0",
    "Public Domain": "Unlicense",
}
PERMISSIVE.add("UPL-1.0")
TEXT_MARKERS: tuple[tuple[str, str], ...] = (
    ("Apache License", "Apache-2.0"),
    ("Permission is hereby granted, free of charge", "MIT"),
    ("Mozilla Public License Version 2.0", "MPL-2.0"),
    ("GNU LESSER GENERAL PUBLIC LICENSE", "LGPL-2.1-or-later"),
    ("GNU GENERAL PUBLIC LICENSE", "GPL-2.0-or-later"),
    ("Redistribution and use in source and binary forms", "BSD-like"),
    ("Permission to use, copy, modify, and/or distribute this software", "ISC"),
)
_TOKEN_RE = re.compile(r"\(|\)|[^\s()]+")


def normalize_id(raw: str) -> str:
    """One licence identifier to SPDX (``+`` suffixes and common aliases included)."""
    text = raw.strip().strip(",;")
    if not text:
        return ""
    lowered = text.lower()
    if lowered in ALIASES:
        return ALIASES[lowered]
    for known in (*PERMISSIVE, *WEAK_COPYLEFT, *STRONG_COPYLEFT):
        if known.lower() == lowered:
            return known
    if text.endswith("+") and text[:-1] in {"GPL-2.0", "GPL-3.0", "LGPL-2.1", "LGPL-3.0", "LGPL-2.0"}:
        return f"{text[:-1]}-or-later"
    if text in {"GPL-2.0", "GPL-3.0", "LGPL-2.0", "LGPL-2.1", "LGPL-3.0", "AGPL-3.0"}:
        return f"{text}-only"
    return text


def category_of(identifier: str) -> str:
    base = identifier.removeprefix("LicenseRef-")
    if identifier in PERMISSIVE:
        return "permissive"
    if identifier in WEAK_COPYLEFT:
        return "weak-copyleft"
    if identifier in STRONG_COPYLEFT or base.startswith(("GPL-", "AGPL-")):
        return "strong-copyleft"
    if base.startswith("LGPL-"):
        return "weak-copyleft"
    return "unknown"


def normalize_expression(expression: str) -> str:
    """Normalise an SPDX-ish expression: ``/`` and ``|`` as ``OR``, identifiers mapped to SPDX."""
    text = expression.strip()
    if not text:
        return ""
    lowered = text.lower()
    if lowered in ALIASES:
        return ALIASES[lowered]
    if " " not in text and "/" in text:  # legacy Cargo "MIT/Apache-2.0"
        text = " OR ".join(text.split("/"))
    text = text.replace(" | ", " OR ").replace(" or ", " OR ").replace(" and ", " AND ")
    out: list[str] = []
    for token in _TOKEN_RE.findall(text):
        if token in ("(", ")", "OR", "AND", "WITH"):
            out.append(token)
        elif out and out[-1] == "WITH":
            out.append(token)  # exception identifier, kept verbatim
        else:
            out.append(normalize_id(token))
    joined = " ".join(out)
    return joined.replace("( ", "(").replace(" )", ")")


def classify_expression(expression: str) -> str:
    """Category of an SPDX expression; malformed input is ``unknown``."""
    tokens = [t for t in _TOKEN_RE.findall(expression) if t]
    if not tokens:
        return "unknown"
    pos = 0

    def worst(a: str, b: str) -> str:
        return a if CATEGORY_ORDER[a] >= CATEGORY_ORDER[b] else b

    def best(a: str, b: str) -> str:
        return a if CATEGORY_ORDER[a] <= CATEGORY_ORDER[b] else b

    def parse_or() -> str:
        nonlocal pos
        result = parse_and()
        while pos < len(tokens) and tokens[pos] == "OR":
            pos += 1
            result = best(result, parse_and())
        return result

    def parse_and() -> str:
        nonlocal pos
        result = parse_atom()
        while pos < len(tokens) and tokens[pos] == "AND":
            pos += 1
            result = worst(result, parse_atom())
        return result

    def parse_atom() -> str:
        nonlocal pos
        if pos >= len(tokens):
            raise ValueError("unexpected end")
        token = tokens[pos]
        pos += 1
        if token == "(":
            inner = parse_or()
            if pos >= len(tokens) or tokens[pos] != ")":
                raise ValueError("unbalanced parenthesis")
            pos += 1
            return inner
        if token in (")", "OR", "AND", "WITH"):
            raise ValueError(f"unexpected {token}")
        category = category_of(token)
        if pos < len(tokens) and tokens[pos] == "WITH":
            pos += 2  # the exception only relaxes the base licence
        return category

    try:
        result = parse_or()
    except ValueError:
        return "unknown"
    return result if pos == len(tokens) else "unknown"


def license_from_text(text: str) -> str | None:
    for marker, identifier in TEXT_MARKERS:
        if marker.lower() in text.lower():
            return identifier
    return None


# ----------------------------------------------------------------------------- records


@dataclass
class Package:
    ecosystem: str
    name: str
    version: str
    scope: str = "dev"
    declared: str = ""
    expression: str = ""
    category: str = "unknown"
    source: str = "unresolved"
    note: str = ""

    @property
    def key(self) -> tuple[str, str, str]:
        return self.ecosystem, self.name, self.version


@dataclass
class AuditReport:
    schema_version: str = SCHEMA
    generated_at: str = ""
    lockfiles: dict[str, str] = field(default_factory=dict)
    packages: list[Package] = field(default_factory=list)
    first_party: dict[str, Any] = field(default_factory=dict)
    findings: list[dict[str, str]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for eco in ("pypi", "npm", "cargo"):
            pkgs = [p for p in self.packages if p.ecosystem == eco]
            by_cat: dict[str, dict[str, int]] = {}
            for p in pkgs:
                by_cat.setdefault(p.category, {"runtime": 0, "dev": 0})[p.scope] += 1
            out[eco] = {
                "packages": len(pkgs),
                "runtime": sum(1 for p in pkgs if p.scope == "runtime"),
                "unresolved": sum(1 for p in pkgs if p.source == "unresolved"),
                "by_category": dict(sorted(by_cat.items(), key=lambda kv: CATEGORY_ORDER[kv[0]])),
                "by_source": _count(p.source for p in pkgs),
            }
        return out

    def to_json(self) -> dict[str, Any]:
        data = asdict(self)
        data["summary"] = self.summary()
        return data


def _count(values: Iterable[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for value in values:
        counts[value] = counts.get(value, 0) + 1
    return dict(sorted(counts.items()))


def _norm_py(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


# ----------------------------------------------------------------------------- Python


def python_license(meta: Any) -> tuple[str, str, str]:
    """(declared, expression, note) from a core-metadata message."""
    expression = (meta.get("License-Expression") or "").strip()
    if expression:
        return expression, normalize_expression(expression), "License-Expression"
    raw = (meta.get("License") or "").strip()
    classifiers = [c for c in (meta.get_all("Classifier") or []) if c.startswith("License ::")]
    mapped = []
    for classifier in classifiers:
        leaf = classifier.split("::")[-1].strip()
        if leaf in CLASSIFIERS:
            mapped.append(CLASSIFIERS[leaf])
    if raw and "\n" not in raw and len(raw) <= 100:
        expression = normalize_expression(raw)
        if classify_expression(expression) != "unknown" or not mapped:
            return raw, expression, "License field"
    if mapped:
        unique = sorted(set(mapped))
        note = "License classifiers" + (" (License field holds the full text)" if raw else "")
        return "; ".join(classifiers), " OR ".join(unique) if len(unique) > 1 else unique[0], note
    if raw:
        detected = license_from_text(raw)
        if detected:
            return "(licence text)", detected, "detected from the licence text in the License field"
    return raw[:100], "", "no licence metadata"


def _uv_dependencies(entry: dict[str, Any], *, include_optional: bool) -> list[tuple[str, list[str]]]:
    deps = [(d["name"], list(d.get("extra", []))) for d in entry.get("dependencies", [])]
    if include_optional:
        for items in (entry.get("optional-dependencies") or {}).values():
            deps.extend((d["name"], list(d.get("extra", []))) for d in items)
    return deps


def uv_packages(lock_path: Path) -> list[Package]:
    lock = tomllib.loads(lock_path.read_text(encoding="utf-8"))
    entries = lock.get("package", [])
    by_name = {_norm_py(e["name"]): e for e in entries}
    local = {
        _norm_py(e["name"])
        for e in entries
        if any(k in e.get("source", {}) for k in ("editable", "virtual", "workspace", "directory", "path"))
    }
    runtime: set[str] = set()
    visited: set[tuple[str, tuple[str, ...]]] = set()
    stack: list[tuple[str, list[str]]] = []
    for name in local:
        stack.extend(_uv_dependencies(by_name[name], include_optional=True))
    while stack:
        name, extras = stack.pop()
        norm = _norm_py(name)
        entry = by_name.get(norm)
        if entry is None or norm in local:
            continue
        visit = (norm, tuple(sorted(extras)))
        if visit in visited:
            continue
        visited.add(visit)
        deps: list[tuple[str, list[str]]] = []
        if norm not in runtime:
            runtime.add(norm)
            deps.extend((d["name"], list(d.get("extra", []))) for d in entry.get("dependencies", []))
        optional = entry.get("optional-dependencies") or {}
        for extra in extras:
            deps.extend((d["name"], list(d.get("extra", []))) for d in optional.get(extra, []))
        stack.extend(deps)
    packages = []
    for entry in entries:
        norm = _norm_py(entry["name"])
        if norm in local or "version" not in entry:
            continue
        packages.append(
            Package("pypi", entry["name"], str(entry["version"]), scope="runtime" if norm in runtime else "dev")
        )
    return packages


def _installed_python() -> dict[tuple[str, str], Any]:
    found: dict[tuple[str, str], Any] = {}
    for dist in importlib_metadata.distributions():
        name = dist.metadata["Name"]
        if name:
            found[(_norm_py(name), dist.version)] = dist.metadata
    return found


def _uv_cache_metadata(cache: Path | None) -> dict[tuple[str, str], Path]:
    found: dict[tuple[str, str], Path] = {}
    if cache is None or not cache.is_dir():
        return found
    for archive in sorted(cache.glob("archive-v*")):
        for meta in archive.glob("*/*.dist-info/METADATA"):
            stem = meta.parent.name[: -len(".dist-info")]
            name, _, version = stem.rpartition("-")
            if name:
                found.setdefault((_norm_py(name), version), meta)
    return found


REGISTRY_HOSTS = ("https://pypi.org/", "https://registry.npmjs.org/", "https://crates.io/")


def _registry_json(url: str) -> dict[str, Any] | None:
    """GET a public registry JSON document; only the three fixed https registries are allowed."""
    if not url.startswith(REGISTRY_HOSTS):
        raise ValueError("registry lookups are limited to PyPI, npm and crates.io")
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    request = urllib.request.Request(url, headers=headers)  # noqa: S310 - fixed https registries only
    try:
        with urllib.request.urlopen(request, timeout=REGISTRY_TIMEOUT_S) as response:  # noqa: S310 - fixed https hosts
            data: dict[str, Any] = json.loads(response.read().decode("utf-8"))
            return data
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return None


def resolve_python(packages: list[Package], uv_cache: Path | None, registry: bool) -> None:
    installed = _installed_python()
    cached = _uv_cache_metadata(uv_cache)
    parser = email.parser.Parser()
    for pkg in packages:
        key = (_norm_py(pkg.name), pkg.version)
        meta = installed.get(key)
        source = "installed metadata"
        if meta is None and key in cached:
            meta = parser.parsestr(cached[key].read_text(encoding="utf-8", errors="replace"), headersonly=True)
            source = "uv cache wheel metadata"
        if meta is not None:
            pkg.declared, pkg.expression, pkg.note = python_license(meta)
            pkg.source = source
        elif registry:
            quoted = urllib.parse.quote(pkg.name, safe="")
            data = _registry_json(f"https://pypi.org/pypi/{quoted}/{urllib.parse.quote(pkg.version, safe='')}/json")
            if data is not None:
                info = data.get("info", {})
                message = email.message.Message()
                if info.get("license_expression"):
                    message["License-Expression"] = info["license_expression"]
                if info.get("license"):
                    message["License"] = str(info["license"]).replace("\n", " ")[:2000]
                for classifier in info.get("classifiers") or []:
                    message["Classifier"] = classifier
                pkg.declared, pkg.expression, pkg.note = python_license(message)
                pkg.source = "PyPI JSON API"
        pkg.category = classify_expression(pkg.expression) if pkg.expression else "unknown"


# ----------------------------------------------------------------------------- JavaScript


def _split_spec(spec: str) -> tuple[str, str]:
    spec = spec.lstrip("/").split("(", 1)[0]
    at = spec.rfind("@")
    return spec[:at], spec[at + 1 :]


def pnpm_packages(lock_path: Path) -> list[Package]:
    data = yaml.safe_load(lock_path.read_text(encoding="utf-8")) or {}
    snapshots: dict[str, Any] = data.get("snapshots") or {}
    runtime: set[str] = set()
    stack: list[str] = []
    for importer in (data.get("importers") or {}).values():
        for section in ("dependencies", "optionalDependencies"):
            for name, info in ((importer or {}).get(section) or {}).items():
                version = str((info or {}).get("version", ""))
                if not version.startswith(("link:", "file:", "workspace:")):
                    stack.append(f"{name}@{version}")
    while stack:
        key = stack.pop()
        if key in runtime:
            continue
        runtime.add(key)
        snap = snapshots.get(key) or {}
        for section in ("dependencies", "optionalDependencies"):
            for name, version in (snap.get(section) or {}).items():
                if not str(version).startswith(("link:", "file:")):
                    stack.append(f"{name}@{version}")
    runtime_plain = {_split_spec(k) for k in runtime}
    packages = []
    for key in (data.get("packages") or {}).keys():
        name, version = _split_spec(str(key))
        if not name or version.startswith(("link:", "file:", "workspace:")):
            continue
        scope = "runtime" if (name, version) in runtime_plain else "dev"
        packages.append(Package("npm", name, version, scope=scope))
    return packages


def _npm_manifests(node_modules: Path | None) -> dict[tuple[str, str], dict[str, Any]]:
    found: dict[tuple[str, str], dict[str, Any]] = {}
    if node_modules is None:
        return found
    store = node_modules / ".pnpm"
    if not store.is_dir():
        return found
    for manifest in store.glob("*/node_modules/**/package.json"):
        rel = manifest.relative_to(store).parts
        # <entry>/node_modules/<name>/package.json or <entry>/node_modules/@scope/<name>/package.json
        if len(rel) not in (4, 5) or rel[1] != "node_modules":
            continue
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(data.get("name"), str) and isinstance(data.get("version"), str):
            found.setdefault((data["name"], data["version"]), data)
    return found


def npm_license(data: dict[str, Any]) -> str:
    value = data.get("license")
    if isinstance(value, dict):
        value = value.get("type")
    if isinstance(value, str) and value.strip():
        return value.strip()
    legacy = data.get("licenses")
    if isinstance(legacy, list):
        names = [str(item.get("type") if isinstance(item, dict) else item) for item in legacy]
        return " OR ".join(n for n in names if n)
    return ""


def resolve_npm(packages: list[Package], node_modules: Path | None, registry: bool) -> None:
    manifests = _npm_manifests(node_modules)
    for pkg in packages:
        data = manifests.get((pkg.name, pkg.version))
        if data is not None:
            pkg.declared = npm_license(data)
            pkg.source = "node_modules package.json"
        elif registry:
            quoted = urllib.parse.quote(pkg.name, safe="@")
            remote = _registry_json(f"https://registry.npmjs.org/{quoted}/{urllib.parse.quote(pkg.version, safe='')}")
            if remote is not None:
                pkg.declared = npm_license(remote)
                pkg.source = "npm registry API"
        if pkg.declared.upper().startswith("SEE LICENSE IN"):
            pkg.expression, pkg.note = "", f"custom licence file ({pkg.declared})"
        else:
            pkg.expression = normalize_expression(pkg.declared)
        pkg.category = classify_expression(pkg.expression) if pkg.expression else "unknown"


# ----------------------------------------------------------------------------- Rust


def cargo_packages(lock_path: Path, workspace_root: Path) -> list[Package]:
    lock = tomllib.loads(lock_path.read_text(encoding="utf-8"))
    entries = lock.get("package", [])
    local = {e["name"] for e in entries if "source" not in e}
    by_name: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        by_name.setdefault(entry["name"], []).append(entry)
    roots: list[str] = []
    for manifest in _cargo_manifests(workspace_root):
        data = tomllib.loads(manifest.read_text(encoding="utf-8"))
        for section in ("dependencies", "build-dependencies"):
            for dep_name, spec in (data.get(section) or {}).items():
                real = spec.get("package", dep_name) if isinstance(spec, dict) else dep_name
                roots.append(str(real))
        for target in (data.get("target") or {}).values():
            for section in ("dependencies", "build-dependencies"):
                roots.extend(str(n) for n in (target.get(section) or {}))
    runtime: set[tuple[str, str]] = set()
    stack = [r for r in roots if r not in local]
    while stack:
        ref = stack.pop()
        name, _, version = ref.partition(" ")
        candidates = by_name.get(name, [])
        if version:
            candidates = [c for c in candidates if c["version"] == version]
        for entry in candidates:
            key = (entry["name"], entry["version"])
            if key in runtime or entry["name"] in local:
                continue
            runtime.add(key)
            stack.extend(str(d) for d in entry.get("dependencies", []))
    return [
        Package(
            "cargo",
            e["name"],
            e["version"],
            scope="runtime" if (e["name"], e["version"]) in runtime else "dev",
        )
        for e in entries
        if "source" in e
    ]


def _cargo_manifests(workspace_root: Path) -> list[Path]:
    root_manifest = workspace_root / "Cargo.toml"
    manifests = [root_manifest]
    data = tomllib.loads(root_manifest.read_text(encoding="utf-8"))
    for pattern in (data.get("workspace") or {}).get("members", []):
        manifests.extend(sorted(p / "Cargo.toml" for p in workspace_root.glob(pattern) if (p / "Cargo.toml").is_file()))
    return [m for m in manifests if m.is_file()]


def _crate_manifest(cargo_home: Path | None, name: str, version: str) -> dict[str, Any] | None:
    if cargo_home is None:
        return None
    for src in sorted((cargo_home / "registry" / "src").glob("*")):
        manifest = src / f"{name}-{version}" / "Cargo.toml"
        if manifest.is_file():
            data: dict[str, Any] = tomllib.loads(manifest.read_text(encoding="utf-8"))
            return data
    for cache in sorted((cargo_home / "registry" / "cache").glob("*")):
        crate = cache / f"{name}-{version}.crate"
        if not crate.is_file():
            continue
        with tarfile.open(crate, "r:gz") as archive:
            member = archive.extractfile(f"{name}-{version}/Cargo.toml")  # read only, never extracted
            if member is not None:
                data = tomllib.loads(member.read().decode("utf-8"))
                return data
    return None


def resolve_cargo(packages: list[Package], cargo_home: Path | None, registry: bool) -> None:
    for pkg in packages:
        data = _crate_manifest(cargo_home, pkg.name, pkg.version)
        if data is not None:
            package = data.get("package", {})
            pkg.declared = str(package.get("license") or "")
            if not pkg.declared and package.get("license-file"):
                pkg.note = f"license-file {package['license-file']}"
            pkg.source = "cargo registry Cargo.toml"
        elif registry:
            quoted = urllib.parse.quote(pkg.name, safe="")
            remote = _registry_json(
                f"https://crates.io/api/v1/crates/{quoted}/{urllib.parse.quote(pkg.version, safe='')}"
            )
            if remote is not None:
                pkg.declared = str((remote.get("version") or {}).get("license") or "")
                pkg.source = "crates.io API"
        pkg.expression = normalize_expression(pkg.declared)
        pkg.category = classify_expression(pkg.expression) if pkg.expression else "unknown"


# ----------------------------------------------------------------------------- first party

SOURCE_SUFFIXES = {".py", ".rs", ".ts", ".tsx", ".js", ".mjs", ".cjs", ".css", ".sh", ".ps1", ".sql"}
SPDX_RE = re.compile(r"SPDX-License-Identifier:\s*([^\s*]+(?:\s+(?:OR|AND|WITH)\s+[^\s*]+)*)")
APACHE_MARKERS = ("Apache License", "Version 2.0, January 2004")
#: Hand-written code that must carry ``SPDX-License-Identifier: Apache-2.0`` in its first lines.
SPDX_REQUIRED_SUFFIXES = {".py", ".rs", ".ts", ".tsx", ".js", ".mjs", ".cjs", ".sh", ".ps1"}
#: Tracked code that is exempt: demo target applications (oracles, cases and benchmark patches refer
#: to their planted defects by file and line) and test fixtures / golden data whose bytes are inputs.
SPDX_EXEMPT_PREFIXES = ("examples/",)
SPDX_EXEMPT_SEGMENTS = ("/tests/fixtures/", "/testdata/", "/tests/data/", "/golden/")
#: Generated files say so in their first lines and are regenerated, never edited by hand.
GENERATED_RE = re.compile(r"\bGENERATED\b|@generated")
HEADER_LINES = 5


def tracked_files(root: Path) -> list[str]:
    git = shutil.which("git")
    if git is None:
        return []
    proc = subprocess.run([git, "ls-files"], cwd=root, capture_output=True, text=True, check=False)
    return proc.stdout.splitlines() if proc.returncode == 0 else []


def _head(path: Path) -> str:
    try:
        return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[:HEADER_LINES])
    except OSError:
        return ""


def spdx_required(rel: str) -> bool:
    """Whether a tracked path is first-party hand-written code that needs the Apache-2.0 header."""
    if Path(rel).suffix not in SPDX_REQUIRED_SUFFIXES or rel.startswith(SPDX_EXEMPT_PREFIXES):
        return False
    return not any(segment in f"/{rel}" for segment in SPDX_EXEMPT_SEGMENTS)


def missing_spdx_headers(root: Path, files: Iterable[str] | None = None) -> list[str]:
    """Tracked first-party sources without ``SPDX-License-Identifier: Apache-2.0`` (sorted)."""
    missing: list[str] = []
    for rel in tracked_files(root) if files is None else files:
        path = root / rel
        if not spdx_required(rel) or not path.is_file():
            continue
        head = _head(path)
        if GENERATED_RE.search(head):
            continue
        match = SPDX_RE.search(head)
        if match is None or match.group(1) != "Apache-2.0":
            missing.append(rel)
    return sorted(missing)


def check_first_party(root: Path, report: AuditReport) -> None:
    manifests: list[dict[str, str]] = []

    def record(path: Path, declared: str) -> None:
        rel = path.relative_to(root).as_posix()
        manifests.append({"path": rel, "license": declared})
        if declared != "Apache-2.0":
            report.findings.append(
                {"kind": "first-party-licence", "subject": rel, "detail": f"declares {declared or 'no licence'}"}
            )

    root_pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    members = (root_pyproject.get("tool", {}).get("uv", {}).get("workspace", {}) or {}).get("members", [])
    for path in [root / "pyproject.toml", *sorted(p / "pyproject.toml" for m in members for p in root.glob(m))]:
        if path.is_file():
            project = tomllib.loads(path.read_text(encoding="utf-8")).get("project", {})
            value = project.get("license", "")
            record(path, value.get("text", "") if isinstance(value, dict) else str(value))
    workspace = yaml.safe_load((root / "pnpm-workspace.yaml").read_text(encoding="utf-8")) or {}
    for path in [root / "package.json", *sorted(root / p / "package.json" for p in workspace.get("packages", []))]:
        if path.is_file():
            record(path, npm_license(json.loads(path.read_text(encoding="utf-8"))))
    engine = root / "packages" / "engine-rs"
    if (engine / "Cargo.toml").is_file():
        ws_license = str(
            (
                tomllib.loads((engine / "Cargo.toml").read_text(encoding="utf-8"))
                .get("workspace", {})
                .get("package", {})
            ).get("license", "")
        )
        for path in _cargo_manifests(engine):
            package = tomllib.loads(path.read_text(encoding="utf-8")).get("package")
            if package is None:
                continue
            value = package.get("license", "")
            declared = ws_license if isinstance(value, dict) and value.get("workspace") else str(value)
            record(path, declared)

    licence = root / "LICENSE"
    licence_ok = licence.is_file() and all(m in licence.read_text(encoding="utf-8") for m in APACHE_MARKERS)
    notice_ok = (root / "NOTICE").is_file()
    if not licence_ok:
        report.findings.append(
            {"kind": "first-party-licence", "subject": "LICENSE", "detail": "not the Apache-2.0 text"}
        )
    if not notice_ok:
        report.findings.append({"kind": "first-party-licence", "subject": "NOTICE", "detail": "missing"})

    files = with_header = apache_header = 0
    other_header: list[str] = []
    tracked = tracked_files(root)
    for rel in tracked:
        path = root / rel
        if path.suffix not in SOURCE_SUFFIXES or not path.is_file():
            continue
        files += 1
        match = SPDX_RE.search(_head(path))
        if match:
            with_header += 1
            if match.group(1) == "Apache-2.0":
                apache_header += 1
            else:
                other_header.append(f"{rel}: {match.group(1)}")
                report.findings.append({"kind": "spdx-header", "subject": rel, "detail": match.group(1)})
    required = [rel for rel in tracked if spdx_required(rel) and (root / rel).is_file()]
    generated = [rel for rel in required if GENERATED_RE.search(_head(root / rel))]
    missing = missing_spdx_headers(root, tracked)
    for rel in missing:
        report.findings.append(
            {"kind": "spdx-missing", "subject": rel, "detail": "no `SPDX-License-Identifier: Apache-2.0` header"}
        )
    report.first_party = {
        "manifests": manifests,
        "license_file_apache": licence_ok,
        "notice_file": notice_ok,
        "spdx_headers": {
            "files": files,
            "with_header": with_header,
            "apache_header": apache_header,
            "other_header": other_header,
            "required": len(required) - len(generated),
            "generated_exempt": len(generated),
            "missing": missing,
        },
    }


# ----------------------------------------------------------------------------- policy


def evaluate(report: AuditReport, *, strict: bool) -> int:
    for pkg in report.packages:
        subject = f"{pkg.ecosystem}:{pkg.name}@{pkg.version}"
        if pkg.source == "unresolved":
            kind = "unresolved"
            detail = "no local licence metadata (use --registry-metadata or install the package)"
        elif pkg.category == "strong-copyleft":
            kind, detail = "strong-copyleft", f"{pkg.expression} (ADR 0014: not in shipped artifacts without D2)"
        elif pkg.category == "unknown":
            kind, detail = "unknown-licence", f"declared {pkg.declared or 'nothing'!r} {pkg.note}".strip()
        elif pkg.category == "weak-copyleft":
            allowed = all(part in ALLOWED_WEAK for part in re.findall(r"[A-Za-z0-9.+-]+", pkg.expression)
                          if part not in ("OR", "AND", "WITH"))  # fmt: skip
            kind = "weak-copyleft-allowed" if allowed else "weak-copyleft-review"
            detail = f"{pkg.expression} ({'ADR 0014: allowed unmodified' if allowed else 'needs a licence review'})"
        else:
            continue
        report.findings.append({"kind": kind, "subject": subject, "scope": pkg.scope, "detail": detail})
    blocking = {
        "unresolved",
        "strong-copyleft",
        "unknown-licence",
        "first-party-licence",
        "spdx-header",
        "spdx-missing",
    }
    if strict:
        blocking.add("weak-copyleft-review")
    failed = [
        f for f in report.findings if f["kind"] in blocking and (f.get("scope", "runtime") == "runtime" or strict)
    ]
    return 1 if failed else 0


def audit(
    root: Path,
    *,
    node_modules: Path | None,
    cargo_home: Path | None,
    uv_cache: Path | None,
    registry: bool,
) -> AuditReport:
    report = AuditReport(generated_at=datetime.now(UTC).isoformat(timespec="seconds"))
    lockfiles = {
        "pypi": root / "uv.lock",
        "npm": root / "pnpm-lock.yaml",
        "cargo": root / "packages/engine-rs/Cargo.lock",
    }
    for eco, path in lockfiles.items():
        if not path.is_file():
            report.errors.append(f"{path.relative_to(root).as_posix()} is missing")
            continue
        report.lockfiles[eco] = path.relative_to(root).as_posix()
    if report.errors:
        return report
    py = uv_packages(lockfiles["pypi"])
    resolve_python(py, uv_cache, registry)
    js = pnpm_packages(lockfiles["npm"])
    resolve_npm(js, node_modules, registry)
    rs = cargo_packages(lockfiles["cargo"], root / "packages/engine-rs")
    resolve_cargo(rs, cargo_home, registry)
    report.packages = sorted([*py, *js, *rs], key=lambda p: (p.ecosystem, p.name.lower(), p.version))
    check_first_party(root, report)
    return report


# ----------------------------------------------------------------------------- rendering


def render_markdown(report: AuditReport, exit_code: int) -> str:
    summary = report.summary()
    lines = [
        "# Dependency licence audit",
        "",
        f"Generated {report.generated_at} by `scripts/spec/license_audit.py` (exit {exit_code}).",
        "",
        "| Ecosystem | Packages | Runtime | Unresolved | permissive | weak-copyleft | strong-copyleft | unknown |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for eco, data in summary.items():
        cats = data["by_category"]

        def cell(cat: str, cats: dict[str, dict[str, int]] = cats) -> str:
            c = cats.get(cat, {"runtime": 0, "dev": 0})
            return f"{c['runtime'] + c['dev']} ({c['runtime']} rt)"

        lines.append(
            f"| {eco} | {data['packages']} | {data['runtime']} | {data['unresolved']} | {cell('permissive')} | "
            f"{cell('weak-copyleft')} | {cell('strong-copyleft')} | {cell('unknown')} |"
        )
    lines += ["", "## Findings", ""]
    if not report.findings:
        lines.append("None.")
    for finding in sorted(report.findings, key=lambda f: (f["kind"], f["subject"])):
        scope = f" [{finding['scope']}]" if "scope" in finding else ""
        lines.append(f"* `{finding['kind']}`{scope} {finding['subject']}: {finding['detail']}")
    lines += ["", "## Licence identifiers", "", "| Expression | Category | Packages |", "|---|---|---:|"]
    by_expr: dict[tuple[str, str], int] = {}
    for pkg in report.packages:
        key = (pkg.expression or "(none)", pkg.category)
        by_expr[key] = by_expr.get(key, 0) + 1
    for (expr, cat), count in sorted(by_expr.items(), key=lambda kv: (-kv[1], kv[0])):
        lines.append(f"| {expr} | {cat} | {count} |")
    return "\n".join(lines) + "\n"


def render_notices(report: AuditReport) -> str:
    lines = [
        "# Third-party licences of shipped dependencies",
        "",
        "Generated by `uv run python scripts/spec/license_audit.py --notices <file>` from the lockfiles and the",
        "packages' own metadata. Runtime dependencies only; the licence texts ship inside each package.",
        "",
    ]
    for eco, title in (
        ("pypi", "Python (uv.lock)"),
        ("npm", "JavaScript (pnpm-lock.yaml)"),
        ("cargo", "Rust (Cargo.lock)"),
    ):
        lines += [f"## {title}", "", "| Package | Version | Licence |", "|---|---|---|"]
        for pkg in report.packages:
            if pkg.ecosystem == eco and pkg.scope == "runtime":
                lines.append(f"| {pkg.name} | {pkg.version} | {pkg.expression or pkg.declared or 'unknown'} |")
        lines.append("")
    return "\n".join(lines)


def _default_cargo_home() -> Path | None:
    import os

    env = os.environ.get("CARGO_HOME")
    path = Path(env) if env else Path.home() / ".cargo"
    return path if path.is_dir() else None


def _default_uv_cache() -> Path | None:
    import os

    env = os.environ.get("UV_CACHE_DIR")
    if env:
        return Path(env)
    uv = shutil.which("uv")
    if uv is None:
        return None
    proc = subprocess.run([uv, "cache", "dir"], capture_output=True, text=True, check=False)
    return Path(proc.stdout.strip()) if proc.returncode == 0 and proc.stdout.strip() else None


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8", newline="\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Dependency licence audit and SPDX policy check (NFR-30).")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--json", type=Path, default=None, help="write the full inventory JSON here")
    parser.add_argument("--markdown", type=Path, default=None, help="write the Markdown summary here")
    parser.add_argument("--notices", type=Path, default=None, help="write a third-party notice table here")
    parser.add_argument("--node-modules", type=Path, default=None, help="default <root>/node_modules")
    parser.add_argument("--cargo-home", type=Path, default=None, help="default $CARGO_HOME or ~/.cargo")
    parser.add_argument("--uv-cache", type=Path, default=None, help="default `uv cache dir`")
    parser.add_argument("--registry-metadata", action="store_true", help="read-only registry lookup for gaps")
    parser.add_argument("--strict", action="store_true", help="also fail on dev-only and review findings")
    args = parser.parse_args(argv)
    root: Path = args.root.resolve()
    report = audit(
        root,
        node_modules=args.node_modules or root / "node_modules",
        cargo_home=args.cargo_home or _default_cargo_home(),
        uv_cache=args.uv_cache or _default_uv_cache(),
        registry=args.registry_metadata,
    )
    if report.errors:
        for error in report.errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 2
    code = evaluate(report, strict=args.strict)
    if args.json:
        _write(args.json, json.dumps(report.to_json(), indent=2, ensure_ascii=False))
    if args.markdown:
        _write(args.markdown, render_markdown(report, code))
    if args.notices:
        _write(args.notices, render_notices(report))
    summary = report.summary()
    for eco, data in summary.items():
        print(f"{eco}: {data['packages']} packages ({data['runtime']} runtime), unresolved {data['unresolved']}, "
              f"categories {json.dumps(data['by_category'])}")  # fmt: skip
    print(f"findings: {len(report.findings)}; exit {code}")
    return code


def iter_findings(report: AuditReport, kind: str) -> Iterator[dict[str, str]]:
    """Findings of one kind (used by the contract tests)."""
    return (f for f in report.findings if f["kind"] == kind)


if __name__ == "__main__":
    raise SystemExit(main())
