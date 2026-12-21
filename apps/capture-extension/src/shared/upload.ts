// SPDX-License-Identifier: Apache-2.0
/**
 * Upload of a reviewed export to the configured BugClone API (REST v1, implementation guide §7):
 *   POST /api/v1/projects/{project_id}/artifacts   multipart: file, role, media_type -> ArtifactOut
 *   POST /api/v1/cases/{case_id}/artifacts          {artifact_id, role}           -> CaseArtifactOut (optional)
 * Artifacts are uploaded first, the evidence bundle last. Error envelopes are surfaced verbatim by
 * code/message; the token is only ever placed in the Authorization header.
 */
import type { ExportFile } from "./bundle.js";
import type { Settings } from "./types.js";

export type FetchLike = (input: string, init: RequestInit) => Promise<Response>;

export interface UploadedFile {
  name: string;
  role: ExportFile["role"];
  artifact_id: string;
  status: string;
  attached_to_case: boolean;
}

export interface UploadReport {
  files: UploadedFile[];
  bundle_artifact_id: string;
  case_id: string | null;
}

export class UploadError extends Error {
  constructor(
    message: string,
    readonly code: string,
    readonly httpStatus: number | null,
    readonly approvalId: string | null = null,
  ) {
    super(message);
    this.name = "UploadError";
  }
}

async function readError(res: Response): Promise<UploadError> {
  let code = `HTTP_${res.status}`;
  let message = res.statusText || "request failed";
  let approvalId: string | null = null;
  try {
    const body = (await res.json()) as { error?: { code?: string; message?: string; details?: Record<string, unknown> } };
    if (body?.error) {
      code = String(body.error.code ?? code);
      message = String(body.error.message ?? message).slice(0, 300);
      const a = body.error.details?.approval_id;
      approvalId = typeof a === "string" ? a : null;
    }
  } catch {
    /* non-JSON error body */
  }
  return new UploadError(message, code, res.status, approvalId);
}

function api(settings: Settings, path: string): string {
  return `${settings.api_base_url.replace(/\/+$/, "")}/api/v1${path}`;
}

export async function uploadExport(
  settings: Settings,
  files: ExportFile[],
  bundleFile: ExportFile,
  fetchImpl: FetchLike,
): Promise<UploadReport> {
  if (!settings.api_base_url || !settings.api_token || !settings.project_id) {
    throw new UploadError("upload is not configured (API URL, token and project id are required)", "NOT_CONFIGURED", null);
  }
  const headers = { Authorization: `Bearer ${settings.api_token}`, Accept: "application/json" };
  const uploaded: UploadedFile[] = [];
  for (const file of [...files, bundleFile]) {
    const form = new FormData();
    form.append("file", new File([file.data as Uint8Array<ArrayBuffer>], file.name, { type: file.media_type }), file.name);
    form.append("role", file.role);
    form.append("media_type", file.media_type);
    let res: Response;
    try {
      res = await fetchImpl(api(settings, `/projects/${encodeURIComponent(settings.project_id)}/artifacts`), {
        method: "POST",
        headers,
        body: form,
        credentials: "omit",
        cache: "no-store",
        redirect: "error",
      });
    } catch {
      throw new UploadError("BugClone API is not reachable", "BACKEND_UNAVAILABLE", null);
    }
    if (!res.ok) throw await readError(res);
    const out = (await res.json()) as { id?: unknown; status?: unknown };
    if (typeof out.id !== "string") throw new UploadError("unexpected API response (no artifact id)", "INVALID_RESPONSE", res.status);
    uploaded.push({ name: file.name, role: file.role, artifact_id: out.id, status: String(out.status ?? "UNKNOWN"), attached_to_case: false });
  }
  const caseId = settings.case_id || null;
  if (caseId) {
    for (const f of uploaded) {
      let res: Response;
      try {
        res = await fetchImpl(api(settings, `/cases/${encodeURIComponent(caseId)}/artifacts`), {
          method: "POST",
          headers: { ...headers, "Content-Type": "application/json" },
          body: JSON.stringify({ artifact_id: f.artifact_id, role: f.role }),
          credentials: "omit",
          cache: "no-store",
          redirect: "error",
        });
      } catch {
        throw new UploadError("BugClone API is not reachable", "BACKEND_UNAVAILABLE", null);
      }
      if (!res.ok) throw await readError(res);
      f.attached_to_case = true;
    }
  }
  const bundle = uploaded[uploaded.length - 1]!;
  return { files: uploaded, bundle_artifact_id: bundle.artifact_id, case_id: caseId };
}
