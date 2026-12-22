# Decision register and open contract gaps

This register records decisions taken while turning the Master specification
(`technical-specification.md`, revision 2.2-draft) into SDD artifacts, and the contract gaps that
must be closed by the owning packages. Levels follow Master §20.7: **D0** editorial, **D1** technical
choice inside the requirements, **D2** change of scope, threshold, privacy, license or public
contract (maintainer approval required), **D3** contradiction or impossibility (blocker).

Long-lived architectural decisions are written as ADRs in [`docs/adr/`](../adr/README.md).

## Decisions

| ID | Level | Decision | Rationale | Reference |
|---|---|---|---|---|
| DEC-001 | D1 | `specs/requirements.yaml` and `specs/traceability.yaml` live next to the feature specs in `specs/` instead of `docs/specifications/`. | Keeps the machine-readable indexes with the specs they reference; `docs/specifications/` keeps the Master and its revision manifest. | Master §20.3, §20.4 |
| DEC-002 | D1 | The Master digest is SHA-256 over UTF-8 bytes with CRLF normalized to LF. | Git checkouts on Windows may convert line endings; the digest must be platform-independent. | [revision-manifest.json](revision-manifest.json) |
| DEC-003 | D1 | Revision 2.2-draft is baselined with `approved: false`. `spec-check` warns, `spec-release-check` fails until a maintainer approves. | SDD-01: a draft is never treated as approved by itself. | SDD-01 |
| DEC-004 | D1 | Scope `core` = G, FR, NFR, T, TH and SDD (except SDD-11); scope `full` = FP, FT, BD, DT and SDD-11. | Core is stages 0-17 (§1-18); the full product adds stages 18-29 (§19, §21); SDD-11 is a stage 29 gate. | Master §16, §19, §21 |
| DEC-005 | D1 | Feature groups follow the §16.3 matrix, the §19.6 stage traces and the §21.11 discovery feature names; NFR and TH get dedicated features (014, 015) so every ID has an owner. | SDD-02 requires 100% mapping to a feature spec. | Master §16.3, §19.6, §21.11 |
| DEC-006 | D1 | Tests are linked to requirements statically: `@pytest.mark.req("ID", ...)` with literal arguments, `// req: ID` in Rust, `[ID]` in TypeScript test titles. | Allows `check_traceability.py` to work without importing or executing test code. | SDD-02, SDD-08 |
| DEC-007 | D1 | A test-verified requirement counts as covered when one of its acceptance groups (T/FT/DT) has a test; the report distinguishes direct coverage from coverage via acceptance. | Acceptance groups are the verification unit of §14.4, §19.7 and §21.9. | Master §20.4 |
| DEC-008 | D1 | On hosts where Windows Application Control blocks console-script launchers (`pytest.exe`), tests run as `uv run python -m pytest`. | Observed on the reference host (os error 4551); see ADR 0010. | ADR 0010 |
| DEC-009 | D1 | Local compose binds every published port to 127.0.0.1 and mounts the Docker socket only into the worker. | Trusted-local mode; remote access requires the team overlay with TLS (Caddy) and OIDC. | NFR-25, TH-03, ADR 0004 |
| DEC-010 | D1 | The Helm chart does not run sandboxes inside the cluster. The worker targets a dedicated runner host through `DOCKER_HOST` (TLS); a Kubernetes-native sandbox executor is not implemented and is reported as unsupported. | Privileged pods or a mounted node socket would break the restricted PodSecurity baseline. | FP-26, ADR 0004 |
| DEC-011 | D1 | Temporal in the team overlay uses `temporalio/auto-setup` (pinned) with a dedicated PostgreSQL. Production operators may replace it with a managed or Helm-deployed Temporal cluster. | Smallest reproducible team setup; the image is documented as development-grade upstream. | ADR 0003 |
| DEC-012 | D1 | Container base images and GitHub Actions are pinned (image tags with patch versions, actions by commit SHA). Dependabot proposes updates. | NFR-26 supply chain; "never latest". | NFR-26, TH-10 |
| DEC-013 | D1 | Grafana dashboards and Prometheus alert rules reference the metric names listed in `docs/operator-guide.md`; services must emit them through OpenTelemetry. | The metric contract is not yet in `packages/domain` (see gap GAP-03). | FR-44 |
| DEC-014 | D1 | The benchmark repository structure of Master §14.2 (`benchmarks/cases/<id>/`) is realised as versioned suites: `benchmarks/suites/<suite>/suite.yaml` lists the cases, which reference the fictional demo apps under `examples/` (bugged and known-good revisions, Docker setup, fixtures) and carry their expected oracle (`oracles/`), public evidence (`evidence/`), labeled failure signature, negative control and dataset licence. The SDD tooling (`speclib.REPO_MAP`, `check_contract_drift.py`, `review_scan.py`, `check_traceability.py`) and `specs/traceability.yaml` use `benchmarks/suites`. Recorded by an automated agent (wave 4); a maintainer confirms or reverts it. | The four demo apps are shared by many cases; one directory per case would duplicate them. Every per-case item the Master lists is still present and validated (`python -m bugclone_bench validate`). | Master §14.2, §14.3, FP-29 |
| DEC-015 | D1 | The Helm chart may run sandboxes inside the cluster: `worker.runner.mode=kubernetes` (opt-in; `remoteDocker` stays the default) wires `KubernetesRunner` into the worker. The worker uses a namespaced ServiceAccount: its cluster-wide rights end at its own `bc-*` namespaces and a per-namespace binding of the sandbox ClusterRole. A ValidatingAdmissionPolicy and an expiring projected token back it. Hardened means a gVisor RuntimeClass, with no fallback (ADR 0015). Recorded by an automated agent; a maintainer confirms or reverts it. If confirmed, it narrows DEC-010 to the `remoteDocker` mode. | FP-26 cluster execution and the §19.7 targets are measured through the product API. It uses no privileged pods and no node socket, so the restricted baseline of the product pods is unchanged. | FP-26, §19.7, ADR 0015, ADR 0004 |

## Contract gaps

Gaps are requests to the owning package; they are not resolved here.

| ID | Owner | Gap | Impact | Proposed resolution | Status |
|---|---|---|---|---|---|
| GAP-01 | packages/domain | `OracleSpec` accepts shorthand string value references (`response.get_order.shipped`) through a before-validator, but the exported JSON Schema only allows the object form. | YAML oracles valid for the model fail schema-only validation by third-party tools. | Export a `oneOf` with the shorthand pattern, or document that schema validation applies to the normalized form. `check_contract_drift.py` validates the normalized dump meanwhile. | Resolved 2026-12-20: the `compare` check's `left`/`right` publish `ValueRef | string | number | boolean | null` as their input schema; `test_published_oracle_schema_accepts_the_authored_shorthand` validates the demo oracles as written. |
| GAP-02 | apps/web | The web image needs Next.js `output: "standalone"`. | Without it the Dockerfile falls back to `next start` with full `node_modules`. | Set `output: "standalone"` in `apps/web/next.config.*`. | Resolved: `apps/web/next.config.*` sets `output: "standalone"`. |
| GAP-03 | apps/api, workers/orchestrator, workers/runner-launcher | Dashboards and alerts use the Master §12.4 metric list with a `bugclone_` prefix (`bugclone_runs_total{outcome,profile}`, `bugclone_run_duration_seconds`, `bugclone_oracle_runs_total{outcome}`, `bugclone_queue_depth`, `bugclone_active_sandboxes`, `bugclone_cleanup_failures_total`, `bugclone_sandbox_denials_total{rule}`, `bugclone_model_tokens_total{direction}`, `bugclone_worker_heartbeat_age_seconds{worker_id}`); no shared metrics contract defines these names and labels yet. | Dashboards and alerts stay empty until services emit the same names. | Add a metrics contract module in `packages/domain` and emit through the OTel SDK with these names. | Resolved in the services: the API and worker emit these names (`apps/api/.../metrics.py`, `workers/orchestrator/.../metrics.py`), checked by `tests/e2e/test_observability_e2e.py`; the names are not yet a module of `packages/domain`. |
| GAP-04 | mcp/server | The container needs a Streamable HTTP entry point: `python -m bugclone_mcp serve --transport streamable-http --host 0.0.0.0 --port 7462`. | The MCP image command assumes this CLI. | Provide the entry point with the same flags (guide §4). | Resolved: `python -m bugclone_mcp serve --transport streamable-http` exists. |
| GAP-05 | apps/api, migrations | Compose and Helm run `alembic -c migrations/alembic.ini upgrade head`; the Alembic configuration location must match. | Migration job fails if the path differs. | Keep `migrations/alembic.ini` or update the infra command. | Resolved: `migrations/alembic.ini` is the configured location. |
| GAP-06 | root (integrator) | `AGENTS.md` (SDD-06) and `README.md` are root files owned by the integrator; the proposed `AGENTS.md` content is in [`.specify/memory/agents.md`](../../.specify/memory/agents.md). | `spec-check` warns until `AGENTS.md` exists. | Copy the proposed content to the repository root. | Resolved: `AGENTS.md` and `README.md` are in the repository root. |
| GAP-07 | root (integrator) | The `justfile` runs `uv run pytest`, which Application Control blocks on the reference Windows host. | `just test` fails on that host. | Use `uv run python -m pytest` in recipes (ADR 0010). | Resolved: every `justfile` recipe uses `uv run python -m pytest`. |

## Change log

| Date | Change |
|---|---|
| 2026-12-20 | Initial register for revision 2.2-draft. |
| 2026-12-20 | DEC-014 (benchmark suites layout) added by the wave-4 bench-docs agent. |
| 2026-12-20 | Status column for the contract gaps; GAP-01 to GAP-07 resolved (integration after wave 4). |
| 2026-12-22 | DEC-015 (Kubernetes sandbox mode of the Helm worker, ADR 0015 proposed) added by an automated agent; awaiting maintainer confirmation. |
