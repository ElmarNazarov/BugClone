// SPDX-License-Identifier: Apache-2.0
"use client";

import { useRouter } from "next/navigation";
import { useRef, useState, type FormEvent } from "react";

import { ErrorView } from "@/components/error-view";
import { AppLink } from "@/components/link";
import { Button, DataTable, EmptyState, EnumBadge, LoadMore, Loading, Panel, SelectField, ShortId, Td, TextField } from "@/components/ui";
import { useI18n } from "@/i18n/provider";
import { newIdempotencyKey } from "@/lib/api/client";
import { api } from "@/lib/api/endpoints";
import { type CaseOut, type DataMode, type RunKind, type RunOut } from "@/lib/api/types";
import { RunOutcomeBadge } from "@/features/runs/run-results";
import { usePaged } from "@/lib/hooks/use-resource";

export function runHref(runId: string): string {
  return `/runs/${encodeURIComponent(runId)}`;
}

const START_KINDS: RunKind[] = ["reproduce", "experiment"];
const DATA_MODES: DataMode[] = ["synthetic_only", "approved_reference_reduction"];

function StartRun({ value, planId }: { value: CaseOut; planId: string | null }) {
  const { t, tEnum } = useI18n();
  const router = useRouter();
  const [kind, setKind] = useState<RunKind>("reproduce");
  const [dataMode, setDataMode] = useState<DataMode>(value.data_mode ?? "synthetic_only");
  const [reason, setReason] = useState("");
  const [referenceId, setReferenceId] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const keyRef = useRef<string | null>(null);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    keyRef.current ??= newIdempotencyKey();
    setBusy(true);
    setError(null);
    try {
      const run = await api.startRun(value.id, {
        idempotency_key: keyRef.current,
        kind,
        data_mode: dataMode,
        plan_id: planId,
        reason: reason.trim() || null,
        reference_dataset_artifact_id:
          dataMode === "approved_reference_reduction" && referenceId.trim() ? referenceId.trim() : null,
      });
      keyRef.current = null;
      router.push(runHref(run.id));
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} className="space-y-3">
      <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
        <SelectField
          label={t("runs.kind")}
          value={kind}
          onChange={(e) => setKind(e.target.value as RunKind)}
          options={START_KINDS.map((k) => ({ value: k, label: tEnum("runKind", k) }))}
        />
        <SelectField
          label={t("runs.dataMode")}
          value={dataMode}
          onChange={(e) => setDataMode(e.target.value as DataMode)}
          options={DATA_MODES.map((m) => ({ value: m, label: tEnum("dataMode", m) }))}
        />
        <TextField label={t("runs.reason")} maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} />
      </div>
      {dataMode === "approved_reference_reduction" ? (
        <TextField
          label={t("runs.referenceDataset")}
          help={t("runs.referenceHelp")}
          value={referenceId}
          onChange={(e) => setReferenceId(e.target.value)}
        />
      ) : null}
      <Button type="submit" variant="primary" busy={busy} disabled={busy}>
        {busy ? t("runs.starting") : t("runs.start")}
      </Button>
      {error ? <ErrorView error={error} /> : null}
    </form>
  );
}

/** Runs table shared by the case runs tab and the project runs page. */
export function RunsTable({ runs, caption, captionHidden, showCase = false }: { runs: RunOut[]; caption: string; captionHidden?: boolean; showCase?: boolean }) {
  const { t, tEnum, formatDateTime } = useI18n();
  return (
    <DataTable
      caption={caption}
      captionHidden={captionHidden}
      headers={[
        t("common.id"),
        ...(showCase ? [t("runs.col.case")] : []),
        t("run.kind"),
        t("run.status"),
        t("run.verdict"),
        t("runs.col.stage"),
        t("run.attempt"),
        t("common.created"),
      ]}
    >
      {runs.map((run) => (
        <tr key={run.id}>
          <Td>
            <AppLink href={runHref(run.id)}>
              <span className="sr-only">{t("runs.open")}</span>{" "}
              <ShortId value={run.id} />
            </AppLink>
          </Td>
          {showCase ? (
            <Td>
              <AppLink href={`/cases/${encodeURIComponent(run.case_id)}`}>
                <span className="sr-only">{t("runs.openCase")}</span>{" "}
                <ShortId value={run.case_id} />
              </AppLink>
            </Td>
          ) : null}
          <Td>{tEnum("runKind", run.kind)}</Td>
          <Td>
            <EnumBadge kind="runStatus" value={run.status} />
          </Td>
          <Td>
            <RunOutcomeBadge run={run} />
          </Td>
          <Td>{tEnum("stage", run.progress?.stage ?? null)}</Td>
          <Td className="tabular-nums">{run.attempt_no ?? 1}</Td>
          <Td className="whitespace-nowrap text-muted">{formatDateTime(run.created_at)}</Td>
        </tr>
      ))}
    </DataTable>
  );
}

export function CaseRuns({ value, planId, canRun }: { value: CaseOut; planId: string | null; canRun: boolean }) {
  const { t } = useI18n();
  const runs = usePaged(`case-runs:${value.id}`, (cursor, signal) => api.listCaseRuns(value.id, { cursor, signal }));
  return (
    <div className="space-y-4">
      {canRun ? (
        <Panel title={t("runs.start")}>
          <StartRun value={value} planId={planId} />
        </Panel>
      ) : null}
      <Panel title={t("runs.title")} actions={<Button variant="ghost" onClick={runs.reload}>{t("common.refresh")}</Button>}>
        {runs.error ? <ErrorView error={runs.error} onRetry={runs.reload} /> : null}
        {runs.loading && runs.items.length === 0 ? <Loading /> : null}
        {!runs.loading && !runs.error && runs.items.length === 0 ? <EmptyState>{t("runs.empty")}</EmptyState> : null}
        {runs.items.length > 0 ? <RunsTable runs={runs.items} caption={t("runs.title")} captionHidden /> : null}
        <LoadMore hasMore={runs.hasMore} loading={runs.loading} onClick={runs.loadMore} />
      </Panel>
    </div>
  );
}
