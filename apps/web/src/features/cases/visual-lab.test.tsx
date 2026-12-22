// SPDX-License-Identifier: Apache-2.0
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { EvidenceConflicts, findConflicts } from "@/features/cases/evidence-conflicts";
import { VisualComparison, boxEdges, parseMasks, regionBox } from "@/features/cases/visual-comparison";
import { VisualLab, capabilityIssues, hostMediaIssues, ocrCaptions } from "@/features/cases/visual-lab";
import { translate } from "@/i18n/core";
import { type Observation } from "@/lib/api/types";
import { makeArtifact } from "@/test/fixtures";
import { renderUi } from "@/test/render";
import { api, envelope, http, HttpResponse, page, server } from "@/test/server";

const t = (key: Parameters<typeof translate>[1], params?: Record<string, string | number>) => translate("en", key, params);

function obs(overrides: Partial<Observation> & { id: string }): Observation {
  return { case_id: "case_1", fact_kind: "OBSERVED", text_sanitized: "", confidence_class: "LIKELY", ...overrides };
}

const shot = makeArtifact({ id: "art_shot", role: "screenshot", original_name: "checkout.png", created_at: "2026-12-01T10:00:00Z" });
const ref = makeArtifact({ id: "art_ref", role: "reference_screenshot", original_name: "expected.png", created_at: "2026-12-01T09:00:00Z" });
const video = makeArtifact({ id: "art_vid", role: "video", media_type: "video/mp4", original_name: "session.mp4", created_at: "2026-12-01T11:00:00Z" });

const observations: Observation[] = [
  obs({ id: "o_meta", text_sanitized: "PNG screenshot 1280x720", locator: { artifact_id: "art_shot", kind: "whole" }, data: { type: "image_metadata", width: 1280, height: 720 } }),
  obs({
    id: "o_total",
    text_sanitized: "Total: 120.00 EUR",
    extractor: "tesseract 5.3.4",
    locator: { artifact_id: "art_shot", kind: "bbox", bbox: [0.1, 0.2, 0.4, 0.25] },
    data: { type: "ocr_text", ocr_confidence: 91 },
  }),
  obs({
    id: "o_vid_ocr",
    fact_kind: "MISSING",
    text_sanitized: "OCR not performed: tesseract is not installed",
    locator: { artifact_id: "art_vid", kind: "whole" },
    data: { type: "capability", capability: "tesseract", status: "BLOCKED", remediation: "install tesseract-ocr in the media image" },
  }),
  obs({ id: "o_kf", text_sanitized: "keyframe 0 at 1.50s", locator: { artifact_id: "art_vid", kind: "frame", frame_index: 0, start_ms: 1500 }, data: { type: "keyframe", time_ms: 1500 } }),
  obs({
    id: "o_click",
    text_sanitized: "click #pay failed: element is not visible",
    locator: { artifact_id: "art_trace", kind: "event", event_id: "call@12" },
    data: { type: "action_error", api_name: "click", params: { selector: "#pay" } },
  }),
];

/** An API before contracts 0.11: no visual-timeline route, so the lab falls back to observations. */
function labHandlers(extra: Observation[] = []) {
  return [
    http.get(api("cases/case_1/visual-timeline"), () => envelope(404, "NOT_FOUND", "Not Found")),
    http.get(api("cases/case_1/artifacts"), () =>
      page([
        { case_id: "case_1", role: "screenshot", artifact: shot },
        { case_id: "case_1", role: "reference_screenshot", artifact: ref },
        { case_id: "case_1", role: "video", artifact: video },
        { case_id: "case_1", role: "playwright_trace", artifact: makeArtifact({ id: "art_trace", role: "playwright_trace", media_type: "application/zip" }) },
      ]),
    ),
    http.get(api("cases/case_1/observations"), () => page([...observations, ...extra])),
    http.get(api("capabilities"), () =>
      HttpResponse.json({ tool_version: "0.9.0", components: [{ component: "media-tools:ffmpeg", level: "blocked", detail: "ffmpeg not found", remediation: "set BUGCLONE_MEDIA_IMAGE" }] }),
    ),
    http.post(api("artifacts/:id/download-link"), ({ params }) =>
      HttpResponse.json({ url: `/api/v1/artifacts/${String(params.id)}/download?token=tk`, expires_at: "2099-01-01T00:00:00Z" }),
    ),
  ];
}

describe("visual laboratory (FP-09, FT-06)", () => {
  it("FP-09: normalizes regions from the comparison API, locators and pixel rectangles", () => {
    const box = regionBox({ box: [0.1, 0.2, 0.5, 0.6], unit: "normalized" }, null)!;
    expect([box.x, box.y, box.w, box.h].map((n) => Number(n.toFixed(6)))).toEqual([0.1, 0.2, 0.4, 0.4]);
    expect(regionBox({ bbox: [0, 0, 1, 1] }, null)).toEqual({ x: 0, y: 0, w: 1, h: 1 });
    expect(regionBox({ box: [64, 36, 128, 72], unit: "px" }, [640, 360])).toEqual({ x: 0.1, y: 0.1, w: 0.1, h: 0.1 });
    expect(regionBox({ x: 64, y: 36, width: 64, height: 36 }, [640, 360])).toEqual({ x: 0.1, y: 0.1, w: 0.1, h: 0.1 });
    expect(regionBox({ box: [0.1, 2, 0.5, 0.6] }, null)).toBeNull();
    expect(boxEdges({ x: 0.1, y: 0.2, w: 0.30001, h: 0.5 })).toEqual([0.1, 0.2, 0.4, 0.7]);
    expect(parseMasks([{ x0: "0.1", y0: "0", x1: "0.3", y1: "0.2" }, { x0: "0.5", y0: "0", x1: "0.4", y1: "1" }, { x0: "", y0: "0", x1: "1", y1: "1" }])).toEqual({
      masks: [[0.1, 0, 0.3, 0.2]],
      invalid: [1, 2],
    });
  });

  it("FP-09: builds OCR captions and surfaces missing capabilities with remediation", () => {
    const vtt = ocrCaptions(
      [
        obs({ id: "a", text_sanitized: "Pay now", locator: { artifact_id: "v", kind: "frame", start_ms: 0, bbox: [0, 0, 1, 1] }, data: { type: "ocr_text" } }),
        obs({ id: "b", text_sanitized: "Error --> 500", locator: { artifact_id: "v", kind: "frame", start_ms: 2500, bbox: [0, 0, 1, 1] }, data: { type: "ocr_text" } }),
      ],
      4000,
    );
    expect(vtt).toBe("WEBVTT\n\n00:00:00.000 --> 00:00:02.500\nPay now\n\n00:00:02.500 --> 00:00:04.000\nError → 500\n");
    expect(ocrCaptions([], null)).toBeNull();
    const markup = ocrCaptions(
      [obs({ id: "c", text_sanitized: "<b>A & B</b> --!> <c.x>", locator: { artifact_id: "v", kind: "frame", start_ms: 0, bbox: [0, 0, 1, 1] }, data: { type: "ocr_text" } })],
      1000,
    );
    expect(markup).toBe("WEBVTT\n\n00:00:00.000 --> 00:00:01.000\n&lt;b&gt;A &amp; B&lt;/b&gt; --!&gt; &lt;c.x&gt;\n");
    expect(capabilityIssues(observations)).toEqual([
      { capability: "tesseract", status: "BLOCKED", reason: "OCR not performed: tesseract is not installed", remediation: "install tesseract-ocr in the media image", artifactId: "art_vid" },
    ]);
    expect(hostMediaIssues([{ component: "media-tools:tesseract", level: "supported" }, { component: "media-tools:ffmpeg", level: "blocked" }, { component: "docker", level: "blocked" }])).toEqual([
      { component: "media-tools:ffmpeg", level: "blocked" },
    ]);
  });

  it("FP-09: without the timeline route the lab falls back to observations: regions with evidence links and DOM correlation", async () => {
    server.use(...labHandlers());
    const user = userEvent.setup();
    renderUi(<VisualLab caseId="case_1" />);
    const timeline = await screen.findByRole("list", { name: t("lab.timeline") });
    expect(screen.getByText(t("lab.timelineUnavailable"))).toBeInTheDocument();
    const items = within(timeline).getAllByRole("button");
    expect(items.map((b) => b.textContent)).toEqual([
      expect.stringContaining("Reference screenshot"),
      expect.stringContaining("Screenshot"),
      expect.stringContaining("Video"),
    ]);
    expect(screen.getByText("Media tool unavailable: media-tools:ffmpeg")).toBeInTheDocument();
    expect(screen.getByText("set BUGCLONE_MEDIA_IMAGE")).toBeInTheDocument();

    await user.click(items[1]!);
    expect(items[1]).toHaveAttribute("aria-pressed", "true");
    const image = await screen.findByRole("img", { name: "checkout.png with 1 grounded region(s)" });
    expect(image).toHaveAttribute("src", "/api/proxy/artifacts/art_shot/download?token=tk");
    const table = screen.getByRole("table", { name: t("lab.observationsTitle") });
    expect(within(table).getByText("Total: 120.00 EUR")).toBeInTheDocument();
    expect(within(table).getByText("91%")).toBeInTheDocument();
    expect(within(table).getAllByText(/region 0.1, 0.2, 0.4, 0.25/).length).toBe(1);
    expect(within(table).getAllByRole("button", { name: /^Show in evidence: observation / })).toHaveLength(2);

    const dom = screen.getByRole("table", { name: t("lab.domTitle") });
    expect(within(dom).getByText("click #pay failed: element is not visible")).toBeInTheDocument();
    expect(within(dom).getByRole("button", { name: t("lab.downloadEvidence") })).toBeInTheDocument();
  });

  it("FP-09: a video without OCR shows the exact BLOCKED reason and seeks to keyframes", async () => {
    server.use(...labHandlers());
    const user = userEvent.setup();
    renderUi(<VisualLab caseId="case_1" />);
    const timeline = await screen.findByRole("list", { name: t("lab.timeline") });
    await user.click(within(timeline).getAllByRole("button")[2]!);
    expect(await screen.findByText(t("lab.ocrBlocked"))).toBeInTheDocument();
    // the exact reason is in the BLOCKED notice and in the observation list of that evidence
    expect(screen.getAllByText("OCR not performed: tesseract is not installed")).toHaveLength(2);
    expect(screen.getByText("install tesseract-ocr in the media image")).toBeInTheDocument();
    const keyframes = await screen.findByRole("navigation", { name: t("lab.keyframes") });
    await user.click(within(keyframes).getByRole("button", { name: "Frame 0 at 1.5 s" }));
    expect(screen.getByText("Video moved to Frame 0 at 1.5 s.")).toBeInTheDocument();
  });

  it("FP-09: compares a chosen pair with manual masks and tolerance through the API", async () => {
    let query: URLSearchParams | null = null;
    server.use(
      http.get(api("cases/case_1/visual-comparison"), ({ request }) => {
        query = new URL(request.url).searchParams;
        return HttpResponse.json({
          case_id: "case_1",
          expected_artifact_id: "art_ref",
          actual_artifact_id: "art_shot",
          diff_artifact_id: "art_diff",
          viewport: [1280, 720],
          pixel_diff_ratio: 0.0123,
          regions: [{ box: [0.1, 0.2, 0.4, 0.25], unit: "normalized", pixels: 900 }],
          dom_differences: [],
          conclusion: "DIFFERENT",
          notes: [],
        });
      }),
    );
    const user = userEvent.setup();
    renderUi(<VisualComparison caseId="case_1" images={[ref, shot]} />);
    // the default pair is compared on open, without parameters
    expect(await screen.findByText("Different")).toBeInTheDocument();
    expect(query!.toString()).toBe("");
    await user.selectOptions(screen.getByRole("combobox", { name: t("visual.expected") }), "art_ref");
    await user.selectOptions(screen.getByRole("combobox", { name: t("visual.actual") }), "art_shot");
    await user.clear(screen.getByLabelText(/Tolerance per channel/));
    await user.type(screen.getByLabelText(/Tolerance per channel/), "8");
    await user.click(screen.getByRole("button", { name: t("visual.addMask") }));
    const mask = screen.getByRole("group", { name: "Mask 1" });
    await user.clear(within(mask).getByLabelText("Right"));
    await user.type(within(mask).getByLabelText("Right"), "0.05");
    await user.click(screen.getByRole("button", { name: t("visual.compareAgain") }));
    await waitFor(() => expect(query!.get("threshold")).toBe("8"));
    expect(query!.get("expected")).toBe("art_ref");
    expect(query!.get("actual")).toBe("art_shot");
    expect(query!.get("threshold")).toBe("8");
    expect(query!.getAll("mask")).toEqual(["0,0,0.05,0.1"]);
    const regions = screen.getByRole("table", { name: t("visual.regions") });
    expect(within(regions).getByText("left 10%, top 20%, 30% wide, 5% high")).toBeInTheDocument();
    await user.click(within(regions).getByRole("button", { name: "Mask this region (R1)" }));
    expect(screen.getByRole("group", { name: "Mask 2" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: t("visual.compareAgain") }));
    await waitFor(() => expect(query!.getAll("mask")).toEqual(["0,0,0.05,0.1", "0.1,0.2,0.4,0.25"]));
  });

  it("[FP-09] opening the comparison compares the default pair at once and a manual re-comparison still calls the API", async () => {
    // Regression for c27dabaec319: the panel showed nothing until "Compare" was pressed, so the
    // default pair (latest reference vs latest screenshot) was never compared on open.
    const queries: string[] = [];
    server.use(
      http.get(api("cases/case_1/visual-comparison"), ({ request }) => {
        queries.push(new URL(request.url).searchParams.toString());
        return HttpResponse.json({ case_id: "case_1", conclusion: "SAME", pixel_diff_ratio: 0, regions: [], dom_differences: [], notes: [] });
      }),
    );
    const user = userEvent.setup();
    renderUi(<VisualComparison caseId="case_1" images={[ref, shot]} />);
    await waitFor(() => expect(queries).toEqual([""]));
    const again = await screen.findByRole("button", { name: t("visual.compareAgain") });
    await user.selectOptions(screen.getByRole("combobox", { name: t("visual.actual") }), "art_shot");
    await user.click(again);
    await waitFor(() => expect(queries).toHaveLength(2));
    expect(new URLSearchParams(queries[1]).get("actual")).toBe("art_shot");
  });

  it("FP-09: refuses invalid masks before calling the API and explains INCONCLUSIVE results", async () => {
    let calls = 0;
    server.use(
      http.get(api("cases/case_1/visual-comparison"), () => {
        calls += 1;
        return HttpResponse.json({ case_id: "case_1", conclusion: "INCONCLUSIVE", notes: ["images have different dimensions (1280x720 vs 1024x768); not resized"] });
      }),
    );
    const user = userEvent.setup();
    renderUi(<VisualComparison caseId="case_1" />);
    expect(await screen.findByText(t("visual.inconclusive"))).toBeInTheDocument();
    expect(screen.getByText("images have different dimensions (1280x720 vs 1024x768); not resized")).toBeInTheDocument();
    expect(calls).toBe(1);
    await user.click(screen.getByRole("button", { name: t("visual.addMask") }));
    await user.clear(within(screen.getByRole("group", { name: "Mask 1" })).getByLabelText("Left"));
    await user.type(within(screen.getByRole("group", { name: "Mask 1" })).getByLabelText("Left"), "0.5");
    await user.click(screen.getByRole("button", { name: t("visual.compareAgain") }));
    expect(screen.getByText(t("visual.maskInvalid"))).toBeInTheDocument();
    expect(calls).toBe(1);
    await user.click(screen.getByRole("button", { name: "Remove mask 1" }));
    await user.click(screen.getByRole("button", { name: t("visual.compareAgain") }));
    await waitFor(() => expect(calls).toBe(2));
  });

  it("FT-06: conflicting UI and log evidence is flagged explicitly without a root cause", () => {
    const conflict = obs({
      id: "o_conflict",
      fact_kind: "CONFLICT",
      text_sanitized: "Screenshot shows a successful payment but the server log reports HTTP 500",
      data: {
        sides: [
          { source: "screenshot OCR", text: "Payment successful", locator: { artifact_id: "art_shot", kind: "bbox", bbox: [0.1, 0.2, 0.4, 0.25] } },
          { observation_id: "o_log" },
        ],
      },
    });
    const log = obs({ id: "o_log", text_sanitized: "POST /pay 500", extractor: "bugclone_media.log", locator: { artifact_id: "art_log", kind: "line", line: 42 } });
    expect(findConflicts([conflict, log])).toEqual([
      {
        id: "o_conflict",
        statement: "Screenshot shows a successful payment but the server log reports HTTP 500",
        sides: [
          { text: "Payment successful", source: "screenshot OCR", locator: { artifact_id: "art_shot", kind: "bbox", bbox: [0.1, 0.2, 0.4, 0.25] }, observationId: null },
          { text: "POST /pay 500", source: "bugclone_media.log", locator: { artifact_id: "art_log", kind: "line", line: 42 }, observationId: "o_log" },
        ],
      },
    ]);
    renderUi(<EvidenceConflicts analysis={{ observations: [conflict, log] }} />);
    expect(screen.getByText(t("conflict.title"))).toBeInTheDocument();
    expect(screen.getByText(t("conflict.noRootCause"))).toBeInTheDocument();
    expect(screen.getByText("POST /pay 500")).toBeInTheDocument();
    expect(screen.getByText(/line 42/)).toBeInTheDocument();
  });

  it("FT-06: no conflict panel is invented when the analysis reports none", () => {
    const { container } = renderUi(<EvidenceConflicts analysis={{ observations }} />);
    expect(container).toBeEmptyDOMElement();
    renderUi(<EvidenceConflicts analysis={{ observations: [], status: "CONFLICTING_EVIDENCE" }} />);
    expect(screen.getByText(t("conflict.reportedWithoutDetail"))).toBeInTheDocument();
  });
});
