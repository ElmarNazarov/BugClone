# Visual laboratory

The visual laboratory turns screenshots and screen recordings into evidence you can check: a timeline
of frames, OCR text with its location, correlation with the DOM, overlays and pixel differences
between an expected and an actual screen (Master §19.3, FP-09). Everything it produces is
**evidence, never a verdict**: OCR text is never confirmed by a tool, and a visual difference does not
make a run verified or failed (DT-07).

## Tools it needs

Video keyframes and OCR need `ffmpeg`, `ffprobe` and `tesseract`. The worker image installs them;
other hosts can run them in the pinned media tools container (`BUGCLONE_MEDIA_IMAGE`, see the
[operator guide](operator-guide.md#media-tools-image)). When a tool is missing, the step reports a
`BLOCKED` capability entry with a remediation instead of an empty result.

## Visual comparison

Compare an expected screenshot with an actual one:

```sh
bugclone case compare CASE_ID --expected ART_EXPECTED --actual ART_ACTUAL \
  --mask 0,0,1,0.08 --threshold 8 --json
```

`GET /cases/{case_id}/visual-comparison` returns a `VisualComparisonOut`: the viewport, the pixel
difference ratio, the differing `regions`, DOM differences when a DOM snapshot exists, a diff image
artifact and a `conclusion` of `DIFFERENT`, `SAME` or `INCONCLUSIVE`. Masks are normalized boxes
`x0,y0,x1,y1` (fractions of the width and height, origin top left) for regions to ignore, such as a
clock or an avatar; `--threshold` is the per-channel tolerance (0-255).

## Visual timeline (contracts 0.11)

API builds that include the wave-4 API work serve the timeline of a case:

| Route | Body | Answer |
|---|---|---|
| `GET /cases/{case_id}/visual-timeline` | - | `VisualTimelineOut`: `status` `NOT_BUILT`, `PENDING`, `READY` or `FAILED`, the `timeline` document and its artifact |
| `POST /cases/{case_id}/visual-timeline/ground` | `GroundingRequest`: `text` and/or `selector`, optional `frame_id` | `GroundingResultOut`: `FOUND`, `AMBIGUOUS`, `NOT_FOUND` or `BLOCKED`, with the matches |
| `POST /cases/{case_id}/visual-timeline/corrections` | `ManualCorrectionCreate`: `observation_id`, `action` (`confirm`, `reject`, `replace_text`, `set_bbox`), `text` / `bbox`, `reason` | the updated timeline |
| `POST /cases/{case_id}/visual-timeline/overlays` | `OverlayRequest`: `frame_ids`, `masks`, optional `compare` (two frames, masks, threshold) | `OverlayOut`: overlays and visual differences |

The timeline document (`bugclone.visual-timeline.v1`) holds the frames (with their image artifacts),
the observations extracted from them (OCR text with a normalized bounding box, extractor and
confidence), the DOM elements and their matches, groundings, differences, overlays, the manual
corrections and the capabilities that were available.

* **Grounding** answers "where on screen is this text or this element?". It is how an expectation
  such as "the total shows 0" is tied to a frame region and, when a DOM snapshot exists, to a selector.
* **Corrections** are how a human fixes OCR: confirm or reject an observation, replace its text, or
  set its box. The author is the caller and every correction is kept in the timeline; the original
  extraction is not overwritten.
* **Overlays** render boxes and masks onto frames as stored PNG artifacts, for review and for the
  report.

API responses never contain worker-local paths; images are served through their artifact ids and the
normal download rules (signed, short-lived links; approval for restricted classifications).

## Where it feeds in

Visual observations take part in the case analysis like any other evidence. When they disagree with
logs or HAR files, the analysis records an [evidence conflict](evidence-conflicts.md) instead of
choosing a side. Cross-browser differences are measured by a `cross_browser`
[experiment](experiments.md), one arm per browser engine.

## Related pages

[Evidence conflicts](evidence-conflicts.md) · [Experiments](experiments.md) ·
[Concepts](concepts.md#artifact-and-evidence) · [Operator guide](operator-guide.md)
