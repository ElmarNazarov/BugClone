/** Typed wrappers for the REST v1 routes (implementation guide §7). */
import { apiRequest, asPage, seg, type RequestOptions } from "@/lib/api/client";
import type {
  AdapterManifest,
  AdapterOut,
  AnalysisOut,
  ApprovalDecision,
  ApprovalOut,
  ArtifactOut,
  ArtifactRole,
  AuditEventOut,
  AuditExportCreate,
  CampaignCreate,
  CampaignOut,
  CapabilitiesOut,
  CapsuleCreate,
  CapsuleOut,
  CaseArtifactOut,
  CaseAttach,
  CaseCreate,
  CaseOut,
  CasePatch,
  CaseState,
  CoverageOut,
  DatasetOut,
  DownloadLinkOut,
  FindingOut,
  FindingReproduce,
  FindingReview,
  HealthOut,
  Hypothesis,
  InvariantCreate,
  InvariantOut,
  MemberOut,
  MemberSet,
  MeOut,
  Observation,
  OracleResult,
  Page,
  PlanSubmit,
  ProjectCreate,
  ProjectOut,
  ProjectPatch,
  ReplayRequest,
  ReportOut,
  RunCreate,
  RunEventOut,
  RunOut,
  RunRetry,
  ScheduleCreate,
  ScheduleOut,
  SourceCreate,
  SourceOut,
  TokenCreate,
  TokenOut,
  VerifyFixRequest,
  VisualComparisonOut,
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
  getVisualComparison: (caseId: string, o: Opts = {}) =>
    apiRequest<VisualComparisonOut>(`cases/${seg(caseId)}/visual-comparison`, o),

  // ---------------------------------------------------------------- runs
  startRun: (caseId: string, body: RunCreate) =>
    apiRequest<RunOut>(`cases/${seg(caseId)}/runs`, { method: "POST", json: body, idempotencyKey: body.idempotency_key }),
  listCaseRuns: (caseId: string, q: PageQuery = {}) => page<RunOut>(`cases/${seg(caseId)}/runs`, q),
  getRun: (id: string, o: Opts = {}) => apiRequest<RunOut>(`runs/${seg(id)}`, o),
  cancelRun: (id: string, idempotencyKey: string) =>
    apiRequest<RunOut>(`runs/${seg(id)}/cancel`, { method: "POST", idempotencyKey }),
  retryRun: (id: string, body: RunRetry) =>
    apiRequest<RunOut>(`runs/${seg(id)}/retry`, { method: "POST", json: body, idempotencyKey: body.idempotency_key }),
  listRunEvents: async (id: string, after: number, o: Opts = {}) =>
    asPage(await apiRequest<Page<RunEventOut> | RunEventOut[]>(`runs/${seg(id)}/events`, { query: { after }, ...o })),
  getDatasets: (id: string, o: Opts = {}) => apiRequest<DatasetOut>(`runs/${seg(id)}/datasets`, o),
  listOracleResults: (id: string, q: PageQuery = {}) => page<OracleResult>(`runs/${seg(id)}/oracle-results`, q),
  getReport: (id: string, o: Opts = {}) => apiRequest<ReportOut>(`runs/${seg(id)}/report`, o),

  // ---------------------------------------------------------------- approvals
  listCaseApprovals: (caseId: string, q: PageQuery = {}) => page<ApprovalOut>(`cases/${seg(caseId)}/approvals`, q),
  listProjectApprovals: (projectId: string, q: PageQuery & { status?: string } = {}) =>
    page<ApprovalOut>(`projects/${seg(projectId)}/approvals`, q, { status: q.status }),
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
  getCapsuleManifest: (id: string, o: Opts = {}) =>
    apiRequest<Record<string, unknown>>(`capsules/${seg(id)}/manifest`, o),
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
    apiRequest<Record<string, unknown>>(`projects/${seg(projectId)}/audit-exports`, { method: "POST", json: body }),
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
  validateAdapter: (manifest: AdapterManifest) =>
    apiRequest<AdapterOut>("adapters/validate", { method: "POST", json: { manifest } }),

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
    apiRequest<Record<string, unknown>>(`discovery/findings/${seg(id)}/reproduce`, {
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
