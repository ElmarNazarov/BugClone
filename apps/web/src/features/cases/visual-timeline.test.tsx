// SPDX-License-Identifier: Apache-2.0
import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { VisualLab, mergeOverlays } from "@/features/cases/visual-lab";
import { buildCorrection, buildGrounding, defaultPair, parseBox } from "@/features/cases/visual-model";
import { translate } from "@/i18n/core";
import {
  type GroundingRequest,
  type ManualCorrectionCreate,
  type OverlayRequest,
  type TimelineFrame,
  type VisualObservation,
  type VisualTimeline,
  type VisualTimelineOut,
} from "@/lib/api/types";
import { renderUi } from "@/test/render";
import { api, envelope, http, HttpResponse, server } from "@/test/server";

const t = (key: Parameters<typeof translate>[1], params?: Record<string, string | number>) => translate("en", key, params);

function frame(overrides: Partial<TimelineFrame> & { id: string }): TimelineFrame {
  return {
    artifact_id: "art_shot",
    evidence: { artifact_id: "art_shot", role: "screenshot", locator: { artifact_id: "art_shot", kind: "whole" } },
    width: 1280,
    height: 720,
    image_path: `${overrides.id}.png`,
    image_artifact_id: `png_${overrides.id}`,
    kind: "screenshot",
    ocr_status: "OK",
    time_ms: 0,
    ...overrides,
  };
}

const frames: TimelineFrame[] = [
  frame({
    id: "f_shot",
    label: "checkout.png",
    time_ms: 1000,
    artifact_id: "art_shot",
  }),
  frame({
    id: "f_ref",
    kind: "reference",
    label: "expected.png",
    time_ms: 0,
    artifact_id: "art_ref",
    evidence: { artifact_id: "art_ref", role: "reference_screenshot", locator: { artifact_id: "art_ref", kind: "whole" } },
  }),
  frame({
    id: "f_kf",
    kind: "keyframe",
    label: null,
    time_ms: 2500,
    frame_index: 0,
    artifact_id: "art_vid",
    image_artifact_id: null,
    ocr_status: "SKIPPED",
    evidence: { artifact_id: "art_vid", role: "video", locator: { artifact_id: "art_vid", kind: "frame", frame_index: 0, start_ms: 2500 } },
  }),
];

function observation(overrides: Partial<VisualObservation> & { id: string; frame_id: string }): VisualObservation {
  return {
    kind: "ocr_text",
    text_sanitized: "",
    confidence: 91,
    confidence_class: "UNCERTAIN",
    status: "auto",
    evidence: { artifact_id: "art_shot", role: "screenshot", locator: { artifact_id: "art_shot", kind: "bbox", bbox: [0.1, 0.2, 0.4, 0.25] } },
    ...overrides,
  };
}

const total = observation({
  id: "vo_total",
  frame_id: "f_shot",
  text_sanitized: "Total: 120.00 EUR",
  bbox: [0.1, 0.2, 0.4, 0.25],
  word_boxes: [
    { text: "Total:", bbox: [0.1, 0.2, 0.2, 0.25], confidence: 93 },
    { text: "120.00", bbox: [0.21, 0.2, 0.33, 0.25], confidence: 90 },
  ],
});
const expectedTotal = observation({
  id: "vo_ref",
  frame_id: "f_ref",
  text_sanitized: "Total: 100.00 EUR",
  bbox: [0.1, 0.2, 0.4, 0.25],
  evidence: { artifact_id: "art_ref", role: "reference_screenshot", locator: { artifact_id: "art_ref", kind: "bbox", bbox: [0.1, 0.2, 0.4, 0.25] } },
});

const element = { index: 3, line: 12, path: "html>body>main>p", selector: "#total", tag: "p", testid: "order-total", text_sanitized: "Total: 120.00 EUR" };

function timeline(overrides: Partial<VisualTimeline> = {}): VisualTimeline {
  return {
    case_id: "case_1",
    frames,
    observations: [total, expectedTotal],
    dom_artifact_id: "art_dom",
    dom_elements: [element],
    dom_matches: [
      {
        observation_id: "vo_total",
        element,
        match: "exact",
        score: 1,
        evidence: { artifact_id: "art_dom", role: "dom_snapshot", locator: { artifact_id: "art_dom", kind: "line", line: 12 } },
      },
    ],
    capabilities: [
      { component: "tesseract", level: "supported", version: "5.3.4" },
      { component: "ffmpeg", level: "blocked", detail: "ffmpeg not found on PATH", remediation: "install ffmpeg in the media worker image" },
    ],
    overlays: [{ frame_id: "f_shot", boxes: 1, legend: { ocr: "OCR text" }, path: "f_shot-overlay.png", artifact_id: "art_ovl_1" }],
    differences: [],
    groundings: [],
    corrections: [],
    notes: ["video keyframes are sampled every 2.5 s"],
    truncated: false,
    ...overrides,
  };
}

function ready(overrides: Partial<VisualTimeline> = {}): VisualTimelineOut {
  return { case_id: "case_1", status: "READY", timeline: timeline(overrides), timeline_artifact_id: "art_tl", reason: null, updated_at: "2026-12-01T10:00:00Z" };
}

function baseHandlers(out: () => VisualTimelineOut) {
  return [
    http.get(api("cases/case_1/visual-timeline"), () => HttpResponse.json(out())),
    http.post(api("artifacts/:id/download-link"), ({ params }) =>
      HttpResponse.json({ url: `/api/v1/artifacts/${String(params.id)}/download?token=tk`, expires_at: "2099-01-01T00:00:00Z" }),
    ),
  ];
}

describe("visual laboratory on the timeline routes (FP-09, FT-26)", () => {
  it("[FP-09] [FR-08] [FT-26] shows frames in time order, blocked tools with remediation, OCR boxes with evidence and DOM correlation", async () => {
    server.use(...baseHandlers(() => ready()));
    const user = userEvent.setup();
    renderUi(<VisualLab caseId="case_1" />);
    const strip = await screen.findByRole("list", { name: t("lab.timeline") });
    const items = within(strip).getAllByRole("button");
    expect(items.map((b) => b.textContent)).toEqual([expect.stringContaining("Reference"), expect.stringContaining("Screenshot"), expect.stringContaining("Video keyframe")]);
    expect(within(items[2]!).getByText(t("ocrStatus.SKIPPED"))).toBeInTheDocument();
    expect(screen.getByText("Media tool unavailable: ffmpeg")).toBeInTheDocument();
    expect(screen.getByText("ffmpeg not found on PATH")).toBeInTheDocument();
    expect(screen.getByText("install ffmpeg in the media worker image")).toBeInTheDocument();
    expect(screen.getByText("video keyframes are sampled every 2.5 s")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: t("lab.downloadTimeline") })).toBeInTheDocument();

    await user.click(items[1]!);
    expect(items[1]).toHaveAttribute("aria-pressed", "true");
    const image = await screen.findByRole("img", { name: "checkout.png · at 1 s with 1 OCR region(s)" });
    expect(image).toHaveAttribute("src", "/api/proxy/artifacts/png_f_shot/download?token=tk");
    const table = screen.getByRole("table", { name: t("lab.observationsTitle") });
    expect(within(table).getByText("Total: 120.00 EUR")).toBeInTheDocument();
    expect(within(table).getByText("91%")).toBeInTheDocument();
    expect(within(table).getByText("2 word box(es)")).toBeInTheDocument();
    expect(within(table).getByText(t("observationStatus.auto"))).toBeInTheDocument();
    expect(within(table).getByRole("button", { name: `${t("lab.downloadEvidence")} art_shot` })).toBeInTheDocument();
    // viewers cannot correct
    expect(within(table).queryByRole("button", { name: /^Correct/ })).toBeNull();

    const dom = screen.getByRole("table", { name: t("lab.domTitle") });
    expect(within(dom).getByText("#total")).toBeInTheDocument();
    expect(within(dom).getByText(t("domMatch.exact"))).toBeInTheDocument();
    expect(within(dom).getByText(/line 12/)).toBeInTheDocument();
    const overlays = screen.getByRole("table", { name: t("lab.overlays.title") });
    expect(within(overlays).getByText("ocr: OCR text")).toBeInTheDocument();

    // a keyframe without a stored image links its source evidence instead
    await user.click(items[2]!);
    expect(await screen.findByText(t("lab.noFrameImage"))).toBeInTheDocument();
    expect(screen.getByText(/frame 0/)).toBeInTheDocument();
  });

  it("[FP-09] [FT-26] without OCR the frames and the grounding answer BLOCKED with the exact reason and remediation", async () => {
    const blocked = ready({
      frames: frames.map((f) => ({ ...f, ocr_status: "BLOCKED" })),
      observations: [],
      dom_matches: [],
      capabilities: [{ component: "tesseract", level: "blocked", detail: "tesseract not found on PATH", remediation: "install tesseract-ocr 5 in the media worker image" }],
    });
    let request: GroundingRequest | null = null;
    server.use(
      ...baseHandlers(() => blocked),
      http.post(api("cases/case_1/visual-timeline/ground"), async ({ request: r }) => {
        request = (await r.json()) as GroundingRequest;
        return HttpResponse.json({ case_id: "case_1", query: request, status: "BLOCKED", matches: [], reason: "no frame was OCR-ed (tesseract unavailable or no frames)", recorded: false });
      }),
    );
    const user = userEvent.setup();
    renderUi(<VisualLab caseId="case_1" />);
    expect(await screen.findByText(t("lab.ocrBlocked"))).toBeInTheDocument();
    expect(screen.getAllByText("tesseract not found on PATH").length).toBeGreaterThan(0);
    expect(screen.getByText(t("lab.noObservationsBlocked"))).toBeInTheDocument();

    const find = screen.getByRole("button", { name: t("lab.ground.run") });
    await user.click(find);
    expect(screen.getByLabelText(t("lab.ground.text"))).toHaveAccessibleDescription(new RegExp(t("lab.ground.err.empty")));
    expect(request).toBeNull();
    await user.type(screen.getByLabelText(t("lab.ground.text")), "Total");
    await user.click(find);
    expect(await screen.findByText("no frame was OCR-ed (tesseract unavailable or no frames)")).toBeInTheDocument();
    expect(screen.getByText(t("lab.ground.blocked"))).toBeInTheDocument();
    expect(screen.getAllByText("install tesseract-ocr 5 in the media worker image").length).toBeGreaterThan(1);
    expect(request).toEqual({ text: "Total" });
  });

  it("[FP-09] [NFR-27] a grounding match is shown on its frame and announced; recorded queries refresh the timeline", async () => {
    let gets = 0;
    let request: GroundingRequest | null = null;
    server.use(
      ...baseHandlers(() => {
        gets += 1;
        return ready();
      }),
      http.post(api("cases/case_1/visual-timeline/ground"), async ({ request: r }) => {
        request = (await r.json()) as GroundingRequest;
        return HttpResponse.json({
          case_id: "case_1",
          query: request,
          status: "FOUND",
          recorded: true,
          matches: [
            {
              frame_id: "f_shot",
              bbox: [0.1, 0.2, 0.4, 0.25],
              matched_text: "Total: 120.00 EUR",
              score: 0.97,
              observation_ids: ["vo_total"],
              element,
              evidence: { artifact_id: "art_shot", role: "screenshot", locator: { artifact_id: "art_shot", kind: "bbox", bbox: [0.1, 0.2, 0.4, 0.25] } },
            },
          ],
        });
      }),
    );
    const user = userEvent.setup();
    renderUi(<VisualLab caseId="case_1" />);
    await screen.findByRole("list", { name: t("lab.timeline") });
    await user.type(screen.getByLabelText(t("lab.ground.text")), "Total: 120");
    await user.type(screen.getByLabelText(t("lab.ground.selector")), "[[data-testid=order-total]");
    await user.selectOptions(screen.getByRole("combobox", { name: t("lab.ground.frame") }), "f_shot");
    await user.click(screen.getByRole("button", { name: t("lab.ground.run") }));
    const matches = await screen.findByRole("table", { name: t("lab.ground.matches") });
    expect(request).toEqual({ text: "Total: 120", selector: "[data-testid=order-total]", frame_id: "f_shot" });
    expect(within(matches).getByText("0.97")).toBeInTheDocument();
    expect(screen.getByText(t("groundingStatus.FOUND"))).toBeInTheDocument();
    await waitFor(() => expect(gets).toBe(2));

    within(matches).getByRole("button", { name: "Show on frame: match G1" }).focus();
    await user.keyboard("{Enter}");
    expect(await screen.findByText("Showing G on checkout.png · at 1 s.")).toBeInTheDocument();
    expect(await screen.findByRole("img", { name: "checkout.png · at 1 s with 1 OCR region(s)" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: t("lab.viewerTitle", { name: "checkout.png · at 1 s" }) })).toBeInTheDocument();
  });

  it("[FP-09] [NFR-27] a member corrects an OCR observation with the keyboard and the timeline is replaced", async () => {
    const bodies: Array<{ body: ManualCorrectionCreate; key: string | null }> = [];
    server.use(
      ...baseHandlers(() => ready()),
      http.post(api("cases/case_1/visual-timeline/corrections"), async ({ request }) => {
        const body = (await request.json()) as ManualCorrectionCreate;
        bodies.push({ body, key: request.headers.get("idempotency-key") });
        return HttpResponse.json(
          ready({
            observations: [{ ...total, text_sanitized: "Total: 126.00 EUR", status: "corrected" }, expectedTotal],
            corrections: [{ observation_id: "vo_total", action: "replace_text", text: "Total: 126.00 EUR", author: "usr_owner", reason: "OCR misread 6 as 0" }],
          }),
        );
      }),
    );
    const user = userEvent.setup();
    renderUi(<VisualLab caseId="case_1" canWrite />);
    const strip = await screen.findByRole("list", { name: t("lab.timeline") });
    await user.click(within(strip).getAllByRole("button")[1]!);
    const correct = await screen.findByRole("button", { name: "Correct observation 1" });
    correct.focus();
    await user.keyboard("{Enter}");
    const action = screen.getByRole("combobox", { name: t("lab.correction.action") });
    expect(action).toHaveFocus();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("combobox", { name: t("lab.correction.action") })).toBeNull();
    expect(correct).toHaveFocus();

    await user.keyboard("{Enter}");
    await user.selectOptions(screen.getByRole("combobox", { name: t("lab.correction.action") }), "set_bbox");
    const left = screen.getByRole("spinbutton", { name: t("visual.edge.x0") });
    await user.clear(left);
    await user.type(left, "0.9");
    await user.click(screen.getByRole("button", { name: t("lab.correction.submit") }));
    expect(screen.getByText(t("lab.correction.err.bbox"))).toBeInTheDocument();
    expect(bodies).toHaveLength(0);

    await user.selectOptions(screen.getByRole("combobox", { name: t("lab.correction.action") }), "replace_text");
    const text = screen.getByLabelText(new RegExp(`^${t("lab.correction.text")}`));
    await user.clear(text);
    await user.type(text, "Total: 126.00 EUR");
    await user.type(screen.getByLabelText(t("lab.correction.reason")), "OCR misread 6 as 0");
    await user.click(screen.getByRole("button", { name: t("lab.correction.submit") }));
    expect(await screen.findByText(t("lab.correction.saved"))).toBeInTheDocument();
    expect(bodies[0]!.body).toEqual({ observation_id: "vo_total", action: "replace_text", text: "Total: 126.00 EUR", reason: "OCR misread 6 as 0", idempotency_key: bodies[0]!.key });
    const table = screen.getByRole("table", { name: t("lab.observationsTitle") });
    expect(within(table).getByText(t("observationStatus.corrected"))).toBeInTheDocument();
    const history = screen.getByRole("table", { name: t("lab.corrections.title") });
    expect(within(history).getByText("usr_owner")).toBeInTheDocument();
  });

  it("[FP-09] [DT-07] compares expected and actual frames with masks and a tolerance and lists the stored difference", async () => {
    let body: OverlayRequest | null = null;
    server.use(
      ...baseHandlers(() => ready()),
      http.post(api("cases/case_1/visual-timeline/overlays"), async ({ request }) => {
        body = (await request.json()) as OverlayRequest;
        return HttpResponse.json({
          case_id: "case_1",
          notes: ["masked 1 region"],
          overlays: [{ frame_id: "f_shot", boxes: 3, legend: { difference: "changed pixels" }, path: "f_shot-diff-overlay.png", artifact_id: "art_ovl_2" }],
          differences: [
            {
              id: "vd_1",
              expected_frame_id: "f_ref",
              actual_frame_id: "f_shot",
              expected: { artifact_id: "art_ref", role: "reference_screenshot", locator: { artifact_id: "art_ref", kind: "whole" } },
              actual: { artifact_id: "art_shot", role: "screenshot", locator: { artifact_id: "art_shot", kind: "whole" } },
              comparable: true,
              identical: false,
              diff_ratio: 0.0123,
              differing_pixels: 11336,
              compared_pixels: 921600,
              threshold: 8,
              masks: [[0, 0, 0.2, 0.1]],
              regions: [[0.1, 0.2, 0.4, 0.25]],
              diff_artifact_id: "art_diff",
              text_differences: [{ kind: "changed", expected: "Total: 100.00 EUR", actual: "Total: 120.00 EUR" }],
            },
          ],
        });
      }),
    );
    const user = userEvent.setup();
    renderUi(<VisualLab caseId="case_1" />);
    await screen.findByRole("list", { name: t("lab.timeline") });
    expect(screen.getByRole("combobox", { name: t("visual.expected") })).toHaveValue("f_ref");
    expect(screen.getByRole("combobox", { name: t("visual.actual") })).toHaveValue("f_shot");
    const threshold = screen.getByRole("spinbutton", { name: t("visual.threshold") });
    await user.clear(threshold);
    await user.type(threshold, "300");
    await user.click(screen.getByRole("button", { name: t("visual.addMask") }));
    const mask = screen.getByRole("group", { name: "Mask 1" });
    await user.clear(within(mask).getByLabelText("Right"));
    await user.type(within(mask).getByLabelText("Right"), "0.2");
    await user.click(screen.getByRole("button", { name: t("visual.compare") }));
    expect(threshold).toHaveAccessibleDescription(new RegExp(t("visual.thresholdInvalid")));
    expect(body).toBeNull();
    await user.clear(threshold);
    await user.type(threshold, "8");
    await user.click(screen.getByRole("button", { name: t("visual.compare") }));
    const difference = await screen.findByRole("article", { name: /^expected\.png · at 0.* → checkout\.png · at 1 s$/ });
    expect(body).toMatchObject({
      frame_ids: ["f_ref", "f_shot"],
      masks: [[0, 0, 0.2, 0.1]],
      compare: { expected_frame_id: "f_ref", actual_frame_id: "f_shot", masks: [[0, 0, 0.2, 0.1]], threshold: 8 },
    });
    expect(body!.idempotency_key).toBeTruthy();
    expect(within(difference).getByText("1.23%")).toBeInTheDocument();
    expect(within(difference).getByText("11,336 of 921,600")).toBeInTheDocument();
    expect(within(difference).getByText("Total: 100.00 EUR")).toBeInTheDocument();
    expect(within(difference).getByText(t("textDifference.changed"))).toBeInTheDocument();
    expect(within(difference).getByRole("button", { name: t("lab.diff.download") })).toBeInTheDocument();
    expect(within(difference).getByText(t("lab.diff.notVerdict"))).toBeInTheDocument();
    expect(screen.getByText("masked 1 region")).toBeInTheDocument();
    // the overlay of the compared frame is replaced by the new one
    const overlays = screen.getByRole("table", { name: t("lab.overlays.title") });
    expect(within(overlays).getByText("difference: changed pixels")).toBeInTheDocument();
    expect(within(overlays).queryByText("ocr: OCR text")).toBeNull();
    await user.click(within(difference).getByRole("button", { name: t("visual.load") }));
    expect(await within(difference).findByRole("img", { name: "Difference image with 1 changed region(s)" })).toHaveAttribute("src", "/api/proxy/artifacts/art_diff/download?token=tk");
  });

  it("[FP-09] [FT-26] NOT_BUILT, FAILED and PENDING states show the API reason; a pending timeline is polled", async () => {
    let current: VisualTimelineOut = { case_id: "case_1", status: "PENDING", timeline: null, reason: null };
    server.use(...baseHandlers(() => current));
    const intervals: Array<{ fn: () => void; ms: number }> = [];
    const spy = vi.spyOn(window, "setInterval").mockImplementation(((fn: () => void, ms?: number) => {
      intervals.push({ fn, ms: ms ?? 0 });
      return intervals.length;
    }) as typeof window.setInterval);
    try {
      renderUi(<VisualLab caseId="case_1" />);
      expect(await screen.findByText(t("lab.pending"))).toBeInTheDocument();
      expect(screen.getByText(t("lab.pendingHelp", { seconds: 3 }))).toBeInTheDocument();
      const poll = intervals.find((i) => i.ms === 3000);
      expect(poll).toBeDefined();
      current = { case_id: "case_1", status: "FAILED", timeline: null, reason: "ffprobe exited with status 1 for session.mp4" };
      await act(async () => {
        poll!.fn();
      });
      expect(await screen.findByText("ffprobe exited with status 1 for session.mp4")).toBeInTheDocument();
      expect(screen.getByText(t("lab.failed"))).toBeInTheDocument();
    } finally {
      spy.mockRestore();
    }
    server.use(...baseHandlers(() => ({ case_id: "case_1", status: "NOT_BUILT", timeline: null, reason: "no screenshots or videos attached" })));
    renderUi(<VisualLab caseId="case_1" />);
    expect(await screen.findByText("no screenshots or videos attached")).toBeInTheDocument();
    expect(screen.getByText(t("lab.notBuilt"))).toBeInTheDocument();
  });

  it("[FP-09] validates grounding, correction and box inputs like the API", () => {
    expect(buildGrounding(" ", " ", "")).toEqual({ body: null, problem: "empty" });
    expect(buildGrounding("x".repeat(501), "", "").problem).toBe("textTooLong");
    expect(buildGrounding("", "#a".repeat(151), "").problem).toBe("selectorTooLong");
    expect(buildGrounding(" Pay ", "", "f_1").body).toEqual({ text: "Pay", frame_id: "f_1" });
    expect(parseBox(["0", "0", "1", "1"])).toEqual([0, 0, 1, 1]);
    expect(parseBox(["0.5", "0", "0.4", "1"])).toBeNull();
    expect(parseBox(["0", "0", "1.2", "1"])).toBeNull();
    expect(parseBox(["", "0", "1", "1"])).toBeNull();
    expect(buildCorrection("o", "confirm", "ignored", ["0", "0", "1", "1"], "").body).toEqual({ observation_id: "o", action: "confirm", reason: "" });
    expect(buildCorrection("o", "replace_text", " ", [], "").problems).toEqual(["textRequired"]);
    expect(buildCorrection("o", "replace_text", "x".repeat(4001), [], "").problems).toEqual(["textTooLong"]);
    expect(buildCorrection("o", "set_bbox", "", ["0", "0", "0.5", "0.5"], "moved").body).toEqual({ observation_id: "o", action: "set_bbox", bbox: [0, 0, 0.5, 0.5], reason: "moved" });
    expect(buildCorrection("o", "reject", "", [], "r".repeat(501)).problems).toEqual(["reasonTooLong"]);
    expect(defaultPair(frames)).toEqual({ expected: "f_ref", actual: "f_shot" });
    expect(mergeOverlays([{ frame_id: "a", boxes: 1, path: "a.png" }], [{ frame_id: "a", boxes: 2, path: "a2.png" }, { frame_id: "b", boxes: 1, path: "b.png" }])).toEqual([
      { frame_id: "a", boxes: 2, path: "a2.png" },
      { frame_id: "b", boxes: 1, path: "b.png" },
    ]);
  });

  it("[FP-09] an API error other than a missing route is shown with a retry", async () => {
    server.use(http.get(api("cases/case_1/visual-timeline"), () => envelope(503, "BACKEND_UNAVAILABLE", "media store unavailable")));
    renderUi(<VisualLab caseId="case_1" />);
    expect(await screen.findByText("media store unavailable")).toBeInTheDocument();
  });
});
