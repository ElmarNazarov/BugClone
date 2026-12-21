// SPDX-License-Identifier: Apache-2.0
import { readFileSync } from "node:fs";
import { join } from "node:path";

import { describe, expect, it } from "vitest";

import { CHECK_OUTCOMES, CONFIDENCE_IMPACTS, CONFLICT_KINDS, MODALITIES } from "@/features/cases/evidence-conflicts";
import {
  CORRECTION_ACTIONS,
  DOM_MATCH_KINDS,
  FRAME_KINDS,
  GROUNDING_STATUSES,
  OBSERVATION_STATUSES,
  OCR_STATUSES,
  TEXT_DIFFERENCE_KINDS,
} from "@/features/cases/visual-model";
import { CAPABILITIES, STRATEGIES } from "@/features/discovery/discovery-view";
import { interpolate, translate, translateEnum } from "@/i18n/core";
import { en } from "@/i18n/messages/en";
import { enWave4 } from "@/i18n/messages/en-wave4";
import { enWorkflows } from "@/i18n/messages/en-workflows";
import { ru } from "@/i18n/messages/ru";
import { ruWorkflows } from "@/i18n/messages/ru-workflows";
import {
  APPROVAL_STATUSES,
  APPROVAL_TYPES,
  ARTIFACT_ROLES,
  ARTIFACT_STATUSES,
  BROWSER_ENGINES,
  CAMPAIGN_STATUSES,
  DATA_CLASSIFICATIONS,
  EXPERIMENT_KINDS,
  FINDING_STATUSES,
  FAILURE_MODES,
  FAULT_DIRECTIONS,
  FAULT_PROTOCOLS,
  FAULT_SCENARIO_KINDS,
  FIX_PROPOSAL_STATUSES,
  HANDOFF_STATUSES,
  INTEGRATION_PROVIDERS,
  INVARIANT_REVIEW_STATUSES,
  ORACLE_OUTCOMES,
  PUBLICATION_STATUSES,
  RUN_EVENT_TYPES,
  RUN_KINDS,
  RUN_STATUSES,
  STAGES,
  VARIANT_ARM_KINDS,
  VERDICTS,
  VISUAL_TIMELINE_STATUSES,
} from "@/lib/api/types";

const placeholders = (text: string) => [...text.matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort();

describe("i18n catalogs (NFR-28 translatable UI, optional Russian)", () => {
  it("NFR-28: Russian covers every English key with a non-empty string", () => {
    const enKeys = Object.keys(en).sort();
    expect(Object.keys(ru).sort()).toEqual(enKeys);
    for (const key of enKeys) {
      expect((ru as Record<string, string>)[key]?.trim(), key).toBeTruthy();
      expect((en as Record<string, string>)[key]?.trim(), key).toBeTruthy();
    }
  });

  it("NFR-28: interpolation placeholders match between locales", () => {
    for (const [key, text] of Object.entries(en)) {
      expect(placeholders((ru as Record<string, string>)[key] ?? ""), key).toEqual(placeholders(text));
    }
  });

  it("NFR-28: every API enum value has a label in both locales", () => {
    const groups: Array<[string, readonly string[]]> = [
      ["runStatus", RUN_STATUSES],
      ["verdict", VERDICTS],
      ["stage", STAGES],
      ["outcome", ORACLE_OUTCOMES],
      ["approvalType", APPROVAL_TYPES],
      ["eventType", RUN_EVENT_TYPES],
    ];
    for (const [prefix, values] of groups) {
      for (const value of values) {
        expect(`${prefix}.${value}` in en, `${prefix}.${value}`).toBe(true);
        expect(translateEnum("ru", prefix, value)).not.toBe(value);
      }
    }
  });

  it("FP-31: every enum the workflows render has an English and a Russian label", () => {
    const groups: Array<[string, readonly string[]]> = [
      ["runKind", RUN_KINDS],
      ["approvalStatus", APPROVAL_STATUSES],
      ["artifactRole", ARTIFACT_ROLES],
      ["artifactStatus", ARTIFACT_STATUSES],
      ["classification", DATA_CLASSIFICATIONS],
      ["campaignStatus", CAMPAIGN_STATUSES],
      ["findingStatus", FINDING_STATUSES],
      ["invariantStatus", INVARIANT_REVIEW_STATUSES],
      ["invariantScope", ["ui", "api", "store", "event"]],
      ["coverageMetric", ["states", "transitions", "actions", "roles", "routes", "endpoints", "branches", "lines"]],
      ["coverageSource", ["semantic_runner", "openapi", "ui_tree", "instrumentation", "unknown"]],
      ["strategy", STRATEGIES],
      ["discoveryCapability", CAPABILITIES],
      ["experimentKind", EXPERIMENT_KINDS],
      ["browser", BROWSER_ENGINES],
      ["fixStatus", FIX_PROPOSAL_STATUSES],
      ["provider", INTEGRATION_PROVIDERS],
      ["publicationStatus", PUBLICATION_STATUSES],
      ["trustVerdict", ["trusted_builtin", "trusted_pinned", "approved_unpinned", "approval_required", "rejected"]],
      ["checkConclusion", ["success", "failure", "neutral", "action_required", "skipped"]],
    ];
    for (const [prefix, values] of groups) {
      for (const value of values) {
        expect(`${prefix}.${value}` in en, `${prefix}.${value}`).toBe(true);
        expect(translateEnum("ru", prefix, value)).not.toBe(value);
      }
    }
  });

  it("[FP-31] [NFR-28] every enum the wave-4 screens render has an English and a Russian label", () => {
    const groups: Array<[string, readonly string[]]> = [
      ["handoffStatus", HANDOFF_STATUSES],
      ["armKind", VARIANT_ARM_KINDS],
      ["negativeControl", ["PASS", "FAIL", "NOT_RUN"]],
      ["faultScenario", FAULT_SCENARIO_KINDS],
      ["failureMode", FAILURE_MODES],
      ["faultProtocol", FAULT_PROTOCOLS],
      ["faultDirection", FAULT_DIRECTIONS],
      ["modality", MODALITIES],
      ["trusted", [...MODALITIES, "both"]],
      ["conflictSeverity", ["strong", "weak"]],
      ["conflictKind", CONFLICT_KINDS],
      ["confidenceImpact", CONFIDENCE_IMPACTS],
      ["checkOutcome", CHECK_OUTCOMES],
      ["visualStatus", VISUAL_TIMELINE_STATUSES],
      ["frameKind", FRAME_KINDS],
      ["ocrStatus", OCR_STATUSES],
      ["observationStatus", OBSERVATION_STATUSES],
      ["visualObservationKind", ["ocr_text", "dom_element"]],
      ["correctionAction", CORRECTION_ACTIONS],
      ["groundingStatus", GROUNDING_STATUSES],
      ["domMatch", DOM_MATCH_KINDS],
      ["textDifference", TEXT_DIFFERENCE_KINDS],
    ];
    for (const [prefix, values] of groups) {
      for (const value of values) {
        const key = `${prefix}.${value}`;
        expect(key in en, key).toBe(true);
        expect((ru as Record<string, string>)[key], key).toBeTruthy();
      }
    }
  });

  it("FP-31: workflow strings never silently override a base catalog key", () => {
    const base = readFileSync(join(process.cwd(), "src/i18n/messages/en.ts"), "utf8");
    const baseKeys = [...base.matchAll(/^ {2}"([^"]+)":/gm)].map((m) => m[1]);
    const overlap = Object.keys(enWorkflows).filter((key) => baseKeys.includes(key));
    expect(overlap).toEqual([]);
    expect(new Set(baseKeys).size).toBe(baseKeys.length);
  });

  it("FP-31: wave-4 strings never silently override an earlier catalog key", () => {
    const base = readFileSync(join(process.cwd(), "src/i18n/messages/en.ts"), "utf8");
    const earlier = new Set([...[...base.matchAll(/^ {2}"([^"]+)":/gm)].map((m) => m[1]), ...Object.keys(enWorkflows)]);
    expect(Object.keys(enWave4).filter((key) => earlier.has(key))).toEqual([]);
  });

  it("NFR-28: interpolates variables and leaves unknown placeholders intact", () => {
    expect(interpolate("{a} of {b} ({c})", { a: 1, b: "3" })).toBe("1 of 3 ({c})");
    expect(translate("ru", "verify.replays", { matched: 3, total: 3 })).toContain("3/3");
  });

  it("NFR-28: unknown future enum values fall back to the raw value; empty renders a dash", () => {
    expect(translateEnum("en", "verdict", "SOMETHING_NEW")).toBe("SOMETHING_NEW");
    expect(translateEnum("en", "verdict", null)).toBe("—");
  });

  it("[NFR-28] Russian workflow strings use the established terms: кейс, одобрение, материалы", () => {
    // Regression for 0b27aea: the workflow catalog called a case «дело», an approval «согласование» and
    // pointed to the evidence tab as «Доказательства», unlike the base catalog and the navigation.
    const delo = /(?<![а-яё])дел(о|а|у|ом|е|ам|ами|ах)(?![а-яё])/i;
    const soglasovanie = /согласовани[а-яё]*/i;
    for (const [key, text] of Object.entries(ruWorkflows)) {
      expect(text, key).not.toMatch(delo);
      expect(text, key).not.toMatch(soglasovanie);
    }
    const catalog = ru as Record<string, string>;
    expect(catalog["runs.col.case"]).toBe("Кейс");
    expect(catalog["finding.openCase"]).toBe("Открыть кейс");
    expect(catalog["approvals.count"]).toBe("Показано одобрений: {count}.");
    expect(catalog["fix.prApproval"]).toBe("Pull request требует одобрения");
    expect(catalog["lab.noMedia"]).toContain(`«${catalog["case.tab.evidence"]}»`);
  });

  it("TH-17: a finished run is labelled neutrally, never as success", () => {
    expect(en["runStatus.COMPLETED"]).toBe("Finished");
    expect(ru["runStatus.COMPLETED"]).not.toMatch(/успех/i);
  });
});
