// SPDX-License-Identifier: Apache-2.0
"use client";

import { useRouter } from "next/navigation";
import { useRef, useState, type FormEvent } from "react";

import { Breadcrumbs } from "@/components/breadcrumbs";
import { ErrorView } from "@/components/error-view";
import { AppLink } from "@/components/link";
import {
  Button,
  CheckboxField,
  CopyButton,
  DataTable,
  EnumBadge,
  KeyValues,
  Loading,
  Mono,
  Notice,
  Panel,
  SelectField,
  ShortId,
  Td,
  TextField,
} from "@/components/ui";
import { ApprovalReview, approvalHref } from "@/features/approvals/approval-review";
import { CapsuleSignaturePanel } from "@/features/capsules/capsule-signature";
import { runHref } from "@/features/cases/case-runs";
import { type MessageKey } from "@/i18n/core";
import { useI18n } from "@/i18n/provider";
import { newIdempotencyKey } from "@/lib/api/client";
import { proxiedDownloadHref, triggerDownload } from "@/lib/api/download";
import { api, asManifestEnvelope } from "@/lib/api/endpoints";
import {
  type CapsuleManifest,
  type CapsuleManifestOut,
  type CapsuleOut,
  type CapsulePortability,
  type CapsuleVariant,
  type ExperimentSummary,
  type RunOut,
  type RunProfile,
} from "@/lib/api/types";
import { useResource } from "@/lib/hooks/use-resource";
import { can } from "@/lib/permissions";

export function capsuleHref(id: string): string {
  return `/capsules/${encodeURIComponent(id)}`;
}

function isManifest(value: unknown): value is CapsuleManifest {
  return !!value && typeof value === "object" && Array.isArray((value as { files?: unknown }).files);
}

/**
 * The manifest to show and the hash it is bound to: the inline `CapsuleOut.manifest` with the record's
 * `manifest_hash`, otherwise the `GET /capsules/{id}/manifest` envelope. `mismatch` flags an envelope
 * whose hash differs from the capsule record (the CLI recomputes it; the UI never claims it did).
 */
export function resolveManifest(capsule: CapsuleOut, envelope: unknown): { manifest: CapsuleManifest | null; hash: string | null; mismatch: boolean } {
  if (isManifest(capsule.manifest)) return { manifest: capsule.manifest, hash: capsule.manifest_hash ?? null, mismatch: false };
  const decoded: CapsuleManifestOut | null = asManifestEnvelope(envelope, capsule.manifest_hash ?? null);
  if (!decoded) return { manifest: null, hash: capsule.manifest_hash ?? null, mismatch: false };
  const mismatch = !!capsule.manifest_hash && decoded.manifest_hash !== capsule.manifest_hash;
  return { manifest: decoded.manifest, hash: decoded.manifest_hash, mismatch };
}

/** Download through a short-lived link; APPROVAL_REQUIRED surfaces the approval review link. */
export function CapsuleDownload({ capsule }: { capsule: CapsuleOut }) {
  const { t, formatDateTime } = useI18n();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [status, setStatus] = useState<string | null>(null);
  if (capsule.revoked) return <Notice tone="warn">{t("capsule.revoked")}</Notice>;
  if (!capsule.artifact_id) return <Notice tone="neutral">{t("capsule.notBuilt")}</Notice>;
  const artifactId = capsule.artifact_id;
  const download = async () => {
    setBusy(true);
    setError(null);
    setStatus(null);
    try {
      const link = await api.createDownloadLink(artifactId);
      const href = proxiedDownloadHref(link.url);
      if (!href) {
        setStatus(t("capsule.badLink"));
        return;
      }
      triggerDownload(href, `bugclone-${capsule.id}.bcz`);
      setStatus(t("capsule.downloadStarted", { time: formatDateTime(link.expires_at) }));
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="space-y-2">
      <Button variant="primary" onClick={download} busy={busy} disabled={busy}>
        {busy ? t("capsule.preparing") : t("capsule.download")}
      </Button>
      {status ? (
        <Notice tone="info" live>
          {status}
        </Notice>
      ) : null}
      {error ? <ErrorView error={error} /> : null}
    </div>
  );
}

/**
 * A capsule export waits for its own EXPORT_CAPSULE approval: review it in place (exact materials,
 * destination, hash binding and expiry), then the download becomes available (FR-26, NFR-25).
 */
function PendingExportApproval({ approvalId, onDecided }: { approvalId: string; onDecided: () => void }) {
  const { t } = useI18n();
  return (
    <section className="space-y-3 rounded-md border border-warn-line bg-warn-bg p-3" aria-labelledby={`pending-${approvalId}`}>
      <h2 id={`pending-${approvalId}`} className="text-sm font-semibold text-warn-fg">
        {t("capsule.pendingApproval")}
      </h2>
      <p className="text-sm">
        {t("capsule.pendingApprovalHelp")} <AppLink href={approvalHref(approvalId)}>{t("capsule.openApproval")}</AppLink>
      </p>
      <ApprovalReview approvalId={approvalId} showPlan={false} headingLevel={3} onDecided={onDecided} />
    </section>
  );
}

function RunStarted({ run }: { run: RunOut }) {
  const { t } = useI18n();
  return (
    <Notice tone="ok" live>
      {t("capsule.runStarted")} <AppLink href={runHref(run.id)}>{t("common.open")}</AppLink>
    </Notice>
  );
}

function ReplayForm({ capsule }: { capsule: CapsuleOut }) {
  const { t, tEnum } = useI18n();
  const router = useRouter();
  const [repetitions, setRepetitions] = useState(3);
  const [sourceId, setSourceId] = useState("");
  const [profile, setProfile] = useState<RunProfile>("local_trusted");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const keyRef = useRef<string | null>(null);
  const needsSource = capsule.variant === "SOURCE_REFERENCE";
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    keyRef.current ??= newIdempotencyKey();
    setBusy(true);
    setError(null);
    try {
      const run = await api.replayCapsule(capsule.id, {
        idempotency_key: keyRef.current,
        repetitions,
        profile,
        source_id: sourceId.trim() || null,
      });
      keyRef.current = null;
      router.push(runHref(run.id));
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };
  return (
    <form onSubmit={submit} className="space-y-3">
      <p className="text-sm text-muted">{t("capsule.replayHelp")}</p>
      <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
        <TextField
          label={t("capsule.repetitions")}
          type="number"
          min={1}
          max={20}
          value={repetitions}
          onChange={(e) => setRepetitions(Math.max(1, Number(e.target.value) || 1))}
        />
        <SelectField
          label={t("wizard.profile")}
          value={profile}
          onChange={(e) => setProfile(e.target.value as RunProfile)}
          options={(["local_trusted", "hardened", "cluster"] as RunProfile[]).map((p) => ({ value: p, label: tEnum("profile", p) }))}
        />
        <TextField
          label={t("capsule.sourceId")}
          help={t("capsule.sourceIdHelp")}
          required={needsSource}
          value={sourceId}
          onChange={(e) => setSourceId(e.target.value)}
        />
      </div>
      <Button type="submit" variant="primary" busy={busy} disabled={busy || (needsSource && !sourceId.trim())}>
        {t("capsule.replay")}
      </Button>
      {error ? <ErrorView error={error} /> : null}
    </form>
  );
}

function VerifyFixForm({ capsule }: { capsule: CapsuleOut }) {
  const { t } = useI18n();
  const [sourceId, setSourceId] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [run, setRun] = useState<RunOut | null>(null);
  const keyRef = useRef<string | null>(null);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!sourceId.trim()) return;
    keyRef.current ??= newIdempotencyKey();
    setBusy(true);
    setError(null);
    try {
      setRun(await api.verifyFix(capsule.id, { idempotency_key: keyRef.current, source_id: sourceId.trim() }));
      keyRef.current = null;
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };
  return (
    <form onSubmit={submit} className="space-y-3">
      <p className="text-sm text-muted">{t("capsule.verifyFixHelp")}</p>
      <TextField label={t("capsule.patchedSource")} required value={sourceId} onChange={(e) => setSourceId(e.target.value)} />
      <Button type="submit" busy={busy} disabled={busy || !sourceId.trim()}>
        {t("capsule.verifyFix")}
      </Button>
      {run ? <RunStarted run={run} /> : null}
      {error ? <ErrorView error={error} /> : null}
    </form>
  );
}

export function CapsuleSummary({ capsule }: { capsule: CapsuleOut }) {
  const { t, formatDateTime } = useI18n();
  return (
    <KeyValues
      items={[
        [t("common.id"), <ShortId key="id" value={capsule.id} length={16} />],
        [t("capsule.state"), <EnumBadge key="s" kind="capsuleState" value={capsule.verification_state} />],
        [t("run.exportGate"), <EnumBadge key="g" kind="exportGate" value={capsule.export_gate} />],
        [t("capsule.variant"), t(`capsule.variant.${capsule.variant}` as MessageKey)],
        [t("capsule.manifestHash"), <ShortId key="m" value={capsule.manifest_hash} length={16} />],
        [t("approval.run"), <AppLink key="r" href={runHref(capsule.run_id)}><ShortId value={capsule.run_id} /></AppLink>],
        [t("approval.case"), <AppLink key="c" href={`/cases/${encodeURIComponent(capsule.case_id)}`}><ShortId value={capsule.case_id} /></AppLink>],
        [t("common.created"), formatDateTime(capsule.created_at)],
      ]}
    />
  );
}

function ManifestView({ manifest }: { manifest: CapsuleManifest }) {
  const { t, tEnum, formatBytes } = useI18n();
  return (
    <div className="space-y-4">
      <KeyValues
        items={[
          [t("run.verdict"), <EnumBadge key="v" kind="verdict" value={manifest.verdict} />],
          [t("capsule.runtime"), <Mono key="rt">{JSON.stringify(manifest.runtime)}</Mono>],
          [t("dataset.mode"), tEnum("dataMode", manifest.data_mode ?? "synthetic_only")],
          [t("dataset.seed"), manifest.seed ?? "—"],
          [t("oracle.id"), <ShortId key="o" value={manifest.oracle_sha256} length={16} />],
          [t("report.referenceSignature"), <ShortId key="rs" value={manifest.reference_signature_id} length={16} />],
          [t("capsule.signature"), manifest.signature ? <ShortId key="sig" value={manifest.signature.key_id} length={23} /> : t("capsule.unsigned")],
          [t("common.version"), <Mono key="tv">{manifest.tool_version}</Mono>],
        ]}
      />
      <DataTable
        caption={t("capsule.files")}
        headers={[t("capsule.col.path"), t("capsule.col.role"), t("capsule.col.size"), t("capsule.col.sha")]}
      >
        {manifest.files.map((file) => (
          <tr key={file.path}>
            <Td className="break-all font-mono text-xs">{file.path}</Td>
            <Td className="text-xs">{file.role ?? "other"}</Td>
            <Td className="whitespace-nowrap tabular-nums">{formatBytes(file.bytes)}</Td>
            <Td>
              <ShortId value={file.sha256} length={12} />
            </Td>
          </tr>
        ))}
      </DataTable>
      {manifest.portability ? <PortabilityView portability={manifest.portability} /> : null}
      {(manifest.experiments ?? []).length > 0 ? <ExperimentSummaries experiments={manifest.experiments ?? []} /> : null}
      {manifest.negative_control_oracle_path ? (
        <p className="text-sm">
          {t("capsule.negativeControlOracle")}: <Mono className="text-xs">{manifest.negative_control_oracle_path}</Mono>
        </p>
      ) : null}
      {(manifest.limitations ?? []).length > 0 ? (
        <div>
          <h3 className="mb-1 text-xs font-semibold uppercase tracking-wide text-muted">{t("capsule.limitations")}</h3>
          <ul className="list-disc pl-5 text-sm">
            {(manifest.limitations ?? []).map((l, i) => (
              <li key={i}>{l}</li>
            ))}
          </ul>
        </div>
      ) : null}
    </div>
  );
}

/** FP-28 portability: what a replay host needs, read from the manifest alone (no model provider). */
function PortabilityView({ portability }: { portability: CapsulePortability }) {
  const { t, tEnum } = useI18n();
  const images = portability.images ?? [];
  return (
    <section className="space-y-2">
      <h3 className="text-xs font-semibold uppercase tracking-wide text-muted">{t("capsule.portability")}</h3>
      <KeyValues
        items={[
          [t("capsule.supportProfiles"), portability.support_profile_ids.join(", ")],
          [t("wizard.profile"), tEnum("profile", portability.run_profile)],
          [t("capsule.adapters"), portability.adapters.map((a) => `${a.name}${a.version ? `@${a.version}` : ""}`).join(", ")],
          portability.runner_image ? [t("capsule.runnerImage"), <Mono key="ri" className="break-all text-xs">{portability.runner_image}</Mono>] : null,
          [t("capsule.hostRequirements"), (portability.host_requirements ?? ["docker-engine", "docker-compose"]).join(", ")],
          [t("capsule.modelProvider"), portability.requires_model_provider ? t("common.yes") : t("capsule.noModelProvider")],
          (portability.device_prerequisites ?? []).length > 0 ? [t("capsule.devicePrerequisites"), String((portability.device_prerequisites ?? []).length)] : null,
        ]}
      />
      {images.length > 0 ? (
        <DataTable caption={t("capsule.images")} headers={[t("capsule.col.service"), t("capsule.col.image"), t("capsule.col.pin")]}>
          {images.map((image) => (
            <tr key={`${image.service}:${image.ref ?? image.digest ?? image.origin}`}>
              <Td className="font-mono text-xs">{image.service}</Td>
              <Td className="break-all font-mono text-xs">{image.ref ?? "—"}</Td>
              <Td className="text-xs">{image.digest ? <ShortId value={image.digest} length={19} /> : t(`capsule.pin.${image.origin}` as MessageKey)}</Td>
            </tr>
          ))}
        </DataTable>
      ) : null}
    </section>
  );
}

/** FP-14: experiment metadata packaged with the capsule; per-arm results stay separate (FT-05). */
function ExperimentSummaries({ experiments }: { experiments: ExperimentSummary[] }) {
  const { t, tEnum } = useI18n();
  return (
    <section className="space-y-2">
      <h3 className="text-xs font-semibold uppercase tracking-wide text-muted">{t("capsule.experiments")}</h3>
      <DataTable
        caption={t("capsule.experiments")}
        headers={[t("experiments.kind"), t("experiments.strictVerdict"), t("experiments.matches"), t("experiments.arms"), t("experiments.faultFingerprint"), t("capsule.col.path")]}
      >
        {experiments.map((e) => (
          <tr key={e.experiment_id}>
            <Td>{tEnum("experimentKind", e.kind)}</Td>
            <Td>
              <EnumBadge kind="verdict" value={e.strict_verdict} />
            </Td>
            <Td className="tabular-nums">{t("experiments.matchesOf", { matched: e.match_count ?? 0, samples: e.sample_count ?? 0 })}</Td>
            <Td className="tabular-nums">{(e.variants ?? []).length || "—"}</Td>
            <Td>{e.fault_profile_fingerprint ? <ShortId value={e.fault_profile_fingerprint} length={19} /> : "—"}</Td>
            <Td className="break-all font-mono text-xs">{[e.result_path, e.fault_events_path].filter(Boolean).join(", ") || "—"}</Td>
          </tr>
        ))}
      </DataTable>
    </section>
  );
}

export function CapsuleView({ capsuleId }: { capsuleId: string }) {
  const { t } = useI18n();
  const capsule = useResource(`capsule:${capsuleId}`, (signal) => api.getCapsule(capsuleId, { signal }));
  const manifestRes = useResource(
    capsule.data && !isManifest(capsule.data.manifest) ? `capsule-manifest:${capsuleId}` : null,
    (signal) => api.getCapsuleManifest(capsuleId, { signal }),
  );
  const caseId = capsule.data?.case_id ?? null;
  const caseRes = useResource(caseId ? `case:${caseId}` : null, (signal) => api.getCase(caseId as string, { signal }));
  const projectId = caseRes.data?.project_id ?? null;
  const project = useResource(projectId ? `project:${projectId}` : null, (signal) => api.getProject(projectId as string, { signal }));

  if (capsule.loading && !capsule.data) return <Loading />;
  if (capsule.error || !capsule.data) return <ErrorView error={capsule.error} onRetry={capsule.reload} />;
  const c = capsule.data;
  const resolved = resolveManifest(c, manifestRes.data);
  const manifest = resolved.manifest;
  const role = project.data?.my_role ?? null;
  const fileName = `bugclone-${c.id}.bcz`;
  const replayCommand = `bugclone replay ./${fileName}`;

  return (
    <div className="space-y-4">
      <Breadcrumbs
        project={project.data}
        items={[
          ...(caseRes.data ? [{ href: `/cases/${encodeURIComponent(caseRes.data.id)}`, label: caseRes.data.title }] : []),
          { href: runHref(c.run_id), label: t("run.title") },
          { label: t("capsule.title") },
        ]}
      />
      <header className="flex flex-wrap items-center gap-3">
        <h1 className="text-xl font-semibold tracking-tight">
          {t("capsule.title")} <ShortId value={c.id} />
        </h1>
        <EnumBadge kind="capsuleState" value={c.verification_state} />
        <EnumBadge kind="exportGate" value={c.export_gate} />
      </header>
      {c.pending_approval_id ? <PendingExportApproval approvalId={c.pending_approval_id} onDecided={capsule.reload} /> : null}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
        <div className="space-y-4 lg:col-span-2">
          <Panel title={t("capsule.title")}>
            <CapsuleSummary capsule={c} />
          </Panel>
          {resolved.mismatch ? (
            <Notice tone="danger" title={t("capsule.hashMismatch")}>
              {t("capsule.hashMismatchHelp")}
            </Notice>
          ) : null}
          <Panel title={t("capsule.files")}>
            {manifest ? (
              <ManifestView manifest={manifest} />
            ) : manifestRes.loading ? (
              <Loading />
            ) : manifestRes.error ? (
              <ErrorView error={manifestRes.error} onRetry={manifestRes.reload} />
            ) : (
              <p className="text-sm text-muted">{t("capsule.notBuilt")}</p>
            )}
          </Panel>
        </div>
        <div className="space-y-4">
          <Panel title={t("common.download")}>
            <CapsuleDownload capsule={c} />
          </Panel>
          <Panel title={t("capsule.localReplay")}>
            <div className="flex items-center gap-2">
              <code className="min-w-0 flex-1 overflow-x-auto rounded bg-surface-2 px-2 py-1 text-xs">{replayCommand}</code>
              <CopyButton value={replayCommand} label={t("capsule.localReplay")} />
            </div>
          </Panel>
          <Panel title={t("signing.title")}>
            <CapsuleSignaturePanel signature={manifest?.signature} manifestHash={resolved.hash} fileName={fileName} />
          </Panel>
        </div>
      </div>
      {can(role, "run:write") && !c.revoked ? (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          <Panel title={t("capsule.replay")}>
            <ReplayForm capsule={c} />
          </Panel>
          <Panel title={t("capsule.verifyFix")}>
            <VerifyFixForm capsule={c} />
          </Panel>
        </div>
      ) : null}
    </div>
  );
}

/** Capsule tab on the run page: show the existing capsule or request an export (approval-gated). */
export function CapsuleExport({
  run,
  canExport,
  onCreated,
}: {
  run: RunOut;
  canExport: boolean;
  onCreated: (capsule: CapsuleOut) => void;
}) {
  const { t } = useI18n();
  const [variant, setVariant] = useState<CapsuleVariant>("SOURCE_REFERENCE");
  const [includeSource, setIncludeSource] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [created, setCreated] = useState<CapsuleOut | null>(null);
  const keyRef = useRef<string | null>(null);
  const existingId = created?.id ?? run.capsule_id ?? null;
  const existing = useResource(existingId ? `capsule:${existingId}` : null, (signal) => api.getCapsule(existingId as string, { signal }));

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    keyRef.current ??= newIdempotencyKey();
    setBusy(true);
    setError(null);
    try {
      const capsule = await api.createCapsule(run.id, {
        idempotency_key: keyRef.current,
        variant,
        include_source: variant === "SOURCE_INCLUDED" ? includeSource : false,
      });
      keyRef.current = null;
      setCreated(capsule);
      onCreated(capsule);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  if (existingId) {
    if (existing.loading && !existing.data) return <Loading />;
    if (existing.error || !existing.data) return <ErrorView error={existing.error} onRetry={existing.reload} />;
    const c = existing.data;
    return (
      <div className="space-y-4">
        {created ? (
          <Notice tone="ok" live>
            {t("capsule.requested")}
          </Notice>
        ) : null}
        {c.pending_approval_id ? <PendingExportApproval approvalId={c.pending_approval_id} onDecided={existing.reload} /> : null}
        <Panel title={t("capsule.title")} actions={<AppLink href={capsuleHref(c.id)}>{t("capsule.open")}</AppLink>}>
          <CapsuleSummary capsule={c} />
          <div className="mt-4">
            <CapsuleDownload capsule={c} />
          </div>
        </Panel>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <EmptyCapsule />
      {canExport ? (
        <Panel title={t("capsule.export")}>
          <form onSubmit={submit} className="space-y-3">
            <SelectField
              className="max-w-md"
              label={t("capsule.variant")}
              value={variant}
              onChange={(e) => setVariant(e.target.value as CapsuleVariant)}
              options={(["SOURCE_REFERENCE", "SOURCE_INCLUDED"] as CapsuleVariant[]).map((v) => ({
                value: v,
                label: t(`capsule.variant.${v}` as MessageKey),
              }))}
            />
            {variant === "SOURCE_INCLUDED" ? (
              <CheckboxField label={t("capsule.includeSource")} checked={includeSource} onChange={(e) => setIncludeSource(e.target.checked)} />
            ) : null}
            <Button type="submit" variant="primary" busy={busy} disabled={busy}>
              {busy ? t("capsule.exporting") : t("capsule.export")}
            </Button>
            {error ? <ErrorView error={error} /> : null}
          </form>
        </Panel>
      ) : null}
    </div>
  );
}

function EmptyCapsule() {
  const { t } = useI18n();
  return <p className="text-sm text-muted">{t("capsule.none")}</p>;
}
