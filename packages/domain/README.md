# bugclone-domain

Shared, versioned contracts for every BugClone component:

* `enums`: stable enumerations (roles, scopes, statuses, verdicts, approvals, exit codes).
* `models.*`: typed Pydantic contracts. CaseSpec v1, AppSpec v1 / LaunchManifest (with optional
  synthetic-actor `auth` and `shared_env`), OracleSpec / TestPlan / ExecutionReceipt / OracleResult,
  the browser-runner file contract (`models.browser`: UiPlan, BrowserProfile, UiResult
  `bugclone.ui-result.v1`), the dataset IR and predicate DSL, the Rust engine JSONL protocol, the
  capsule manifest, approvals, evidence, discovery, platform (adapters, stores, events and event
  bindings, devices), upload validation (`models.media`), the model-provider contract, project policy,
  FP-14 fault profiles (`models.faults`), the visual laboratory (`models.visual`), outbound publish
  targets (`models.integrations`) and the REST API DTOs.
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
(`pnpm --filter @bugclone/sdk generate:types`) and the web types (`pnpm --filter @bugclone/web gen:types`).

The contract set is versioned by `version.CONTRACTS_VERSION` (currently `1.0`); the decisions below
say what each version added. `docs/architecture/wave4-contracts.md` documents the 0.11 additions per
route and consumer.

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
14. **Wave-4 (0.11) keeps every hash.** New fields on hashed or strictly read documents
    (`CapsuleManifest.portability` / `negative_control_oracle_path` / `experiments`,
    `LaunchManifest.fault_proxies`, `AuthSpec.accounts` / `token_table`, `AnalysisResult.conflicts`,
    `ExperimentResult.variants` / `fault_events_artifact_id`) use `exclude_if` (Decision 1). The tests
    pin the hashes of a 0.10 capsule manifest, experiment result and analysis result computed with the
    0.10 models. Response-only DTO additions serialize normally (Decision 11).
15. **Moved models keep their wire form.** The visual-laboratory models (`bugclone_media.visual`,
    `OcrWord`, `DomElement`) and the publish targets (`IssueCommentTarget`, `CheckRunTarget`,
    `ChatMessageTarget`) moved into the domain with the same fields, defaults and validation; the media
    worker and `bugclone_integrations` re-export them. The visual models are `LenientModel`s (the media
    worker used plain `BaseModel`, which also ignores unknown keys). `CheckRunTarget.details_url` is
    checked by `is_plain_http_url`, which accepts exactly what `safe_http_url(v) == v` without `?`/`#`
    accepted. Added during the move: `TimelineFrame.image_artifact_id`, `Overlay.artifact_id` and
    `VisualDifference.diff_artifact_id` (stored PNGs the REST API serves).
16. **Fault profiles (FP-14) are declarations, not proxy configuration.** `FaultProfile` names one
    sandbox service, the leg (`direction`: `outbound` = response leg, default; `inbound` = before the
    service sees the request), 1-16 scenarios (`delay`, `failure`, `retry`, `duplicate`, `reorder`) and a
    seed. Duplicate delivery defaults to the idempotent `GET`/`PUT`/`DELETE`; listing `POST`/`PATCH` is an
    explicit statement that redelivery is allowed and is part of what the approval reviews. `tcp`
    profiles allow only delay and reset/timeout failures. `bugclone_dependencies.faults.FaultProfile`
    (`bugclone.fault-profile.v1`) stays the proxy's runtime configuration compiled from it; to avoid
    confusion the domain profile is published only inside other schemas, not as `fault-profile.v1.json`.
    List bounds of `scenarios`, `only_methods` and `ExperimentCreate.variants` are enforced by
    validators instead of `minItems`/`maxItems`, so the generated TypeScript stays a plain array.
17. **`ExperimentCreate` keeps `fault_profile`.** The typed `fault` is preferred; when it is absent the
    API validates the free-form `fault_profile` against `FaultProfile`. New cross-field rules apply only
    to the new fields (`fault`, `variants`, `baseline_ref`, `variant_ref`), so every 0.10 request is still
    accepted. `version_variant` arms are `<service>=<image>` pinned by tag or digest (never `latest`);
    revision refs are pinned (`source:<id>`, `commit:<sha>`, `snapshot:sha256:<hex>`), never a branch.
18. **Actor auth is `AppSpec.auth`.** The task proposal of a separate actor-auth declaration is served by
    the existing `AuthSpec` (0.9) plus `accounts` (must be a subset of `synthetic_accounts` when both are
    set) and `token_table`. No note is parsed.
19. **Evidence conflicts mirror `bugclone_analysis`.** `EvidenceConflict` and its parts use the same field
    names as the analysis package (`sides`, `blocking`, `source_artifact_id`, `claim`); `resolution` is a
    typed `ConflictResolution` (the analysis stores `observation_id`, `trusted`, `author`, `note`), and
    `confidence_impact` is derived from `resolved`/`severity` when the producer leaves it unset (strong:
    all hypotheses, weak: contested evidence, resolved: none) - the rule `analyze._lower_confidence`
    applies.
20. **Campaign approvals during a run.** `WAITING_APPROVAL` may now be entered from `QUEUED` and
    `PROVISIONING` (for example an `ENABLE_DEPENDENCY_EGRESS` approval for an image build) and left to
    `QUEUED`, `PROVISIONING` (the task's "RUNNING": the domain has no `RUNNING` campaign status) or
    `CANCELLED`; `POLICY_DENIED` stays reachable from every non-terminal status. `CampaignOut` gains
    `pending_approval_type` and `llm_calls`.
21. **`MeOut` decodes unknown scopes leniently.** Scope strings this client does not know move to
    `unknown_scopes` before validation, so a newer server never breaks `GET /me` for an older client;
    unknown scopes grant nothing.
22. **Composite datasets (0.12, FP-06).** `LogicalEntityMap` binds each logical entity to at most one
    locator per store and must span at least two stores; cross-store references point to another store's
    binding. The new `FixtureSet` fields (`logical_entity_map_ref`, `provenance`, `seed_versions`) are
    omitted from the wire while unset, so earlier fixture sets keep their bytes. The `identity_map` key
    format `<entity>:<logical_id>` (`LOGICAL_IDENTITY_RE`) is enforced by the composite validator, not by
    `FixtureSet`, so existing single-store documents stay valid. `CompositeBarrierReport` findings carry
    synthetic ids (at most five samples) and exception class names, never values or messages.
23. **Composite datasets in the reproduction path (0.13, FP-06).** `AppSpec.composite`
    (`CompositeDatasetSpec`) names at least two store services, each with an optional snapshot-relative reset
    schema, plus the snapshot-relative `LogicalEntityMap` and `FixtureSet` documents; the map's store ids are
    the store service names. `LaunchManifest.held_services` lists the services the runner starts only when
    asked (after the barrier is released); a service started at provision time may not depend on a held one.
    Both fields are omitted from the wire while unset, so existing app specs and launch manifests keep their
    hashes. `redis_key_glob` and `redis_key_id` map Redis keys to ids through a `$key` binding's template.
24. **Oracle fault proxies (0.13, FP-14).** `OracleSpec.fault_proxies` lists at most 4 `FaultProfile`s, one
    per target service, with no failure or duplicate scenario of rate 0. The field is omitted from the wire
    while empty, so every existing oracle keeps its hash (the test pins one). It is an additive change of the
    v1 baseline (`check_contract_freeze.py` reported it as additive; the baseline now includes it);
    `CONTRACTS_VERSION` stays 0.13 until the 1.0.0 release commit sets it to 1.0
    (`docs/operations/release.md`, clarification DEC-016 in the internal decision register).
25. **Contract set 1.0 (1.0.0 release commit, DEC-016).** `CONTRACTS_VERSION` becomes `1.0`: its major
    version now equals the product major version and its minor version counts additive contract changes
    from here on. No model, schema identifier (`bugclone.*.v1`), REST base path or MCP tool changes; the
    v1 baseline (`specs/026-benchmark-final-release/contracts/v1/`) is refreshed with the 0.13 surface and
    frozen in 1.0.0.

## Contract gaps

Wave-4 (0.11) adoption, owned by the wave-4 builders (see `docs/architecture/wave4-contracts.md`):

- `apps/api`: serve the new routes with the 0.11 DTOs (`CapsuleManifestOut`, `SigningKeyOut`,
  `FindingReproduceOut.plan_id/finding`, visual-lab and conflict-resolution DTOs), set
  `InvariantOut.approval_id`, `FindingOut.reproduction_run_id`, `CampaignOut.pending_approval_type/llm_calls`,
  validate `ExperimentCreate.fault_profile` against `FaultProfile` when `fault` is absent.
- `workers/orchestrator`, `workers/runner-launcher`, `packages/adapter-sdk`: read `AppSpec.auth`
  (with `accounts`/`token_table`) instead of `bugclone.app.yaml` or notes; compile `fault_proxies`; fill
  `ExperimentResult.variants`, the capsule `portability`/`experiments`/`negative_control_oracle_path`.
- `packages/sdk-python`, `apps/cli`, `mcp/server`: drop local copies of `IntegrationPublishRequest` and the
  reproduce hand-off in favour of the domain DTOs.
- `adapters/dependencies`: compile the domain `FaultProfile` into its `bugclone.fault-profile.v1` proxy
  configuration and write `FaultEventLog` evidence.
- `packages/capsule`: `PortabilityDocument` and `CapsulePortability` have the same fields; the builder can
  switch to the domain model.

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
- The domain cannot check that a variant image or a revision ref exists; the API resolves them against
  the project's sources and image policy.
- `UiObservation.value` is not length-bounded by the domain; the runner bounds and masks it
  (`max_text_chars`, passwords reported as `[masked]`).
