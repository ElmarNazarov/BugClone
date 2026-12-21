// SPDX-License-Identifier: Apache-2.0
import { http, HttpResponse, type JsonBodyType } from "msw";
import { setupServer } from "msw/node";

/** MSW mock of the same-origin proxy (`/api/proxy/...` → BugClone REST v1). No real ports are used. */
export const server = setupServer();

export const PROXY = "*/api/proxy";

export function api(path: string): string {
  return `${PROXY}/${path.replace(/^\//, "")}`;
}

export function envelope(status: number, code: string, message: string, details: Record<string, unknown> = {}) {
  return HttpResponse.json({ error: { code, message, request_id: "req-test", details } }, { status });
}

export function page<T extends JsonBodyType>(items: T[], nextCursor: string | null = null) {
  return HttpResponse.json({ items, next_cursor: nextCursor } as JsonBodyType);
}

export { http, HttpResponse };

export interface MultipartField {
  value: string;
  filename: string | null;
  contentType: string | null;
}

/** Parses a multipart/form-data request body (text parts only) for assertions in handlers. */
export async function readMultipart(request: Request): Promise<Record<string, MultipartField>> {
  const boundary = /boundary=([^;]+)/.exec(request.headers.get("content-type") ?? "")?.[1];
  if (!boundary) throw new Error("not a multipart request");
  const fields: Record<string, MultipartField> = {};
  for (const part of (await request.text()).split(`--${boundary}`)) {
    const [head, ...body] = part.split("\r\n\r\n");
    const name = /name="([^"]*)"/.exec(head ?? "")?.[1];
    if (!name) continue;
    fields[name] = {
      value: body.join("\r\n\r\n").replace(/\r\n$/, ""),
      filename: /filename="([^"]*)"/.exec(head ?? "")?.[1] ?? null,
      contentType: /content-type:\s*([^\r\n]+)/i.exec(head ?? "")?.[1] ?? null,
    };
  }
  return fields;
}
