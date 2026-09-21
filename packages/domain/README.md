# bugclone-domain

Shared, versioned contracts for every BugClone component:

* `enums` — stable enumerations (roles, scopes, statuses, verdicts, approvals, exit codes).
* `models.*` — typed Pydantic contracts: CaseSpec v1, AppSpec v1 / LaunchManifest, OracleSpec /
  TestPlan / ExecutionReceipt / OracleResult, dataset IR + predicate DSL, Rust engine JSONL protocol,
  capsule manifest, approvals, evidence, discovery, platform (adapters, stores, events, devices),
  model-provider contract, project policy and REST API DTOs.
* `compile.compile_executable_plan` — deterministic OracleSpec → ExecutablePlan compiler.
* `state` — run and discovery-campaign state machines (terminal immutability).
* `protocols` — signature-level interfaces (ArtifactStore, Runner, OracleEvaluator, AppAdapter, ModelProvider…).
* `canonical` — canonical JSON + `sha256:` hashing used for spec/scope/manifest hashes.
* `schemas` — exports JSON Schemas to `/schemas` (`bugclone-export-schemas --check` detects drift).

Execution specs forbid unknown fields; response DTOs are lenient for additive compatibility.
