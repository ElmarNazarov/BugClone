// SPDX-License-Identifier: Apache-2.0
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { SIGNING_KEY_FILE, signatureMatch, signingKeyConsistent, verifyCommand } from "@/features/capsules/capsule-signature";
import { CapsuleView, resolveManifest } from "@/features/capsules/capsule-view";
import { CaseRuns } from "@/features/cases/case-runs";
import { SourcesView } from "@/features/sources/sources-view";
import { translate } from "@/i18n/core";
import { type CapsuleManifest, type CapsuleOut, type ReplayRequest, type RunCreate, type SigningKeyOut, type SourceCreate } from "@/lib/api/types";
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

/** Synthetic Ed25519 key material (not a real key pair). */
const FINGERPRINT = "f0".repeat(32);
const signingKey: SigningKeyOut = {
  key_id: `sha256:${FINGERPRINT}`,
  algorithm: "ed25519",
  fingerprint_sha256: FINGERPRINT,
  public_key_pem: `-----BEGIN PUBLIC KEY-----\nMCowBQYDK2VwAyEA${"A".repeat(43)}=\n-----END PUBLIC KEY-----\n`,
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

describe("source registration form (NFR-27, NFR-28)", () => {
  it("[NFR-27] [NFR-28] an invalid commit SHA is explained instead of repeating the field label", async () => {
    // Regression for 4e0e8d995171: the commit field's error text reused the "Commit SHA" label,
    // so an invalid value was flagged without saying what a valid SHA looks like.
    server.use(http.get(api("projects/prj_demo/sources"), () => page([])));
    const user = userEvent.setup();
    renderInProject(<SourcesView />, makeProject());
    expect(await screen.findByText(t("sources.empty"))).toBeInTheDocument();
    const commit = screen.getByLabelText(t("sources.commit"), { exact: false });
    await user.type(commit, "not-a-sha");
    expect(commit).toHaveAttribute("aria-invalid", "true");
    expect(commit).toHaveAccessibleDescription(expect.stringContaining(t("sources.commitInvalid")));
    expect(t("sources.commitInvalid")).not.toBe(t("sources.commit"));
    expect(translate("ru", "sources.commitInvalid")).not.toBe(translate("ru", "sources.commit"));
  });
});

describe("runs on a case (FR-39, T-20, NFR-15)", () => {
  it("[T-20] retrying a failed start reuses the idempotency key, then opens the run", async () => {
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
  function mockCapsule(overrides: Partial<CapsuleOut> = {}, key: SigningKeyOut | null = signingKey) {
    server.use(
      http.get(api("capsules/signing-key"), () => (key ? HttpResponse.json(key) : envelope(404, "NOT_FOUND", "no signing key"))),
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
      http.get(api("capsules/signing-key"), () => HttpResponse.json(signingKey)),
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

  it("[FR-36] [FP-28] shows the signing key, whether the capsule names it, and the offline verification command", async () => {
    const manifest: CapsuleManifest = {
      ...(capsule.manifest as unknown as CapsuleManifest),
      signature: { algorithm: "ed25519", key_id: signingKey.key_id, value: "c2lnbmF0dXJl" },
      negative_control_oracle_path: "tests/negative-control/oracle.json",
      portability: {
        support_profile_ids: ["linux-docker-compose"],
        run_profile: "local_trusted",
        adapters: [{ kind: "app", name: "demo-shop", version: "1.2.0" }],
        dependency_graph: { services: [], lockfiles: [] },
        source: { kind: "git_revision", commit: "abc1234" },
        images: [{ service: "api", ref: "registry.example.test/shop-api:1.4.2", origin: "digest", digest: `sha256:${"d".repeat(64)}` }],
        runner_image: "bugclone/runner:dev",
      } as unknown as CapsuleManifest["portability"],
      experiments: [
        {
          experiment_id: "exp_1",
          kind: "fault_injection",
          strict_verdict: "VERIFIED_REPRODUCTION",
          match_count: 3,
          sample_count: 3,
          profile_fingerprint: `sha256:${"e".repeat(64)}`,
          fault_profile_fingerprint: `sha256:${"9".repeat(64)}`,
          result_path: "experiments/exp_1/result.json",
          fault_events_path: "experiments/exp_1/fault-events.json",
        },
      ],
    };
    mockCapsule({ manifest: manifest as unknown as CapsuleOut["manifest"] });
    const user = userEvent.setup();
    renderUi(<CapsuleView capsuleId="cap_1" />);
    const panel = await screen.findByRole("region", { name: t("signing.title") });
    expect(await within(panel).findByText(t("signing.matchesDeployment"))).toBeInTheDocument();
    expect(within(panel).getByText(signingKey.key_id)).toBeInTheDocument();
    expect(within(panel).getByText(FINGERPRINT)).toBeInTheDocument();
    const command = `bugclone capsule verify ./bugclone-cap_1.bcz --public-key ${SIGNING_KEY_FILE} --require-signature --manifest-hash ${"m".repeat(64)}`;
    expect(within(panel).getByText(command)).toBeInTheDocument();
    expect(within(panel).getByRole("button", { name: `Copy ${t("signing.verifyTitle")}` })).toBeInTheDocument();
    // the PEM sits in a native disclosure (keyboard operable by the browser)
    const summary = within(panel).getByText(t("signing.showPem"));
    await user.click(summary);
    expect(summary.closest("details")).toHaveAttribute("open");
    expect(within(panel).getByText(/BEGIN PUBLIC KEY/)).toBeInTheDocument();
    expect(screen.getByText("linux-docker-compose")).toBeInTheDocument();
    expect(screen.getByText("registry.example.test/shop-api:1.4.2")).toBeInTheDocument();
    expect(screen.getByText(t("capsule.noModelProvider"))).toBeInTheDocument();
    expect(screen.getByText("tests/negative-control/oracle.json")).toBeInTheDocument();
    const experiments = screen.getByRole("table", { name: t("capsule.experiments") });
    expect(within(experiments).getByText("3 of 3 valid samples")).toBeInTheDocument();
    expect(within(experiments).getByText("experiments/exp_1/result.json, experiments/exp_1/fault-events.json")).toBeInTheDocument();
  });

  it("[FR-36] never claims a signature it cannot attribute: other keys, unsigned capsules and inconsistent keys", async () => {
    expect(signingKeyConsistent(signingKey)).toBe(true);
    expect(signingKeyConsistent({ ...signingKey, key_id: `sha256:${"0".repeat(64)}` })).toBe(false);
    expect(signatureMatch(null, signingKey)).toBe("unsigned");
    expect(signatureMatch({ key_id: signingKey.key_id, value: "x" }, signingKey)).toBe("deployment_key");
    expect(signatureMatch({ key_id: `sha256:${"1".repeat(64)}`, value: "x" }, signingKey)).toBe("other_key");
    expect(signatureMatch({ key_id: signingKey.key_id, value: "x" }, { ...signingKey, fingerprint_sha256: "1".repeat(64) })).toBe("unknown");
    expect(signatureMatch({ key_id: signingKey.key_id, value: "x" }, null)).toBe("unknown");
    expect(verifyCommand("bugclone-cap_1.bcz", null, false)).toBe("bugclone capsule verify ./bugclone-cap_1.bcz");

    mockCapsule({}, { ...signingKey, key_id: `sha256:${"2".repeat(64)}` });
    renderUi(<CapsuleView capsuleId="cap_1" />);
    const panel = await screen.findByRole("region", { name: t("signing.title") });
    expect(within(panel).getByText(t("signing.unsigned"))).toBeInTheDocument();
    expect(await within(panel).findByText(t("signing.inconsistent"))).toBeInTheDocument();
    expect(within(panel).getByText(t("signing.verifyHelpUnsigned"))).toBeInTheDocument();
  });

  it("[FR-36] [T-16] a manifest envelope bound to another hash than the capsule record is flagged", async () => {
    const envelopeHash = "x".repeat(64);
    expect(resolveManifest({ ...capsule, manifest: null }, { manifest_hash: envelopeHash, manifest: capsule.manifest }).mismatch).toBe(true);
    expect(resolveManifest({ ...capsule, manifest: null }, capsule.manifest)).toMatchObject({ hash: "m".repeat(64), mismatch: false });
    expect(resolveManifest({ ...capsule, manifest: null }, { unexpected: true }).manifest).toBeNull();
    mockCapsule({ manifest: null }, null);
    server.use(http.get(api("capsules/cap_1/manifest"), () => HttpResponse.json({ manifest_hash: envelopeHash, manifest: capsule.manifest })));
    renderUi(<CapsuleView capsuleId="cap_1" />);
    expect(await screen.findByText(t("capsule.hashMismatch"))).toBeInTheDocument();
    expect(screen.getByText("oracle/oracle.json")).toBeInTheDocument();
    expect(await screen.findByText(t("signing.unavailable"))).toBeInTheDocument();
  });
});
