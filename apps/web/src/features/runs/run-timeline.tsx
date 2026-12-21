// SPDX-License-Identifier: Apache-2.0
"use client";

import { Badge, EmptyState, EnumBadge, JsonView, Meter, Panel, ProgressBar, cx } from "@/components/ui";
import { AppLink } from "@/components/link";
import { approvalHref } from "@/features/approvals/approval-review";
import { type MessageKey } from "@/i18n/core";
import { useI18n } from "@/i18n/provider";
import { type StreamState } from "@/lib/api/events";
import { RUN_TERMINAL_STATUSES, type RunEventOut, type RunKind, type RunOut, type Stage } from "@/lib/api/types";

const PIPELINES: Record<RunKind, Stage[]> = {
  reproduce: ["ingest", "sanitize", "plan", "approve", "provision", "baseline", "reduce", "synthesize", "verify", "package", "cleanup"],
  replay: ["provision", "replay", "verify", "cleanup"],
  verify_fix: ["provision", "fix_compare", "verify", "cleanup"],
  experiment: ["provision", "baseline", "verify", "cleanup"],
  discovery_verify: ["provision", "explore", "triage", "verify", "cleanup"],
};

export type StageState = "done" | "active" | "pending" | "failed";

const FAILED_STATUSES = new Set(["FAILED", "BUDGET_EXHAUSTED", "POLICY_DENIED", "CANCELLED"]);

/** Derives the per-stage state from the run's progress and the stages seen in its event stream. */
export function stageStates(run: RunOut, events: RunEventOut[]): Array<{ stage: Stage; state: StageState }> {
  const seen: Stage[] = [];
  for (const event of events) {
    if (event.stage && !seen.includes(event.stage)) seen.push(event.stage);
  }
  const base = PIPELINES[run.kind] ?? PIPELINES.reproduce;
  const stages = [...base, ...seen.filter((s) => !base.includes(s))];
  const terminal = RUN_TERMINAL_STATUSES.has(run.status);
  const current = run.progress?.stage ?? seen[seen.length - 1] ?? null;
  const currentIndex = current ? stages.indexOf(current) : -1;
  return stages.map((stage, index) => {
    let state: StageState = "pending";
    if (stage === current) {
      if (!terminal) state = "active";
      else state = FAILED_STATUSES.has(run.status) ? "failed" : "done";
    } else if (index < currentIndex || seen.includes(stage) || (terminal && run.status === "COMPLETED" && currentIndex === -1)) {
      state = "done";
    }
    return { stage, state };
  });
}

const STAGE_STYLE: Record<StageState, string> = {
  done: "border-ok-line bg-ok-bg text-ok-fg",
  active: "border-accent bg-accent-bg text-accent-text",
  pending: "border-line text-muted",
  failed: "border-danger-line bg-danger-bg text-danger-fg",
};

export function StageTimeline({ run, events }: { run: RunOut; events: RunEventOut[] }) {
  const { t, tEnum } = useI18n();
  return (
    <ol className="flex flex-wrap gap-1.5" aria-label={t("run.stages")}>
      {stageStates(run, events).map(({ stage, state }) => (
        <li
          key={stage}
          aria-current={state === "active" ? "step" : undefined}
          className={cx("rounded-md border px-2 py-1 text-xs", STAGE_STYLE[state])}
        >
          <span className="font-medium">{tEnum("stage", stage)}</span>
          <span className="sr-only"> — {t(`run.stageState.${state}` as MessageKey)}</span>
          {state === "active" ? <span aria-hidden="true"> …</span> : null}
          {state === "failed" ? <span aria-hidden="true"> ✕</span> : null}
          {state === "done" ? <span aria-hidden="true"> ✓</span> : null}
        </li>
      ))}
    </ol>
  );
}

export function RunProgressBar({ run }: { run: RunOut }) {
  const { t, tEnum } = useI18n();
  const progress = run.progress;
  if (!progress?.stage || RUN_TERMINAL_STATUSES.has(run.status)) {
    return <p className="text-sm text-muted">{t("run.progressIdle")}</p>;
  }
  const done = progress.done ?? 0;
  const total = progress.total ?? null;
  const label =
    total !== null
      ? t("run.progressValue", { stage: tEnum("stage", progress.stage), done, total })
      : t("run.progressOpen", { stage: tEnum("stage", progress.stage), done });
  return (
    <div className="space-y-1">
      <div className="flex justify-between text-sm">
        <span>{label}</span>
        {progress.message ? <span className="truncate text-muted">{progress.message}</span> : null}
      </div>
      <ProgressBar value={done} max={total} label={label} />
    </div>
  );
}

export function RunBudgets({ run }: { run: RunOut }) {
  const { t, formatNumber } = useI18n();
  const b = run.budget ?? {};
  const rows: Array<[string, number | undefined, number | undefined]> = [
    [t("budget.wall"), b.wall_seconds_used, b.wall_seconds_limit],
    [t("budget.candidates"), b.candidate_runs, b.candidate_limit],
    [t("budget.llm"), b.llm_calls, b.llm_call_limit],
    [t("budget.tokens"), b.tokens, b.token_limit],
  ];
  return (
    <div className="space-y-3">
      {rows.map(([label, used, limit]) => (
        <Meter
          key={label}
          label={label}
          used={used ?? 0}
          limit={limit ?? 0}
          valueText={t("budget.usage", { used: formatNumber(used ?? 0), limit: limit ? formatNumber(limit) : "—" })}
        />
      ))}
    </div>
  );
}

function eventMessage(event: RunEventOut): string | null {
  const message = event.payload?.message;
  return typeof message === "string" ? message : null;
}

function eventApprovalId(event: RunEventOut): string | null {
  const id = event.payload?.approval_id;
  return typeof id === "string" ? id : null;
}

const STREAM_TONE: Record<StreamState, "ok" | "info" | "warn" | "neutral"> = {
  live: "ok",
  connecting: "info",
  polling: "warn",
  closed: "neutral",
};

export function EventFeed({ events, stream }: { events: RunEventOut[]; stream: StreamState }) {
  const { t, tEnum, formatDateTime } = useI18n();
  const ordered = [...events].reverse();
  return (
    <Panel title={t("run.events")} actions={<Badge tone={STREAM_TONE[stream]}>{t(`run.stream.${stream}` as MessageKey)}</Badge>}>
      {ordered.length === 0 ? (
        <EmptyState>{t("run.noEvents")}</EmptyState>
      ) : (
        <ol className="max-h-[32rem] divide-y divide-line overflow-y-auto text-sm" aria-label={t("run.events")}>
          {ordered.map((event) => {
            const message = eventMessage(event);
            const approvalId = eventApprovalId(event);
            return (
              <li key={event.seq} className="flex flex-wrap items-start gap-x-3 gap-y-1 py-2">
                <span className="w-10 shrink-0 font-mono text-xs text-muted">#{event.seq}</span>
                <span className="shrink-0 text-xs text-muted">{formatDateTime(event.occurred_at)}</span>
                <span className="font-medium">{tEnum("eventType", event.event_type)}</span>
                {event.stage ? <Badge>{tEnum("stage", event.stage)}</Badge> : null}
                {event.state ? <EnumBadge kind="runStatus" value={event.state} /> : null}
                {message ? <span className="basis-full pl-[3.25rem] text-muted">{message}</span> : null}
                {approvalId ? (
                  <AppLink className="basis-full pl-[3.25rem]" href={approvalHref(approvalId)}>
                    {t("error.reviewApproval")}
                  </AppLink>
                ) : null}
                {event.payload && Object.keys(event.payload).length > 0 ? (
                  <div className="basis-full pl-[3.25rem]">
                    <JsonView value={event.payload} label={t("common.details")} />
                  </div>
                ) : null}
              </li>
            );
          })}
        </ol>
      )}
    </Panel>
  );
}
