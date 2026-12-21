// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState, type FormEvent } from "react";

import { ErrorView } from "@/components/error-view";
import { AppLink } from "@/components/link";
import {
  Button,
  CheckboxField,
  CheckboxGroup,
  DataTable,
  EmptyState,
  LoadMore,
  Loading,
  Notice,
  PageHeader,
  Panel,
  SelectField,
  ShortId,
  Td,
  TextField,
} from "@/components/ui";
import { approvalHref } from "@/features/approvals/approval-review";
import { useProject } from "@/features/projects/project-context";
import { useI18n } from "@/i18n/provider";
import { ApiError } from "@/lib/api/client";
import { api } from "@/lib/api/endpoints";
import { type ApprovalOut, type ProjectOut, type ProjectPolicy, type Role, type RunProfile, type Scope } from "@/lib/api/types";
import { usePaged } from "@/lib/hooks/use-resource";
import { can } from "@/lib/permissions";

const PROFILES: RunProfile[] = ["local_trusted", "hardened", "cluster"];
const ROLES: Role[] = ["owner", "developer", "reviewer", "operator", "agent"];
export const SCOPES: Scope[] = [
  "case:read",
  "case:write",
  "run:read",
  "run:write",
  "artifact:read",
  "artifact:write",
  "artifact:restricted-read",
  "export:request",
  "integration:request",
  "discovery:read",
  "discovery:write",
  "approval:decide",
  "audit:read",
  "project:admin",
  "workers:admin",
];

export function splitList(value: string, separator: RegExp = /[\n,]/): string[] {
  return value
    .split(separator)
    .map((item) => item.trim())
    .filter(Boolean);
}

interface PolicyForm {
  name: string;
  defaultProfile: RunProfile;
  allowedProfiles: RunProfile[];
  requireHardened: boolean;
  externalProvider: boolean;
  allowedProviders: string;
  egress: string;
  captureOrigins: string;
  allowPrivateExport: boolean;
  maxConcurrent: number;
  retention: { restricted: number; sanitized: number; metadata: number };
  limits: { cpu: number; memory: number; disk: number; pids: number; ttl: number };
  uploads: { maxFile: number; maxCase: number };
  budgets: { wall: number; candidates: number; llm: number; tokens: number };
}

function toForm(project: ProjectOut): PolicyForm {
  const p = project.policy ?? {};
  return {
    name: project.name,
    defaultProfile: p.default_profile ?? "local_trusted",
    allowedProfiles: p.allowed_profiles ?? ["local_trusted"],
    requireHardened: p.require_hardened ?? false,
    externalProvider: p.external_provider_allowed ?? false,
    allowedProviders: (p.allowed_providers ?? []).join(", "),
    egress: (p.build_egress_allowlist ?? []).join("\n"),
    captureOrigins: (p.capture_origin_allowlist ?? []).join("\n"),
    allowPrivateExport: p.allow_private_source_export ?? false,
    maxConcurrent: p.max_concurrent_runs ?? 2,
    retention: {
      restricted: p.retention?.restricted_days ?? 7,
      sanitized: p.retention?.sanitized_days ?? 30,
      metadata: p.retention?.metadata_days ?? 90,
    },
    limits: {
      cpu: p.limits?.cpu_cores ?? 2,
      memory: p.limits?.memory_mib ?? 4096,
      disk: p.limits?.disk_mib ?? 10240,
      pids: p.limits?.pids ?? 512,
      ttl: p.limits?.ttl_seconds ?? 3600,
    },
    uploads: { maxFile: p.uploads?.max_file_mib ?? 100, maxCase: p.uploads?.max_case_mib ?? 500 },
    budgets: {
      wall: p.budgets?.wall_seconds ?? 1800,
      candidates: p.budgets?.max_candidates ?? 100,
      llm: p.budgets?.max_llm_calls ?? 20,
      tokens: p.budgets?.max_tokens ?? 100_000,
    },
  };
}

/** Merges the edited fields over the current policy so fields the UI does not show are preserved. */
export function toPolicy(form: PolicyForm, current: ProjectPolicy): ProjectPolicy {
  return {
    ...current,
    default_profile: form.defaultProfile,
    allowed_profiles: form.allowedProfiles.includes(form.defaultProfile)
      ? form.allowedProfiles
      : [...form.allowedProfiles, form.defaultProfile],
    require_hardened: form.requireHardened,
    external_provider_allowed: form.externalProvider,
    allowed_providers: splitList(form.allowedProviders, /,/),
    build_egress_allowlist: splitList(form.egress, /\n/),
    capture_origin_allowlist: splitList(form.captureOrigins, /\n/),
    allow_private_source_export: form.allowPrivateExport,
    max_concurrent_runs: form.maxConcurrent,
    retention: {
      ...current.retention,
      restricted_days: form.retention.restricted,
      sanitized_days: form.retention.sanitized,
      metadata_days: form.retention.metadata,
    },
    limits: {
      ...current.limits,
      cpu_cores: form.limits.cpu,
      memory_mib: form.limits.memory,
      disk_mib: form.limits.disk,
      pids: form.limits.pids,
      ttl_seconds: form.limits.ttl,
    },
    uploads: { ...current.uploads, max_file_mib: form.uploads.maxFile, max_case_mib: form.uploads.maxCase },
    budgets: {
      ...current.budgets,
      wall_seconds: form.budgets.wall,
      max_candidates: form.budgets.candidates,
      max_llm_calls: form.budgets.llm,
      max_tokens: form.budgets.tokens,
    },
  };
}

function NumberField({ label, value, onChange, min = 0, max }: { label: string; value: number; onChange: (n: number) => void; min?: number; max?: number }) {
  return <TextField label={label} type="number" min={min} max={max} value={value} onChange={(e) => onChange(Number(e.target.value))} />;
}

function PolicyEditor({ project, readOnly, onSaved }: { project: ProjectOut; readOnly: boolean; onSaved: (p: ProjectOut) => void }) {
  const { t, tEnum } = useI18n();
  const [form, setForm] = useState<PolicyForm>(() => toForm(project));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [saved, setSaved] = useState<number | null>(null);
  const set = <K extends keyof PolicyForm>(key: K, value: PolicyForm[K]) => setForm((prev) => ({ ...prev, [key]: value }));
  const conflict = error instanceof ApiError && (error.status === 409 || error.status === 412);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    setSaved(null);
    try {
      const updated = await api.patchProject(
        project.id,
        { name: form.name.trim() !== project.name ? form.name.trim() : null, policy: toPolicy(form, project.policy ?? {}) },
        project.version,
      );
      setSaved(updated.version);
      onSaved(updated);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} className="space-y-5">
      <fieldset disabled={readOnly || busy} className="space-y-5">
        <Panel headingLevel={3} title={t("settings.general")}>
          <TextField label={t("projects.name")} required maxLength={120} value={form.name} onChange={(e) => set("name", e.target.value)} />
        </Panel>
        <Panel headingLevel={3} title={t("settings.policy")}>
          <div className="space-y-4">
            <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
              <SelectField
                label={t("policy.defaultProfile")}
                value={form.defaultProfile}
                onChange={(e) => set("defaultProfile", e.target.value as RunProfile)}
                options={PROFILES.map((p) => ({ value: p, label: tEnum("profile", p) }))}
              />
              <NumberField label={t("policy.maxConcurrent")} min={1} max={64} value={form.maxConcurrent} onChange={(n) => set("maxConcurrent", n)} />
            </div>
            <CheckboxGroup
              legend={t("policy.allowedProfiles")}
              options={PROFILES.map((p) => ({ value: p, label: tEnum("profile", p) }))}
              value={form.allowedProfiles}
              onChange={(next) => set("allowedProfiles", next)}
            />
            <CheckboxField label={t("policy.requireHardened")} checked={form.requireHardened} onChange={(e) => set("requireHardened", e.target.checked)} />
            <CheckboxField label={t("policy.externalProvider")} checked={form.externalProvider} onChange={(e) => set("externalProvider", e.target.checked)} />
            <TextField
              label={t("policy.allowedProviders")}
              value={form.allowedProviders}
              disabled={!form.externalProvider}
              onChange={(e) => set("allowedProviders", e.target.value)}
            />
            <CheckboxField label={t("policy.allowPrivateExport")} checked={form.allowPrivateExport} onChange={(e) => set("allowPrivateExport", e.target.checked)} />
            <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
              <TextField label={t("policy.egressAllowlist")} multiline rows={3} value={form.egress} onChange={(e) => set("egress", e.target.value)} />
              <TextField
                label={t("policy.captureOrigins")}
                multiline
                rows={3}
                value={form.captureOrigins}
                onChange={(e) => set("captureOrigins", e.target.value)}
              />
            </div>
            <fieldset className="grid grid-cols-1 gap-3 md:grid-cols-4">
              <legend className="mb-1 text-sm font-medium">{t("wizard.budgets")}</legend>
              <NumberField label={t("wizard.wallSeconds")} min={10} value={form.budgets.wall} onChange={(n) => set("budgets", { ...form.budgets, wall: n })} />
              <NumberField label={t("wizard.maxCandidates")} value={form.budgets.candidates} onChange={(n) => set("budgets", { ...form.budgets, candidates: n })} />
              <NumberField label={t("wizard.maxLlmCalls")} value={form.budgets.llm} onChange={(n) => set("budgets", { ...form.budgets, llm: n })} />
              <NumberField label={t("wizard.maxTokens")} value={form.budgets.tokens} onChange={(n) => set("budgets", { ...form.budgets, tokens: n })} />
            </fieldset>
            <fieldset className="grid grid-cols-1 gap-3 md:grid-cols-3">
              <legend className="mb-1 text-sm font-medium">{t("policy.retention")}</legend>
              <NumberField label={t("policy.retentionRestricted")} min={1} value={form.retention.restricted} onChange={(n) => set("retention", { ...form.retention, restricted: n })} />
              <NumberField label={t("policy.retentionSanitized")} min={1} value={form.retention.sanitized} onChange={(n) => set("retention", { ...form.retention, sanitized: n })} />
              <NumberField label={t("policy.retentionMetadata")} min={1} value={form.retention.metadata} onChange={(n) => set("retention", { ...form.retention, metadata: n })} />
            </fieldset>
            <fieldset className="grid grid-cols-1 gap-3 md:grid-cols-5">
              <legend className="mb-1 text-sm font-medium">{t("policy.limits")}</legend>
              <NumberField label={t("policy.cpu")} min={1} value={form.limits.cpu} onChange={(n) => set("limits", { ...form.limits, cpu: n })} />
              <NumberField label={t("policy.memory")} min={64} value={form.limits.memory} onChange={(n) => set("limits", { ...form.limits, memory: n })} />
              <NumberField label={t("policy.disk")} min={64} value={form.limits.disk} onChange={(n) => set("limits", { ...form.limits, disk: n })} />
              <NumberField label={t("policy.pids")} min={16} value={form.limits.pids} onChange={(n) => set("limits", { ...form.limits, pids: n })} />
              <NumberField label={t("policy.ttl")} min={60} value={form.limits.ttl} onChange={(n) => set("limits", { ...form.limits, ttl: n })} />
            </fieldset>
            <fieldset className="grid grid-cols-1 gap-3 md:grid-cols-2">
              <legend className="mb-1 text-sm font-medium">{t("policy.uploads")}</legend>
              <NumberField label={t("policy.maxFile")} min={1} value={form.uploads.maxFile} onChange={(n) => set("uploads", { ...form.uploads, maxFile: n })} />
              <NumberField label={t("policy.maxCase")} min={1} value={form.uploads.maxCase} onChange={(n) => set("uploads", { ...form.uploads, maxCase: n })} />
            </fieldset>
          </div>
        </Panel>
      </fieldset>
      {!readOnly ? (
        <div className="flex flex-wrap items-center gap-3">
          <Button type="submit" variant="primary" busy={busy} disabled={busy || !form.name.trim() || form.allowedProfiles.length === 0}>
            {busy ? t("common.saving") : t("common.save")}
          </Button>
          {saved !== null ? (
            <Notice tone="ok" live>
              {t("settings.saved", { version: saved })}
            </Notice>
          ) : null}
        </div>
      ) : null}
      {conflict ? <Notice tone="warn" live>{t("settings.conflict")}</Notice> : error ? <ErrorView error={error} /> : null}
    </form>
  );
}

function Members({ projectId, admin }: { projectId: string; admin: boolean }) {
  const { t, tEnum } = useI18n();
  const members = usePaged(`members:${projectId}`, (cursor, signal) => api.listMembers(projectId, { cursor, signal }));
  const [principal, setPrincipal] = useState("");
  const [role, setRole] = useState<Role>("developer");
  const [scopes, setScopes] = useState<Scope[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [status, setStatus] = useState<string | null>(null);

  const save = async (event: FormEvent) => {
    event.preventDefault();
    if (!principal.trim()) return;
    setBusy(true);
    setError(null);
    setStatus(null);
    try {
      await api.setMember(projectId, { principal_id: principal.trim(), role, additional_scopes: scopes });
      setPrincipal("");
      setScopes([]);
      setStatus(t("members.saved"));
      members.reload();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  const remove = async (principalId: string) => {
    setError(null);
    setStatus(null);
    try {
      await api.removeMember(projectId, principalId);
      setStatus(t("members.removed"));
      members.setItems((items) => items.filter((m) => m.principal_id !== principalId));
    } catch (err) {
      setError(err);
    }
  };

  return (
    <Panel headingLevel={3} title={t("members.title")}>
      {members.loading && members.items.length === 0 ? <Loading /> : null}
      {members.error ? <ErrorView error={members.error} onRetry={members.reload} /> : null}
      {!members.loading && !members.error && members.items.length === 0 ? <EmptyState>{t("members.empty")}</EmptyState> : null}
      {members.items.length > 0 ? (
        <DataTable
          caption={t("members.title")}
          captionHidden
          headers={[t("common.name"), t("members.principal"), t("common.role"), t("members.scopes"), ...(admin ? [t("common.actions")] : [])]}
        >
          {members.items.map((m) => (
            <tr key={m.principal_id}>
              <Td>{m.display_name ?? "—"}</Td>
              <Td>
                <ShortId value={m.principal_id} length={16} />
              </Td>
              <Td>{tEnum("role", m.role)}</Td>
              <Td className="text-xs">{(m.additional_scopes ?? []).join(", ") || "—"}</Td>
              {admin ? (
                <Td>
                  <Button
                    variant="ghost"
                    className="px-2 py-0.5 text-xs"
                    aria-label={t("members.remove", { name: m.display_name ?? m.principal_id })}
                    onClick={() => remove(m.principal_id)}
                  >
                    {t("common.remove")}
                  </Button>
                </Td>
              ) : null}
            </tr>
          ))}
        </DataTable>
      ) : null}
      <LoadMore hasMore={members.hasMore} loading={members.loading} onClick={members.loadMore} />
      {admin ? (
        <form onSubmit={save} className="mt-4 space-y-3 border-t border-line pt-4">
          <h4 className="text-sm font-medium">{t("members.add")}</h4>
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
            <TextField label={t("members.principal")} required value={principal} onChange={(e) => setPrincipal(e.target.value)} />
            <SelectField
              label={t("common.role")}
              value={role}
              onChange={(e) => setRole(e.target.value as Role)}
              options={ROLES.map((r) => ({ value: r, label: tEnum("role", r) }))}
            />
          </div>
          <CheckboxGroup legend={t("members.scopes")} options={SCOPES.map((s) => ({ value: s, label: s }))} value={scopes} onChange={setScopes} />
          <Button type="submit" busy={busy} disabled={busy || !principal.trim()}>
            {t("common.save")}
          </Button>
        </form>
      ) : null}
      {status ? (
        <div className="mt-3">
          <Notice tone="ok" live>
            {status}
          </Notice>
        </div>
      ) : null}
      {error ? (
        <div className="mt-3">
          <ErrorView error={error} />
        </div>
      ) : null}
    </Panel>
  );
}

function DeleteProject({ project }: { project: ProjectOut }) {
  const { t } = useI18n();
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [requested, setRequested] = useState<ApprovalOut | null | undefined>(undefined);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (confirm !== project.slug) return;
    setBusy(true);
    setError(null);
    try {
      setRequested((await api.deleteProject(project.id)) ?? null);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Panel headingLevel={3} title={t("settings.danger")}>
      <form onSubmit={submit} className="space-y-3">
        <p className="text-sm text-muted">{t("settings.deleteHelp")}</p>
        <TextField
          className="max-w-sm"
          label={t("settings.deleteConfirm", { slug: project.slug })}
          value={confirm}
          autoComplete="off"
          onChange={(e) => setConfirm(e.target.value)}
        />
        <Button type="submit" variant="danger" busy={busy} disabled={busy || confirm !== project.slug || requested !== undefined}>
          {t("settings.deleteProject")}
        </Button>
        {requested !== undefined ? (
          <Notice tone="warn" live>
            {t("settings.deleteRequested")}{" "}
            {requested?.id ? <AppLink href={approvalHref(requested.id)}>{t("error.reviewApproval")}</AppLink> : null}
          </Notice>
        ) : null}
        {error ? <ErrorView error={error} /> : null}
      </form>
    </Panel>
  );
}

export function ProjectSettings() {
  const { t } = useI18n();
  const { project, setProject } = useProject();
  const admin = can(project.my_role, "project:admin");
  return (
    <div className="space-y-4">
      <PageHeader level={2} title={t("settings.title")} />
      {!admin ? <Notice tone="neutral">{t("settings.readOnly")}</Notice> : null}
      <PolicyEditor project={project} readOnly={!admin} onSaved={setProject} />
      <Members projectId={project.id} admin={admin} />
      {admin ? <DeleteProject project={project} /> : null}
    </div>
  );
}
