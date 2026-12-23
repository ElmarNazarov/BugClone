# bugclone-analysis

Case analysis for BugClone (guide §6): a deterministic planner that turns a case, its evidence and the
application description into an `AnalysisResult` and an executable `TestPlan`; guarded LLM roles; a
read-only code index; prompt-injection quarantine; review-only fix proposals.

## Public API

* `await analyze_case(*, case, observations, app_spec=None, openapi=None, source_dir=None, commit=None,
  caller=None, budget=None, code_index=None) -> (AnalysisResult, TestPlan | None)`
  * `PLAN_READY`: every required input is known; the `OracleSpec` compiles with
    `compile_executable_plan` and `proposed_plan_id` is set.
  * `NEEDS_INPUT`: blocking `MissingInput` questions (FR-09) — missing/unparseable expectation, unknown
    path parameter, body field or actor, ambiguous trigger/observation operation, unknown fields.
  * `HYPOTHESIS_ONLY`: no runnable environment (no AppSpec/OpenAPI/schema/source) but evidence supports a
    symptom hypothesis (T-03).
  * Conflicting evidence (FT-06) that blocks planning withholds the plan: `NEEDS_INPUT` with a blocking
    `evidence_conflict.<conflict id>` question, even where the verdict would otherwise be `PLAN_READY` or
    `HYPOTHESIS_ONLY`.
* `hypothesis_confidence(result) -> {hypothesis_id: ConfidenceClass}`.
* Evidence conflicts (FT-06), see below: `evidence_conflicts(result) -> list[EvidenceConflict]`,
  `detect_conflicts(case, evidence)`, `expected_actual_diff(case, evidence) -> ExpectedActualDiff`,
  `assess_blocking(conflicts, *, case, plan, evidence)`, `conflict_resolution(*, case_id, conflict,
  trusted, author, note=None, resolution_id) -> Observation`, constants `CONFLICT_KIND`, `RESOLUTION_KIND`.
* `CodeIndex.build(root, commit)`, `.search(query)`, `.verify(ref)`, `.find_routes(method, path)`,
  `.route_reference(route)`, `.anchor(path, line)`, `.line_hash(path, line)`, `.resolve_stack_frame(text)`,
  `.snippet(...)`, `.refresh()` (incremental).
* `detect_injection(text) -> list[str]` (rule ids, empty = clean).
* `await propose_fix(*, case, source_dir, caller, budget, analysis=None, plan=None, code_index=None,
  commit=None, run_id=None, max_context_files=5, context_lines=40) -> FixProposal`.
* Building blocks: `plan_case`, `PlanContext`, `Overrides`, `OpenApiIndex`, `parse_ddl`, `parse_predicates`,
  `load_conventions`, `build_evidence`, `validate_diff`, `git_apply_check`, `MOCK_RULES`, prompt versions.

## Deterministic planner

* Expectation grammar (closed): `a <= b`, `order.shipped <= order.ordered`, `status == 200`,
  `returns 200`, `should not return 500`, `total == sum(items)`, `count(payments) <= 1`, joined with
  `and`/`&&`/`;`. Unparsed clauses become non-blocking questions; nothing is guessed.
* Status predicates -> `HttpStatusCheck` on the failing (or explicitly named) operation, `NoMarkerCheck`
  for error codes from the report (`TOTAL_OVERFLOW`), a "resource exists" precondition on the parent
  `GET`, `ReferenceFailure(http_error, http_status, error_code)`.
* Field predicates -> `CompareCheck` over a `GET` operation whose documented response contains the
  fields; the trigger is an operation named in the evidence or the unique mutating operation of the same
  resource whose name relates to the predicate fields (`shipped` -> `ship_order`,
  `allocated_quantity` -> `create_allocation`). Repetition words (twice, two-step, again, re-sent,
  duplicate...) repeat the trigger. The trigger's documented 2xx and 400/409/412/422 statuses are accepted.
* Aggregate/data predicates -> one read-only `SELECT COUNT(*) AS violations ...` per predicate
  (`SqlValueCheck $[0].violations == 0`): same-table comparisons, FK joins, FK-correlated aggregates,
  report views correlated on a shared FK column, global aggregates. Identifiers come only from the
  parsed schema, are validated and quoted; only numeric/boolean literals are inlined.
* Approved command oracle -> `CommandAction` + `CommandExitCheck` when `bugclone.app.yaml` declares
  `oracle_commands` and the report references one (or a single one and the report talks about tests).
* Values: path parameters from observed requests (same resource family), `name = value` in the report,
  "order 42" phrases, or documented examples; bodies from documented examples or `field: value` in the
  report; actors from `synthetic_accounts` ∩ `x-bugclone-roles`/`x-roles`, the role named in the report,
  or the trigger's actor. Otherwise a blocking question.
* Screenshot grounding (`screenshot.py`, Master §19.8, FP-09) -> when a field invariant is bound to a
  `GET` operation and the case has a non-reference screenshot whose OCR lines show both fields by name
  with numbers that violate the invariant (`Shipped 18`, `Ordered 15`), the plan also opens the page that
  renders the record in a browser and compares what it shows with the API (`CompareCheck` with a `ui`
  value on the left), and adds a database precondition that the shown record exists
  (`SELECT COUNT(*) AS rows ... WHERE <pk> = :record_id`). The page is the single `GET` route of the source
  that serves the API path under a prefix (`/ui/orders/{order_id}` for `/orders/{order_id}`); each field
  must have exactly one `data-testid` hook whose words contain the field name (`shipped` -> `shipped-qty`).
  Anything ambiguous or missing leaves the plan API only, with a `screenshot:` warning; OCR text only
  selects what the browser checks, the run decides the verdict.
* Every plan has a generated negative control, normalization of `date-time`/`uuid` fields, a
  deterministic `plan_id` (`plan-<sha256(case_id|oracle spec hash)>`), and `fixture_strategy` with root
  tables and `forall` ScopedPredicates when columns resolve.

## LLM roles (optional)

Roles run only with a `StructuredCaller` and a `BudgetLease`: planner (disambiguates between documented
candidate operations only; strict enum schema), investigator (hypotheses with evidence ids and code refs),
reviewer (plan critique -> warnings), fix proposer. Evidence is sent as escaped JSON in an `<evidence>`
block that the system prompt declares untrusted. Outputs are cross-checked: unknown operation ids are
impossible by schema, unknown evidence ids are dropped, code refs must verify against `CodeIndex` (FT-13),
LLM hypotheses are capped at `LIKELY` and only with a verified reference, outputs that contain
instruction-like text are discarded. Any role failure (quota, policy, invalid schema) becomes a warning and
the deterministic result stands. `MOCK_RULES` (entry point `bugclone.llm.mock_rules`) make the mock
provider produce deterministic, useful outputs in CI.

## Conflicting evidence (FT-06, FP-09)

`analyze_case` compares what each modality says about the case:

* **visual**: OCR lines of screenshots/video frames (`ocr_text`, `visual_ocr_text`; reference screenshots
  are excluded, they show the expected state);
* **machine**: HAR/trace/log records and summaries (`http_request`, `log_record`, `summary` ...);
* **reported**: the case's observed text and reported statements.

Two subjects are compared: the HTTP status (`status_mismatch`, `failure_not_captured` when a HAR with
requests records no failure, weak `no_error_logged` when a log without ERROR records accompanies a
reported 5xx) and the values of the fields named by the expectation (`value_mismatch`, e.g. the
screenshot shows `Shipped 18`, the ledger log `shipped=15`). Facts that name another entity (`order 7`
vs the case's `order 42`) are not compared. Each `EvidenceConflict` keeps both sides with
`source_artifact_id`, `locator`, observation id, claim, values and statuses, plus an `ExpectedActualDiff`
(the expectation, the values each modality shows, the predicate check per side — `violated`/`holds` —,
the value differences with deltas, the values read from reference screenshots and links to the visual
laboratory's `visual_difference` observations).

Effects: the conflict is recorded as a `CONFLICT` observation (`data.kind = "evidence_conflict"`, id
`conflict-<fingerprint>`), the involved observations are tagged with `data.conflict_ids`, non-machine
`LIKELY` observations drop to `UNCERTAIN`, the hypotheses drop to `UNCERTAIN` (all of them on a strong
conflict), no hypothesis is added and no root cause is stated. A blocking conflict also skips the LLM
roles, withholds the plan and asks a blocking question naming both sources and locators; a non-blocking
one asks a non-blocking question and keeps the plan.

Resolution: a person answers with `conflict_resolution(...)` (a `REPORTED` observation, `trusted` =
`visual`/`machine`/`reported`/`both`) and the case is analysed again; or the visual laboratory's manual
review supersedes the misread OCR (a `corrected`/`confirmed` line on the same frame and region, or a
`rejected` one, excludes the automatic OCR line).

## Decisions

* Case title/description/expected/observed are added as `REPORTED` observations (`case-*`) with
  `UNCERTAIN` confidence; any `CONFIRMED` observation without a locator is downgraded to `LIKELY` (FR-08).
* Evidence with instruction-like text is kept as data, flagged (`data.injection_flags`,
  `data.quarantined=True`) and excluded from planning and prompts; a quarantined expectation is a
  blocking question.
* A base table wins over a view when a column name is otherwise ambiguous; two base tables -> question.
* The planner never adds credential headers; actors are synthetic account ids injected at run time.
* Fix proposals: only files already anchored by verified code refs (or routes/markers of the plan) are
  sent and may be touched; no new/deleted/renamed/binary/mode changes; <= 20 000 bytes;
  `git apply --check` runs on copies in a temporary repository (argv list, timeout). Missing git ->
  `REJECTED` with `apply_check.ran=False` and remediation text. Nothing is ever applied to the snapshot;
  `requires_approval_for_pr=True`, `auto_applied=False`.
* `CodeIndex` skips `.git`, `node_modules`, virtualenvs, build output, symlinks, `.env*`, keys and
  binaries; files > 1 MiB; at most 20 000 files / 64 MiB (then `truncated=True`).
* FT-06 conflict rules (the spec names the scenario, not the rules):
  * Severity is `strong` when a visual fact contradicts a machine fact, `weak` when one side is only
    reported or when the evidence is circumstantial (`no_error_logged`).
  * A value conflict blocks only when the sides disagree on the expectation (one side violates the
    predicate, the other satisfies it) and it is strong; disagreeing values on which both sides agree
    about the predicate are flagged, not blocking.
  * A status conflict blocks when it is strong, unresolved and the plan depends on the status (the
    expectation or the reference failure is a status). Without any runnable environment the conflict
    still blocks: `NEEDS_INPUT` instead of `HYPOTHESIS_ONLY`.
  * Machine `CONFIRMED` observations are never lowered; the conflict lowers what is contested (OCR,
    reports) and the hypotheses.
  * Conflict ids and fingerprints derive from artifacts and locators, not observation ids, because the
    API stores every observation under a new id; re-analysis updates the stored conflict observation
    instead of adding one.
  * A resolution applies to the conflict with the same fingerprint; any new contradicting evidence
    produces a new conflict.
* Automatic OCR lines are superseded by a reviewed line of the same artifact and frame whose region
  overlaps by IoU >= 0.5 (`data.ocr_bbox` is used when the reviewer moved the box); rejected lines are
  excluded.

## Limitations

* Planning is lexical (stems, documented examples). Unusual naming produces questions rather than plans;
  the LLM planner can only choose among the documented candidates it is shown.
* JS/TS symbols and routes use regular expressions (no full parser); Express sub-router mount prefixes are
  matched as path suffixes.
* The DDL reader covers PostgreSQL `CREATE TABLE`/`VIEW`/`ALTER TABLE ... ADD FOREIGN KEY/PRIMARY KEY`.
* Response fields inside arrays are not addressable by the oracle JSONPath subset and are not used.
* Fix-proposal diffs assume LF files (`core.autocrlf=false`).

## Contract gaps

* `Hypothesis` has no confidence field: confidence is encoded as an `INFERRED` observation
  (`data.kind = "hypothesis_confidence"`, id `conf-<hypothesis id>`); use `hypothesis_confidence(result)`.
* `AppSpec` has no oracle commands: they are read from `bugclone.app.yaml` `oracle_commands`
  (`ApprovedCommand` fields + optional `description`).
* `FixProposal` / `FixApplyCheck` are local models (the API DTO `FixProposalOut` is a projection:
  `diff` must be stored as an artifact to obtain `diff_artifact_id`).
* `x-bugclone-roles` / `x-roles` OpenAPI extensions declare which synthetic roles may call an operation.
* Resolved in contracts 0.11: `EvidenceConflict`, `ConflictEvidence`, `ConflictResolution` and the
  `ConflictKind` / `ConflictModality` / `ConflictTrust` literals live in `bugclone_domain` and are
  re-exported by `bugclone_analysis.conflicts` (`Modality`, `ConflictKindName` and `Trusted` stay as
  aliases). `analyze_case` fills the typed `AnalysisResult.conflicts` and still records each conflict as
  a `CONFLICT` observation (`data.kind = "evidence_conflict"`, `data.conflict` = the dump), so older
  readers keep working; `evidence_conflicts(result)` prefers the typed field. The API projects it into
  `AnalysisOut.conflicts` and records resolutions through `conflict_resolution(...)` on
  `POST /cases/{id}/conflicts/{conflict_id}/resolution`.
* `MissingInput` has no structured target: conflict questions use the field
  `evidence_conflict.<conflict id>`.

## Cross-package requests

* Handled in wave 4 by the API: `AnalysisResult.conflicts` / `AnalysisOut.conflicts`, the resolution route
  (stored with `conflict_resolution(..., created_at=...)` before the next run), and visual-laboratory
  reviews persisted as case observations (`timeline_observations`, deterministic ids, updated in place).
* orchestrator: build the `StructuredCaller` with `scanner=bugclone_llm.privacy_scanner(canaries=...,
  sensitive_values=...)` (the case's declared canaries and sensitive values), and pass the case's stored
  observations (including `evidence_conflict_resolution` and visual review observations) to
  `analyze_case`.
* root: add `bugclone-analysis` to the `bugclone-api` dependencies so the API image can record resolutions.

## Tests

`uv run pytest packages/analysis` — golden plans for the four demo apps (order overshipment, invoice
total HTTP 500 + `TOTAL_OVERFLOW`, data-only SQL aggregate and command oracle, warehouse allocation and
re-sent confirmation), NEEDS_INPUT questions, screenshot-only HYPOTHESIS_ONLY, injection quarantine,
LLM role cross-checks with the mock provider, budget/egress, code index, fix proposals (`git apply --check`
tests skip cleanly when git is absent), FT-06 evidence conflicts (`test_analysis_conflicts.py`; end to end
with bugclone_media in `test_analysis_conflicts_media.py`, whose real-OCR variant is marked
`docker`/`slow`/`e2e` and needs the `bugclone/media-tools:dev` image), privacy pre-egress scanning of
analysis prompts (`test_analysis_privacy_egress.py`).
