// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState, type FormEvent } from "react";

import { ErrorView } from "@/components/error-view";
import { Badge, Button, DataTable, EmptyState, EnumBadge, KeyValues, Loading, Mono, Notice, PageHeader, Panel, SelectField, Td, TextField } from "@/components/ui";
import { ApprovalReview } from "@/features/approvals/approval-review";
import { useI18n } from "@/i18n/provider";
import { api } from "@/lib/api/endpoints";
import { type AdapterManifest, type AdapterValidationOut, type CapabilityReport } from "@/lib/api/types";
import { useResource } from "@/lib/hooks/use-resource";

/** Capability reports (component, level, remediation) as a table; shared by validation and capabilities. */
function ReportsTable({ reports, caption }: { reports: CapabilityReport[]; caption: string }) {
  const { t } = useI18n();
  return (
    <DataTable
      caption={caption}
      captionHidden
      headers={[t("capabilities.col.component"), t("capabilities.col.level"), t("common.version"), t("common.details"), t("capabilities.col.remediation")]}
    >
      {reports.map((c) => (
        <tr key={c.component}>
          <Td className="font-mono text-xs">{c.component}</Td>
          <Td>
            <EnumBadge kind="level" value={c.level} />
          </Td>
          <Td className="text-xs">{c.version ?? "—"}</Td>
          <Td className="text-xs">{c.detail || "—"}</Td>
          <Td className="text-xs">{c.remediation ?? "—"}</Td>
        </tr>
      ))}
    </DataTable>
  );
}

/** Trust decision for one manifest (FP-24, FT-18): verdict, exact problems and the INSTALL_ADAPTER approval. */
export function AdapterValidationResult({ result }: { result: AdapterValidationOut }) {
  const { t, tEnum } = useI18n();
  const level = result.level ?? "unsupported";
  const problems = result.problems ?? [];
  return (
    <div className="space-y-3">
      <Notice tone={level === "supported" ? "ok" : level === "blocked" || level === "unsupported" ? "danger" : "warn"} live>
        {t("adapters.validResult", { level: tEnum("level", level) })}
        {result.detail ? <p className="mt-1">{result.detail}</p> : null}
      </Notice>
      <KeyValues
        items={[
          [t("common.name"), <Mono key="n">{`${result.manifest.name}@${result.manifest.version ?? "?"}`}</Mono>],
          result.distribution
            ? [t("adapters.distribution"), <Mono key="d">{`${result.distribution}${result.distribution_version ? ` ${result.distribution_version}` : ""}`}</Mono>]
            : null,
          [t("adapters.trustVerdict"), result.trust_verdict ? <EnumBadge key="v" kind="trustVerdict" value={result.trust_verdict} /> : "—"],
          result.trust_reason ? [t("adapters.trustReason"), result.trust_reason] : null,
          [t("adapters.col.trusted"), result.manifest.trusted ? t("common.yes") : t("common.no")],
        ]}
      />
      {problems.length > 0 ? (
        <Notice tone="danger" title={t("adapters.problems")}>
          <ul className="list-disc pl-5">
            {problems.map((problem, index) => (
              <li key={index}>{problem}</li>
            ))}
          </ul>
        </Notice>
      ) : null}
      {(result.reports ?? []).length > 0 ? <ReportsTable reports={result.reports ?? []} caption={t("adapters.reports")} /> : null}
      {result.approval_id ? (
        <div className="space-y-2">
          <Notice tone="warn">{t("adapters.approvalNeeded")}</Notice>
          <ApprovalReview approvalId={result.approval_id} showPlan={false} headingLevel={3} />
        </div>
      ) : null}
    </div>
  );
}

const NO_PROJECT = "";

function AdapterValidate() {
  const { t } = useI18n();
  const projects = useResource("projects:adapter-validate", (signal) => api.listProjects({ signal, limit: 100 }));
  const owned = (projects.data?.items ?? []).filter((p) => p.my_role === "owner" || p.my_role === undefined || p.my_role === null);
  const [projectId, setProjectId] = useState<string | null>(null);
  const selectedProject = projectId ?? owned[0]?.id ?? NO_PROJECT;
  const [text, setText] = useState("");
  const [parseError, setParseError] = useState<string | undefined>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [result, setResult] = useState<AdapterValidationOut | null>(null);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    let manifest: AdapterManifest;
    try {
      const parsed: unknown = JSON.parse(text);
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error(t("adapters.objectExpected"));
      manifest = parsed as AdapterManifest;
    } catch (err) {
      setParseError(t("plan.invalidJson", { message: err instanceof Error ? err.message : String(err) }));
      return;
    }
    setParseError(undefined);
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      setResult(await api.validateAdapter(manifest, selectedProject || null));
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };
  return (
    <form onSubmit={submit} className="space-y-3">
      <p className="text-sm text-muted">{t("adapters.validateHelp")}</p>
      <SelectField
        label={t("adapters.project")}
        help={t("adapters.projectHelp")}
        value={selectedProject}
        onChange={(e) => setProjectId(e.target.value)}
        options={[...owned.map((p) => ({ value: p.id, label: p.name })), { value: NO_PROJECT, label: t("adapters.noProject") }]}
      />
      <TextField
        label={t("adapters.manifest")}
        multiline
        rows={8}
        className="font-mono"
        spellCheck={false}
        value={text}
        error={parseError}
        onChange={(e) => setText(e.target.value)}
      />
      <Button type="submit" busy={busy} disabled={busy || !text.trim()}>
        {t("adapters.validateButton")}
      </Button>
      {result ? <AdapterValidationResult result={result} /> : null}
      {error ? <ErrorView error={error} /> : null}
    </form>
  );
}

export function CapabilitiesView() {
  const { t } = useI18n();
  const caps = useResource("capabilities", (signal) => api.capabilities({ signal }));
  const adapters = useResource("adapters", (signal) => api.adapters({ signal }));
  return (
    <div className="space-y-5">
      <PageHeader
        title={t("capabilities.title")}
        subtitle={t("capabilities.subtitle")}
        meta={caps.data ? <Badge>{t("capabilities.toolVersion", { version: caps.data.tool_version })}</Badge> : null}
      />
      <Panel title={t("capabilities.components")}>
        {caps.loading && !caps.data ? <Loading /> : null}
        {caps.error ? <ErrorView error={caps.error} onRetry={caps.reload} /> : null}
        {caps.data && caps.data.components.length === 0 ? <EmptyState>{t("common.none")}</EmptyState> : null}
        {caps.data && caps.data.components.length > 0 ? (
          <ReportsTable reports={caps.data.components} caption={t("capabilities.components")} />
        ) : null}
      </Panel>
      <Panel title={t("adapters.title")}>
        {adapters.loading && !adapters.data ? <Loading /> : null}
        {adapters.error ? <ErrorView error={adapters.error} onRetry={adapters.reload} /> : null}
        {adapters.data && adapters.data.length === 0 ? <EmptyState>{t("adapters.empty")}</EmptyState> : null}
        {adapters.data && adapters.data.length > 0 ? (
          <DataTable
            caption={t("adapters.title")}
            captionHidden
            headers={[t("common.name"), t("common.kind"), t("common.version"), t("capabilities.col.level"), t("adapters.col.features"), t("adapters.col.trusted"), t("adapters.col.installed")]}
          >
            {adapters.data.map((a) => (
              <tr key={`${a.manifest.name}@${a.manifest.version}`}>
                <Td className="font-medium">
                  {a.manifest.name}
                  {a.manifest.description ? <div className="text-xs font-normal text-muted">{a.manifest.description}</div> : null}
                </Td>
                <Td>{a.manifest.kind}</Td>
                <Td className="font-mono text-xs">{a.manifest.version}</Td>
                <Td>
                  <EnumBadge kind="level" value={a.level ?? "unsupported"} />
                </Td>
                <Td className="max-w-xs text-xs">{(a.manifest.supported_features ?? []).join(", ") || "—"}</Td>
                <Td>{a.manifest.trusted ? t("common.yes") : t("common.no")}</Td>
                <Td>{a.installed === false ? t("common.no") : t("common.yes")}</Td>
              </tr>
            ))}
          </DataTable>
        ) : null}
      </Panel>
      <Panel title={t("adapters.validate")}>
        <AdapterValidate />
      </Panel>
    </div>
  );
}
