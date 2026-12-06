# bugclone-capsule

Portable Bug Capsule library (`bugclone_capsule`, Master spec §11): writes the capsule directory
layout, packs it into a deterministic `.bcz`, inspects it **without executing anything** (T-16),
verifies hashes and the optional Ed25519 signature (TH-12) and extracts it safely (TH-06).

## Public API

```python
from bugclone_capsule import (
    CapsuleInputs,
    CapsuleSigningKey,
    CapsuleLimits,
    CapsuleInspection,
    build_capsule,
    write_bcz,
    inspect_capsule,
    verify_capsule,
    extract_capsule,
    sign_manifest,
    verify_signature,
    sign_capsule_dir,
    generate_signing_keypair,
    ensure_valid,
)

manifest = build_capsule(out_dir=Path("cap"), inputs=CapsuleInputs(...))  # §11.1 layout + checksums.sha256
sha256 = write_bcz(Path("cap"), Path("demo.bcz"))  # deterministic zip
report = inspect_capsule(Path("demo.bcz"))  # never executes content
report = verify_capsule(Path("demo.bcz"), public_key_pem=pub, expected_manifest_hash=api_hash)
root = extract_capsule(Path("demo.bcz"), Path("out"))  # verify, then jailed extraction
signed = sign_manifest(manifest, private_pem, key_id)
ok = verify_signature(signed, public_pem)
```

Portability (FP-28): `PortabilityDocument` (`bugclone.portability.v1`) with `AdapterRef`, `ImageRef`,
`SourcePin`, `ServiceNode`, `DependencyGraph`, `FixtureSet`, `FileDigest`, `EventScript` and
`DevicePrerequisite`; helpers `support_profile_id(adapter, version, engine, profile)`,
`image_ref(service)`, `dependency_graph(app, lockfiles)`, `lockfile_digests(app_dir, app)`,
`resolve_files(doc, contents)` and `read_portability(capsule_dir)`. Set
`CapsuleInputs.portability` and `build_capsule` writes `app/portability.json` (hashed in the
manifest like every other file).

`CapsuleInputs` carries **pre-rendered** content: the replay launch template (policy-compiled
`LaunchManifest`, mapping or YAML text), `AppSpec`, source lock, `schema.sql`, synthetic fixture,
optional dataset spec, `OracleSpec`, rendered `test_api.py` / `test_ui.spec.ts`
(`bugclone_oracle.render_*`), negative-control fixture/files, normalized reference signature,
replay `OracleResult`s, sanitized screenshots, reproduction report and privacy report
(`bugclone_privacy.leak_gate` output). The library depends only on `bugclone_domain`, so it has no
dependency on the oracle or privacy packages.

## Layout (§11.1)

```
manifest.json  README.md  checksums.sha256
app/resolved-appspec.yaml  app/launch-template.yaml  app/source.lock.json  [app/source.tar.gz]
fixtures/schema.sql  fixtures/synthetic-data.sql  [fixtures/dataset-spec.json]
tests/oracle.yaml  [tests/test_api.py]  [tests/test_ui.spec.ts]  [tests/negative-control/*]
[evidence/normalized-reference.json]  [evidence/replay-results.json]  [evidence/sanitized-screenshots/*]
[evidence/experiments/<id>.json]  [evidence/experiments/<id>.fault-events.json]
reports/reproduction-report.json  reports/privacy-report.json  reports/limitations.md
[app/portability.json]
```

`manifest.json` lists every payload file (path, sha256, bytes, role, `executable`).
`checksums.sha256` (`sha256sum` format) lists every file including `manifest.json`. Files the safe
runner executes or loads into the sandbox (`tests/*`, `fixtures/*`, `app/launch-template.yaml`) are
flagged `executable: true`; nothing else may carry that flag.

## What inspection / verification checks

Schema version; manifest validity; every file hash and size against the manifest and
`checksums.sha256`; unlisted, missing and duplicate (case-insensitive) files; required layout files;
oracle (`tests/oracle.yaml` parsed alias-free, `OracleSpec.spec_hash()` equals `oracle_sha256`);
source lock vs manifest source; variant consistency (SOURCE_REFERENCE carries no source and needs a
commit/snapshot; SOURCE_INCLUDED carries `app/source.tar.gz`); dangerous launch settings
(privileged, host namespaces, host/socket mounts, `cap_add`, devices, unconfined security options);
privacy gate; verdict claims (VERIFIED needs ≥3/3 matched replays and a passing negative control);
runtime profile requirements and digest pinning; tool version; non-source payload cap (NFR-10,
250 MiB). Archive reading rejects traversal/absolute/drive/backslash/reserved names, symlinks and
special entries, encrypted entries, unsupported compression, too many entries (10 000), oversized
entries/archives (1 GiB expanded) and suspicious compression ratios; decompressed bytes are counted,
headers are not trusted. Issue messages carry codes and locations only, never file contents.

With `app/portability.json`, inspection also checks the document (`PORTABILITY_INVALID`), that every
file it names is in the capsule (`PORTABILITY_MISSING_FILE`) with the recorded digest
(`PORTABILITY_DIGEST_MISMATCH`), and that its support profiles agree with the manifest runtime
(`PORTABILITY_MISMATCH`); its requirements (adapters, images, host components, devices) are listed.
A `manifest.portability` that differs from the document is `PORTABILITY_MISMATCH`, and one without the
document is `PORTABILITY_MISSING_FILE`. Packaged experiments are listed as requirements
(`kind:strict_verdict`).

## Decisions

* `.bcz` entries live at the archive root (no top-level folder). Entries are sorted, timestamps are
  1980-01-01, permissions 0644, creator system Unix, no directory entries, no comment/extra fields.
  The default compression is deflate (zlib default level); with the same zlib implementation the
  archive hash is reproducible. `write_bcz(..., compression="store")` gives byte-identical archives
  across zlib implementations. Integrity never depends on the archive bytes: it is anchored on the
  manifest hash and per-file hashes.
* The signature is Ed25519 over the UTF-8 bytes of `manifest.manifest_hash()` (`sha256:<hex>` over
  canonical JSON without `signature`), base64-encoded. Signing does not change the manifest hash.
* `manifest.oracle_sha256` is `OracleSpec.spec_hash()` (canonical `sha256:<hex>`), not the YAML file
  hash (that one is in `files`), so a replay can compare it with the approved oracle.
* `build_capsule` refuses: privacy gate BLOCKED or NOT_RUN (`PolicyDeniedError`), dangerous launch
  templates (`PolicyDeniedError`), inconsistent variant/source/claims, unsafe names and payloads
  above `max_payload_bytes` (`ValidationFailedError`), a non-empty output directory (`ConflictError`).
* `inspect_capsule` never raises for integrity problems; it returns `valid=false` with issues.
  `extract_capsule` raises `IntegrityError` (details: issue codes) and leaves nothing behind.
* YAML in capsules is parsed with a SafeLoader that rejects anchors/aliases (alias-expansion bombs).
* `README.md` and `reports/limitations.md` are generated deterministically; the source-revision
  requirement, runner profile, negative-control state, privacy gate and the "no formal anonymity"
  caveat are always stated.

* **Portability in the manifest and as a file.** The resolved `bugclone.portability.v1` document is
  written to `app/portability.json` (role `other`, listed and hashed) and embedded field for field as
  `manifest.portability` (0.11), so a replay can check prerequisites from the manifest alone.
  `manifest.runtime.support_profile_ids` is filled from the document; a contradiction is a
  `ValidationFailedError`. Manifests without these inputs keep their 0.10 shape and hash (the new
  fields are omitted while unset).
* **Negative-control oracle path.** When `tests/negative-control/oracle.json` is packaged (a sequence
  negative control), `manifest.negative_control_oracle_path` names it; the manifest validator requires
  it to be listed in `files`.
* **Experiments.** `CapsuleInputs.experiments` (`PackagedExperiment`: summary, `ExperimentResult` JSON,
  optional fault-event log) are written to `evidence/experiments/<id>.json` and
  `<id>.fault-events.json` (role `evidence`, never executable); the builder sets `result_path` /
  `fault_events_path` in `manifest.experiments` (paths given by the caller are ignored). Experiment ids
  must be safe leaf names. The README lists each experiment with its strict verdict; the capsule
  verdict is decided separately.
* **Support-profile ids** are derived (`adapter@version/engine|none/profile`), because no support-profile
  registry exists. `requires_model_provider` is the literal `false`: a capsule never needs a model to
  replay (FT-24).
* **Lockfile digests are LF-normalized** (`\r\n` -> `\n` before hashing), so a CRLF checkout of the same
  commit matches the packaged digest.

## Contract gaps

* `CapsuleInputs`, `CapsuleInspection`, `CapsuleIssue`, `CapsuleFileStatus`, `CapsuleLimits`,
  `CapsuleSigningKey` are local models (not in `bugclone_domain`).
* `CapsuleFile.role` has no value for `checksums.sha256`; inspection reports it with role `checksums`
  in `CapsuleFileStatus` only (it is never listed in the manifest).
* `PackagedExperiment` is a local model; `ExperimentSummary` (domain) is what the manifest carries.

## Limitations

* Symlink rejection of directory capsules is covered by a test that is skipped on hosts where the
  test user cannot create symlinks (Windows without Developer Mode).
* Inspection is static: it proves integrity and consistency, not that the replay will reproduce;
  only the BugClone replay safe runner may execute capsule content.

## Tests

`uv run pytest packages/capsule -q` (requirement markers: FR-36, FR-38, T-16, T-17, T-24, T-29, T-32,
TH-06, TH-12, TH-17, NFR-10, …).
