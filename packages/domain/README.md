# bugclone-domain

Shared, versioned contracts for every BugClone component:

* `enums`: stable enumerations (roles, scopes, statuses, verdicts, approvals, exit codes).
* `models.*`: typed Pydantic contracts. CaseSpec v1, AppSpec v1 / LaunchManifest (with optional
  synthetic-actor `auth` and `shared_env`), OracleSpec / TestPlan / ExecutionReceipt / OracleResult,
  the browser-runner file contract (`models.browser`: UiPlan, BrowserProfile, UiResult
  `bugclone.ui-result.v1`), the dataset IR and predicate DSL, the Rust engine JSONL protocol, the
  capsule manifest, approvals, evidence, discovery, platform (adapters, stores, events and event
  bindings, devices), upload validation (`models.media`), the model-provider contract, project policy
  and the REST API DTOs.
* `compile.compile_executable_plan`: deterministic OracleSpec → ExecutablePlan compiler.
* `state`: run and discovery-campaign state machines (terminal immutability).
* `protocols`: signature-level interfaces (ArtifactStore, InternalArtifactStore, Runner,
  OracleEvaluator, AppAdapter, ModelProvider…).
* `canonical`: canonical JSON + `sha256:` hashing used for spec/scope/manifest hashes.
* `schemas`: exports JSON Schemas to `/schemas` (`--check` detects drift).

Execution specs forbid unknown fields; response DTOs are lenient for additive compatibility.

## Development

```bash
uv run python -m bugclone_domain.schemas --out schemas          # regenerate /schemas
uv run python -m bugclone_domain.schemas --out schemas --check  # drift check
uv run python -m mypy packages/domain/src                       # strict
uv run python -m pytest -q packages/domain tests/contract
```

After a schema change, also regenerate the TypeScript SDK types
(`pnpm --filter @bugclone/sdk generate:types`).

## Decisions

1. **Additive fields stay off the wire while they hold their default.** Fields added after a model
   was published (0.9: `ForeignKey.origin`, `CheckConstraint.enforced`, `UploadLimits.max_pdf_pages`,
   `UiObservation.value/count/selector`, `CaptureEvent.duration_ms/message`, `AppSpec.auth/shared_env`,
   `LaunchManifest.auth/shared_env`) use `Field(exclude_if=...)` with the helpers `omit_none`,
   `omit_empty` and `omit_equal(default)` from `models.common`. A document that does not use them
   serializes to exactly the bytes it had before. So `content_hash` / `schema_hash` values, approval
   scope hashes and golden hashes in other packages stay stable, and strict readers that predate the
   field keep accepting it. `tests/test_additive_wire.py` pins the pre-0.9 hashes. This needs
   `pydantic>=2.12`. A wrap `model_serializer` was rejected because it erases the serialization
   JSON schema that FastAPI publishes.
2. **ColumnDefaultMeta is a typed view, not a new field.** `Column.default_literal` stays `Any` (the
   engine and existing producers write plain dicts). `ColumnDefaultMeta` documents and validates the
   adapter conventions (identity + sequence, `nextval` sequence, MySQL `auto_increment`, SQLite
   `rowid_alias` + `autoincrement`, expression text). `Column.default_meta()` parses them, and
   `ColumnDefaultMeta.to_literal()` produces the same compact dict.
3. **ApprovalType additions.** `PUBLISH_CHECK_RUN` and `PUBLISH_CHAT` are single-use, like
   `PUBLISH_ISSUE`, because each one publishes once. `FETCH_ATTACHMENT` is reusable within its scope.
   Values are upper-case like every existing member.
4. **InternalArtifactStore is a separate protocol.** It extends `ArtifactStore` with `put_bytes`,
   `read_bytes`, `local_path` and `delete` (guide §6 signatures). `ArtifactStore` itself is
   unchanged, so principal-facing code cannot reach raw bytes through the narrow protocol.
5. **UploadValidation keeps two codes.** `code` is the coarse class the API maps to HTTP
   (`invalid`→422 `VALIDATION_FAILED`, `unsupported_media`→415, `too_large`→413). It is cleared for
   accepted uploads, and a rejection without a code is `invalid`. `reason_code` holds the producer's
   fine-grained reason (`decoder_timeout`, `path_traversal`, …).
6. **Browser-runner contract strictness.** Plan items, actions, the browser profile, actor
   credentials and the observations that become `ExecutionReceipt.ui` reject unknown fields. The
   `UiPlan`/`UiResult` envelopes and the diagnostic records (`sessions`, `details`,
   `console_errors`, `failed_requests`, `dialogs`) ignore them, so the runner can add metadata. The
   minimal guide form (`observations`, `infra.browser_available`, `screenshots`) validates. Actor
   credentials are excluded from `repr`.
7. **AppSpec auth.** `AuthSpec`/`TokenIssueCommand` mirror the adapter-SDK manifest. They add `env`
   for non-secret literal flags of the issue command only (e.g. `APP_TEST_MODE=1`); keys must match
   the env-key pattern, and values may not contain line breaks or NUL. `SharedEnvKey` declares one
   injected value shared by several services (`synthetic`, or a `database_url` derived from a
   `target_database` service). Every listed service must also list the key in `env_keys`.
8. **Shared API schemas.** `schemas.api_schemas()` now also exports `ErrorEnvelope`, `ErrorBody`,
   `ErrorCode` (an enum, rendered through a `TypeAdapter`), `ApprovalDecision` and `Page` (rendered
   from `Page[Any]` with title/`$id` `Page`, since JSON Schema cannot carry the type parameter).
9. **FindingReproduceOut.status is an open string** (`QUEUED` | `WAITING_APPROVAL` | `DEDUPLICATED`,
   default `QUEUED`) until the producing endpoint ships. `AuditExportOut.status` is a closed literal
   (`QUEUED`, `RUNNING`, `COMPLETED`, `FAILED`). `WebhookAck.status` defaults to `accepted`, so a
   provider-specific response body (Slack `{"ok": true}`, URL-verification challenges) parses as
   accepted.
10. **SeedPlan semantics** are documented on the model: `load_order` is a list of ordered phases (table
    names or `<kind>:<ref>` steps such as `schema_sql:schema.sql`, then `fixture:<artifact>`).
    `deferred=True` hands table ordering to the datastore adapter at load time.

11. **Wave-3 (0.10) API DTO additions are plain optional fields.** `FixProposalOut` (`PENDING`/`FAILED`,
    `files_artifact_id`, `max_context_files`, `created_at`, `finished_at`), `ArtifactScan.gate`,
    `AnalysisOut.status`, `WebhookAck.accepted` and `ExperimentOut.project_id/kind/attempts/finished_at`
    are response-only DTOs: no content hash covers them and every reader is lenient, and the API already
    emitted most of these keys from local copies. So they serialize normally (also as `null`) and the
    API's wire output stays byte-compatible. `ProjectPolicy.data_governance` is part of a hashed,
    pinned document and therefore uses `exclude_if=omit_none` (Decision 1).
    `PullRequestCreate`, `PublicationOut` and `AdapterValidationOut` move from the API into the domain
    with the same fields. `PullRequestCreate` carries the git-ref and `base != head_branch` validation
    itself (the same expressions as `bugclone_integrations.PullRequestTarget`).
12. **Data governance (FP-32, FT-23).** `DataGovernancePolicy` (`ProjectPolicy.data_governance`) holds
    the per-project data policy:
    - column classification `public < internal < sensitive < secret` (`FieldLevel`, `store`/`table`
      may be `*`; when several entries match, the most restrictive level wins);
    - masked views per role (`DEFAULT_MASKED_VIEWS`: owner up to `sensitive`, developer and reviewer
      up to `internal`, operator and agent `public`; a view can never reveal `secret`);
    - the classifications whose downloads need a single-use `DOWNLOAD_ARTIFACT` approval;
    - `secret_upload_action` (`restrict` | `reject`) for uploads whose scan finds `SECRET_FINDING_KINDS`.

    A missing `data_governance` keeps the 0.9 behaviour: no masking and no download approvals.
    `MaskedArtifactViewOut`, `RetentionRunCreate`/`RetentionRunOut` and `DeletionManifest` are the
    matching REST DTOs. `RetentionRunOut.remaining_due` counts due artifacts left for the next run (one
    run deletes at most a batch); `DeletionManifest.notes` states what deletion does not cover (no
    search index exists; audit events are kept for the hash chain).
13. **`RunResume`** (`reason`, at most 500 characters, strict) is the body of `POST /runs/{id}/resume`
    for runs in `WAITING_INPUT`; the API answers with the existing `RunOut` and only queues
    `run.resume`.

## Contract gaps

Consumers still need to adopt these 0.9 additions (the shared contract is ready; they are listed
again in the wave-2 report):

- `packages/engine-rs` (`crates/protocol`) deserializes `Column`, `ForeignKey` and `CheckConstraint`
  with `deny_unknown_fields`. Documents that set `origin` ≠ `declared` or `enforced = false` are
  rejected by the engine until it adds `#[serde(default)]` fields for them. Documents that do not use
  the new values are unaffected (see Decision 1).
- `packages/browser-runner`: `UI_OBSERVATION_KEYS` / `UiObservation` must add `value`, `count` and
  `selector`; its contract-drift test compares the key list with the schema exactly.
- `apps/web`: `src/lib/api/types.gen.ts` must be regenerated (`pnpm --filter @bugclone/web gen:types`)
  from the new `/schemas/api` files.
- `apps/api` now uses the shared `MeOut`, `AuditExportOut`, `FixProposalOut`, `PullRequestCreate`,
  `PublicationOut`, `AdapterValidationOut`, `WebhookAck`, `InternalArtifactStore` and
  `UploadValidation` (wave 3).
- `packages/sdk-typescript` (`pnpm --filter @bugclone/sdk generate:types`) and `apps/web`
  (`pnpm --filter @bugclone/web gen:types`) must regenerate their types from the 0.10 `/schemas/api`
  files (new DTOs, `ApprovalType.DOWNLOAD_ARTIFACT`, `ProjectPolicy.data_governance`).
- `packages/adapter-sdk` (`AuthSpec`, `TokenIssueCommand`), `workers/runner-launcher`
  (`EventPlanBinding`, `HttpEventTransport`; copy `auth`/`shared_env` into the LaunchManifest),
  `adapters/datastores` (`ForeignKey.origin`, `CheckConstraint.enforced`, `ColumnDefaultMeta`,
  `errors.UnsupportedConstraintError`), `packages/privacy` (`FindingKind.BANK_ACCOUNT` /
  `NATIONAL_ID`), `apps/capture-extension` (`ArtifactRole.DOM_SNAPSHOT` / `NETWORK_LOG`,
  `CaptureEvent.duration_ms` / `message`), `workers/media-worker` (`UploadLimits.max_pdf_pages`,
  `UploadValidation`) and `adapters/integrations` (new `ApprovalType` members) still use local
  equivalents.

## Known limitations

- `Column.default_literal` remains untyped on the wire (`Any`), for engine compatibility. Malformed
  metadata surfaces only when `Column.default_meta()` is called.
- `exclude_if` omission applies to serialization only. The JSON schemas still list the new
  properties with their defaults, which is the intended additive contract.
- `FindingReproduceOut.status` is not an enum yet (Decision 9).
- `UiObservation.value` is not length-bounded by the domain; the runner bounds and masks it
  (`max_text_chars`, passwords reported as `[masked]`).
