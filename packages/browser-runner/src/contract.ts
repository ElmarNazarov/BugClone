// SPDX-License-Identifier: Apache-2.0
/**
 * Browser-runner I/O contract (implementation guide §6, "Browser runner contract").
 *
 * `Selector`, `UiStep`, `UiAction` and `UiObservation` mirror `bugclone_domain.models.oracle`
 * (JSON schemas in /schemas/executable-plan.v1.json and /schemas/execution-receipt.v1.json).
 * The mirrors are strict (unknown fields rejected) exactly like the pydantic `StrictModel`s;
 * `test/contract-drift.test.ts` fails when the domain schemas and these mirrors diverge.
 *
 * Fields marked "extension" are local to the browser runner (see README "Contract gaps").
 */
import { z } from "zod";

export const BROWSER_NAMES = ["chromium", "firefox", "webkit"] as const;
export type BrowserName = (typeof BROWSER_NAMES)[number];

export const UI_STEP_ACTIONS = [
  "goto",
  "click",
  "fill",
  "select",
  "press",
  "check",
  "expect_visible",
  "expect_text",
  "screenshot",
  "wait_for",
] as const;
export type UiStepAction = (typeof UI_STEP_ACTIONS)[number];

export const PHASES = ["setup", "actions", "observe"] as const;
export type Phase = (typeof PHASES)[number];

const nullableString = z.string().nullable().default(null);

export const SelectorSchema = z
  .strictObject({
    role: nullableString,
    name: nullableString,
    testid: nullableString,
    text: nullableString,
    css: z.string().max(200).nullable().default(null),
    nth: z.int().min(0).nullable().default(null),
  })
  .refine((s) => Boolean(s.role || s.testid || s.text || s.css), {
    message: "selector needs role, testid, text or css",
  });
export type Selector = z.infer<typeof SelectorSchema>;

export const UiStepSchema = z.strictObject({
  action: z.enum(UI_STEP_ACTIONS),
  target: SelectorSchema.nullable().default(null),
  url: z
    .string()
    .nullable()
    .default(null)
    .refine((v) => v === null || (v.startsWith("/") && !v.startsWith("//")), {
      message: "ui urls must be service-relative paths starting with '/' (no external navigation)",
    }),
  value: z.string().max(2000).nullable().default(null),
  timeout_ms: z.int().min(100).max(120_000).default(10_000),
});
export type UiStep = z.infer<typeof UiStepSchema>;

export const UiActionSchema = z.strictObject({
  kind: z.literal("ui").default("ui"),
  service: z.string().default("web"),
  browser: z.enum(BROWSER_NAMES).default("chromium"),
  viewport: z.tuple([z.int().min(1).max(10_000), z.int().min(1).max(10_000)]).default([1280, 800]),
  actor: nullableString,
  steps: z.array(UiStepSchema).min(1),
});
export type UiAction = z.infer<typeof UiActionSchema>;

export const UiPlanItemSchema = z.strictObject({
  phase: z.enum(PHASES),
  action_index: z.int().min(0),
  action: UiActionSchema,
});
export type UiPlanItem = z.infer<typeof UiPlanItemSchema>;

/** Extension: deterministic device/browser profile applied to every browser context. */
export const BrowserProfileSchema = z.strictObject({
  locale: z.string().min(2).max(35).default("en-US"),
  timezone_id: z.string().min(1).max(64).default("UTC"),
  color_scheme: z.enum(["light", "dark", "no-preference"]).default("light"),
  reduced_motion: z.enum(["reduce", "no-preference"]).default("reduce"),
  forced_colors: z.enum(["active", "none"]).default("none"),
  /** Playwright device descriptor name (e.g. "Pixel 7"); viewport always comes from the UiAction. */
  device: z.string().max(100).nullable().default(null),
  device_scale_factor: z.number().min(0.5).max(4).nullable().default(null),
  user_agent: z.string().max(500).nullable().default(null),
  is_mobile: z.boolean().nullable().default(null),
  has_touch: z.boolean().nullable().default(null),
  dialog_policy: z.enum(["accept", "dismiss"]).default("accept"),
  ignore_https_errors: z.boolean().default(false),
  /** Freeze `Date.now()` / `new Date()` at this ISO-8601 instant (Playwright clock API). */
  fixed_time: z.iso.datetime({ offset: true }).nullable().default(null),
});
export type BrowserProfile = z.infer<typeof BrowserProfileSchema>;

/** Extension: synthetic-actor credentials injected by the trusted launcher (never logged). */
export const ActorCredentialsSchema = z.strictObject({
  extra_http_headers: z.record(z.string().min(1).max(200), z.string().max(8192)).default({}),
  http_credentials: z
    .strictObject({ username: z.string().max(500), password: z.string().max(2000) })
    .nullable()
    .default(null),
});
export type ActorCredentials = z.infer<typeof ActorCredentialsSchema>;

const httpUrl = z.string().refine(
  (v) => {
    try {
      const u = new URL(v);
      return (u.protocol === "http:" || u.protocol === "https:") && u.username === "" && u.password === "";
    } catch {
      return false;
    }
  },
  { message: "must be an absolute http(s) URL without credentials" },
);

/**
 * `/in/ui-plan.json`. Unknown top-level keys are tolerated (reported in `notes`) so that a newer
 * launcher can add metadata; everything executable is strict.
 */
export const UiPlanSchema = z.looseObject({
  base_urls: z.record(z.string().min(1).max(100), httpUrl),
  items: z.array(UiPlanItemSchema).max(500),
  artifacts_dir: z
    .string()
    .default("/out/artifacts")
    .refine((v) => !v.replace(/\\/g, "/").split("/").includes(".."), { message: "artifacts_dir must not contain '..'" }),
  /* extensions */
  profile: BrowserProfileSchema.default(BrowserProfileSchema.parse({})),
  actors: z.record(z.string().min(1).max(100), ActorCredentialsSchema).default({}),
  allow_origins: z.array(httpUrl).max(50).default([]),
  screenshot_on_failure: z.boolean().default(true),
  max_text_chars: z.int().min(64).max(20_000).default(2000),
  run_timeout_ms: z.int().min(1000).max(3_600_000).nullable().default(null),
});
export type UiPlan = z.infer<typeof UiPlanSchema>;

export const KNOWN_PLAN_KEYS = new Set([
  "base_urls",
  "items",
  "artifacts_dir",
  "profile",
  "actors",
  "allow_origins",
  "screenshot_on_failure",
  "max_text_chars",
  "run_timeout_ms",
]);

/** Keys of the domain `UiObservation` in schema order; checked against /schemas by a drift test. */
export const UI_OBSERVATION_KEYS = [
  "phase",
  "action_index",
  "step_index",
  "action",
  "ok",
  "error",
  "text",
  "visible",
  "url",
  "screenshot_ref",
  "browser",
  "value",
  "count",
  "selector",
] as const;

/** Mirror of `bugclone_domain.models.oracle.UiObservation` (strict: exactly these keys). */
export interface UiObservation {
  phase: Phase;
  action_index: number;
  step_index: number;
  action: string;
  ok: boolean;
  error: string | null;
  text: string | null;
  visible: boolean | null;
  url: string | null;
  screenshot_ref: string | null;
  browser: string | null;
  /** 0.9: value observed in a form control (passwords are reported as "[masked]"). */
  value: string | null;
  /** 0.9: number of elements that matched the step's target. */
  count: number | null;
  /** 0.9: the step's target selector as planned. */
  selector: Selector | null;
}

/** Extension: per-step details that do not fit the strict domain `UiObservation`. */
export interface StepDetail {
  phase: Phase;
  action_index: number;
  step_index: number;
  value: string | null;
  count: number | null;
  selector_strategy: SelectorStrategy | null;
  http_status: number | null;
  duration_ms: number;
  text_truncated: boolean;
  failure_screenshot: string | null;
}

export type SelectorStrategy = "role" | "testid" | "text" | "css";

export interface ScreenshotRef {
  name: string;
  sha256: string;
  path: string;
}

export interface PageEventRef {
  phase: Phase | null;
  action_index: number | null;
  step_index: number | null;
  browser: BrowserName;
}

export interface ConsoleErrorRecord extends PageEventRef {
  kind: "console" | "pageerror";
  message: string;
  location: string | null;
}

export interface FailedRequestRecord extends PageEventRef {
  method: string;
  url: string;
  resource_type: string;
  status: number | null;
  failure: string | null;
  blocked: boolean;
}

export interface DialogRecord extends PageEventRef {
  type: string;
  message: string;
  handled: "accepted" | "dismissed";
}

export interface SessionRecord {
  key: string;
  browser: BrowserName;
  browser_version: string | null;
  viewport: [number, number];
  actor: string | null;
  locale: string;
  timezone_id: string;
  color_scheme: string;
  reduced_motion: string;
  device: string | null;
  is_mobile: boolean;
  service_workers: "block";
}

/**
 * Extension: pixel diff of two screenshots taken by the same step of actions that differ only in
 * the browser (FP-07). Evidence only; never a verdict.
 */
export interface ScreenshotDiffRecord {
  phase: Phase;
  step_index: number;
  baseline: { browser: BrowserName; action_index: number; name: string };
  candidate: { browser: BrowserName; action_index: number; name: string };
  comparable: boolean;
  reason: string | null;
  width: number | null;
  height: number | null;
  total_pixels: number;
  differing_pixels: number;
  ratio: number;
  max_delta: number;
  threshold: number;
  bbox: [number, number, number, number] | null;
  /** Artifact name of the diff mask (differing pixels in red), `null` when not comparable. */
  mask: string | null;
  font_profile: string | null;
}

/**
 * `/out/ui-result.json`. `observations`, `infra` and `screenshots` are the binding contract; the
 * remaining keys are extensions. `infra` only uses field names of the domain `InfraStatus`.
 */
export interface UiResult {
  schema_version: "bugclone.ui-result.v1";
  observations: UiObservation[];
  infra: {
    browser_available: boolean;
    errors: string[];
    timed_out: boolean;
    runner_ok: boolean;
    blocked_egress_attempts: number;
  };
  screenshots: ScreenshotRef[];
  runner: { name: string; version: string; playwright_version: string };
  browsers: Partial<Record<BrowserName, string>>;
  sessions: SessionRecord[];
  details: StepDetail[];
  console_errors: ConsoleErrorRecord[];
  failed_requests: FailedRequestRecord[];
  dialogs: DialogRecord[];
  screenshot_diffs: ScreenshotDiffRecord[];
  notes: string[];
  started_at: string;
  finished_at: string;
  duration_ms: number;
}

export const RESULT_SCHEMA_VERSION = "bugclone.ui-result.v1" as const;
export const RUNNER_NAME = "@bugclone/browser-runner";
export const RUNNER_VERSION = "0.9.0";
export const PLAYWRIGHT_VERSION = "1.66.1";

/** Bounded collections so a misbehaving page cannot blow up the result file. */
export const LIMITS = {
  consoleErrors: 200,
  failedRequests: 300,
  dialogs: 50,
  messageChars: 500,
  errorChars: 300,
  notes: 100,
  screenshotDiffs: 32,
  /** Screenshot bytes kept in memory for cross-browser diffs. */
  diffBytes: 64 * 1024 * 1024,
} as const;

/** Per-channel tolerance of cross-browser screenshot diffs (anti-aliasing noise stays below it). */
export const SCREENSHOT_DIFF_THRESHOLD = 16;

/** Summarize zod issues without echoing input values (they may contain credentials). */
export function describeIssues(error: z.ZodError, max = 10): string {
  return error.issues
    .slice(0, max)
    .map((i) => `${i.path.length ? i.path.join(".") : "(root)"}: ${i.message}`)
    .join("; ");
}
