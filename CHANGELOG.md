# Changelog

All notable changes to BugClone are documented in this file. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Public contracts (REST API, CLI JSON
output and exit codes, capsule format, MCP tools, JSON schemas) follow the deprecation rules in the
Master specification.

## [0.9.0] - Unreleased

Release candidate of the Core product (Master §16, stage 16).

### Added

- Shared domain contracts (`bugclone_domain`) with JSON Schema export for cases, AppSpec, test
  plans, oracles, oracle results, datasets, capsules, discovery specs and API DTOs.
- Spec-driven development artifacts: constitution, Spec Kit templates, canonical requirement index
  (`specs/requirements.yaml`, 249 IDs), traceability map, feature specs for all feature groups,
  decision register and architecture decision records 0001–0014.
- Spec tooling: `scripts/spec/validate.py`, `check_traceability.py` (including the release gate)
  and `check_contract_drift.py`.
- Cross-platform developer scripts for Rust and JavaScript tests, engine and image builds,
  documentation checks and a release dry run with a lockfile-derived dependency inventory.
- Container images for the API, worker, Web UI and MCP server with non-root users and health
  checks.
- Docker Compose profiles for local, team (Temporal, Caddy TLS, OIDC) and observability
  (OpenTelemetry Collector with redaction, Prometheus, Grafana) deployments.
- Helm chart with restricted Pod Security, default-deny NetworkPolicies, a migration hook, an
  optional evaluation PostgreSQL and a values schema.
- Prometheus alert rules and Grafana dashboards for runs, queue, workers, sandboxes, cleanup,
  policy denials and model usage.
- GitHub workflows for CI, Docker integration suites, release dry run, CodeQL, dependency review,
  dependency audit and the spec guard; Dependabot, issue forms and CODEOWNERS.
- User and operator documentation, Russian quick start, contribution guide and security policy.

### Fixed

- The `warehouse-crm` demo verifies: its reference predicates carry `allocation-consistency-rule`,
  so the dataset negative control can no longer drop a confirmed allocation while keeping the stored
  `allocated_quantity` (before: negative control `MATCHED_FAILURE`, run `CANDIDATE`).

### Security

- The Docker socket is mounted only into the worker of the local trusted profile; team and
  Kubernetes deployments use a dedicated runner host over Docker TLS.
- All third-party images and CI actions are pinned.
- Container image vulnerability scan (`image-scan.yml`, `scripts/dev/image_scan.py`): the product
  images are scanned with a pinned Trivy image; any CRITICAL finding in a product image fails the
  job, and JSON and SARIF reports are uploaded as artifacts (NFR-26).
- The release workflow writes SPDX and CycloneDX SBOMs (pinned syft image) and `SHA256SUMS` on
  every run and, on a tag push only, signs and attests the artifacts keylessly with cosign; only
  the signing job receives an OIDC token (NFR-26, TH-10).
- All Debian-based product images moved to Debian 13.8 (trixie) bases pinned by tag and digest
  (Python 3.12.16, Node 24.24.0) and apply pending Debian security updates at build time. This cut
  CRITICAL image findings from 53 to 6 (NFR-26).

[0.9.0]: https://github.com/bugclone/bugclone/releases/tag/v0.9.0
