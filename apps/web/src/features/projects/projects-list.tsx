// SPDX-License-Identifier: Apache-2.0
"use client";

import { useRef, useState, type FormEvent } from "react";

import { ErrorView } from "@/components/error-view";
import { AppLink } from "@/components/link";
import {
  Button,
  DataTable,
  EmptyState,
  EnumBadge,
  LoadMore,
  Loading,
  Notice,
  PageHeader,
  Panel,
  SelectField,
  Td,
  TextField,
} from "@/components/ui";
import { WelcomePanel } from "@/features/projects/onboarding";
import { projectHref } from "@/features/projects/project-context";
import { useI18n } from "@/i18n/provider";
import { newIdempotencyKey } from "@/lib/api/client";
import { api } from "@/lib/api/endpoints";
import { type ProjectOut, type RunProfile } from "@/lib/api/types";
import { usePaged } from "@/lib/hooks/use-resource";

const PROFILES: RunProfile[] = ["local_trusted", "hardened", "cluster"];
const SLUG_RE = /^[a-z0-9][a-z0-9-]{0,62}$/;

function CreateProjectForm({ onCreated }: { onCreated: (project: ProjectOut) => void }) {
  const { t, tEnum } = useI18n();
  const [name, setName] = useState("");
  const [slug, setSlug] = useState("");
  const [profile, setProfile] = useState<RunProfile>("local_trusted");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const keyRef = useRef<string | null>(null);
  const slugError = slug && !SLUG_RE.test(slug) ? t("projects.slugHelp") : undefined;

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!name.trim() || slugError) return;
    keyRef.current ??= newIdempotencyKey();
    setBusy(true);
    setError(null);
    try {
      const project = await api.createProject(
        { name: name.trim(), slug: slug || null, profile },
        keyRef.current,
      );
      keyRef.current = null;
      setName("");
      setSlug("");
      onCreated(project);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} className="grid grid-cols-1 gap-3 sm:grid-cols-[2fr_1.5fr_1.5fr_auto] sm:items-end">
      <TextField
        label={t("projects.name")}
        required
        maxLength={120}
        value={name}
        onChange={(event) => setName(event.target.value)}
      />
      <TextField
        label={t("projects.slug")}
        value={slug}
        maxLength={63}
        error={slugError}
        onChange={(event) => setSlug(event.target.value.toLowerCase())}
      />
      <SelectField
        label={t("projects.profile")}
        value={profile}
        onChange={(event) => setProfile(event.target.value as RunProfile)}
        options={PROFILES.map((value) => ({ value, label: tEnum("profile", value) }))}
      />
      <Button type="submit" variant="primary" busy={busy} disabled={busy || !name.trim() || !!slugError}>
        {busy ? t("common.creating") : t("common.create")}
      </Button>
      {error ? (
        <div className="sm:col-span-4">
          <ErrorView error={error} />
        </div>
      ) : null}
    </form>
  );
}

export function ProjectsList() {
  const { t, tEnum, formatDateTime } = useI18n();
  const [created, setCreated] = useState<string | null>(null);
  const projects = usePaged("projects", (cursor, signal) => api.listProjects({ cursor, signal }));
  const formId = "create-project";
  const firstRun = !projects.loading && !projects.error && projects.items.length === 0;

  return (
    <div className="space-y-5">
      <PageHeader title={t("projects.title")} subtitle={t("projects.subtitle")} />
      {firstRun ? <WelcomePanel createFormId={formId} /> : null}
      <div id={formId} tabIndex={-1} className="outline-none">
        <Panel title={t("projects.new")}>
          <CreateProjectForm
            onCreated={(project) => {
              setCreated(t("projects.created", { name: project.name }));
              projects.setItems((items) => [project, ...items.filter((p) => p.id !== project.id)]);
            }}
          />
          {created ? (
            <div className="mt-3">
              <Notice tone="ok" live>
                {created}
              </Notice>
            </div>
          ) : null}
        </Panel>
      </div>
      {projects.error ? <ErrorView error={projects.error} onRetry={projects.reload} /> : null}
      {projects.loading && projects.items.length === 0 ? <Loading /> : null}
      {!projects.loading && !projects.error && projects.items.length === 0 ? (
        <EmptyState>{t("projects.empty")}</EmptyState>
      ) : null}
      {projects.items.length > 0 ? (
        <DataTable
          caption={t("projects.title")}
          headers={[t("common.name"), t("projects.slug"), t("common.status"), t("projects.myRole"), t("projects.profile"), t("common.created")]}
        >
          {projects.items.map((project) => (
            <tr key={project.id}>
              <Td>
                <AppLink href={projectHref(project.id)} className="font-medium">
                  {project.name}
                </AppLink>
              </Td>
              <Td>
                <code className="text-xs">{project.slug}</code>
              </Td>
              <Td>
                <EnumBadge kind="projectStatus" value={project.status} />
              </Td>
              <Td>{project.my_role ? tEnum("role", project.my_role) : "—"}</Td>
              <Td>{tEnum("profile", project.policy?.default_profile ?? null)}</Td>
              <Td className="whitespace-nowrap text-muted">{formatDateTime(project.created_at)}</Td>
            </tr>
          ))}
        </DataTable>
      ) : null}
      <LoadMore hasMore={projects.hasMore} loading={projects.loading} onClick={projects.loadMore} />
    </div>
  );
}
