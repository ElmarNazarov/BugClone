# Evidence: traceability report (SDD-02, SDD-11)

> **Generated report, pending maintainer acceptance.** Rendered by `scripts/spec/trace_report.py`
> from `traceability-2026-12-02.json`; it restates `check_traceability.py` and accepts nothing.

| Field | Value |
|---|---|
| Report committed | 2026-12-02 |
| Master revision | `2.2-draft`, approved: `False` |
| Release gate | scope `core`: **failed** (19 gap(s)) |
| Test files scanned | 266 |
| Tests carrying requirement IDs | 1634 |
| Errors / warnings | 0 / 0 |

## Coverage by family

| Family | Total | Covered by tests | Covered via acceptance groups | Not covered by tests (evidence-only or uncovered) | Evidence recorded | Evidence accepted |
|---|---:|---:|---:|---:|---:|---:|
| G | 8 | 2 | 6 | 0 | 0 | 0 |
| FR | 49 | 49 | 0 | 0 | 0 | 0 |
| NFR | 30 | 20 | 0 | 10 | 10 | 0 |
| T | 32 | 31 | 0 | 1 | 0 | 0 |
| TH | 17 | 17 | 0 | 0 | 0 | 0 |
| FP | 32 | 25 | 2 | 5 | 1 | 0 |
| FT | 27 | 21 | 0 | 6 | 1 | 0 |
| BD | 24 | 21 | 2 | 1 | 1 | 0 |
| DT | 18 | 18 | 0 | 0 | 1 | 0 |
| SDD | 12 | 4 | 0 | 8 | 6 | 0 |

## Release gaps (scope `core`)

* NFR-01: evidence not accepted (partial by automated agent (not accepted))
* NFR-02: evidence not accepted (pass by automated agent (not accepted))
* NFR-09: evidence not accepted (pass by automated agent (not accepted))
* NFR-11: evidence not accepted (pass by automated agent (not accepted))
* NFR-19: evidence missing (drill)
* NFR-26: evidence not accepted (fail by automated agent (not accepted))
* NFR-27: uncovered (test, review)
* NFR-28: evidence not accepted (partial by automated agent (not accepted))
* NFR-29: evidence not accepted (pass by automated agent (not accepted))
* NFR-30: evidence not accepted (partial by automated agent (not accepted))
* T-26: uncovered (test)
* SDD-01: evidence missing (inspection, review)
* SDD-03: evidence not accepted (fail by automated agent (not accepted))
* SDD-05: evidence not accepted (partial by automated agent (not accepted))
* SDD-06: evidence not accepted (pass by automated agent (not accepted))
* SDD-09: evidence not accepted (partial by automated agent (not accepted))
* SDD-10: evidence not accepted (fail by automated agent (not accepted))
* SDD-12: evidence not accepted (partial by automated agent (not accepted))
* Master revision is not approved (docs/specifications/revision-manifest.json)

## Requirements without tests or acceptance links

| ID | Scope | Verification | Title |
|---|---|---|---|
| NFR-27 | core | test, review | Accessible UI (keyboard, focus, labels, status, contrast) targeting WCAG 2.2 AA, tested with axe |
| T-26 | core | test | UI keyboard flow (create, review, cancel, download) with reachable labels, focus and axe gate |
| FP-09 | full | test | Visual evidence laboratory (timeline, OCR grounding, DOM correlation, overlays, diffs) |
| FP-28 | full | test | Portable multi-runtime capsule |
| FP-31 | full | test, review | Accessibility and usability; English complete and Russian translation shipped |
| FP-32 | full | test | Data governance: field classification, masked views, download approval, structured deletion |
| FT-06 | full | test | UI evidence conflicting with logs is flagged; no invented root cause |
| FT-21 | full | test | Lost node/worker, API restart and queue overload: durable recovery without duplicate results |
| FT-22 | full | drill, test | Backup, restore and migration/rollback rehearsal with measured RPO/RTO |
| FT-23 | full | test | Retention, deletion, scoped credential revocation and audit export |
| FT-24 | full | test | Offline replay of a multi-store/event/device capsule on a compatible clean host |
| FT-26 | full | test | Responsive keyboard/accessibility, English/Russian UI, onboarding and blocked errors |

## Requirements verified by evidence

Requirements whose verification method includes a benchmark, review, inspection, drill, measurement or demo, with the state of their evidence (`accepted` needs a passing entry accepted by a maintainer).

| ID | Scope | Verification | Coverage | Evidence | Title |
|---|---|---|---|---|---|
| G-01 | core | test, demo | covered_via_acceptance | missing | Case intake from text, PNG/JPEG/WebP, PDF, MP4/WebM video, HAR, structured logs, OTLP JSON and Playwright traces |
| G-02 | core | test, demo | covered_via_acceptance | missing | Safe environment preparation from the user's Git checkout, Dockerfile/Compose and supported adapters |
| G-03 | core | test, demo | covered_via_acceptance | missing | UI, API and data-dependent defects verified by observable behaviour, not exit codes only |
| G-04 | core | test, demo | covered_via_acceptance | missing | Synthetic fixtures that preserve the required structure and failure condition (optional approved reduction first) |
| G-05 | core | test, demo | covered_via_acceptance | missing | Deterministic independent replay without an LLM from a confirmed capsule |
| G-06 | core | test, demo | covered | missing | CLI, Web UI, SDK, REST and MCP interfaces; team self-hosted and single-user modes without mandatory SaaS |
| G-07 | core | test, demo | covered_via_acceptance | missing | Controlled execution, roles, audit, provenance, cancellation, limits and data deletion |
| G-08 | core | test, demo | covered | missing | Public benchmark, documentation, release packages and contributor infrastructure |
| FR-48 | core | test, review, demo | covered | missing | Documentation, demos, packages and compatibility matrix |
| NFR-01 | core | review, measurement | evidence_pending | pending: partial by automated agent | Recommended local host 8 threads/32 GiB/100 GB; small demo profile 4 threads/16 GiB |
| NFR-02 | core | benchmark | evidence_pending | pending: pass by automated agent | API metadata read latency p95 <= 300 ms at 10 concurrent clients and 100 cases |
| NFR-03 | core | benchmark, test | covered | pending: pass by automated agent | 95% of queued runs receive a persisted job handle within 2 s |
| NFR-04 | core | benchmark, test | covered | missing | SSE progress propagation p95 <= 2 s; reconnect without missing available sequences |
| NFR-09 | core | benchmark | evidence_pending | pending: pass by automated agent | Dataset scale: small <= 50k rows/10 tables, medium <= 1M rows/100 tables with actionable limit errors |
| NFR-11 | core | benchmark | evidence_pending | pending: pass by automated agent | Rust engine >= 2x faster than the Python baseline on large graph operations, or documented reason |
| NFR-12 | core | test, drill | covered | missing | Resume after worker interruption within 2 min without losing accepted candidates |
| NFR-13 | core | test, measurement | covered | missing | Cleanup starts immediately and completes within 60 s; orphan reaper every 5 min |
| NFR-17 | core | test, drill | covered | missing | Explicit recovery from process kill, PostgreSQL outage, object storage outage and worker loss |
| NFR-19 | core | drill | evidence_missing | missing | Metadata backup RPO 24 h and restore RTO 2 h on the reference dataset |
| NFR-24 | core | test, benchmark | covered | pending: partial by automated agent | No detected seeded secret/PII leakage on the security benchmark |
| NFR-26 | core | inspection | evidence_pending | pending: fail by automated agent | Release CVE scan without unmitigated critical vulnerabilities; locked dependencies, signatures and SBOM |
| NFR-27 | core | test, review | uncovered | missing | Accessible UI (keyboard, focus, labels, status, contrast) targeting WCAG 2.2 AA, tested with axe |
| NFR-28 | core | review | evidence_pending | pending: partial by automated agent | English-first docs and CLI/API errors; translatable UI strings with optional Russian |
| NFR-29 | core | review | evidence_pending | pending: pass by automated agent | Public demo uses fictional data only; no proprietary information or credentials |
| NFR-30 | core | inspection, review | evidence_pending | pending: partial by automated agent | Apache-2.0 licensing, SPDX tags, NOTICE and dependency/license audit; synthetic demo data |
| T-30 | core | test, demo | covered | missing | Demo install/runtime smoke on supported Linux, macOS and Windows/WSL2 environments |
| TH-01 | core | test, review | covered | missing | Threat: malicious report / prompt injection |
| TH-02 | core | test, review | covered | missing | Threat: repository subcommands and install scripts executing arbitrary code |
| TH-03 | core | test, review | covered | missing | Threat: Docker daemon privilege escalation |
| TH-04 | core | test, review | covered | missing | Threat: exfiltration through network, SSRF, HAR or URLs |
| TH-05 | core | test, review | covered | missing | Threat: secrets in screenshots, logs, URLs, traces, nested JSON or archives |
| TH-06 | core | test, review | covered | missing | Threat: archive traversal, zip bombs and malformed documents |
| TH-07 | core | test, review | covered | missing | Threat: cross-project data leak through IDs, CAS, SSE or caches |
| TH-08 | core | test, review | covered | missing | Threat: test code reaching real third-party services |
| TH-09 | core | test, review | covered | missing | Threat: resource exhaustion and runaway LLM or processes |
| TH-10 | core | test, review | covered | missing | Threat: supply chain (malicious dependency, release tampering) |
| TH-11 | core | test, review | covered | missing | Threat: reuse of stale approvals or credentials |
| TH-12 | core | test, review | covered | missing | Threat: fake evidence, tampered capsule or sanitization trap |
| TH-13 | core | test, review | covered | missing | Threat: secrets in telemetry and error logs |
| TH-14 | core | test, review | covered | missing | Threat: failed cleanup leaving data in temporary volumes |
| TH-15 | core | test, review | covered | missing | Threat: insecure MCP exposed remotely |
| TH-16 | core | test, review | covered | missing | Threat: privileged policy bypass through generated SQL or tests |
| TH-17 | core | test, review | covered | missing | Threat: confusing AI confidence with proof |
| FP-27 | full | drill, test | covered | missing | Operational maturity: SLOs, backups, disaster recovery, upgrades, alerting, capacity guide |
| FP-29 | full | benchmark | evidence_pending | pending: partial by automated agent | Full locked benchmark with published methodology |
| FP-30 | full | review, test | covered_via_acceptance | missing | Final release with signed immutable artifacts and independent fresh installs |
| FP-31 | full | test, review | uncovered | missing | Accessibility and usability; English complete and Russian translation shipped |
| FT-22 | full | drill, test | uncovered | missing | Backup, restore and migration/rollback rehearsal with measured RPO/RTO |
| FT-25 | full | benchmark, test | covered | pending: partial by automated agent | Full benchmark holdout and unknown cases meet predeclared gates |
| FT-27 | full | test, demo | covered | missing | Compose/Helm installation, package digests and documented CI/CLI/MCP demo |
| BD-22 | full | benchmark | evidence_pending | pending: partial by automated agent | Discovery benchmark with locked fixtures and ground truth |
| DT-18 | full | benchmark, test | covered | pending: partial by automated agent | Locked discovery benchmark without strict false VERIFIED in the negative suite |
| SDD-01 | core | inspection, review | evidence_missing | missing | Approved Master and Constitution with revision/hash, conflict rule and scope from stage 0 |
| SDD-02 | core | test, inspection | covered | missing | 100% of mandatory IDs mapped to a feature spec and an acceptance test group or review criterion |
| SDD-03 | core | review | evidence_pending | pending: fail by automated agent | specify/clarify/plan/checklist/tasks/analyze completed before production implementation |
| SDD-05 | core | review | evidence_pending | pending: partial by automated agent | Test-first development for behavioural logic and defect fixes |
| SDD-06 | core | inspection | evidence_pending | pending: pass by automated agent | AGENTS.md forbids silent requirement changes and fabricated tests |
| SDD-07 | core | inspection, test | covered | missing | PR template requires requirement IDs, spec links, tests, contract diff, security notes and evidence |
| SDD-09 | core | review | evidence_pending | pending: partial by automated agent | Change requests follow the change-control process; no unapproved scope/threshold/contract changes |
| SDD-10 | core | review | evidence_pending | pending: fail by automated agent | Independent code/spec review and convergence report with evidence for every claimed function |
| SDD-11 | full | inspection | evidence_missing | missing | Stage 29 traceability shows 100% of mandatory requirements accepted with evidence |
| SDD-12 | core | review | evidence_pending | pending: partial by automated agent | Bug fixes and maintenance are spec-driven with regression tests |

## Recorded evidence entries

| ID | Result | By | Accepted | Recorded | Reference |
|---|---|---|---|---|---|
| NFR-01 | partial | automated agent | False | 2026-12-02 | `docs/evidence/evidence-review-nfr-01.md` |
| NFR-02 | pass | automated agent | False | 2026-12-02 | `docs/evidence/evidence-benchmarks.md` |
| NFR-03 | pass | automated agent | False | 2026-12-02 | `docs/evidence/evidence-benchmarks.md` |
| NFR-09 | pass | automated agent | False | 2026-12-02 | `docs/evidence/evidence-benchmarks.md` |
| NFR-11 | pass | automated agent | False | 2026-12-02 | `docs/evidence/evidence-benchmarks.md` |
| NFR-24 | partial | automated agent | False | 2026-12-02 | `docs/evidence/evidence-benchmarks.md` |
| NFR-26 | fail | automated agent | False | 2026-12-02 | `docs/evidence/evidence-cve-scan.md` |
| NFR-28 | partial | automated agent | False | 2026-12-02 | `docs/evidence/evidence-review-nfr-28.md` |
| NFR-29 | pass | automated agent | False | 2026-12-02 | `docs/evidence/evidence-review-nfr-29.md` |
| NFR-30 | partial | automated agent | False | 2026-12-02 | `docs/evidence/evidence-license-audit.md` |
| FP-29 | partial | automated agent | False | 2026-12-02 | `docs/evidence/evidence-benchmarks.md` |
| FT-25 | partial | automated agent | False | 2026-12-02 | `docs/evidence/evidence-benchmarks.md` |
| BD-22 | partial | automated agent | False | 2026-12-02 | `docs/evidence/evidence-benchmarks.md` |
| DT-18 | partial | automated agent | False | 2026-12-02 | `docs/evidence/evidence-benchmarks.md` |
| SDD-03 | fail | automated agent | False | 2026-12-02 | `docs/evidence/evidence-review-sdd.md` |
| SDD-05 | partial | automated agent | False | 2026-12-02 | `docs/evidence/evidence-review-sdd.md` |
| SDD-06 | pass | automated agent | False | 2026-12-02 | `docs/evidence/evidence-review-sdd.md` |
| SDD-09 | partial | automated agent | False | 2026-12-02 | `docs/evidence/evidence-review-sdd.md` |
| SDD-10 | fail | automated agent | False | 2026-12-02 | `docs/evidence/evidence-review-sdd.md` |
| SDD-12 | partial | automated agent | False | 2026-12-02 | `docs/evidence/evidence-review-sdd.md` |
