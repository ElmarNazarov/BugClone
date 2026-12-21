// SPDX-License-Identifier: Apache-2.0
"use client";

import { ErrorView } from "@/components/error-view";
import { Button, DataTable, EmptyState, EnumBadge, Loading, Meter, PageHeader, Panel, Td } from "@/components/ui";
import { useI18n } from "@/i18n/provider";
import { api } from "@/lib/api/endpoints";
import { type WorkerOut, type WorkerPoolOut } from "@/lib/api/types";
import { useResource } from "@/lib/hooks/use-resource";

interface WorkersData {
  workers: WorkerOut[];
  pools: WorkerPoolOut[];
  poolsError: unknown;
}

async function loadWorkers(signal: AbortSignal): Promise<WorkersData> {
  const [workers, pools] = await Promise.allSettled([api.listWorkers({ signal }), api.listWorkerPools({ signal })]);
  if (workers.status === "rejected") throw workers.reason;
  return {
    workers: workers.value,
    pools: pools.status === "fulfilled" ? pools.value : [],
    poolsError: pools.status === "rejected" ? pools.reason : null,
  };
}

function WorkersTable({ workers, caption }: { workers: WorkerOut[]; caption: string }) {
  const { t, formatNumber } = useI18n();
  return (
    <DataTable
      caption={caption}
      captionHidden
      headers={[
        t("common.id"),
        t("common.kind"),
        t("workers.col.pool"),
        t("workers.col.state"),
        t("workers.col.heartbeat"),
        t("workers.col.sandboxes"),
        t("workers.col.leases"),
        t("workers.col.capabilities"),
        t("workers.col.reason"),
      ]}
    >
      {workers.map((w) => (
        <tr key={w.id}>
          <Td className="font-mono text-xs">{w.id}</Td>
          <Td>{w.kind}</Td>
          <Td>{w.pool}</Td>
          <Td>
            <EnumBadge kind="workerState" value={w.state} />
          </Td>
          <Td className="whitespace-nowrap tabular-nums">{t("workers.heartbeatAgo", { seconds: formatNumber(w.heartbeat_age_seconds, { maximumFractionDigits: 0 }) })}</Td>
          <Td className="tabular-nums">{w.active_sandboxes ?? 0}</Td>
          <Td className="tabular-nums">{w.active_leases ?? 0}</Td>
          <Td className="max-w-xs text-xs">{(w.capabilities ?? []).join(", ") || "—"}</Td>
          <Td className="text-xs">{w.reason ?? "—"}</Td>
        </tr>
      ))}
    </DataTable>
  );
}

/** Operator view (§16): capacity and health only, never case content. */
export function WorkersView() {
  const { t, formatNumber } = useI18n();
  const data = useResource("workers", loadWorkers);
  return (
    <div className="space-y-5">
      <PageHeader title={t("workers.title")} subtitle={t("workers.subtitle")} actions={<Button variant="ghost" onClick={data.reload}>{t("common.refresh")}</Button>} />
      {data.loading && !data.data ? <Loading /> : null}
      {data.error ? <ErrorView error={data.error} onRetry={data.reload} /> : null}
      {data.data ? (
        <>
          <Panel title={t("workers.pools")}>
            {data.data.poolsError ? <ErrorView error={data.data.poolsError} /> : null}
            {data.data.pools.length === 0 && !data.data.poolsError ? <EmptyState>{t("workers.noPools")}</EmptyState> : null}
            <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
              {data.data.pools.map((pool) => {
                const busy = pool.workers.reduce((sum, w) => sum + (w.active_leases ?? 0), 0);
                const capacity = pool.capacity ?? 0;
                return (
                  <section key={pool.pool_id} aria-label={pool.pool_id} className="rounded-md border border-line p-3">
                    <h3 className="font-mono text-sm font-semibold">{pool.pool_id}</h3>
                    <p className="mt-1 text-sm text-muted">
                      {t("workers.queue")}: <span className="tabular-nums">{formatNumber(pool.queue_depth ?? 0)}</span>
                    </p>
                    <div className="mt-2">
                      <Meter
                        label={t("workers.capacity")}
                        used={busy}
                        limit={capacity}
                        valueText={t("budget.usage", { used: formatNumber(busy), limit: formatNumber(capacity) })}
                      />
                    </div>
                    <ul className="mt-2 flex flex-wrap gap-1">
                      {pool.workers.map((w) => (
                        <li key={w.id}>
                          <EnumBadge kind="workerState" value={w.state} />
                        </li>
                      ))}
                    </ul>
                  </section>
                );
              })}
            </div>
          </Panel>
          <Panel title={t("workers.workers")}>
            {data.data.workers.length === 0 ? <EmptyState>{t("workers.empty")}</EmptyState> : <WorkersTable workers={data.data.workers} caption={t("workers.workers")} />}
          </Panel>
        </>
      ) : null}
    </div>
  );
}
