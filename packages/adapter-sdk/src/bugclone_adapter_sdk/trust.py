# SPDX-License-Identifier: Apache-2.0
"""Plugin trust checks for the local trusted adapter registry (FP-24, stage 23 gate).

Rules (evaluated *before* any plugin code is imported):

* first-party distributions shipped with BugClone (``builtin_distributions``) are trusted;
* a distribution with a sha256 pin is trusted only when the recomputed content digest (and the
  pinned version, when given) match; a mismatch is rejected even with an approval;
* an allow-listed but unpinned third-party distribution needs an explicit ``INSTALL_ADAPTER``
  approval for that distribution; without it the adapter is not activated;
* anything else is rejected: plugins are never auto-installed or activated from issue text.

The content digest is recomputed from the installed files listed in the distribution ``RECORD``
(paths + file sha256, sorted), so a tampered file changes the digest even if RECORD was not updated.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from collections.abc import Iterable
from importlib.metadata import Distribution
from pathlib import Path
from typing import Final, Literal

from pydantic import Field, ValidationError, field_validator

from bugclone_adapter_sdk.errors import AdapterLifecycleError
from bugclone_adapter_sdk.protocol import describe_validation_error
from bugclone_adapter_sdk.safe_yaml import load_yaml_mapping
from bugclone_domain.enums import ApprovalType
from bugclone_domain.models.common import StrictModel

BUILTIN_DISTRIBUTIONS: Final[tuple[str, ...]] = (
    "bugclone-adapter-sdk",
    "bugclone-adapters-apps",
    "bugclone-datastores",
    "bugclone-dependencies",
    "bugclone-devices",
    "bugclone-integrations",
    "bugclone-llm",
    "bugclone-media",
    "bugclone-oracle",
    "bugclone-runner",
)

_SKIPPED_METADATA: Final = frozenset({"RECORD", "INSTALLER", "REQUESTED", "direct_url.json"})


def canonical_distribution_name(name: str) -> str:
    """PEP 503 normalization: lowercase, runs of ``-_.`` collapsed to ``-``."""
    return re.sub(r"[-_.]+", "-", name).lower()


class PluginPin(StrictModel):
    distribution: str = Field(min_length=1, max_length=128)
    version: str | None = None
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")

    @field_validator("distribution")
    @classmethod
    def _normalize(cls, v: str) -> str:
        return canonical_distribution_name(v)


class TrustPolicy(StrictModel):
    builtin_distributions: list[str] = Field(default_factory=lambda: list(BUILTIN_DISTRIBUTIONS))
    allowlist: list[str] = Field(default_factory=list, description="Third-party distributions that may be used")
    pins: list[PluginPin] = Field(default_factory=list)

    @field_validator("builtin_distributions", "allowlist")
    @classmethod
    def _normalize(cls, v: list[str]) -> list[str]:
        return sorted({canonical_distribution_name(x) for x in v})

    def pin_for(self, distribution: str) -> PluginPin | None:
        name = canonical_distribution_name(distribution)
        return next((p for p in self.pins if p.distribution == name), None)

    @classmethod
    def load(cls, path: Path) -> TrustPolicy:
        """Load a policy file (YAML or JSON)."""
        data = path.read_bytes()
        raw = (
            json.loads(data.decode("utf-8"))
            if path.suffix.lower() == ".json"
            else load_yaml_mapping(data, source=path.name)
        )
        try:
            return cls.model_validate(raw)
        except ValidationError as exc:
            raise AdapterLifecycleError("schema_mismatch", f"{path.name}: {describe_validation_error(exc)}") from None


TrustVerdict = Literal["trusted_builtin", "trusted_pinned", "approved_unpinned", "approval_required", "rejected"]


class TrustDecision(StrictModel):
    distribution: str | None
    version: str | None = None
    verdict: TrustVerdict
    allowed: bool
    trusted: bool = Field(description="Builtin or digest-pinned (approved_unpinned is allowed but not trusted)")
    digest: str | None = None
    reason: str
    required_approval: ApprovalType | None = None


def _record_paths(dist: Distribution) -> list[str]:
    """Paths listed in RECORD. ``Distribution.files`` silently drops missing files, so RECORD is parsed
    directly: a deleted file must make verification fail instead of shrinking the digest input."""
    text = dist.read_text("RECORD")
    if not text:
        raise AdapterLifecycleError(
            "corrupt_artifact",
            "distribution has no RECORD; its content cannot be verified",
            remediation="reinstall the adapter from a wheel",
        )
    paths: list[str] = []
    for row in csv.reader(io.StringIO(text)):
        if row and row[0].strip():
            paths.append(row[0].strip().replace("\\", "/"))
    return paths


def distribution_digest(dist: Distribution) -> str:
    """sha256 over sorted ``(path, file sha256)`` of every installed file of ``dist``.

    Byte-code caches and install-time metadata (RECORD, INSTALLER, REQUESTED, direct_url.json) are
    excluded so that the same wheel yields the same digest wherever it is installed. A file listed in
    RECORD but missing on disk is a ``corrupt_artifact``.
    """
    entries: list[tuple[str, str]] = []
    for rel in _record_paths(dist):
        name = rel.rsplit("/", 1)[-1]
        if rel.endswith(".pyc") or "__pycache__/" in rel:
            continue
        if ".dist-info/" in rel and name in _SKIPPED_METADATA:
            continue
        path = Path(str(dist.locate_file(rel)))
        if not path.is_file():
            raise AdapterLifecycleError(
                "corrupt_artifact",
                f"distribution file listed in RECORD is missing: {rel}",
                remediation="reinstall the adapter distribution",
            )
        entries.append((rel, _file_sha256(path)))
    if not entries:
        raise AdapterLifecycleError("corrupt_artifact", "distribution RECORD lists no verifiable files")
    digest = hashlib.sha256()
    for rel, file_digest in sorted(entries):
        digest.update(f"{rel}\0{file_digest}\n".encode())
    return digest.hexdigest()


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def evaluate_trust(
    distribution: str | None,
    version: str | None,
    policy: TrustPolicy,
    *,
    digest: str | None = None,
    install_approved: bool = False,
) -> TrustDecision:
    """Decide whether an adapter distribution may be activated. Pure function (digest precomputed)."""
    if distribution is None:
        return TrustDecision(
            distribution=None,
            verdict="rejected",
            allowed=False,
            trusted=False,
            reason="adapter is not provided by an installed distribution",
        )
    name = canonical_distribution_name(distribution)
    if name in policy.builtin_distributions:
        return TrustDecision(
            distribution=name,
            version=version,
            verdict="trusted_builtin",
            allowed=True,
            trusted=True,
            digest=digest,
            reason="first-party BugClone distribution",
        )
    pin = policy.pin_for(name)
    if pin is not None:
        if pin.version is not None and pin.version != version:
            return TrustDecision(
                distribution=name,
                version=version,
                verdict="rejected",
                allowed=False,
                trusted=False,
                digest=digest,
                reason=f"installed version {version} does not match pinned version {pin.version}",
            )
        if digest is None or digest != pin.sha256:
            return TrustDecision(
                distribution=name,
                version=version,
                verdict="rejected",
                allowed=False,
                trusted=False,
                digest=digest,
                reason="content digest does not match the sha256 pin (tampered or different build)",
            )
        return TrustDecision(
            distribution=name,
            version=version,
            verdict="trusted_pinned",
            allowed=True,
            trusted=True,
            digest=digest,
            reason="content digest matches the sha256 pin",
        )
    if name not in policy.allowlist:
        return TrustDecision(
            distribution=name,
            version=version,
            verdict="rejected",
            allowed=False,
            trusted=False,
            digest=digest,
            reason="distribution is not in the local trusted registry allowlist",
        )
    if install_approved:
        return TrustDecision(
            distribution=name,
            version=version,
            verdict="approved_unpinned",
            allowed=True,
            trusted=False,
            digest=digest,
            reason="allow-listed, unpinned; activated by an explicit INSTALL_ADAPTER approval",
        )
    return TrustDecision(
        distribution=name,
        version=version,
        verdict="approval_required",
        allowed=False,
        trusted=False,
        digest=digest,
        reason="allow-listed but unpinned third-party adapter requires an INSTALL_ADAPTER approval",
        required_approval=ApprovalType.INSTALL_ADAPTER,
    )


def evaluate_distribution(
    dist: Distribution, policy: TrustPolicy, *, install_approvals: Iterable[str] = ()
) -> TrustDecision:
    """Evaluate an installed distribution, computing its digest only when a pin needs it."""
    name = dist.metadata["Name"]
    version = dist.version
    canonical = canonical_distribution_name(name) if name else None
    digest: str | None = None
    if canonical is not None and policy.pin_for(canonical) is not None:
        try:
            digest = distribution_digest(dist)
        except AdapterLifecycleError as exc:
            return TrustDecision(
                distribution=canonical,
                version=version,
                verdict="rejected",
                allowed=False,
                trusted=False,
                reason=exc.message,
            )
    approved = {canonical_distribution_name(a) for a in install_approvals}
    return evaluate_trust(canonical, version, policy, digest=digest, install_approved=canonical in approved)
