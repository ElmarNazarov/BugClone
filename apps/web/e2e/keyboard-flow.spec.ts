// SPDX-License-Identifier: Apache-2.0
/**
 * T-26 / FT-26 / NFR-27: the main workflow is completed with the keyboard only — create a case,
 * review and approve the plan, start and cancel a run, download a capsule — against the built
 * app with a mocked API. Focus moves with Tab/Shift+Tab/arrow keys; controls are activated with
 * Enter or Space. No mouse events are sent.
 */
import { expect, test } from "@playwright/test";

import { CAPSULE_BYTES, CAPSULE_ID, CASE_ID, CONFLICT_ID, MockApi, PLAN_APPROVAL_ID, PROJECT_ID, RUN_ID } from "./mock-api";
import { expectVisibleFocus, tabTo } from "./keyboard";

test.describe("keyboard-first main workflow (T-26, FT-26, NFR-27)", () => {
  test("[T-26] [NFR-27] create a case, approve its plan, cancel the run and download the capsule with the keyboard only", async ({ page, baseURL }) => {
    const mock = new MockApi();
    await mock.install(page, baseURL!);

    // ---------------------------------------------------------------- create a case (wizard)
    await page.goto(`/projects/${PROJECT_ID}/cases/new`);
    await expect(page.getByRole("heading", { name: "New case" })).toBeVisible();
    await page.keyboard.press("Tab");
    const skip = page.getByRole("link", { name: "Skip to main content" });
    await expect(skip).toBeFocused();
    await expectVisibleFocus(skip);

    const title = page.getByRole("textbox", { name: /^Title/ });
    await tabTo(page, title);
    await expectVisibleFocus(title);
    await page.keyboard.type("Checkout total doubles the discount");
    const next = page.getByRole("button", { name: "Next" });
    await tabTo(page, next);
    await page.keyboard.press("Enter");
    const expected = page.getByRole("textbox", { name: /^Expected behavior/ });
    await tabTo(page, expected, { backwards: true });
    await page.keyboard.type("total == 90.00 for a 10.00 coupon on 100.00");
    for (const step of ["Environment", "Evidence", "Review"]) {
      await tabTo(page, next);
      await page.keyboard.press("Enter");
      await expect(page.getByRole("heading", { name: new RegExp(`^${step}`) })).toBeVisible();
    }
    const create = page.getByRole("button", { name: "Create case" });
    await tabTo(page, create, { backwards: true });
    await page.keyboard.press("Enter");
    await page.waitForURL(`**/cases/${CASE_ID}`);
    const created = mock.callsTo("POST", `projects/${PROJECT_ID}/cases`);
    expect(created).toHaveLength(1);
    expect(created[0]!.body).toMatchObject({ title: "Checkout total doubles the discount", expected: { text: "total == 90.00 for a 10.00 coupon on 100.00" } });
    expect(created[0]!.idempotencyKey).toBeTruthy();

    // ---------------------------------------------------------------- review and approve the plan
    const overviewTab = page.getByRole("tab", { name: "Overview" });
    await tabTo(page, overviewTab);
    for (let i = 0; i < 3; i += 1) await page.keyboard.press("ArrowRight");
    const planTab = page.getByRole("tab", { name: "Plan review" });
    await expect(planTab).toBeFocused();
    await expect(planTab).toHaveAttribute("aria-selected", "true");
    await expect(page.getByText("Run the approved oracle against synthetic data in a fresh sandbox")).toBeVisible();
    const confirm = page.getByRole("checkbox", { name: `I reviewed the exact scope above (hash ${"5".repeat(16)}).` });
    await tabTo(page, confirm);
    await expectVisibleFocus(confirm);
    await page.keyboard.press("Space");
    await expect(confirm).toBeChecked();
    const approve = page.getByRole("button", { name: "Approve" });
    await tabTo(page, approve);
    await page.keyboard.press("Enter");
    await expect(page.getByText("Decision recorded: Approved.")).toBeVisible();
    expect(mock.callsTo("POST", `approvals/${PLAN_APPROVAL_ID}/decide`)[0]!.body).toMatchObject({ decision: "approve", reviewed_scope_hash: "5".repeat(64) });

    // ---------------------------------------------------------------- start the run, then cancel it
    await tabTo(page, planTab, { backwards: true });
    await page.keyboard.press("ArrowRight");
    const runsTab = page.getByRole("tab", { name: "Runs" });
    await expect(runsTab).toHaveAttribute("aria-selected", "true");
    const start = page.getByRole("button", { name: "Start reproduction run" });
    await tabTo(page, start);
    await page.keyboard.press("Enter");
    await page.waitForURL(`**/runs/${RUN_ID}`);

    const cancel = page.getByRole("button", { name: "Cancel run" });
    await tabTo(page, cancel);
    await expectVisibleFocus(cancel);
    await page.keyboard.press("Enter");
    const dialog = page.getByRole("alertdialog");
    await expect(dialog).toContainText("Cancel this run?");
    await expect(dialog.getByRole("button", { name: "Back" })).toBeFocused();
    await page.keyboard.press("Shift+Tab");
    await expect(dialog.getByRole("button", { name: "Yes, cancel run" })).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(page.getByText("Cancellation requested.")).toBeVisible();
    const cancelCalls = mock.callsTo("POST", `runs/${RUN_ID}/cancel`);
    expect(cancelCalls).toHaveLength(1);
    expect(cancelCalls[0]!.idempotencyKey).toBeTruthy();

    // ---------------------------------------------------------------- download the capsule
    await page.goto(`/capsules/${CAPSULE_ID}`);
    const download = page.getByRole("button", { name: "Download .bcz" });
    await tabTo(page, download);
    await expectVisibleFocus(download);
    const [file] = await Promise.all([page.waitForEvent("download"), page.keyboard.press("Enter")]);
    expect(file.suggestedFilename()).toBe(`bugclone-${CAPSULE_ID}.bcz`);
    const chunks: Buffer[] = [];
    for await (const chunk of (await file.createReadStream()) as AsyncIterable<Buffer>) chunks.push(chunk);
    expect(Buffer.concat(chunks).toString("utf8")).toBe(CAPSULE_BYTES);
    await expect(page.getByRole("status").filter({ hasText: "Download started." })).toBeVisible();

    expect(mock.unhandled, "requests without a mock").toEqual([]);
  });

  test("[FP-09] [FT-06] [NFR-27] resolve an evidence conflict, correct an OCR text and ground a region with the keyboard only", async ({ page, baseURL }) => {
    const mock = new MockApi({ caseExists: true });
    await mock.install(page, baseURL!);
    await page.goto(`/cases/${CASE_ID}?tab=visual`);
    await expect(page.getByRole("tab", { name: "Visual lab" })).toHaveAttribute("aria-selected", "true");

    // ---------------------------------------------------------------- resolve the evidence conflict
    const visual = page.getByRole("radio", { name: "Visual evidence" });
    await tabTo(page, visual);
    await expectVisibleFocus(visual);
    await page.keyboard.press("ArrowDown");
    const machine = page.getByRole("radio", { name: "Machine evidence" });
    await expect(machine).toBeFocused();
    await expect(machine).toBeChecked();
    await page.keyboard.press("Tab");
    await page.keyboard.type("The order log is written by the server after the total is computed.");
    const resolve = page.getByRole("button", { name: "Record resolution" });
    await tabTo(page, resolve);
    await page.keyboard.press("Enter");
    // the analysis is read again: the conflict is resolved and no longer blocks
    await expect(page.getByText("Evidence conflicts resolved")).toBeVisible();
    const resolutions = mock.callsTo("POST", `cases/${CASE_ID}/conflicts/${CONFLICT_ID}/resolution`);
    expect(resolutions).toHaveLength(1);
    expect(resolutions[0]!.body).toMatchObject({ trusted: "machine", note: "The order log is written by the server after the total is computed." });
    expect(resolutions[0]!.idempotencyKey).toBeTruthy();

    // ---------------------------------------------------------------- pick the screenshot and correct its OCR text
    const shot = page.getByRole("list", { name: "Evidence timeline" }).getByRole("button", { name: /checkout\.png/ });
    await tabTo(page, shot);
    await expectVisibleFocus(shot);
    await page.keyboard.press("Enter");
    await expect(shot).toHaveAttribute("aria-pressed", "true");
    const correct = page.getByRole("button", { name: "Correct observation 1" });
    await tabTo(page, correct);
    await page.keyboard.press("Enter");
    const action = page.getByRole("combobox", { name: "Correction" });
    await expect(action).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(action).toBeHidden();
    await expect(correct).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(action).toBeFocused();
    await page.keyboard.press("ArrowDown");
    await page.keyboard.press("ArrowDown");
    await expect(action).toHaveValue("replace_text");
    const text = page.getByRole("textbox", { name: /^Correct text/ });
    await tabTo(page, text);
    await page.keyboard.press("ControlOrMeta+A");
    await page.keyboard.type("Total 86.00");
    const save = page.getByRole("button", { name: "Save correction" });
    await tabTo(page, save);
    await page.keyboard.press("Enter");
    await expect(page.getByRole("status").filter({ hasText: "Correction saved; the timeline was updated." })).toBeAttached();
    const corrections = mock.callsTo("POST", `cases/${CASE_ID}/visual-timeline/corrections`);
    expect(corrections).toHaveLength(1);
    expect(corrections[0]!.body).toMatchObject({ observation_id: "vob_total_e2e", action: "replace_text", text: "Total 86.00" });
    expect(corrections[0]!.idempotencyKey).toBeTruthy();
    await expect(page.getByRole("table", { name: "Observations in this evidence" }).getByText("Total 86.00")).toBeVisible();

    // ---------------------------------------------------------------- ground a text and show the match on its frame
    const query = page.getByRole("textbox", { name: /^Text to find/ });
    await tabTo(page, query);
    await page.keyboard.type("Total 9");
    const find = page.getByRole("button", { name: "Find", exact: true });
    await tabTo(page, find);
    await page.keyboard.press("Enter");
    const show = page.getByRole("table", { name: "Matches" }).getByRole("button", { name: "Show on frame: match G1" });
    await tabTo(page, show);
    await page.keyboard.press("Enter");
    await expect(page.getByRole("heading", { name: /^Evidence: expected\.png/ })).toBeVisible();
    expect(mock.callsTo("POST", `cases/${CASE_ID}/visual-timeline/ground`)[0]!.body).toEqual({ text: "Total 9" });

    expect(mock.unhandled, "requests without a mock").toEqual([]);
  });

  test("[FR-39] [NFR-27] a run that waits for input is resumed with the keyboard only", async ({ page, baseURL }) => {
    const mock = new MockApi({ runWaiting: true });
    await mock.install(page, baseURL!);
    await page.goto(`/runs/${RUN_ID}`);
    const reason = page.getByRole("textbox", { name: /^What was supplied/ });
    await tabTo(page, reason);
    await expectVisibleFocus(reason);
    await page.keyboard.type("Attached the missing order log");
    const resume = page.getByRole("button", { name: "Resume run" });
    await tabTo(page, resume);
    await page.keyboard.press("Enter");
    await expect(page.getByText("Resume requested. The run continues when the worker picks it up.").first()).toBeVisible();
    const calls = mock.callsTo("POST", `runs/${RUN_ID}/resume`);
    expect(calls).toHaveLength(1);
    expect(calls[0]!.body).toEqual({ reason: "Attached the missing order log" });
    expect(mock.unhandled, "requests without a mock").toEqual([]);
  });

  test("[FP-31] the language switch is reachable by keyboard and persists across reloads", async ({ page, baseURL }) => {
    const mock = new MockApi({ caseExists: true });
    await mock.install(page, baseURL!);
    await page.goto(`/projects/${PROJECT_ID}`);
    await tabTo(page, page.getByRole("combobox", { name: "Language" }));
    await page.keyboard.press("ArrowDown");
    // the label itself is translated once the switch applies
    await expect(page.getByRole("combobox", { name: "Язык" })).toHaveValue("ru");
    await expect(page.getByRole("heading", { name: "Активные кейсы" })).toBeVisible();
    await page.reload();
    await expect(page.locator("html")).toHaveAttribute("lang", "ru");
    await expect(page.getByRole("heading", { name: "Активные кейсы" })).toBeVisible();
  });
});
