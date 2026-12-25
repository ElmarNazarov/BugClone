# 0014. Apache-2.0 licensing and dependency licence policy

* **Status:** accepted
* **Date:** 2026-12-20
* **Decision level:** D1 (licence changes are D2)
* **Requirements:** NFR-30, NFR-26, G-08

## Context

BugClone is an open-source, self-hosted product. Contributors and adopters need a clear licence with
a patent grant; the release must include licence audits and an SBOM (NFR-26, NFR-30).

## Decision

* The project is licensed under **Apache-2.0**; packages declare `license = "Apache-2.0"`; source
  files may carry `SPDX-License-Identifier: Apache-2.0`.
* A `NOTICE` file lists required attributions of bundled third-party components.
* Dependencies must use licences compatible with Apache-2.0 distribution (MIT, BSD, Apache-2.0, ISC,
  MPL-2.0 for unmodified use, PSF). Copyleft licences (GPL/AGPL/SSPL) are not allowed in shipped
  artifacts without a D2 decision.
* `scripts/dev/release_dry_run.py` produces a dependency inventory (CycloneDX JSON) from the lockfiles
  for licence review; CI dependency review blocks known-incompatible licences.
* Demo and benchmark data are synthetic and released under the same licence.

### Amendment: LGPL libraries (decision DEC-024, confirmed by the maintainer on 2026-12-24)

* LGPL-2.1 and LGPL-3.0 libraries are allowed in shipped images when they are unmodified, separately
  installed and dynamically loaded, with their licence texts kept and a source pointer in `NOTICE`
  and `THIRD-PARTY-NOTICES.md`.
* Today this covers only `psycopg`/`psycopg-binary` 3.3.10 (LGPL-3.0-only) in the runner image
  (`sandbox` extra of `workers/runner-launcher`).
* `scripts/spec/license_audit.py` still reports such packages as `weak-copyleft-review` findings, so
  each new LGPL dependency gets a review against these conditions.

## Alternatives considered

| Option | Why not chosen |
|---|---|
| MIT | No explicit patent grant. |
| AGPL | Discourages self-hosted adoption inside companies. |

## Consequences

Contributions are accepted under the inbound=outbound rule of Apache-2.0 (CONTRIBUTING.md).

## Verification

Dependency review workflow, release dry run inventory, review checklist before each release.
