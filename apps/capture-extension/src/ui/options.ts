// SPDX-License-Identifier: Apache-2.0
/** Options page: optional upload configuration. */
import { api } from "../shared/browser-api.js";
import type { BackgroundRequest, BackgroundResponse } from "../shared/messages.js";
import { normalizeApiBaseUrl, validateSettings } from "../shared/settings.js";
import { DEFAULT_SETTINGS, type Settings } from "../shared/types.js";

const SETTINGS_KEY = "bc_settings";

const input = (id: keyof Settings): HTMLInputElement => document.getElementById(id) as HTMLInputElement;
const message = document.getElementById("message") as HTMLParagraphElement;

function show(text: string, kind: "ok" | "error"): void {
  message.textContent = text;
  message.className = kind;
}

function fill(s: Settings): void {
  input("api_base_url").value = s.api_base_url;
  input("api_token").value = s.api_token;
  input("project_id").value = s.project_id;
  input("case_id").value = s.case_id;
  input("session_ttl_minutes").value = String(s.session_ttl_minutes);
  input("capture_json_shape").checked = s.capture_json_shape;
}

function read(): Partial<Settings> {
  return {
    api_base_url: input("api_base_url").value,
    api_token: input("api_token").value,
    project_id: input("project_id").value,
    case_id: input("case_id").value,
    session_ttl_minutes: Number(input("session_ttl_minutes").value),
    capture_json_shape: input("capture_json_shape").checked,
  };
}

async function load(): Promise<Settings> {
  const r = await api.storage.local.get(SETTINGS_KEY);
  return { ...DEFAULT_SETTINGS, ...((r[SETTINGS_KEY] as Partial<Settings> | undefined) ?? {}) };
}

async function dropApiPermission(previousUrl: string, nextPattern: string | null): Promise<void> {
  if (!previousUrl) return;
  const prev = normalizeApiBaseUrl(previousUrl);
  if (typeof prev === "string") return;
  const pattern = `${prev.origin}/*`;
  if (pattern === nextPattern) return;
  // keep the grant while a capture is recording that same origin (e.g. a local app next to the API)
  const r = (await api.runtime.sendMessage({ type: "session/list" } satisfies BackgroundRequest).catch(() => null)) as BackgroundResponse | null;
  if (r?.ok && r.sessions?.some((s) => s.origin_allowlist.includes(prev.origin))) return;
  await api.permissions.remove({ origins: [pattern] }).catch(() => false);
}

async function save(ev: Event): Promise<void> {
  ev.preventDefault();
  document.querySelectorAll<HTMLElement>(".field-error").forEach((e) => (e.textContent = ""));
  const v = validateSettings(read());
  if (!v.ok) {
    for (const [field, err] of Object.entries(v.errors)) {
      const target = document.querySelector<HTMLElement>(`.field-error[data-for="${field}"]`);
      if (target) target.textContent = err ?? "";
    }
    show("Not saved: fix the highlighted fields.", "error");
    return;
  }
  if (v.apiOriginPattern) {
    let granted = false;
    try {
      granted = await api.permissions.request({ origins: [v.apiOriginPattern] });
    } catch {
      granted = false;
    }
    if (!granted) {
      show(`Not saved: uploading needs access to ${v.apiOriginPattern.replace(/\/\*$/, "")}.`, "error");
      return;
    }
  }
  const previous = await load();
  await api.storage.local.set({ [SETTINGS_KEY]: v.settings });
  await dropApiPermission(previous.api_base_url, v.apiOriginPattern);
  fill(v.settings);
  show("Saved.", "ok");
}

async function clearUpload(): Promise<void> {
  const previous = await load();
  const next: Settings = { ...previous, api_base_url: "", api_token: "", project_id: "", case_id: "" };
  await api.storage.local.set({ [SETTINGS_KEY]: next });
  await dropApiPermission(previous.api_base_url, null);
  fill(next);
  show("Upload settings removed and API access revoked.", "ok");
}

document.getElementById("form")!.addEventListener("submit", (e) => void save(e));
document.getElementById("clear")!.addEventListener("click", () => void clearUpload());
void load().then(fill);
