// SPDX-License-Identifier: Apache-2.0
/**
 * Background entry (Chromium service worker / Firefox event page): wires the browser APIs into
 * {@link CaptureController}.
 */
import { pageHook } from "../content/page-hook.js";
import { api } from "../shared/browser-api.js";
import type { BackgroundRequest, BackgroundResponse } from "../shared/messages.js";
import { CaptureController, type Platform, type SenderInfo } from "./controller.js";
import { maskPng } from "./mask.js";

const SETTINGS_KEY = "bc_settings";
const SWEEP_ALARM = "bc-expiry-sweep";

const platform: Platform = {
  async sessionGet(key) {
    const r = await api.storage.session.get(key);
    return r[key];
  },
  async sessionSet(key, value) {
    await api.storage.session.set({ [key]: value });
  },
  async sessionRemove(key) {
    await api.storage.session.remove(key);
  },
  async sessionKeys() {
    return Object.keys(await api.storage.session.get(null));
  },
  async loadSettings() {
    const r = await api.storage.local.get(SETTINGS_KEY);
    return (r[SETTINGS_KEY] as object | undefined) ?? {};
  },
  async hasOriginPermission(origin) {
    return api.permissions.contains({ origins: [`${origin}/*`] });
  },
  async injectContent(tabId) {
    await api.scripting.executeScript({ target: { tabId, frameIds: [0] }, files: ["content.js"] });
  },
  async injectHook(tabId, nonce, allowlist, captureShape, enabled) {
    await api.scripting.executeScript({
      target: { tabId, frameIds: [0] },
      world: "MAIN",
      func: pageHook,
      args: [nonce, allowlist, captureShape, enabled],
    });
  },
  async sendToTab(tabId, msg) {
    return api.tabs.sendMessage(tabId, msg, { frameId: 0 });
  },
  async getTab(tabId) {
    try {
      const t = await api.tabs.get(tabId);
      return { id: tabId, url: t.url ?? null, active: Boolean(t.active), windowId: t.windowId };
    } catch {
      return null;
    }
  },
  async captureVisibleTab(windowId) {
    return api.tabs.captureVisibleTab(windowId, { format: "png" });
  },
  maskPng,
  async setBadge(tabId, text, color) {
    await api.action.setBadgeText({ tabId, text });
    if (text) await api.action.setBadgeBackgroundColor({ tabId, color });
  },
  now: () => Date.now(),
  randomId: () => crypto.randomUUID(),
  userAgent: navigator.userAgent,
};

const controller = new CaptureController(platform);
const extensionOrigin = api.runtime.getURL("");

function senderInfo(sender: chrome.runtime.MessageSender): SenderInfo {
  const url = sender.url ?? null;
  return {
    tabId: sender.tab?.id ?? null,
    frameId: typeof sender.frameId === "number" ? sender.frameId : null,
    url,
    extensionPage: sender.id === api.runtime.id && url !== null && url.startsWith(extensionOrigin),
  };
}

api.runtime.onMessage.addListener((msg: BackgroundRequest, sender, sendResponse) => {
  if (sender.id !== api.runtime.id) return false;
  controller
    .handle(msg, senderInfo(sender))
    .then((r: BackgroundResponse) => sendResponse(r))
    .catch(() => sendResponse({ ok: false, error: "internal error" } satisfies BackgroundResponse));
  return true;
});

api.tabs.onUpdated.addListener((tabId, info, tab) => {
  if (info.status === "complete") void controller.tabLoaded(tabId, tab.url ?? "");
});
api.tabs.onRemoved.addListener((tabId) => {
  void controller.tabRemoved(tabId);
});

async function ensureSweepAlarm(): Promise<void> {
  const existing = await api.alarms.get(SWEEP_ALARM);
  if (!existing) await api.alarms.create(SWEEP_ALARM, { periodInMinutes: 1 });
}
api.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === SWEEP_ALARM) void controller.sweep();
});
api.runtime.onInstalled.addListener(() => void ensureSweepAlarm());
api.runtime.onStartup.addListener(() => void ensureSweepAlarm());
void ensureSweepAlarm();
void controller.sweep();
