# Sample Bug Capsules

Two signed capsules produced by BugClone itself from the synthetic demo applications, one of each
variant ([capsule format](../../docs/capsule-format.md#variants)). Use them to try verification and
offline replay without running a reproduction first, and as a compatibility check: CI verifies and
replays them on every change to the capsule or replay code.

| Directory | Demo | Variant | What replay needs |
|---|---|---|---|
| [order-system-source-reference](order-system-source-reference/) | [demo-order-system](../demo-order-system/README.md): an order can be shipped beyond the ordered quantity | `SOURCE_REFERENCE` | the exact source revision `eaf569c1…` of the demo repository |
| [source-included](source-included/) | [demo-source-included](../demo-source-included/) | `SOURCE_INCLUDED` | only the capsule (its dependencies are hash-locked; building the image downloads them) |

Each directory holds:

* `capsule.bcz`: the capsule as exported by the API (deterministic ZIP);
* `capsule-ed25519.pub.pem`: the public key of the throw-away signing key of the CI stack that
  exported it;
* `manifest.json`: a copy of the capsule's manifest, for reading and for the schema check
  (`scripts/spec/check_contract_drift.py`);
* `run.json`: the summary of the producing run (verdict, replays, negative control, commits).

[index.json](index.json) lists the SHA-256 of every capsule file, its manifest hash and the workflow
run that produced it (`capsule-replay`, run 51165826039). All data is synthetic.

## Verify

Verification needs only the repository's Python environment (`uv sync --all-packages`), no Docker:

```sh
cd examples/sample-capsules/order-system-source-reference
uv run bugclone capsule verify capsule.bcz --public-key capsule-ed25519.pub.pem --require-signature \
  --manifest-hash sha256:a79399a6c187479e67e64f638975f0dceef5db22edd1e685e7760ff519c77449 --json
```

The report shows `"valid": true` and `"signature_verified": true`. It carries one warning,
`IMAGE_NOT_DIGEST_PINNED`: the demo database image is pinned by tag (`postgres:17.5-alpine`), not by
digest.

## Replay

Replay needs Docker and the runner images (`just build-images`, see
[Getting started](../../docs/getting-started.md)); it does not need the API, a model provider or the
original data ([offline replay](../../docs/offline-replay.md)).

`SOURCE_INCLUDED`: the source comes from the capsule.

```sh
cd examples/sample-capsules/source-included
uv run bugclone replay capsule.bcz --public-key capsule-ed25519.pub.pem --require-signature \
  --allow-dependency-egress --expect defect --json
```

Expected: exit code 0 (the defect was expected), `result.verdict` `VERIFIED_REPRODUCTION`,
`result.matches_capsule` true, `result.source` `capsule-source-archive` and a passing negative control.
`--allow-dependency-egress` lets the image build download the hash-locked dependencies; the replay
itself runs without network.

`SOURCE_REFERENCE`: without a source the replay is refused before any command
(`result.error_code` `SOURCE_REQUIRED`). Build the demo repository (its two commits are reproducible)
and pass the bugged revision:

```sh
uv run python scripts/demo/setup_demo_repos.py --demo demo-order-system   # prints the repository path
git -C <repository path> archive eaf569c129ff30dc17fa7a8fe054d2a98eea1db1 | tar -x -C /tmp/order-bugged
uv run bugclone replay examples/sample-capsules/order-system-source-reference/capsule.bcz \
  --public-key examples/sample-capsules/order-system-source-reference/capsule-ed25519.pub.pem \
  --require-signature --source /tmp/order-bugged --allow-dependency-egress --expect defect --json
```

Expected: `VERIFIED_REPRODUCTION` with `source_verified` true. Another revision (for example the
fixed one) is refused with exit code 14 and `SOURCE_MISMATCH`.

## Checks

* `tests/contract/test_sample_capsules.py` (no Docker): file hashes, signature, manifest hash,
  manifest copy, variant and verdict.
* `.github/workflows/sample-capsules.yml`: verifies and replays both capsules on a fresh runner,
  including the `SOURCE_REQUIRED` and `SOURCE_MISMATCH` refusals.

## Regenerating

Run the `capsule-replay` workflow, download its `capsules` and `capsules-included` artifacts, copy the
`.bcz` files and public keys here, refresh `manifest.json`, `run.json` and `index.json`, and record
the workflow run. A regenerated capsule has a new signing key, ids and hashes.
