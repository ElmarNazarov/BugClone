// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState, type FormEvent } from "react";

import { ErrorView } from "@/components/error-view";
import { AppLink } from "@/components/link";
import { Button, EmptyState, Loading, Notice, Panel, TextField } from "@/components/ui";
import { ApprovalReview, approvalHref } from "@/features/approvals/approval-review";
import { PlanSummary } from "@/features/cases/oracle-spec-viewer";
import { useI18n } from "@/i18n/provider";
import { api } from "@/lib/api/endpoints";
import { type AnalysisOut, type TestPlan } from "@/lib/api/types";
import { type Resource } from "@/lib/hooks/use-resource";

function isPlanLike(value: unknown): value is TestPlan {
  if (!value || typeof value !== "object" || Array.isArray(value)) return false;
  const v = value as Record<string, unknown>;
  return typeof v.plan_id === "string" && typeof v.case_id === "string" && !!v.oracle && typeof v.oracle === "object";
}

function SubmitPlan({ caseId, initial, onSubmitted }: { caseId: string; initial: TestPlan | null | undefined; onSubmitted: (a: AnalysisOut) => void }) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const [text, setText] = useState(() => JSON.stringify(initial ?? { plan_id: "", case_id: caseId, oracle: {} }, null, 2));
  const [parseError, setParseError] = useState<string | undefined>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [done, setDone] = useState(false);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    let parsed: unknown;
    try {
      parsed = JSON.parse(text);
    } catch (err) {
      setParseError(t("plan.invalidJson", { message: err instanceof Error ? err.message : String(err) }));
      return;
    }
    if (!isPlanLike(parsed)) {
      setParseError(t("plan.invalidJson", { message: "plan_id, case_id, oracle" }));
      return;
    }
    setParseError(undefined);
    setBusy(true);
    setError(null);
    setDone(false);
    try {
      onSubmitted(await api.submitPlan(caseId, { plan: parsed }));
      setDone(true);
      setOpen(false);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  if (!open) {
    return (
      <div className="space-y-2">
        <Button onClick={() => setOpen(true)}>{t("plan.edit")}</Button>
        {done ? (
          <Notice tone="ok" live>
            {t("plan.submitted")}
          </Notice>
        ) : null}
      </div>
    );
  }
  return (
    <form onSubmit={submit} className="space-y-3">
      <p className="text-sm text-muted">{t("plan.submitHelp")}</p>
      <TextField
        label={t("plan.json")}
        multiline
        rows={16}
        className="font-mono"
        spellCheck={false}
        value={text}
        error={parseError}
        onChange={(event) => setText(event.target.value)}
      />
      <div className="flex gap-2">
        <Button type="submit" variant="primary" busy={busy} disabled={busy}>
          {t("plan.submit")}
        </Button>
        <Button onClick={() => setOpen(false)} disabled={busy}>
          {t("common.cancel")}
        </Button>
      </div>
      {error ? <ErrorView error={error} /> : null}
    </form>
  );
}

/** Plan review: the proposed TestPlan/OracleSpec and its LAUNCH_PLAN approval (FR-12, TH-11). */
export function CasePlan({ caseId, analysis, canWrite }: { caseId: string; analysis: Resource<AnalysisOut>; canWrite: boolean }) {
  const { t } = useI18n();
  if (analysis.loading && !analysis.data) return <Loading />;
  const data = analysis.data;
  const plan = data?.plan;
  return (
    <div className="space-y-4">
      {!plan ? <EmptyState>{t("plan.none")}</EmptyState> : null}
      {plan ? (
        <Panel title={t("plan.title")}>
          <PlanSummary plan={plan} />
        </Panel>
      ) : null}
      {plan ? (
        <section aria-labelledby="plan-approval-heading" className="space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 id="plan-approval-heading" className="text-base font-semibold">
              {t("plan.approval")}
            </h2>
            {data?.plan_approval_id ? <AppLink href={approvalHref(data.plan_approval_id)}>{t("common.open")}</AppLink> : null}
          </div>
          {data?.plan_approval_id ? (
            <ApprovalReview key={data.plan_approval_id} approvalId={data.plan_approval_id} showPlan={false} headingLevel={3} />
          ) : (
            <EmptyState>{t("plan.approvalNone")}</EmptyState>
          )}
        </section>
      ) : null}
      {canWrite ? (
        <Panel title={t("plan.submit")}>
          <SubmitPlan key={plan?.plan_id ?? "none"} caseId={caseId} initial={plan} onSubmitted={(next) => analysis.setData(next)} />
        </Panel>
      ) : null}
    </div>
  );
}
