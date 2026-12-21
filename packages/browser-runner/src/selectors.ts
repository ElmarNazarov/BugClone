// SPDX-License-Identifier: Apache-2.0
/**
 * Selector strategy (FR-23, FP-07): role/testid first, then text, then css. When a Selector carries
 * several strategies they are *fallbacks*, not a conjunction: the highest-priority strategy that
 * resolves to exactly one element (or to more than `nth` elements when `nth` is set) wins.
 * Ambiguity is an error instead of a silent "first match" so that a reproduction never clicks a
 * different element than the one the oracle meant.
 */
import type { Locator, Page } from "playwright-core";

import type { Selector, SelectorStrategy } from "./contract.js";

export interface Candidate {
  strategy: SelectorStrategy;
  locator: Locator;
  description: string;
}

type AriaRole = Parameters<Page["getByRole"]>[0];

/** Describe a selector without echoing long free text (used in error messages and details). */
export function describeSelector(sel: Selector): string {
  const parts: string[] = [];
  if (sel.role) parts.push(`role=${sel.role}${sel.name ? `[name=${JSON.stringify(sel.name.slice(0, 40))}]` : ""}`);
  if (sel.testid) parts.push(`testid=${sel.testid.slice(0, 60)}`);
  if (sel.text) parts.push(`text=${JSON.stringify(sel.text.slice(0, 40))}`);
  if (sel.css) parts.push(`css=${sel.css.slice(0, 80)}`);
  if (sel.nth !== null) parts.push(`nth=${sel.nth}`);
  return parts.join(" | ");
}

export function buildCandidates(page: Page, sel: Selector): Candidate[] {
  const out: Candidate[] = [];
  if (sel.role) {
    const opts = sel.name ? { name: sel.name } : {};
    out.push({ strategy: "role", locator: page.getByRole(sel.role as AriaRole, opts), description: `role=${sel.role}` });
  }
  if (sel.testid) {
    out.push({ strategy: "testid", locator: page.getByTestId(sel.testid), description: `testid=${sel.testid}` });
  }
  if (sel.text) {
    out.push({ strategy: "text", locator: page.getByText(sel.text), description: "text" });
  }
  if (sel.css) {
    // Force the CSS engine: a plan may not smuggle in xpath=, _react= or other selector engines.
    out.push({ strategy: "css", locator: page.locator(`css=${sel.css}`), description: "css" });
  }
  return out;
}

export type Resolution =
  | { kind: "found"; locator: Locator; strategy: SelectorStrategy; count: number }
  | { kind: "not_found"; count: 0 }
  | { kind: "ambiguous"; strategy: SelectorStrategy; count: number };

export interface ResolveOptions {
  deadline: number;
  now?: () => number;
  sleep?: (ms: number) => Promise<void>;
  pollMs?: number;
}

const defaultSleep = (ms: number): Promise<void> => new Promise((r) => setTimeout(r, ms));

/**
 * Poll the candidates until one resolves uniquely or the deadline passes. Returns early with
 * `ambiguous` when every candidate matches but none uniquely (waiting would not help).
 */
export async function resolveSelector(page: Page, sel: Selector, opts: ResolveOptions): Promise<Resolution> {
  const now = opts.now ?? Date.now;
  const sleep = opts.sleep ?? defaultSleep;
  const pollMs = opts.pollMs ?? 100;
  const candidates = buildCandidates(page, sel);
  let lastAmbiguous: { strategy: SelectorStrategy; count: number } | null = null;
  for (;;) {
    let allMatched = candidates.length > 0;
    lastAmbiguous = null;
    for (const c of candidates) {
      const n = await c.locator.count();
      if (n === 0) {
        allMatched = false;
        continue;
      }
      if (sel.nth !== null) {
        if (n > sel.nth) {
          return { kind: "found", locator: c.locator.nth(sel.nth), strategy: c.strategy, count: n };
        }
        allMatched = false;
        continue;
      }
      if (n === 1) {
        return { kind: "found", locator: c.locator, strategy: c.strategy, count: 1 };
      }
      lastAmbiguous ??= { strategy: c.strategy, count: n };
    }
    if (lastAmbiguous && allMatched) {
      return { kind: "ambiguous", ...lastAmbiguous };
    }
    if (now() + pollMs > opts.deadline) {
      return lastAmbiguous ? { kind: "ambiguous", ...lastAmbiguous } : { kind: "not_found", count: 0 };
    }
    await sleep(pollMs);
  }
}

/** Highest-priority candidate without uniqueness resolution (used for hidden/detached waits). */
export function primaryCandidate(page: Page, sel: Selector): Candidate {
  const candidates = buildCandidates(page, sel);
  const first = candidates[0];
  if (!first) {
    throw new Error("selector needs role, testid, text or css");
  }
  return sel.nth !== null ? { ...first, locator: first.locator.nth(sel.nth) } : first;
}
