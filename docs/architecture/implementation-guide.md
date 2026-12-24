# BugClone implementation guide (coordination contract)

This document is binding for everyone (humans and coding agents) implementing BugClone in this
monorepo. It fixes package boundaries, public entry points, naming, ports and conventions so that
independently built parts integrate without renegotiation. The product requirements are in the
Master spec (Russian), which is maintained internally and not published; its stable requirement IDs
(G, FR, NFR, T, TH, FP, FT, BD, DT, SDD) are indexed in [`specs/requirements.yaml`](../../specs/requirements.yaml).

**Shared contracts already exist** in `packages/domain` (`bugclone_domain`). Never redefine a type
that exists there; import it. If a contract is genuinely missing, add a *local* model in your own
package and note it in your package README under "Contract gaps" so it can be promoted later.

---

## 1. Host and toolchain facts

* Dev host: Windows 11, Docker Desktop (Linux engine) running, 20 threads, 64 GB RAM.
* Python 3.12 via `uv` workspace (root `pyproject.toml`). `uv sync --all-packages` installs everything.
* Rust: `stable-x86_64-pc-windows-gnu` toolchain (no MSVC on the host). `cargo` is in
  `%USERPROFILE%\.cargo\bin` — prepend it to PATH in your shell if `cargo` is not found.
* Node 26 + `pnpm` 10 (global). TypeScript packages are pnpm workspace members (`pnpm-workspace.yaml`).
* **Windows Application Control blocks some unsigned native DLLs** (seen: hypothesis>=6.156 `_native`,
  mypy's mypyc wheels). If an import fails with `DLL load failed ... Application Control policy`,
  pin a pure-Python version or add the package to `[tool.uv] no-binary-package` and note it.
* Probed on this host (Application Control): **blocked** — SQLAlchemy 2.1 Cython extensions
  (use `sqlalchemy>=2.0.36,<2.1`, which loads fine), `temporalio` (Rust bridge; import it lazily —
  the Temporal worker runs only inside Linux containers, the host uses the local executor),
  `psycopg[binary]` (use `asyncpg` on the host; psycopg is fine inside Linux images).
  **Work** — cryptography, Pillow, asyncpg, orjson, numpy, pymongo, redis, aiokafka, mcp, boto3,
  pypdf, sqlglot (pure), uvicorn[standard], pyjwt[crypto], pydantic. Node: Next.js 16.5 (Turbopack
  build), vitest, esbuild, lightningcss and Tailwind oxide work. pnpm 10 runs dependency build
  scripts only for packages listed in `onlyBuiltDependencies` (root `pnpm-workspace.yaml`; ask the
  integrator to add one).
* Not installed on the host: tesseract, ffmpeg, Java, .NET, Android SDK, Xcode. Code that needs them
  must detect absence and return an honest typed `BLOCKED`/`unsupported` result with remediation —
  never a fake success. Inside Docker images you may install what you need.
* Docker images may be pulled/built. Use pinned tags (digest-pinning happens in release, §5.3);
  never `latest`.
* Files: UTF-8 **without BOM**, LF line endings (`.gitattributes`). PowerShell `Set-Content`/`Out-File`
  write BOMs — prefer the editor tools or Python for writing files.

## 2. Repository map and ownership

| Path | Python import / package | Responsibility |
|---|---|---|
| `packages/domain` | `bugclone_domain` | Contracts, enums, state machines, protocols, `compile_executable_plan`, JSON schema export (**done**) |
| `packages/engine-rs` | Rust crates `protocol`, `constraints`, `reducer`, `synthesis`, `bugclone-engine` (bin) | Constraint graph, SCC, closure, delta debugging, deterministic synthesis (JSONL) |
| `packages/engine-bridge` | `bugclone_engine` | Async JSONL client for the Rust binary + Python reference impl for NFR-11 comparison |
| `packages/artifact-store` | `bugclone_artifacts` | Filesystem CAS, S3-compatible store, quarantine→publish, signed download tokens |
| `packages/privacy` | `bugclone_privacy` | Secret/PII detectors, redaction, canaries, leak gate, privacy report |
| `packages/oracle` | `bugclone_oracle` | SQL guard, oracle evaluation, signature identity, verification gate, fix verdict, test renderers |
| `packages/capsule` | `bugclone_capsule` | `.bcz` build/inspect/verify/extract/sign |
| `packages/analysis` | `bugclone_analysis` | Deterministic planner, LLM-assisted planner roles, code index, injection guard, fix proposer |
| `packages/adapter-sdk` | `bugclone_adapter_sdk` | AdapterProtocol v1, registry, contract kit, plugin trust checks |
| `packages/sdk-python` | `bugclone_sdk` | Typed async + sync REST client, SSE, typed errors |
| `packages/sdk-typescript` | `@bugclone/sdk` | TS client for Node/server (types generated from `schemas/api`) |
| `packages/browser-runner` | `@bugclone/browser-runner` | Playwright executor for `UiAction`s (runs inside a Docker image) |
| `apps/api` | `bugclone_api` | FastAPI control plane, SQLAlchemy models, services, auth/RBAC, SSE, outbox |
| `migrations/` | Alembic env for `bugclone_api` | Metadata schema migrations |
| `apps/cli` | `bugclone_cli` | Typer CLI `bugclone ...` |
| `apps/web` | Next.js app | Web UI |
| `apps/capture-extension` | MV3 extension (Chromium + Firefox builds) | Opt-in capture, local redaction preview, evidence bundle export |
| `workers/runner-launcher` | `bugclone_runner` | Policy compiler, Docker sandbox runner, sandbox executor, leases, reaper, collector |
| `workers/media-worker` | `bugclone_media` | Upload validation, decoders/parsers (image, PDF, video, HAR, OTLP, logs, PW trace), observations |
| `workers/orchestrator` | `bugclone_orchestrator` | Reproduce/replay/verify-fix workflows, activities, durable local executor, Temporal worker, outbox reconciler |
| `adapters/apps` | `bugclone_adapters_apps` | App adapters: compose-generic, fastapi-postgres, node-express-postgres, django, nestjs, generic-http |
| `adapters/llm` | `bugclone_llm` | Model providers (mock/replay, Ollama, OpenAI-compatible, OpenAI, Anthropic), structured caller, egress guard |
| `adapters/datastores` | `bugclone_datastores` | PostgreSQL (core), MySQL, SQLite, MongoDB adapters: introspection, fixture rendering, reset |
| `adapters/dependencies` | `bugclone_dependencies` | HTTP virtualization, fault proxy, Redis, RabbitMQ, Kafka, WebSocket/event oracle |
| `adapters/devices` | `bugclone_devices` | Android emulator, iOS simulator, Electron adapters (preflight + drivers) |
| `adapters/integrations` | `bugclone_integrations` | GitHub, GitLab, Jira, Linear, Slack, Sentry/Jaeger/OTLP importers, webhooks |
| `packages/discovery` | `bugclone_discovery` | Autonomous discovery engine |
| `mcp/server` | `bugclone_mcp` | MCP server (stdio + Streamable HTTP), MCP Apps views |
| `benchmarks/runner` | `bugclone_bench` | BugCloneBench / DiscoveryBench runner and scoring |
| `examples/*` | — | Fictional demo apps (bugged + known-good revisions) |
| `infrastructure/*` | — | Compose profiles, runner images, Caddy, Grafana, Helm |
| `tests/{contract,integration,e2e,security,reliability}` | — | Cross-package suites |
| `docs/`, `specs/`, `scripts/spec/` | — | SDD artifacts and documentation |

Rules: one owner per folder. Do not edit another package's files; if you need a change there,
write it down in your final report. Root files (`pyproject.toml`, `justfile`, `package.json`,
`pnpm-workspace.yaml`, `README.md`) are owned by the integrator — do not edit them; the uv workspace
picks new Python packages up automatically from the globs.

## 3. Python package conventions

```
<folder>/
  pyproject.toml          # name = "bugclone-<x>", hatchling, src layout
  README.md               # purpose, public API, limitations, contract gaps
  src/bugclone_<x>/...
  tests/test_*.py         # pytest; mark tests with @pytest.mark.req("FR-..", "T-..")
```

`pyproject.toml` template:

```toml
[project]
name = "bugclone-oracle"
version = "0.9.0"
requires-python = ">=3.12"
license = "Apache-2.0"
dependencies = ["bugclone-domain", "pydantic>=2.9,<3"]

[tool.uv.sources]
bugclone-domain = { workspace = true }

[build-system]
requires = ["hatchling>=1.25"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/bugclone_oracle"]
```

* Every behavioral test carries `@pytest.mark.req(...)` with the requirement / acceptance IDs it
  proves (traceability is collected from these markers by `scripts/spec/check_traceability.py`).
  Other markers: `integration` (needs PostgreSQL/services), `docker`, `e2e`, `security`,
  `reliability`, `slow`. Tests that need Docker must be marked `docker` and skip cleanly
  (`pytest.skip`) when Docker is unavailable.
* async: `asyncio`, `httpx`, `anyio`-compatible. pytest-asyncio is in auto mode.
* Lint: `uv run ruff check <path>` and `uv run ruff format <path>` must be clean; type hints everywhere.
* No `shell=True`, no `eval`/`exec`, no string-built SQL with user values. subprocess with argv lists.
* Never log or put in exceptions: secrets, tokens, raw uploaded content, raw dataset values.
* Run tests: `uv run pytest <your folder> -q`.

## 4. Configuration, ports, local state

| Setting | Env var | Default |
|---|---|---|
| Home dir (CAS, DB, tokens, sandboxes) | `BUGCLONE_HOME` | `~/.bugclone` |
| Metadata DB | `BUGCLONE_DATABASE_URL` | `sqlite+aiosqlite:///{BUGCLONE_HOME}/bugclone.db` (lite); compose: `postgresql+asyncpg://bugclone:bugclone@metadata-db:5432/bugclone` |
| API base URL (clients) | `BUGCLONE_API_URL` | `http://127.0.0.1:7460` |
| API token (clients) | `BUGCLONE_TOKEN` or file `{BUGCLONE_HOME}/token` | bootstrap token written by `bugclone init` |
| Artifact store | `BUGCLONE_ARTIFACT_BACKEND` = `fs` \| `s3`; `BUGCLONE_S3_*` | `fs` at `{BUGCLONE_HOME}/cas` |
| Engine binary | `BUGCLONE_ENGINE_BIN` | search `target/release/bugclone-engine(.exe)`, then PATH |
| Workflow backend | `BUGCLONE_WORKFLOW_BACKEND` = `local` \| `temporal`; `BUGCLONE_TEMPORAL_ADDRESS` | `local`; compose uses `temporal` at `temporal:7233` |
| Model provider | `BUGCLONE_LLM_PROVIDER` = `mock` \| `ollama` \| `openai_compatible` \| `openai` \| `anthropic`; `BUGCLONE_LLM_BASE_URL`, `BUGCLONE_LLM_MODEL`, key via `BUGCLONE_LLM_API_KEY_REF` | `mock` (no egress) |
| Runner images | `BUGCLONE_RUNNER_IMAGE`, `BUGCLONE_BROWSER_IMAGE` | `bugclone/runner:dev`, `bugclone/browser-runner:dev` |
| Signing key for downloads | `BUGCLONE_SIGNING_KEY_FILE` | `{BUGCLONE_HOME}/signing.key` (generated) |
| OIDC (team) | `BUGCLONE_OIDC_ISSUER`, `BUGCLONE_OIDC_AUDIENCE`, `BUGCLONE_OIDC_JWKS_URL` | disabled |
| OpenTelemetry | standard `OTEL_*`; `BUGCLONE_TELEMETRY=off|local` | off |

Ports: API **7460**, Web UI **7461**, MCP Streamable HTTP **7462** (path `/mcp`), Temporal 7233,
Temporal UI 8233, Prometheus 9090, Grafana 3000 (observability profile only). Local profile binds
`127.0.0.1` only.

`{BUGCLONE_HOME}` layout: `cas/` (artifact store), `bugclone.db`, `token`, `signing.key`,
`sandboxes/<runtime_id>/` (generated compose files, plan/receipt exchange dirs), `snapshots/<sha>/`
(extracted source snapshots), `demo-repos/` (demo git repositories), `logs/`.

## 5. End-to-end data flow (Reproduce)

```
CLI/SDK/UI/MCP ──REST──> bugclone_api (FastAPI)
   POST /projects, /projects/{id}/sources (git_revision: `git archive <commit>` snapshot -> CAS, no code executed)
   POST /projects/{id}/artifacts (quarantine -> bugclone_media.validate_upload -> bugclone_privacy scan -> publish)
   POST /projects/{id}/cases, /cases/{id}/artifacts
   POST /cases/{id}/runs  -> run row (QUEUED) + outbox row (same transaction), 202
bugclone_orchestrator worker (separate process; local durable executor or Temporal)
   claims outbox -> ReproduceWorkflow(run_id):
   ingest      : observations via bugclone_media / bugclone_privacy (sanitized only)
   plan        : bugclone_analysis.analyze_case(...) -> TestPlan + AppSpec (bugclone_adapters_apps)
   approve     : LAUNCH_PLAN approval bound to hash(TestPlan)+hash(AppSpec) -> WAITING_APPROVAL until a human decides
   provision   : bugclone_runner.compile_launch_manifest -> DockerRunner.provision (isolated internal network)
   baseline    : reference fixture (approved reference dataset or generated) -> load -> execute -> bugclone_oracle.evaluate
   reduce      : bugclone_engine reduce.next_candidate loop, each candidate: reset DB + load + execute + evaluate
   synthesize  : bugclone_engine candidate.generate (targeted/mutation) -> load -> execute -> evaluate
   verify      : 3 fresh sandboxes + negative control (candidate.generate strategy=negative_control) -> aggregate_verification
   package     : bugclone_privacy.leak_gate -> bugclone_capsule build (EXPORT_CAPSULE approval for download/export)
   cleanup     : DockerRunner.cleanup on every terminal path; reaper for orphans
```

Run status/verdict rules are in `bugclone_domain.state` and §7 of the Master spec. The LLM is never
the judge: verdicts come only from `bugclone_oracle.aggregate_verification`.

## 6. Public entry points each package MUST expose

Signatures below are binding (additional helpers are fine).

### bugclone_engine (packages/engine-bridge) + Rust engine
```python
class EngineCallError(Exception): code: EngineErrorCode; message: str; details: dict
def find_engine_binary() -> str          # BUGCLONE_ENGINE_BIN, ./target/release, ./target/debug, PATH; else BackendUnavailableError w/ remediation "just build-engine"
class EngineClient:                      # async, one long-lived `bugclone-engine serve` subprocess, JSONL over stdio
    def __init__(self, binary: str | None = None, timeout_s: float = 120.0) -> None
    async def __aenter__/__aexit__; async def close(self) -> None
    async def info(self) -> EngineInfoResult
    async def validate(self, schema: DatasetSchema, fixture: Fixture) -> GraphValidateResult
    async def scc(self, schema: DatasetSchema) -> GraphSccResult
    async def closure(self, schema, fixture, roots: list[RowRef], include_children_via: list[str] = []) -> GraphClosureResult
    async def reduce_next(self, inp: ReduceNextInput) -> ReduceNextResult
    async def generate(self, inp: CandidateGenerateInput) -> CandidateGenerateResult
    async def score(self, inp: CandidateScoreInput) -> CandidateScoreResult
bugclone_engine.reference   # pure-Python closure/SCC/validate used only for NFR-11 benchmarks and property tests
```
Binary CLI: `bugclone-engine serve` (JSONL loop), `bugclone-engine once < request.json`, `bugclone-engine --version`.
Messages/IR exactly as `bugclone_domain.models.engine` / `.dataset` (JSON field `schema`, not `db_schema`).

### bugclone_artifacts
```python
class FilesystemCAS:   # implements bugclone_domain.protocols.ArtifactStore
    def __init__(self, root: Path) -> None
    async def put_quarantined(self, project_id, stream, media_type, max_bytes) -> ArtifactRef  # assigns artifact_id (uuid7); raises PAYLOAD_TOO_LARGE
    async def put_bytes(self, project_id, data: bytes, media_type, classification) -> ArtifactRef  # quarantine+publish for trusted internal outputs
    async def publish(self, artifact_id, review: ScanReceipt) -> ArtifactRef   # moves to projects/<pid>/<classification>/<sha256>
    async def get_stream(self, project_id, artifact_id, principal) -> AsyncIterator[bytes]
    async def read_bytes(self, ref: ArtifactRef) -> bytes; def local_path(self, ref) -> Path | None
    async def delete(self, ref: ArtifactRef) -> bool
class S3CAS: same interface (boto3, private bucket; works with MinIO)
def make_store(settings) -> FilesystemCAS | S3CAS
def sign_download(key: bytes, *, artifact_id, project_id, principal_id, ttl_s=300) -> str
def verify_download(key: bytes, token: str) -> DownloadClaims   # raises on expiry/tamper
```
The store owns bytes only; metadata rows live in the API DB (`artifacts` table). Dedup is per
project + classification (never across privacy levels).

### bugclone_privacy
```python
class PrivacyFinding(BaseModel): kind: FindingKind; rule: str; location: str; confidence: str; excerpt_hash: str
class ScanResult(BaseModel): findings: list[PrivacyFinding]; redacted: Any; blocked: bool
def scan_text(text: str, *, canaries: Iterable[str] = (), sensitive_values: Iterable[str] = ()) -> ScanResult
def scan_json(value: Any, **same) -> ScanResult          # nested JSON, URLs, query params, base64 blobs
def redact_headers(headers: Mapping[str,str]) -> dict[str,str]
def redact_url(url: str) -> str
def make_canary(kind: str = "token") -> str             # e.g. "bcx_canary_<hex>"
class PrivacyReport(BaseModel): gate: ExportGate; scope: str; files_scanned: list[str]; findings: list[PrivacyFinding]; notes: list[str]
def leak_gate(files: Mapping[str, bytes], *, canaries=(), sensitive_values=(), scope="listed-export-files") -> PrivacyReport
class RedactingLogFilter(logging.Filter)                 # TH-13 for logs/telemetry
```

### bugclone_media
```python
class ValidationReport(BaseModel): ok: bool; media_type: str; reason: str | None; metadata: dict; truncated: bool
def sniff_media_type(head: bytes, filename: str | None) -> str
def validate_upload(path: Path, *, declared_media_type: str | None, role: ArtifactRole, limits: UploadLimits) -> ValidationReport
def safe_extract_zip(path: Path, dest: Path, *, limits: UploadLimits) -> list[str]     # T-02 / TH-06
def parse_har(data: bytes) -> tuple[dict, list[dict]]                                    # sanitized HAR, request summaries
def parse_otlp_json(data: bytes) -> list[dict]; def parse_log(data: bytes) -> list[dict]
def parse_playwright_trace(path: Path) -> list[dict]; def parse_sentry_event(data) -> dict; def parse_jaeger(data) -> list[dict]
def extract_observations(*, case_id: str, artifact_id: str, role: ArtifactRole, path: Path, media_type: str, report_text: str | None = None) -> list[Observation]
def mask_regions(image: Path, boxes: list[tuple[float,float,float,float]], out: Path) -> Path
def compare_images(expected: Path, actual: Path, *, mask: list[tuple[float,float,float,float]] = [], out_diff: Path | None = None) -> dict
def tool_availability() -> list[CapabilityReport]     # tesseract / ffmpeg presence -> honest BLOCKED when missing
```

### bugclone_oracle
```python
def validate_select(sql: str) -> str                    # single read-only SELECT; raises PolicyDeniedError
def jsonpath_get(obj: Any, path: str) -> Any            # supported subset of bugclone_domain.models.oracle.validate_jsonpath
class DefaultOracleEvaluator:                            # implements OracleEvaluator
    async def evaluate(self, spec, receipt, reference) -> OracleResult
    def evaluate_sync(self, spec, receipt, reference, *, run_index: int = 1, is_negative_control: bool = False) -> OracleResult
def derive_signature(spec: OracleSpec, receipt: ExecutionReceipt, failed: list[AssertionResult]) -> FailureSignature
def signatures_match(observed: FailureSignature, reference: FailureSignature, policy: MatchPolicy) -> tuple[bool, list[str]]
def reference_from_result(result: OracleResult, *, run_id: str, provenance: str) -> ReferenceSignature
def aggregate_verification(results: list[OracleResult], negative_control: OracleResult | None, *, required: int = 3,
                           has_reference: bool = True, symptom_only: bool = False) -> VerificationSummary
def fix_verdict(on_patch: list[OracleResult], patch_control: OracleResult | None, baseline_still_fails: bool | None) -> FixVerdict
def render_pytest(spec: OracleSpec, *, api_base_env: str = "BUGCLONE_API_BASE") -> str      # capsule tests/test_api.py
def render_playwright(spec: OracleSpec) -> str | None                                         # capsule tests/test_ui.spec.ts
```
Verdict rules (must be unit-tested; T-11..T-15): see Master §7.1/§7.6. VERIFIED_REPRODUCTION only with
`required` independent MATCHED_FAILURE results, preconditions passing, no infra failure, matching
stable markers/operation, AND negative control PASS AND a reference signature. TIMEOUT/INFRA_ERROR are
never a match. 2/3 → FLAKY or CANDIDATE. No reference but matched symptom → SYMPTOM_REPRODUCED max.

### bugclone_runner
```python
def validate_compose_policy(compose: dict) -> PolicyDecision          # FR-11, T-05: privileged, docker.sock, host network/pid/ipc, bind mounts, cap_add, devices, security_opt, sysctls ...
def compile_launch_manifest(app: AppSpec, *, project_id: str, run_id: str, policy: ProjectPolicy,
                            granted: set[ApprovalType]) -> tuple[LaunchManifest, PolicyDecision]
class DockerRunner:                                                   # implements Runner
    def __init__(self, *, home: Path, executor_id: str = "local-docker", runner_image: str = ..., browser_image: str = ...)
    async def preflight(self) -> list[CapabilityReport]               # docker, compose v2, images, runsc (hardened)
    async def provision(self, manifest: ApprovedLaunchManifest, lease: LeaseToken, *, snapshot_dir: Path | None = None) -> RuntimeRef
    async def reset_database(self, runtime_id: str, *, schema_sql: str, service: str = "db") -> None
    async def load_fixture_sql(self, runtime_id: str, fixture_sql: str, *, service: str = "db") -> dict   # one transaction, deferred constraints
    async def introspect_postgres(self, runtime_id: str, *, service: str = "db") -> list[dict]           # catalog rows for bugclone_datastores
    async def execute(self, runtime_id: str, plan: ApprovedTestPlan, limits: ExecutionLimits) -> ExecutionReceipt
    async def execute_plan(self, runtime_id: str, plan: ExecutablePlan, *, run_id: str, candidate_hash: str | None, limits: ExecutionLimits) -> ExecutionReceipt
    async def collect_logs(self, runtime_id: str, *, max_bytes: int = 65536) -> dict[str, str]
    async def cleanup(self, runtime_id: str, reason: str) -> CleanupReceipt
    async def reap_expired(self) -> list[CleanupReceipt]
python -m bugclone_runner.sandbox_exec --plan /in/plan.json --context /in/context.json --out /out/receipt.json   # inside runner image
```
Sandbox rules: compose project `bc-<runtime8>`; network `bc-<runtime8>-net` with `internal: true`
(default-deny egress); labels `org.bugclone.runtime_id`, `org.bugclone.run_id`, `org.bugclone.project_id`,
`org.bugclone.expires_at` (epoch seconds); no published ports; no bind mounts of host paths into
target services; `cpus`, `mem_limit`, `pids_limit`, `read_only` where possible, `cap_drop: [ALL]`
for executor containers, `security_opt: [no-new-privileges:true]`. Executors (runner/browser
containers) join the sandbox network and talk to services by service name. Hardened profile requires
the `runsc` runtime; if unavailable → `PolicyDeniedError` (never a silent fallback). Builds run with
`--network none` unless `build_egress_allowed` (ENABLE_DEPENDENCY_EGRESS approval). Build contexts
exclude `.git`, `.env*`, keys.

Browser runner contract (`bugclone/browser-runner:dev`, `packages/browser-runner`):
input `/in/ui-plan.json` = `{"base_urls": {"web": "http://web:3000"}, "items": [{"phase": "...", "action_index": n, "action": <UiAction>}], "artifacts_dir": "/out/artifacts"}`;
output `/out/ui-result.json` = `{"observations": [UiObservation...], "infra": {"browser_available": bool, "errors": [...]}, "screenshots": [{"name","sha256","path"}]}`.

### bugclone_adapters_apps
```python
def list_app_adapters() -> list[AdapterManifest]; def get_app_adapter(name: str) -> AppAdapter
def detect_adapter(snapshot_dir: Path) -> str
# each adapter: async inspect(SourceRefInput) -> AppSpec ; async health_spec(AppSpec) -> HealthSpec ; async seed_plan(...)
```
App sources describe themselves with an optional `bugclone.app.yaml` (adapter, services, health paths,
schema path, OpenAPI path, synthetic accounts). Adapters fall back to auto-detection.

### bugclone_datastores
```python
class PostgresAdapter:   # implements DatastoreAdapter
    def introspection_query(self) -> str                       # catalog SELECT returning one JSON document
    def schema_from_introspection(self, rows) -> DatasetSchema # PK/FK(composite)/unique/check/default/nullable/sequence/identity/generated/enum; unsupported triggers/extensions recorded
    def render_fixture(self, schema, fixture, load_order) -> str   # INSERTs in load order, SET CONSTRAINTS ALL DEFERRED for deferrable cycles, setval for sequences
    def reset_sql(self, schema_sql: str) -> str                # DROP SCHEMA public CASCADE; CREATE SCHEMA public; <schema_sql>
def get_datastore_adapter(engine: str) -> DatastoreAdapter      # postgresql | mysql | sqlite | mongodb
```

### bugclone_llm
```python
class ProviderConfig(BaseModel): kind: Literal["mock","ollama","openai_compatible","openai","anthropic"]; base_url: str | None; model: str; api_key_ref: str | None; timeout_s: float = 60
def get_provider(config: ProviderConfig) -> ModelProvider
class MockProvider: deterministic rule-based/replay provider (CI default)
class StructuredCaller:
    def __init__(self, provider, *, policy: ProjectPolicy, case_allows_external: bool, approved_external: bool)
    async def call(self, request: SanitizedModelRequest, schema: dict, budget: BudgetLease) -> StructuredModelResult  # strict JSON-schema validation, max 2 retries, typed error classes, canary scan before egress, never switches provider
```

### bugclone_analysis
```python
async def analyze_case(*, case: CaseSpec, observations: list[Observation], app_spec: AppSpec | None,
                       openapi: dict | None, source_dir: Path | None, commit: str | None,
                       caller: StructuredCaller | None, budget: BudgetLease | None) -> tuple[AnalysisResult, TestPlan | None]
class CodeIndex: build(root: Path, commit: str | None) -> CodeIndex; search(query) -> list[CodeReference]; verify(ref) -> CodeReference
def detect_injection(text: str) -> list[str]
async def propose_fix(...) -> FixProposal   # FP-17, review-only diff
```
Deterministic planner (no LLM) must handle predicate text like `shipped <= ordered`, `status == 200`,
`total == sum(items)` against OpenAPI operations + app demo conventions; when information is missing
it returns `NEEDS_INPUT` with concrete questions (FR-09) and never invents endpoints/accounts.

### bugclone_capsule
```python
def build_capsule(*, out_dir: Path, inputs: CapsuleInputs) -> CapsuleManifest           # writes directory layout §11.1 + checksums.sha256
def write_bcz(src_dir: Path, out_path: Path) -> str                                         # deterministic zip, returns sha256
def inspect_capsule(path: Path) -> CapsuleInspection                                       # no code execution, T-16
def verify_capsule(path: Path) -> CapsuleInspection; def extract_capsule(path: Path, dest: Path) -> Path
def sign_manifest(manifest, private_key_pem: bytes, key_id: str) -> CapsuleManifest; def verify_signature(manifest, public_key_pem) -> bool
```

### bugclone_api
```python
def create_app(settings: Settings | None = None) -> FastAPI
bugclone_api.db: Base, models (all tables of Master §6.1 + §19.4 + §21.6), get_session, init_db
bugclone_api.services.*: transactional service functions used by routes AND workers:
  runs.enqueue / claim_next / transition / append_event / update_progress / reserve_usage / record_oracle_run / record_candidate / set_outcome
  activities.begin / complete / fail / get_receipt   (idempotent logical keys)
  approvals.request / decide / validate_and_consume
  artifacts.ingest_upload / store_internal / get_for_principal
  audit.record ; outbox.add / claim / mark_done
bugclone_api.auth: Principal resolution (bootstrap token, service tokens, OIDC JWT), require_scope, require_project_role
```
Workers import `bugclone_api.db` + `bugclone_api.services` directly (trusted components) — they never
call routes. `uvicorn bugclone_api.main:app --port 7460`.

### bugclone_sdk / bugclone_cli
`BugCloneClient(base_url, token)` async + `BugCloneSyncClient`; typed errors `ApprovalRequired`,
`NotFound`, `Forbidden`, `Conflict`, `ValidationFailed`, `ServerUnavailable`. CLI commands per Master §10.2,
§19.4, §21.8 with exit codes from `bugclone_domain.enums.ExitCode`; `--json` writes stable JSON to stdout,
progress to stderr.

### bugclone_orchestrator (wave 2)
`python -m bugclone_orchestrator worker` (local executor) / `... temporal-worker`; `replay_capsule(path, ...)`
used by `bugclone replay` (no API, no LLM); `verify_fix(...)`.

## 7. REST API v1 (base `/api/v1`; DTOs from `bugclone_domain.models.api`)

Error envelope `bugclone_domain.errors.ErrorEnvelope` everywhere. 404 for inaccessible resources
(never reveal cross-project existence). Mutations take `Idempotency-Key` header or body field where
listed. Cursor pagination `?limit=20&cursor=...` → `Page[T]`. Request id header `X-Request-ID`.

| Method & path | Request → Response | Permission |
|---|---|---|
| GET /healthz, GET /readyz (no prefix too) | → HealthOut / ReadyOut | none / operator |
| GET /me | → PrincipalOut + roles | any |
| POST /tokens, GET /tokens, DELETE /tokens/{id} | TokenCreate → TokenOut | owner / self |
| POST /projects, GET /projects | ProjectCreate → ProjectOut, Page[ProjectOut] | authenticated / member |
| GET, PATCH /projects/{id} (If-Match: version) | ProjectPatch → ProjectOut | member / owner |
| POST /projects/{id}/members, GET, DELETE /projects/{id}/members/{principal} | MemberSet → MemberOut | owner |
| POST /projects/{id}/sources, GET /projects/{id}/sources, GET /sources/{id} | SourceCreate → SourceOut | developer |
| POST /projects/{id}/artifacts (multipart `file`, `role`, optional `media_type`) | → ArtifactOut (QUARANTINED→VALIDATED/REJECTED) | developer |
| GET /artifacts/{id}, POST /artifacts/{id}/download-link, GET /artifacts/{id}/download?token= | → ArtifactOut / DownloadLinkOut / bytes | member (+restricted scope for RESTRICTED) |
| POST /projects/{id}/cases, GET /projects/{id}/cases?state= | CaseCreate → CaseOut | developer / member |
| GET, PATCH, DELETE /cases/{id} | CasePatch → CaseOut; DELETE → 202 + approval | member / developer / owner |
| POST /cases/{id}/artifacts, GET /cases/{id}/artifacts | CaseAttach → CaseArtifactOut | developer |
| POST /cases/{id}/analyze, GET /cases/{id}/analysis | → AnalysisOut | developer / member |
| GET /cases/{id}/observations, GET /cases/{id}/hypotheses | → Page[Observation], Page[Hypothesis] | member |
| POST /cases/{id}/plans | PlanSubmit → AnalysisOut (+LAUNCH_PLAN approval) | developer |
| POST /cases/{id}/runs | RunCreate → 202 RunOut | developer (run:write) |
| GET /runs/{id}, GET /cases/{id}/runs | → RunOut / Page[RunOut] | member |
| GET /runs/{id}/events (SSE, Last-Event-ID) and GET /runs/{id}/events?after=N (JSON) | → RunEventOut stream | member |
| POST /runs/{id}/cancel, POST /runs/{id}/retry | RunRetry → RunOut | developer |
| GET /runs/{id}/datasets, /oracle-results, /report | → DatasetOut, Page[OracleResult], ReportOut | member |
| GET /cases/{id}/approvals, GET /approvals/{id}, POST /approvals/{id}/decide | ApprovalDecision → ApprovalOut | member / human with approval:decide (never service principals) |
| POST /runs/{id}/capsules, GET /capsules/{id}, GET /capsules/{id}/manifest | CapsuleCreate → 202 CapsuleOut | export:request |
| POST /capsules/{id}/replays, POST /capsules/{id}/verify-fix | ReplayRequest / VerifyFixRequest → 202 RunOut | run:write |
| POST /integrations/github/issues/import, /publish | GithubIssueImport → CaseOut; GithubIssuePublish → ApprovalOut | integration:request |
| GET /admin/workers, GET /worker-pools, GET /worker-pools/{id}/health | → list[WorkerOut] / WorkerPoolOut | operator |
| GET /projects/{id}/audit, POST /projects/{id}/audit-exports | → Page[AuditEventOut] | reviewer/owner |
| DELETE /projects/{id} | → 202 + DELETE_PROJECT approval | owner |
| GET /capabilities, GET /adapters, POST /adapters/validate | → CapabilitiesOut, list[AdapterOut] | any / owner |
| PUT /projects/{id}/integrations/{provider}, POST .../{provider}/test, POST /integrations/{provider}/webhooks | IntegrationConfig → IntegrationOut | owner / signature |
| POST /cases/{id}/experiments, GET /experiments/{id}, POST /experiments/{id}/cancel | ExperimentCreate → ExperimentOut | developer |
| GET /cases/{id}/visual-comparison, POST /cases/{id}/fix-proposals | → VisualComparisonOut / FixProposalOut | member / developer |
| Discovery: POST/GET /projects/{id}/discovery/campaigns, GET /discovery/campaigns/{id}, POST …/{pause,resume,cancel}, GET …/coverage, …/findings, GET /discovery/findings/{id}, POST …/review, …/reproduce, GET/POST /projects/{id}/invariants, GET/POST /projects/{id}/discovery/schedules | CampaignCreate/CampaignOut, FindingOut, FindingReview, CoverageOut, InvariantCreate/InvariantOut, ScheduleCreate/ScheduleOut | discovery:read / discovery:write |

SSE event types: `bugclone_domain.enums.RunEventType`. Approval-required responses use HTTP 403 with
`error.code = APPROVAL_REQUIRED` and `details.approval_id`.

Router auto-discovery: every module in `bugclone_api/routers/` that defines `router: APIRouter` is
mounted under `/api/v1` by `create_app`. Wave-2 packages add routes by adding modules there.

## 8. Demo applications (examples/)

| Folder | Stack | Planted defect (bugged revision) | Known-good revision |
|---|---|---|---|
| `examples/demo-order-system` | FastAPI + PostgreSQL + server-rendered HTML UI (`/ui/orders/{id}`, data-testid) | `POST /orders/{id}/ship` checks only the new shipment quantity against `ordered`, not the cumulative shipped total → `shipped > ordered` (UI shows "Shipped 18 / Ordered 15"); (b) WebKit only: the ship form's WebKit fallback submits natively after its `fetch` request, so one submission ships twice (§19.8 cross-browser demo) | `patches/fix-overshipment.patch`, `patches/fix-webkit-double-submit.patch` |
| `examples/demo-api` | Node Express + PostgreSQL (API only) | `GET /invoices/{id}/total` returns HTTP 500 `TOTAL_OVERFLOW` when a line has NULL discount | patch |
| `examples/demo-data-only` | PostgreSQL schema + pytest command oracle | report query double-counts orders with >1 payment (wrong join cardinality) | patch |
| `examples/warehouse-crm` | FastAPI + PostgreSQL, roles buyer / warehouse_operator / test_admin (§21.2) | (a) allocation in two steps lets `allocated_quantity > order_quantity`; (b) re-sent `confirm_shipment` event processed twice (non-idempotent) | patch |

Each demo has `bugclone.app.yaml`, `Dockerfile`, `schema.sql`, `openapi.json` (or served),
`oracle.yaml` (approved oracle for the planted bug), `reference/` dataset generator (deterministic,
fictional data, ~1000 rows with exactly one trigger), `patches/*.patch`, and a README.
`scripts/demo/setup_demo_repos.py` creates local git repositories under `{BUGCLONE_HOME}/demo-repos/<name>`
with commit 1 = bugged and commit 2 = fixed, printing both SHAs as JSON.

## 9. Git rules for implementers

* You work on your own branch/worktree. Commit **small, atomic** commits with Conventional Commit
  messages, e.g. `feat(oracle): add verification gate`, `test(runner): deny privileged compose`.
* **Never** add `Co-Authored-By` or any AI/Claude attribution to commit messages.
* Do not commit `uv.lock`, `pnpm-lock.yaml`, `node_modules`, build outputs, `.bugclone/` or secrets.
  (`Cargo.lock` is committed by the engine owner.)
* Never push, never add remotes.
* Before your last commit run your package's tests and ruff; report what passed, what is skipped and why.
