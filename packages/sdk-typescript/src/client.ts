/**
 * Typed BugClone REST API v1 client (Master spec §10.1, §10.3; REST table in the implementation
 * guide §7). It mirrors `bugclone_sdk.BugCloneClient` method for method (camelCase names).
 */
import {
  API_PREFIX,
  checkTransportSecurity,
  isBrowserRuntime,
  resolveApiUrl,
  resolveLink,
  resolveToken,
} from "./config.js";
import {
  ApprovalInvalidError,
  ApprovalRequiredError,
  BugCloneApiError,
  ConflictError,
  ConnectionFailedError,
  GoneError,
  InvalidResponseError,
  PolicyDeniedError,
  ServerError,
  ServerUnavailableError,
  ValidationFailedError,
  WaitTimeoutError,
  concatBytes,
  isRecord,
} from "./errors.js";
import {
  DEFAULT_RETRY,
  Transport,
  defaultSleep,
  isAbortError,
  newKey,
  type QueryValue,
  type RetryPolicy,
  type Sleep,
} from "./http.js";
import { collect, listPage, paginate, type CollectOptions, type PageFetcher, type PaginateOptions } from "./paging.js";
import { verifyCapsuleSignature, type KeySource, type SignatureCheck } from "./signing.js";
import { iterSSE } from "./sse.js";
import {
  CAMPAIGN_TERMINAL_STATUSES,
  CONFLICT_TRUST,
  FIX_PROPOSAL_FINAL_STATUSES,
  RUN_TERMINAL_STATUSES,
  type AdapterManifest,
  type AdapterOut,
  type AdapterValidateRequest,
  type AdapterValidationOut,
  type AnalysisOut,
  type ApprovalDecision,
  type ApprovalOut,
  type ApprovalStatus,
  type ApprovalType,
  type ArtifactOut,
  type ArtifactRole,
  type ArtifactStatus,
  type AuditEventOut,
  type AuditExportCreate,
  type AuditExportOut,
  type CampaignCreate,
  type CampaignOut,
  type CampaignStatus,
  type CapabilitiesOut,
  type CapsuleCreate,
  type CapsuleManifestOut,
  type CapsuleOut,
  type CaseArtifactOut,
  type CaseAttach,
  type CaseCreate,
  type CaseOut,
  type CasePatch,
  type CaseState,
  type ConflictResolutionCreate,
  type ConflictResolutionOut,
  type ConflictTrust,
  type CoverageOut,
  type DataClassification,
  type DatasetOut,
  type DiscoverySpec,
  type DownloadLinkOut,
  type EvidenceConflict,
  type ExperimentCreate,
  type ExperimentOut,
  type FindingOut,
  type FindingReproduce,
  type FindingReproduceOut,
  type FindingReview,
  type FindingSeverity,
  type FindingStatus,
  type FixProposalCreate,
  type FixProposalRecord,
  type GithubIssueImport,
  type GithubIssuePublish,
  type GroundingRequest,
  type GroundingResultOut,
  type HealthOut,
  type Hypothesis,
  type IntegrationConfig,
  type IntegrationOut,
  type IntegrationPublishRequest,
  type IntegrationTestOut,
  type InvariantCreate,
  type InvariantOut,
  type InvariantReviewStatus,
  type ListPage,
  type ManualCorrectionCreate,
  type MaskedArtifactViewOut,
  type MeOut,
  type MemberOut,
  type MemberSet,
  type Observation,
  type OracleResult,
  type OverlayOut,
  type OverlayRequest,
  type Page,
  type PageLike,
  type PlanSubmit,
  type ProjectCreate,
  type ProjectOut,
  type ProjectPatch,
  type PublicationOut,
  type PullRequestCreate,
  type ReadyOut,
  type ReplayRequest,
  type ReportOut,
  type RetentionRunOut,
  type RunCreate,
  type RunEventOut,
  type RunKind,
  type RunOut,
  type RunResume,
  type RunRetry,
  type RunStatus,
  type ScheduleCreate,
  type ScheduleOut,
  type SigningKeyOut,
  type SourceCreate,
  type SourceOut,
  type TestPlan,
  type TokenCreate,
  type TokenOut,
  type VerifyFixRequest,
  type VisualComparisonOut,
  type VisualMask,
  type VisualTimelineOut,
  type WebhookAck,
  type WithOptionalKey,
  type WorkerOut,
  type WorkerPoolOut,
} from "./types.js";

export const DEFAULT_TIMEOUT_MS = 30_000;
export const SSE_CONNECT_TIMEOUT_MS = 30_000;
export const DEFAULT_MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024;
/** Largest page `GET /runs/{id}/events` serves (the JSON catch-up of `streamEvents` uses it). */
export const MAX_EVENT_PAGE = 1000;

export interface ClientOptions {
  /** API origin; default `BUGCLONE_API_URL` or `http://127.0.0.1:7460`. */
  baseUrl?: string;
  /** Bearer token; default `BUGCLONE_TOKEN` or `{BUGCLONE_HOME}/token` (Node only). */
  token?: string | null;
  /** `{BUGCLONE_HOME}` used to find the token file. */
  home?: string;
  /** Per-request timeout in milliseconds (default 30 s). */
  timeoutMs?: number;
  retry?: Partial<RetryPolicy>;
  /** Allow plain HTTP to a non-loopback host (default: `BUGCLONE_ALLOW_INSECURE_HTTP`). */
  allowInsecureHttp?: boolean;
  /** Custom fetch (tests, proxies). TLS validation is always the runtime's default. */
  fetch?: typeof globalThis.fetch;
  /** Custom sleep (tests). */
  sleep?: Sleep;
  userAgent?: string;
  /**
   * Browsers cannot keep an API token secret. The client refuses to run with a token in a browser
   * runtime unless this is set (Master spec §10.1: browser sessions use cookies, not tokens).
   */
  dangerouslyAllowBrowser?: boolean;
}

export interface PageOptions {
  limit?: number;
  cursor?: string | null;
}

export interface KeyOptions {
  idempotencyKey?: string;
  signal?: AbortSignal;
}

export interface StreamEventsOptions {
  /** Yield events with `seq > after` (default: from the beginning). */
  after?: number;
  /** Keep following until a `run_terminal` event (default true). */
  follow?: boolean;
  maxReconnects?: number;
  reconnectDelayMs?: number;
  signal?: AbortSignal;
}

export interface WaitOptions {
  timeoutMs?: number;
  pollIntervalMs?: number;
  signal?: AbortSignal;
}

export interface RunEventsOptions {
  /** Events with `seq > after` (default 0). */
  after?: number;
  /** 1..1000 (server default 100). */
  limit?: number;
  /** A previous page's `next_cursor` (the last sequence number returned); overrides `after`. */
  cursor?: string | null;
}

export interface VisualComparisonOptions {
  /** Reference screenshot artifact id (default: the case's latest `reference_screenshot`). */
  expected?: string;
  /** Actual screenshot artifact id (default: the case's latest `screenshot`). */
  actual?: string;
  /** Regions excluded from the diff, as normalized boxes. */
  masks?: readonly VisualMask[];
  /** Per-channel tolerance 0..255. */
  threshold?: number;
}

export type UploadInput = Blob | Uint8Array | ArrayBuffer | string;

const MEDIA_TYPES: Record<string, string> = {
  png: "image/png",
  jpg: "image/jpeg",
  jpeg: "image/jpeg",
  webp: "image/webp",
  gif: "image/gif",
  pdf: "application/pdf",
  mp4: "video/mp4",
  webm: "video/webm",
  har: "application/json",
  json: "application/json",
  txt: "text/plain",
  log: "text/plain",
  md: "text/markdown",
  yaml: "application/yaml",
  yml: "application/yaml",
  zip: "application/zip",
  bcz: "application/zip",
  sql: "application/sql",
  patch: "text/x-diff",
  diff: "text/x-diff",
};

/** Encode one path segment; ids are opaque and must never alter the route. */
export function seg(value: string): string {
  const text = String(value);
  if (!text || text.trim() !== text) {
    throw new ValidationFailedError("identifier must be a non-empty string without surrounding whitespace");
  }
  return encodeURIComponent(text);
}

function pageQuery(options: PageOptions | undefined): Record<string, QueryValue> {
  const limit = options?.limit;
  if (limit !== undefined && (!Number.isInteger(limit) || limit < 1 || limit > 100)) {
    throw new ValidationFailedError("limit must be between 1 and 100");
  }
  return { limit, cursor: options?.cursor ?? undefined };
}

function eventQuery(options: RunEventsOptions): Record<string, QueryValue> {
  const limit = options.limit;
  if (limit !== undefined && (!Number.isInteger(limit) || limit < 1 || limit > MAX_EVENT_PAGE)) {
    throw new ValidationFailedError(`limit must be between 1 and ${MAX_EVENT_PAGE}`);
  }
  let after = options.after ?? 0;
  if (options.cursor !== undefined && options.cursor !== null) {
    if (!/^\d+$/u.test(options.cursor)) throw new ValidationFailedError("run event cursor must be a sequence number");
    after = Number(options.cursor);
  }
  return { after, limit };
}

function maskParam(mask: VisualMask): string {
  if (typeof mask === "string") return mask;
  if (mask.length !== 4 || !mask.every((value) => Number.isFinite(value))) {
    throw new ValidationFailedError("a mask is four numbers x0,y0,x1,y1");
  }
  return mask.map((value) => String(value)).join(",");
}

function statusOf(value: unknown): string | undefined {
  if (!isRecord(value)) return undefined;
  const status = value["status"] ?? value["verification_state"];
  return typeof status === "string" ? status : undefined;
}

/** Drop `undefined`/`null` members (pydantic `exclude_none` semantics for create bodies). */
function createBody<T extends object>(body: T): Record<string, unknown> {
  return Object.fromEntries(Object.entries(body).filter(([, value]) => value !== undefined && value !== null));
}

/** Pick the idempotency key (explicit > body field > generated) and mirror it into the body. */
function withKey<T extends { idempotency_key?: string | null }>(
  body: T,
  explicit: string | undefined,
): [T & { idempotency_key: string }, string] {
  const key = explicit ?? body.idempotency_key ?? newKey();
  return [{ ...body, idempotency_key: key }, key];
}

const REVISION_REF = /^(?:source:[A-Za-z0-9_-]{1,100}|commit:[0-9a-f]{7,64}|snapshot:sha256:[0-9a-f]{64})$/u;
const SERVICE_NAME = /^[a-z][a-z0-9-]{0,30}$/u;
/** `bugclone_domain.models.api.MAX_VARIANTS`. */
export const MAX_EXPERIMENT_VARIANTS = 8;

function checkVariant(value: string): void {
  const sep = value.indexOf("=");
  const service = sep < 0 ? "" : value.slice(0, sep);
  const image = sep < 0 ? "" : value.slice(sep + 1);
  if (sep < 0 || !SERVICE_NAME.test(service))
    throw new ValidationFailedError(`variant must be '<service>=<image>': ${value}`);
  if (!image || image.length > 300 || /\s/u.test(image) || image.startsWith("-")) {
    throw new ValidationFailedError(`variant image is not a valid image reference: ${value}`);
  }
  if (image.includes("@")) {
    if (!/^[^@]+@sha256:[0-9a-f]{64}$/u.test(image)) {
      throw new ValidationFailedError(`variant digest must be @sha256:<64 hex>: ${value}`);
    }
    return;
  }
  const last = image.slice(image.lastIndexOf("/") + 1);
  if (!last.includes(":")) throw new ValidationFailedError(`variant image must be pinned by tag or digest: ${value}`);
  const tag = last.slice(last.lastIndexOf(":") + 1);
  if (tag === "" || tag === "latest")
    throw new ValidationFailedError(`variant image must not use the latest tag: ${value}`);
}

/** The contracts 0.11 rules of `ExperimentCreate` (`fault`, `variants`, `baseline_ref`, `variant_ref`). */
function checkExperiment(body: WithOptionalKey<ExperimentCreate>): void {
  const variants = body.variants ?? [];
  if (variants.length > MAX_EXPERIMENT_VARIANTS) {
    throw new ValidationFailedError(`at most ${MAX_EXPERIMENT_VARIANTS} variants`);
  }
  variants.forEach(checkVariant);
  if (new Set(variants).size !== variants.length) throw new ValidationFailedError("variants must not repeat");
  for (const [name, ref] of [
    ["baseline_ref", body.baseline_ref],
    ["variant_ref", body.variant_ref],
  ] as const) {
    if (ref !== undefined && ref !== null && !REVISION_REF.test(ref)) {
      throw new ValidationFailedError(`${name} must be source:<id>, commit:<sha> or snapshot:sha256:<hex>`);
    }
  }
  if (body.fault) {
    if (body.kind !== "fault_injection") {
      throw new ValidationFailedError("fault is only valid for fault_injection experiments");
    }
    if (body.fault_profile && Object.keys(body.fault_profile).length > 0) {
      throw new ValidationFailedError("give either fault or fault_profile, not both");
    }
  }
  if (variants.length > 0 && body.kind !== "version_variant") {
    throw new ValidationFailedError("variants are only valid for version_variant experiments");
  }
  if (body.kind === "version_variant" && variants.length === 0) {
    throw new ValidationFailedError("version_variant experiments need at least one variant");
  }
  if (body.variant_ref != null && body.kind !== "differential") {
    throw new ValidationFailedError("variant_ref is only valid for differential experiments");
  }
  if (body.baseline_ref != null && body.kind !== "differential" && body.kind !== "version_variant") {
    throw new ValidationFailedError("baseline_ref is only valid for differential and version_variant experiments");
  }
  if (body.baseline_ref != null && body.baseline_ref === body.variant_ref) {
    throw new ValidationFailedError("baseline_ref and variant_ref must differ");
  }
}

export function isRunTerminal(status: RunStatus): boolean {
  return (RUN_TERMINAL_STATUSES as readonly string[]).includes(status);
}

export function isCampaignTerminal(status: CampaignStatus): boolean {
  return (CAMPAIGN_TERMINAL_STATUSES as readonly string[]).includes(status);
}

async function readJson(response: Response): Promise<unknown> {
  const text = await response.text();
  if (text === "") return undefined;
  try {
    return JSON.parse(text);
  } catch {
    throw new InvalidResponseError("API response is not valid JSON", {
      statusCode: response.status,
      requestId: response.headers.get("X-Request-ID") ?? undefined,
    });
  }
}

function mismatch(what: string, response: Response): InvalidResponseError {
  return new InvalidResponseError(`API response does not match ${what}`, {
    statusCode: response.status,
    requestId: response.headers.get("X-Request-ID") ?? undefined,
  });
}

async function decode<T>(response: Response, what: string): Promise<T> {
  const payload = await readJson(response);
  if (!isRecord(payload)) throw mismatch(what, response);
  return payload as T;
}

/** Accept a JSON array or a `Page` object (the REST table does not fix every list shape). */
async function decodeList<T>(response: Response, what: string): Promise<T[]> {
  let payload = await readJson(response);
  if (isRecord(payload) && Array.isArray(payload["items"])) payload = payload["items"];
  if (!Array.isArray(payload)) throw mismatch(`list[${what}]`, response);
  return payload as T[];
}

async function decodePage<T>(response: Response, what: string): Promise<Page<T>> {
  const payload = await readJson(response);
  if (Array.isArray(payload)) return { items: payload as T[], next_cursor: null };
  if (!isRecord(payload) || !Array.isArray(payload["items"])) throw mismatch(`Page[${what}]`, response);
  const next = payload["next_cursor"];
  if (next !== undefined && next !== null && typeof next !== "string") throw mismatch(`Page[${what}]`, response);
  return { items: payload["items"] as T[], next_cursor: (next as string | null | undefined) ?? null };
}

/** A `Page` (or bare array) as a `ListPage`: an array that also carries `next_cursor`. */
async function decodeListPage<T>(response: Response, what: string): Promise<ListPage<T>> {
  const page = await decodePage<T>(response, what);
  return listPage(page.items, page.next_cursor ?? null);
}

function parseEvent(data: string): RunEventOut {
  let value: unknown;
  try {
    value = JSON.parse(data);
  } catch {
    throw new InvalidResponseError("malformed run event: not JSON");
  }
  if (!isRecord(value) || typeof value["seq"] !== "number" || typeof value["event_type"] !== "string") {
    throw new InvalidResponseError("malformed run event: seq and event_type are required");
  }
  return value as unknown as RunEventOut;
}

function guessMediaType(name: string): string {
  const ext = name.includes(".") ? name.slice(name.lastIndexOf(".") + 1).toLowerCase() : "";
  return MEDIA_TYPES[ext] ?? "application/octet-stream";
}

function basename(path: string): string {
  const parts = path.split(/[\\/]/u);
  return parts[parts.length - 1] || "upload.bin";
}

/** Typed async client: `const client = new BugCloneClient(); await client.getRun(id)`. */
export class BugCloneClient {
  readonly baseUrl: string;
  private readonly t: Transport;

  constructor(options: ClientOptions = {}) {
    if (isBrowserRuntime() && !options.dangerouslyAllowBrowser) {
      if (options.token) {
        throw new ValidationFailedError(
          "refusing to use an API token in a browser runtime; tokens must stay server-side " +
            "(set dangerouslyAllowBrowser only for trusted, non-public pages)",
        );
      }
    }
    const url = resolveApiUrl(options.baseUrl);
    checkTransportSecurity(url, options.allowInsecureHttp);
    const fetchImpl = options.fetch ?? globalThis.fetch?.bind(globalThis);
    if (typeof fetchImpl !== "function") {
      throw new ValidationFailedError("no fetch implementation available; pass options.fetch");
    }
    this.baseUrl = url;
    const token = resolveToken(options.token, options.home);
    token.catch(() => undefined);
    this.t = new Transport({
      baseUrl: url,
      token,
      fetch: fetchImpl,
      retry: { ...DEFAULT_RETRY, ...options.retry },
      timeoutMs: options.timeoutMs ?? DEFAULT_TIMEOUT_MS,
      sleep: options.sleep ?? defaultSleep,
      userAgent: options.userAgent,
    });
  }

  toString(): string {
    return `BugCloneClient(${this.baseUrl})`;
  }

  // ------------------------------------------------------------------------------- generic helpers
  /**
   * Iterate every item of a cursor-paginated list: `client.paginate((c) => client.listCases(pid, { cursor: c }))`.
   * Works with every list method that takes `cursor` and returns a `Page` or a `ListPage`; stops on the
   * last page or a repeated cursor. `options.cursor` starts somewhere other than the first page.
   */
  paginate<T>(fetchPage: PageFetcher<T>, options: PaginateOptions = {}): AsyncGenerator<T> {
    return paginate(fetchPage, options);
  }

  /**
   * Read a cursor-paginated list into one `ListPage`: every page, or at most `options.maxPages` pages
   * (the result's `next_cursor` then continues; it is `null` once the last page was read).
   */
  collect<T>(fetchPage: PageFetcher<T>, options: CollectOptions = {}): Promise<ListPage<T>> {
    return collect(fetchPage, options);
  }

  // ------------------------------------------------------------------------------- health / identity
  /** `GET /healthz`: process liveness. */
  async healthz(): Promise<HealthOut> {
    return decode(await this.t.request("GET", "/healthz"), "HealthOut");
  }

  /** `GET /readyz`: a 503 carrying `ReadyOut` is returned (`ready=false`), not thrown. */
  async readyz(): Promise<ReadyOut> {
    const response = await this.t.request("GET", "/readyz", { okStatuses: new Set([503]), retryable: false });
    if (response.status === 503) {
      try {
        const payload = await readJson(response);
        return isRecord(payload) ? (payload as unknown as ReadyOut) : { ready: false };
      } catch {
        return { ready: false };
      }
    }
    return decode(response, "ReadyOut");
  }

  /** `GET /me`: the authenticated principal and its roles. */
  async me(): Promise<MeOut> {
    return decode(await this.t.request("GET", `${API_PREFIX}/me`), "MeOut");
  }

  // ------------------------------------------------------------------------------- tokens
  /** `POST /tokens`. The plaintext `token` is returned exactly once. */
  async createToken(body: TokenCreate, options: KeyOptions = {}): Promise<TokenOut> {
    return decode(await this.post(`${API_PREFIX}/tokens`, createBody(body), options), "TokenOut");
  }

  /** `GET /tokens` (one page; `next_cursor` continues, or use `paginate`). */
  async listTokens(options?: PageOptions): Promise<ListPage<TokenOut>> {
    return decodeListPage(await this.get(`${API_PREFIX}/tokens`, pageQuery(options)), "TokenOut");
  }

  /** `DELETE /tokens/{id}`. */
  async revokeToken(tokenId: string): Promise<void> {
    await this.t.request("DELETE", `${API_PREFIX}/tokens/${seg(tokenId)}`);
  }

  // ------------------------------------------------------------------------------- projects
  /** `POST /projects`. */
  async createProject(body: ProjectCreate, options: KeyOptions = {}): Promise<ProjectOut> {
    if (!body.name) throw new ValidationFailedError("project name is required");
    return decode(await this.post(`${API_PREFIX}/projects`, createBody(body), options), "ProjectOut");
  }

  /** `GET /projects` (accessible projects only). */
  async listProjects(options?: PageOptions): Promise<Page<ProjectOut>> {
    return decodePage(await this.get(`${API_PREFIX}/projects`, pageQuery(options)), "ProjectOut");
  }

  /** `GET /projects/{id}`. */
  async getProject(projectId: string): Promise<ProjectOut> {
    return decode(await this.get(`${API_PREFIX}/projects/${seg(projectId)}`), "ProjectOut");
  }

  /** `PATCH /projects/{id}` with `If-Match: <version>` (409 `VersionConflictError` when stale). */
  async updateProject(
    projectId: string,
    body: ProjectPatch,
    options: KeyOptions & { version: number },
  ): Promise<ProjectOut> {
    const response = await this.t.request("PATCH", `${API_PREFIX}/projects/${seg(projectId)}`, {
      json: body,
      headers: { "If-Match": String(options.version) },
      idempotencyKey: options.idempotencyKey,
      signal: options.signal,
    });
    return decode(response, "ProjectOut");
  }

  /** `DELETE /projects/{id}` → 202 with the DELETE_PROJECT approval a human must decide. */
  async deleteProject(projectId: string, options: KeyOptions = {}): Promise<ApprovalOut> {
    const response = await this.t.request("DELETE", `${API_PREFIX}/projects/${seg(projectId)}`, {
      idempotencyKey: options.idempotencyKey,
      signal: options.signal,
    });
    return decode(response, "ApprovalOut");
  }

  /**
   * `POST /projects/{id}/retention-runs` (project owner): apply the retention policy now (FP-32).
   * `dryRun` reports what would be deleted without deleting anything.
   */
  async runRetention(projectId: string, options: KeyOptions & { dryRun?: boolean } = {}): Promise<RetentionRunOut> {
    return decode(
      await this.post(
        `${API_PREFIX}/projects/${seg(projectId)}/retention-runs`,
        { dry_run: options.dryRun ?? false },
        options,
      ),
      "RetentionRunOut",
    );
  }

  /** `POST /projects/{id}/members`. */
  async setMember(projectId: string, body: MemberSet, options: KeyOptions = {}): Promise<MemberOut> {
    return decode(
      await this.post(`${API_PREFIX}/projects/${seg(projectId)}/members`, createBody(body), options),
      "MemberOut",
    );
  }

  /** `GET /projects/{id}/members` (one page; `next_cursor` continues). */
  async listMembers(projectId: string, options?: PageOptions): Promise<ListPage<MemberOut>> {
    return decodeListPage(
      await this.get(`${API_PREFIX}/projects/${seg(projectId)}/members`, pageQuery(options)),
      "MemberOut",
    );
  }

  /** `DELETE /projects/{id}/members/{principal}`. */
  async removeMember(projectId: string, principalId: string): Promise<void> {
    await this.t.request("DELETE", `${API_PREFIX}/projects/${seg(projectId)}/members/${seg(principalId)}`);
  }

  // ------------------------------------------------------------------------------- sources
  /** `POST /projects/{id}/sources` (git revision snapshot; no code is executed). */
  async createSource(projectId: string, body: SourceCreate, options: KeyOptions = {}): Promise<SourceOut> {
    return decode(
      await this.post(`${API_PREFIX}/projects/${seg(projectId)}/sources`, createBody(body), options),
      "SourceOut",
    );
  }

  /** `GET /projects/{id}/sources`. */
  async listSources(projectId: string, options?: PageOptions): Promise<Page<SourceOut>> {
    return decodePage(
      await this.get(`${API_PREFIX}/projects/${seg(projectId)}/sources`, pageQuery(options)),
      "SourceOut",
    );
  }

  /** `GET /sources/{id}`. */
  async getSource(sourceId: string): Promise<SourceOut> {
    return decode(await this.get(`${API_PREFIX}/sources/${seg(sourceId)}`), "SourceOut");
  }

  // ------------------------------------------------------------------------------- artifacts
  /**
   * `POST /projects/{id}/artifacts` (multipart). The server quarantines, validates and scans it.
   * `file` is a Blob, bytes, or (Node) a file path; the body is rebuilt for every retry.
   */
  async uploadArtifact(
    projectId: string,
    file: UploadInput,
    options: KeyOptions & { role: ArtifactRole; mediaType?: string; filename?: string },
  ): Promise<ArtifactOut> {
    let blob: Blob;
    let name: string;
    if (typeof file === "string") {
      const fs = await import("node:fs");
      const info = await fs.promises.stat(file).catch(() => undefined);
      if (!info?.isFile()) throw new ValidationFailedError("upload path is not a regular file");
      blob = await fs.openAsBlob(file);
      name = options.filename ?? basename(file);
    } else if (file instanceof Blob) {
      blob = file;
      name = options.filename ?? ((file as { name?: unknown }).name as string | undefined) ?? "upload.bin";
    } else {
      blob = new Blob([file instanceof Uint8Array ? new Uint8Array(file) : new Uint8Array(file)]);
      name = options.filename ?? "upload.bin";
    }
    const partType = options.mediaType ?? (blob.type || guessMediaType(name));
    const typed = new Blob([blob], { type: partType });
    const body = (): FormData => {
      const form = new FormData();
      form.set("role", options.role);
      if (options.mediaType) form.set("media_type", options.mediaType);
      form.set("file", typed, name);
      return form;
    };
    const response = await this.t.request("POST", `${API_PREFIX}/projects/${seg(projectId)}/artifacts`, {
      body,
      idempotencyKey: options.idempotencyKey,
      signal: options.signal,
    });
    return decode(response, "ArtifactOut");
  }

  /** `GET /projects/{id}/artifacts?role=&status=&classification=` (default: every status except DELETED). */
  async listProjectArtifacts(
    projectId: string,
    options: PageOptions & { role?: ArtifactRole; status?: ArtifactStatus; classification?: DataClassification } = {},
  ): Promise<Page<ArtifactOut>> {
    const query = {
      ...pageQuery(options),
      role: options.role,
      status: options.status,
      classification: options.classification,
    };
    return decodePage(await this.get(`${API_PREFIX}/projects/${seg(projectId)}/artifacts`, query), "ArtifactOut");
  }

  /** `GET /artifacts/{id}` (sanitized metadata). */
  async getArtifact(artifactId: string): Promise<ArtifactOut> {
    return decode(await this.get(`${API_PREFIX}/artifacts/${seg(artifactId)}`), "ArtifactOut");
  }

  /**
   * `GET /artifacts/{id}/masked-view`: a JSON dataset/evidence artifact as the caller's role may see it.
   * Values above the role's `max_visible_level` are masked (never hashed); `secret` values always are.
   * The read is audited.
   */
  async getMaskedArtifactView(artifactId: string): Promise<MaskedArtifactViewOut> {
    return decode(await this.get(`${API_PREFIX}/artifacts/${seg(artifactId)}/masked-view`), "MaskedArtifactViewOut");
  }

  /**
   * `POST /artifacts/{id}/download-link` → short-lived signed link. The API returns a server-relative
   * path; the returned `url` is resolved against this client's API origin so any HTTP client can use
   * it. A link to another origin is refused (`ValidationFailedError`).
   */
  async createDownloadLink(artifactId: string, options: KeyOptions = {}): Promise<DownloadLinkOut> {
    const link = await decode<DownloadLinkOut>(
      await this.post(`${API_PREFIX}/artifacts/${seg(artifactId)}/download-link`, undefined, options),
      "DownloadLinkOut",
    );
    if (typeof link.url !== "string") throw new InvalidResponseError("download link has no url");
    return { ...link, url: resolveLink(this.baseUrl, link.url) };
  }

  private async downloadResponse(
    artifactId: string,
    token: string | undefined,
    signal: AbortSignal | undefined,
  ): Promise<Response> {
    const target =
      token !== undefined
        ? { path: `${API_PREFIX}/artifacts/${seg(artifactId)}/download`, query: { token } }
        : { path: "", absoluteUrl: (await this.createDownloadLink(artifactId)).url };
    return this.t.stream("GET", target.path, {
      query: "query" in target ? target.query : undefined,
      absoluteUrl: "absoluteUrl" in target ? target.absoluteUrl : undefined,
      headers: { Accept: "*/*" },
      signal,
    });
  }

  private async downloadStream(
    artifactId: string,
    options: { token?: string | undefined; maxBytes?: number | undefined; signal?: AbortSignal | undefined },
    sink: (chunk: Uint8Array) => Promise<void> | void,
  ): Promise<number> {
    const maxBytes = options.maxBytes ?? DEFAULT_MAX_DOWNLOAD_BYTES;
    const response = await this.downloadResponse(artifactId, options.token, options.signal);
    let total = 0;
    if (!response.body) return 0;
    const reader = response.body.getReader();
    try {
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        total += value.byteLength;
        if (total > maxBytes) throw new ValidationFailedError("download exceeds the configured size limit");
        await sink(value);
      }
    } finally {
      void reader.cancel().catch(() => undefined);
    }
    return total;
  }

  /** `GET /artifacts/{id}/download?token=` into memory (a download link is created when no token). */
  async downloadArtifact(
    artifactId: string,
    options: { token?: string; maxBytes?: number; signal?: AbortSignal } = {},
  ): Promise<Uint8Array> {
    const chunks: Uint8Array[] = [];
    await this.downloadStream(artifactId, options, (chunk) => {
      chunks.push(chunk);
    });
    return concatBytes(chunks);
  }

  /**
   * At most `maxBytes` of an artifact, for previews: reading stops at the cap and the rest is never
   * transferred. Unlike `downloadArtifact`, a larger artifact is not an error (`truncated` is true).
   */
  async downloadArtifactPrefix(
    artifactId: string,
    maxBytes: number,
    options: { token?: string; signal?: AbortSignal } = {},
  ): Promise<{ data: Uint8Array; truncated: boolean }> {
    if (!Number.isInteger(maxBytes) || maxBytes < 0) {
      throw new ValidationFailedError("maxBytes must be a non-negative integer");
    }
    const response = await this.downloadResponse(artifactId, options.token, options.signal);
    const chunks: Uint8Array[] = [];
    let total = 0;
    let truncated = false;
    if (!response.body) return { data: new Uint8Array(0), truncated };
    const reader = response.body.getReader();
    try {
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        const room = maxBytes - total;
        if (value.byteLength > room) {
          chunks.push(value.subarray(0, room));
          total += room;
          truncated = true;
          break;
        }
        chunks.push(value);
        total += value.byteLength;
      }
    } finally {
      void reader.cancel().catch(() => undefined);
    }
    return { data: concatBytes(chunks), truncated };
  }

  /** (Node) Stream an artifact to `dest` (written to `<dest>.part`, then renamed). */
  async downloadArtifactTo(
    artifactId: string,
    dest: string,
    options: { token?: string; maxBytes?: number; overwrite?: boolean; signal?: AbortSignal } = {},
  ): Promise<string> {
    const fs = await import("node:fs/promises");
    const path = await import("node:path");
    const target = path.resolve(dest);
    const exists = await fs.stat(target).then(
      () => true,
      () => false,
    );
    if (exists && !options.overwrite) {
      throw new ValidationFailedError("destination exists; pass overwrite: true to replace it");
    }
    await fs.mkdir(path.dirname(target), { recursive: true });
    const part = `${target}.part`;
    const handle = await fs.open(part, "w");
    let closed = false;
    try {
      await this.downloadStream(artifactId, options, async (chunk) => {
        await handle.write(chunk);
      });
      await handle.close();
      closed = true;
      await fs.rename(part, target);
    } finally {
      if (!closed) await handle.close().catch(() => undefined);
      await fs.rm(part, { force: true }).catch(() => undefined);
    }
    return target;
  }

  // ------------------------------------------------------------------------------- cases
  /** `POST /projects/{id}/cases`. The idempotency key is generated when omitted. */
  async createCase(projectId: string, body: CaseCreate, options: KeyOptions = {}): Promise<CaseOut> {
    const [payload, key] = withKey(body, options.idempotencyKey);
    return decode(
      await this.post(`${API_PREFIX}/projects/${seg(projectId)}/cases`, createBody(payload), {
        ...options,
        idempotencyKey: key,
      }),
      "CaseOut",
    );
  }

  /** `GET /projects/{id}/cases?state=`. */
  async listCases(projectId: string, options: PageOptions & { state?: CaseState } = {}): Promise<Page<CaseOut>> {
    const query = { ...pageQuery(options), state: options.state };
    return decodePage(await this.get(`${API_PREFIX}/projects/${seg(projectId)}/cases`, query), "CaseOut");
  }

  /** `GET /cases/{id}`. */
  async getCase(caseId: string): Promise<CaseOut> {
    return decode(await this.get(`${API_PREFIX}/cases/${seg(caseId)}`), "CaseOut");
  }

  /** `PATCH /cases/{id}` (`expected_version` guards against lost updates). */
  async updateCase(caseId: string, body: CasePatch, options: KeyOptions = {}): Promise<CaseOut> {
    const response = await this.t.request("PATCH", `${API_PREFIX}/cases/${seg(caseId)}`, {
      json: body,
      idempotencyKey: options.idempotencyKey,
      signal: options.signal,
    });
    return decode(response, "CaseOut");
  }

  /** `DELETE /cases/{id}` → 202 with the DELETE_CASE approval a human must decide. */
  async deleteCase(caseId: string, options: KeyOptions = {}): Promise<ApprovalOut> {
    const response = await this.t.request("DELETE", `${API_PREFIX}/cases/${seg(caseId)}`, {
      idempotencyKey: options.idempotencyKey,
      signal: options.signal,
    });
    return decode(response, "ApprovalOut");
  }

  /**
   * `POST /cases/{id}/artifacts`. `body` is a `CaseAttach` or an artifact id; with an id and no
   * role the artifact's own role is used.
   */
  async attachArtifact(
    caseId: string,
    body: CaseAttach | string,
    options: KeyOptions & { role?: ArtifactRole; locator?: Record<string, unknown> } = {},
  ): Promise<CaseArtifactOut> {
    let payload: CaseAttach;
    if (typeof body === "string") {
      const role = options.role ?? (await this.getArtifact(body)).role;
      payload = { artifact_id: body, role, ...(options.locator ? { locator: options.locator } : {}) } as CaseAttach;
    } else {
      payload = body;
    }
    return decode(
      await this.post(`${API_PREFIX}/cases/${seg(caseId)}/artifacts`, createBody(payload), options),
      "CaseArtifactOut",
    );
  }

  /** Shorthand for `attachArtifact` (§10.3 example). */
  async attach(caseId: string, artifactId: string, role?: ArtifactRole): Promise<CaseArtifactOut> {
    return this.attachArtifact(caseId, artifactId, role === undefined ? {} : { role });
  }

  /** `GET /cases/{id}/artifacts` (one page; `next_cursor` continues, or use `paginate`). */
  async listCaseArtifacts(caseId: string, options?: PageOptions): Promise<ListPage<CaseArtifactOut>> {
    return decodeListPage(
      await this.get(`${API_PREFIX}/cases/${seg(caseId)}/artifacts`, pageQuery(options)),
      "CaseArtifactOut",
    );
  }

  /** `POST /cases/{id}/analyze`: observations, hypotheses, missing inputs and a proposed plan. */
  async analyzeCase(caseId: string, options: KeyOptions = {}): Promise<AnalysisOut> {
    return decode(await this.post(`${API_PREFIX}/cases/${seg(caseId)}/analyze`, undefined, options), "AnalysisOut");
  }

  /** `GET /cases/{id}/analysis`. */
  async getAnalysis(caseId: string): Promise<AnalysisOut> {
    return decode(await this.get(`${API_PREFIX}/cases/${seg(caseId)}/analysis`), "AnalysisOut");
  }

  /**
   * Evidence conflicts of a case (FT-06), read from `getAnalysis` (`AnalysisOut.conflicts`).
   * `unresolvedOnly` keeps the conflicts a human has not resolved yet; `blocking` ones withhold planning.
   */
  async listConflicts(caseId: string, options: { unresolvedOnly?: boolean } = {}): Promise<EvidenceConflict[]> {
    const conflicts = (await this.getAnalysis(caseId)).conflicts ?? [];
    return options.unresolvedOnly ? conflicts.filter((conflict) => !conflict.resolved) : [...conflicts];
  }

  /**
   * `POST /cases/{id}/conflicts/{conflict_id}/resolution`: a human states which modality to trust
   * (`visual`, `machine`, `reported` or `both`); `body` may be the trust alone. Recorded as a `REPORTED`
   * observation; it never sets a verdict. Service principals are refused by the server.
   */
  async resolveConflict(
    caseId: string,
    conflictId: string,
    body: WithOptionalKey<ConflictResolutionCreate> | ConflictTrust,
    options: KeyOptions = {},
  ): Promise<ConflictResolutionOut> {
    const request = typeof body === "string" ? { trusted: body } : body;
    if (!(CONFLICT_TRUST as readonly string[]).includes(request.trusted)) {
      throw new ValidationFailedError(`trusted must be one of ${CONFLICT_TRUST.join(", ")}`);
    }
    const [payload, key] = withKey(request, options.idempotencyKey);
    return decode(
      await this.post(
        `${API_PREFIX}/cases/${seg(caseId)}/conflicts/${seg(conflictId)}/resolution`,
        createBody(payload),
        { ...options, idempotencyKey: key },
      ),
      "ConflictResolutionOut",
    );
  }

  /** `GET /cases/{id}/observations`. */
  async listObservations(caseId: string, options?: PageOptions): Promise<Page<Observation>> {
    return decodePage(
      await this.get(`${API_PREFIX}/cases/${seg(caseId)}/observations`, pageQuery(options)),
      "Observation",
    );
  }

  /** `GET /cases/{id}/hypotheses`. */
  async listHypotheses(caseId: string, options?: PageOptions): Promise<Page<Hypothesis>> {
    return decodePage(
      await this.get(`${API_PREFIX}/cases/${seg(caseId)}/hypotheses`, pageQuery(options)),
      "Hypothesis",
    );
  }

  /** `POST /cases/{id}/plans`: submit a human-written plan; a LAUNCH_PLAN approval is requested. */
  async submitPlan(caseId: string, plan: PlanSubmit | TestPlan, options: KeyOptions = {}): Promise<AnalysisOut> {
    const body: PlanSubmit = "plan" in plan && isRecord(plan.plan) ? (plan as PlanSubmit) : { plan: plan as TestPlan };
    return decode(
      await this.post(`${API_PREFIX}/cases/${seg(caseId)}/plans`, createBody(body), options),
      "AnalysisOut",
    );
  }

  // ------------------------------------------------------------------------------- runs
  /** `POST /cases/{id}/runs` → 202 `RunOut` job handle (same key + same request → same run). */
  async startRun(caseId: string, body: WithOptionalKey<RunCreate> = {}, options: KeyOptions = {}): Promise<RunOut> {
    const [payload, key] = withKey(body, options.idempotencyKey);
    return decode(
      await this.post(`${API_PREFIX}/cases/${seg(caseId)}/runs`, createBody(payload), {
        ...options,
        idempotencyKey: key,
      }),
      "RunOut",
    );
  }

  /** `GET /runs/{id}`: status, verdict, progress, budget, waiting reasons. */
  async getRun(runId: string): Promise<RunOut> {
    return decode(await this.get(`${API_PREFIX}/runs/${seg(runId)}`), "RunOut");
  }

  /** `GET /cases/{id}/runs`. */
  async listRuns(caseId: string, options?: PageOptions): Promise<Page<RunOut>> {
    return decodePage(await this.get(`${API_PREFIX}/cases/${seg(caseId)}/runs`, pageQuery(options)), "RunOut");
  }

  /** `GET /projects/{id}/runs?status=&kind=` (newest first). */
  async listProjectRuns(
    projectId: string,
    options: PageOptions & { status?: RunStatus; kind?: RunKind } = {},
  ): Promise<Page<RunOut>> {
    const query = { ...pageQuery(options), status: options.status, kind: options.kind };
    return decodePage(await this.get(`${API_PREFIX}/projects/${seg(projectId)}/runs`, query), "RunOut");
  }

  /**
   * `GET /runs/{id}/events?after=N&limit=M` (JSON): one page of events with `seq > after`.
   * `next_cursor` is the last returned sequence number when more events exist; pass it back as
   * `cursor` (or use `paginate`) to continue.
   */
  async listRunEvents(runId: string, options: RunEventsOptions = {}): Promise<ListPage<RunEventOut>> {
    return decodeListPage(
      await this.get(`${API_PREFIX}/runs/${seg(runId)}/events`, eventQuery(options)),
      "RunEventOut",
    );
  }

  /** Every event with `seq > after`, page by page (`MAX_EVENT_PAGE` per request). */
  private eventsAfter(runId: string, after: number): AsyncGenerator<RunEventOut> {
    return this.paginate((cursor) =>
      this.listRunEvents(runId, { after, limit: MAX_EVENT_PAGE, ...(cursor === undefined ? {} : { cursor }) }),
    );
  }

  /**
   * Follow `GET /runs/{id}/events` over SSE, yielding events with `seq > after` in order.
   *
   * Disconnects resume with `Last-Event-ID` (NFR-04) and duplicates are dropped. If the resume
   * cursor expired (HTTP 409/410) the client catches up through the JSON endpoint and continues.
   * A server answering with JSON instead of SSE is polled. The iterator ends after a
   * `run_terminal` event, or when the server closes the stream and `follow` is false.
   */
  async *streamEvents(runId: string, options: StreamEventsOptions = {}): AsyncGenerator<RunEventOut> {
    let last = options.after;
    let failures = 0;
    let delay = options.reconnectDelayMs ?? 1000;
    const maxReconnects = options.maxReconnects ?? 10;
    const follow = options.follow ?? true;
    const signal = options.signal;
    const path = `${API_PREFIX}/runs/${seg(runId)}/events`;
    for (;;) {
      const headers: Record<string, string> = { Accept: "text/event-stream", "Cache-Control": "no-cache" };
      if (last !== undefined) headers["Last-Event-ID"] = String(last);
      let polled = false;
      try {
        const response = await this.t.stream("GET", path, {
          headers,
          signal,
          connectTimeoutMs: SSE_CONNECT_TIMEOUT_MS,
        });
        if (!(response.headers.get("content-type") ?? "").includes("text/event-stream")) {
          polled = true;
          let payload = await readJson(response);
          if (isRecord(payload) && Array.isArray(payload["items"])) payload = payload["items"];
          if (!Array.isArray(payload)) throw new InvalidResponseError("run events response is neither SSE nor JSON");
          const events = (payload as unknown[]).map((item) => parseEvent(JSON.stringify(item)));
          for (const event of events.sort((a, b) => a.seq - b.seq)) {
            if (last === undefined || event.seq > last) {
              last = event.seq;
              yield event;
              if (event.event_type === "run_terminal") return;
            }
          }
        } else if (response.body) {
          try {
            for await (const sse of iterSSE(response.body)) {
              if (sse.retry !== undefined) delay = Math.max(100, sse.retry);
              if (!sse.data) continue;
              const event = parseEvent(sse.data);
              failures = 0;
              if (last !== undefined && event.seq <= last) continue;
              last = event.seq;
              yield event;
              if (event.event_type === "run_terminal") return;
            }
          } catch (error) {
            if (error instanceof RangeError) throw new InvalidResponseError(error.message, { cause: error });
            if (signal?.aborted || error instanceof BugCloneApiError) throw error;
            // The connection dropped mid-stream: reconnect with Last-Event-ID.
            throw new ConnectionFailedError("run event stream interrupted", { cause: error });
          }
        }
      } catch (error) {
        if (signal?.aborted || isAbortError(error)) throw error;
        if ((error instanceof GoneError || error instanceof ConflictError) && last !== undefined) {
          polled = true;
          for await (const event of this.eventsAfter(runId, last)) {
            if (event.seq > last) {
              last = event.seq;
              yield event;
              if (event.event_type === "run_terminal") return;
            }
          }
        } else if (
          error instanceof ConnectionFailedError ||
          error instanceof ServerUnavailableError ||
          error instanceof ServerError
        ) {
          failures += 1;
          if (failures > maxReconnects) {
            throw new ServerUnavailableError("run event stream lost; reconnect attempts exhausted", { cause: error });
          }
          await this.t.sleep(delay, signal);
          continue;
        } else {
          throw error;
        }
      }
      if (!follow) return;
      const run = await this.getRun(runId);
      if (isRunTerminal(run.status)) {
        // The stream closed without a terminal event (e.g. retention): catch up and stop.
        for await (const event of this.eventsAfter(runId, last ?? 0)) {
          if (last === undefined || event.seq > last) {
            last = event.seq;
            yield event;
          }
        }
        return;
      }
      const pollMs = Math.max(500, Math.min((run.next_poll_seconds ?? 2) * 1000, 30_000));
      await this.t.sleep(polled ? pollMs : delay, signal);
    }
  }

  /** §10.3 spelling of `streamEvents`: `for await (const e of client.events(runId, { fromSequence: 0 }))`. */
  events(
    runId: string,
    options: { fromSequence?: number; follow?: boolean; signal?: AbortSignal } = {},
  ): AsyncGenerator<RunEventOut> {
    return this.streamEvents(runId, {
      after: options.fromSequence ?? 0,
      ...(options.follow === undefined ? {} : { follow: options.follow }),
      ...(options.signal === undefined ? {} : { signal: options.signal }),
    });
  }

  /** `POST /runs/{id}/cancel`: idempotent acknowledgement; the state changes asynchronously. */
  async cancelRun(runId: string, options: KeyOptions = {}): Promise<RunOut> {
    return decode(await this.post(`${API_PREFIX}/runs/${seg(runId)}/cancel`, undefined, options), "RunOut");
  }

  /** `POST /runs/{id}/retry`. `body` is a `RunRetry` or a reason string. */
  async retryRun(runId: string, body: WithOptionalKey<RunRetry> | string, options: KeyOptions = {}): Promise<RunOut> {
    const [payload, key] = withKey(typeof body === "string" ? { reason: body } : body, options.idempotencyKey);
    return decode(
      await this.post(`${API_PREFIX}/runs/${seg(runId)}/retry`, createBody(payload), {
        ...options,
        idempotencyKey: key,
      }),
      "RunOut",
    );
  }

  /**
   * `POST /runs/{id}/resume` → 202: continue a `WAITING_INPUT` run after the missing input was supplied.
   * `body` is a `RunResume` or the reason (what was supplied, at most 500 characters; audited). 409
   * `ConflictError` when the run is not waiting for input; repeating it for the same pause is idempotent.
   */
  async resumeRun(runId: string, body: RunResume | string = {}, options: KeyOptions = {}): Promise<RunOut> {
    const payload: RunResume = typeof body === "string" ? { reason: body } : body;
    if (payload.reason !== undefined && payload.reason.length > 500) {
      throw new ValidationFailedError("the resume reason is at most 500 characters");
    }
    return decode(await this.post(`${API_PREFIX}/runs/${seg(runId)}/resume`, createBody(payload), options), "RunOut");
  }

  /** `GET /runs/{id}/datasets`: candidate metrics (never raw values). */
  async getRunDatasets(runId: string): Promise<DatasetOut> {
    return decode(await this.get(`${API_PREFIX}/runs/${seg(runId)}/datasets`), "DatasetOut");
  }

  /** `GET /runs/{id}/oracle-results`. */
  async listOracleResults(runId: string, options?: PageOptions): Promise<Page<OracleResult>> {
    return decodePage(
      await this.get(`${API_PREFIX}/runs/${seg(runId)}/oracle-results`, pageQuery(options)),
      "OracleResult",
    );
  }

  /** `GET /runs/{id}/report`: scoped reproduction report. */
  async getReport(runId: string): Promise<ReportOut> {
    return decode(await this.get(`${API_PREFIX}/runs/${seg(runId)}/report`), "ReportOut");
  }

  /** Poll until the run is terminal (or `stopOn(run)`); throws `WaitTimeoutError` after `timeoutMs`. */
  async waitForRun(runId: string, options: WaitOptions & { stopOn?: (run: RunOut) => boolean } = {}): Promise<RunOut> {
    return this.poll(
      "run",
      runId,
      () => this.getRun(runId),
      (run) => isRunTerminal(run.status) || (options.stopOn?.(run) ?? false),
      (run) => options.pollIntervalMs ?? Math.max(500, Math.min((run.next_poll_seconds ?? 2) * 1000, 30_000)),
      options,
    );
  }

  // ------------------------------------------------------------------------------- approvals
  /**
   * `GET /cases/{id}/approvals?status=&approval_type=`: one page of the case's (and its runs') approvals,
   * newest first. `status` filters on the effective status (expiry applied) and `approvalType` on the
   * type, both on the server. The page is filtered again locally, so an older API that ignores a filter
   * still yields only matching items (that page may then hold fewer than `limit` items).
   */
  async listCaseApprovals(
    caseId: string,
    options: PageOptions & { status?: ApprovalStatus; approvalType?: ApprovalType } = {},
  ): Promise<ListPage<ApprovalOut>> {
    const status = options.status?.toUpperCase() as ApprovalStatus | undefined;
    const approvalType = options.approvalType?.toUpperCase() as ApprovalType | undefined;
    const query = { ...pageQuery(options), status, approval_type: approvalType };
    const page = await decodeListPage<ApprovalOut>(
      await this.get(`${API_PREFIX}/cases/${seg(caseId)}/approvals`, query),
      "ApprovalOut",
    );
    if (status === undefined && approvalType === undefined) return page;
    return listPage(
      page.filter(
        (approval) =>
          (status === undefined || approval.status === status) &&
          (approvalType === undefined || approval.approval_type === approvalType),
      ),
      page.next_cursor,
    );
  }

  /** `GET /projects/{id}/approvals?status=&approval_type=`: the project's approval inbox (effective status). */
  async listProjectApprovals(
    projectId: string,
    options: PageOptions & { status?: ApprovalStatus; approvalType?: ApprovalType } = {},
  ): Promise<Page<ApprovalOut>> {
    const query = { ...pageQuery(options), status: options.status, approval_type: options.approvalType };
    return decodePage(await this.get(`${API_PREFIX}/projects/${seg(projectId)}/approvals`, query), "ApprovalOut");
  }

  /** `GET /approvals/{id}`. */
  async getApproval(approvalId: string): Promise<ApprovalOut> {
    return decode(await this.get(`${API_PREFIX}/approvals/${seg(approvalId)}`), "ApprovalOut");
  }

  /**
   * `POST /approvals/{id}/decide`: human decision bound to the reviewed scope hash. Service
   * principals are always refused by the server.
   */
  async decideApproval(approvalId: string, body: ApprovalDecision, options: KeyOptions = {}): Promise<ApprovalOut> {
    return decode(
      await this.post(`${API_PREFIX}/approvals/${seg(approvalId)}/decide`, createBody(body), options),
      "ApprovalOut",
    );
  }

  // ------------------------------------------------------------------------------- capsules
  /** `POST /runs/{id}/capsules` → 202 `CapsuleOut`; may throw `ApprovalRequiredError`. */
  async requestCapsule(
    runId: string,
    body: WithOptionalKey<CapsuleCreate> = {},
    options: KeyOptions = {},
  ): Promise<CapsuleOut> {
    const [payload, key] = withKey(body, options.idempotencyKey);
    return decode(
      await this.post(`${API_PREFIX}/runs/${seg(runId)}/capsules`, createBody(payload), {
        ...options,
        idempotencyKey: key,
      }),
      "CapsuleOut",
    );
  }

  /** `GET /capsules/{id}`: manifest/status, verified digest, artifact id. */
  async getCapsule(capsuleId: string): Promise<CapsuleOut> {
    return decode(await this.get(`${API_PREFIX}/capsules/${seg(capsuleId)}`), "CapsuleOut");
  }

  /** `GET /capsules/{id}/manifest` → `{ manifest_hash, manifest }` (409 `ConflictError` until it is built). */
  async getCapsuleManifest(capsuleId: string): Promise<CapsuleManifestOut> {
    const response = await this.get(`${API_PREFIX}/capsules/${seg(capsuleId)}/manifest`);
    const envelope = await decode<CapsuleManifestOut>(response, "CapsuleManifestOut");
    if (!isRecord(envelope.manifest)) throw mismatch("CapsuleManifestOut", response);
    return envelope;
  }

  /** Poll until the capsule has an artifact, is blocked/revoked, or waits for an approval. */
  async waitForCapsule(capsuleId: string, options: WaitOptions = {}): Promise<CapsuleOut> {
    return this.poll(
      "capsule",
      capsuleId,
      () => this.getCapsule(capsuleId),
      (c) => Boolean(c.artifact_id || c.pending_approval_id || c.revoked || c.verification_state === "BLOCKED"),
      () => options.pollIntervalMs ?? 2000,
      options,
    );
  }

  /**
   * `GET /capsules/signing-key`: the public half of the deployment's capsule signing key. Keep it to
   * verify capsules offline (`verifyCapsuleSignature` from this package). An API that predates
   * contracts 0.11 answers 404 `NotFoundError`.
   */
  async getSigningKey(): Promise<SigningKeyOut> {
    return decode(await this.get(`${API_PREFIX}/capsules/signing-key`), "SigningKeyOut");
  }

  /**
   * Check the Ed25519 signature of a capsule's stored manifest against the deployment's signing key.
   * The manifest is hashed as served (raw JSON text, number literals preserved) and must also match the
   * capsule's recorded `manifest_hash`. `options.key` is a pinned `SigningKeyOut` (or its JSON / PEM);
   * without it the key is fetched with `getSigningKey`. Verification runs locally (WebCrypto Ed25519).
   */
  async verifyCapsuleSignature(capsuleId: string, options: { key?: KeySource } = {}): Promise<SignatureCheck> {
    const capsule = await this.getCapsule(capsuleId);
    const response = await this.get(`${API_PREFIX}/capsules/${seg(capsuleId)}/manifest`);
    const text = await response.text();
    let envelope: unknown;
    try {
      envelope = JSON.parse(text);
    } catch {
      envelope = undefined;
    }
    if (!isRecord(envelope) || !isRecord(envelope["manifest"])) {
      throw mismatch("CapsuleManifestOut ({manifest_hash, manifest})", response);
    }
    const key = options.key ?? (await this.getSigningKey());
    return verifyCapsuleSignature(text, key, { expectedManifestHash: capsule.manifest_hash });
  }

  /**
   * (Node) Download a capsule `.bcz` once its `EXPORT_CAPSULE` approval allows it (the download consumes
   * it). The decision follows the export approval's *status* (the API keeps `pending_approval_id` after
   * the decision): `PENDING` throws `ApprovalRequiredError` (with `approvalId`), `APPROVED` downloads,
   * `REJECTED` throws `PolicyDeniedError`, `EXPIRED`/`SUPERSEDED` throw `ApprovalInvalidError` and
   * `CONSUMED` (the single-use approval was already used) throws `ConflictError`: request a new export
   * with `requestCapsule`. A revoked or privacy-blocked capsule throws `PolicyDeniedError`; a capsule
   * without an export request or not built yet throws `ConflictError`.
   */
  async downloadCapsule(capsuleId: string, dest: string, options: { overwrite?: boolean } = {}): Promise<string> {
    const capsule = await this.getCapsule(capsuleId);
    if (capsule.revoked) {
      throw new PolicyDeniedError("capsule was revoked", { statusCode: 403, details: { capsule_id: capsule.id } });
    }
    if (capsule.export_gate === "BLOCKED" || capsule.verification_state === "BLOCKED") {
      throw new PolicyDeniedError("capsule export is blocked by the privacy/verification gate", {
        statusCode: 403,
        details: {
          capsule_id: capsule.id,
          export_gate: capsule.export_gate,
          verification_state: capsule.verification_state,
        },
      });
    }
    if (!capsule.pending_approval_id) {
      throw new ConflictError("capsule export has not been requested; call requestCapsule first", {
        statusCode: 409,
        details: { capsule_id: capsule.id },
      });
    }
    const approval = await this.getApproval(capsule.pending_approval_id);
    const details = { approval_id: approval.id, capsule_id: capsule.id, approval_status: approval.status };
    switch (approval.status) {
      case "PENDING":
        throw new ApprovalRequiredError("capsule export requires human approval", { statusCode: 403, details });
      case "REJECTED":
        throw new PolicyDeniedError("the capsule export approval was rejected", { statusCode: 403, details });
      case "EXPIRED":
        throw new ApprovalInvalidError("the capsule export approval expired; request a new export", {
          statusCode: 403,
          code: "APPROVAL_EXPIRED",
          details,
        });
      case "SUPERSEDED":
        throw new ApprovalInvalidError("the capsule export approval was superseded; request a new export", {
          statusCode: 403,
          code: "APPROVAL_SCOPE_MISMATCH",
          details,
        });
      case "CONSUMED":
        throw new ConflictError("the single-use capsule export approval was already used; request a new export", {
          statusCode: 409,
          details,
        });
      case "APPROVED":
        break;
      default:
        throw new InvalidResponseError(`unknown export approval status ${String(approval.status)}`, { details });
    }
    if (!capsule.artifact_id) throw new ConflictError("capsule is not built yet", { statusCode: 409, details });
    return this.downloadArtifactTo(capsule.artifact_id, dest, options);
  }

  /** `POST /capsules/{id}/replays` → 202 new replay run. */
  async replayCapsule(
    capsuleId: string,
    body: WithOptionalKey<ReplayRequest> = {},
    options: KeyOptions = {},
  ): Promise<RunOut> {
    const [payload, key] = withKey(body, options.idempotencyKey);
    return decode(
      await this.post(`${API_PREFIX}/capsules/${seg(capsuleId)}/replays`, createBody(payload), {
        ...options,
        idempotencyKey: key,
      }),
      "RunOut",
    );
  }

  /** `POST /capsules/{id}/verify-fix` → 202 run comparing an approved patched source. */
  async verifyFix(
    capsuleId: string,
    body: WithOptionalKey<VerifyFixRequest> | string,
    options: KeyOptions = {},
  ): Promise<RunOut> {
    const [payload, key] = withKey(typeof body === "string" ? { source_id: body } : body, options.idempotencyKey);
    return decode(
      await this.post(`${API_PREFIX}/capsules/${seg(capsuleId)}/verify-fix`, createBody(payload), {
        ...options,
        idempotencyKey: key,
      }),
      "RunOut",
    );
  }

  // ------------------------------------------------------------------------------- integrations
  /** `POST /integrations/github/issues/import` → case draft. */
  async importGithubIssue(body: GithubIssueImport, options: KeyOptions = {}): Promise<CaseOut> {
    const [payload, key] = withKey(body, options.idempotencyKey);
    return decode(
      await this.post(`${API_PREFIX}/integrations/github/issues/import`, createBody(payload), {
        ...options,
        idempotencyKey: key,
      }),
      "CaseOut",
    );
  }

  /** `POST /integrations/github/issues/publish` → PUBLISH_ISSUE approval (nothing is posted before it). */
  async publishGithubIssue(body: WithOptionalKey<GithubIssuePublish>, options: KeyOptions = {}): Promise<ApprovalOut> {
    const [payload, key] = withKey(body, options.idempotencyKey);
    return decode(
      await this.post(`${API_PREFIX}/integrations/github/issues/publish`, createBody(payload), {
        ...options,
        idempotencyKey: key,
      }),
      "ApprovalOut",
    );
  }

  /** `PUT /projects/{id}/integrations/{provider}` (secrets only as references). */
  async configureIntegration(
    projectId: string,
    provider: string,
    body: IntegrationConfig,
    options: KeyOptions = {},
  ): Promise<IntegrationOut> {
    const response = await this.t.request(
      "PUT",
      `${API_PREFIX}/projects/${seg(projectId)}/integrations/${seg(provider)}`,
      {
        json: createBody(body),
        idempotencyKey: options.idempotencyKey,
        signal: options.signal,
      },
    );
    return decode(response, "IntegrationOut");
  }

  /** `POST /projects/{id}/integrations/{provider}/test`. */
  async testIntegration(projectId: string, provider: string, options: KeyOptions = {}): Promise<IntegrationTestOut> {
    return decode(
      await this.post(
        `${API_PREFIX}/projects/${seg(projectId)}/integrations/${seg(provider)}/test`,
        undefined,
        options,
      ),
      "IntegrationTestOut",
    );
  }

  /** `GET /projects/{id}/integrations` (secret references are never returned, only `has_secret`). */
  async listIntegrations(projectId: string): Promise<IntegrationOut[]> {
    return decodeList(await this.get(`${API_PREFIX}/projects/${seg(projectId)}/integrations`), "IntegrationOut");
  }

  /** `GET /projects/{id}/integrations/{provider}`. */
  async getIntegration(projectId: string, provider: string): Promise<IntegrationOut> {
    return decode(
      await this.get(`${API_PREFIX}/projects/${seg(projectId)}/integrations/${seg(provider)}`),
      "IntegrationOut",
    );
  }

  /** `DELETE /projects/{id}/integrations/{provider}` (project admin). */
  async deleteIntegration(projectId: string, provider: string, options: KeyOptions = {}): Promise<void> {
    await this.t.request("DELETE", `${API_PREFIX}/projects/${seg(projectId)}/integrations/${seg(provider)}`, {
      idempotencyKey: options.idempotencyKey,
      signal: options.signal,
    });
  }

  /**
   * `POST /projects/{id}/integrations/{provider}/publish` → 202 pending publication approval. A
   * terminal run's sanitized report is published (issue comment, GitHub check run or Slack message)
   * only after a human approves; follow it with `listPublications`.
   */
  async publishReport(
    projectId: string,
    provider: string,
    body: WithOptionalKey<IntegrationPublishRequest>,
    options: KeyOptions = {},
  ): Promise<ApprovalOut> {
    const [payload, key] = withKey(body, options.idempotencyKey);
    return decode(
      await this.post(
        `${API_PREFIX}/projects/${seg(projectId)}/integrations/${seg(provider)}/publish`,
        createBody(payload),
        { ...options, idempotencyKey: key },
      ),
      "ApprovalOut",
    );
  }

  /** `GET /projects/{id}/publications?status=` (outbound comments, check runs, messages, draft PRs). */
  async listPublications(
    projectId: string,
    options: PageOptions & { status?: string } = {},
  ): Promise<Page<PublicationOut>> {
    const query = { ...pageQuery(options), status: options.status?.toUpperCase() };
    return decodePage(await this.get(`${API_PREFIX}/projects/${seg(projectId)}/publications`, query), "PublicationOut");
  }

  /** `GET /publications/{id}`. */
  async getPublication(publicationId: string): Promise<PublicationOut> {
    return decode(await this.get(`${API_PREFIX}/publications/${seg(publicationId)}`), "PublicationOut");
  }

  /**
   * `POST /integrations/{provider}/webhooks`: relay a provider webhook verbatim (signature headers
   * included). Never retried: the provider owns redelivery.
   */
  async deliverWebhook(
    provider: string,
    payload: string | Uint8Array,
    options: { headers: Record<string, string>; contentType?: string; signal?: AbortSignal },
  ): Promise<WebhookAck> {
    const bytes = typeof payload === "string" ? new TextEncoder().encode(payload) : new Uint8Array(payload);
    const response = await this.t.request("POST", `${API_PREFIX}/integrations/${seg(provider)}/webhooks`, {
      body: () => new Blob([bytes]),
      headers: { ...options.headers, "Content-Type": options.contentType ?? "application/json" },
      retryable: false,
      signal: options.signal,
    });
    const value = await readJson(response);
    if (value === undefined) return { status: "accepted" };
    if (!isRecord(value)) throw mismatch("WebhookAck", response);
    // Provider-specific bodies (e.g. Slack's `{"ok": true}`) carry no status: they mean accepted.
    const ack = value as WebhookAck;
    return ack.status === undefined ? { ...ack, status: "accepted" } : ack;
  }

  // ------------------------------------------------------------------------------- operators / audit
  /** `GET /admin/workers`. */
  async listWorkers(): Promise<WorkerOut[]> {
    return decodeList(await this.get(`${API_PREFIX}/admin/workers`), "WorkerOut");
  }

  /** `GET /worker-pools`. */
  async listWorkerPools(): Promise<WorkerPoolOut[]> {
    return decodeList(await this.get(`${API_PREFIX}/worker-pools`), "WorkerPoolOut");
  }

  /** `GET /worker-pools/{id}/health`. */
  async getWorkerPoolHealth(poolId: string): Promise<WorkerPoolOut> {
    return decode(await this.get(`${API_PREFIX}/worker-pools/${seg(poolId)}/health`), "WorkerPoolOut");
  }

  /** `GET /projects/{id}/audit`. */
  async listAuditEvents(projectId: string, options?: PageOptions): Promise<Page<AuditEventOut>> {
    return decodePage(
      await this.get(`${API_PREFIX}/projects/${seg(projectId)}/audit`, pageQuery(options)),
      "AuditEventOut",
    );
  }

  /** `POST /projects/{id}/audit-exports`. */
  async createAuditExport(
    projectId: string,
    body: AuditExportCreate,
    options: KeyOptions = {},
  ): Promise<AuditExportOut> {
    return decode(
      await this.post(`${API_PREFIX}/projects/${seg(projectId)}/audit-exports`, createBody(body), options),
      "AuditExportOut",
    );
  }

  // ------------------------------------------------------------------------------- capabilities / adapters
  /** `GET /capabilities`. */
  async getCapabilities(): Promise<CapabilitiesOut> {
    return decode(await this.get(`${API_PREFIX}/capabilities`), "CapabilitiesOut");
  }

  /** `GET /adapters`. */
  async listAdapters(): Promise<AdapterOut[]> {
    return decodeList(await this.get(`${API_PREFIX}/adapters`), "AdapterOut");
  }

  /**
   * `POST /adapters/validate?project_id=`: validate a manifest and its distribution trust. Nothing is
   * installed or executed. With `projectId` (project owner) an allow-listed but unpinned adapter
   * yields HTTP 202 and an `INSTALL_ADAPTER` `approval_id` a human decides; without it the caller
   * needs `workers:admin`. `body` is an `AdapterValidateRequest` or a bare manifest.
   */
  async validateAdapter(
    body: AdapterValidateRequest | AdapterManifest,
    options: KeyOptions & { projectId?: string } = {},
  ): Promise<AdapterValidationOut> {
    const request: AdapterValidateRequest =
      "manifest" in body && isRecord(body.manifest)
        ? (body as AdapterValidateRequest)
        : { manifest: body as AdapterManifest };
    const response = await this.t.request("POST", `${API_PREFIX}/adapters/validate`, {
      query: { project_id: options.projectId },
      json: createBody(request),
      idempotencyKey: options.idempotencyKey,
      signal: options.signal,
    });
    return decode(response, "AdapterValidationOut");
  }

  // ------------------------------------------------------------------------------- experiments / fixes / visual
  /**
   * `POST /cases/{id}/experiments` → 202 queued experiment (200 on an idempotent replay). `kind` is
   * `flaky_repeat`, `fault_injection`, `cross_browser`, `event_order`, `differential` or
   * `version_variant`. Contracts 0.11 add the typed `fault` (`FaultProfile`; the free-form
   * `fault_profile` stays accepted), `variants` (`<service>=<pinned image>`, at most 8) and the pinned
   * `baseline_ref` / `variant_ref` revisions; their rules are checked locally before the request.
   */
  async createExperiment(
    caseId: string,
    body: WithOptionalKey<ExperimentCreate>,
    options: KeyOptions = {},
  ): Promise<ExperimentOut> {
    checkExperiment(body);
    const [payload, key] = withKey(body, options.idempotencyKey);
    return decode(
      await this.post(`${API_PREFIX}/cases/${seg(caseId)}/experiments`, createBody(payload), {
        ...options,
        idempotencyKey: key,
      }),
      "ExperimentOut",
    );
  }

  /** `GET /cases/{id}/experiments?status=`. */
  async listExperiments(
    caseId: string,
    options: PageOptions & { status?: RunStatus } = {},
  ): Promise<Page<ExperimentOut>> {
    const query = { ...pageQuery(options), status: options.status };
    return decodePage(await this.get(`${API_PREFIX}/cases/${seg(caseId)}/experiments`, query), "ExperimentOut");
  }

  /** `GET /experiments/{id}`: status and, once finished, the aggregated result (rates, CI, attempts). */
  async getExperiment(experimentId: string): Promise<ExperimentOut> {
    return decode(await this.get(`${API_PREFIX}/experiments/${seg(experimentId)}`), "ExperimentOut");
  }

  /** `POST /experiments/{id}/cancel`. */
  async cancelExperiment(experimentId: string, options: KeyOptions = {}): Promise<ExperimentOut> {
    return decode(
      await this.post(`${API_PREFIX}/experiments/${seg(experimentId)}/cancel`, undefined, options),
      "ExperimentOut",
    );
  }

  /** Poll until the experiment is terminal; throws `WaitTimeoutError` after `timeoutMs`. */
  async waitForExperiment(experimentId: string, options: WaitOptions = {}): Promise<ExperimentOut> {
    return this.poll(
      "experiment",
      experimentId,
      () => this.getExperiment(experimentId),
      (experiment) => isRunTerminal(experiment.status),
      () => options.pollIntervalMs ?? 2000,
      options,
    );
  }

  /**
   * `GET /cases/{id}/visual-comparison`: pixel/DOM comparison of two case screenshots. The API stores
   * the diff image as a derived artifact; the result never decides a verdict.
   */
  async getVisualComparison(caseId: string, options: VisualComparisonOptions = {}): Promise<VisualComparisonOut> {
    const threshold = options.threshold;
    if (threshold !== undefined && (!Number.isInteger(threshold) || threshold < 0 || threshold > 255)) {
      throw new ValidationFailedError("threshold must be between 0 and 255");
    }
    const masks = (options.masks ?? []).map(maskParam);
    const query = {
      expected: options.expected,
      actual: options.actual,
      mask: masks.length > 0 ? masks : undefined,
      threshold,
    };
    return decode(await this.get(`${API_PREFIX}/cases/${seg(caseId)}/visual-comparison`, query), "VisualComparisonOut");
  }

  /**
   * `GET /cases/{id}/visual-timeline` (FP-09): `NOT_BUILT`, `PENDING`, `READY` (with the timeline) or
   * `FAILED` (with `reason`). Images are served through the `*artifact_id` fields.
   */
  async getVisualTimeline(caseId: string): Promise<VisualTimelineOut> {
    return decode(await this.get(`${API_PREFIX}/cases/${seg(caseId)}/visual-timeline`), "VisualTimelineOut");
  }

  /**
   * `POST /cases/{id}/visual-timeline/ground`: locate an expected `text` and/or a DOM `selector`
   * (optionally in one `frame_id`). The result is evidence, never a verdict.
   */
  async groundVisual(caseId: string, body: GroundingRequest, options: KeyOptions = {}): Promise<GroundingResultOut> {
    if (!body.text && !body.selector) throw new ValidationFailedError("grounding needs text or a selector");
    return decode(
      await this.post(`${API_PREFIX}/cases/${seg(caseId)}/visual-timeline/ground`, createBody(body), options),
      "GroundingResultOut",
    );
  }

  /**
   * `POST /cases/{id}/visual-timeline/corrections`: a human correction of one visual observation
   * (`confirm`, `reject`, `replace_text` with `text`, `set_bbox` with `bbox`); returns the updated
   * timeline. The author is the caller.
   */
  async correctVisualObservation(
    caseId: string,
    body: ManualCorrectionCreate,
    options: KeyOptions = {},
  ): Promise<VisualTimelineOut> {
    if (body.action === "replace_text" && !body.text) throw new ValidationFailedError("replace_text needs text");
    if (body.action === "set_bbox" && !body.bbox) throw new ValidationFailedError("set_bbox needs a bbox");
    const [payload, key] = withKey(body, options.idempotencyKey);
    return decode(
      await this.post(`${API_PREFIX}/cases/${seg(caseId)}/visual-timeline/corrections`, createBody(payload), {
        ...options,
        idempotencyKey: key,
      }),
      "VisualTimelineOut",
    );
  }

  /**
   * `POST /cases/{id}/visual-timeline/overlays`: render overlays of frames (default: every frame) with
   * masks, optionally after a new expected/actual comparison. Each overlay PNG is an artifact.
   */
  async createVisualOverlays(caseId: string, body: OverlayRequest = {}, options: KeyOptions = {}): Promise<OverlayOut> {
    const [payload, key] = withKey(body, options.idempotencyKey);
    return decode(
      await this.post(`${API_PREFIX}/cases/${seg(caseId)}/visual-timeline/overlays`, createBody(payload), {
        ...options,
        idempotencyKey: key,
      }),
      "OverlayOut",
    );
  }

  /**
   * `POST /cases/{id}/fix-proposals` → 202 queued proposal (`PENDING`); `body` may be a run id. The
   * diff is generated by a worker, stored as an artifact and never applied; a draft pull request
   * needs `requestFixPullRequest` and a human-approved `CREATE_PULL_REQUEST` approval.
   */
  async createFixProposal(
    caseId: string,
    body: WithOptionalKey<FixProposalCreate> | string,
    options: KeyOptions = {},
  ): Promise<FixProposalRecord> {
    const [payload, key] = withKey(typeof body === "string" ? { run_id: body } : body, options.idempotencyKey);
    return decode(
      await this.post(`${API_PREFIX}/cases/${seg(caseId)}/fix-proposals`, createBody(payload), {
        ...options,
        idempotencyKey: key,
      }),
      "FixProposalRecord",
    );
  }

  /** `GET /cases/{id}/fix-proposals?status=` (`PENDING`, `PROPOSED`, `NEEDS_INPUT`, `REJECTED`, `FAILED`). */
  async listFixProposals(
    caseId: string,
    options: PageOptions & { status?: string } = {},
  ): Promise<Page<FixProposalRecord>> {
    const query = { ...pageQuery(options), status: options.status?.toUpperCase() };
    return decodePage(await this.get(`${API_PREFIX}/cases/${seg(caseId)}/fix-proposals`, query), "FixProposalRecord");
  }

  /** `GET /fix-proposals/{id}`. */
  async getFixProposal(proposalId: string): Promise<FixProposalRecord> {
    return decode(await this.get(`${API_PREFIX}/fix-proposals/${seg(proposalId)}`), "FixProposalRecord");
  }

  /** `POST /fix-proposals/{id}/reject` (409 `ConflictError` when already rejected). */
  async rejectFixProposal(proposalId: string, options: KeyOptions = {}): Promise<FixProposalRecord> {
    return decode(
      await this.post(`${API_PREFIX}/fix-proposals/${seg(proposalId)}/reject`, undefined, options),
      "FixProposalRecord",
    );
  }

  /**
   * `POST /fix-proposals/{id}/pull-request` → 202 pending `CREATE_PULL_REQUEST` approval. Nothing is
   * pushed or opened until a human approves; the integration worker then publishes the draft PR.
   */
  async requestFixPullRequest(
    proposalId: string,
    body: WithOptionalKey<PullRequestCreate>,
    options: KeyOptions = {},
  ): Promise<ApprovalOut> {
    const [payload, key] = withKey(body, options.idempotencyKey);
    return decode(
      await this.post(`${API_PREFIX}/fix-proposals/${seg(proposalId)}/pull-request`, createBody(payload), {
        ...options,
        idempotencyKey: key,
      }),
      "ApprovalOut",
    );
  }

  /** Poll until the proposal leaves `PENDING`; throws `WaitTimeoutError` after `timeoutMs`. */
  async waitForFixProposal(proposalId: string, options: WaitOptions = {}): Promise<FixProposalRecord> {
    const final = new Set<string>(FIX_PROPOSAL_FINAL_STATUSES);
    return this.poll(
      "fix_proposal",
      proposalId,
      () => this.getFixProposal(proposalId),
      (proposal) => final.has(proposal.status),
      () => options.pollIntervalMs ?? 2000,
      options,
    );
  }

  // ------------------------------------------------------------------------------- discovery
  /** `POST /projects/{id}/discovery/campaigns` (may wait for START_DISCOVERY approval). */
  async createCampaign(
    projectId: string,
    body: WithOptionalKey<CampaignCreate> | DiscoverySpec,
    options: KeyOptions = {},
  ): Promise<CampaignOut> {
    const request =
      "spec" in body && isRecord(body.spec)
        ? (body as WithOptionalKey<CampaignCreate>)
        : { spec: body as DiscoverySpec };
    const [payload, key] = withKey(request, options.idempotencyKey);
    return decode(
      await this.post(`${API_PREFIX}/projects/${seg(projectId)}/discovery/campaigns`, createBody(payload), {
        ...options,
        idempotencyKey: key,
      }),
      "CampaignOut",
    );
  }

  /** `GET /projects/{id}/discovery/campaigns?status=`. */
  async listCampaigns(
    projectId: string,
    options: PageOptions & { status?: CampaignStatus } = {},
  ): Promise<Page<CampaignOut>> {
    const query = { ...pageQuery(options), status: options.status };
    return decodePage(
      await this.get(`${API_PREFIX}/projects/${seg(projectId)}/discovery/campaigns`, query),
      "CampaignOut",
    );
  }

  /** `GET /discovery/campaigns/{id}`. */
  async getCampaign(campaignId: string): Promise<CampaignOut> {
    return decode(await this.get(`${API_PREFIX}/discovery/campaigns/${seg(campaignId)}`), "CampaignOut");
  }

  private async campaignCommand(campaignId: string, command: string, options: KeyOptions): Promise<CampaignOut> {
    return decode(
      await this.post(`${API_PREFIX}/discovery/campaigns/${seg(campaignId)}/${command}`, undefined, options),
      "CampaignOut",
    );
  }

  /** `POST /discovery/campaigns/{id}/pause`. */
  async pauseCampaign(campaignId: string, options: KeyOptions = {}): Promise<CampaignOut> {
    return this.campaignCommand(campaignId, "pause", options);
  }

  /** `POST /discovery/campaigns/{id}/resume`. */
  async resumeCampaign(campaignId: string, options: KeyOptions = {}): Promise<CampaignOut> {
    return this.campaignCommand(campaignId, "resume", options);
  }

  /** `POST /discovery/campaigns/{id}/cancel`. */
  async cancelCampaign(campaignId: string, options: KeyOptions = {}): Promise<CampaignOut> {
    return this.campaignCommand(campaignId, "cancel", options);
  }

  /** `GET /discovery/campaigns/{id}/coverage`. */
  async getCampaignCoverage(campaignId: string): Promise<CoverageOut> {
    return decode(await this.get(`${API_PREFIX}/discovery/campaigns/${seg(campaignId)}/coverage`), "CoverageOut");
  }

  /** `GET /discovery/campaigns/{id}/findings?status=&severity=`. */
  async listCampaignFindings(
    campaignId: string,
    options: PageOptions & { status?: FindingStatus; severity?: FindingSeverity } = {},
  ): Promise<Page<FindingOut>> {
    const query = { ...pageQuery(options), status: options.status, severity: options.severity };
    return decodePage(
      await this.get(`${API_PREFIX}/discovery/campaigns/${seg(campaignId)}/findings`, query),
      "FindingOut",
    );
  }

  /** `GET /discovery/findings/{id}`. */
  async getFinding(findingId: string): Promise<FindingOut> {
    return decode(await this.get(`${API_PREFIX}/discovery/findings/${seg(findingId)}`), "FindingOut");
  }

  /** `POST /discovery/findings/{id}/review`. */
  async reviewFinding(findingId: string, body: FindingReview, options: KeyOptions = {}): Promise<FindingOut> {
    return decode(
      await this.post(`${API_PREFIX}/discovery/findings/${seg(findingId)}/review`, createBody(body), options),
      "FindingOut",
    );
  }

  /**
   * `POST /discovery/findings/{id}/reproduce` → 202 the hand-off handle (BD-17, `FindingReproduceOut`).
   * The API creates (or reuses: `DEDUPLICATED`) one case per finding and submits the recorded action
   * sequence as test plan `plan_id`; the plan waits for a human `LAUNCH_PLAN` approval (`approval_id`,
   * status `WAITING_APPROVAL`) before a run is queued. `finding` is the finding after the hand-off. An
   * API that still answers the bare `FindingOut` (before contracts 0.11) is normalized into the same
   * shape (`status` `QUEUED`, `finding` set, `plan_id`/`approval_id` unknown). Findings that are not
   * reproducible answer 409 `ConflictError`.
   */
  async reproduceFinding(
    findingId: string,
    body: WithOptionalKey<FindingReproduce> = {},
    options: KeyOptions = {},
  ): Promise<FindingReproduceOut> {
    const [payload, key] = withKey(body, options.idempotencyKey);
    const response = await this.post(
      `${API_PREFIX}/discovery/findings/${seg(findingId)}/reproduce`,
      createBody(payload),
      { ...options, idempotencyKey: key },
    );
    const handoff = await decode<Record<string, unknown>>(response, "FindingReproduceOut");
    if (typeof handoff["finding_id"] === "string") return handoff as unknown as FindingReproduceOut;
    if (typeof handoff["id"] !== "string") throw mismatch("FindingReproduceOut", response);
    const finding = handoff as unknown as FindingOut;
    return {
      finding_id: finding.id,
      case_id: finding.case_id ?? null,
      run_id: null,
      approval_id: null,
      plan_id: null,
      status: "QUEUED",
      deduplicated: false,
      finding,
    };
  }

  /** Poll until the campaign is terminal, paused or waiting for approval/input. */
  async waitForCampaign(campaignId: string, options: WaitOptions = {}): Promise<CampaignOut> {
    const waiting = new Set(["PAUSED", "WAITING_APPROVAL", "WAITING_INPUT"]);
    return this.poll(
      "campaign",
      campaignId,
      () => this.getCampaign(campaignId),
      (c) => isCampaignTerminal(c.status) || waiting.has(c.status),
      () => options.pollIntervalMs ?? 5000,
      options,
    );
  }

  /** `GET /projects/{id}/invariants?review_status=&invariant_id=`. */
  async listInvariants(
    projectId: string,
    options: PageOptions & { reviewStatus?: InvariantReviewStatus; invariantId?: string } = {},
  ): Promise<Page<InvariantOut>> {
    const query = { ...pageQuery(options), review_status: options.reviewStatus, invariant_id: options.invariantId };
    return decodePage(await this.get(`${API_PREFIX}/projects/${seg(projectId)}/invariants`, query), "InvariantOut");
  }

  /** `POST /projects/{id}/invariants` (a new reviewed revision; running campaigns stay frozen). */
  async createInvariant(projectId: string, body: InvariantCreate, options: KeyOptions = {}): Promise<InvariantOut> {
    return decode(
      await this.post(`${API_PREFIX}/projects/${seg(projectId)}/invariants`, createBody(body), options),
      "InvariantOut",
    );
  }

  /** `GET /projects/{id}/discovery/schedules`. */
  async listSchedules(projectId: string, options?: PageOptions): Promise<Page<ScheduleOut>> {
    return decodePage(
      await this.get(`${API_PREFIX}/projects/${seg(projectId)}/discovery/schedules`, pageQuery(options)),
      "ScheduleOut",
    );
  }

  /** `POST /projects/{id}/discovery/schedules` (approved scoped schedule). */
  async createSchedule(projectId: string, body: ScheduleCreate, options: KeyOptions = {}): Promise<ScheduleOut> {
    return decode(
      await this.post(`${API_PREFIX}/projects/${seg(projectId)}/discovery/schedules`, createBody(body), options),
      "ScheduleOut",
    );
  }

  // ------------------------------------------------------------------------------- internals
  private get(path: string, query?: Record<string, QueryValue>): Promise<Response> {
    return this.t.request("GET", path, { query });
  }

  private post(path: string, json: unknown, options: KeyOptions): Promise<Response> {
    return this.t.request("POST", path, { json, idempotencyKey: options.idempotencyKey, signal: options.signal });
  }

  private async poll<T>(
    resource: string,
    resourceId: string,
    fetchOnce: () => Promise<T>,
    done: (value: T) => boolean,
    interval: (value: T) => number,
    options: WaitOptions,
  ): Promise<T> {
    const timeoutMs = options.timeoutMs;
    if (timeoutMs !== undefined && (!Number.isFinite(timeoutMs) || timeoutMs < 0)) {
      throw new ValidationFailedError("timeoutMs must not be negative");
    }
    const deadline = timeoutMs === undefined ? undefined : Date.now() + timeoutMs;
    const timedOut = (last: T): WaitTimeoutError => {
      const lastStatus = statusOf(last);
      const state = lastStatus ? ` (last status ${lastStatus})` : "";
      return new WaitTimeoutError(
        `timed out after ${(timeoutMs ?? 0) / 1000}s waiting for ${resource} ${resourceId}${state}`,
        { resource, resourceId, timeoutMs, last, lastStatus },
      );
    };
    for (;;) {
      const value = await fetchOnce();
      if (done(value)) return value;
      let delay = interval(value);
      if (deadline !== undefined) {
        const remaining = deadline - Date.now();
        if (remaining <= 0) throw timedOut(value);
        delay = Math.min(delay, remaining);
      }
      await this.t.sleep(delay, options.signal);
      if (deadline !== undefined && Date.now() >= deadline) {
        const last = await fetchOnce();
        if (done(last)) return last;
        throw timedOut(last);
      }
    }
  }
}
