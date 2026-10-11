"use client";

import { useState, type FormEvent } from "react";

import { ErrorView } from "@/components/error-view";
import { Badge, Button, DataTable, EmptyState, EnumBadge, Loading, Notice, PageHeader, Panel, Td, TextField } from "@/components/ui";
import { useI18n } from "@/i18n/provider";
import { api } from "@/lib/api/endpoints";
import { type AdapterManifest, type AdapterOut } from "@/lib/api/types";
import { useResource } from "@/lib/hooks/use-resource";

function AdapterValidate() {
  const { t } = useI18n();
  const [text, setText] = useState("");
  const [parseError, setParseError] = useState<string | undefined>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [result, setResult] = useState<AdapterOut | null>(null);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    let manifest: AdapterManifest;
    try {
      const parsed: unknown = JSON.parse(text);
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error("object expected");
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
      setResult(await api.validateAdapter(manifest));
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };
  return (
    <form onSubmit={submit} className="space-y-3">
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
      {result ? (
        <Notice tone={result.level === "supported" ? "ok" : result.level === "blocked" || result.level === "unsupported" ? "danger" : "warn"} live>
          {t("adapters.validResult", { level: result.level ?? "unsupported" })}
          {result.detail ? <p className="mt-1">{result.detail}</p> : null}
        </Notice>
      ) : null}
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
          <DataTable
            caption={t("capabilities.components")}
            captionHidden
            headers={[t("capabilities.col.component"), t("capabilities.col.level"), t("common.version"), t("common.details"), t("capabilities.col.remediation")]}
          >
            {caps.data.components.map((c) => (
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
