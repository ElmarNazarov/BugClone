# bugclone-llm

Model providers and the guarded structured-output caller (guide §6). Everything goes over `httpx`;
no vendor SDK is used.

## Public API

* `ProviderConfig` (`kind`: `mock` | `ollama` | `openai_compatible` | `openai` | `anthropic`, `base_url`,
  `model`, `api_key_ref`, `timeout_s`, plus `max_retries`, `backoff_base_s`, `max_response_bytes`,
  `context_limit`, `supports_vision`, `input_cost_per_mtok`, `output_cost_per_mtok`, `fixtures_dir`,
  `replay_only`).
* `get_provider(config)` / `provider_from_env()` / `config_from_env()` — env vars
  `BUGCLONE_LLM_PROVIDER`, `BUGCLONE_LLM_MODEL`, `BUGCLONE_LLM_BASE_URL`, `BUGCLONE_LLM_API_KEY_REF`,
  `BUGCLONE_LLM_TIMEOUT_S`, `BUGCLONE_LLM_FIXTURES_DIR`, `BUGCLONE_LLM_REPLAY_ONLY`. The default is the
  mock provider. No model id is hard-coded for real providers: `BUGCLONE_LLM_MODEL` (or `model`) is required.
* Providers: `MockProvider` (fixture replay keyed by request hash, then deterministic rules, then a
  minimal schema-valid instance), `RecordingProvider` (records replay fixtures without prompts),
  `OllamaProvider` (`/api/chat`, `format` = JSON schema), `OpenAICompatibleProvider`
  (`/v1/chat/completions`, `response_format: json_schema`), `OpenAIProvider`, `AnthropicProvider`
  (Messages API, structured output via forced tool use `emit_structured_result`).
* `StructuredCaller(provider, *, policy, case_allows_external, approved_external, scanner=None, max_repairs=2)`
  with `await call(request, schema, budget) -> StructuredModelResult`; `egress_decision(...)`, `preview()`.
* Egress scanning: `privacy_scanner(*, canaries=(), sensitive_values=())` (recommended: the privacy
  package's `scan_text` plus `DefaultEgressScanner`, also over decoded JSON string literals),
  `DefaultEgressScanner`, `scanner_from_privacy(scan_text, canaries, sensitive_values)`,
  `combine_scanners(*scanners)`, `with_decoded_json(scanner)`, `json_literals(text)`,
  `PrivacyScannerUnavailableError` (an `ImportError`), `PRIVACY_REMEDIATION`.

  ```python
  from bugclone_llm import StructuredCaller, privacy_scanner

  caller = StructuredCaller(
      provider,
      policy=policy,
      case_allows_external=False,
      approved_external=False,
      scanner=privacy_scanner(canaries=case_canaries, sensitive_values=case_sensitive_values),
  )
  ```
* Errors: `ModelError` (typed `ModelErrorClass`), `StructuredCallError`, `raise_for_result(result)`.
* Helpers: `validation_errors`, `minimal_instance`, `is_strict_compatible`, `request_fingerprint`,
  `estimate_tokens`.

## Call flow (`StructuredCaller.call`)

1. The schema must be a valid Draft 2020-12 object schema.
2. Egress guard: `local`/`mock` providers are always allowed; a `remote` provider needs
   `policy.external_provider_allowed`, the provider kind in `policy.allowed_providers`, the case's
   `external_provider_allowed` and an explicit approval. A denial returns `denied_by_policy` with
   `attempts=0`; nothing is sent.
3. Only `PROJECT_SANITIZED` / `PUBLIC_FIXTURE` requests and attachments leave the process.
4. Pre-egress scan of every message (canaries, keys, tokens, private keys, connection strings, cookies,
   authorization headers, card numbers, e-mail/PII). Remote: any finding blocks. Local/mock: secret-class
   findings block. The scanner is injectable (the orchestrator wires `privacy_scanner(...)`). A scanner
   that raises blocks the request with a `scanner_error` finding (fail closed).
5. Budget: each attempt reserves one call plus estimated input + clamped output tokens from the
   `BudgetLease` (in place); unused tokens are refunded from the reported usage. Exhaustion -> `quota`.
6. Provider call with transport retries (exponential backoff or `Retry-After`, max 30 s) for
   `unavailable`/`timeout`/retryable `quota`.
7. Strict JSON-schema validation; at most 2 repair attempts that echo the invalid output and the
   value-free validation problems. Still invalid -> `invalid_schema`.
8. The caller never switches provider and never falls back silently.

## Decisions

* `401` maps to `unavailable` (non-retryable, "check api_key_ref"); `403` maps to `denied_by_policy`;
  `429` is a retryable `quota` unless the body says `insufficient_quota`/billing; `413`/`400`/`422` map to
  `invalid_schema` (`unsupported_media` when the error concerns an image).
* Locality: mock -> `mock`; `openai` and `anthropic` are always `remote`; other kinds are `local` for
  loopback, `*.localhost` and single-label host names (compose service names), otherwise `remote`.
* API keys are only read via `api_key_ref` (`env:NAME`, `file:PATH` or a bare env var name). Literal
  key-looking values are rejected without echoing them; keys are held as `SecretStr`, never logged, and
  never appear in results or exceptions. Provider error messages are not copied (only type/code).
* Transport retries and schema repairs are separate budgets: a repair is a new model call and is charged.
* The mock's fallback answer is the minimal instance of the schema (first enum value, `minLength` "x"s,
  empty arrays), so roles must treat that as "no information" (analysis enums put the uncertain choice first).
* Mock rule plugins are loaded from the `bugclone.llm.mock_rules` entry-point group, only from
  distributions named `bugclone-*`.
* Recorded fixtures contain the request hash, purpose, prompt version, response and usage — no prompt text.
* Ollama `/api/show` is queried for capabilities only when the server is local.
* `privacy_scanner` imports `bugclone_privacy` lazily: bugclone-llm declares no dependency on it (the
  lock file stays unchanged) and raises `PrivacyScannerUnavailableError` with remediation when it is
  missing instead of silently falling back to the built-in scanner.
* Both scanners run and their findings are merged: the privacy package detects more kinds
  (`sessionid=`-style tokens, JSON token fields, IBAN, phone numbers), the built-in one keeps its
  provider-key patterns. Prompts embed evidence as JSON, so decoded JSON string literals are scanned as
  well: `key=value` pairs nested in a JSON value and `\uXXXX` escapes cannot hide a secret.
* `scanner_error` is a secret kind: it blocks local and remote providers alike.

## Limitations

* No streaming; responses are bounded by `max_response_bytes` (default 4 MiB).
* Token counts for budgeting are estimates (`len/4`, 1500 per image) until the provider reports usage.
* Cost is computed only when prices are configured (`cost_is_estimate=True`).

## Contract gaps

* `ProviderConfig` has fields beyond guide §6 (retries, limits, prices, fixtures); all have defaults, so
  the guide's minimal form still validates.

## Cross-package requests

* privacy: `bugclone_privacy.scan_text` misses a `key=value` secret nested inside a quoted JSON value
  (`{"text": "reading sessionid=…"}` gives no finding, the same text alone gives `token`), because the
  `key: "value"` detector consumes the outer pair. `privacy_scanner` compensates by scanning decoded
  JSON literals; a fix in the detector would protect every other caller of `scan_text`.
* orchestrator: pass `scanner=privacy_scanner(canaries=..., sensitive_values=...)` to every
  `StructuredCaller` it builds (analysis roles, fix proposer).

## Tests

`uv run pytest adapters/llm` — every provider is exercised against `respx`-mocked endpoints (no real
network); structured caller egress, scanning, budget and repair behaviour; mock replay and recording;
`test_llm_privacy_scanner.py` shows that a canary or secret in a prompt never reaches a mock, local or
remote (`respx`) provider when `privacy_scanner` is wired in, and that scanners fail closed.
