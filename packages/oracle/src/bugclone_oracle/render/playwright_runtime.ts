// SPDX-License-Identifier: Apache-2.0
// --- BEGIN EMBED: bugclone_oracle.playwright_runtime ---
type OracleSelector = {
  role?: string | null;
  name?: string | null;
  testid?: string | null;
  text?: string | null;
  css?: string | null;
  nth?: number | null;
};

type OracleRequest = {
  method: string;
  path: string;
  query?: Record<string, string>;
  headers?: Record<string, string>;
  body?: unknown;
  body_ref?: string | null;
  actor?: string | null;
  timeout_ms?: number;
};

function requireEnv(name: string): string {
  const value = process.env[name];
  if (!value) {
    throw new Error(`set ${name} to run this oracle`);
  }
  return value;
}

function substitute(template: string, vars: Record<string, unknown>, encode: boolean): string {
  return template.replace(/\{([A-Za-z_][A-Za-z0-9_]*)\}/g, (_match: string, name: string): string => {
    if (!(name in vars)) {
      throw new Error(`variable ${name} is not defined`);
    }
    const value = vars[name];
    let text: string;
    if (typeof value === "boolean") {
      text = value ? "true" : "false";
    } else if (typeof value === "number" || typeof value === "string") {
      text = String(value);
    } else {
      throw new Error(`variable ${name} is not a scalar`);
    }
    return encode ? encodeURIComponent(text) : text;
  });
}

function actorToken(actor: string): string {
  return requireEnv(`BUGCLONE_ACTOR_TOKEN_${actor.replace(/[^A-Za-z0-9]/g, "_").toUpperCase()}`);
}

function joinUrl(base: string, path: string): string {
  return base.replace(/\/+$/, "") + path;
}

function locate(page: Page, selector: OracleSelector): Locator {
  const parts: Locator[] = [];
  if (selector.role) {
    type Role = Parameters<Page["getByRole"]>[0];
    parts.push(page.getByRole(selector.role as Role, selector.name ? { name: selector.name } : {}));
  }
  if (selector.testid) {
    parts.push(page.getByTestId(selector.testid));
  }
  if (selector.text) {
    parts.push(page.getByText(selector.text));
  }
  if (selector.css) {
    parts.push(page.locator(selector.css));
  }
  if (parts.length === 0) {
    throw new Error("selector needs role, testid, text or css");
  }
  let locator = parts[0];
  for (const extra of parts.slice(1)) {
    locator = locator.and(extra);
  }
  return selector.nth === undefined || selector.nth === null ? locator : locator.nth(selector.nth);
}

function loadPayload(bodyRef: string): unknown {
  if (!/^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$/.test(bodyRef)) {
    throw new Error("body_ref must be a plain file name");
  }
  const dir = process.env.BUGCLONE_PAYLOAD_DIR || join(dirname(test.info().file), "..", "fixtures", "payloads");
  return JSON.parse(readFileSync(join(dir, `${bodyRef}.json`), "utf8"));
}

async function httpAction(
  request: APIRequestContext,
  spec: OracleRequest,
  vars: Record<string, unknown>,
  saveAs: string | null,
): Promise<void> {
  const headers: Record<string, string> = { ...(spec.headers ?? {}) };
  if (spec.actor) {
    headers["Authorization"] = `Bearer ${actorToken(spec.actor)}`;
  }
  const params: Record<string, string> = {};
  for (const [key, value] of Object.entries(spec.query ?? {})) {
    params[key] = substitute(value, vars, false);
  }
  const body = spec.body ?? (spec.body_ref ? loadPayload(spec.body_ref) : undefined);
  const response = await request.fetch(joinUrl(requireEnv(API_BASE_ENV), substitute(spec.path, vars, true)), {
    method: spec.method,
    headers,
    params,
    data: body,
    timeout: spec.timeout_ms ?? 10000,
    maxRedirects: 0,
    failOnStatusCode: false,
  });
  if (saveAs) {
    const text = await response.text();
    try {
      vars[saveAs] = JSON.parse(text);
    } catch {
      vars[saveAs] = null;
    }
  }
}

async function prepareUi(
  page: Page,
  viewport: { width: number; height: number },
  actor: string | null,
): Promise<void> {
  await page.setViewportSize(viewport);
  await page.setExtraHTTPHeaders(actor ? { Authorization: `Bearer ${actorToken(actor)}` } : {});
}
// --- END EMBED: bugclone_oracle.playwright_runtime ---
