# Automated agent review: NFR-30 licensing re-checked after the confirmed LGPL decision (2026-12-25)

**Report committed** 2026-12-25

> **Automated agent review, pending maintainer acceptance.** Nothing here accepts NFR-30. An
> automated agent re-ran the licence audit and the SPDX/NOTICE checks on `main` and compared them with
> NFR-30 and with decision DEC-024, which the maintainer confirmed on 2026-12-24. Result: **pass**.

| Field | Value |
|---|---|
| Requirement | NFR-30 (internal specification §13.3): Apache-2.0 licence, SPDX tags, third-party `NOTICE` and a dependency/licence audit; no redistribution of private code or data, or of source not licensed for it; dataset licence separate; all demo fixtures synthetic and authored by the project |
| Earlier records | [evidence-license-audit.md](evidence-license-audit.md) (2026-12-02, partial), [nfr-30-license-audit-2026-12-21.md](nfr-30-license-audit-2026-12-21.md), [nfr-30-license-audit-2026-12-24.md](nfr-30-license-audit-2026-12-24.md) (partial: `psycopg` LGPL waited for DEC-024) |
| Decision | DEC-024 (D2): amendment to [ADR 0014](../adr/0014-apache-2-licensing.md). LGPL-2.1/LGPL-3.0 libraries are allowed in shipped images when unmodified, separately installed and dynamically loaded, with licence texts kept and a source pointer in `NOTICE`/`THIRD-PARTY-NOTICES.md`. Confirmed by the maintainer on 2026-12-24 (`specs/decision-confirmations.json`, PR #77) |
| Tree | `main` at `af1d2d63` for the audit (PR #77, merged afterwards as `9ffb2926`, changes only `specs/`); this change updates `NOTICE`, `THIRD-PARTY-NOTICES.md` and ADR 0014 (below) |
| Executed by | automated agent; not a maintainer review |
| Host | Windows 11 Pro 10.0.26300, Python 3.12 from the repository `.venv` |
| Raw inventory | [data/evidence-review-2026-12-25/license-inventory-2026-12-25.json](data/evidence-review-2026-12-25/license-inventory-2026-12-25.json) |

## Commands

| # | Command | Result |
|---|---|---|
| 1 | `python scripts/spec/license_audit.py --registry-metadata --json … --markdown … --notices …` (2026-12-24T23:48Z UTC, 2026-12-25 local time) | exit 0; 0 unresolved licences, 0 errors, 0 warnings; 37 findings (below) |
| 2 | Trivy package inventory of the `main` images in `image-scan` run [51650967366](https://github.com/ElmarNazarov/BugClone/actions/runs/51650967366) (`main` `af1d2d63`) | `bugclone/web`: 95 packages, no `sharp`, `@img/sharp-*` or libvips package; `bugclone/runner`: `psycopg` and `psycopg-binary` 3.3.10 (LGPL-3.0-only) in `/opt/venv/lib/python3.12/site-packages` |
| 3 | Inspection of `LICENSE`, `NOTICE`, `THIRD-PARTY-NOTICES.md`, ADR 0014 and `infrastructure/runner-images/runner/Dockerfile` | see below |

## First-party

| Check | Result |
|---|---|
| `LICENSE` | Apache License 2.0 text (`license_file_apache: true`) |
| Package manifests | 34, all `Apache-2.0` |
| SPDX headers | 1 292 files checked, 1 208 require a header, **0 missing**; 1 223 carry `SPDX-License-Identifier: Apache-2.0`, 0 name another licence, 3 generated files exempt |
| `NOTICE` | present; names the Apache-2.0 licence, points to `THIRD-PARTY-NOTICES.md` and lists the notable notices (certifi MPL-2.0, psycopg LGPL-3.0-only with source pointer) |
| Demo data and fixtures | synthetic only: [NFR-29 review](nfr-29-demo-data-review-2026-12-21.md), accepted by the maintainer on 2026-12-24 (0 proprietary mentions, credential-shaped strings are test placeholders) |
| Dataset licence | benchmark datasets carry their own licence files (DEC-014, confirmed) |

## Dependencies (locked graph)

| Ecosystem | Packages | Runtime | Permissive (runtime) | Weak copyleft (runtime) | Strong copyleft | Unknown/unresolved |
|---|---:|---:|---:|---:|---:|---:|
| Python (`uv.lock`) | 106 | 90 | 87 | 3 | 0 | 0 |
| JavaScript (`pnpm-lock.yaml`) | 733 | 108 | 94 | 14 | 0 | 0 |
| Rust (`Cargo.lock`) | 62 | 50 | 50 | 0 | 0 | 0 |

The counts are the same as on 2026-12-24. Findings: 37.

| Finding | Packages | Handling |
|---|---|---|
| `weak-copyleft-allowed`, dev only | 20 (MPL-2.0 tooling: axe-core, lightningcss, addons-linter, hypothesis, pathspec and others) | ADR 0014 allows MPL-2.0 unmodified; not shipped |
| `weak-copyleft-allowed`, runtime | 1: `certifi` (MPL-2.0) | ADR 0014 allows it unmodified; named in `NOTICE` |
| `weak-copyleft-review`, runtime | 2: `psycopg`, `psycopg-binary` 3.3.10 (LGPL-3.0-only) | **allowed by DEC-024**, conditions checked below |
| `weak-copyleft-review`, runtime in the lockfile | 14: `@img/sharp-libvips-*` 1.3.5, `@img/sharp-*` 0.35.6 (LGPL-3.0-or-later) | **not shipped**: optional dependency `sharp` of `next`; the web image build deletes it and fails if a libvips package is left (`tests/contract/test_web_image.py`); the `main` web image inventory (command 2) has none. The audit reads lockfiles, so it still lists them |

## DEC-024 conditions for `psycopg`

| Condition | Evidence |
|---|---|
| unmodified | installed from the PyPI wheels pinned in `infrastructure/runner-images/runner/constraints.txt` (`psycopg==3.3.10`, `psycopg-binary==3.3.10`); no patch step in the Dockerfile |
| separately installed, dynamically loaded | separate distributions in the runner image's virtual environment, imported at run time by the `sandbox` extra of `workers/runner-launcher` only |
| licence text kept | the 3.3.10 wheel carries `psycopg-3.3.10.dist-info/licenses/LICENSE.txt`; the runner Dockerfile removes only apt lists and caches (`rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*`), not `dist-info` |
| source pointer | `NOTICE` and `THIRD-PARTY-NOTICES.md` give https://github.com/psycopg/psycopg |

## Documentation brought in line with DEC-024 (this change)

Before this change `NOTICE` and `THIRD-PARTY-NOTICES.md` still called psycopg and libvips "pending
maintainer licence review" and listed libvips as shipped in the web image, and ADR 0014 did not
mention the amendment. This change:

* adds the DEC-024 amendment to [ADR 0014](../adr/0014-apache-2-licensing.md);
* states in `NOTICE` and `THIRD-PARTY-NOTICES.md` that psycopg is allowed under it, with its source
  pointer, and that libvips is in the lockfile only and not shipped.

`license_audit.py` itself is unchanged and still reports LGPL packages as `weak-copyleft-review`, so
any new LGPL dependency gets reviewed. `--strict` therefore still exits non-zero by design. No
workflow runs the audit with `--strict`; the `dependency-review` workflow checks the licences of
dependency changes in pull requests.

## Result

| NFR-30 part | State |
|---|---|
| Apache-2.0 | met: `LICENSE`, 34/34 manifests |
| SPDX tags | met: 0 of 1 208 required headers missing |
| Third-party `NOTICE` | met: `NOTICE` and `THIRD-PARTY-NOTICES.md` (generated from the lockfiles), now consistent with the shipped images |
| Dependency/licence audit | met: exit 0, 0 unresolved, 0 strong copyleft; every weak-copyleft runtime finding is allowed by ADR 0014 or DEC-024, or not shipped |
| No private code/data; synthetic demo fixtures; separate dataset licence | met: NFR-29 accepted review; DEC-014 |

**NFR-30: pass.** Limits: the audit reads lockfiles, not image contents. That libvips is absent from
the web image comes from the Trivy inventory of run 51650967366 and the build check, not from the
audit. Licences were resolved from installed metadata, the uv cache and the PyPI, npm and crates.io
registries (read-only lookups).
