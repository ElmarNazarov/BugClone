// SPDX-License-Identifier: Apache-2.0
/**
 * Shared types. `CaptureEvent`, `EvidenceBundleArtifact` and `EvidenceBundle` mirror
 * `bugclone_domain.models.evidence` (/schemas/evidence-bundle.v1.json); a vitest validates produced
 * bundles against that schema. Everything else is local to the extension.
 */

declare global {
  /** Build target injected by esbuild (`chromium` | `firefox`). */
  const __TARGET__: "chromium" | "firefox";
  /** Extension version injected by esbuild. */
  const __VERSION__: string;
}

export const EVIDENCE_BUNDLE_SCHEMA = "bugclone.evidence-bundle.v1" as const;
export const RECORDER_NAME = "bugclone-capture";

export type CaptureEventType =
  | "navigation"
  | "click"
  | "input"
  | "submit"
  | "network"
  | "console_error"
  | "error"
  | "screenshot"
  | "marker";

/** Mirror of the domain `CaptureEvent` (no input values, keystrokes, headers or cookies). */
export interface CaptureEvent {
  event_id: string;
  relative_ms: number;
  type: CaptureEventType;
  locator_candidates: string[];
  url_pattern: string | null;
  method: string | null;
  status: number | null;
  frame_id: string | null;
  error_class: string | null;
  artifact_refs: string[];
}

export interface EvidenceBundleArtifact {
  name: string;
  sha256: string;
  media_type: string;
  bytes: number;
}

/** Mirror of the domain `EvidenceBundle` (`.bugclone-evidence.json`). */
export interface EvidenceBundle {
  schema_version: typeof EVIDENCE_BUNDLE_SCHEMA;
  created_at: string;
  recorder: string;
  recorder_version: string;
  browser: string | null;
  origin_allowlist: string[];
  events: CaptureEvent[];
  artifacts: EvidenceBundleArtifact[];
  redactions: string[];
}

/** Request summary kept for the network artifact (richer than a CaptureEvent). */
export interface NetworkRecord {
  event_id: string;
  relative_ms: number;
  kind: "fetch" | "xhr" | "resource" | "navigation";
  method: string;
  url: string;
  url_pattern: string;
  cross_origin: boolean;
  status: number | null;
  duration_ms: number | null;
  error: string | null;
  initiator: string | null;
  /** JSON structure (keys and value types only) when the opt-in "JSON shape" setting is on. */
  response_shape: unknown;
}

export interface ConsoleRecord {
  event_id: string;
  relative_ms: number;
  kind: "console" | "error" | "rejection";
  error_class: string;
  message: string;
  source: string | null;
}

export type ArtifactKind = "screenshot" | "dom_snapshot";

/** Artifact held in the in-memory session buffer (base64 for binary data). */
export interface StoredArtifact {
  id: string;
  kind: ArtifactKind;
  name: string;
  media_type: string;
  sha256: string;
  bytes: number;
  data_base64: string;
  relative_ms: number;
  notes: string[];
}

export type SessionState = "recording" | "paused" | "stopped";

export interface CaptureSession {
  session_id: string;
  tab_id: number;
  state: SessionState;
  started_at: string;
  started_epoch_ms: number;
  last_activity_ms: number;
  ttl_ms: number;
  origin_allowlist: string[];
  browser: string | null;
  capture_json_shape: boolean;
  events: CaptureEvent[];
  network: NetworkRecord[];
  console: ConsoleRecord[];
  artifacts: StoredArtifact[];
  /** Redaction counters by kind (e.g. "input_value", "query_param:token", "email"). */
  redactions: Record<string, number>;
  dropped: { events: number; network: number; console: number; artifacts: number; out_of_scope: number };
  seq: number;
}

export interface Settings {
  api_base_url: string;
  api_token: string;
  project_id: string;
  case_id: string;
  session_ttl_minutes: number;
  capture_json_shape: boolean;
}

export const DEFAULT_SETTINGS: Settings = {
  api_base_url: "",
  api_token: "",
  project_id: "",
  case_id: "",
  session_ttl_minutes: 60,
  capture_json_shape: false,
};

export const LIMITS = {
  events: 2000,
  network: 1000,
  console: 500,
  screenshots: 5,
  domSnapshots: 3,
  artifactBytes: 7 * 1024 * 1024,
  domSnapshotBytes: 1_500_000,
  messageChars: 1000,
  locatorChars: 160,
  locatorCandidates: 5,
} as const;
