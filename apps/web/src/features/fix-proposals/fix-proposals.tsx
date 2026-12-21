// SPDX-License-Identifier: Apache-2.0
"use client";

import { useRouter } from "next/navigation";
import { useEffect, useRef, useState, type FormEvent } from "react";

import { ArtifactDownloadButton } from "@/components/artifact-download";
import { Breadcrumbs } from "@/components/breadcrumbs";
import { ConfirmAction } from "@/components/confirm-action";
import { ErrorView } from "@/components/error-view";
import { AppLink } from "@/components/link";
import {
  Button,
  DataTable,
  EmptyState,
  EnumBadge,
  FilterBar,
  KeyValues,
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
  cx,
} from "@/components/ui";
import { ApprovalReview } from "@/features/approvals/approval-review";
import { runHref } from "@/features/cases/case-runs";
import { useI18n } from "@/i18n/provider";
import { newIdempotencyKey } from "@/lib/api/client";
import { fetchArtifactText, type ArtifactText } from "@/lib/api/download";
import { api } from "@/lib/api/endpoints";
import { FIX_PROPOSAL_STATUSES, type ApprovalOut, type FixProposalOut, type FixProposalStatus } from "@/lib/api/types";
import { useInterval } from "@/lib/hooks/use-interval";
import { usePaged, useResource } from "@/lib/hooks/use-resource";

export function fixProposalHref(id: string): string {
  return `/fix-proposals/${encodeURIComponent(id)}`;
}

const POLL_MS = 3_000;
const MAX_CONTEXT_FILES = 50;
/** Same rules as apps/api `PullRequestTarget` (adapters/integrations publisher). */
const REPO_RE = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/;
const GIT_REF_RE = /^(?!-)(?!\/)(?!.*\.\.)(?!.*\/\/)(?!.*@\{)(?!.*\/$)(?!.*\.lock$)(?!.*\.$)[A-Za-z0-9._/-]{1,200}$/;

export function isPendingProposal(proposal: Pick<FixProposalOut, "status">): boolean {
  return proposal.status === "PENDING";
}

/** Ask the fix lab for a patch proposal from a COMPLETED run of the case (FP-17). */
export function RequestFixProposal({ caseId }: { caseId: string }) {
  const { t, tEnum, formatDateTime } = useI18n();
  const router = useRouter();
  const runs = usePaged(`case-runs-completed:${caseId}`, (cursor, signal) => api.listCaseRuns(caseId, { cursor, signal, limit: 100 }));
  const completed = runs.items.filter((run) => run.status === "COMPLETED");
  const [runId, setRunId] = useState("");
  const [maxFiles, setMaxFiles] = useState("5");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [fieldError, setFieldError] = useState<string | null>(null);
  const keyRef = useRef<string | null>(null);
  const selected = runId || completed[0]?.id || "";

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const files = Number(maxFiles);
    if (!Number.isInteger(files) || files < 1 || files > MAX_CONTEXT_FILES) {
      setFieldError(t("fix.err.maxFiles", { max: MAX_CONTEXT_FILES }));
      return;
    }
    setFieldError(null);
    if (!selected) return;
    keyRef.current ??= newIdempotencyKey();
    setBusy(true);
    setError(null);
    try {
      const proposal = await api.createFixProposal(caseId, { run_id: selected, max_context_files: files, idempotency_key: keyRef.current });
      keyRef.current = null;
      router.push(fixProposalHref(proposal.id));
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  if (runs.loading && runs.items.length === 0) return <Loading />;
  if (runs.error) return <ErrorView error={runs.error} onRetry={runs.reload} />;
  if (completed.length === 0) return <Notice tone="neutral">{t("fix.needsCompletedRun")}</Notice>;
  return (
    <form onSubmit={submit} className="space-y-3" noValidate>
      <p className="text-sm text-muted">{t("fix.requestHelp")}</p>
      <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
        <SelectField
          label={t("fix.run")}
          value={selected}
          onChange={(e) => {
            keyRef.current = null;
            setRunId(e.target.value);
          }}
          options={completed.map((run) => ({
            value: run.id,
            label: `${run.id} · ${tEnum("runKind", run.kind)} · ${tEnum("verdict", run.verdict ?? null)} · ${formatDateTime(run.created_at)}`,
          }))}
        />
        <TextField
          label={t("fix.maxFiles")}
          help={t("fix.maxFilesHelp")}
          type="number"
          inputMode="numeric"
          min={1}
          max={MAX_CONTEXT_FILES}
          value={maxFiles}
          error={fieldError ?? undefined}
          onChange={(e) => {
            keyRef.current = null;
            setMaxFiles(e.target.value);
          }}
        />
      </div>
      <Button type="submit" variant="primary" busy={busy} disabled={busy || !selected}>
        {t("fix.request")}
      </Button>
      {error ? <ErrorView error={error} /> : null}
    </form>
  );
}

export function FixProposalsTable({ proposals, caption }: { proposals: FixProposalOut[]; caption: string }) {
  const { t, formatDateTime } = useI18n();
  return (
    <DataTable
      caption={caption}
      captionHidden
      headers={[t("common.id"), t("common.status"), t("fix.run"), t("fix.rationale"), t("common.created"), t("fix.finished")]}
    >
      {proposals.map((proposal) => (
        <tr key={proposal.id}>
          <Td>
            <AppLink href={fixProposalHref(proposal.id)}>
              <span className="sr-only">{t("fix.open")}</span>{" "}
              <ShortId value={proposal.id} />
            </AppLink>
          </Td>
          <Td>
            <EnumBadge kind="fixStatus" value={proposal.status} />
          </Td>
          <Td>
            <AppLink href={runHref(proposal.run_id)}>
              <ShortId value={proposal.run_id} />
            </AppLink>
          </Td>
          <Td className="max-w-md text-xs">{proposal.rationale ? <span className="line-clamp-2">{proposal.rationale}</span> : "—"}</Td>
          <Td className="whitespace-nowrap text-muted">{formatDateTime(proposal.created_at)}</Td>
          <Td className="whitespace-nowrap text-muted">{formatDateTime(proposal.finished_at)}</Td>
        </tr>
      ))}
    </DataTable>
  );
}

/** Case tab: request and list fix proposals. */
export function CaseFixProposals({ caseId, canRequest }: { caseId: string; canRequest: boolean }) {
  const { t, tEnum } = useI18n();
  const [status, setStatus] = useState<FixProposalStatus | "">("");
  const list = usePaged(`fix-proposals:${caseId}:${status}`, (cursor, signal) => api.listFixProposals(caseId, { cursor, signal, status }));
  const pending = list.items.some(isPendingProposal);
  useInterval(list.reload, pending && !list.loading && !list.hasMore ? 10_000 : null);
  return (
    <div className="space-y-4">
      <Notice tone="neutral">{t("fix.notVerifiedNote")}</Notice>
      {canRequest ? (
        <Panel title={t("fix.request")}>
          <RequestFixProposal caseId={caseId} />
        </Panel>
      ) : null}
      <Panel title={t("fix.title")} actions={<Button variant="ghost" onClick={list.reload}>{t("common.refresh")}</Button>}>
        <div className="space-y-3">
          <FilterBar legend={t("fix.filters")} columns={2}>
            <SelectField
              label={t("fix.filter.status")}
              value={status}
              onChange={(e) => setStatus(e.target.value as FixProposalStatus | "")}
              options={[{ value: "", label: t("common.all") }, ...FIX_PROPOSAL_STATUSES.map((s) => ({ value: s, label: tEnum("fixStatus", s) }))]}
            />
          </FilterBar>
          {list.error ? <ErrorView error={list.error} onRetry={list.reload} /> : null}
          {list.loading && list.items.length === 0 ? <Loading /> : null}
          {!list.loading && !list.error && list.items.length === 0 ? <EmptyState>{t("fix.empty")}</EmptyState> : null}
          {list.items.length > 0 ? <FixProposalsTable proposals={list.items} caption={t("fix.title")} /> : null}
          <LoadMore hasMore={list.hasMore} loading={list.loading} onClick={list.loadMore} />
        </div>
      </Panel>
    </div>
  );
}

export type DiffLineKind = "add" | "del" | "hunk" | "file" | "context";

export function classifyDiffLine(line: string): DiffLineKind {
  if (line.startsWith("+++") || line.startsWith("---") || line.startsWith("diff ") || line.startsWith("index ")) return "file";
  if (line.startsWith("@@")) return "hunk";
  if (line.startsWith("+")) return "add";
  if (line.startsWith("-")) return "del";
  return "context";
}

const DIFF_CLASS: Record<DiffLineKind, string> = {
  add: "bg-ok-bg text-ok-fg",
  del: "bg-danger-bg text-danger-fg",
  hunk: "bg-surface-2 text-accent-text",
  file: "font-semibold",
  context: "",
};

/** Unified diff rendering; +/- markers stay visible so colour is never the only cue. */
export function DiffView({ text }: { text: string }) {
  const { t } = useI18n();
  const lines = text.replace(/\n$/, "").split("\n");
  const added = lines.filter((l) => classifyDiffLine(l) === "add").length;
  const removed = lines.filter((l) => classifyDiffLine(l) === "del").length;
  return (
    <div className="space-y-2">
      <p className="text-xs text-muted">{t("fix.diffStats", { added, removed })}</p>
      {/* eslint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- scrollable region must be keyboard reachable */}
      <pre tabIndex={0} aria-label={t("fix.diff")} className="max-h-[32rem] overflow-auto rounded-md border border-line text-xs leading-5">
        <code>
          {lines.map((line, index) => (
            <span key={index} className={cx("block whitespace-pre px-2", DIFF_CLASS[classifyDiffLine(line)])}>
              {line || " "}
            </span>
          ))}
        </code>
      </pre>
    </div>
  );
}

/** Loads the PROJECT_RESTRICTED diff artifact on request (the download link is audited). */
function ProposalDiff({ proposal }: { proposal: FixProposalOut }) {
  const { t, formatBytes } = useI18n();
  const [diff, setDiff] = useState<ArtifactText | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const artifactId = proposal.diff_artifact_id;
  if (!artifactId) return <EmptyState>{t("fix.noDiff")}</EmptyState>;
  const load = async () => {
    setBusy(true);
    setError(null);
    try {
      setDiff(await fetchArtifactText(artifactId));
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-start gap-2">
        {!diff ? (
          <Button onClick={load} busy={busy} disabled={busy}>
            {t("fix.showDiff")}
          </Button>
        ) : null}
        <ArtifactDownloadButton artifactId={artifactId} fileName={`bugclone-fix-${proposal.id}.diff`} label={t("fix.downloadDiff")} />
        {proposal.files_artifact_id ? (
          <ArtifactDownloadButton artifactId={proposal.files_artifact_id} fileName={`bugclone-fix-${proposal.id}-files.json`} label={t("fix.downloadFiles")} />
        ) : null}
      </div>
      {error ? <ErrorView error={error} /> : null}
      {diff?.truncated ? <Notice tone="warn">{t("fix.diffTruncated", { size: formatBytes(diff.bytes) })}</Notice> : null}
      {diff ? <DiffView text={diff.text} /> : null}
    </div>
  );
}

export interface PullRequestDraft {
  repo: string;
  base: string;
  headBranch: string;
  title: string;
}

export function validatePullRequest(draft: PullRequestDraft, t: ReturnType<typeof useI18n>["t"]): Partial<Record<keyof PullRequestDraft, string>> {
  const errors: Partial<Record<keyof PullRequestDraft, string>> = {};
  if (!REPO_RE.test(draft.repo.trim())) errors.repo = t("fix.err.repo");
  if (!GIT_REF_RE.test(draft.base.trim())) errors.base = t("fix.err.branch");
  if (!GIT_REF_RE.test(draft.headBranch.trim())) errors.headBranch = t("fix.err.branch");
  else if (draft.headBranch.trim() === draft.base.trim()) errors.headBranch = t("fix.err.sameBranch");
  if (draft.title.length > 250) errors.title = t("fix.err.title");
  return errors;
}

/** Request a draft pull request; it is created only after a human approves the CREATE_PULL_REQUEST scope. */
function PullRequestRequest({ proposal }: { proposal: FixProposalOut }) {
  const { t } = useI18n();
  const [draft, setDraft] = useState<PullRequestDraft>({
    repo: "",
    base: "main",
    headBranch: `bugclone/fix-${proposal.id.slice(0, 12)}`,
    title: "",
  });
  const [errors, setErrors] = useState<Partial<Record<keyof PullRequestDraft, string>>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [approval, setApproval] = useState<ApprovalOut | null>(null);
  const keyRef = useRef<string | null>(null);
  const update = (patch: Partial<PullRequestDraft>) => {
    keyRef.current = null;
    setDraft((prev) => ({ ...prev, ...patch }));
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const found = validatePullRequest(draft, t);
    setErrors(found);
    if (Object.keys(found).length > 0) return;
    keyRef.current ??= newIdempotencyKey();
    setBusy(true);
    setError(null);
    try {
      setApproval(
        await api.requestPullRequest(proposal.id, {
          repo: draft.repo.trim(),
          base: draft.base.trim(),
          head_branch: draft.headBranch.trim(),
          title: draft.title.trim() || null,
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

  if (approval) {
    return (
      <div className="space-y-3">
        <Notice tone="info" live>
          {t("fix.prApprovalRequested")}
        </Notice>
        <ApprovalReview approvalId={approval.id} showPlan={false} headingLevel={3} />
      </div>
    );
  }
  return (
    <form onSubmit={submit} className="space-y-3" noValidate>
      <p className="text-sm text-muted">{t("fix.prHelp")}</p>
      <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
        <TextField label={t("fix.repo")} help={t("fix.repoHelp")} required value={draft.repo} error={errors.repo} onChange={(e) => update({ repo: e.target.value })} />
        <TextField label={t("fix.prTitleField")} maxLength={250} value={draft.title} error={errors.title} onChange={(e) => update({ title: e.target.value })} />
        <TextField label={t("fix.base")} required value={draft.base} error={errors.base} onChange={(e) => update({ base: e.target.value })} />
        <TextField label={t("fix.head")} required value={draft.headBranch} error={errors.headBranch} onChange={(e) => update({ headBranch: e.target.value })} />
      </div>
      <Button type="submit" variant="primary" busy={busy} disabled={busy}>
        {t("fix.requestPr")}
      </Button>
      {error ? <ErrorView error={error} /> : null}
    </form>
  );
}

/** `/fix-proposals/{id}`: status (incl. PENDING/FAILED), rationale, diff, reject and PR request (FP-17). */
export function FixProposalDetail({ proposalId }: { proposalId: string }) {
  const { t, tEnum, formatDateTime } = useI18n();
  const res = useResource(`fix-proposal:${proposalId}`, (signal) => api.getFixProposal(proposalId, { signal }));
  const proposal = res.data;
  const caseRes = useResource(proposal ? `case:${proposal.case_id}` : null, (signal) => api.getCase(proposal?.case_id as string, { signal }));
  const projectId = caseRes.data?.project_id ?? null;
  const projectRes = useResource(projectId ? `project:${projectId}` : null, (signal) => api.getProject(projectId as string, { signal }));
  useInterval(res.reload, proposal && isPendingProposal(proposal) && !res.loading ? POLL_MS : null);

  const [announcement, setAnnouncement] = useState("");
  const lastStatus = useRef<string | null>(null);
  useEffect(() => {
    if (!proposal) return;
    if (lastStatus.current !== null && lastStatus.current !== proposal.status) {
      setAnnouncement(t("fix.statusChanged", { status: tEnum("fixStatus", proposal.status) }));
    }
    lastStatus.current = proposal.status;
  }, [proposal, t, tEnum]);

  if (res.loading && !proposal) return <Loading />;
  if (!proposal) return <ErrorView error={res.error} onRetry={res.reload} />;
  const decidable = proposal.status === "PROPOSED" || proposal.status === "NEEDS_INPUT";

  return (
    <div className="space-y-4">
      <Breadcrumbs
        project={projectRes.data}
        items={[
          ...(caseRes.data ? [{ href: `/cases/${encodeURIComponent(caseRes.data.id)}`, label: caseRes.data.title }] : []),
          { label: t("fix.detailTitle") },
        ]}
      />
      <PageHeader
        title={`${t("fix.detailTitle")} ${proposal.id}`}
        actions={
          <Button variant="ghost" onClick={res.reload}>
            {t("common.refresh")}
          </Button>
        }
      />
      <LiveStatus message={announcement} />
      {res.error ? <ErrorView error={res.error} onRetry={res.reload} /> : null}
      <Notice tone="neutral">{t("fix.notVerifiedNote")}</Notice>
      {proposal.status === "PENDING" ? <Notice tone="info">{t("fix.pendingNote")}</Notice> : null}
      {proposal.status === "NEEDS_INPUT" ? <Notice tone="warn">{t("fix.needsInputNote")}</Notice> : null}
      {proposal.status === "REJECTED" ? (
        <Notice tone="neutral" live>
          {t("fix.rejected")}
        </Notice>
      ) : null}
      {proposal.status === "FAILED" ? (
        <Notice tone="danger" title={t("fix.failedTitle")}>
          {proposal.rationale || t("fix.failedNote")}
        </Notice>
      ) : null}
      <Panel title={t("fix.summary")}>
        <KeyValues
          items={[
            [t("common.status"), <EnumBadge key="s" kind="fixStatus" value={proposal.status} />],
            [t("approval.case"), <AppLink key="c" href={`/cases/${encodeURIComponent(proposal.case_id)}`}><ShortId value={proposal.case_id} /></AppLink>],
            [t("fix.run"), <AppLink key="r" href={runHref(proposal.run_id)}><ShortId value={proposal.run_id} /></AppLink>],
            proposal.max_context_files ? [t("fix.maxFiles"), String(proposal.max_context_files)] : null,
            [t("fix.prApproval"), proposal.requires_approval_for_pr === false ? t("common.no") : t("common.yes")],
            [t("common.created"), formatDateTime(proposal.created_at)],
            [t("fix.finished"), formatDateTime(proposal.finished_at)],
            [
              t("fix.evidence"),
              (proposal.evidence_refs ?? []).length > 0 ? (
                <span key="e" className="flex flex-wrap gap-1">
                  {(proposal.evidence_refs ?? []).map((ref) => (
                    <Mono key={ref} className="break-all">
                      {ref}
                    </Mono>
                  ))}
                </span>
              ) : (
                "—"
              ),
            ],
          ]}
        />
      </Panel>
      {proposal.rationale && proposal.status !== "FAILED" ? (
        <Panel title={t("fix.rationale")}>
          <p className="whitespace-pre-wrap text-sm">{proposal.rationale}</p>
        </Panel>
      ) : null}
      <Panel title={t("fix.diff")}>
        <ProposalDiff proposal={proposal} />
      </Panel>
      {proposal.status === "PROPOSED" && proposal.files_artifact_id ? (
        <Panel title={t("fix.prTitle")}>
          <PullRequestRequest proposal={proposal} />
        </Panel>
      ) : null}
      {decidable ? (
        <Panel title={t("fix.rejectTitle")}>
          <ConfirmAction
            label={t("fix.reject")}
            confirmText={t("fix.rejectConfirm")}
            confirmLabel={t("fix.rejectConfirmButton")}
            onConfirm={async () => res.setData(await api.rejectFixProposal(proposal.id))}
          />
        </Panel>
      ) : null}
    </div>
  );
}
