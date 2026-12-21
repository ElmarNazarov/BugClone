// SPDX-License-Identifier: Apache-2.0
/**
 * UiAction executor. Contract: every step of every item yields exactly one `UiObservation`, and
 * the result always describes infrastructure problems explicitly (`infra.errors`) instead of
 * crashing or pretending success. The executor never throws for page/browser problems; it only
 * records them.
 *
 * Failure semantics:
 *  - expectation steps (`expect_visible`, `expect_text`) that observe a different UI state record
 *    `ok=false` + `expectation_failed: ...` and the action continues - the observation is evidence;
 *  - every other step failure (selector not found, timeout, navigation error) stops the action:
 *    its remaining steps are recorded as `skipped: previous step failed`;
 *  - infrastructure failures (browser cannot launch, context cannot be created, run deadline,
 *    cancellation, unknown service) are also appended to `infra.errors`.
 */
import type { Browser, BrowserContext, Locator, Page, Request, Route, WebSocketRoute } from "playwright-core";

import {
  BROWSER_NAMES,
  KNOWN_PLAN_KEYS,
  LIMITS,
  PLAYWRIGHT_VERSION,
  RESULT_SCHEMA_VERSION,
  RUNNER_NAME,
  RUNNER_VERSION,
  SCREENSHOT_DIFF_THRESHOLD,
  type BrowserName,
  type Phase,
  type SelectorStrategy,
  type SessionRecord,
  type StepDetail,
  type UiAction,
  type UiObservation,
  type UiPlan,
  type UiPlanItem,
  type UiResult,
  type UiStep,
} from "./contract.js";
import { POLICY_DIR_ENV, hstsHint, singleLabelHosts, writeChromiumHstsPolicy } from "./hsts.js";
import { checkEngineVersion, fontProfile } from "./engines.js";
import { storeArtifact } from "./io.js";
import { diffPngs, encodePng } from "./png.js";
import {
  BROWSER_REMEDIATION,
  LAUNCH_REMEDIATION,
  summarizeLaunchError,
  type BrowserLauncher,
  type LaunchedBrowser,
} from "./launcher.js";
import { buildContextOptions, sessionKey, type DeviceDescriptor } from "./profile.js";
import { redactText, redactUrl, sanitizeErrorMessage, truncate } from "./redact.js";
import { describeSelector, primaryCandidate, resolveSelector } from "./selectors.js";

export type ErrorCode =
  | "invalid_step"
  | "unknown_service"
  | "selector_not_found"
  | "selector_ambiguous"
  | "expectation_failed"
  | "timeout"
  | "navigation_failed"
  | "egress_blocked"
  | "target_closed"
  | "action_failed"
  | "browser_unavailable"
  | "context_failed"
  | "deadline_exceeded"
  | "cancelled"
  | "skipped"
  | "screenshot_failed";

export class StepError extends Error {
  constructor(
    readonly code: ErrorCode,
    message: string,
  ) {
    super(message);
    this.name = "StepError";
  }
}

class HardTimeoutError extends Error {
  constructor(ms: number) {
    super(`step exceeded its ${ms}ms budget`);
    this.name = "TimeoutError";
  }
}

export interface ExecuteOptions {
  launcher: BrowserLauncher;
  /** Overall wall-clock budget in ms (CLI `--timeout-ms`); combined with `plan.run_timeout_ms`. */
  deadlineMs?: number | null;
  signal?: AbortSignal;
  now?: () => number;
  /** Result object updated in place (lets a signal handler flush a partial result). */
  result?: UiResult;
  browserLaunchTimeoutMs?: number;
}

export function newResult(now: number = Date.now()): UiResult {
  return {
    schema_version: RESULT_SCHEMA_VERSION,
    observations: [],
    infra: { browser_available: true, errors: [], timed_out: false, runner_ok: true, blocked_egress_attempts: 0 },
    screenshots: [],
    runner: { name: RUNNER_NAME, version: RUNNER_VERSION, playwright_version: PLAYWRIGHT_VERSION },
    browsers: {},
    sessions: [],
    details: [],
    console_errors: [],
    failed_requests: [],
    dialogs: [],
    screenshot_diffs: [],
    notes: [],
    started_at: new Date(now).toISOString(),
    finished_at: new Date(now).toISOString(),
    duration_ms: 0,
  };
}

export function addInfraError(result: UiResult, message: string): void {
  const msg = truncate(message, 500).text;
  if (!result.infra.errors.includes(msg)) {
    result.infra.errors.push(msg);
  }
  result.infra.runner_ok = false;
}

export function addNote(result: UiResult, note: string): void {
  if (result.notes.length < LIMITS.notes && !result.notes.includes(note)) {
    result.notes.push(note);
  }
}

interface Cursor {
  phase: Phase | null;
  action_index: number | null;
  step_index: number | null;
}

interface Session {
  key: string;
  browser: BrowserName;
  context: BrowserContext;
  page: Page;
  record: SessionRecord;
  cursor: Cursor;
  blockedRequests: WeakSet<Request>;
  blockedCount: number;
  crashed: boolean;
}

type BrowserSlot = { ok: true; launched: LaunchedBrowser } | { ok: false; error: string };

function normalizeOrigin(raw: string): string | null {
  try {
    const u = new URL(raw);
    if (u.protocol === "ws:") u.protocol = "http:";
    if (u.protocol === "wss:") u.protocol = "https:";
    if (u.protocol !== "http:" && u.protocol !== "https:") return null;
    return u.origin;
  } catch {
    return null;
  }
}

export function allowedOrigins(plan: UiPlan): Set<string> {
  const out = new Set<string>();
  for (const url of [...Object.values(plan.base_urls), ...plan.allow_origins]) {
    const origin = normalizeOrigin(url);
    if (origin) out.add(origin);
  }
  return out;
}

export function isAllowedUrl(url: string, origins: Set<string>): boolean {
  if (url.startsWith("data:") || url.startsWith("blob:") || url === "about:blank" || url.startsWith("about:")) {
    return true;
  }
  const origin = normalizeOrigin(url);
  return origin !== null && origins.has(origin);
}

/** Join a service base URL (which may carry a path prefix) with a service-relative UI path. */
export function joinServiceUrl(base: string, relative: string): string {
  const b = new URL(base);
  const prefix = b.pathname.replace(/\/+$/, "");
  const joined = new URL(`${b.origin}${prefix}${relative}`);
  if (joined.origin !== b.origin) {
    throw new StepError("invalid_step", "url escapes the service origin");
  }
  return joined.toString();
}

export function normalizeWhitespace(text: string): string {
  return text.replace(/\s+/g, " ").trim();
}

function parseChecked(value: string | null): boolean {
  if (value === null) return true;
  const v = value.trim().toLowerCase();
  if (["true", "on", "checked", "1", "yes"].includes(v)) return true;
  if (["false", "off", "unchecked", "0", "no"].includes(v)) return false;
  throw new StepError("invalid_step", "check value must be true/false");
}

function withHardTimeout<T>(promise: Promise<T>, ms: number): Promise<T> {
  let timer: NodeJS.Timeout | undefined;
  const guard = new Promise<never>((_resolve, reject) => {
    timer = setTimeout(() => reject(new HardTimeoutError(ms)), ms);
  });
  promise.catch(() => undefined);
  return Promise.race([promise, guard]).finally(() => clearTimeout(timer));
}

export function classifyError(err: unknown): { code: ErrorCode; message: string } {
  if (err instanceof StepError) {
    return { code: err.code, message: sanitizeErrorMessage(err) };
  }
  const message = sanitizeErrorMessage(err);
  const name = err instanceof Error ? err.name : "";
  if (name === "TimeoutError" || /Timeout \d+ms exceeded/i.test(message)) {
    return { code: "timeout", message };
  }
  if (/has been closed|Target closed|browser has disconnected|Target crashed|page crashed/i.test(message)) {
    return { code: "target_closed", message };
  }
  if (/ERR_BLOCKED_BY_CLIENT|NS_ERROR_ABORT|blocked by egress/i.test(message)) {
    return { code: "egress_blocked", message };
  }
  if (/net::ERR_|NS_ERROR_|NS_BINDING|Could not connect|Connection refused|SSL|name not resolved/i.test(message)) {
    return { code: "navigation_failed", message };
  }
  return { code: "action_failed", message };
}

function formatError(code: ErrorCode, message: string): string {
  return truncate(`${code}: ${message}`, LIMITS.errorChars * 2).text;
}

interface StepOutcome {
  ok: boolean;
  error: string | null;
  text: string | null;
  visible: boolean | null;
  screenshotRef: string | null;
  value: string | null;
  count: number | null;
  strategy: SelectorStrategy | null;
  httpStatus: number | null;
  textTruncated: boolean;
  /** Hard failure: remaining steps of the action are skipped. */
  abortAction: boolean;
  locator: Locator | null;
}

function emptyOutcome(): StepOutcome {
  return {
    ok: true,
    error: null,
    text: null,
    visible: null,
    screenshotRef: null,
    value: null,
    count: null,
    strategy: null,
    httpStatus: null,
    textTruncated: false,
    abortAction: false,
    locator: null,
  };
}

interface KeptShot {
  item: UiPlanItem;
  stepIndex: number;
  name: string;
  data: Uint8Array;
}

/** Steps of actions that differ only in `browser` share a signature, so their screenshots compare. */
export function comparisonKey(item: UiPlanItem, stepIndex: number): string {
  return JSON.stringify([item.phase, stepIndex, { ...item.action, browser: null }]);
}

export class PlanExecutor {
  private readonly now: () => number;
  private readonly result: UiResult;
  private readonly origins: Set<string>;
  private readonly browsers = new Map<BrowserName, BrowserSlot>();
  private readonly sessions = new Map<string, Session>();
  private readonly screenshotNames = new Set<string>();
  /** Screenshots kept for cross-browser diffs, grouped by browser-independent step signature. */
  private readonly comparable = new Map<string, KeptShot[]>();
  private keptBytes = 0;
  private devices: Record<string, DeviceDescriptor> | null = null;
  private readonly runDeadline: number;
  private deadlineReported = false;
  private cancelReported = false;

  constructor(
    private readonly plan: UiPlan,
    private readonly opts: ExecuteOptions,
  ) {
    this.now = opts.now ?? Date.now;
    this.result = opts.result ?? newResult(this.now());
    this.origins = allowedOrigins(plan);
    const budgets = [opts.deadlineMs ?? null, plan.run_timeout_ms].filter((v): v is number => typeof v === "number");
    this.runDeadline = budgets.length ? this.now() + Math.min(...budgets) : Number.POSITIVE_INFINITY;
  }

  async run(): Promise<UiResult> {
    const start = this.now();
    // On cancellation close the browsers so that an in-flight step fails fast instead of running
    // until its own timeout; the remaining steps are then recorded as cancelled.
    const onAbort = (): void => {
      void this.closeAll();
    };
    this.opts.signal?.addEventListener("abort", onAbort, { once: true });
    this.result.started_at = new Date(start).toISOString();
    const unknownKeys = Object.keys(this.plan).filter((k) => !KNOWN_PLAN_KEYS.has(k));
    if (unknownKeys.length) {
      addNote(this.result, `ignored unknown plan keys: ${unknownKeys.slice(0, 10).join(", ")}`);
    }
    try {
      for (const item of this.plan.items) {
        await this.runItem(item);
      }
    } catch (err) {
      // Defensive: the executor records problems per step; anything reaching here is a runner bug.
      addInfraError(this.result, `runner_internal_error: ${sanitizeErrorMessage(err)}`);
    } finally {
      this.opts.signal?.removeEventListener("abort", onAbort);
      await this.closeAll();
      await this.diffScreenshots();
      const end = this.now();
      this.result.finished_at = new Date(end).toISOString();
      this.result.duration_ms = Math.max(0, end - start);
    }
    return this.result;
  }

  // ------------------------------------------------------------------------------------ items
  private async runItem(item: UiPlanItem): Promise<void> {
    const { action } = item;
    const blocker = await this.preflightItem(item);
    if (blocker) {
      action.steps.forEach((step, i) => this.pushSkipped(item, i, step, blocker));
      return;
    }
    const session = await this.getSession(action);
    if (typeof session === "string") {
      action.steps.forEach((step, i) => this.pushSkipped(item, i, step, session));
      return;
    }
    let abortReason: string | null = null;
    for (let i = 0; i < action.steps.length; i++) {
      const step = action.steps[i] as UiStep;
      const stop = this.stopReason();
      if (stop) {
        this.pushSkipped(item, i, step, stop);
        continue;
      }
      if (abortReason) {
        this.pushSkipped(item, i, step, abortReason);
        continue;
      }
      const aborted = await this.runStep(session, item, i, step);
      if (aborted) {
        abortReason = formatError("skipped", "previous step failed");
      }
    }
  }

  private async preflightItem(item: UiPlanItem): Promise<string | null> {
    const stop = this.stopReason();
    if (stop) return stop;
    const needsService = item.action.steps.some((s) => s.action === "goto");
    if (needsService && !(item.action.service in this.plan.base_urls)) {
      const msg = `service ${JSON.stringify(item.action.service.slice(0, 60))} has no base URL in the plan`;
      addInfraError(this.result, `unknown_service: ${msg}`);
      return formatError("unknown_service", msg);
    }
    return null;
  }

  private stopReason(): string | null {
    if (this.opts.signal?.aborted) {
      if (!this.cancelReported) {
        this.cancelReported = true;
        addInfraError(this.result, "cancelled: runner received a termination signal");
      }
      return formatError("cancelled", "runner received a termination signal");
    }
    if (this.now() >= this.runDeadline) {
      if (!this.deadlineReported) {
        this.deadlineReported = true;
        this.result.infra.timed_out = true;
        addInfraError(this.result, "timeout: run deadline exceeded before all steps executed");
      }
      return formatError("deadline_exceeded", "run deadline exceeded");
    }
    return null;
  }

  // ------------------------------------------------------------------------------------ sessions
  private async prepareEngine(name: BrowserName): Promise<void> {
    if (name !== "chromium") return;
    const hosts = singleLabelHosts([...Object.values(this.plan.base_urls), ...this.plan.allow_origins]);
    if (hosts.length === 0) return;
    try {
      const res = await writeChromiumHstsPolicy(hosts);
      if (res.written) {
        addNote(this.result, `chromium: HSTS preload bypass policy applied for sandbox hosts ${hosts.join(", ")}`);
      } else {
        addNote(
          this.result,
          `chromium: no managed-policy directory (${POLICY_DIR_ENV}); single-label hosts on the HSTS preload list will be forced to HTTPS`,
        );
      }
    } catch (err) {
      addNote(this.result, `chromium: could not write the HSTS bypass policy: ${sanitizeErrorMessage(err)}`);
    }
  }

  private async getBrowser(name: BrowserName): Promise<BrowserSlot> {
    const existing = this.browsers.get(name);
    if (existing) return existing;
    let slot: BrowserSlot;
    await this.prepareEngine(name);
    try {
      const launched = await withHardTimeout(
        this.opts.launcher.launch(name, this.opts.browserLaunchTimeoutMs ?? 60_000),
        (this.opts.browserLaunchTimeoutMs ?? 60_000) + 5_000,
      );
      slot = { ok: true, launched };
      this.result.browsers[name] = launched.version;
      const pin = checkEngineVersion(name, launched.version);
      if (pin.note) addNote(this.result, pin.note);
    } catch (err) {
      const missing = /Executable doesn't exist|executable.*not (found|installed)/i.test(err instanceof Error ? err.message : "");
      const msg = `${name}: ${summarizeLaunchError(err)}; remediation: ${missing ? BROWSER_REMEDIATION : LAUNCH_REMEDIATION}`;
      slot = { ok: false, error: msg };
      this.result.infra.browser_available = false;
      addInfraError(this.result, `browser_unavailable: ${msg}`);
    }
    this.browsers.set(name, slot);
    return slot;
  }

  private async getSession(action: UiAction): Promise<Session | string> {
    const key = sessionKey(action);
    const existing = this.sessions.get(key);
    if (existing && !existing.crashed) return existing;
    const slot = await this.getBrowser(action.browser);
    if (!slot.ok) {
      return formatError("browser_unavailable", `${action.browser} could not be launched`);
    }
    try {
      this.devices ??= await this.opts.launcher.devices();
    } catch {
      this.devices = {};
    }
    const actorCreds = action.actor ? (this.plan.actors[action.actor] ?? null) : null;
    if (action.actor && !actorCreds) {
      addNote(
        this.result,
        `actor ${JSON.stringify(action.actor.slice(0, 60))} has no injected credentials; the action ran without them`,
      );
    }
    const ctxPlan = buildContextOptions(action, this.plan.profile, actorCreds, this.devices, slot.launched.version);
    ctxPlan.notes.forEach((n) => addNote(this.result, n));
    let context: BrowserContext;
    let page: Page;
    try {
      context = await withHardTimeout(slot.launched.browser.newContext(ctxPlan.options), 30_000);
    } catch (err) {
      const msg = `${action.browser}: ${sanitizeErrorMessage(err)}`;
      addInfraError(this.result, `context_failed: ${msg}`);
      return formatError("context_failed", msg);
    }
    const session: Session = {
      key,
      browser: action.browser,
      context,
      page: undefined as unknown as Page,
      record: { ...ctxPlan.session },
      cursor: { phase: null, action_index: null, step_index: null },
      blockedRequests: new WeakSet<Request>(),
      blockedCount: 0,
      crashed: false,
    };
    try {
      await this.installGuards(session);
      if (this.plan.profile.fixed_time) {
        await context.clock.setFixedTime(new Date(this.plan.profile.fixed_time));
      }
      page = await withHardTimeout(context.newPage(), 30_000);
    } catch (err) {
      const msg = `${action.browser}: ${sanitizeErrorMessage(err)}`;
      addInfraError(this.result, `context_failed: ${msg}`);
      await context.close().catch(() => undefined);
      return formatError("context_failed", msg);
    }
    session.page = page;
    page.on("crash", () => {
      session.crashed = true;
      addInfraError(this.result, `target_closed: ${action.browser} page crashed`);
    });
    if (existing) {
      // Replace a crashed session; keep the old record for traceability.
      await existing.context.close().catch(() => undefined);
    }
    this.sessions.set(key, session);
    this.result.sessions.push(session.record);
    return session;
  }

  private async installGuards(session: Session): Promise<void> {
    const { context } = session;
    const ref = () => ({ ...session.cursor, browser: session.browser });
    // Default-deny egress (TH-04): only the plan's service origins (and explicit allow_origins).
    await context.route("**/*", async (route: Route) => {
      const request = route.request();
      if (isAllowedUrl(request.url(), this.origins)) {
        await route.continue().catch(() => undefined);
        return;
      }
      session.blockedRequests.add(request);
      session.blockedCount += 1;
      this.result.infra.blocked_egress_attempts += 1;
      await route.abort("blockedbyclient").catch(() => undefined);
    });
    await context.routeWebSocket(
      (url: URL) => !isAllowedUrl(url.href, this.origins),
      (ws: WebSocketRoute) => {
        session.blockedCount += 1;
        this.result.infra.blocked_egress_attempts += 1;
        this.pushFailedRequest({
          ...ref(),
          method: "GET",
          url: redactUrl(ws.url()),
          resource_type: "websocket",
          status: null,
          failure: "blocked by sandbox egress policy",
          blocked: true,
        });
        void ws.close({ code: 1008, reason: "blocked by sandbox egress policy" }).catch(() => undefined);
      },
    );
    context.on("console", (msg) => {
      if (msg.type() !== "error") return;
      if (this.result.console_errors.length >= LIMITS.consoleErrors) return;
      const loc = msg.location();
      this.result.console_errors.push({
        ...ref(),
        kind: "console",
        message: truncate(redactText(msg.text()), LIMITS.messageChars).text,
        location: loc?.url ? redactUrl(loc.url) : null,
      });
    });
    context.on("weberror", (webError) => {
      if (this.result.console_errors.length >= LIMITS.consoleErrors) return;
      const err = webError.error();
      this.result.console_errors.push({
        ...ref(),
        kind: "pageerror",
        message: truncate(redactText(`${err.name}: ${err.message}`), LIMITS.messageChars).text,
        location: null,
      });
    });
    context.on("requestfailed", (request) => {
      this.pushFailedRequest({
        ...ref(),
        method: request.method(),
        url: redactUrl(request.url()),
        resource_type: request.resourceType(),
        status: null,
        failure: request.failure()?.errorText ?? "failed",
        blocked: session.blockedRequests.has(request),
      });
    });
    context.on("response", (response) => {
      const status = response.status();
      if (status < 400) return;
      const request = response.request();
      this.pushFailedRequest({
        ...ref(),
        method: request.method(),
        url: redactUrl(response.url()),
        resource_type: request.resourceType(),
        status,
        failure: null,
        blocked: false,
      });
    });
    context.on("dialog", (dialog) => {
      const accept = this.plan.profile.dialog_policy === "accept";
      if (this.result.dialogs.length < LIMITS.dialogs) {
        this.result.dialogs.push({
          ...ref(),
          type: dialog.type(),
          message: truncate(redactText(dialog.message()), LIMITS.messageChars).text,
          handled: accept ? "accepted" : "dismissed",
        });
      }
      void (accept ? dialog.accept() : dialog.dismiss()).catch(() => undefined);
    });
  }

  private pushFailedRequest(rec: UiResult["failed_requests"][number]): void {
    if (this.result.failed_requests.length < LIMITS.failedRequests) {
      this.result.failed_requests.push(rec);
    }
  }

  // ------------------------------------------------------------------------------------ steps
  private pushObservation(item: UiPlanItem, stepIndex: number, step: UiStep, out: StepOutcome, durationMs: number, failureShot: string | null): void {
    const obs: UiObservation = {
      phase: item.phase,
      action_index: item.action_index,
      step_index: stepIndex,
      action: step.action,
      ok: out.ok,
      error: out.error,
      text: out.text,
      visible: out.visible,
      url: null,
      screenshot_ref: out.screenshotRef ?? failureShot,
      browser: item.action.browser,
      value: out.value,
      count: out.count,
      selector: step.target ?? null,
    };
    const detail: StepDetail = {
      phase: item.phase,
      action_index: item.action_index,
      step_index: stepIndex,
      value: out.value,
      count: out.count,
      selector_strategy: out.strategy,
      http_status: out.httpStatus,
      duration_ms: durationMs,
      text_truncated: out.textTruncated,
      failure_screenshot: failureShot,
    };
    this.result.observations.push(obs);
    this.result.details.push(detail);
  }

  private pushSkipped(item: UiPlanItem, stepIndex: number, step: UiStep, reason: string): void {
    const out = emptyOutcome();
    out.ok = false;
    out.error = reason;
    this.pushObservation(item, stepIndex, step, out, 0, null);
  }

  /** Returns true when the remaining steps of the action must be skipped. */
  private async runStep(session: Session, item: UiPlanItem, stepIndex: number, step: UiStep): Promise<boolean> {
    session.cursor = { phase: item.phase, action_index: item.action_index, step_index: stepIndex };
    const started = this.now();
    const stepDeadline = Math.min(started + step.timeout_ms, this.runDeadline);
    const remaining = (): number => Math.max(1, stepDeadline - this.now());
    const out = emptyOutcome();
    const blockedBefore = session.blockedCount;
    try {
      await withHardTimeout(
        this.performStep(session, item, stepIndex, step, stepDeadline, remaining, out),
        step.timeout_ms + 2_000,
      );
    } catch (err) {
      let { code, message } = classifyError(err);
      if (step.action === "goto" && session.blockedCount > blockedBefore && code !== "timeout") {
        code = "egress_blocked";
        message = "navigation left the approved sandbox origins";
      }
      if (step.action === "goto" && code === "navigation_failed" && step.url) {
        const base = this.plan.base_urls[item.action.service];
        const hint = base ? hstsHint(joinServiceUrl(base, step.url), message) : null;
        if (hint) message = `${message} (${hint})`;
      }
      if (code === "timeout" && this.now() >= this.runDeadline) {
        code = "deadline_exceeded";
      }
      if (this.opts.signal?.aborted) {
        code = "cancelled";
        message = "runner received a termination signal";
      }
      out.ok = false;
      out.error = formatError(code, message);
      out.abortAction = true;
    }
    const page = session.page;
    let url: string | null = null;
    if (!session.crashed) {
      try {
        url = redactUrl(page.url());
      } catch {
        url = null;
      }
      if (out.locator && out.visible === null) {
        out.visible = await withHardTimeout(out.locator.isVisible(), 2_000).catch(() => null);
      }
    }
    let failureShot: string | null = null;
    if (!out.ok && this.plan.screenshot_on_failure && !session.crashed && !out.screenshotRef) {
      failureShot = await this.captureFailureScreenshot(session, item, stepIndex);
    }
    const duration = Math.max(0, this.now() - started);
    this.pushObservation(item, stepIndex, step, out, duration, failureShot);
    const last = this.result.observations[this.result.observations.length - 1];
    if (last) last.url = url;
    return out.abortAction;
  }

  private async resolveOrThrow(page: Page, step: UiStep, deadline: number, out: StepOutcome): Promise<Locator> {
    if (!step.target) {
      throw new StepError("invalid_step", `${step.action} requires a target selector`);
    }
    const res = await resolveSelector(page, step.target, { deadline, now: this.now });
    if (res.kind === "found") {
      out.strategy = res.strategy;
      out.count = res.count;
      out.locator = res.locator;
      return res.locator;
    }
    out.count = res.count;
    if (res.kind === "ambiguous") {
      out.strategy = res.strategy;
      throw new StepError(
        "selector_ambiguous",
        `${res.count} elements match ${res.strategy} for ${describeSelector(step.target)}; set nth or a more specific selector`,
      );
    }
    throw new StepError("selector_not_found", `no element matches ${describeSelector(step.target)}`);
  }

  private async performStep(
    session: Session,
    item: UiPlanItem,
    stepIndex: number,
    step: UiStep,
    deadline: number,
    remaining: () => number,
    out: StepOutcome,
  ): Promise<StepOutcome> {
    const page = session.page;
    if (session.crashed) {
      throw new StepError("target_closed", "page crashed earlier in this session");
    }
    switch (step.action) {
      case "goto": {
        if (!step.url) throw new StepError("invalid_step", "goto requires url");
        const base = this.plan.base_urls[item.action.service];
        if (!base) throw new StepError("unknown_service", "service has no base URL");
        const target = joinServiceUrl(base, step.url);
        const response = await page.goto(target, { timeout: remaining(), waitUntil: "load" });
        out.httpStatus = response ? response.status() : null;
        return out;
      }
      case "click": {
        const loc = await this.resolveOrThrow(page, step, deadline, out);
        const mode = step.value?.trim().toLowerCase() ?? null;
        if (mode === null || mode === "" || mode === "single") {
          await loc.click({ timeout: remaining() });
        } else if (mode === "double") {
          await loc.dblclick({ timeout: remaining() });
        } else if (mode === "right") {
          await loc.click({ timeout: remaining(), button: "right" });
        } else {
          throw new StepError("invalid_step", "click value must be empty, 'double' or 'right'");
        }
        return out;
      }
      case "fill": {
        if (step.value === null) throw new StepError("invalid_step", "fill requires value");
        const loc = await this.resolveOrThrow(page, step, deadline, out);
        await loc.fill(step.value, { timeout: remaining() });
        out.value = await this.readValue(loc, remaining());
        return out;
      }
      case "select": {
        if (step.value === null) throw new StepError("invalid_step", "select requires value");
        const loc = await this.resolveOrThrow(page, step, deadline, out);
        const selected = await loc.selectOption(step.value, { timeout: remaining() });
        out.value = truncate(selected.join(","), this.plan.max_text_chars).text;
        return out;
      }
      case "press": {
        if (!step.value) throw new StepError("invalid_step", "press requires a key in value");
        if (step.target) {
          const loc = await this.resolveOrThrow(page, step, deadline, out);
          await loc.press(step.value, { timeout: remaining() });
        } else {
          await page.keyboard.press(step.value);
        }
        return out;
      }
      case "check": {
        const desired = parseChecked(step.value);
        const loc = await this.resolveOrThrow(page, step, deadline, out);
        await loc.setChecked(desired, { timeout: remaining() });
        out.value = String(await loc.isChecked({ timeout: remaining() }));
        return out;
      }
      case "expect_visible":
        return this.expectVisible(page, step, deadline, remaining, out);
      case "expect_text":
        return this.expectText(page, step, deadline, out);
      case "screenshot": {
        let data: Buffer;
        if (step.target) {
          const loc = await this.resolveOrThrow(page, step, deadline, out);
          data = await loc.screenshot({ timeout: remaining(), animations: "disabled", caret: "hide", scale: "css" });
        } else {
          const fullPage = step.value?.trim().toLowerCase() === "full_page";
          data = await page.screenshot({ timeout: remaining(), fullPage, animations: "disabled", caret: "hide", scale: "css" });
        }
        out.screenshotRef = await this.saveScreenshot(item, stepIndex, data, false);
        this.keepForDiff(item, stepIndex, out.screenshotRef, data);
        return out;
      }
      case "wait_for":
        return this.waitFor(page, step, deadline, remaining, out);
    }
  }

  private async readValue(loc: Locator, timeout: number): Promise<string | null> {
    const type = (await loc.getAttribute("type", { timeout }).catch(() => null))?.toLowerCase() ?? "";
    if (type === "password") return "[masked]";
    const value = await loc.inputValue({ timeout }).catch(() => null);
    return value === null ? null : truncate(value, this.plan.max_text_chars).text;
  }

  private async readText(loc: Locator, timeout: number): Promise<string> {
    const tag = await loc.evaluate((el: { tagName: string }) => el.tagName.toLowerCase(), undefined, { timeout });
    if (tag === "input" || tag === "textarea" || tag === "select") {
      const type = ((await loc.getAttribute("type", { timeout })) ?? "").toLowerCase();
      if (type === "password") return "[masked]";
      return loc.inputValue({ timeout });
    }
    return loc.innerText({ timeout });
  }

  private async expectVisible(
    page: Page,
    step: UiStep,
    deadline: number,
    remaining: () => number,
    out: StepOutcome,
  ): Promise<StepOutcome> {
    if (!step.target) throw new StepError("invalid_step", "expect_visible requires a target selector");
    const res = await resolveSelector(page, step.target, { deadline, now: this.now });
    if (res.kind === "ambiguous") {
      out.count = res.count;
      out.strategy = res.strategy;
      throw new StepError("selector_ambiguous", `${res.count} elements match ${res.strategy} for ${describeSelector(step.target)}`);
    }
    if (res.kind === "not_found") {
      out.ok = false;
      out.visible = false;
      out.count = 0;
      out.error = formatError("expectation_failed", `no element matches ${describeSelector(step.target)}`);
      return out;
    }
    out.strategy = res.strategy;
    out.count = res.count;
    out.locator = res.locator;
    try {
      await res.locator.waitFor({ state: "visible", timeout: remaining() });
      out.visible = true;
    } catch (err) {
      const { code } = classifyError(err);
      if (code !== "timeout") throw err;
      out.visible = false;
      out.ok = false;
      out.error = formatError("expectation_failed", `element not visible within ${step.timeout_ms}ms`);
      return out;
    }
    // Oracle `ui_text` checks are mapped to the steps that target the same selector, so a visible
    // element also reports its normalized, bounded text (best effort: the visibility is the result).
    try {
      const raw = await this.readText(res.locator, Math.max(1, Math.min(remaining(), 2_000)));
      const t = truncate(normalizeWhitespace(raw), this.plan.max_text_chars);
      out.text = t.text;
      out.textTruncated = t.truncated;
    } catch (err) {
      const { code } = classifyError(err);
      if (code !== "timeout") throw err;
    }
    return out;
  }

  private async expectText(page: Page, step: UiStep, deadline: number, out: StepOutcome): Promise<StepOutcome> {
    const loc = await this.resolveOrThrow(page, step, deadline, out);
    const expected = step.value === null ? null : normalizeWhitespace(step.value);
    let last = "";
    for (;;) {
      const remainingMs = Math.max(1, deadline - this.now());
      try {
        last = normalizeWhitespace(await this.readText(loc, Math.min(remainingMs, 2_000)));
      } catch (err) {
        const { code } = classifyError(err);
        if (code !== "timeout") throw err;
      }
      if (expected === null || last.includes(expected)) break;
      if (this.now() + 100 >= deadline) break;
      await new Promise((r) => setTimeout(r, 100));
    }
    const t = truncate(last, this.plan.max_text_chars);
    out.text = t.text;
    out.textTruncated = t.truncated;
    out.visible = await loc.isVisible().catch(() => null);
    if (expected !== null && !last.includes(expected)) {
      out.ok = false;
      out.error = formatError("expectation_failed", `text did not contain the expected value within ${step.timeout_ms}ms`);
    }
    return out;
  }

  private async waitFor(
    page: Page,
    step: UiStep,
    deadline: number,
    remaining: () => number,
    out: StepOutcome,
  ): Promise<StepOutcome> {
    if (step.target) {
      const state = (step.value?.trim().toLowerCase() || "visible") as "visible" | "hidden" | "attached" | "detached";
      if (!["visible", "hidden", "attached", "detached"].includes(state)) {
        throw new StepError("invalid_step", "wait_for value must be visible, hidden, attached or detached");
      }
      if (state === "visible" || state === "attached") {
        const loc = await this.resolveOrThrow(page, step, deadline, out);
        await loc.waitFor({ state, timeout: remaining() });
        if (state === "visible") out.visible = true;
      } else {
        const cand = primaryCandidate(page, step.target);
        out.strategy = cand.strategy;
        await cand.locator.waitFor({ state, timeout: remaining() });
        out.count = await cand.locator.count();
        out.visible = false;
      }
      return out;
    }
    if (step.url) {
      const wanted = step.url;
      await page.waitForURL(
        (u: URL) => {
          const full = `${u.pathname}${u.search}`;
          return full === wanted || u.pathname === wanted;
        },
        { timeout: remaining(), waitUntil: "load" },
      );
      return out;
    }
    const state = step.value?.trim().toLowerCase() ?? "";
    if (state === "load" || state === "domcontentloaded" || state === "networkidle") {
      await page.waitForLoadState(state, { timeout: remaining() });
      return out;
    }
    throw new StepError("invalid_step", "wait_for needs a target, a url, or value load|domcontentloaded|networkidle");
  }

  // ------------------------------------------------------------------------------------ artifacts
  private screenshotName(item: UiPlanItem, stepIndex: number, failure: boolean): string {
    return this.uniqueName(`ui-${item.phase}-a${item.action_index}-s${stepIndex}-${item.action.browser}${failure ? "-failure" : ""}`);
  }

  private uniqueName(base: string): string {
    let name = `${base}.png`;
    let n = 2;
    while (this.screenshotNames.has(name)) {
      name = `${base}-${n++}.png`;
    }
    this.screenshotNames.add(name);
    return name;
  }

  private async saveScreenshot(item: UiPlanItem, stepIndex: number, data: Uint8Array, failure: boolean): Promise<string> {
    const name = this.screenshotName(item, stepIndex, failure);
    try {
      const stored = await storeArtifact(this.plan.artifacts_dir, name, data);
      this.result.screenshots.push({ name: stored.name, sha256: stored.sha256, path: stored.path });
      return stored.name;
    } catch (err) {
      addInfraError(this.result, `screenshot_failed: could not write artifact: ${sanitizeErrorMessage(err)}`);
      throw new StepError("screenshot_failed", "artifact directory is not writable");
    }
  }

  private async captureFailureScreenshot(session: Session, item: UiPlanItem, stepIndex: number): Promise<string | null> {
    try {
      const data = await withHardTimeout(
        session.page.screenshot({ timeout: 5_000, animations: "disabled", caret: "hide", scale: "css" }),
        7_000,
      );
      return await this.saveScreenshot(item, stepIndex, data, true);
    } catch {
      return null;
    }
  }

  // ------------------------------------------------------------------------------------ diffs
  private keepForDiff(item: UiPlanItem, stepIndex: number, name: string, data: Uint8Array): void {
    const browsers = new Set(this.plan.items.map((i) => i.action.browser));
    if (browsers.size < 2) return;
    if (this.keptBytes + data.byteLength > LIMITS.diffBytes) {
      addNote(this.result, `screenshot diffs: ${name} not compared (in-memory budget of ${LIMITS.diffBytes} bytes reached)`);
      return;
    }
    const key = comparisonKey(item, stepIndex);
    const group = this.comparable.get(key) ?? [];
    if (group.some((shot) => shot.item.action.browser === item.action.browser)) return;
    group.push({ item, stepIndex, name, data });
    this.comparable.set(key, group);
    this.keptBytes += data.byteLength;
  }

  /**
   * Compare the screenshots of every step that ran in several browsers with the same action: the
   * first engine (chromium, firefox, webkit order) is the baseline. Same viewport, locale, timezone
   * and font profile, so the remaining differences are the engines' own rendering.
   */
  private async diffScreenshots(): Promise<void> {
    const fonts = fontProfile();
    const order = (shot: KeptShot): number => BROWSER_NAMES.indexOf(shot.item.action.browser);
    for (const group of this.comparable.values()) {
      const [baseline, ...others] = [...group].sort((a, b) => order(a) - order(b));
      if (!baseline) continue;
      for (const other of others) {
        if (this.result.screenshot_diffs.length >= LIMITS.screenshotDiffs) {
          addNote(this.result, `screenshot diffs: limited to ${LIMITS.screenshotDiffs} comparisons`);
          return;
        }
        const { diff, mask } = diffPngs(baseline.data, other.data, SCREENSHOT_DIFF_THRESHOLD);
        let maskName: string | null = null;
        if (mask && diff.differing_pixels > 0) {
          const name = this.uniqueName(
            `ui-diff-${baseline.item.phase}-s${baseline.stepIndex}-a${baseline.item.action_index}-${baseline.item.action.browser}` +
              `-vs-a${other.item.action_index}-${other.item.action.browser}`,
          );
          try {
            const stored = await storeArtifact(this.plan.artifacts_dir, name, encodePng(mask));
            this.result.screenshots.push({ name: stored.name, sha256: stored.sha256, path: stored.path });
            maskName = stored.name;
          } catch (err) {
            addNote(this.result, `screenshot diffs: mask ${name} not written: ${sanitizeErrorMessage(err)}`);
          }
        }
        this.result.screenshot_diffs.push({
          phase: baseline.item.phase,
          step_index: baseline.stepIndex,
          baseline: { browser: baseline.item.action.browser, action_index: baseline.item.action_index, name: baseline.name },
          candidate: { browser: other.item.action.browser, action_index: other.item.action_index, name: other.name },
          ...diff,
          mask: maskName,
          font_profile: fonts,
        });
      }
    }
    this.comparable.clear();
    this.keptBytes = 0;
  }

  // ------------------------------------------------------------------------------------ cleanup
  private async closeAll(): Promise<void> {
    for (const session of this.sessions.values()) {
      await withHardTimeout(session.context.close(), 10_000).catch(() => undefined);
    }
    for (const slot of this.browsers.values()) {
      if (slot.ok) {
        await withHardTimeout((slot.launched.browser as Browser).close(), 10_000).catch(() => undefined);
      }
    }
  }
}

export async function executePlan(plan: UiPlan, opts: ExecuteOptions): Promise<UiResult> {
  return new PlanExecutor(plan, opts).run();
}
