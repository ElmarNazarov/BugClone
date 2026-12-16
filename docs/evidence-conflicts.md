# Evidence conflicts

Bug reports often disagree with themselves: a screenshot shows an error banner while the HAR file
records `200 OK`, or the reporter writes "total is 0" while the log shows a computed total. BugClone
does not guess which side is right. When two evidence modalities disagree, the analysis records an
**evidence conflict**, lowers its confidence and asks a human (Master §19.7, FT-06: "UI evidence
conflicting with logs is flagged; no invented root cause").

## What is compared

The analysis compares three modalities of the same case:

| Modality | Sources |
|---|---|
| `visual` | screenshots and video frames (OCR text, visual differences) |
| `machine` | HAR files, structured logs, OTLP traces, Playwright traces |
| `reported` | the case's expected/actual text and the reporter's answers |

| Conflict kind | Example |
|---|---|
| `status_mismatch` | The screenshot shows an error page, the HAR shows a 2xx response for the same request. |
| `failure_not_captured` | The report describes a failure the machine evidence never shows. |
| `no_error_logged` | The UI shows an error but the logs of that time window hold none. |
| `value_mismatch` | A value read from a screenshot differs from the value in a response body or log. |

Each `EvidenceConflict` has a `subject` (`http_status` or a field of the expectation), a `severity`
(`strong` or `weak`), the `sides` (observation, artifact, locator, extractor, confidence, claim and
the values or statuses each side reports), an expected-versus-actual `diff` and, when a question
would settle it, a `question` for the reporter.

## What a conflict changes

* **Confidence.** A strong conflict lowers the confidence of every hypothesis
  (`confidence_impact: all_hypotheses`); a weak one lowers only the hypotheses that rest on the
  contested evidence (`contested_evidence`). A resolved conflict has no impact (`none`).
* **Planning.** A `blocking` conflict withholds the test plan until a human resolves it, so no
  sandbox is started on contradictory expectations.
* **Never a verdict.** A conflict is evidence about the report, not a reproduction result. The
  oracle and the verification gate decide verdicts; a conflict cannot make a run verified or failed.

Conflicts are listed in the case analysis (`GET /cases/{case_id}/analysis`, field `conflicts`;
`bugclone case analyze CASE_ID --json`) and in the web UI's conflict panel of the case.

## Resolving a conflict

A human states which side to trust:

```http
POST /api/v1/cases/{case_id}/conflicts/{conflict_id}/resolution
Content-Type: application/json

{"trusted": "machine", "note": "the banner is a stale cached page", "idempotency_key": "c1-resolve"}
```

`trusted` is `visual`, `machine`, `reported` or `both` — `both` records that the discrepancy itself is
the defect (for example, the UI renders an error for a successful response). The resolution is stored
as a `REPORTED` observation with the caller as author (`ConflictResolutionOut`), is audited, and the
next analysis takes it into account. It never sets a verdict. This route and the `conflicts` field
were added in contracts 0.11 and are served by API builds that include the wave-4 API work.

## Related pages

[Visual laboratory](visual-lab.md) · [Concepts](concepts.md#artifact-and-evidence) ·
[Security model](security-model.md)
