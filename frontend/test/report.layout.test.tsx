import { describe, it, expect, beforeEach, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";

vi.mock("@/lib/api", () => ({
  projectsApi: {},
  sessionsApi: {},
  chatApi: {},
  workspaceApi: {},
  workbenchApi: {},
}));

import { useStore } from "@/lib/store";
import { DesignReportView } from "@/components/workbench/report/DesignReportView";
import { SlackPill } from "@/components/workbench/RunsPane";
import {
  evenColumns,
  formatDelta,
  formatQuantity,
  formatUnit,
  formatValueUnit,
  orderMetrics,
  qualifierShown,
  staleSummary,
} from "@/components/workbench/report/format";
import { clone } from "./support/reportFixtures";
import SPI from "./support/spiDesignReport.json";
import type { DesignReport } from "@/types";

// A real design report (spi_master, edited after its runs: every row stale).
const spi = () => clone(SPI as unknown as DesignReport);

const SESSION = {
  id: "s1", name: "s1", model_name: "x", project_id: null, created_at: null,
  updated_at: null, total_tokens: 0, total_cost: 0,
};

function renderDesign(report: DesignReport) {
  return render(<DesignReportView report={report} onRefresh={() => {}} busy={false} fetchedAt={Date.now()} error={null} />);
}

beforeEach(() => {
  useStore.setState({ currentSession: SESSION as any, runs: [], artifactCache: {} });
});

describe("numbers as a designer reads them", () => {
  it("units: um2 / um^2 → µm²", () => {
    expect(formatUnit("um2")).toBe("µm²");
    expect(formatUnit("um^2")).toBe("µm²");
    expect(formatUnit("ns")).toBe("ns");
  });

  it("precision: whole µm² for area, 3 decimals for slack, 3 sig figs for power", () => {
    expect(formatValueUnit(2827.712, "um2", "area")).toBe("2,828 µm²");
    expect(formatQuantity(7.54, "ns", "worst_slack")).toBe("+7.540");
    expect(formatQuantity(-0.1234, "ns", "worst_slack")).toBe("-0.123");
    expect(formatQuantity(0, "ns", "tns")).toBe("0");
    expect(formatValueUnit(0.5641, "mW", "power")).toBe("0.564 mW");
    expect(formatValueUnit(12.345, "mW", "power")).toBe("12.3 mW");
    expect(formatValueUnit(10, "ns", "clock_period")).toBe("10 ns");
    expect(formatValueUnit(2.46, "ns", "min_period")).toBe("2.46 ns");
    expect(formatValueUnit(171, "", "cells")).toBe("171");
  });

  it("a slack delta is read in ns, never as a % of the slack", () => {
    expect(formatDelta({ id: "worst_slack", label: "", value: 1, unit: "ns", delta: 0.25, delta_pct: 33 })).toBe("+0.250 ns");
    expect(formatDelta({ id: "area", label: "", value: 1, unit: "um2", delta: -40, delta_pct: -3.14 })).toBe("−3.1%");
  });

  it("hides bookkeeping qualifiers, keeps the ones that change the reading", () => {
    expect(qualifierShown("last of 8")).toBeNull();
    expect(qualifierShown("clamped by ORFS: positive slack reads 0")).toBe("clamped by ORFS: positive slack reads 0");
    expect(qualifierShown("TT (typical)")).toBe("TT (typical)");
  });

  it("key metrics lead; rows are even (never 5 + 2)", () => {
    const ids = orderMetrics(spi().metrics!.items).map((m) => m.id);
    expect(ids.slice(0, 5)).toEqual(["area", "cells", "worst_slack", "fmax", "power"]);
    expect(evenColumns(7, 5)).toBe(4); // 4 + 3, not 5 + 2
    expect(evenColumns(7, 7)).toBe(7);
    expect(evenColumns(7, 3)).toBe(3); // 3 + 3 + 1 is unavoidable at 3 wide...
    expect(evenColumns(6, 5)).toBe(3); // 3 + 3
    expect(evenColumns(2, 9)).toBe(2);
  });
});

describe("design report rows (live spi_master payload)", () => {
  it("groups children that inherit staleness under their parent's root cause: one line", () => {
    // Review 2 (PR 145), extra C: the backend sends freshness_root_reason.
    const rep = spi();
    for (const c of rep.checks) if (c.freshness === "stale") c.freshness_root_reason = "spi_master.v changed";
    if (rep.metrics) rep.metrics.freshness_root_reason = "spi_master.v changed";
    renderDesign(rep);
    const banner = screen.getByTestId("report-stale-banner");
    expect(banner.querySelectorAll("p")).toHaveLength(1);
    expect(banner).toHaveTextContent("9 results are stale: spi_master.v changed after they ran. Re-run to refresh.");
    // The re-timed row is covered by that line: no inline reason of its own.
    expect(within(screen.getByTestId("report-check-timing")).queryByTestId("row-stale-reason")).toBeNull();
  });

  it("says a shared stale reason once in a banner; rows keep only the chip", () => {
    renderDesign(spi());
    const banner = screen.getByTestId("report-stale-banner");
    // An older backend (no freshness_root_reason): two lines, one per reason.
    // 5 checks + the metrics block share "spi_master.v changed"; spec borrows its run's reason.
    expect(banner).toHaveTextContent("7 results are stale: spi_master.v changed after they ran. Re-run to refresh.");
    expect(banner).toHaveTextContent("2 results are stale: synth_0001 is stale (spi_master.v changed). Re-run to refresh.");
    const lint = screen.getByTestId("report-check-lint");
    expect(within(lint).queryByText("spi_master.v changed")).toBeNull();
    expect(within(lint).queryByTestId("row-stale-reason")).toBeNull();
    // The reason stays available on the chip.
    expect(within(lint).getByText("stale").getAttribute("title")).toMatch(/spi_master.v changed/);
    expect(screen.getByTestId("report-stale-footnote")).toBeInTheDocument();
  });

  it("every stale row has a reason: a spec row without one borrows its run's", () => {
    const r = spi();
    expect(r.spec[0].freshness_reason).toBeUndefined();
    const s = staleSummary(r);
    expect(s.total).toBe(9);
    expect(s.shared.map((x) => x.reason)).not.toContain("inputs changed since it ran");
    renderDesign(r);
    const chip = within(screen.getByTestId("report-spec-clock_period")).getByText("stale");
    expect(chip.getAttribute("title")).toMatch(/spi_master.v changed/);
  });

  it("a reason that differs from the banner's is said inline", () => {
    const r = spi();
    r.checks[0].freshness_reason = "constraints.sdc changed";
    renderDesign(r);
    expect(within(screen.getByTestId("report-check-lint")).getByTestId("row-stale-reason")).toHaveTextContent(
      "stale: constraints.sdc changed"
    );
  });

  it("no stale rows: no banner, no footnote", () => {
    const r = spi();
    for (const c of r.checks) { c.freshness = "current"; c.freshness_reason = ""; }
    for (const s of r.spec) s.freshness = "current";
    r.metrics!.freshness = "current";
    renderDesign(r);
    expect(screen.queryByTestId("report-stale-banner")).toBeNull();
    expect(screen.queryByTestId("report-stale-footnote")).toBeNull();
  });

  it("a 'none' check that never ran says 'no verdict' + reason and shows NO freshness chip", () => {
    const r = spi();
    const eq = r.checks.find((c) => c.id === "equiv")!;
    eq.freshness = null;
    eq.freshness_reason = null;
    renderDesign(r);
    const row = screen.getByTestId("report-check-equiv");
    expect(row).toHaveTextContent("no verdict: this flow does not run an equivalence check");
    expect(row.querySelector("[data-freshness]")).toBeNull();
  });

  it("run ids never wrap: truncated with the full id in the title", () => {
    renderDesign(spi());
    const btn = within(screen.getByTestId("report-check-timing")).getByRole("button", { name: "synth_0001.sta_0001" });
    expect(btn.className).toContain("truncate");
    expect(btn.className).toContain("whitespace-nowrap");
    expect(btn.getAttribute("title")).toContain("synth_0001.sta_0001");
  });

  it("wording: spec says 'min period', header counts manifest files, area in µm²", () => {
    renderDesign(spi());
    expect(screen.getByTestId("report-spec-clock_period")).toHaveTextContent("target 10 ns · min period 2.07 ns");
    expect(screen.getByTestId("report-spec-clock_period")).not.toHaveTextContent("achieved");
    expect(screen.getByTestId("report-design-meta")).toHaveTextContent("2 design files in the manifest");
    const area = screen.getByTestId("report-metrics").querySelector('[data-metric="area"]')!;
    expect(area).toHaveTextContent("1,578µm²");
    // The corner is said once in the section header, not on every card.
    expect(screen.getByTestId("report-metrics-aside")).toHaveTextContent("TT (typical) corner");
    expect(screen.queryByTestId("metric-qualifier-fmax")).toBeNull();
    expect(screen.getByTestId("report-metrics-aside")).toHaveTextContent("no earlier synthesis to compare");
  });

  it("uses the backend's measured_label when it sends one", () => {
    const r = spi();
    r.spec[0].derived = true;
    r.spec[0].measured_label = "target minus slack";
    renderDesign(r);
    const row = screen.getByTestId("report-spec-clock_period");
    expect(row).toHaveTextContent("target 10 ns · target minus slack 2.07 ns");
    expect(row).not.toHaveTextContent("(target − slack)");
  });

  it("deltas name the run they compare to", () => {
    const r = spi();
    r.metrics!.baseline_run_id = "synth_0000";
    r.metrics!.items[0].delta = -50;
    r.metrics!.items[0].delta_pct = -3.1;
    r.metrics!.items[0].improved = true;
    renderDesign(r);
    expect(screen.getByTestId("report-metrics-aside")).toHaveTextContent("Δ vs synth_0000");
    const d = screen.getByTestId("metric-delta-area");
    expect(d).toHaveTextContent("Δ −3.1%");
    expect(d.getAttribute("title")).toBe("change vs synth_0000");
  });

  it("runs and records: runs the report says are stale carry a stale chip", () => {
    renderDesign(spi());
    expect(within(screen.getByTestId("report-record-synth_0001")).getByTestId("run-stale-chip")).toBeInTheDocument();
    // An older lint that holds no row: the report says nothing about it.
    expect(within(screen.getByTestId("report-record-lint-6d3174d2")).queryByTestId("run-stale-chip")).toBeNull();
  });
});

describe("Runs dock slack pill", () => {
  it("shows the honest worst slack, not ORFS's clamped WNS", () => {
    render(<SlackPill ppa={{ wnsNs: 0, worstSlackNs: 7.54, timingCorner: "TT (typical)" }} />);
    const pill = screen.getByTestId("run-slack-pill");
    expect(pill).toHaveTextContent("+7.540 ns");
    expect(pill.getAttribute("title")).toBe("Worst slack (TT (typical))");
  });

  it("falls back to WNS and says it is clamped", () => {
    render(<SlackPill ppa={{ wnsNs: 0 }} />);
    const pill = screen.getByTestId("run-slack-pill");
    expect(pill).toHaveTextContent("WNS 0 ns");
    expect(pill.getAttribute("title")).toMatch(/clamped/);
  });
});
