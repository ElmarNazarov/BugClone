# Automated agent record: §19.8 demo, autonomous discovery to a verified capsule

**Run recorded** 2026-12-23

> **Automated agent record, pending maintainer acceptance.** An automated agent built a one-command
> demo of the Master §19.8 item "autonomous discovery of an unknown bug -> verified capsule", ran it on
> GitHub-hosted runners and recorded the results below. It accepts nothing and records no maintainer
> decision.

| Field | Value |
|---|---|
| Scope | Master §19.8 (synthetic demos), FT-27 (documented demo), FT-24 (offline replay on a clean host); product path BD-17, BD-18, BD-24 |
| Starting point | The demo list said "does not work, recall 0". On `main` the DiscoveryBench recall was already 24/24 ([discovery-recall-2026-12-22.md](discovery-recall-2026-12-22.md), `benchmark-full` run 50903972980), but there was no demo entry point, no offline replay of a discovered capsule on another host and no CI job for it |
| Tree | branch `feat/demo-discovery-verified` on `main` `709f719`; runs on the temporary branch `verify/demo-discovery` = that tree plus a `push` trigger (deleted afterwards, not part of the PR) |
| Executed by | automated agent; not a maintainer review |
| Host | GitHub-hosted Ubuntu 24.04 runners (`demo-discovery` workflow: `discover` job, then `replay` on a fresh runner); Windows 11 Pro 10.0.26300, Python 3.12 for the local tests |

## 1. What the demo does

`just demo-discovery --yes --approve-build-egress` (`scripts/demo/discovery_demo.py all`), described in
[docs/discovery.md](../discovery.md#demo-from-discovery-to-a-replayed-capsule):

1. The `warehouse-crm` repository is built with `setup_demo_repos.py`; the bugged commit has no fix patch.
2. The approved rules `allocation-lte-order-v1` and `shipped-lte-order-v1` are registered, and a campaign
   of the locked DiscoveryBench scenario `wh-allocation--model-based-s1` (`model_based`, seed 1) explores
   the bugged revision through the in-process API, the orchestrator worker and the Docker sandbox. The
   campaign gets no hint about the planted defect.
3. Strict candidates are handed off to `DISCOVERY_VERIFY` runs. A finding is `VERIFIED_DEFECT` only by
   the verification gate (3/3 replays plus a negative control). The demo reads the gate's verdict; it
   assigns none itself.
4. Negative control: the same campaign (spec, seed, rules) on the fixed revision.
5. The verified finding's capsule export is approved, the `.bcz` downloaded and checked with
   `bugclone capsule verify --public-key --require-signature --manifest-hash`.
6. On a fresh runner (`replay` job, its own checkout, image build and BugClone home):
   `python -m bugclone_orchestrator replay` (no API, no model) on the bugged snapshot, and `verify-fix`
   on the fixed snapshot.

The job fails unless the result is `VERIFIED`, the capsule replays, and both negative controls
pass. Ground truth (`planted_defects` of the scenario) is read only after the campaign, to name the
planted defect the verified finding matches.

## 2. Runs

| Run | Head | Result |
|---|---|---|
| [https://github.com/ElmarNazarov/BugClone/actions/runs/51166937730](https://github.com/ElmarNazarov/BugClone/actions/runs/51166937730) | `ed9d780` | **failure** in the demo script, not the product. The campaign verified both findings 3/3 with negative control PASS, the fixed-revision control had 0 `VERIFIED_DEFECT` and the capsule was exported. Then `git archive -C <repo> -o demo-discovery/...` read the relative `--out` path against the demo repository. Fixed (test first): `--out` is resolved to an absolute path, and a failed step is reported in the summary |
| [https://github.com/ElmarNazarov/BugClone/actions/runs/51169787481](https://github.com/ElmarNazarov/BugClone/actions/runs/51169787481) | `eb6d36d` | **success**, both jobs |
| [https://github.com/ElmarNazarov/BugClone/actions/runs/51174077125](https://github.com/ElmarNazarov/BugClone/actions/runs/51174077125) | `74bd418` (`eb6d36d` plus a test-marker-only commit) | **success**, both jobs |

### Green runs in detail

| Measure | Run 51169787481 | Run 51174077125 |
|---|---|---|
| Campaign (bugged revision) | `COMPLETED`, 10 episodes, 75 actions, 132 s, 0 model calls | `COMPLETED`, 10 episodes, 75 actions, 132 s, 0 model calls |
| `allocation-lte-order-v1` (planted `wh-allocation-overcommit`) | `VERIFIED_DEFECT`, gate `VERIFIED_REPRODUCTION` 3/3, negative control `PASS`, capsule `01a29f9b-58c6-...` | `VERIFIED_DEFECT`, gate `VERIFIED_REPRODUCTION` 3/3, negative control `PASS`, capsule `01a29fad-ee28-...` |
| `shipped-lte-order-v1` | `VERIFIED_DEFECT` 3/3, `PASS` (not the planted defect of this scenario, see §3) | same |
| Other findings | 6 `EXPECTED_BEHAVIOR` (expected rejections), 1 `NEEDS_ORACLE_REVIEW` (an inferred, unapproved rule) | same |
| Time to the first verified finding | 269.7 s | 275.6 s |
| Server-side capsule replay of the verified findings | 2/2 `VERIFIED_REPRODUCTION` | 2/2 |
| Negative control campaign (fixed revision) | `COMPLETED`, 0 `VERIFIED_DEFECT`, 7 `EXPECTED_BEHAVIOR` findings, 105 s | `COMPLETED`, 0 `VERIFIED_DEFECT`, 7 `EXPECTED_BEHAVIOR`, 118 s |
| Exported capsule | `SOURCE_REFERENCE`, manifest `sha256:430325f1...`; `capsule verify`: valid, signed, signature verified | `SOURCE_REFERENCE`, manifest `sha256:78739d96...`; valid, signed, signature verified |
| Offline replay, fresh runner, bugged snapshot | `VERIFIED_REPRODUCTION`, 3/3 `MATCHED_FAILURE`, negative control `PASS`, signature verified, source verified, 23.6 s | `VERIFIED_REPRODUCTION`, 3/3, `PASS`, 24.2 s |
| `verify-fix`, fresh runner, fixed snapshot | `VERIFIED_ON_PATCH`, bugged baseline still fails, 23.3 s | `VERIFIED_ON_PATCH`, baseline still fails, 22.4 s |
| `discover` script wall time | 428.6 s | 448.5 s |

Source revisions of the synthetic repository: bugged `32baa75`, fixed `940f777`, the same in both runs.
The workflow artifacts `demo-discovery` (summary, capsule, public key, snapshots, worker log) and
`demo-discovery-replay` (`replay-summary.json`) are kept for 30 days.

## 3. Open points

- The campaign also verifies a `shipped-lte-order-v1` violation. The scenario's ground truth does not
  list it, so the demo does not use it. The recall record already counts it as "unmatched verified"
  and says it needs review.
- The offline replay reports one limitation: "image of service db is tag-pinned
  (postgres:17.5-alpine), not digest-pinned".
- "Offline" means no API, no database of the control plane and no model calls. The application
  image is rebuilt from the snapshot during the replay, and that build step is allowed network
  access (`--approve-build-egress`).
- Only the `wh-allocation--model-based-s1` scenario was run as the demo. Other scenarios can be
  chosen with `--scenario`, but they were not run here.

## 4. Local checks

| Command | Result |
|---|---|
| `python -m pytest tests/contract benchmarks/runner/tests` | 646 passed, 2 skipped (no `bugclone/engine:dev` image on the local host) |
| `python -m pytest tests/contract/test_discovery_demo.py` before the script existed | 9 failed, 1 error (test first) |
| `ruff check`, `ruff format --check` on the new files | OK |
| `scripts/spec/validate.py`, `scripts/spec/check_traceability.py`, `scripts/spec/workflow_guard.py --base origin/main`, `scripts/dev/docs_check.py` | OK (validate warns that the Master revision is a draft, as before) |
