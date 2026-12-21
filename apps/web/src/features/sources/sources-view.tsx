// SPDX-License-Identifier: Apache-2.0
"use client";

import { useRef, useState, type FormEvent } from "react";

import { ErrorView } from "@/components/error-view";
import {
  Button,
  CheckboxField,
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
import { useProject } from "@/features/projects/project-context";
import { useI18n } from "@/i18n/provider";
import { newIdempotencyKey } from "@/lib/api/client";
import { api } from "@/lib/api/endpoints";
import { type SourceCreate, type SourceKind } from "@/lib/api/types";
import { usePaged } from "@/lib/hooks/use-resource";
import { can } from "@/lib/permissions";

const KINDS: SourceKind[] = ["git_revision", "workspace_snapshot", "github", "gitlab"];
const SHA_RE = /^[0-9a-f]{7,64}$/;

function emptyToNull(value: string): string | null {
  const trimmed = value.trim();
  return trimmed ? trimmed : null;
}

function RegisterSource({ onDone }: { onDone: () => void }) {
  const { t, tEnum } = useI18n();
  const { project } = useProject();
  const [kind, setKind] = useState<SourceKind>("git_revision");
  const [fields, setFields] = useState({ repoPath: "", repoUri: "", commit: "", ref: "", subdir: "", adapter: "", license: "" });
  const [includeUncommitted, setIncludeUncommitted] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [saved, setSaved] = useState(false);
  const keyRef = useRef<string | null>(null);
  const set = (name: keyof typeof fields) => (event: { target: { value: string } }) =>
    setFields((prev) => ({ ...prev, [name]: event.target.value }));
  const commitError = fields.commit && !SHA_RE.test(fields.commit.trim()) ? t("sources.commitInvalid") : undefined;

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (commitError) return;
    keyRef.current ??= newIdempotencyKey();
    const body: SourceCreate = {
      kind,
      repo_path: emptyToNull(fields.repoPath),
      repo_uri: emptyToNull(fields.repoUri),
      commit: emptyToNull(fields.commit),
      ref: emptyToNull(fields.ref),
      subdir: emptyToNull(fields.subdir),
      adapter_id: emptyToNull(fields.adapter),
      license_note: emptyToNull(fields.license),
      include_uncommitted: includeUncommitted,
    };
    setBusy(true);
    setError(null);
    setSaved(false);
    try {
      await api.createSource(project.id, body, keyRef.current);
      keyRef.current = null;
      setSaved(true);
      setFields({ repoPath: "", repoUri: "", commit: "", ref: "", subdir: "", adapter: "", license: "" });
      onDone();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} className="space-y-3">
      <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
        <SelectField
          label={t("sources.kind")}
          value={kind}
          onChange={(event) => setKind(event.target.value as SourceKind)}
          options={KINDS.map((value) => ({ value, label: tEnum("sourceKind", value) }))}
        />
        <TextField label={t("sources.repoPath")} help={t("sources.repoPathHelp")} value={fields.repoPath} onChange={set("repoPath")} />
        <TextField label={t("sources.repoUri")} value={fields.repoUri} onChange={set("repoUri")} />
        <TextField
          label={t("sources.commit")}
          value={fields.commit}
          onChange={set("commit")}
          error={commitError}
          spellCheck={false}
        />
        <TextField label={t("sources.ref")} value={fields.ref} onChange={set("ref")} />
        <TextField label={t("sources.subdir")} value={fields.subdir} onChange={set("subdir")} />
        <TextField label={t("sources.adapter")} value={fields.adapter} onChange={set("adapter")} />
        <TextField label={t("sources.licenseNote")} value={fields.license} onChange={set("license")} />
      </div>
      <CheckboxField
        label={t("sources.includeUncommitted")}
        checked={includeUncommitted}
        onChange={(event) => setIncludeUncommitted(event.target.checked)}
      />
      <div className="flex items-center gap-3">
        <Button type="submit" variant="primary" busy={busy} disabled={busy || !!commitError}>
          {t("sources.register")}
        </Button>
        {saved ? (
          <Notice tone="ok" live>
            {t("sources.registered")}
          </Notice>
        ) : null}
      </div>
      {error ? <ErrorView error={error} /> : null}
    </form>
  );
}

export function SourcesView() {
  const { t, tEnum, formatDateTime } = useI18n();
  const { project } = useProject();
  const sources = usePaged(`sources:${project.id}`, (cursor, signal) => api.listSources(project.id, { cursor, signal }));
  return (
    <div className="space-y-4">
      <PageHeader level={2} title={t("sources.title")} />
      {can(project.my_role, "source:write") ? (
        <Panel headingLevel={3} title={t("sources.register")}>
          <RegisterSource onDone={sources.reload} />
        </Panel>
      ) : null}
      {sources.error ? <ErrorView error={sources.error} onRetry={sources.reload} /> : null}
      {sources.loading && sources.items.length === 0 ? <Loading /> : null}
      {!sources.loading && !sources.error && sources.items.length === 0 ? <EmptyState>{t("sources.empty")}</EmptyState> : null}
      {sources.items.length > 0 ? (
        <DataTable
          caption={t("sources.title")}
          headers={[
            t("common.id"),
            t("sources.kind"),
            t("sources.col.repo"),
            t("sources.col.commit"),
            t("sources.col.snapshot"),
            t("sources.col.adapter"),
            t("common.created"),
          ]}
        >
          {sources.items.map((source) => (
            <tr key={source.id}>
              <Td>
                <ShortId value={source.id} />
              </Td>
              <Td>{tEnum("sourceKind", source.kind)}</Td>
              <Td className="break-all">
                {source.repo_uri_redacted ?? "—"}
                {source.subdir ? <span className="text-muted"> / {source.subdir}</span> : null}
              </Td>
              <Td>
                <ShortId value={source.commit_sha} length={12} />
              </Td>
              <Td>
                <ShortId value={source.snapshot_sha256} length={12} />
              </Td>
              <Td>{source.adapter_id ?? "—"}</Td>
              <Td className="whitespace-nowrap text-muted">{formatDateTime(source.created_at)}</Td>
            </tr>
          ))}
        </DataTable>
      ) : null}
      <LoadMore hasMore={sources.hasMore} loading={sources.loading} onClick={sources.loadMore} />
    </div>
  );
}
