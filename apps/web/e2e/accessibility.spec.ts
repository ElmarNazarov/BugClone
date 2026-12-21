// SPDX-License-Identifier: Apache-2.0
/**
 * NFR-27 / FP-31 / T-26 accessibility gate: axe-core (WCAG 2.0/2.1/2.2 A and AA rules) finds no
 * violation on the main screens of the built app, in the light and dark themes, in English and
 * Russian, on desktop and phone widths. The API is mocked with synthetic data (./mock-api).
 */
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

import {
  ARMS_EXPERIMENT_ID,
  CAPSULE_ID,
  CASE_ID,
  EXPERIMENT_ID,
  FAULT_EXPERIMENT_ID,
  FIX_ID,
  MockApi,
  PLAN_APPROVAL_ID,
  PROJECT_ID,
  RUN_ID,
  type Scenario,
} from "./mock-api";

const WCAG_TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"];

interface Screen {
  name: string;
  path: string;
  ready: (page: Page) => Promise<void>;
  scenario?: Scenario;
  /** Case tab to open before scanning. */
  tab?: string;
  /** Extra interaction before the scan (after the tab is open). */
  prepare?: (page: Page) => Promise<void>;
}

const heading = (name: string | RegExp) => async (page: Page) => {
  await expect(page.getByRole("heading", { name }).first()).toBeVisible();
};

const SCREENS: Screen[] = [
  { name: "sign-in", path: "/login", ready: heading("Sign in to BugClone") },
  { name: "first run (no projects)", path: "/projects", scenario: { empty: true }, ready: heading("Welcome to BugClone") },
  { name: "projects", path: "/projects", ready: async (page) => expect(page.getByRole("link", { name: "Synthetic Shop" })).toBeVisible() },
  { name: "project overview", path: `/projects/${PROJECT_ID}`, scenario: { caseExists: true }, ready: heading("Active cases") },
  { name: "new case wizard", path: `/projects/${PROJECT_ID}/cases/new`, ready: heading("New case") },
  { name: "case overview", path: `/cases/${CASE_ID}`, scenario: { caseExists: true }, ready: heading("Checkout total doubles the discount") },
  { name: "case analysis", path: `/cases/${CASE_ID}`, scenario: { caseExists: true }, tab: "Analysis", ready: async (page) => expect(page.getByText("The coupon is applied twice on re-entry")).toBeVisible() },
  { name: "case plan review", path: `/cases/${CASE_ID}`, scenario: { caseExists: true }, tab: "Plan review", ready: async (page) => expect(page.getByRole("button", { name: "Approve" })).toBeVisible() },
  {
    name: "case analysis with an evidence conflict",
    path: `/cases/${CASE_ID}`,
    scenario: { caseExists: true },
    tab: "Analysis",
    ready: async (page) => expect(page.getByRole("button", { name: "Record resolution" })).toBeVisible(),
  },
  {
    name: "case visual lab (visual timeline)",
    path: `/cases/${CASE_ID}`,
    scenario: { caseExists: true },
    tab: "Visual lab",
    ready: async (page) => {
      await expect(page.getByRole("img", { name: /^expected\.png/ })).toBeVisible();
      await expect(page.getByRole("table", { name: "DOM correlation" })).toBeVisible();
    },
  },
  {
    name: "case visual lab with a correction form, a grounding result and a comparison",
    path: `/cases/${CASE_ID}`,
    scenario: { caseExists: true },
    tab: "Visual lab",
    prepare: async (page) => {
      await page.getByRole("list", { name: "Evidence timeline" }).getByRole("button", { name: /checkout\.png/ }).click();
      await page.getByRole("button", { name: "Correct observation 1" }).click();
      await page.getByRole("combobox", { name: "Correction" }).selectOption("set_bbox");
      await page.getByRole("textbox", { name: /^Text to find/ }).fill("Total");
      await page.getByRole("button", { name: "Find", exact: true }).click();
      await expect(page.getByRole("table", { name: "Matches" })).toBeVisible();
      await page.getByRole("button", { name: "Compare", exact: true }).click();
    },
    ready: async (page) => expect(page.getByText("A visual difference is evidence for review, never a verdict.").first()).toBeVisible(),
  },
  { name: "case visual lab (observation fallback)", path: `/cases/${CASE_ID}`, scenario: { caseExists: true, legacyVisual: true }, tab: "Visual lab", ready: async (page) => expect(page.getByRole("list", { name: "Evidence timeline" })).toBeVisible() },
  {
    name: "case visual lab fallback with a grounded screenshot",
    path: `/cases/${CASE_ID}`,
    scenario: { caseExists: true, legacyVisual: true },
    tab: "Visual lab",
    prepare: async (page) => {
      await page.getByRole("list", { name: "Evidence timeline" }).getByRole("button").first().click();
      await expect(page.getByRole("img", { name: /checkout\.png/ })).toBeVisible();
    },
    ready: async (page) => expect(page.getByRole("button", { name: /^Show in evidence: observation obs_total/ })).toBeVisible(),
  },
  { name: "case experiments", path: `/cases/${CASE_ID}`, scenario: { caseExists: true }, tab: "Experiments", ready: async (page) => expect(page.getByRole("link", { name: new RegExp(EXPERIMENT_ID) }).first()).toBeVisible() },
  {
    name: "case experiments with the fault profile editor",
    path: `/cases/${CASE_ID}`,
    scenario: { caseExists: true },
    tab: "Experiments",
    prepare: async (page) => {
      await page.getByRole("combobox", { name: "Experiment kind" }).selectOption("fault_injection");
      await page.getByRole("button", { name: "Add scenario" }).click();
      await page.getByRole("button", { name: "Start experiment" }).click();
    },
    ready: async (page) => expect(page.getByRole("group", { name: /^Scenario 2/ })).toBeVisible(),
  },
  {
    name: "case approvals with filters",
    path: `/cases/${CASE_ID}`,
    scenario: { caseExists: true },
    tab: "Approvals",
    ready: async (page) => expect(page.getByRole("link", { name: new RegExp(PLAN_APPROVAL_ID) }).first()).toBeVisible(),
  },
  { name: "run in progress", path: `/runs/${RUN_ID}`, scenario: { runActive: true }, ready: async (page) => expect(page.getByRole("button", { name: "Cancel run" })).toBeVisible() },
  { name: "run waiting for input", path: `/runs/${RUN_ID}`, scenario: { runWaiting: true }, ready: async (page) => expect(page.getByRole("button", { name: "Resume run" })).toBeVisible() },
  { name: "approvals inbox", path: `/projects/${PROJECT_ID}/approvals`, scenario: { caseExists: true }, ready: heading("Approvals") },
  { name: "approval review", path: `/approvals/${PLAN_APPROVAL_ID}`, scenario: { caseExists: true }, ready: async (page) => expect(page.getByRole("button", { name: "Approve" })).toBeVisible() },
  { name: "project runs", path: `/projects/${PROJECT_ID}/runs`, scenario: { caseExists: true }, ready: heading("Runs") },
  { name: "project artifacts", path: `/projects/${PROJECT_ID}/artifacts`, ready: async (page) => expect(page.getByText("checkout.png").first()).toBeVisible() },
  { name: "integrations", path: `/projects/${PROJECT_ID}/integrations`, ready: heading("Integrations") },
  { name: "discovery", path: `/projects/${PROJECT_ID}/discovery`, ready: heading("Discovery") },
  { name: "experiment results", path: `/experiments/${EXPERIMENT_ID}`, scenario: { caseExists: true }, ready: async (page) => expect(page.getByText("3 of 5 valid samples")).toBeVisible() },
  { name: "experiment arms per browser", path: `/experiments/${ARMS_EXPERIMENT_ID}`, scenario: { caseExists: true }, ready: heading("Arms") },
  { name: "experiment fault events", path: `/experiments/${FAULT_EXPERIMENT_ID}`, scenario: { caseExists: true }, ready: heading("Fault events") },
  { name: "fix proposal", path: `/fix-proposals/${FIX_ID}`, scenario: { caseExists: true }, ready: async (page) => expect(page.getByText("The coupon handler runs again when the code is re-entered.")).toBeVisible() },
  { name: "capsule", path: `/capsules/${CAPSULE_ID}`, scenario: { caseExists: true }, ready: async (page) => expect(page.getByRole("button", { name: "Download .bcz" })).toBeVisible() },
  {
    name: "capsule signing key and verification command",
    path: `/capsules/${CAPSULE_ID}`,
    scenario: { caseExists: true },
    prepare: async (page) => {
      await page.getByText("Show the public key").click();
    },
    ready: async (page) => expect(page.getByText("-----BEGIN PUBLIC KEY-----", { exact: false })).toBeVisible(),
  },
  { name: "capabilities", path: "/capabilities", ready: async (page) => expect(page.getByText("media-tools:ffmpeg").first()).toBeVisible() },
];

async function scan(page: Page): Promise<string[]> {
  const result = await new AxeBuilder({ page }).withTags(WCAG_TAGS).analyze();
  return result.violations.map(
    (v) => `${v.id} (${v.impact ?? "n/a"}): ${v.help} — ${v.nodes.map((n) => n.target.join(" ")).slice(0, 5).join(" | ")}`,
  );
}

async function open(page: Page, baseURL: string, screen: Screen): Promise<MockApi> {
  const mock = new MockApi(screen.scenario);
  await mock.install(page, baseURL);
  await page.goto(screen.path);
  if (screen.tab) {
    await page.getByRole("tab", { name: screen.tab }).click();
  }
  if (screen.prepare) await screen.prepare(page);
  await screen.ready(page);
  return mock;
}

test.describe("axe accessibility gate (NFR-27, FP-31, T-26)", () => {
  for (const scheme of ["light", "dark"] as const) {
    for (const screen of SCREENS) {
      test(`[NFR-27] [FP-31] [T-26] ${screen.name} has no WCAG A/AA violations (${scheme})`, async ({ page, baseURL }) => {
        await page.emulateMedia({ colorScheme: scheme });
        await open(page, baseURL!, screen);
        expect(await scan(page)).toEqual([]);
      });
    }
  }

  test("[NFR-27] [FP-31] the main screens have no violations in Russian on a phone-sized viewport", async ({ page, baseURL }) => {
    await page.context().addCookies([{ name: "bc_locale", value: "ru", url: baseURL! }]);
    await page.setViewportSize({ width: 390, height: 844 });
    const mock = new MockApi({ runActive: true });
    await mock.install(page, baseURL!);
    const pages: Array<[string, (p: Page) => Promise<void>]> = [
      [`/projects/${PROJECT_ID}`, heading("Активные кейсы")],
      [`/runs/${RUN_ID}`, async (p) => expect(p.getByRole("button", { name: "Отменить запуск" })).toBeVisible()],
      [`/capsules/${CAPSULE_ID}`, async (p) => expect(p.getByRole("button", { name: /\.bcz/ })).toBeVisible()],
    ];
    for (const [path, ready] of pages) {
      await page.goto(path);
      await expect(page.locator("html")).toHaveAttribute("lang", "ru");
      await ready(page);
      expect(await scan(page), path).toEqual([]);
      // nothing scrolls sideways on a phone: content reflows (WCAG 1.4.10)
      const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
      expect(overflow, `${path} horizontal overflow`).toBeLessThanOrEqual(1);
    }
  });

  test("[FT-26] a BLOCKED media tool is shown with its exact reason and remediation", async ({ page, baseURL }) => {
    await open(page, baseURL!, { name: "visual lab", path: `/cases/${CASE_ID}`, scenario: { caseExists: true }, tab: "Visual lab", ready: async () => undefined });
    await expect(page.getByText("Media tool unavailable: ffmpeg", { exact: true })).toBeVisible();
    await expect(page.getByText("ffmpeg is not installed in the media image").first()).toBeVisible();
    await expect(page.getByText("set BUGCLONE_MEDIA_IMAGE to an image with ffmpeg").first()).toBeVisible();
  });

  test("[FT-26] [FP-09] the observation fallback shows the BLOCKED host tool with its exact reason and remediation", async ({ page, baseURL }) => {
    await open(page, baseURL!, { name: "visual lab", path: `/cases/${CASE_ID}`, scenario: { caseExists: true, legacyVisual: true }, tab: "Visual lab", ready: async () => undefined });
    await expect(page.getByText("This API does not serve the visual timeline yet; the lab below is built from the case's observations.")).toBeVisible();
    await expect(page.getByText("Media tool unavailable: media-tools:ffmpeg")).toBeVisible();
    await expect(page.getByText("set BUGCLONE_MEDIA_IMAGE to an image with ffmpeg").first()).toBeVisible();
  });
});
