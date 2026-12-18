# Fix proposals and fix verification

BugClone separates **proposing** a fix from **proving** one. A fix proposal is a review-only patch a
model suggests from a reproduced run; it is never applied, merged or trusted by itself. A fix is
verified only when the reproduction's capsule is replayed against an approved patched source and
the oracle no longer matches while the negative control still behaves (Master §19.3, FP-17, FR-26).

## 1. Ask for a proposal

A proposal needs a completed run of the case (normally the reproduction run).

```sh
bugclone fix create CASE_ID --run RUN_ID --max-context-files 5 --wait
bugclone fix show PROPOSAL_ID --json
bugclone fix list CASE_ID
```

REST: `POST /cases/{case_id}/fix-proposals` (`FixProposalCreate`: `run_id`, `max_context_files`
1-50, `idempotency_key`) answers with a `FixProposalOut`; `GET /fix-proposals/{id}` and
`GET /cases/{case_id}/fix-proposals` follow it.

`fix wait` exits 0 when the proposal is `PROPOSED`, 12 for `NEEDS_INPUT` and 13 for `FAILED`.

| Status | Meaning |
|---|---|
| `PENDING` | Queued; the generator has not reported yet. |
| `PROPOSED` | A diff (`diff_artifact_id`), the proposed file contents (`files_artifact_id`), a rationale and the evidence it rests on (`evidence_refs`). |
| `NEEDS_INPUT` | The generator could not propose a change from the evidence it may use; the rationale says what is missing. |
| `REJECTED` | A reviewer rejected it (`bugclone fix reject`); it can no longer become a pull request. |
| `FAILED` | The generation failed; the reason is recorded. |

What the generator sees follows the project's privacy and egress policy: at most
`max_context_files` source files of the authorized revision, the oracle and the sanitized evidence.
Raw uploads and restricted data are never sent to a model provider.

## 2. Review it

Read the diff and the rationale. The proposal claims nothing: `rationale` explains the model's
reasoning and `evidence_refs` point at the observations it used, so a reviewer can check them.
Nothing in a proposal changes the case's verdict.

## 3. Optionally open a draft pull request

```sh
bugclone fix pull-request PROPOSAL_ID --repo owner/name --head bugclone/fix-1 --base main
```

`POST /fix-proposals/{id}/pull-request` records a request and opens a human approval; only after the
approval does the configured integration create a **draft** pull request (it is listed under
`bugclone integrations publications`). BugClone never merges.

## 4. Verify the fix

Register the patched revision as an approved source of the project, then replay the capsule against
it:

```sh
bugclone verify-fix capsule.bcz --source PATCHED_SOURCE_ID --json
```

`verify-fix` (REST: `POST /capsules/{capsule_id}/verify-fix`) runs the capsule's plan against the
patched source in fresh sandboxes. It exits 0 only for a verified fix: the failure signature no
longer appears in any repetition and the negative control still passes. A fix that changes the
symptom, an infrastructure error or a missing control is reported as such, never as fixed. In CI use
`--expect fix` (or `--expect defect` on the unpatched revision) to map the expected outcome to exit 0.

For comparing two revisions without a capsule round trip, a `differential` experiment runs the same
plan on `baseline_ref` and `variant_ref` and reports one arm per revision (see
[Experiments](experiments.md)).

## Related pages

[Experiments](experiments.md) · [Capsule format](capsule-format.md) · [CLI reference](cli.md) ·
[Security model](security-model.md)
