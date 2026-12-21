// SPDX-License-Identifier: Apache-2.0
import type {
  ApprovalOut,
  ArtifactOut,
  CaseOut,
  OracleSpec,
  ProjectOut,
  ReportOut,
  RunEventOut,
  RunOut,
  TestPlan,
} from "@/lib/api/types";

const NOW = "2026-12-01T10:00:00Z";
const LATER = "2099-01-01T00:00:00Z";

export function makeProject(overrides: Partial<ProjectOut> = {}): ProjectOut {
  return {
    id: "prj_demo",
    name: "Demo Shop",
    slug: "demo-shop",
    owner_id: "usr_owner",
    status: "ACTIVE",
    version: 3,
    policy_version: 2,
    created_at: NOW,
    my_role: "owner",
    policy: {
      default_profile: "local_trusted",
      allowed_profiles: ["local_trusted", "hardened"],
      external_provider_allowed: false,
      max_concurrent_runs: 2,
      budgets: { wall_seconds: 1800, max_candidates: 100, max_llm_calls: 20, max_tokens: 100000 },
      retention: { restricted_days: 7, sanitized_days: 30, metadata_days: 90 },
    },
    ...overrides,
  };
}

export function makeCase(overrides: Partial<CaseOut> = {}): CaseOut {
  return {
    id: "case_1",
    project_id: "prj_demo",
    title: "Shipped quantity exceeds ordered",
    category: "ui_api_data",
    state: "READY",
    data_mode: "synthetic_only",
    run_profile: "local_trusted",
    external_provider_allowed: false,
    budgets: { wall_seconds: 1800, max_candidates: 100, max_llm_calls: 20, max_tokens: 100000 },
    expected: { kind: "predicate", text: "shipped <= ordered" },
    observed: { kind: "text", text: "shipped 18 > ordered 15" },
    created_at: NOW,
    updated_at: NOW,
    created_by: "usr_owner",
    version: 1,
    artifact_count: 1,
    latest_run_id: null,
    latest_verdict: null,
    ...overrides,
  };
}

export function makeArtifact(overrides: Partial<ArtifactOut> = {}): ArtifactOut {
  return {
    id: "art_1",
    project_id: "prj_demo",
    role: "screenshot",
    status: "VALIDATED",
    media_type: "image/png",
    original_name: "order.png",
    bytes: 2048,
    sha256: "a".repeat(64),
    classification: "PROJECT_RESTRICTED",
    created_at: NOW,
    uploader_id: "usr_owner",
    scan: { findings_count: 0, finding_kinds: [], blocked_external: true, truncated: false, notes: [] },
    ...overrides,
  };
}

export function makeRun(overrides: Partial<RunOut> = {}): RunOut {
  return {
    id: "run_1",
    case_id: "case_1",
    project_id: "prj_demo",
    kind: "reproduce",
    status: "SEARCHING",
    workflow_id: "wf_1",
    created_by: "usr_owner",
    created_at: NOW,
    started_at: NOW,
    attempt_no: 1,
    version: 1,
    next_poll_seconds: 3600,
    progress: { stage: "reduce", done: 4, total: 10, message: "evaluating candidates" },
    budget: {
      wall_seconds_used: 120,
      wall_seconds_limit: 1800,
      candidate_runs: 4,
      candidate_limit: 100,
      llm_calls: 2,
      llm_call_limit: 20,
      tokens: 1000,
      token_limit: 100000,
    },
    verdict: null,
    ...overrides,
  };
}

export function makeEvent(seq: number, overrides: Partial<RunEventOut> = {}): RunEventOut {
  return {
    run_id: "run_1",
    seq,
    event_type: "stage_progress",
    occurred_at: NOW,
    stage: "reduce",
    payload: { message: `progress ${seq}` },
    ...overrides,
  };
}

export function makeApproval(overrides: Partial<ApprovalOut> = {}): ApprovalOut {
  return {
    id: "apr_1",
    project_id: "prj_demo",
    case_id: "case_1",
    run_id: null,
    approval_type: "LAUNCH_PLAN",
    status: "PENDING",
    scope_hash: "f".repeat(64),
    scope: {
      approval_type: "LAUNCH_PLAN",
      project_id: "prj_demo",
      case_id: "case_1",
      action: "launch_plan",
      spec_hash: "e".repeat(64),
      materials: ["plan:plan_1"],
      destinations: ["local sandbox"],
      expected_effect: "Run the approved oracle in a fresh sandbox",
    },
    reason: "Launch reproduction plan",
    requested_by: "svc_agent",
    created_at: NOW,
    expires_at: LATER,
    single_use: true,
    ...overrides,
  };
}

export function makeOracle(overrides: Partial<OracleSpec> = {}): OracleSpec {
  return {
    oracle_id: "oracle_shipments",
    repetitions: 3,
    requests: { order: { method: "GET", path: "/api/orders/{order_id}", service: "api" } },
    actions: [{ kind: "http", request: "order", save_as: "order" }],
    expected: [
      {
        kind: "compare",
        id: "shipped_le_ordered",
        left: { source: "response", ref: "order", path: "$.shipped" },
        operator: "le",
        right: { source: "response", ref: "order", path: "$.ordered" },
      },
    ],
    reference_failure: { category: "data_invariant", predicate: "shipped > ordered", stable_markers: ["E_OVERSHIP"] },
    negative_control: { fixture_ref: "fixtures/negative.json", description: "shipped equals ordered" },
    ...overrides,
  } as OracleSpec;
}

export function makePlan(overrides: Partial<TestPlan> = {}): TestPlan {
  return { plan_id: "plan_1", case_id: "case_1", oracle: makeOracle(), hypothesis_ids: ["hyp_1"], ...overrides };
}

export function makeReport(overrides: Partial<ReportOut> = {}): ReportOut {
  return {
    run_id: "run_1",
    case_id: "case_1",
    kind: "reproduce",
    status: "COMPLETED",
    verdict: "VERIFIED_REPRODUCTION",
    root_cause: "HYPOTHESIS",
    fix_verdict: "NOT_TESTED",
    export_gate: "PASSED",
    summary: "Overshipment reproduced with 3 synthetic rows.",
    verification: {
      verdict: "VERIFIED_REPRODUCTION",
      matched_replays: 3,
      total_replays: 3,
      negative_control: "PASS",
      match_rate: 1,
      outcomes: ["MATCHED_FAILURE", "MATCHED_FAILURE", "MATCHED_FAILURE"],
      reasons: [],
    },
    limitations: ["Only the orders service was started."],
    evidence_refs: ["art_1#page=1"],
    ...overrides,
  };
}
