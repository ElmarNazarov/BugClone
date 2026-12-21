// SPDX-License-Identifier: Apache-2.0
/**
 * The extension API namespace. Firefox exposes the promise-based `browser` namespace (and a
 * `chrome` alias); Chromium exposes `chrome` with promise support in MV3. Both are used through
 * the `chrome` typings.
 */
const g = globalThis as unknown as { browser?: typeof chrome; chrome?: typeof chrome };

export const api: typeof chrome = (g.browser ?? g.chrome) as typeof chrome;
