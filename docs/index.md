# BugClone documentation

BugClone is a local-first platform that turns a bug report — screenshots, logs, traces, a
description and an authorized source revision — into a **verified, minimal, replayable Bug
Capsule**: an isolated environment, a synthetic dataset, an executable test and an oracle that
proves the same failure happens again. It can also discover unknown defects in an application you
own and check whether a proposed fix really removes a reproduced failure.

BugClone never claims a reproduction because a model says so. Verdicts come from an oracle that
runs in fresh sandboxes with a negative control (see [Concepts](concepts.md#verdicts)).

## Start here

| If you want to… | Read |
|---|---|
| Install BugClone and reproduce the demo bug in a few minutes | [Getting started](getting-started.md) ([на русском](ru/quickstart.md)) |
| Understand cases, runs, oracles, verdicts and capsules | [Concepts](concepts.md) |
| Use the command line | [CLI reference](cli.md) |
| Integrate over HTTP or build a client | [REST API](api.md) |
| Run BugClone for a team, with Temporal, Helm and monitoring | [Operator guide](operator-guide.md) |
| Know what BugClone protects against, and what it does not | [Security model](security-model.md) |
| See what this release does not do yet | [Known limitations](known-limitations.md) |
| Share or replay a Bug Capsule | [Capsule format](capsule-format.md) |
| Explore an application without a bug report | [Autonomous discovery](discovery.md) |
| Re-run a reproduced bug under faults, browsers, revisions or image variants | [Experiments](experiments.md) |
| Get a review-only fix proposal and prove a fix | [Fix proposals and fix verification](fix-proposals.md) |
| Work with screenshots, recordings, OCR and visual differences | [Visual laboratory](visual-lab.md) |
| Understand why BugClone asks which evidence to trust | [Evidence conflicts](evidence-conflicts.md) |
| Classify fields, mask values, set retention and delete data | [Data governance and retention](data-governance.md) |
| Back up, restore and run a restore drill | [Backup and restore](backup-restore.md) |
| Verify a capsule's signature and replay it without the API | [Offline replay and signatures](offline-replay.md) |
| Measure BugClone on curated cases | [Benchmark](benchmark.md) |
| See what was measured, scanned and reviewed, with raw numbers | [Evidence](evidence/README.md) |
| Fix a failing installation or run | [Troubleshooting](troubleshooting.md) |
| Check which hosts, toolchains, browsers, platforms and stores were tested | [Compatibility matrix](compatibility-matrix.md) |
| Know which versions get fixes and how contracts are deprecated | [Support policy](support-policy.md) |
| Upgrade a pre-release (0.x) installation to 1.0 | [Upgrade guide](upgrade-guide.md) |

## Three modes, one product

* **Reproduce** — from a report and evidence to a verified case and capsule.
* **Verify fix** — compare a reproduced case against an authorized patch or revision.
* **Discover** — explore an authorized test environment under explicit invariants and budgets;
  confirmed findings flow into the same reproduction engine.

## Interfaces

All interfaces share one REST API (`/api/v1`) and one permission model:

* `bugclone` CLI — stable `--json` output and CI-friendly exit codes ([CLI](cli.md)).
* Web UI on port 7461 — cases, approvals, evidence, run timeline, discovery lab.
* Python and TypeScript SDKs — typed clients generated from the OpenAPI contract.
* MCP server — `bugclone mcp serve --transport stdio` locally, Streamable HTTP at `/mcp` for teams.

## Project documents

* [Requirement index](../specs/requirements.yaml) and [feature specifications](../specs/) (the normative
  Master technical specification is maintained internally and not published), and the
  [implementation guide](architecture/implementation-guide.md).
* [Maintainer confirmations of decisions and ADRs](../specs/decision-confirmations.json).
* [Architecture decision records](adr/README.md).
* [Evidence records](evidence/README.md): benchmark and NFR measurements, dependency licence and
  vulnerability scans, automated agent reviews and the traceability report (none of them is a
  maintainer acceptance).
* [Contributing](../CONTRIBUTING.md), [Security policy](../SECURITY.md),
  [Code of conduct](../CODE_OF_CONDUCT.md), [Changelog](../CHANGELOG.md).

BugClone is licensed under the [Apache License 2.0](../LICENSE).
