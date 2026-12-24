# External validation cases

Inputs of the [external-validation](../../.github/workflows/external-validation.yml) workflow: BugClone used
as an external user would, through the public CLI and REST API, on small HTTP services of the maintainer's
other public projects. The checklist is [docs/operations/external-validation.md](../../docs/operations/external-validation.md).

`validate_case.sh CASE_DIR OUT_DIR` needs a running stack (`just up`), `git`, `jq` and `curl`. It clones the
project into `OUT_DIR/work` and commits, on a throwaway local branch that is never pushed:

1. **base**: the pinned upstream commit plus the onboarding files (`onboarding/` copied to the repository root,
   `onboarding.patch` applied when present);
2. **bugged**: `defect.patch`, a small synthetic defect marked `BUGCLONE-EXTERNAL-VALIDATION`;
3. **fixed**: the revert of the defect.

Each case directory holds:

| File | Content |
|---|---|
| `case.env` | `REPO_URL`, `REPO_COMMIT`, `SUBDIR` (the application directory), the case title, expected and observed text, and `EXPECT` (`verified` or `not-verified`) |
| `onboarding/` | files a user adds to onboard the service: `bugclone.app.yaml`, a `Dockerfile` where the project has none |
| `onboarding.patch` | optional source change the onboarding needs (for example binding to all interfaces in the sandbox) |
| `defect.patch` | the synthetic defect |
| `report.log` | the synthetic bug report attached to the case |
| `plan.yaml` | the human-written `TestPlan` (oracle and trigger predicates) submitted with `bugclone plan submit` |

All data is synthetic. The upstream repositories are only read.
