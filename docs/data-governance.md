# Data governance, retention and deletion

Every project carries a policy its Owner controls. The data parts of that policy decide how
sensitive each dataset field is, what each role sees of it, which downloads need an approval, what
happens to uploads that contain credentials, and how long material is kept (Master §9.3, FP-32,
FT-23, T-25). This page is for project Owners and operators.

## Where the policy lives

The policy is part of the project: `GET /api/v1/projects/{project_id}` shows it and
`PATCH /api/v1/projects/{project_id}` with a `policy` object (`ProjectPolicy`) changes it. Every
change bumps the project's policy version and is recorded in the audit chain with the names of the
changed fields. Only the Owner may change it.

```json
{
  "policy": {
    "retention": {"restricted_days": 7, "sanitized_days": 30, "metadata_days": 90},
    "data_governance": {
      "default_field_level": "internal",
      "field_classifications": [
        {"store": "*", "table": "customers", "column": "email", "level": "sensitive", "note": "contact data"},
        {"store": "billing-db", "table": "cards", "column": "token", "level": "secret"}
      ],
      "masked_views": [{"role": "reviewer", "max_visible_level": "internal", "mask": "type_only"}],
      "download_approval_classifications": ["PROJECT_RESTRICTED"],
      "secret_upload_action": "reject"
    }
  }
}
```

## Field classifications and masked views

* `field_classifications` give a dataset column (`store` / `table` / `column`, `*` matches any store
  or table) a level: `public`, `internal`, `sensitive` or `secret`. When several entries match, the
  most restrictive level wins; unclassified columns get `default_field_level`.
* `masked_views` set, per role, the highest level a member of that role sees in evidence views.
  Values above it are masked: `redact` shows `[MASKED:<level>]`, `type_only` shows only the type,
  `drop` removes the field. A mask never contains a hash or any other derivative of the value.
  `secret` values are masked for every role.
* Without a configured view the defaults apply: Owner up to `sensitive`, Developer and Reviewer up to
  `internal`, Operator and agent tokens `public` only. A caller without a project role never sees
  more than `public` fields.

## Downloads that need an approval

Artifacts whose classification is listed in `download_approval_classifications` (for example
`PROJECT_RESTRICTED`) are downloaded only with a single-use `DOWNLOAD_ARTIFACT` approval bound to the
artifact, its content hash and the requester. Other downloads use short-lived signed links (at most
5 minutes, NFR-25). Download links returned by the API are relative to the API origin and include
`/api/v1`.

## Uploads that contain credentials

Every upload is scanned before anything else uses it. `secret_upload_action` decides what happens
when the scan finds credentials: `restrict` (default) keeps the artifact `PROJECT_RESTRICTED` and
blocked from any external use; `reject` refuses the upload with HTTP 422 and removes the quarantined
bytes. Personal data such as e-mail addresses is handled by redaction and masking, not by this
setting.

## Retention

| Material | Default | Field |
|---|---|---|
| Restricted material (raw uploads, restricted artifacts) | 7 days | `retention.restricted_days` |
| Sanitized material | 30 days | `retention.sanitized_days` |
| Metadata and audit | 90 days | `retention.metadata_days` |

Retention runs remove what is due. Run one for a project now, or preview it first:

```http
POST /api/v1/projects/{project_id}/retention-runs
{"dry_run": true}
```

The answer (`RetentionRunOut`) reports the cutoffs used, the artifacts deleted and the bytes removed,
the due artifacts kept because a live run still uses them, metadata rows pruned per table, what is
left for the next run (`remaining_due`, the batch limit) and the audit event that records the run.
`bugclone gc` (dry-run by default) cleans stale local state of a single-user home.

There is no legal-hold mechanism in this revision: retention applies to every artifact of the
project once it is due and not in use. Keep material that must outlive the policy outside BugClone
or raise the retention periods.

## Deleting a case or a project

`bugclone case delete CASE_ID` (REST `DELETE /cases/{case_id}`) and `DELETE /projects/{project_id}`
only *request* deletion: a human approves a `DELETE_CASE` or `DELETE_PROJECT` approval, then an
asynchronous workflow removes the metadata rows, artifacts, capsules and sandboxes, revokes tokens and
links, and records a `DeletionManifest` (rows and objects removed per store, bytes removed, revoked
tokens, anything still pending with the reason) in the audit chain.

## Audit export

`bugclone audit export --project PROJECT_ID --since 2026-12-01` (REST `POST /projects/{project_id}/audit-exports` with an optional
`since` / `until`) produces a JSONL export of the project's audit chain as a `PROJECT_SANITIZED`
artifact, with the event count, the head hash and whether the hash chain verified when the export was
taken.

## Backups

Backups contain restricted material and private keys unless taken with `--exclude-restricted`; see
[Backup and restore](backup-restore.md).

## Related pages

[Security model](security-model.md) · [Operator guide](operator-guide.md#retention-and-deletion) ·
[Concepts](concepts.md#approvals)
