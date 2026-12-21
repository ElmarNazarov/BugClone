# SPDX-License-Identifier: Apache-2.0
from __future__ import annotations

import base64
import hashlib
import sys
import uuid
from importlib.metadata import PathDistribution
from pathlib import Path

import pytest

from bugclone_adapter_sdk import (
    ENTRY_POINT_GROUP,
    AdapterLifecycleError,
    AdapterRegistry,
    PluginPin,
    TrustPolicy,
    distribution_digest,
    evaluate_trust,
)
from bugclone_domain.enums import ApprovalType

PLUGIN_SOURCE = """
from bugclone_domain.models.platform import AdapterManifest

LOADED = True


class Adapter:
    def __init__(self):
        self.manifest = AdapterManifest(kind="app", name={name!r}, version="1.0.0", compatibility={compat!r})


def create():
    return Adapter()
"""


def make_plugin(
    root: Path,
    *,
    dist_name: str = "acme-bugclone-adapter",
    version: str = "1.0.0",
    ep_name: str = "acme",
    manifest_name: str | None = None,
    compat: dict[str, str] | None = None,
    body: str | None = None,
) -> tuple[PathDistribution, str]:
    """Write a minimal installed distribution (module + dist-info with RECORD and entry points)."""
    module = f"acme_plugin_{uuid.uuid4().hex[:8]}"
    site = root / "site"
    pkg = site / module
    pkg.mkdir(parents=True)
    source = body or PLUGIN_SOURCE.format(name=manifest_name or ep_name, compat=compat or {"bugclone": ">=0.9,<2"})
    (pkg / "__init__.py").write_text(source, encoding="utf-8")
    info = site / f"{dist_name.replace('-', '_')}-{version}.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {dist_name}\nVersion: {version}\n", encoding="utf-8")
    (info / "entry_points.txt").write_text(f"[{ENTRY_POINT_GROUP}]\n{ep_name} = {module}:create\n", encoding="utf-8")
    rows = []
    for path in [pkg / "__init__.py", info / "METADATA", info / "entry_points.txt"]:
        data = path.read_bytes()
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
        rows.append(f"{path.relative_to(site).as_posix()},sha256={digest},{len(data)}")
    rows.append(f"{info.name}/RECORD,,")
    (info / "RECORD").write_text("\n".join(rows) + "\n", encoding="utf-8")
    return PathDistribution(info), module


def registry_for(dist: PathDistribution, monkeypatch: pytest.MonkeyPatch, **kw) -> AdapterRegistry:
    monkeypatch.syspath_prepend(str(Path(str(dist.locate_file(""))).resolve()))
    return AdapterRegistry(entry_point_source=lambda: dist.entry_points.select(group=ENTRY_POINT_GROUP), **kw)


@pytest.mark.req("FP-24", "FT-18")
def test_unlisted_third_party_plugin_is_rejected_without_import(tmp_path: Path, monkeypatch) -> None:
    dist, module = make_plugin(tmp_path)
    registry = registry_for(dist, monkeypatch)
    [entry] = registry.discover()
    assert entry.trust.verdict == "rejected" and not entry.active
    assert module not in sys.modules, "untrusted plugin code was imported"
    with pytest.raises(AdapterLifecycleError) as info:
        registry.get("acme")
    assert info.value.lifecycle_code == "permission_denied"


@pytest.mark.req("FP-24", "FT-18")
def test_allowlisted_unpinned_plugin_requires_install_approval(tmp_path: Path, monkeypatch) -> None:
    dist, module = make_plugin(tmp_path)
    policy = TrustPolicy(allowlist=["acme_bugclone_adapter"])
    registry = registry_for(dist, monkeypatch, trust_policy=policy)
    [entry] = registry.discover()
    assert entry.trust.verdict == "approval_required"
    assert entry.trust.required_approval == ApprovalType.INSTALL_ADAPTER
    assert not entry.active and module not in sys.modules

    approved = registry_for(dist, monkeypatch, trust_policy=policy, install_approvals=["Acme.Bugclone-Adapter"])
    [entry] = approved.discover()
    assert entry.trust.verdict == "approved_unpinned" and entry.active
    assert entry.manifest is not None and entry.manifest.trusted is False
    assert approved.get("acme", kind="app").manifest.name == "acme"
    with pytest.raises(AdapterLifecycleError):
        approved.get("acme", kind="datastore")


@pytest.mark.req("FP-24", "FT-18")
def test_sha256_pinned_plugin_is_trusted_and_tampering_is_rejected(tmp_path: Path, monkeypatch) -> None:
    dist, module = make_plugin(tmp_path)
    digest = distribution_digest(dist)
    policy = TrustPolicy(pins=[PluginPin(distribution="acme-bugclone-adapter", version="1.0.0", sha256=digest)])
    [entry] = registry_for(dist, monkeypatch, trust_policy=policy).discover()
    assert entry.trust.verdict == "trusted_pinned" and entry.active
    assert entry.manifest is not None and entry.manifest.trusted and entry.manifest.digest == digest

    # Tamper with installed code without touching RECORD: the recomputed digest changes.
    init = Path(str(dist.locate_file(f"{module}/__init__.py")))
    init.write_text(init.read_text(encoding="utf-8") + "\nEVIL = True\n", encoding="utf-8")
    sys.modules.pop(module, None)
    tampered = registry_for(dist, monkeypatch, trust_policy=policy, install_approvals=["acme-bugclone-adapter"])
    [entry] = tampered.discover()
    assert entry.trust.verdict == "rejected" and "digest" in entry.trust.reason
    assert not entry.active and module not in sys.modules
    with pytest.raises(AdapterLifecycleError) as info:
        tampered.get("acme")
    assert info.value.lifecycle_code == "corrupt_artifact"


@pytest.mark.req("FP-24", "FT-18")
def test_pinned_version_mismatch_and_missing_files(tmp_path: Path) -> None:
    dist, module = make_plugin(tmp_path)
    digest = distribution_digest(dist)
    policy = TrustPolicy(pins=[PluginPin(distribution="acme-bugclone-adapter", version="2.0.0", sha256=digest)])
    decision = evaluate_trust("acme-bugclone-adapter", "1.0.0", policy, digest=digest)
    assert decision.verdict == "rejected" and "version" in decision.reason
    Path(str(dist.locate_file(f"{module}/__init__.py"))).unlink()
    with pytest.raises(AdapterLifecycleError) as info:
        distribution_digest(dist)
    assert info.value.lifecycle_code == "corrupt_artifact"


@pytest.mark.req("FP-24")
def test_builtin_distributions_are_trusted() -> None:
    decision = evaluate_trust("bugclone_adapters_apps", "0.9.0", TrustPolicy())
    assert decision.verdict == "trusted_builtin" and decision.allowed and decision.trusted
    assert evaluate_trust(None, None, TrustPolicy()).verdict == "rejected"


@pytest.mark.req("FP-24", "FT-01")
def test_incompatible_or_mislabelled_plugins_are_not_activated(tmp_path: Path, monkeypatch) -> None:
    policy = TrustPolicy(allowlist=["acme-bugclone-adapter"])
    dist, _ = make_plugin(tmp_path / "a", compat={"bugclone": ">=7"})
    [entry] = registry_for(
        dist, monkeypatch, trust_policy=policy, install_approvals=["acme-bugclone-adapter"]
    ).discover()
    assert not entry.active and entry.problems[0].code == "incompatible_version"

    dist, _ = make_plugin(tmp_path / "b", manifest_name="someone-else")
    [entry] = registry_for(
        dist, monkeypatch, trust_policy=policy, install_approvals=["acme-bugclone-adapter"]
    ).discover()
    assert not entry.active and entry.problems[0].code == "schema_mismatch"

    dist, _ = make_plugin(tmp_path / "c", body="raise ImportError('broken plugin')\n")
    registry = registry_for(dist, monkeypatch, trust_policy=policy, install_approvals=["acme-bugclone-adapter"])
    [entry] = registry.discover()
    assert not entry.active and entry.problems[0].code == "corrupt_artifact"
    assert registry.manifests() == []


@pytest.mark.req("FP-24")
def test_trust_policy_loads_from_yaml(tmp_path: Path) -> None:
    path = tmp_path / "trust.yaml"
    path.write_text(
        "allowlist: [Acme_Adapter]\npins:\n  - distribution: Other.Adapter\n    sha256: " + "a" * 64 + "\n",
        encoding="utf-8",
    )
    policy = TrustPolicy.load(path)
    assert policy.allowlist == ["acme-adapter"]
    assert policy.pin_for("other_adapter") is not None
    path.write_text("allowlist: 5\n", encoding="utf-8")
    with pytest.raises(AdapterLifecycleError):
        TrustPolicy.load(path)


@pytest.mark.req("FP-24")
def test_in_process_registration_and_unknown_names() -> None:
    class Builtin:
        from bugclone_domain.models.platform import AdapterManifest

        manifest = AdapterManifest(kind="app", name="inproc", version="1")

    registry = AdapterRegistry(entry_point_source=lambda: [])
    entry = registry.register(Builtin())
    assert entry.active and entry.manifest is not None and entry.manifest.trusted
    assert registry.get("inproc") is not None
    with pytest.raises(AdapterLifecycleError) as info:
        registry.get("nope")
    assert info.value.lifecycle_code == "unsupported"
    with pytest.raises(AdapterLifecycleError):
        registry.register(object())
