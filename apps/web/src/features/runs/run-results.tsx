// SPDX-License-Identifier: Apache-2.0
"use client";

import { ErrorView, isNotFound } from "@/components/error-view";
import { Badge, DataTable, EmptyState, EnumBadge, KeyValues, LoadMore, Loading, Mono, Notice, Panel, ShortId, Td } from "@/components/ui";
import { type MessageKey } from "@/i18n/core";
import { useI18n } from "@/i18n/provider";
import { api } from "@/lib/api/endpoints";
import { type FailureSignature, type FixVerdict, type OracleResult, type ReportOut, type RunKind, type RunOut, type Verdict } from "@/lib/api/types";
import { usePaged, type Resource } from "@/lib/hooks/use-resource";

function formatValue(value: unknown): string {
  if (value === undefined) return "—";
  return typeof value === "string" ? value : JSON.stringify(value);
}

export function SignatureView({ signature }: { signature: FailureSignature | null | undefined }) {
  const { t } = useI18n();
  if (!signature) return <span className="text-muted">—</span>;
  return (
    <KeyValues
      items={[
        [t("signature.kind"), <Mono key="k">{signature.kind}</Mono>],
        signature.predicate ? [t("oracle.predicate"), <Mono key="p">{signature.predicate}</Mono>] : null,
        signature.operation_id ? [t("oracle.operation"), <Mono key="o">{signature.operation_id}</Mono>] : null,
        signature.http_status ? [t("oracle.httpStatus"), signature.http_status] : null,
        signature.error_code ? [t("oracle.errorCode"), <Mono key="e">{signature.error_code}</Mono>] : null,
        [t("signature.failedChecks"), (signature.failed_check_ids ?? []).join(", ") || "—"],
        [t("signature.markers"), (signature.stable_markers ?? []).join(", ") || "—"],
      ]}
    />
  );
}

function OkBadge({ ok }: { ok: boolean | undefined }) {
  const { t } = useI18n();
  return ok === false ? <Badge tone="danger">{t("results.notOk")}</Badge> : <Badge tone="ok">{t("results.ok")}</Badge>;
}

function ResultCard({ result }: { result: OracleResult }) {
  const { t, formatNumber } = useI18n();
  const assertions = result.assertions ?? [];
  const passed = assertions.filter((a) => a.passed).length;
  return (
    <article className="rounded-lg border border-line bg-surface p-4" aria-label={t("results.runIndex", { index: result.run_index ?? 0 })}>
      <header className="mb-3 flex flex-wrap items-center gap-2">
        <h3 className="font-semibold">{t("results.runIndex", { index: result.run_index ?? 0 })}</h3>
        <EnumBadge kind="outcome" value={result.outcome} />
        {result.is_negative_control ? <Badge tone="info">{t("results.negativeControl")}</Badge> : null}
        {result.candidate_hash ? <ShortId value={result.candidate_hash} length={12} /> : null}
      </header>
      <KeyValues
        items={[
          [t("results.preconditions"), <OkBadge key="p" ok={result.preconditions_pass} />],
          [t("results.infra"), <OkBadge key="i" ok={result.infrastructure_ok} />],
          [t("results.duration"), t("common.ms", { value: formatNumber(result.duration_ms ?? 0) })],
          [
            t("results.assertions"),
            `${passed} ${t("results.passed")} · ${assertions.length - passed} ${t("results.failed")}`,
          ],
        ]}
      />
      {assertions.length > 0 ? (
        <div className="mt-3">
          <DataTable
            caption={t("results.assertions")}
            captionHidden
            headers={[t("results.col.id"), t("results.col.phase"), t("results.col.result"), t("results.col.expected"), t("results.col.actual"), t("results.col.message")]}
          >
            {assertions.map((a) => (
              <tr key={`${a.phase}-${a.id}`}>
                <Td>
                  <Mono>{a.id}</Mono>
                </Td>
                <Td className="text-xs">{a.phase}</Td>
                <Td>{a.passed ? <Badge tone="ok">{t("results.passed")}</Badge> : <Badge tone="danger">{t("results.failed")}</Badge>}</Td>
                <Td className="max-w-xs break-all font-mono text-xs">{formatValue(a.expected)}</Td>
                <Td className="max-w-xs break-all font-mono text-xs">{formatValue(a.actual)}</Td>
                <Td className="text-xs">{a.message || "—"}</Td>
              </tr>
            ))}
          </DataTable>
        </div>
      ) : null}
      <div className="mt-3 grid gap-4 md:grid-cols-2">
        <div>
          <h4 className="mb-1 text-xs font-semibold uppercase tracking-wide text-muted">{t("results.signature")}</h4>
          <SignatureView signature={result.observed_signature} />
        </div>
        <div>
          <h4 className="mb-1 text-xs font-semibold uppercase tracking-wide text-muted">{t("results.reference")}</h4>
          <p className="text-sm">
            <ShortId value={result.reference_signature_id} length={16} />
          </p>
          {(result.notes ?? []).length > 0 ? (
            <>
              <h4 className="mb-1 mt-3 text-xs font-semibold uppercase tracking-wide text-muted">{t("results.notes")}</h4>
              <ul className="list-disc pl-5 text-sm">
                {(result.notes ?? []).map((n, i) => (
                  <li key={i}>{n}</li>
                ))}
              </ul>
            </>
          ) : null}
        </div>
      </div>
    </article>
  );
}

export function OracleResults({ runId, refreshKey }: { runId: string; refreshKey: string }) {
  const { t } = useI18n();
  const results = usePaged(`oracle-results:${runId}:${refreshKey}`, (cursor, signal) => api.listOracleResults(runId, { cursor, signal }));
  if (results.loading && results.items.length === 0) return <Loading />;
  if (results.error && !isNotFound(results.error)) return <ErrorView error={results.error} onRetry={results.reload} />;
  if (results.items.length === 0) return <EmptyState>{t("results.empty")}</EmptyState>;
  return (
    <div className="space-y-3">
      {results.items.map((r, i) => (
        <ResultCard key={`${r.run_index ?? i}-${r.candidate_hash ?? ""}-${i}`} result={r} />
      ))}
      <LoadMore hasMore={results.hasMore} loading={results.loading} onClick={results.loadMore} />
    </div>
  );
}

const NC_TONE = { PASS: "ok", FAIL: "danger", NOT_RUN: "neutral" } as const;

/** A VERIFY_FIX run is judged by its fix verdict; its reproduction verdict stays NOT_EVALUATED (FR-26, Master §7.7). */
export function isFixRun(kind: RunKind | null | undefined): boolean {
  return kind === "verify_fix";
}

export const FIX_TONE = { VERIFIED_ON_PATCH: "ok", REGRESSION_FOUND: "danger", INCONCLUSIVE: "warn", NOT_TESTED: "neutral" } as const;

/** The outcome a run is judged by: the fix verdict of a fix run, the reproduction verdict of any other run. */
export function RunOutcomeBadge({ run }: { run: Pick<RunOut, "kind" | "verdict" | "fix_verdict"> }) {
  if (isFixRun(run.kind)) return <EnumBadge kind="fixVerdict" value={run.fix_verdict ?? "NOT_TESTED"} />;
  return <EnumBadge kind="verdict" value={run.verdict ?? null} />;
}

/** Verification of a fix run: the original failing bundle replayed on the patch (FR-26, T-18, FT-12). */
function FixVerificationPanel({ report }: { report: ReportOut }) {
  const { t } = useI18n();
  const v = report.verification;
  const fix: FixVerdict = report.fix_verdict ?? "NOT_TESTED";
  const matched = v.matched_replays ?? 0;
  const total = v.total_replays ?? 0;
  const nc = v.negative_control ?? "NOT_RUN";
  return (
    <div className="space-y-4">
      <Panel title={t("verify.fixTitle")}>
        <div className="flex flex-wrap items-center gap-3">
          <EnumBadge kind="fixVerdict" value={fix} />
          <span className="text-lg font-semibold tabular-nums">{t("verify.fixReplays", { matched, total })}</span>
          <Badge tone={NC_TONE[nc]}>
            {t("verify.patchControl")}: {t(`verify.nc.${nc}` as MessageKey)}
          </Badge>
        </div>
        <p className="mt-2 text-sm text-muted">{t("verify.fixRequired")}</p>
        <div className="mt-3">
          <KeyValues
            items={[
              [
                t("verify.fixOutcomes"),
                <span key="o" className="flex flex-wrap gap-1">
                  {(v.outcomes ?? []).length === 0 ? "—" : (v.outcomes ?? []).map((o, i) => <EnumBadge key={i} kind="outcome" value={o} />)}
                </span>,
              ],
            ]}
          />
        </div>
        {(v.reasons ?? []).length > 0 ? (
          <div className="mt-3">
            <h3 className="mb-1 text-xs font-semibold uppercase tracking-wide text-muted">{t("verify.fixReasons")}</h3>
            <ul className="list-disc pl-5 text-sm">
              {(v.reasons ?? []).map((r, i) => (
                <li key={i}>{r}</li>
              ))}
            </ul>
          </div>
        ) : null}
      </Panel>
      <Notice tone={FIX_TONE[fix]} title={t("verify.fixExplanation")}>
        {t(`fixExplain.${fix}` as MessageKey)}
      </Notice>
    </div>
  );
}

/** Verification gate panel: N/N fresh matches + negative control + verdict explanation (FR-17, FR-18). */
export function VerificationPanel({ report }: { report: Resource<ReportOut> }) {
  const { t, formatNumber } = useI18n();
  if (report.loading && !report.data) return <Loading />;
  if (isNotFound(report.error) || (!report.data && !report.error)) return <EmptyState>{t("verify.noReport")}</EmptyState>;
  if (report.error || !report.data) return <ErrorView error={report.error} onRetry={report.reload} />;
  if (isFixRun(report.data.kind)) return <FixVerificationPanel report={report.data} />;
  const v = report.data.verification;
  const verdict: Verdict = report.data.verdict ?? v.verdict ?? "NOT_EVALUATED";
  const matched = v.matched_replays ?? 0;
  const total = v.total_replays ?? 0;
  const nc = v.negative_control ?? "NOT_RUN";
  return (
    <div className="space-y-4">
      <Panel title={t("verify.title")}>
        <div className="flex flex-wrap items-center gap-3">
          <EnumBadge kind="verdict" value={verdict} />
          <span className="text-lg font-semibold tabular-nums">{t("verify.replays", { matched, total })}</span>
          <Badge tone={NC_TONE[nc]}>
            {t("verify.negativeControl")}: {t(`verify.nc.${nc}` as MessageKey)}
          </Badge>
        </div>
        <p className="mt-2 text-sm text-muted">{t("verify.required")}</p>
        <div className="mt-3">
          <KeyValues
            items={[
              [
                t("verify.matchRate"),
                v.match_rate === null || v.match_rate === undefined ? "—" : formatNumber(v.match_rate, { style: "percent", maximumFractionDigits: 0 }),
              ],
              [
                t("verify.outcomes"),
                <span key="o" className="flex flex-wrap gap-1">
                  {(v.outcomes ?? []).length === 0 ? "—" : (v.outcomes ?? []).map((o, i) => <EnumBadge key={i} kind="outcome" value={o} />)}
                </span>,
              ],
            ]}
          />
        </div>
        {(v.reasons ?? []).length > 0 ? (
          <div className="mt-3">
            <h3 className="mb-1 text-xs font-semibold uppercase tracking-wide text-muted">{t("verify.reasons")}</h3>
            <ul className="list-disc pl-5 text-sm">
              {(v.reasons ?? []).map((r, i) => (
                <li key={i}>{r}</li>
              ))}
            </ul>
          </div>
        ) : null}
      </Panel>
      <Notice tone={verdict === "VERIFIED_REPRODUCTION" ? "ok" : "neutral"} title={t("verify.explanation")}>
        {t(`verdictExplain.${verdict}` as MessageKey)}
      </Notice>
    </div>
  );
}

export function RunReport({ report }: { report: Resource<ReportOut> }) {
  const { t, tEnum } = useI18n();
  if (report.loading && !report.data) return <Loading />;
  if (isNotFound(report.error) || (!report.data && !report.error)) return <EmptyState>{t("verify.noReport")}</EmptyState>;
  if (report.error || !report.data) return <ErrorView error={report.error} onRetry={report.reload} />;
  const r = report.data;
  const fixRun = isFixRun(r.kind);
  return (
    <div className="space-y-4">
      <Panel title={t("report.summary")}>
        <p className="whitespace-pre-wrap text-sm">{r.summary}</p>
        <div className="mt-3">
          <KeyValues
            items={[
              // A fix run is judged by its fix verdict alone; its reproduction verdict is always NOT_EVALUATED.
              fixRun ? [t("run.fixVerdict"), <EnumBadge key="f" kind="fixVerdict" value={r.fix_verdict} />] : null,
              fixRun ? null : [t("run.verdict"), <EnumBadge key="v" kind="verdict" value={r.verdict ?? null} />],
              [t("run.status"), <EnumBadge key="s" kind="runStatus" value={r.status} />],
              [t("run.rootCause"), <EnumBadge key="rc" kind="rootCause" value={r.root_cause} />],
              fixRun ? null : [t("run.fixVerdict"), <EnumBadge key="f" kind="fixVerdict" value={r.fix_verdict} />],
              [t("run.exportGate"), <EnumBadge key="g" kind="exportGate" value={r.export_gate} />],
              [t("run.kind"), tEnum("runKind", r.kind)],
              [t("report.plan"), <ShortId key="p" value={r.plan_id} length={16} />],
              [t("report.referenceSignature"), <ShortId key="r" value={r.reference_signature_id} length={16} />],
            ]}
          />
        </div>
      </Panel>
      <Panel title={t("report.limitations")}>
        {(r.limitations ?? []).length === 0 ? (
          <p className="text-sm text-muted">{t("report.none")}</p>
        ) : (
          <ul className="list-disc pl-5 text-sm">
            {(r.limitations ?? []).map((l, i) => (
              <li key={i}>{l}</li>
            ))}
          </ul>
        )}
      </Panel>
      <Panel title={t("report.evidence")}>
        {(r.evidence_refs ?? []).length === 0 ? (
          <p className="text-sm text-muted">{t("report.none")}</p>
        ) : (
          <ul className="flex flex-wrap gap-1.5 text-xs">
            {(r.evidence_refs ?? []).map((e) => (
              <li key={e}>
                <Badge>{e}</Badge>
              </li>
            ))}
          </ul>
        )}
      </Panel>
      <Panel title={t("report.privacy")}>
        {r.privacy_report && Object.keys(r.privacy_report).length > 0 ? (
          <pre className="max-h-80 overflow-auto rounded-md bg-surface-2 p-3 font-mono text-xs">{JSON.stringify(r.privacy_report, null, 2)}</pre>
        ) : (
          <p className="text-sm text-muted">{t("report.none")}</p>
        )}
      </Panel>
    </div>
  );
}
