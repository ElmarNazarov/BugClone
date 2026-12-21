// SPDX-License-Identifier: Apache-2.0
"use client";

import { useRef, useState } from "react";

import { ErrorView, isNotFound } from "@/components/error-view";
import { Badge, Button, DataTable, EmptyState, EnumBadge, Loading, Mono, Notice, Panel, ShortId, Td } from "@/components/ui";
import { useI18n } from "@/i18n/provider";
import { newIdempotencyKey } from "@/lib/api/client";
import { api } from "@/lib/api/endpoints";
import { EvidenceConflicts, analysisReportsConflict } from "@/features/cases/evidence-conflicts";
import { describeLocator } from "@/features/cases/locator";
import { type AnalysisOut } from "@/lib/api/types";
import { type Resource } from "@/lib/hooks/use-resource";

export { describeLocator } from "@/features/cases/locator";

function AnalysisTables({ analysis, canWrite, onResolved }: { analysis: AnalysisOut; canWrite: boolean; onResolved: () => void }) {
  const { t } = useI18n();
  const observations = analysis.observations ?? [];
  const hypotheses = analysis.hypotheses ?? [];
  const missing = analysis.missing_inputs ?? [];
  const codeRefs = analysis.code_refs ?? [];
  const conflicting = analysisReportsConflict(analysis);
  return (
    <div className="space-y-4">
      <EvidenceConflicts analysis={analysis} caseId={analysis.case_id} canResolve={canWrite} onResolved={onResolved} />
      {(analysis.warnings ?? []).length > 0 ? (
        <Notice tone="warn" title={t("analysis.warnings")}>
          <ul className="list-disc pl-5">
            {(analysis.warnings ?? []).map((w, i) => (
              <li key={i}>{w}</li>
            ))}
          </ul>
        </Notice>
      ) : null}

      <Panel title={t("analysis.observations")}>
        {observations.length === 0 ? (
          <EmptyState>{t("analysis.noObservations")}</EmptyState>
        ) : (
          <DataTable
            caption={t("analysis.observations")}
            captionHidden
            headers={[t("analysis.col.fact"), t("analysis.col.kind"), t("analysis.col.confidence"), t("analysis.col.locator"), t("analysis.col.extractor")]}
          >
            {observations.map((o) => (
              <tr key={o.id}>
                <Td className="max-w-md">{o.text_sanitized}</Td>
                <Td>
                  <EnumBadge kind="factKind" value={o.fact_kind} />
                </Td>
                <Td>
                  <EnumBadge kind="confidence" value={o.confidence_class ?? "UNCERTAIN"} />
                </Td>
                <Td className="text-xs">
                  {o.locator ? (
                    <>
                      <ShortId value={o.locator.artifact_id} /> · {describeLocator(o.locator, t)}
                    </>
                  ) : (
                    <span className="text-warn-fg">{t("analysis.unconfirmedNoLocator")}</span>
                  )}
                </Td>
                <Td className="text-xs text-muted">{o.extractor ?? "—"}</Td>
              </tr>
            ))}
          </DataTable>
        )}
      </Panel>

      <Panel title={t("analysis.hypotheses")}>
        <p className="mb-2 text-xs text-muted">{t("analysis.hypothesesNote")}</p>
        {conflicting ? (
          <p className="mb-2 text-xs font-medium text-warn-fg">{t("conflict.hypothesesNote")}</p>
        ) : null}
        {hypotheses.length === 0 ? (
          <EmptyState>{t("analysis.noHypotheses")}</EmptyState>
        ) : (
          <DataTable
            caption={t("analysis.hypotheses")}
            captionHidden
            headers={[t("analysis.col.statement"), t("analysis.col.state"), t("analysis.col.signal"), t("analysis.col.evidence")]}
          >
            {hypotheses.map((h) => (
              <tr key={h.id}>
                <Td className="max-w-md">{h.statement}</Td>
                <Td>
                  <EnumBadge kind="hypothesisState" value={h.state ?? "HYPOTHESIS"} />
                </Td>
                <Td className="text-xs">{h.predicted_signal || "—"}</Td>
                <Td className="text-xs">{(h.evidence_refs ?? []).join(", ") || "—"}</Td>
              </tr>
            ))}
          </DataTable>
        )}
      </Panel>

      <Panel title={t("analysis.missing")}>
        <p className="mb-2 text-xs text-muted">{t("analysis.missingNote")}</p>
        {missing.length === 0 ? (
          <EmptyState>{t("analysis.noMissing")}</EmptyState>
        ) : (
          <DataTable
            caption={t("analysis.missing")}
            captionHidden
            headers={[t("analysis.col.field"), t("analysis.col.question"), t("analysis.col.blocking")]}
          >
            {missing.map((m) => (
              <tr key={m.field}>
                <Td>
                  <Mono>{m.field}</Mono>
                </Td>
                <Td>
                  {m.question}
                  {m.reason ? <div className="text-xs text-muted">{m.reason}</div> : null}
                </Td>
                <Td>{m.blocking === false ? <Badge>{t("common.no")}</Badge> : <Badge tone="warn">{t("common.yes")}</Badge>}</Td>
              </tr>
            ))}
          </DataTable>
        )}
      </Panel>

      <Panel title={t("analysis.codeRefs")}>
        {codeRefs.length === 0 ? (
          <EmptyState>{t("analysis.noCodeRefs")}</EmptyState>
        ) : (
          <DataTable
            caption={t("analysis.codeRefs")}
            captionHidden
            headers={[t("analysis.col.location"), t("analysis.col.symbol"), t("analysis.col.verified")]}
          >
            {codeRefs.map((ref) => (
              <tr key={`${ref.path}:${ref.line}`}>
                <Td>
                  <Mono>
                    {ref.path}:{ref.line}
                  </Mono>
                  {ref.commit ? <span className="ml-1 text-xs text-muted">@{ref.commit.slice(0, 12)}</span> : null}
                  {ref.excerpt ? <pre className="mt-1 max-w-xl overflow-x-auto rounded bg-surface-2 p-2 text-xs">{ref.excerpt}</pre> : null}
                </Td>
                <Td>{ref.symbol ? <Mono>{ref.symbol}</Mono> : "—"}</Td>
                <Td>{ref.verified === false ? <Badge tone="warn">{t("common.no")}</Badge> : <Badge tone="ok">{t("common.yes")}</Badge>}</Td>
              </tr>
            ))}
          </DataTable>
        )}
      </Panel>
    </div>
  );
}

/** Analysis tab: run the analyzer (idempotent) and review observations, hypotheses, gaps and code refs. */
export function CaseAnalysis({
  caseId,
  analysis,
  canWrite,
}: {
  caseId: string;
  analysis: Resource<AnalysisOut>;
  canWrite: boolean;
}) {
  const { t } = useI18n();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const keyRef = useRef<string | null>(null);

  const analyze = async () => {
    keyRef.current ??= newIdempotencyKey();
    setBusy(true);
    setError(null);
    try {
      analysis.setData(await api.analyzeCase(caseId, keyRef.current));
      keyRef.current = null;
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  const notFound = isNotFound(analysis.error);

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3">
        {canWrite ? (
          <Button variant="primary" onClick={analyze} busy={busy} disabled={busy}>
            {busy ? t("analysis.running") : t("analysis.run")}
          </Button>
        ) : null}
        {analysis.data?.verdict_hint ? (
          <span className="flex items-center gap-2 text-sm">
            {t("analysis.status")}: <EnumBadge kind="verdict" value={analysis.data.verdict_hint} />
          </span>
        ) : null}
      </div>
      {error ? <ErrorView error={error} /> : null}
      {analysis.loading && !analysis.data ? <Loading /> : null}
      {notFound && !analysis.data ? <EmptyState>{t("analysis.empty")}</EmptyState> : null}
      {analysis.error && !notFound ? <ErrorView error={analysis.error} onRetry={analysis.reload} /> : null}
      {analysis.data ? <AnalysisTables analysis={analysis.data} canWrite={canWrite} onResolved={analysis.reload} /> : null}
    </div>
  );
}
