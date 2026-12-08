# Evidence: wave 4 API (contracts 0.11)

* **Branch:** `wave4/api` (based on `34d787e`), last commit at the time of the runs below: `e9d5a00`.
* **Report date:** 2026-12-08 (UTC times below).
* **Who:** an automated coding agent (a Claude Code subagent of the wave 4 workflow). Nothing here is a
  maintainer review or approval; any "review" is an automated agent review.
* **Host:** Windows 11 Pro 10.0.26300, Python 3.12.9, uv 0.11.32, pytest 9.2.0, ruff 0.17.8, mypy 2.5.0,
  Docker Desktop 29.7.2 (linux/amd64 engine). FFmpeg and Tesseract are **not** installed on the host; the
  media container tests use the local `bugclone/media-tools:dev` image (`0ffe2b62b24c`).
* **Interpreter note:** Windows Smart App Control blocks the uv venv launcher on this host, so every command
  ran through a copy of the base interpreter with the workspace `.venv` site-packages (`python` below);
  `uv run python -m pytest` is the equivalent command elsewhere.
* **Data:** synthetic only. Screenshots are Pillow renderings, the video is a synthetic MP4 header, DOM
  snapshots and credentials are fake values that were never valid anywhere, and e-mail addresses use
  reserved domains.

## Full non-docker suite

```
python -m pytest -q -p no:cacheprovider -m "not docker and not e2e and not slow and not integration"
```

| Run | Commit | UTC | Result |
|---|---|---|---|
| 1 | `b8981ea` | 10:32:09Z – 10:41:34Z | 6 failed, 2908 passed, 3 skipped, 147 deselected (555.96 s) |
| 2 | `e9d5a00` | 10:50:07Z – 11:00:14Z | 6 failed, 2909 passed, 3 skipped, 147 deselected (599.34 s) |

Skips (both runs): three tests that need symbolic-link creation, which this host does not grant
(`packages/capsule/tests/test_inspect.py:271`, `adapters/apps/tests/test_detection.py:111`,
`adapters/apps/tests/test_inspect.py:107`).

Failures (both runs), all outside this branch's ownership:

| Test | Cause |
|---|---|
| `packages/sdk-python/tests/test_real_api.py::test_discovery_campaign_findings_review_and_reproduction` | `POST /discovery/findings/{id}/reproduce` now answers 202 `FindingReproduceOut` (contract 0.11); the SDK still parses `FindingOut` |
| `apps/cli/tests/test_cli_real_api.py::test_discovery_commands_against_the_real_routes` | same (the CLI uses the SDK) |
| `mcp/server/tests/test_discovery.py::test_discovery_flow_against_the_real_api` | same (`SCHEMA_MISMATCH ... FindingOut`) |
| `workers/orchestrator/tests/test_experiments.py::test_unsupported_kinds_end_blocked_with_the_missing_capability[fault_injection-extra0-fault hook]` | the test sends a pre-0.11 free-form `fault_profile` (`service`, `fault`); the API now validates it against `FaultProfile` (422 with field locations) |
| `workers/orchestrator/tests/test_packaging_gate.py::test_the_adapter_token_issue_note_of_a_bearer_app_does_not_block_its_capsule` | the test asserts that the unmasked adapter auth note trips the leak gate; the adapter SDK reworded the note so that it no longer looks like a credential (INTERFACES 7), so the gate passes and the orchestrator can drop the mask |
| `workers/orchestrator/tests/test_durability.py::test_queue_overload_is_bounded_by_slots_and_project_caps_and_drains_cleanly` | intermittent: the run fails in planning with `bugclone.app.yaml references paths missing from the snapshot` |

About the intermittent failure: the test passed alone (`-k queue_overload`, 1 passed), with its whole file
(4 passed), in the orchestrator-only run (`workers/orchestrator`, 90 passed, 2 failed = the two contract
failures above), and in 3 of 4 runs paired with `apps/api/tests/test_visual_lab_api.py`. It failed in both
full runs, once paired with all of `apps/api`, and once paired with one visual-lab test. The missing files are
those the orchestrator test kit copies from `examples/demo-order-system` into a fresh git repository and
commits (`shutil.copytree` then `git add -A`). That code, the API snapshot builder and the orchestrator
extraction are not changed on this branch, and the example directory was clean after the runs
(`git status --ignored examples/` empty). The root cause was not found. Another session's `bctest-small-*`
stack containers were running on the host at the same time.

## Owned suites

Non-docker selection (`-m "not docker and not e2e and not slow and not integration"`), run after `e9d5a00`:

| Suite | Result |
|---|---|
| `apps/api migrations` | 227 passed, 6 deselected (126.14 s) |
| `apps/api/tests/test_visual_lab_api.py` | 10 passed (35.32 s) |
| `packages/privacy` | 92 passed |
| `packages/adapter-sdk` | 49 passed |
| `packages/analysis` | 100 passed, 1 deselected |
| `adapters/llm` | 66 passed |
| `workers/media-worker` | 110 passed, 7 deselected |
| `packages/oracle` | 313 passed, 3 deselected |
| `packages/artifact-store` | 68 passed, 25 deselected |
| `adapters/apps` | 148 passed, 2 skipped (symbolic links), 4 deselected |
| `tests/contract` | 319 passed |

An earlier `apps/api` run paired with the durability test also had
`apps/api/tests/test_events.py::test_sse_resumes_after_last_event_id_and_closes_on_terminal` fail once. It is
the known timing-sensitive SSE test, and it passed in the `apps/api migrations` run above.

Docker-marked suites:

```
python -m pytest -q -p no:cacheprovider apps/api -m docker
python -m pytest -q -p no:cacheprovider workers/media-worker packages/analysis -m docker
```

* `apps/api` (PostgreSQL 16 in `bctest-api-pg-*` containers, including the backup/restore rehearsal
  that downgrades from `0004` and checks that the `visual_timelines` table is gone): 4 passed, 229 deselected,
  10:46:46Z – 10:47:40Z. No `bctest-api-pg-*` container was left behind.
* `workers/media-worker` and `packages/analysis` with the real media tools image (real Tesseract and
  FFmpeg): 6 passed, 212 deselected, 11:12:35Z – 11:13:04Z.

The API visual-laboratory tests do not run real OCR: a stand-in tesseract reads the expected lines from a
PNG text chunk of each synthetic screenshot, and a stand-in ffmpeg writes two keyframes. Real OCR and
keyframe extraction are covered by the media container tests above.

## Static checks

```
ruff check apps/api migrations packages/privacy packages/artifact-store packages/adapter-sdk \
  packages/analysis adapters/llm workers/media-worker packages/oracle
ruff format --check (same paths)
python -m mypy <package>/src
```

* ruff: all checks passed; 289 files already formatted.
* mypy: the new modules (`services/visual_lab.py`, `services/conflicts.py`, `services/signing_key.py`,
  `routers/visual.py`, `worker_handlers.py`) and `packages/oracle` report no issues. The other owned
  packages report 138 errors in total. `git blame` shows none of them on a line changed on this branch:
  all come from commits that are ancestors of `34d787e`.
* Spec tooling: `python scripts/spec/validate.py`, `python scripts/spec/check_traceability.py` and
  `python scripts/spec/check_contract_drift.py` each exit 0 ("OK"). The traceability check warns that some
  new API tests sit outside the `test_selectors` declared in `specs/traceability.yaml` (`apps/api/tests` is
  not listed for FP-09, FT-06, FP-14, BD-11, BD-12, BD-13 and FP-07). That file is outside this branch's
  ownership; the change is requested from the root owner.
* OpenAPI: the four visual-laboratory routes are published with `GroundingRequest`,
  `ManualCorrectionCreate`, `OverlayRequest` request bodies and `VisualTimelineOut`, `GroundingResultOut`,
  `OverlayOut` responses.
