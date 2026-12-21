// SPDX-License-Identifier: Apache-2.0
export * from "./contract.js";
export { executePlan, PlanExecutor, newResult, classifyError, isAllowedUrl, allowedOrigins, joinServiceUrl } from "./executor.js";
export type { ExecuteOptions, ErrorCode } from "./executor.js";
export { createPlaywrightLauncher, probeBrowsers, BROWSER_REMEDIATION } from "./launcher.js";
export type { BrowserLauncher, LaunchedBrowser, ProbeEntry, ProbeReport } from "./launcher.js";
export { buildContextOptions, launchOptionsFor, sessionKey } from "./profile.js";
export { redactUrl, redactText, sanitizeErrorMessage, isSecretKey } from "./redact.js";
export { resolveSelector, buildCandidates, describeSelector } from "./selectors.js";
export { main, runDiff, DIFF_SCHEMA_VERSION } from "./cli.js";
export { singleLabelHosts, writeChromiumHstsPolicy, hstsHint, POLICY_DIR_ENV } from "./hsts.js";
export { ENGINE_PINS, FONT_PROFILE, FONT_PROFILE_FILE, checkEngineVersion, fontProfile } from "./engines.js";
export type { EnginePin, VersionCheck } from "./engines.js";
export { decodePng, encodePng, diffImages, diffPngs, PngError, MAX_PIXELS } from "./png.js";
export type { RgbaImage, ImageDiff, DiffOutput } from "./png.js";
