# Security policy

BugClone executes untrusted application code in sandboxes and processes evidence that may contain
secrets. We take vulnerabilities seriously and appreciate responsible disclosure.

## Supported versions

| Version | Supported |
|---|---|
| 1.0.x | Yes |
| 0.9.x (release candidate) and earlier pre-releases | No |

From 1.0 on, the latest minor release and the previous one receive security fixes. The
[support policy](docs/support-policy.md) describes versioning, deprecation and the
[compatibility matrix](docs/compatibility-matrix.md) that a supported installation runs on.

## Reporting a vulnerability

**Do not open a public issue, discussion or pull request for a vulnerability.**

Report it privately through GitHub's "Report a vulnerability" button (private security advisory) on
the BugClone repository. Include:

* the affected version and deployment mode (local, team Compose, Helm, CI action);
* a description of the issue and its impact;
* minimal reproduction steps or a proof of concept using **synthetic data only**;
* any suggested mitigation.

Never include real credentials, tokens, customer data or private source code. If a reproduction
needs a Bug Capsule, build it from a synthetic example.

## What to expect

* Acknowledgement within 3 business days.
* An initial assessment (severity, affected versions) within 10 business days.
* Coordinated disclosure: we agree on a publication date with you, normally within 90 days of the
  report, earlier if a fix is available. We credit reporters who wish to be named.

## Scope

In scope — anything that breaks the guarantees in the [security model](docs/security-model.md), for
example:

* sandbox escape, access to the Docker socket, host filesystem or control-plane network from a
  sandbox;
* bypassing the launch policy (privileged mode, host mounts, egress);
* cross-project access to cases, artifacts, events or capsules;
* secrets or personal data surviving sanitization into exports, model requests, logs, metrics or
  traces;
* approval bypass, replay of consumed approvals, or agents deciding approvals;
* archive traversal or decompression bombs in uploads or capsules;
* authentication or authorization flaws in the API, Web UI or MCP server.

Out of scope:

* the documented risk of the local trusted profile (the worker controls the local Docker daemon by
  design);
* vulnerabilities in the application under test or in third-party images you configure;
* findings that require an already compromised host, Docker daemon or administrator account;
* missing hardening that is already documented as a limitation.

## Accepted dependency advisories

The security-audit workflow fails on every known advisory in the locked dependencies, except one listed
in a time-limited exception file. An exception names the advisory, the exact package version, an
expiry date (at most about 30 days ahead), the reason and the mitigation; it stops applying on expiry,
as soon as a fixed version is published, or when the locked version changes
(`scripts/dev/pip_audit_gate.py`).

| Advisory | Package | Accepted until | Why | Mitigation |
|---|---|---|---|---|
| CVE-2026-137940 / GHSA-rr9w-vmjp-9cg9 | pillow 13.0.0 | 2027-01-22 | Accepted on the repository owner's instruction of 2026-12-23 pending an upstream fix; no patched release on PyPI | No product code uses `PIL.ImageMath`, the only affected API; a contract test fails if any product source starts to use it |

Exceptions live in [`security/pip-audit-exceptions.toml`](security/pip-audit-exceptions.toml) and are
listed in [known limitations](docs/known-limitations.md#security-and-licensing).

## Safe harbour

We will not pursue legal action for good-faith research that respects this policy, uses only
systems you own or are authorized to test, avoids privacy violations and service disruption, and
gives us reasonable time to fix the issue before disclosure.
