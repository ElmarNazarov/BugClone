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
  type ExperimentOut,
  type FixProposalRecord,
  type MeOut,
  type ProjectOut,
  type RunOut,
} from "@/lib/api/types";
import { makeApproval, makeArtifact, makeCase, makeOracle, makePlan, makeProject, makeRun } from "@/test/fixtures";

export const PROJECT_ID = "prj_e2e";
export const CASE_ID = "case_e2e";
export const PLAN_APPROVAL_ID = "apr_plan_e2e";
export const RUN_ID = "run_e2e";
export const CAPSULE_ID = "cap_e2e";
export const CAPSULE_ARTIFACT_ID = "art_cap_e2e";
export const EXPERIMENT_ID = "exp_e2e";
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
  private readonly handlers: Array<[string, RegExp, Handler]>;

  constructor(private readonly scenario: Scenario = {}) {
    this.caseRecord = scenario.caseExists || scenario.runActive ? this.makeCase({ title: "Checkout total doubles the discount" }) : null;
    if (scenario.runActive) {
      this.runs = [makeRun({ id: RUN_ID, case_id: CASE_ID, project_id: PROJECT_ID, status: "SEARCHING", created_by: this.me.id })];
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
      },
    };
    this.handlers = this.routes();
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

  private proposal(): FixProposalRecord {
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
      ["GET", /^cases\/case_e2e\/approvals$/, () => pageOf([this.approval])],
      ["GET", /^cases\/case_e2e\/runs$/, () => pageOf(this.runs)],
      ["GET", /^cases\/case_e2e\/experiments$/, () => pageOf([this.experiment()])],
      ["GET", /^cases\/case_e2e\/fix-proposals$/, () => pageOf([this.proposal()])],
      ["GET", /^cases\/case_e2e\/visual-comparison$/, () => notFound("visual comparison")],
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
      ["GET", /^runs\/run_e2e\/events$/, (_m, request) => (request.headers()["accept"]?.includes("text/event-stream") ? notFound("event stream") : pageOf([]))],
      ["GET", /^runs\/[^/]+\/(datasets|report)$/, () => notFound("run output")],
      ["GET", /^runs\/[^/]+\/oracle-results$/, () => pageOf([])],
      ["GET", /^capsules\/cap_e2e$/, () => ({ json: this.capsule })],
      ["GET", /^capsules\/cap_e2e\/manifest$/, () => ({ json: this.capsule.manifest })],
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
      // the synthetic video has no media bytes: the player shows its own error state
      ["GET", /^artifacts\/art_vid_e2e\/download$/, () => notFound("video bytes")],
      ["GET", /^experiments\/exp_e2e$/, () => ({ json: this.experiment() })],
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
