// SPDX-License-Identifier: Apache-2.0
/** Typed wrappers for the REST v1 routes (implementation guide §7). */
import { apiRequest, asPage, seg, type RequestOptions } from "@/lib/api/client";
import type {
  AdapterManifest,
  AdapterOut,
  AdapterValidationOut,
  AnalysisOut,
  ApprovalDecision,
  ApprovalOut,
  ArtifactOut,
  ArtifactRole,
  ArtifactStatus,
  AuditEventOut,
  AuditExportCreate,
  AuditExportOut,
  CampaignCreate,
  CampaignOut,
  CapabilitiesOut,
  CapsuleCreate,
  CapsuleManifestOut,
  CapsuleOut,
  CaseArtifactOut,
  CaseAttach,
  CaseCreate,
  CaseOut,
  CasePatch,
  CaseState,
  ConflictResolutionCreate,
  ConflictResolutionOut,
  CoverageOut,
  DataClassification,
  DatasetOut,
  DownloadLinkOut,
  ExperimentCreate,
  ExperimentOut,
  FindingOut,
  FindingReproduce,
  FindingReproduceOut,
  FindingReview,
  FixProposalCreate,
  FixProposalOut,
  GithubIssueImport,
  GroundingRequest,
  GroundingResultOut,
  HealthOut,
  Hypothesis,
  IntegrationConfig,
  IntegrationOut,
  IntegrationPublishRequest,
  IntegrationTestOut,
  InvariantCreate,
  InvariantOut,
  ManualCorrectionCreate,
  MemberOut,
  MemberSet,
  MeOut,
  Observation,
  OracleResult,
  OverlayOut,
  OverlayRequest,
  Page,
  PlanSubmit,
  PublicationOut,
  PullRequestCreate,
  ProjectCreate,
  ProjectOut,
  ProjectPatch,
  ReplayRequest,
  ReportOut,
  RunCreate,
  RunEventOut,
  RunOut,
  RunKind,
  RunResume,
  RunRetry,
  RunStatus,
  ScheduleCreate,
  ScheduleOut,
  SigningKeyOut,
  SourceCreate,
  SourceOut,
  TokenCreate,
  TokenOut,
  VerifyFixRequest,
  VisualComparisonOut,
  VisualTimelineOut,
  WorkerOut,
  WorkerPoolOut,
} from "@/lib/api/types";

type Opts = Pick<RequestOptions, "signal">;
export interface PageQuery extends Opts {
  cursor?: string | null;
  limit?: number;
}

const pageQuery = (q: PageQuery = {}) => ({ cursor: q.cursor ?? undefined, limit: q.limit ?? 20 });

async function page<T>(path: string, q: PageQuery = {}, extra: Record<string, string | undefined> = {}) {
  return asPage(await apiRequest<Page<T> | T[]>(path, { query: { ...pageQuery(q), ...extra }, signal: q.signal }));
}

/** Query of `GET /cases/{id}/visual-comparison` (masks are normalized `x0,y0,x1,y1` boxes). */
export interface VisualComparisonQuery extends Opts {
  expected?: string | null;
  actual?: string | null;
  masks?: ReadonlyArray<readonly [number, number, number, number]>;
  threshold?: number;
}

export function maskParam(box: readonly [number, number, number, number]): string {
  return box.map((n) => Number(n.toFixed(4))).join(",");
}

/**
 * `reproduce` answers `FindingReproduceOut` (contracts 0.11); an API from before wave 4 answered the
 * updated `FindingOut`. Both carry `case_id`, so the hand-off is decoded from either shape.
 */
export type FindingHandoff = Omit<Partial<FindingOut>, "status"> & Omit<Partial<FindingReproduceOut>, "status"> & { status?: string };

/** Approval list filters (`?status=&approval_type=`, effective status: lapsed PENDING reads EXPIRED). */
export interface ApprovalQuery extends PageQuery {
  status?: string;
  approvalType?: string;
}

const approvalFilters = (q: ApprovalQuery) => ({ status: q.status || undefined, approval_type: q.approvalType || undefined });

function isRecord(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === "object" && !Array.isArray(value);
}

/**
 * `GET /capsules/{id}/manifest` answers `CapsuleManifestOut` (`{manifest_hash, manifest}`). A bare
 * manifest (no envelope) is wrapped with the hash the capsule record carries, so a tampered or
 * unexpected answer is still compared against `CapsuleOut.manifest_hash` by the caller.
 */
export function asManifestEnvelope(value: unknown, fallbackHash: string | null = null): CapsuleManifestOut | null {
  if (!isRecord(value)) return null;
  if (isRecord(value.manifest) && Array.isArray(value.manifest.files) && typeof value.manifest_hash === "string") {
    return value as unknown as CapsuleManifestOut;
  }
  if (Array.isArray(value.files) && fallbackHash) return { manifest_hash: fallbackHash, manifest: value as unknown as CapsuleManifestOut["manifest"] };
  return null;
}

export const api = {
  // ---------------------------------------------------------------- identity / health
  me: (o: Opts = {}) => apiRequest<MeOut>("me", o),
  health: (o: Opts = {}) => apiRequest<HealthOut>("healthz", o),
  listTokens: (q: PageQuery = {}) => page<TokenOut>("tokens", q),
  createToken: (body: TokenCreate) => apiRequest<TokenOut>("tokens", { method: "POST", json: body }),
  revokeToken: (id: string) => apiRequest<void>(`tokens/${seg(id)}`, { method: "DELETE" }),

  // ---------------------------------------------------------------- projects
  listProjects: (q: PageQuery = {}) => page<ProjectOut>("projects", q),
  createProject: (body: ProjectCreate, idempotencyKey: string) =>
    apiRequest<ProjectOut>("projects", { method: "POST", json: body, idempotencyKey }),
  getProject: (id: string, o: Opts = {}) => apiRequest<ProjectOut>(`projects/${seg(id)}`, o),
  patchProject: (id: string, body: ProjectPatch, version: number) =>
    apiRequest<ProjectOut>(`projects/${seg(id)}`, { method: "PATCH", json: body, ifMatch: version }),
  deleteProject: (id: string) => apiRequest<ApprovalOut | undefined>(`projects/${seg(id)}`, { method: "DELETE" }),
  listMembers: (id: string, q: PageQuery = {}) => page<MemberOut>(`projects/${seg(id)}/members`, q),
  setMember: (id: string, body: MemberSet) =>
    apiRequest<MemberOut>(`projects/${seg(id)}/members`, { method: "POST", json: body }),
  removeMember: (id: string, principalId: string) =>
    apiRequest<void>(`projects/${seg(id)}/members/${seg(principalId)}`, { method: "DELETE" }),

  // ---------------------------------------------------------------- sources
  listSources: (projectId: string, q: PageQuery = {}) => page<SourceOut>(`projects/${seg(projectId)}/sources`, q),
  createSource: (projectId: string, body: SourceCreate, idempotencyKey: string) =>
    apiRequest<SourceOut>(`projects/${seg(projectId)}/sources`, { method: "POST", json: body, idempotencyKey }),
  getSource: (id: string, o: Opts = {}) => apiRequest<SourceOut>(`sources/${seg(id)}`, o),

  // ---------------------------------------------------------------- artifacts
  uploadArtifact: (
    projectId: string,
    file: File,
    role: ArtifactRole,
    opts: { mediaType?: string; idempotencyKey: string; signal?: AbortSignal },
  ) => {
    const form = new FormData();
    form.set("file", file, file.name);
    form.set("role", role);
    if (opts.mediaType) form.set("media_type", opts.mediaType);
    return apiRequest<ArtifactOut>(`projects/${seg(projectId)}/artifacts`, {
      method: "POST",
      form,
      idempotencyKey: opts.idempotencyKey,
      signal: opts.signal,
    });
  },
  listProjectArtifacts: (
    projectId: string,
    q: PageQuery & { role?: ArtifactRole | ""; status?: ArtifactStatus | ""; classification?: DataClassification | "" } = {},
  ) =>
    page<ArtifactOut>(`projects/${seg(projectId)}/artifacts`, q, {
      role: q.role || undefined,
      status: q.status || undefined,
      classification: q.classification || undefined,
    }),
  getArtifact: (id: string, o: Opts = {}) => apiRequest<ArtifactOut>(`artifacts/${seg(id)}`, o),
  createDownloadLink: (id: string) =>
    apiRequest<DownloadLinkOut>(`artifacts/${seg(id)}/download-link`, { method: "POST" }),

  // ---------------------------------------------------------------- cases
  listCases: (projectId: string, q: PageQuery & { state?: CaseState | "" } = {}) =>
    page<CaseOut>(`projects/${seg(projectId)}/cases`, q, { state: q.state || undefined }),
  createCase: (projectId: string, body: CaseCreate) =>
    apiRequest<CaseOut>(`projects/${seg(projectId)}/cases`, {
      method: "POST",
      json: body,
      idempotencyKey: body.idempotency_key ?? undefined,
    }),
  getCase: (id: string, o: Opts = {}) => apiRequest<CaseOut>(`cases/${seg(id)}`, o),
  patchCase: (id: string, body: CasePatch) => apiRequest<CaseOut>(`cases/${seg(id)}`, { method: "PATCH", json: body }),
  deleteCase: (id: string) => apiRequest<ApprovalOut | undefined>(`cases/${seg(id)}`, { method: "DELETE" }),
  attachArtifact: (caseId: string, body: CaseAttach) =>
    apiRequest<CaseArtifactOut>(`cases/${seg(caseId)}/artifacts`, { method: "POST", json: body }),
  listCaseArtifacts: (caseId: string, q: PageQuery = {}) => page<CaseArtifactOut>(`cases/${seg(caseId)}/artifacts`, q),
  analyzeCase: (caseId: string, idempotencyKey: string) =>
    apiRequest<AnalysisOut>(`cases/${seg(caseId)}/analyze`, { method: "POST", idempotencyKey }),
  getAnalysis: (caseId: string, o: Opts = {}) => apiRequest<AnalysisOut>(`cases/${seg(caseId)}/analysis`, o),
  listObservations: (caseId: string, q: PageQuery = {}) => page<Observation>(`cases/${seg(caseId)}/observations`, q),
  listHypotheses: (caseId: string, q: PageQuery = {}) => page<Hypothesis>(`cases/${seg(caseId)}/hypotheses`, q),
  submitPlan: (caseId: string, body: PlanSubmit) =>
    apiRequest<AnalysisOut>(`cases/${seg(caseId)}/plans`, { method: "POST", json: body }),
  // ---------------------------------------------------------------- visual laboratory (FP-09)
  getVisualTimeline: (caseId: string, o: Opts = {}) => apiRequest<VisualTimelineOut>(`cases/${seg(caseId)}/visual-timeline`, o),
  groundVisual: (caseId: string, body: GroundingRequest) =>
    apiRequest<GroundingResultOut>(`cases/${seg(caseId)}/visual-timeline/ground`, { method: "POST", json: body }),
  correctVisualObservation: (caseId: string, body: ManualCorrectionCreate) =>
    apiRequest<VisualTimelineOut>(`cases/${seg(caseId)}/visual-timeline/corrections`, {
      method: "POST",
      json: body,
      idempotencyKey: body.idempotency_key ?? undefined,
    }),
  createVisualOverlays: (caseId: string, body: OverlayRequest) =>
    apiRequest<OverlayOut>(`cases/${seg(caseId)}/visual-timeline/overlays`, {
      method: "POST",
      json: body,
      idempotencyKey: body.idempotency_key ?? undefined,
    }),
  /** FT-06: a human records which evidence to trust; it never sets a verdict. */
  resolveConflict: (caseId: string, conflictId: string, body: ConflictResolutionCreate) =>
    apiRequest<ConflictResolutionOut>(`cases/${seg(caseId)}/conflicts/${seg(conflictId)}/resolution`, {
      method: "POST",
      json: body,
      idempotencyKey: body.idempotency_key,
    }),
  getVisualComparison: (caseId: string, q: VisualComparisonQuery = {}) =>
    apiRequest<VisualComparisonOut>(`cases/${seg(caseId)}/visual-comparison`, {
      signal: q.signal,
      query: {
        expected: q.expected ?? undefined,
        actual: q.actual ?? undefined,
        mask: (q.masks ?? []).map(maskParam),
        threshold: q.threshold && q.threshold > 0 ? q.threshold : undefined,
      },
    }),

  // ---------------------------------------------------------------- experiments (FP-13, FP-15)
  createExperiment: (caseId: string, body: ExperimentCreate) =>
    apiRequest<ExperimentOut>(`cases/${seg(caseId)}/experiments`, {
      method: "POST",
      json: body,
      idempotencyKey: body.idempotency_key,
    }),
  listExperiments: (caseId: string, q: PageQuery & { status?: RunStatus | "" } = {}) =>
    page<ExperimentOut>(`cases/${seg(caseId)}/experiments`, q, { status: q.status || undefined }),
  getExperiment: (id: string, o: Opts = {}) => apiRequest<ExperimentOut>(`experiments/${seg(id)}`, o),
  cancelExperiment: (id: string) => apiRequest<ExperimentOut>(`experiments/${seg(id)}/cancel`, { method: "POST" }),

  // ---------------------------------------------------------------- fix proposals (FP-17)
  createFixProposal: (caseId: string, body: FixProposalCreate) =>
    apiRequest<FixProposalOut>(`cases/${seg(caseId)}/fix-proposals`, {
      method: "POST",
      json: body,
      idempotencyKey: body.idempotency_key,
    }),
  listFixProposals: (caseId: string, q: PageQuery & { status?: string } = {}) =>
    page<FixProposalOut>(`cases/${seg(caseId)}/fix-proposals`, q, { status: q.status || undefined }),
  getFixProposal: (id: string, o: Opts = {}) => apiRequest<FixProposalOut>(`fix-proposals/${seg(id)}`, o),
  rejectFixProposal: (id: string) => apiRequest<FixProposalOut>(`fix-proposals/${seg(id)}/reject`, { method: "POST" }),
  requestPullRequest: (id: string, body: PullRequestCreate) =>
    apiRequest<ApprovalOut>(`fix-proposals/${seg(id)}/pull-request`, {
      method: "POST",
      json: body,
      idempotencyKey: body.idempotency_key,
    }),

  // ---------------------------------------------------------------- runs
  startRun: (caseId: string, body: RunCreate) =>
    apiRequest<RunOut>(`cases/${seg(caseId)}/runs`, { method: "POST", json: body, idempotencyKey: body.idempotency_key }),
  listCaseRuns: (caseId: string, q: PageQuery = {}) => page<RunOut>(`cases/${seg(caseId)}/runs`, q),
  getRun: (id: string, o: Opts = {}) => apiRequest<RunOut>(`runs/${seg(id)}`, o),
  cancelRun: (id: string, idempotencyKey: string) =>
    apiRequest<RunOut>(`runs/${seg(id)}/cancel`, { method: "POST", idempotencyKey }),
  retryRun: (id: string, body: RunRetry) =>
    apiRequest<RunOut>(`runs/${seg(id)}/retry`, { method: "POST", json: body, idempotencyKey: body.idempotency_key }),
  /** Continues a WAITING_INPUT run; repeating it for the same pause is idempotent on the server. */
  resumeRun: (id: string, body: RunResume) => apiRequest<RunOut>(`runs/${seg(id)}/resume`, { method: "POST", json: body }),
  listProjectRuns: (projectId: string, q: PageQuery & { status?: RunStatus | ""; kind?: RunKind | "" } = {}) =>
    page<RunOut>(`projects/${seg(projectId)}/runs`, q, { status: q.status || undefined, kind: q.kind || undefined }),
  listRunEvents: async (id: string, after: number, o: Opts = {}) =>
    asPage(await apiRequest<Page<RunEventOut> | RunEventOut[]>(`runs/${seg(id)}/events`, { query: { after }, ...o })),
  getDatasets: (id: string, o: Opts = {}) => apiRequest<DatasetOut>(`runs/${seg(id)}/datasets`, o),
  listOracleResults: (id: string, q: PageQuery = {}) => page<OracleResult>(`runs/${seg(id)}/oracle-results`, q),
  getReport: (id: string, o: Opts = {}) => apiRequest<ReportOut>(`runs/${seg(id)}/report`, o),

  // ---------------------------------------------------------------- approvals
  listCaseApprovals: (caseId: string, q: ApprovalQuery = {}) => page<ApprovalOut>(`cases/${seg(caseId)}/approvals`, q, approvalFilters(q)),
  listProjectApprovals: (projectId: string, q: ApprovalQuery = {}) =>
    page<ApprovalOut>(`projects/${seg(projectId)}/approvals`, q, approvalFilters(q)),
  getApproval: (id: string, o: Opts = {}) => apiRequest<ApprovalOut>(`approvals/${seg(id)}`, o),
  decideApproval: (id: string, body: ApprovalDecision) =>
    apiRequest<ApprovalOut>(`approvals/${seg(id)}/decide`, { method: "POST", json: body }),

  // ---------------------------------------------------------------- capsules
  createCapsule: (runId: string, body: CapsuleCreate) =>
    apiRequest<CapsuleOut>(`runs/${seg(runId)}/capsules`, {
      method: "POST",
      json: body,
      idempotencyKey: body.idempotency_key,
    }),
  getCapsule: (id: string, o: Opts = {}) => apiRequest<CapsuleOut>(`capsules/${seg(id)}`, o),
  getCapsuleManifest: (id: string, o: Opts = {}) => apiRequest<CapsuleManifestOut>(`capsules/${seg(id)}/manifest`, o),
  /** Deployment-wide public half of the capsule signing key (Ed25519, SubjectPublicKeyInfo PEM). */
  getSigningKey: (o: Opts = {}) => apiRequest<SigningKeyOut>("capsules/signing-key", o),
  replayCapsule: (id: string, body: ReplayRequest) =>
    apiRequest<RunOut>(`capsules/${seg(id)}/replays`, { method: "POST", json: body, idempotencyKey: body.idempotency_key }),
  verifyFix: (id: string, body: VerifyFixRequest) =>
    apiRequest<RunOut>(`capsules/${seg(id)}/verify-fix`, {
      method: "POST",
      json: body,
      idempotencyKey: body.idempotency_key,
    }),

  // ---------------------------------------------------------------- audit / admin / capabilities
  listAudit: (projectId: string, q: PageQuery = {}) => page<AuditEventOut>(`projects/${seg(projectId)}/audit`, q),
  createAuditExport: (projectId: string, body: AuditExportCreate) =>
    apiRequest<AuditExportOut>(`projects/${seg(projectId)}/audit-exports`, { method: "POST", json: body }),
  listWorkers: async (o: Opts = {}) => {
    const value = await apiRequest<WorkerOut[] | Page<WorkerOut>>("admin/workers", o);
    return asPage(value).items;
  },
  listWorkerPools: async (o: Opts = {}) => {
    const value = await apiRequest<WorkerPoolOut[] | Page<WorkerPoolOut>>("worker-pools", o);
    return asPage(value).items;
  },
  getWorkerPoolHealth: (id: string, o: Opts = {}) => apiRequest<WorkerPoolOut>(`worker-pools/${seg(id)}/health`, o),
  capabilities: (o: Opts = {}) => apiRequest<CapabilitiesOut>("capabilities", o),
  adapters: async (o: Opts = {}) => asPage(await apiRequest<AdapterOut[] | Page<AdapterOut>>("adapters", o)).items,
  /** Owners pass their project (INSTALL_ADAPTER approvals are per project); operators may omit it. */
  validateAdapter: (manifest: AdapterManifest, projectId?: string | null) =>
    apiRequest<AdapterValidationOut>("adapters/validate", {
      method: "POST",
      json: { manifest },
      query: { project_id: projectId || undefined },
    }),

  // ---------------------------------------------------------------- integrations (FP-21, FP-22)
  listIntegrations: async (projectId: string, o: Opts = {}) =>
    asPage(await apiRequest<IntegrationOut[] | Page<IntegrationOut>>(`projects/${seg(projectId)}/integrations`, o)).items,
  getIntegration: (projectId: string, provider: string, o: Opts = {}) =>
    apiRequest<IntegrationOut>(`projects/${seg(projectId)}/integrations/${seg(provider)}`, o),
  configureIntegration: (projectId: string, provider: string, body: IntegrationConfig) =>
    apiRequest<IntegrationOut>(`projects/${seg(projectId)}/integrations/${seg(provider)}`, { method: "PUT", json: body }),
  deleteIntegration: (projectId: string, provider: string) =>
    apiRequest<void>(`projects/${seg(projectId)}/integrations/${seg(provider)}`, { method: "DELETE" }),
  testIntegration: (projectId: string, provider: string) =>
    apiRequest<IntegrationTestOut>(`projects/${seg(projectId)}/integrations/${seg(provider)}/test`, { method: "POST" }),
  importGithubIssue: (body: GithubIssueImport) =>
    apiRequest<CaseOut>("integrations/github/issues/import", {
      method: "POST",
      json: body,
      idempotencyKey: body.idempotency_key ?? undefined,
    }),
  publishReport: (projectId: string, provider: string, body: IntegrationPublishRequest) =>
    apiRequest<ApprovalOut>(`projects/${seg(projectId)}/integrations/${seg(provider)}/publish`, {
      method: "POST",
      json: body,
      idempotencyKey: body.idempotency_key,
    }),
  listPublications: (projectId: string, q: PageQuery & { status?: string } = {}) =>
    page<PublicationOut>(`projects/${seg(projectId)}/publications`, q, { status: q.status || undefined }),
  getPublication: (id: string, o: Opts = {}) => apiRequest<PublicationOut>(`publications/${seg(id)}`, o),

  // ---------------------------------------------------------------- discovery (§21.8)
  listCampaigns: (projectId: string, q: PageQuery = {}) =>
    page<CampaignOut>(`projects/${seg(projectId)}/discovery/campaigns`, q),
  createCampaign: (projectId: string, body: CampaignCreate) =>
    apiRequest<CampaignOut>(`projects/${seg(projectId)}/discovery/campaigns`, {
      method: "POST",
      json: body,
      idempotencyKey: body.idempotency_key,
    }),
  getCampaign: (id: string, o: Opts = {}) => apiRequest<CampaignOut>(`discovery/campaigns/${seg(id)}`, o),
  campaignCommand: (id: string, command: "pause" | "resume" | "cancel") =>
    apiRequest<CampaignOut>(`discovery/campaigns/${seg(id)}/${command}`, { method: "POST" }),
  getCoverage: (id: string, o: Opts = {}) => apiRequest<CoverageOut>(`discovery/campaigns/${seg(id)}/coverage`, o),
  listFindings: (campaignId: string, q: PageQuery = {}) =>
    page<FindingOut>(`discovery/campaigns/${seg(campaignId)}/findings`, q),
  getFinding: (id: string, o: Opts = {}) => apiRequest<FindingOut>(`discovery/findings/${seg(id)}`, o),
  reviewFinding: (id: string, body: FindingReview) =>
    apiRequest<FindingOut>(`discovery/findings/${seg(id)}/review`, { method: "POST", json: body }),
  reproduceFinding: (id: string, body: FindingReproduce) =>
    apiRequest<FindingHandoff>(`discovery/findings/${seg(id)}/reproduce`, {
      method: "POST",
      json: body,
      idempotencyKey: body.idempotency_key,
    }),
  listInvariants: (projectId: string, q: PageQuery = {}) =>
    page<InvariantOut>(`projects/${seg(projectId)}/invariants`, q),
  createInvariant: (projectId: string, body: InvariantCreate) =>
    apiRequest<InvariantOut>(`projects/${seg(projectId)}/invariants`, { method: "POST", json: body }),
  listSchedules: (projectId: string, q: PageQuery = {}) =>
    page<ScheduleOut>(`projects/${seg(projectId)}/discovery/schedules`, q),
  createSchedule: (projectId: string, body: ScheduleCreate) =>
    apiRequest<ScheduleOut>(`projects/${seg(projectId)}/discovery/schedules`, { method: "POST", json: body }),
};

export type Api = typeof api;
