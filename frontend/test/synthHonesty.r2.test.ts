import { describe, it, expect } from "vitest";
import { deltaClass } from "@/components/workbench/CompareDialog";

// Persona round 2: Compare colored a TNS improvement (-0.14 -> 0 ns, "+100%")
// red while the same WNS improvement was green. OpenSTA TNS is signed (<= 0).
describe("Compare delta colors", () => {
  it("TNS moving toward 0 (positive delta) is an improvement, like WNS", () => {
    expect(deltaClass("TNS (ns)", 100)).toBe("text-status-pass");
    expect(deltaClass("WNS (ns)", 100)).toBe("text-status-pass");
    expect(deltaClass("TNS (ns)", -50)).toBe("text-status-fail");
  });
  it("area and power stay smaller-is-better", () => {
    expect(deltaClass("Area (um2)", -10)).toBe("text-status-pass");
    expect(deltaClass("Power (mW)", 10)).toBe("text-status-fail");
  });
});

import { okWord } from "@/components/workbench/LivePill";

// Persona round 2: a just-dispatched synthesis read "Synth synth_0003 · done"
// next to its own "running" chip.
describe("LivePill wording for async dispatch", () => {
  it("a dispatch that returned ok says started, not done", () => {
    expect(okWord("start_synthesis")).toBe("started");
    expect(okWord("retry_pd")).toBe("started");
    expect(okWord("linter_tool")).toBe("done");
  });
});
