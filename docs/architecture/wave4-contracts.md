# Wave 4 contracts (0.11)

Contracts 0.11 (`bugclone_domain.version.CONTRACTS_VERSION`) are the shared models the seven wave-4
builders code against: `wave4/orchestrator`, `wave4/api`, `wave4/runner`, `wave4/clients` (Python and
TypeScript SDKs, CLI, MCP server), `wave4/web`, `wave4/stack` and `wave4/bench-docs`.

Every change is additive. No field was removed, renamed or tightened, and every request valid under 0.10
is still valid. New fields on hashed or strictly read documents are omitted from JSON while they hold
their default, so content hashes do not change. `packages/domain/tests/test_wave4_contracts.py` pins the
hashes of a 0.10 capsule manifest, experiment result and analysis result; `test_additive_wire.py` pins
`AppSpec`, `LaunchManifest` and `ProjectPolicy`. Response DTOs are `LenientModel` (unknown keys ignored)
and request bodies are `StrictModel` (unknown keys rejected with 422).

Sources of each model:

| Module | Models added in 0.11 |
|---|---|
| `bugclone_domain.models.api` | `CapsuleManifestOut`, `SigningKeyOut`, `IntegrationPublishRequest`, `ConflictResolutionCreate`, `ConflictResolutionOut`, `VisualTimelineOut`, `GroundingRequest`, `GroundingResultOut`, `ManualCorrectionCreate`, `VisualCompareRequest`, `OverlayRequest`, `OverlayOut`; new fields on `MeOut`, `AnalysisOut`, `ExperimentCreate`, `CampaignOut`, `FindingOut`, `FindingReproduceOut`, `InvariantOut` |
| `bugclone_domain.models.faults` (new) | `FaultProfile`, `DelayScenario`, `FailureScenario`, `RetryScenario`, `DuplicateScenario`, `ReorderScenario`, `FaultScenario` (union), `FaultEvent`, `FaultEventLog` |
| `bugclone_domain.models.visual` (new) | `VisualTimeline`, `TimelineFrame`, `VisualObservation`, `EvidenceLink`, `OcrWord`, `DomElement`, `DomMatch`, `GroundingQuery`, `GroundingMatch`, `GroundingResult`, `TextDifference`, `VisualDifference`, `Overlay`, `ManualCorrection`, `normalized_box`, `NormalizedBox` |
| `bugclone_domain.models.integrations` (new) | `IssueCommentTarget`, `CheckRunTarget`, `ChatMessageTarget`, `PublishableTarget`, `is_plain_http_url` |
| `bugclone_domain.models.evidence` | `EvidenceConflict`, `ConflictSide`, `ConflictResolution`, `DiffSide`, `PredicateCheck`, `FieldDifference`, `VisualDiffRef`, `ExpectedActualDiff`; `AnalysisResult.conflicts` |
| `bugclone_domain.models.platform` | `ExperimentKind`, `ExperimentVariantResult`; `ExperimentResult.variants`, `ExperimentResult.fault_events_artifact_id` |
| `bugclone_domain.models.capsule` | `CapsulePortability` and its `Portability*` parts, `ExperimentSummary`, `safe_capsule_path`; `CapsuleManifest.portability`, `.negative_control_oracle_path`, `.experiments` |
| `bugclone_domain.models.app` | `AuthSpec.accounts`, `AuthSpec.token_table`, `LaunchManifest.fault_proxies` |
| `bugclone_domain.state` | campaign transitions into and out of `WAITING_APPROVAL` |

New published schemas: `schemas/visual-timeline.v1.json`, `schemas/capsule-portability.v1.json`,
`schemas/fault-events.v1.json` and twelve new `schemas/api/*.json` files. The TypeScript types
(`packages/sdk-typescript/src/generated/api-types.ts`, `apps/web/src/lib/api/types.gen.ts`) are
regenerated from them.

## Route table

All routes are under `/api/v1`.

| Route | Body | Response | State |
|---|---|---|---|
| `GET /capsules/signing-key` | - | `SigningKeyOut` | new (wave4/api) |
| `GET /capsules/{capsule_id}/manifest` | - | `CapsuleManifestOut` | exists; set `response_model` (wave4/api) |
| `GET /projects/{project_id}/approvals?status=&approval_type=&cursor=&limit=` | - | `Page[ApprovalOut]` | exists (verified) |
| `GET /cases/{case_id}/approvals?status=&approval_type=&cursor=&limit=` | - | `Page[ApprovalOut]` | exists with the same filters (verified) |
| `POST /discovery/findings/{finding_id}/reproduce` | `FindingReproduce` | `FindingReproduceOut` | exists; today answers `FindingOut`, switch to `FindingReproduceOut` (wave4/api) |
| `GET /cases/{case_id}/visual-timeline` | - | `VisualTimelineOut` | new (wave4/api) |
| `POST /cases/{case_id}/visual-timeline/ground` | `GroundingRequest` | `GroundingResultOut` | new (wave4/api) |
| `POST /cases/{case_id}/visual-timeline/corrections` | `ManualCorrectionCreate` | `VisualTimelineOut` | new (wave4/api) |
| `POST /cases/{case_id}/visual-timeline/overlays` | `OverlayRequest` | `OverlayOut` | new (wave4/api) |
| `POST /cases/{case_id}/conflicts/{conflict_id}/resolution` | `ConflictResolutionCreate` | `ConflictResolutionOut` | new (wave4/api) |
| `POST /runs/{run_id}/resume` | `RunResume` | `RunOut` (202) | exists (verified: `routers/runs.py`) |
| `POST /cases/{case_id}/experiments` | `ExperimentCreate` (with `fault` / `variants`) | `ExperimentOut` (202) | exists; validate the new fields (wave4/api) |

`GET /capsules/signing-key` must be declared before `GET /capsules/{capsule_id}` so that the path
parameter route does not capture `signing-key`. Errors on every route use `ErrorEnvelope`.

## 1. Capsule manifest envelope: `CapsuleManifestOut`

Route: `GET /capsules/{capsule_id}/manifest`. Fields:

| Field | Type | Default |
|---|---|---|
| `manifest_hash` | `str` | required |
| `manifest` | `CapsuleManifest` | required |

It is exactly the envelope `routers/capsules.py` already returns:
`{"manifest_hash": capsule.manifest_hash, "manifest": capsule.manifest}`. `manifest_hash` equals
`CapsuleManifest.manifest_hash()` (sha256 of the canonical manifest without `signature`); clients
recompute it to detect tampering.

Producer: wave4/api (add `response_model=CapsuleManifestOut`). Consumers: wave4/clients
(`get_capsule_manifest`), wave4/web (capsule page), wave4/bench-docs.

## 2. Publish request: `IntegrationPublishRequest` and targets

Route: `POST /projects/{project_id}/integrations/{provider}/publish`. Moved from
`apps/api/.../routers/integrations.py` and `bugclone_integrations.publisher` into the domain. The wire
form is unchanged.

`IntegrationPublishRequest` (strict): `run_id: str`, `target: PublishableTarget`,
`capsule_id: str | None = None`, `idempotency_key: str` (1-200 characters).

`PublishableTarget` is discriminated by `kind`:

* `IssueCommentTarget`: `kind = "issue_comment"`, `provider: "github" | "gitlab" | "jira" | "linear"`,
  `container: str | None = None` (GitHub `owner/repo`, GitLab project path; must be absent for Jira and
  Linear), `item: str` (issue number, IID, Jira key `ABC-123`, Linear identifier or UUID).
* `CheckRunTarget`: `kind = "check_run"`, `provider = "github"`, `repo` (`owner/repo`), `head_sha`
  (40 hex), `name = "BugClone"` (1-100), `conclusion = "neutral"`
  (`success | failure | neutral | action_required | skipped`), `details_url: str | None` (at most 2048,
  a plain http(s) URL with a host and no credentials, query, fragment or surrounding whitespace, already
  in normalized form: `is_plain_http_url`).
* `ChatMessageTarget`: `kind = "chat_message"`, `provider = "slack"`, `channel: str | None`
  (`^[A-Z0-9]{6,20}$`; null = incoming webhook).

`PullRequestTarget` stays in `bugclone_integrations` (pull requests come only from fix proposals).
`bugclone_integrations.publisher` re-exports the three targets and the `GITHUB_REPO_RE`,
`GITLAB_PATH_RE`, `JIRA_KEY_RE`, `LINEAR_ID_RE` patterns.

Producer: domain (done; the API router already imports it). Consumers: wave4/clients (the Python SDK
still has a local copy in `bugclone_sdk.models`; the CLI imports it from there), wave4/web.

## 3. Finding hand-off, invariant approval, campaign counters

* `InvariantOut.approval_id: str | None = None` - the `APPROVE_INVARIANT` approval opened for this
  invariant version. Replaces the benchmark runner's lookup through `GET /projects/{id}/approvals`.
* `FindingOut.reproduction_run_id: str | None = None` - the latest reproduction run of `case_id` started
  for this finding (BD-17: the finding becomes `VERIFIED_DEFECT` only when that run ends
  `VERIFIED_REPRODUCTION`).
* `FindingReproduceOut.plan_id: str | None = None` - the test plan of the reproduction run, and
  `FindingReproduceOut.finding: FindingOut | None = None` - the finding after the hand-off. With these the
  response carries the CLI's hand-off shape (`finding`, `case_id`, `plan_id`, `approval_id`, `status`).
  `status` stays an open string: `QUEUED | WAITING_APPROVAL | DEDUPLICATED`.
* `CampaignOut.pending_approval_type: ApprovalType | None = None` - the type of `pending_approval_id`
  (for example `START_DISCOVERY` or `ENABLE_DEPENDENCY_EGRESS`).
* `CampaignOut.llm_calls: int | None = None` (>= 0) - model calls the campaign made; null = not counted.
  Replaces reading `coverage_summary["llm_calls"]`.

DT-07: a campaign may run with an AI-proposed, not yet approved invariant; findings against it stay
`NEEDS_ORACLE_REVIEW` (`InvariantSpec.supports_strict_verification()` is false), never a strict defect.

Route: `POST /discovery/findings/{finding_id}/reproduce` -> `FindingReproduceOut` (202). Producers:
wave4/api (route, fields), wave4/orchestrator (`reproduction_run_id`, `llm_calls`). Consumers:
wave4/clients, wave4/web, wave4/bench-docs.

## 4. Evidence conflicts (FT-06)

`EvidenceConflict` mirrors what `bugclone_analysis.conflicts` stores in a `CONFLICT` observation's
`data["conflict"]`; the field names are the analysis package's:

| Field | Type | Default |
|---|---|---|
| `id` | `str` | required |
| `fingerprint` | `str` | required |
| `subject` | `str` (`http_status` or a field of the expectation) | required |
| `kind` | `status_mismatch | failure_not_captured | no_error_logged | value_mismatch` | required |
| `severity` | `strong | weak` | required |
| `blocking` | `bool` (planning withheld until a human resolves it) | `false` |
| `resolved` | `bool` | `false` |
| `resolution` | `ConflictResolution | None` | `null` |
| `summary` | `str` (at most 1000) | required |
| `question` | `str | None` (at most 1000) | `null` |
| `sides` | `list[ConflictSide]` (the conflicting evidence references) | `[]` |
| `diff` | `ExpectedActualDiff` | empty |
| `confidence_impact` | `none | contested_evidence | all_hypotheses | None` | derived |

If the producer leaves `confidence_impact` unset it is derived exactly as `analyze._lower_confidence`
applies it: resolved -> `none`, strong -> `all_hypotheses`, weak -> `contested_evidence`.

* `ConflictSide`: `modality` (`visual | machine | reported`), `observation_id`, `source_artifact_id`,
  `locator: Locator | None`, `extractor`, `confidence: ConfidenceClass`, `claim` (at most 300),
  `values: list[float]`, `statuses: list[int]`, `excerpt` (at most 300, default `""`).
* `ConflictResolution`: `observation_id`, `trusted`, `author`, `note` (at most 2000), `conflict_id`,
  `created_at` (all optional).
* `ExpectedActualDiff`: `expected`, `comparisons`, `reference_values`, `sides: list[DiffSide]`,
  `differences: list[FieldDifference]`, `visual_differences: list[VisualDiffRef]`.

Name mapping for readers of the task text: sources -> `sides`, blocks planning -> `blocking`,
artifact id -> `source_artifact_id`, value -> `claim` / `values`.

`AnalysisResult.conflicts: list[EvidenceConflict] = []` (omitted while empty) and
`AnalysisOut.conflicts: list[EvidenceConflict] = []`.

Route: `POST /cases/{case_id}/conflicts/{conflict_id}/resolution`.

* `ConflictResolutionCreate` (strict): `trusted: "visual" | "machine" | "reported" | "both"` (`both` =
  the discrepancy itself is the defect), `note: str = ""` (at most 2000), `idempotency_key` (1-200).
* `ConflictResolutionOut`: `id` (the `REPORTED` resolution observation), `case_id`, `conflict_id`,
  `fingerprint: str | None`, `trusted`, `note`, `author` (principal id of the caller), `created_at`.

The resolution is recorded with `bugclone_analysis.conflict_resolution()`; it never sets a verdict.
Producers: wave4/orchestrator (analysis fills `conflicts`), wave4/api (route, `AnalysisOut.conflicts`).
Consumers: wave4/web (conflict panel), wave4/clients.

## 5. Visual laboratory (FP-09)

The media worker's models moved to `bugclone_domain.models.visual` unchanged; `bugclone_media`
re-exports them. Document: `VisualTimeline` (`bugclone.visual-timeline.v1`,
`schemas/visual-timeline.v1.json`): `case_id`, `frames`, `observations`, `dom_elements`,
`dom_artifact_id`, `dom_matches`, `groundings`, `differences`, `overlays`, `corrections`, `capabilities`,
`notes`, `truncated`; helpers `frame(id)` and `active_observations()`.

Boxes (`NormalizedBox`, also `Locator.bbox`) are `(x0, y0, x1, y1)`: left, top, right, bottom as
fractions of the frame width and height, origin top-left, `0 <= x0 <= x1 <= 1`, `0 <= y0 <= y1 <= 1`,
rounded to 6 decimals by `normalized_box`.

Added while moving (optional): `TimelineFrame.image_artifact_id`, `Overlay.artifact_id`,
`VisualDifference.diff_artifact_id` - the stored PNG artifacts the API serves. `image_path`, `path` and
`diff_image_path` are worker-local paths; API responses carry only their file names.

API DTOs:

* `VisualTimelineOut` - `GET /cases/{case_id}/visual-timeline`: `case_id`, `status`
  (`NOT_BUILT | PENDING | READY | FAILED`), `timeline: VisualTimeline | None`,
  `timeline_artifact_id: str | None`, `reason: str | None`, `updated_at: datetime | None`.
* `GroundingRequest` (strict) - `POST .../visual-timeline/ground`: `text` (1-500), `selector` (1-300),
  `frame_id` (1-300), all optional, at least one of `text` / `selector` required.
* `GroundingResultOut` - `GroundingResult` (`query`, `status` `FOUND | AMBIGUOUS | NOT_FOUND | BLOCKED`,
  `matches`, `reason`) plus `case_id` and `recorded: bool = false` (appended to the timeline).
* `ManualCorrectionCreate` (strict) - `POST .../visual-timeline/corrections`: `observation_id`,
  `action` (`confirm | reject | replace_text | set_bbox`), `text` (only and required for
  `replace_text`), `bbox` (only and required for `set_bbox`, normalized), `reason = ""` (at most 500),
  `idempotency_key: str | None`. The author is the caller; the answer is the updated `VisualTimelineOut`.
* `VisualCompareRequest` (strict): `expected_frame_id`, `actual_frame_id`, `masks` (at most 32
  normalized boxes), `threshold = 0` (0-255).
* `OverlayRequest` (strict) - `POST .../visual-timeline/overlays`: `frame_ids` (at most 50; empty = every
  frame), `masks` (at most 32), `compare: VisualCompareRequest | None`, `idempotency_key: str | None`.
* `OverlayOut`: `case_id`, `overlays: list[Overlay]`, `differences: list[VisualDifference]`, `notes`.

OCR text is never confirmed by a tool; a visual difference is evidence, never a verdict (DT-07). A
missing OCR or ffmpeg tool yields `BLOCKED` capability entries and `GroundingResult.status = BLOCKED`.

Producers: wave4/api (routes; builds through `bugclone_media.build_visual_timeline`, `ground`,
`apply_corrections`, `refresh_overlays`, `compare_frames`, and stores PNGs as artifacts), wave4/orchestrator
if timeline builds are queued as jobs. Consumers: wave4/web (visual lab), wave4/clients.

## 6. `MeOut` scopes and roles

`GET /me` -> `MeOut`. Roles shape: `system_roles: list[str]` (deployment-wide, e.g. `operator`),
`project_roles: dict[str, Role]` (project id -> `owner | developer | reviewer | operator | agent`),
`token_scopes: list[Scope]`, `token_project_ids: list[str] | None`, `is_bootstrap_admin`,
`auth_method`.

New: `unknown_scopes: list[str] = []`. Before validation, scope strings this client does not know are
moved out of `token_scopes` into `unknown_scopes` (deduplicated), so a newer server never breaks an
older client. Unknown scopes grant nothing. Producer: domain. Consumers: wave4/clients, wave4/web.

## 7. Signing key: `SigningKeyOut`

Route: `GET /capsules/signing-key` (any authenticated principal; the key is deployment-wide).

| Field | Type | Default |
|---|---|---|
| `key_id` | `str`, `^sha256:[0-9a-f]{64}$` | required |
| `algorithm` | `"ed25519"` | `"ed25519"` |
| `public_key_pem` | `str` (SubjectPublicKeyInfo PEM) | required |
| `fingerprint_sha256` | `str`, 64 lower-case hex | required |

`fingerprint_sha256` is the sha256 of the raw 32-byte public key and `key_id` must equal
`"sha256:" + fingerprint_sha256` - the value `bugclone_capsule.public_key_fingerprint` computes and
`CapsuleSignature.key_id` carries. The private key stays in `{home}/keys/capsule-ed25519.pem`.
Producers: wave4/api (reads the public half the orchestrator keeps). Consumers: wave4/clients
(offline verification), wave4/web, wave4/stack (replay on another host).

## 8. Fault profiles (FP-14) and experiments

`FaultProfile` (strict) declares the approved faults for one sandbox service:

| Field | Type | Default |
|---|---|---|
| `target_service` | service name (`^[a-z][a-z0-9-]{0,30}$`) | required |
| `port` | `int | None` (1-65535) | `null` = the service's `internal_port` |
| `protocol` | `http | tcp` | `http` |
| `direction` | `inbound | outbound` | `outbound` |
| `scenarios` | 1-16 `FaultScenario` | required |
| `seed` | `int` (0..2^63-1) | `0` |
| `max_events` | `int` (1-100000) | `1000` |

`direction`: the runner puts a proxy in front of `target_service` inside the sandbox network; `inbound`
applies delay or failure before the request reaches the service, `outbound` on the response leg after
the service processed it. Duplicate and reorder act on requests. `FaultProfile.fingerprint()` is the
`sha256:` content hash recorded in results and capsules.

Scenarios (`kind` discriminator):

| Kind | Fields |
|---|---|
| `delay` | `delay_ms` 1-60000, `jitter_ms` 0-60000 (default 0), `methods` (empty = all), `path_prefix` |
| `failure` | `mode` `reset | http_503 | timeout`, `rate` 0-1, `methods`, `path_prefix` |
| `retry` | `fail_first_n` 1-10, `mode` (default `http_503`), `methods`, `path_prefix` |
| `duplicate` | `rate` 0-1, `only_methods` (default `["GET", "PUT", "DELETE"]`, at least one), `path_prefix` |
| `reorder` | `window` 2-16, `hold_ms` 1-10000 (default 250), `methods`, `path_prefix` |

`methods` are `GET | HEAD | OPTIONS | POST | PUT | PATCH | DELETE`, without repeats. `path_prefix` is
service-relative (`/...`), without query, fragment or `..` segments. A `tcp` profile allows only `delay`
and `failure` with `reset` / `timeout`, without method or path filters. Listing `POST` / `PATCH` in a
duplicate scenario is an explicit claim that redelivery is allowed, and part of what the approval
reviews.

`FaultEvent` (one proxy decision, no headers, bodies or credentials): `seq`, `at_ms`, `scenario`,
`scenario_index`, `action` (`delayed | failed | reset | timed_out | duplicated | reordered | passed`),
`attempt`, `method`, `path` (no query or fragment), `status`, `bytes`, `delay_ms`.
`FaultEventLog` (`bugclone.fault-events.v1`): `profile_fingerprint`, `events` ordered by
`(attempt, seq)`, `dropped` (beyond `max_events`), `truncated` (true whenever `dropped > 0`).

`bugclone_dependencies.faults.FaultProfile` (`bugclone.fault-profile.v1`) stays the proxy's runtime
configuration; wave4/runner compiles the domain declaration into it.

`ExperimentCreate` (route `POST /cases/{case_id}/experiments` -> `ExperimentOut`, 202) gains:

| Field | Type | Default | Rule |
|---|---|---|---|
| `kind` | adds `version_variant` | - | - |
| `fault` | `FaultProfile | None` | `null` | only for `fault_injection`; not together with `fault_profile` |
| `baseline_ref` | pinned revision | `null` | `differential` and `version_variant` only |
| `variant_ref` | pinned revision | `null` | `differential` only; must differ from `baseline_ref` |
| `variants` | `list[str]`, at most 8 | `[]` | required (non-empty) for and only for `version_variant` |

Pinned revision: `source:<id>`, `commit:<7-64 hex>` or `snapshot:sha256:<64 hex>`. A variant is
`<service>=<image>`, the image pinned by digest (`@sha256:<64 hex>`) or an explicit tag that is not
`latest`; each entry is one arm replacing that service's image, the approved launch manifest is the
baseline arm, and variant images go through the launch approval like any image.

`fault_profile: dict` stays. When `fault` is absent the API validates `fault_profile` with
`FaultProfile.model_validate` and answers 422 if it does not conform. A `differential` experiment
without `variant_ref` has nothing to compare and ends `BLOCKED`.

`ExperimentResult` gains `kind = "version_variant"`, `variants: list[ExperimentVariantResult]` (omitted
while empty) and `fault_events_artifact_id: str | None` (omitted while null).
`ExperimentVariantResult`: `name`, `kind` (`baseline | browser | revision | variant`), `ref`,
`run_ids`, `match_count`, `sample_count` (`match_count <= sample_count`), `strict_verdict` (default
`NOT_EVALUATED`; only the verification gate sets it), `negative_control` (`PASS | FAIL | NOT_RUN`),
`confidence_interval`, `profile_fingerprint` (exact browser or runtime profile), `blocked_reasons`.
Arms are judged separately, never pooled (FP-07: a bug may be specific to one engine; FT-05).

Producers: wave4/api (validation), wave4/orchestrator (executors for `fault_injection`,
`cross_browser`, `differential`, `version_variant`), wave4/runner (proxy, events). Consumers:
wave4/web, wave4/clients, wave4/bench-docs.

## 9. Actor auth and fault proxies on the launch manifest

The typed actor auth declaration is the existing `AppSpec.auth: AuthSpec` (0.9; also copied to
`LaunchManifest.auth`). No note is parsed. 0.11 adds, both omitted while unset:

* `AuthSpec.accounts: list[str] = []` - synthetic accounts that get minted tokens (ids
  `^[a-z][a-z0-9_\-]{0,31}$`, no repeats); empty = all `AppSpec.synthetic_accounts`. When both lists are
  set, `accounts` must be a subset. The launcher requires a token for each listed account in the issue
  command's output and drops any other.
* `AuthSpec.token_table: str | None = None` - `table` or `schema.table` the issue command writes token
  rows to. Its rows are seed-time secrets: dataset introspection, reduction, fixtures and capsules
  exclude the table.

Both need `scheme = "bearer"`. `examples/warehouse-crm/bugclone.app.yaml` maps to
`accounts = [buyer-01, ...]`, `token_table = "api_tokens"`.

`LaunchManifest.fault_proxies: list[FaultProfile] = []` (omitted while empty): approved FP-14 proxies
the runner places at provision time, one per target service, every target a manifest service. The
launch approval's scope hash covers it.

Producers: wave4/runner (`adapter-sdk` `app_spec_from_manifest` fills `auth`; `compile_launch_manifest`
copies `auth`, `shared_env`, `fault_proxies`; `bugclone_runner.auth` reads `AppSpec.auth` instead of
`bugclone.app.yaml`), wave4/orchestrator (`target.auth_declaration`). Consumers: wave4/stack.

## 10. Capsule manifest additions (FP-28, FR-36)

`CapsuleManifest` gains (each omitted while unset, so 0.10 manifest hashes are unchanged):

* `portability: CapsulePortability | None` - the `bugclone.portability.v1` document field for field
  (`schemas/capsule-portability.v1.json`): `support_profile_ids` (at least one), `run_profile`, `adapters`
  (at least one `PortabilityAdapterRef`), `images` (`PortabilityImageRef`), `runner_image`, `source`
  (`PortabilitySourcePin`), `dependency_graph` (`PortabilityDependencyGraph` with `PortabilityServiceNode`
  and lockfile `PortabilityFileDigest`s), `fixture_sets` (`PortabilityFixtureSet`), `event_scripts`,
  `device_prerequisites`, `host_requirements` (default `docker-engine`, `docker-compose`),
  `requires_model_provider = false`. `bugclone_capsule` still writes `app/portability.json`; the
  embedded copy lets a replay check prerequisites from the manifest alone.
* `negative_control_oracle_path: str | None` - safe capsule path of the negative-control oracle
  (`tests/negative-control/oracle.json` in the orchestrator), which must be listed in `files`.
* `experiments: list[ExperimentSummary] = []` - `experiment_id`, `kind`, `strict_verdict`,
  `match_count`, `sample_count`, `confidence_interval`, `profile_fingerprint`,
  `fault_profile_fingerprint`, `variants: list[ExperimentVariantResult]`, `result_path`,
  `fault_events_path` (both safe paths listed in `files`). FP-14: experiment metadata is kept in the
  capsule.

Producers: wave4/orchestrator (capsule builder inputs). Consumers: wave4/stack (offline replay),
wave4/clients, wave4/web.

## 11. Campaign `WAITING_APPROVAL` and run resume

`bugclone_domain.state` campaign transitions:

* `VALIDATING -> WAITING_APPROVAL` (start approval; unchanged);
* new: `QUEUED -> WAITING_APPROVAL`, `PROVISIONING -> WAITING_APPROVAL` (an approval a running campaign
  needs, for example `ENABLE_DEPENDENCY_EGRESS` for an image build);
* `WAITING_APPROVAL -> QUEUED` (unchanged), new: `WAITING_APPROVAL -> PROVISIONING` (approved, continue
  where it stopped; the domain has no `RUNNING` campaign status) and `WAITING_APPROVAL -> CANCELLED`
  (withdrawn while waiting);
* denied or expired: `-> POLICY_DENIED` (reachable from every non-terminal status, unchanged).

`POST /runs/{run_id}/resume` with `RunResume {reason: str = "" (at most 500)}` -> `RunOut` (202) exists
in `apps/api/src/bugclone_api/routers/runs.py`; the orchestrator's `run.resume` handler is wave4/orchestrator
work. Producers: wave4/api, wave4/orchestrator. Consumers: wave4/clients, wave4/web, wave4/bench-docs.

## 12. Shared envelopes

Already exported and unchanged: `schemas/api/ErrorEnvelope.json`, `ErrorBody.json`, `ErrorCode.json`,
`ApprovalDecision.json` and `Page.json` (`items` holds the DTO the route names, `next_cursor` is opaque).

## What 0.11 does not add

* Runtime actor credentials (`bugclone_runner.context.ActorCredential`, `/in/context.json`) stay inside
  the runner: they carry secrets and are read only inside the sandbox.
* No `FindingReproduceOut.status` enum (still an open string).
* The domain cannot check that a variant image or revision exists; the API resolves them against the
  project's sources and image policy.
