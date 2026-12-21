// SPDX-License-Identifier: Apache-2.0
"use client";

import { ErrorView, isNotFound } from "@/components/error-view";
import { Badge, DataTable, EmptyState, EnumBadge, JsonView, KeyValues, Loading, Notice, Panel, ShortId, Td } from "@/components/ui";
import { type MessageKey } from "@/i18n/core";
import { useI18n } from "@/i18n/provider";
import { api } from "@/lib/api/endpoints";
import { type CandidateOut, type DatasetOut } from "@/lib/api/types";
import { useResource } from "@/lib/hooks/use-resource";

export interface TableDiff {
  table: string;
  before: number | null;
  after: number | null;
}

function num(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function firstNumber(record: Record<string, unknown>, keys: string[]): number | null {
  for (const key of keys) {
    const value = num(record[key]);
    if (value !== null) return value;
  }
  return null;
}

const BEFORE_KEYS = ["rows_before", "baseline_rows", "baseline", "before"];
const AFTER_KEYS = ["rows_after", "final_rows", "final", "after", "rows"];

/**
 * DatasetOut.graph carries tables/relations metadata only (never raw values); its shape is not part
 * of the exported contract, so both list- and map-shaped table metadata are accepted.
 */
export function extractRowDiff(graph: DatasetOut["graph"]): TableDiff[] {
  const tables = graph?.tables;
  if (Array.isArray(tables)) {
    return tables.flatMap((entry): TableDiff[] => {
      if (!entry || typeof entry !== "object") return [];
      const record = entry as Record<string, unknown>;
      const name = typeof record.name === "string" ? record.name : typeof record.table === "string" ? record.table : null;
      if (!name) return [];
      return [{ table: name, before: firstNumber(record, BEFORE_KEYS), after: firstNumber(record, AFTER_KEYS) }];
    });
  }
  if (tables && typeof tables === "object") {
    return Object.entries(tables as Record<string, unknown>).map(([table, value]) => {
      if (value && typeof value === "object") {
        const record = value as Record<string, unknown>;
        return { table, before: firstNumber(record, BEFORE_KEYS), after: firstNumber(record, AFTER_KEYS) };
      }
      return { table, before: null, after: num(value) };
    });
  }
  return [];
}

export function extractRelations(graph: DatasetOut["graph"]): string[] {
  const relations = graph?.relations ?? graph?.edges;
  if (!Array.isArray(relations)) return [];
  return relations.flatMap((relation): string[] => {
    if (typeof relation === "string") return [relation];
    if (!relation || typeof relation !== "object") return [];
    const r = relation as Record<string, unknown>;
    const from = r.from ?? r.child ?? r.source;
    const to = r.to ?? r.parent ?? r.target;
    return typeof from === "string" && typeof to === "string" ? [`${from} → ${to}`] : [];
  });
}

/** The accepted candidate with the fewest rows (then bytes) is the minimal reproduction. */
export function minimalCandidate(candidates: CandidateOut[]): CandidateOut | null {
  const accepted = candidates.filter((c) => c.accepted);
  accepted.sort((a, b) => a.row_count - b.row_count || a.bytes - b.bytes);
  return accepted[0] ?? null;
}

export function RunDataset({ runId, refreshKey }: { runId: string; refreshKey: string }) {
  const { t, tEnum, formatNumber, formatBytes } = useI18n();
  const dataset = useResource(`datasets:${runId}:${refreshKey}`, (signal) => api.getDatasets(runId, { signal }));
  if (dataset.loading && !dataset.data) return <Loading />;
  if (isNotFound(dataset.error)) return <EmptyState>{t("dataset.noMinimal")}</EmptyState>;
  if (dataset.error || !dataset.data) return <ErrorView error={dataset.error} onRetry={dataset.reload} />;
  const { report, graph } = dataset.data;
  const candidates = dataset.data.candidates ?? [];
  const minimal = minimalCandidate(candidates);
  const diff = extractRowDiff(graph);
  const relations = extractRelations(graph);
  const coverage = report.coverage;
  const status = report.status ?? "not_run";

  return (
    <div className="space-y-4">
      <Notice tone="neutral">{t("dataset.rawHidden")}</Notice>
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <Panel title={t("dataset.minimal")}>
          {minimal ? (
            <KeyValues
              items={[
                [t("dataset.col.hash"), <ShortId key="h" value={minimal.candidate_hash} length={16} />],
                [t("dataset.col.rows"), formatNumber(minimal.row_count)],
                [t("dataset.col.bytes"), formatBytes(minimal.bytes)],
                [t("dataset.col.origin"), minimal.origin],
                [t("dataset.col.outcome"), <EnumBadge key="o" kind="outcome" value={minimal.oracle_outcome ?? null} />],
              ]}
            />
          ) : (
            <EmptyState>{t("dataset.noMinimal")}</EmptyState>
          )}
        </Panel>
        <Panel title={t("dataset.stats")}>
          <KeyValues
            items={[
              [
                t("dataset.statusLabel"),
                <Badge key="s" tone={status === "one_minimal" ? "ok" : status === "best_found" ? "info" : "warn"}>
                  {t(`dataset.status.${status}` as MessageKey)}
                </Badge>,
              ],
              [t("dataset.baseline"), t("dataset.rowsBytes", { rows: formatNumber(report.baseline_rows), bytes: formatBytes(report.baseline_bytes) })],
              [t("dataset.final"), t("dataset.rowsBytes", { rows: formatNumber(report.final_rows), bytes: formatBytes(report.final_bytes) })],
              [
                t("dataset.ratio"),
                report.reduction_ratio === null || report.reduction_ratio === undefined
                  ? "—"
                  : formatNumber(report.reduction_ratio, { style: "percent", maximumFractionDigits: 1 }),
              ],
              [t("dataset.iterations"), formatNumber(report.iterations ?? 0)],
              [t("dataset.cacheHits"), formatNumber(report.cache_hits ?? 0)],
              [
                t("dataset.coverage"),
                coverage
                  ? t("dataset.coverageValue", { tested: formatNumber(coverage.tested_removals ?? 0), total: formatNumber(coverage.total_removals ?? 0) })
                  : "—",
              ],
              [t("dataset.oneMinimal"), coverage?.one_minimal ? t("common.yes") : t("common.no")],
              [t("dataset.mode"), tEnum("dataMode", report.data_mode ?? "synthetic_only")],
              [t("dataset.synthetic"), report.synthetic === false ? t("common.no") : t("common.yes")],
              [t("dataset.seed"), report.seed ?? "—"],
              [t("dataset.generator"), report.generator_version ?? "—"],
            ]}
          />
        </Panel>
      </div>

      <Panel title={t("dataset.rowDiff")}>
        {diff.length === 0 ? (
          <EmptyState>{t("dataset.noRowDiff")}</EmptyState>
        ) : (
          <DataTable caption={t("dataset.rowDiff")} captionHidden headers={[t("dataset.table"), t("dataset.before"), t("dataset.after"), t("dataset.delta")]}>
            {diff.map((row) => (
              <tr key={row.table}>
                <Td className="font-mono text-xs">{row.table}</Td>
                <Td className="tabular-nums">{formatNumber(row.before)}</Td>
                <Td className="tabular-nums">{formatNumber(row.after)}</Td>
                <Td className="tabular-nums">
                  {row.before !== null && row.after !== null ? formatNumber(row.after - row.before, { signDisplay: "exceptZero" }) : "—"}
                </Td>
              </tr>
            ))}
          </DataTable>
        )}
        {relations.length > 0 ? (
          <div className="mt-3">
            <h3 className="mb-1 text-xs font-semibold uppercase tracking-wide text-muted">{t("dataset.relations")}</h3>
            <ul className="flex flex-wrap gap-1.5 text-xs">
              {relations.map((r) => (
                <li key={r}>
                  <Badge>{r}</Badge>
                </li>
              ))}
            </ul>
          </div>
        ) : null}
        {graph && Object.keys(graph).length > 0 ? (
          <div className="mt-3">
            <JsonView value={graph} />
          </div>
        ) : null}
      </Panel>

      {(report.unsupported_constraints ?? []).length > 0 || (report.limitations ?? []).length > 0 ? (
        <Panel title={t("dataset.limitations")}>
          <ul className="list-disc space-y-1 pl-5 text-sm">
            {(report.unsupported_constraints ?? []).map((c) => (
              <li key={`u-${c}`}>
                {t("dataset.unsupported")}: {c}
              </li>
            ))}
            {(report.limitations ?? []).map((l) => (
              <li key={`l-${l}`}>{l}</li>
            ))}
          </ul>
        </Panel>
      ) : null}

      <Panel title={t("dataset.candidates")}>
        {candidates.length === 0 ? (
          <EmptyState>{t("dataset.noMinimal")}</EmptyState>
        ) : (
          <DataTable
            caption={t("dataset.candidates")}
            captionHidden
            headers={[
              t("dataset.col.hash"),
              t("dataset.col.parent"),
              t("dataset.col.origin"),
              t("dataset.col.rows"),
              t("dataset.col.bytes"),
              t("dataset.col.constraints"),
              t("dataset.col.outcome"),
              t("dataset.col.accepted"),
            ]}
          >
            {candidates.map((c) => (
              <tr key={c.id}>
                <Td>
                  <ShortId value={c.candidate_hash} length={12} />
                </Td>
                <Td>
                  <ShortId value={c.parent_hash} length={12} />
                </Td>
                <Td className="text-xs">{c.origin}</Td>
                <Td className="tabular-nums">{formatNumber(c.row_count)}</Td>
                <Td className="tabular-nums">{formatBytes(c.bytes)}</Td>
                <Td className="text-xs">{c.constraint_state}</Td>
                <Td>
                  <EnumBadge kind="outcome" value={c.oracle_outcome ?? null} />
                </Td>
                <Td>{c.accepted ? <Badge tone="ok">{t("common.yes")}</Badge> : <Badge>{t("common.no")}</Badge>}</Td>
              </tr>
            ))}
          </DataTable>
        )}
      </Panel>
    </div>
  );
}
