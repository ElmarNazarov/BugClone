// SPDX-License-Identifier: Apache-2.0
import { expect, type Locator, type Page } from "@playwright/test";

/** Tab stops tried before giving up: every main control must be reachable well within this. */
const MAX_TAB_STOPS = 120;

async function isFocused(target: Locator): Promise<boolean> {
  return target.evaluate((el) => el === document.activeElement).catch(() => false);
}

/**
 * Moves focus with the Tab key only (never `focus()` or a click) until `target` has it, so the
 * test proves the control is in the keyboard tab order. Fails with the number of stops tried.
 */
export async function tabTo(page: Page, target: Locator, options: { backwards?: boolean } = {}): Promise<number> {
  await expect(target).toBeVisible();
  for (let stops = 1; stops <= MAX_TAB_STOPS; stops += 1) {
    await page.keyboard.press(options.backwards ? "Shift+Tab" : "Tab");
    if (await isFocused(target)) return stops;
  }
  throw new Error(`not reachable with the keyboard within ${MAX_TAB_STOPS} tab stops: ${String(target)}`);
}

/** The focused element shows a visible focus indicator (outline or ring), as WCAG 2.4.7 requires. */
export async function expectVisibleFocus(target: Locator): Promise<void> {
  const style = await target.evaluate((el) => {
    const s = getComputedStyle(el);
    return { outlineStyle: s.outlineStyle, outlineWidth: parseFloat(s.outlineWidth || "0"), boxShadow: s.boxShadow };
  });
  const outline = style.outlineStyle !== "none" && style.outlineWidth >= 1;
  const ring = style.boxShadow !== "none" && style.boxShadow !== "";
  expect(outline || ring, `focus indicator on ${String(target)}: ${JSON.stringify(style)}`).toBe(true);
}
