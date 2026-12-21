// SPDX-License-Identifier: Apache-2.0
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { IntegrationsView, buildPublishTarget, parseSettings, secretRefError, type PublishDraft } from "@/features/integrations/integrations-view";
import { translate } from "@/i18n/core";
import { type IntegrationOut, type PublicationOut } from "@/lib/api/types";
import { makeApproval, makeCase, makeProject, makeRun } from "@/test/fixtures";
import { navigation } from "@/test/navigation";
import { renderInProject } from "@/test/render";
import { api, envelope, http, HttpResponse, page, server } from "@/test/server";

const t = (key: Parameters<typeof translate>[1], params?: Record<string, string | number>) => translate("en", key, params);

const github: IntegrationOut = {
  project_id: "prj_demo",
  provider: "github",
  enabled: true,
  has_secret: true,
  last_test_ok: null,
  live_verified: false,
  settings: { repositories: ["acme/shop"] },
};

const publication: PublicationOut = {
  id: "pub_1",
  project_id: "prj_demo",
  provider: "github",
  kind: "issue_comment",
  destination: "github:acme/shop#12",
  status: "AWAITING_APPROVAL",
  approval_id: "apr_pub",
  spec_hash: "b".repeat(64),
  run_id: "run_1",
  created_at: "2026-12-01T10:00:00Z",
};

function baseHandlers(integrations: IntegrationOut[] = [github]) {
  return [
    http.get(api("projects/prj_demo/integrations"), () => HttpResponse.json(integrations)),
    http.get(api("projects/prj_demo/publications"), () => page([publication])),
    http.get(api("projects/prj_demo/runs"), () => page([makeRun({ id: "run_done", status: "COMPLETED", verdict: "VERIFIED_REPRODUCTION" })])),
  ];
}

describe("integrations (FP-21, FP-22, FT-17)", () => {
  it("FP-22: accepts only secret references and refuses pasted secrets", () => {
    expect(secretRefError("env:BUGCLONE_GITHUB_TOKEN", t, true)).toBeNull();
    expect(secretRefError("keyring:bugclone-slack", t, true)).toBeNull();
    expect(secretRefError("", t, true)).toBe(t("integrations.err.secretRequired"));
    expect(secretRefError("", t, false)).toBeNull();
    expect(secretRefError("ghp_" + "x".repeat(36), t, true)).toBe(t("integrations.err.secretPasted"));
    expect(secretRefError("xoxb-1-2-3", t, true)).toBe(t("integrations.err.secretPasted"));
    expect(secretRefError("hunter2", t, true)).toBe(t("integrations.err.secretRef"));
    expect(parseSettings("[1]", t).error).toBe(t("integrations.err.settingsObject"));
    expect(parseSettings("{", t).error).toBe(t("integrations.err.settingsJson"));
    expect(parseSettings('{"teams":["ENG"]}', t).value).toEqual({ teams: ["ENG"] });
  });

  it("FP-21: builds publish targets with the API's validation rules", () => {
    const draft: PublishDraft = {
      provider: "github",
      kind: "issue_comment",
      container: "acme/shop",
      item: "12",
      repo: "",
      headSha: "",
      name: "BugClone",
      conclusion: "neutral",
      detailsUrl: "",
      channel: "",
    };
    expect(buildPublishTarget(draft, t).target).toEqual({ kind: "issue_comment", provider: "github", container: "acme/shop", item: "12" });
    expect(buildPublishTarget({ ...draft, item: "0" }, t).errors.item).toBe(t("integrations.err.issueNumber"));
    expect(buildPublishTarget({ ...draft, provider: "jira", item: "SHOP-7" }, t).target).toEqual({
      kind: "issue_comment",
      provider: "jira",
      container: null,
      item: "SHOP-7",
    });
    expect(buildPublishTarget({ ...draft, provider: "linear", item: "eng-1" }, t).errors.item).toBe(t("integrations.err.issueKey"));
    expect(buildPublishTarget({ ...draft, kind: "check_run", repo: "acme/shop", headSha: "abc" }, t).errors.headSha).toBe(t("integrations.err.sha"));
    expect(
      buildPublishTarget({ ...draft, kind: "check_run", repo: "acme/shop", headSha: "a".repeat(40), detailsUrl: "https://ci.example.test/run?id=1" }, t).errors
        .detailsUrl,
    ).toBe(t("integrations.err.detailsUrl"));
    expect(buildPublishTarget({ ...draft, provider: "slack", kind: "chat_message", channel: "general" }, t).errors.channel).toBe(t("integrations.err.channel"));
    expect(buildPublishTarget({ ...draft, provider: "slack", kind: "chat_message" }, t).target).toEqual({ kind: "chat_message", provider: "slack", channel: null });
  });

  it("FP-22: configures a provider with a secret reference (owner) and never shows a secret value", async () => {
    let put: Record<string, unknown> | null = null;
    server.use(
      ...baseHandlers([]),
      http.put(api("projects/prj_demo/integrations/jira"), async ({ request }) => {
        put = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json({ ...github, provider: "jira", settings: put.settings }, { status: 201 });
      }),
    );
    const user = userEvent.setup();
    renderInProject(<IntegrationsView />, makeProject());
    expect(await screen.findByText(t("integrations.none"))).toBeInTheDocument();
    await user.selectOptions(screen.getByRole("combobox", { name: t("integrations.provider") }), "jira");
    const settings = screen.getByLabelText(t("integrations.settingsJson")) as HTMLTextAreaElement;
    expect(JSON.parse(settings.value)).toMatchObject({ site_url: "https://acme.atlassian.net" });
    const secret = screen.getByLabelText(/Credential reference/);
    await user.type(secret, "ATATT3xFfGF0-pasted-token");
    await user.click(screen.getByRole("button", { name: t("integrations.save") }));
    expect(screen.getByText(t("integrations.err.secretRef"))).toBeInTheDocument();
    expect(put).toBeNull();
    await user.clear(secret);
    await user.type(secret, "env:BUGCLONE_JIRA_TOKEN");
    await user.click(screen.getByRole("button", { name: t("integrations.save") }));
    expect(await screen.findByText("Jira saved. Run a test to check the connection.")).toBeInTheDocument();
    expect(put).toMatchObject({ enabled: true, secret_ref: "env:BUGCLONE_JIRA_TOKEN", webhook_secret_ref: null });
    expect(secret).toHaveValue("");
  });

  it("FP-21: tests and removes a configured provider from the keyboard", async () => {
    let deleted = false;
    server.use(
      ...baseHandlers(),
      http.post(api("projects/prj_demo/integrations/github/test"), () =>
        HttpResponse.json({ ok: false, provider: "github", detail: "token lacks the issues scope", scopes: ["metadata"] }),
      ),
      http.delete(api("projects/prj_demo/integrations/github"), () => {
        deleted = true;
        return new HttpResponse(null, { status: 204 });
      }),
    );
    const user = userEvent.setup();
    renderInProject(<IntegrationsView />, makeProject());
    const table = await screen.findByRole("table", { name: t("integrations.configured") });
    expect(within(table).getByText(t("integrations.secretSet"))).toBeInTheDocument();
    await user.click(within(table).getByRole("button", { name: "Test GitHub" }));
    expect(await screen.findByText("token lacks the issues scope")).toBeInTheDocument();
    expect(screen.getByText("Granted scopes: metadata")).toBeInTheDocument();
    await user.click(within(table).getByRole("button", { name: t("integrations.remove") }));
    expect(within(table).getByRole("button", { name: t("common.back") })).toHaveFocus();
    await user.click(within(table).getByRole("button", { name: t("integrations.removeConfirmButton") }));
    await waitFor(() => expect(deleted).toBe(true));
  });

  it("FP-21: imports a GitHub issue as a case and opens it", async () => {
    let body: Record<string, unknown> | null = null;
    server.use(
      ...baseHandlers(),
      http.post(api("integrations/github/issues/import"), async ({ request }) => {
        body = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json(makeCase({ id: "case_gh" }), { status: 201 });
      }),
    );
    const user = userEvent.setup();
    renderInProject(<IntegrationsView />, makeProject());
    const panel = (await screen.findByRole("heading", { name: t("integrations.importTitle") })).closest("section") as HTMLElement;
    await user.type(within(panel).getByLabelText(/Repository/), "acme/shop");
    await user.type(within(panel).getByLabelText(/Issue number/), "42");
    await user.click(within(panel).getByRole("button", { name: t("integrations.import") }));
    await waitFor(() => expect(navigation.router.push).toHaveBeenCalledWith("/cases/case_gh"));
    expect(body).toMatchObject({ project_id: "prj_demo", repo: "acme/shop", issue_number: 42 });
  });

  it("FT-17: publishing creates a PUBLISH_ISSUE approval shown with its exact destination before anything is sent", async () => {
    let body: Record<string, unknown> | null = null;
    const approval = makeApproval({
      id: "apr_pub",
      approval_type: "PUBLISH_ISSUE",
      scope: {
        approval_type: "PUBLISH_ISSUE",
        project_id: "prj_demo",
        action: "publish_issue_comment",
        spec_hash: "b".repeat(64),
        materials: ["report:run_done"],
        destinations: ["github:acme/shop#12"],
        expected_effect: "Create or update one BugClone comment",
      },
    });
    server.use(
      ...baseHandlers(),
      http.post(api("projects/prj_demo/integrations/github/publish"), async ({ request }) => {
        body = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json(approval, { status: 202 });
      }),
      http.get(api("approvals/apr_pub"), () => HttpResponse.json(approval)),
    );
    const user = userEvent.setup();
    renderInProject(<IntegrationsView />, makeProject());
    const panel = (await screen.findByRole("heading", { name: t("integrations.publishTitle") })).closest("section") as HTMLElement;
    await within(panel).findByRole("option", { name: /run_done/ });
    await user.type(within(panel).getByLabelText(/Repository/), "acme/shop");
    await user.type(within(panel).getByLabelText(/Issue number/), "12");
    await user.click(within(panel).getByRole("button", { name: t("integrations.publish") }));
    expect(await screen.findByText(t("integrations.publishApprovalRequested"))).toBeInTheDocument();
    expect(body).toMatchObject({ run_id: "run_done", target: { kind: "issue_comment", provider: "github", container: "acme/shop", item: "12" } });
    expect(body!.idempotency_key).toBeTruthy();
    expect(await screen.findByText("publish_issue_comment")).toBeInTheDocument();
    expect(screen.getAllByText("github:acme/shop#12").length).toBeGreaterThan(0);
  });

  it("FP-22: lists publications with status, approval binding and errors", async () => {
    server.use(
      http.get(api("projects/prj_demo/integrations"), () => HttpResponse.json([github])),
      http.get(api("projects/prj_demo/runs"), () => page([])),
      http.get(api("projects/prj_demo/publications"), ({ request }) =>
        new URL(request.url).searchParams.get("status") === "FAILED"
          ? page([{ ...publication, id: "pub_f", status: "FAILED", error: "GitHub answered 403", approval_id: null }])
          : page([publication]),
      ),
    );
    const user = userEvent.setup();
    renderInProject(<IntegrationsView />, makeProject());
    const table = await screen.findByRole("table", { name: t("integrations.publications") });
    expect(within(table).getByText("Awaiting approval")).toBeInTheDocument();
    expect(within(table).getByRole("link", { name: "apr_pub" })).toHaveAttribute("href", "/approvals/apr_pub");
    await user.selectOptions(screen.getByRole("combobox", { name: t("integrations.filter.status") }), "FAILED");
    expect(await screen.findByText("GitHub answered 403")).toBeInTheDocument();
  });

  it("FP-25: reviewers see configured providers and publications but no configuration or publish forms", async () => {
    server.use(...baseHandlers());
    renderInProject(<IntegrationsView />, makeProject({ my_role: "reviewer" }));
    expect(await screen.findByRole("table", { name: t("integrations.configured") })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: t("integrations.configure") })).toBeNull();
    expect(screen.queryByRole("heading", { name: t("integrations.publishTitle") })).toBeNull();
    expect(screen.queryByRole("button", { name: "Test GitHub" })).toBeNull();
  });

  it("FP-22: rejected configuration shows the API reason", async () => {
    server.use(
      ...baseHandlers([]),
      http.put(api("projects/prj_demo/integrations/github"), () =>
        envelope(422, "VALIDATION_FAILED", "settings.repositories: entries must look like owner/name"),
      ),
    );
    const user = userEvent.setup();
    renderInProject(<IntegrationsView />, makeProject());
    await screen.findByText(t("integrations.none"));
    await user.type(screen.getByLabelText(/Credential reference/), "env:GH_TOKEN");
    await user.click(screen.getByRole("button", { name: t("integrations.save") }));
    expect(await screen.findByText("settings.repositories: entries must look like owner/name")).toBeInTheDocument();
  });
});
