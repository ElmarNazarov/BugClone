// SPDX-License-Identifier: Apache-2.0
"use client";

import { useRouter } from "next/navigation";
import { useEffect, useRef, useState, type FormEvent } from "react";

import { ConfirmAction } from "@/components/confirm-action";
import { ErrorView } from "@/components/error-view";
import { AppLink } from "@/components/link";
import {
  Badge,
  Button,
  CheckboxField,
  DataTable,
  EmptyState,
  EnumBadge,
  FilterBar,
  JsonView,
  LiveStatus,
  LoadMore,
  Loading,
  Mono,
  Notice,
  PageHeader,
  Panel,
  SelectField,
  ShortId,
  Td,
  TextField,
} from "@/components/ui";
import { ApprovalReview, approvalHref } from "@/features/approvals/approval-review";
import { caseHref } from "@/features/cases/case-list";
import { runHref } from "@/features/cases/case-runs";
import { useProject } from "@/features/projects/project-context";
import { useI18n } from "@/i18n/provider";
import { newIdempotencyKey } from "@/lib/api/client";
import { api } from "@/lib/api/endpoints";
import {
  INTEGRATION_PROVIDERS,
  PUBLICATION_STATUSES,
  RUN_TERMINAL_STATUSES,
  SECRET_REF_PATTERN,
  type ApprovalOut,
  type IntegrationOut,
  type IntegrationProvider,
  type IntegrationTestOut,
  type PublishTarget,
} from "@/lib/api/types";
import { usePaged, useResource } from "@/lib/hooks/use-resource";
import { can } from "@/lib/permissions";

type Translate = ReturnType<typeof useI18n>["t"];

/** Non-secret settings templates (synthetic placeholders) matching bugclone_integrations.settings. */
export const SETTINGS_TEMPLATES: Record<IntegrationProvider, Record<string, unknown>> = {
  github: { api_url: "https://api.github.com", repositories: ["acme/shop"], webhook_labels: ["bugclone"], import_comments: false },
  gitlab: { api_url: "https://gitlab.com/api/v4", auth_scheme: "private-token", projects: ["acme/shop"] },
  jira: { site_url: "https://acme.atlassian.net", auth_scheme: "basic", email: "bot@example.test", projects: ["SHOP"] },
  linear: { teams: ["ENG"] },
  slack: { mode: "incoming_webhook", channels: [] },
  sentry: { organization: "acme", projects: ["shop-web"] },
  jaeger: { base_url: "https://jaeger.example.test", auth_scheme: "none" },
  tempo: { base_url: "https://tempo.example.test", auth_scheme: "none" },
  otlp: { max_spans: 20000 },
};

/** Providers that receive signed webhooks (FP-22, FT-17). */
const WEBHOOK_PROVIDERS: ReadonlySet<IntegrationProvider> = new Set(["github", "gitlab", "jira", "linear", "slack", "sentry"]);
/** OTLP import is file based: no credential at all. */
const SECRETLESS: ReadonlySet<IntegrationProvider> = new Set(["otlp"]);

/** Typical shapes of pasted credentials (GitHub/GitLab/Slack/Linear/JWT/PEM); the API rejects them too. */
const SECRET_SHAPES: readonly RegExp[] = [
  /^(gh[pousr]_|github_pat_)/i,
  /^glpat-/i,
  /^xox[abprs]-/i,
  /^lin_(api|oauth)_/i,
  /^eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\./,
  /-----BEGIN [A-Z ]*PRIVATE KEY-----/,
  /^https:\/\/hooks\.slack\.com\//i,
];

/** A reference such as `env:GITHUB_TOKEN`; never a token value. Returns an error message or null. */
export function secretRefError(value: string, t: Translate, required: boolean): string | null {
  const ref = value.trim();
  if (!ref) return required ? t("integrations.err.secretRequired") : null;
  if (SECRET_SHAPES.some((re) => re.test(ref))) return t("integrations.err.secretPasted");
  if (!SECRET_REF_PATTERN.test(ref)) return t("integrations.err.secretRef");
  return null;
}

export function parseSettings(text: string, t: Translate): { value: Record<string, unknown> | null; error: string | null } {
  if (!text.trim()) return { value: {}, error: null };
  try {
    const parsed: unknown = JSON.parse(text);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return { value: null, error: t("integrations.err.settingsObject") };
    return { value: parsed as Record<string, unknown>, error: null };
  } catch {
    return { value: null, error: t("integrations.err.settingsJson") };
  }
}

function TestResult({ result }: { result: IntegrationTestOut }) {
  const { t } = useI18n();
  return (
    <Notice tone={result.ok ? "ok" : "danger"} title={result.ok ? t("integrations.testOk") : t("integrations.testFailed")} live>
      <p>{result.detail}</p>
      {(result.scopes ?? []).length > 0 ? (
        <p className="mt-1 text-xs">
          {t("integrations.scopes")}: {(result.scopes ?? []).join(", ")}
        </p>
      ) : null}
    </Notice>
  );
}

function IntegrationRowActions({
  integration,
  admin,
  onEdit,
  onDeleted,
}: {
  integration: IntegrationOut;
  admin: boolean;
  onEdit: (provider: string) => void;
  onDeleted: () => void;
}) {
  const { t, tEnum } = useI18n();
  const { project } = useProject();
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<IntegrationTestOut | null>(null);
  const [error, setError] = useState<unknown>(null);
  if (!admin) return <span className="text-xs text-muted">—</span>;
  const name = tEnum("provider", integration.provider);
  const test = async () => {
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      setResult(await api.testIntegration(project.id, integration.provider));
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap gap-2">
        <Button className="px-2 py-0.5 text-xs" onClick={() => onEdit(integration.provider)} aria-label={t("integrations.editNamed", { name })}>
          {t("common.edit")}
        </Button>
        <Button
          className="px-2 py-0.5 text-xs"
          onClick={test}
          busy={busy}
          disabled={busy}
          aria-label={t("integrations.testNamed", { name })}
        >
          {t("integrations.test")}
        </Button>
      </div>
      <ConfirmAction
        label={t("integrations.remove")}
        confirmText={t("integrations.removeConfirm", { name })}
        confirmLabel={t("integrations.removeConfirmButton")}
        onConfirm={async () => {
          await api.deleteIntegration(project.id, integration.provider);
          onDeleted();
        }}
      />
      {result ? <TestResult result={result} /> : null}
      {error ? <ErrorView error={error} /> : null}
    </div>
  );
}

function IntegrationsTable({
  integrations,
  admin,
  onEdit,
  onChanged,
}: {
  integrations: IntegrationOut[];
  admin: boolean;
  onEdit: (provider: string) => void;
  onChanged: () => void;
}) {
  const { t, tEnum } = useI18n();
  return (
    <DataTable
      caption={t("integrations.configured")}
      captionHidden
      headers={[t("integrations.provider"), t("common.status"), t("integrations.secret"), t("integrations.lastTest"), t("integrations.settings"), t("common.actions")]}
    >
      {integrations.map((integration) => (
        <tr key={integration.provider}>
          <Td className="font-medium">{tEnum("provider", integration.provider)}</Td>
          <Td>
            {integration.enabled ? <Badge tone="ok">{t("integrations.enabled")}</Badge> : <Badge tone="neutral">{t("integrations.disabled")}</Badge>}
          </Td>
          <Td className="text-xs">{integration.has_secret ? t("integrations.secretSet") : t("integrations.secretMissing")}</Td>
          <Td className="text-xs">
            {integration.last_test_ok === true ? (
              <Badge tone="ok">{t("integrations.testOk")}</Badge>
            ) : integration.last_test_ok === false ? (
              <Badge tone="danger">{t("integrations.testFailed")}</Badge>
            ) : (
              <span className="text-muted">{t("integrations.neverTested")}</span>
            )}
            {integration.live_verified ? <span className="mt-1 block text-muted">{t("integrations.liveVerified")}</span> : null}
          </Td>
          <Td>{integration.settings && Object.keys(integration.settings).length > 0 ? <JsonView value={integration.settings} label={t("integrations.settings")} /> : "—"}</Td>
          <Td>
            <IntegrationRowActions integration={integration} admin={admin} onEdit={onEdit} onDeleted={onChanged} />
          </Td>
        </tr>
      ))}
    </DataTable>
  );
}

/** Owner-only configuration: secret references only, never secret values (FP-21, FP-22, §10). */
function ConfigureIntegration({
  existing,
  provider,
  onProviderChange,
  onSaved,
  focusOnMount,
}: {
  existing: IntegrationOut[];
  provider: IntegrationProvider;
  onProviderChange: (provider: IntegrationProvider) => void;
  onSaved: () => void;
  focusOnMount: boolean;
}) {
  const { t, tEnum } = useI18n();
  const { project } = useProject();
  const current = existing.find((i) => i.provider === provider);
  const [form, setForm] = useState(() => ({
    enabled: current?.enabled ?? true,
    secretRef: "",
    webhookRef: "",
    settings: JSON.stringify(current?.settings && Object.keys(current.settings).length > 0 ? current.settings : SETTINGS_TEMPLATES[provider], null, 2),
  }));
  useEffect(() => {
    // "Edit" on a row re-mounts this form for that provider: move focus into it (keyboard-first)
    if (focusOnMount) document.getElementById("configure-integration")?.querySelector<HTMLElement>("select")?.focus();
  }, [focusOnMount]);
  const [errors, setErrors] = useState<Partial<Record<"secretRef" | "webhookRef" | "settings", string>>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [saved, setSaved] = useState<IntegrationOut | null>(null);
  const needsSecret = !SECRETLESS.has(provider);
  const secretRequired = needsSecret && !current?.has_secret;

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const settings = parseSettings(form.settings, t);
    const found = {
      secretRef: needsSecret ? secretRefError(form.secretRef, t, secretRequired) : null,
      webhookRef: WEBHOOK_PROVIDERS.has(provider) ? secretRefError(form.webhookRef, t, false) : null,
      settings: settings.error,
    };
    const filtered = Object.fromEntries(Object.entries(found).filter(([, v]) => v)) as typeof errors;
    setErrors(filtered);
    if (Object.keys(filtered).length > 0 || !settings.value) return;
    setBusy(true);
    setError(null);
    setSaved(null);
    try {
      const result = await api.configureIntegration(project.id, provider, {
        enabled: form.enabled,
        secret_ref: needsSecret && form.secretRef.trim() ? form.secretRef.trim() : null,
        webhook_secret_ref: WEBHOOK_PROVIDERS.has(provider) && form.webhookRef.trim() ? form.webhookRef.trim() : null,
        settings: settings.value,
      });
      setSaved(result);
      setForm((prev) => ({ ...prev, secretRef: "", webhookRef: "" }));
      onSaved();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} className="space-y-3" noValidate id="configure-integration">
      <Notice tone="neutral">{t("integrations.secretPolicy")}</Notice>
      <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
        <SelectField
          label={t("integrations.provider")}
          value={provider}
          onChange={(e) => onProviderChange(e.target.value as IntegrationProvider)}
          options={INTEGRATION_PROVIDERS.map((p) => ({ value: p, label: tEnum("provider", p) }))}
        />
        <CheckboxField
          className="self-end"
          label={t("integrations.enabledLabel")}
          checked={form.enabled}
          onChange={(e) => setForm((prev) => ({ ...prev, enabled: e.target.checked }))}
        />
        {needsSecret ? (
          <TextField
            label={t("integrations.secretRef")}
            help={current?.has_secret ? t("integrations.secretRefKeep") : t("integrations.secretRefHelp")}
            required={secretRequired}
            autoComplete="off"
            spellCheck={false}
            placeholder="env:BUGCLONE_GITHUB_TOKEN"
            value={form.secretRef}
            error={errors.secretRef}
            onChange={(e) => setForm((prev) => ({ ...prev, secretRef: e.target.value }))}
          />
        ) : (
          <p className="self-end text-sm text-muted">{t("integrations.noSecretNeeded")}</p>
        )}
        {WEBHOOK_PROVIDERS.has(provider) ? (
          <TextField
            label={t("integrations.webhookRef")}
            help={t("integrations.webhookRefHelp")}
            autoComplete="off"
            spellCheck={false}
            placeholder="keyring:bugclone-github-webhook"
            value={form.webhookRef}
            error={errors.webhookRef}
            onChange={(e) => setForm((prev) => ({ ...prev, webhookRef: e.target.value }))}
          />
        ) : null}
      </div>
      <TextField
        label={t("integrations.settingsJson")}
        help={t("integrations.settingsHelp")}
        multiline
        rows={6}
        className="font-mono"
        spellCheck={false}
        value={form.settings}
        error={errors.settings}
        onChange={(e) => setForm((prev) => ({ ...prev, settings: e.target.value }))}
      />
      <div className="flex flex-wrap gap-2">
        <Button type="submit" variant="primary" busy={busy} disabled={busy}>
          {t("integrations.save")}
        </Button>
        <Button onClick={() => setForm((prev) => ({ ...prev, settings: JSON.stringify(SETTINGS_TEMPLATES[provider], null, 2) }))}>
          {t("integrations.useTemplate")}
        </Button>
      </div>
      {saved ? (
        <Notice tone="ok" live>
          {t("integrations.saved", { name: tEnum("provider", saved.provider) })}
        </Notice>
      ) : null}
      {error ? <ErrorView error={error} /> : null}
    </form>
  );
}

/** Import one GitHub issue as a new case (FP-21). */
function ImportGithubIssue() {
  const { t } = useI18n();
  const { project } = useProject();
  const router = useRouter();
  const [repo, setRepo] = useState("");
  const [issue, setIssue] = useState("");
  const [errors, setErrors] = useState<{ repo?: string; issue?: string }>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const keyRef = useRef<string | null>(null);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const number = Number(issue);
    const found = {
      ...(/^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(repo.trim()) ? {} : { repo: t("fix.err.repo") }),
      ...(Number.isInteger(number) && number > 0 ? {} : { issue: t("integrations.err.issueNumber") }),
    };
    setErrors(found);
    if (Object.keys(found).length > 0) return;
    keyRef.current ??= newIdempotencyKey();
    setBusy(true);
    setError(null);
    try {
      const created = await api.importGithubIssue({ project_id: project.id, repo: repo.trim(), issue_number: number, idempotency_key: keyRef.current });
      keyRef.current = null;
      router.push(caseHref(created.id));
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };
  return (
    <form onSubmit={submit} className="space-y-3" noValidate>
      <p className="text-sm text-muted">{t("integrations.importHelp")}</p>
      <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
        <TextField
          label={t("fix.repo")}
          required
          value={repo}
          error={errors.repo}
          onChange={(e) => {
            keyRef.current = null;
            setRepo(e.target.value);
          }}
        />
        <TextField
          label={t("integrations.issueNumber")}
          required
          inputMode="numeric"
          value={issue}
          error={errors.issue}
          onChange={(e) => {
            keyRef.current = null;
            setIssue(e.target.value);
          }}
        />
      </div>
      <Button type="submit" variant="primary" busy={busy} disabled={busy}>
        {t("integrations.import")}
      </Button>
      {error ? <ErrorView error={error} /> : null}
    </form>
  );
}

type TargetKind = NonNullable<PublishTarget["kind"]>;

const TARGETS_BY_PROVIDER: Record<string, TargetKind[]> = {
  github: ["issue_comment", "check_run"],
  gitlab: ["issue_comment"],
  jira: ["issue_comment"],
  linear: ["issue_comment"],
  slack: ["chat_message"],
};

export interface PublishDraft {
  provider: string;
  kind: TargetKind;
  container: string;
  item: string;
  repo: string;
  headSha: string;
  name: string;
  conclusion: "success" | "failure" | "neutral" | "action_required" | "skipped";
  detailsUrl: string;
  channel: string;
}

/** Builds the discriminated publish target, applying the same rules as the API (FP-21, FP-22). */
export function buildPublishTarget(draft: PublishDraft, t: Translate): { target: PublishTarget | null; errors: Record<string, string> } {
  const errors: Record<string, string> = {};
  const repoRe = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;
  if (draft.kind === "issue_comment") {
    const provider = draft.provider as "github" | "gitlab" | "jira" | "linear";
    const item = draft.item.trim();
    const container = draft.container.trim();
    if (provider === "github" || provider === "gitlab") {
      if (provider === "github" ? !repoRe.test(container) : !/^[A-Za-z0-9_.-]+(\/[A-Za-z0-9_.-]+)+$/.test(container)) errors.container = t("integrations.err.container");
      if (!/^[1-9]\d*$/.test(item)) errors.item = t("integrations.err.issueNumber");
    } else if (provider === "jira" ? !/^[A-Z][A-Z0-9_]+-\d+$/.test(item) : !/^[A-Z][A-Z0-9]*-\d+$/.test(item)) {
      errors.item = t("integrations.err.issueKey");
    }
    if (Object.keys(errors).length > 0) return { target: null, errors };
    return { target: { kind: "issue_comment", provider, container: provider === "github" || provider === "gitlab" ? container : null, item }, errors };
  }
  if (draft.kind === "check_run") {
    if (!repoRe.test(draft.repo.trim())) errors.repo = t("fix.err.repo");
    if (!/^[0-9a-f]{40}$/.test(draft.headSha.trim())) errors.headSha = t("integrations.err.sha");
    if (!draft.name.trim() || draft.name.length > 100) errors.name = t("integrations.err.checkName");
    const url = draft.detailsUrl.trim();
    if (url && (!/^https?:\/\/[^\s/?#@]+(\/[^\s?#]*)?$/.test(url))) errors.detailsUrl = t("integrations.err.detailsUrl");
    if (Object.keys(errors).length > 0) return { target: null, errors };
    return {
      target: {
        kind: "check_run",
        provider: "github",
        repo: draft.repo.trim(),
        head_sha: draft.headSha.trim(),
        name: draft.name.trim(),
        conclusion: draft.conclusion,
        details_url: url || null,
      },
      errors,
    };
  }
  const channel = draft.channel.trim();
  if (channel && !/^[A-Z0-9]{6,20}$/.test(channel)) errors.channel = t("integrations.err.channel");
  if (Object.keys(errors).length > 0) return { target: null, errors };
  return { target: { kind: "chat_message", provider: "slack", channel: channel || null }, errors };
}

/** Publish the sanitized report of a terminal run; it leaves BugClone only after approval (PUBLISH_ISSUE). */
function PublishReport({ configured }: { configured: IntegrationOut[] }) {
  const { t, tEnum } = useI18n();
  const { project } = useProject();
  const publishable = configured.filter((i) => i.enabled && TARGETS_BY_PROVIDER[i.provider]);
  const runs = usePaged(`project-runs-terminal:${project.id}`, (cursor, signal) => api.listProjectRuns(project.id, { cursor, signal, limit: 50 }));
  const terminal = runs.items.filter((run) => RUN_TERMINAL_STATUSES.has(run.status));
  const [draft, setDraft] = useState<PublishDraft>({
    provider: publishable[0]?.provider ?? "",
    kind: TARGETS_BY_PROVIDER[publishable[0]?.provider ?? ""]?.[0] ?? "issue_comment",
    container: "",
    item: "",
    repo: "",
    headSha: "",
    name: "BugClone",
    conclusion: "neutral",
    detailsUrl: "",
    channel: "",
  });
  const [runId, setRunId] = useState("");
  const [capsuleId, setCapsuleId] = useState("");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [approval, setApproval] = useState<ApprovalOut | null>(null);
  const keyRef = useRef<string | null>(null);
  const update = (patch: Partial<PublishDraft>) => {
    keyRef.current = null;
    setDraft((prev) => ({ ...prev, ...patch }));
  };
  const selectedRun = runId || terminal[0]?.id || "";

  if (publishable.length === 0) return <Notice tone="neutral">{t("integrations.noPublisher")}</Notice>;
  if (approval) {
    return (
      <div className="space-y-3">
        <Notice tone="info" live>
          {t("integrations.publishApprovalRequested")}
        </Notice>
        <ApprovalReview approvalId={approval.id} showPlan={false} headingLevel={3} />
        <Button onClick={() => setApproval(null)}>{t("integrations.publishAnother")}</Button>
      </div>
    );
  }

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const { target, errors: found } = buildPublishTarget(draft, t);
    if (!selectedRun) found.run = t("integrations.err.run");
    setErrors(found);
    if (!target || Object.keys(found).length > 0) return;
    keyRef.current ??= newIdempotencyKey();
    setBusy(true);
    setError(null);
    try {
      setApproval(
        await api.publishReport(project.id, draft.provider, {
          run_id: selectedRun,
          target,
          capsule_id: capsuleId.trim() || null,
          idempotency_key: keyRef.current,
        }),
      );
      keyRef.current = null;
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  const kinds = TARGETS_BY_PROVIDER[draft.provider] ?? [];
  return (
    <form onSubmit={submit} className="space-y-3" noValidate>
      <p className="text-sm text-muted">{t("integrations.publishHelp")}</p>
      <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
        <SelectField
          label={t("integrations.provider")}
          value={draft.provider}
          onChange={(e) => update({ provider: e.target.value, kind: TARGETS_BY_PROVIDER[e.target.value]?.[0] ?? "issue_comment" })}
          options={publishable.map((i) => ({ value: i.provider, label: tEnum("provider", i.provider) }))}
        />
        <SelectField
          label={t("integrations.targetKind")}
          value={draft.kind}
          onChange={(e) => update({ kind: e.target.value as TargetKind })}
          options={kinds.map((k) => ({ value: k, label: tEnum("publishKind", k) }))}
        />
        {terminal.length > 0 ? (
          <SelectField
            label={t("fix.run")}
            value={selectedRun}
            error={errors.run}
            onChange={(e) => {
              keyRef.current = null;
              setRunId(e.target.value);
            }}
            options={terminal.map((run) => ({ value: run.id, label: `${run.id} · ${tEnum("runStatus", run.status)} · ${tEnum("verdict", run.verdict ?? null)}` }))}
          />
        ) : (
          <TextField
            label={t("fix.run")}
            help={t("integrations.runHelp")}
            required
            value={runId}
            error={errors.run}
            onChange={(e) => {
              keyRef.current = null;
              setRunId(e.target.value);
            }}
          />
        )}
      </div>
      {draft.kind === "issue_comment" ? (
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
          {draft.provider === "github" || draft.provider === "gitlab" ? (
            <TextField
              label={draft.provider === "github" ? t("fix.repo") : t("integrations.gitlabProject")}
              required
              value={draft.container}
              error={errors.container}
              onChange={(e) => update({ container: e.target.value })}
            />
          ) : null}
          <TextField
            label={draft.provider === "github" || draft.provider === "gitlab" ? t("integrations.issueNumber") : t("integrations.issueKey")}
            required
            value={draft.item}
            error={errors.item}
            onChange={(e) => update({ item: e.target.value })}
          />
        </div>
      ) : null}
      {draft.kind === "check_run" ? (
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
          <TextField label={t("fix.repo")} required value={draft.repo} error={errors.repo} onChange={(e) => update({ repo: e.target.value })} />
          <TextField label={t("integrations.headSha")} required spellCheck={false} value={draft.headSha} error={errors.headSha} onChange={(e) => update({ headSha: e.target.value })} />
          <TextField label={t("integrations.checkName")} maxLength={100} value={draft.name} error={errors.name} onChange={(e) => update({ name: e.target.value })} />
          <SelectField
            label={t("integrations.conclusion")}
            help={t("integrations.conclusionHelp")}
            value={draft.conclusion}
            onChange={(e) => update({ conclusion: e.target.value as PublishDraft["conclusion"] })}
            options={(["neutral", "success", "failure", "action_required", "skipped"] as const).map((c) => ({ value: c, label: tEnum("checkConclusion", c) }))}
          />
          <TextField label={t("integrations.detailsUrl")} type="url" value={draft.detailsUrl} error={errors.detailsUrl} onChange={(e) => update({ detailsUrl: e.target.value })} />
        </div>
      ) : null}
      {draft.kind === "chat_message" ? (
        <TextField label={t("integrations.channel")} help={t("integrations.channelHelp")} value={draft.channel} error={errors.channel} onChange={(e) => update({ channel: e.target.value })} />
      ) : null}
      <TextField label={t("integrations.capsule")} help={t("integrations.capsuleHelp")} value={capsuleId} onChange={(e) => setCapsuleId(e.target.value)} />
      <Button type="submit" variant="primary" busy={busy} disabled={busy}>
        {t("integrations.publish")}
      </Button>
      {error ? <ErrorView error={error} /> : null}
    </form>
  );
}

function Publications() {
  const { t, tEnum, formatDateTime } = useI18n();
  const { project } = useProject();
  const [status, setStatus] = useState("");
  const list = usePaged(`publications:${project.id}:${status}`, (cursor, signal) => api.listPublications(project.id, { cursor, signal, status }));
  return (
    <div className="space-y-3">
      <FilterBar legend={t("integrations.publicationFilters")} columns={2}>
        <SelectField
          label={t("integrations.filter.status")}
          value={status}
          onChange={(e) => setStatus(e.target.value)}
          options={[{ value: "", label: t("common.all") }, ...PUBLICATION_STATUSES.map((s) => ({ value: s, label: tEnum("publicationStatus", s) }))]}
        />
      </FilterBar>
      <LiveStatus message={list.loading ? t("common.loading") : t("integrations.publicationCount", { count: list.items.length })} />
      {list.error ? <ErrorView error={list.error} onRetry={list.reload} /> : null}
      {list.loading && list.items.length === 0 ? <Loading /> : null}
      {!list.loading && !list.error && list.items.length === 0 ? <EmptyState>{t("integrations.noPublications")}</EmptyState> : null}
      {list.items.length > 0 ? (
        <DataTable
          caption={t("integrations.publications")}
          captionHidden
          headers={[t("common.created"), t("integrations.provider"), t("integrations.targetKind"), t("integrations.destination"), t("common.status"), t("integrations.subject"), t("approval.title"), t("common.details")]}
        >
          {list.items.map((publication) => (
            <tr key={publication.id}>
              <Td className="whitespace-nowrap text-xs">{formatDateTime(publication.created_at)}</Td>
              <Td>{tEnum("provider", publication.provider)}</Td>
              <Td className="text-xs">{tEnum("publishKind", publication.kind)}</Td>
              <Td className="break-all text-xs">{publication.destination}</Td>
              <Td>
                <EnumBadge kind="publicationStatus" value={publication.status} />
                {publication.published_at ? <span className="mt-1 block text-xs text-muted">{formatDateTime(publication.published_at)}</span> : null}
              </Td>
              <Td className="text-xs">
                {publication.run_id ? (
                  <AppLink href={runHref(publication.run_id)}>
                    <ShortId value={publication.run_id} />
                  </AppLink>
                ) : publication.case_id ? (
                  <AppLink href={caseHref(publication.case_id)}>
                    <ShortId value={publication.case_id} />
                  </AppLink>
                ) : (
                  (publication.subject_ref ?? "—")
                )}
              </Td>
              <Td className="text-xs">
                {publication.approval_id ? (
                  <AppLink href={approvalHref(publication.approval_id)}>
                    <ShortId value={publication.approval_id} />
                  </AppLink>
                ) : (
                  "—"
                )}
                <span className="mt-1 block" title={publication.spec_hash}>
                  <Mono className="text-xs">{publication.spec_hash.slice(0, 12)}</Mono>
                </span>
              </Td>
              <Td className="text-xs">
                {publication.error ? <p className="text-danger-fg">{publication.error}</p> : null}
                {publication.receipt && Object.keys(publication.receipt).length > 0 ? <JsonView value={publication.receipt} label={t("integrations.receipt")} /> : null}
                {!publication.error && !publication.receipt ? "—" : null}
              </Td>
            </tr>
          ))}
        </DataTable>
      ) : null}
      <LoadMore hasMore={list.hasMore} loading={list.loading} onClick={list.loadMore} />
    </div>
  );
}

/** `/projects/{id}/integrations`: providers, GitHub import, approved publishing and publications. */
export function IntegrationsView() {
  const { t } = useI18n();
  const { project } = useProject();
  const admin = can(project.my_role, "project:admin");
  const requester = can(project.my_role, "integration:request");
  const list = useResource(`integrations:${project.id}`, (signal) => api.listIntegrations(project.id, { signal }));
  const [provider, setProvider] = useState<IntegrationProvider>("github");
  const [editCount, setEditCount] = useState(0);
  const configured = list.data ?? [];
  const loadedKey = list.data ? configured.map((i) => `${i.provider}:${i.enabled ? 1 : 0}`).join(",") : "loading";

  const edit = (name: string) => {
    if (!(INTEGRATION_PROVIDERS as readonly string[]).includes(name)) return;
    setProvider(name as IntegrationProvider);
    setEditCount((n) => n + 1);
  };

  return (
    <div className="space-y-4">
      <PageHeader level={2} title={t("integrations.title")} subtitle={t("integrations.subtitle")} />
      <Panel headingLevel={3} title={t("integrations.configured")} actions={<Button variant="ghost" onClick={list.reload}>{t("common.refresh")}</Button>}>
        {list.loading && !list.data ? <Loading /> : null}
        {list.error ? <ErrorView error={list.error} onRetry={list.reload} /> : null}
        {list.data && configured.length === 0 ? <EmptyState>{t("integrations.none")}</EmptyState> : null}
        {configured.length > 0 ? <IntegrationsTable integrations={configured} admin={admin} onEdit={edit} onChanged={list.reload} /> : null}
      </Panel>
      {admin ? (
        <Panel headingLevel={3} title={t("integrations.configure")}>
          <ConfigureIntegration
            key={`${provider}:${loadedKey}:${editCount}`}
            existing={configured}
            provider={provider}
            onProviderChange={setProvider}
            onSaved={list.reload}
            focusOnMount={editCount > 0}
          />
        </Panel>
      ) : null}
      {requester && can(project.my_role, "case:write") ? (
        <Panel headingLevel={3} title={t("integrations.importTitle")}>
          <ImportGithubIssue />
        </Panel>
      ) : null}
      {requester && list.data ? (
        <Panel headingLevel={3} title={t("integrations.publishTitle")}>
          <PublishReport key={loadedKey} configured={configured} />
        </Panel>
      ) : null}
      <Panel headingLevel={3} title={t("integrations.publications")}>
        <Publications />
      </Panel>
    </div>
  );
}
