// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";

import { Breadcrumbs } from "@/components/breadcrumbs";
import { ErrorView } from "@/components/error-view";
import { AppLink } from "@/components/link";
import { Button, EnumBadge, KeyValues, Loading, Notice, Panel, ShortId, Tabs, TextField } from "@/components/ui";
import { approvalHref } from "@/features/approvals/approval-review";
import { CapsuleExport } from "@/features/capsules/capsule-view";
import { RunDataset } from "@/features/runs/run-dataset";
import { FIX_TONE, isFixRun, OracleResults, RunReport, VerificationPanel } from "@/features/runs/run-results";
import { EventFeed, RunBudgets, RunProgressBar, StageTimeline } from "@/features/runs/run-timeline";
import { useI18n } from "@/i18n/provider";
import { newIdempotencyKey } from "@/lib/api/client";
import { api } from "@/lib/api/endpoints";
import { subscribeRunEvents, type EventSourceFactory, type StreamState } from "@/lib/api/events";
import { RUN_TERMINAL_STATUSES, type RunEventOut, type RunOut } from "@/lib/api/types";
import { useResource } from "@/lib/hooks/use-resource";
import { can } from "@/lib/permissions";

const MAX_EVENTS = 500;
const DEFAULT_POLL_SECONDS = 5;
const REFRESH_EVENTS = new Set(["status_changed", "approval_required", "input_required", "run_terminal", "oracle_completed", "artifact_ready"]);

/** Live run state: SSE events (with polling fallback) plus run re-fetches paced by next_poll_seconds. */
export function useLiveRun(runId: string, eventSourceFactory?: EventSourceFactory | null) {
  const run = useResource(`run:${runId}`, (signal) => api.getRun(runId, { signal }));
  const [events, setEvents] = useState<RunEventOut[]>([]);
  const [stream, setStream] = useState<StreamState>("connecting");
  const reloadRef = useRef(run.reload);
  useEffect(() => {
    reloadRef.current = run.reload;
  });

  const status = run.data?.status;
  const terminal = status ? RUN_TERMINAL_STATUSES.has(status) : false;
  const loaded = run.data !== undefined;

  useEffect(() => {
    if (!loaded) return;
    const unsubscribe = subscribeRunEvents({
      runId,
      eventSourceFactory,
      onStateChange: setStream,
      onEvent: (event) => {
        setEvents((prev) => [...prev, event].slice(-MAX_EVENTS));
        if (REFRESH_EVENTS.has(event.event_type)) reloadRef.current();
      },
    });
    return unsubscribe;
  }, [runId, loaded, eventSourceFactory]);

  const nextPoll = run.data?.next_poll_seconds ?? DEFAULT_POLL_SECONDS;
  useEffect(() => {
    if (!loaded || terminal) return;
    const timer = setTimeout(() => reloadRef.current(), Math.max(1, nextPoll) * 1000);
    return () => clearTimeout(timer);
  }, [loaded, terminal, nextPoll, run.data]);

  return { run, events, stream };
}

function CancelRun({ run, onChange }: { run: RunOut; onChange: (r: RunOut) => void }) {
  const { t } = useI18n();
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [done, setDone] = useState(false);
  const keyRef = useRef<string | null>(null);
  const backRef = useRef<HTMLButtonElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const opened = useRef(false);
  // Move focus into the confirmation (onto the safe choice) and back to the trigger when it closes.
  useEffect(() => {
    if (confirming) backRef.current?.focus();
    else if (opened.current) triggerRef.current?.focus();
    opened.current = confirming;
  }, [confirming]);
  const cancel = async () => {
    keyRef.current ??= newIdempotencyKey();
    setBusy(true);
    setError(null);
    try {
      onChange(await api.cancelRun(run.id, keyRef.current));
      setDone(true);
      setConfirming(false);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="space-y-2">
      {!confirming ? (
        <Button ref={triggerRef} variant="danger" onClick={() => setConfirming(true)} disabled={done || run.status === "CANCELLING"}>
          {t("run.cancel")}
        </Button>
      ) : (
        <div role="alertdialog" aria-labelledby="cancel-run-text" className="space-y-2 rounded-md border border-danger-line bg-danger-bg p-3">
          <p id="cancel-run-text" className="text-sm text-danger-fg">
            {t("run.cancelConfirm")}
          </p>
          <div className="flex gap-2">
            <Button variant="danger" onClick={cancel} busy={busy} disabled={busy}>
              {t("run.cancelConfirmButton")}
            </Button>
            <Button ref={backRef} onClick={() => setConfirming(false)} disabled={busy}>
              {t("common.back")}
            </Button>
          </div>
        </div>
      )}
      {done ? (
        <Notice tone="info" live>
          {t("run.cancelRequested")}
        </Notice>
      ) : null}
      {error ? <ErrorView error={error} /> : null}
    </div>
  );
}

function RetryRun({ run }: { run: RunOut }) {
  const { t } = useI18n();
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [next, setNext] = useState<RunOut | null>(null);
  const keyRef = useRef<string | null>(null);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!reason.trim()) return;
    keyRef.current ??= newIdempotencyKey();
    setBusy(true);
    setError(null);
    try {
      setNext(await api.retryRun(run.id, { idempotency_key: keyRef.current, reason: reason.trim() }));
      keyRef.current = null;
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };
  return (
    <form onSubmit={submit} className="space-y-2">
      <TextField label={t("run.retryReason")} required maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} />
      <Button type="submit" busy={busy} disabled={busy || !reason.trim()}>
        {t("run.retry")}
      </Button>
      {next ? (
        <Notice tone="ok" live>
          {t("run.retryRequested")} <AppLink href={`/runs/${encodeURIComponent(next.id)}`}>{t("common.open")}</AppLink>
        </Notice>
      ) : null}
      {error ? <ErrorView error={error} /> : null}
    </form>
  );
}

const RETRYABLE = new Set(["FAILED", "CANCELLED", "BUDGET_EXHAUSTED"]);
/** `RunResume.reason` limit (domain: at most 500 characters). */
export const MAX_RESUME_REASON = 500;

/**
 * Continue a WAITING_INPUT run (`POST /runs/{id}/resume`, 202): the API queues `run.resume` and the
 * worker moves the run back to work. The answer is the run as the API sees it right now; the live
 * view follows the transition. Repeating the request for the same pause is idempotent server side.
 */
export function ResumeRun({ run, onChange }: { run: RunOut; onChange: (r: RunOut) => void }) {
  const { t } = useI18n();
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [done, setDone] = useState(false);
  const tooLong = reason.length > MAX_RESUME_REASON;
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (tooLong) return;
    setBusy(true);
    setError(null);
    try {
      onChange(await api.resumeRun(run.id, { reason: reason.trim() }));
      setDone(true);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };
  return (
    <form onSubmit={submit} className="space-y-2" noValidate>
      <p className="text-sm">{t("run.resumeHelp")}</p>
      <TextField
        label={t("run.resumeReason")}
        help={t("run.resumeReasonHelp", { max: MAX_RESUME_REASON })}
        multiline
        rows={2}
        value={reason}
        error={tooLong ? t("run.resumeReasonTooLong", { max: MAX_RESUME_REASON }) : undefined}
        onChange={(e) => setReason(e.target.value)}
      />
      <Button type="submit" variant="primary" busy={busy} disabled={busy || done || tooLong}>
        {busy ? t("run.resuming") : t("run.resume")}
      </Button>
      {done ? (
        <Notice tone="info" live>
          {t("run.resumeRequested")}
        </Notice>
      ) : null}
      {error ? <ErrorView error={error} /> : null}
    </form>
  );
}

export function RunDetail({ runId, eventSourceFactory }: { runId: string; eventSourceFactory?: EventSourceFactory | null }) {
  const { t, tEnum, formatDateTime } = useI18n();
  const { run, events, stream } = useLiveRun(runId, eventSourceFactory);
  // The resume form disappears once the run leaves WAITING_INPUT; the confirmation must not.
  const [resumed, setResumed] = useState(false);
  const caseId = run.data?.case_id ?? null;
  const projectId = run.data?.project_id ?? null;
  const caseRes = useResource(caseId ? `case:${caseId}` : null, (signal) => api.getCase(caseId as string, { signal }));
  const project = useResource(projectId ? `project:${projectId}` : null, (signal) => api.getProject(projectId as string, { signal }));
  const terminal = run.data ? RUN_TERMINAL_STATUSES.has(run.data.status) : false;
  const refreshKey = `${run.data?.status ?? ""}:${run.data?.version ?? 0}`;
  const report = useResource(run.data && terminal ? `report:${runId}:${refreshKey}` : null, (signal) => api.getReport(runId, { signal }));

  if (run.loading && !run.data) return <Loading />;
  if (!run.data) return <ErrorView error={run.error} onRetry={run.reload} />;
  const r = run.data;
  const role = project.data?.my_role ?? null;
  const verdict = r.verdict ?? null;
  const fixRun = isFixRun(r.kind);
  const fixVerdict = r.fix_verdict ?? "NOT_TESTED";

  return (
    <div className="space-y-4">
      <Breadcrumbs
        project={project.data}
        items={[
          ...(caseRes.data ? [{ href: `/cases/${encodeURIComponent(caseRes.data.id)}`, label: caseRes.data.title }] : []),
          { label: `${t("run.title")} ${r.id.slice(0, 10)}` },
        ]}
      />
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h1 className="text-xl font-semibold tracking-tight">
            {t("run.title")} <ShortId value={r.id} />
          </h1>
          <div role="group" aria-label={t("run.outcome")} className="mt-2 flex flex-wrap items-center gap-2 text-sm">
            <span className="text-muted">{t("run.status")}:</span>
            <EnumBadge kind="runStatus" value={r.status} />
            {fixRun ? (
              <>
                <span className="text-muted">{t("run.fixVerdict")}:</span>
                {terminal || fixVerdict !== "NOT_TESTED" ? (
                  <EnumBadge kind="fixVerdict" value={fixVerdict} />
                ) : (
                  <span className="text-muted">{t("run.fixVerdictPending")}</span>
                )}
              </>
            ) : (
              <>
                <span className="text-muted">{t("run.verdict")}:</span>
                {verdict ? <EnumBadge kind="verdict" value={verdict} /> : <span className="text-muted">{t("run.verdictPending")}</span>}
              </>
            )}
          </div>
        </div>
      </header>
      {/* Screen readers hear status transitions as they arrive over SSE (WCAG 4.1.3). */}
      <div role="status" aria-live="polite" aria-atomic="true" className="sr-only">
        {t("run.announce", { status: tEnum("runStatus", r.status) })}
        {r.progress?.message ? ` — ${r.progress.message}` : ""}
      </div>
      {run.error ? <ErrorView error={run.error} onRetry={run.reload} /> : null}
      {fixRun && r.status === "COMPLETED" ? <Notice tone={FIX_TONE[fixVerdict]}>{t(`fixExplain.${fixVerdict}`)}</Notice> : null}
      {!fixRun && r.status === "COMPLETED" && verdict !== "VERIFIED_REPRODUCTION" ? <Notice tone="neutral">{t("run.notVerified")}</Notice> : null}
      {r.pending_approval_id ? (
        <Notice tone="warn" title={t("run.waitingApproval")}>
          <AppLink href={approvalHref(r.pending_approval_id)}>{t("error.reviewApproval")}</AppLink>
        </Notice>
      ) : null}
      {r.waiting_reason ? <Notice tone="info">{t("run.waiting", { reason: r.waiting_reason })}</Notice> : null}
      {r.status === "WAITING_INPUT" && can(role, "run:write") ? (
        <Panel title={t("run.resume")}>
          <ResumeRun
            key={r.id}
            run={r}
            onChange={(next) => {
              setResumed(true);
              run.setData(next);
            }}
          />
        </Panel>
      ) : null}
      {resumed && r.status !== "WAITING_INPUT" ? (
        <Notice tone="info" live>
          {t("run.resumeRequested")}
        </Notice>
      ) : null}

      <Tabs
        label={t("run.tabs")}
        items={[
          {
            id: "timeline",
            label: t("run.tab.timeline"),
            content: (
              <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
                <div className="space-y-4 lg:col-span-2">
                  <Panel title={t("run.stages")}>
                    <StageTimeline run={r} events={events} />
                    <div className="mt-4">
                      <RunProgressBar run={r} />
                    </div>
                  </Panel>
                  <EventFeed events={events} stream={stream} />
                </div>
                <div className="space-y-4">
                  <Panel title={t("common.details")}>
                    <KeyValues
                      items={[
                        [t("run.kind"), tEnum("runKind", r.kind)],
                        [t("run.attempt"), r.attempt_no ?? 1],
                        [t("run.rootCause"), <EnumBadge key="rc" kind="rootCause" value={r.root_cause ?? "UNKNOWN"} />],
                        [t("run.fixVerdict"), <EnumBadge key="fv" kind="fixVerdict" value={r.fix_verdict ?? "NOT_TESTED"} />],
                        [t("run.exportGate"), <EnumBadge key="eg" kind="exportGate" value={r.export_gate ?? "NOT_RUN"} />],
                        [t("run.started"), formatDateTime(r.started_at)],
                        [t("run.finished"), formatDateTime(r.finished_at)],
                      ]}
                    />
                  </Panel>
                  <Panel title={t("run.budgets")}>
                    <RunBudgets run={r} />
                  </Panel>
                  {can(role, "run:write") && !terminal ? (
                    <Panel title={t("run.cancel")}>
                      <CancelRun run={r} onChange={(next) => run.setData(next)} />
                    </Panel>
                  ) : null}
                  {can(role, "run:write") && RETRYABLE.has(r.status) ? (
                    <Panel title={t("run.retry")}>
                      <RetryRun run={r} />
                    </Panel>
                  ) : null}
                </div>
              </div>
            ),
          },
          { id: "dataset", label: t("run.tab.dataset"), content: <RunDataset runId={runId} refreshKey={refreshKey} /> },
          { id: "oracle", label: t("run.tab.oracle"), content: <OracleResults runId={runId} refreshKey={refreshKey} /> },
          { id: "verification", label: t("run.tab.verification"), content: <VerificationPanel report={report} /> },
          { id: "report", label: t("run.tab.report"), content: <RunReport report={report} /> },
          {
            id: "capsule",
            label: t("run.tab.capsule"),
            content: (
              <CapsuleExport
                run={r}
                canExport={can(role, "export:request") && terminal}
                onCreated={(capsule) => run.setData({ ...r, capsule_id: capsule.id })}
              />
            ),
          },
        ]}
      />
    </div>
  );
}
