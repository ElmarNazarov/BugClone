# Support policy

Status: release 1.0 is **not published**. The current line is 0.9.0, a release candidate. Items marked
*proposed* need the maintainer's decision (Master §20.7) before they apply.

## Versioning

BugClone follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html) and the lifecycle of
Master §19.10:

* **Patch (1.0.x):** bug fixes, security fixes and dependency updates inside the
  [compatibility matrix](compatibility-matrix.md). No contract changes.
* **Minor (1.x):** backward compatible additions: new adapters, capabilities, endpoints, optional
  fields, commands and tools.
* **Major (2.x):** only when an incompatible public contract change is unavoidable, with an RFC, a
  migration guide and the deprecation policy below.

Before 1.0, every 0.x version may change contracts; upgrades are covered by the
[upgrade guide](upgrade-guide.md).

## Public contracts

The public contracts are the REST API (`/api/v1`), the CLI (`--json` output and exit codes), the
capsule format (`bugclone.capsule.v1`), the MCP tools and the JSON schemas under `schemas/`. They stay
backward compatible within a major version (NFR-21). The v1 baseline and the check that enforces this
rule are described in the [contract baseline](../specs/026-benchmark-final-release/contracts/v1/README.md).
Protocol versions (`bugclone.*.v1`) are independent of the product version.

*Proposed:* not public are Python and TypeScript module internals other than the SDK clients,
database tables (they change through migrations, see the [upgrade guide](upgrade-guide.md)), internal
worker protocols, file layouts under `BUGCLONE_HOME` and log text.

## Deprecation

* A deprecation is announced in the CHANGELOG (`Deprecated`), in the
  [deprecation register](../specs/026-benchmark-final-release/contracts/v1/deprecations.yaml) and in
  the upgrade guide, with the replacement.
* *Proposed:* a deprecated element stays available for at least two minor releases and at least six
  months, and is removed only in the next major version.
* *Proposed:* a security fix may restrict behaviour sooner when keeping it would leave users
  exposed; the advisory says so.

## Supported versions and security fixes

| Version | Status | Security fixes |
|---|---|---|
| 0.9.x (release candidate) | current | yes |
| earlier pre-releases | unsupported | no; upgrade to 0.9.x |
| 1.x (after release) | — | the latest minor release and the previous one ([SECURITY.md](../SECURITY.md)) |

Security fixes are released as patch versions of each supported line. Reports go through the private
channel in [SECURITY.md](../SECURITY.md), with its response times. Release cadence follows maintainer
capacity; there is no fixed schedule.

## What "supported" covers

A support request is in scope when it uses a combination listed as tested in the
[compatibility matrix](compatibility-matrix.md). *Proposed:* combinations marked *not tested*
are accepted as bug reports with a reproduction, without a commitment to fix them in a patch release.

Report problems with the issue templates and synthetic data only (no real credentials, customer data
or private source code).
