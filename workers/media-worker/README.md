# bugclone-media

Media worker library for BugClone intake (guide §6 `bugclone_media`; Master §8.2, §12.2; FR-03,
FR-06, FR-08, NFR-08, NFR-18, T-02, TH-04, TH-05, TH-06). It validates uploads, extracts archives
safely, decodes images/PDF/video under limits, parses machine evidence with privacy sanitizing and
produces deterministic `Observation`s with exact locators.

## Public API (`bugclone_media`)

```python
class ValidationReport(BaseModel): ok; media_type; reason; metadata; truncated; code   # code = stable reason id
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
def extract_keyframes(path, out_dir, *, limits=None, duration_s=None) -> KeyframeResult
def ocr_image(path, *, language="eng") -> OcrResult
def tool_availability() -> list[CapabilityReport]
```

`ParsedRecords` is a `list` subclass with `.truncated`, `.total` and `.notes` (NFR-18: truncation is
never silent).

CLI (JSON on stdout, exit 0 OK / 14 rejected / 13 bad arguments):

```
python -m bugclone_media validate <file> --role screenshot [--declared image/png] [--limits-json '{...}'] [--isolated]
python -m bugclone_media tools
python -m bugclone_media observe <file> --role har --media-type application/json --case-id C --artifact-id A
python -m bugclone_media extract-zip <archive> <empty-dir> [--allow-nested]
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
| `tesseract` | OCR (TSV output) | `OcrResult(status="BLOCKED", remediation=...)` and a `MISSING` observation |

Override locations with `BUGCLONE_FFMPEG_BIN`, `BUGCLONE_FFPROBE_BIN`, `BUGCLONE_TESSERACT_BIN`.
FFmpeg inputs are passed as `file:` URLs with `-protocol_whitelist file` (no network protocols).
All subprocesses use argv lists with timeouts; no shell.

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

## Contract gaps

* `ValidationReport` adds `code` (stable machine reason) to the guide's fields.
* `KeyframeResult`, `Keyframe`, `OcrResult`, `OcrLine`, `ArchiveInventory`, `ParsedRecords` and
  `Statement` are local models; there are no domain equivalents.
* `Locator.bbox` has no documented coordinate order in `bugclone_domain`; this package uses
  `(x0, y0, x1, y1)`.
* `UploadLimits` has no PDF page limit; 500 pages is a local constant.

## Limitations

* No OCR of rendered PDF pages (scanned PDFs yield a `MISSING` fact); pypdf extracts embedded text only.
* Without ffmpeg there are no keyframes; without tesseract no OCR (reported, never faked). Real-tool
  tests are marked `integration` and skip when the binaries are absent.
* `validate_upload_isolated` bounds wall-clock time; memory is bounded by the pre-decode pixel/size
  checks, not by an OS limit (no portable rlimit on Windows).
* HEIC/AVIF are sniffed but not accepted (no bundled decoder).

## Tests

`uv run pytest workers/media-worker -q`. All inputs (images, MP4/WebM/AVI headers, PDFs, HAR, OTLP,
Jaeger, Sentry, Playwright traces, archives, logs) are generated inside the tests. FFmpeg/ffprobe/
Tesseract code paths are exercised with stand-in scripts; real-binary tests skip when absent.
