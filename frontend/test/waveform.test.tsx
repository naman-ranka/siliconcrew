import { describe, it, expect, beforeEach, vi } from "vitest";
import { render, screen } from "@testing-library/react";

vi.mock("@/lib/api", () => ({
  projectsApi: {},
  sessionsApi: {},
  chatApi: {},
  workspaceApi: { listWaveforms: vi.fn().mockResolvedValue([]), getWaveform: vi.fn(), downloadRawFile: vi.fn().mockResolvedValue(undefined) },
  workbenchApi: {},
}));

import { useStore } from "@/lib/store";
import { WaveformViewer } from "@/components/artifacts/WaveformViewer";

const SESSION = { id: "s1", name: "s1", model_name: "x", project_id: null, created_at: null, updated_at: null, total_tokens: 0, total_cost: 0 };

beforeEach(() => {
  useStore.setState({
    currentSession: SESSION as any,
    waveformFiles: ["sim_runs/sim_0001/counter.vcd"],
    selectedWaveform: "sim_runs/sim_0001/counter.vcd",
    // ps timescale: endtime 112000 ticks, 1e-12 s/tick. count steps by 2 (bug).
    waveformData: {
      filename: "counter.vcd",
      endtime: 112000,
      timescale: "1ps",
      unitSeconds: 1e-12,
      signalCount: 2,
      signals: [
        { name: "clk", full_name: "counter_tb.clk", scope: "counter_tb", width: 1, isBus: false, times: [0, 5000, 10000], values: [0, 1, 0], valuesStr: ["0", "1", "0"], xFlags: [false, false, false] },
        {
          name: "count", full_name: "counter_tb.count", scope: "counter_tb", width: 8, isBus: true,
          times: [0, 15000, 112000], values: [0, 2, 20],
          valuesStr: ["00000000", "00000010", "00010100"], xFlags: [false, false, false],
        },
      ],
    } as any,
    runs: [
      { id: "sim_0001", kind: "sim", status: "failed", createdAt: null, top: "counter_tb", pinned: false, vcdPath: "sim_runs/sim_0001/counter.vcd", failure: { type: "test_failed", timeNs: 112 } },
    ] as any,
    selectedRunId: "sim_0001",
  });
});

describe("WaveformViewer", () => {
  it("renders the scope tree and signals", () => {
    render(<WaveformViewer />);
    expect(screen.getByText("counter_tb")).toBeInTheDocument();
    expect(screen.getByText("count")).toBeInTheDocument();
    expect(screen.getByText(/2 scopes|signals/)).toBeInTheDocument();
  });

  it("shows the failure cursor time and the value-at-cursor (the bug value)", () => {
    render(<WaveformViewer />);
    // failure cursor chip at 112ns
    expect(screen.getByText(/fail @ 112ns/)).toBeInTheDocument();
    // value-at-cursor for the count bus at t=112ns is 20 → 0x14 (ns→ps mapping
    // resolves the cursor to tick 112000, the last change)
    expect(screen.getByText("=0x14")).toBeInTheDocument();
  });

  it("dedups aliased nets (same leaf + identical tv across scopes renders once)", () => {
    // The dut copy of `count` is an exact alias of the tb copy → must collapse.
    useStore.setState({
      waveformData: {
        filename: "counter.vcd",
        endtime: 112000,
        timescale: "1ps",
        unitSeconds: 1e-12,
        signalCount: 3,
        signals: [
          { name: "clk", full_name: "counter_tb.clk", scope: "counter_tb", width: 1, isBus: false, times: [0, 5000], values: [0, 1], valuesStr: ["0", "1"], xFlags: [false, false] },
          { name: "count", full_name: "counter_tb.count", scope: "counter_tb", width: 8, isBus: true, times: [0, 15000, 112000], values: [0, 2, 20], valuesStr: ["0", "2", "20"], xFlags: [false, false, false] },
          { name: "count", full_name: "counter_tb.dut.count", scope: "counter_tb.dut", width: 8, isBus: true, times: [0, 15000, 112000], values: [0, 2, 20], valuesStr: ["0", "2", "20"], xFlags: [false, false, false] },
        ],
      } as any,
    });
    render(<WaveformViewer />);
    expect(screen.getAllByText("count")).toHaveLength(1);
  });

  it("lists signals that change before constants within a scope, keeping order otherwise", () => {
    const sig = (name: string, values: number[]) => ({
      name, full_name: `tb.${name}`, scope: "tb", width: 1, isBus: false,
      times: values.map((_, i) => i * 1000), values, valuesStr: values.map(String), xFlags: values.map(() => false),
    });
    useStore.setState({
      waveformData: {
        filename: "counter.vcd", endtime: 5000, timescale: "1ps", unitSeconds: 1e-12, signalCount: 5,
        signals: [sig("C_BIN_A", [3]), sig("CPB", [16, 16]), sig("clk", [0, 1, 0]), sig("NBINS", [12]), sig("rx", [1, 0])],
      } as any,
    });
    render(<WaveformViewer />);
    const order = ["C_BIN_A", "CPB", "clk", "NBINS", "rx"]
      .map((n) => [n, screen.getByText(n)] as const)
      .sort(([, a], [, b]) => (a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1))
      .map(([n]) => n);
    expect(order).toEqual(["clk", "rx", "C_BIN_A", "CPB", "NBINS"]);
  });

  it("surfaces the backend too-large signal instead of an empty 'no signals' state", () => {
    // Backend caps VCD parsing at 25 MB and returns tooLarge + size with no
    // signals. The viewer must own that honestly, not fall through to the normal
    // renderer (which would show "No signals found" / "0 signals" / "End: null").
    useStore.setState({
      waveformData: {
        filename: "sim_runs/sim_0009/huge.vcd",
        tooLarge: true,
        size: 31_457_280, // 30 MB
        endtime: null,
        timescale: null,
        unitSeconds: null,
        signalCount: 0,
        signals: [],
      } as any,
    });
    render(<WaveformViewer />);
    expect(screen.getByTestId("waveform-too-large")).toBeInTheDocument();
    expect(screen.getByText(/too large to render/i)).toBeInTheDocument();
    expect(screen.getByText(/30\.0 MB/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /download/i })).toBeInTheDocument();
    // The dishonest empty state must NOT appear.
    expect(screen.queryByText(/No signals found/i)).not.toBeInTheDocument();
  });

  it("follows the selected run's VCD even when another VCD is already loaded", async () => {
    const { selectWaveform } = useStore.getState();
    const spy = vi.fn(selectWaveform);
    useStore.setState({ selectWaveform: spy as any });
    const { rerender } = render(<WaveformViewer />);
    spy.mockClear();
    // Select a different sim run whose VCD differs from the loaded one.
    useStore.setState({
      runs: [
        { id: "sim_0003", kind: "sim", status: "failed", createdAt: null, top: "counter_tb", pinned: false, vcdPath: "sim_runs/sim_0003/counter.vcd", failure: { type: "test_failed", timeNs: 50 } },
      ] as any,
      selectedRunId: "sim_0003",
    });
    rerender(<WaveformViewer />);
    expect(spy).toHaveBeenCalledWith("sim_runs/sim_0003/counter.vcd");
  });
});
