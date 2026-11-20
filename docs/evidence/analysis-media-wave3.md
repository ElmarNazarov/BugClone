# Evidence: wave 3 analysis and media (FT-06, FP-09, container media tools, privacy egress)

* **Branch:** `wave3/analysis-media` (based on `071ddf8`)
* **Report date:** 2026-11-20 (UTC times below)
* **Who:** an automated coding agent (Claude Code subagent of the wave 3 workflow). This is not a
  maintainer review or approval; any "review" mentioned here is an automated agent review.
* **Host:** Windows 11 Pro 10.0.26300, Python 3.12.9, uv 0.11.32, Docker Desktop (client and server
  29.7.2, linux/amd64 engine). FFmpeg and Tesseract are **not** installed on the host.
* **Data:** synthetic only. The tests generate every image, video, log, HAR and DOM snapshot.

## Media tools image

```
docker build -f infrastructure/docker/media-tools.Dockerfile -t bugclone/media-tools:dev .
```

* Result: exit 0. Image `sha256:0fb6d1da58c82161b03cd3ce70d5a998e50b21ae83d166e84c3ff20625576d03`,
  229 394 039 bytes, user `10001:10001`, health check `tesseract --version`.
* In the image: `ffmpeg version 7.1.6-0+deb13u1`, `tesseract 5.5.0`. The build fails if the `eng` or
  `rus` language data is missing.
* An earlier build without the health check (`sha256:8c7b5211…`) was replaced after the infrastructure
  contract test `tests/contract/test_infrastructure.py::test_dockerfiles_run_as_non_root_with_pinned_bases`
  failed on it. That test is now green: `tests/contract/test_infrastructure.py`, 76 passed.

## Owned test suites (final run, 00:43:39Z – 00:46:45Z)

Commands (`BUGCLONE_MEDIA_IMAGE` was not set in the environment; the Docker tests set it themselves
with `monkeypatch`):

```
uv run python -m pytest workers/media-worker -q -p no:cacheprovider
uv run python -m pytest packages/analysis -q -p no:cacheprovider
uv run python -m pytest adapters/llm -q -p no:cacheprovider
uv run python -m pytest packages/oracle -q -p no:cacheprovider
uv run python -m pytest workers/media-worker packages/analysis adapters/llm packages/oracle -q -p no:cacheprovider -m docker
```

| Suite | Passed | Failed | Skipped | Time |
|---|---|---|---|---|
| workers/media-worker | 108 | 0 | 2 | 29.43 s |
| packages/analysis | 100 | 0 | 0 | 4.47 s |
| adapters/llm | 66 | 0 | 0 | 3.47 s |
| packages/oracle | 316 | 0 | 0 | 56.50 s |
| Docker-marked tests of the four packages (subset of the rows above) | 9 | 0 | 0 | 84.01 s |

* The two skips are in `workers/media-worker/tests/test_images_video_ocr.py` (lines 203 and 229):
  "ffmpeg is not installed on this host" and "tesseract is not installed on this host". These are the
  native-binary tests. The same code paths ran for real through the container mode.
* The 9 Docker tests are listed below. After the run,
  `docker ps -a --filter name=bctest-` listed 0 containers.
  * `test_media_container_docker.py`:
    * real keyframes from a lavfi test video;
    * real OCR with normalized line and word boxes;
    * sandbox: read-only root and no network;
    * a timeout removes the container;
    * a visual timeline built with the real tools.
  * `test_analysis_conflicts_media.py::test_media_evidence_conflict_end_to_end_with_real_ocr`.
  * Three existing tests from `packages/oracle/tests/test_docker.py`.

## Whole non-Docker suite

```
uv run python -m pytest -q -p no:cacheprovider -m "not docker and not e2e and not slow and not integration"
```

* First run (00:36:17Z – 00:42:07Z): 4 failed, 2540 passed, 17 skipped, 137 deselected, in
  344.49 s.
  * Three failures are known and come from other packages:
    * `mcp/server/tests/test_discovery.py::test_discovery_tools_report_unsupported_when_the_api_lacks_the_module`
    * `mcp/server/tests/test_discovery.py::test_discovery_tools_map_the_discovery_api`
    * `benchmarks/runner/tests/test_stack_backend.py::test_contract_missing_discovery_routes_block_with_remediation`
  * The fourth was caused by this branch: the media-tools Dockerfile had no `HEALTHCHECK`, and its
    dockerignore did not name the excluded patterns. Fixed in `822f6b7`.
* Final run: see the next section.

## Final whole-suite run

Same command, run on `822f6b7` (00:46:52Z – 00:53:13Z):
**3 failed, 2541 passed, 17 skipped, 137 deselected in 375.22 s.**

The three failures are the known ones listed above, from other packages:

* `mcp/server/tests/test_discovery.py` (2 tests)
* `benchmarks/runner/tests/test_stack_backend.py::test_contract_missing_discovery_routes_block_with_remediation`

This branch introduces no new failure.

## Lint and types

```
uv run ruff check packages/analysis adapters/llm workers/media-worker packages/oracle      # All checks passed
uv run ruff format --check packages/analysis adapters/llm workers/media-worker packages/oracle   # 111 files already formatted
uv run python -m mypy packages/analysis/src adapters/llm/src workers/media-worker/src packages/oracle/src
uv run python scripts/spec/check_traceability.py     # OK (warnings only, see below)
uv run python scripts/spec/check_contract_drift.py   # OK
```

* mypy still reports errors, but none is new in the modules this branch added:
  `conflicts.py`, `visual.py`, `dom.py`, `tools.py` and the new code of `scanner.py`.
  The errors that remain are in files this branch did not change (for example `providers/openai.py`,
  `planner.py`, `fix.py`), plus two `unused-ignore` errors in touched files that predate this branch:
  `observations.py:56` and `analyze.py:226`.
* Traceability warns that the FT-06 and FP-09 tests in `packages/analysis/tests` are outside the
  selectors declared in `specs/traceability.yaml`. That file is outside this branch's scope; the
  change is requested in the final report.

## What the tests show

* **FT-06** — `packages/analysis/tests/test_analysis_conflicts.py` (11 tests) and
  `test_analysis_conflicts_media.py` (one stand-in OCR test and one real-OCR Docker test).
  * When a screenshot and a log disagree, `NEEDS_INPUT` is returned and the plan is withheld.
  * Both sources are listed, each with its artifact id and locator.
  * The expected/actual diff gives `violated` for one side and `holds` for the other, with a delta of −3.
  * The visual difference from the visual laboratory is linked.
  * Hypotheses are only `UNCERTAIN`, no hypothesis is added, and no LLM call is made.
  * A person's resolution, or a visual-lab correction, unblocks planning.
* **FP-09** — `workers/media-worker/tests/test_visual_lab.py` (9 tests) and the Docker timeline test.
* **Privacy egress** (FR-05, T-10, TH-05):
  * In `adapters/llm/tests/test_llm_privacy_scanner.py` (7 tests), a canary or secret never reaches a
    mock, local or remote (`respx`) provider. Scanners fail closed.
  * In `packages/analysis/tests/test_analysis_privacy_egress.py` (2 tests), a leaked canary or secret in
    the evidence is never sent by the analysis roles. The deterministic plan stands.
* **Oracle decision** (FR-21, FR-22, NFR-22, T-12) — `packages/oracle/tests/test_unresolved_paths.py`
  (7 tests). A response path that is absent on a non-2xx response is unresolved, which gives
  `INCONCLUSIVE`; it is never `PASS` or `MATCHED_FAILURE`.
