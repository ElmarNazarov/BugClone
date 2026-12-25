# Support policy

Status: the current line is 1.0.x (GA, Master §16.1); 1.0.0 is published only after the maintainer
approves the release ([release procedure](operations/release.md)). Each rule
names the Master section it follows. Rules marked *clarification* fill a gap the Master leaves open:
they are derived from the cited sections, listed in the internal decision register as agent-recorded
clarifications (confirmed by the maintainer on 2026-12-24, see
[`specs/decision-confirmations.json`](../specs/decision-confirmations.json)), and apply until the
maintainer changes them.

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
[upgrade guide](upgrade-guide.md). Version 1.0.0 is set only by the GA release commit after the
maintainer's final approval (Master §16.1, stage 29).

## Public contracts

The public contracts are the REST API (`/api/v1`), the CLI (`--json` output and exit codes), the
capsule format (`bugclone.capsule.v1`), the MCP tools and the JSON schemas under `schemas/`. They stay
backward compatible within a major version (NFR-21). The v1 baseline and the check that enforces this
rule are described in the [contract baseline](../specs/026-benchmark-final-release/contracts/v1/README.md).
Protocol versions (`bugclone.*.v1`) are independent of the product version.

The Python and TypeScript SDK clients follow the same rules (Master §10.3: "Semantic versioning and API
changelog"). Database tables are not a public contract: they change through Alembic migrations with a
tested rollback strategy (NFR-21; see the [upgrade guide](upgrade-guide.md)). *Clarification* DEC-020:
also not public are Python and TypeScript module internals other than the SDK clients and the adapter
plugin interface (`bugclone.adapter.v1`), worker-internal payloads that are not published under `schemas/`, file layouts under
`BUGCLONE_HOME` and log text (derived from NFR-21, which covers "public schemas", and the interface
list of §10.1–10.4, §11 and §6).

## Deprecation

* A deprecation is announced in the CHANGELOG (`Deprecated`), in the
  [deprecation register](../specs/026-benchmark-final-release/contracts/v1/deprecations.yaml) and in
  the upgrade guide, with the replacement.
  (Master stage 17: "deprecation window with migration docs"; §10.3; §20.7: "deprecated IDs остаются в
  истории".)
* A deprecated element is removed only in the next major version, with an RFC and a migration guide
  (NFR-21; §19.10: "Major 2.x: только при необходимости несовместимого публичного контракта с RFC,
  migration guide и deprecation policy").
* *Clarification* DEC-017: it stays available for at least two minor releases and at least six months
  after the release that announces it (the Master requires a deprecation window but sets no length).
* A security fix that has to break a public contract earlier is a compatibility break and a security
  exception (Master §20.7, level D2): it ships only with the maintainer's decision for that case, a
  deprecation register entry and an advisory that says so.

## Supported versions and security fixes

| Version | Status | Security fixes |
|---|---|---|
| 1.0.x | current | yes |
| later 1.x | — | the latest minor release and the previous one ([SECURITY.md](../SECURITY.md)) |
| 0.9.x (release candidate, never tagged) and earlier pre-releases | unsupported | no; upgrade to 1.0.x |

Security fixes are released as patch versions of each supported line (Master §19.10: "Patch 1.0.x:
исправления, security patches"). Stage 29 requires a supported-version policy but does not say how
many minor lines it covers; *clarification* DEC-022: the latest minor release and the previous one, as
[SECURITY.md](../SECURITY.md) states. Reports go through the private channel in
[SECURITY.md](../SECURITY.md), with its response times (stage 17: "security contact/reporting").
Release cadence follows maintainer capacity; there is no fixed schedule (stage 17: "release cadence by
capacity").

## What "supported" covers

A support request is in scope when it uses a combination listed as tested in the
[compatibility matrix](compatibility-matrix.md): patch releases keep dependencies compatible "в
заявленной матрице" (Master §19.10), and changing that matrix is an owner decision (§20.7).
*Clarification* DEC-021: combinations marked *not tested* are accepted as bug reports with a
reproduction and triaged, without a commitment to fix them in a patch release (derived from §19.10 and
stage 17: "reproducible issue intake, feedback triage").

Report problems with the issue templates and synthetic data only (no real credentials, customer data
or private source code).
