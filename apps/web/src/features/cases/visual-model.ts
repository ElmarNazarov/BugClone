// SPDX-License-Identifier: Apache-2.0
/**
 * Pure helpers of the visual laboratory over the contracts 0.11 `VisualTimeline` document (FP-09):
 * frame and observation lookups, request validation mirroring the API's strict models, and the
 * capability state that decides when OCR/keyframes are BLOCKED (FT-26).
 */
import {
  type CapabilityReport,
  type GroundingRequest,
  type ManualCorrectionCreate,
  type TimelineFrame,
  type VisualObservation,
  type VisualTimeline,
} from "@/lib/api/types";

export type NormalizedBox = [number, number, number, number];
export type CorrectionAction = ManualCorrectionCreate["action"];
export const CORRECTION_ACTIONS: readonly CorrectionAction[] = ["confirm", "reject", "replace_text", "set_bbox"];
export const OBSERVATION_STATUSES = ["auto", "confirmed", "rejected", "corrected"] as const;
export const FRAME_KINDS: readonly TimelineFrame["kind"][] = ["reference", "screenshot", "keyframe"];
export const GROUNDING_STATUSES = ["FOUND", "AMBIGUOUS", "NOT_FOUND", "BLOCKED"] as const;
export const OCR_STATUSES = ["OK", "BLOCKED", "FAILED", "TIMEOUT", "SKIPPED"] as const;
export const TEXT_DIFFERENCE_KINDS = ["changed", "missing", "extra"] as const;
export const DOM_MATCH_KINDS = ["exact", "contains", "tokens"] as const;

export const MAX_GROUND_TEXT = 500;
export const MAX_GROUND_SELECTOR = 300;
export const MAX_CORRECTION_TEXT = 4000;
export const MAX_CORRECTION_REASON = 500;
export const MAX_OVERLAY_MASKS = 32;
export const MAX_OVERLAY_FRAMES = 50;
/** While a timeline is PENDING the lab polls at this interval. */
export const TIMELINE_POLL_MS = 3_000;

/** Media tools of the lab and what each one enables. */
export const MEDIA_TOOLS = ["tesseract", "ffmpeg", "ffprobe"] as const;

export function framesOf(timeline: VisualTimeline | null | undefined): TimelineFrame[] {
  return [...(timeline?.frames ?? [])].sort((a, b) => (a.time_ms ?? 0) - (b.time_ms ?? 0) || (a.frame_index ?? 0) - (b.frame_index ?? 0));
}

export function observationsOnFrame(timeline: VisualTimeline | null | undefined, frameId: string): VisualObservation[] {
  return (timeline?.observations ?? []).filter((o) => o.frame_id === frameId);
}

/** Capabilities that are not usable (blocked or unsupported) — shown, never hidden (FT-26). */
export function blockedCapabilities(capabilities: readonly CapabilityReport[] | undefined): CapabilityReport[] {
  return (capabilities ?? []).filter((c) => c.level === "blocked" || c.level === "unsupported");
}

/** The capability report a non-OK OCR status points at (tesseract), when the timeline carries it. */
export function ocrCapability(capabilities: readonly CapabilityReport[] | undefined): CapabilityReport | null {
  return (capabilities ?? []).find((c) => /tesseract|ocr/i.test(c.component)) ?? null;
}

function isUnit(n: number): boolean {
  return Number.isFinite(n) && n >= 0 && n <= 1;
}

/** Parses four edge inputs into a normalized box (`0 <= x0 <= x1 <= 1`, same for y), or null. */
export function parseBox(edges: readonly string[]): NormalizedBox | null {
  if (edges.length !== 4 || edges.some((e) => e.trim() === "")) return null;
  const [x0, y0, x1, y1] = edges.map(Number) as NormalizedBox;
  if (![x0, y0, x1, y1].every(isUnit) || x0 > x1 || y0 > y1) return null;
  return [x0, y0, x1, y1];
}

export type GroundingProblem = "empty" | "textTooLong" | "selectorTooLong";

/** `GroundingRequest` with the API's rules: at least one of text/selector, bounded lengths. */
export function buildGrounding(text: string, selector: string, frameId: string): { body: GroundingRequest | null; problem: GroundingProblem | null } {
  const t = text.trim();
  const s = selector.trim();
  if (!t && !s) return { body: null, problem: "empty" };
  if (t.length > MAX_GROUND_TEXT) return { body: null, problem: "textTooLong" };
  if (s.length > MAX_GROUND_SELECTOR) return { body: null, problem: "selectorTooLong" };
  return { body: { ...(t ? { text: t } : {}), ...(s ? { selector: s } : {}), ...(frameId ? { frame_id: frameId } : {}) }, problem: null };
}

export type CorrectionProblem = "textRequired" | "textTooLong" | "bboxInvalid" | "reasonTooLong";

/** `ManualCorrectionCreate` without the idempotency key: text only for replace_text, bbox only for set_bbox. */
export function buildCorrection(
  observationId: string,
  action: CorrectionAction,
  text: string,
  edges: readonly string[],
  reason: string,
): { body: Omit<ManualCorrectionCreate, "idempotency_key"> | null; problems: CorrectionProblem[] } {
  const problems: CorrectionProblem[] = [];
  const value = text.trim();
  let bbox: NormalizedBox | null = null;
  if (action === "replace_text") {
    if (!value) problems.push("textRequired");
    else if (value.length > MAX_CORRECTION_TEXT) problems.push("textTooLong");
  }
  if (action === "set_bbox") {
    bbox = parseBox(edges);
    if (!bbox) problems.push("bboxInvalid");
  }
  if (reason.length > MAX_CORRECTION_REASON) problems.push("reasonTooLong");
  if (problems.length > 0) return { body: null, problems };
  return {
    body: {
      observation_id: observationId,
      action,
      ...(action === "replace_text" ? { text: value } : {}),
      ...(action === "set_bbox" && bbox ? { bbox } : {}),
      reason: reason.trim(),
    },
    problems,
  };
}

/** Default expected/actual pair: the first reference frame against the first screenshot after it. */
export function defaultPair(frames: readonly TimelineFrame[]): { expected: string; actual: string } {
  const reference = frames.find((f) => f.kind === "reference") ?? frames[0];
  const actual = frames.find((f) => f.id !== reference?.id && f.kind !== "reference") ?? frames.find((f) => f.id !== reference?.id);
  return { expected: reference?.id ?? "", actual: actual?.id ?? "" };
}
