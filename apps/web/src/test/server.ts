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
