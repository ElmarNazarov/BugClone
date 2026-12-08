# bugclone-adapter-sdk

AdapterProtocol v1 for BugClone adapters (Master spec FP-01, FP-24, FT-01, FT-18): the lifecycle
driver and typed error taxonomy, the `bugclone.app.yaml` app manifest format, the entry-point
registry with plugin trust checks, and a contract kit every adapter must pass.

Depends only on `bugclone-domain`, `pydantic`, `pyyaml` and `packaging`.

## Public API

| Module | What it provides |
|---|---|
| `bugclone_adapter_sdk.protocol` | `LifecycleStage` (discover, validate, prepare, reset, run, inspect, collect, cleanup), `AdapterContext`, `LifecycleAdapter` protocol, `AdapterBase` (no-op reversible defaults), `run_lifecycle()` driver, `parse_manifest()`, `check_compatibility()`, `check_host_requirements()`, `check_capabilities()`, `detect_host_features()` |
| `bugclone_adapter_sdk.errors` | `AdapterLifecycleError` (a `BugCloneError`) with `lifecycle_code`, `remediation`, `.error -> LifecycleError`, `.retryable`; codes `permission_denied`, `timeout`, `cancelled`, `schema_mismatch`, `partial_prepare`, `missing_dependency`, `corrupt_artifact`, `unsupported`, `incompatible_version`, each mapped to a domain `ErrorCode` |
| `bugclone_adapter_sdk.app_manifest` | `AppManifest` (`bugclone.app-manifest.v1`), `find_app_manifest()`, `load_app_manifest()`, `parse_app_manifest()`, `app_spec_from_manifest()` -> `AppSpec`, `default_health()`, `is_pinned_image()` |
| `bugclone_adapter_sdk.schema_export` | `bugclone-export-app-schema [--out PATH] [--check]`; the committed schema is `schemas/bugclone.app.schema.json` |
| `bugclone_adapter_sdk.registry` | `AdapterRegistry` over the `bugclone.adapters` entry-point group: `discover()`, `register()`, `entries()`, `manifests()`, `get()` |
| `bugclone_adapter_sdk.trust` | `TrustPolicy` (allowlist + sha256 pins, YAML/JSON), `evaluate_trust()`, `evaluate_distribution()`, `distribution_digest()` |
| `bugclone_adapter_sdk.contract_kit` | `run_lifecycle_contract()`, `run_app_adapter_contract()`, `AppAdapterContractSuite` pytest mixin, `ContractReport.assert_passed()` |
| `bugclone_adapter_sdk.secrets` | `is_secret_name()`, `is_secret_value()`, `split_env()`, `redact()` |
| `bugclone_adapter_sdk.safe_yaml` | `load_yaml_document()` / `load_yaml_mapping()` with size and alias limits |

### Lifecycle semantics (`run_lifecycle`)

`validate` runs first; any problem (unknown capability, missing host feature, incompatible version)
stops the run before `prepare`. A failing `prepare` is rolled back with `cleanup` and reported as
`partial_prepare`. `reset` runs before every attempt, and only `timeout` is retried. `collect`
output is redacted. `cleanup` always runs, shielded from cancellation; a cancelled run re-raises
`CancelledError` after cleanup. Untyped exceptions are re-raised after cleanup, never wrapped as
success.

### Plugin trust (`discover`)

Trust is evaluated **before** an entry point is imported:

* built-in BugClone distributions are trusted;
* a third-party distribution must be on the allowlist;
* a pinned distribution must match its version and sha256 digest (computed over the files listed
  in its `RECORD`, a missing file is `corrupt_artifact`); a mismatch is rejected even with an
  approval;
* an allowlisted but unpinned distribution needs an `INSTALL_ADAPTER` approval.

Rejected or broken plugins are listed with their reason (`permission_denied`, `corrupt_artifact`,
`schema_mismatch`, `incompatible_version`) and never activated.

## `bugclone.app.yaml`

See `schemas/bugclone.app.schema.json` and the four manifests under `examples/`. Key rules:

* service images must be pinned (`name:tag` or `@sha256:`, never `latest`);
* `env` holds non-secret literals only; secret-looking names or values and `${...}`
  interpolations are rejected, and secrets are declared by name in `env_keys`;
* all paths are relative to the snapshot (no absolute paths, `..`, `~` or backslashes);
* `auth.scheme: bearer` requires an `issue_command` that mints **test** tokens at seed time and
  prints `{"account": "token"}`; the tokens stay in the trusted launcher's memory. `auth` is the
  shared `bugclone_domain.models.app.AuthSpec` (0.11: `accounts` must name declared synthetic
  accounts, `token_table` names the table of token rows, `issue_command.env` holds non-secret
  literal flags such as `APP_TEST_MODE`);
* errors never echo input values (only the location and the message).

## Decisions

* The manifest is a separate model from `AppSpec` because it carries things AppSpec has no field
  for (roles, reference dataset, oracles, invariants, patches); `app_spec_from_manifest()`
  folds those into `AppSpec.notes` and `synthetic_accounts`.
* Actor auth (INTERFACES 6): `app_spec_from_manifest()` copies a bearer `auth` block unchanged into
  `AppSpec.auth`; an app without bearer auth gets no `auth` block, so its AppSpec hash is unchanged.
  The accompanying note is a human hint only and reads
  `synthetic actors (issuer service '<svc>'): bearer tokens minted at seed time, declared in AppSpec.auth`
  (`BEARER_AUTH_NOTE`). The former wording started with `auth:`, which the privacy key/value rule
  reads as an authorization header; the new wording has no secret-like key and puts the service name
  before the token keyword, and a test scans it (and its YAML form) with `bugclone_privacy`.
* `timeout` is the only retryable lifecycle code; everything else is final.
* Plugin digests are computed from `RECORD` rather than `Distribution.files`, because Python 3.12
  silently drops missing files from the latter and a deleted file would go unnoticed.
* YAML is parsed with `yaml.safe_load` semantics plus an alias-count limit (alias bombs) and a size
  limit; multi-document files are rejected.
* Redaction here is deliberately minimal (pattern-based); `bugclone_privacy` remains the policy
  owner for full sanitization.

## Contract gaps

* Resolved in 0.9/0.11: `AppSpec.auth` (`AuthSpec` with `accounts`/`token_table`) is filled from the
  manifest; the manifest's `auth` block is the domain model itself.
* Shared secrets: `AppSpec.shared_env` (0.9) can declare that several services share one injected
  value; `app_spec_from_manifest()` does not emit it (the manifest has no field for it) and relies on
  the launcher convention that the same `env_keys` name gets the same synthetic value within one
  runtime.
* `AdapterManifest` has no `entry_point` or `distribution` field, so the registry keeps
  distribution and trust data on `RegisteredAdapter` instead.
* `SeedPlan.load_order` and `SeedPlan.deferred` have no documented semantics in the domain. App
  adapters use `load_order` for ordered phases (`schema_sql:<path>`, then `fixture:<artifact>`)
  and `deferred=True` for "table ordering is resolved by the datastore adapter at load time".
