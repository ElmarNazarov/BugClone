/**
 * Typed BugClone REST API v1 client (Master spec §10.1, §10.3; REST table in the implementation
 * guide §7). It mirrors `bugclone_sdk.BugCloneClient` method for method (camelCase names).
 */
import { API_PREFIX, checkTransportSecurity, isBrowserRuntime, resolveApiUrl, resolveToken } from "./config.js";
import {
  ApprovalRequiredError,
  BugCloneApiError,
  ConflictError,
  ConnectionFailedError,
  GoneError,
  InvalidResponseError,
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
import { iterSSE } from "./sse.js";
import {
  CAMPAIGN_TERMINAL_STATUSES,
  RUN_TERMINAL_STATUSES,
  type AdapterManifest,
  type AdapterOut,
  type AdapterValidateRequest,
  type AnalysisOut,
  type ApprovalDecision,
  type ApprovalOut,
  type ApprovalStatus,
  type ArtifactOut,
  type ArtifactRole,
  type AuditEventOut,
  type AuditExportCreate,
  type AuditExportOut,
  type CampaignCreate,
  type CampaignOut,
  type CampaignStatus,
  type CapabilitiesOut,
  type CapsuleCreate,
  type CapsuleManifest,
  type CapsuleOut,
  type CaseArtifactOut,
  type CaseAttach,
  type CaseCreate,
  type CaseOut,
  type CasePatch,
  type CaseState,
  type CoverageOut,
  type DatasetOut,
  type DiscoverySpec,
  type DownloadLinkOut,
  type ExperimentCreate,
  type ExperimentOut,
  type FindingOut,
  type FindingReproduce,
  type FindingReproduceOut,
  type FindingReview,
  type FixProposalCreate,
  type FixProposalOut,
  type GithubIssueImport,
  type GithubIssuePublish,
  type HealthOut,
  type Hypothesis,
  type IntegrationConfig,
  type IntegrationOut,
  type IntegrationTestOut,
  type InvariantCreate,
  type InvariantOut,
  type MeOut,
  type MemberOut,
  type MemberSet,
  type Observation,
  type OracleResult,
  type Page,
  type PlanSubmit,
  type ProjectCreate,
  type ProjectOut,
  type ProjectPatch,
  type ReadyOut,
  type ReplayRequest,
  type ReportOut,
  type RunCreate,
  type RunEventOut,
  type RunOut,
  type RunRetry,
  type RunStatus,
  type ScheduleCreate,
  type ScheduleOut,
  type SourceCreate,
  type SourceOut,
  type TestPlan,
  type TokenCreate,
  type TokenOut,
  type VerifyFixRequest,
  type VisualComparisonOut,
  type WebhookAck,
  type WithOptionalKey,
  type WorkerOut,
  type WorkerPoolOut,
} from "./types.js";

export const DEFAULT_TIMEOUT_MS = 30_000;
export const SSE_CONNECT_TIMEOUT_MS = 30_000;
export const DEFAULT_MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024;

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
  /** Iterate every item of a cursor-paginated list: `client.paginate((c) => client.listCases(pid, { cursor: c }))`. */
  async *paginate<T>(fetchPage: (cursor: string | undefined) => Promise<Page<T>>): AsyncGenerator<T> {
    let cursor: string | undefined;
    const seen = new Set<string>();
    for (;;) {
      const page = await fetchPage(cursor);
      yield* page.items;
      const next = page.next_cursor;
      if (!next || seen.has(next)) return;
      seen.add(next);
      cursor = next;
    }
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

  /** `GET /tokens`. */
  async listTokens(): Promise<TokenOut[]> {
    return decodeList(await this.t.request("GET", `${API_PREFIX}/tokens`), "TokenOut");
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

  /** `POST /projects/{id}/members`. */
  async setMember(projectId: string, body: MemberSet, options: KeyOptions = {}): Promise<MemberOut> {
    return decode(
      await this.post(`${API_PREFIX}/projects/${seg(projectId)}/members`, createBody(body), options),
      "MemberOut",
    );
  }

  /** `GET /projects/{id}/members`. */
  async listMembers(projectId: string): Promise<MemberOut[]> {
    return decodeList(await this.get(`${API_PREFIX}/projects/${seg(projectId)}/members`), "MemberOut");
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

  /** `GET /artifacts/{id}` (sanitized metadata). */
  async getArtifact(artifactId: string): Promise<ArtifactOut> {
    return decode(await this.get(`${API_PREFIX}/artifacts/${seg(artifactId)}`), "ArtifactOut");
  }

  /** `POST /artifacts/{id}/download-link` → short-lived signed link. */
  async createDownloadLink(artifactId: string, options: KeyOptions = {}): Promise<DownloadLinkOut> {
    return decode(
      await this.post(`${API_PREFIX}/artifacts/${seg(artifactId)}/download-link`, undefined, options),
      "DownloadLinkOut",
    );
  }

  private downloadTarget(
    artifactId: string,
    token: string | undefined,
    link: DownloadLinkOut | undefined,
  ): { path: string; query?: Record<string, QueryValue>; absoluteUrl?: string } {
    if (token !== undefined) {
      return { path: `${API_PREFIX}/artifacts/${seg(artifactId)}/download`, query: { token } };
    }
    const url = link?.url ?? "";
    if (/^[a-z][a-z0-9+.-]*:/iu.test(url) || url.startsWith("//")) {
      const target = new URL(url, this.baseUrl);
      if (target.origin !== new URL(this.baseUrl).origin) {
        throw new ValidationFailedError("download link points to another origin; refusing to send credentials");
      }
      return { path: "", absoluteUrl: target.toString() };
    }
    if (!url.startsWith("/")) throw new InvalidResponseError("download link is not an absolute path");
    return { path: url };
  }

  private async downloadStream(
    artifactId: string,
    options: { token?: string | undefined; maxBytes?: number | undefined; signal?: AbortSignal | undefined },
    sink: (chunk: Uint8Array) => Promise<void> | void,
  ): Promise<number> {
    const maxBytes = options.maxBytes ?? DEFAULT_MAX_DOWNLOAD_BYTES;
    const link = options.token === undefined ? await this.createDownloadLink(artifactId) : undefined;
    const target = this.downloadTarget(artifactId, options.token, link);
    const response = await this.t.stream("GET", target.path, {
      query: target.query,
      absoluteUrl: target.absoluteUrl,
      headers: { Accept: "*/*" },
      signal: options.signal,
    });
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

  /** `GET /cases/{id}/artifacts`. */
  async listCaseArtifacts(caseId: string): Promise<CaseArtifactOut[]> {
    return decodeList(await this.get(`${API_PREFIX}/cases/${seg(caseId)}/artifacts`), "CaseArtifactOut");
  }

  /** `POST /cases/{id}/analyze`: observations, hypotheses, missing inputs and a proposed plan. */
  async analyzeCase(caseId: string, options: KeyOptions = {}): Promise<AnalysisOut> {
    return decode(await this.post(`${API_PREFIX}/cases/${seg(caseId)}/analyze`, undefined, options), "AnalysisOut");
  }

  /** `GET /cases/{id}/analysis`. */
  async getAnalysis(caseId: string): Promise<AnalysisOut> {
    return decode(await this.get(`${API_PREFIX}/cases/${seg(caseId)}/analysis`), "AnalysisOut");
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

  /** `GET /runs/{id}/events?after=N` (JSON): events with `seq > after`. */
  async listRunEvents(runId: string, options: { after?: number } = {}): Promise<RunEventOut[]> {
    return decodeList(
      await this.get(`${API_PREFIX}/runs/${seg(runId)}/events`, { after: options.after ?? 0 }),
      "RunEventOut",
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
          for (const event of await this.listRunEvents(runId, { after: last })) {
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
        for (const event of await this.listRunEvents(runId, { after: last ?? 0 })) {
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
      () => this.getRun(runId),
      (run) => isRunTerminal(run.status) || (options.stopOn?.(run) ?? false),
      (run) => options.pollIntervalMs ?? Math.max(500, Math.min((run.next_poll_seconds ?? 2) * 1000, 30_000)),
      options,
      `run ${runId}`,
    );
  }

  // ------------------------------------------------------------------------------- approvals
  /** `GET /cases/{id}/approvals` (pending actions with scope hash and expiry). */
  async listCaseApprovals(caseId: string, options: { status?: ApprovalStatus } = {}): Promise<ApprovalOut[]> {
    return decodeList(
      await this.get(`${API_PREFIX}/cases/${seg(caseId)}/approvals`, { status: options.status }),
      "ApprovalOut",
    );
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

  /** `GET /capsules/{id}/manifest`. */
  async getCapsuleManifest(capsuleId: string): Promise<CapsuleManifest> {
    return decode(await this.get(`${API_PREFIX}/capsules/${seg(capsuleId)}/manifest`), "CapsuleManifest");
  }

  /** Poll until the capsule has an artifact, is blocked/revoked, or waits for an approval. */
  async waitForCapsule(capsuleId: string, options: WaitOptions = {}): Promise<CapsuleOut> {
    return this.poll(
      () => this.getCapsule(capsuleId),
      (c) => Boolean(c.artifact_id || c.pending_approval_id || c.revoked || c.verification_state === "BLOCKED"),
      () => options.pollIntervalMs ?? 2000,
      options,
      `capsule ${capsuleId}`,
    );
  }

  /** (Node) Download a ready capsule `.bcz` (throws `ApprovalRequiredError` while export approval is pending). */
  async downloadCapsule(capsuleId: string, dest: string, options: { overwrite?: boolean } = {}): Promise<string> {
    const capsule = await this.getCapsule(capsuleId);
    if (capsule.pending_approval_id) {
      throw new ApprovalRequiredError("capsule export requires human approval", {
        statusCode: 403,
        details: { approval_id: capsule.pending_approval_id },
      });
    }
    if (capsule.revoked) throw new ConflictError("capsule was revoked", { statusCode: 409 });
    if (!capsule.artifact_id) throw new ConflictError("capsule is not ready yet", { statusCode: 409 });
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

  /** `POST /adapters/validate`. `body` is an `AdapterValidateRequest` or a bare manifest. */
  async validateAdapter(body: AdapterValidateRequest | AdapterManifest, options: KeyOptions = {}): Promise<AdapterOut> {
    const request: AdapterValidateRequest =
      "manifest" in body && isRecord(body.manifest)
        ? (body as AdapterValidateRequest)
        : { manifest: body as AdapterManifest };
    return decode(await this.post(`${API_PREFIX}/adapters/validate`, createBody(request), options), "AdapterOut");
  }

  // ------------------------------------------------------------------------------- experiments / fixes / visual
  /** `POST /cases/{id}/experiments`. */
  async createExperiment(
    caseId: string,
    body: WithOptionalKey<ExperimentCreate>,
    options: KeyOptions = {},
  ): Promise<ExperimentOut> {
    const [payload, key] = withKey(body, options.idempotencyKey);
    return decode(
      await this.post(`${API_PREFIX}/cases/${seg(caseId)}/experiments`, createBody(payload), {
        ...options,
        idempotencyKey: key,
      }),
      "ExperimentOut",
    );
  }

  /** `GET /experiments/{id}`. */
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

  /** `GET /cases/{id}/visual-comparison`. */
  async getVisualComparison(caseId: string): Promise<VisualComparisonOut> {
    return decode(await this.get(`${API_PREFIX}/cases/${seg(caseId)}/visual-comparison`), "VisualComparisonOut");
  }

  /** `POST /cases/{id}/fix-proposals` (review-only diff). `body` may be a run id. */
  async createFixProposal(
    caseId: string,
    body: WithOptionalKey<FixProposalCreate> | string,
    options: KeyOptions = {},
  ): Promise<FixProposalOut> {
    const [payload, key] = withKey(typeof body === "string" ? { run_id: body } : body, options.idempotencyKey);
    return decode(
      await this.post(`${API_PREFIX}/cases/${seg(caseId)}/fix-proposals`, createBody(payload), {
        ...options,
        idempotencyKey: key,
      }),
      "FixProposalOut",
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

  /** `GET /projects/{id}/discovery/campaigns`. */
  async listCampaigns(projectId: string, options?: PageOptions): Promise<Page<CampaignOut>> {
    return decodePage(
      await this.get(`${API_PREFIX}/projects/${seg(projectId)}/discovery/campaigns`, pageQuery(options)),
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

  /** `GET /discovery/campaigns/{id}/findings`. */
  async listCampaignFindings(campaignId: string, options?: PageOptions): Promise<Page<FindingOut>> {
    return decodePage(
      await this.get(`${API_PREFIX}/discovery/campaigns/${seg(campaignId)}/findings`, pageQuery(options)),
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

  /** `POST /discovery/findings/{id}/reproduce` → deduplicated case/run handle or approval. */
  async reproduceFinding(
    findingId: string,
    body: WithOptionalKey<FindingReproduce> = {},
    options: KeyOptions = {},
  ): Promise<FindingReproduceOut> {
    const [payload, key] = withKey(body, options.idempotencyKey);
    return decode(
      await this.post(`${API_PREFIX}/discovery/findings/${seg(findingId)}/reproduce`, createBody(payload), {
        ...options,
        idempotencyKey: key,
      }),
      "FindingReproduceOut",
    );
  }

  /** Poll until the campaign is terminal, paused or waiting for approval/input. */
  async waitForCampaign(campaignId: string, options: WaitOptions = {}): Promise<CampaignOut> {
    const waiting = new Set(["PAUSED", "WAITING_APPROVAL", "WAITING_INPUT"]);
    return this.poll(
      () => this.getCampaign(campaignId),
      (c) => isCampaignTerminal(c.status) || waiting.has(c.status),
      () => options.pollIntervalMs ?? 5000,
      options,
      `campaign ${campaignId}`,
    );
  }

  /** `GET /projects/{id}/invariants`. */
  async listInvariants(projectId: string, options?: PageOptions): Promise<Page<InvariantOut>> {
    return decodePage(
      await this.get(`${API_PREFIX}/projects/${seg(projectId)}/invariants`, pageQuery(options)),
      "InvariantOut",
    );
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
    fetchOnce: () => Promise<T>,
    done: (value: T) => boolean,
    interval: (value: T) => number,
    options: WaitOptions,
    what: string,
  ): Promise<T> {
    const deadline = options.timeoutMs === undefined ? undefined : Date.now() + options.timeoutMs;
    for (;;) {
      const value = await fetchOnce();
      if (done(value)) return value;
      let delay = interval(value);
      if (deadline !== undefined) {
        const remaining = deadline - Date.now();
        if (remaining <= 0) throw new WaitTimeoutError(`timed out waiting for ${what}`);
        delay = Math.min(delay, remaining);
      }
      await this.t.sleep(delay, options.signal);
      if (deadline !== undefined && Date.now() >= deadline) {
        const last = await fetchOnce();
        if (done(last)) return last;
        throw new WaitTimeoutError(`timed out waiting for ${what}`);
      }
    }
  }
}
