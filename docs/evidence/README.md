# Evidence

This folder holds the evidence records behind requirement IDs whose acceptance is a measurement, a
scan or a review rather than (only) an automated test: what was run, when, on which host, by whom or
what, and the raw numbers. Raw machine outputs live in [`data/`](data/); the documents interpret
them.

## Dates

Report dates follow the commit that first added each document to the current history.
The regenerated traceability report uses its replacement commit. The registry uses the commit
that recorded each entry. Times and offsets come from the original reports. The original clock
showed 2026-12-20 across multiple commits, so the calendar day of execution remains uncertain.
The licence inventory, CVE summary and wave 4 test results use the report date in their timestamp
fields. The historical
review scan records a specific Git object and retains that object's own date. For benchmark JSON,
see [report dates](../../benchmarks/results/README.md#report-dates).

## Rules

* **Facts, not verdicts.** A document records the command, the host, the raw counts and how every
  finding was handled. Nothing here marks a requirement accepted.
* **Automated agent reviews are not maintainer approvals.** Every document produced by an
  automated agent says so in its header ("automated agent review, pending maintainer acceptance").
  A maintainer accepts evidence by reviewing the document and setting `accepted: true` with their
  own name in `by:` of the matching entry in [`specs/requirements.yaml`](../../specs/requirements.yaml);
  `scripts/spec/validate.py` rejects an acceptance recorded under `by: automated agent`.
* **Immutable references.** Each `evidence:` entry carries the SHA-256 of the referenced file at
  recording time (`scripts/spec/record_evidence.py`). `validate.py` fails when a referenced file
  changed afterwards, so a document is corrected by recording a new one, never by editing an
  accepted one.
* **Honest results.** `result` is `pass`, `fail`, `partial` or `blocked`. A scan whose database or
  tool was unreachable is `blocked`, never clean; a measurement below its threshold is `fail` with
  the number.
* **Synthetic data only.** Evidence never contains secrets, tokens, raw uploads, raw dataset values
  or local user paths; scanners print the kind and location of a match, not its value.

## Commit references

Commit IDs in these records point to the corresponding commits in the published history.
The evidence registry uses the updated SHA-256 values. Measurements and results are unchanged.

## Records

| Document | IDs | Kind |
|---|---|---|
| [evidence-license-audit.md](evidence-license-audit.md) | NFR-30 | dependency licence audit (`scripts/spec/license_audit.py`) |
| [third-party-licenses.md](third-party-licenses.md) | NFR-30 | generated runtime dependency licence table (NOTICE proposal) |
| [evidence-cve-scan.md](evidence-cve-scan.md) | NFR-26 | dependency vulnerability scan (`scripts/spec/cve_scan.py`) |
| [nfr-26-cve-scan-2026-12-21.md](nfr-26-cve-scan-2026-12-21.md) | NFR-26 | dependency vulnerability re-scan after the pillow 13 upgrade and the css-what override |
| [nfr-26-image-scan-2026-12-21.md](nfr-26-image-scan-2026-12-21.md) | NFR-26 | container image scan (Trivy) of the product images and pinned third-party images, before and after the base-image remediation (53 → 6 CRITICAL); result fail |
| [evidence-benchmarks.md](evidence-benchmarks.md) | NFR-02, NFR-03, NFR-09, NFR-11, NFR-24, FP-29, FT-25, BD-22, DT-18 | benchmark and NFR measurement runs (`python -m bugclone_bench`), reports in `benchmarks/results/` |
| [evidence-review-nfr-01.md](evidence-review-nfr-01.md) | NFR-01 | automated agent review and resource sampling: host profiles in the docs and `doctor` |
| [evidence-review-nfr-28.md](evidence-review-nfr-28.md) | NFR-28 | automated agent review: English-first product, translatable UI, Russian docs |
| [nfr-28-language-review-2026-12-21.md](nfr-28-language-review-2026-12-21.md) | NFR-28 | automated agent re-run of the language review: root README present, catalogs complete |
| [evidence-review-nfr-29.md](evidence-review-nfr-29.md) | NFR-29 | automated agent review: demo data and fixtures free of real data and credentials |
| [nfr-29-demo-data-review-2026-12-21.md](nfr-29-demo-data-review-2026-12-21.md) | NFR-29 | automated agent re-run of the demo-data review: reserved e-mail domains only, no credentials |
| [evidence-review-sdd.md](evidence-review-sdd.md) | SDD-03, SDD-05, SDD-06, SDD-09, SDD-10, SDD-12 | automated agent review of the spec-driven workflow |
| [evidence-traceability-report.md](evidence-traceability-report.md) | SDD-02, SDD-11 | requirement coverage and state report (`scripts/spec/check_traceability.py --json`) |
| [api-governance-backup-restore-drill.md](api-governance-backup-restore-drill.md) | NFR-19, FT-22, NFR-21 | backup/restore drill: RPO gap and RTO measured on the reference dataset (wave 3) |
| [analysis-media-wave3.md](analysis-media-wave3.md) | FT-06, FP-09, FR-05, TH-05 | wave-3 test runs: evidence conflicts, visual laboratory, container media tools, privacy egress |
| [orchestration-wave3.md](orchestration-wave3.md) | FP-10, FT-21 | wave-3 Docker end-to-end runs and durability drills: experiments, fix proposals, discovery verification, portable replay |
| [clients-wave3.md](clients-wave3.md) | (names no IDs) | wave-3 test runs of the Python and TypeScript SDKs, the CLI and the MCP server |
| [web-accessibility-e2e.md](web-accessibility-e2e.md) | NFR-27, FP-31, T-26, FT-26 | web UI accessibility gate (axe) and keyboard flow |
| [stack-2026-11-29.md](stack-2026-11-29.md) | T-30 | whole-stack demo run from report to verified fix (`just evidence`) |
| [wave4-bench-docs-sdd-review.md](wave4-bench-docs-sdd-review.md) | SDD-03, SDD-10, SDD-05, SDD-06, SDD-09, SDD-12 | wave-4 automated agent re-review of the spec-driven workflow after the analyze step and evidence-based task states |
| [sdd-12-regression-backfill-2026-12-21.md](sdd-12-regression-backfill-2026-12-21.md) | SDD-12 | automated agent record: regression tests backfilled for the 26 historical fixes without one, with red-before/green-after evidence (not accepted) |
| [wave4-bench-docs-benchmarks.md](wave4-bench-docs-benchmarks.md) | FP-29, BD-22, DT-07, FR-25 | wave-4 runner tests and BugCloneBench 2.0.0 / DiscoveryBench smoke run before the wave-4 merge |
| [stage-22-android-electron-2026-12-22.md](stage-22-android-electron-2026-12-22.md) | FP-18, FP-20, FT-14, FT-16 | stage 22 gate: real Android emulator and Electron/Xvfb runs on GitHub Actions (automated agent record) |
| [demo-19-8-browser-2026-12-23.md](demo-19-8-browser-2026-12-23.md) | FP-09, FP-07, FR-48 | Master §19.8 demos: a screenshot turned into a UI + API + DB reproduction, and a WebKit-only bug that the cross-browser lab marks engine-specific, both VERIFIED with signed capsules and offline replay on GitHub runners (automated agent record, not accepted) |
| [external-validation-2026-12-24.md](external-validation-2026-12-24.md) | FP-30, FT-26 | GA 8.3/8.4 as decided by the maintainer: install from the public docs on a clean runner, and BugClone through the public CLI on services of the maintainer's other projects (RolloutLab FastAPI and Go: VERIFIED; ContractLens stateless gateway: CANDIDATE, limitation) (automated agent record, not accepted) |
| [demo-19-8-discovery-2026-12-23.md](demo-19-8-discovery-2026-12-23.md) | FT-27, FT-24 | Master §19.8 demo: discovery campaign to a verified, signed capsule replayed offline on a fresh GitHub runner, with negative controls (automated agent record, not accepted) |
| [demo-19-8-native-2026-12-23.md](demo-19-8-native-2026-12-23.md) | FP-18, FP-19, FP-20, FT-14, FT-15, FT-16 | Master §19.8 demo: Android, iOS and Electron known defects through the product (device runs, verification gate, signed device capsules, offline replay) with the fixed build as negative control, green twice per platform on GitHub runners (automated agent record, not accepted) |
| [demo-19-8-events-2026-12-23.md](demo-19-8-events-2026-12-23.md) | FP-12, FP-14, FT-09 | Master §19.8 demo: an event bug in microservices (RabbitMQ, outbox relay, deterministic lost-confirm fault) VERIFIED with a signed capsule, offline replay on a fresh runner and a verified fix (automated agent record, not accepted) |
| [ga-release-pipeline-2026-12-23.md](ga-release-pipeline-2026-12-23.md) | FP-30, G-08, NFR-26, TH-10 | stage 29 release pipeline rehearsal: every artefact built, keyless signed and verified on GitHub runners, nothing published (automated agent record, not accepted) |
| [stage-28-ops-targets-2026-12-22.md](stage-28-ops-targets-2026-12-22.md) | FP-27, NFR-12, FT-21, FT-22, NFR-19 | Master §19.7 operational targets on GitHub runners: read API p95 at 50 clients, worker lease recovery, recovery drill (automated agent record, not accepted) |
| [nfr-01-host-profiles-2026-12-24.md](nfr-01-host-profiles-2026-12-24.md) | NFR-01 | small host profile re-measured on main (4 threads, 15.3 GiB): four demos verified end to end, peak 0.65 GiB; result pass (automated agent record, not accepted) |
| [nfr-19-backup-restore-drills-2026-12-24.md](nfr-19-backup-restore-drills-2026-12-24.md) | NFR-19 | three backup/restore drills on main, two restored on a separate runner: RTO 2.4–22.8 s, data-loss window 0.29–281 s; result pass (automated agent record, not accepted) |
| [nfr-26-vulnerability-scans-2026-12-24.md](nfr-26-vulnerability-scans-2026-12-24.md) | NFR-26 | image and lockfile scans on main and on the web image fix: 0 unmitigated CRITICAL, 624 HIGH without an approval; result partial |
| [nfr-26-triage-2026-12-24.md](nfr-26-triage-2026-12-24.md) | NFR-26 | image findings after the kubectl, browser-runner and Temporal changes (product HIGH 624 → 585, team-profile CRITICAL 9 → 0) with a triage of every remaining HIGH/CRITICAL finding and proposed treatments; result partial (automated agent record, not accepted) |
| [nfr-26-temporal-1-31-2026-12-24.md](nfr-26-temporal-1-31-2026-12-24.md) | NFR-26 | team overlay on Temporal 1.31.7 (pinned by digest): server and admin-tools HIGH 42 → 0, CRITICAL 0; `temporalio/ui:2.61.0` 15 HIGH without a newer release; product images unchanged; result partial (automated agent record, not accepted) |
| [nfr-30-license-audit-2026-12-24.md](nfr-30-license-audit-2026-12-24.md) | NFR-30 | licence audit re-run; web image without sharp/libvips; psycopg (LGPL) decision open; result partial |
| [sdd-workflow-review-2026-12-24.md](sdd-workflow-review-2026-12-24.md) | SDD-03, SDD-05, SDD-09, SDD-12 | workflow guard replay over all of main, decision register after PR #71; SDD-12 pass, SDD-09 and SDD-05 partial, SDD-03 fail |
| [sdd-10-convergence-review-2026-12-24.md](sdd-10-convergence-review-2026-12-24.md) | SDD-10 | convergence report refreshed (146 of 146 claims supported); independent review still missing; result partial |
| [convergence-report-2026-12-24.md](convergence-report-2026-12-24.md) | SDD-10 | generated convergence report (`scripts/spec/convergence.py`) |
| [nfr-26-review-2026-12-25.md](nfr-26-review-2026-12-25.md) | NFR-26 | latest image scan, lockfile audits and release pipeline against the confirmed DEC-023/DEC-027: product images and lockfiles handled, 192 HIGH in pinned third-party Compose images without an approval; result partial (automated agent record, not accepted) |
| [nfr-26-review-2026-12-25-final.md](nfr-26-review-2026-12-25-final.md) | NFR-26 | image scan after PR #79 (third-party images pinned by digest, Grafana 13.4.1) and lockfile audits against the confirmed DEC-023/DEC-027/DEC-028: 0 unmitigated CRITICAL, 585 product and 179 third-party HIGH covered with remediation schedules, lockfiles clean, signing and SBOM proven by signed rehearsals (1.0 artefacts signed at the tag release); result pass (automated agent record, not accepted) |
| [nfr-30-license-review-2026-12-25.md](nfr-30-license-review-2026-12-25.md) | NFR-30 | licence audit and SPDX/NOTICE checks re-run after the confirmed LGPL amendment DEC-024; NOTICE, THIRD-PARTY-NOTICES and ADR 0014 brought in line; result pass (automated agent record, not accepted) |
| [sdd-workflow-review-2026-12-25.md](sdd-workflow-review-2026-12-25.md) | SDD-03, SDD-05, SDD-09 | workflow guard replay: 0 violations outside the DEC-025 deviation set; all 27 decisions and 15 ADRs confirmed, Master unchanged, 0 unregistered contract changes; results pass (automated agent record, not accepted) |
| [sdd-10-convergence-review-2026-12-25.md](sdd-10-convergence-review-2026-12-25.md) | SDD-10 | convergence report regenerated on main (146 of 146 claims supported, 3885 unit/contract tests passed) for the maintainer's review under DEC-026; result pass, the maintainer's acceptance is the review (automated agent record, not accepted) |
| [convergence-report-2026-12-25.md](convergence-report-2026-12-25.md) | SDD-10 | generated convergence report (`scripts/spec/convergence.py`) |

Benchmark reports themselves are committed under [`benchmarks/results/`](../../benchmarks/results/).
