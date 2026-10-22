# Security model

BugClone runs code you do not fully control (the application under test, its build steps and the
tests BugClone generates) and handles evidence that may contain secrets or personal data. Security
is therefore part of the core function. This page explains the trust boundaries, the threats
BugClone is designed against (Master §9, TH-01–TH-17), and — just as important — what it does not
promise.

BugClone does not claim to make you "compliant" with any regulation, and it does not guarantee
that no sensitive data can leak. Redaction is best effort; every report states what was checked,
which boundary applied and what remained out of scope.

To report a vulnerability, follow [SECURITY.md](../SECURITY.md).

## Trust boundaries

| Zone | Allowed material | Who has access |
|---|---|---|
| Control plane (API, workers, database) | Metadata, sanitized plans, authorization, policy, status | Authenticated API and workers with limited tokens |
| Restricted intake | Raw screenshots and logs, approved original snapshots | The local sanitizer and explicitly permitted operators; no agent or external access by default |
| Target sandbox | Application code, synthetic fixtures, approved ephemeral baseline | The runner and test adapters; no control-plane credentials, no host filesystem |
| AI boundary | Sanitized context with evidence references and metadata | The model provider allowed by policy; original secrets never |
| Export boundary | Sanitized fixtures, tests, evidence and the manifest | Approved project members via signed, short-lived downloads |

## Threats and mitigations

| ID | Threat | Mitigation |
|---|---|---|
| TH-01 | Prompt injection in reports, issues, pages or logs | All evidence is untrusted data. Only typed, approved actions can execute; text cannot become a command. |
| TH-02 | Repository scripts, Dockerfiles and install steps run arbitrary code | Builds run in their own constrained sandbox with the same isolation as tests: no host sockets, SSH keys, Git or registry credentials, no host mounts; the build context excludes `.git`, `.env` and secret references; egress only to an approved dependency proxy. |
| TH-03 | Docker daemon privilege escalation | The Docker socket is never given to the target, the API or any model-facing component. Launch requests pass an allowlist compiler that rejects privileged mode, host mounts, the socket, host networking and added capabilities. |
| TH-04 | Exfiltration through network, SSRF, HAR replay or URLs | Sandboxes have no egress by default. Allowed destinations are explicit; private, link-local and metadata addresses are rejected unless they are sandbox-local; redirects are revalidated. Production targets are never allowed. |
| TH-05 | Secrets in screenshots, logs, URLs, traces, nested JSON or archives | Local sanitizer with media and schema validators, secret and PII detectors, canary tests and human preview. Unknown or incompletely sanitized content is denied. |
| TH-06 | Archive traversal, zip bombs, malformed documents | Canonical paths, jailed extraction, no symlinks, hard links or device entries, expansion limits before decoding. |
| TH-07 | Cross-project leaks through IDs, the artifact store, SSE or caches | Every query, object and stream is project-scoped; inaccessible resources answer 404; multi-tenant integration tests. |
| TH-08 | Tests reaching real third-party services | Synthetic credentials only, HTTP mocks and sandbox routing; unknown external sinks are blocked. |
| TH-09 | Resource exhaustion by processes or models | cgroup limits on CPU, memory, PIDs, time and disk; admission control; budget reservations; an orphan reaper. |
| TH-10 | Supply chain: malicious dependencies, release tampering | Lockfiles, pinned images, dependency review, vulnerability audit, SBOM, pinned CI actions, signed releases. |
| TH-11 | Reuse of stale approvals or credentials | Approvals bind project, case, plan hash, action, actor and expiry; write and export approvals are single-use. |
| TH-12 | Fake evidence or tampered capsules | Manifest digests and optional Ed25519 signatures, recomputed on import; verification always runs in fresh environments. |
| TH-13 | Secrets in telemetry and error logs | Redaction before export, no raw prompts, headers or values, bounded metric labels; canary tests check logs, metrics and traces. |
| TH-14 | Cleanup failures leaving data behind | TTLs, a reaper, orphan scans, retention jobs and explicit reporting of what was deleted. |
| TH-15 | An insecure remote MCP endpoint | TLS, issuer and audience validation, scoped rights, Origin checks, rate limits; no anonymous remote access. |
| TH-16 | Policy bypass through generated SQL or tests | SQL is checked against schema and AST restrictions and only runs against the disposable target database; reference access is read-only; host commands are denied. |
| TH-17 | Mistaking AI confidence for proof | Verdicts come only from oracle observations in fresh sandboxes with a negative control; a model can never produce `VERIFIED_REPRODUCTION`. |

## Sandbox isolation

Each run provisions fresh containers named `bc-<runtime id>` on an **internal** Docker network
created for that run. Containers drop all capabilities, run without privilege escalation, with
read-only root filesystems where the image allows it, resource limits and a time-to-live. They
carry `org.bugclone.*` labels so the reaper can find orphans after a crash.

Ordinary Docker is **not** a secure multi-tenant sandbox. Profiles:

* `local_trusted` — Docker runtime on your workstation, for your own code (see below).
* `hardened` — gVisor (`runsc`) or a dedicated virtual machine. If the hardened runtime cannot
  start, the run is denied. BugClone never falls back to a weaker profile silently; changing the
  profile is a `CHANGE_ISOLATION_PROFILE` approval.
* `cluster` — dedicated runner hosts for team deployments, separated from the control plane and
  partitioned by project or trust class.

gVisor reduces the kernel attack surface; it does not replace host hardening, updates or the
control-plane policy.

### Local trusted profile

In the local single-user stack the worker controls your Docker daemon through its socket, which is
equivalent to root on that machine. This is acceptable only because:

* only the worker receives the socket — never the API, the Web UI, the MCP server or a sandbox;
* all ports bind to 127.0.0.1;
* the worker runs as an unprivileged user with all capabilities dropped and `no-new-privileges`.

Do not use the local profile for unknown repositories. Use the hardened profile on a dedicated VM,
or a team deployment with a separate runner host.

## Privacy and data handling

* Uploads are quarantined, validated and scanned before anyone else sees them. Detectors cover API
  keys, passwords, connection strings, cookies, `Authorization` headers, tokens, e-mail addresses,
  phone numbers, card numbers, IP addresses, private keys, high-entropy strings and seeded canaries.
* The default data mode is `synthetic_only`. Using a reference dataset requires the
  `USE_REFERENCE_DATA` approval; values are replaced by synthetic ones that keep the failure.
  Synthetic IDs map to originals only in a local, ephemeral mapping that is never exported.
* If a failure depends on an original sensitive value, BugClone looks for a synthetic value of the
  same class (type, length, Unicode properties, boundaries, format). If none reproduces the failure,
  the result is `NEEDS_INPUT` or a restricted, local-only report — never an export of the original.
* Every exported file — schema, SQL fixtures, logs, traces, screenshots, README, tests, patches —
  passes the **privacy gate** (`PASSED`, `NEEDS_REVIEW`, `BLOCKED`). Synthetic data is not
  automatically anonymous; rare combinations can still identify a record and are flagged.
* Capsules never contain production credentials; replays receive test credentials from synthetic
  hooks.

### Retention

Defaults (configurable by the project Owner): restricted material 7 days, sanitized material 30
days, metadata and audit 90 days. Owners can delete earlier; deletion removes artifacts and
invalidates signed links, and the report lists which stores were cleaned. Backups and third-party
providers follow your own policies and are out of BugClone's scope.

### AI boundary

* The default provider is `mock`: no model calls leave the machine.
* Local providers (Ollama, OpenAI-compatible servers on your network) receive sanitized context
  only.
* External providers require the `SEND_SANITIZED_TO_PROVIDER` approval per project and receive only
  sanitized content with evidence references. Raw uploads, restricted data and secrets are never
  sent.
* Model output is structured data (hypotheses, plans, proposed oracles). It is validated against
  schemas and policy and never grants privileges or executes directly.
* Token budgets limit calls per run; usage and cost estimates are recorded.

## Approvals and escalation

Sensitive actions are typed approvals (see [Concepts](concepts.md#approvals)). The review screen
shows the actor, materials, destinations, expected effect, plan hash and expiry. CLI and MCP never
accept `approve: true` from an agent: they return `APPROVAL_REQUIRED` with a review link, and a
human with `approval:decide` decides. The local CLI supports an interactive human approval but no
non-interactive bypass.

## Telemetry

Telemetry is off by default (`BUGCLONE_TELEMETRY=off`) and nothing is ever sent to the BugClone
maintainers. With `local`, OpenTelemetry data goes only to the collector you configure; the
bundled collector configuration deletes credential-like attributes before export. Metric labels
never include case IDs, tenant names or user data.

## Out of scope

* Testing production systems or third-party websites, credential guessing, authentication bypass or
  exploitation. BugClone only works on applications and environments you are authorized to test.
* Guaranteeing root cause: `VERIFIED_REPRODUCTION` proves the same observable failure under the
  oracle, not the same underlying cause.
* Protecting a host whose Docker daemon is already compromised, or a team deployment whose
  operators disable the documented isolation.
