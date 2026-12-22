# Bug Capsule format

A Bug Capsule is the portable result of a reproduction: everything an authorized engineer needs to
replay the failure in a clean sandbox, without BugClone's control plane, without a model provider
and without the original data. The normative definition is Master §11; the manifest schema is
`schemas/capsule.v1.json` (`bugclone_domain.models.capsule.CapsuleManifest`).

## Container

* File extension `.bcz`: a ZIP archive with the directory layout below. Exporting as a plain
  directory is also supported.
* Archives are written deterministically (sorted entries, fixed timestamps and permissions), so the
  same content yields the same SHA-256. Capsules are content-addressed by that digest.
* Entries are regular files only — no symbolic links, hard links, device files, absolute paths or
  `..` components. Size and expansion ratio are limited before anything is decompressed.

## Variants

| Variant | Contains | Replay needs |
|---|---|---|
| `SOURCE_INCLUDED` | Source code that may be distributed, pinned dependencies and image references, optionally an offline cache | Only the capsule (self-contained when the dependencies are included or already available) |
| `SOURCE_REFERENCE` | A source lock (exact commit or snapshot hash), no source code | Authorized access to the exact revision or an approved local image or cache |

Private source code is never included unless an Owner approved `EXPORT_PRIVATE_CODE`. The
manifest states before replay whether an authorized checkout is required.

Signed examples of both variants, with replay instructions, are published in
[examples/sample-capsules](../examples/sample-capsules/README.md).

## Layout

```text
bugclone_case_demo/
├── manifest.json
├── README.md
├── app/
│   ├── resolved-appspec.yaml
│   ├── launch-template.yaml
│   └── source.lock.json
├── fixtures/
│   ├── schema.sql
│   ├── synthetic-data.sql
│   └── dataset-spec.json
├── tests/
│   ├── oracle.yaml
│   ├── test_api.py
│   ├── test_ui.spec.ts
│   └── negative-control/
├── evidence/
│   ├── normalized-reference.json
│   ├── replay-results.json
│   └── sanitized-screenshots/
├── reports/
│   ├── reproduction-report.json
│   ├── privacy-report.json
│   └── limitations.md
└── checksums.sha256
```

* `README.md` explains the expected result, the replay command, prerequisites, known limitations,
  licence restrictions and cleanup.
* `checksums.sha256` lists every file except itself in `sha256sum` format.
* Which tests exist depends on the case (API, UI, data-only); the manifest lists them.

## Manifest

```json
{
  "schema_version": "bugclone.capsule.v1",
  "capsule_id": "cap_01J9Z6Q4K2",
  "case_id": "case_01J9Z5P7XH",
  "run_id": "run_01J9Z5T0AB",
  "created_at": "2026-12-19T10:20:00Z",
  "tool_version": "0.9.0",
  "capsule_variant": "SOURCE_REFERENCE",
  "verdict": "VERIFIED_REPRODUCTION",
  "source": {
    "kind": "git_revision",
    "commit": "<git-sha>",
    "source_included": false,
    "requires_authorized_checkout": true
  },
  "runtime": {"profile": "local_trusted", "images": ["<image@digest>"]},
  "oracle_version": "v1",
  "oracle_sha256": "<sha256>",
  "data_mode": "synthetic_only",
  "seed": 42,
  "verification": {"matched_replays": 3, "total_replays": 3, "negative_control": "PASS"},
  "privacy": {"gate": "PASSED", "scope": "listed-export-files"},
  "files": [
    {"path": "fixtures/synthetic-data.sql", "sha256": "<sha256>", "bytes": 1024, "executable": false, "role": "fixture"}
  ],
  "entrypoints": {"replay": "tests/test_api.py"},
  "limitations": ["Requires the authorized source revision"],
  "signature": {"algorithm": "ed25519", "key_id": "team-key-2026", "value": "<base64>"}
}
```

Values above illustrate the structure; they are not real evidence.

| Field | Meaning |
|---|---|
| `schema_version` | Always `bugclone.capsule.v1` for this format. Unknown versions are rejected. |
| `capsule_variant` | `SOURCE_INCLUDED` or `SOURCE_REFERENCE`. |
| `verdict` | The run verdict at export time (see [Concepts](concepts.md#verdicts)). Only `VERIFIED_REPRODUCTION` capsules claim a proven failure; others are labelled diagnostic packages. |
| `source` | Source kind, commit or snapshot hash, whether source is included and whether an authorized checkout is required. Repository URLs are redacted. |
| `runtime` | Runtime profile, pinned images, adapter and runner image. |
| `oracle_version`, `oracle_sha256` | Identity of the approved oracle the verdict depends on. |
| `data_mode`, `seed`, `fixture_hash` | How the dataset was produced and how to regenerate it deterministically. |
| `verification` | Matched replays out of total and the negative-control outcome. |
| `privacy` | Privacy gate result (`PASSED`, `NEEDS_REVIEW`, `BLOCKED`, `NOT_RUN`), its scope and the number of findings. |
| `files` | Every file with path, SHA-256, size, whether it is executable, and its role. |
| `entrypoints` | Named entry points used by the replay runner. |
| `limitations` | Human-readable caveats that travel with the capsule. |
| `signature` | Optional Ed25519 signature. |

### Hashes and signatures

File hashes are mandatory; the signature is optional. The manifest digest is computed over the
canonical JSON of the manifest **without** the `signature` field, and the signature signs that
digest. A signature proves who exported the capsule — not that its claims are true. Verification
therefore always recomputes the file hashes and replays the oracle in fresh sandboxes.

## Inspect, replay and verify a fix

```sh
bugclone capsule inspect ./bugclone-demo.bcz
bugclone replay ./bugclone-demo.bcz
bugclone verify-fix ./bugclone-demo.bcz --source <approved-source-id>
```

`inspect` checks the schema version, checksums, sizes, path safety, unsupported features, runtime
profile restrictions, the source lock and the signature, and prints a JSON summary **without
executing anything**.

`replay` runs only after your confirmation and only in BugClone's sandbox runner. It needs no model
provider and no reference data. On another supported host with access to the exact source and
images it either reproduces the same failure signature or explains why the environment is
incompatible (exit codes in the [CLI reference](cli.md#exit-codes)).

A local replay of a `SOURCE_REFERENCE` capsule given a source directory (`--source DIR`) first checks
that the directory is the revision the capsule was built from, **before any command runs**:

* a git working tree (DIR is the top level of a repository) must have `HEAD` at the commit in the
  manifest and every tracked file must still hold that commit's content (untracked files are not
  compared); git is only asked for `rev-parse` and `ls-tree`, which run no hooks or filters;
* a plain directory (for example a `git archive` of the commit) must match the `content_sha256` of
  `app/source.lock.json`: SHA-256 over the relative path and content hash of every regular file of
  the source snapshot, CRLF read as LF, without symbolic links, `.git/`, `.bugclone/`,
  `__pycache__/` and the secret-like paths that snapshots leave out.

A mismatch is refused with `error_code: SOURCE_MISMATCH`, status `POLICY_DENIED` and exit code 14;
no sandbox is started. A capsule exported before `content_sha256` existed, or one without a commit,
cannot be checked against a plain directory: the replay then reports `source_verified: false` and
the limitation that only the lockfiles were compared.

## Safety rules for capsule consumers

* Treat every capsule as **untrusted**: generated tests and SQL can be hostile even when the
  capsule is signed.
* Never run `docker compose up` or the tests from an unpacked capsule by hand; use
  `bugclone replay`, which applies the sandbox policy.
* A verified capsule built from closed-source code is not permission to publish that code. Public
  publication of capsules from private projects is disabled by default.
