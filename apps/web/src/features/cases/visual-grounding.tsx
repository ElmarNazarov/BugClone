// SPDX-License-Identifier: Apache-2.0
"use client";

import { useRef, useState, type FormEvent } from "react";

import { BlockedNotice, ErrorView } from "@/components/error-view";
import { Badge, Button, DataTable, EmptyState, Mono, Notice, SelectField, ShortId, Td, TextField } from "@/components/ui";
import { EvidenceRef } from "@/features/cases/evidence-ref";
import { frameTitle } from "@/features/cases/visual-frames";
import { buildGrounding, MAX_GROUND_SELECTOR, MAX_GROUND_TEXT, type GroundingProblem } from "@/features/cases/visual-model";
import { type MessageKey } from "@/i18n/core";
import { useI18n } from "@/i18n/provider";
import { api } from "@/lib/api/endpoints";
import {
  type CapabilityReport,
  type DomElement,
  type DomMatch,
  type GroundingMatch,
  type GroundingResult,
  type GroundingResultOut,
  type TimelineFrame,
  type VisualObservation,
} from "@/lib/api/types";

const STATUS_TONE = { FOUND: "ok", AMBIGUOUS: "warn", NOT_FOUND: "neutral", BLOCKED: "warn" } as const;

function elementText(element: DomElement): string {
  return [element.tag, element.role ? `role=${element.role}` : null, element.testid ? `data-testid=${element.testid}` : null].filter(Boolean).join(" ");
}

function MatchesTable({ matches, frames, onShow }: { matches: GroundingMatch[]; frames: TimelineFrame[]; onShow: (frameId: string, bbox: GroundingMatch["bbox"]) => void }) {
  const { t, tEnum, formatDuration, formatNumber } = useI18n();
  const byId = new Map(frames.map((f) => [f.id, f]));
  return (
    <DataTable
      caption={t("lab.ground.matches")}
      captionHidden
      headers={["#", t("lab.ground.matchedText"), t("lab.ground.frame"), t("lab.ground.element"), t("lab.ground.score"), t("lab.evidence"), t("common.actions")]}
    >
      {matches.map((match, index) => {
        const frame = byId.get(match.frame_id);
        return (
          <tr key={`${match.frame_id}:${index}`}>
            <Td className="tabular-nums">G{index + 1}</Td>
            <Td className="max-w-xs">{match.matched_text || "—"}</Td>
            <Td className="text-xs">{frame ? frameTitle(frame, t, tEnum, formatDuration) : <ShortId value={match.frame_id} />}</Td>
            <Td className="text-xs">
              {match.element ? (
                <>
                  <Mono className="block break-all">{match.element.selector}</Mono>
                  <span className="text-muted">{elementText(match.element)}</span>
                </>
              ) : (
                "—"
              )}
            </Td>
            <Td className="tabular-nums">{formatNumber(match.score, { maximumFractionDigits: 2 })}</Td>
            <Td>
              <EvidenceRef artifactId={match.evidence.artifact_id} locator={match.evidence.locator} />
            </Td>
            <Td>
              <Button className="px-2 py-0.5 text-xs" onClick={() => onShow(match.frame_id, match.bbox)} aria-label={t("lab.ground.showNamed", { n: index + 1 })}>
                {t("lab.ground.show")}
              </Button>
            </Td>
          </tr>
        );
      })}
    </DataTable>
  );
}

/** One grounding answer: status, the API's reason (BLOCKED → the OCR tool and its remediation), matches. */
export function GroundingView({
  result,
  frames,
  ocr,
  onShow,
}: {
  result: GroundingResult | GroundingResultOut;
  frames: TimelineFrame[];
  ocr: CapabilityReport | null;
  onShow: (frameId: string, bbox: GroundingMatch["bbox"]) => void;
}) {
  const { t, tEnum } = useI18n();
  const matches = result.matches ?? [];
  return (
    <div className="space-y-2" aria-live="polite">
      <p className="flex flex-wrap items-center gap-2 text-sm">
        <span className="font-medium">{t("lab.ground.result")}:</span>
        <Badge tone={STATUS_TONE[result.status]}>{tEnum("groundingStatus", result.status)}</Badge>
        <span className="text-muted">{t("lab.ground.matchCount", { count: matches.length })}</span>
      </p>
      {result.status === "BLOCKED" ? (
        <BlockedNotice title={t("lab.ground.blocked")} reason={result.reason || ocr?.detail || t("lab.ocrBlockedReason")} remediation={ocr?.remediation ?? t("lab.ocrBlockedRemediation")} />
      ) : result.reason ? (
        <Notice tone={result.status === "AMBIGUOUS" ? "warn" : "neutral"}>{result.reason}</Notice>
      ) : null}
      {result.status === "AMBIGUOUS" ? <p className="text-xs text-muted">{t("lab.ground.ambiguousHelp")}</p> : null}
      {matches.length > 0 ? <MatchesTable matches={matches} frames={frames} onShow={onShow} /> : null}
    </div>
  );
}

const PROBLEM_KEYS: Record<GroundingProblem, MessageKey> = {
  empty: "lab.ground.err.empty",
  textTooLong: "lab.ground.err.textTooLong",
  selectorTooLong: "lab.ground.err.selectorTooLong",
};

/**
 * Region grounding (FP-09): find where an expected text and/or a DOM selector appears on the frames
 * (`POST /cases/{id}/visual-timeline/ground`). The answer is evidence with exact locators, never a
 * verdict; a missing OCR tool answers BLOCKED with the reason.
 */
export function GroundingPanel({
  caseId,
  frames,
  ocr,
  history,
  onShow,
  onRecorded,
}: {
  caseId: string;
  frames: TimelineFrame[];
  ocr: CapabilityReport | null;
  history: GroundingResult[];
  onShow: (frameId: string, bbox: GroundingMatch["bbox"]) => void;
  onRecorded: () => void;
}) {
  const { t, tEnum, formatDuration } = useI18n();
  const [text, setText] = useState("");
  const [selector, setSelector] = useState("");
  const [frameId, setFrameId] = useState("");
  const [problem, setProblem] = useState<GroundingProblem | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [result, setResult] = useState<GroundingResultOut | null>(null);
  const resultRef = useRef<HTMLDivElement>(null);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const built = buildGrounding(text, selector, frameId);
    setProblem(built.problem);
    if (!built.body) return;
    setBusy(true);
    setError(null);
    try {
      const answer = await api.groundVisual(caseId, built.body);
      setResult(answer);
      if (answer.recorded) onRecorded();
      resultRef.current?.focus();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  const message = problem ? t(PROBLEM_KEYS[problem], { max: problem === "selectorTooLong" ? MAX_GROUND_SELECTOR : MAX_GROUND_TEXT }) : undefined;
  return (
    <div className="space-y-3">
      <p className="text-xs text-muted">{t("lab.ground.help")}</p>
      <form onSubmit={submit} noValidate className="space-y-3">
        <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
          <TextField
            label={t("lab.ground.text")}
            help={t("lab.ground.textHelp", { max: MAX_GROUND_TEXT })}
            value={text}
            error={problem === "textTooLong" || problem === "empty" ? message : undefined}
            onChange={(e) => {
              setProblem(null);
              setText(e.target.value);
            }}
          />
          <TextField
            label={t("lab.ground.selector")}
            help={t("lab.ground.selectorHelp", { max: MAX_GROUND_SELECTOR })}
            spellCheck={false}
            autoComplete="off"
            className="font-mono"
            value={selector}
            error={problem === "selectorTooLong" ? message : undefined}
            onChange={(e) => {
              setProblem(null);
              setSelector(e.target.value);
            }}
          />
          <SelectField
            label={t("lab.ground.frame")}
            value={frameId}
            onChange={(e) => setFrameId(e.target.value)}
            options={[{ value: "", label: t("lab.ground.allFrames") }, ...frames.map((f, i) => ({ value: f.id, label: `${i + 1}. ${frameTitle(f, t, tEnum, formatDuration)}` }))]}
          />
        </div>
        <Button type="submit" variant="primary" busy={busy} disabled={busy}>
          {busy ? t("lab.ground.running") : t("lab.ground.run")}
        </Button>
      </form>
      {error ? <ErrorView error={error} /> : null}
      <div ref={resultRef} tabIndex={-1} className="outline-none">
        {result ? <GroundingView result={result} frames={frames} ocr={ocr} onShow={onShow} /> : null}
      </div>
      {history.length > 0 ? (
        <details className="text-sm">
          <summary className="cursor-pointer select-none text-accent-text">{t("lab.ground.history", { count: history.length })}</summary>
          <DataTable caption={t("lab.ground.historyCaption")} captionHidden headers={[t("lab.ground.query"), t("common.status"), t("lab.ground.matches")]}>
            {history.map((g, index) => (
              <tr key={index}>
                <Td className="text-xs">
                  {g.query.text ? <span className="block">{g.query.text}</span> : null}
                  {g.query.selector ? <Mono className="block break-all">{g.query.selector}</Mono> : null}
                </Td>
                <Td>
                  <Badge tone={STATUS_TONE[g.status]}>{tEnum("groundingStatus", g.status)}</Badge>
                  {g.reason ? <span className="block text-xs text-muted">{g.reason}</span> : null}
                </Td>
                <Td className="tabular-nums">{(g.matches ?? []).length}</Td>
              </tr>
            ))}
          </DataTable>
        </details>
      ) : null}
    </div>
  );
}

/**
 * DOM correlation (FP-09): OCR text matched to elements of the DOM snapshot, with the match kind,
 * score and the exact evidence (snapshot line) next to the visual observation.
 */
export function DomCorrelation({
  matches,
  elements,
  observations,
  domArtifactId,
  onShowObservation,
}: {
  matches: DomMatch[];
  elements: DomElement[];
  observations: VisualObservation[];
  domArtifactId: string | null | undefined;
  onShowObservation: (observationId: string) => void;
}) {
  const { t, tEnum, formatNumber } = useI18n();
  const byId = new Map(observations.map((o) => [o.id, o]));
  if (!domArtifactId && elements.length === 0) return <EmptyState>{t("lab.noDom")}</EmptyState>;
  return (
    <div className="space-y-2">
      <p className="text-xs text-muted">
        {t("lab.domSummary", { elements: elements.length, matches: matches.length })}
        {domArtifactId ? (
          <>
            {" "}
            {t("lab.domSnapshot")}: <ShortId value={domArtifactId} />
          </>
        ) : null}
      </p>
      {matches.length === 0 ? (
        <EmptyState>{t("lab.noDomMatches")}</EmptyState>
      ) : (
        <DataTable
          caption={t("lab.domTitle")}
          captionHidden
          headers={[t("lab.dom.observation"), t("lab.ground.element"), t("lab.dom.match"), t("lab.ground.score"), t("lab.evidence"), t("common.actions")]}
        >
          {matches.map((m, index) => {
            const observation = byId.get(m.observation_id);
            return (
              <tr key={`${m.observation_id}:${m.element.index}:${index}`}>
                <Td className="max-w-xs">{observation?.text_sanitized ?? <ShortId value={m.observation_id} />}</Td>
                <Td className="text-xs">
                  <Mono className="block break-all">{m.element.selector}</Mono>
                  <span className="block text-muted">{elementText(m.element)}</span>
                  {m.element.text_sanitized ? <q className="block text-muted">{m.element.text_sanitized}</q> : null}
                </Td>
                <Td>{tEnum("domMatch", m.match)}</Td>
                <Td className="tabular-nums">{formatNumber(m.score, { maximumFractionDigits: 2 })}</Td>
                <Td>
                  <EvidenceRef artifactId={m.evidence.artifact_id} locator={m.evidence.locator} />
                </Td>
                <Td>
                  {observation ? (
                    <Button className="px-2 py-0.5 text-xs" onClick={() => onShowObservation(m.observation_id)} aria-label={t("lab.dom.showNamed", { n: index + 1 })}>
                      {t("lab.ground.show")}
                    </Button>
                  ) : null}
                </Td>
              </tr>
            );
          })}
        </DataTable>
      )}
    </div>
  );
}
