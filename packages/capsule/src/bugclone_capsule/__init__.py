# SPDX-License-Identifier: Apache-2.0
"""BugClone Portable Bug Capsule (Master spec §11).

Build the §11.1 directory layout, pack it into a deterministic ``.bcz``, inspect it without executing
anything (T-16), verify hashes and the optional Ed25519 signature (TH-12) and extract it safely (TH-06).
"""

from bugclone_capsule.archive import write_bcz
from bugclone_capsule.build import build_capsule, read_manifest_file, sign_capsule_dir
from bugclone_capsule.inspection import ensure_valid, extract_capsule, inspect_capsule, verify_capsule
from bugclone_capsule.models import (
    CapsuleFileStatus,
    CapsuleInputs,
    CapsuleInspection,
    CapsuleIssue,
    CapsuleLimits,
    CapsuleSigningKey,
    ExtraFile,
    PackagedExperiment,
)
from bugclone_capsule.portability import (
    PORTABILITY_FILE,
    PORTABILITY_SCHEMA,
    AdapterRef,
    DependencyGraph,
    DevicePrerequisite,
    EventScript,
    FileDigest,
    FixtureSet,
    ImageRef,
    PortabilityDocument,
    ServiceNode,
    SourcePin,
    dependency_graph,
    image_ref,
    lockfile_digests,
    read_portability,
    support_profile_id,
)
from bugclone_capsule.signing import (
    generate_signing_keypair,
    public_key_fingerprint,
    sign_manifest,
    verify_signature,
)

__all__ = [
    "PORTABILITY_FILE",
    "PORTABILITY_SCHEMA",
    "AdapterRef",
    "CapsuleFileStatus",
    "CapsuleInputs",
    "CapsuleInspection",
    "CapsuleIssue",
    "CapsuleLimits",
    "CapsuleSigningKey",
    "DependencyGraph",
    "DevicePrerequisite",
    "EventScript",
    "ExtraFile",
    "FileDigest",
    "FixtureSet",
    "ImageRef",
    "PackagedExperiment",
    "PortabilityDocument",
    "ServiceNode",
    "SourcePin",
    "build_capsule",
    "dependency_graph",
    "ensure_valid",
    "extract_capsule",
    "generate_signing_keypair",
    "image_ref",
    "inspect_capsule",
    "lockfile_digests",
    "public_key_fingerprint",
    "read_manifest_file",
    "read_portability",
    "sign_capsule_dir",
    "sign_manifest",
    "support_profile_id",
    "verify_capsule",
    "verify_signature",
    "write_bcz",
]
