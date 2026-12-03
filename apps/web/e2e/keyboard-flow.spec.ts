/**
 * T-26 / FT-26 / NFR-27: the main workflow is completed with the keyboard only — create a case,
 * review and approve the plan, start and cancel a run, download a capsule — against the built
 * app with a mocked API. Focus moves with Tab/Shift+Tab/arrow keys; controls are activated with
 * Enter or Space. No mouse events are sent.
 */
import { expect, test } from "@playwright/test";

import { CAPSULE_BYTES, CAPSULE_ID, CASE_ID, MockApi, PLAN_APPROVAL_ID, PROJECT_ID, RUN_ID } from "./mock-api";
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
