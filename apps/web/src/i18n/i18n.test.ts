import { describe, expect, it } from "vitest";

import { interpolate, translate, translateEnum } from "@/i18n/core";
import { en } from "@/i18n/messages/en";
import { ru } from "@/i18n/messages/ru";
import { APPROVAL_TYPES, ORACLE_OUTCOMES, RUN_EVENT_TYPES, RUN_STATUSES, STAGES, VERDICTS } from "@/lib/api/types";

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

  it("NFR-28: interpolates variables and leaves unknown placeholders intact", () => {
    expect(interpolate("{a} of {b} ({c})", { a: 1, b: "3" })).toBe("1 of 3 ({c})");
    expect(translate("ru", "verify.replays", { matched: 3, total: 3 })).toContain("3/3");
  });

  it("NFR-28: unknown future enum values fall back to the raw value; empty renders a dash", () => {
    expect(translateEnum("en", "verdict", "SOMETHING_NEW")).toBe("SOMETHING_NEW");
    expect(translateEnum("en", "verdict", null)).toBe("—");
  });

  it("TH-17: a finished run is labelled neutrally, never as success", () => {
    expect(en["runStatus.COMPLETED"]).toBe("Finished");
    expect(ru["runStatus.COMPLETED"]).not.toMatch(/успех/i);
  });
});
