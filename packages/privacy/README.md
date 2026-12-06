# bugclone-privacy

Local, deterministic privacy toolkit used before anything leaves the trusted boundary (Master §9,
FR-05, TH-05, TH-13, T-10, NFR-24): secret and personal-data detectors, typed redaction, canaries,
the export leak gate and log redaction. No network access, no model calls.

## Public API (`bugclone_privacy`)

| Symbol | Purpose |
|---|---|
| `scan_text(text, *, canaries=(), sensitive_values=()) -> ScanResult` | Detect and redact a string |
| `scan_json(value, **same) -> ScanResult` | Recursive scan of JSON-like data (keys, values, `name`/`value` pairs, embedded JSON strings, URLs, query params, base64 blobs) keeping the same shape |
| `redact_headers(headers) -> dict[str, str]` | Credential headers -> typed placeholders, other values scanned |
| `redact_url(url) -> str` | Userinfo passwords, secret query/fragment values (by name and by decoded content), personal data |
| `make_canary(kind="token") -> str` | `bcx_canary_<32 hex>` (kinds: `token`, `password`, `api_key`, `email`, `url`) |
| `leak_gate(files, *, canaries=(), sensitive_values=(), scope="listed-export-files") -> PrivacyReport` | Export gate over explicit files (zip/gzip recursion, images, PDFs, unknown binaries) |
| `RedactingLogFilter`, `install_log_redaction()` | TH-13 logging filter (message, args, `extra`, exceptions, stack info) |
| `PrivacyFinding`, `ScanResult`, `PrivacyReport` | Result models; findings carry `excerpt_hash`, never raw excerpts |
| `redact_text`, `placeholder`, `classify_key`, `classify_url_param`, `header_kind`, `excerpt_hash`, `set_excerpt_hash_key` | Helpers |
| `report_reserved_email_domains()` | Context manager: within the block, addresses at reserved domains are reported too (detector tests, NFR-29) |

Redaction writes typed placeholders: `[REDACTED:email]`, `[REDACTED:token]`, `[REDACTED:password]`,
`[REDACTED:api_key]`, `[REDACTED:authorization_header]`, `[REDACTED:cookie]`,
`[REDACTED:connection_string]`, `[REDACTED:private_key]`, `[REDACTED:card_number]`, `[REDACTED:iban]`
(kind `bank_account`), `[REDACTED:national_id]` (kind `national_id`), `[REDACTED:phone]`, `[REDACTED:ip_address]`, `[REDACTED:canary]`,
`[REDACTED:sensitive_value]`, `[REDACTED:secret]` (high-entropy value next to a secret-like key).

### Detectors

* Secrets: PEM private keys (also truncated blocks), AWS access key ids and secret keys, GitHub
  (classic + fine-grained), GitLab, Slack tokens and webhooks, Google API keys, Stripe secret keys,
  `sk-` LLM API keys, npm/PyPI tokens, JWTs, passwords in URL userinfo, DB connection strings (URL and
  ADO.NET forms), `Authorization`/`Proxy-Authorization`, `Cookie`/`Set-Cookie` header lines,
  `Bearer`/`Basic`/... credentials, CLI flags (`--password=...`), XML elements, `key=value` /
  `"key": "value"` pairs whose key is secret-like (also when nested in the value of another pair:
  `{"text": "reading sessionid=..."}`, `note: password=...`, up to 3 levels), high-entropy strings
  next to secret-like keys. Typed SHA-256 digests -- 64 lowercase hex characters, optionally
  `sha256:`-prefixed, as the value of a field whose name ends in `hash`, `sha256` or `digest`
  (`manifest_hash`, `snapshot_sha256`, `image_digest`) -- are fingerprints and are not reported,
  except password digests (`password_hash`), which an unsalted SHA-256 does not protect.
* Personal data: e-mails (RFC 2606/6761 reserved domains such as `example.com`, `*.test`,
  `*.invalid` are treated as fictional and not reported, unless `report_reserved_email_domains()` is
  active), phone numbers, payment cards (issuer
  prefix + Luhn), IBAN (country length + mod-97), US SSN, UK NINO and keyword-anchored national ids,
  globally routable IPv4/IPv6 addresses.
* Canaries: the `bcx_canary_<hex>` pattern is always active; extra canaries and exact
  `sensitive_values` (case-insensitive) are matched literally.
* Encodings: base64/base64url blobs that decode to text are scanned recursively (depth 3);
  percent-encoded URL parameters/path segments and nested URLs are decoded and scanned; JSON
  embedded in strings is parsed and scanned.

Overlapping spans are merged before replacement, and redaction is re-applied until no detector
matches (max 3 passes, otherwise the result is `blocked` with a note), so a planted value cannot
survive partially. Property tests (`tests/test_properties.py`) assert that planted secrets,
canaries and sensitive values never appear in redacted output, nested JSON or log output.

### Gate semantics

* `ScanResult.blocked` — raw input contained secrets/credentials/canaries/exact sensitive values
  (`BLOCKING_KINDS`) or could not be fully scanned; the raw form must not cross the boundary.
* `leak_gate`: `BLOCKED` on any blocking finding or unscannable content (unknown binary, corrupt or
  encrypted archive entry, nesting/size budget exceeded); `NEEDS_REVIEW` on personal data,
  high-entropy findings and media that needs a human preview (images, PDFs, video: only embedded
  text strings are machine-checked); `PASSED` otherwise. Every report starts with a scope
  disclaimer: detection is best effort and does not prove anonymity (Master §9).

## Decisions

* `excerpt_hash` is `hmac-sha256:<first 32 hex>` with a process-local random key (override with
  `set_excerpt_hash_key`); a plain SHA-256 of a low-entropy PII value could be brute-forced (§9.3).
* Personal data (including payment cards) yields `NEEDS_REVIEW`, not `BLOCKED`: synthetic data may
  legitimately contain card-shaped values; secrets and canaries always block.
* Private, loopback, link-local and documentation IP ranges are infrastructure, not personal data,
  and are not reported; `Product/1.2.3.4` user-agent tokens are ignored.
* Sensitive values shorter than 4 characters are not matched (they would match almost anything);
  this is stated in the notes.
* Secret-like *names* are split into tokens (`apiKey` -> `api key`); metadata names such as
  `token_type`, `max_tokens`, `password_reset_url`, `expires_at` are not treated as secrets.
* In `scan_json`, a secret found inside an object *key* is redacted in the key and in the reported
  JSON path, so locations never leak values.
* `RedactingLogFilter` formats the message once and replaces `msg`/`args`; exceptions are rendered,
  redacted and stored in `exc_text` (`exc_info` cleared). Attach it to handlers
  (`install_log_redaction`) — logger-level filters do not see propagated records.
* Typed SHA-256 digests are exempt only when the field name declares a digest and the value has the
  exact typed shape (wave 4, INTERFACES 7): capsule manifests, AppSpecs and run records carry many
  `*_hash` / `*_sha256` fingerprints that used to trip the high-entropy rule and block exports.
  Upper-case hex, truncated digests and digest-shaped values under other names keep their findings.
* Reserved e-mail domains stay fictional by default (demo data uses `example.invalid`);
  `report_reserved_email_domains()` is a `ContextVar` switch, so it covers the current context only
  (asyncio tasks and `asyncio.to_thread` inherit it; plain worker threads do not). Tests plant their
  synthetic addresses on reserved domains (NFR-29) and turn the switch on to prove redaction.

## Contract gaps

* Resolved in 0.11: IBANs are reported as `FindingKind.BANK_ACCOUNT` (rule `iban`) and national ids
  as `FindingKind.NATIONAL_ID` (rules `national_id_*`); both need review, neither hard-blocks.
* `ScanResult` additionally carries `notes: list[str]`, and `PrivacyReport` carries
  `counts_by_kind: dict[str, int]` (additive to the guide §6 signatures).

## Limitations

* Regex/checksum detection is best effort (Master §9.3): free-text person names, addresses and
  context-only identifiers are not detected; images, PDFs and video need human review.
* `leak_gate` budgets: archive nesting depth 3, 10 000 entries, 256 MiB per entry, 1 GiB expanded
  in total; exceeding them blocks the export instead of silently skipping content.

## Tests

`uv run pytest packages/privacy -q` (unit + Hypothesis property tests, no Docker needed).
