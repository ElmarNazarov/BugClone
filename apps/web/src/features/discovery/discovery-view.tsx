// SPDX-License-Identifier: Apache-2.0
"use client";

import { useRef, useState, type FormEvent } from "react";

import { ErrorView, FeatureUnavailable, isNotFound } from "@/components/error-view";
import { AppLink } from "@/components/link";
import {
  Button,
  CheckboxField,
  CheckboxGroup,
  DataTable,
  EmptyState,
  EnumBadge,
  LoadMore,
  Loading,
  Notice,
  PageHeader,
  Panel,
  SelectField,
  Tabs,
  Td,
  TextField,
} from "@/components/ui";
import { approvalHref } from "@/features/approvals/approval-review";
import { splitList } from "@/features/settings/project-settings";
import { useProject } from "@/features/projects/project-context";
import { useI18n } from "@/i18n/provider";
import { newIdempotencyKey } from "@/lib/api/client";
import { api } from "@/lib/api/endpoints";
import {
  type CampaignOut,
  type DiscoveryCapability,
  type DiscoverySpec,
  type DiscoveryStrategy,
  type InvariantSpec,
  type ScheduleCreate,
} from "@/lib/api/types";
import { usePaged } from "@/lib/hooks/use-resource";
import { can } from "@/lib/permissions";

export const STRATEGIES: DiscoveryStrategy[] = [
  "model_based",
  "boundary_values",
  "coverage_guided",
  "property_based",
  "functional_fuzz",
  "multi_actor",
  "async_fault",
  "differential",
  "metamorphic",
  "ai_guided",
];
export const CAPABILITIES: DiscoveryCapability[] = [
  "ui_actions",
  "rest_contract",
  "store_observation",
  "event_scenarios",
  "fault_scenarios",
  "device_actions",
];
const SEVERITIES = ["low", "medium", "high", "critical"] as const;

export function campaignHref(id: string): string {
  return `/discovery/campaigns/${encodeURIComponent(id)}`;
}

export function findingHref(id: string): string {
  return `/discovery/findings/${encodeURIComponent(id)}`;
}

interface SpecForm {
  sourceRef: string;
  profile: string;
  strategies: DiscoveryStrategy[];
  capabilities: DiscoveryCapability[];
  invariants: string;
  routes: string;
  operations: string;
  maxWall: number;
  maxActions: number;
  maxEpisodes: number;
  seed: number;
}

export function buildDiscoverySpec(projectId: string, form: SpecForm): DiscoverySpec {
  return {
    project_id: projectId,
    mode: "autonomous_discovery",
    source_ref: form.sourceRef.trim(),
    profile: form.profile.trim() || "local_trusted",
    strategies: form.strategies,
    allowed_capabilities: form.capabilities,
    invariants: splitList(form.invariants, /,/),
    allowed_routes: splitList(form.routes, /\n/),
    allowed_operations: splitList(form.operations, /\n/),
    budget: { max_wall_seconds: form.maxWall, max_actions: form.maxActions, max_episodes: form.maxEpisodes },
    seed: form.seed,
  };
}

const INITIAL_SPEC: SpecForm = {
  sourceRef: "",
  profile: "local_trusted",
  strategies: ["model_based", "boundary_values"],
  capabilities: ["ui_actions", "rest_contract"],
  invariants: "",
  routes: "",
  operations: "",
  maxWall: 1800,
  maxActions: 500,
  maxEpisodes: 20,
  seed: 1,
};

function SpecFields({ form, onChange }: { form: SpecForm; onChange: (f: SpecForm) => void }) {
  const { t, tEnum } = useI18n();
  const set = <K extends keyof SpecForm>(key: K, value: SpecForm[K]) => onChange({ ...form, [key]: value });
  return (
    <div className="space-y-3">
      <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
        <TextField label={t("discovery.sourceRef")} required value={form.sourceRef} onChange={(e) => set("sourceRef", e.target.value)} />
        <TextField label={t("discovery.profile")} value={form.profile} onChange={(e) => set("profile", e.target.value)} />
      </div>
      <CheckboxGroup
        legend={t("discovery.strategies")}
        options={STRATEGIES.map((s) => ({ value: s, label: tEnum("strategy", s) }))}
        value={form.strategies}
        onChange={(v) => set("strategies", v)}
      />
      <CheckboxGroup
        legend={t("discovery.capabilities")}
        options={CAPABILITIES.map((c) => ({ value: c, label: tEnum("discoveryCapability", c) }))}
        value={form.capabilities}
        onChange={(v) => set("capabilities", v)}
      />
      <TextField label={t("discovery.invariants")} value={form.invariants} onChange={(e) => set("invariants", e.target.value)} />
      <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
        <TextField label={t("discovery.routes")} multiline rows={3} value={form.routes} onChange={(e) => set("routes", e.target.value)} />
        <TextField label={t("discovery.operations")} multiline rows={3} value={form.operations} onChange={(e) => set("operations", e.target.value)} />
      </div>
      <div className="grid grid-cols-1 gap-3 md:grid-cols-4">
        <TextField label={t("discovery.maxWall")} type="number" min={60} value={form.maxWall} onChange={(e) => set("maxWall", Number(e.target.value))} />
        <TextField label={t("discovery.maxActions")} type="number" min={1} value={form.maxActions} onChange={(e) => set("maxActions", Number(e.target.value))} />
        <TextField label={t("discovery.maxEpisodes")} type="number" min={1} value={form.maxEpisodes} onChange={(e) => set("maxEpisodes", Number(e.target.value))} />
        <TextField label={t("discovery.seed")} type="number" min={0} value={form.seed} onChange={(e) => set("seed", Number(e.target.value))} />
      </div>
    </div>
  );
}

function NewCampaign({ projectId, onCreated }: { projectId: string; onCreated: (c: CampaignOut) => void }) {
  const { t } = useI18n();
  const [form, setForm] = useState<SpecForm>(INITIAL_SPEC);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [created, setCreated] = useState<CampaignOut | null>(null);
  const keyRef = useRef<string | null>(null);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!form.sourceRef.trim()) return;
    keyRef.current ??= newIdempotencyKey();
    setBusy(true);
    setError(null);
    try {
      const campaign = await api.createCampaign(projectId, { idempotency_key: keyRef.current, spec: buildDiscoverySpec(projectId, form) });
      keyRef.current = null;
      setCreated(campaign);
      setForm(INITIAL_SPEC);
      onCreated(campaign);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };
  return (
    <form onSubmit={submit} className="space-y-3">
      <SpecFields form={form} onChange={setForm} />
      <Button type="submit" variant="primary" busy={busy} disabled={busy || !form.sourceRef.trim() || form.strategies.length === 0}>
        {t("discovery.create")}
      </Button>
      {created ? (
        <Notice tone="ok" live>
          {t("discovery.created")} <AppLink href={campaignHref(created.id)}>{t("common.open")}</AppLink>
          {created.pending_approval_id ? (
            <>
              {" · "}
              <AppLink href={approvalHref(created.pending_approval_id)}>{t("error.reviewApproval")}</AppLink>
            </>
          ) : null}
        </Notice>
      ) : null}
      {error ? <ErrorView error={error} /> : null}
    </form>
  );
}

function Campaigns({ projectId, canWrite }: { projectId: string; canWrite: boolean }) {
  const { t, formatDateTime } = useI18n();
  const campaigns = usePaged(`campaigns:${projectId}`, (cursor, signal) => api.listCampaigns(projectId, { cursor, signal }));
  if (isNotFound(campaigns.error)) return <FeatureUnavailable message={t("discovery.unavailable")} />;
  return (
    <div className="space-y-4">
      {campaigns.error ? <ErrorView error={campaigns.error} onRetry={campaigns.reload} /> : null}
      {campaigns.loading && campaigns.items.length === 0 ? <Loading /> : null}
      {!campaigns.loading && !campaigns.error && campaigns.items.length === 0 ? <EmptyState>{t("discovery.empty")}</EmptyState> : null}
      {campaigns.items.length > 0 ? (
        <DataTable
          caption={t("discovery.campaigns")}
          captionHidden
          headers={[t("common.id"), t("common.status"), t("discovery.col.episodes"), t("discovery.col.actions"), t("discovery.col.findings"), t("discovery.col.verified"), t("common.created")]}
        >
          {campaigns.items.map((c) => (
            <tr key={c.id}>
              <Td>
                <AppLink href={campaignHref(c.id)} className="font-mono text-xs">
                  {c.id.slice(0, 12)}
                </AppLink>
              </Td>
              <Td>
                <EnumBadge kind="campaignStatus" value={c.status} />
              </Td>
              <Td className="tabular-nums">{c.episodes_done ?? 0}</Td>
              <Td className="tabular-nums">{c.actions_done ?? 0}</Td>
              <Td className="tabular-nums">{c.findings_count ?? 0}</Td>
              <Td className="tabular-nums">{c.verified_findings ?? 0}</Td>
              <Td className="whitespace-nowrap text-muted">{formatDateTime(c.created_at)}</Td>
            </tr>
          ))}
        </DataTable>
      ) : null}
      <LoadMore hasMore={campaigns.hasMore} loading={campaigns.loading} onClick={campaigns.loadMore} />
      {canWrite ? (
        <Panel headingLevel={3} title={t("discovery.newCampaign")}>
          <NewCampaign projectId={projectId} onCreated={(c) => campaigns.setItems((items) => [c, ...items])} />
        </Panel>
      ) : null}
    </div>
  );
}

function isInvariantSpec(value: unknown): value is InvariantSpec {
  if (!value || typeof value !== "object" || Array.isArray(value)) return false;
  const v = value as Record<string, unknown>;
  return typeof v.invariant_id === "string" && typeof v.scope === "string" && !!v.provenance;
}

function Invariants({ projectId, canWrite }: { projectId: string; canWrite: boolean }) {
  const { t, tEnum } = useI18n();
  const invariants = usePaged(`invariants:${projectId}`, (cursor, signal) => api.listInvariants(projectId, { cursor, signal }));
  const [text, setText] = useState("");
  const [parseError, setParseError] = useState<string | undefined>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [done, setDone] = useState(false);
  if (isNotFound(invariants.error)) return <FeatureUnavailable message={t("discovery.unavailable")} />;
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    let parsed: unknown;
    try {
      parsed = JSON.parse(text);
    } catch (err) {
      setParseError(t("plan.invalidJson", { message: err instanceof Error ? err.message : String(err) }));
      return;
    }
    if (!isInvariantSpec(parsed)) {
      setParseError(t("plan.invalidJson", { message: "invariant_id, scope, provenance" }));
      return;
    }
    setParseError(undefined);
    setBusy(true);
    setError(null);
    setDone(false);
    try {
      const created = await api.createInvariant(projectId, { spec: parsed });
      setDone(true);
      setText("");
      invariants.setItems((items) => [created, ...items]);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="space-y-4">
      {invariants.error ? <ErrorView error={invariants.error} onRetry={invariants.reload} /> : null}
      {invariants.loading && invariants.items.length === 0 ? <Loading /> : null}
      {!invariants.loading && !invariants.error && invariants.items.length === 0 ? <EmptyState>{t("invariants.empty")}</EmptyState> : null}
      {invariants.items.length > 0 ? (
        <DataTable
          caption={t("invariants.title")}
          captionHidden
          headers={[t("common.id"), t("common.description"), t("invariants.col.scope"), t("invariants.col.severity"), t("common.version"), t("invariants.col.review")]}
        >
          {invariants.items.map((inv) => (
            <tr key={inv.id}>
              <Td className="font-mono text-xs">{inv.invariant_id}</Td>
              <Td className="max-w-md text-sm">{inv.spec.description || "—"}</Td>
              <Td>{tEnum("invariantScope", inv.spec.scope)}</Td>
              <Td>{tEnum("severity", inv.spec.severity ?? "medium")}</Td>
              <Td className="tabular-nums">{inv.version}</Td>
              <Td>
                <EnumBadge kind="invariantStatus" value={inv.review_status} />
              </Td>
            </tr>
          ))}
        </DataTable>
      ) : null}
      <LoadMore hasMore={invariants.hasMore} loading={invariants.loading} onClick={invariants.loadMore} />
      {canWrite ? (
        <Panel headingLevel={3} title={t("invariants.create")}>
          <form onSubmit={submit} className="space-y-3">
            <TextField
              label={t("invariants.json")}
              multiline
              rows={10}
              className="font-mono"
              spellCheck={false}
              value={text}
              error={parseError}
              onChange={(e) => setText(e.target.value)}
            />
            <Button type="submit" busy={busy} disabled={busy || !text.trim()}>
              {t("invariants.create")}
            </Button>
            {done ? (
              <Notice tone="ok" live>
                {t("invariants.created")}
              </Notice>
            ) : null}
            {error ? <ErrorView error={error} /> : null}
          </form>
        </Panel>
      ) : null}
    </div>
  );
}

function Schedules({ projectId, canWrite }: { projectId: string; canWrite: boolean }) {
  const { t, tEnum, formatDateTime } = useI18n();
  const schedules = usePaged(`schedules:${projectId}`, (cursor, signal) => api.listSchedules(projectId, { cursor, signal }));
  const [cron, setCron] = useState("0 3 * * *");
  const [threshold, setThreshold] = useState<NonNullable<ScheduleCreate["severity_threshold"]>>("high");
  const [enabled, setEnabled] = useState(true);
  const [form, setForm] = useState<SpecForm>(INITIAL_SPEC);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [done, setDone] = useState(false);
  if (isNotFound(schedules.error)) return <FeatureUnavailable message={t("discovery.unavailable")} />;
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!cron.trim() || !form.sourceRef.trim()) return;
    setBusy(true);
    setError(null);
    setDone(false);
    try {
      const created = await api.createSchedule(projectId, {
        cron: cron.trim(),
        enabled,
        severity_threshold: threshold,
        spec: buildDiscoverySpec(projectId, form),
      });
      setDone(true);
      schedules.setItems((items) => [created, ...items]);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="space-y-4">
      {schedules.error ? <ErrorView error={schedules.error} onRetry={schedules.reload} /> : null}
      {schedules.loading && schedules.items.length === 0 ? <Loading /> : null}
      {!schedules.loading && !schedules.error && schedules.items.length === 0 ? <EmptyState>{t("schedules.empty")}</EmptyState> : null}
      {schedules.items.length > 0 ? (
        <DataTable
          caption={t("schedules.title")}
          captionHidden
          headers={[t("schedules.cron"), t("schedules.threshold"), t("schedules.enabled"), t("schedules.col.approval"), t("schedules.col.next")]}
        >
          {schedules.items.map((s) => (
            <tr key={s.id}>
              <Td className="font-mono text-xs">{s.cron}</Td>
              <Td>{tEnum("severity", s.severity_threshold)}</Td>
              <Td>{s.enabled ? t("common.yes") : t("common.no")}</Td>
              <Td>
                <EnumBadge kind="approvalStatus" value={s.approval_status} />
              </Td>
              <Td className="whitespace-nowrap text-xs">{formatDateTime(s.next_run_at)}</Td>
            </tr>
          ))}
        </DataTable>
      ) : null}
      <LoadMore hasMore={schedules.hasMore} loading={schedules.loading} onClick={schedules.loadMore} />
      {canWrite ? (
        <Panel headingLevel={3} title={t("schedules.create")}>
          <form onSubmit={submit} className="space-y-3">
            <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
              <TextField label={t("schedules.cron")} required value={cron} onChange={(e) => setCron(e.target.value)} />
              <SelectField
                label={t("schedules.threshold")}
                value={threshold}
                onChange={(e) => setThreshold(e.target.value as typeof threshold)}
                options={SEVERITIES.map((s) => ({ value: s, label: tEnum("severity", s) }))}
              />
              <CheckboxField className="self-end" label={t("schedules.enabled")} checked={enabled} onChange={(e) => setEnabled(e.target.checked)} />
            </div>
            <SpecFields form={form} onChange={setForm} />
            <Button type="submit" busy={busy} disabled={busy || !cron.trim() || !form.sourceRef.trim()}>
              {t("schedules.create")}
            </Button>
            {done ? (
              <Notice tone="ok" live>
                {t("schedules.created")}
              </Notice>
            ) : null}
            {error ? <ErrorView error={error} /> : null}
          </form>
        </Panel>
      ) : null}
    </div>
  );
}

/** Discovery Lab (§21): every route may 404 on an API without the discovery module (handled gracefully). */
export function DiscoveryView() {
  const { t } = useI18n();
  const { project } = useProject();
  const canWrite = can(project.my_role, "discovery:write");
  return (
    <div className="space-y-4">
      <PageHeader level={2} title={t("discovery.title")} subtitle={t("discovery.subtitle")} />
      <Tabs
        label={t("discovery.tabs")}
        items={[
          { id: "campaigns", label: t("discovery.tab.campaigns"), content: <Campaigns projectId={project.id} canWrite={canWrite} /> },
          { id: "invariants", label: t("discovery.tab.invariants"), content: <Invariants projectId={project.id} canWrite={canWrite} /> },
          { id: "schedules", label: t("discovery.tab.schedules"), content: <Schedules projectId={project.id} canWrite={canWrite} /> },
        ]}
      />
    </div>
  );
}
