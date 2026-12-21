// SPDX-License-Identifier: Apache-2.0
/**
 * Draft model and client-side validation of a typed fault profile (FP-14, contracts 0.11
 * `FaultProfile`). The rules mirror `bugclone_domain.models.faults`; the API validates again and its
 * 422 is shown verbatim, so the browser never has the last word.
 */
import {
  type FailureMode,
  type FaultDirection,
  type FaultProfile,
  type FaultProtocol,
  type FaultScenario,
  type FaultScenarioKind,
  type HttpMethod,
} from "@/lib/api/types";

export const SERVICE_NAME_PATTERN = /^[a-z][a-z0-9-]{0,30}$/;
/** Service-relative path prefix: no query or fragment, no `..` segment. */
export const PATH_PREFIX_PATTERN = /^\/[A-Za-z0-9._~!$&'()*+,;=:@%/-]{0,500}$/;
export const MAX_SCENARIOS = 16;
export const MAX_DELAY_MS = 60_000;
export const MAX_HOLD_MS = 10_000;
export const MAX_FAIL_FIRST_N = 10;
export const MIN_WINDOW = 2;
export const MAX_WINDOW = 16;
export const MAX_EVENTS = 100_000;
/**
 * The contract allows seeds up to 2^63-1; the browser only sends integers it represents exactly
 * (JSON numbers above 2^53 lose precision), so the form caps the seed at `Number.MAX_SAFE_INTEGER`.
 */
export const MAX_SEED = Number.MAX_SAFE_INTEGER;
export const DEFAULT_DUPLICATE_METHODS: readonly HttpMethod[] = ["GET", "PUT", "DELETE"];
/** Methods whose redelivery is an explicit at-least-once claim that the launch approval reviews. */
export const NON_IDEMPOTENT_METHODS: readonly HttpMethod[] = ["POST", "PATCH"];
/** Scenarios a raw TCP proxy can apply (no HTTP awareness). */
export const TCP_SCENARIOS: readonly FaultScenarioKind[] = ["delay", "failure"];

export interface ScenarioDraft {
  /** Client-only identity (React key, error map). */
  uid: string;
  kind: FaultScenarioKind;
  delayMs: string;
  jitterMs: string;
  mode: FailureMode;
  rate: string;
  failFirstN: string;
  window: string;
  holdMs: string;
  /** `methods`, or `only_methods` for a duplicate scenario. */
  methods: HttpMethod[];
  pathPrefix: string;
}

export interface FaultDraft {
  targetService: string;
  port: string;
  protocol: FaultProtocol;
  direction: FaultDirection;
  seed: string;
  maxEvents: string;
  scenarios: ScenarioDraft[];
}

export type ScenarioField = "delayMs" | "jitterMs" | "mode" | "rate" | "failFirstN" | "window" | "holdMs" | "methods" | "pathPrefix" | "kind";
export type ProfileField = "targetService" | "port" | "seed" | "maxEvents" | "scenarios";

export interface FaultErrors {
  profile: Partial<Record<ProfileField, string>>;
  scenarios: Record<string, Partial<Record<ScenarioField, string>>>;
}

export type FaultMessage =
  | { key: "fault.err.service" }
  | { key: "fault.err.port" }
  | { key: "fault.err.seed"; max: number }
  | { key: "fault.err.maxEvents"; max: number }
  | { key: "fault.err.scenarioCount"; max: number }
  | { key: "fault.err.integer"; min: number; max: number }
  | { key: "fault.err.rate" }
  | { key: "fault.err.methodsRequired" }
  | { key: "fault.err.path" }
  | { key: "fault.err.pathTraversal" }
  | { key: "fault.err.tcpKind" }
  | { key: "fault.err.tcpMode" }
  | { key: "fault.err.tcpFilters" };

/** Renders a validation message (the caller passes its translator). */
export type FaultTranslate = (message: FaultMessage) => string;

let uidCounter = 0;
export function scenarioUid(): string {
  uidCounter += 1;
  return `scn_${uidCounter}`;
}

/** A new scenario of `kind` with the API defaults pre-filled (and a sensible magnitude). */
export function newScenario(kind: FaultScenarioKind, protocol: FaultProtocol = "http"): ScenarioDraft {
  return {
    uid: scenarioUid(),
    kind,
    delayMs: "800",
    jitterMs: "0",
    mode: kind === "failure" && protocol === "tcp" ? "reset" : "http_503",
    rate: "0.5",
    failFirstN: "2",
    window: "4",
    holdMs: "250",
    methods: kind === "duplicate" ? [...DEFAULT_DUPLICATE_METHODS] : [],
    pathPrefix: "",
  };
}

export function newFaultDraft(): FaultDraft {
  return { targetService: "", port: "", protocol: "http", direction: "outbound", seed: "0", maxEvents: "1000", scenarios: [newScenario("delay")] };
}

function integer(text: string, min: number, max: number): number | null {
  const trimmed = text.trim();
  if (!/^\d+$/.test(trimmed)) return null;
  const value = Number(trimmed);
  return Number.isSafeInteger(value) && value >= min && value <= max ? value : null;
}

function rate(text: string): number | null {
  const trimmed = text.trim();
  if (!/^(?:0(?:\.\d+)?|1(?:\.0+)?|\.\d+)$/.test(trimmed)) return null;
  const value = Number(trimmed);
  return Number.isFinite(value) && value >= 0 && value <= 1 ? value : null;
}

/** Duplicate scenarios that may redeliver POST/PATCH (shown as a warning; the approval reviews it). */
export function redeliveryClaims(draft: FaultDraft): ScenarioDraft[] {
  return draft.scenarios.filter((s) => s.kind === "duplicate" && s.methods.some((m) => NON_IDEMPOTENT_METHODS.includes(m)));
}

/** Validates the draft; returns the typed `FaultProfile` only when every rule holds. */
export function validateFaultDraft(draft: FaultDraft, tr: FaultTranslate): { profile: FaultProfile | null; errors: FaultErrors } {
  const errors: FaultErrors = { profile: {}, scenarios: {} };
  const service = draft.targetService.trim();
  if (!SERVICE_NAME_PATTERN.test(service)) errors.profile.targetService = tr({ key: "fault.err.service" });
  let port: number | null = null;
  if (draft.port.trim()) {
    port = integer(draft.port, 1, 65_535);
    if (port === null) errors.profile.port = tr({ key: "fault.err.port" });
  }
  const seed = integer(draft.seed || "0", 0, MAX_SEED);
  if (seed === null) errors.profile.seed = tr({ key: "fault.err.seed", max: MAX_SEED });
  const maxEvents = integer(draft.maxEvents || "1000", 1, MAX_EVENTS);
  if (maxEvents === null) errors.profile.maxEvents = tr({ key: "fault.err.maxEvents", max: MAX_EVENTS });
  if (draft.scenarios.length < 1 || draft.scenarios.length > MAX_SCENARIOS) {
    errors.profile.scenarios = tr({ key: "fault.err.scenarioCount", max: MAX_SCENARIOS });
  }
  const tcp = draft.protocol === "tcp";
  const scenarios: FaultScenario[] = [];
  for (const s of draft.scenarios) {
    const e: Partial<Record<ScenarioField, string>> = {};
    const range = (field: ScenarioField, text: string, min: number, max: number): number => {
      const value = integer(text, min, max);
      if (value === null) e[field] = tr({ key: "fault.err.integer", min, max });
      return value ?? min;
    };
    const fraction = (text: string): number => {
      const value = rate(text);
      if (value === null) e.rate = tr({ key: "fault.err.rate" });
      return value ?? 0;
    };
    const prefix = s.pathPrefix.trim();
    if (prefix) {
      if (!PATH_PREFIX_PATTERN.test(prefix)) e.pathPrefix = tr({ key: "fault.err.path" });
      else if (prefix.split("/").includes("..")) e.pathPrefix = tr({ key: "fault.err.pathTraversal" });
    }
    if (tcp) {
      if (!TCP_SCENARIOS.includes(s.kind)) e.kind = tr({ key: "fault.err.tcpKind" });
      else if (s.kind === "failure" && s.mode === "http_503") e.mode = tr({ key: "fault.err.tcpMode" });
      if (prefix || (s.kind !== "duplicate" && s.methods.length > 0)) e.methods = tr({ key: "fault.err.tcpFilters" });
    }
    const filters = { ...(s.methods.length > 0 && s.kind !== "duplicate" ? { methods: [...s.methods] } : {}), ...(prefix ? { path_prefix: prefix } : {}) };
    switch (s.kind) {
      case "delay":
        scenarios.push({ kind: "delay", delay_ms: range("delayMs", s.delayMs, 1, MAX_DELAY_MS), jitter_ms: range("jitterMs", s.jitterMs || "0", 0, MAX_DELAY_MS), ...filters });
        break;
      case "failure":
        scenarios.push({ kind: "failure", mode: s.mode, rate: fraction(s.rate), ...filters });
        break;
      case "retry":
        scenarios.push({ kind: "retry", fail_first_n: range("failFirstN", s.failFirstN, 1, MAX_FAIL_FIRST_N), mode: s.mode, ...filters });
        break;
      case "duplicate":
        if (s.methods.length === 0) e.methods = tr({ key: "fault.err.methodsRequired" });
        scenarios.push({ kind: "duplicate", rate: fraction(s.rate), only_methods: [...s.methods], ...(prefix ? { path_prefix: prefix } : {}) });
        break;
      case "reorder":
        scenarios.push({ kind: "reorder", window: range("window", s.window, MIN_WINDOW, MAX_WINDOW), hold_ms: range("holdMs", s.holdMs || "250", 1, MAX_HOLD_MS), ...filters });
        break;
    }
    if (Object.keys(e).length > 0) errors.scenarios[s.uid] = e;
  }
  const valid = Object.keys(errors.profile).length === 0 && Object.keys(errors.scenarios).length === 0;
  if (!valid) return { profile: null, errors };
  return {
    profile: {
      target_service: service,
      ...(port !== null ? { port } : {}),
      protocol: draft.protocol,
      direction: draft.direction,
      seed: seed ?? 0,
      max_events: maxEvents ?? 1000,
      scenarios,
    },
    errors,
  };
}

export function hasFaultErrors(errors: FaultErrors): boolean {
  return Object.keys(errors.profile).length > 0 || Object.keys(errors.scenarios).length > 0;
}

// ------------------------------------------------------------------------------------------ revisions and variants

/** `source:<id>`, `commit:<sha>` or `snapshot:sha256:<hex>` (contracts 0.11 `REVISION_REF_PATTERN`). */
export const REVISION_REF_PATTERN = /^(?:source:[A-Za-z0-9_-]{1,100}|commit:[0-9a-f]{7,64}|snapshot:sha256:[0-9a-f]{64})$/;
export const MAX_VARIANTS = 8;

export type VariantProblem = "format" | "image" | "digest" | "unpinned" | "latest";

/** Checks one `<service>=<image>` arm like the API: pinned by digest or an explicit tag that is not `latest`. */
export function variantProblem(value: string): VariantProblem | null {
  const at = value.indexOf("=");
  const service = at < 0 ? "" : value.slice(0, at);
  const image = at < 0 ? "" : value.slice(at + 1);
  if (at < 0 || !SERVICE_NAME_PATTERN.test(service)) return "format";
  if (!image || image.length > 300 || /\s/.test(image) || image.startsWith("-")) return "image";
  if (image.includes("@")) return /^[^@]+@sha256:[0-9a-f]{64}$/.test(image) ? null : "digest";
  const last = image.slice(image.lastIndexOf("/") + 1);
  if (!last.includes(":")) return "unpinned";
  const tag = last.slice(last.lastIndexOf(":") + 1);
  return tag === "" || tag === "latest" ? "latest" : null;
}

/** One arm per non-empty line. */
export function parseVariants(text: string): string[] {
  return text
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
}
