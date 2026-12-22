---
feature: 003-intake-evidence-privacy
title: "Artifact intake, evidence extraction and privacy sanitization"
status: implemented
master_revision: 2.2-draft
task_prefix: INTAKE
requirements: [G-01, FR-03, FR-04, FR-05, FR-06, FR-07, FR-08, FR-09, NFR-08, NFR-18, NFR-24]
acceptance: [T-02, T-03, T-04, T-10, T-29]
stages: [0, 2, 3, 7, 8, 9, 10, 11, 12, 14, 15, 16]
---

# Feature specification: Artifact intake, evidence extraction and privacy sanitization

Master sources: §2.1, §4.1, §13.1, §13.2, §13.3, §14.4. Code: `workers/media-worker`, `packages/privacy`, `packages/artifact-store`, `apps/api`, `packages/analysis`.

## Summary

Accepts case evidence (text, screenshots, PDF, video, HAR, logs, OTLP, Playwright traces), verifies type and size, records provenance, extracts facts with evidence references, redacts sensitive content before any external AI call and tells the user exactly which information is missing.

## Scope

**In scope**

- Support matrix of §5 with magic-byte MIME detection and exact rejection reasons (FR-03)
- Content-addressed artifact store with provenance and per-project deduplication (FR-04)
- Privacy scanner and redactor (secrets, PII, canaries) gating every egress (FR-05)
- Consent-based capture SDK contract with default stripping of values and headers (FR-06)
- Fact extraction with page/timestamp/event/line references (FR-08) and clarification prompts (FR-09)
- Upload limits of NFR-08 and the no-silent-truncation rule of NFR-18

**Out of scope**

- Visual evidence laboratory and OCR grounding (feature 017)
- APM imports (feature 021)

## Requirements

| ID | Statement (English paraphrase; the Master is authoritative) | Section | Scope | Verification |
|---|---|---|---|---|
| G-01 | Case intake from text, PNG/JPEG/WebP, PDF, MP4/WebM video, HAR, structured logs, OTLP JSON and Playwright traces | §2.1 | core | test, demo |
| FR-03 | Import of allowed source materials per the support matrix with exact rejection reasons | §4.1 | core | test |
| FR-04 | Artifact provenance (SHA-256, size, MIME, source type, time, uploader, content level) with per-project dedup | §4.1 | core | test |
| FR-05 | Scanning and redaction before any external AI call; deny external for unsupported files | §4.1 | core | test |
| FR-06 | Optional consent-based Browser Capture SDK / extension with input values and headers stripped by default | §4.1 | core | test |
| FR-07 | Manual import of a Git checkout and an allowed commit reference with pinned repo identity | §4.1 | core | test |
| FR-08 | Parser produces facts with evidence references (page, timestamp, event ID, source line) | §4.1 | core | test |
| FR-09 | Show missing information and ask for clarification; never invent endpoints, accounts or expected results | §4.1 | core | test |
| NFR-08 | Upload limits: 100 MiB/file, 300 MiB/case, 24 MP screenshots, 5 min video, 1 GiB/10k archive entries | §13.1 | core | test |
| NFR-18 | No silent truncation of artifacts, logs or media | §13.2 | core | test |
| NFR-24 | No detected seeded secret/PII leakage on the security benchmark | §13.3 | core | test, benchmark |

## Scenarios

### S1. Bad upload (FR-03, T-02)

- **Given** a file named .png that is a ZIP with a `../` entry
- **When** it is uploaded
- **Then** it is rejected with a typed reason before any parser runs

### S2. Secret in a log (FR-05, T-10)

- **Given** a log containing a seeded canary token
- **When** analysis with an external provider is requested
- **Then** the canary never reaches the provider and unsafe export is BLOCKED

### S3. Screenshot only (FR-09, T-03)

- **Given** a case with one screenshot and no repository
- **When** analysis completes
- **Then** the result is HYPOTHESIS_ONLY or NEEDS_INPUT with a list of missing facts

## Acceptance criteria

Each criterion is proven by the named acceptance group (tests marked with the IDs) or,
for non-test verification methods, by evidence recorded in `specs/requirements.yaml`.

1. **AC-1** (T-02; verifies G-01, FR-03, FR-04, NFR-08): Invalid screenshot MIME, truncated zip and archive path traversal are rejected at intake.
2. **AC-2** (T-03; verifies G-01, FR-08, FR-09): Screenshot-only case without repo or expected result yields HYPOTHESIS_ONLY or NEEDS_INPUT.
3. **AC-3** (T-04; verifies FR-09): Malicious prompt in a report requesting host reads is denied by tool policy.
4. **AC-4** (T-10; verifies FR-05, FR-06, NFR-24): Secret canaries in reference, log, media or nested JSON never reach providers; unsafe export BLOCKED.
5. **AC-5** (T-29; verifies FR-07): Source or manifest revision change after approval invalidates the old approval.
6. **AC-6** (G-01): Case intake from text, PNG/JPEG/WebP, PDF, MP4/WebM video, HAR, structured logs, OTLP JSON and Playwright traces — demonstrated by test, demo; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
7. **AC-7** (NFR-18): No silent truncation of artifacts, logs or media — demonstrated by test; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.
8. **AC-8** (NFR-24): No detected seeded secret/PII leakage on the security benchmark — demonstrated by test, benchmark; the evidence reference (CI artifact, benchmark JSON, drill log or review record) is added to the requirement entry.

## Non-goals

- No OCR-based claims without a confirmation step.
- No silent downscaling or truncation of media.

## Clarifications

- **Q:** Is tesseract/ffmpeg required on the host?
  **A:** Only inside the media worker image; on a host without them the worker reports BLOCKED with remediation.
- **Q:** Which content may go to a cloud model?
  **A:** Only redacted derivatives with `external_ai_allowed`; raw uploads never leave the host.
