# 0008. Bug Capsule format (`.bcz`)

* **Status:** accepted
* **Date:** 2026-12-20
* **Decision level:** D1 (public contract — breaking changes are D2)
* **Requirements:** FR-36, FR-37, FR-38, NFR-10, NFR-20, TH-06, TH-12, T-16, T-17, T-32

## Context

A verified reproduction must be portable, inspectable without executing anything, tamper-evident and
replayable without BugClone's control plane or any model.

## Decision

* A capsule is a deterministic ZIP archive with extension `.bcz` containing the directory layout of
  Master §11.1, a `manifest.json` (`CapsuleManifest`, schema `schemas/capsule.v1.json`) and
  `checksums.sha256`.
* Every file entry has a safe relative POSIX path (no absolute paths, no `..`, no drive letters),
  size and SHA-256; inspection verifies all hashes before any use (T-16).
* Optional signature over the manifest (`BUGCLONE_SIGNING_KEY_FILE`); unsigned capsules are marked.
* Source modes: `SOURCE_INCLUDED` (snapshot inside, offline replay with cached dependencies) and
  `SOURCE_REFERENCE` (repository identity + commit; replay refuses without the approved source, T-32).
* Non-source payload is capped at 250 MiB by default (NFR-10); restricted data and real secrets are
  never included.
* Replay (`bugclone replay`) runs from the capsule alone, with pinned images and no LLM (FR-37).

## Alternatives considered

| Option | Why not chosen |
|---|---|
| OCI artifact | Requires a registry; poor offline inspection. |
| tar.gz | No random access; ZIP tooling is universal on Windows. |

## Consequences

The manifest is versioned (`capsule.v1`); readers reject unknown major versions with an actionable
error instead of guessing (NFR-20).

## Verification

Tamper and traversal fixtures, fresh-clone replay end-to-end (T-17), drift check of
`schemas/capsule.v1.json`. Format reference: [docs/capsule-format.md](../capsule-format.md).
