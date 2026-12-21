# SPDX-License-Identifier: Apache-2.0
"""Licence audit contract (NFR-30, ADR 0014): ``scripts/spec/license_audit.py``.

The script runs against a miniature repository with fake lockfiles and fake local metadata (uv cache
wheel ``METADATA``, ``node_modules/.pnpm`` manifests, Cargo registry sources), then each test breaks
one policy to prove it is detected. No network access: ``--registry-metadata`` is never passed.
"""

from __future__ import annotations

import importlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
APACHE_TEXT = "                                 Apache License\n                           Version 2.0, January 2004\n"


@pytest.fixture(scope="module")
def audit() -> ModuleType:
    sys.path.insert(0, str(REPO_ROOT / "scripts" / "spec"))
    try:
        return importlib.import_module("license_audit")
    finally:
        sys.path.remove(str(REPO_ROOT / "scripts" / "spec"))


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _py_meta(cache: Path, name: str, version: str, *headers: str) -> None:
    dist = name.replace("-", "_")
    _write(cache / "archive-v0" / f"h{abs(hash(name)) % 10_000}" / f"{dist}-{version}.dist-info" / "METADATA",
           "Metadata-Version: 2.4\nName: " + name + "\nVersion: " + version + "\n" + "".join(h + "\n" for h in headers))  # fmt: skip


def _npm_meta(node_modules: Path, name: str, version: str, license_value: object) -> None:
    entry = f"{name.replace('/', '+')}@{version}"
    _write(node_modules / ".pnpm" / entry / "node_modules" / name / "package.json",
           json.dumps({"name": name, "version": version, "license": license_value}))  # fmt: skip


def _crate(cargo_home: Path, name: str, version: str, license_value: str) -> None:
    _write(cargo_home / "registry" / "src" / "index.crates.io-test" / f"{name}-{version}" / "Cargo.toml",
           f'[package]\nname = "{name}"\nversion = "{version}"\nlicense = "{license_value}"\n')  # fmt: skip


@pytest.fixture
def mini(tmp_path: Path) -> dict[str, Path]:
    root = tmp_path / "repo"
    cache, node_modules, cargo_home = tmp_path / "uvcache", root / "node_modules", tmp_path / "cargo"
    _write(root / "LICENSE", APACHE_TEXT)
    _write(root / "NOTICE", "Mini\n")
    _write(root / "pyproject.toml",
           '[project]\nname = "mini"\nversion = "0.1.0"\nlicense = "Apache-2.0"\n\n'
           '[tool.uv.workspace]\nmembers = ["packages/core"]\n')  # fmt: skip
    _write(
        root / "packages/core/pyproject.toml",
        '[project]\nname = "mini-core"\nversion = "0.1.0"\nlicense = "Apache-2.0"\n',
    )
    _write(root / "uv.lock", """version = 1
[[package]]
name = "mini"
version = "0.1.0"
source = { virtual = "." }
[package.dev-dependencies]
dev = [{ name = "bctest-gpl-tool" }]

[[package]]
name = "mini-core"
version = "0.1.0"
source = { editable = "packages/core" }
dependencies = [{ name = "bctest-runtime-lib", extra = ["fast"] }]

[[package]]
name = "bctest-runtime-lib"
version = "1.0.0"
source = { registry = "https://pypi.org/simple" }
[package.optional-dependencies]
fast = [{ name = "bctest-speedups" }]

[[package]]
name = "bctest-speedups"
version = "2.0.0"
source = { registry = "https://pypi.org/simple" }

[[package]]
name = "bctest-gpl-tool"
version = "3.0.0"
source = { registry = "https://pypi.org/simple" }
""")  # fmt: skip
    _py_meta(cache, "bctest-runtime-lib", "1.0.0", "License-Expression: MIT")
    _py_meta(cache, "bctest-speedups", "2.0.0", "Classifier: License :: OSI Approved :: BSD License")
    _py_meta(cache, "bctest-gpl-tool", "3.0.0", "License: GPLv3")
    _write(root / "package.json", json.dumps({"name": "mini", "private": True, "license": "Apache-2.0"}))
    _write(root / "pnpm-workspace.yaml", 'packages:\n  - "apps/web"\n')
    _write(root / "apps/web/package.json", json.dumps({"name": "@mini/web", "license": "Apache-2.0"}))
    _write(root / "pnpm-lock.yaml", """lockfileVersion: '9.0'
importers:
  .: {}
  apps/web:
    dependencies:
      left-pad:
        specifier: 1.3.0
        version: 1.3.0
    devDependencies:
      '@scope/linter':
        specifier: 2.0.0
        version: 2.0.0(left-pad@1.3.0)
packages:
  left-pad@1.3.0:
    resolution: {integrity: sha512-x}
  '@scope/linter@2.0.0':
    resolution: {integrity: sha512-y}
  dual@1.0.0:
    resolution: {integrity: sha512-z}
snapshots:
  left-pad@1.3.0:
    dependencies:
      dual: 1.0.0
  dual@1.0.0: {}
  '@scope/linter@2.0.0(left-pad@1.3.0)':
    dependencies:
      left-pad: 1.3.0
""")  # fmt: skip
    _npm_meta(node_modules, "left-pad", "1.3.0", "WTFPL")
    _npm_meta(node_modules, "@scope/linter", "2.0.0", {"type": "MPL-2.0"})
    _npm_meta(node_modules, "dual", "1.0.0", "(MIT OR GPL-3.0-only)")
    engine = root / "packages/engine-rs"
    _write(
        engine / "Cargo.toml", '[workspace]\nmembers = ["crates/*"]\n\n[workspace.package]\nlicense = "Apache-2.0"\n'
    )
    _write(engine / "crates/core/Cargo.toml",
           '[package]\nname = "core"\nversion = "0.1.0"\nlicense.workspace = true\n\n'
           '[dependencies]\nserde = "1"\n\n[dev-dependencies]\nproptest = "1"\n')  # fmt: skip
    _write(engine / "Cargo.lock", """version = 4
[[package]]
name = "core"
version = "0.1.0"
dependencies = ["proptest", "serde"]

[[package]]
name = "serde"
version = "1.0.0"
source = "registry+https://github.com/rust-lang/crates.io-index"

[[package]]
name = "proptest"
version = "1.0.0"
source = "registry+https://github.com/rust-lang/crates.io-index"
""")  # fmt: skip
    _crate(cargo_home, "serde", "1.0.0", "MIT OR Apache-2.0")
    _crate(cargo_home, "proptest", "1.0.0", "MIT/Apache-2.0")
    return {"root": root, "uv_cache": cache, "node_modules": node_modules, "cargo_home": cargo_home}


def _run(audit: ModuleType, mini: dict[str, Path], *extra: str) -> tuple[int, dict[str, object]]:
    out = mini["root"].parent / "audit.json"
    code = audit.main(
        ["--root", str(mini["root"]), "--uv-cache", str(mini["uv_cache"]), "--node-modules", str(mini["node_modules"]),
         "--cargo-home", str(mini["cargo_home"]), "--json", str(out), *extra]
    )  # fmt: skip
    return code, json.loads(out.read_text(encoding="utf-8")) if out.is_file() else {}


def _pkg(report: dict[str, object], eco: str, name: str) -> dict[str, str]:
    packages = report["packages"]
    assert isinstance(packages, list)
    return next(p for p in packages if p["ecosystem"] == eco and p["name"] == name)


@pytest.mark.req("NFR-30")
def test_spdx_expressions_are_normalised_and_classified(audit: ModuleType) -> None:
    assert audit.normalize_expression("MIT/Apache-2.0") == "MIT OR Apache-2.0"
    assert audit.normalize_expression("Apache 2.0") == "Apache-2.0"
    assert audit.normalize_expression("GPL-2.0+") == "GPL-2.0-or-later"
    assert audit.classify_expression("MIT OR GPL-3.0-only") == "permissive", "OR takes the best choice"
    assert audit.classify_expression("Apache-2.0 AND LGPL-3.0-or-later") == "weak-copyleft", "AND takes the worst"
    assert audit.classify_expression("Apache-2.0 WITH LLVM-exception") == "permissive"
    assert audit.classify_expression("(MIT OR Apache-2.0) AND Unicode-3.0") == "permissive"
    assert audit.classify_expression("AGPL-3.0-only") == "strong-copyleft"
    assert audit.classify_expression("SEE LICENSE IN LICENSE.md") == "unknown"
    assert audit.classify_expression("(MIT") == "unknown"


@pytest.mark.req("NFR-30")
def test_python_metadata_prefers_the_expression_then_field_then_classifiers(audit: ModuleType) -> None:
    import email.message

    message = email.message.Message()
    message["License"] = "Copyright (c) ...\nPermission is hereby granted, free of charge, to any person"
    message["Classifier"] = "License :: OSI Approved :: MIT License"
    assert audit.python_license(message)[1] == "MIT"
    only_text = email.message.Message()
    only_text["License"] = "Redistribution and use in source and binary forms\n..."
    _declared, expression, note = audit.python_license(only_text)
    assert expression == "BSD-like" and "licence text" in note
    pep639 = email.message.Message()
    pep639["License-Expression"] = "BSD-3-Clause"
    pep639["License"] = "ignored"
    assert audit.python_license(pep639)[1:] == ("BSD-3-Clause", "License-Expression")


@pytest.mark.req("NFR-30")
def test_clean_inventory_resolves_every_package_with_its_scope(audit: ModuleType, mini: dict[str, Path]) -> None:
    code, report = _run(audit, mini)
    assert code == 0, report.get("findings")
    assert _pkg(report, "pypi", "bctest-runtime-lib")["scope"] == "runtime"
    assert _pkg(report, "pypi", "bctest-speedups")["scope"] == "runtime", "extras of runtime packages are shipped"
    gpl = _pkg(report, "pypi", "bctest-gpl-tool")
    assert gpl["scope"] == "dev" and gpl["category"] == "strong-copyleft" and gpl["expression"] == "GPL-3.0-only"
    assert _pkg(report, "npm", "dual")["scope"] == "runtime" and _pkg(report, "npm", "dual")["category"] == "permissive"
    assert _pkg(report, "npm", "@scope/linter")["scope"] == "dev"
    assert _pkg(report, "cargo", "serde")["scope"] == "runtime"
    assert _pkg(report, "cargo", "proptest")["scope"] == "dev", "dev-dependencies of first-party crates are not shipped"
    assert _pkg(report, "cargo", "proptest")["expression"] == "MIT OR Apache-2.0"
    summary = report["summary"]
    assert isinstance(summary, dict) and all(summary[e]["unresolved"] == 0 for e in ("pypi", "npm", "cargo"))
    first_party = report["first_party"]
    assert isinstance(first_party, dict) and first_party["license_file_apache"] and first_party["notice_file"]
    assert {m["path"] for m in first_party["manifests"]} >= {"pyproject.toml", "apps/web/package.json",
                                                              "packages/engine-rs/crates/core/Cargo.toml"}  # fmt: skip

    strict, _ = _run(audit, mini, "--strict")
    assert strict == 1, "--strict also fails on the dev-only GPL tool"


@pytest.mark.req("NFR-30")
def test_strong_copyleft_or_unresolved_runtime_dependencies_fail(audit: ModuleType, mini: dict[str, Path]) -> None:
    _npm_meta(mini["node_modules"], "left-pad", "1.3.0", "AGPL-3.0-only")
    code, report = _run(audit, mini)
    assert code == 1
    assert any(f["kind"] == "strong-copyleft" and f["subject"] == "npm:left-pad@1.3.0" for f in report["findings"])

    shutil.rmtree(mini["node_modules"] / ".pnpm" / "left-pad@1.3.0")
    code, report = _run(audit, mini)
    assert code == 1
    assert any(f["kind"] == "unresolved" and f["scope"] == "runtime" for f in report["findings"])


@pytest.mark.req("NFR-30")
def test_first_party_licence_policy_is_enforced(audit: ModuleType, mini: dict[str, Path]) -> None:
    _write(mini["root"] / "packages/core/pyproject.toml", '[project]\nname = "mini-core"\nlicense = "MIT"\n')
    (mini["root"] / "NOTICE").unlink()
    code, report = _run(audit, mini)
    assert code == 1
    subjects = {f["subject"] for f in report["findings"] if f["kind"] == "first-party-licence"}
    assert subjects == {"packages/core/pyproject.toml", "NOTICE"}


@pytest.mark.req("NFR-30")
def test_foreign_spdx_headers_in_tracked_sources_are_findings(audit: ModuleType, mini: dict[str, Path]) -> None:
    git = shutil.which("git")
    if git is None:
        pytest.skip("git is not installed")
    root = mini["root"]
    _write(root / "src/ok.py", "# SPDX-License-Identifier: Apache-2.0\n")
    _write(root / "src/bad.py", "# SPDX-License-Identifier: GPL-3.0-only\nprint('x')\n")
    _write(root / "src/plain.py", "print('no header')\n")
    subprocess.run([git, "init", "-q"], cwd=root, check=True)
    subprocess.run([git, "add", "src"], cwd=root, check=True)
    code, report = _run(audit, mini)
    headers = report["first_party"]["spdx_headers"]  # type: ignore[index]
    assert headers["files"] == 3 and headers["with_header"] == 2 and headers["apache_header"] == 1
    assert code == 1 and any(f["kind"] == "spdx-header" and f["subject"] == "src/bad.py" for f in report["findings"])


@pytest.mark.req("NFR-30")
def test_missing_lockfile_is_a_usage_error(audit: ModuleType, mini: dict[str, Path]) -> None:
    (mini["root"] / "pnpm-lock.yaml").unlink()
    code, report = _run(audit, mini)
    assert code == 2 and report == {}


@pytest.mark.req("NFR-30")
def test_registry_lookups_are_limited_to_the_public_registries(audit: ModuleType) -> None:
    with pytest.raises(ValueError):
        audit._registry_json("file:///etc/passwd")
    with pytest.raises(ValueError):
        audit._registry_json("https://example.invalid/pypi/x/1/json")


@pytest.mark.req("NFR-30")
def test_first_party_sources_without_an_spdx_header_are_findings(audit: ModuleType, mini: dict[str, Path]) -> None:
    git = shutil.which("git")
    if git is None:
        pytest.skip("git is not installed")
    root = mini["root"]
    _write(
        root / "src/ok.py", "#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n# SPDX-License-Identifier: Apache-2.0\n"
    )
    _write(root / "src/ok.ts", "// SPDX-License-Identifier: Apache-2.0\nexport const x = 1;\n")
    _write(root / "src/missing.rs", "fn main() {}\n")
    _write(root / "src/missing.mjs", "#!/usr/bin/env node\nconsole.log(1);\n")
    _write(root / "src/gen.ts", "/* eslint-disable */\n// GENERATED FILE - do not edit by hand.\nexport {};\n")
    _write(root / "src/style.css", "body {}\n")
    _write(root / "examples/demo/app/main.py", "print('planted defect at a fixed line')\n")
    _write(root / "pkg/tests/fixtures/app/server.py", "print('fixture')\n")
    _write(root / "pkg/testdata/golden/case.rs", "fn main() {}\n")
    subprocess.run([git, "init", "-q"], cwd=root, check=True)
    subprocess.run([git, "add", "src", "examples", "pkg"], cwd=root, check=True)

    assert audit.missing_spdx_headers(root) == ["src/missing.mjs", "src/missing.rs"]
    code, report = _run(audit, mini)
    headers = report["first_party"]["spdx_headers"]  # type: ignore[index]
    assert headers["required"] == 4 and headers["missing"] == ["src/missing.mjs", "src/missing.rs"]
    assert code == 1
    assert {f["subject"] for f in report["findings"] if f["kind"] == "spdx-missing"} == {
        "src/missing.mjs",
        "src/missing.rs",
    }


@pytest.mark.req("NFR-30")
def test_every_first_party_source_file_in_the_repository_carries_the_apache_header(audit: ModuleType) -> None:
    if shutil.which("git") is None or not (REPO_ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    assert audit.missing_spdx_headers(REPO_ROOT) == [], "add `SPDX-License-Identifier: Apache-2.0` (ADR 0014)"
