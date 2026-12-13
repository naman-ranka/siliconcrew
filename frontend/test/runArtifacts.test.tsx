import { describe, it, expect, beforeEach, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";

const { listLayouts, getWaveform } = vi.hoisted(() => ({ listLayouts: vi.fn(), getWaveform: vi.fn() }));
const { openArtifact } = vi.hoisted(() => ({ openArtifact: vi.fn() }));

vi.mock("@/lib/api", () => ({
  projectsApi: {},
  sessionsApi: {},
  chatApi: {},
  workspaceApi: { listLayouts, getWaveform, listWaveforms: vi.fn().mockResolvedValue([]) },
  workbenchApi: {},
}));
vi.mock("@/lib/openArtifact", async (orig) => ({
  ...(await orig<typeof import("@/lib/openArtifact")>()),
  openArtifact,
}));
vi.mock("@/components/artifacts/LayoutViewer", () => ({
  LayoutViewer: () => <div>layout-viewer</div>,
}));

import { useStore } from "@/lib/store";
import { artifactAvailability, primaryArtifactKey } from "@/lib/runArtifacts";
import { RunsPane } from "@/components/workbench/RunsPane";
import { WaveArtifact } from "@/components/workbench/viewers/WaveArtifact";
import { LayoutArtifact } from "@/components/workbench/viewers/LayoutArtifact";
import { OpenArtifactButton } from "@/components/chat/ToolCallCard";
import type { RunSummary } from "@/types";

const SESSION = { id: "s1", name: "s1", model_name: "x", project_id: null, created_at: null, updated_at: null, total_tokens: 0, total_cost: 0 };

const SIM_OK: RunSummary = {
  id: "sim_0001", kind: "sim", status: "passed", createdAt: null, top: "tb", pinned: false,
  vcdPath: "sim_runs/sim_0001/d.vcd", waveform: { available: true, reason: null },
};
const SIM_NO_VCD: RunSummary = {
  id: "sim_0002", kind: "sim", status: "passed", createdAt: null, top: "tb", pinned: false,
  vcdPath: "", waveform: { available: false, reason: "not_recorded" },
};
const SIM_EXAMPLE: RunSummary = {
  id: "sim_0007", kind: "sim", status: "passed", createdAt: null, top: "tb", pinned: false,
  vcdPath: "sim_runs/sim_0007/tb.vcd", waveform: { available: false, reason: "not_included" },
};
const SYNTH_OK: RunSummary = {
  id: "synth_0001", kind: "synth", status: "passed", createdAt: null, top: "t", pinned: false,
  layout: { available: true, reason: null },
};
const SYNTH_EXAMPLE: RunSummary = {
  id: "synth_0003", kind: "synth", status: "passed", createdAt: null, top: "t", pinned: false,
  layout: { available: false, reason: "not_fetched" },
};
const SIM_LEGACY: RunSummary = {
  // An older backend that does not report availability: unknown, not absent.
  id: "sim_0009", kind: "sim", status: "passed", createdAt: null, top: "tb", pinned: false,
  vcdPath: "sim_runs/sim_0009/d.vcd",
};

beforeEach(() => {
  openArtifact.mockReset();
  listLayouts.mockReset();
  getWaveform.mockReset();
  useStore.setState({
    currentSession: SESSION as any,
    runs: [SIM_OK, SIM_NO_VCD, SIM_EXAMPLE, SYNTH_OK, SYNTH_EXAMPLE, SIM_LEGACY],
    runsLoading: false,
    artifactCache: {},
  } as any);
});

describe("artifactAvailability / primaryArtifactKey", () => {
  const runs = [SIM_OK, SIM_NO_VCD, SIM_EXAMPLE, SYNTH_OK, SYNTH_EXAMPLE, SIM_LEGACY];
  it("only a real waveform/layout is available", () => {
    expect(artifactAvailability("wave:sim_0001", runs).available).toBe(true);
    expect(artifactAvailability("wave:sim_0002", runs)).toEqual({ available: false, reason: "No waveform for this run" });
    expect(artifactAvailability("wave:sim_0007", runs)).toEqual({
      available: false,
      reason: "Waveform not included in this example",
    });
    expect(artifactAvailability("layout:synth_0001", runs).available).toBe(true);
    expect(artifactAvailability("layout:synth_0003", runs)).toEqual({
      available: false,
      reason: "Layout not included in this example",
    });
  });
  it("unknown runs, legacy payloads and other kinds are not second-guessed", () => {
    expect(artifactAvailability("wave:sim_0009", runs).available).toBe(true);
    expect(artifactAvailability("wave:sim_4242", runs).available).toBe(true);
    expect(artifactAvailability("report:sim_0002", runs).available).toBe(true);
  });
  it("a sim without a waveform opens its report instead", () => {
    expect(primaryArtifactKey(SIM_OK)).toBe("wave:sim_0001");
    expect(primaryArtifactKey(SIM_NO_VCD)).toBe("report:sim_0002");
    expect(primaryArtifactKey(SIM_EXAMPLE)).toBe("report:sim_0007");
    expect(primaryArtifactKey(SYNTH_OK)).toBe("report:synth_0001");
  });
});

describe("RunsPane offers no dead waveform/layout buttons", () => {
  it("disables the glyph with an honest reason and does not open anything", () => {
    render(<RunsPane />);
    const live = screen.getByTestId("run-waveform-sim_0001");
    expect(live).not.toHaveAttribute("aria-disabled");
    fireEvent.click(live);
    expect(openArtifact).toHaveBeenCalledWith("s1", "wave:sim_0001");

    openArtifact.mockReset();
    const dead = screen.getByTestId("run-waveform-sim_0002");
    expect(dead).toHaveAttribute("aria-disabled", "true");
    expect(dead.getAttribute("title")).toMatch(/No waveform for this run/);
    fireEvent.click(dead);
    expect(openArtifact).not.toHaveBeenCalled();

    const layout = screen.getByTestId("run-layout-synth_0003");
    expect(layout).toHaveAttribute("aria-disabled", "true");
    expect(layout.getAttribute("title")).toMatch(/fetch the example binaries/);
    expect(screen.getByTestId("run-layout-synth_0001")).not.toHaveAttribute("aria-disabled");
  });

  it("clicking a sim row without a waveform opens its report", () => {
    render(<RunsPane />);
    fireEvent.click(screen.getByRole("button", { name: "Open run sim_0002" }));
    expect(openArtifact).toHaveBeenCalledWith("s1", "report:sim_0002");
  });
});

describe("chat Open-artifact chip", () => {
  it("is a disabled chip with the reason when the run has no waveform", () => {
    render(<OpenArtifactButton artifactKey="wave:sim_0007" />);
    expect(screen.queryByTestId("tool-open-artifact")).toBeNull();
    expect(screen.getByTestId("tool-open-artifact-unavailable")).toHaveTextContent(
      "Waveform not included in this example"
    );
  });
  it("stays a live button when the waveform exists", () => {
    render(<OpenArtifactButton artifactKey="wave:sim_0001" />);
    expect(screen.getByTestId("tool-open-artifact")).toHaveTextContent("Open waveform");
  });
});

describe("viewers explain a forked example's missing binaries", () => {
  it("WaveArtifact: 'not included in this example', no fetch, no 'File not found'", () => {
    render(<WaveArtifact runId="sim_0007" />);
    expect(screen.getByText("Waveform not included in this example")).toBeInTheDocument();
    expect(screen.queryByText(/Couldn't load the waveform/)).toBeNull();
    expect(getWaveform).not.toHaveBeenCalled();
  });
  it("LayoutArtifact: same honest copy, never another run's GDS", async () => {
    listLayouts.mockResolvedValue({ layouts: ["synth_runs/synth_0001/x/6_final.gds"], missing_binaries: [] });
    render(<LayoutArtifact runId="synth_0003" />);
    expect(await screen.findByText("Layout not included in this example")).toBeInTheDocument();
    expect(screen.queryByText("layout-viewer")).toBeNull();
  });
});
