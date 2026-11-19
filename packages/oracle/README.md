# bugclone-oracle

Deterministic failure oracle of BugClone (Master §6.4, §6.5, §7.1, §7.6, §7.7; FR-19, FR-21–FR-26,
FR-36, FR-42; T-11–T-15, T-18). It evaluates approved, typed `OracleSpec`s against sandbox
`ExecutionReceipt`s, derives normalized failure signatures, aggregates independent replays into a
verdict and renders the capsule tests. The LLM is never the judge: verdicts come only from this code.

Depends only on `bugclone-domain` and `pydantic`.

## Public API

| Entry point | Purpose |
|---|---|
| `validate_select(sql) -> str` | Exactly one read-only `SELECT`/`WITH … SELECT`; returns normalized SQL (comments dropped, whitespace collapsed), raises `PolicyDeniedError(details={"reason", "position"})`. |
| `is_read_only_select`, `sql_parameter_names`, `to_numeric_params(sql, params)` | Guard helpers; `to_numeric_params` rewrites `%(name)s` to asyncpg `$n` and returns positional args. |
| `jsonpath_get(obj, path)` / `jsonpath_find` | The JSONPath subset accepted by `bugclone_domain.models.oracle.validate_jsonpath` (`$`, `$.a.b`, `$.items[0].qty`). `JsonPathError` for unsupported syntax, `JsonPathNotFound` when it does not resolve. |
| `compile_oracle(spec)` / `validate_oracle_sql(spec)` | Domain compilation (`pre-N`/`rule-N` ids, executable plan) plus oracle safety checks: SQL guard, named parameters, regex safety. |
| `DefaultOracleEvaluator` | Implements `bugclone_domain.protocols.OracleEvaluator`: `await evaluate(spec, receipt, reference)` and `evaluate_sync(spec, receipt, reference, *, run_index=1, is_negative_control=False) -> OracleResult`. |
| `derive_signature(spec, receipt, failed)` | Normalized `FailureSignature` of the failed expected assertions. |
| `signatures_match(observed, reference, policy)` | `(matched, reasons)`; `matches_declared(observed, spec)` compares with the declared `reference_failure` before a baseline exists. |
| `reference_from_result(result, *, run_id, provenance)` | Freezes a strict `MATCHED_FAILURE` as a `ReferenceSignature` (`baseline`, `discovery_episode`, `declared`, `capsule`). |
| `aggregate_verification(results, negative_control, *, required=3, has_reference=True, symptom_only=False)` | `VerificationSummary` with the verdict (FR-25). |
| `fix_verdict(on_patch, patch_control, baseline_still_fails)` / `explain_fix_verdict` | `FixVerdict` for a patch (FR-42, T-18). |
| `render_pytest(spec, *, api_base_env="BUGCLONE_API_BASE")` | Capsule `tests/test_api.py` (self-contained pytest module). |
| `render_playwright(spec)` | Capsule `tests/test_ui.spec.ts` (`@playwright/test`) or `None` without UI. |
| `bugclone_oracle.testing` | Builders of synthetic receipts/results for consumers' tests (`make_receipt`, `http_obs`, `sql_obs`, `command_obs`, `ui_obs`, `make_result`). |

## Outcome rules (`DefaultOracleEvaluator`)

Evaluated in order; the first that applies wins.

1. Compilation: SQL guard denial → `POLICY_DENIED`; invalid spec (unknown references, unsafe regex,
   missing SQL parameters) → `INCONCLUSIVE`. A reference whose `signature_id` does not hash its
   signature → `INCONCLUSIVE`.
2. Infrastructure → `CANCELLED` > `POLICY_DENIED` > `TIMEOUT` > `INFRA_ERROR` (run flags, unhealthy
   target, runner errors, unavailable browser, requests/SQL that did not complete, commands that did
   not start, browser crashes, and a failing command whose output reports a timeout unless the
   reference failure itself is a timeout — T-11). No assertions, `infrastructure_ok=False`; such
   results can never match.
3. Not every action reached, or a UI step of `setup`/`actions` failed → `INCONCLUSIVE`.
4. Preconditions (`pre-N`, plus implicit 5xx of `setup` requests) failing or unresolved →
   `INCONCLUSIVE` with `preconditions_pass=False` (unless `match.require_preconditions` is false).
5. Expected checks (`rule-N`, plus implicit `server-error:<request>` failures for 5xx responses of
   `actions`/`observe` requests that no `http_status` check governs): no violation → `PASS`
   (`INCONCLUSIVE` if a check is unresolved); violations → signature compared with the reference
   (or the declared `reference_failure`): match → `MATCHED_FAILURE`, otherwise `DIFFERENT_FAILURE`
   (T-12).

`AssertionResult.passed=False` always means a violated rule. Checks that cannot be evaluated are
listed in `notes`, never as assertions.

## Verdict rules (`aggregate_verification`)

* Only strict matches count: `MATCHED_FAILURE` + preconditions passed + infrastructure ok + an observed
  signature. Duplicate `(run_id, run_index)` pairs and negative-control results passed as replays are
  ignored and reported.
* `VERIFIED_REPRODUCTION` needs ≥ `required` (minimum 3) replays, all strict matches with one
  signature, one candidate and one reference id, a negative control that `PASS`-ed cleanly, and a
  reference (T-13, §20.5).
* No reference, or `symptom_only` → at most `SYMPTOM_REPRODUCED` (T-15); a failed negative control →
  `CANDIDATE`.
* Partial agreement: `FLAKY` if a replay disagreed (PASS / DIFFERENT_FAILURE / other signature),
  `CANDIDATE` if the others only failed to complete (T-14).
* No match: `NO_REPRODUCTION` (all PASS/DIFFERENT), `INCONCLUSIVE`, or `NOT_EVALUATED` when every
  replay was an infrastructure outcome.

`fix_verdict`: no runs → `NOT_TESTED`; any `MATCHED_FAILURE`/`DIFFERENT_FAILURE` on the patch or in
the patch's negative control → `REGRESSION_FOUND`; all runs and the control clean `PASS` and the
baseline re-checked and still failing → `VERIFIED_ON_PATCH`; anything else → `INCONCLUSIVE`.

## Generated capsule tests

`tests/test_api.py` embeds the compiled oracle (SQL normalized by the guard), the shared check
semantics (`bugclone_oracle.semantics`, copied verbatim from the `EMBED` region) and the scenario
runtime (`render/_pytest_runtime.py`). It needs `pytest` and `httpx`; `psycopg` 3 only when
`BUGCLONE_DB_DSN` is set. Environment: `BUGCLONE_API_BASE` (required), `BUGCLONE_DB_DSN`,
`BUGCLONE_ACTOR_TOKEN_<ACTOR>`, `BUGCLONE_PAYLOAD_DIR` (default `../fixtures/payloads`). Tests FAIL
while the bug is present and PASS when it is fixed; configuration problems, an unreachable target and
unmet preconditions are ERRORs; UI/command/log checks are SKIPPED with the reason.

`tests/test_ui.spec.ts` replays HTTP actions through `APIRequestContext` and UI actions in the page,
asserts UI preconditions with `expect` and UI expected checks with `expect.soft`. Environment:
`BUGCLONE_WEB_BASE` (required), `BUGCLONE_API_BASE`, `BUGCLONE_ACTOR_TOKEN_<ACTOR>`,
`BUGCLONE_PAYLOAD_DIR`.

Both renderers are deterministic (same spec → byte-identical output) and refuse unsafe oracles.

## Decisions

* **Own SQL lexer instead of a parser dependency** (no new dependency; exact PostgreSQL lexical rules
  for statement boundaries): comments (nested), standard/`E''`/`B''`/`X''`/`N''`/dollar-quoted
  strings and quoted identifiers are tokenized; a backslash inside a standard string is rejected
  (meaning depends on `standard_conforming_strings`); `U&` escapes, non-ASCII characters outside
  literals, NUL bytes, unterminated literals/comments and unbalanced parentheses are rejected.
  Keywords are denied only unquoted (`"update"` is a valid column), dangerous functions anywhere,
  prefix families (`pg_ls_`, `lo_`, `dblink`, `pg_advisory_` …) only in call position,
  `query_to_xml`-style functions and secret catalogs (`pg_authid`, `pg_shadow` …) anywhere.
  `current_setting` is denied (can read server configuration). The guard is defence in depth: the
  executor must still use a READ ONLY transaction with a statement timeout (the generated test does).
* **SQL parameters** are named `%(name)s` placeholders (psycopg pyformat) whose names must equal the
  `params` keys; `$n` placeholders are rejected in specs. With parameters a literal `%` is written
  `%%` (psycopg rule); `to_numeric_params` converts for asyncpg.
* **JSONPath** mirrors the domain regex exactly (including its `re.match` trailing-newline quirk and
  Unicode digits) so that every path the domain accepts resolves; indexes beyond 18 digits never
  resolve.
* **Comparison**: numbers compare numerically (`1 == 1.0`), a numeric string is coerced only against
  a number, booleans never equal numbers, ISO timestamps order chronologically; incomparable operands
  leave the check unresolved instead of failing it.
* **Regex safety** (`matches`, `ui_text.regex`): ≤ 200 characters, no backreferences, no repeated
  group containing a quantifier or alternation; subjects are cut to 10 000 characters. Unsafe
  patterns are rejected at compile time.
* **Normalization**: `uuid`, `timestamp` (date *and* time) and `hex_id` (≥ 16 hex digits with a letter
  and a digit) are masked in text; `integer_id` masks integer values of `id`/`*_id`/`*Id` keys;
  `dynamic_fields` become `<dynamic>`, which matches anything in normalized structural equality.
  Scalars are compared raw (masking applies to structured equality and extracted error codes).
* **`http_status` without `equals`/`one_of`** means 2xx. A 5xx of a request not governed by an
  `http_status` check is an implicit failure `server-error:<request>` (unexpected server errors are
  never silently ignored).
* **An absent response path is unresolved, not violated** (reviewed in wave 3 and kept; Master §6.5
  "`assertion.passed=false` означает нарушение проверяемого правила", §7.1 INCONCLUSIVE "данные не
  позволяют сделать вывод"; FR-21, FR-22, NFR-22, T-12). A `compare`/`sql_value`-style value
  reference to a response path that does not exist — typically the error body of a non-2xx response
  — cannot say whether the rule holds, so the check is unresolved: it is listed in `notes`, never as
  a failed assertion, and the run can be neither `PASS` nor `MATCHED_FAILURE` (a matching signature
  with an unresolved check is `INCONCLUSIVE`). Failures stay visible through the checks that do
  apply: the `http_status` check of the request, or the implicit `server-error:<request>` check for a
  5xx. A plan that wants absence to count as a violation states it with `json_field … exists: true`.
  Pinned by `tests/test_unresolved_paths.py`.
* **SQL value paths** `$[n]` of a single-column row resolve to the column value
  (`SELECT count(*) …` → `$[0] eq 0`).
* **UI observations** are mapped to plan steps through `phase`/`action_index`/`step_index`; a
  `ui_visible`/`ui_text` check is evaluated against observations of steps whose target equals the
  check selector. A `ui` ValueRef `ref` is `"<action_index>:<step_index>"` or a `testid`.
* **Signature identity** (Master §6.4): operation from the approved spec (never from the receipt):
  the failed check's request executed in `actions`, else the last HTTP action, else
  `command:<id>`/`sql:<name>`. Stable markers are observed when present in bounded evidence text, when
  equal to a failed check id, or — for oracle-defined categories (`invariant_violation`,
  `contract_violation`, `ui_state`, `visual`, `event_order`) — when the declared failed checks
  failed. Error codes are extracted from common JSON error shapes and masked. A reference without an
  operation/failed checks or without a marker/error code/predicate never matches (an HTTP status alone
  is not an identity).
* **Unrelated timeouts** (T-11): a failing command whose output reports a timeout is `TIMEOUT` unless
  the reference failure itself mentions a timeout.
* `required < 3` is raised to 3 with a reason (FR-25) rather than raising an exception.
* `fix_verdict`: a failure that persists on the patch is `REGRESSION_FOUND` (the patch does not fix
  it); `baseline_still_fails=None` is `INCONCLUSIVE`.
* Generated pytest: payloads default to `<capsule>/fixtures/payloads/<body_ref>.json`; actor tokens
  come from `BUGCLONE_ACTOR_TOKEN_<ACTOR>` and are sent as `Authorization: Bearer`; redirects are not
  followed; path variables are URL-encoded, query variables are not pre-encoded; the scenario runs
  once per module; scenarios with interactive UI steps, commands or events outside `observe` are
  skipped (they need `bugclone replay`).
* Generated Playwright spec: selector criteria are combined with `Locator.and`; a `browserName` guard
  keeps the approved browser; scenarios with commands/events or mixed browsers render an explicit
  `test.skip` with the reason.

## Contract gaps

* `UiObservation` carries no selector; UI checks are mapped through the plan's step indexes. A check
  on an element that no step targeted stays unresolved (`INCONCLUSIVE`). Suggested: the domain
  compiler appends observe probes for UI checks, or `UiObservation` gains `selector`.
* `bugclone_domain.models.oracle.validate_jsonpath` uses `re.match` with `$`, so a trailing newline is
  accepted (`"$.a\n"`); `fullmatch` would be stricter. Mirrored here for consistency.
* `OracleSpec` has no field for SQL parameter style; the named `%(name)s` convention is a decision of
  this package.
* `JsonFieldCheck.equals=None` cannot express "equals JSON null" (None means "not set").
* `ExecutionReceipt.logs_excerpt` has no phase; `no_marker` checks on logs see the whole run.

## Known limitations

* The SQL guard is lexical: it cannot know whether a user-defined function or view writes data; the
  executor's READ ONLY transaction is the backstop.
* Regex safety is heuristic (constructs known to backtrack catastrophically are rejected); Python's
  `re` is still a backtracking engine.
* The generated pytest module evaluates HTTP and SQL checks only; UI checks are asserted by the
  Playwright spec, command and log checks only inside `bugclone replay`.

## Host notes

* `psycopg` cannot be installed on the development host; the generated module imports it lazily
  only when `BUGCLONE_DB_DSN` is set. The in-process test uses a fake module; the Docker test runs
  the generated file with real `psycopg` against `postgres:16.16-alpine`.
* The TypeScript syntax test uses Node's `module.stripTypeScriptTypes` (Node ≥ 22.13) and skips
  otherwise; the Docker test runs the spec with `@playwright/test@1.66.1` in
  `mcr.microsoft.com/playwright:v1.66.1-noble`.

## Tests

```
uv run pytest packages/oracle -q                 # unit, property, renderer and Docker tests
uv run pytest packages/oracle -q -m "not docker" # without Docker
uv run ruff check packages/oracle && uv run ruff format --check packages/oracle
uv run mypy packages/oracle/src
```

Docker tests create `bctest-oracle-*` containers/networks (always removed) and need outbound network
access from Docker to install the pinned capsule requirements.
