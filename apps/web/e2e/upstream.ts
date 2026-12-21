// SPDX-License-Identifier: Apache-2.0
/**
 * Minimal synthetic upstream API for the one request a browser download makes outside page
 * routing: Chromium fetches `<a download>` targets in its download manager, so the request goes
 * through the real same-origin proxy (`/api/proxy/...` → BUGCLONE_API_URL) instead of the
 * in-page mock. Serving it here also checks that the proxy turns the session cookie into a
 * Bearer token and relays Content-Disposition. Anything else is answered 404 and reported.
 */
import { createServer, type IncomingMessage, type ServerResponse } from "node:http";

import { CAPSULE_ARTIFACT_ID, CAPSULE_BYTES, CAPSULE_ID, SESSION_TOKEN, SIGNED_TOKEN } from "./mock-api";

export interface Upstream {
  unexpected: string[];
  close: () => Promise<void>;
}

function send(res: ServerResponse, status: number, body: string, headers: Record<string, string>): void {
  res.writeHead(status, { "content-length": Buffer.byteLength(body).toString(), ...headers });
  res.end(body);
}

function error(res: ServerResponse, status: number, code: string, message: string): void {
  send(res, status, JSON.stringify({ error: { code, message, request_id: "req-e2e-upstream", details: {} } }), { "content-type": "application/json" });
}

export function startUpstream(port: number): Promise<Upstream> {
  const unexpected: string[] = [];
  const server = createServer((req: IncomingMessage, res: ServerResponse) => {
    const url = new URL(req.url ?? "/", "http://upstream.invalid");
    if (req.method === "GET" && url.pathname === `/api/v1/artifacts/${CAPSULE_ARTIFACT_ID}/download`) {
      if (req.headers.authorization !== `Bearer ${SESSION_TOKEN}`) return error(res, 401, "UNAUTHENTICATED", "missing bearer token");
      if (url.searchParams.get("token") !== SIGNED_TOKEN) return error(res, 403, "FORBIDDEN", "bad signature");
      return send(res, 200, CAPSULE_BYTES, {
        "content-type": "application/octet-stream",
        "content-disposition": `attachment; filename="bugclone-${CAPSULE_ID}.bcz"`,
      });
    }
    unexpected.push(`${req.method ?? "?"} ${url.pathname}`);
    return error(res, 404, "NOT_FOUND", "not part of the e2e upstream");
  });
  return new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(port, "127.0.0.1", () =>
      resolve({
        unexpected,
        close: () => new Promise<void>((done) => server.close(() => done())),
      }),
    );
  });
}
