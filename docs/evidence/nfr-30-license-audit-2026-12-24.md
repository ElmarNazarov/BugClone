# Automated agent record: NFR-30 licence audit re-run, web image without LGPL libvips (2026-12-24)

**Report committed** 2026-12-24

> **Automated agent record, not acceptance.** Nothing here accepts NFR-30 or decides a licence question.
> Result: **partial**. Apache-2.0, SPDX headers, `NOTICE` and the dependency audit are in place, and the
> web image no longer ships `sharp`/libvips (LGPL). `psycopg` (LGPL-3.0-only) in the runner image still
> needs the licence decision proposed as DEC-024.

| Field | Value |
|---|---|
| Requirement | NFR-30 (internal specification §13.3): Apache-2.0, SPDX tags, third-party NOTICE and a dependency/licence audit; no redistribution of private code or data; dataset licence separate; all demo fixtures synthetic |
| Earlier records | [evidence-license-audit.md](evidence-license-audit.md) (2026-12-02, partial), [nfr-30-license-audit-2026-12-21.md](nfr-30-license-audit-2026-12-21.md) (2026-12-21: SPDX headers added, LGPL/MPL review open) |
| Policy | [ADR 0014](../adr/0014-apache-2-licensing.md) (confirmed by the maintainer on 2026-12-24) |
| Command | `python scripts/spec/license_audit.py --registry-metadata --json … --markdown … --notices …` on `main` `b2c92213` (pre-rewrite ID `ea871a15`), 2026-12-24T12:12:51Z, exit 0 |
| Image check | `image-scan` runs [51582288513](https://github.com/ElmarNazarov/BugClone/actions/runs/51582288513) (`main`) and [51585484931](https://github.com/ElmarNazarov/BugClone/actions/runs/51585484931) (this branch): Trivy package inventory of `bugclone/web` |
| Executed by | automated agent; not a maintainer review |
| Host | Windows 11 Pro 10.0.26300, Python 3.12 from the repository `.venv` |
| Raw inventory | [data/evidence-refresh-2026-12-24/license-inventory-2026-12-24.json](data/evidence-refresh-2026-12-24/license-inventory-2026-12-24.json) |

## First-party

| Check | Result |
|---|---|
| `LICENSE` | Apache-2.0 text |
| `NOTICE` | present (attributions and pointer to `THIRD-PARTY-NOTICES.md`) |
| Package manifests | 34, all `Apache-2.0` |
| SPDX headers | 1 205 files require one, 0 missing (1 220 files carry `SPDX-License-Identifier: Apache-2.0`, 3 generated files exempt, 0 files name another licence) |
| Demo data | synthetic only ([NFR-29 review](nfr-29-demo-data-review-2026-12-21.md)); benchmark datasets carry their own licence (DEC-014) |

## Dependencies (locked graph)

| Ecosystem | Packages | Runtime | Permissive (runtime) | Weak copyleft (runtime) | Strong copyleft | Unknown/unresolved |
|---|---:|---:|---:|---:|---:|---:|
| Python (`uv.lock`) | 106 | 90 | 87 | 3 | 0 | 0 |
| JavaScript (`pnpm-lock.yaml`) | 733 | 108 | 94 | 14 | 0 | 0 |
| Rust (`Cargo.lock`) | 62 | 50 | 50 | 0 | 0 | 0 |

Findings: 37. Twenty are `weak-copyleft-allowed` for dev-only MPL-2.0 tooling, and one is
`weak-copyleft-allowed` for runtime `certifi` (MPL-2.0, allowed unmodified by ADR 0014). Sixteen are
`weak-copyleft-review` for runtime packages:

* `npm:@img/sharp-libvips-darwin-arm64@1.3.5`
* `npm:@img/sharp-libvips-darwin-x64@1.3.5`
* `npm:@img/sharp-libvips-linux-arm@1.3.5`
* `npm:@img/sharp-libvips-linux-arm64@1.3.5`
* `npm:@img/sharp-libvips-linux-ppc64@1.3.5`
* `npm:@img/sharp-libvips-linux-riscv64@1.3.5`
* `npm:@img/sharp-libvips-linux-s390x@1.3.5`
* `npm:@img/sharp-libvips-linux-x64@1.3.5`
* `npm:@img/sharp-libvips-linuxmusl-arm64@1.3.5`
* `npm:@img/sharp-libvips-linuxmusl-x64@1.3.5`
* `npm:@img/sharp-wasm32@0.35.6`
* `npm:@img/sharp-win32-arm64@0.35.6`
* `npm:@img/sharp-win32-ia32@0.35.6`
* `npm:@img/sharp-win32-x64@0.35.6`
* `pypi:psycopg@3.3.10`
* `pypi:psycopg-binary@3.3.10`

## What changed: the web image no longer carries libvips

The scan of `main` found `@img/sharp-libvips-linux-x64@1.3.5` and `@img/sharp-linux-x64@0.35.6` in the
Next.js standalone output of `bugclone/web` (`app/node_modules/.pnpm/…`). `sharp` is an optional
dependency of `next`, and the UI never uses it: no `next/image` import. This branch switches image
optimisation off (`images.unoptimized`), deletes the packages in the image build, and fails the build
if a libvips package remains (`tests/contract/test_web_image.py`, written first and seen failing). The
branch scan's web inventory has no `sharp` or `@img/sharp-*` package. The rebuilt web image starts and
passes its healthcheck: the `host-profiles` run of this branch [51585484814](https://github.com/ElmarNazarov/BugClone/actions/runs/51585484814) brought the full
stack up with `docker compose up --wait` in 26.3 s, and all four demo cases verified.

So 14 of the 16 review findings (the `@img/sharp-*` packages) remain in the lockfile but are no longer
in a shipped image. The audit reads lockfiles, so it still lists them. The two left in a shipped image
are `psycopg` and `psycopg-binary` 3.3.10 (LGPL-3.0-only): unmodified wheels, imported lazily by the
`sandbox` extra of the runner image only (see the 2026-12-21 record for use and obligations).

## Result and what remains

**NFR-30: partial.**

1. ADR 0014 lists the allowed licences and does not cover LGPL. The psycopg packages in the runner
   image need a D2 licence decision: the amendment proposed as **DEC-024**, or replacing psycopg.
   Until then `license_audit.py --strict` fails on the `weak-copyleft-review` findings by design.
2. After that decision, `license_audit.py` could treat the `@img/sharp-*` packages as not shipped
   (they are optional and removed from the image). Today the audit reads lockfiles only and cannot see
   image contents. This would change the audit's contract, so it was not done here.
