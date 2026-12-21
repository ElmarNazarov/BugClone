// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState, type FormEvent } from "react";

import { ErrorView } from "@/components/error-view";
import { AppLink } from "@/components/link";
import { Button, EnumBadge, KeyValues, Mono, Notice, Panel, ShortId, TextField } from "@/components/ui";
import { approvalHref } from "@/features/approvals/approval-review";
import { useI18n } from "@/i18n/provider";
import { api } from "@/lib/api/endpoints";
import { type ApprovalOut, type CaseOut, type PredicateText } from "@/lib/api/types";

function predicateText(value: PredicateText | null | undefined): string {
  return value?.text ?? "";
}

function EditCase({ value, onSaved }: { value: CaseOut; onSaved: (c: CaseOut) => void }) {
  const { t } = useI18n();
  const [title, setTitle] = useState(value.title);
  const [description, setDescription] = useState("");
  const [expected, setExpected] = useState(predicateText(value.expected));
  const [observed, setObserved] = useState(predicateText(value.observed));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [saved, setSaved] = useState(false);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    setSaved(false);
    try {
      const updated = await api.patchCase(value.id, {
        expected_version: value.version,
        title: title.trim() !== value.title ? title.trim() : null,
        description: description.trim() ? description.trim() : null,
        expected: expected.trim() && expected.trim() !== predicateText(value.expected)
          ? { kind: value.expected?.kind ?? "predicate", text: expected.trim() }
          : null,
        observed: observed.trim() && observed.trim() !== predicateText(value.observed)
          ? { kind: value.observed?.kind ?? "text", text: observed.trim() }
          : null,
      });
      setSaved(true);
      onSaved(updated);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} className="space-y-3">
      <TextField label={t("wizard.caseTitle")} required maxLength={300} value={title} onChange={(e) => setTitle(e.target.value)} />
      <TextField
        label={t("wizard.report")}
        help={t("wizard.reportHelp")}
        multiline
        rows={3}
        maxLength={20_000}
        value={description}
        onChange={(e) => setDescription(e.target.value)}
      />
      <TextField label={t("wizard.expected")} help={t("wizard.expectedHelp")} maxLength={2000} value={expected} onChange={(e) => setExpected(e.target.value)} />
      <TextField label={t("wizard.observed")} maxLength={2000} value={observed} onChange={(e) => setObserved(e.target.value)} />
      <div className="flex items-center gap-3">
        <Button type="submit" variant="primary" busy={busy} disabled={busy || !title.trim()}>
          {t("common.save")}
        </Button>
        {saved ? (
          <Notice tone="ok" live>
            {t("case.saved")}
          </Notice>
        ) : null}
      </div>
      {error ? <ErrorView error={error} /> : null}
    </form>
  );
}

function DeleteCase({ caseId }: { caseId: string }) {
  const { t } = useI18n();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [approval, setApproval] = useState<ApprovalOut | null | undefined>(undefined);
  return (
    <div className="space-y-2">
      <p className="text-sm text-muted">{t("case.deleteHelp")}</p>
      <Button
        variant="danger"
        busy={busy}
        disabled={busy || approval !== undefined}
        onClick={async () => {
          setBusy(true);
          setError(null);
          try {
            setApproval((await api.deleteCase(caseId)) ?? null);
          } catch (err) {
            setError(err);
          } finally {
            setBusy(false);
          }
        }}
      >
        {t("case.delete")}
      </Button>
      {approval !== undefined ? (
        <Notice tone="warn" live>
          {t("case.deleteRequested")}{" "}
          {approval?.id ? <AppLink href={approvalHref(approval.id)}>{t("error.reviewApproval")}</AppLink> : null}
        </Notice>
      ) : null}
      {error ? <ErrorView error={error} /> : null}
    </div>
  );
}

export function CaseOverview({
  value,
  canWrite,
  onChange,
}: {
  value: CaseOut;
  canWrite: boolean;
  onChange: (c: CaseOut) => void;
}) {
  const { t, tEnum, formatNumber } = useI18n();
  const budgets = value.budgets;
  return (
    <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
      <div className="space-y-4 lg:col-span-2">
        <Panel title={t("case.tab.overview")}>
          <KeyValues
            items={[
              [t("case.expected"), value.expected ? <Mono key="e">{value.expected.text}</Mono> : <span className="text-muted">{t("case.notSet")}</span>],
              [t("case.observed"), value.observed ? <Mono key="o">{value.observed.text}</Mono> : <span className="text-muted">{t("case.notSet")}</span>],
              [t("case.category"), tEnum("category", value.category)],
              [t("case.source"), <ShortId key="s" value={value.source_id} />],
              [t("case.dataMode"), tEnum("dataMode", value.data_mode)],
              [t("case.profile"), tEnum("profile", value.run_profile)],
              [t("case.externalProvider"), value.external_provider_allowed ? t("overview.allowed") : t("overview.notAllowed")],
              [
                t("case.latestRun"),
                value.latest_run_id ? (
                  <AppLink key="r" href={`/runs/${encodeURIComponent(value.latest_run_id)}`}>
                    <ShortId value={value.latest_run_id} />
                  </AppLink>
                ) : (
                  "—"
                ),
              ],
              [t("case.latestVerdict"), <EnumBadge key="v" kind="verdict" value={value.latest_verdict ?? null} />],
            ]}
          />
          {value.description_sanitized ? (
            <div className="mt-4">
              <h3 className="mb-1 text-xs font-semibold uppercase tracking-wide text-muted">{t("case.description")}</h3>
              <p className="whitespace-pre-wrap text-sm">{value.description_sanitized}</p>
            </div>
          ) : null}
        </Panel>
        {canWrite ? (
          <Panel title={t("case.edit")}>
            <EditCase value={value} onSaved={onChange} />
          </Panel>
        ) : null}
      </div>
      <div className="space-y-4">
        <Panel title={t("case.budgets")}>
          <KeyValues
            items={[
              [t("budget.wall"), t("common.seconds", { value: formatNumber(budgets?.wall_seconds) })],
              [t("budget.candidates"), formatNumber(budgets?.max_candidates)],
              [t("budget.llm"), formatNumber(budgets?.max_llm_calls)],
              [t("budget.tokens"), formatNumber(budgets?.max_tokens)],
            ]}
          />
        </Panel>
        {canWrite ? (
          <Panel title={t("settings.danger")}>
            <DeleteCase caseId={value.id} />
          </Panel>
        ) : null}
      </div>
    </div>
  );
}
