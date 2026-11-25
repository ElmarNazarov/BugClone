import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { CapsuleView } from "@/features/capsules/capsule-view";
import { CaseRuns } from "@/features/cases/case-runs";
import { SourcesView } from "@/features/sources/sources-view";
import { translate } from "@/i18n/core";
import { type CapsuleOut, type ReplayRequest, type RunCreate, type SourceCreate } from "@/lib/api/types";
import { makeApproval, makeCase, makeProject, makeRun } from "@/test/fixtures";
import { navigation } from "@/test/navigation";
import { renderInProject, renderUi } from "@/test/render";
import { api, envelope, http, HttpResponse, page, server } from "@/test/server";

const t = (key: Parameters<typeof translate>[1], params?: Record<string, string | number>) => translate("en", key, params);

const capsule: CapsuleOut = {
  id: "cap_1",
  run_id: "run_1",
  case_id: "case_1",
  created_at: "2026-12-01T10:00:00Z",
  export_gate: "PASSED",
  variant: "SOURCE_REFERENCE",
  verification_state: "VERIFIED",
  artifact_id: "art_cap",
  manifest_hash: "m".repeat(64),
  manifest: {
    capsule_id: "cap_1",
    capsule_variant: "SOURCE_REFERENCE",
    case_id: "case_1",
    created_at: "2026-12-01T10:00:00Z",
    verdict: "VERIFIED_REPRODUCTION",
    tool_version: "0.9.0",
    files: [{ path: "oracle/oracle.json", role: "oracle", bytes: 512, sha256: "a".repeat(64) }],
    limitations: ["Source code is referenced, not included."],
  },
};

describe("sources (FR-07)", () => {
  it("FR-07: registers a git revision idempotently and validates the commit SHA", async () => {
    const bodies: Array<{ body: SourceCreate; key: string | null }> = [];
    server.use(
      http.get(api("projects/prj_demo/sources"), () => page([])),
      http.post(api("projects/prj_demo/sources"), async ({ request }) => {
        bodies.push({ body: (await request.json()) as SourceCreate, key: request.headers.get("idempotency-key") });
        return HttpResponse.json({ id: "src_1", project_id: "prj_demo", kind: "git_revision", created_at: "2026-12-01T10:00:00Z" }, { status: 201 });
      }),
    );
    const user = userEvent.setup();
    renderInProject(<SourcesView />, makeProject());
    expect(await screen.findByText(t("sources.empty"))).toBeInTheDocument();
    await user.type(screen.getByLabelText(t("sources.repoPath"), { exact: false }), "/work/shop");
    const commit = screen.getByLabelText(t("sources.commit"), { exact: false });
    await user.type(commit, "xyz");
    expect(commit).toHaveAccessibleDescription(new RegExp(t("sources.commitInvalid").slice(0, 20)));
    await user.clear(commit);
    await user.type(commit, "abc1234def");
    await user.click(screen.getByRole("button", { name: t("sources.register") }));
    expect(await screen.findByText(t("sources.registered"))).toBeInTheDocument();
    expect(bodies[0]!.body).toMatchObject({ kind: "git_revision", repo_path: "/work/shop", commit: "abc1234def", include_uncommitted: false });
    expect(bodies[0]!.key).toBeTruthy();
  });
});

describe("runs on a case (FR-39, T-20, NFR-15)", () => {
  it("T-20: retrying a failed start reuses the idempotency key, then opens the run", async () => {
    const keys: Array<string | null> = [];
    let body: RunCreate | null = null;
    server.use(
      http.get(api("cases/case_1/runs"), () => page([makeRun({ status: "FAILED" })])),
      http.post(api("cases/case_1/runs"), async ({ request }) => {
        keys.push(request.headers.get("idempotency-key"));
        body = (await request.json()) as RunCreate;
        if (keys.length === 1) return envelope(503, "BACKEND_UNAVAILABLE", "queue unavailable");
        return HttpResponse.json(makeRun({ id: "run_9", status: "QUEUED" }), { status: 202 });
      }),
    );
    const user = userEvent.setup();
    renderUi(<CaseRuns value={makeCase()} planId="plan_1" canRun />);
    const table = await screen.findByRole("table", { name: t("runs.title") });
    expect(within(table).getByRole("link", { name: /run_1/ })).toHaveAttribute("href", "/runs/run_1");
    await user.click(screen.getByRole("button", { name: t("runs.start") }));
    expect(await screen.findByText("queue unavailable")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: t("runs.start") }));
    await waitFor(() => expect(navigation.router.push).toHaveBeenCalledWith("/runs/run_9"));
    expect(keys[0]).toBeTruthy();
    expect(keys[1]).toBe(keys[0]);
    expect(body).toMatchObject({ kind: "reproduce", plan_id: "plan_1", data_mode: "synthetic_only", idempotency_key: keys[0] });
  });

  it("FR-01: principals without run permission cannot start runs", async () => {
    server.use(http.get(api("cases/case_1/runs"), () => page([])));
    renderUi(<CaseRuns value={makeCase()} planId={null} canRun={false} />);
    expect(await screen.findByText(t("runs.empty"))).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: t("runs.start") })).not.toBeInTheDocument();
  });
});

describe("capsule page (FR-36, FR-37)", () => {
  function mockCapsule(overrides: Partial<CapsuleOut> = {}) {
    server.use(
      http.get(api("capsules/cap_1"), () => HttpResponse.json({ ...capsule, ...overrides })),
      http.get(api("cases/case_1"), () => HttpResponse.json(makeCase())),
      http.get(api("projects/prj_demo"), () => HttpResponse.json(makeProject())),
    );
  }

  it("FR-36: shows the manifest, verification state and the local replay command", async () => {
    mockCapsule();
    renderUi(<CapsuleView capsuleId="cap_1" />);
    expect(await screen.findByText("oracle/oracle.json")).toBeInTheDocument();
    expect(screen.getByText("Source code is referenced, not included.")).toBeInTheDocument();
    expect(screen.getByText("bugclone replay ./bugclone-cap_1.bcz")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: t("capsule.download") })).toBeInTheDocument();
  });

  it("FR-37: replaying a source-reference capsule requires a source and starts a new run", async () => {
    let replay: ReplayRequest | null = null;
    mockCapsule();
    server.use(
      http.post(api("capsules/cap_1/replays"), async ({ request }) => {
        replay = (await request.json()) as ReplayRequest;
        return HttpResponse.json(makeRun({ id: "run_replay", kind: "replay" }), { status: 202 });
      }),
    );
    const user = userEvent.setup();
    renderUi(<CapsuleView capsuleId="cap_1" />);
    const replayButton = await screen.findByRole("button", { name: t("capsule.replay") });
    expect(replayButton).toBeDisabled();
    await user.type(screen.getByLabelText(new RegExp(`^${t("capsule.sourceId")}`)), "src_1");
    await user.click(replayButton);
    await waitFor(() => expect(navigation.router.push).toHaveBeenCalledWith("/runs/run_replay"));
    expect(replay).toMatchObject({ repetitions: 3, source_id: "src_1", profile: "local_trusted" });
  });

  it("FR-36: an export awaiting approval is reviewed in place and the download appears once approved", async () => {
    let approved = false;
    server.use(
      http.get(api("capsules/cap_1"), () =>
        HttpResponse.json(approved ? capsule : { ...capsule, pending_approval_id: "apr_exp", artifact_id: null }),
      ),
      http.get(api("cases/case_1"), () => HttpResponse.json(makeCase())),
      http.get(api("projects/prj_demo"), () => HttpResponse.json(makeProject())),
      http.get(api("approvals/apr_exp"), () =>
        HttpResponse.json(
          makeApproval({
            id: "apr_exp",
            approval_type: "EXPORT_CAPSULE",
            scope_hash: "c".repeat(64),
            scope: {
              approval_type: "EXPORT_CAPSULE",
              project_id: "prj_demo",
              case_id: "case_1",
              action: "export_capsule",
              spec_hash: "b".repeat(64),
              materials: ["capsule:cap_1"],
              destinations: ["local download"],
              expected_effect: "Export capsule cap_1 (source referenced)",
            },
          }),
        ),
      ),
      http.post(api("approvals/apr_exp/decide"), () => {
        approved = true;
        return HttpResponse.json(makeApproval({ id: "apr_exp", approval_type: "EXPORT_CAPSULE", status: "APPROVED" }));
      }),
    );
    const user = userEvent.setup();
    renderUi(<CapsuleView capsuleId="cap_1" />, { me: { id: "usr_owner", kind: "user", display_name: "Owner", subject: "owner" } });
    const pending = await screen.findByRole("region", { name: t("capsule.pendingApproval") });
    expect(within(pending).getByRole("link", { name: t("capsule.openApproval") })).toHaveAttribute("href", "/approvals/apr_exp");
    expect(await within(pending).findByText("Export capsule cap_1 (source referenced)")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: t("capsule.download") })).not.toBeInTheDocument();
    await user.click(within(pending).getByLabelText(t("approval.confirm", { hash: "c".repeat(16) })));
    await user.click(within(pending).getByRole("button", { name: t("approval.approve") }));
    expect(await screen.findByRole("button", { name: t("capsule.download") })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: t("capsule.pendingApproval") })).not.toBeInTheDocument();
  });
});
