# Demo scripts

## `setup_demo_repos.py`

Builds `{BUGCLONE_HOME}/demo-repos/<demo>` (default `~/.bugclone`) for each app in `examples/`:
commit 1 is the bugged revision, commit 2 applies the demo's `patches/*.patch`. Commits use the
fictional identity `BugClone Demo <demo@example.invalid>` and fixed dates, so the SHAs are
reproducible. Git runs with an empty global configuration (no user hooks, no signing).

```sh
uv run python scripts/demo/setup_demo_repos.py [--home DIR] [--demo NAME ...]
```

Prints `{"<demo>": {"path", "bugged_sha", "fixed_sha"}}` as JSON on stdout, with progress
(`created` / `unchanged` / `replaced`) on stderr. Reruns are idempotent:

* an up-to-date repository is left alone;
* an outdated or locally modified demo repository (one that contains only demo-identity commits)
  is rebuilt;
* any other existing directory is never touched (exit code 2).

Exit code 3 means git is missing or a git step failed.

The demo's `bugclone.app.yaml` is committed without its `patches:` list. The demo repositories
do not contain `patches/`, so the list would name patch files the app adapter cannot find. The
manifests under `examples/` keep the list.

## `discovery_demo.py` (`just demo-discovery`)

The Master §19.8 discovery demo: a discovery campaign on the bugged `warehouse-crm` revision finds
the unannounced allocation over-commit, the verification gate makes the finding `VERIFIED_DEFECT`,
the same campaign on the fixed revision is the negative control, and the finding's signed capsule is
exported and replayed offline in a fresh home. Subcommands `run`, `replay` and `all`; see
[Autonomous discovery](../../docs/discovery.md#demo-from-discovery-to-a-replayed-capsule). It uses the
in-process API (or `--api-url`) and reuses the benchmark runner's SDK driver and the locked
DiscoveryBench scenario definition, so the demo and the benchmark exercise the same product path.

## `run_demo.py` (`just demo`)

The full product flow against a RUNNING stack (`just build-images`, then `just up`). It uses only
`bugclone_sdk` and the command line tools, never the database or internal modules. `--case` picks
the demo app (`--list-cases` prints them):

| Case | Profile (Master §17) | Report | Plan by default |
|---|---|---|---|
| `demo-order-system` (default) | UI + API + PostgreSQL | shipping order 1042 ships 18 of 15 units | the analysis plan, else the approved oracle |
| `demo-api` | API only (Node.js) + PostgreSQL | `GET /invoices/2077/total` answers 500 `TOTAL_OVERFLOW` | the approved oracle |
| `demo-data-only` | data only (PostgreSQL + report tool) | the revenue report counts split payments twice | the approved oracle |
| `warehouse-crm` | API + PostgreSQL with synthetic role accounts | confirming reservation 30152 allocates 18 of 15 units | the approved oracle |

`warehouse-crm` calls its API as the synthetic account `operator-01`. Its runs need the actor
tokens that the orchestrator mints after every fixture load (`AppSpec.auth`). Without them every
request ends `actor_credentials_missing`, and the failure reason says so.

The steps:

| Step | What happens |
|---|---|
| connect | `/readyz` and `/me`. The API is `--api-url`, else `BUGCLONE_API_URL`, else the port that `--stack-project` publishes (`docker compose port api 7460`), else `http://127.0.0.1:7460`. The token is `BUGCLONE_TOKEN` or `{BUGCLONE_HOME}/token` |
| prepare demo sources | `setup_demo_repos.py --demo <case>`, then `git archive` of the bugged and the fixed commit |
| upload snapshots | `source_snapshot` artifacts (`application/x-tar`), registered as `workspace_snapshot` sources with their commit |
| create case | the case's synthetic report (title, expected, observed, category) with a synthetic service log as evidence |
| analyze | prints observations, hypotheses, missing inputs and the proposed plan |
| approve plan | prints the `LAUNCH_PLAN` scope (action, approved object, materials, destinations, scope hash, expiry) and records the operator's decision |
| reproduce | runs the plan; every approval the run asks for is printed and decided the same way; requires `COMPLETED` / `VERIFIED_REPRODUCTION` |
| export capsule | requests or reuses the run's capsule, approves `EXPORT_CAPSULE` and downloads the `.bcz` |
| verify capsule | `bugclone capsule verify --manifest-hash <API record> [--public-key --require-signature]` |
| offline replay | `python -m bugclone_orchestrator replay <bcz> --source <bugged tree>` with no API and no LLM; requires `VERIFIED_REPRODUCTION`, a match with the capsule and a passing negative control |
| verify fix | `POST /capsules/{id}/verify-fix` with the fixed source; requires `VERIFIED_ON_PATCH` |

```sh
uv run python scripts/demo/run_demo.py [--case demo-order-system|demo-api|demo-data-only|warehouse-crm]
    [--list-cases] [--api-url URL] [--home DIR] [--yes]
    [--stack-project bugclone | --public-key PEM] [--plan auto|analysis|approved-oracle]
    [--work-dir DIR] [--timeout 3600] [--summary-json FILE]
    [--skip-offline-replay] [--skip-verify-fix]
```

The summary lists the run, capsule and fix verdicts, the minimal dataset (rows and bytes against
the baseline), every approval decided and the time of each step. `--summary-json` writes the same
data as JSON. Exit codes:

* 0: every step succeeded;
* 1: a step failed or a verdict was not the expected one;
* 2: blocked (prerequisite missing, approval declined or impossible, input missing);
* 3: timeout.

The failing step and the exact reason go to stderr. Tokens are never printed. `run_demo` and
`DemoOptions` can also be imported (the end-to-end test `tests/e2e/test_stack_e2e.py` does this).

### Decisions

1. **Approvals stay human decisions.** On a terminal the script asks before each approval. `--yes`
   is the operator's explicit decision to approve exactly the scopes the script prints. It records
   them with the comment "approved by the operator running scripts/demo/run_demo.py". Without a
   terminal and without `--yes`, the script stops at the first approval with exit code 2. A declined
   approval is sent to the API as `reject`.
2. **The plan comes from the analysis or from the demo's approved oracle.** With `--plan auto`
   (the default of `demo-order-system`), the deterministic plan is used when the analysis is
   `PLAN_READY`. Otherwise the reviewed `examples/<case>/oracle.yaml` is submitted as a
   human-authored plan (planner `human`) whose fixture strategy carries the demo's declared trigger
   predicates (`examples/<case>/reference/trigger.json`) and their tables as root tables. The
   other cases default to `--plan approved-oracle`: their analysis plans are not specific enough
   for the planted defect. The summary says which plan ran (`plan_source`). `--plan analysis` never
   falls back.
3. **The offline replay uses `python -m bugclone_orchestrator replay`.** `bugclone replay` cannot
   take an extracted source tree or the dependency-egress grant, and a workspace-snapshot capsule
   needs both (the demo image installs its dependencies at build time). Dependency egress is passed
   only when the operator approved it for the server run.
4. **Download after approval.** The capsule is downloaded with `download_artifact_to(capsule.artifact_id)`
   after `EXPORT_CAPSULE` is approved. `CapsuleOut.pending_approval_id` stays set after approval,
   so `download_capsule` would refuse.
5. **Signature trust anchor.** `--stack-project NAME` reads the capsule signing public key from that
   compose project's worker (`/var/lib/bugclone/keys/capsule-ed25519.pub.pem`), and `--public-key`
   takes a PEM file. Without either, only integrity and the manifest hash recorded by the API are
   checked, and the summary says "signature not checked".
6. **The host replay uses the engine image.** When neither `BUGCLONE_ENGINE_BIN` nor
   `BUGCLONE_ENGINE_IMAGE` is set, the replay runs the oracle engine from `bugclone/engine:dev`.
7. **One registry of demo cases.** `CASES` holds each case's synthetic report, evidence log, oracle
   and default plan, so the end-to-end test and `just demo --case` run the same flow. The fourth
   case, `warehouse-crm`, uses only the trigger `allocation-overcommit-trigger`; its second
   declared trigger belongs to the non-idempotent carrier event defect, which has its own patch.
8. **The stack's API port is discovered.** `--stack-project` with no `--api-url` and no
   `BUGCLONE_API_URL` reads the published API port from `docker compose port`, so `just demo` also
   works for a stack started with ephemeral ports.
9. **Failure reasons name the infrastructure.** When a run does not verify, the reason lists the
   run report (summary, limitations, verification reasons) and the notes of oracle results that
   had an infrastructure failure. A missing actor token shows up there as
   `actor_credentials_missing:<actor>`.
10. **The analysis is awaited and a rolled-back `409` is retried.** The demo polls the analysis
    while its `status` is `PENDING` or `RUNNING`; before, it stopped waiting at `RUNNING` and
    submitted its plan while the worker was still recording the result, which the API answered with
    `409 VERSION_CONFLICT` (`demo-api`, 2026-12-21, workflow run 50802200360). The API no longer
    rejects a plan submission or run start for that reason (the plan link and the case's run state
    are conditional updates). Should the API still answer `VERSION_CONFLICT` (or `CONFLICT`) after
    rolling the request back, the demo retries the plan submission and the run start up to five times
    with the same idempotency key, so at most one plan approval request and one run exist. The run
    start conflict was observed once in the 2026-12-20 end-to-end run (`demo-order-system`, right
    after the plan approval).
11. **The bugged demo repository does not ship the fix.** `setup_demo_repos.py` removes `patches/`
    and the top-level `patches:` list of `bugclone.app.yaml` from the bugged commit (since
    `8458924`), so the manifest never names missing files. Keeping `patches/` in both commits, as
    the orchestrator and benchmark runner READMEs suggested, would put the known-good fix into the
    revision that analysis and reproduction read; the request is resolved this way instead.
