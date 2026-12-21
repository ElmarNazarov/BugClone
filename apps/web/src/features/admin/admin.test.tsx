// SPDX-License-Identifier: Apache-2.0
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { CapabilitiesView } from "@/features/admin/capabilities-view";
import { TokensView } from "@/features/admin/tokens-view";
import { WorkersView } from "@/features/admin/workers-view";
import { ApprovalReview } from "@/features/approvals/approval-review";
import { ApprovalsInbox, CaseApprovals } from "@/features/approvals/approvals-inbox";
import { inboxFiltersFrom } from "@/lib/list-filters";
import { AuditLog, localToIso } from "@/features/audit/audit-log";
import { ProjectSettings, splitList } from "@/features/settings/project-settings";
import { translate } from "@/i18n/core";
import { type ProjectPolicy, type TokenCreate } from "@/lib/api/types";
import { makeApproval, makeCase, makeProject } from "@/test/fixtures";
import { navigation } from "@/test/navigation";
import { renderInProject, renderUi } from "@/test/render";
import { api, envelope, http, HttpResponse, page, server } from "@/test/server";

const t = (key: Parameters<typeof translate>[1], params?: Record<string, string | number>) => translate("en", key, params);

describe("approvals inbox (TH-11, FR-26)", () => {
  it("FR-26: falls back to per-case approvals when the project route is missing and filters by effective status", async () => {
    server.use(
      http.get(api("projects/prj_demo/approvals"), () => envelope(404, "NOT_FOUND", "Not Found")),
      http.get(api("projects/prj_demo/cases"), () => page([makeCase({ id: "case_1" }), makeCase({ id: "case_2", title: "Other" })])),
      http.get(api("cases/case_1/approvals"), () =>
        page([makeApproval({ id: "apr_1" }), makeApproval({ id: "apr_old", status: "REJECTED", created_at: "2026-11-01T00:00:00Z" })]),
      ),
      http.get(api("cases/case_2/approvals"), () =>
        page([makeApproval({ id: "apr_exp", case_id: "case_2", expires_at: "2020-01-01T00:00:00Z", approval_type: "EXPORT_CAPSULE" })]),
      ),
    );
    const user = userEvent.setup();
    renderInProject(<ApprovalsInbox />, makeProject());
    expect(await screen.findByText(t("approvals.aggregated"))).toBeInTheDocument();
    const status = screen.getByRole("combobox", { name: t("approvals.filter.status") });
    expect(status).toHaveValue("PENDING");
    const pending = await screen.findByRole("table", { name: t("approvals.title") });
    expect(within(pending).getAllByRole("row")).toHaveLength(2);
    expect(within(pending).getByRole("link", { name: "Review and decide: Launch plan approval apr_1" })).toHaveAttribute("href", "/approvals/apr_1");

    await user.selectOptions(status, "all");
    await waitFor(() => expect(within(screen.getByRole("table", { name: t("approvals.title") })).getAllByRole("row")).toHaveLength(4));
    const all = screen.getByRole("table", { name: t("approvals.title") });
    expect(within(all).getAllByText("Expired").length).toBeGreaterThan(0);
    expect(within(all).getAllByText("Rejected").length).toBeGreaterThan(0);

    await user.selectOptions(status, "EXPIRED");
    await waitFor(() => expect(within(screen.getByRole("table", { name: t("approvals.title") })).getAllByRole("row")).toHaveLength(2));
  });

  it("TH-11: filters on the server and shows what is approved, its hash binding and its expiry", async () => {
    const queries: string[] = [];
    server.use(
      http.get(api("projects/prj_demo/approvals"), ({ request }) => {
        queries.push(new URL(request.url).search);
        return page([
          makeApproval({
            approval_type: "EXPORT_CAPSULE",
            scope: {
              approval_type: "EXPORT_CAPSULE",
              project_id: "prj_demo",
              action: "export_capsule",
              spec_hash: "c".repeat(64),
              materials: ["cap_1", "art_2"],
              destinations: ["download"],
              expected_effect: "Create a portable capsule archive",
            },
          }),
        ]);
      }),
    );
    const user = userEvent.setup();
    renderInProject(<ApprovalsInbox initialFilters={{ status: "PENDING", type: "" }} />, makeProject());
    const table = await screen.findByRole("table", { name: t("approvals.title") });
    expect(queries[0]).toContain("status=PENDING");
    expect(within(table).getByText("export_capsule")).toBeInTheDocument();
    expect(within(table).getByText("Create a portable capsule archive")).toBeInTheDocument();
    expect(within(table).getByText(/2 material\(s\)/)).toBeInTheDocument();
    expect(within(table).getByText("ffffffffffff")).toHaveAttribute("title", "f".repeat(64));
    expect(within(table).getByText("cccccccccccc")).toHaveAttribute("title", "c".repeat(64));
    expect(within(table).getByRole("link", { name: "Review and decide: Export capsule approval apr_1" })).toBeInTheDocument();
    expect(screen.queryByText(t("approvals.aggregated"))).not.toBeInTheDocument();

    await user.selectOptions(screen.getByRole("combobox", { name: t("approvals.filter.type") }), "PUBLISH_ISSUE");
    await waitFor(() => expect(queries.at(-1)).toContain("approval_type=PUBLISH_ISSUE"));
    expect(navigation.router.replace).toHaveBeenLastCalledWith("/projects/prj_demo/approvals?type=PUBLISH_ISSUE", { scroll: false });
  });

  it("[TH-11] [FR-26] a case lists its whole approval history and narrows it with server-side filters", async () => {
    const queries: string[] = [];
    server.use(
      http.get(api("cases/case_1/approvals"), ({ request }) => {
        const query = new URL(request.url).searchParams;
        queries.push(query.toString());
        const all = [
          makeApproval({ id: "apr_1" }),
          makeApproval({ id: "apr_2", status: "REJECTED", approval_type: "EXPORT_CAPSULE" }),
        ];
        return page(all.filter((a) => (!query.get("status") || a.status === query.get("status")) && (!query.get("approval_type") || a.approval_type === query.get("approval_type"))));
      }),
    );
    const user = userEvent.setup();
    renderUi(<CaseApprovals caseId="case_1" />);
    const table = await screen.findByRole("table", { name: t("case.tab.approvals") });
    expect(within(table).getAllByRole("row")).toHaveLength(3);
    expect(queries[0]).not.toContain("status=");
    const status = screen.getByRole("combobox", { name: t("approvals.filter.status") });
    expect(status).toHaveValue("all");
    // keyboard: the filters are native selects reachable with Tab
    await user.tab();
    expect(status).toHaveFocus();
    await user.selectOptions(screen.getByRole("combobox", { name: t("approvals.filter.type") }), "EXPORT_CAPSULE");
    await waitFor(() => expect(queries.at(-1)).toContain("approval_type=EXPORT_CAPSULE"));
    await waitFor(() => expect(within(screen.getByRole("table", { name: t("case.tab.approvals") })).getAllByRole("row")).toHaveLength(2));
    await user.selectOptions(status, "PENDING");
    expect(await screen.findByText(t("approvals.empty"))).toBeInTheDocument();
    expect(queries.at(-1)).toContain("status=PENDING&approval_type=EXPORT_CAPSULE");
  });

  it("TH-11: reads the inbox filters from the URL (missing status means PENDING)", () => {
    expect(inboxFiltersFrom({})).toEqual({ status: "PENDING", type: "" });
    expect(inboxFiltersFrom({ status: "all", type: "EXPORT_CAPSULE" })).toEqual({ status: "all", type: "EXPORT_CAPSULE" });
    expect(inboxFiltersFrom({ status: "bogus" })).toEqual({ status: "PENDING", type: "" });
  });
});

describe("audit log (FR-43)", () => {
  it("FR-43: lists audit events with decisions and requests an export for a time window", async () => {
    let exportBody: unknown = null;
    server.use(
      http.get(api("projects/prj_demo/audit"), () =>
        page([
          { id: "ev1", occurred_at: "2026-12-01T10:00:00Z", operation: "approval.decide", outcome: "allowed", principal_id: "usr_owner", subject_ref: "apr_1", request_id: "req_1" },
          { id: "ev2", occurred_at: "2026-12-01T10:01:00Z", operation: "capsule.download", outcome: "denied", principal_id: "svc_agent", metadata: { reason: "revoked" } },
        ]),
      ),
      http.post(api("projects/prj_demo/audit-exports"), async ({ request }) => {
        exportBody = await request.json();
        return HttpResponse.json({ id: "exp_1" }, { status: 202 });
      }),
    );
    const user = userEvent.setup();
    renderInProject(<AuditLog />, makeProject());
    const table = await screen.findByRole("table", { name: t("audit.title") });
    expect(within(table).getByText("capsule.download")).toBeInTheDocument();
    expect(within(table).getByText("denied")).toBeInTheDocument();
    await user.type(screen.getByLabelText(t("audit.since")), "2026-12-01T00:00");
    await user.click(screen.getByRole("button", { name: t("audit.export") }));
    expect(await screen.findByText(t("audit.exportRequested"))).toBeInTheDocument();
    expect(exportBody).toMatchObject({ since: localToIso("2026-12-01T00:00") });
    expect(localToIso("")).toBeNull();
  });
});

describe("project settings (FR-01, NFR-25)", () => {
  it("FR-01: owners save policy changes with If-Match and see conflicts", async () => {
    let ifMatch: string | null = null;
    let body: { policy?: { max_concurrent_runs?: number; external_provider_allowed?: boolean; custom_flag?: string } } | null = null;
    let conflict = false;
    server.use(
      http.get(api("projects/prj_demo/members"), () => page([{ principal_id: "usr_owner", role: "owner", display_name: "Owner" }])),
      http.patch(api("projects/prj_demo"), async ({ request }) => {
        ifMatch = request.headers.get("if-match");
        body = (await request.json()) as typeof body;
        if (conflict) return envelope(412, "PRECONDITION_FAILED", "Version mismatch");
        return HttpResponse.json(makeProject({ version: 4 }));
      }),
    );
    const user = userEvent.setup();
    renderInProject(<ProjectSettings />, makeProject({ policy: { ...makeProject().policy, custom_flag: "keep" } as ProjectPolicy }));
    const concurrent = await screen.findByLabelText(t("policy.maxConcurrent"));
    await user.clear(concurrent);
    await user.type(concurrent, "4");
    await user.click(screen.getByLabelText(t("policy.externalProvider")));
    const policyForm = screen.getByLabelText(t("policy.maxConcurrent")).closest("form") as HTMLFormElement;
    await user.click(within(policyForm).getByRole("button", { name: t("common.save") }));
    expect(await screen.findByText(t("settings.saved", { version: 4 }))).toBeInTheDocument();
    expect(ifMatch).toMatch(/3/);
    expect(body!.policy).toMatchObject({ max_concurrent_runs: 4, external_provider_allowed: true, custom_flag: "keep" });

    conflict = true;
    await user.click(within(policyForm).getByRole("button", { name: t("common.save") }));
    expect(await screen.findByText(t("settings.conflict"))).toBeInTheDocument();
  });

  it("FR-01: non-owners see a read-only policy", async () => {
    server.use(http.get(api("projects/prj_demo/members"), () => page([])));
    renderInProject(<ProjectSettings />, makeProject({ my_role: "reviewer" }));
    expect(await screen.findByText(t("settings.readOnly"))).toBeInTheDocument();
    expect(screen.getByLabelText(t("policy.maxConcurrent"))).toBeDisabled();
    expect(screen.queryByText(t("settings.danger"))).not.toBeInTheDocument();
  });

  it("FR-01: policy list fields split on commas and new lines", () => {
    expect(splitList(" a.example, b.example\nc ")).toEqual(["a.example", "b.example", "c"]);
    expect(splitList("")).toEqual([]);
  });
});

describe("tokens (FR-47, NFR-25)", () => {
  it("FR-47: shows a new token exactly once and revokes tokens", async () => {
    let created: TokenCreate | null = null;
    let revoked = false;
    server.use(
      http.get(api("tokens"), () =>
        page([{ id: "tok_old", name: "ci", principal_id: "svc_ci", scopes: ["case:read"], expires_at: "2099-01-01T00:00:00Z" }]),
      ),
      http.post(api("tokens"), async ({ request }) => {
        created = (await request.json()) as TokenCreate;
        return HttpResponse.json(
          { id: "tok_new", name: "agent", principal_id: "svc_agent", scopes: ["case:read"], expires_at: "2099-01-01T00:00:00Z", token: "bc_secret_value" },
          { status: 201 },
        );
      }),
      http.delete(api("tokens/tok_old"), () => {
        revoked = true;
        return new HttpResponse(null, { status: 204 });
      }),
    );
    const user = userEvent.setup();
    renderUi(<TokensView />);
    const table = await screen.findByRole("table", { name: t("tokens.title") });
    await user.type(screen.getByLabelText(new RegExp(t("tokens.name"))), "agent");
    await user.type(screen.getByLabelText(t("tokens.projects")), "prj_demo, prj_b");
    await user.click(screen.getByRole("checkbox", { name: "run:read" }));
    await user.click(screen.getByRole("button", { name: t("tokens.create") }));

    const secret = await screen.findByLabelText(t("tokens.secretLabel"));
    expect(secret).toHaveValue("bc_secret_value");
    expect(secret).toHaveAttribute("readonly");
    expect(created).toMatchObject({ name: "agent", kind: "service", project_ids: ["prj_demo", "prj_b"], scopes: ["case:read"] });
    expect(within(table).queryByText("bc_secret_value")).not.toBeInTheDocument();
    expect(within(table).getByText("agent")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: t("common.close") }));
    expect(screen.queryByDisplayValue("bc_secret_value")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: t("tokens.revoke", { name: "ci" }) }));
    await waitFor(() => expect(revoked).toBe(true));
    expect(within(table).getByText(t("tokens.revoked"))).toBeInTheDocument();
  });
});

describe("workers and capabilities (FR-46, FR-49)", () => {
  it("FR-46: shows pools, capacity and unhealthy workers", async () => {
    const worker = { id: "wrk_1", kind: "docker", pool: "default", heartbeat_age_seconds: 4, state: "unhealthy", reason: "docker daemon unreachable", active_sandboxes: 1, capabilities: ["docker"] };
    server.use(
      http.get(api("admin/workers"), () => HttpResponse.json([worker])),
      http.get(api("worker-pools"), () => HttpResponse.json([{ pool_id: "default", capacity: 4, queue_depth: 2, workers: [worker] }])),
    );
    renderUi(<WorkersView />);
    expect(await screen.findByText("docker daemon unreachable")).toBeInTheDocument();
    expect(screen.getByRole("meter", { name: t("workers.capacity") })).toBeInTheDocument();
    expect(screen.getByText("4 s ago")).toBeInTheDocument();
  });

  it("FR-46: a forbidden workers route is reported, not hidden", async () => {
    server.use(
      http.get(api("admin/workers"), () => envelope(403, "FORBIDDEN", "operator role required")),
      http.get(api("worker-pools"), () => envelope(403, "FORBIDDEN", "operator role required")),
    );
    renderUi(<WorkersView />);
    expect(await screen.findByText("operator role required")).toBeInTheDocument();
  });

  it("FR-49: lists components with remediation and validates an adapter manifest", async () => {
    let validated: unknown = null;
    server.use(
      http.get(api("capabilities"), () =>
        HttpResponse.json({ tool_version: "0.9.0", components: [{ component: "playwright", level: "unsupported", remediation: "Install browsers" }] }),
      ),
      http.get(api("adapters"), () =>
        HttpResponse.json([{ manifest: { name: "django", kind: "app", version: "1.0.0", features: ["seed"] }, level: "supported", installed: true }]),
      ),
      http.get(api("projects"), () => page([])),
      http.post(api("adapters/validate"), async ({ request }) => {
        validated = await request.json();
        return HttpResponse.json({ manifest: { name: "x", kind: "app" }, level: "experimental" });
      }),
    );
    const user = userEvent.setup();
    renderUi(<CapabilitiesView />);
    expect(await screen.findByText("Install browsers")).toBeInTheDocument();
    expect(screen.getByText(t("capabilities.toolVersion", { version: "0.9.0" }))).toBeInTheDocument();
    expect(await screen.findByText("django")).toBeInTheDocument();

    const manifest = screen.getByLabelText(t("adapters.manifest"));
    await user.clear(manifest);
    await user.type(manifest, "{{not json");
    await user.click(screen.getByRole("button", { name: t("adapters.validateButton") }));
    expect(await screen.findByText(/Invalid JSON/)).toBeInTheDocument();
    expect(validated).toBeNull();

    await user.clear(manifest);
    await user.click(manifest);
    await user.paste('{"name":"x","kind":"app"}');
    await user.click(screen.getByRole("button", { name: t("adapters.validateButton") }));
    expect(await screen.findByText(t("adapters.validResult", { level: "experimental" }))).toBeInTheDocument();
    expect(validated).toEqual({ manifest: { name: "x", kind: "app" } });
  });

  it("FT-18: validates a third-party adapter for a project and shows the blocking trust problems and the approval", async () => {
    let query = "";
    const approval = makeApproval({
      id: "apr_ad",
      approval_type: "INSTALL_ADAPTER",
      case_id: null,
      scope: {
        approval_type: "INSTALL_ADAPTER",
        project_id: "prj_demo",
        action: "install_adapter",
        spec_hash: "9".repeat(64),
        materials: ["acme-adapter==1.2.0", "sha256:" + "1".repeat(64)],
        destinations: [],
        expected_effect: "Allow the adapter to run in this project",
      },
    });
    server.use(
      http.get(api("capabilities"), () => HttpResponse.json({ tool_version: "0.9.0", components: [] })),
      http.get(api("adapters"), () => HttpResponse.json([])),
      http.get(api("projects"), () => page([makeProject(), makeProject({ id: "prj_rev", name: "Reviewed", my_role: "reviewer" })])),
      http.post(api("adapters/validate"), ({ request }) => {
        query = new URL(request.url).search;
        return HttpResponse.json({
          manifest: { name: "acme-adapter", kind: "app", version: "1.2.0", trusted: false },
          level: "blocked",
          detail: "approval_required: INSTALL_ADAPTER approval apr_ad is pending",
          distribution: "acme-adapter",
          distribution_version: "1.2.0",
          trust_verdict: "approval_required",
          trust_reason: "not in the trust policy",
          approval_id: "apr_ad",
          problems: ["approval_required: INSTALL_ADAPTER approval apr_ad is pending", "digest_mismatch: declared digest does not match the installed distribution"],
          reports: [{ component: "docker", level: "supported", detail: "24.0" }],
        });
      }),
      http.get(api("approvals/apr_ad"), () => HttpResponse.json(approval)),
    );
    const user = userEvent.setup();
    renderUi(<CapabilitiesView />);
    const projectSelect = await screen.findByRole("combobox", { name: t("adapters.project") });
    await waitFor(() => expect(projectSelect).toHaveValue("prj_demo"));
    expect(within(projectSelect).queryByRole("option", { name: "Reviewed" })).toBeNull();
    await user.click(screen.getByLabelText(t("adapters.manifest")));
    await user.paste('{"name":"acme-adapter","kind":"app","version":"1.2.0"}');
    await user.click(screen.getByRole("button", { name: t("adapters.validateButton") }));
    expect(await screen.findByText(t("adapters.problems"))).toBeInTheDocument();
    expect(query).toBe("?project_id=prj_demo");
    expect(screen.getByText("digest_mismatch: declared digest does not match the installed distribution")).toBeInTheDocument();
    expect(screen.getByText("Approval required")).toBeInTheDocument();
    expect(screen.getByText("not in the trust policy")).toBeInTheDocument();
    expect(await screen.findByText("install_adapter")).toBeInTheDocument();
    expect(screen.getByRole("table", { name: t("adapters.reports") })).toBeInTheDocument();
  });
});

describe("approval review decision (TH-11, NFR-27)", () => {
  it("[TH-11] [NFR-27] the decision confirmation stays visible after the approval leaves PENDING", async () => {
    // Regression for 07f258a02078: once the decided approval replaced the PENDING one, the panel
    // switched to the "not pending" notice and the live confirmation of the decision disappeared.
    server.use(
      http.get(api("approvals/apr_1"), () => HttpResponse.json(makeApproval())),
      http.post(api("approvals/apr_1/decide"), () =>
        HttpResponse.json(makeApproval({ status: "REJECTED", approved_by: "usr_owner" })),
      ),
    );
    const user = userEvent.setup();
    renderUi(<ApprovalReview approvalId="apr_1" />, { me: { id: "usr_owner", kind: "user", display_name: "Owner", subject: "owner" } });
    await user.click(await screen.findByRole("button", { name: t("approval.reject") }));
    expect(await screen.findByText(t("approval.decided", { status: "Rejected" }))).toBeInTheDocument();
    // the details already show the new status, and the confirmation is not replaced by the "not pending" notice
    expect(await screen.findByText("Rejected")).toBeInTheDocument();
    expect(screen.queryByText(t("approval.notPending", { status: "Rejected" }))).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: t("approval.reject") })).not.toBeInTheDocument();
  });
});
