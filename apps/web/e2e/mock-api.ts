// SPDX-License-Identifier: Apache-2.0
/**
 * In-browser mock of the BugClone REST API for end-to-end tests. Every request the app sends to
 * the same-origin proxy (`/api/proxy/...`) is intercepted with Playwright route handlers, so the
 * built app runs unchanged and no API, database or secret is involved. All data is synthetic.
 */
import { type Page, type Request, type Route } from "@playwright/test";

import {
  type AnalysisOut,
  type ApprovalOut,
  type ArtifactOut,
  type CapabilitiesOut,
  type CapsuleOut,
  type CaseCreate,
  type CaseOut,
  type ConflictResolutionCreate,
  type ConflictResolutionOut,
  type EvidenceConflict,
  type ExperimentOut,
  type FixProposalOut,
  type GroundingRequest,
  type GroundingResult,
  type ManualCorrectionCreate,
  type MeOut,
  type OverlayRequest,
  type ProjectOut,
  type RunOut,
  type SigningKeyOut,
  type VisualDifference,
  type VisualTimeline,
  type VisualTimelineOut,
} from "@/lib/api/types";
import { makeApproval, makeArtifact, makeCase, makeOracle, makePlan, makeProject, makeRun } from "@/test/fixtures";

export const PROJECT_ID = "prj_e2e";
export const CASE_ID = "case_e2e";
export const PLAN_APPROVAL_ID = "apr_plan_e2e";
export const RUN_ID = "run_e2e";
export const CAPSULE_ID = "cap_e2e";
export const CAPSULE_ARTIFACT_ID = "art_cap_e2e";
export const EXPERIMENT_ID = "exp_e2e";
/** A cross-browser experiment with per-browser arms. */
export const ARMS_EXPERIMENT_ID = "exp_e2e_browsers";
/** A fault-injection experiment with a fault events log. */
export const FAULT_EXPERIMENT_ID = "exp_e2e_faults";
export const CONFLICT_ID = "cfl_total_e2e";
export const FIX_ID = "fix_e2e";
/** Synthetic capsule bytes served for the download step (a real capsule is a signed archive). */
export const CAPSULE_BYTES = "BUGCLONE-E2E-SYNTHETIC-CAPSULE\n";
/** Synthetic session cookie value; the proxy forwards it upstream as a Bearer token. */
export const SESSION_TOKEN = "e2e-synthetic-session";
/** Synthetic signature of the short-lived download link. */
export const SIGNED_TOKEN = "e2e-synthetic-signature";
/** A 1×1 synthetic PNG standing in for the screenshot evidence. */
const SYNTHETIC_PNG = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=", "base64");

export interface RecordedCall {
  method: string;
  path: string;
  query: string;
  body: unknown;
  idempotencyKey: string | null;
}

interface Reply {
  status?: number;
  json?: unknown;
  body?: string | Buffer;
  headers?: Record<string, string>;
}

type Handler = (match: RegExpMatchArray, request: Request, query: URLSearchParams) => Reply;

export interface Scenario {
  /** An install without projects (first run). */
  empty?: boolean;
  /** Start with the case already created (skips the wizard). */
  caseExists?: boolean;
  /** Start with a reproduction run in progress on that case. */
  runActive?: boolean;
  /** The run waits for an input (`WAITING_INPUT`) instead of searching. */
  runWaiting?: boolean;
  /** An API before contracts 0.11: no visual-timeline routes (the lab falls back to observations). */
  legacyVisual?: boolean;
}

function notFound(what: string): Reply {
  return { status: 404, json: { error: { code: "NOT_FOUND", message: `${what} not found`, request_id: "req-e2e", details: {} } } };
}

function pageOf<T>(items: T[]): Reply {
  return { json: { items, next_cursor: null } };
}

const NOW = "2026-12-01T10:00:00Z";

export class MockApi {
  readonly calls: RecordedCall[] = [];
  readonly unhandled: string[] = [];
  readonly me: MeOut = {
    id: "usr_e2e_owner",
    kind: "user",
    display_name: "Synthetic Owner",
    subject: "synthetic-owner",
    project_roles: { [PROJECT_ID]: "owner" },
    system_roles: ["operator"],
  };
  project: ProjectOut = makeProject({ id: PROJECT_ID, name: "Synthetic Shop", slug: "synthetic-shop" });
  caseRecord: CaseOut | null;
  approval: ApprovalOut;
  runs: RunOut[] = [];
  capsule: CapsuleOut;
  timeline: VisualTimeline;
  conflictResolution: ConflictResolutionOut | null = null;
  private readonly handlers: Array<[string, RegExp, Handler]>;

  constructor(private readonly scenario: Scenario = {}) {
    const runStarted = scenario.runActive || scenario.runWaiting;
    this.caseRecord = scenario.caseExists || runStarted ? this.makeCase({ title: "Checkout total doubles the discount" }) : null;
    if (runStarted) {
      this.runs = [makeRun({ id: RUN_ID, case_id: CASE_ID, project_id: PROJECT_ID, status: scenario.runWaiting ? "WAITING_INPUT" : "SEARCHING", created_by: this.me.id })];
      if (this.caseRecord) this.caseRecord = { ...this.caseRecord, latest_run_id: RUN_ID, state: "IN_PROGRESS" };
    }
    this.approval = makeApproval({
      id: PLAN_APPROVAL_ID,
      project_id: PROJECT_ID,
      case_id: CASE_ID,
      scope_hash: "5".repeat(64),
      requested_by: "svc_planner",
      scope: {
        approval_type: "LAUNCH_PLAN",
        project_id: PROJECT_ID,
        case_id: CASE_ID,
        action: "launch_plan",
        spec_hash: "6".repeat(64),
        materials: ["plan:plan_e2e", "oracle:oracle_discount"],
        destinations: ["local sandbox"],
        expected_effect: "Run the approved oracle against synthetic data in a fresh sandbox",
      },
    });
    this.capsule = {
      id: CAPSULE_ID,
      run_id: "run_prev_e2e",
      case_id: CASE_ID,
      created_at: NOW,
      export_gate: "PASSED",
      variant: "SOURCE_REFERENCE",
      verification_state: "VERIFIED",
      artifact_id: CAPSULE_ARTIFACT_ID,
      manifest_hash: "7".repeat(64),
      manifest: {
        capsule_id: CAPSULE_ID,
        capsule_variant: "SOURCE_REFERENCE",
        case_id: CASE_ID,
        created_at: NOW,
        verdict: "VERIFIED_REPRODUCTION",
        tool_version: "0.9.0",
        files: [
          { path: "oracle/oracle.json", role: "oracle", bytes: 512, sha256: "8".repeat(64) },
          { path: "data/synthetic.sql", role: "dataset", bytes: 2048, sha256: "9".repeat(64) },
        ],
        limitations: ["Source code is referenced, not included."],
        // synthetic signature naming the deployment key below (the browser never verifies it)
        signature: { algorithm: "ed25519", key_id: `sha256:${"e".repeat(64)}`, value: "U1lOVEhFVElDLUUyRS1TSUdOQVRVUkU=" },
      },
    };
    this.timeline = this.makeTimeline();
    this.handlers = this.routes();
  }

  /** A READY visual timeline: a screenshot and a reference frame, ffmpeg BLOCKED on the media host. */
  private makeTimeline(): VisualTimeline {
    const totalBox: [number, number, number, number] = [0.55, 0.62, 0.92, 0.7];
    const element = { index: 4, line: 31, path: "html>body>main>section>p", selector: "#order-total", tag: "p", testid: "order-total", text_sanitized: "Total 80.00" };
    return {
      case_id: CASE_ID,
      frames: [
        {
          id: "frm_ref_e2e",
          kind: "reference",
          label: "expected.png",
          artifact_id: "art_ref_e2e",
          image_artifact_id: "art_ref_e2e",
          image_path: "frames/expected.png",
          width: 1280,
          height: 720,
          time_ms: 0,
          ocr_status: "OK",
          evidence: { artifact_id: "art_ref_e2e", role: "reference_screenshot", locator: { artifact_id: "art_ref_e2e", kind: "whole" } },
        },
        {
          id: "frm_shot_e2e",
          kind: "screenshot",
          label: "checkout.png",
          artifact_id: "art_shot_e2e",
          image_artifact_id: "art_shot_e2e",
          image_path: "frames/checkout.png",
          width: 1280,
          height: 720,
          time_ms: 0,
          ocr_status: "OK",
          evidence: { artifact_id: "art_shot_e2e", role: "screenshot", locator: { artifact_id: "art_shot_e2e", kind: "whole" } },
        },
      ],
      observations: [
        {
          id: "vob_total_e2e",
          frame_id: "frm_shot_e2e",
          kind: "ocr_text",
          text_sanitized: "Total 80.00",
          bbox: totalBox,
          confidence: 93,
          confidence_class: "UNCERTAIN",
          status: "auto",
          word_boxes: [
            { text: "Total", bbox: [0.55, 0.62, 0.7, 0.7], confidence: 95 },
            { text: "80.00", bbox: [0.72, 0.62, 0.92, 0.7], confidence: 91 },
          ],
          evidence: { artifact_id: "art_shot_e2e", role: "screenshot", locator: { artifact_id: "art_shot_e2e", kind: "bbox", bbox: totalBox } },
        },
        {
          id: "vob_ref_e2e",
          frame_id: "frm_ref_e2e",
          kind: "ocr_text",
          text_sanitized: "Total 90.00",
          bbox: totalBox,
          confidence: 94,
          confidence_class: "UNCERTAIN",
          status: "auto",
          evidence: { artifact_id: "art_ref_e2e", role: "reference_screenshot", locator: { artifact_id: "art_ref_e2e", kind: "bbox", bbox: totalBox } },
        },
      ],
      dom_artifact_id: "art_dom_e2e",
      dom_elements: [element],
      dom_matches: [
        {
          observation_id: "vob_total_e2e",
          element,
          match: "exact",
          score: 1,
          evidence: { artifact_id: "art_dom_e2e", role: "dom_snapshot", locator: { artifact_id: "art_dom_e2e", kind: "line", line: 31 } },
        },
      ],
      capabilities: [
        { component: "tesseract", level: "supported", version: "5.3.4" },
        { component: "ffmpeg", level: "blocked", detail: "ffmpeg is not installed in the media image", remediation: "set BUGCLONE_MEDIA_IMAGE to an image with ffmpeg" },
      ],
      differences: [this.difference([])],
      groundings: [],
      overlays: [],
      corrections: [],
      notes: ["session.mp4: keyframes not extracted (ffmpeg unavailable)"],
      truncated: false,
    };
  }

  private difference(masks: Array<[number, number, number, number]>, threshold = 0): VisualDifference {
    return {
      id: `vdf_e2e_${masks.length}_${threshold}`,
      expected_frame_id: "frm_ref_e2e",
      actual_frame_id: "frm_shot_e2e",
      expected: { artifact_id: "art_ref_e2e", role: "reference_screenshot", locator: { artifact_id: "art_ref_e2e", kind: "whole" } },
      actual: { artifact_id: "art_shot_e2e", role: "screenshot", locator: { artifact_id: "art_shot_e2e", kind: "whole" } },
      comparable: true,
      identical: false,
      diff_ratio: 0.0042,
      differing_pixels: 3871,
      compared_pixels: 921600,
      threshold,
      masks,
      regions: [[0.72, 0.62, 0.92, 0.7]],
      diff_artifact_id: "art_diffimg_e2e",
      text_differences: [{ kind: "changed", expected: "Total 90.00", actual: "Total 80.00", expected_bbox: [0.55, 0.62, 0.92, 0.7], actual_bbox: [0.55, 0.62, 0.92, 0.7] }],
    };
  }

  private timelineOut(): VisualTimelineOut {
    return { case_id: CASE_ID, status: "READY", timeline: this.timeline, timeline_artifact_id: "art_timeline_e2e", reason: null, updated_at: NOW };
  }

  private ground(query: GroundingRequest): GroundingResult {
    const needle = (query.text ?? "").trim().toLowerCase();
    const frames = query.frame_id ? this.timeline.frames!.filter((f) => f.id === query.frame_id) : this.timeline.frames!;
    const hits = (this.timeline.observations ?? []).filter((o) => frames.some((f) => f.id === o.frame_id) && needle !== "" && o.text_sanitized.toLowerCase().includes(needle));
    return {
      query,
      status: hits.length === 0 ? "NOT_FOUND" : hits.length === 1 ? "FOUND" : "AMBIGUOUS",
      reason: hits.length === 0 ? "no OCR text on the searched frames contains the query" : null,
      matches: hits.map((o) => ({ frame_id: o.frame_id, bbox: o.bbox!, matched_text: o.text_sanitized, score: 0.96, observation_ids: [o.id], evidence: o.evidence })),
    };
  }

  private correct(body: ManualCorrectionCreate): Reply {
    const observation = (this.timeline.observations ?? []).find((o) => o.id === body.observation_id);
    if (!observation) return notFound("observation");
    const next = { ...observation };
    if (body.action === "confirm") next.status = "confirmed";
    if (body.action === "reject") next.status = "rejected";
    if (body.action === "replace_text") Object.assign(next, { status: "corrected", text_sanitized: body.text ?? next.text_sanitized });
    if (body.action === "set_bbox") Object.assign(next, { status: "corrected", bbox: body.bbox ?? next.bbox });
    this.timeline = {
      ...this.timeline,
      observations: (this.timeline.observations ?? []).map((o) => (o.id === next.id ? next : o)),
      corrections: [...(this.timeline.corrections ?? []), { observation_id: next.id, action: body.action, text: body.text ?? null, bbox: body.bbox ?? null, reason: body.reason ?? "", author: this.me.id }],
    };
    return { json: this.timelineOut() };
  }

  private overlays(body: OverlayRequest): Reply {
    const ids = body.frame_ids && body.frame_ids.length > 0 ? body.frame_ids : this.timeline.frames!.map((f) => f.id);
    const overlays = ids.map((id) => ({ frame_id: id, boxes: 2, legend: { ocr: "OCR text", difference: "changed pixels" }, path: `overlays/${id}.png`, artifact_id: `art_ovl_${id}` }));
    const differences = body.compare ? [this.difference((body.compare.masks ?? []) as Array<[number, number, number, number]>, body.compare.threshold ?? 0)] : [];
    return { json: { case_id: CASE_ID, overlays, differences, notes: [] } };
  }

  private conflict(): EvidenceConflict {
    const resolved = this.conflictResolution !== null;
    return {
      id: CONFLICT_ID,
      fingerprint: "c".repeat(64),
      kind: "value_mismatch",
      severity: "strong",
      blocking: !resolved,
      resolved,
      confidence_impact: resolved ? "none" : "all_hypotheses",
      subject: "order total",
      summary: "The screenshot shows a total of 80.00 while the order log records 90.00.",
      question: "Which total did the customer see at checkout?",
      sides: [
        {
          observation_id: "obs_total",
          modality: "visual",
          claim: "Total shows 80.00",
          confidence: "LIKELY",
          extractor: "tesseract 5.3.4",
          source_artifact_id: "art_shot_e2e",
          locator: { artifact_id: "art_shot_e2e", kind: "bbox", bbox: [0.55, 0.62, 0.92, 0.7] },
          values: [80],
        },
        {
          observation_id: "obs_log_total",
          modality: "machine",
          claim: "order.total = 90.00",
          confidence: "CONFIRMED",
          extractor: "log-parser",
          source_artifact_id: "art_log_e2e",
          locator: { artifact_id: "art_log_e2e", kind: "line", line: 42 },
          values: [90],
        },
      ],
      diff: {
        expected: "total == 90.00 for a 10.00 coupon on 100.00",
        comparisons: ["total == 90"],
        reference_values: { total: [90] },
        differences: [{ field: "total", left: "visual", left_values: [80], right: "machine", right_values: [90], delta: -10 }],
        sides: [
          { modality: "visual", values: { total: [80] }, checks: [{ comparison: "total == 90", outcome: "violated", detail: "80 != 90" }] },
          { modality: "machine", values: { total: [90] }, checks: [{ comparison: "total == 90", outcome: "holds" }] },
        ],
      },
      resolution: this.conflictResolution
        ? { conflict_id: CONFLICT_ID, author: this.conflictResolution.author, trusted: this.conflictResolution.trusted, note: this.conflictResolution.note ?? "", created_at: NOW, observation_id: this.conflictResolution.id }
        : null,
    };
  }

  private makeCase(overrides: Partial<CaseOut>): CaseOut {
    return makeCase({ id: CASE_ID, project_id: PROJECT_ID, state: "READY", latest_run_id: null, ...overrides });
  }

  private analysis(): AnalysisOut {
    return {
      case_id: CASE_ID,
      verdict_hint: "CANDIDATE",
      observations: [
        {
          id: "obs_total",
          case_id: CASE_ID,
          fact_kind: "OBSERVED",
          confidence_class: "CONFIRMED",
          text_sanitized: "Total shows 80.00 after a 10.00 coupon on 100.00",
          extractor: "tesseract 5.3.4",
          locator: { artifact_id: "art_shot_e2e", kind: "bbox", bbox: [0.55, 0.62, 0.92, 0.7] },
          data: { type: "ocr_text", ocr_confidence: 93 },
        },
        {
          id: "obs_video",
          case_id: CASE_ID,
          fact_kind: "MISSING",
          confidence_class: "UNCERTAIN",
          text_sanitized: "keyframes not extracted: ffmpeg is not available",
          locator: { artifact_id: "art_vid_e2e", kind: "whole" },
          data: { type: "capability", capability: "ffmpeg", status: "BLOCKED", remediation: "set BUGCLONE_MEDIA_IMAGE to an image with ffmpeg" },
        },
      ],
      hypotheses: [{ id: "hyp_1", case_id: CASE_ID, statement: "The coupon is applied twice on re-entry", state: "HYPOTHESIS", predicted_signal: "discount_total = 2 × coupon" }],
      missing_inputs: [],
      code_refs: [{ path: "shop/checkout.py", line: 88, commit: "abc1234", symbol: "apply_coupon", verified: true }],
      plan: makePlan({ case_id: CASE_ID, oracle: makeOracle({ oracle_id: "oracle_discount" }) }),
      plan_approval_id: PLAN_APPROVAL_ID,
      conflicts: [this.conflict()],
    };
  }

  private artifacts(): ArtifactOut[] {
    return [
      makeArtifact({ id: "art_shot_e2e", role: "screenshot", original_name: "checkout.png", media_type: "image/png", created_at: "2026-12-01T09:00:00Z" }),
      makeArtifact({ id: "art_vid_e2e", role: "video", original_name: "session.mp4", media_type: "video/mp4", created_at: "2026-12-01T09:05:00Z" }),
    ];
  }

  private capabilities(): CapabilitiesOut {
    return {
      tool_version: "0.9.0",
      components: [
        { component: "docker", level: "supported" },
        { component: "media-tools:tesseract", level: "supported" },
        { component: "media-tools:ffmpeg", level: "blocked", detail: "ffmpeg is not installed in the media image", remediation: "set BUGCLONE_MEDIA_IMAGE to an image with ffmpeg" },
      ],
    };
  }

  private experiment(): ExperimentOut {
    return {
      id: EXPERIMENT_ID,
      case_id: CASE_ID,
      created_at: NOW,
      status: "COMPLETED",
      result: {
        experiment_id: EXPERIMENT_ID,
        case_id: CASE_ID,
        kind: "flaky_repeat",
        strict_verdict: "FLAKY",
        match_count: 3,
        sample_count: 5,
        confidence_interval: [0.2307, 0.8824],
        profile_fingerprint: `sha256:${"a".repeat(64)}`,
        parameters: { confidence_level: 0.95, interval_method: "wilson", outcome_counts: { MATCHED_FAILURE: 3, PASS: 2 } },
        blocked_reasons: [],
        attempts: [
          { attempt: 1, outcome: "MATCHED_FAILURE", duration_ms: 950, seed: 3 },
          { attempt: 2, outcome: "PASS", duration_ms: 1200, seed: 7 },
        ],
        run_ids: ["run_prev_e2e"],
      },
    };
  }

  private armsExperiment(): ExperimentOut {
    const fingerprint = `sha256:${"b".repeat(64)}`;
    return {
      id: ARMS_EXPERIMENT_ID,
      case_id: CASE_ID,
      created_at: NOW,
      status: "COMPLETED",
      kind: "cross_browser",
      result: {
        experiment_id: ARMS_EXPERIMENT_ID,
        case_id: CASE_ID,
        kind: "cross_browser",
        strict_verdict: "NOT_EVALUATED",
        match_count: 3,
        sample_count: 6,
        profile_fingerprint: fingerprint,
        parameters: { confidence_level: 0.95, interval_method: "wilson" },
        blocked_reasons: [],
        run_ids: ["run_arm_chromium_e2e", "run_arm_firefox_e2e"],
        variants: [
          { name: "chromium", kind: "browser", match_count: 3, sample_count: 3, confidence_interval: [0.4385, 1], negative_control: "PASS", strict_verdict: "NOT_EVALUATED", run_ids: ["run_arm_chromium_e2e"], profile_fingerprint: fingerprint },
          { name: "firefox", kind: "browser", match_count: 0, sample_count: 3, confidence_interval: [0, 0.5615], negative_control: "NOT_RUN", strict_verdict: "NOT_EVALUATED", run_ids: ["run_arm_firefox_e2e"], blocked_reasons: ["firefox: negative control skipped after 3 non-matching attempts"] },
        ],
      },
    };
  }

  private faultExperiment(): ExperimentOut {
    return {
      id: FAULT_EXPERIMENT_ID,
      case_id: CASE_ID,
      created_at: NOW,
      status: "COMPLETED",
      kind: "fault_injection",
      result: {
        experiment_id: FAULT_EXPERIMENT_ID,
        case_id: CASE_ID,
        kind: "fault_injection",
        strict_verdict: "FLAKY",
        match_count: 2,
        sample_count: 4,
        confidence_interval: [0.15, 0.85],
        profile_fingerprint: `sha256:${"d".repeat(64)}`,
        parameters: { confidence_level: 0.95, interval_method: "wilson" },
        fault_events_artifact_id: "art_fault_events_e2e",
        blocked_reasons: [],
        run_ids: ["run_fault_e2e"],
      },
    };
  }

  private signingKey(): SigningKeyOut {
    const fingerprint = "e".repeat(64);
    return {
      algorithm: "ed25519",
      key_id: `sha256:${fingerprint}`,
      fingerprint_sha256: fingerprint,
      // synthetic placeholder PEM (not a real key)
      public_key_pem: "-----BEGIN PUBLIC KEY-----\nMCowBQYDK2VwAyEAU1lOVEhFVElDLUUyRS1LRVktTk9ULVJFQUwtMDAwMDAwMA==\n-----END PUBLIC KEY-----\n",
    };
  }

  private proposal(): FixProposalOut {
    return {
      id: FIX_ID,
      case_id: CASE_ID,
      run_id: "run_prev_e2e",
      status: "PROPOSED",
      diff_artifact_id: "art_diff_e2e",
      files_artifact_id: "art_files_e2e",
      rationale: "The coupon handler runs again when the code is re-entered.",
      evidence_refs: ["oracle:oracle_discount"],
      requires_approval_for_pr: true,
      max_context_files: 5,
      created_at: NOW,
      finished_at: NOW,
    };
  }

  private requireCase(): CaseOut | null {
    return this.caseRecord;
  }

  private routes(): Array<[string, RegExp, Handler]> {
    const caseOr404 = (reply: () => Reply): Reply => (this.requireCase() ? reply() : notFound("case"));
    return [
      ["GET", /^me$/, () => ({ json: this.me })],
      ["GET", /^capabilities$/, () => ({ json: this.capabilities() })],
      ["GET", /^projects$/, () => pageOf(this.scenario.empty ? [] : [this.project])],
      ["GET", /^projects\/([^/]+)$/, (m) => (m[1] === PROJECT_ID && !this.scenario.empty ? { json: this.project } : notFound("project"))],
      ["GET", /^projects\/[^/]+\/cases$/, () => pageOf(this.caseRecord ? [this.caseRecord] : [])],
      ["GET", /^projects\/[^/]+\/sources$/, () => pageOf([])],
      ["GET", /^projects\/[^/]+\/runs$/, () => pageOf(this.runs)],
      ["GET", /^projects\/[^/]+\/artifacts$/, () => pageOf(this.artifacts())],
      ["GET", /^projects\/[^/]+\/approvals$/, () => pageOf([this.approval])],
      ["GET", /^projects\/[^/]+\/integrations$/, () => pageOf([])],
      ["GET", /^projects\/[^/]+\/publications$/, () => pageOf([])],
      ["GET", /^projects\/[^/]+\/discovery\/campaigns$/, () => pageOf([])],
      ["GET", /^projects\/[^/]+\/invariants$/, () => pageOf([])],
      ["GET", /^projects\/[^/]+\/discovery\/schedules$/, () => pageOf([])],
      ["GET", /^projects\/[^/]+\/members$/, () => pageOf([])],
      [
        "POST",
        /^projects\/[^/]+\/cases$/,
        (_m, request) => {
          const body = request.postDataJSON() as CaseCreate;
          this.caseRecord = this.makeCase({ title: body.title, state: "DRAFT" });
          return { status: 201, json: this.caseRecord };
        },
      ],
      ["GET", /^cases\/case_e2e$/, () => caseOr404(() => ({ json: this.caseRecord }))],
      ["GET", /^cases\/case_e2e\/analysis$/, () => caseOr404(() => ({ json: this.analysis() }))],
      ["GET", /^cases\/case_e2e\/artifacts$/, () => pageOf(this.artifacts().map((artifact) => ({ case_id: CASE_ID, role: artifact.role, artifact })))],
      ["GET", /^cases\/case_e2e\/observations$/, () => pageOf(this.analysis().observations ?? [])],
      [
        "GET",
        /^cases\/case_e2e\/approvals$/,
        (_m, _request, query) => {
          const status = query.get("status");
          const type = query.get("approval_type");
          const matches = (!status || status === this.approval.status) && (!type || type === this.approval.scope.approval_type);
          return pageOf(matches ? [this.approval] : []);
        },
      ],
      ["GET", /^cases\/case_e2e\/runs$/, () => pageOf(this.runs)],
      ["GET", /^cases\/case_e2e\/experiments$/, () => pageOf([this.experiment(), this.armsExperiment(), this.faultExperiment()])],
      ["GET", /^cases\/case_e2e\/fix-proposals$/, () => pageOf([this.proposal()])],
      ["GET", /^cases\/case_e2e\/visual-comparison$/, () => notFound("visual comparison")],
      ["GET", /^cases\/case_e2e\/visual-timeline$/, () => (this.scenario.legacyVisual ? notFound("route") : caseOr404(() => ({ json: this.timelineOut() })))],
      [
        "POST",
        /^cases\/case_e2e\/visual-timeline\/ground$/,
        (_m, request) => {
          const query = request.postDataJSON() as GroundingRequest;
          const result = this.ground(query);
          this.timeline = { ...this.timeline, groundings: [...(this.timeline.groundings ?? []), result] };
          return { json: { ...result, case_id: CASE_ID, recorded: true } };
        },
      ],
      ["POST", /^cases\/case_e2e\/visual-timeline\/corrections$/, (_m, request) => this.correct(request.postDataJSON() as ManualCorrectionCreate)],
      ["POST", /^cases\/case_e2e\/visual-timeline\/overlays$/, (_m, request) => this.overlays(request.postDataJSON() as OverlayRequest)],
      [
        "POST",
        /^cases\/case_e2e\/conflicts\/([^/]+)\/resolution$/,
        (m, request) => {
          if (m[1] !== CONFLICT_ID) return notFound("conflict");
          const body = request.postDataJSON() as ConflictResolutionCreate;
          this.conflictResolution = { id: "obs_resolution_e2e", case_id: CASE_ID, conflict_id: CONFLICT_ID, author: this.me.id, trusted: body.trusted, note: body.note ?? "", created_at: NOW, fingerprint: "c".repeat(64) };
          return { status: 201, json: this.conflictResolution };
        },
      ],
      ["GET", /^approvals\/apr_plan_e2e$/, () => ({ json: this.approval })],
      [
        "POST",
        /^approvals\/apr_plan_e2e\/decide$/,
        (_m, request) => {
          const body = request.postDataJSON() as { decision: string; reviewed_scope_hash: string };
          if (body.reviewed_scope_hash !== this.approval.scope_hash) {
            return { status: 409, json: { error: { code: "CONFLICT", message: "scope hash mismatch", request_id: "req-e2e", details: {} } } };
          }
          this.approval = { ...this.approval, status: body.decision === "approve" ? "APPROVED" : "REJECTED", approved_by: this.me.id, decided_at: NOW };
          return { json: this.approval };
        },
      ],
      [
        "POST",
        /^cases\/case_e2e\/runs$/,
        () => {
          const run = makeRun({ id: RUN_ID, case_id: CASE_ID, project_id: PROJECT_ID, status: "SEARCHING", created_by: this.me.id });
          this.runs = [run, ...this.runs.filter((r) => r.id !== RUN_ID)];
          if (this.caseRecord) this.caseRecord = { ...this.caseRecord, latest_run_id: RUN_ID, state: "IN_PROGRESS" };
          return { status: 202, json: run };
        },
      ],
      ["GET", /^runs\/run_e2e$/, () => (this.runs[0] ? { json: this.runs[0] } : notFound("run"))],
      [
        "POST",
        /^runs\/run_e2e\/cancel$/,
        () => {
          const current = this.runs[0];
          if (!current) return notFound("run");
          const cancelled: RunOut = { ...current, status: "CANCELLING", version: (current.version ?? 1) + 1 };
          this.runs = [cancelled, ...this.runs.slice(1)];
          return { status: 202, json: cancelled };
        },
      ],
      [
        "POST",
        /^runs\/run_e2e\/resume$/,
        () => {
          const current = this.runs[0];
          if (!current) return notFound("run");
          if (current.status !== "WAITING_INPUT") return { status: 409, json: { error: { code: "CONFLICT", message: "run is not waiting for input", request_id: "req-e2e", details: {} } } };
          const resumed: RunOut = { ...current, status: "SEARCHING", version: (current.version ?? 1) + 1 };
          this.runs = [resumed, ...this.runs.slice(1)];
          return { status: 202, json: resumed };
        },
      ],
      ["GET", /^runs\/run_e2e\/events$/, (_m, request) => (request.headers()["accept"]?.includes("text/event-stream") ? notFound("event stream") : pageOf([]))],
      ["GET", /^runs\/[^/]+\/(datasets|report)$/, () => notFound("run output")],
      ["GET", /^runs\/[^/]+\/oracle-results$/, () => pageOf([])],
      ["GET", /^capsules\/cap_e2e$/, () => ({ json: this.capsule })],
      ["GET", /^capsules\/signing-key$/, () => ({ json: this.signingKey() })],
      ["GET", /^capsules\/cap_e2e\/manifest$/, () => ({ json: { manifest: this.capsule.manifest, manifest_hash: this.capsule.manifest_hash } })],
      [
        "POST",
        /^artifacts\/([^/]+)\/download-link$/,
        (m) => ({ json: { url: `/api/v1/artifacts/${m[1]}/download?token=${SIGNED_TOKEN}`, expires_at: "2099-01-01T00:00:00Z" } }),
      ],
      [
        "GET",
        /^artifacts\/art_shot_e2e\/download$/,
        (_m, _request, query) => (query.get("token") === SIGNED_TOKEN ? { body: SYNTHETIC_PNG, headers: { "content-type": "image/png" } } : notFound("artifact")),
      ],
      [
        "GET",
        /^artifacts\/(art_ref_e2e|art_diffimg_e2e|art_ovl_[^/]+)\/download$/,
        (_m, _request, query) => (query.get("token") === SIGNED_TOKEN ? { body: SYNTHETIC_PNG, headers: { "content-type": "image/png" } } : notFound("artifact")),
      ],
      // the synthetic video has no media bytes: the player shows its own error state
      ["GET", /^artifacts\/art_vid_e2e\/download$/, () => notFound("video bytes")],
      ["GET", /^experiments\/exp_e2e$/, () => ({ json: this.experiment() })],
      ["GET", /^experiments\/exp_e2e_browsers$/, () => ({ json: this.armsExperiment() })],
      ["GET", /^experiments\/exp_e2e_faults$/, () => ({ json: this.faultExperiment() })],
      ["GET", /^fix-proposals\/fix_e2e$/, () => ({ json: this.proposal() })],
    ];
  }

  private async handle(route: Route): Promise<void> {
    const request = route.request();
    const url = new URL(request.url());
    const path = decodeURIComponent(url.pathname.replace(/^\/api\/proxy\//, ""));
    const method = request.method();
    let body: unknown = null;
    if (method !== "GET" && request.postData()) {
      try {
        body = request.postDataJSON();
      } catch {
        body = "(non-JSON body)";
      }
    }
    this.calls.push({ method, path, query: url.search, body, idempotencyKey: request.headers()["idempotency-key"] ?? null });
    const entry = this.handlers.find(([m, re]) => m === method && re.test(path));
    let reply: Reply;
    if (!entry) {
      this.unhandled.push(`${method} ${path}`);
      reply = notFound(path);
    } else {
      reply = entry[2](path.match(entry[1]) as RegExpMatchArray, request, url.searchParams);
    }
    await route.fulfill({
      status: reply.status ?? 200,
      headers: { "x-request-id": "req-e2e", ...(reply.headers ?? {}) },
      contentType: reply.body !== undefined ? undefined : "application/json",
      body: reply.body !== undefined ? reply.body : JSON.stringify(reply.json ?? null),
    });
  }

  /** Intercepts the proxy and sets a synthetic session cookie so the page guard lets the app render. */
  async install(page: Page, baseURL: string): Promise<void> {
    await page.context().addCookies([{ name: "bc_session", value: SESSION_TOKEN, url: baseURL, httpOnly: true, sameSite: "Lax" }]);
    await page.route("**/api/proxy/**", (route) => this.handle(route));
  }

  callsTo(method: string, path: string): RecordedCall[] {
    return this.calls.filter((c) => c.method === method && c.path === path);
  }
}
