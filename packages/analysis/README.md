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
* `hypothesis_confidence(result) -> {hypothesis_id: ConfidenceClass}`.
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

## Tests

`uv run pytest packages/analysis` — golden plans for the four demo apps (order overshipment, invoice
total HTTP 500 + `TOTAL_OVERFLOW`, data-only SQL aggregate and command oracle, warehouse allocation and
re-sent confirmation), NEEDS_INPUT questions, screenshot-only HYPOTHESIS_ONLY, injection quarantine,
LLM role cross-checks with the mock provider, budget/egress, code index, fix proposals (`git apply --check`
tests skip cleanly when git is absent).
