// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";

import { Breadcrumbs } from "@/components/breadcrumbs";
import { ErrorView, FeatureUnavailable, isNotFound } from "@/components/error-view";
import { AppLink } from "@/components/link";
import {
  Badge,
  Button,
  DataTable,
  EmptyState,
  EnumBadge,
  JsonView,
  KeyValues,
  LiveStatus,
  LoadMore,
  Loading,
  Mono,
  Notice,
  Panel,
  ProgressBar,
  SelectField,
  ShortId,
  Td,
  TextField,
} from "@/components/ui";
import { approvalHref } from "@/features/approvals/approval-review";
import { caseTabHref } from "@/lib/list-filters";
import { campaignHref, findingHref } from "@/features/discovery/discovery-view";
import { type MessageKey } from "@/i18n/core";
import { useI18n } from "@/i18n/provider";
import { newIdempotencyKey } from "@/lib/api/client";
import { api, type FindingHandoff } from "@/lib/api/endpoints";
import { type CampaignOut, type CoverageOut, type FindingOut, type FindingReview } from "@/lib/api/types";
import { useInterval } from "@/lib/hooks/use-interval";
import { usePaged, useResource } from "@/lib/hooks/use-resource";
import { can } from "@/lib/permissions";

const ACTIVE = new Set(["QUEUED", "PROVISIONING", "EXPLORING", "TRIAGING", "VERIFYING", "VALIDATING"]);
const STOPPABLE = new Set([...ACTIVE, "PAUSED", "WAITING_APPROVAL", "WAITING_INPUT"]);
/** Campaigns that are still moving are re-read this often (paused while the tab is hidden). */
export const CAMPAIGN_POLL_MS = 5000;

function CoverageView({ coverage }: { coverage: CoverageOut }) {
  const { t, tEnum, formatNumber } = useI18n();
  const metrics = coverage.metrics ?? [];
  return (
    <div className="space-y-3">
      {metrics.length === 0 ? <EmptyState>{t("coverage.empty")}</EmptyState> : null}
      {metrics.length > 0 ? (
        <DataTable caption={t("campaign.coverage")} captionHidden headers={[t("coverage.metric"), t("coverage.value"), t("coverage.source")]}>
          {metrics.map((m) => {
            const known = m.denominator !== null && m.denominator !== undefined && m.denominator > 0;
            const label = known
              ? t("common.of", { value: formatNumber(m.numerator), total: formatNumber(m.denominator) })
              : t("coverage.unknownUniverse", { count: formatNumber(m.numerator) });
            return (
              <tr key={m.metric_kind}>
                <Td>{tEnum("coverageMetric", m.metric_kind)}</Td>
                <Td className="min-w-48">
                  <div className="mb-1 text-xs tabular-nums">{label}</div>
                  {known ? <ProgressBar value={m.numerator} max={m.denominator ?? null} label={`${tEnum("coverageMetric", m.metric_kind)}: ${label}`} /> : null}
                </Td>
                <Td className="text-xs">{tEnum("coverageSource", m.source ?? "unknown")}</Td>
              </tr>
            );
          })}
        </DataTable>
      ) : null}
      {(coverage.unvisited ?? []).length > 0 ? (
        <p className="text-sm">
          <span className="font-medium">{t("coverage.unvisited")}:</span> {(coverage.unvisited ?? []).join(", ")}
        </p>
      ) : null}
      {(coverage.unsupported ?? []).length > 0 ? (
        <p className="text-sm">
          <span className="font-medium">{t("coverage.unsupported")}:</span> {(coverage.unsupported ?? []).join(", ")}
        </p>
      ) : null}
      {(coverage.notes ?? []).length > 0 ? (
        <ul className="list-disc pl-5 text-sm">
          {(coverage.notes ?? []).map((n, i) => (
            <li key={i}>{n}</li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

export function FindingsTable({ findings, caption }: { findings: FindingOut[]; caption: string }) {
  const { t, tEnum } = useI18n();
  return (
    <DataTable
      caption={caption}
      captionHidden
      headers={[t("finding.title"), t("common.status"), t("finding.severity"), t("finding.occurrences"), t("finding.invariant")]}
    >
      {findings.map((f) => (
        <tr key={f.id}>
          <Td className="max-w-md">
            <AppLink href={findingHref(f.id)} className="font-medium">
              {f.actual}
            </AppLink>
            <div className="text-xs text-muted">
              {t("finding.expected")}: {f.expected}
            </div>
          </Td>
          <Td>
            <EnumBadge kind="findingStatus" value={f.status} />
          </Td>
          <Td>{tEnum("severity", f.severity ?? null)}</Td>
          <Td className="tabular-nums">{f.occurrence_count}</Td>
          <Td className="font-mono text-xs">{f.invariant_id ?? "—"}</Td>
        </tr>
      ))}
    </DataTable>
  );
}

function CampaignControls({ campaign, onChange }: { campaign: CampaignOut; onChange: (c: CampaignOut) => void }) {
  const { t } = useI18n();
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<unknown>(null);
  const run = async (command: "pause" | "resume" | "cancel") => {
    setBusy(command);
    setError(null);
    try {
      onChange(await api.campaignCommand(campaign.id, command));
    } catch (err) {
      setError(err);
    } finally {
      setBusy(null);
    }
  };
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap gap-2">
        {ACTIVE.has(campaign.status) ? (
          <Button onClick={() => run("pause")} busy={busy === "pause"} disabled={busy !== null}>
            {t("campaign.pause")}
          </Button>
        ) : null}
        {campaign.status === "PAUSED" ? (
          <Button onClick={() => run("resume")} busy={busy === "resume"} disabled={busy !== null}>
            {t("campaign.resume")}
          </Button>
        ) : null}
        {STOPPABLE.has(campaign.status) ? (
          <Button variant="danger" onClick={() => run("cancel")} busy={busy === "cancel"} disabled={busy !== null}>
            {t("campaign.cancel")}
          </Button>
        ) : null}
      </div>
      {error ? <ErrorView error={error} /> : null}
    </div>
  );
}

export function CampaignDetail({ campaignId }: { campaignId: string }) {
  const { t, tEnum, formatDateTime } = useI18n();
  const campaign = useResource(`campaign:${campaignId}`, (signal) => api.getCampaign(campaignId, { signal }));
  const projectId = campaign.data?.project_id ?? null;
  const project = useResource(projectId ? `project:${projectId}` : null, (signal) => api.getProject(projectId as string, { signal }));
  const coverage = useResource(campaign.data ? `coverage:${campaignId}:${campaign.data.status}` : null, (signal) => api.getCoverage(campaignId, { signal }));
  const findings = usePaged(campaign.data ? `findings:${campaignId}` : null, (cursor, signal) => api.listFindings(campaignId, { cursor, signal }));
  const moving = campaign.data ? ACTIVE.has(campaign.data.status) : false;
  const polling = useRef(false);
  useInterval(
    () => {
      if (polling.current || !campaign.data) return;
      polling.current = true;
      const before = campaign.data;
      api
        .getCampaign(campaignId)
        .then((next) => {
          if ((next.findings_count ?? 0) !== (before.findings_count ?? 0) && !findings.hasMore) findings.reload();
          campaign.setData(next);
        })
        .catch(() => undefined) // the next tick retries; a persistent failure shows on manual refresh
        .finally(() => {
          polling.current = false;
        });
    },
    moving ? CAMPAIGN_POLL_MS : null,
  );
  const [announcement, setAnnouncement] = useState("");
  const lastStatus = useRef<string | null>(null);
  const status = campaign.data?.status ?? null;
  useEffect(() => {
    if (status === null) return;
    if (lastStatus.current !== null && lastStatus.current !== status) {
      setAnnouncement(t("campaign.statusChanged", { status: tEnum("campaignStatus", status) }));
    }
    lastStatus.current = status;
  }, [status, t, tEnum]);

  if (campaign.loading && !campaign.data) return <Loading />;
  if (isNotFound(campaign.error)) return <FeatureUnavailable message={t("discovery.unavailable")} />;
  if (campaign.error || !campaign.data) return <ErrorView error={campaign.error} onRetry={campaign.reload} />;
  const c = campaign.data;
  const canWrite = can(project.data?.my_role ?? null, "discovery:write");
  return (
    <div className="space-y-4">
      <Breadcrumbs
        project={project.data}
        items={[
          { href: project.data ? `/projects/${encodeURIComponent(project.data.id)}/discovery` : undefined, label: t("discovery.title") },
          { label: `${t("campaign.title")} ${c.id.slice(0, 10)}` },
        ]}
      />
      <header className="flex flex-wrap items-center gap-3">
        <h1 className="text-xl font-semibold tracking-tight">
          {t("campaign.title")} <ShortId value={c.id} />
        </h1>
        <EnumBadge kind="campaignStatus" value={c.status} />
        <Button variant="ghost" onClick={campaign.reload}>
          {t("common.refresh")}
        </Button>
        {moving ? <span className="text-xs text-muted">{t("campaign.autoRefresh", { seconds: CAMPAIGN_POLL_MS / 1000 })}</span> : null}
      </header>
      <LiveStatus message={announcement} />
      {c.pending_approval_id ? (
        <Notice tone="warn" title={t("error.approvalRequired")}>
          {c.pending_approval_type ? <p>{t("campaign.pendingApprovalType", { type: tEnum("approvalType", c.pending_approval_type) })}</p> : null}
          <AppLink href={approvalHref(c.pending_approval_id)}>{t("error.reviewApproval")}</AppLink>
        </Notice>
      ) : null}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
        <div className="space-y-4 lg:col-span-2">
          <Panel title={t("campaign.findings")}>
            {findings.error && !isNotFound(findings.error) ? <ErrorView error={findings.error} onRetry={findings.reload} /> : null}
            {findings.loading && findings.items.length === 0 ? <Loading /> : null}
            {!findings.loading && findings.items.length === 0 ? <EmptyState>{t("campaign.noFindings")}</EmptyState> : null}
            {findings.items.length > 0 ? <FindingsTable findings={findings.items} caption={t("campaign.findings")} /> : null}
            <LoadMore hasMore={findings.hasMore} loading={findings.loading} onClick={findings.loadMore} />
          </Panel>
          <Panel title={t("campaign.coverage")}>
            {coverage.loading && !coverage.data ? <Loading /> : null}
            {isNotFound(coverage.error) ? <EmptyState>{t("coverage.empty")}</EmptyState> : null}
            {coverage.error && !isNotFound(coverage.error) ? <ErrorView error={coverage.error} onRetry={coverage.reload} /> : null}
            {coverage.data ? <CoverageView coverage={coverage.data} /> : null}
          </Panel>
        </div>
        <div className="space-y-4">
          <Panel title={t("common.details")}>
            <KeyValues
              items={[
                [t("discovery.col.episodes"), c.episodes_done ?? 0],
                [t("discovery.col.actions"), c.actions_done ?? 0],
                [t("discovery.col.findings"), c.findings_count ?? 0],
                [t("discovery.col.verified"), c.verified_findings ?? 0],
                [
                  t("campaign.llmCalls"),
                  typeof c.llm_calls === "number"
                    ? t("campaign.llmCallsOf", { used: c.llm_calls, max: c.spec.budget?.max_llm_calls ?? 10 })
                    : t("campaign.llmCallsUncounted"),
                ],
                [t("discovery.sourceRef"), <Mono key="s">{c.spec.source_ref}</Mono>],
                [t("discovery.strategies"), (c.spec.strategies ?? []).map((x) => tEnum("strategy", x)).join(", ") || "—"],
                [t("approval.specHash"), <ShortId key="h" value={c.spec_hash} length={16} />],
                [t("run.started"), formatDateTime(c.started_at)],
                [t("run.finished"), formatDateTime(c.finished_at)],
                c.stop_reason ? [t("campaign.stopReason"), c.stop_reason] : null,
              ]}
            />
          </Panel>
          {canWrite ? (
            <Panel title={t("common.actions")}>
              <CampaignControls campaign={c} onChange={(next) => campaign.setData(next)} />
            </Panel>
          ) : null}
          <Panel title={t("campaign.spec")}>
            <JsonView value={c.spec} />
          </Panel>
        </div>
      </div>
    </div>
  );
}

const DECISIONS: FindingReview["decision"][] = ["confirm_rule", "expected_behavior", "dismiss", "duplicate", "split"];

function ReviewFinding({ finding, onChange }: { finding: FindingOut; onChange: (f: FindingOut) => void }) {
  const { t } = useI18n();
  const [decision, setDecision] = useState<FindingReview["decision"]>("confirm_rule");
  const [duplicateOf, setDuplicateOf] = useState("");
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [done, setDone] = useState(false);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    setDone(false);
    try {
      onChange(
        await api.reviewFinding(finding.id, {
          decision,
          comment: comment.trim() || null,
          duplicate_of: decision === "duplicate" ? duplicateOf.trim() || null : null,
        }),
      );
      setDone(true);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };
  return (
    <form onSubmit={submit} className="space-y-3">
      <SelectField
        label={t("finding.decision")}
        value={decision}
        onChange={(e) => setDecision(e.target.value as FindingReview["decision"])}
        options={DECISIONS.map((d) => ({ value: d, label: t(`finding.decision.${d}` as MessageKey) }))}
      />
      {decision === "duplicate" ? (
        <TextField label={t("finding.duplicateOf")} required value={duplicateOf} onChange={(e) => setDuplicateOf(e.target.value)} />
      ) : null}
      <TextField label={t("approval.comment")} multiline rows={2} value={comment} onChange={(e) => setComment(e.target.value)} />
      <Button type="submit" busy={busy} disabled={busy || (decision === "duplicate" && !duplicateOf.trim())}>
        {t("finding.review")}
      </Button>
      {done ? (
        <Notice tone="ok" live>
          {t("finding.reviewed")}
        </Notice>
      ) : null}
      {error ? <ErrorView error={error} /> : null}
    </form>
  );
}

export interface Handoff {
  caseId: string | null;
  runId: string | null;
  planId: string | null;
  approvalId: string | null;
  /** `QUEUED | WAITING_APPROVAL | DEDUPLICATED` (an open string: unknown values render verbatim). */
  status: string;
  deduplicated: boolean;
  /** The finding after the hand-off, when the API returns it. */
  finding: FindingOut | null;
}

function str(value: unknown): string | null {
  return typeof value === "string" && value ? value : null;
}

function isFinding(value: unknown): value is FindingOut {
  return !!value && typeof value === "object" && typeof (value as { fingerprint?: unknown }).fingerprint === "string";
}

/**
 * Case, run, plan and approval handles of a reproduction hand-off. `FindingReproduceOut` (contracts
 * 0.11) carries all of them plus the updated finding; an API from before wave 4 answered the
 * `FindingOut` itself, from which only the case and the latest reproduction run can be read.
 */
export function handoffOf(result: FindingHandoff, findingId: string): Handoff {
  const legacy = isFinding(result);
  const approvalId = str(result.approval_id);
  const caseId = str(result.case_id) ?? (!legacy && result.id && result.id !== findingId ? result.id : null);
  const status = !legacy && str(result.status) ? (result.status as string) : approvalId ? "WAITING_APPROVAL" : "QUEUED";
  const finding = legacy ? result : isFinding(result.finding) ? result.finding : null;
  return {
    caseId,
    runId: str(result.run_id) ?? str(result.reproduction_run_id) ?? finding?.reproduction_run_id ?? null,
    planId: str(result.plan_id),
    approvalId,
    status,
    deduplicated: result.deduplicated === true || status === "DEDUPLICATED",
    finding,
  };
}

function HandoffNotice({ handoff }: { handoff: Handoff }) {
  const { t, tEnum } = useI18n();
  const firstLink = useRef<HTMLAnchorElement>(null);
  // Focus moves to the first hand-off link so keyboard users continue from the result (NFR-27).
  useEffect(() => {
    firstLink.current?.focus();
  }, []);
  const waiting = !!handoff.approvalId || handoff.status === "WAITING_APPROVAL";
  const links: Array<{ href: string; label: string }> = [];
  if (handoff.approvalId) links.push({ href: approvalHref(handoff.approvalId), label: t("finding.reviewApproval") });
  if (handoff.caseId && handoff.planId) links.push({ href: caseTabHref(handoff.caseId, "plan"), label: t("finding.reviewPlan") });
  if (handoff.runId) links.push({ href: `/runs/${encodeURIComponent(handoff.runId)}`, label: t("finding.openRun") });
  if (handoff.caseId) links.push({ href: caseTabHref(handoff.caseId), label: t("finding.openCase") });
  return (
    <Notice tone="ok" live title={handoff.deduplicated ? t("finding.handoffDeduplicated") : t("finding.reproduceRequested")}>
      <p>{waiting ? t("finding.handoffNeedsApproval") : handoff.deduplicated ? t("finding.handoffReused") : t("finding.handoffQueued")}</p>
      <KeyValues
        items={[
          [t("common.status"), tEnum("handoffStatus", handoff.status)],
          handoff.planId ? [t("finding.plan"), <ShortId key="p" value={handoff.planId} />] : null,
          handoff.runId ? [t("finding.reproductionRun"), <ShortId key="r" value={handoff.runId} />] : null,
        ]}
      />
      {links.length > 0 ? (
        <ul className="mt-1 flex flex-wrap gap-3">
          {links.map((link, index) => (
            <li key={link.href}>
              <AppLink ref={index === 0 ? firstLink : undefined} href={link.href}>
                {link.label}
              </AppLink>
            </li>
          ))}
        </ul>
      ) : null}
    </Notice>
  );
}

function ReproduceFinding({ finding, onHandoff }: { finding: FindingOut; onHandoff: (result: FindingHandoff) => void }) {
  const { t } = useI18n();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const keyRef = useRef<string | null>(null);
  const reproduce = async () => {
    keyRef.current ??= newIdempotencyKey();
    setBusy(true);
    setError(null);
    try {
      const result = await api.reproduceFinding(finding.id, { idempotency_key: keyRef.current });
      keyRef.current = null;
      onHandoff(result);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="space-y-2">
      <p className="text-sm text-muted">{t("finding.reproduceHelp")}</p>
      <Button variant="primary" onClick={reproduce} busy={busy} disabled={busy}>
        {t("finding.reproduce")}
      </Button>
      {error ? <ErrorView error={error} /> : null}
    </div>
  );
}

export function FindingDetail({ findingId }: { findingId: string }) {
  const { t, tEnum, formatDateTime } = useI18n();
  const finding = useResource(`finding:${findingId}`, (signal) => api.getFinding(findingId, { signal }));
  const campaignId = finding.data?.campaign_id ?? null;
  const campaign = useResource(campaignId ? `campaign:${campaignId}` : null, (signal) => api.getCampaign(campaignId as string, { signal }));
  const projectId = campaign.data?.project_id ?? null;
  const project = useResource(projectId ? `project:${projectId}` : null, (signal) => api.getProject(projectId as string, { signal }));
  const [handoff, setHandoff] = useState<Handoff | null>(null);

  if (finding.loading && !finding.data) return <Loading />;
  if (isNotFound(finding.error)) return <FeatureUnavailable message={t("discovery.unavailable")} />;
  if (finding.error || !finding.data) return <ErrorView error={finding.error} onRetry={finding.reload} />;
  const f = finding.data;
  const canWrite = can(project.data?.my_role ?? null, "discovery:write");
  return (
    <div className="space-y-4">
      <Breadcrumbs
        project={project.data}
        items={[
          { href: campaignHref(f.campaign_id), label: t("campaign.title") },
          { label: t("finding.title") },
        ]}
      />
      <header className="flex flex-wrap items-center gap-3">
        <h1 className="text-xl font-semibold tracking-tight">{f.actual}</h1>
        <EnumBadge kind="findingStatus" value={f.status} />
        {f.severity ? <Badge tone={f.severity === "critical" || f.severity === "high" ? "danger" : "warn"}>{tEnum("severity", f.severity)}</Badge> : null}
      </header>
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
        <div className="space-y-4 lg:col-span-2">
          <Panel title={t("common.details")}>
            <KeyValues
              items={[
                [t("finding.expected"), f.expected],
                [t("finding.actual"), f.actual],
                [t("finding.invariant"), f.invariant_id ? <Mono key="i">{`${f.invariant_id} v${f.invariant_version ?? 1}`}</Mono> : "—"],
                [t("finding.confidence"), f.confidence],
                [t("finding.occurrences"), f.occurrence_count],
                [t("common.created"), formatDateTime(f.first_seen_at)],
                [t("common.updated"), formatDateTime(f.last_seen_at)],
                f.duplicate_of ? [t("finding.duplicateOf"), <AppLink key="d" href={findingHref(f.duplicate_of)}><ShortId value={f.duplicate_of} /></AppLink>] : null,
                f.case_id ? [t("finding.case"), <AppLink key="c" href={`/cases/${encodeURIComponent(f.case_id)}`}><ShortId value={f.case_id} /></AppLink>] : null,
                f.reproduction_run_id
                  ? [t("finding.reproductionRun"), <AppLink key="rr" href={`/runs/${encodeURIComponent(f.reproduction_run_id)}`}><ShortId value={f.reproduction_run_id} /></AppLink>]
                  : null,
                [t("finding.fingerprint"), <ShortId key="fp" value={f.fingerprint} length={16} />],
              ]}
            />
          </Panel>
          <Panel title={t("finding.actions")}>
            {(f.actions ?? []).length === 0 ? <EmptyState>{t("common.none")}</EmptyState> : <JsonView value={f.actions} />}
          </Panel>
          <Panel title={t("finding.evidence")}>
            {(f.evidence_refs ?? []).length === 0 ? (
              <p className="text-sm text-muted">{t("report.none")}</p>
            ) : (
              <ul className="flex flex-wrap gap-1.5 text-xs">
                {(f.evidence_refs ?? []).map((e) => (
                  <li key={e}>
                    <Badge>{e}</Badge>
                  </li>
                ))}
              </ul>
            )}
          </Panel>
        </div>
        {canWrite ? (
          <div className="space-y-4">
            <Panel title={t("finding.review")}>
              <ReviewFinding finding={f} onChange={(next) => finding.setData(next)} />
            </Panel>
            <Panel title={t("finding.reproduce")}>
              {handoff ? (
                <HandoffNotice handoff={handoff} />
              ) : f.case_id ? (
                <p className="text-sm">
                  {t("finding.alreadyHandedOff")} <AppLink href={`/cases/${encodeURIComponent(f.case_id)}`}>{t("finding.openCase")}</AppLink>
                </p>
              ) : (
                <ReproduceFinding
                  finding={f}
                  onHandoff={(result) => {
                    const next = handoffOf(result, f.id);
                    setHandoff(next);
                    if (next.finding) finding.setData(next.finding);
                    else if (next.caseId) finding.setData({ ...f, case_id: next.caseId, reproduction_run_id: next.runId ?? f.reproduction_run_id ?? null });
                  }}
                />
              )}
            </Panel>
          </div>
        ) : null}
      </div>
    </div>
  );
}
