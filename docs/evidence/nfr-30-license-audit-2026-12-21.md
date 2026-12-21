# Evidence: licence audit, SPDX headers and NOTICE (NFR-30), re-run 2026-12-21

> **Automated agent record, not acceptance.** This document records what an automated agent ran and
> observed on 2026-12-21. It is not a maintainer approval, it does not mark NFR-30 as verified, and
> it decides nothing about licences: the LGPL/MPL section ends with a **recommendation** only. The
> decision belongs to the maintainer (ADR 0014: licence changes are D2). The previous report,
> [evidence-license-audit.md](evidence-license-audit.md), is left unchanged.

| Field | Value |
|---|---|
| Requirement | NFR-30 (Apache-2.0, SPDX tags, third-party NOTICE, dependency/licence audit) |
| Policy | [ADR 0014](../adr/0014-apache-2-licensing.md) |
| Executed by | automated agent; not a maintainer review |
| Tree | branch `chore/nfr-30-spdx-notice` on top of `main` `1c194f3`; lockfiles identical to `main` |
| Host | Windows 11 Pro 10.0.26300, Python 3.12.9, uv 0.11.32, git 2.55.0.windows.3, Cargo registry cache in `~/.cargo`; no `node_modules` on this host |
| Command | `uv run python scripts/spec/license_audit.py --registry-metadata --json <out>.json --markdown <out>.md --notices <out>.md` |
| Run at | `2026-12-21T10:17:47+00:00` (`generated_at` of the inventory); wall time 4 min 6 s |
| Exit status | `0` (no runtime strong-copyleft, unknown or unresolved licence; first-party policy holds, including the new SPDX header check) |
| Raw inventory | [data/license-inventory-2026-12-21.json](data/license-inventory-2026-12-21.json) (sha256 `b2db18740b3898ea3079e44b12f5e07c1f37317aab00fed87a5dd151e67c5c98`) |

The Python interpreter on this host was the repository `.venv` with `PYTHONPATH` pointing at the
branch's package sources (Windows Application Control blocks a fresh virtual environment in the
worktree); the script itself only reads lockfiles, package metadata and `git ls-files`.

## What changed on the branch

1. **SPDX headers.** `SPDX-License-Identifier: Apache-2.0` was inserted as the first line (after a
   shebang and a Python encoding line, when present) of every tracked first-party code file that did
   not have it: 1 081 files in one commit, plus the two licence-audit files in the commit that adds
   the check. The insertion was done by a throw-away script driven by the same rule as the check; no
   other bytes changed (1 081 insertions, 0 deletions).
2. **Check.** `scripts/spec/license_audit.py` now reports every first-party code file without the
   header as a blocking `spdx-missing` finding and records `required`, `generated_exempt` and
   `missing` in `first_party.spdx_headers`. `tests/contract/test_license_audit.py` gains a synthetic
   test of the rule and a test that runs it on the real repository, so `just test-contract` fails
   when a new file lacks the header.
3. **NOTICE.** The root `NOTICE` already exists (copyright holder "BugClone contributors", pointer to
   `THIRD-PARTY-NOTICES.md`, attribution lines for certifi, psycopg and libvips); its content still
   matches this audit, so it was not changed.

### Header scope

| Set | Files |
|---|---:|
| Tracked files with a code suffix (`.py .rs .ts .tsx .js .mjs .cjs .sh .ps1`) | 1 118 |
| exempt: `examples/` (demo targets; oracles, cases and benchmark patches refer to planted defects by file and line) | 29 |
| exempt: test fixtures (`tests/fixtures/`, `testdata/`, `tests/data/`, `golden/`) | 3 |
| exempt: files that declare themselves `GENERATED` (`apps/web/src/lib/api/types.gen.ts`, `packages/sdk-typescript/src/generated/api-types.ts`, `packages/sdk-python/src/bugclone_sdk/sync.py`) | 3 |
| **required** | **1 083** |
| required and carrying `SPDX-License-Identifier: Apache-2.0` | **1 083 (100 %)** |
| any tracked source (also `.css`, `.sql`) naming another licence | 0 of 1 137 |

Before the edit the sha256 of every candidate file was searched in the whole tree: none is pinned
anywhere (requirements evidence, benchmark locks, capsule manifests, goldens).

## Dependency inventory

| Ecosystem | Lockfile | Packages | Runtime scope | permissive | weak-copyleft | strong-copyleft | unknown | unresolved |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| Python | `uv.lock` | 107 | 91 | 102 (88 runtime) | 5 (3 runtime) | 0 | 0 | 0 |
| JavaScript | `pnpm-lock.yaml` | 735 | 108 | 703 (94 runtime) | 32 (14 runtime) | 0 | 0 | 0 |
| Rust | `packages/engine-rs/Cargo.lock` | 63 | 50 | 63 (50 runtime) | 0 | 0 | 0 | 0 |

Metadata source: Python — installed distribution metadata 92, uv cache wheel metadata 12, PyPI JSON
API 3; JavaScript — npm registry API 735 (read-only GETs by package name and version, because this
host has no `node_modules`); Rust — Cargo registry `Cargo.toml` 63. First-party manifests: 34, all
`Apache-2.0`; `LICENSE` is the Apache-2.0 text; `NOTICE` exists.

Findings (37, none blocking without `--strict`):

| Kind | Scope | Packages |
|---|---|---|
| `weak-copyleft-review` | runtime | `psycopg` 3.3.10, `psycopg-binary` 3.3.10 (LGPL-3.0-only); `@img/sharp-libvips-*` 1.3.5 (10 platform packages, LGPL-3.0-or-later); `@img/sharp-win32-*` 0.35.6 (3, `Apache-2.0 AND LGPL-3.0-or-later`); `@img/sharp-wasm32` 0.35.6 (`Apache-2.0 AND LGPL-3.0-or-later AND MIT`) — 16 |
| `weak-copyleft-allowed` | runtime | `certifi` 2026.11.20 (MPL-2.0) — 1 |
| `weak-copyleft-allowed` | dev | MPL-2.0 tooling: `hypothesis`, `pathspec`, `axe-core`, `@axe-core/playwright`, `addons-linter`, `addons-moz-compare`, `addons-scanner-utils`, `eslint-plugin-no-unsanitized`, `lightningcss` (+ 11 platform binaries) — 20 |

No GPL, AGPL, SSPL or unknown licence appears in the locked graph. Compared with 2026-11-30: three
more npm packages (735 vs 732), two more runtime npm packages (108 vs 106), and `@axe-core/playwright`
(dev, MPL-2.0) is new; the runtime LGPL/MPL set is the same packages at the same versions.

## LGPL and MPL components: use and obligations

The facts below come from the repository; the obligations are the agent's reading of the licence
texts, not legal advice.

### psycopg / psycopg-binary 3.3.10 (LGPL-3.0-only)

* **Use.** Only the `sandbox` extra of `workers/runner-launcher` (`psycopg[binary]>=3.2,<4`). It is
  installed only in the Linux runner image (`infrastructure/runner-images/runner/Dockerfile`, `pip
  install ...bugclone_runner-*.whl[sandbox]`) and imported lazily by
  `bugclone_runner/sandbox_exec/sql.py`. The demo target `examples/demo-data-only` also installs it
  in its own image. API, worker and MCP images do not install the extra.
* **Linking.** Unmodified wheels from PyPI, used through `import psycopg`: a separate, replaceable
  library in the sense of LGPL-3.0 §4(d)(1). No psycopg code is copied into or modified by BugClone.
* **Obligations when a built image is conveyed** (the repository ships Dockerfiles and
  `release.yml` never publishes images, so today only whoever distributes a built image is bound):
  keep the LGPL-3.0 and GPL-3.0 texts that ship inside the wheel, give a prominent notice that the
  image contains psycopg under LGPL-3.0 (already in `NOTICE` and `THIRD-PARTY-NOTICES.md`), make the
  library's Corresponding Source available (upstream sdist / repository at the same version) and do
  not prevent the user from replacing the library (they can `pip install` another build).
  `psycopg-binary` also bundles native libraries (libpq and its dependencies) whose licences this
  audit did not inspect.
* No obligation reaches the Apache-2.0 code of BugClone itself.

### libvips via @img/sharp-* (LGPL-3.0-or-later)

* **Use.** Optional dependency `sharp` of `next` 16.5.3 in `apps/web`; the prebuilt platform packages
  `@img/sharp-libvips-*` contain the unmodified libvips shared library, loaded dynamically by the
  `sharp` native addon. The repository code does not import `next/image` and `next.config.ts` has
  no `images` configuration; whether `sharp` ends up in the standalone output of the web image
  depends on Next.js output tracing and was not measured here.
* **Obligations when a built web image is conveyed:** the same LGPL-3.0 set as above (licence
  texts, notice, Corresponding Source of libvips at the shipped version, replaceability of the
  shared library).

### certifi 2026.11.20 (MPL-2.0)

* **Use.** Runtime dependency of `httpx` and `httpcore` (CA bundle); used unmodified. ADR 0014
  allows MPL-2.0 for unmodified use.
* **Obligations:** MPL-2.0 is file-level copyleft; distributing the unmodified package only requires
  keeping its licence notice and telling recipients where its source is (already in `NOTICE`).
  Modifying certifi's files would require publishing those files under MPL-2.0.

### Recommendation for the maintainer (not a decision)

1. **certifi:** no action beyond the existing `NOTICE` line; it is inside ADR 0014 as written.
2. **psycopg:** accept LGPL-3.0 for unmodified, dynamically imported use in the runner image by a D2
   amendment to ADR 0014 ("LGPL-2.1/3.0 allowed for unmodified, dynamically loaded libraries in
   images; licence texts and source pointers in NOTICE"). Replacing it (for example with `asyncpg`,
   Apache-2.0) is possible but changes the runner's SQL backend and needs its own change.
3. **sharp / libvips:** first check whether the standalone web image contains `sharp` at all. If it
   does and image optimisation is not used, exclude it from the production image (Next.js
   `images.unoptimized` plus output-tracing excludes) so that the shipped image carries no LGPL
   code; otherwise cover it by the same ADR 0014 amendment as psycopg.
4. Record the decision in ADR 0014 and then mark the review findings as accepted; until then
   `license_audit.py --strict` keeps failing on these 16 runtime packages by design.

## Checks run on the branch

| Command | Result |
|---|---|
| `uv run python -m pytest -q tests/contract/test_license_audit.py` | 10 passed (the two new tests failed before the implementation and before the headers) |
| `uv run python -m pytest -q tests/contract` | 332 passed |
| `uv run python -m pytest -q -m "not integration and not docker and not e2e and not slow"` (whole workspace) | 3 095 passed, 17 skipped, 167 deselected |
| `uv run ruff check .` / `uv run ruff format --check .` | clean / 1 066 files formatted |
| `uv run python -m bugclone_domain.schemas --out schemas --check` | exit 0 |
| `uv run python packages/sdk-python/tools/generate_sync.py --check` | exit 0 |
| `uv run python scripts/spec/check_contract_drift.py` | OK |
| `uv run python scripts/spec/validate.py` | OK (warning: Master revision not approved yet) |
| `uv run python scripts/spec/check_traceability.py` | OK |
| `rustfmt --check --edition 2021` on all tracked `packages/engine-rs` sources | exit 0 (`cargo fmt` itself is blocked by Application Control on this host) |
| TypeScript lint, typecheck and tests, Rust build and tests | not run on this host (no pnpm, `cargo` subcommands blocked); left to CI |

## Limitations

* Licences are the ones declared in package metadata; licence texts and code vendored inside
  packages were not compared or inspected (for example the native libraries inside
  `psycopg-binary` and `sharp`).
* "Runtime" is reachability from non-dev dependencies of first-party packages, including optional
  extras and optional platform packages; it over-approximates what a given image ships.
* All 735 npm licences came from the public npm registry API, not from installed manifests.
