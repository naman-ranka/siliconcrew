import { describe, expect, it } from "vitest";
import { pillHeadline, toolLabel } from "@/components/workbench/LivePill";

// Issue #87 (related cosmetic): the pill concatenated the tool label with the
// event's runId unconditionally, so a gate-level sim of synth_0003's netlist
// rendered as "Sim synth_0003", which reads as a mislabeled synth run.
describe("pillHeadline", () => {
  it("names the sim run for an RTL sim", () => {
    expect(pillHeadline("run_simulation", "sim_0004")).toBe("Sim sim_0004");
  });

  it("says a post-synth sim ran on a synth run's netlist", () => {
    expect(pillHeadline("run_simulation", "synth_0003")).toBe("Sim (synth_0003 netlist)");
  });

  it("keeps synth and P&R runs as they were", () => {
    expect(pillHeadline("start_synthesis", "synth_0003")).toBe("Synth synth_0003");
    expect(pillHeadline("retry_pd", "synth_0004")).toBe("P&R synth_0004");
  });

  it("drops a missing runId instead of leaving a trailing space", () => {
    expect(pillHeadline("write_file", null)).toBe("Write");
    expect(pillHeadline("linter_tool")).toBe("Lint");
  });
});

// UI review P0 #5: a forked example's old event log names a tool that no longer
// exists; the pill showed the raw function name ("generate_report_tool").
describe("toolLabel never shows a raw function name", () => {
  it("labels an unknown/retired tool the way the palette would", () => {
    expect(pillHeadline("generate_report_tool", "synth_0003")).toBe("Generate Report synth_0003");
  });
  it("labels a live tool without a short label like the Command Surface does", () => {
    expect(toolLabel("get_synthesis_status")).toBe("Get Synthesis Status");
  });
  it("keeps the short labels and survives a degenerate name", () => {
    expect(toolLabel("run_simulation")).toBe("Sim");
    expect(toolLabel("_")).toBe("_");
  });
});
