// SPDX-License-Identifier: Apache-2.0
import { describe, expect, it } from "vitest";

import { can } from "@/lib/permissions";
import { toneFor } from "@/lib/status";

describe("status tones and UI permissions", () => {
  it("TH-17: only VERIFIED_REPRODUCTION is shown as success; COMPLETED status is neutral", () => {
    expect(toneFor("verdict", "VERIFIED_REPRODUCTION")).toBe("ok");
    expect(toneFor("verdict", "FLAKY")).not.toBe("ok");
    expect(toneFor("verdict", "SYMPTOM_REPRODUCED")).not.toBe("ok");
    expect(toneFor("runStatus", "COMPLETED")).toBe("neutral");
    expect(toneFor("runStatus", "FAILED")).toBe("danger");
    expect(toneFor("verdict", "UNKNOWN_VALUE")).toBe("neutral");
  });

  it("FR-01: role-based affordances hide actions the role cannot perform (server still enforces)", () => {
    expect(can("owner", "project:admin")).toBe(true);
    expect(can("developer", "project:admin")).toBe(false);
    expect(can("reviewer", "approval:decide")).toBe(true);
    expect(can("reviewer", "run:write")).toBe(false);
    expect(can("operator", "case:write")).toBe(false);
    expect(can("agent", "approval:decide")).toBe(false);
    expect(can(null, "case:write")).toBe(true);
  });
});
