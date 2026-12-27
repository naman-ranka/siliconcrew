import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor, act } from "@testing-library/react";
import type { Project, Session, TemplateSummary, WorkspaceRunFacts } from "@/types";
import { simCell, synthCell } from "@/components/launcher/WorkspaceRow";

// Bench UI PR 1 (plans/bench-ui.md): the home page. Search focused on load,
// type + Enter opens the first VISIBLE row, ↑↓ move, one click opens
// `/w/{sid}` (no posture), per-RUN facts from /api/run-facts loaded once and
// on window focus (never polled), quiet empty state with example chips, and
// the examples gallery's honest-offline slot.

const push = vi.fn();
const runFacts = vi.fn();
const loadTemplates = vi.fn();
let storeState: Record<string, unknown>;

vi.mock("next/navigation", () => ({ useRouter: () => ({ push, replace: vi.fn() }) }));
vi.mock("@/lib/auth", () => ({ useAuth: () => ({ enabled: false, status: "anonymous", signIn: vi.fn() }) }));
vi.mock("@/lib/store", () => ({
  useStore: Object.assign((sel?: (s: unknown) => unknown) => (sel ? sel(storeState) : storeState), {
    getState: () => storeState,
    setState: (p: Record<string, unknown>) => Object.assign(storeState, p),
  }),
}));
vi.mock("@/lib/api", () => ({
  sessionsApi: { runFacts: () => runFacts(), patch: vi.fn() },
  threadsApi: { create: vi.fn(), list: vi.fn().mockResolvedValue([]) },
  workbenchApi: { uploadFiles: vi.fn(), getManifest: vi.fn().mockResolvedValue({ files: [] }) },
}));
vi.mock("@/components/branding/Logo", () => ({ Logo: () => <div /> }));
vi.mock("@/components/auth/AccountChip", () => ({ AccountChip: () => <div /> }));
vi.mock("@/components/workbench/ThemeToggle", () => ({ ThemeToggle: () => <div /> }));
vi.mock("@/components/launcher/CreateSessionModal", () => ({
  CreateSessionModal: () => <div data-testid="create-modal" />,
}));
vi.mock("@/components/launcher/TemplatePreview", () => ({
  TemplatePreview: ({ template }: { template: TemplateSummary }) => (
    <div data-testid="template-preview">{template.name}</div>
  ),
}));

import { Launcher } from "@/components/launcher/Launcher";

const session = (id: string, updated: string, over: Partial<Session> = {}): Session => ({
  id,
  name: null,
  model_name: null,
  project_id: null,
  created_at: updated,
  updated_at: updated,
  total_tokens: 0,
  total_cost: 0,
  thread_count: 0,
  ...over,
});

const tpl = (id: string, name: string): TemplateSummary => ({
  id,
  name,
  description: "d",
  highlights: [],
  top_module: id,
  platform: "sky130hd",
  source_note: null,
  file_count: 1,
  run_count: 1,
});

const FACTS: Record<string, WorkspaceRunFacts> = {
  uart: {
    top: "uart_core",
    clockNs: 10,
    lastSim: { runId: "sim_0007", status: "passed", mode: "post_synth", createdAt: "2026-12-03T05:00:00Z" },
    lastSynth: {
      runId: "synth_0003",
      status: "completed",
      createdAt: "2026-12-03T05:08:50Z",
      worstSlackNs: 7.54,
      cells: 303,
      areaUm2: 2827.7,
      powerMw: 0.564,
    },
  },
  fifo: { top: "sync_fifo", clockNs: 10, lastSim: null, lastSynth: null },
};

const BASE = {
  sessions: [] as Session[],
  projects: [] as Project[],
  sessionsLoading: false,
  sessionsError: null,
  loadSessions: vi.fn(),
  loadProjects: vi.fn(),
  deleteSession: vi.fn(),
  deleteProject: vi.fn(),
  renameSession: vi.fn(),
  renameProject: vi.fn(),
  createProject: vi.fn(),
  moveSession: vi.fn(),
  templates: [] as TemplateSummary[],
  templatesError: null as string | null,
  loadTemplates,
  forkTemplate: vi.fn(),
};

const WITH_WORK = {
  ...BASE,
  sessions: [
    session("fifo", "2026-12-01T00:00:00Z"),
    session("uart", "2026-12-05T00:00:00Z"),
    session("alu", "2026-12-03T00:00:00Z", { project_id: "g1" }),
  ],
};

beforeEach(() => {
  push.mockReset();
  loadTemplates.mockReset();
  runFacts.mockReset().mockResolvedValue(FACTS);
  storeState = { ...BASE };
});

const search = () => screen.getByTestId("workspace-search");

describe("Home — open a workspace fast", () => {
  it("focuses the search on load", () => {
    storeState = { ...WITH_WORK };
    render(<Launcher />);
    expect(document.activeElement).toBe(search());
  });

  it("Enter opens the first visible (most recent) row at /w/{sid}, no view param", () => {
    storeState = { ...WITH_WORK };
    render(<Launcher />);
    fireEvent.keyDown(search(), { key: "Enter" });
    expect(push).toHaveBeenCalledWith("/w/uart");
  });

  it("typing filters, then Enter opens the first match", () => {
    storeState = { ...WITH_WORK };
    render(<Launcher />);
    fireEvent.change(search(), { target: { value: "fi" } });
    fireEvent.keyDown(search(), { key: "Enter" });
    expect(push).toHaveBeenCalledWith("/w/fifo");
  });

  it("↑↓ move the selection; Enter opens the selected row", () => {
    storeState = { ...WITH_WORK };
    render(<Launcher />);
    fireEvent.keyDown(search(), { key: "ArrowDown" });
    fireEvent.keyDown(search(), { key: "ArrowDown" });
    fireEvent.keyDown(search(), { key: "ArrowDown" }); // clamps at the last row
    fireEvent.keyDown(search(), { key: "ArrowUp" });
    expect(screen.getByTestId("workspace-row-alu")).toHaveAttribute("aria-selected", "true");
    fireEvent.keyDown(search(), { key: "Enter" });
    expect(push).toHaveBeenCalledWith("/w/alu");
  });

  it("in the grouped sort, Enter opens the first row in GROUPED order", () => {
    storeState = { ...WITH_WORK, projects: [{ id: "g1", name: "alu group" } as Project] };
    render(<Launcher />);
    fireEvent.click(screen.getByRole("button", { name: /Grouped/ }));
    fireEvent.keyDown(search(), { key: "Enter" });
    expect(push).toHaveBeenCalledWith("/w/alu");
  });

  it("one click on a row opens it (no drawer in between)", () => {
    storeState = { ...WITH_WORK };
    render(<Launcher />);
    fireEvent.click(screen.getByTestId("workspace-row-fifo"));
    expect(push).toHaveBeenCalledWith("/w/fifo");
    expect(screen.queryByTestId("thread-drawer")).not.toBeInTheDocument();
  });

  it("the chats drawer is behind the row's … menu", async () => {
    storeState = { ...WITH_WORK };
    render(<Launcher />);
    fireEvent.click(screen.getByRole("button", { name: "More actions for fifo" }));
    fireEvent.click(screen.getByText("Chats…"));
    expect(await screen.findByTestId("thread-drawer")).toBeInTheDocument();
    expect(push).not.toHaveBeenCalled();
  });
});

describe("Home — per-run facts", () => {
  it("renders design, last sim and last synth with run id + age in the tooltip", async () => {
    storeState = { ...WITH_WORK };
    render(<Launcher />);
    await waitFor(() => expect(screen.getByTestId("design-uart")).toHaveTextContent("uart_core · 10 ns"));
    expect(screen.getByTestId("last-sim-uart")).toHaveTextContent("gate passed");
    expect(screen.getByTestId("last-sim-uart").getAttribute("title")).toMatch(/^sim_0007 · /);
    const synth = screen.getByTestId("last-synth-uart");
    expect(synth).toHaveTextContent("+7.54 ns");
    expect(synth).toHaveTextContent("303 cells");
    expect(synth.getAttribute("title")).toMatch(/^synth_0003 · .* · 2,828 µm² · 0\.564 mW$/);
    expect(screen.getByTestId("last-synth-fifo")).toHaveTextContent("not run");
    // No facts for a workspace (e.g. cloud workspaces return {}) → "—", not "not run".
    expect(screen.getByTestId("last-synth-alu")).toHaveTextContent("—");
  });

  it("loads facts once, again on window focus, and never polls", async () => {
    vi.useFakeTimers();
    try {
      storeState = { ...WITH_WORK };
      render(<Launcher />);
      expect(runFacts).toHaveBeenCalledTimes(1);
      await act(async () => {
        vi.advanceTimersByTime(10 * 60 * 1000);
      });
      expect(runFacts).toHaveBeenCalledTimes(1);
      act(() => {
        window.dispatchEvent(new Event("focus"));
      });
      expect(runFacts).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it("a failed refresh keeps the last good facts", async () => {
    storeState = { ...WITH_WORK };
    render(<Launcher />);
    await waitFor(() => expect(screen.getByTestId("last-synth-uart")).toHaveTextContent("+7.54 ns"));
    runFacts.mockRejectedValueOnce(new Error("offline"));
    await act(async () => {
      window.dispatchEvent(new Event("focus"));
    });
    expect(screen.getByTestId("last-synth-uart")).toHaveTextContent("+7.54 ns");
  });
});

describe("Home — fact cells", () => {
  const base = FACTS.uart;
  it("a past-ceiling synth (server says unknown) never reads as running", () => {
    const cell = synthCell({ ...base, lastSynth: { ...base.lastSynth!, status: "unknown" } })!;
    expect(cell.text).toBe("unknown");
    expect(cell.extra).toBe("open to check");
  });
  it("a cancelled run is not shown as a failure", () => {
    const cell = synthCell({ ...base, lastSynth: { ...base.lastSynth!, status: "failed", cancelled: true } })!;
    expect(cell).toMatchObject({ tone: "none", text: "cancelled" });
  });
  it("negative slack is flagged", () => {
    const cell = synthCell({ ...base, lastSynth: { ...base.lastSynth!, worstSlackNs: -0.31 } })!;
    expect(cell.text).toBe("-0.31 ns");
    expect(cell.negative).toBe(true);
  });
  it("sim mode words: rtl / gate", () => {
    expect(simCell({ ...base, lastSim: { ...base.lastSim!, mode: "rtl" } })!.text).toBe("rtl passed");
    expect(simCell(base)!.text).toBe("gate passed");
    expect(simCell(undefined)).toBeNull();
  });
});

describe("Home — empty state", () => {
  const FIVE = [
    tpl("uart", "Full-duplex UART"),
    tpl("fifo", "Synchronous FIFO"),
    tpl("alu", "4-bit ALU"),
    tpl("lfsr", "8-bit LFSR"),
    tpl("gcd", "GCD"),
  ];

  it("one line, New workspace + Upload Verilog, 4 example chips and +N more", () => {
    storeState = { ...BASE, templates: FIVE };
    render(<Launcher />);
    expect(screen.getByTestId("empty-home")).toHaveTextContent(
      "No workspaces yet. Open an example to see a finished run, or start with your own Verilog."
    );
    expect(screen.getByRole("button", { name: /New workspace/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Upload Verilog/ })).toBeInTheDocument();
    expect(screen.getAllByTestId(/^example-chip-/)).toHaveLength(4);
    expect(screen.getByText("+1 more")).toHaveAttribute("href", "/examples");
    expect(screen.getByTestId("examples-link")).toHaveAttribute("href", "/examples");
  });

  it("an example chip opens its preview", () => {
    storeState = { ...BASE, templates: FIVE };
    render(<Launcher />);
    fireEvent.click(screen.getByTestId("example-chip-alu"));
    expect(screen.getByTestId("template-preview")).toHaveTextContent("4-bit ALU");
  });

  it("New workspace opens the create form", () => {
    render(<Launcher />);
    fireEvent.click(screen.getByRole("button", { name: /New workspace/ }));
    expect(screen.getByTestId("create-modal")).toBeInTheDocument();
  });

  it("shows the unable-to-connect line (with Retry) when the gallery errored with nothing cached", () => {
    storeState = { ...BASE, templatesError: "unreachable" };
    render(<Launcher />);
    expect(screen.getByTestId("examples-unavailable")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("retry-templates"));
    expect(loadTemplates).toHaveBeenCalled();
  });

  it("keeps cached chips (not the offline line) when a refresh errors", () => {
    storeState = { ...BASE, templates: FIVE, templatesError: "unreachable" };
    render(<Launcher />);
    expect(screen.getByTestId("example-chips")).toBeInTheDocument();
    expect(screen.queryByTestId("examples-unavailable")).not.toBeInTheDocument();
  });

  it("shows no example slot when there is no error and no templates", () => {
    render(<Launcher />);
    expect(screen.queryByTestId("examples-unavailable")).not.toBeInTheDocument();
    expect(screen.queryByTestId("example-chips")).not.toBeInTheDocument();
  });
});

describe("Home — Upload Verilog", () => {
  const conflict = () => Object.assign(new Error("Session already exists"), { status: 409 });
  const pick = (names: string[]) => {
    const files = names.map((n) => new File(["module m; endmodule\n"], n));
    fireEvent.change(screen.getByTestId("upload-verilog-input"), { target: { files } });
  };
  let createSession: ReturnType<typeof vi.fn>;
  let pushToast: ReturnType<typeof vi.fn>;
  let uploadFiles: ReturnType<typeof vi.fn>;

  beforeEach(async () => {
    const api = await import("@/lib/api");
    uploadFiles = api.workbenchApi.uploadFiles as unknown as ReturnType<typeof vi.fn>;
    uploadFiles.mockReset().mockResolvedValue({});
    createSession = vi.fn();
    pushToast = vi.fn();
    storeState = { ...BASE, createSession, pushToast, defaultModel: "m", models: [], loadModels: vi.fn().mockResolvedValue(undefined) };
  });

  it("retries a taken name with -2, -3 … and opens the new workspace", async () => {
    createSession
      .mockRejectedValueOnce(conflict())
      .mockRejectedValueOnce(conflict())
      .mockImplementation(async (name: string) => session(name, "2026-12-01T00:00:00Z"));
    render(<Launcher />);
    pick(["uart.v"]);
    await waitFor(() => expect(push).toHaveBeenCalledWith("/w/uart_3"));
    expect(createSession.mock.calls.map((c) => c[0])).toEqual(["uart", "uart_2", "uart_3"]);
    expect(uploadFiles).toHaveBeenCalledWith("uart_3", expect.any(Array));
    expect(BASE.loadSessions).toHaveBeenCalled();
  });

  it("gives up after a bounded number of names and says so", async () => {
    createSession.mockRejectedValue(conflict());
    render(<Launcher />);
    pick(["uart.v"]);
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("Session already exists"));
    expect(createSession).toHaveBeenCalledTimes(20);
    expect(push).not.toHaveBeenCalled();
  });

  it("a non-409 create failure is not retried", async () => {
    createSession.mockRejectedValue(Object.assign(new Error("quota"), { status: 429 }));
    render(<Launcher />);
    pick(["uart.v"]);
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("quota"));
    expect(createSession).toHaveBeenCalledTimes(1);
  });

  it("opens the created workspace anyway when the upload fails, with an honest toast", async () => {
    createSession.mockImplementation(async (name: string) => session(name, "2026-12-01T00:00:00Z"));
    uploadFiles.mockRejectedValue(new Error("Upload failed: disk full"));
    render(<Launcher />);
    pick(["uart.v", "uart_tb.v"]);
    await waitFor(() => expect(push).toHaveBeenCalledWith("/w/uart"));
    expect(pushToast).toHaveBeenCalledTimes(1);
    const [toast] = pushToast.mock.calls[0];
    expect(toast.kind).toBe("error");
    expect(toast.title).toContain('Created workspace "uart"');
    expect(toast.title).toContain("uploading 2 files failed");
    expect(toast.detail).toBe("Upload failed: disk full");
    expect(BASE.loadSessions).toHaveBeenCalled();
  });
});
