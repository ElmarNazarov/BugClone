// SPDX-License-Identifier: Apache-2.0
/** Every REST endpoint of guide §7: method, path, body, idempotency key and decoded result. */
import { describe, expect, it } from "vitest";
import { BugCloneClient } from "../src/index.js";
import { API, BASE, FakeFetch, NOW, P, json, makeClient } from "./helpers.js";

type Call = (c: BugCloneClient) => Promise<unknown>;

interface Case {
  name: string;
  call: Call;
  method: string;
  path: string;
  status?: number;
  reply?: unknown;
  body?: Record<string, unknown> | null;
  query?: Record<string, string>;
  /** Body carries `idempotency_key` mirrored from the header. */
  keyInBody?: boolean;
  /** The decoded result when it differs from `reply` (e.g. a resolved link). */
  expected?: unknown;
}

const finding = {
  id: "f1",
  campaign_id: "cm1",
  fingerprint: "fp",
  status: "VERIFIED_DEFECT",
  expected: "a",
  actual: "b",
  occurrence_count: 1,
  confidence: "verified",
};
const invariant = {
  id: "i1",
  project_id: "p1",
  invariant_id: "inv",
  version: 1,
  spec: { invariant_id: "inv", version: 1, provenance: "USER_APPROVED", scope: "store" },
  review_status: "PENDING_REVIEW",
  created_by: "u1",
  created_at: NOW,
};
const schedule = {
  id: "sc1",
  project_id: "p1",
  cron: "0 3 * * *",
  spec: { project_id: "p1", source_ref: "s1" },
  severity_threshold: "high",
  enabled: true,
  approval_status: "PENDING",
  created_at: NOW,
};
const worker = { id: "w1", pool: "local", kind: "runner", state: "healthy", heartbeat_age_seconds: 1 };
const manifest = { kind: "app", name: "fastapi-postgres", version: "1.0.0" };
const source = { id: "s1", project_id: "p1", kind: "git_revision", commit_sha: "a".repeat(40), created_at: NOW };
const experiment = { id: "e1", case_id: "c1", status: "QUEUED", created_at: NOW };
const proposal = { id: "fp1", case_id: "c1", run_id: "r1", status: "PENDING", max_context_files: 5 };
const integration = { project_id: "p1", provider: "github", enabled: true, has_secret: true, settings: {} };
const publication = {
  id: "pub1",
  project_id: "p1",
  provider: "github",
  kind: "issue_comment",
  destination: "acme/shop#7",
  status: "AWAITING_APPROVAL",
  approval_id: "ap1",
  spec_hash: "sha256:01",
  run_id: "r1",
  created_at: NOW,
};

const signingKey = {
  key_id: `sha256:${"1".repeat(64)}`,
  algorithm: "ed25519",
  public_key_pem: "-----BEGIN PUBLIC KEY-----\nMCowBQYDK2VwAyEA\n-----END PUBLIC KEY-----\n",
  fingerprint_sha256: "1".repeat(64),
};
const conflict = {
  id: "cf1",
  fingerprint: "sha256:cf",
  kind: "status_mismatch",
  severity: "strong",
  subject: "order status",
  summary: "the screenshot shows shipped, the API answered pending",
  resolved: false,
};
const timeline = { case_id: "c1", status: "NOT_BUILT", timeline: null, reason: null };
const handoff = {
  finding_id: "f1",
  case_id: "c9",
  run_id: null,
  approval_id: "ap4",
  status: "WAITING_APPROVAL",
  deduplicated: false,
  plan_id: "pl1",
  finding: { ...finding, case_id: "c9" },
};

const CASES: Case[] = [
  { name: "healthz", call: (c) => c.healthz(), method: "GET", path: "/healthz", reply: { status: "ok" } },
  { name: "me", call: (c) => c.me(), method: "GET", path: "/api/v1/me", reply: { id: "u1", kind: "user" } },
  {
    name: "createToken",
    call: (c) => c.createToken({ name: "ci", scopes: ["run:read"] }),
    method: "POST",
    path: "/api/v1/tokens",
    status: 201,
    reply: { id: "t1", principal_id: "u1", name: "ci", scopes: [], expires_at: NOW, token: "x" },
    body: { name: "ci", scopes: ["run:read"] },
  },
  {
    name: "listTokens",
    call: (c) => c.listTokens({ limit: 10 }),
    method: "GET",
    path: "/api/v1/tokens",
    reply: { items: [], next_cursor: null },
    query: { limit: "10" },
  },
  { name: "revokeToken", call: (c) => c.revokeToken("t1"), method: "DELETE", path: "/api/v1/tokens/t1", status: 204 },
  {
    name: "createProject",
    call: (c) => c.createProject({ name: "demo", profile: "local_trusted" }),
    method: "POST",
    path: "/api/v1/projects",
    status: 201,
    reply: P.project,
    body: { name: "demo", profile: "local_trusted" },
  },
  {
    name: "listProjects",
    call: (c) => c.listProjects({ limit: 10, cursor: "n1" }),
    method: "GET",
    path: "/api/v1/projects",
    reply: P.page(P.project),
    query: { limit: "10", cursor: "n1" },
  },
  { name: "getProject", call: (c) => c.getProject("p1"), method: "GET", path: "/api/v1/projects/p1", reply: P.project },
  {
    name: "updateProject",
    call: (c) => c.updateProject("p1", { name: "renamed" }, { version: 3 }),
    method: "PATCH",
    path: "/api/v1/projects/p1",
    reply: P.project,
    body: { name: "renamed" },
  },
  {
    name: "runRetention",
    call: (c) => c.runRetention("p1", { dryRun: true }),
    method: "POST",
    path: "/api/v1/projects/p1/retention-runs",
    reply: { project_id: "p1", dry_run: true, started_at: NOW, finished_at: NOW, artifacts_deleted: 0 },
    body: { dry_run: true },
  },
  {
    name: "deleteProject",
    call: (c) => c.deleteProject("p1"),
    method: "DELETE",
    path: "/api/v1/projects/p1",
    status: 202,
    reply: { ...P.approval, approval_type: "DELETE_PROJECT" },
  },
  {
    name: "setMember",
    call: (c) => c.setMember("p1", { principal_id: "u2", role: "developer" }),
    method: "POST",
    path: "/api/v1/projects/p1/members",
    reply: { principal_id: "u2", role: "developer" },
    body: { principal_id: "u2", role: "developer" },
  },
  {
    name: "listMembers",
    call: (c) => c.listMembers("p1"),
    method: "GET",
    path: "/api/v1/projects/p1/members",
    reply: [],
  },
  {
    name: "removeMember",
    call: (c) => c.removeMember("p1", "u2"),
    method: "DELETE",
    path: "/api/v1/projects/p1/members/u2",
    status: 204,
  },
  {
    name: "createSource",
    call: (c) => c.createSource("p1", { kind: "git_revision", repo_path: "/repo", commit: "a".repeat(40) }),
    method: "POST",
    path: "/api/v1/projects/p1/sources",
    status: 201,
    reply: source,
    body: { kind: "git_revision", repo_path: "/repo", commit: "a".repeat(40) },
  },
  {
    name: "listSources",
    call: (c) => c.listSources("p1"),
    method: "GET",
    path: "/api/v1/projects/p1/sources",
    reply: P.page(source),
  },
  { name: "getSource", call: (c) => c.getSource("s1"), method: "GET", path: "/api/v1/sources/s1", reply: source },
  {
    name: "getMaskedArtifactView",
    call: (c) => c.getMaskedArtifactView("a1"),
    method: "GET",
    path: "/api/v1/artifacts/a1/masked-view",
    reply: {
      artifact_id: "a1",
      project_id: "p1",
      role: "viewer",
      max_visible_level: "public",
      mask: "redact",
      content: { orders: [{ id: 1, email: "[masked]" }] },
      masked_fields: [{ table: "orders", column: "email", level: "pii", values_masked: 1 }],
      truncated: false,
    },
  },
  {
    name: "getArtifact",
    call: (c) => c.getArtifact("a1"),
    method: "GET",
    path: "/api/v1/artifacts/a1",
    reply: P.artifact,
  },
  {
    name: "createDownloadLink",
    call: (c) => c.createDownloadLink("a1"),
    method: "POST",
    path: "/api/v1/artifacts/a1/download-link",
    reply: { url: "/api/v1/artifacts/a1/download?token=x", expires_at: NOW },
    expected: { url: `${BASE}/api/v1/artifacts/a1/download?token=x`, expires_at: NOW },
  },
  {
    name: "listProjectArtifacts",
    call: (c) =>
      c.listProjectArtifacts("p1", { role: "screenshot", status: "VALIDATED", classification: "PROJECT_RESTRICTED" }),
    method: "GET",
    path: "/api/v1/projects/p1/artifacts",
    reply: P.page(P.artifact),
    query: { role: "screenshot", status: "VALIDATED", classification: "PROJECT_RESTRICTED" },
  },
  {
    name: "createCase",
    call: (c) =>
      c.createCase("p1", { title: "Overshipment", expected: { kind: "predicate", text: "shipped <= ordered" } }),
    method: "POST",
    path: "/api/v1/projects/p1/cases",
    status: 201,
    reply: P.case,
    body: { title: "Overshipment", expected: { kind: "predicate", text: "shipped <= ordered" } },
    keyInBody: true,
  },
  {
    name: "listCases",
    call: (c) => c.listCases("p1", { state: "READY" }),
    method: "GET",
    path: "/api/v1/projects/p1/cases",
    reply: P.page(P.case),
    query: { state: "READY" },
  },
  { name: "getCase", call: (c) => c.getCase("c1"), method: "GET", path: "/api/v1/cases/c1", reply: P.case },
  {
    name: "updateCase",
    call: (c) => c.updateCase("c1", { title: "New", expected_version: 1 }),
    method: "PATCH",
    path: "/api/v1/cases/c1",
    reply: P.case,
    body: { title: "New", expected_version: 1 },
  },
  {
    name: "deleteCase",
    call: (c) => c.deleteCase("c1"),
    method: "DELETE",
    path: "/api/v1/cases/c1",
    status: 202,
    reply: { ...P.approval, approval_type: "DELETE_CASE" },
  },
  {
    name: "attachArtifact",
    call: (c) => c.attachArtifact("c1", { artifact_id: "a1", role: "screenshot" }),
    method: "POST",
    path: "/api/v1/cases/c1/artifacts",
    status: 201,
    reply: { case_id: "c1", artifact: P.artifact, role: "screenshot" },
    body: { artifact_id: "a1", role: "screenshot" },
  },
  {
    name: "listCaseArtifacts",
    call: (c) => c.listCaseArtifacts("c1", { limit: 2, cursor: "k" }),
    method: "GET",
    path: "/api/v1/cases/c1/artifacts",
    reply: { items: [], next_cursor: null },
    query: { limit: "2", cursor: "k" },
  },
  {
    name: "analyzeCase",
    call: (c) => c.analyzeCase("c1"),
    method: "POST",
    path: "/api/v1/cases/c1/analyze",
    reply: { case_id: "c1" },
  },
  {
    name: "listConflicts",
    call: (c) => c.listConflicts("c1", { unresolvedOnly: true }),
    method: "GET",
    path: "/api/v1/cases/c1/analysis",
    reply: { case_id: "c1", conflicts: [conflict, { ...conflict, id: "cf2", resolved: true }] },
    expected: [conflict],
  },
  {
    name: "resolveConflict",
    call: (c) => c.resolveConflict("c1", "cf1", { trusted: "visual", note: "the screenshot is newer" }),
    method: "POST",
    path: "/api/v1/cases/c1/conflicts/cf1/resolution",
    status: 201,
    reply: { id: "res1", case_id: "c1", conflict_id: "cf1", trusted: "visual", author: "u1", created_at: NOW },
    body: { trusted: "visual", note: "the screenshot is newer" },
    keyInBody: true,
  },
  {
    name: "getAnalysis",
    call: (c) => c.getAnalysis("c1"),
    method: "GET",
    path: "/api/v1/cases/c1/analysis",
    reply: { case_id: "c1" },
  },
  {
    name: "listObservations",
    call: (c) => c.listObservations("c1"),
    method: "GET",
    path: "/api/v1/cases/c1/observations",
    reply: P.page(),
  },
  {
    name: "listHypotheses",
    call: (c) => c.listHypotheses("c1"),
    method: "GET",
    path: "/api/v1/cases/c1/hypotheses",
    reply: P.page(),
  },
  {
    name: "submitPlan",
    call: (c) => c.submitPlan("c1", { plan: { plan_id: "pl1", case_id: "c1" } as never }),
    method: "POST",
    path: "/api/v1/cases/c1/plans",
    reply: { case_id: "c1" },
    body: { plan: { plan_id: "pl1", case_id: "c1" } },
  },
  {
    name: "startRun",
    call: (c) => c.startRun("c1", { data_mode: "synthetic_only" }),
    method: "POST",
    path: "/api/v1/cases/c1/runs",
    status: 202,
    reply: P.run,
    body: { data_mode: "synthetic_only" },
    keyInBody: true,
  },
  { name: "getRun", call: (c) => c.getRun("r1"), method: "GET", path: "/api/v1/runs/r1", reply: P.run },
  { name: "listRuns", call: (c) => c.listRuns("c1"), method: "GET", path: "/api/v1/cases/c1/runs", reply: [P.run] },
  {
    name: "listRunEvents",
    call: (c) => c.listRunEvents("r1", { after: 4, limit: 500 }),
    method: "GET",
    path: "/api/v1/runs/r1/events",
    reply: { items: [P.event(5)], next_cursor: null },
    query: { after: "4", limit: "500" },
  },
  {
    name: "listProjectRuns",
    call: (c) => c.listProjectRuns("p1", { status: "COMPLETED", kind: "verify_fix", limit: 5 }),
    method: "GET",
    path: "/api/v1/projects/p1/runs",
    reply: P.page(P.run),
    query: { status: "COMPLETED", kind: "verify_fix", limit: "5" },
  },
  { name: "cancelRun", call: (c) => c.cancelRun("r1"), method: "POST", path: "/api/v1/runs/r1/cancel", reply: P.run },
  {
    name: "resumeRun",
    call: (c) => c.resumeRun("r1", "uploaded the missing HAR"),
    method: "POST",
    path: "/api/v1/runs/r1/resume",
    status: 202,
    reply: { ...P.run, status: "WAITING_INPUT" },
    body: { reason: "uploaded the missing HAR" },
  },
  {
    name: "retryRun",
    call: (c) => c.retryRun("r1", "flaky infra"),
    method: "POST",
    path: "/api/v1/runs/r1/retry",
    status: 202,
    reply: P.run,
    body: { reason: "flaky infra" },
    keyInBody: true,
  },
  {
    name: "getRunDatasets",
    call: (c) => c.getRunDatasets("r1"),
    method: "GET",
    path: "/api/v1/runs/r1/datasets",
    reply: { run_id: "r1" },
  },
  {
    name: "listOracleResults",
    call: (c) => c.listOracleResults("r1"),
    method: "GET",
    path: "/api/v1/runs/r1/oracle-results",
    reply: P.page(),
  },
  {
    name: "getReport",
    call: (c) => c.getReport("r1"),
    method: "GET",
    path: "/api/v1/runs/r1/report",
    reply: { run_id: "r1", verdict: "VERIFIED_REPRODUCTION" },
  },
  {
    name: "listCaseApprovals",
    call: (c) => c.listCaseApprovals("c1", { limit: 10, status: "PENDING", approvalType: "EXPORT_CAPSULE" }),
    method: "GET",
    path: "/api/v1/cases/c1/approvals",
    reply: [P.approval],
    query: { limit: "10", status: "PENDING", approval_type: "EXPORT_CAPSULE" },
  },
  {
    name: "listProjectApprovals",
    call: (c) => c.listProjectApprovals("p1", { status: "PENDING", approvalType: "LAUNCH_PLAN" }),
    method: "GET",
    path: "/api/v1/projects/p1/approvals",
    reply: P.page(P.approval),
    query: { status: "PENDING", approval_type: "LAUNCH_PLAN" },
  },
  {
    name: "getApproval",
    call: (c) => c.getApproval("ap1"),
    method: "GET",
    path: "/api/v1/approvals/ap1",
    reply: P.approval,
  },
  {
    name: "decideApproval",
    call: (c) => c.decideApproval("ap1", { decision: "approve", reviewed_scope_hash: "sha256:abc" }),
    method: "POST",
    path: "/api/v1/approvals/ap1/decide",
    reply: { ...P.approval, status: "APPROVED" },
    body: { decision: "approve", reviewed_scope_hash: "sha256:abc" },
  },
  {
    name: "requestCapsule",
    call: (c) => c.requestCapsule("r1", { variant: "SOURCE_REFERENCE" }),
    method: "POST",
    path: "/api/v1/runs/r1/capsules",
    status: 202,
    reply: P.capsule,
    body: { variant: "SOURCE_REFERENCE" },
    keyInBody: true,
  },
  {
    name: "getCapsule",
    call: (c) => c.getCapsule("cap1"),
    method: "GET",
    path: "/api/v1/capsules/cap1",
    reply: P.capsule,
  },
  {
    name: "getCapsuleManifest",
    call: (c) => c.getCapsuleManifest("cap1"),
    method: "GET",
    path: "/api/v1/capsules/cap1/manifest",
    reply: { manifest_hash: "sha256:9f", manifest: { schema_version: "bugclone.capsule.v1", capsule_id: "cap1" } },
  },
  {
    name: "getSigningKey",
    call: (c) => c.getSigningKey(),
    method: "GET",
    path: "/api/v1/capsules/signing-key",
    reply: signingKey,
  },
  {
    name: "replayCapsule",
    call: (c) => c.replayCapsule("cap1", { repetitions: 5 }),
    method: "POST",
    path: "/api/v1/capsules/cap1/replays",
    status: 202,
    reply: { ...P.run, kind: "replay" },
    body: { repetitions: 5 },
    keyInBody: true,
  },
  {
    name: "verifyFix",
    call: (c) => c.verifyFix("cap1", "s2"),
    method: "POST",
    path: "/api/v1/capsules/cap1/verify-fix",
    status: 202,
    reply: { ...P.run, kind: "verify_fix" },
    body: { source_id: "s2" },
    keyInBody: true,
  },
  {
    name: "importGithubIssue",
    call: (c) => c.importGithubIssue({ project_id: "p1", repo: "acme/app", issue_number: 12 }),
    method: "POST",
    path: "/api/v1/integrations/github/issues/import",
    status: 201,
    reply: P.case,
    body: { project_id: "p1", repo: "acme/app", issue_number: 12 },
    keyInBody: true,
  },
  {
    name: "publishGithubIssue",
    call: (c) => c.publishGithubIssue({ run_id: "r1", repo: "acme/app", issue_number: 12 }),
    method: "POST",
    path: "/api/v1/integrations/github/issues/publish",
    status: 202,
    reply: { ...P.approval, approval_type: "PUBLISH_ISSUE" },
    body: { run_id: "r1", repo: "acme/app", issue_number: 12 },
    keyInBody: true,
  },
  {
    name: "configureIntegration",
    call: (c) => c.configureIntegration("p1", "github", { enabled: true, secret_ref: "env:GITHUB_TOKEN" }),
    method: "PUT",
    path: "/api/v1/projects/p1/integrations/github",
    reply: { project_id: "p1", provider: "github", enabled: true },
    body: { enabled: true, secret_ref: "env:GITHUB_TOKEN" },
  },
  {
    name: "testIntegration",
    call: (c) => c.testIntegration("p1", "github"),
    method: "POST",
    path: "/api/v1/projects/p1/integrations/github/test",
    reply: { provider: "github", ok: true, detail: "ok" },
  },
  { name: "listWorkers", call: (c) => c.listWorkers(), method: "GET", path: "/api/v1/admin/workers", reply: [worker] },
  {
    name: "listWorkerPools",
    call: (c) => c.listWorkerPools(),
    method: "GET",
    path: "/api/v1/worker-pools",
    reply: [{ pool_id: "local", workers: [worker] }],
  },
  {
    name: "getWorkerPoolHealth",
    call: (c) => c.getWorkerPoolHealth("local"),
    method: "GET",
    path: "/api/v1/worker-pools/local/health",
    reply: { pool_id: "local", workers: [worker] },
  },
  {
    name: "listAuditEvents",
    call: (c) => c.listAuditEvents("p1", { limit: 5 }),
    method: "GET",
    path: "/api/v1/projects/p1/audit",
    reply: P.page(),
    query: { limit: "5" },
  },
  {
    name: "createAuditExport",
    call: (c) => c.createAuditExport("p1", { since: "2026-12-01T00:00:00Z" }),
    method: "POST",
    path: "/api/v1/projects/p1/audit-exports",
    status: 202,
    reply: { id: "x1", status: "QUEUED" },
    body: { since: "2026-12-01T00:00:00Z" },
  },
  {
    name: "getCapabilities",
    call: (c) => c.getCapabilities(),
    method: "GET",
    path: "/api/v1/capabilities",
    reply: { tool_version: "0.9.0", components: [] },
  },
  {
    name: "listAdapters",
    call: (c) => c.listAdapters(),
    method: "GET",
    path: "/api/v1/adapters",
    reply: [{ manifest, installed: true }],
  },
  {
    name: "validateAdapter",
    call: (c) => c.validateAdapter(manifest as never, { projectId: "p1" }),
    method: "POST",
    path: "/api/v1/adapters/validate",
    status: 202,
    reply: { manifest, level: "supported", trust_verdict: "approval_required", approval_id: "ap7" },
    body: { manifest },
    query: { project_id: "p1" },
  },
  {
    name: "createExperiment",
    call: (c) => c.createExperiment("c1", { kind: "cross_browser", browsers: ["firefox"] }),
    method: "POST",
    path: "/api/v1/cases/c1/experiments",
    status: 202,
    reply: experiment,
    body: { kind: "cross_browser", browsers: ["firefox"] },
    keyInBody: true,
  },
  {
    name: "createExperiment (typed fault)",
    call: (c) =>
      c.createExperiment("c1", {
        kind: "fault_injection",
        attempts: 3,
        fault: { target_service: "api", scenarios: [{ kind: "delay", delay_ms: 250 }] },
      }),
    method: "POST",
    path: "/api/v1/cases/c1/experiments",
    status: 202,
    reply: experiment,
    body: { kind: "fault_injection", attempts: 3, fault: { target_service: "api" } },
    keyInBody: true,
  },
  {
    name: "createExperiment (version variants)",
    call: (c) =>
      c.createExperiment("c1", {
        kind: "version_variant",
        variants: ["api=registry.example.test/shop/api:1.4.2"],
        baseline_ref: `commit:${"a".repeat(40)}`,
      }),
    method: "POST",
    path: "/api/v1/cases/c1/experiments",
    status: 202,
    reply: experiment,
    body: { kind: "version_variant", variants: ["api=registry.example.test/shop/api:1.4.2"] },
    keyInBody: true,
  },
  {
    name: "listExperiments",
    call: (c) => c.listExperiments("c1", { status: "QUEUED" }),
    method: "GET",
    path: "/api/v1/cases/c1/experiments",
    reply: P.page(experiment),
    query: { status: "QUEUED" },
  },
  {
    name: "getExperiment",
    call: (c) => c.getExperiment("e1"),
    method: "GET",
    path: "/api/v1/experiments/e1",
    reply: experiment,
  },
  {
    name: "cancelExperiment",
    call: (c) => c.cancelExperiment("e1"),
    method: "POST",
    path: "/api/v1/experiments/e1/cancel",
    reply: { ...experiment, status: "CANCELLING" },
  },
  {
    name: "getVisualComparison",
    call: (c) => c.getVisualComparison("c1", { expected: "a1", actual: "a2", masks: [[0, 0, 0.5, 0.5]], threshold: 8 }),
    method: "GET",
    path: "/api/v1/cases/c1/visual-comparison",
    reply: { case_id: "c1", conclusion: "SAME" },
    query: { expected: "a1", actual: "a2", mask: "0,0,0.5,0.5", threshold: "8" },
  },
  {
    name: "getVisualTimeline",
    call: (c) => c.getVisualTimeline("c1"),
    method: "GET",
    path: "/api/v1/cases/c1/visual-timeline",
    reply: timeline,
  },
  {
    name: "groundVisual",
    call: (c) => c.groundVisual("c1", { text: "Shipped", frame_id: "fr1" }),
    method: "POST",
    path: "/api/v1/cases/c1/visual-timeline/ground",
    reply: { case_id: "c1", status: "FOUND", query: { text: "Shipped", frame_id: "fr1" }, matches: [] },
    body: { text: "Shipped", frame_id: "fr1" },
  },
  {
    name: "correctVisualObservation",
    call: (c) => c.correctVisualObservation("c1", { observation_id: "ob1", action: "replace_text", text: "Paid" }),
    method: "POST",
    path: "/api/v1/cases/c1/visual-timeline/corrections",
    reply: { ...timeline, status: "READY" },
    body: { observation_id: "ob1", action: "replace_text", text: "Paid" },
    keyInBody: true,
  },
  {
    name: "createVisualOverlays",
    call: (c) => c.createVisualOverlays("c1", { frame_ids: ["fr1"], masks: [[0, 0, 0.2, 0.1]] }),
    method: "POST",
    path: "/api/v1/cases/c1/visual-timeline/overlays",
    reply: { case_id: "c1", overlays: [], differences: [], notes: [] },
    body: { frame_ids: ["fr1"], masks: [[0, 0, 0.2, 0.1]] },
    keyInBody: true,
  },
  {
    name: "createFixProposal",
    call: (c) => c.createFixProposal("c1", "r1"),
    method: "POST",
    path: "/api/v1/cases/c1/fix-proposals",
    status: 202,
    reply: proposal,
    body: { run_id: "r1" },
    keyInBody: true,
  },
  {
    name: "listFixProposals",
    call: (c) => c.listFixProposals("c1", { status: "proposed" }),
    method: "GET",
    path: "/api/v1/cases/c1/fix-proposals",
    reply: P.page(proposal),
    query: { status: "PROPOSED" },
  },
  {
    name: "getFixProposal",
    call: (c) => c.getFixProposal("fp1"),
    method: "GET",
    path: "/api/v1/fix-proposals/fp1",
    reply: proposal,
  },
  {
    name: "rejectFixProposal",
    call: (c) => c.rejectFixProposal("fp1"),
    method: "POST",
    path: "/api/v1/fix-proposals/fp1/reject",
    reply: { ...proposal, status: "REJECTED" },
  },
  {
    name: "requestFixPullRequest",
    call: (c) => c.requestFixPullRequest("fp1", { repo: "acme/shop", base: "main", head_branch: "bugclone/fix" }),
    method: "POST",
    path: "/api/v1/fix-proposals/fp1/pull-request",
    status: 202,
    reply: { ...P.approval, approval_type: "CREATE_PULL_REQUEST" },
    body: { repo: "acme/shop", base: "main", head_branch: "bugclone/fix" },
    keyInBody: true,
  },
  {
    name: "listIntegrations",
    call: (c) => c.listIntegrations("p1"),
    method: "GET",
    path: "/api/v1/projects/p1/integrations",
    reply: [integration],
  },
  {
    name: "getIntegration",
    call: (c) => c.getIntegration("p1", "github"),
    method: "GET",
    path: "/api/v1/projects/p1/integrations/github",
    reply: integration,
  },
  {
    name: "deleteIntegration",
    call: (c) => c.deleteIntegration("p1", "github"),
    method: "DELETE",
    path: "/api/v1/projects/p1/integrations/github",
    status: 204,
  },
  {
    name: "publishReport",
    call: (c) =>
      c.publishReport("p1", "github", {
        run_id: "r1",
        target: { kind: "check_run", repo: "acme/shop", head_sha: "a".repeat(40) },
      }),
    method: "POST",
    path: "/api/v1/projects/p1/integrations/github/publish",
    status: 202,
    reply: { ...P.approval, approval_type: "PUBLISH_CHECK_RUN" },
    body: { run_id: "r1", target: { kind: "check_run", repo: "acme/shop", head_sha: "a".repeat(40) } },
    keyInBody: true,
  },
  {
    name: "listPublications",
    call: (c) => c.listPublications("p1", { status: "awaiting_approval", limit: 3 }),
    method: "GET",
    path: "/api/v1/projects/p1/publications",
    reply: P.page(publication),
    query: { status: "AWAITING_APPROVAL", limit: "3" },
  },
  {
    name: "getPublication",
    call: (c) => c.getPublication("pub1"),
    method: "GET",
    path: "/api/v1/publications/pub1",
    reply: publication,
  },
  {
    name: "createCampaign",
    call: (c) => c.createCampaign("p1", { project_id: "p1", source_ref: "s1" } as never),
    method: "POST",
    path: "/api/v1/projects/p1/discovery/campaigns",
    status: 202,
    reply: P.campaign,
    body: { spec: { project_id: "p1", source_ref: "s1" } },
    keyInBody: true,
  },
  {
    name: "listCampaigns",
    call: (c) => c.listCampaigns("p1", { status: "WAITING_APPROVAL" }),
    method: "GET",
    path: "/api/v1/projects/p1/discovery/campaigns",
    reply: P.page(P.campaign),
    query: { status: "WAITING_APPROVAL" },
  },
  {
    name: "getCampaign",
    call: (c) => c.getCampaign("cm1"),
    method: "GET",
    path: "/api/v1/discovery/campaigns/cm1",
    reply: P.campaign,
  },
  {
    name: "pauseCampaign",
    call: (c) => c.pauseCampaign("cm1"),
    method: "POST",
    path: "/api/v1/discovery/campaigns/cm1/pause",
    reply: { ...P.campaign, status: "PAUSED" },
  },
  {
    name: "resumeCampaign",
    call: (c) => c.resumeCampaign("cm1"),
    method: "POST",
    path: "/api/v1/discovery/campaigns/cm1/resume",
    reply: P.campaign,
  },
  {
    name: "cancelCampaign",
    call: (c) => c.cancelCampaign("cm1"),
    method: "POST",
    path: "/api/v1/discovery/campaigns/cm1/cancel",
    reply: { ...P.campaign, status: "CANCELLING" },
  },
  {
    name: "getCampaignCoverage",
    call: (c) => c.getCampaignCoverage("cm1"),
    method: "GET",
    path: "/api/v1/discovery/campaigns/cm1/coverage",
    reply: { campaign_id: "cm1" },
  },
  {
    name: "listCampaignFindings",
    call: (c) => c.listCampaignFindings("cm1", { status: "CANDIDATE", severity: "high" }),
    method: "GET",
    path: "/api/v1/discovery/campaigns/cm1/findings",
    reply: P.page(finding),
    query: { status: "CANDIDATE", severity: "high" },
  },
  {
    name: "getFinding",
    call: (c) => c.getFinding("f1"),
    method: "GET",
    path: "/api/v1/discovery/findings/f1",
    reply: finding,
  },
  {
    name: "reviewFinding",
    call: (c) => c.reviewFinding("f1", { decision: "confirm_rule" }),
    method: "POST",
    path: "/api/v1/discovery/findings/f1/review",
    reply: finding,
    body: { decision: "confirm_rule" },
  },
  {
    name: "reproduceFinding",
    call: (c) => c.reproduceFinding("f1"),
    method: "POST",
    path: "/api/v1/discovery/findings/f1/reproduce",
    status: 202,
    reply: handoff,
    body: {},
    keyInBody: true,
  },
  {
    name: "listInvariants",
    call: (c) => c.listInvariants("p1", { reviewStatus: "APPROVED", invariantId: "inv" }),
    method: "GET",
    path: "/api/v1/projects/p1/invariants",
    reply: P.page(invariant),
    query: { review_status: "APPROVED", invariant_id: "inv" },
  },
  {
    name: "createInvariant",
    call: (c) => c.createInvariant("p1", { spec: invariant.spec as never }),
    method: "POST",
    path: "/api/v1/projects/p1/invariants",
    status: 201,
    reply: invariant,
    body: { spec: invariant.spec },
  },
  {
    name: "listSchedules",
    call: (c) => c.listSchedules("p1"),
    method: "GET",
    path: "/api/v1/projects/p1/discovery/schedules",
    reply: P.page(schedule),
  },
  {
    name: "createSchedule",
    call: (c) => c.createSchedule("p1", { cron: "0 3 * * *", spec: schedule.spec as never }),
    method: "POST",
    path: "/api/v1/projects/p1/discovery/schedules",
    status: 201,
    reply: schedule,
    body: { cron: "0 3 * * *", spec: schedule.spec },
  },
];

/** Methods covered by dedicated tests (streaming, polling, files, helpers). */
const SPECIAL = new Set([
  "constructor",
  "toString",
  "paginate",
  "collect",
  "verifyCapsuleSignature",
  "readyz",
  "uploadArtifact",
  "downloadArtifact",
  "downloadArtifactPrefix",
  "downloadArtifactTo",
  "downloadCapsule",
  "attach",
  "streamEvents",
  "events",
  "waitForRun",
  "waitForCapsule",
  "waitForCampaign",
  "waitForExperiment",
  "waitForFixProposal",
  "deliverWebhook",
]);

describe("REST endpoints (guide §7)", () => {
  it.each(CASES)("[FR-40] $name → $method $path", async (spec) => {
    const fake = new FakeFetch();
    const status = spec.status ?? 200;
    fake.on(
      spec.method,
      spec.path,
      spec.reply === undefined ? new Response(null, { status }) : json(spec.reply, status),
    );
    const client = makeClient(fake);
    const result = await spec.call(client);
    expect(fake.calls).toHaveLength(1);
    const call = fake.calls[0]!;
    expect(call.method).toBe(spec.method);
    expect(`${call.url.origin}${call.url.pathname}`).toBe(`${BASE}${spec.path}`);
    expect(call.headers.get("authorization")).toBe("Bearer t-test");
    expect(call.headers.get("x-request-id")).toMatch(/^[0-9a-f-]{36}$/u);
    for (const [key, value] of Object.entries(spec.query ?? {})) expect(call.url.searchParams.get(key)).toBe(value);
    if (["POST", "PUT", "PATCH", "DELETE"].includes(spec.method)) {
      expect(call.headers.get("idempotency-key")).toMatch(/^[0-9a-f-]{36}$/u);
    } else {
      expect(call.headers.get("idempotency-key")).toBeNull();
    }
    if (spec.body !== undefined && spec.body !== null) {
      const sent = JSON.parse(call.body) as Record<string, unknown>;
      expect(sent).toMatchObject(spec.body);
      if (spec.keyInBody) expect(sent["idempotency_key"]).toBe(call.headers.get("idempotency-key"));
      else expect(sent).not.toHaveProperty("idempotency_key");
      expect(call.headers.get("content-type")).toBe("application/json");
    }
    if (spec.expected !== undefined) expect(result).toEqual(spec.expected);
    else if (spec.reply === undefined) expect(result).toBeUndefined();
    else if (Array.isArray(spec.reply) && !Array.isArray(result)) {
      // A bare JSON array is accepted where the contract says Page[T].
      expect(result).toEqual({ items: spec.reply, next_cursor: null });
    } else if (!Array.isArray(spec.reply) && Array.isArray(result)) {
      // A Page envelope is accepted where the contract says list[T].
      expect(result).toEqual((spec.reply as { items: unknown[] }).items);
    } else expect(result).toEqual(spec.reply);
  });

  it("covers every public client method", () => {
    const methods = Object.getOwnPropertyNames(BugCloneClient.prototype).filter(
      (name) => typeof (BugCloneClient.prototype as unknown as Record<string, unknown>)[name] === "function",
    );
    const publicMethods = methods.filter(
      (name) =>
        !["get", "post", "poll", "campaignCommand", "downloadResponse", "downloadStream", "eventsAfter"].includes(name),
    );
    const covered = new Set([...CASES.map((c) => c.name.split(" ")[0]!), ...SPECIAL]);
    expect(publicMethods.filter((name) => !covered.has(name))).toEqual([]);
    expect(publicMethods.length).toBeGreaterThanOrEqual(117);
  });

  it("uses the If-Match header for optimistic concurrency", async () => {
    const fake = new FakeFetch();
    fake.on("PATCH", "/api/v1/projects/p1", json(P.project));
    await makeClient(fake).updateProject("p1", { name: "x" }, { version: 7 });
    expect(fake.calls[0]!.headers.get("if-match")).toBe("7");
  });

  it("explicit idempotency keys win over body keys and are mirrored", async () => {
    const fake = new FakeFetch();
    const route = fake.on("POST", "/api/v1/cases/c1/runs", json(P.run, 202));
    const client = makeClient(fake);
    await client.startRun("c1", { idempotency_key: "from-body" });
    await client.startRun("c1", { idempotency_key: "from-body" }, { idempotencyKey: "ci-42" });
    expect(route.calls[0]!.headers.get("idempotency-key")).toBe("from-body");
    expect(JSON.parse(route.calls[1]!.body)).toMatchObject({ idempotency_key: "ci-42" });
    expect(route.calls[1]!.headers.get("idempotency-key")).toBe("ci-42");
  });

  it("encodes ids as single path segments and rejects blank ids", async () => {
    const fake = new FakeFetch();
    fake.on("GET", /\/api\/v1\/runs\/.+/u, json(P.run));
    const client = makeClient(fake);
    await client.getRun("../admin?x=1");
    expect(fake.calls[0]!.url.pathname).toBe("/api/v1/runs/..%2Fadmin%3Fx%3D1");
    await expect(client.getRun(" ")).rejects.toThrow(/identifier/u);
    await expect(client.listProjects({ limit: 1000 })).rejects.toThrow(/limit/u);
  });

  it("attach resolves the role from the artifact when omitted", async () => {
    const fake = new FakeFetch();
    fake.on("GET", "/api/v1/artifacts/a1", json(P.artifact));
    const route = fake.on("POST", "/api/v1/cases/c1/artifacts", json({ case_id: "c1", artifact: P.artifact }, 201));
    await makeClient(fake).attach("c1", "a1");
    expect(JSON.parse(route.calls[0]!.body)).toEqual({ artifact_id: "a1", role: "screenshot" });
  });

  it("readyz returns the 503 body instead of throwing", async () => {
    const fake = new FakeFetch();
    fake.on("GET", "/readyz", json({ ready: false, dependencies: { db: false } }, 503));
    const ready = await makeClient(fake).readyz();
    expect(ready.ready).toBe(false);
    expect(fake.calls).toHaveLength(1);
  });

  it("deliverWebhook relays bytes verbatim and is never retried", async () => {
    const fake = new FakeFetch();
    const route = fake.on("POST", "/api/v1/integrations/github/webhooks", new Response(null, { status: 502 }));
    const client = makeClient(fake);
    await expect(
      client.deliverWebhook("github", '{"a":1}', { headers: { "X-Hub-Signature-256": "sha256=ff" } }),
    ).rejects.toThrow();
    expect(route.calls).toHaveLength(1);
    fake.on("POST", "/api/v1/integrations/github/webhooks", new Response(null, { status: 202 }));
    const ack = await client.deliverWebhook("github", '{"a":1}', { headers: { "X-Hub-Signature-256": "sha256=ff" } });
    expect(ack).toEqual({ status: "accepted" });
    const last = fake.calls.at(-1)!;
    expect(last.body).toBe('{"a":1}');
    expect(last.headers.get("x-hub-signature-256")).toBe("sha256=ff");
    expect(last.headers.get("content-type")).toBe("application/json");
    fake.on("POST", "/api/v1/integrations/github/webhooks", json({ status: "duplicate", delivery_id: "d-1" }));
    expect(await client.deliverWebhook("github", "{}", { headers: {} })).toEqual({
      status: "duplicate",
      delivery_id: "d-1",
    });
    fake.on("POST", "/api/v1/integrations/github/webhooks", json({ ok: true }));
    expect((await client.deliverWebhook("github", "{}", { headers: {} })).status).toBe("accepted");
  });

  it("works against the default API URL", () => {
    expect(new BugCloneClient({ token: "x", fetch: new FakeFetch().fetch }).baseUrl).toBe(API.replace("/api/v1", ""));
  });
});
