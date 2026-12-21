// SPDX-License-Identifier: Apache-2.0
/**
 * The SDK against the REAL bugclone_api app (tests/real-api/harness.py: temp home, migrated SQLite,
 * uvicorn on an ephemeral loopback port). Every route the SDK gained in wave 3 is called over real
 * HTTP and checked against what the API actually serves; worker progress is simulated through the
 * API's own services in the API process. Synthetic data only; no Docker. When the uv workspace is
 * not available the suite is reported as skipped, never as passed.
 */
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import {
  ApprovalRequiredError,
  ConflictError,
  ForbiddenError,
  NotFoundError,
  WaitTimeoutError,
  loadSigningKey,
  type BugCloneClient,
  type CampaignOut,
  type DiscoverySpec,
  type FindingReproduceOut,
  type FindingSeverity,
  type RunEventOut,
} from "../src/index.js";
import { GH_TOKEN_ENV, LiveApi } from "./real-api/live.js";

const started = await LiveApi.start();
const live = started.live;
if (started.skip) console.warn(`[real-api] skipped: ${started.skip}`);
const TIMEOUT = 90_000;

function api(): LiveApi {
  if (!live) throw new Error("real API is not running");
  return live;
}

async function projectAndCase(client: BugCloneClient, name: string): Promise<{ projectId: string; caseId: string }> {
  const project = await client.createProject({ name });
  const created = await client.createCase(project.id, { title: `${name} case` });
  return { projectId: project.id, caseId: created.id };
}

async function completedRun(client: BugCloneClient, caseId: string, key: string): Promise<string> {
  const run = await client.startRun(caseId, {}, { idempotencyKey: key });
  await api().completeRun(run.id);
  return run.id;
}

/** Feature check of the API under test: wave-4 routes land with the API builder's work (not merged here). */
async function unserved(method: string, path: string): Promise<string | undefined> {
  if (await api().op<boolean>("serves", { method, path })) return undefined;
  const reason = `${method} ${path} is not served by this API build (wave-4 API work not merged)`;
  console.warn(`[real-api] skipped: ${reason}`);
  return reason;
}

async function rejection(promise: Promise<unknown>): Promise<unknown> {
  try {
    await promise;
  } catch (error) {
    return error;
  }
  throw new Error("expected the call to fail");
}

describe.skipIf(!live)("real bugclone_api", () => {
  beforeAll(() => {
    expect(live?.url).toMatch(/^http:\/\/127\.0\.0\.1:\d+$/u);
  });

  afterAll(async () => {
    await live?.stop();
  }, 60_000);

  it(
    "[FR-40] [FR-04] [T-23] paged lists keep array semantics and expose next_cursor",
    async () => {
      const client = api().client();
      const me = await client.me();
      expect(me.id).toBe(api().ownerId);
      const { projectId, caseId } = await projectAndCase(client, "Paging");
      for (let index = 0; index < 3; index++) {
        const artifact = await client.uploadArtifact(projectId, new TextEncoder().encode(`line ${index}\n`), {
          role: "log",
          filename: `${index}.log`,
        });
        await client.attach(caseId, artifact.id, "log");
      }
      const first = await client.listCaseArtifacts(caseId, { limit: 2 });
      expect(Array.isArray(first)).toBe(true);
      expect(first).toHaveLength(2);
      expect(first.next_cursor).toBeTruthy();
      expect(JSON.parse(JSON.stringify(first))).toHaveLength(2);
      const rest = await client.listCaseArtifacts(caseId, { limit: 2, cursor: first.next_cursor });
      expect(rest).toHaveLength(1);
      expect(rest.next_cursor).toBeNull();
      const every: string[] = [];
      for await (const item of client.paginate((cursor) => client.listCaseArtifacts(caseId, { limit: 1, cursor })))
        every.push(item.artifact.id);
      expect(every.sort()).toEqual([...first, ...rest].map((item) => item.artifact.id).sort());

      const logs = await client.listProjectArtifacts(projectId, { role: "log", limit: 10 });
      expect(logs.items).toHaveLength(3);
      expect(logs.items.every((artifact) => artifact.role === "log")).toBe(true);
      expect((await client.listProjectArtifacts(projectId, { role: "screenshot" })).items).toEqual([]);

      const members = await client.listMembers(projectId, { limit: 10 });
      expect(members.map((member) => member.principal_id)).toContain(api().ownerId);
      expect(members.next_cursor).toBeNull();
      const tokens = await client.listTokens({ limit: 10 });
      expect(Array.isArray(tokens)).toBe(true);
      expect(tokens.length).toBeGreaterThanOrEqual(1);
    },
    TIMEOUT,
  );

  it(
    "[FR-39] [FR-40] [NFR-04] [T-23] run events page by sequence, stream to the end and filter project runs",
    async () => {
      const client = api().client();
      const { projectId, caseId } = await projectAndCase(client, "Events");
      const runId = await completedRun(client, caseId, "run-events");

      const events = await client.listRunEvents(runId);
      expect(events.length).toBeGreaterThanOrEqual(3);
      const one = await client.listRunEvents(runId, { limit: 1 });
      expect(one).toHaveLength(1);
      expect(one.next_cursor).toBe(String(one[0]!.seq));
      const following = await client.listRunEvents(runId, { limit: 1, cursor: one.next_cursor });
      expect(following[0]!.seq).toBeGreaterThan(one[0]!.seq);
      const walked: number[] = [];
      for await (const event of client.paginate((cursor) => client.listRunEvents(runId, { limit: 2, cursor })))
        walked.push(event.seq);
      expect(walked).toEqual(events.map((event) => event.seq));

      const streamed: RunEventOut[] = [];
      for await (const event of client.events(runId, { fromSequence: 0 })) streamed.push(event);
      expect(streamed.map((event) => event.seq)).toEqual(events.map((event) => event.seq));

      const completed = await client.listProjectRuns(projectId, { status: "COMPLETED" });
      expect(completed.items.map((run) => run.id)).toEqual([runId]);
      expect((await client.listProjectRuns(projectId, { status: "QUEUED" })).items).toEqual([]);
      expect((await client.listProjectRuns(projectId, { kind: "reproduce" })).items.map((run) => run.id)).toEqual([
        runId,
      ]);
    },
    TIMEOUT,
  );

  it(
    "[FR-36] [FR-40] [T-21] capsule manifest envelope, approval filters and a typed wait timeout",
    async () => {
      const client = api().client();
      const { projectId, caseId } = await projectAndCase(client, "Capsules");
      const runId = await completedRun(client, caseId, "run-capsule");
      const capsule = await client.requestCapsule(runId, {}, { idempotencyKey: "cap-1" });

      expect(await rejection(client.getCapsuleManifest(capsule.id))).toBeInstanceOf(ConflictError);
      const waited = await rejection(client.waitForCapsule(capsule.id, { timeoutMs: 300, pollIntervalMs: 50 }));
      expect(waited).toBeInstanceOf(WaitTimeoutError);
      const timeout = waited as WaitTimeoutError;
      expect([timeout.resource, timeout.resourceId, timeout.timeoutMs]).toEqual(["capsule", capsule.id, 300]);
      expect((timeout.last as { id?: string } | undefined)?.id).toBe(capsule.id);
      expect(timeout.message).toContain(`capsule ${capsule.id}`);

      const built = await api().op<{ manifest_hash: string }>("build_capsule", {
        capsule_id: capsule.id,
        case_id: caseId,
        run_id: runId,
        project_id: projectId,
      });
      const envelope = await client.getCapsuleManifest(capsule.id);
      expect(envelope.manifest.capsule_id).toBe(capsule.id);
      expect(envelope.manifest_hash).toBe(built.manifest_hash);

      const settled = await client.waitForCapsule(capsule.id, { timeoutMs: 5000, pollIntervalMs: 50 });
      expect(settled.pending_approval_id).toBeTruthy();
      const pending = await client.listCaseApprovals(caseId, { status: "PENDING" });
      expect(pending.map((approval) => approval.approval_type)).toEqual(["EXPORT_CAPSULE"]);
      expect(await client.listCaseApprovals(caseId, { status: "APPROVED" })).toEqual([]);
      const inbox = await client.listProjectApprovals(projectId, { status: "PENDING", approvalType: "EXPORT_CAPSULE" });
      expect(inbox.items.map((approval) => approval.id)).toEqual([settled.pending_approval_id]);
      expect((await client.listProjectApprovals(projectId, { approvalType: "LAUNCH_PLAN" })).items).toEqual([]);
      const typed = await client.listCaseApprovals(caseId, { approvalType: "EXPORT_CAPSULE" });
      expect(typed.map((approval) => approval.id)).toEqual([settled.pending_approval_id]);
      expect(await client.listCaseApprovals(caseId, { approvalType: "LAUNCH_PLAN" })).toEqual([]);

      // pending_approval_id is set only while the export is undecided (contracts 0.11).
      const dir = await mkdtemp(join(tmpdir(), "bctest-ts-capsule-"));
      try {
        const pendingError = await rejection(client.downloadCapsule(capsule.id, join(dir, "pending.bin")));
        expect(pendingError).toBeInstanceOf(ApprovalRequiredError);
        expect((pendingError as ApprovalRequiredError).approvalId).toBe(settled.pending_approval_id);
        const approval = await client.getApproval(settled.pending_approval_id!);
        const decided = await client.decideApproval(approval.id, {
          decision: "approve",
          reviewed_scope_hash: approval.scope_hash,
        });
        expect(decided.status).toBe("APPROVED");
        expect((await client.getCapsule(capsule.id)).pending_approval_id).toBeNull();
        const path = await client.downloadCapsule(capsule.id, join(dir, "capsule.bin"));
        expect(await readFile(path, "utf8")).toBe("capsule archive bytes");
        expect((await client.getApproval(approval.id)).status).toBe("CONSUMED");
        // The single-use approval is spent: the next download link requests a fresh one.
        const again = await rejection(client.downloadCapsule(capsule.id, join(dir, "again.bin")));
        expect(again).toBeInstanceOf(ApprovalRequiredError);
        const fresh = (again as ApprovalRequiredError).approvalId;
        expect(fresh).toBeTruthy();
        expect(fresh).not.toBe(approval.id);
        expect((await client.getCapsule(capsule.id)).pending_approval_id).toBe(fresh);
      } finally {
        await rm(dir, { recursive: true, force: true });
      }
    },
    TIMEOUT,
  );

  it(
    "[FR-24] [FR-39] [FR-40] [T-23] run resume continues only a run waiting for input, once per pause",
    async () => {
      const client = api().client();
      const { caseId } = await projectAndCase(client, "Resume");
      const run = await client.startRun(caseId, {}, { idempotencyKey: "run-resume" });
      expect(await rejection(client.resumeRun(run.id, "nothing to resume yet"))).toBeInstanceOf(ConflictError);
      await api().op("wait_input", { run_id: run.id });
      const resumed = await client.resumeRun(run.id, "uploaded the missing HAR");
      expect([resumed.id, resumed.status]).toEqual([run.id, "WAITING_INPUT"]);
      expect((await client.resumeRun(run.id)).id).toBe(run.id);
      const messages = await api().op<number>("outbox_count", { event_type: "run.resume", aggregate_id: run.id });
      expect(messages).toBe(1);
    },
    TIMEOUT,
  );

  it(
    "[FP-32] [FR-40] [T-23] masked artifact view and a retention dry run",
    async () => {
      const client = api().client();
      const project = await client.createProject({ name: "Governance" });
      const document = new TextEncoder().encode(JSON.stringify({ orders: [{ id: 1, status: "shipped" }] }));
      const artifact = await client.uploadArtifact(project.id, document, { role: "log", filename: "orders.json" });
      const view = await client.getMaskedArtifactView(artifact.id);
      expect([view.artifact_id, view.project_id]).toEqual([artifact.id, project.id]);
      expect(["redact", "type_only", "drop"]).toContain(view.mask);
      expect(view.content).toBeDefined();
      const retention = await client.runRetention(project.id, { dryRun: true });
      expect([retention.project_id, retention.dry_run]).toEqual([project.id, true]);
      expect(Date.parse(retention.finished_at)).toBeGreaterThanOrEqual(Date.parse(retention.started_at));
    },
    TIMEOUT,
  );

  it(
    "[TH-12] [FR-36] [T-23] the signing-key route serves a consistent Ed25519 key",
    async (ctx) => {
      const reason = await unserved("GET", "/api/v1/capsules/signing-key");
      if (reason) return ctx.skip(reason);
      const key = await api().client().getSigningKey();
      expect(key.algorithm ?? "ed25519").toBe("ed25519");
      expect((await loadSigningKey(key)).key_id).toBe(key.key_id);
    },
    TIMEOUT,
  );

  it(
    "[FP-09] [FR-16] [T-23] the visual timeline of a new case is not built yet",
    async (ctx) => {
      const reason = await unserved("GET", "/api/v1/cases/{case_id}/visual-timeline");
      if (reason) return ctx.skip(reason);
      const client = api().client();
      const { caseId } = await projectAndCase(client, "Timeline");
      const timeline = await client.getVisualTimeline(caseId);
      expect(timeline.case_id).toBe(caseId);
      expect(["NOT_BUILT", "PENDING", "READY", "FAILED"]).toContain(timeline.status);
    },
    TIMEOUT,
  );

  it(
    "[FT-06] [FR-40] [T-23] conflicts are read from the analysis; an unknown conflict cannot be resolved",
    async (ctx) => {
      const reason = await unserved("POST", "/api/v1/cases/{case_id}/conflicts/{conflict_id}/resolution");
      if (reason) return ctx.skip(reason);
      const client = api().client();
      const { caseId } = await projectAndCase(client, "Conflicts");
      expect(await client.listConflicts(caseId)).toEqual([]);
      expect(await rejection(client.resolveConflict(caseId, "missing-conflict", "machine"))).toBeInstanceOf(
        NotFoundError,
      );
    },
    TIMEOUT,
  );

  it(
    "[NFR-25] [FR-40] [T-25] download links are absolute on the API origin and previews stop at the cap",
    async () => {
      const client = api().client();
      const project = await client.createProject({ name: "Links" });
      const artifact = await client.uploadArtifact(project.id, new TextEncoder().encode("synthetic log line\n"), {
        role: "log",
        filename: "app.log",
      });
      const link = await client.createDownloadLink(artifact.id);
      expect(link.url.startsWith(`${api().url}/api/v1/artifacts/${artifact.id}/download?token=`)).toBe(true);
      const response = await fetch(link.url);
      expect(response.status).toBe(200);
      expect(await response.text()).toBe("synthetic log line\n");
      expect(new TextDecoder().decode(await client.downloadArtifact(artifact.id))).toBe("synthetic log line\n");
      const prefix = await client.downloadArtifactPrefix(artifact.id, 9);
      expect([new TextDecoder().decode(prefix.data), prefix.truncated]).toEqual(["synthetic", true]);
      const whole = await client.downloadArtifactPrefix(artifact.id, 1000);
      expect([whole.data.byteLength, whole.truncated]).toEqual([19, false]);
    },
    TIMEOUT,
  );

  it(
    "[FP-13] [FR-33] [BD-12] [T-23] experiments are listed, waited on with a typed timeout and cancelled",
    async () => {
      const client = api().client();
      const { caseId } = await projectAndCase(client, "Experiments");
      const body = { kind: "flaky_repeat" as const, attempts: 3, seeds: [1, 2] };
      const created = await client.createExperiment(caseId, body, { idempotencyKey: "e1" });
      expect(created.status).toBe("QUEUED");
      expect(created.result ?? null).toBeNull();
      expect((await client.createExperiment(caseId, body, { idempotencyKey: "e1" })).id).toBe(created.id);
      const listed = await client.listExperiments(caseId, { status: "QUEUED" });
      expect(listed.items.map((experiment) => experiment.id)).toEqual([created.id]);
      expect((await client.listExperiments(caseId, { status: "COMPLETED" })).items).toEqual([]);
      const waited = await rejection(client.waitForExperiment(created.id, { timeoutMs: 200, pollIntervalMs: 50 }));
      expect(waited).toBeInstanceOf(WaitTimeoutError);
      expect((waited as WaitTimeoutError).lastStatus).toBe("QUEUED");
      const cancelled = await client.cancelExperiment(created.id);
      expect(["CANCELLING", "CANCELLED"]).toContain(cancelled.status);
      if (cancelled.status === "CANCELLED") {
        expect((await client.waitForExperiment(created.id, { timeoutMs: 5000 })).status).toBe("CANCELLED");
      }
      expect((await client.getExperiment(created.id)).id).toBe(created.id);

      const variant = await client.createExperiment(
        caseId,
        { kind: "version_variant", attempts: 2, variants: ["api=registry.example.test/shop/api:1.4.2"] },
        { idempotencyKey: "e-variant" },
      );
      expect(variant.status).toBe("QUEUED");
      expect(variant.id).not.toBe(created.id);
    },
    TIMEOUT,
  );

  it(
    "[FR-16] [T-23] visual comparison honours explicit artifacts, masks and the threshold",
    async () => {
      const client = api().client();
      const { projectId, caseId } = await projectAndCase(client, "Visual");
      const expected = await client.uploadArtifact(projectId, await api().png(), {
        role: "reference_screenshot",
        filename: "expected.png",
      });
      const actual = await client.uploadArtifact(projectId, await api().png([30, 20, 38, 28]), {
        role: "screenshot",
        filename: "actual.png",
      });
      await client.attach(caseId, expected.id, "reference_screenshot");
      await client.attach(caseId, actual.id, "screenshot");

      const different = await client.getVisualComparison(caseId, { expected: expected.id, actual: actual.id });
      expect(different.conclusion).toBe("DIFFERENT");
      expect(different.viewport).toEqual([40, 30]);
      expect(different.diff_artifact_id).toBeTruthy();
      expect(different.regions?.length).toBeGreaterThan(0);
      const masked = await client.getVisualComparison(caseId, { masks: [[0.5, 0.5, 1, 1]], threshold: 10 });
      expect(masked.conclusion).toBe("SAME");
      const twoMasks = await client.getVisualComparison(caseId, { masks: ["0.5,0.5,1,1", [0, 0, 0.1, 0.1]] });
      expect(twoMasks.conclusion).toBe("SAME");
    },
    TIMEOUT,
  );

  it(
    "[FP-17] [FR-34] [TH-11] [T-21] fix proposals decode queue states and a draft PR waits for a human approval",
    async () => {
      const client = api().client();
      const { projectId, caseId } = await projectAndCase(client, "Fixes");
      const runId = await completedRun(client, caseId, "run-fix");

      const proposal = await client.createFixProposal(
        caseId,
        { run_id: runId, max_context_files: 3 },
        { idempotencyKey: "fp-1" },
      );
      expect(proposal.status).toBe("PENDING");
      expect(proposal.max_context_files).toBe(3);
      const waited = await rejection(client.waitForFixProposal(proposal.id, { timeoutMs: 200, pollIntervalMs: 50 }));
      expect((waited as WaitTimeoutError).lastStatus).toBe("PENDING");
      expect((waited as WaitTimeoutError).resource).toBe("fix_proposal");

      await api().op("fix_result", { proposal_id: proposal.id });
      const done = await client.waitForFixProposal(proposal.id, { timeoutMs: 5000, pollIntervalMs: 50 });
      expect(done.status).toBe("PROPOSED");
      expect(done.diff_artifact_id).toBeTruthy();
      expect(done.files_artifact_id).toBeTruthy();
      expect((await client.getFixProposal(proposal.id)).status).toBe("PROPOSED");
      expect((await client.listFixProposals(caseId, { status: "proposed" })).items.map((p) => p.id)).toEqual([
        proposal.id,
      ]);
      expect((await client.listFixProposals(caseId, { status: "PENDING" })).items).toEqual([]);

      await client.configureIntegration(projectId, "github", {
        enabled: true,
        settings: { repositories: ["acme/shop"] },
        secret_ref: `env:${GH_TOKEN_ENV}`,
      });
      const approval = await client.requestFixPullRequest(
        proposal.id,
        { repo: "acme/shop", base: "main", head_branch: "bugclone/fix-1" },
        { idempotencyKey: "pr-1" },
      );
      expect([approval.approval_type, approval.status]).toEqual(["CREATE_PULL_REQUEST", "PENDING"]);

      expect((await client.rejectFixProposal(proposal.id)).status).toBe("REJECTED");
      expect(await rejection(client.rejectFixProposal(proposal.id))).toBeInstanceOf(ConflictError);
    },
    TIMEOUT,
  );

  it(
    "[FR-40] [FP-22] [TH-11] integrations are listed and deleted; report publication waits for approval",
    async () => {
      const client = api().client();
      const { projectId, caseId } = await projectAndCase(client, "Integrations");
      const runId = await completedRun(client, caseId, "run-pub");
      await client.configureIntegration(projectId, "github", {
        enabled: true,
        settings: { repositories: ["acme/shop"] },
        secret_ref: `env:${GH_TOKEN_ENV}`,
      });
      expect((await client.listIntegrations(projectId)).map((integration) => integration.provider)).toEqual(["github"]);
      const shown = await client.getIntegration(projectId, "github");
      expect(shown.has_secret).toBe(true);
      expect(JSON.stringify(shown)).not.toContain("ghp_");

      const approval = await client.publishReport(
        projectId,
        "github",
        { run_id: runId, target: { kind: "issue_comment", provider: "github", container: "acme/shop", item: "7" } },
        { idempotencyKey: "pub-1" },
      );
      expect(approval.status).toBe("PENDING");
      const publications = await client.listPublications(projectId, { status: "awaiting_approval" });
      expect(publications.items).toHaveLength(1);
      const publication = publications.items[0]!;
      expect([publication.approval_id, publication.run_id]).toEqual([approval.id, runId]);
      expect((await client.getPublication(publication.id)).destination).toBe(publication.destination);
      expect((await client.listPublications(projectId, { status: "PUBLISHED" })).items).toEqual([]);

      await client.deleteIntegration(projectId, "github");
      expect(await client.listIntegrations(projectId)).toEqual([]);
    },
    TIMEOUT,
  );

  it(
    "[FP-24] [TH-07] adapter validation returns trust evidence and an install approval for the project",
    async () => {
      const client = api().client();
      await api().op("trust_adapter", {
        entry_point: "acme-widget-pro",
        distribution: "acme-bugclone-adapter",
        version: "1.2.0",
      });
      const project = await client.createProject({ name: "Adapters" });
      const plain = await client.validateAdapter(
        { kind: "app", name: "acme-widget", version: "1.2.0" },
        { projectId: project.id },
      );
      expect(plain.approval_id ?? null).toBeNull();
      expect(plain.manifest.name).toBe("acme-widget");
      const pending = await client.validateAdapter(
        { kind: "app", name: "acme-widget-pro", version: "1.2.0" },
        { projectId: project.id },
      );
      expect(pending.trust_verdict).toBe("approval_required");
      expect(pending.distribution).toBe("acme-bugclone-adapter");
      expect(pending.approval_id).toBeTruthy();
      expect((await client.getApproval(pending.approval_id!)).approval_type).toBe("INSTALL_ADAPTER");
    },
    TIMEOUT,
  );

  it(
    "[BD-01] [BD-15] [BD-17] [FR-40] discovery filters, human-only triage and the reproduction hand-off",
    async () => {
      const client = api().client();
      const project = await client.createProject({ name: "Discovery" });
      const sourceId = await api().op<string>("source", { project_id: project.id });
      const spec = {
        project_id: project.id,
        source_ref: sourceId,
        profile: "compose-pg-chromium",
        actor_profiles: ["buyer", "warehouse_operator"],
        allowed_capabilities: ["rest_contract", "store_observation"],
        strategies: ["model_based", "multi_actor", "async_fault", "boundary_values"],
        budget: { max_episodes: 8, max_actions: 400, max_wall_seconds: 600 },
        seed: 7,
      } as unknown as DiscoverySpec;
      const campaign: CampaignOut = await client.createCampaign(project.id, spec, { idempotencyKey: "cmp-1" });
      expect(campaign.status).toBe("QUEUED");
      expect((await client.listCampaigns(project.id, { status: "QUEUED" })).items.map((c) => c.id)).toEqual([
        campaign.id,
      ]);
      expect((await client.listCampaigns(project.id, { status: "COMPLETED" })).items).toEqual([]);

      await api().op("discover", { campaign_id: campaign.id });
      const finished = await client.waitForCampaign(campaign.id, { timeoutMs: 10_000, pollIntervalMs: 50 });
      expect(finished.status).toBe("COMPLETED");
      expect((await client.getCampaignCoverage(campaign.id)).campaign_id).toBe(campaign.id);

      const candidates = await client.listCampaignFindings(campaign.id, { status: "CANDIDATE", limit: 100 });
      expect(candidates.items.length).toBeGreaterThan(0);
      expect(candidates.items.every((finding) => finding.status === "CANDIDATE")).toBe(true);
      const all = await client.listCampaignFindings(campaign.id, { limit: 100 });
      const severity = all.items.find((finding) => finding.severity)?.severity as FindingSeverity | undefined;
      if (severity) {
        const bySeverity = await client.listCampaignFindings(campaign.id, { severity, limit: 100 });
        expect(bySeverity.items.length).toBeGreaterThan(0);
        expect(bySeverity.items.every((finding) => finding.severity === severity)).toBe(true);
      }
      const review = await client.listCampaignFindings(campaign.id, { status: "NEEDS_ORACLE_REVIEW", limit: 100 });
      expect(review.items.length).toBeGreaterThan(0);
      const target = review.items[0]!;

      const bot = await api().op<{ id: string; token: string }>("principal", {
        name: "triage-bot",
        kind: "service",
        project_id: project.id,
        role: "developer",
      });
      expect(await rejection(api().client(bot.token).reviewFinding(target.id, { decision: "dismiss" }))).toBeInstanceOf(
        ForbiddenError,
      );
      const confirmed = await client.reviewFinding(target.id, { decision: "confirm_rule" });
      expect(confirmed.status).toBe("CANDIDATE");

      const handed: FindingReproduceOut = await client.reproduceFinding(
        confirmed.id,
        {},
        { idempotencyKey: "repro-1" },
      );
      expect(handed.finding_id).toBe(confirmed.id);
      expect(handed.case_id).toBeTruthy();
      expect(handed.finding?.id).toBe(confirmed.id);
      const again = await client.reproduceFinding(confirmed.id, {}, { idempotencyKey: "repro-1" });
      expect(again.case_id).toBe(handed.case_id);
      const launch = await client.listCaseApprovals(handed.case_id!, { status: "PENDING" });
      expect(launch.map((approval) => approval.approval_type)).toEqual(["LAUNCH_PLAN"]);
    },
    TIMEOUT,
  );
});
