# bugclone-media

Media worker library for BugClone intake (guide §6 `bugclone_media`; Master §8.2, §12.2; FR-03,
FR-06, FR-08, NFR-08, NFR-18, T-02, TH-04, TH-05, TH-06). It validates uploads, extracts archives
safely, decodes images/PDF/video under limits, parses machine evidence with privacy sanitizing and
produces deterministic `Observation`s with exact locators.

## Public API (`bugclone_media`)

```python
class ValidationReport(BaseModel): ok; media_type; reason; metadata; truncated; code; reason_code  # code == reason_code = stable reason id
    .rejection_class -> "invalid" | "unsupported_media" | "too_large" | None; .to_upload_validation() -> UploadValidation
def rejection_class(code) -> "invalid" | "unsupported_media" | "too_large"
def sniff_media_type(head: bytes, filename: str | None) -> str
def validate_upload(path, *, declared_media_type, role: ArtifactRole, limits: UploadLimits, filename=None) -> ValidationReport
def validate_upload_isolated(path, *, declared_media_type, role, limits, filename=None, timeout_s=120) -> ValidationReport
def safe_extract_zip(path, dest, *, limits, allow_nested=False) -> list[str]     # T-02 / TH-06
def inspect_zip(path, *, limits, allow_nested=True) -> ArchiveInventory; def inspect_tar(path, *, limits) -> ArchiveInventory
def parse_har(data) -> tuple[dict, list[dict]]           # sanitized HAR 1.2 + request summaries
def parse_otlp_json(data) -> ParsedRecords               # spans + logs; JSON or file-exporter NDJSON, gzip ok
def parse_jaeger(data) -> ParsedRecords                  # same span shape as OTLP
def parse_log(data) -> ParsedRecords                     # JSON lines, logfmt, access log, text + stack traces
def parse_playwright_trace(path, *, limits=None) -> ParsedRecords
def parse_sentry_event(data) -> dict                     # event JSON or envelope
def extract_statements(text) -> tuple[list[Statement], bool]
def extract_observations(*, case_id, artifact_id, role, path, media_type, report_text=None, limits=None) -> list[Observation]
def mask_regions(image, boxes, out) -> Path
def compare_images(expected, actual, *, mask=(), out_diff=None, threshold=0) -> dict
def extract_keyframes(path, out_dir, *, limits=None, duration_s=None, interval_s=None, timeout_s=None) -> KeyframeResult
def ocr_image(path, *, language="eng", limits=None, timeout_s=..., min_confidence=0.0, canaries=(), sensitive_values=(), psm=3) -> OcrResult
def tool_availability() -> list[CapabilityReport]        # per tool: native / container / BLOCKED + remediation

# Host tools (bugclone_media.tools)
def tool_info(name) -> ToolInfo                          # ffmpeg | ffprobe | tesseract; mode native|container
def run_tool(info, args, *, input_path=None, output_dir=None, timeout_s, limits=ContainerLimits(), staging_root=None) -> ToolRun
def container_argv(docker, image, tool, args, *, name, in_dir, out_dir, limits=..., expires_at=None) -> list[str]
def build_image(*, repo_root, tag="bugclone/media-tools:dev", timeout_s=1800) -> CompletedProcess
def image_problem(image) -> str | None; def clear_tool_cache() -> None

# FP-09 visual laboratory (bugclone_media.visual, bugclone_media.dom)
def build_visual_timeline(*, case_id, inputs: Sequence[VisualInput], out_dir, expected_texts=(), selectors=(),
                          masks=(), threshold=0, limits=None, language="eng", canaries=(), sensitive_values=(),
                          corrections=(), max_ocr_frames=60, render=True) -> VisualTimeline
def ground(timeline, query: GroundingQuery) -> GroundingResult   # text and/or selector, optional frame_id
def correlate_dom(observations, elements, dom_artifact_id) -> list[DomMatch]
def compare_frames(case_id, expected, actual, *, out_dir, masks=(), threshold=0, limits=None, observations=()) -> VisualDifference
def render_overlay(image, boxes, out, *, masks=(), limits=None) -> Path
def apply_corrections(timeline, corrections: Sequence[ManualCorrection], *, canaries=(), sensitive_values=()) -> VisualTimeline
def refresh_overlays(timeline, out_dir, *, limits=None) -> VisualTimeline
def timeline_observations(timeline) -> list[Observation]  # for storage by the API (FR-08 locators)
def parse_dom_snapshot(path, *, max_bytes=..., canaries=(), sensitive_values=()) -> tuple[list[DomElement], bool]
def select_elements(elements, selector) -> list[DomElement]
```

`ParsedRecords` is a `list` subclass with `.truncated`, `.total` and `.notes` (NFR-18: truncation is
never silent).

CLI (JSON on stdout, exit 0 OK / 14 rejected / 13 bad arguments):

```
python -m bugclone_media validate <file> --role screenshot [--declared image/png] [--limits-json '{...}'] [--isolated]
python -m bugclone_media tools
python -m bugclone_media observe <file> --role har --media-type application/json --case-id C --artifact-id A
python -m bugclone_media extract-zip <archive> <empty-dir> [--allow-nested]
python -m bugclone_media image-build [--repo-root .] [--tag bugclone/media-tools:dev] [--timeout 1800]
```

## Validation

1. Size (`max_file_mib`) and emptiness, then magic-byte sniffing of the first 8 KiB. Binary types are
   decided by bytes only; the file name refines text (CSV, Markdown, YAML).
2. Executables (PE, ELF, Mach-O, Java class, wasm, shebang scripts) and SVG (active content) are
   always rejected; unknown binary is `unrecognized_format`.
3. The declared type must agree with the content (`declared_type_mismatch`), and the role must
   accept the type (`media_type_not_allowed`, the reason lists the accepted types).
4. Format checks before/while decoding:
   * images (PNG/JPEG/WebP): dimensions from the header against `max_image_megapixels` before any
     decode, `verify()` + full decode (`truncated_image`, `corrupt_image`); EXIF/GPS presence reported;
   * video (MP4/MOV, WebM/MKV, AVI): duration/size from container headers parsed in Python
     (`video_too_long`, `corrupt_video`), refined by `ffprobe` when installed; truncated files are
     accepted with `truncated=true`; containers without a recorded duration are accepted and sampling
     stays bounded by `max_video_seconds`;
   * PDF: pypdf, no JavaScript execution; encrypted (`encrypted_pdf`), more than 500 pages
     (`too_many_pages`) and active content — `/JavaScript`, `/JS`, `/Launch`, `/EmbeddedFile(s)`,
     `/RichMedia`, `/XFA` found by walking the object graph — (`pdf_active_content`) are rejected;
     a missing `%%EOF` sets `truncated`;
   * HAR / OTLP / Jaeger / Sentry / logs / Playwright traces / evidence bundles / OpenAPI: parsed with
     the same parsers used later, schema errors name the line or field;
   * archives: zip and tar(.gz) inventories are checked as in `safe_extract_zip`;
   * YAML: more than 100 aliases is rejected (`yaml_alias_limit`, billion-laughs guard).
5. `validate_upload_isolated` runs the same code in `python -I -m bugclone_media` with a wall-clock
   timeout (`decoder_timeout`), so a pathological decoder input cannot hang the worker.

Role matrix (`ROLE_MEDIA_TYPES`): screenshots `image/png|jpeg|webp`; video `video/mp4|webm|quicktime|x-matroska`;
report text `text/plain|markdown`; pdf; HAR `application/json`; logs text/JSON/NDJSON/gzip/CSV;
OTel JSON/NDJSON/gzip; Playwright `application/zip`; Sentry JSON/NDJSON/text (envelopes); Jaeger JSON;
evidence bundle JSON/zip; OpenAPI JSON/YAML; source snapshots and capsules zip/tar/gzip; `other`
accepts any recognized non-executable type.

## Safe extraction (T-02, TH-06)

Checked on the central directory before writing and again while streaming: `..` segments, absolute,
drive and UNC paths, Windows device names, `:`/reserved characters, trailing dots/spaces,
case-insensitive duplicates and file/directory clashes, symlinks, devices/FIFOs, encrypted entries,
compression methods other than stored/deflate/bzip2/lzma, entry count, total expanded size, per-entry
ratio above 200:1 (entries > 1 MiB), sizes that lie, CRC errors and nested archives (by name and by
content magic) unless `allow_nested=True`. The destination must be new or empty; on any error every
written file is removed. Each `UnsafeArchiveError` carries a stable `reason_code`.

## Privacy in parsers (TH-05, Master §12.2)

* HAR: userinfo, fragments and **all** query values removed (names kept), cookies dropped (count
  kept), credential headers replaced by typed placeholders, request bodies and response payloads
  dropped; JSON bodies become a structural shape. For responses >= 400 well-known error fields
  (`code`, `error`, `message`, `detail`...) are kept after redaction because they identify the symptom.
* OTLP/Jaeger attributes, log fields, messages, stack traces, Sentry values and Playwright console
  text pass `bugclone_privacy` redaction; Sentry `user`, request headers/cookies/body, `extra`, frame
  `vars` and source context are dropped and listed in `dropped`.
* Playwright `fill`/`type` values are never reported (only the selector and the omitted parameter names).
* OCR text is redacted before it leaves `ocr_image`.

## Observations (FR-08)

| Role | Facts |
|---|---|
| report_text | `REPORTED` statements with `line` locators: HTTP status (+ reason phrase), error codes / exception names, numeric relations (`18 of 15`, `expected 15 but got 18`, `120 instead of 100`, comparisons), Expected/Actual lines, steps, URLs (English and Russian phrasing) |
| screenshot | image metadata (`CONFIRMED`), OCR lines with `bbox` locators (`LIKELY`/`UNCERTAIN`, never `CONFIRMED`) or a `MISSING` capability fact |
| video | metadata with a `timestamp` locator, keyframes with `frame` locators, OCR per frame, or `MISSING` |
| pdf | page metadata; statements from page text with `page` locators (`REPORTED`) |
| har / log / otel / jaeger / sentry / playwright / evidence bundle | failing requests, error records, error spans, exceptions, failed actions, console/page errors — `OBSERVED`/`CONFIRMED` with `jsonpath`, `line` or `event` locators (event id + start/end ms) |

Observation ids are UUIDv5 of case, artifact, extractor and locator, so re-extraction is idempotent.
More than 500 observations per artifact are cut with an explicit `MISSING` truncation fact. When
`report_text` is passed for machine evidence, observations sharing a status or error code with the
report get `data.corroborates_report`.

## Host tools

| Tool | Used for | Missing → |
|---|---|---|
| `ffprobe` | refined video metadata | built-in header parser (still `SUPPORTED`) |
| `ffmpeg` | keyframes (scene change + bounded interval, max `max_video_frames`) | `KeyframeResult(status="BLOCKED", remediation=...)` and a `MISSING` observation |
| `tesseract` | OCR (TSV output, word boxes) | `OcrResult(status="BLOCKED", remediation=...)` and a `MISSING` observation |

Resolution order per tool (`tool_info`):

1. **native** — `BUGCLONE_FFMPEG_BIN` / `BUGCLONE_FFPROBE_BIN` / `BUGCLONE_TESSERACT_BIN`, else `PATH`;
2. **container** — when `BUGCLONE_MEDIA_IMAGE` names a pinned image (a tag other than `latest`, or a
   digest) that exists locally, each call runs in a short-lived container of that image;
3. otherwise **BLOCKED** with remediation (install the tool, or build the image and set the variable).

`BUGCLONE_MEDIA_TOOLS=auto|native|container` forces a mode (`auto` is the default: native wins).
`BUGCLONE_MEDIA_CONTAINER_PREFIX` (default `bc-media`) prefixes container names. Build the image with
`docker build -f infrastructure/docker/media-tools.Dockerfile -t bugclone/media-tools:dev .` or
`python -m bugclone_media image-build` (Debian 13.2 slim, FFmpeg 7.1, Tesseract 5.5 with `eng`/`rus`,
user 10001, empty build context).

Container sandbox (`container_argv`): `--rm --network none --read-only --cap-drop ALL
--security-opt no-new-privileges:true --pids-limit 128 --memory 1g --memory-swap 1g --cpus 2`,
`--tmpfs /tmp:rw,noexec,nosuid,nodev,size=64m`, `--log-driver none`, `--user <uid>:<gid>` on POSIX,
labels `org.bugclone.component=media-tool`, `io.bugclone.managed=true`, `org.bugclone.expires_at`;
a staged copy of the single input file is mounted read-only at `/in/input<suffix>` and a fresh output
directory at `/out`; the tool is the `--entrypoint`. On timeout the container is removed
(`docker rm -f`); staging directories are always deleted.

FFmpeg inputs are passed as `file:` URLs with `-protocol_whitelist file` (no network protocols) and run
with `-threads 2 -filter_threads 2`. All subprocesses use argv lists with timeouts; no shell.

## Visual laboratory (FP-09)

`build_visual_timeline` turns validated screenshots, reference screenshots, videos and an HTML DOM
snapshot (`VisualInput(artifact_id, role, path, media_type)`) into a `VisualTimeline`:

* **timeline** — `TimelineFrame`s: reference frames (kind `reference`) first, then the actual frames
  ordered by time (video keyframes with `time_ms`; screenshots without a time after them, in input
  order);
* **OCR** — `VisualObservation` per line with normalized `bbox` and word boxes, `ocr_confidence`,
  confidence `LIKELY`/`UNCERTAIN` (never `CONFIRMED` without a human confirm), at most `max_ocr_frames`
  frames (truncation is noted);
* **DOM correlation** — OCR lines matched to DOM elements by normalized text (`DomMatch` with selector:
  `data-testid`, stable `#id` or an `nth-of-type` path, plus DOM line);
* **region grounding** — `GroundingQuery(text=..., selector=..., frame_id=...)` yields `FOUND`,
  `AMBIGUOUS` (several regions in one frame, or several elements), `NOT_FOUND` or `BLOCKED`, with
  word-level boxes where possible;
* **expected/actual** — each reference is paired with the latest same-size screenshot;
  `VisualDifference` carries the diff ratio, differing regions, masks, text differences and the diff
  image;
* **overlays** — PNGs with OCR boxes (blue), groundings (green), differences (red) and masks (grey);
* **evidence links** — every observation, match, difference and overlay carries an `EvidenceLink`
  (artifact id, role, domain `Locator`: `bbox`, `frame` + `time_ms`, or `line` for DOM);
* **manual correction** — `ManualCorrection(observation_id, action=confirm|reject|replace_text|set_bbox,
  author, text, bbox, reason)`; replacement text is redacted again, the review trail is kept in
  `data.reviews`, and `refresh_overlays` redraws.

`timeline_observations` exports domain `Observation`s (`visual_ocr_text`, `visual_difference`) with
`review_status` (`auto`, `confirmed`, `corrected`, `rejected`), the original `ocr_text`/`ocr_bbox` of
corrected lines and `data.dom`. bugclone_analysis uses them for FT-06 (reviewed lines supersede
automatic OCR of the same region; differences feed the expected/actual diff).

## Decisions

* Boxes (`mask_regions`, `compare_images`, OCR `bbox`, `Locator.bbox`) are normalized `(x0, y0, x1, y1)`.
* `compare_images` never resizes: different sizes return `comparable=False` with both sizes. Results
  list differing regions (64x64 grid, connected components) besides the global ratio.
* `mask_regions` paints opaque black on every frame and writes no EXIF/text metadata.
* GIF, BMP and TIFF are decodable but not accepted as screenshots (spec G-01 lists PNG/JPEG/WebP).
* PDFs with active or embedded content are rejected at intake instead of being sanitized.
* Numeric log levels follow pino/bunyan (30 info, 40 warn, 50 error, 60 fatal).
* Logs and OTLP exports may be gzip-compressed; decompression is bounded to 256 MiB.
* Report statements are `REPORTED`; strong patterns are `LIKELY`, heuristic ones `UNCERTAIN`.
  Symbolic error codes (`INSUFFICIENT_STOCK`) need an error-like word or an `error/code` context to
  avoid picking up constants such as `NODE_ENV`.
* Validation metadata never contains file content; parsers never return raw request/response bodies.
* Container mode is opt-in through `BUGCLONE_MEDIA_IMAGE` with a pinned image; `latest` and untagged
  references are refused. Native tools win in `auto` mode. The original upload path is never mounted:
  a copy is staged. On Windows no `--user` is passed (the image runs as uid 10001). In a container
  worker that talks to a Docker daemon (DinD/socket), bind paths are resolved by the daemon, so the
  trusted worker image ships native tools instead.
* OCR word boxes are emitted only when redaction left the line unchanged (a box must not point at a
  redacted value). OCR lines of reference screenshots carry `data.reference=true`.
* Visual-lab grounding is ambiguous only within a frame (the same text on several frames is the same
  element over time); references are compared with the latest screenshot of the same size; a rejected
  line stays exported with `review_status="rejected"` and `UNCERTAIN` so that consumers can exclude it
  and the automatic OCR of the same region.
* `DOM_SNAPSHOT` accepts `text/html` as well as JSON; `NETWORK_LOG` accepts JSON and NDJSON.

## Contract gaps

* `ValidationReport` adds `code` (stable machine reason) to the guide's fields; since wave 4 every
  rejection also carries it as `reason_code` (the field name of the shared
  `bugclone_domain.models.media.UploadValidation`), and `to_upload_validation()` returns the shared
  model with `code` = HTTP class (`invalid` 422 / `unsupported_media` 415 / `too_large` 413, see
  `rejection_class`). The API maps reports through `reason_code`.
* `KeyframeResult`, `Keyframe`, `OcrResult`, `OcrLine`, `ArchiveInventory`, `ParsedRecords` and
  `Statement` are local models; there are no domain equivalents.
* `Locator.bbox` is documented in `bugclone_domain` as normalized `(x0, y0, x1, y1)`, origin top-left,
  which is the order this package uses.
* Resolved: the PDF page limit is `UploadLimits.max_pdf_pages` (0.9, default 500) for validation and
  observation extraction.
* Resolved in contracts 0.11: the visual-lab models (`VisualTimeline`, `TimelineFrame`,
  `VisualObservation`, `DomMatch`, `GroundingQuery`/`GroundingMatch`/`GroundingResult`, `TextDifference`,
  `VisualDifference`, `Overlay`, `ManualCorrection`, `EvidenceLink`), `OcrWord` and `DomElement` live in
  `bugclone_domain.models.visual` (schema `bugclone.visual-timeline.v1`) and are re-exported here
  unchanged. `VisualInput` (it carries a local `Path`) stays local. The optional
  `TimelineFrame.image_artifact_id`, `Overlay.artifact_id` and `VisualDifference.diff_artifact_id` are
  filled by whoever stores the PNGs as artifacts (the API/orchestrator builders). Exported facts still
  use `Observation` with `data.type` `visual_ocr_text` / `visual_difference`.
* `Observation` has no review fields: manual review is `data.review_status` / `data.reviews`.

## Cross-package requests

* Handled in wave 4 by the API: the visual laboratory routes over stored artifacts
  (`GET /cases/{id}/visual-timeline` queues `build_visual_timeline` as the `case.visual_timeline.build`
  worker job and stores `timeline_observations`; `POST .../ground`; `POST .../corrections` runs
  `apply_corrections` + `refresh_overlays` with the principal as author; `POST .../overlays` runs
  `compare_frames` / `render_overlay` with masks; DOM snapshots go through `parse_dom_snapshot` inside the
  build). Keyframes, overlays and diffs are stored as derived artifacts and fill `image_artifact_id`,
  `Overlay.artifact_id` and `diff_artifact_id`. `UploadValidation.reason_code` is read by the API.
* stack builder: add `infrastructure/docker/media-tools.Dockerfile` to the image build list and set
  `BUGCLONE_MEDIA_IMAGE=bugclone/media-tools:dev` for hosts without native tools.
* orchestrator: keep loading the API's `bugclone.worker_handlers` entry point, which runs
  `case.visual_timeline.build` (the timeline build and its observations) on the worker image that carries
  tesseract and ffmpeg; manual reviews are already persisted as observations by the API.

## Limitations

* No OCR of rendered PDF pages (scanned PDFs yield a `MISSING` fact); pypdf extracts embedded text only.
* Without ffmpeg there are no keyframes; without tesseract no OCR (reported, never faked), unless the
  container mode is configured. Real-tool tests are marked `integration` (native) or `docker`/`slow`
  (container) and skip when the binaries or the image are absent.
* Container mode starts one container per tool call, which is slower than native tools (not benchmarked).
* DOM correlation is text-based: elements without visible text are reachable only by selector.
* Grounding and DOM matching are lexical (normalized tokens); OCR errors lower the score and can
  produce `NOT_FOUND` — the manual correction path exists for that.
* `validate_upload_isolated` bounds wall-clock time; memory is bounded by the pre-decode pixel/size
  checks, not by an OS limit (no portable rlimit on Windows).
* HEIC/AVIF are sniffed but not accepted (no bundled decoder).

## Tests

`uv run pytest workers/media-worker -q`. All inputs (images, MP4/WebM/AVI headers, PDFs, HAR, OTLP,
Jaeger, Sentry, Playwright traces, archives, logs) are generated inside the tests. FFmpeg/ffprobe/
Tesseract code paths are exercised with stand-in scripts; real-binary tests skip when absent.
`tests/test_tools_container.py` checks the container argv and lifecycle against a fake `docker`;
`tests/test_media_container_docker.py` (`docker`, `slow`) extracts real keyframes from a lavfi test
video, runs real OCR on Pillow-rendered text with word boxes, proves the sandbox (read-only root, no
network) and timeout cleanup, and builds a visual timeline with real tools. It needs the image
(`python -m bugclone_media image-build`) and uses `bctest-media-*` container names.
