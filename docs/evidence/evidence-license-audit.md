# Evidence: dependency licence audit (NFR-30)

**Report committed** 2026-11-30

> **Automated agent inspection, pending maintainer acceptance.** This document records what an
> automated agent ran and observed. It is not a maintainer approval and does not mark NFR-30 as
> verified; `scripts/spec/check_traceability.py --release` keeps the requirement pending until a
> maintainer accepts passing evidence (see [README](README.md)).

| Field | Value |
|---|---|
| Requirement | NFR-30 (licence/compliance: Apache-2.0, SPDX tags, third-party NOTICE, dependency/licence audit) |
| Policy | [ADR 0014](../adr/0014-apache-2-licensing.md) |
| Run at | 00:23:47Z (`generated_at` of the inventory) |
| Executed by | automated agent (wave-3 evidence task); not a maintainer review |
| Tree | branch `wave3/evidence`, commit `debcd0d` (lockfiles identical to `main` `071ddf8`) |
| Host | Windows 11 Pro 10.0.26300 (Intel Core Ultra 7 265KF, 20 logical CPUs, 64 GiB), Python 3.12.9, uv workspace `.venv`, pnpm 10.34.10, Cargo registry cache |
| Reproduction command | `uv run python scripts/spec/license_audit.py --registry-metadata --json docs/evidence/data/license-inventory-2026-11-30.json --notices docs/evidence/third-party-licenses.md` |
| Exit status | `0` (no runtime strong-copyleft, unknown or unresolved licence; first-party policy holds) |
| Raw inventory | [data/license-inventory-2026-11-30.json](data/license-inventory-2026-11-30.json) (every package, its declared licence, SPDX expression, category, scope and metadata source) |
| Notice table | [third-party-licenses.md](third-party-licenses.md) (runtime dependencies) |

Preparation on this host: `pnpm install --frozen-lockfile --ignore-scripts --offline` (store only,
no lifecycle scripts) so that `node_modules/.pnpm` holds the package manifests, and
`cargo fetch --locked --manifest-path packages/engine-rs/Cargo.toml` for three crates missing from
the local registry cache. Neither command changed a lockfile.

## Result

| Ecosystem | Lockfile | Packages | Runtime scope | permissive | weak-copyleft | strong-copyleft | unknown | unresolved |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| Python | `uv.lock` | 107 | 91 | 102 (88 runtime) | 5 (3 runtime) | 0 | 0 | 0 |
| JavaScript | `pnpm-lock.yaml` | 732 | 106 | 701 (92 runtime) | 31 (14 runtime) | 0 | 0 | 0 |
| Rust | `packages/engine-rs/Cargo.lock` | 63 | 50 | 63 (50 runtime) | 0 | 0 | 0 | 0 |

Metadata source of each licence: Python — installed distribution metadata 92, uv cache wheel
metadata 6, PyPI JSON API 9 (platform-specific wheels not installed on Windows: `uvloop`,
`jeepney`, `secretstorage`, `keyring` and its `jaraco-*`/`more-itertools` dependencies,
`pywin32-ctypes`); JavaScript — `node_modules` manifests 587, npm registry API 145 (optional
platform binaries of `esbuild`, `sharp`, `lightningcss`, `@next/*`, `@emnapi/*` for other
operating systems); Rust — Cargo registry `Cargo.toml` 63.

## Findings and handling

| Finding | Packages | Scope | Handling |
|---|---|---|---|
| MPL-2.0 (weak copyleft, file-level) | `certifi` 2026.11.20 | runtime | Allowed for unmodified use by ADR 0014; certifi is used unmodified. Attribution belongs in the NOTICE proposal. |
| MPL-2.0 | `hypothesis`, `pathspec`, `addons-linter`, `addons-moz-compare`, `addons-scanner-utils`, `axe-core`, `eslint-plugin-no-unsanitized`, `lightningcss` (+ 11 platform binaries) | dev | Development and test tooling only; not shipped. No action. |
| LGPL-3.0-only | `psycopg` 3.3.10, `psycopg-binary` 3.3.10 | runtime (the `sandbox` extra of `workers/runner-launcher`, installed only inside the Linux runner image) | **Needs a maintainer licence review**: ADR 0014 names MPL-2.0 as the only allowed weak-copyleft licence. LGPL-3.0 permits dynamic use of the unmodified library from Apache-2.0 code; the runner image redistributes the unmodified wheel, so the LGPL text and a source offer must accompany the image. Proposed: record the decision in ADR 0014 (D2 licence decision) and add psycopg to the NOTICE. |
| LGPL-3.0-or-later (libvips) | `@img/sharp-libvips-*` 1.3.5 (10 platform packages), `@img/sharp-*` 0.35.6 (`Apache-2.0 AND LGPL-3.0-or-later`) | runtime (optional dependency `sharp` of `next` 16.5.3 in `apps/web`) | **Needs a maintainer licence review**. `sharp` loads the prebuilt, unmodified libvips shared library dynamically; the web image redistributes it. Same proposal as for psycopg; alternatively configure Next.js image optimisation off and exclude `sharp` from the production image. |
| Per-file SPDX headers | 0 of 974 tracked source files carry `SPDX-License-Identifier` | first party | ADR 0014 makes per-file headers optional ("may carry"); no file names a foreign licence. All 34 first-party manifests (root and member `pyproject.toml`, `package.json`, engine crates) declare `Apache-2.0`; `LICENSE` is the Apache-2.0 text; `NOTICE` exists. |
| NOTICE content | `NOTICE` lists only the project itself | first party | ADR 0014 requires the NOTICE to list required attributions of bundled third-party components. Proposed content: a pointer to a generated third-party licence table (see below). Root files are owned by the integrator, so this is a proposal, not an edit. |

No GPL, AGPL, SSPL or unknown licence appears anywhere in the locked dependency graph, runtime or dev.

## Proposed NOTICE change (for the integrator)

Append to `NOTICE`:

```
This product bundles third-party components under their own licences. The list of shipped
(runtime) dependencies with their SPDX licence expressions is generated from the lockfiles by
`uv run python scripts/spec/license_audit.py --registry-metadata --notices THIRD-PARTY-NOTICES.md`
and published as THIRD-PARTY-NOTICES.md. Notable notices:

* certifi (MPL-2.0), used unmodified; source: https://github.com/certifi/python-certifi
* psycopg / psycopg-binary (LGPL-3.0-only), runner image only, used unmodified as a dynamically
  loaded library; source: https://github.com/psycopg/psycopg
* libvips via @img/sharp-libvips-* (LGPL-3.0-or-later), web image only, used unmodified as a
  dynamically loaded library; source: https://github.com/libvips/libvips
```

and add `THIRD-PARTY-NOTICES.md` at the repository root with the content of
[third-party-licenses.md](third-party-licenses.md), regenerated at release time.

## Limitations

* Licences are the ones **declared** in package metadata; licence texts inside the packages were
  not compared with the declaration, and vendored code inside packages was not inspected.
* "Runtime" is reachability from non-dev dependencies of first-party packages (including optional
  extras and optional platform packages); it over-approximates what a particular image ships.
* The 145 npm and 9 PyPI registry lookups read the public registry JSON APIs (read-only GETs of
  package name and version).
