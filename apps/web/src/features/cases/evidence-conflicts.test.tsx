// SPDX-License-Identifier: Apache-2.0
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { analysisReportsConflict, confidenceImpact, EvidenceConflicts, trustOptions, typedConflicts } from "@/features/cases/evidence-conflicts";
import { translate } from "@/i18n/core";
import { type ConflictResolutionCreate, type EvidenceConflict, type Observation } from "@/lib/api/types";
import { renderUi } from "@/test/render";
import { api, envelope, http, HttpResponse, server } from "@/test/server";

const t = (key: Parameters<typeof translate>[1], params?: Record<string, string | number>) => translate("en", key, params);
/** A RegExp that matches `text` literally (every metacharacter, backslash included, is escaped). */
const literal = (text: string) => new RegExp(text.replace(/[\\^$.*+?()[\]{}|]/g, "\\$&"));

/** Synthetic conflict: the screenshot shows success while the HAR records HTTP 500. */
function makeConflict(overrides: Partial<EvidenceConflict> = {}): EvidenceConflict {
  return {
    id: "cfl_1",
    fingerprint: "sha256:" + "c".repeat(64),
    subject: "http_status",
    kind: "status_mismatch",
    severity: "strong",
    blocking: true,
    resolved: false,
    summary: "The screenshot shows a confirmation while the server answered HTTP 500",
    question: "Did the payment go through?",
    sides: [
      {
        modality: "visual",
        observation_id: "obs_ocr",
        source_artifact_id: "art_shot",
        locator: { artifact_id: "art_shot", kind: "bbox", bbox: [0.1, 0.2, 0.4, 0.25] },
        extractor: "bugclone_media.ocr",
        confidence: "UNCERTAIN",
        claim: "Payment successful",
        excerpt: "Payment successful",
        statuses: [],
        values: [],
      },
      {
        modality: "machine",
        observation_id: "obs_har",
        source_artifact_id: "art_har",
        locator: { artifact_id: "art_har", kind: "jsonpath", jsonpath: "$.log.entries[3].response.status" },
        extractor: "bugclone_media.har",
        confidence: "CONFIRMED",
        claim: "POST /api/pay answered 500",
        statuses: [500],
        values: [],
      },
    ],
    diff: {
      expected: "status == 200",
      comparisons: ["status == 200"],
      sides: [
        { modality: "visual", checks: [{ comparison: "status == 200", outcome: "holds", detail: "confirmation text shown" }] },
        { modality: "machine", checks: [{ comparison: "status == 200", outcome: "violated" }], statuses: [500] },
      ],
      differences: [{ field: "total", left: "visual", left_values: [42.5], right: "machine", right_values: [40], delta: 2.5 }],
      visual_differences: [],
    },
    ...overrides,
  };
}

describe("evidence conflicts (FT-06)", () => {
  it("[FT-06] [FR-08] shows every side with its source, claim, values and exact evidence, the diff and the lowered confidence", () => {
    renderUi(<EvidenceConflicts analysis={{ observations: [], conflicts: [makeConflict()] }} caseId="case_1" />);
    expect(screen.getByText(t("conflict.noRootCause"))).toBeInTheDocument();
    expect(screen.getByText(t("conflict.blockingHelp"))).toBeInTheDocument();
    const card = screen.getByRole("article", { name: "The screenshot shows a confirmation while the server answered HTTP 500" });
    expect(within(card).getByText(t("conflictSeverity.strong"))).toBeInTheDocument();
    expect(within(card).getByText(t("confidenceImpact.all_hypotheses"))).toBeInTheDocument();
    expect(within(card).getByText(t("conflict.blocking"))).toBeInTheDocument();
    expect(within(card).getByText("Did the payment go through?")).toBeInTheDocument();
    const sides = within(card).getByRole("table", { name: t("conflict.sidesCaption", { subject: "http_status" }) });
    const rows = within(sides).getAllByRole("row");
    expect(within(rows[1]!).getByText(t("modality.visual"))).toBeInTheDocument();
    expect(within(rows[1]!).getByText(/region 0.1, 0.2, 0.4, 0.25/)).toBeInTheDocument();
    expect(within(rows[1]!).getByRole("button", { name: `${t("lab.downloadEvidence")} art_shot` })).toBeInTheDocument();
    expect(within(rows[2]!).getByText(t("modality.machine"))).toBeInTheDocument();
    expect(within(rows[2]!).getByText("HTTP status: 500")).toBeInTheDocument();
    expect(within(rows[2]!).getByText(/\$\.log\.entries\[3\]\.response\.status/)).toBeInTheDocument();
    const checks = within(card).getByRole("table", { name: t("conflict.checksCaption") });
    expect(within(checks).getByText(t("checkOutcome.violated"))).toBeInTheDocument();
    expect(within(checks).getByText(t("checkOutcome.holds"))).toBeInTheDocument();
    const differences = within(card).getByRole("table", { name: t("conflict.differencesCaption") });
    expect(within(differences).getByText("2.5")).toBeInTheDocument();
    // a viewer sees the conflict but no resolution form
    expect(within(card).queryByRole("button", { name: t("conflict.resolve") })).toBeNull();
  });

  it("[FT-06] derives the confidence impact like the analyzer and reads conflicts stored in CONFLICT observations", () => {
    expect(confidenceImpact(makeConflict({ confidence_impact: null }))).toBe("all_hypotheses");
    expect(confidenceImpact(makeConflict({ confidence_impact: null, severity: "weak" }))).toBe("contested_evidence");
    expect(confidenceImpact(makeConflict({ confidence_impact: null, resolved: true }))).toBe("none");
    expect(confidenceImpact(makeConflict({ confidence_impact: "contested_evidence" }))).toBe("contested_evidence");
    expect(trustOptions(makeConflict())).toEqual(["visual", "machine", "both"]);
    expect(trustOptions(makeConflict({ sides: [] }))).toEqual(["visual", "machine", "reported", "both"]);

    const stored: Observation = {
      id: "obs_cfl",
      case_id: "case_1",
      fact_kind: "CONFLICT",
      text_sanitized: "conflict",
      data: { conflict: makeConflict({ id: "cfl_stored" }) },
    } as Observation;
    expect(typedConflicts({ observations: [stored] }).map((c) => c.id)).toEqual(["cfl_stored"]);
    expect(analysisReportsConflict({ observations: [stored] })).toBe(true);
    expect(analysisReportsConflict({ observations: [], conflicts: [makeConflict({ resolved: true })] })).toBe(false);
    renderUi(<EvidenceConflicts analysis={{ observations: [], conflicts: [makeConflict({ resolved: true, resolution: { trusted: "machine", note: "HAR is authoritative", author: "usr_1" } })] }} />);
    expect(screen.getByText(t("conflict.allResolved"))).toBeInTheDocument();
    expect(screen.getByText("HAR is authoritative")).toBeInTheDocument();
    expect(screen.getByText(t("trusted.machine"))).toBeInTheDocument();
  });

  it("[FT-06] [NFR-27] a member resolves a conflict with the keyboard and a retry reuses the idempotency key", async () => {
    const calls: Array<{ body: ConflictResolutionCreate; key: string | null }> = [];
    server.use(
      http.post(api("cases/case_1/conflicts/cfl_1/resolution"), async ({ request }) => {
        calls.push({ body: (await request.json()) as ConflictResolutionCreate, key: request.headers.get("idempotency-key") });
        if (calls.length === 1) return envelope(503, "BACKEND_UNAVAILABLE", "store unavailable");
        return HttpResponse.json(
          {
            id: "obs_res",
            case_id: "case_1",
            conflict_id: "cfl_1",
            fingerprint: "sha256:" + "c".repeat(64),
            trusted: "both",
            note: "the UI hides the failure",
            author: "usr_owner",
            created_at: "2026-12-01T10:00:00Z",
          },
          { status: 201 },
        );
      }),
    );
    const onResolved = vi.fn();
    const user = userEvent.setup();
    renderUi(<EvidenceConflicts analysis={{ observations: [], conflicts: [makeConflict()] }} caseId="case_1" canResolve onResolved={onResolved} />);
    const submit = screen.getByRole("button", { name: t("conflict.resolve") });
    await user.click(submit);
    expect(screen.getByText(t("conflict.trustRequired"))).toBeInTheDocument();
    expect(calls).toHaveLength(0);

    // keyboard: Tab into the radio group, arrows move between the options
    screen.getByRole("radio", { name: literal(t("trusted.visual")) }).focus();
    await user.keyboard("{ArrowDown}{ArrowDown}");
    expect(screen.getByRole("radio", { name: literal(t("trusted.both")) })).toBeChecked();
    await user.type(screen.getByLabelText(t("conflict.note")), "the UI hides the failure");
    await user.click(submit);
    expect(await screen.findByText("store unavailable")).toBeInTheDocument();
    await user.click(submit);
    expect(await screen.findByText(t("conflict.recorded"))).toBeInTheDocument();
    expect(calls).toHaveLength(2);
    expect(calls[0]!.body).toEqual({ trusted: "both", note: "the UI hides the failure", idempotency_key: calls[0]!.key });
    expect(calls[1]!.key).toBe(calls[0]!.key);
    await waitFor(() => expect(onResolved).toHaveBeenCalledTimes(1));
    expect(screen.queryByRole("button", { name: t("conflict.resolve") })).toBeNull();
  });

  it("[FT-06] a resolution note longer than 2000 characters is refused before sending", async () => {
    const user = userEvent.setup();
    renderUi(<EvidenceConflicts analysis={{ observations: [], conflicts: [makeConflict({ severity: "weak", blocking: false })] }} caseId="case_1" canResolve />);
    expect(screen.getByText(t("confidenceImpact.contested_evidence"))).toBeInTheDocument();
    const note = screen.getByLabelText(t("conflict.note"));
    await user.click(note);
    await user.paste("x".repeat(2001));
    expect(note).toHaveAccessibleDescription(literal(t("conflict.noteTooLong", { max: 2000 })));
    expect(screen.getByRole("button", { name: t("conflict.resolve") })).toBeDisabled();
  });
});
